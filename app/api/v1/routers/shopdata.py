"""店铺数据：咨询接待 / 服务响应 / 销售转化。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.deps import require_section
from app.db.session import get_db
from app.models.shop import Shop
from app.schemas.shopdata import (
    ShopDataResponse,
    ShopDataShopList,
    ShopDataShopRow,
)
from app.services import shopdata_service
from app.services.dy_client import ShopApiError, ShopAuthError

router = APIRouter(prefix="/shopdata", tags=["店铺数据"])


@router.get("/shops", response_model=ShopDataShopList, summary="店铺下拉列表")
def shops(db: Session = Depends(get_db), _user=Depends(require_section("stores"))) -> ShopDataShopList:
    items = [ShopDataShopRow.model_validate(row) for row in shopdata_service.list_shops(db)]
    return ShopDataShopList(items=items)


@router.get("", response_model=ShopDataResponse, summary="指标卡查询")
def shop_data(
    db: Session = Depends(get_db),
    _user=Depends(require_section("stores")),
    store_pk: int = Query(default=0, description="店铺编号，0 表示全部店铺汇总"),
    range_key: str = Query(default="last7", description="today/yesterday/last7/last30/custom"),
    start_date: str = Query(default="", max_length=10, description="自定义范围的开始日期"),
    end_date: str = Query(default="", max_length=10, description="自定义范围的结束日期"),
) -> ShopDataResponse:
    """固定范围（昨天/近7天/近30天）只读 Redis，Redis 由定时任务每小时写；自定义时间向抖店现拉。"""
    try:
        data = shopdata_service.get_shop_data(
            db, store_pk=store_pk, range_key=range_key, start_date=start_date, end_date=end_date
        )
    except (ShopApiError, ShopAuthError) as exc:
        message = getattr(exc, "message", None) or str(exc) or "没有拉到店铺数据"
        raise HTTPException(status_code=400, detail=message) from exc
    payload = ShopDataResponse.model_validate(data)
    payload.store_pk = store_pk
    if store_pk == shopdata_service.ALL_SHOPS:
        payload.shop_name = "全部店铺"
    else:
        shop = db.get(Shop, store_pk)
        payload.shop_name = (shop.name if shop else "") or ""
    return payload
