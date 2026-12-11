"""デバッグ用の商品一覧の API（ローカル専用。画面は static/js/pages.js の /debug/shops）。

GET /api/debug/shops                      ショップ（カラーミー・Yahoo!）ごとの件数と非掲載の内訳
GET /api/debug/shops/{source}/{shop_id}   そのショップの全商品（掲載・非掲載と理由・カテゴリ・在庫）
GET /api/debug/no-measurements            採寸（実寸）が読めていない掲載中の商品

DEBUG_PAGES=true（.env）のときだけ使える（オフのときは API もページも 404。app/main.py）。

画面のほかの API と同じく DB だけを読む。Yahoo! API・店舗のサイトは呼ばない。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel


def require_debug() -> None:
    """デバッグページが無効なら 404（あることも見せない）。"""
    from app.config import get_settings

    if not get_settings().debug_pages:
        raise HTTPException(404, "Not Found")


router = APIRouter(
    prefix="/api/debug", include_in_schema=False, dependencies=[Depends(require_debug)]
)
PAGE_SIZE = 100


def _rows(sql: str, args: tuple | list = ()) -> list[tuple]:
    from app.main import _db_call, get_service

    def run() -> list[tuple]:
        with get_service().repo.connect() as conn:
            return conn.execute(sql, args).fetchall()

    return _db_call(run)


class DebugShop(BaseModel):
    source: str
    shop_id: str
    name: str
    raw: int  # 取った件数
    in_stock: int  # 取ったうち在庫あり
    published: int  # 掲載（products にある）
    shown: int  # 掲載かつ在庫あり（画面に出る）
    not_master_brand: int
    non_wear: int
    other_unpublished: int
    unprocessed: int
    fetched_at: datetime | None


SHOPS_SQL = """
SELECT r.provider, r.external_shop_id,
       max(coalesce(r.raw_json->'seller'->>'name', '')),
       count(*),
       count(*) FILTER (WHERE r.in_stock IS TRUE),
       count(p.source_product_id),
       count(p.source_product_id) FILTER (WHERE p.in_stock IS TRUE),
       count(*) FILTER (WHERE pp.publish IS FALSE AND pp.publish_reason = 'not_master_brand'),
       count(*) FILTER (WHERE pp.publish IS FALSE AND pp.publish_reason = 'non_wear'),
       count(*) FILTER (WHERE pp.publish IS FALSE AND coalesce(pp.publish_reason, '')
                          NOT IN ('not_master_brand', 'non_wear')),
       count(*) FILTER (WHERE pp.source_product_id IS NULL),
       max(r.fetched_at)
FROM raw_products r
LEFT JOIN product_processing pp
       ON pp.source = r.provider AND pp.source_product_id = r.product_id
LEFT JOIN products p ON p.source = r.provider AND p.source_product_id = r.product_id
GROUP BY r.provider, r.external_shop_id
ORDER BY r.provider, count(*) DESC
"""


@router.get("/shops", response_model=list[DebugShop])
def debug_shops() -> list[DebugShop]:
    keys = list(DebugShop.model_fields)
    return [DebugShop(**dict(zip(keys, row, strict=True))) for row in _rows(SHOPS_SQL)]


class DebugItem(BaseModel):
    product_id: str
    name: str | None
    brand_name: str | None  # 取得元（読み取った）ブランド
    master_brand: str | None  # 掲載時のマスタのブランド
    category: str | None  # 独自カテゴリ
    matched_by: str | None  # カテゴリの判定根拠
    shop_category: str | None  # 店のカテゴリ（カラーミー）／ジャンル（Yahoo!）
    price: int | None
    in_stock: bool | None
    publish: bool | None  # None = 未加工
    publish_reason: str | None
    url: str | None
    image_url: str | None
    fetched_at: datetime | None


class Count(BaseModel):
    value: str
    count: int


class DebugShopItems(BaseModel):
    total: int
    page: int
    pages: int
    reasons: list[Count]  # 非掲載の理由ごとの件数
    categories: list[Count]  # 掲載の独自カテゴリごとの件数（"(なし)" はカテゴリなし）
    items: list[DebugItem]


LIST_SQL = """
SELECT r.product_id, r.name, r.brand_name, p.master_brand,
       p.product->'own_category'->>'id', p.product->'own_category'->>'matched_by',
       coalesce(r.raw_json->'_colorme'->>'category_name', r.genre_name),
       r.price, r.in_stock, pp.publish, pp.publish_reason, r.url, r.image_url, r.fetched_at,
       count(*) OVER ()
FROM raw_products r
LEFT JOIN product_processing pp
       ON pp.source = r.provider AND pp.source_product_id = r.product_id
LEFT JOIN products p ON p.source = r.provider AND p.source_product_id = r.product_id
WHERE {where}
ORDER BY r.first_seen_at DESC, r.product_id
LIMIT %s OFFSET %s
"""
STATUS_WHERE = {
    "all": None,
    "published": "pp.publish IS TRUE",
    "shown": "pp.publish IS TRUE AND p.in_stock IS TRUE",
    "unpublished": "pp.publish IS FALSE",
    "unprocessed": "pp.source_product_id IS NULL",
}
STOCK_WHERE = {
    "all": None,
    "in": "r.in_stock IS TRUE",
    "out": "r.in_stock IS FALSE",
    "unknown": "r.in_stock IS NULL",
}
NO_CATEGORY = "(なし)"
SHOP_WHERE = "r.provider = %s AND r.external_shop_id = %s"


@router.get("/shops/{source}/{shop_id}", response_model=DebugShopItems)
def debug_shop(
    source: str,
    shop_id: str,
    status: Literal["all", "published", "shown", "unpublished", "unprocessed"] = "all",
    reason: str | None = Query(None, max_length=64),
    category: str | None = Query(None, max_length=64),
    stock: Literal["all", "in", "out", "unknown"] = "all",
    q: str | None = Query(None, max_length=100),
    page: int = Query(1, ge=1, le=10000),
) -> DebugShopItems:
    where, args = [SHOP_WHERE], [source, shop_id]
    for cond in (STATUS_WHERE[status], STOCK_WHERE[stock]):
        if cond:
            where.append(cond)
    if reason:
        where.append("pp.publish_reason = %s")
        args.append(reason)
    if category == NO_CATEGORY:
        where.append("p.source_product_id IS NOT NULL AND p.product->'own_category'->>'id' IS NULL")
    elif category:
        where.append("p.product->'own_category'->>'id' = %s")
        args.append(category)
    if q:
        where.append("(r.name ILIKE %s OR r.brand_name ILIKE %s OR p.master_brand ILIKE %s)")
        args += [f"%{q}%"] * 3
    sql = LIST_SQL.format(where=" AND ".join(where))
    rows = _rows(sql, [*args, PAGE_SIZE, (page - 1) * PAGE_SIZE])
    total = rows[0][-1] if rows else 0
    keys = list(DebugItem.model_fields)
    reasons = _rows(
        "SELECT coalesce(pp.publish_reason, '?'), count(*) FROM raw_products r "
        "JOIN product_processing pp "
        "  ON pp.source = r.provider AND pp.source_product_id = r.product_id "
        "WHERE r.provider = %s AND r.external_shop_id = %s AND pp.publish IS FALSE "
        "GROUP BY 1 ORDER BY 2 DESC",
        (source, shop_id),
    )
    cats = _rows(
        "SELECT coalesce(p.product->'own_category'->>'id', %s), count(*) FROM products p "
        "JOIN raw_products r ON r.provider = p.source AND r.product_id = p.source_product_id "
        "WHERE r.provider = %s AND r.external_shop_id = %s GROUP BY 1 ORDER BY 2 DESC",
        (NO_CATEGORY, source, shop_id),
    )
    return DebugShopItems(
        total=total,
        page=page,
        pages=max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE),
        reasons=[Count(value=v, count=n) for v, n in reasons],
        categories=[Count(value=v, count=n) for v, n in cats],
        items=[DebugItem(**dict(zip(keys, row[:-1], strict=True))) for row in rows],
    )


# ---------------------------------------------------------------- 採寸がない商品
class DebugNoMeasureItem(BaseModel):
    source: str
    product_id: str
    name: str | None
    master_brand: str | None
    shop_id: str | None
    shop_name: str | None
    category: str | None  # 独自カテゴリ
    status: str  # measurements_status（not_found: 説明文から読めなかった / unknown: 判定できない）
    price: int | None
    in_stock: bool | None
    url: str | None
    image_url: str | None


class DebugNoMeasureItems(BaseModel):
    total: int
    page: int
    pages: int
    statuses: list[Count]
    categories: list[Count]
    shops: list[Count]  # "取得元:ショップID"（件数の多い順、上位50）
    items: list[DebugNoMeasureItem]


# 実寸を扱う商品（not_applicable ではない）で、実寸が1つも読めていないもの
NO_MEASURE_WHERE = (
    "coalesce(p.product->>'measurements_status', 'unknown') IN ('not_found', 'unknown')"
)


@router.get("/no-measurements", response_model=DebugNoMeasureItems)
def debug_no_measurements(
    stock: Literal["all", "in", "out"] = "in",
    status: Literal["not_found", "unknown"] | None = None,
    category: str | None = Query(None, max_length=64),
    shop: str | None = Query(None, max_length=140, description="取得元:ショップID"),
    q: str | None = Query(None, max_length=100),
    page: int = Query(1, ge=1, le=10000),
) -> DebugNoMeasureItems:
    """掲載中の商品のうち、実寸（採寸）が読めていないもの。読み取りの改善候補を探す用。"""
    where, args = [NO_MEASURE_WHERE], []
    if stock != "all":
        where.append("p.in_stock IS TRUE" if stock == "in" else "p.in_stock IS FALSE")
    base_where, base_args = list(where), list(args)  # 内訳は絞り込み前（在庫の条件だけ）
    if status:
        where.append("coalesce(p.product->>'measurements_status', 'unknown') = %s")
        args.append(status)
    if category == NO_CATEGORY:
        where.append("p.own_category_id IS NULL")
    elif category:
        where.append("p.own_category_id = %s")
        args.append(category)
    if shop and ":" in shop:
        src, sid = shop.split(":", 1)
        where.append("p.source = %s AND p.shop_id = %s")
        args += [src, sid]
    if q:
        where.append("(p.product->>'product_name' ILIKE %s OR p.master_brand ILIKE %s)")
        args += [f"%{q}%"] * 2
    w = " AND ".join(where)
    rows = _rows(
        "SELECT p.source, p.source_product_id, p.product->>'product_name', p.master_brand, "  # noqa: S608
        "p.shop_id, p.product->'shop'->>'name', p.own_category_id, "
        "coalesce(p.product->>'measurements_status', 'unknown'), p.price, p.in_stock, "
        "p.product->>'product_url', p.product->>'image_url', count(*) OVER () "
        f"FROM products p WHERE {w} ORDER BY p.first_seen_at DESC, p.source_product_id "
        "LIMIT %s OFFSET %s",
        [*args, PAGE_SIZE, (page - 1) * PAGE_SIZE],
    )
    bw = " AND ".join(base_where)
    statuses = _rows(
        f"SELECT coalesce(p.product->>'measurements_status', 'unknown'), count(*) "  # noqa: S608
        f"FROM products p WHERE {bw} GROUP BY 1 ORDER BY 2 DESC",
        base_args,
    )
    cats = _rows(
        f"SELECT coalesce(p.own_category_id, %s), count(*) FROM products p WHERE {bw} "  # noqa: S608
        "GROUP BY 1 ORDER BY 2 DESC",
        [NO_CATEGORY, *base_args],
    )
    shops = _rows(
        f"SELECT p.source || ':' || coalesce(p.shop_id, '?'), count(*) FROM products p "  # noqa: S608
        f"WHERE {bw} GROUP BY 1 ORDER BY 2 DESC LIMIT 50",
        base_args,
    )
    total = rows[0][-1] if rows else 0
    keys = list(DebugNoMeasureItem.model_fields)
    return DebugNoMeasureItems(
        total=total,
        page=page,
        pages=max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE),
        statuses=[Count(value=v, count=n) for v, n in statuses],
        categories=[Count(value=v, count=n) for v, n in cats],
        shops=[Count(value=v, count=n) for v, n in shops],
        items=[DebugNoMeasureItem(**dict(zip(keys, r[:-1], strict=True))) for r in rows],
    )
