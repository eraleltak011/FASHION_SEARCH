"""Web の API・画面のルートで共通に使う部品（app/main.py から分けた。2026-12-19）。"""

import logging
import os
import threading
import time
from typing import Any

import psycopg
from fastapi import HTTPException
from pydantic import BaseModel

from app.config import MissingCredentialsError
from app.palette import PaletteColor
from app.storage.service import SearchService

logger = logging.getLogger(__name__)


def get_service() -> SearchService:
    """app.main の get_service（テストは app.main._service を差し替える）。"""
    from app import main

    return main.get_service()


def db_call(fn, *args):
    try:
        return fn(*args)
    except (psycopg.Error, MissingCredentialsError) as e:
        logger.warning("database error: %s", type(e).__name__)
        raise HTTPException(503, "DBに接続できません") from None


# 集計（ブランド・ショップ・カテゴリの件数など）のキャッシュ。不要ブランドの登録などで空にする。
# 中身が変わるのは収集（1日1回）と確認画面からの変更だけなので 10分（2026-12-21。それまで 2分）
SUMMARY_TTL_SEC = float(os.environ.get("SUMMARY_TTL_SEC", "600"))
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


class GroupSummary(BaseModel):
    group_id: int
    offers: int  # 条件に合う同じ商品の出品数（この商品を含む）
    total_offers: int | None = None  # 同じ商品の全出品数（条件によらない）
    min_price: int | None
    max_price: int | None
    shops: int | None = None  # 同じ商品を扱う店舗数（条件によらない）
    # 在庫のカラーパレット（同じ商品の在庫ありの出品を合わせた色。app/palette.py）
    palette: list[PaletteColor] = []


MAX_EXCLUDED_BRANDS = 500


def _exclusions(names: list[str] | None) -> list[str]:
    """非表示ブランド（exclude_brand）。空・重複を除き、上限を超えたら 400。"""
    out = list(dict.fromkeys(n[:200] for n in names or [] if n))
    if len(out) > MAX_EXCLUDED_BRANDS:
        raise HTTPException(400, f"exclude_brand は{MAX_EXCLUDED_BRANDS}個までです")
    return out
