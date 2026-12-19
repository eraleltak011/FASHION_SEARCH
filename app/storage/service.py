"""Web アプリが使う保存領域（DB・生JSON・バックアップ）。画面は DB を読むだけ。

商品の取得・保存・加工は収集基盤（collection/。python -m collection）だけが行う。
"""

from __future__ import annotations

import logging
from pathlib import Path

from app.storage.backups import backup_dir, purge_backups
from app.storage.raw_store import RawStore
from app.storage.repository import Repository

logger = logging.getLogger(__name__)


class SearchService:
    def __init__(self, repo: Repository, raw: RawStore, backups: Path | None = None) -> None:
        self.repo = repo
        self.raw = raw
        self.backups = backups if backups is not None else backup_dir(raw.root)

    def purge(self, retention_days: int) -> dict[str, int]:
        counts = self.repo.purge(retention_days)
        counts["raw_files"] = self.raw.purge(retention_days)
        counts["backups"] = purge_backups(self.backups, retention_days)
        if any(counts.values()):
            logger.info("purged expired data: %s", counts)
        return counts
