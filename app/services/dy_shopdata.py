"""抖店「店铺数据」接口（im.jinritemai.com 页面背后的 pigeon 服务）。

页面在 im.jinritemai.com/pc_seller_v2/main/data/shopData/index，
数据请求实际发往 pigeon.jinritemai.com，认的是抖店主站那份凭证，
不用单独登录。2026-11-30 已用项目里的店铺凭证实测调通。
"""
from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from app.services.dy_client import ShopApiError, ShopAuthError

_LOG = logging.getLogger("uvicorn.error")

IM_HOST = "im.jinritemai.com"
API_HOST = "pigeon.jinritemai.com"
_REFERER = f"https://{IM_HOST}/pc_seller_v2/main/data/shopData/index"
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_TIMEOUT = 20.0


def _call(cookies: dict, path: str, body: dict | None, method: str = "POST") -> dict[str, Any]:
    """调一个 pigeon 接口。code != 0 时抛错，消息用抖店原话。"""
    headers = {
        "User-Agent": _UA,
        "Referer": _REFERER,
        "Origin": f"https://{IM_HOST}",
        "Accept": "application/json, text/plain, */*",
    }
    url = f"https://{API_HOST}{path}?_pms=1"
    try:
        resp = httpx.request(method, url, json=body, cookies=cookies, headers=headers, timeout=_TIMEOUT)
    except httpx.HTTPError as exc:
        raise ShopApiError("店铺数据接口连不上，请稍后再试") from exc
    if resp.status_code in (401, 403):
        raise ShopAuthError("登录已过期")
    if resp.status_code != 200:
        raise ShopApiError(f"店铺数据接口返回 {resp.status_code}")
    try:
        payload = resp.json()
    except json.JSONDecodeError as exc:
        # 被重定向到登录页时返回的是 HTML
        raise ShopAuthError("登录已过期") from exc
    if not isinstance(payload, dict):
        raise ShopApiError("店铺数据接口返回了无法识别的内容")
    code = payload.get("code")
    message = str(payload.get("msg") or payload.get("description") or "")
    if code not in (0, "0", 200, "200"):
        # 凭证不行时抖店给的是「登录过期」之类的提示
        if "登录" in message or "过期" in message:
            raise ShopAuthError(message or "登录已过期")
        raise ShopApiError(message or "拉取店铺数据失败")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ShopApiError("店铺数据接口没有返回数据")
    return data


def fetch_shop_core_data(
    cookies: dict, start_day: str, end_day: str, realtime: bool = False
) -> dict[str, list]:
    """指标卡。start_day/end_day 是 YYYYMMDD 数字字符串。

    一次返回全部三个页签的卡片：
      consult_serve（咨询接待）/ serve_response（服务响应）/ sale_convert（销售转化）。

    is_offline 是两套口径，原站页面也是这么分的：
      False（realtime=True）：实时数据，只认「今天」，传别的日期接口也照样返回今天的数，
                              原站点「今天」时用的就是这个；
      True：离线统计的历史数据，结束日期不能是今天（会报「参数错误」），
            昨天及更早的范围用它；不传时等于实时口径，和页面上看到的历史数对不上。
    """
    body = {"is_offline": not realtime, "startDay": int(start_day), "endDay": int(end_day)}
    data = _call(cookies, "/backstage/data/shop_core_data", body)
    tabs: dict[str, list] = {}
    for key in ("consult_serve", "serve_response", "sale_convert"):
        value = data.get(key)
        tabs[key] = value if isinstance(value, list) else []
    return tabs


def fetch_current_user(cookies: dict) -> str:
    """当前凭证对应哪家店。这个接口是 GET。"""
    data = _call(cookies, "/backstage/currentuser", None, method="GET")
    seller = data.get("data") if isinstance(data.get("data"), dict) else data
    for field in ("shop_name", "seller_name", "name", "nick_name"):
        value = seller.get(field)
        if value:
            return str(value)
    return ""
