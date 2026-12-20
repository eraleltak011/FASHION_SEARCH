"""検索の API（/api/options・/api/categories・/api/search・/api/narrow/facets）。"""

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from app.brand_master import load_brands
from app.catalog import brand_master, brand_slug
from app.category_master import get_master
from app.colors import load_colors
from app.config import MissingCredentialsError
from app.config_files import config_yaml
from app.fabric_features import feature_labels
from app.material_label import blend_labels
from app.models.product import Product
from app.origin import OTHER as ORIGIN_OTHER
from app.origin import load_origins
from app.routes.catalog import _brand_summaries, _shop_summaries
from app.silhouette import SILHOUETTES
from app.variants import normalize_size, sort_sizes
from app.web_common import GroupSummary, _cached, _exclusions, get_service  # noqa: F401
from app.web_common import db_call as _db_call

ROOT = Path(__file__).resolve().parent.parent.parent
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
logger = logging.getLogger(__name__)
router = APIRouter()


class BrandOption(BaseModel):
    name: str  # マスタの正式名。画面ではこれをブランド共通IDとして使う
    slug: str = ""  # ブランドページの URL（/brands/{slug}）
    aliases: list[str] = []  # 英語・日本語の別名（ブランド検索用）
    brand_ids: list[int]
    group: str | None = None
    tags: list[str] = []
    priority: str = "normal"
    count: int = 0  # DB に保存済みの商品数


class ShopOption(BaseModel):
    name: str
    seller_id: str
    platform: str = "yahoo"  # yahoo / colorme / shopify（検索画面で分けて並べる）
    count: int | None = None  # 掲載中の商品数（取れたときだけ）


class ColorOption(BaseModel):
    id: str  # URL・API の color_family の値（black）
    name: str  # 保存している系統名（黒）
    label: str  # 画面の表示名（ブラック）
    swatch: str  # 色見本（CSS の背景）


class OriginOption(BaseModel):
    id: str  # URL・API の origin の値（japan / other）
    label: str  # 画面の表示名（日本 / その他）


class Options(BaseModel):
    groups: dict[str, str]
    brands: list[BrandOption]
    shops: list[ShopOption]
    colors: list[ColorOption] = []  # 色の系統（config/color_families.yaml）
    origins: list[OriginOption] = []  # 生産国（config/origin.yaml の facet の国 ＋ その他）
    # 在庫のあるサイズの候補（掲載中の商品で多いもの。サイズ順）
    # {最上位カテゴリ: [サイズ]}、"" は全体
    stock_sizes: dict[str, list[str]] = {}


# 在庫のあるサイズの候補の数（カテゴリごと。多い順に取ってからサイズ順に並べる）
STOCK_SIZE_OPTIONS = 24


def stock_size_options() -> dict[str, list[str]]:
    tops = [d["id"] for d in get_master().tree()]
    counts = _cached("stock_size_counts", lambda: get_service().repo.stock_size_counts(tops))
    return {
        c: sort_sizes(size for size, _ in rows[:STOCK_SIZE_OPTIONS]) for c, rows in counts.items()
    }


def origin_options() -> list[OriginOption]:
    facets = [OriginOption(id=c.id, label=c.label) for c in load_origins().facets()]
    return [*facets, OriginOption(id=ORIGIN_OTHER, label="その他")]


def _shop_options(registered: list[dict], rows: list) -> list[ShopOption]:
    """検索の店の選択肢: 登録済みの Yahoo! ストア（設定順）＋ 商品が掲載中のほかの店
    （カラーミーの店・登録外のストア）を商品数の多い順に。"""
    out = [
        ShopOption(name=s["name"], seller_id=s["yahoo_seller_id"])
        for s in registered
        if s.get("yahoo_seller_id")
    ]
    have = {o.seller_id for o in out}
    counts = {r.seller_id: r.count for r in rows}
    for o in out:
        o.count = counts.get(o.seller_id)
    for r in sorted(rows, key=lambda r: (-(r.count or 0), r.name)):
        if r.seller_id in have or not r.count:
            continue
        platform = {"cm-": "colorme", "sp-": "shopify"}.get(r.seller_id[:3], "yahoo")
        out.append(ShopOption(name=r.name, seller_id=r.seller_id, platform=platform, count=r.count))
    return out


@router.get("/api/options", response_model=Options)
def options() -> Options:
    """画面の選択肢。APIで確認済みのブランドID・ストアIDだけを返す。"""
    brands_doc = {"brands": load_brands()}  # ブランドマスタ（DB。人の登録 ＋ 自動追加）
    shops = config_yaml("shops.yaml").get("shops") or []
    try:
        repo = get_service().repo
        # 保存済みの商品があるブランド（選択肢に出す）。全件を数えるのでキャッシュする
        counts = _cached("master_brand_counts", repo.master_brand_counts)
        # 表示する件数は、検索の既定（新品・在庫あり・同じ商品は1件）と同じ数え方
        listed = {b.name: b.count for b in _brand_summaries()[0]}
        stock_sizes = stock_size_options()
        shop_rows = _shop_summaries()
    except Exception:  # noqa: BLE001  DB が無くても選択肢は返す
        counts = {}
        listed = {}
        stock_sizes = {}
        shop_rows = []
    return Options(
        groups=brand_master()["groups"],  # タグID → 表示名（HOME の tags と同じ）
        brands=[
            BrandOption(
                name=b["name"],
                slug=brand_slug(b["name"]),
                aliases=[a for a in b.get("aliases") or [] if a != b["name"]],
                brand_ids=b["yahoo_brand_ids"],
                group=b.get("group"),
                tags=[b["group"]] if b.get("group") else [],
                priority=b.get("priority", "normal"),
                count=listed.get(b["name"], 0),
            )
            # ID のないブランドも、保存済みの商品があれば選べる（正式名 master_brand で絞り込む）
            for b in brands_doc["brands"]
            if b.get("yahoo_brand_ids") or counts.get(b["name"])
        ],
        shops=_shop_options(shops, shop_rows),
        colors=[
            ColorOption(id=f.id, name=f.name, label=f.label, swatch=f.swatch)
            for f in load_colors().families
        ],
        origins=origin_options(),
        stock_sizes=stock_sizes,
    )


class CategoryOption(BaseModel):
    id: str
    name: str
    count: int | None = None  # DB に保存済みの商品のうち、このカテゴリに入る数
    children: list["CategoryOption"] = []


@router.get("/api/categories", response_model=list[CategoryOption])
def categories(
    gender: Annotated[
        Literal["men", "women"] | None,
        Query(description="件数を数える性別（検索と同じ。ユニセックス・性別不明は両方に入る）"),
    ] = None,
) -> list[CategoryOption]:
    """独自カテゴリマスタの階層（config/category_master.yaml）。API は呼ばない。

    件数は検索画面の既定（新品・在庫あり・同じ商品をまとめる）と同じ数え方。性別を選んでいる
    検索画面では gender を付けて、選択肢の件数と検索結果の件数をそろえる。
    """
    try:
        repo = get_service().repo
        counts = _cached(f"category_counts:{gender or ''}", lambda: repo.category_counts(gender))
    except Exception:  # noqa: BLE001  DB が無くてもカテゴリ一覧は返す
        counts = {}

    def conv(d: dict) -> CategoryOption:
        return CategoryOption(
            id=d["id"],
            name=d["name"],
            count=counts.get(d["id"], 0),
            children=[conv(c) for c in d["children"]],
        )

    return [conv(d) for d in get_master().tree()]


class VerdictCounts(BaseModel):
    match: int  # 抽出情報の条件に一致した件数
    unknown: int  # 情報がなく判定できなかった件数（不一致は数えない）


class SearchResponse(BaseModel):
    total: int  # verdict で選んだ一覧の件数（grouped のときはグループ数）
    start: int
    returned: int
    verdict: Literal["match", "unknown"]
    counts: VerdictCounts
    latest_fetched_at: datetime | None  # 条件に合う商品のうち、最も新しい取得時刻
    products: list[Product]
    groups: dict[str, GroupSummary] = {}  # 「取得元:ID」→ 同じ商品のまとめ
    matched_sizes: dict[str, list[str]] = {}  # 「取得元:ID」→ 実寸条件に合ったサイズ
    # 「取得元:ID」→ 条件（在庫サイズ・色・実寸）をすべて満たす在庫ありのサイズ（カードの強調）。
    # 色×サイズの在庫と突き合わせられない商品は入らない
    hit_sizes: dict[str, list[str]] = {}


# 実寸の検索パラメータ名 → Measurement の項目（<名前>_min / <名前>_max で範囲を指定）
MEASURE_PARAMS = {
    "waist": "waist_cm", "rise": "rise_cm", "inseam": "inseam_cm", "thigh": "thigh_width_cm",
    "hem": "hem_width_cm", "length": "length_cm", "chest": "chest_width_cm",
    "shoulder": "shoulder_cm", "sleeve": "sleeve_cm",
}  # fmt: skip


def _measure_ranges(request: Request) -> dict[str, tuple[float | None, float | None]]:
    out: dict[str, tuple[float | None, float | None]] = {}
    for name, field in MEASURE_PARAMS.items():
        bounds: list[float | None] = []
        for suffix in ("_min", "_max"):
            raw = request.query_params.get(name + suffix)
            if raw in (None, ""):
                bounds.append(None)
                continue
            try:
                value = float(raw)
            except ValueError:
                raise HTTPException(400, f"{name}{suffix} は数値で指定してください") from None
            if not 0 <= value <= 1000:
                raise HTTPException(400, f"{name}{suffix} は 0〜1000 で指定してください")
            bounds.append(value)
        if bounds[0] is not None or bounds[1] is not None:
            out[field] = (bounds[0], bounds[1])
    return out


def _parse_ids(raw: str | None, name: str = "brand_ids", limit: int = 200) -> tuple[int, ...]:
    if not raw:
        return ()
    try:
        ids = tuple(sorted({int(x) for x in raw.split(",") if x.strip()}))
    except ValueError:
        raise HTTPException(400, f"{name} はカンマ区切りの数値で指定してください") from None
    if len(ids) > limit:
        raise HTTPException(400, f"{name} は{limit}個までです")
    return ids


def _exclude_values(
    values: list[str] | None, name: str, pattern: str = r"[A-Za-z0-9_\-]{1,64}"
) -> list[str]:
    """消して探す（/narrow）の除外（素材・生地・カテゴリ・ショップ）。形の違う値・多すぎは 400。"""
    out = list(dict.fromkeys(v for v in values or [] if v))
    if len(out) > 200:
        raise HTTPException(400, f"{name} は200個までです")
    for v in out:
        if not re.fullmatch(pattern, v):
            raise HTTPException(400, f"{name} の値が正しくありません: {v[:20]}")
    return out


def _exclude_blends(values: list[str] | None) -> list[str]:
    out = list(dict.fromkeys(v for v in values or [] if v))
    allowed = {*blend_labels(), *feature_labels()}
    for v in out:
        if v not in allowed:
            raise HTTPException(400, f"不明な特徴です: {v[:20]}")
    return out


def _exclude_categories(values: list[str] | None) -> list[str]:
    out = _exclude_values(values, "exclude_category", r"[a-z0-9_]{1,40}")
    for c in out:
        if c not in get_master().nodes:
            raise HTTPException(400, f"不明なカテゴリです: {c}")
    return out


def _color_family_names(ids: list[str] | None, name: str) -> list[str]:
    """色の系統 ID（black など）を保存している名前（黒 など）にする。知らない ID は 400。"""
    by_id = load_colors().by_id()
    out = []
    for cid in dict.fromkeys(ids or []):
        if cid not in by_id:
            raise HTTPException(400, f"{name}: 不明な色の系統です: {cid[:20]}")
        out.append(by_id[cid].name)
    return out


def _stock_size_values(values: list[str] | None) -> list[str]:
    """在庫のあるサイズ（保存のときと同じ正規化。「ｍ」→「M」）。"""
    out = list(
        dict.fromkeys(
            (n[0] if (n := normalize_size(v)) else v.strip())
            for raw in values or []
            for v in raw.split(",")
            if v.strip()
        )
    )
    if len(out) > 30 or any(len(v) > 20 for v in out):
        raise HTTPException(400, "stock_size は20文字以内・30個までです")
    return out


ExcludeParam = Annotated[list[str] | None, Query(max_length=200)]


@router.get("/api/search", response_model=SearchResponse)
def api_search(
    request: Request,
    q: str | None = Query(default=None, max_length=100),
    brand_ids: str | None = Query(default=None, max_length=2000, description="例: 12162,41846"),
    brand: Annotated[
        list[str] | None, Query(max_length=200, description="マスタのブランド正式名（複数可）")
    ] = None,
    category: Annotated[
        list[str] | None,
        Query(description="独自カテゴリID（複数可。どれかに当たる商品）"),
    ] = None,
    gender: Literal["men", "women"] | None = None,
    # パンツの丈。shorts=ショーツ（ショートパンツ。股下30cm以下を含む）/ full=それ以外のパンツ
    length: Literal["full", "shorts"] | None = None,
    seller_id: str | None = Query(default=None, max_length=64, pattern=r"^[a-z0-9\-]+$"),
    condition: Literal["new", "used"] | None = None,
    in_stock: bool | None = None,
    price_from: int | None = Query(default=None, ge=0),
    price_to: int | None = Query(default=None, ge=0),
    sort: Literal["new", "+price", "-price", "-discount", "+sale"] = "new",
    brand_tag: Annotated[
        list[str] | None, Query(max_length=40, description="ブランドタグ（そのタグの全ブランド）")
    ] = None,
    brand_unknown: bool = False,
    source: Annotated[
        list[Literal["yahoo", "colorme", "shopify"]] | None,
        Query(description="取得元（複数可。省略はすべて）"),
    ] = None,
    sale: Literal["price", "any"] | None = None,
    sale_kind: Annotated[
        list[Literal["sale", "below_list", "label_only"]] | None,
        Query(
            description=(
                "sale=通常価格から値引き / below_list=定価より安い / label_only=SALE表記のみ"
            )
        ),
    ] = None,
    min_discount: int | None = Query(default=None, ge=1, le=99, description="割引率の下限（%）"),
    material: str | None = Query(default=None, max_length=40),
    blend: Annotated[
        list[str] | None,
        Query(
            max_length=200,
            description="特徴（素材の組み合わせ: 綿100・TC など。カンマ区切り・複数可。どれか）",
        ),
    ] = None,
    fabric: str | None = Query(default=None, max_length=40),
    color: str | None = Query(default=None, max_length=20),
    color_family: Annotated[
        list[str] | None,
        Query(max_length=20, description="色の系統（black / navy など。複数はどれかに当たる）"),
    ] = None,
    silhouette: Annotated[
        list[str] | None,
        Query(
            max_length=60,
            description=(
                "パンツのシルエット（wide / straight / slim / tapered。"
                "カンマ区切り・複数指定可。どれかに当たる商品）"
            ),
        ),
    ] = None,
    silhouette_estimated: bool = Query(
        default=True,
        description="シルエットの推定（裾幅の実寸がなく商品名・わたり幅で決めたもの）を含めるか",
    ),
    origin: Annotated[
        list[str] | None,
        Query(
            max_length=200,
            description=(
                "生産国（japan / china / ... / other。カンマ区切り・複数指定可。"
                "どれかに当たる商品。other は選択肢にない国）"
            ),
        ),
    ] = None,
    stock_size: Annotated[
        list[str] | None,
        Query(
            max_length=200,
            description=(
                "在庫のあるサイズ（正規化したサイズ名: S / M / 2 / 32 / FREE ...。カンマ区切り・"
                "複数指定可。どれかに在庫があれば一致。色×サイズの在庫が取れていない商品は判定不可）"
            ),
        ),
    ] = None,
    verdict: Literal["match", "unknown"] = Query(
        default="match", description="match=条件に一致 / unknown=情報がなく判定できない商品"
    ),
    start: int = Query(default=1, ge=1, le=100_000),
    results: int = Query(default=30, ge=1, le=100),
    grouped: bool = True,
    exclude_brand: Annotated[
        list[str] | None,
        Query(description="除くブランド（正式名。ブラウザの非表示ブランド。500個まで）"),
    ] = None,
    # 消して探す（/narrow）の除外。読み取れていない商品は消さずに残す
    exclude_material: ExcludeParam = None,
    exclude_blend: ExcludeParam = None,
    exclude_fabric: ExcludeParam = None,
    exclude_category: ExcludeParam = None,
    exclude_shop: ExcludeParam = None,
    # 消して探すの「残す」（どれかに当たる商品だけ。素材が読めていない商品は判定不可）
    keep_material: ExcludeParam = None,
    keep_shop: ExcludeParam = None,
    exclude_color_family: ExcludeParam = None,
) -> SearchResponse:
    """保存済みの商品だけを検索する。Yahoo! API は呼ばない。

    実寸は waist_min / waist_max のように <項目>_min / <項目>_max で指定する
    （項目: waist, rise, inseam, thigh, hem, length, chest, shoulder, sleeve）。
    複数指定したときは、同じサイズがすべての条件を満たす商品だけが一致になる。
    """
    measures = _measure_ranges(request)
    categories = list(dict.fromkeys(category or []))
    if len(categories) > 30:
        raise HTTPException(400, "category は30個までです")
    for c in categories:
        if not re.fullmatch(r"[a-z0-9_]{1,40}", c) or c not in get_master().nodes:
            raise HTTPException(400, f"不明なカテゴリです: {c}")
    color_ids = load_colors().by_id()
    families = []
    for cid in dict.fromkeys(color_family or []):
        if cid not in color_ids:
            raise HTTPException(400, f"不明な色の系統です: {cid}")
        families.append(color_ids[cid].name)
    silhouettes = list(
        dict.fromkeys(v.strip() for raw in silhouette or [] for v in raw.split(",") if v.strip())
    )
    for v in silhouettes:
        if v not in SILHOUETTES:
            raise HTTPException(400, f"不明なシルエットです: {v[:20]}")
    origins = list(
        dict.fromkeys(v.strip() for raw in origin or [] for v in raw.split(",") if v.strip())
    )
    blends = list(
        dict.fromkeys(v.strip() for raw in blend or [] for v in raw.split(",") if v.strip())
    )
    allowed_blends = {*blend_labels(), *feature_labels()}
    for v in blends:
        if v not in allowed_blends:
            raise HTTPException(400, f"不明な特徴です: {v[:20]}")
    allowed_origins = {o.id for o in origin_options()}
    for v in origins:
        if v not in allowed_origins:
            raise HTTPException(400, f"不明な生産国です: {v[:20]}")
    # サイズ名は保存のときと同じ正規化をする（「ｍ」「Size 1」→「M」「1」）
    stock_sizes = list(
        dict.fromkeys(
            (n[0] if (n := normalize_size(v)) else v.strip())
            for raw in stock_size or []
            for v in raw.split(",")
            if v.strip()
        )
    )
    if len(stock_sizes) > 30 or any(len(v) > 20 for v in stock_sizes):
        raise HTTPException(400, "stock_size は20文字以内・30個までです")
    terms = [t for t in (q or "").split() if t][:5]
    ids = list(_parse_ids(brand_ids))
    try:
        result = get_service().repo.search_products(
            terms=terms,
            brand_ids=ids,
            brands=[b[:80] for b in brand or [] if b][:200],
            brand_tags=[t[:40] for t in brand_tag or [] if t][:20],
            brand_unknown=brand_unknown,
            sources=list(dict.fromkeys(source or [])),
            sale=sale,
            sale_kinds=list(dict.fromkeys(sale_kind or [])),
            min_discount=min_discount,
            material=material,
            blend=blends,
            fabric=fabric,
            color=color,
            color_families=families,
            silhouettes=silhouettes,
            silhouette_estimated=silhouette_estimated,
            origins=origins,
            stock_sizes=stock_sizes,
            measures=measures,
            verdict=verdict,
            shop_id=seller_id,
            category=categories,
            length=length,
            gender=gender,
            condition=condition,
            in_stock=in_stock,
            price_from=price_from,
            price_to=price_to,
            sort=sort,
            offset=start - 1,
            limit=results,
            grouped=grouped,
            exclude_brands=_exclusions(exclude_brand),
            exclude_materials=_exclude_values(exclude_material, "exclude_material"),
            exclude_blends=_exclude_blends(exclude_blend),
            exclude_fabrics=_exclude_values(exclude_fabric, "exclude_fabric"),
            exclude_categories=_exclude_categories(exclude_category),
            exclude_shops=_exclude_values(exclude_shop, "exclude_shop"),
            keep_materials=_exclude_values(keep_material, "keep_material"),
            keep_shops=_exclude_values(keep_shop, "keep_shop"),
            exclude_color_families=_color_family_names(
                exclude_color_family, "exclude_color_family"
            ),
        )
    except (psycopg.Error, MissingCredentialsError) as e:
        logger.warning("database error: %s", type(e).__name__)
        raise HTTPException(
            503, "DBに接続できません（docker compose ps で db の状態を確認）"
        ) from None
    return SearchResponse(
        total=result.total,
        start=start,
        returned=len(result.products),
        verdict=verdict,
        counts=VerdictCounts(**result.counts),
        latest_fetched_at=result.latest,
        products=result.products,
        groups={k: GroupSummary(**v) for k, v in result.groups.items()},
        matched_sizes=result.matched_sizes,
        hit_sizes=result.hit_sizes,
    )


class FacetItem(BaseModel):
    value: str  # 除外に使う値（ブランド名・カテゴリID・素材ID・特徴の名前・ショップID）
    label: str | None = None  # 表示名（ショップ名だけ。ほかは画面の表で引く）
    count: int  # 条件に一致する商品の数（同じ商品はまとめて1つ）


class FacetsResponse(BaseModel):
    total: int
    facets: dict[str, list[FacetItem]]


@router.get("/api/narrow/facets", response_model=FacetsResponse)
def api_narrow_facets(
    q: str | None = Query(default=None, max_length=100),
    category: Annotated[list[str] | None, Query()] = None,
    gender: Literal["men", "women"] | None = None,
    condition: Literal["new", "used"] | None = None,
    price_from: int | None = Query(default=None, ge=0),
    price_to: int | None = Query(default=None, ge=0),
    limit: int = Query(default=30, ge=1, le=60),
    exclude_brand: Annotated[list[str] | None, Query()] = None,
    exclude_material: ExcludeParam = None,
    exclude_blend: ExcludeParam = None,
    exclude_fabric: ExcludeParam = None,
    exclude_category: ExcludeParam = None,
    exclude_shop: ExcludeParam = None,
    brand: Annotated[list[str] | None, Query(max_length=200)] = None,
    blend: ExcludeParam = None,
    keep_material: ExcludeParam = None,
    keep_shop: ExcludeParam = None,
    stock_size: ExcludeParam = None,
    color_family: ExcludeParam = None,
    exclude_color_family: ExcludeParam = None,
) -> FacetsResponse:
    """消して探す: 条件に一致する商品を、ブランド・アイテム・素材・特徴・店・サイズ・色で数える。

    件数の数え方は search_facets を参照。
    """
    categories = list(dict.fromkeys(category or []))
    for c in categories:
        if not re.fullmatch(r"[a-z0-9_]{1,40}", c) or c not in get_master().nodes:
            raise HTTPException(400, f"不明なカテゴリです: {c}")
    # 最初に開いたとき（性別・状態だけ）の集計は重い（全商品を数える。約1秒）ので、ほかの集計と
    # 同じ時間だけ覚えておく。条件を付けたあとの集計は対象が少なく速いので、毎回数える
    first_view = not any(
        (q, category, price_from, price_to, exclude_brand, exclude_material, exclude_blend,
         exclude_fabric, exclude_category, exclude_shop, brand, blend, keep_material, keep_shop,
         stock_size, color_family, exclude_color_family)
    )  # fmt: skip

    def run() -> Any:
        return get_service().repo.search_facets(
            limit=limit,
            terms=[t for t in (q or "").split() if t][:5],
            category=categories,
            gender=gender,
            condition=condition,
            price_from=price_from,
            price_to=price_to,
            exclude_brands=_exclusions(exclude_brand),
            exclude_materials=_exclude_values(exclude_material, "exclude_material"),
            exclude_blends=_exclude_blends(exclude_blend),
            exclude_fabrics=_exclude_values(exclude_fabric, "exclude_fabric"),
            exclude_categories=_exclude_categories(exclude_category),
            exclude_shops=_exclude_values(exclude_shop, "exclude_shop"),
            brands=[b[:80] for b in brand or [] if b][:200],
            blend=_exclude_blends(blend),
            keep_materials=_exclude_values(keep_material, "keep_material"),
            keep_shops=_exclude_values(keep_shop, "keep_shop"),
            stock_sizes=_stock_size_values(stock_size),
            color_families=_color_family_names(color_family, "color_family"),
            exclude_color_families=_color_family_names(
                exclude_color_family, "exclude_color_family"
            ),
        )

    result = _db_call(
        (lambda: _cached(f"facets:{gender}:{condition}:{limit}", run)) if first_view else run
    )
    return FacetsResponse(total=result.total, facets=result.facets)
