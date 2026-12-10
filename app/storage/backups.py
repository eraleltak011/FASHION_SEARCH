"""DB バックアップ（pg_dump）のファイル。作成・復元は scripts/backup_db.sh・restore_db.sh。

バックアップには API 由来のデータが入るので、生JSONと同じく保持期限（7日）で削除する。
置き場所は data/backups（Git 管理外。ローカルだけ）。
"""

from __future__ import annotations

import time
from pathlib import Path

SUFFIX = ".dump"


def backup_dir(raw_dir: str | Path) -> Path:
    """data/raw の隣の data/backups。"""
    return Path(raw_dir).parent / "backups"


def latest_backup(root: Path) -> tuple[Path, float] | None:
    """一番新しいバックアップと、作ってからの時間（時間）。"""
    files = (
        sorted(root.glob(f"*{SUFFIX}"), key=lambda p: p.stat().st_mtime) if root.exists() else []
    )
    if not files:
        return None
    f = files[-1]
    return f, (time.time() - f.stat().st_mtime) / 3600


def purge_backups(root: Path, retention_days: int, *, dry_run: bool = False) -> int:
    if not root.exists():
        return 0
    cutoff = time.time() - retention_days * 86400
    n = 0
    for f in root.glob(f"*{SUFFIX}*"):  # 書きかけ（.dump.part）も含める
        if f.is_file() and f.stat().st_mtime < cutoff:
            n += 1
            if not dry_run:
                f.unlink()
    return n
