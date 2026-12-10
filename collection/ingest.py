"""API を呼ばずに RAW を作る: 旧データ（products.raw_hit）の移行と、生JSONファイルの再取り込み。

どちらも古い取得で新しい内容を上書きしない（raw_products は fetched_at の新しいほうを残す）。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from app.masters import is_wear_genre
from app.storage.raw_store import RawStore
from app.storage.repository import Repository
from collection.processors.common import genre_names, raw_row_from_hit
from collection.repository import CollectionRepository

BATCH = 500


def migrate_legacy(
    repo: Repository, db: CollectionRepository, *, apply: bool = False
) -> dict[str, Any]:
    """products に保存されている API の hit（raw_hit）を raw_products へ写す（RAW にない商品だけ）。

    写した後は `process` で加工済みマスターを作り直すと、products の raw_hit は空になる。
    """
    stats: Counter = Counter()
    last = ("", "")
    while True:
        with repo.connect() as conn:
            rows = conn.execute(
                """
                SELECT p.source, p.source_product_id, p.raw_hit, p.first_seen_at, p.fetched_at
                FROM products p
                WHERE p.raw_hit IS NOT NULL AND (p.source, p.source_product_id) > (%s, %s)
                  AND NOT EXISTS (SELECT 1 FROM raw_products r
                      WHERE r.provider = p.source AND r.product_id = p.source_product_id)
                ORDER BY p.source, p.source_product_id LIMIT %s
                """,
                (*last, BATCH),
            ).fetchall()
        if not rows:
            break
        last = (rows[-1][0], rows[-1][1])
        out = []
        for source, sid, hit, first_seen, fetched in rows:
            try:
                row = raw_row_from_hit(hit, fetched)
            except ValidationError:
                row = None
            if row is None or row["product_id"] != sid:
                stats["skipped_no_code"] += 1  # 商品コードがない（URL から作った ID の商品）
                continue
            row["first_seen_at"] = first_seen
            out.append((source, row))
            stats["to_migrate"] += 1
        if apply:
            for source in {s for s, _ in out}:
                db.upsert_raw(source, [r for s, r in out if s == source])
    return {"mode": "apply" if apply else "dry-run", **stats}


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
