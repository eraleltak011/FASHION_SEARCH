"""生JSONファイルの書き出し・読み込み・期限切れ削除。

ファイル: <raw_dir>/<provider>/<YYYY-MM-DD>/<HHMMSS>_<cache_key>.json
中身: {"provider", "fetched_at", "params"(appidなし), "response"(APIの生JSON)}
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


class RawStore:
    def __init__(self, root: str | Path, secrets: list[str] | None = None) -> None:
        self.root = Path(root)
        self._secrets = [s for s in (secrets or []) if s]

    def write(
        self,
        provider: str,
        cache_key: str,
        params: dict[str, str],
        response: dict[str, Any],
        fetched_at: datetime,
    ) -> Path:
        if "appid" in params:
            raise ValueError("params must not contain appid")
        body = json.dumps(
            {
                "provider": provider,
                "fetched_at": fetched_at.isoformat(),
                "params": params,
                "response": response,
            },
            ensure_ascii=False,
        )
        for s in self._secrets:  # 念のため（レスポンスが認証情報を含むことは想定していない）
            body = body.replace(s, "***")
        day = fetched_at.astimezone(UTC).strftime("%Y-%m-%d")
        directory = self.root / provider / day
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{fetched_at.astimezone(UTC):%H%M%S%f}_{cache_key}.json"
        # 途中で落ちても壊れたファイルを残さないよう、一時ファイル→rename
        fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, path)
        return path

    def relative(self, path: Path) -> str:
        return str(path.relative_to(self.root))

    @staticmethod
    def read(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    def size_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.iter_files())

    def iter_files(self, provider: str | None = None):
        base = self.root / provider if provider else self.root
        if base.exists():
            yield from sorted(base.rglob("*.json"))

    def purge(
        self, retention_days: int, now: datetime | None = None, *, dry_run: bool = False
    ) -> int:
        """保持期間を過ぎたファイル（更新時刻 = 取得日時）を削除。dry_run なら数えるだけ。"""
        if retention_days <= 0:  # 0 = 自動で削除しない
            return 0
        now = now or datetime.now(UTC)
        cutoff = (now - timedelta(days=retention_days)).timestamp()
        removed = 0
        for path in self.iter_files():
            if path.stat().st_mtime < cutoff:
                if not dry_run:
                    path.unlink(missing_ok=True)
                removed += 1
        if dry_run:
            return removed
        for d in sorted(self.root.rglob("*"), reverse=True):
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        return removed
