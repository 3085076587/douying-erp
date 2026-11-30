"""店铺数据的请求/响应模型。"""
from pydantic import BaseModel


class ShopDataShopRow(BaseModel):
    store_pk: int
    shop_id: str = ""
    name: str = ""
    login_status: str = ""
    usable: bool = False  # 有登录凭证、可以拉数据


class ShopDataShopList(BaseModel):
    items: list[ShopDataShopRow]


class ShopDataCard(BaseModel):
    key: str = ""
    name: str = ""
    type: str = ""  # count / percent / currency / duration
    value: str = ""
    prev_value: str = ""  # 上一周期的数值，汇总时要用
    display: str = ""
    compare_pct: float | None = None  # 和上一周期比的变化 %，没法比时是 null
    agg: str = ""  # sum=各店相加，mean=各店平均，单店为空


class ShopDataRow(BaseModel):
    store_pk: int
    name: str = ""
    status: str = "ok"  # ok=有数据, failed=没拉到, offline=已掉线
    cards: dict[str, list[ShopDataCard]] = {}


class ShopDataResponse(BaseModel):
    store_pk: int = 0  # 0 = 全部店铺汇总
    shop_name: str = ""
    rows: list[ShopDataRow] = []  # 每家店铺一行；全部店铺时第一行是汇总
    range_key: str = ""  # today / yesterday / last7 / last30 / custom
    start_date: str = ""
    end_date: str = ""
    compare_start: str = ""  # 环比用的上一周期
    compare_end: str = ""
    pulled_at: str = ""
    cached: bool = False
    # 全部店铺第一次要在后台拉几十家，这时 pulling=True，页面按 done/total 显示进度并轮询
    pulling: bool = False
    done: int = 0
    total: int = 0
    shop_count: int = 0  # 汇总了几家店
    offline_count: int = 0  # 几家店已掉线，没去拉
    failed_count: int = 0  # 几家店拉了但没拉到（多半是登录过期）
    failed_names: list[str] = []
    cards: dict[str, list[ShopDataCard]] = {}
