"""数据总览：每家店的罗盘收支概况。"""
from pydantic import BaseModel, Field


class CenterMetric(BaseModel):
    label: str = ""
    value_text: str = ""
    ratio_text: str = ""
    extra_text: str = ""


class CenterOverviewRow(BaseModel):
    store_pk: int
    shop_id: str = ""
    name: str = ""
    charge_name: str = ""
    login_status: str = ""
    sync_error: str = ""
    metrics: list[CenterMetric] = []


class CenterOverviewList(BaseModel):
    preset: str = "realtime"
    date_type: int = 1
    start: str = ""
    end: str = ""
    updated_at: str = ""
    items: list[CenterOverviewRow]


class CenterProgress(BaseModel):
    running: bool = False
    done: int = 0
    total: int = 0
    failed: int = 0
    message: str = ""
    fresh: bool = False


class CenterHomeRow(BaseModel):
    store_pk: int
    shop_id: str = ""
    name: str = ""
    charge_name: str = ""
    shop_state: str = "正常"
    shop_state_due: str = ""
    login_status: str = ""
    sync_error: str = ""
    pending_pay: str = ""
    pending_ship: str = ""
    abnormal_package: str = ""
    pending_aftersale: str = ""
    service_ticket: str = ""
    risk_point: str = ""
    pending_violation: str = ""
    pending_violation_ids: list[str] = []


class CenterHomeList(BaseModel):
    updated_at: str = ""
    items: list[CenterHomeRow]


class CenterShopRow(BaseModel):
    store_pk: int
    shop_id: str = ""
    name: str = ""
    charge_name: str = ""
    shop_state: str = "正常"
    shop_state_due: str = ""
    login_status: str = ""
    sync_error: str = ""
    pay_amount: str = ""
    pay_amount_extra: str = ""
    order_count: str = ""
    order_count_extra: str = ""
    refund_rate: str = ""
    refund_rate_extra: str = ""
    refund_amount: str = ""
    refund_amount_extra: str = ""
    experience_score: str = ""
    goods_score: str = ""
    goods_score_change: str = ""
    logistics_score: str = ""
    logistics_score_change: str = ""
    service_score: str = ""
    service_score_change: str = ""
    bonus_score: str = ""
    bonus_score_change: str = ""
    deduct_score: str = ""
    deduct_score_change: str = ""
    good_rate_30d: str = ""
    mid_rate_30d: str = ""
    bad_rate_30d: str = ""
    quality_return_rate: str = ""


class CenterShopList(BaseModel):
    preset: str = "realtime"
    date_type: int = 1
    start: str = ""
    end: str = ""
    interval_minutes: int = 10
    last_update: str = ""
    next_update: str = ""
    items: list[CenterShopRow]


class CenterProductRow(BaseModel):
    store_pk: int
    shop_id: str = ""
    name: str = ""
    charge_name: str = ""
    shop_state: str = "正常"
    shop_state_due: str = ""
    login_status: str = ""
    sync_error: str = ""
    product_id: str = ""
    product_name: str = ""
    user_pay_amount: str = ""
    show_user_count: str = ""
    pay_amount: str = ""
    order_count: str = ""
    ad_cost: str = ""
    refund_amount: str = ""
    refund_order_count: str = ""
    refund_rate: str = ""
    pay_user_count: str = ""
    avg_pay: str = ""
    stock_count: str = ""
    net_pay_amount: str = ""
    net_order_count: str = ""
    refund_rate_1h: str = ""
    refund_amount_1h: str = ""
    refund_order_count_1h: str = ""
    good_rate: str = ""


class LiveProductRow(BaseModel):
    product_id: str = ""
    product_name: str = ""
    user_pay_amount: str = ""
    show_user_count: str = ""
    pay_amount: str = ""
    order_count: str = ""
    ad_cost: str = ""
    refund_amount: str = ""
    refund_order_count: str = ""
    refund_rate: str = ""
    pay_user_count: str = ""
    avg_pay: str = ""
    stock_count: str = ""
    net_pay_amount: str = ""
    net_order_count: str = ""
    refund_rate_1h: str = ""
    refund_amount_1h: str = ""
    refund_order_count_1h: str = ""


class QualityReturnRow(BaseModel):
    product_id: str = ""
    product_name: str = ""
    category: str = ""
    order_count: str = ""
    contribute_rate: str = ""
    reasons: str = ""


class QualityReturnList(BaseModel):
    store_pk: int
    shop_id: str = ""
    name: str = ""
    error: str = ""
    items: list[QualityReturnRow]


class LiveProductList(BaseModel):
    store_pk: int
    shop_id: str = ""
    name: str = ""
    charge_name: str = ""
    error: str = ""
    items: list[LiveProductRow]


class CenterProductList(BaseModel):
    preset: str = "realtime"
    date_type: int = 1
    start: str = ""
    end: str = ""
    updated_at: str = ""
    note: str = ""
    interval_minutes: int = 10
    last_update: str = ""
    next_update: str = ""
    items: list[CenterProductRow]


class CenterSchedule(BaseModel):
    interval_minutes: int = 10
    last_update: str = ""
    next_update: str = ""
    shops_running: bool = False
    products_running: bool = False
    overview_running: bool = False
    daily_stamp: str = ""


class CenterRefreshRequest(BaseModel):
    preset: str = Field(default="realtime", max_length=16)
    start: str = Field(default="", max_length=10)
    end: str = Field(default="", max_length=10)


class ProductColumnsState(BaseModel):
    live: list[str] | None = None
    items: list[str] | None = None


class ProductColumnsUpdate(BaseModel):
    view: str = Field(pattern="^(live|items)$")
    columns: list[str] = Field(default_factory=list, max_length=40)
