/* 店铺数据：咨询接待 / 服务响应 / 销售转化。
   版式和数据中心一致：筛选栏 + 页签 + data-table，每个店铺一行，列是当前页签的指标。
   默认看「全部店铺」：第一行是全部店铺的汇总，下面每家店各一行；也可以单看一家店。
   固定范围（今天/昨天/近7天/近30天，口径同原站）后端走 Redis 缓存；
   自定义时间每次向抖店现拉。三页签共用一次请求结果，切页签不发请求。 */
(function () {
    "use strict";

    var TABS = { consult: "咨询接待", service: "服务响应", sales: "销售转化" };
    var ALL_SHOPS = "0";         // 下拉里「全部店铺」的值
    var POLL_MS = 1500;          // 全部店铺后台拉取时，隔这么久问一次进度
    var current = "consult";
    var rangeKey = "last7";      // 当前的范围：四个固定 key 或 custom
    var shops = [];              // 店铺下拉，顺带拿店名下面的 ID
    var loaded = false;          // 第一次打开页面才拉数据
    var seq = 0;                 // 请求序号：慢请求回来时如果已经换了条件就丢掉
    var pollTimer = null;
    var last = null;             // 最近一次结果，切页签时不用重新请求

    function el(id) { return document.getElementById(id); }

    function showTab(tab) {
        if (!TABS[tab]) return;
        current = tab;
        document.querySelectorAll("[data-shopdata-tab]").forEach(function (btn) {
            btn.classList.toggle("active", btn.getAttribute("data-shopdata-tab") === tab);
        });
        document.querySelectorAll("[data-shopdata-pane]").forEach(function (pane) {
            pane.classList.toggle("hidden", pane.getAttribute("data-shopdata-pane") !== tab);
        });
    }

    // ------------------------------------------------------------------
    // 日期：固定范围一键填好；选「自定义」后自己改日期
    // ------------------------------------------------------------------
    function fmtDate(d) {
        var m = String(d.getMonth() + 1).padStart(2, "0");
        var day = String(d.getDate()).padStart(2, "0");
        return d.getFullYear() + "-" + m + "-" + day;
    }

    function shiftDate(days) {
        return fmtDate(new Date(new Date().getTime() - days * 86400000));
    }

    // 口径同原站：「今天」是实时数据；其余范围最晚到昨天；近 7 天 = 今天-7 ~ 昨天
    function presetDate(key) {
        var yesterday = shiftDate(1);
        if (key === "today") return [fmtDate(new Date()), fmtDate(new Date())];
        if (key === "yesterday") return [yesterday, yesterday];
        if (key === "last7") return [shiftDate(7), yesterday];
        if (key === "last30") return [shiftDate(30), yesterday];
        return [el("sd-start").value, el("sd-end").value];
    }

    function setRange(key, start, end) {
        rangeKey = key;
        el("sd-preset").value = key;
        el("sd-start").value = start;
        el("sd-end").value = end;
        var custom = key === "custom";
        el("sd-start").disabled = !custom;
        el("sd-end").disabled = !custom;
    }

    // ------------------------------------------------------------------
    // 查询与渲染
    // ------------------------------------------------------------------
    function note(text) { el("sd-note").textContent = text || ""; }

    function summary(items) {
        el("sd-summary").innerHTML = items.map(function (item) {
            return '<span class="center-summary-item">' + item.label + "<b>" + Dash.escapeHtml(item.value) + "</b></span>";
        }).join("");
    }

    function progress(on, text, done, total) {
        el("sd-progress").classList.toggle("hidden", !on);
        if (!on) return;
        el("sd-progress-text").textContent = text;
        var pct = total ? Math.round(done * 100 / total) : 0;
        el("sd-bar").style.width = Math.max(2, pct) + "%";
    }

    function loading(on) {
        el("sd-query").disabled = on;
        document.querySelectorAll("#view-shopdata .center-pane").forEach(function (pane) {
            pane.classList.toggle("is-loading", on);
        });
    }

    function stopPolling() {
        if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    }

    function shopId(storePk) {
        for (var i = 0; i < shops.length; i++) {
            if (String(shops[i].store_pk) === String(storePk)) return shops[i].shop_id || "";
        }
        return "";
    }

    // 店铺名 + 下面一行 ID，和数据中心一样
    function shopCell(row, summaryRow) {
        var name = row.name || (summaryRow ? "全部店铺" : "店铺 " + row.store_pk);
        var sub = summaryRow ? "各店汇总" : shopId(row.store_pk);
        var tag = "";
        if (row.status === "offline") tag = '<span class="tag tag-bad">掉线</span>';
        else if (row.status === "failed") tag = '<span class="tag tag-wait">未拉到</span>';
        return '<th class="shop-state" scope="row"><div class="shop-state-name">' + Dash.escapeHtml(name) + "</div>"
            + (sub ? '<div class="center-home-id">' + Dash.escapeHtml(sub) + "</div>" : "")
            + tag
            + "</th>";
    }

    // 一个指标格子：数值 + 环比。汇总行的比率类是各店平均，标出来免得被当成精确值
    function cellHtml(card, row, summaryRow) {
        if (row.status !== "ok") return '<td class="sd-cell-empty">—</td>';
        var value = card && card.display ? card.display : "—";
        var sub;
        var pct = card ? card.compare_pct : null;
        // 「今天」是实时数据，原站不给环比；单日范围比的是前一天，其余比上一期
        var label = last && last.range_key === "today" ? "较前一日"
            : (last && last.start_date === last.end_date ? "较前一日" : "较上期");
        if (pct === null || pct === undefined) {
            sub = '<div class="sd-change-none">' + label + ' —</div>';
        } else {
            var up = pct >= 0;
            var amount = Math.abs(pct);
            var tone = amount === 0 ? "" : (up ? "up" : "down");
            sub = '<div class="sd-change ' + tone + '">'
                + (amount === 0 ? label + " 持平" : label + " " + (up ? "↑ " : "↓ ") + amount.toFixed(2) + "%")
                + "</div>";
        }
        var tag = summaryRow && card && card.agg === "mean" ? ' <span class="tag tag-wait">各店平均</span>' : "";
        return '<td><div class="center-shop-value">' + Dash.escapeHtml(value) + "</div>" + sub + tag + "</td>";
    }

    // 每家店的卡片按指标 key 对齐（接口偶尔少一个指标时列不串行）
    function rowCards(row, list) {
        var byKey = {};
        ((row.cards || {})[current] || []).forEach(function (card) { byKey[card.key] = card; });
        return list.map(function (card) { return byKey[card.key] || null; });
    }

    // ------------------------------------------------------------------
    // 排序：点指标表头，按这一列的数值排（和违规页点违规时间排序一样的做法）
    // ------------------------------------------------------------------
    // 每个页签各记各的：{ key: 指标 key, dir: 1 升序 / -1 降序 }
    var sortState = {};

    // 排序用的数值：取接口的原始值；「暂未开通」之类的文字、没拉到的店排最后
    function sortValue(row, key) {
        if (row.status !== "ok") return -Infinity;
        var cards = (row.cards || {})[current] || [];
        for (var i = 0; i < cards.length; i++) {
            if (cards[i].key === key) {
                var num = parseFloat(cards[i].value);
                return isNaN(num) ? -Infinity : num;
            }
        }
        return -Infinity;
    }

    function sortedRows(rows, list) {
        var state = sortState[current];
        if (!state || !list.some(function (card) { return card.key === state.key; })) return rows;
        var summaryRow = [];
        var okRows = [];
        var otherRows = [];
        rows.forEach(function (row) {
            if (String(row.store_pk) === ALL_SHOPS) summaryRow.push(row);
            else if (row.status === "ok") okRows.push(row);
            else otherRows.push(row);
        });
        okRows.sort(function (left, right) {
            var a = sortValue(left, state.key);
            var b = sortValue(right, state.key);
            if (a === -Infinity && b !== -Infinity) return 1;
            if (b === -Infinity && a !== -Infinity) return -1;
            // 数值一样的按店铺名排，免得每次重画顺序乱跳
            if (a === b) return (left.name || "") > (right.name || "") ? 1 : -1;
            return a < b ? -state.dir : state.dir;
        });
        // 汇总行固定在最上面，没拉到 / 掉线的店排在有数据的后面
        return summaryRow.concat(okRows, otherRows);
    }

    function tableHtml(data) {
        var list = (data.cards || {})[current] || [];
        var state = sortState[current];
        var head = '<th>店铺名称</th>' + list.map(function (card) {
            var cls = "sortable";
            if (state && state.key === card.key) cls += state.dir > 0 ? " sort-asc" : " sort-desc";
            return '<th class="' + cls + '" data-sort-key="' + Dash.escapeHtml(card.key) + '" title="点击按这一列排序">'
                + Dash.escapeHtml(card.name) + "</th>";
        }).join("");

        var rows = data.rows || [];
        if (!rows.length) {
            // 没有分店明细（旧缓存或只有一家店）：只显示汇总这一行
            rows = [{ store_pk: ALL_SHOPS, name: data.shop_name || "全部店铺", status: "ok", cards: data.cards || {} }];
        }
        rows = sortedRows(rows, list);
        var body = rows.map(function (row) {
            var summaryRow = String(row.store_pk) === ALL_SHOPS;
            var cards = row.status === "ok" ? rowCards(row, list) : list;
            return '<tr class="' + (summaryRow ? "sd-summary" : "") + '">' + shopCell(row, summaryRow)
                + cards.map(function (card) { return cellHtml(card, row, summaryRow); }).join("")
                + "</tr>";
        }).join("");
        el("sd-head-" + current).innerHTML = "";
        el("sd-head-" + current).insertAdjacentHTML("afterbegin", "<tr>" + head + "</tr>");
        el("sd-body-" + current).innerHTML = body;
        return list.length;
    }

    function render(data) {
        if (!tableHtml(data)) {
            el("sd-body-" + current).innerHTML = '<tr><td colspan="5" class="empty">' + TABS[current] + "：没有数据</td></tr>";
        }

        var rangeText = data.start_date === data.end_date
            ? data.start_date
            : data.start_date + " ~ " + data.end_date;
        var items = [];
        if (data.shop_count > 1) items.push({ label: "汇总店铺", value: String(data.shop_count) });
        if (data.offline_count) items.push({ label: "已掉线未拉取", value: String(data.offline_count) });
        if (data.failed_count) {
            var names = (data.failed_names || []).join("、");
            items.push({ label: "没拉到（" + names + (data.failed_count > 5 ? " 等" : "") + "）", value: String(data.failed_count) });
        }
        items.push({ label: "更新", value: data.cached ? "缓存" : String(data.pulled_at || "").slice(5) });
        summary(items);
        note(rangeText + "，和上一周期（" + data.compare_start + " ~ " + data.compare_end + "）比");
    }

    function fail(message) {
        stopPolling();
        progress(false);
        loading(false);
        Object.keys(TABS).forEach(function (tab) {
            el("sd-head-" + tab).innerHTML = "";
            el("sd-body-" + tab).innerHTML = '<tr><td colspan="5" class="center-error">' + Dash.escapeHtml(message) + "</td></tr>";
        });
        summary([]);
    }

    function requestParams() {
        var params = new URLSearchParams();
        params.set("store_pk", el("sd-shop").value);
        params.set("range_key", rangeKey);
        if (rangeKey === "custom") {
            params.set("start_date", el("sd-start").value);
            params.set("end_date", el("sd-end").value);
        }
        return params;
    }

    function run(params, mySeq) {
        Dash.request("/shopdata?" + params.toString()).then(function (data) {
            if (mySeq !== seq) return;
            if (data.pulling) {
                // 定时任务正在拉（Redis 里还没有这一期）：显示进度，过一会儿再问
                var done = data.done || 0;
                var total = data.total || 0;
                progress(true, "缓存里还没有这个时间范围的数据，定时任务正在拉取 " + done + "/" + total + " 家…", done, total);
                pollTimer = setTimeout(function () { pollTimer = null; run(params, mySeq); }, POLL_MS);
                return;
            }
            progress(false);
            loading(false);
            last = data;
            render(data);
        }).catch(function (err) {
            if (mySeq !== seq) return;
            fail(err.message);
        });
    }

    function query() {
        stopPolling();
        if (!el("sd-shop").value) return;
        if (rangeKey === "custom" && (!el("sd-start").value || !el("sd-end").value)) {
            note("自定义时间要选开始和结束日期");
            return;
        }
        var mySeq = ++seq;
        loading(true);
        progress(true, "正在加载…", 0, 0);
        run(requestParams(), mySeq);
    }

    function fillShops(keepPk) {
        var select = el("sd-shop");
        var rows = [{ store_pk: ALL_SHOPS, name: "全部店铺", login_status: "online" }].concat(shops);
        select.innerHTML = rows.map(function (shop) {
            var label = shop.name || shop.shop_id || ("店铺 " + shop.store_pk);
            if (shop.login_status && shop.login_status !== "online") label += "（已掉线）";
            return '<option value="' + shop.store_pk + '">' + Dash.escapeHtml(label) + "</option>";
        }).join("");
        var found = keepPk && rows.some(function (s) { return String(s.store_pk) === String(keepPk); });
        select.value = found ? keepPk : ALL_SHOPS;   // 默认全部店铺
    }

    function load() {
        if (loaded) return;
        loaded = true;
        var dates = presetDate(rangeKey);
        setRange(rangeKey, dates[0], dates[1]);
        Dash.request("/shopdata/shops").then(function (data) {
            shops = data.items || [];
            fillShops(el("sd-shop").value);
            query();
        }).catch(function (err) {
            fail(err.message);
        });
    }

    // ------------------------------------------------------------------
    // 事件
    // ------------------------------------------------------------------
    el("sd-preset").addEventListener("change", function () {
        var key = el("sd-preset").value;
        if (key === "custom") {
            // 选自定义：日期可以改了，点「查询」才请求；结束日期最晚到昨天
            setRange("custom", shiftDate(7), shiftDate(1));
            el("sd-end").max = shiftDate(1);
            note("自定义时间：选好开始和结束日期后点「查询」（结束日期最晚到昨天）");
            return;
        }
        var dates = presetDate(key);
        setRange(key, dates[0], dates[1]);
        note("固定范围直接读定时任务写入的缓存；选「自定义」可自己选日期，向抖店现拉。");
        query();
    });
    el("sd-query").addEventListener("click", query);
    el("sd-shop").addEventListener("change", query);
    // 点表头排序：第一次点从大到小，再点从小到大，换个列重新从大到小
    Object.keys(TABS).forEach(function (tab) {
        el("sd-head-" + tab).addEventListener("click", function (event) {
            var head = event.target.closest("th.sortable");
            if (!head || !last) return;
            var key = head.getAttribute("data-sort-key");
            var state = sortState[current];
            sortState[current] = state && state.key === key
                ? { key: key, dir: -state.dir }
                : { key: key, dir: -1 };
            render(last);   // 只重画，不重新请求
        });
    });
    document.querySelectorAll("[data-shopdata-tab]").forEach(function (btn) {
        btn.addEventListener("click", function () {
            showTab(btn.getAttribute("data-shopdata-tab"));
            if (last) render(last);   // 三页签共用一次结果，切页签只重画表格
        });
    });

    window.ShopData = {
        showTab: showTab,
        load: load,
        query: query,
        current: function () { return current; },
    };
})();
