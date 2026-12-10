"""簡易Web画面と、保存済みデータの検索API。

2026-12-10 ユーザー判断: 画面（フロント）からは Yahoo! API を呼ばない。
データは裏側の収集スクリプト（scripts/collect.py）がマスタのブランドについて取得し、
ローカルのDBと生JSONファイルに保存する（7日で自動削除）。画面はDBだけを検索する。
"""

import asyncio
import base64
import logging
import os
import secrets
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

import psycopg
import yaml
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.category_master import get_master
from app.config import MissingCredentialsError, get_settings
from app.logging_setup import setup_logging
from app.masters import load_masters
from app.models.product import Product
from app.providers.yahoo import YahooShoppingProvider
from app.storage.raw_store import RawStore
from app.storage.repository import Repository
from app.storage.service import SearchService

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


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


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
    name: str
    brand_ids: list[int]
    group: str | None = None
    tags: list[str] = []
    priority: str = "normal"
    count: int = 0  # DB に保存済みの商品数


class ShopOption(BaseModel):
    name: str
    seller_id: str


class Options(BaseModel):
    groups: dict[str, str]
    brands: list[BrandOption]
    shops: list[ShopOption]


@app.get("/api/options", response_model=Options)
def options() -> Options:
    """画面の選択肢。APIで確認済みのブランドID・ストアIDだけを返す。"""
    brands_doc = yaml.safe_load((ROOT / "config/brands.yaml").read_text(encoding="utf-8"))
    shops = yaml.safe_load((ROOT / "config/shops.yaml").read_text(encoding="utf-8"))["shops"]
    try:
        repo = get_service().repo
        repo.seed_brand_tags(brands_doc["brands"])
        tags = repo.brand_tags()
        counts = repo.master_brand_counts()
    except Exception:  # noqa: BLE001  DB が無くても選択肢は返す
        counts = {}
        tags = {}
    return Options(
        groups=brands_doc.get("groups", {}),
        brands=[
            BrandOption(
                name=b["name"],
                brand_ids=b["yahoo_brand_ids"],
                group=b.get("group"),
                tags=tags.get(b["name"], [b["group"]] if b.get("group") else []),
                priority=b.get("priority", "normal"),
                count=counts.get(b["name"], 0),
            )
            # ID のないブランドも、保存済みの商品があれば選べる（正式名 master_brand で絞り込む）
            for b in brands_doc["brands"]
            if b.get("yahoo_brand_ids") or counts.get(b["name"])
        ],
        shops=[
            ShopOption(name=s["name"], seller_id=s["yahoo_seller_id"])
            for s in shops
            if s.get("yahoo_seller_id")
        ],
    )


class CategoryOption(BaseModel):
    id: str
    name: str
    count: int | None = None  # DB に保存済みの商品のうち、このカテゴリに入る数
    children: list["CategoryOption"] = []


@app.get("/api/categories", response_model=list[CategoryOption])
def categories() -> list[CategoryOption]:
    """独自カテゴリマスタの階層（config/category_master.yaml）。API は呼ばない。"""
    try:
        counts = get_service().repo.category_counts()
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
    min_price: int | None
    max_price: int | None


class SearchResponse(BaseModel):
    total: int  # 条件に合う保存済み商品の数（grouped のときはグループ数）
    start: int
    returned: int
    latest_fetched_at: datetime | None  # 条件に合う商品のうち、最も新しい取得時刻
    products: list[Product]
    groups: dict[str, GroupSummary] = {}  # source_product_id → 同じ商品のまとめ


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


@app.get("/api/search", response_model=SearchResponse)
def api_search(
    q: str | None = Query(default=None, max_length=100),
    brand_ids: str | None = Query(default=None, max_length=2000, description="例: 12162,41846"),
    brand: Annotated[
        list[str] | None, Query(max_length=200, description="マスタのブランド正式名（複数可）")
    ] = None,
    category: str | None = Query(
        default=None, max_length=40, pattern=r"^[a-z0-9_]+$", description="独自カテゴリID"
    ),
    gender: Literal["men", "women"] | None = None,
    seller_id: str | None = Query(default=None, max_length=64, pattern=r"^[a-z0-9\-]+$"),
    condition: Literal["new", "used"] | None = None,
    in_stock: bool | None = None,
    price_from: int | None = Query(default=None, ge=0),
    price_to: int | None = Query(default=None, ge=0),
    sort: Literal["new", "+price", "-price", "-discount", "+sale"] = "new",
    brand_unknown: bool = False,
    sale: Literal["price", "any"] | None = None,
    material: str | None = Query(default=None, max_length=40),
    fabric: str | None = Query(default=None, max_length=40),
    color: str | None = Query(default=None, max_length=20),
    hem: float | None = Query(default=None, ge=0, le=1000),
    thigh: float | None = Query(default=None, ge=0, le=1000),
    include_unknown: bool = True,
    start: int = Query(default=1, ge=1, le=100_000),
    results: int = Query(default=30, ge=1, le=100),
    grouped: bool = True,
) -> SearchResponse:
    """保存済みの商品だけを検索する。Yahoo! API は呼ばない。"""
    if category and category not in get_master().nodes:
        raise HTTPException(400, f"不明なカテゴリです: {category}")
    terms = [t for t in (q or "").split() if t][:5]
    ids = list(_parse_ids(brand_ids))
    try:
        total, products, latest, groups = get_service().repo.search_products(
            terms=terms,
            brand_ids=ids,
            brands=[b[:80] for b in brand or [] if b][:200],
            brand_unknown=brand_unknown,
            sale=sale,
            material=material, fabric=fabric, color=color, hem=hem, thigh=thigh,
            include_unknown=include_unknown,
            shop_id=seller_id,
            category=category,
            gender=gender,
            condition=condition,
            in_stock=in_stock,
            price_from=price_from,
            price_to=price_to,
            sort=sort,
            offset=start - 1,
            limit=results,
            grouped=grouped,
        )
    except (psycopg.Error, MissingCredentialsError) as e:
        logger.warning("database error: %s", type(e).__name__)
        raise HTTPException(
            503, "DBに接続できません（docker compose ps で db の状態を確認）"
        ) from None
    return SearchResponse(
        total=total,
        start=start,
        returned=len(products),
        latest_fetched_at=latest,
        products=products,
        groups={k: GroupSummary(**v) for k, v in groups.items()},
    )


@app.get("/api/groups/{group_id}", response_model=list[Product])
def api_group(group_id: int = PathParam(ge=1)) -> list[Product]:
    """同じ商品の出品一覧（安い順、最大50件）。API は呼ばない。"""
    try:
        return get_service().repo.group_offers(group_id)
    except (psycopg.Error, MissingCredentialsError) as e:
        logger.warning("database error: %s", type(e).__name__)
        raise HTTPException(503, "DBに接続できません") from None
