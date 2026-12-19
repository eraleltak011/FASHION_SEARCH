"""デバッグ用の商品一覧の API（ローカル専用。画面は static/js/pages.js の /debug/shops）。

GET /api/debug/shops                      ショップ（カラーミー・Shopify・Yahoo!）ごとの件数・非掲載
GET /api/debug/shops/{source}/{shop_id}   そのショップの全商品（掲載・非掲載と理由・カテゴリ・在庫）
GET /api/debug/no-measurements            採寸（実寸）が読めていない掲載中の商品
GET /api/debug/overview                   データの状態（件数・読み取りの割合・名寄せ・収集）
GET /api/debug/groups                     名寄せ（同じ商品のまとめ）とその出品
GET /api/debug/brands                     ブランドごとの掲載数・ショップ数（不要ブランドの登録用）
GET /api/debug/unwanted-brands            不要ブランド（DB の brands.unwanted）と非掲載の商品数
POST /api/debug/unwanted-brands           不要ブランドに登録する（掲載中の商品をすぐ外す）
DELETE /api/debug/unwanted-brands/{name}  不要ブランドを解除する（次の加工で商品が戻る）

DEBUG_PAGES=true（.env）のときだけ使える（オフのときは API もページも 404。app/main.py）。

画面のほかの API と同じく DB だけを使う。Yahoo! API・店舗のサイトは呼ばない。
書き込むのは不要ブランドの登録・解除だけ（2026-12-19 ユーザー要望）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field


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
    # まとまり: colorme・shopify（設定の店）/ yahoo_registered（店舗マスタ）/
    # yahoo_other（キーワード検索などで取れた店）/ other
    group: str = "other"
    configured_name: str | None = None  # 設定（colorme_shops.yaml・shops.yaml）の店名
    enabled: bool | None = None  # カラーミー: 収集の対象か（enabled: false で止めている）
    url: str | None = None
    checked_pages: int | None = None  # カラーミー: 見た商品ページの数（colorme_pages）
    last_checked: datetime | None = None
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


def _config_shops() -> tuple[dict[str, dict], dict[str, dict]]:
    """設定の店: (カラーミー {id: 設定}, Yahoo! の店舗マスタ {seller_id: 設定})。"""
    from app.config_files import config_yaml

    cm = config_yaml("colorme_shops.yaml")
    yh = config_yaml("shops.yaml")
    return (
        {s["id"]: s for s in cm.get("shops") or [] if s.get("id")},
        {s["yahoo_seller_id"]: s for s in yh.get("shops") or [] if s.get("yahoo_seller_id")},
    )


def _shopify_shops() -> dict[str, dict]:
    """設定の Shopify の店 {id: 設定}（config/shopify_shops.yaml。なければ空）。"""
    from app.config_files import config_yaml

    doc = config_yaml("shopify_shops.yaml", missing_ok=True)
    return {s["id"]: s for s in doc.get("shops") or [] if s.get("id")}


@router.get("/shops", response_model=list[DebugShop])
def debug_shops() -> list[DebugShop]:
    keys = [
        *("source", "shop_id", "name", "raw", "in_stock", "published", "shown"),
        *("not_master_brand", "non_wear", "other_unpublished", "unprocessed", "fetched_at"),
    ]
    cm, yh = _config_shops()
    pages = {
        sid: (n, at)
        for sid, n, at in _rows(
            "SELECT shop_id, count(*), max(checked_at) FROM colorme_pages GROUP BY 1"
        )
    }
    out: list[DebugShop] = []
    seen: set[tuple[str, str]] = set()
    for row in _rows(SHOPS_SQL):
        d = DebugShop(**dict(zip(keys, row, strict=True)))
        seen.add((d.source, d.shop_id))
        out.append(d)
    # 設定にあるがまだ1件も取れていない店も出す（取り忘れ・止めている店に気づくため）
    for sid in cm:
        if ("colorme", sid) not in seen:
            out.append(DebugShop(source="colorme", shop_id=sid, name="", raw=0, in_stock=0,
                                 published=0, shown=0, not_master_brand=0, non_wear=0,
                                 other_unpublished=0, unprocessed=0, fetched_at=None))  # fmt: skip
    sp = _shopify_shops()
    for sid in sp:
        if ("shopify", sid) not in seen:
            out.append(DebugShop(source="shopify", shop_id=sid, name="", raw=0, in_stock=0,
                                 published=0, shown=0, not_master_brand=0, non_wear=0,
                                 other_unpublished=0, unprocessed=0, fetched_at=None))  # fmt: skip
    for d in out:
        if d.source == "shopify":
            c = sp.get(d.shop_id) or {}
            d.group = "shopify"
            d.configured_name, d.url = c.get("name"), c.get("url")
            d.enabled = c.get("enabled", True) if c else None
        elif d.source == "colorme":
            c = cm.get(d.shop_id) or {}
            d.group = "colorme"
            d.configured_name, d.url = c.get("name"), c.get("url")
            d.enabled = c.get("enabled", True) if c else None
            d.checked_pages, d.last_checked = pages.get(d.shop_id, (None, None))
        elif d.source == "yahoo":
            c = yh.get(d.shop_id)
            d.group = "yahoo_registered" if c else "yahoo_other"
            d.configured_name = c.get("name") if c else None
    return out


# ---------------------------------------------------------------- 概要（データの状態）
class SourceCoverage(BaseModel):
    source: str
    products: int  # 掲載中（products）
    in_stock: int
    measured: int  # 在庫ありのうち実寸が読めている
    measure_target: int  # 在庫ありのうち実寸を扱う商品（not_applicable 以外）
    materials: int  # 在庫ありのうち素材が読めている
    colors: int  # 在庫ありのうち色の系統がある
    variants: int  # 在庫ありのうち色×サイズの在庫がある
    origin: int  # 在庫ありのうち生産国が読めている
    category_other: int  # 在庫ありのうちカテゴリが other（服以外の混入の候補）
    no_category: int  # 在庫ありのうち独自カテゴリなし


class DebugRun(BaseModel):
    id: int
    status: str
    shops: list[str]
    request_count: int
    started_at: datetime
    finished_at: datetime | None
    error: str | None


class DebugOverview(BaseModel):
    raw: list[Count]  # 取得元ごとの取得件数（raw_products）
    coverage: list[SourceCoverage]
    groups: list[Count]  # まとめの理由ごとのグループ数
    multi_groups: int  # 出品が2つ以上のグループ
    candidates: int  # 未確定の重複候補
    review_pending: int  # 判断待ちの項目（抽出・カテゴリ。商品×項目の数）
    brand_additions: int  # 自動で追加したブランド（brands の origin = auto）
    runs: list[DebugRun]  # Yahoo! の収集の実行（新しい順）
    colorme_last_checked: datetime | None
    last_processed: datetime | None
    last_grouped: str | None


COVERAGE_SQL = """
SELECT source, count(*),
  count(*) FILTER (WHERE in_stock),
  count(*) FILTER (WHERE in_stock AND product->>'measurements_status' = 'found'),
  count(*) FILTER (WHERE in_stock
                     AND coalesce(product->>'measurements_status', '') <> 'not_applicable'),
  count(*) FILTER (WHERE in_stock AND s_materials_known),
  count(*) FILTER (WHERE in_stock AND cardinality(s_color_families) > 0),
  count(*) FILTER (WHERE in_stock AND s_sizes_known),
  count(*) FILTER (WHERE in_stock AND s_origin IS NOT NULL),
  count(*) FILTER (WHERE in_stock AND own_category_id = 'other'),
  count(*) FILTER (WHERE in_stock AND own_category_id IS NULL)
FROM products GROUP BY 1 ORDER BY 1
"""


@router.get("/overview", response_model=DebugOverview)
def debug_overview() -> DebugOverview:
    """データの状態のまとめ（件数・読み取りの割合・名寄せ・収集）。"""
    keys = list(SourceCoverage.model_fields)
    run_keys = list(DebugRun.model_fields)

    def one(sql: str):
        rows = _rows(sql)
        return rows[0][0] if rows else None

    return DebugOverview(
        raw=[Count(value=v, count=n) for v, n in _rows(
            "SELECT provider, count(*) FROM raw_products GROUP BY 1 ORDER BY 2 DESC")],
        coverage=[SourceCoverage(**dict(zip(keys, r, strict=True))) for r in _rows(COVERAGE_SQL)],
        groups=[Count(value=v, count=n) for v, n in _rows(
            "SELECT method, count(*) FROM product_groups GROUP BY 1 ORDER BY 2 DESC")],
        multi_groups=one("SELECT count(*) FROM product_groups WHERE offer_count > 1") or 0,
        candidates=one("SELECT count(*) FROM group_candidates") or 0,
        review_pending=one(
            # 掲載する商品の、人・LLM の判断待ち（collection review status と同じ数え方）
            "SELECT count(*) FROM product_processing p, jsonb_each(p.units) u "
            "WHERE p.publish AND u.value->>'status' = 'review'"
        ) or 0,
        brand_additions=one("SELECT count(*) FROM brands WHERE origin = 'auto'") or 0,
        runs=[DebugRun(**dict(zip(run_keys, r, strict=True))) for r in _rows(
            "SELECT id, status, shops, request_count, started_at, finished_at, error "
            "FROM collection_runs ORDER BY id DESC LIMIT 10")],
        colorme_last_checked=one("SELECT max(checked_at) FROM colorme_pages"),
        last_processed=one("SELECT max(processed_at) FROM product_processing"),
        last_grouped=one("SELECT value->>'at' FROM collection_meta WHERE key = 'grouping'"),
    )  # fmt: skip


# ---------------------------------------------------------------- 名寄せ（同じ商品のまとめ）
class DebugGroupMember(BaseModel):
    source: str
    product_id: str
    name: str | None
    shop_name: str | None
    price: int | None
    in_stock: bool | None
    colors: list[str]


class DebugGroup(BaseModel):
    id: int
    method: str
    brand: str | None
    model_number: str | None
    name: str | None
    image_url: str | None
    min_price: int | None
    max_price: int | None
    offer_count: int
    shop_count: int
    members: list[DebugGroupMember]


class DebugGroups(BaseModel):
    total: int
    page: int
    pages: int
    methods: list[Count]  # 出品が2つ以上のグループの、まとめの理由ごとの数
    items: list[DebugGroup]


@router.get("/groups", response_model=DebugGroups)
def debug_groups(
    method: str | None = Query(None, max_length=32),
    q: str | None = Query(None, max_length=100),
    source: Literal["colorme", "shopify", "yahoo"] | None = None,
    min_offers: int = Query(2, ge=1, le=100),
    page: int = Query(1, ge=1, le=10000),
) -> DebugGroups:
    """出品をまとめたグループ（同じ商品）と、その出品。まとめ方の確認用。"""
    where, args = ["g.offer_count >= %s"], [min_offers]
    if source:  # その取得元の出品を含むグループ
        where.append("EXISTS (SELECT 1 FROM products s WHERE s.group_id = g.id AND s.source = %s)")
        args.append(source)
    src_where, src_args = " AND ".join(where), list(args)
    if method:
        where.append("g.method = %s")
        args.append(method)
    if q:
        where.append("(g.name ILIKE %s OR g.brand ILIKE %s OR g.model_number ILIKE %s)")
        args += [f"%{q}%"] * 3
    w = " AND ".join(where)
    size = 50
    rows = _rows(
        "SELECT g.id, g.method, g.brand, g.model_number, g.name, g.image_url, g.min_price, "  # noqa: S608
        "g.max_price, g.offer_count, g.shop_count, count(*) OVER () FROM product_groups g "
        f"WHERE {w} ORDER BY g.offer_count DESC, g.id DESC LIMIT %s OFFSET %s",
        [*args, size, (page - 1) * size],
    )
    ids = [r[0] for r in rows]
    members: dict[int, list[DebugGroupMember]] = {}
    for gid, src, pid, name, shop, price, stock, colors in _rows(
        "SELECT group_id, source, source_product_id, product->>'product_name', "
        "product->'shop'->>'name', price, in_stock, s_colors FROM products "
        "WHERE group_id = ANY(%s) ORDER BY in_stock DESC NULLS LAST, price",
        (ids,),
    ):
        members.setdefault(gid, []).append(
            DebugGroupMember(
                source=src,
                product_id=pid,
                name=name,
                shop_name=shop,
                price=price,
                in_stock=stock,
                colors=list(colors or []),
            )  # fmt: skip
        )
    methods = _rows(
        f"SELECT g.method, count(*) FROM product_groups g WHERE {src_where} "  # noqa: S608
        "GROUP BY 1 ORDER BY 2 DESC",
        src_args,
    )
    total = rows[0][-1] if rows else 0
    keys = [k for k in DebugGroup.model_fields if k != "members"]
    return DebugGroups(
        total=total,
        page=page,
        pages=max(1, (total + size - 1) // size),
        methods=[Count(value=v, count=n) for v, n in methods],
        items=[
            DebugGroup(**dict(zip(keys, r[:-1], strict=True)), members=members.get(r[0], []))
            for r in rows
        ],
    )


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
       coalesce(r.raw_json->'_colorme'->>'category_name',
                r.raw_json->'_shopify'->>'category_name', r.genre_name),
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


class ShopCount(BaseModel):
    value: str  # "取得元:ショップID"
    name: str | None
    count: int


class ShopGroupCount(BaseModel):
    value: str  # "取得元:ショップID"
    source: str
    shop_id: str | None
    name: str | None
    count: int
    not_found: int
    unknown: int
    in_stock: int


class DebugNoMeasureItems(BaseModel):
    total: int
    page: int
    pages: int
    sources: list[Count]  # 取得元ごと（在庫の条件だけで数える）
    statuses: list[Count]
    categories: list[Count]
    shops: list[ShopCount]  # 件数の多い順、上位100
    # group=shop のとき: すべての絞り込みをかけた後のショップ別の件数（件数の多い順）
    shop_groups: list[ShopGroupCount] = []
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
    source: Literal["colorme", "shopify", "yahoo"] | None = None,
    group: Literal["shop"] | None = Query(None, description="shop: ショップ順に並べる"),
    q: str | None = Query(None, max_length=100),
    page: int = Query(1, ge=1, le=10000),
) -> DebugNoMeasureItems:
    """掲載中の商品のうち、実寸（採寸）が読めていないもの。読み取りの改善候補を探す用。"""
    where, args = [NO_MEASURE_WHERE], []
    if stock != "all":
        where.append("p.in_stock IS TRUE" if stock == "in" else "p.in_stock IS FALSE")
    stock_where = " AND ".join(where)
    if source:
        where.append("p.source = %s")
        args.append(source)
    base_where, base_args = list(where), list(args)  # 内訳は絞り込み前（在庫・取得元の条件だけ）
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
    # group=shop: 集計（shop_groups）と同じ、件数の多いショップから
    order = (
        "count(*) OVER (PARTITION BY p.source, p.shop_id) DESC, p.source, p.shop_id,"
        if group == "shop"
        else ""
    )
    rows = _rows(
        "SELECT p.source, p.source_product_id, p.product->>'product_name', p.master_brand, "  # noqa: S608
        "p.shop_id, p.product->'shop'->>'name', p.own_category_id, "
        "coalesce(p.product->>'measurements_status', 'unknown'), p.price, p.in_stock, "
        "p.product->>'product_url', p.product->>'image_url', count(*) OVER () "
        f"FROM products p WHERE {w} ORDER BY {order} p.first_seen_at DESC, p.source_product_id "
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
        f"SELECT p.source || ':' || coalesce(p.shop_id, '?'), max(p.product->'shop'->>'name'), "  # noqa: S608
        f"count(*) FROM products p WHERE {bw} GROUP BY 1 ORDER BY 3 DESC LIMIT 100",
        base_args,
    )
    sources = _rows(
        f"SELECT p.source, count(*) FROM products p WHERE {stock_where} "  # noqa: S608
        "GROUP BY 1 ORDER BY 2 DESC",
    )
    shop_groups = []
    if group == "shop":
        shop_groups = [
            ShopGroupCount(
                value=f"{src}:{sid}",
                source=src,
                shop_id=sid,
                name=nm,
                count=n,
                not_found=nf,
                unknown=uk,
                in_stock=st,
            )  # fmt: skip
            for src, sid, nm, n, nf, uk, st in _rows(
                "SELECT p.source, p.shop_id, max(p.product->'shop'->>'name'), count(*), "  # noqa: S608
                "count(*) FILTER (WHERE p.product->>'measurements_status' = 'not_found'), "
                "count(*) FILTER (WHERE coalesce(p.product->>'measurements_status', 'unknown') "
                "= 'unknown'), count(*) FILTER (WHERE p.in_stock) "
                f"FROM products p WHERE {w} GROUP BY 1, 2 ORDER BY 4 DESC, 1, 2",
                args,
            )
        ]
    total = rows[0][-1] if rows else 0
    keys = list(DebugNoMeasureItem.model_fields)
    return DebugNoMeasureItems(
        total=total,
        page=page,
        pages=max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE),
        statuses=[Count(value=v, count=n) for v, n in statuses],
        categories=[Count(value=v, count=n) for v, n in cats],
        sources=[Count(value=v, count=n) for v, n in sources],
        shops=[ShopCount(value=v, name=nm, count=n) for v, nm, n in shops],
        shop_groups=shop_groups,
        items=[DebugNoMeasureItem(**dict(zip(keys, r[:-1], strict=True))) for r in rows],
    )


# ================================================================= 不要ブランド
# 2026-12-19 ユーザー要望: 不要ブランドを DB に持ち、画面から登録・解除する。収集の対象外にする
# （Yahoo!・Shopify は保存しない、カラーミーは保存済みの商品を取り直さない。collection/）
class DebugBrand(BaseModel):
    name: str
    auto: bool  # 自動で追加したブランド（人の登録ではない）
    published: int  # 掲載（products にある）
    shown: int  # 掲載かつ在庫あり（画面に出る）
    shops: int  # 掲載している店の数


class DebugBrands(BaseModel):
    total: int
    page: int
    pages: int
    items: list[DebugBrand]


@router.get("/brands", response_model=DebugBrands)
def debug_brands(
    q: str | None = Query(None, max_length=100),
    page: int = Query(1, ge=1, le=1000),
) -> DebugBrands:
    """マスタのブランド（不要ブランドは除く）と掲載数。多い順。q は名前・別名の部分一致。"""
    from app.brand_master import load_brands
    from app.masters import brand_key

    counts = {
        r[0]: r[1:]
        for r in _rows(
            "SELECT master_brand, count(*), count(*) FILTER (WHERE in_stock IS TRUE), "
            "count(DISTINCT shop_id) FROM products WHERE master_brand IS NOT NULL GROUP BY 1"
        )
    }
    key = brand_key(q) if q else ""
    items = [
        DebugBrand(name=b["name"], auto=bool(b.get("auto")), published=c[0], shown=c[1], shops=c[2])
        for b in load_brands()
        if not key or any(key in brand_key(a) for a in [b["name"], *(b.get("aliases") or [])])
        for c in [counts.get(b["name"], (0, 0, 0))]
    ]
    items.sort(key=lambda x: (-x.shown, -x.published, x.name))
    pages = max(1, -(-len(items) // PAGE_SIZE))
    page = min(page, pages)
    return DebugBrands(
        total=len(items),
        page=page,
        pages=pages,
        items=items[(page - 1) * PAGE_SIZE : page * PAGE_SIZE],
    )


class UnwantedBrand(BaseModel):
    name: str
    aliases: list[str]
    unwanted: bool  # false = 解除した（記録として残す）
    reason: str  # unneeded（不要）/ not_brand（ブランドではない名前）
    note: str | None
    origin: str  # manual（人の登録）/ auto（自動追加）/ name_only（マスタにない名前。印だけ）
    source: str | None  # yaml（以前の設定ファイルから取り込み）/ screen（画面）/ cli など
    removed: int  # 画面で登録したときに外した掲載中の商品の数
    hidden: int  # いま非掲載（理由 hidden_brand）の商品のうち、ブランド名が当たるもの
    updated_at: datetime


@router.get("/unwanted-brands", response_model=list[UnwantedBrand])
def debug_unwanted_brands() -> list[UnwantedBrand]:
    from app.main import _db_call, get_service
    from app.masters import brand_key

    rows = _db_call(lambda: get_service().repo.unwanted_brand_rows())
    hidden: dict[str, int] = {}
    for brand, n in _rows(
        "SELECT r.brand_name, count(*) FROM product_processing pp JOIN raw_products r "
        "ON r.provider = pp.source AND r.product_id = pp.source_product_id "
        "WHERE pp.publish IS FALSE AND pp.publish_reason = 'hidden_brand' GROUP BY 1"
    ):
        k = brand_key(brand)
        hidden[k] = hidden.get(k, 0) + n
    out = []
    for r in rows:
        keys = {k for a in [r["name"], *r["aliases"]] if (k := brand_key(a))}
        out.append(UnwantedBrand(**r, hidden=sum(hidden.get(k, 0) for k in keys)))
    return out


class UnwantedBrandIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    reason: Literal["unneeded", "not_brand"] = "unneeded"
    note: str | None = Field(None, max_length=200)


class UnwantedBrandResult(BaseModel):
    name: str  # 登録した名前（マスタにあれば正式名）
    removed: int  # 掲載から外した商品の数


def _after_change() -> None:
    """登録・解除のあと、ブランドの一覧・集計をすぐ読み直す。"""
    from app.brand_master import clear_unwanted_cache
    from app.main import clear_summary_cache

    clear_unwanted_cache()
    clear_summary_cache()


@router.post("/unwanted-brands", response_model=UnwantedBrandResult)
def debug_add_unwanted_brand(body: UnwantedBrandIn) -> UnwantedBrandResult:
    """不要ブランドに登録する。マスタの名前・別名に当たれば正式名と別名で登録する。"""
    from app.main import _db_call, get_service
    from app.masters import brand_key

    text = body.name.strip()
    if not brand_key(text):
        raise HTTPException(422, "ブランド名を入れてください")
    note = (body.note or "").strip() or None
    name, removed = _db_call(lambda: get_service().repo.add_unwanted_brand(text, body.reason, note))
    _after_change()
    return UnwantedBrandResult(name=name, removed=removed)


@router.delete("/unwanted-brands/{name:path}")
def debug_remove_unwanted_brand(name: str) -> dict[str, bool]:
    """不要ブランドを解除する。商品が画面に戻るのは次の加工（collection process）のあと。"""
    from app.main import _db_call, get_service

    if not _db_call(lambda: get_service().repo.remove_unwanted_brand(name)):
        raise HTTPException(404, "登録されていません")
    _after_change()
    return {"ok": True}


# ================================================================= ブランドの候補
# 2026-12-19: ブランドが空で載らない商品（not_master_brand）の商品名から、
# ブランド名らしい書き方を拾う
# （app/brand_candidates.py）。人が確かめて、マスタに足すか「ブランドではない」にする
class BrandCandidate(BaseModel):
    name: str
    aliases: list[str]  # 読み（カナ）の候補
    items: int  # 載っていない商品の数
    shops: list[str]  # 多い順に4店まで
    shop_count: int
    pattern: str  # bracket / paren / kana / slash
    examples: list[str]  # 商品名の例（3件まで）


class BrandCandidates(BaseModel):
    total: int
    items_total: int  # 候補に当たる商品の数（全候補）
    page: int
    pages: int
    items: list[BrandCandidate]


def _known_brand_keys() -> set[str]:
    from app.brand_candidates import known_keys
    from app.brand_master import rows

    return known_keys(rows())


@router.get("/brand-candidates", response_model=BrandCandidates)
def debug_brand_candidates(
    q: str | None = Query(None, max_length=100),
    page: int = Query(1, ge=1, le=1000),
) -> BrandCandidates:
    """載っていない商品（ブランドが空）の商品名から拾ったブランドの候補。商品の多い順。"""
    from app.brand_candidates import SOURCE_SQL, candidates
    from app.masters import brand_key

    names = _rows(SOURCE_SQL)
    found = candidates(names, _known_brand_keys())
    if q and (key := brand_key(q)):
        found = [c for c in found if any(key in brand_key(a) for a in [c["name"], *c["aliases"]])]
    pages = max(1, -(-len(found) // PAGE_SIZE))
    page = min(page, pages)
    return BrandCandidates(
        total=len(found),
        items_total=sum(c["items"] for c in found),
        page=page,
        pages=pages,
        items=[BrandCandidate(**c) for c in found[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]],
    )


class BrandAddIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    aliases: list[str] = Field(default_factory=list, max_length=10)


@router.post("/brands", response_model=dict)
def debug_add_brand(body: BrandAddIn) -> dict[str, object]:
    """ブランドをマスタに足す（人の登録。origin = manual・source = screen）。

    すでにある名前・別名なら足さない（409）。商品が画面に出るのは次の加工
    （python -m collection process。ルールの版が変わるので全件）のあと。
    """
    from app import brand_master
    from app.catalog import brand_slug
    from app.main import _db_call, clear_summary_cache, get_service
    from app.masters import brand_key

    name = " ".join(body.name.split())
    aliases = [
        a for a in dict.fromkeys(" ".join(x.split()) for x in body.aliases) if a and a != name
    ]
    if not brand_key(name):
        raise HTTPException(422, "ブランド名を入れてください")
    keys = _known_brand_keys()
    if hit := [a for a in [name, *aliases] if brand_key(a) in keys]:
        raise HTTPException(409, f"「{hit[0]}」はもうマスタ（または不要ブランド）にあります")
    if any(brand_slug(b["name"]) == brand_slug(name) for b in brand_master.rows()):
        raise HTTPException(409, "ブランドページの URL がほかのブランドと同じになります")

    def run() -> None:
        with get_service().repo.connect() as conn, conn.transaction():
            row = {"name": name, "aliases": aliases, "origin": "manual", "source": "screen"}
            brand_master.upsert(conn, row, actor="screen", action="add")
            brand_master.snapshot(conn, brand_master.snapshot_dir())

    _db_call(run)
    brand_master.invalidate()
    clear_summary_cache()
    return {"name": name, "aliases": aliases}
