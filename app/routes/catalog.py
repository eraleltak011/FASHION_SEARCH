"""ブランド・ショップ・HOME の API（/api/brands・/api/shops・/api/home）。"""

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi import Path as PathParam
from pydantic import BaseModel

from app.brand_readings import readings
from app.catalog import brand_master, brand_slug, shop_master, similar_brands
from app.category_master import get_master
from app.models.product import Product
from app.storage.repository import product_key
from app.web_common import GroupSummary, _cached, _exclusions, clear_summary_cache, get_service  # noqa: F401
from app.web_common import db_call as _db_call

ROOT = Path(__file__).resolve().parent.parent.parent
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
logger = logging.getLogger(__name__)
router = APIRouter()


# ---------------------------------------------------------------- ブランド・ショップ・HOME
class BrandSummary(BaseModel):
    name: str
    slug: str
    aliases: list[str] = []
    tags: list[str] = []
    priority: str = "normal"
    count: int = 0  # 保存済みの商品数
    sale_count: int = 0  # 値引き中（価格の根拠あり・期間内）の商品数
    shop_count: int = 0
    cover: str | None = None  # 代表画像（保存済みの商品画像URL）
    description: str | None = None  # マスタに登録された紹介文（未登録は None。自動生成しない）
    feature: str | None = None  # マスタに登録された特徴メモ


class ShopLink(BaseModel):
    seller_id: str
    name: str
    count: int


class BrandDetail(BrandSummary):
    shops: list[ShopLink] = []
    similar: list[BrandSummary] = []


class ShopSummary(BaseModel):
    seller_id: str
    name: str
    registered: bool  # 店舗マスタ（config/shops.yaml）にあるか
    url: str | None = None
    count: int = 0
    brand_count: int = 0
    sale_count: int = 0
    top_brands: list[str] = []
    description: str | None = None  # マスタに登録された紹介文（未登録は None）
    focus: str | None = None  # マスタに登録された特徴メモ


class BrandCount(BaseModel):
    name: str
    slug: str
    count: int


class ShopDetail(ShopSummary):
    brands: list[BrandCount] = []


# ---- 集計の短い間のキャッシュ（全員共通の集計だけ）
# データが変わるのは収集のときだけなので、数分古くてよい。
# 検索結果（非表示ブランドで人ごとに変わる）は入れない。テストは conftest で毎回空にする。
def _brand_summaries() -> tuple[list[BrandSummary], dict[str, dict]]:
    out, stats = _cached("brands", _brand_summaries_uncached)
    return [b.model_copy() for b in out], stats


def _brand_summaries_uncached() -> tuple[list[BrandSummary], dict[str, dict]]:
    master = brand_master()
    repo = _db_call(lambda: get_service().repo)
    stats = _db_call(repo.brand_stats)
    out = []
    for b in master["brands"]:
        st = stats.get(b["name"], {})
        out.append(
            BrandSummary(
                name=b["name"], slug=b["slug"], aliases=b["aliases"],
                tags=[b["group"]] if b["group"] else [],
                priority=b["priority"], count=st.get("count", 0),
                sale_count=st.get("sale_count", 0),
                shop_count=len(st.get("shops", [])), cover=st.get("cover"),
                description=b["description"], feature=b["feature"],
            )
        )  # fmt: skip
    return out, stats


@router.get("/api/brands", response_model=list[BrandSummary])
def api_brands() -> list[BrandSummary]:
    """ブランドマスタと保存データの件数（Yahoo! API は呼ばない）。"""
    return _brand_summaries()[0]


@router.get("/api/brand-aliases")
def api_brand_aliases() -> dict[str, list[str]]:
    """商品のあるブランドの別名（カードの商品名から、ブランド名とその読みを省くのに使う）。

    マスタの別名に、商品名でブランド名のすぐあとに続く読み（app/brand_readings.py）を足す。
    """
    return _cached("brand_aliases", _brand_aliases_uncached)


def _brand_aliases_uncached() -> dict[str, list[str]]:
    repo = _db_call(lambda: get_service().repo)
    found = readings(_db_call(repo.brand_name_rows))
    out = {}
    for b in _brand_summaries()[0]:
        names = list(dict.fromkeys([*b.aliases, *found.get(b.name, [])]))
        if b.count and names:
            out[b.name] = names
    return out


@router.get("/api/brands/{slug}", response_model=BrandDetail)
def api_brand(slug: str = PathParam(max_length=200)) -> BrandDetail:
    brands, stats = _brand_summaries()
    me = next((b for b in brands if b.slug == slug), None)
    if me is None:
        raise HTTPException(404, "ブランドが見つかりません")
    repo = _db_call(lambda: get_service().repo)
    shops = _shop_stats()
    shop_counts = _db_call(repo.brand_shop_counts, me.name)
    registered = {x["seller_id"]: x["name"] for x in shop_master()}
    names = {b.name: b for b in brands}
    similar = similar_brands(
        me.name,
        {b.name: b.tags for b in brands},
        {n: set(st.get("shops", [])) for n, st in stats.items()},
    )
    return BrandDetail(
        **me.model_dump(),
        shops=[
            ShopLink(
                seller_id=sid,
                name=registered.get(sid) or (shops.get(sid) or {}).get("name") or sid,
                count=n,
            )
            for sid, n in shop_counts
        ],
        similar=[names[n] for n in similar if n in names and names[n].count],
    )


def _shop_summaries() -> list[ShopSummary]:
    return [s.model_copy() for s in _cached("shops", _shop_summaries_uncached)]


def _shop_stats() -> dict[str, dict]:
    """店ごとの集計（全件を数えるので約2秒かかる。ブランド・ショップのページでも同じものを使う）。"""
    return _cached("shop_stats", lambda: _db_call(lambda: get_service().repo.shop_stats()))


def _shop_summaries_uncached() -> list[ShopSummary]:
    stats = _shop_stats()
    registered = {s["seller_id"]: s for s in shop_master()}
    out = []
    for sid in [*registered, *sorted(set(stats) - set(registered))]:
        st, reg = stats.get(sid, {}), registered.get(sid)
        out.append(
            ShopSummary(
                seller_id=sid, name=(reg or {}).get("name") or st.get("name") or sid,
                registered=reg is not None, url=st.get("url"), count=st.get("count", 0),
                brand_count=st.get("brand_count", 0), sale_count=st.get("sale_count", 0),
                top_brands=[b["name"] for b in st.get("brands", [])[:5]],
                description=(reg or {}).get("description"), focus=(reg or {}).get("focus"),
            )
        )  # fmt: skip
    return out


@router.get("/api/shops", response_model=list[ShopSummary])
def api_shops() -> list[ShopSummary]:
    """店舗マスタの店舗と、保存データに出てくる店舗（Yahoo! API は呼ばない）。"""
    return _shop_summaries()


@router.get("/api/shops/{seller_id}", response_model=ShopDetail)
def api_shop(seller_id: str = PathParam(max_length=64, pattern=r"^[a-z0-9\-]+$")) -> ShopDetail:
    me = next((s for s in _shop_summaries() if s.seller_id == seller_id), None)
    if me is None:
        raise HTTPException(404, "ショップが見つかりません")
    stats = _shop_stats().get(seller_id, {})
    return ShopDetail(
        **me.model_dump(),
        brands=[
            BrandCount(name=b["name"], slug=brand_slug(b["name"]), count=b["count"])
            for b in stats.get("brands", [])
        ],
    )


class CategoryTile(BaseModel):
    id: str
    name: str
    count: int
    cover: str | None = None
    covers: list[str] = []  # 代表画像の候補（cover が読めなかったときに順に使う）


class HomeData(BaseModel):
    new_items: list[Product]
    sale_items: list[Product]
    categories: list[CategoryTile]
    tags: dict[str, str]  # タグID → 表示名
    # 件数のあるブランド（優先度・件数順）。HOME に出すもの（画像のある上位とタグごとの上位）だけ
    brands: list[BrandSummary]
    shops: list[ShopSummary]  # 件数のある店舗（件数順）。HOME に出す上位だけ
    brand_total: int = 0  # 件数のあるブランドの数
    shop_total: int = 0  # 件数のある店舗の数
    item_total: int = 0  # ブランドの件数の合計
    latest_fetched_at: datetime | None
    # 新着・セールの商品の同じ商品のまとめ（「取得元:ID」→ 出品数・在庫のカラーパレット）
    groups: dict[str, GroupSummary] = {}


HOME_ITEMS = 12  # HOME の新着・セールに並べる数
HOME_PER_BRAND = 2  # 1つのブランドから並べる数の上限（1店の入荷で埋まらないように）
HOME_BRANDS = 12  # 注目のブランド（画像のあるブランドの上位）
HOME_TAG_BRANDS = 8  # スタイル（タグ）ごとに並べるブランド
HOME_SHOPS = 6  # ショップから探す


def _varied(products: list[Product], limit: int = HOME_ITEMS) -> list[Product]:
    """新しい順（セールは割引率順）を保ったまま、同じブランドは HOME_PER_BRAND 件までにして選ぶ。

    足りないときは、上限で外したものを元の順で足す。
    """
    picked: list[Product] = []
    rest: list[Product] = []
    per: dict[str, int] = {}
    for p in products:
        key = p.master_brand or p.brand or ""
        if len(picked) < limit and per.get(key, 0) < HOME_PER_BRAND:
            per[key] = per.get(key, 0) + 1
            picked.append(p)
        else:
            rest.append(p)
    return picked + rest[: limit - len(picked)]


@router.get("/api/home", response_model=HomeData)
def api_home(
    exclude_brand: Annotated[
        list[str] | None, Query(description="除くブランド（非表示ブランド）")
    ] = None,
) -> HomeData:
    """HOME に必要なものを1回で返す（DB だけ。Yahoo! API は呼ばない）。"""
    repo = _db_call(lambda: get_service().repo)
    base = {
        "condition": "new", "in_stock": True, "gender": "men", "grouped": True,
        "exclude_brands": _exclusions(exclude_brand),
    }  # fmt: skip
    # 新着・セール（人ごと）と、共通の集計（キャッシュ）を並べて読む
    with ThreadPoolExecutor(max_workers=4) as pool:
        # 多めに取り、同じブランドが続かないように選ぶ（_varied）
        f_new = pool.submit(repo.search_products, **base, limit=HOME_ITEMS * 8)
        f_sale = pool.submit(
            repo.search_products, **base, sale="price", sort="-discount", limit=HOME_ITEMS * 8
        )
        f_counts = pool.submit(_cached, "category_counts:", repo.category_counts)
        f_covers = pool.submit(_cached, "category_covers:list", repo.category_covers)
        f_brands = pool.submit(_brand_summaries)
        f_shops = pool.submit(_shop_summaries)
        new, sale = _db_call(f_new.result), _db_call(f_sale.result)
        counts, covers = _db_call(f_counts.result), _db_call(f_covers.result)
        brand_list, shop_list = f_brands.result()[0], f_shops.result()
    rank = {"top": 0, "pick": 1, "normal": 2}
    brands = sorted(
        (b for b in brand_list if b.count),
        key=lambda b: (rank.get(b.priority, 2), -b.count),
    )
    shops = sorted((s for s in shop_list if s.count), key=lambda s: -s.count)
    # HOME に出すブランドだけ送る（全ブランドを送ると 500KB 近くになる）:
    # 画像のある上位（注目のブランド）と、タグごとの上位（スタイルから探す）
    tags = brand_master()["groups"]
    keep = {b.name for b in [b for b in brands if b.cover][:HOME_BRANDS]}
    for tag in tags:
        keep |= {b.name for b in [b for b in brands if tag in b.tags][:HOME_TAG_BRANDS]}
    new_items, sale_items = _varied(new.products), _varied(sale.products)
    shown = {product_key(p.source, p.source_product_id) for p in new_items + sale_items}
    return HomeData(
        new_items=new_items,
        sale_items=sale_items,
        categories=[
            CategoryTile(
                id=g["id"],
                name=g["name"],
                count=counts.get(g["id"], 0),
                cover=(covers.get(g["id"]) or [None])[0],
                covers=covers.get(g["id"], []),
            )
            for g in get_master().tree()
            if counts.get(g["id"])
        ],
        tags=tags,
        brands=[b for b in brands if b.name in keep],
        shops=shops[:HOME_SHOPS],
        brand_total=len(brands),
        shop_total=len(shops),
        item_total=sum(b.count for b in brands),
        latest_fetched_at=new.latest,
        groups={
            k: GroupSummary(**v) for k, v in {**new.groups, **sale.groups}.items() if k in shown
        },
    )
