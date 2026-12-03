"""数据总览：罗盘首页收支概况，每家店单独一份。"""
import json

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.deps import require_section
from app.db.session import get_db
from app.schemas.deal import DealOverview
from app.services.deal_overview import DealRangeError, list_deals
from app.schemas.center import (
    CenterHomeList,
    LiveProductList,
    QualityReturnList,
    CenterOverviewList,
    CenterProgress,
    CenterProductList,
    CenterRefreshRequest,
    CenterSchedule,
    CenterShopList,
    ProductColumnsState,
    ProductColumnsUpdate,
)
from app.models.user_product_columns import UserProductColumns
from app.services.center_service import (
    center_schedule,
    product_progress,
    progress,
    read_live_products,
    read_quality_returns,
    read_overview,
    read_products,
    read_shops,
    shop_progress,
    start_product_refresh,
    start_refresh,
    start_shop_refresh,
)
from app.services.home_service import home_progress, read_home, start_home_refresh
from app.services.dy_client import ShopApiError, ShopAuthError

router = APIRouter(prefix="/center", tags=["数据总览"])


@router.get("/deals", response_model=DealOverview, summary="成交日表")
def deals(
    db: Session = Depends(get_db),
    _user=Depends(require_section("center")),
    start: str = Query(default="", max_length=10),
    end: str = Query(default="", max_length=10),
) -> DealOverview:
    try:
        data = list_deals(db, start, end)
    except DealRangeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return DealOverview.model_validate(data)


def _shop_error(exc: Exception):
    from fastapi import HTTPException

    message = getattr(exc, "message", None) or str(exc) or "操作失败"
    return HTTPException(status_code=400, detail=message)


@router.get("/schedule", response_model=CenterSchedule, summary="店铺明细和商品明细的更新时间")
def schedule(_user=Depends(require_section("center"))) -> CenterSchedule:
    return CenterSchedule.model_validate(center_schedule())


@router.get("/overview", response_model=CenterOverviewList, summary="各店收支概况")
def overview(
    db: Session = Depends(get_db),
    _user=Depends(require_section("center")),
    preset: str = Query(default="realtime", max_length=16),
    start: str = Query(default="", max_length=10),
    end: str = Query(default="", max_length=10),
) -> CenterOverviewList:
    try:
        data = read_overview(db, preset, start, end)
    except (ShopApiError, ShopAuthError) as exc:
        raise _shop_error(exc) from exc
    return CenterOverviewList.model_validate(data)


@router.get("/overview/progress", response_model=CenterProgress, summary="收支概况拉取进度")
def overview_progress(_user=Depends(require_section("center"))) -> CenterProgress:
    return CenterProgress.model_validate(progress())


@router.get("/home", response_model=CenterHomeList, summary="店铺首页待办")
def home(
    db: Session = Depends(get_db),
    _user=Depends(require_section("center")),
) -> CenterHomeList:
    return CenterHomeList.model_validate(read_home(db))


@router.get("/home/progress", response_model=CenterProgress, summary="店铺首页拉取进度")
def home_pull_progress(_user=Depends(require_section("center"))) -> CenterProgress:
    return CenterProgress.model_validate(home_progress())


@router.post("/home/refresh", response_model=CenterProgress, summary="重新拉取店铺首页待办")
def home_refresh(_user=Depends(require_section("center"))) -> CenterProgress:
    return CenterProgress.model_validate(start_home_refresh())


@router.get("/shops", response_model=CenterShopList, summary="各店经营概况")
def shops(
    db: Session = Depends(get_db),
    _user=Depends(require_section("center")),
    preset: str = Query(default="realtime", max_length=16),
    start: str = Query(default="", max_length=10),
    end: str = Query(default="", max_length=10),
) -> CenterShopList:
    try:
        data = read_shops(db, preset, start, end)
    except (ShopApiError, ShopAuthError) as exc:
        raise _shop_error(exc) from exc
    return CenterShopList.model_validate(data)


@router.get("/shops/{store_pk}/quality-returns", response_model=QualityReturnList, summary="一家店的商品品质退货率明细")
def shop_quality_returns(
    store_pk: int,
    db: Session = Depends(get_db),
    _user=Depends(require_section("center")),
) -> QualityReturnList:
    try:
        data = read_quality_returns(db, store_pk)
    except (ShopApiError, ShopAuthError) as exc:
        raise _shop_error(exc) from exc
    return QualityReturnList.model_validate(data)


@router.get("/shops/{store_pk}/live-products", response_model=LiveProductList, summary="一家店的实时商品")
def shop_live_products(
    store_pk: int,
    db: Session = Depends(get_db),
    _user=Depends(require_section("center")),
) -> LiveProductList:
    try:
        data = read_live_products(db, store_pk)
    except (ShopApiError, ShopAuthError) as exc:
        raise _shop_error(exc) from exc
    return LiveProductList.model_validate(data)


@router.get("/shops/progress", response_model=CenterProgress, summary="经营概况拉取进度")
def shops_progress(_user=Depends(require_section("center"))) -> CenterProgress:
    return CenterProgress.model_validate(shop_progress())


@router.get("/products", response_model=CenterProductList, summary="各店商品明细")
def products(
    db: Session = Depends(get_db),
    _user=Depends(require_section("center")),
    preset: str = Query(default="7", max_length=16),
    start: str = Query(default="", max_length=10),
    end: str = Query(default="", max_length=10),
) -> CenterProductList:
    try:
        data = read_products(db, preset, start, end)
    except (ShopApiError, ShopAuthError) as exc:
        raise _shop_error(exc) from exc
    return CenterProductList.model_validate(data)


@router.get("/products/progress", response_model=CenterProgress, summary="商品明细拉取进度")
def products_progress(_user=Depends(require_section("center"))) -> CenterProgress:
    return CenterProgress.model_validate(product_progress())


@router.post("/products/refresh", response_model=CenterProgress, summary="重新拉取商品明细")
def products_refresh(
    payload: CenterRefreshRequest,
    _user=Depends(require_section("center")),
) -> CenterProgress:
    try:
        state = start_product_refresh(payload.preset, payload.start, payload.end)
    except (ShopApiError, ShopAuthError) as exc:
        raise _shop_error(exc) from exc
    return CenterProgress.model_validate(state)


@router.post("/shops/refresh", response_model=CenterProgress, summary="重新拉取经营概况")
def shops_refresh(
    payload: CenterRefreshRequest,
    _user=Depends(require_section("center")),
) -> CenterProgress:
    try:
        state = start_shop_refresh(payload.preset, payload.start, payload.end)
    except (ShopApiError, ShopAuthError) as exc:
        raise _shop_error(exc) from exc
    return CenterProgress.model_validate(state)


@router.post("/overview/refresh", response_model=CenterProgress, summary="重新拉取收支概况")
def overview_refresh(
    payload: CenterRefreshRequest,
    _user=Depends(require_section("center")),
) -> CenterProgress:
    try:
        state = start_refresh(payload.preset, payload.start, payload.end)
    except (ShopApiError, ShopAuthError) as exc:
        raise _shop_error(exc) from exc
    return CenterProgress.model_validate(state)


PRODUCT_COLUMN_KEYS: dict[str, tuple[str, ...]] = {
    "live": (
        "product_name", "name", "charge_name", "state",
        "user_pay_amount", "show_user_count", "pay_amount", "order_count",
        "ad_cost", "refund_amount", "refund_order_count", "refund_rate",
        "pay_user_count", "avg_pay", "stock_count", "net_pay_amount",
        "net_order_count", "refund_rate_1h", "refund_amount_1h",
        "refund_order_count_1h",
    ),
    "items": (
        "product_name", "name", "charge_name", "state",
        "pay_amount", "order_count", "refund_rate", "refund_amount", "good_rate",
    ),
}


def _read_product_columns(db: Session, user_id: int) -> ProductColumnsState:
    rows = db.query(UserProductColumns).filter(UserProductColumns.user_id == user_id).all()
    result: dict[str, list[str] | None] = {"live": None, "items": None}
    for row in rows:
        allowed = PRODUCT_COLUMN_KEYS.get(row.view)
        if not allowed:
            continue
        try:
            saved = json.loads(row.columns)
        except (TypeError, ValueError):
            continue
        if (
            isinstance(saved, list)
            and len(saved) == len(allowed)
            and all(isinstance(key, str) for key in saved)
            and set(saved) == set(allowed)
        ):
            result[row.view] = saved
    return ProductColumnsState.model_validate(result)


@router.get("/product-columns", response_model=ProductColumnsState, summary="读取商品明细列顺序")
def get_product_columns(
    db: Session = Depends(get_db),
    user=Depends(require_section("center")),
) -> ProductColumnsState:
    return _read_product_columns(db, user.id)


@router.put("/product-columns", response_model=ProductColumnsState, summary="保存商品明细列顺序")
def save_product_columns(
    payload: ProductColumnsUpdate,
    db: Session = Depends(get_db),
    user=Depends(require_section("center")),
) -> ProductColumnsState:
    allowed = PRODUCT_COLUMN_KEYS[payload.view]
    columns = payload.columns
    if len(columns) != len(allowed) or set(columns) != set(allowed):
        raise HTTPException(status_code=400, detail="列顺序不合法")
    row = (
        db.query(UserProductColumns)
        .filter(UserProductColumns.user_id == user.id, UserProductColumns.view == payload.view)
        .first()
    )
    if row is None:
        row = UserProductColumns(user_id=user.id, view=payload.view, columns="")
        db.add(row)
    row.columns = json.dumps(columns, ensure_ascii=False)
    db.commit()
    return _read_product_columns(db, user.id)


@router.delete("/product-columns", response_model=ProductColumnsState, summary="恢复商品明细默认列顺序")
def reset_product_columns(
    view: str = Query(default="", max_length=16),
    db: Session = Depends(get_db),
    user=Depends(require_section("center")),
) -> ProductColumnsState:
    if view not in PRODUCT_COLUMN_KEYS:
        raise HTTPException(status_code=400, detail="视图不合法")
    db.query(UserProductColumns).filter(
        UserProductColumns.user_id == user.id,
        UserProductColumns.view == view,
    ).delete(synchronize_session=False)
    db.commit()
    return _read_product_columns(db, user.id)
