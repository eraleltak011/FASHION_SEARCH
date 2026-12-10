"""Web アプリが使う保存領域（DB・生JSON・バックアップ）。画面は DB を読むだけ。

商品の取得・保存・加工は収集基盤（collection/。python -m collection）だけが行う。
以前の「検索のたびに API → 生JSON → products（raw_hit 付き）」の保存は 2026-12-10 に廃止した
（旧方式と新方式が別々に DB を書き換えないため）。呼ぶと LegacyWriteDisabledError。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from app.providers.yahoo import YahooShoppingProvider
from app.storage.backups import backup_dir, purge_backups
from app.storage.raw_store import RawStore
from app.storage.repository import LegacyWriteDisabledError, Repository

logger = logging.getLogger(__name__)


class SearchService:
    def __init__(
        self,
        provider_factory: Callable[[], YahooShoppingProvider],
        repo: Repository,
        raw: RawStore,
        cache_ttl: timedelta,
        hit_filter: Callable[[dict[str, Any]], bool] | None = None,
        backups: Path | None = None,
    ) -> None:
        self._provider_factory = provider_factory
        self.repo = repo
        self.raw = raw
        self.cache_ttl = cache_ttl
        self.hit_filter = hit_filter
        self.backups = backups if backups is not None else backup_dir(raw.root)

    def search(self, *_: Any, **__: Any) -> None:
        """廃止。収集は python -m collection collect、画面の検索は repo.search_products。"""
        raise LegacyWriteDisabledError(
            "旧方式の検索・保存は廃止しました。収集は python -m collection collect を使う"
        )

    def ingest_file(self, *_: Any, **__: Any) -> None:
        """廃止。生JSONの取り込みは python -m collection ingest-raw。"""
        raise LegacyWriteDisabledError(
            "旧方式の取り込みは廃止しました。python -m collection ingest-raw を使う"
        )

    def purge(self, retention_days: int) -> dict[str, int]:
        counts = self.repo.purge(retention_days)
        counts["raw_files"] = self.raw.purge(retention_days)
        counts["backups"] = purge_backups(self.backups, retention_days)
        if any(counts.values()):
            logger.info("purged expired data: %s", counts)
        return counts
