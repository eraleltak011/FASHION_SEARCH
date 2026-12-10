"""API を呼ばずに RAW を作る: 生JSONファイルの再取り込み。

古い取得で新しい内容を上書きしない（raw_products は fetched_at の新しいほうを残す）。
旧データ（products.raw_hit）の移行は collection/migration.py。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from app.masters import is_wear_genre
from app.storage.raw_store import RawStore
from collection.processors.common import genre_names, raw_row_from_hit
from collection.repository import CollectionRepository


def ingest_raw_files(raw: RawStore, db: CollectionRepository) -> dict[str, Any]:
    """data/raw の生JSONファイルを raw_products に取り込み直す（API は呼ばない）。"""
    stats: Counter = Counter()
    for path in raw.iter_files():
        try:
            doc = raw.read(path)
            fetched = datetime.fromisoformat(doc["fetched_at"])
            hits = (doc.get("response") or {}).get("hits") or []
        except (OSError, ValueError, KeyError):
            stats["bad_files"] += 1
            continue
        rows = []
        for hit in hits:
            if not isinstance(hit, dict) or is_wear_genre(genre_names(hit)) is False:
                stats["excluded"] += 1
                continue
            try:
                row = raw_row_from_hit(hit, fetched)
            except ValidationError:
                row = None
            if row is None:
                stats["missing_code"] += 1
                continue
            rows.append(row)
        db.upsert_raw(doc.get("provider") or "yahoo", rows)
        stats["files"] += 1
        stats["hits"] += len(rows)
    return dict(stats)
