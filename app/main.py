"""簡易Web画面と、保存済みデータの検索API。

2026-12-10 ユーザー判断: 画面（フロント）からは Yahoo! API を呼ばない。
データは裏側の収集スクリプト（scripts/collect.py）がマスタのブランドについて取得し、
ローカルのDBと生JSONファイルに保存する（自動では削除しない）。画面はDBだけを検索する。
"""

import asyncio
import base64
import json
import logging
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

import psycopg
import yaml
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.brand_master import load_brands
from app.catalog import brand_master, brand_slug, shop_master, similar_brands
from app.category_master import get_master
from app.colors import load_colors
from app.config import MissingCredentialsError, get_settings
from app.extraction import FABRIC_LABELS, MATERIAL_LABELS
from app.fabric_features import feature_axes, feature_labels
from app.logging_setup import setup_logging
from app.masters import load_masters
from app.material_label import blend_labels
from app.models.product import Product
from app.origin import OTHER as ORIGIN_OTHER
from app.origin import load_origins
from app.palette import PaletteColor, listing_family_ids, palette
from app.providers.yahoo import YahooShoppingProvider
from app.silhouette import SILHOUETTES
from app.storage.raw_store import RawStore
from app.storage.repository import Repository, product_key
from app.storage.service import SearchService
from app.variants import normalize_size, sort_sizes

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
PURGE_INTERVAL_SEC = 3600

logger = logging.getLogger(__name__)
_provider: YahooShoppingProvider | None = None
_service: SearchService | None = None


async def _purge_loop() -> None:
    while True:
        try:
            await run_in_threadpool(get_service().purge, get_settings().retention_days)
        except (psycopg.Error, MissingCredentialsError, OSError) as e:
            logger.warning("purge skipped: %s", type(e).__name__)
        await asyncio.sleep(PURGE_INTERVAL_SEC)


@asynccontextmanager
async def lifespan(_: FastAPI):
    setup_logging()
    task = asyncio.create_task(_purge_loop())  # 起動時と1時間ごとに期限切れデータを削除
    yield
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    if _provider is not None:
        _provider.close()


app = FastAPI(title="fashion-search (Phase 0)", lifespan=lifespan)

# デバッグ用の商品一覧の API（/api/debug/shops。DB を読むだけ。画面は /debug/shops）
from app.debug import require_debug  # noqa: E402
from app.debug import router as debug_router  # noqa: E402

app.include_router(debug_router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' https:; connect-src 'self'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


def _basic_auth_ok(header: str | None) -> bool:
    """BASIC_AUTH_USER / BASIC_AUTH_PASSWORD（.env）が両方あるときだけ認証を求める。"""
    user, password = os.environ.get("BASIC_AUTH_USER"), os.environ.get("BASIC_AUTH_PASSWORD")
    if not user or not password:
        return True
    if not header or not header.startswith("Basic "):
        return False
    try:
        given = base64.b64decode(header[6:], validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return False
    gu, _, gp = given.partition(":")
    # 両方を必ず比較する（短絡しない）
    ok_user = secrets.compare_digest(gu.encode(), user.encode())
    ok_pass = secrets.compare_digest(gp.encode(), password.encode())
    return ok_user and ok_pass


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    # 一時的に外部へ共有するとき（ngrok 等）用。/health はコンテナのヘルスチェック用に除外
    if request.url.path != "/health" and not _basic_auth_ok(request.headers.get("authorization")):
        return Response(
            "認証が必要です",
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="fashion-search", charset="UTF-8"'},
            media_type="text/plain; charset=utf-8",
        )
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if not request.url.path.startswith(("/docs", "/redoc", "/openapi.json")):
        response.headers["Content-Security-Policy"] = CSP
    if request.url.path.startswith("/static/"):
        # 使うたびに ETag で確認する（ES モジュールの import が古いまま残らないように）
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


def get_provider() -> YahooShoppingProvider:
    global _provider
    if _provider is None:
        s = get_settings()
        _provider = YahooShoppingProvider(
            s.require_yahoo_client_id(),
            timeout=s.yahoo_timeout_sec,
            min_interval=s.yahoo_min_interval_sec,
            max_retries=s.yahoo_max_retries,
        )
    return _provider


def get_service() -> SearchService:
    global _service
    if _service is None:
        s = get_settings()
        secrets = [
            v.get_secret_value()
            for v in (s.yahoo_client_id, s.postgres_password)
            if v is not None and v.get_secret_value()
        ]
        repo = Repository(s.database_conninfo())
        repo.migrate()
        _service = SearchService(
            provider_factory=get_provider,
            repo=repo,
            raw=RawStore(s.raw_dir, secrets=secrets),
            cache_ttl=timedelta(hours=s.cache_ttl_hours),
            hit_filter=lambda hit: load_masters().keep_hit(hit),
        )
    return _service


def _page(name: str) -> FileResponse:
    return FileResponse(STATIC_DIR / name, headers={"Cache-Control": "no-cache"})


# 画面。/search は検索画面、そのほかは共通の page.html を JS（static/js/pages.js）が描き分ける
@app.get("/", include_in_schema=False)
def page_home() -> FileResponse:
    return _page("page.html")


@app.get("/search", include_in_schema=False)
def page_search() -> FileResponse:
    return _page("search.html")


@app.get("/brands", include_in_schema=False)
@app.get("/shops", include_in_schema=False)
@app.get("/sale", include_in_schema=False)
@app.get("/favorites", include_in_schema=False)
@app.get("/narrow", include_in_schema=False)
def page_simple() -> FileResponse:
    return _page("page.html")


@app.get("/brands/{slug}", include_in_schema=False)
@app.get("/shops/{slug}", include_in_schema=False)
@app.get("/products/{slug}", include_in_schema=False)  # 以前の URL（JS で /products/yahoo/... へ）
def page_detail(slug: str = PathParam(max_length=200)) -> FileResponse:
    return _page("page.html")


def _feature_axes() -> list[dict]:
    """特徴の軸（画面の見出し）。素材の組み合わせ → 生地の名前 → つくり・ディテール… の順。
    categories は軸の対象アイテム（None はどのアイテムも）。"""
    return [
        {"id": "blend", "name": "素材の組み合わせ", "categories": None, "labels": blend_labels()},
        *(
            {"id": a.id, "name": a.name, "categories": a.categories, "labels": list(a.labels)}
            for a in feature_axes()
        ),
    ]


@app.get("/js/labels.js", include_in_schema=False)
def labels_js() -> Response:
    """素材・生地の表示名（app/extraction.py の一覧）を画面の JS に渡すモジュール。
    static/js/core.js が import する（一覧を Python と JS の2か所に持たない）。"""
    body = (
        f"export const MATERIALS = {json.dumps(MATERIAL_LABELS, ensure_ascii=False)};\n"
        f"export const FABRICS = {json.dumps(FABRIC_LABELS, ensure_ascii=False)};\n"
        f"export const BLENDS = {json.dumps(blend_labels(), ensure_ascii=False)};\n"
        f"export const FABRIC_FEATURES = {json.dumps(feature_labels(), ensure_ascii=False)};\n"
        f"export const FEATURE_AXES = {json.dumps(_feature_axes(), ensure_ascii=False)};\n"
    )
    return Response(
        body,
        media_type="text/javascript; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


class SiteConfig(BaseModel):
    debug_pages: bool  # メニューに「デバッグ」を出すか（DEBUG_PAGES）


@app.get("/api/site", response_model=SiteConfig, include_in_schema=False)
def api_site() -> SiteConfig:
    """画面の出し分けに使う設定（秘密の値は入れない）。"""
    return SiteConfig(debug_pages=get_settings().debug_pages)


# デバッグ・管理用のページ（DEBUG_PAGES=true のときだけ。オフなら 404）
@app.get("/debug", include_in_schema=False, dependencies=[Depends(require_debug)])
@app.get("/debug/shops", include_in_schema=False, dependencies=[Depends(require_debug)])
@app.get("/debug/no-measurements", include_in_schema=False, dependencies=[Depends(require_debug)])
@app.get("/debug/groups", include_in_schema=False, dependencies=[Depends(require_debug)])
@app.get("/debug/brands", include_in_schema=False, dependencies=[Depends(require_debug)])
def page_debug() -> FileResponse:
    return _page("page.html")


@app.get(
    "/debug/shops/{source}/{shop_id}",
    include_in_schema=False,
    dependencies=[Depends(require_debug)],
)
def page_debug_shop(
    source: str = PathParam(max_length=32), shop_id: str = PathParam(max_length=100)
) -> FileResponse:
    return _page("page.html")


@app.get("/products/{source}/{slug}", include_in_schema=False)
def page_product(
    source: str = PathParam(max_length=32), slug: str = PathParam(max_length=200)
) -> FileResponse:
    return _page("page.html")


@app.get("/health")
def health() -> dict[str, object]:
    """外部APIは呼ばない。認証情報の有無だけ返す（値は返さない）。"""
    s = get_settings()
    configured = bool(s.yahoo_client_id and s.yahoo_client_id.get_secret_value().strip())
    return {"status": "ok", "yahoo_client_id_configured": configured}


@app.get("/api/storage")
def storage_stats() -> dict[str, object]:
    """保存データの件数と保持設定（値そのものは返さない）。"""
    s = get_settings()
    try:
        stats = get_service().repo.stats()
    except (psycopg.Error, MissingCredentialsError):
        raise HTTPException(503, "DBに接続できません") from None
    return {**stats, "cache_ttl_hours": s.cache_ttl_hours, "retention_days": s.retention_days}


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


@app.get("/api/options", response_model=Options)
def options() -> Options:
    """画面の選択肢。APIで確認済みのブランドID・ストアIDだけを返す。"""
    brands_doc = {"brands": load_brands()}  # brands.yaml ＋ 自動で追加したブランド
    shops = yaml.safe_load((ROOT / "config/shops.yaml").read_text(encoding="utf-8"))["shops"]
    try:
        repo = get_service().repo
        repo.seed_brand_tags(brands_doc["brands"])
        tags = repo.brand_tags()
        counts = repo.master_brand_counts()  # 保存済みの商品がある（選択肢に出す）ブランド
        # 表示する件数は、検索の既定（新品・在庫あり・同じ商品は1件）と同じ数え方
        listed = {b.name: b.count for b in _brand_summaries()[0]}
        stock_sizes = stock_size_options()
        shop_rows = _shop_summaries()
    except Exception:  # noqa: BLE001  DB が無くても選択肢は返す
        counts = {}
        listed = {}
        tags = {}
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
                tags=tags.get(b["name"], [b["group"]] if b.get("group") else []),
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


@app.get("/api/categories", response_model=list[CategoryOption])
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


class GroupSummary(BaseModel):
    group_id: int
    offers: int  # 条件に合う同じ商品の出品数（この商品を含む）
    total_offers: int | None = None  # 同じ商品の全出品数（条件によらない）
    min_price: int | None
    max_price: int | None
    shops: int | None = None  # 同じ商品を扱う店舗数（条件によらない）
    # 在庫のカラーパレット（同じ商品の在庫ありの出品を合わせた色。app/palette.py）
    palette: list[PaletteColor] = []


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


MAX_EXCLUDED_BRANDS = 500


def _exclusions(names: list[str] | None) -> list[str]:
    """非表示ブランド（exclude_brand）。空・重複を除き、上限を超えたら 400。"""
    out = list(dict.fromkeys(n[:200] for n in names or [] if n))
    if len(out) > MAX_EXCLUDED_BRANDS:
        raise HTTPException(400, f"exclude_brand は{MAX_EXCLUDED_BRANDS}個までです")
    return out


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


@app.get("/api/search", response_model=SearchResponse)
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


@app.get("/api/narrow/facets", response_model=FacetsResponse)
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


class StoredProduct(BaseModel):
    product: Product
    fetched_at: datetime  # この商品情報を取得した日時


class ProductDetail(StoredProduct):
    offers: list[StoredProduct] = []  # 同じ商品の出品（この商品を含む。安い順）
    palette: list[PaletteColor] = []  # 在庫のカラーパレット（在庫ありの出品を合わせた色）
    # 出品（「取得元:ID」）ごとの色の系統 ID（パレットの色を選んで出品を絞るため）
    offer_colors: dict[str, list[str]] = {}


def _db_call(fn, *args):
    try:
        return fn(*args)
    except (psycopg.Error, MissingCredentialsError) as e:
        logger.warning("database error: %s", type(e).__name__)
        raise HTTPException(503, "DBに接続できません") from None


SOURCE_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"  # 取得元（yahoo など）
ID_PATTERN = r"^[A-Za-z0-9_\-]{1,200}$"


@app.get("/api/products", response_model=list[StoredProduct])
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


@app.get("/api/products/{source}/{product_id}", response_model=ProductDetail)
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


@app.get("/api/groups/{group_id}", response_model=list[Product])
def api_group(group_id: int = PathParam(ge=1)) -> list[Product]:
    """同じ商品の出品一覧（安い順、最大50件）。API は呼ばない。"""
    try:
        return get_service().repo.group_offers(group_id)
    except (psycopg.Error, MissingCredentialsError) as e:
        logger.warning("database error: %s", type(e).__name__)
        raise HTTPException(503, "DBに接続できません") from None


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
SUMMARY_TTL_SEC = float(os.environ.get("SUMMARY_TTL_SEC", "120"))
_summary_cache: dict[str, tuple[float, Any]] = {}
_summary_lock = threading.Lock()


def _cached(key: str, fn):
    if SUMMARY_TTL_SEC <= 0:
        return fn()
    now = time.monotonic()
    with _summary_lock:
        hit = _summary_cache.get(key)
    if hit and now - hit[0] < SUMMARY_TTL_SEC:
        return hit[1]
    value = fn()
    with _summary_lock:
        _summary_cache[key] = (now, value)
    return value


def clear_summary_cache() -> None:
    with _summary_lock:
        _summary_cache.clear()


def _brand_summaries() -> tuple[list[BrandSummary], dict[str, dict]]:
    out, stats = _cached("brands", _brand_summaries_uncached)
    return [b.model_copy() for b in out], stats


def _brand_summaries_uncached() -> tuple[list[BrandSummary], dict[str, dict]]:
    master = brand_master()
    repo = _db_call(lambda: get_service().repo)
    stats = _db_call(repo.brand_stats)
    try:
        repo.seed_brand_tags(load_brands())
        tags = repo.brand_tags()
    except psycopg.Error:
        tags = {}
    out = []
    for b in master["brands"]:
        st = stats.get(b["name"], {})
        out.append(
            BrandSummary(
                name=b["name"], slug=b["slug"], aliases=b["aliases"],
                tags=tags.get(b["name"], [b["group"]] if b["group"] else []),
                priority=b["priority"], count=st.get("count", 0),
                sale_count=st.get("sale_count", 0),
                shop_count=len(st.get("shops", [])), cover=st.get("cover"),
                description=b["description"], feature=b["feature"],
            )
        )  # fmt: skip
    return out, stats


@app.get("/api/brands", response_model=list[BrandSummary])
def api_brands() -> list[BrandSummary]:
    """ブランドマスタと保存データの件数（Yahoo! API は呼ばない）。"""
    return _brand_summaries()[0]


@app.get("/api/brands/{slug}", response_model=BrandDetail)
def api_brand(slug: str = PathParam(max_length=200)) -> BrandDetail:
    brands, stats = _brand_summaries()
    me = next((b for b in brands if b.slug == slug), None)
    if me is None:
        raise HTTPException(404, "ブランドが見つかりません")
    repo = _db_call(lambda: get_service().repo)
    shops = _db_call(repo.shop_stats)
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


def _shop_summaries_uncached() -> list[ShopSummary]:
    stats = _db_call(lambda: get_service().repo.shop_stats())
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


@app.get("/api/shops", response_model=list[ShopSummary])
def api_shops() -> list[ShopSummary]:
    """店舗マスタの店舗と、保存データに出てくる店舗（Yahoo! API は呼ばない）。"""
    return _shop_summaries()


@app.get("/api/shops/{seller_id}", response_model=ShopDetail)
def api_shop(seller_id: str = PathParam(max_length=64, pattern=r"^[a-z0-9\-]+$")) -> ShopDetail:
    me = next((s for s in _shop_summaries() if s.seller_id == seller_id), None)
    if me is None:
        raise HTTPException(404, "ショップが見つかりません")
    stats = _db_call(lambda: get_service().repo.shop_stats()).get(seller_id, {})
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


@app.get("/api/home", response_model=HomeData)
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


# ================================================================= 非表示ブランド
# 2026-12-11 ユーザー判断: 非表示ブランドは各ブラウザ（localStorage）に保存する（全員共通にしない）
# 検索は exclude_brand で名前を受け取って除く。以前のサーバーの表 hidden_brands のデータは削除済み
