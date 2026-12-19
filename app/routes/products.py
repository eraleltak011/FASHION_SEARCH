"""商品・グループの API（/api/products・/api/groups）。"""

import logging
from datetime import datetime
from pathlib import Path

import psycopg
from fastapi import APIRouter, HTTPException, Query
from fastapi import Path as PathParam
from pydantic import BaseModel

from app.config import MissingCredentialsError
from app.models.product import Product
from app.palette import PaletteColor, listing_family_ids, palette
from app.storage.repository import product_key
from app.web_common import db_call as _db_call
from app.web_common import get_service

ROOT = Path(__file__).resolve().parent.parent.parent
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
logger = logging.getLogger(__name__)
router = APIRouter()


class StoredProduct(BaseModel):
    product: Product
    fetched_at: datetime  # この商品情報を取得した日時


class ProductDetail(StoredProduct):
    offers: list[StoredProduct] = []  # 同じ商品の出品（この商品を含む。安い順）
    palette: list[PaletteColor] = []  # 在庫のカラーパレット（在庫ありの出品を合わせた色）
    # 出品（「取得元:ID」）ごとの色の系統 ID（パレットの色を選んで出品を絞るため）
    offer_colors: dict[str, list[str]] = {}


SOURCE_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"  # 取得元（yahoo など）
ID_PATTERN = r"^[A-Za-z0-9_\-]{1,200}$"


@router.get("/api/products", response_model=list[StoredProduct])
def api_products(
    ids: str = Query(
        max_length=8000,
        pattern=r"^[a-z0-9_]+:[A-Za-z0-9_\-]+(,[a-z0-9_]+:[A-Za-z0-9_\-]+)*$",
        description="「取得元:ID」をカンマ区切り（例: yahoo:abc_123）",
    ),
) -> list[StoredProduct]:
    """商品（お気に入りの表示用。最大100件）。削除された商品は返らない。"""
    wanted = list(dict.fromkeys(x for x in ids.split(",") if x))[:100]
    keys = [tuple(x.split(":", 1)) for x in wanted]
    found = {
        product_key(p.source, p.source_product_id): (p, f)
        for p, f in _db_call(get_service().repo.products_by_keys, keys)
    }
    return [
        StoredProduct(product=found[i][0], fetched_at=found[i][1]) for i in wanted if i in found
    ]


@router.get("/api/products/{source}/{product_id}", response_model=ProductDetail)
def api_product(
    source: str = PathParam(pattern=SOURCE_PATTERN),
    product_id: str = PathParam(pattern=ID_PATTERN),
) -> ProductDetail:
    """商品の詳細と、同じ商品の出品一覧。商品は (取得元, ID) で識別する。API は呼ばない。"""
    repo = get_service().repo
    rows = _db_call(repo.products_by_keys, [(source, product_id)])
    if not rows:
        raise HTTPException(404, "商品が見つかりません（保存期間を過ぎた可能性があります）")
    product, fetched = rows[0]
    offers: list[StoredProduct] = []
    group_id = _db_call(repo.group_id_of, source, product_id)
    if group_id is not None:
        offers = [
            StoredProduct(product=p, fetched_at=f)
            for p, f in _db_call(repo.group_offers_with_time, group_id)
        ]
    listings = [o.product for o in offers] or [product]
    return ProductDetail(
        product=product,
        fetched_at=fetched,
        offers=offers,
        palette=palette(listings),
        offer_colors={
            product_key(p.source, p.source_product_id): listing_family_ids(p) for p in listings
        },
    )


@router.get("/api/groups/{group_id}", response_model=list[Product])
def api_group(group_id: int = PathParam(ge=1)) -> list[Product]:
    """同じ商品の出品一覧（安い順、最大50件）。API は呼ばない。"""
    try:
        return get_service().repo.group_offers(group_id)
    except (psycopg.Error, MissingCredentialsError) as e:
        logger.warning("database error: %s", type(e).__name__)
        raise HTTPException(503, "DBに接続できません") from None
