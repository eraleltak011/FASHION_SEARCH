"""簡易Web画面と、保存済みデータの検索API。

2026-12-10 ユーザー判断: 画面（フロント）からは Yahoo! API を呼ばない。
データは裏側の収集（python -m collection）が店舗ごとに取得し、
ローカルのDBと生JSONファイルに保存する（自動では削除しない）。画面はDBだけを検索する。
"""

import asyncio
import base64
import logging
import os
import secrets
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from app.config import MissingCredentialsError, get_settings
from app.logging_setup import setup_logging
from app.storage.raw_store import RawStore
from app.storage.repository import Repository
from app.storage.service import SearchService

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
PURGE_INTERVAL_SEC = 3600

logger = logging.getLogger(__name__)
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


app = FastAPI(title="fashion-search (Phase 0)", lifespan=lifespan)

# デバッグ用の商品一覧の API（/api/debug/shops。DB を読むだけ。画面は /debug/shops）
from app.debug import router as debug_router  # noqa: E402

app.include_router(debug_router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
# 応答を gzip で縮める（ブランド一覧 493KB・選択肢 298KB などの JSON と、JS・CSS。2026-12-21）
app.add_middleware(GZipMiddleware, minimum_size=1024)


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
        _service = SearchService(repo=repo, raw=RawStore(s.raw_dir, secrets=secrets))
    return _service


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
    return {**stats, "retention_days": s.retention_days}


# ルート（2026-12-19 に分けた。順番は分ける前と同じ）
from app.routes import catalog, pages, products, search  # noqa: E402
from app.routes.catalog import _varied, clear_summary_cache  # noqa: E402, F401  （テスト・debug が使う）
from app.web_common import db_call as _db_call  # noqa: E402, F401  （debug が使う）

app.include_router(pages.router)
app.include_router(search.router)
app.include_router(products.router)
app.include_router(catalog.router)


# ================================================================= 非表示ブランド
# 2026-12-11 ユーザー判断: 非表示ブランドは各ブラウザ（localStorage）に保存する（全員共通にしない）
# 検索は exclude_brand で名前を受け取って除く。以前のサーバーの表 hidden_brands は 2026-12-19 に削除
