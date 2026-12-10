"""API の間隔と、収集・加工プロセスの排他制御。

- 間隔: 最低 3 秒（MIN_INTERVAL_SEC）。config / 環境変数で長くすることだけできる
- 直列: Provider 内のロックに加え、PostgreSQL の advisory lock で、収集・加工・グループ化・
  メンテナンスのプロセスが同時に2つ動かないようにする（cron が重なっても安全）
"""

from __future__ import annotations

from types import TracebackType

import psycopg

from app.config import Settings
from app.providers.yahoo import YahooShoppingProvider
from collection.config import MIN_INTERVAL_SEC, CollectionConfig

# pg_try_advisory_lock のキー（このアプリの収集基盤で共通）
LOCK_KEY = 7_243_001


class LockedError(RuntimeError):
    """別の収集・加工プロセスが動いている。"""


def interval_sec(settings: Settings, cfg: CollectionConfig) -> float:
    return max(MIN_INTERVAL_SEC, cfg.min_interval_sec, settings.yahoo_min_interval_sec)


def make_provider(settings: Settings, cfg: CollectionConfig) -> YahooShoppingProvider:
    return YahooShoppingProvider(
        settings.require_yahoo_client_id(),
        timeout=settings.yahoo_timeout_sec,
        min_interval=interval_sec(settings, cfg),
        max_retries=settings.yahoo_max_retries,
    )


class CollectionLock:
    """with CollectionLock(conninfo): ... 。取れなければ LockedError。"""

    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo
        self._conn: psycopg.Connection | None = None

    def __enter__(self) -> CollectionLock:
        conn = psycopg.connect(self._conninfo, autocommit=True)
        (ok,) = conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
        if not ok:
            conn.close()
            raise LockedError("別の収集・加工が実行中です（python -m collection status で確認）")
        self._conn = conn
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._conn is not None:
            try:
                self._conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
            finally:
                self._conn.close()
                self._conn = None
