"""店铺数据（咨询接待 / 服务响应 / 销售转化）：拉取、缓存、汇总。

页面默认看「全部店铺」的汇总，也可以单看一家店。

口径和原站 im.jinritemai.com 的「店铺数据」页一致，接口分两套：
  「今天」是实时数据（is_offline=False），原站点「今天」时用的就是它，没有环比；
  昨天、近7天、近30天是离线统计（is_offline=True，近7天 = 今天-7 ~ 昨天），结束日期最晚到昨天。

四种固定范围（今天 / 昨天 / 近7天 / 近30天）的数据由定时任务写入 Redis：
启动预热一次，之后每 60 分钟（SHOPDATA_REFRESH_MINUTES）四个范围 × 全部店铺各拉一遍。
页面选固定范围只读 Redis，不向抖店拉；Redis 里还没有时把这一轮提前，页面看进度轮询。
自定义时间不走 Redis，向抖店现拉，结果只在进程内存里留一小会儿。
一次接口调用返回全部三个页签的指标，所以切页签不用重新请求。

汇总口径：数量、金额类指标把各店相加；比率、时长类指标取各店的平均值
（抖店接口不给比率的分子分母，算不了加权），卡片上标「各店平均」。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.shop import Shop
from app.services import fund_cache
from app.services.dy_client import (
    ShopApiError,
    ShopAuthError,
    cookie_store,
    cookies_for,
)
from app.services.dy_shopdata import API_HOST, fetch_shop_core_data
from app.services.fetch_pace import take_turns
from app.services.store_service import keep_shop_jar, revive_shop

_LOG = logging.getLogger("uvicorn.error")
LOG_DIR = Path(__file__).resolve().parents[2] / "logs"

ALL_SHOPS = 0  # store_pk = 0 表示全部店铺汇总

# 固定范围的 key → 页面显示名（口径同原站）
RANGES = {
    "today": "今天",
    "yesterday": "昨天",
    "last7": "近7天",
    "last30": "近30天",
}

# 定时任务每小时刷一次，Redis 里的缓存留 2 小时：刷新失败时页面还有上一轮的数据可看
TTL_SECONDS = 7200

# 自定义时间不写 Redis，结果在进程内存里留这么久，轮询进度和切页签都用它
_CUSTOM_MEMORY_SECONDS = 120
_CUSTOM_LOCK = threading.Lock()
_CUSTOM: dict[tuple, tuple[float, dict]] = {}

# 指标类型：这些是各店相加，其余（比率、时长）是各店平均
_SUM_TYPES = {"count", "currency"}

# 页面要展示的指标。key 是抖店接口里的 index_name
INDICATORS: dict[str, list[dict]] = {
    "consult": [
        {"key": "shop_serv_conv_cnt", "name": "店铺接待会话量", "type": "count"},
        {"key": "lineup_user_cnt", "name": "店铺排队量", "type": "count"},
        {"key": "leave_msg_cnt", "name": "店铺留言量", "type": "count"},
        {"key": "chatbot_to_human_serv_conv_cnt_rate", "name": "智能客服转人工率", "type": "percent"},
    ],
    "service": [
        {"key": "work_expt_wel_reply_round_dur", "name": "工作时间人工平响时长", "type": "duration"},
        {"key": "work_human_unsatisfied_conv_rate", "name": "工作时间人工不满意率", "type": "percent"},
        {"key": "consult_transfer_platform_rate", "name": "工作时间人工咨询转平台率", "type": "percent"},
        {"key": "work_expt_reply_conv_rate_3min", "name": "工作时间人工3分钟回复率", "type": "percent"},
    ],
    "sales": [
        {"key": "sales_amt", "name": "店铺询单支付金额", "type": "currency"},
        {"key": "inquiry_purchase_rate", "name": "询单转化率", "type": "percent"},
        {"key": "settle_amt", "name": "退款后销售额", "type": "currency"},
    ],
}

# 抖店返回的页签 key → 页面页签 key
_TAB_OF_PLATFORM = {
    "consult_serve": "consult",
    "serve_response": "service",
    "sale_convert": "sales",
}

# 全部店铺的后台拉取状态：slot → {running, done, total, finished, ok}
_WARM_LOCK = threading.Lock()
_WARM: dict[tuple, dict] = {}
_RETRY_COOLDOWN = 120  # 一轮没拉到任何店之后，这么久内不自动重拉，免得循环打接口


def cache_key(store_pk: int, range_key: str, start: str, end: str) -> str:
    """Redis 键。带上日期，跨天之后不会误用旧缓存。"""
    return f"dy:shopdata:{store_pk}:{range_key}:{start}:{end}"


def resolve_range(range_key: str, start_date: str, end_date: str) -> tuple[date, date, bool]:
    """把页面传来的范围换成 (开始, 结束, 是否固定范围)。

    口径和原站一致：「今天」是实时数据；其余固定范围和自定义时间最晚到昨天
    （离线统计口径抖店接口不接受今天）。近7天 = 今天-7 ~ 昨天，近30天 = 今天-30 ~ 昨天。
    自定义时间给了今天的话自动截到昨天。
    """
    today = date.today()
    yesterday = today - timedelta(days=1)
    if range_key == "today":
        return today, today, True
    if range_key == "yesterday":
        return yesterday, yesterday, True
    if range_key == "last7":
        return yesterday - timedelta(days=6), yesterday, True
    if range_key == "last30":
        return yesterday - timedelta(days=29), yesterday, True
    try:
        start = date.fromisoformat(str(start_date or "").strip())
        end = date.fromisoformat(str(end_date or "").strip())
    except ValueError as exc:
        raise ShopApiError("自定义时间需要开始和结束日期") from exc
    if start > end:
        start, end = end, start
    if end > yesterday:
        end = yesterday
        if start > end:
            start = end
    return start, end, False


# ---------------------------------------------------------------------------
# 数值格式化与环比
# ---------------------------------------------------------------------------
def _to_float(raw) -> float | None:
    try:
        return float(str(raw))
    except (TypeError, ValueError):
        return None


def _fmt_number(raw) -> str:
    """去掉多余的 0：12.00 → 12，12.30 → 12.3。"""
    number = _to_float(raw)
    if number is None:
        return str(raw or "").strip()
    text = f"{number:.4f}".rstrip("0").rstrip(".")
    return text or "0"


def _display_value(value, kind: str) -> str:
    """value 可以是数字，也可以是抖店给的文字（如「暂未开通」，原样显示不加单位）。

    比率类接口返回的是小数（0.6250 = 62.5%），和原站一样按百分比显示、保留两位小数。
    """
    if value is None or str(value).strip() == "":
        return "—"
    number = _to_float(value)
    if number is None:
        return str(value).strip()
    if kind == "percent":
        return f"{number * 100:.2f}%"
    text = _fmt_number(number)
    if kind == "currency":
        return "¥" + text
    if kind == "duration":
        return text + "秒"
    return text


def _compare_pct(current, previous) -> float | None:
    """和上一周期比的变化百分比。上一期是 0 或缺失时不比（返回 None）。"""
    cur = _to_float(current)
    prev = _to_float(previous)
    if cur is None or prev is None or prev == 0:
        return None
    return round((cur - prev) / abs(prev) * 100, 2)


def _build_card(spec: dict, value, prev_value) -> dict:
    return {
        "key": spec["key"],
        "name": spec["name"],
        "type": spec["type"],
        "value": "" if value is None else str(value),
        "prev_value": "" if prev_value is None else str(prev_value),
        "display": _display_value(value, spec["type"]),
        "compare_pct": _compare_pct(value, prev_value),
        "agg": "",
    }


def _pick_cards(platform_cards: list, tab: str) -> list[dict]:
    """从抖店返回的一个页签里挑出页面要的指标，按页面定义的顺序。"""
    raw: dict[str, dict] = {}
    for item in platform_cards or []:
        if isinstance(item, dict) and item.get("index_name"):
            raw[str(item["index_name"])] = item
    cards: list[dict] = []
    for spec in INDICATORS[tab]:
        item = raw.get(spec["key"]) or {}
        cards.append(_build_card(spec, str(item.get("index_value") or "").strip(), None))
    return cards


def _aggregate(payloads: list[dict]) -> dict[str, list[dict]]:
    """把各家店的指标合成全部店铺的一组卡片。"""
    cards: dict[str, list[dict]] = {}
    for tab, specs in INDICATORS.items():
        rows: list[dict] = []
        for index, spec in enumerate(specs):
            current: list[float] = []
            previous: list[float] = []
            for payload in payloads:
                item = (payload.get("cards") or {}).get(tab, [])
                if index >= len(item):
                    continue
                cur = _to_float(item[index].get("value"))
                if cur is None:  # 「暂未开通」「—」这类没有数值的店不参与
                    continue
                current.append(cur)
                # 上一期没有数值时按 0 算，否则整家店都不参与环比
                prev = _to_float(item[index].get("prev_value"))
                previous.append(prev if prev is not None else 0.0)
            if not current:
                rows.append(_build_card(spec, "", None))
                continue
            if spec["type"] in _SUM_TYPES:
                cur_total, prev_total = sum(current), sum(previous)
                agg = "sum"
            else:
                cur_total = round(sum(current) / len(current), 4)
                prev_total = round(sum(previous) / len(previous), 4)
                agg = "mean"
            card = _build_card(spec, cur_total, prev_total)
            card["agg"] = agg
            # 汇总后的数值统一格式：比率是各店平均的小数，留 4 位小数才不丢精度；金额两位小数
            if agg == "mean" or spec["type"] == "currency":
                digits = 4 if spec["type"] == "percent" else 2
                card["value"] = f"{cur_total:.{digits}f}"
                card["prev_value"] = f"{prev_total:.{digits}f}"
                card["display"] = _display_value(card["value"], spec["type"])
            rows.append(card)
        cards[tab] = rows
    return cards


# ---------------------------------------------------------------------------
# 拉取
# ---------------------------------------------------------------------------
def _pull(db: Session, shop: Shop, start: date, end: date) -> dict:
    """向抖店拉一家店一段时间的指标卡，并带上上一周期（紧挨着的等长时间）的数值。"""
    cookies = cookies_for(cookie_store(shop.cookie_data), API_HOST)
    if not cookies or shop.shop_cookie != 1:
        raise ShopApiError("还没有这家店的登录凭证")
    length = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=length - 1)
    # 只有「今天」这一种走实时口径（is_offline=False）；原站今天不显示环比，这里也不拉上一期
    realtime = start == end and start == date.today()

    def fetch(span_start: date, span_end: date, live: bool = False) -> dict[str, list]:
        return fetch_shop_core_data(
            cookies, span_start.strftime("%Y%m%d"), span_end.strftime("%Y%m%d"), realtime=live
        )

    try:
        try:
            current = fetch(start, end, realtime)
            previous = {} if realtime else fetch(prev_start, prev_end)
        except ShopAuthError:
            # 凭证表面过期先试一次复活（和违规页一样的路子）
            revived = revive_shop(db, shop)
            if not revived:
                raise
            cookies = cookies_for(cookie_store(shop.cookie_data), API_HOST)
            current = fetch(start, end, realtime)
            previous = {} if realtime else fetch(prev_start, prev_end)
    except ShopAuthError:
        # 复活也救不回来才是真的掉线；接口超时之类不算
        shop.login_status = "offline"
        raise
    finally:
        keep_shop_jar(shop, cookies)
        db.commit()

    cards: dict[str, list[dict]] = {}
    for platform_key, tab in _TAB_OF_PLATFORM.items():
        picked = _pick_cards(current.get(platform_key) or [], tab)
        prev_by_key = {
            card["key"]: card["value"]
            for card in _pick_cards(previous.get(platform_key) or [], tab)
        }
        for card in picked:
            card["prev_value"] = prev_by_key.get(card["key"], "")
            card["compare_pct"] = _compare_pct(card["value"], card["prev_value"])
        cards[tab] = picked
    return {
        "cards": cards,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "compare_start": prev_start.isoformat(),
        "compare_end": prev_end.isoformat(),
        "pulled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cached": False,
        "shop_count": 1,
        "failed_count": 0,
        "failed_names": [],
    }


def _read_memory(slot: tuple) -> dict | None:
    with _CUSTOM_LOCK:
        hit = _CUSTOM.get(slot)
        if hit and time.time() - hit[0] < _CUSTOM_MEMORY_SECONDS:
            return hit[1]
    return None


def _write_memory(slot: tuple, payload: dict) -> None:
    with _CUSTOM_LOCK:
        _CUSTOM[slot] = (time.time(), payload)
        if len(_CUSTOM) > 200:  # 别无限长，丢了最老的一条
            _CUSTOM.pop(min(_CUSTOM, key=lambda key: _CUSTOM[key][0]), None)


def _targets(db: Session) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """全部店铺里要拉的店：有登录凭证且没被标成掉线的。

    已经掉线的店不去撞（撞了也是登录过期，还会触发反复复活），单独列出来让页面排最后。
    单店查询不受影响，照样可以点掉线店看提示。
    """
    shops = list(db.scalars(select(Shop).order_by(Shop.id.asc())))
    usable = [shop for shop in shops if shop.shop_cookie == 1 and shop.cookie_data]
    targets = [(shop.id, shop.name or "") for shop in usable if shop.login_status != "offline"]
    offline = [(shop.id, shop.name or "") for shop in usable if shop.login_status == "offline"]
    return targets, offline


def _row(store_pk: int, name: str, status: str, cards: dict | None = None) -> dict:
    """表格里的一行：一家店（或汇总）的指标。"""
    return {"store_pk": store_pk, "name": name, "status": status, "cards": cards or {}}


def _pull_shops(start: date, end: date, range_key: str, state: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """并发把全部店铺向抖店拉一遍（不看缓存，每次都是新的）。

    返回 (拉到的每家店一行, 没拉到的店, 已掉线没去拉的店)。
    拉到的每家店顺手写进它在 Redis 里的那份缓存（自定义范围 range_key=custom 不写）。
    """
    db = SessionLocal()
    try:
        targets, offline = _targets(db)
    finally:
        db.close()
    results: list[dict] = []
    failed: list[dict] = []
    guard = threading.Lock()
    start_text, end_text = start.isoformat(), end.isoformat()
    standard = range_key in RANGES

    def pull_one(store_pk: int) -> None:
        db = SessionLocal()
        name = ""
        try:
            shop = db.get(Shop, store_pk)
            if shop is None:
                raise ShopApiError("店铺不存在")
            name = shop.name or ""
            payload = _pull(db, shop, start, end)
            payload["range_key"] = range_key
            payload["rows"] = [_row(store_pk, name, "ok", payload["cards"])]
            if standard:
                fund_cache.write_obj(cache_key(store_pk, range_key, start_text, end_text), payload, TTL_SECONDS)
            row = _row(store_pk, name, "ok", payload["cards"])
            with guard:
                results.append(row)
        except Exception as exc:  # 一家店失败不影响其他店
            if not isinstance(exc, (ShopApiError, ShopAuthError)):
                _LOG.exception("拉取店铺数据失败 store_pk=%s", store_pk)
            with guard:
                failed.append(_row(store_pk, name or f"店铺{store_pk}", "failed"))
        finally:
            db.close()
            with _WARM_LOCK:
                state["done"] = int(state.get("done", 0)) + 1

    take_turns([pk for pk, _name in targets], pull_one)
    offline_rows = [_row(pk, name, "offline") for pk, name in offline]
    return results, failed, offline_rows


def _all_payload(results: list[dict], failed: list[dict], offline: list[dict], start: date, end: date) -> dict:
    """全部店铺的结果：第一行汇总，下面每家店一行，没拉到的排后面，掉线的排最后。"""
    length = (end - start).days + 1
    summary = _row(ALL_SHOPS, "全部店铺", "ok", _aggregate([{"cards": row["cards"]} for row in results]))
    summary["is_summary"] = True
    return {
        "cards": summary["cards"],
        "rows": [summary] + results + failed + offline,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "compare_start": (start - timedelta(days=length)).isoformat(),
        "compare_end": (start - timedelta(days=1)).isoformat(),
        "pulled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cached": False,
        "shop_count": len(results),
        "offline_count": len(offline),
        "failed_count": len(failed),
        "failed_names": sorted(row["name"] for row in failed)[:5],
    }


# ---------------------------------------------------------------------------
# 定时拉取：四个固定范围 × 全部店铺，每小时一轮，结果写 Redis。
# 页面选固定范围只读 Redis，不在这里拉；只有 Redis 里还没有（刚启动 / 刚过零点）时
# 才由页面这一下把这一轮提前，并回进度让页面轮询。
# ---------------------------------------------------------------------------
STATE_FILE = LOG_DIR / "shopdata_scheduler_state.json"
_CYCLE_LOCK = threading.Lock()
# ranges[range_key] = {done, total, finished, ok, shop_count, failed_count}
_CYCLE: dict = {"running": False, "trigger": "", "ranges": {}}


def schedule_minutes() -> int:
    """定时拉取的间隔，默认 60 分钟，可用环境变量 SHOPDATA_REFRESH_MINUTES 改。"""
    return max(5, int(get_settings().shopdata_refresh_minutes or 60))


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def next_update_text(last_update: str = "") -> str:
    """下次更新时间：从上次完成时间再加一个间隔。"""
    raw = (last_update or "").strip()
    try:
        last_at = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return ""
    return (last_at + timedelta(minutes=schedule_minutes())).strftime("%Y-%m-%d %H:%M")


def read_state() -> dict:
    """上一轮的时间、结果。写在 logs 下的 json，重启也还在。"""
    try:
        return json.loads(STATE_FILE.read_text("utf-8"))
    except Exception:
        return {}


def write_state(**fields) -> None:
    state = read_state()
    state.update(fields)
    state["interval_minutes"] = schedule_minutes()
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        temp = STATE_FILE.with_suffix(".tmp")
        temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")
        temp.replace(STATE_FILE)
    except Exception:
        _LOG.warning("店铺数据更新状态没写进去", exc_info=True)


def fixed_ranges() -> list[tuple[str, date, date]]:
    """今天这一天四个固定范围对应的起止日期。"""
    rows = []
    for key in RANGES:
        start, end, _standard = resolve_range(key, "", "")
        rows.append((key, start, end))
    return rows


def redis_has_all() -> bool:
    """四个固定范围的「全部店铺」汇总 Redis 里都有。"""
    return all(
        fund_cache.read_obj(cache_key(ALL_SHOPS, key, start.isoformat(), end.isoformat())) is not None
        for key, start, end in fixed_ranges()
    )


def cache_fresh() -> bool:
    """上一轮定时拉取还在间隔内，而且四个范围的缓存都在。启动时用来判断要不要预热。"""
    last = str(read_state().get("last_update") or "")
    try:
        last_at = datetime.strptime(last, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    if datetime.now() - last_at >= timedelta(minutes=schedule_minutes()):
        return False
    return redis_has_all()


def run_cycle(trigger: str) -> str:
    """一轮定时拉取：今天、昨天、近 7 天、近 30 天各把全部店铺拉一遍，写进 Redis。

    同一时间只跑一轮；已经在跑就直接返回。返回给定时日志用的一句话。
    running 标志无论这轮结果如何都必须放开：卡在 True 的话页面会永远显示
    「正在拉取 0/0」，之后的每一轮也都会被当成「上一轮还没拉完」跳过。
    """
    with _CYCLE_LOCK:
        if _CYCLE.get("running"):
            return "上一轮还没拉完，这一轮跳过"
        _CYCLE.update(running=True, trigger=trigger, ranges={})

    parts: list[str] = []
    any_ok = False
    try:
        db = SessionLocal()
        try:
            targets, _offline = _targets(db)
        finally:
            db.close()
        total = len(targets)
        with _CYCLE_LOCK:
            _CYCLE["ranges"] = {
                key: {"done": 0, "total": total, "finished": False, "ok": False, "shop_count": 0, "failed_count": 0}
                for key in RANGES
            }

        for key, start, end in fixed_ranges():
            state = _CYCLE["ranges"].setdefault(key, {})
            with _WARM_LOCK:
                state.update(done=0, total=total)
            results, failed, offline = _pull_shops(start, end, key, state)
            ok = bool(results)
            if ok:
                payload = _all_payload(results, failed, offline, start, end)
                payload["range_key"] = key
                fund_cache.write_obj(cache_key(ALL_SHOPS, key, start.isoformat(), end.isoformat()), payload, TTL_SECONDS)
            else:
                _LOG.warning("店铺数据 %s 一家都没拉到", RANGES[key])
            with _WARM_LOCK:
                state.update(finished=True, ok=ok, shop_count=len(results), failed_count=len(failed))
            any_ok = any_ok or ok
            text = f"{RANGES[key]} {len(results)} 家"
            if failed:
                text += f"（{len(failed)} 家没拉到）"
            parts.append(text)
    except Exception:
        # 兜底记日志（带堆栈），不让一轮的失败把 running 卡死
        _LOG.exception("店铺数据这一轮没拉完（触发：%s）", trigger)
    finally:
        with _CYCLE_LOCK:
            _CYCLE["running"] = False
    message = "，".join(parts) if parts else "这一轮出错，没拉成，等下一轮"
    write_state(
        last_update=_now_text(),
        next_update=next_update_text(_now_text()),
        message=message,
        trigger=trigger,
    )
    if not any_ok:
        raise ShopApiError("店铺数据四个范围一家都没拉到")
    return message


def _cycle_thread(trigger: str) -> None:
    try:
        run_cycle(trigger)
    except Exception:
        _LOG.exception("店铺数据定时拉取失败")


def start_cycle(trigger: str) -> bool:
    """Redis 里还没有某个固定范围时，不等下一个整点，立刻开一轮。已经在跑就不重复开。"""
    with _CYCLE_LOCK:
        if _CYCLE.get("running"):
            return False
        _CYCLE.update(running=True, trigger=trigger, ranges={})
    threading.Thread(target=_cycle_thread, args=(trigger,), name="shopdata-cycle", daemon=True).start()
    return True


def cycle_running() -> bool:
    with _CYCLE_LOCK:
        return bool(_CYCLE.get("running"))


def progress(range_key: str, start: date, end: date) -> dict:
    """页面上「正在拉取 x/n 家」要的进度。这一轮还没轮到这个范围时 total 是 0。"""
    with _CYCLE_LOCK:
        info = dict(_CYCLE.get("ranges", {}).get(range_key) or {})
    return {
        "store_pk": ALL_SHOPS,
        "pulling": True,
        "range_key": range_key,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "done": int(info.get("done") or 0),
        "total": int(info.get("total") or 0),
        "cards": {},
    }


# ---------------------------------------------------------------------------
# 自定义时间「全部店铺」：现拉，不写 Redis，结果在内存里留一小会儿
# ---------------------------------------------------------------------------
def _pulling_payload(state: dict, range_key: str, start: date, end: date) -> dict:
    with _WARM_LOCK:
        done = int(state.get("done", 0))
        total = int(state.get("total", 0))
    return {
        "store_pk": ALL_SHOPS,
        "pulling": True,
        "range_key": range_key,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "done": done,
        "total": total,
        "cards": {},
    }


def _warm_custom(slot: tuple, start: date, end: date) -> None:
    """后台把自定义时间的全部店铺拉一遍，结果放进内存槽。"""
    state = _WARM.setdefault(slot, {})
    try:
        results, failed, offline = _pull_shops(start, end, "custom", state)
        with _WARM_LOCK:
            state["ok"] = bool(results)
        if not results:
            _LOG.warning("自定义时间全部店铺数据一家都没拉到")
            return
        payload = _all_payload(results, failed, offline, start, end)
        payload["range_key"] = "custom"
        _write_memory(slot, payload)
    except Exception:
        _LOG.exception("自定义时间全部店铺数据汇总失败")
    finally:
        with _WARM_LOCK:
            state.update(running=False, finished=time.time())


def _get_custom_all(range_key: str, start: date, end: date) -> dict:
    """自定义时间的全部店铺：读内存槽；没有就后台现拉、先回进度。"""
    slot = ("all", range_key, start.isoformat(), end.isoformat())
    cached = _read_memory(slot)
    if cached is not None:
        cached["cached"] = False
        cached["range_key"] = range_key
        return cached

    state = _WARM.setdefault(slot, {})
    # 注意：拿锁的这段里面不要再调 _pulling_payload（它也要拿这把锁），否则死锁
    with _WARM_LOCK:
        running = bool(state.get("running"))
        finished_at = float(state.get("finished") or 0)
    if running:
        return _pulling_payload(state, range_key, start, end)
    if finished_at and time.time() - finished_at < _RETRY_COOLDOWN and not state.get("ok"):
        # 上一轮一家都没拉到，多半是接口出问题，先不自动重拉
        raise ShopApiError("全部店铺的数据没有拉到，请稍后点「查询」重试")
    with _WARM_LOCK:
        # 拿到锁后再看一次，别两个请求同时开两轮
        already = bool(state.get("running"))
        if not already:
            state.update(running=True, done=0, total=0, ok=False)
    if already:
        return _pulling_payload(state, range_key, start, end)
    threading.Thread(
        target=_warm_custom, args=(slot, start, end), name="shopdata-custom", daemon=True
    ).start()
    return _pulling_payload(state, range_key, start, end)


def _fixed(store_pk: int, range_key: str, start: date, end: date) -> dict:
    """固定范围：只读 Redis。没有就立刻开一轮定时拉取，回进度让页面轮询。

    这一轮已经拉完还是没有（比如这家店掉线了），就如实说，不再拉。
    """
    start_text, end_text = start.isoformat(), end.isoformat()
    cached = fund_cache.read_obj(cache_key(store_pk, range_key, start_text, end_text))
    if cached is not None:
        cached["cached"] = True
        cached["range_key"] = range_key
        cached.setdefault("rows", [])  # 旧缓存没有分店明细，页面只显示汇总一行
        return cached
    start_cycle("page")
    if cycle_running():
        return progress(range_key, start, end)
    if store_pk == ALL_SHOPS:
        raise ShopApiError(f"{RANGES.get(range_key, '')}的数据还没拉到，定时任务每 {schedule_minutes()} 分钟自动重拉，稍后再看")
    raise ShopApiError("Redis 里没有这家店这个时间范围的数据，店铺可能已掉线，重新登录后下一轮会拉")


def get_shop_data(
    db: Session,
    *,
    store_pk: int = ALL_SHOPS,
    range_key: str = "last7",
    start_date: str = "",
    end_date: str = "",
) -> dict:
    """页面上要一段时间的店铺数据。store_pk=0 是全部店铺汇总。

    固定范围（昨天 / 近7天 / 近30天）只读 Redis，Redis 由定时任务每小时写；
    自定义时间现拉，不写 Redis，单店同步拉、全部店铺在后台拉并回进度。
    """
    start, end, standard = resolve_range(range_key, start_date, end_date)
    if standard:
        return _fixed(store_pk, range_key, start, end)
    start_text, end_text = start.isoformat(), end.isoformat()
    if store_pk == ALL_SHOPS:
        return _get_custom_all(range_key, start, end)

    shop = db.get(Shop, store_pk)
    if shop is None:
        raise ShopApiError("没有这家店")
    cached = _read_memory((store_pk, start_text, end_text))
    if cached is not None:
        cached["cached"] = False
        cached["range_key"] = range_key
        return cached
    payload = _pull(db, shop, start, end)
    payload["range_key"] = range_key
    payload["rows"] = [_row(store_pk, shop.name or "", "ok", payload["cards"])]
    _write_memory((store_pk, start_text, end_text), payload)
    return payload


def list_shops(db: Session) -> list[dict]:
    """店铺下拉。在线的排前面，掉线的排最后并标出来，免得一进来就点到掉线店。"""
    shops = list(db.scalars(select(Shop).order_by(Shop.id.asc())))
    rows = [
        {
            "store_pk": shop.id,
            "shop_id": shop.shop_id,
            "name": shop.name,
            "login_status": shop.login_status or "",
            "usable": bool(shop.shop_cookie == 1 and shop.cookie_data),
        }
        for shop in shops
    ]
    rows.sort(key=lambda row: 0 if row["login_status"] == "online" else 1)
    return rows
