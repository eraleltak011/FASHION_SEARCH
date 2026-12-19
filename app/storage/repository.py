"""PostgreSQL への保存・読み出し・期限切れ削除（psycopg 3、ORMなし）。

2026-12-19 に分けた: 検索 repo_search・集計 repo_catalog・不要ブランド repo_brands・
重複まとめ repo_groups・SQL の部品と定数 queries。ここは接続・スキーマ・期限切れ削除と、
それらを合わせた Repository。外からは今までどおり app.storage.repository から import する。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from app.storage.queries import (  # noqa: F401  （外から import される名前）
    DECISION_RETENTION_DAYS,
    HISTORY_RETENTION_DAYS,
    KEEP_FOREVER,
    MEASURE_FIELDS,
    SCHEMA,
    SearchFacets,
    SearchResult,
    cache_key,
    product_key,
    term_brands,
    term_vocab,
)
from app.storage.repo_brands import UnwantedBrands
from app.storage.repo_catalog import CatalogQueries
from app.storage.repo_groups import GroupStore
from app.storage.repo_search import SearchQueries


class Repository(SearchQueries, CatalogQueries, UnwantedBrands, GroupStore):
    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def connect(self) -> psycopg.Connection:
        # JIT は切る: 検索の SQL は見積もりのコストが大きくなりやすく、JIT のコンパイル
        # （1秒以上）が実行より長くかかる。件数は数万なので JIT の得はない
        return psycopg.connect(self._conninfo, options="-c jit=off")

    def migrate(self) -> None:
        with self.connect() as conn:
            conn.execute(SCHEMA)

    def stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            prod, oldest = conn.execute("SELECT count(*), min(fetched_at) FROM products").fetchone()
        return {"products": prod, "oldest_fetched_at": oldest}

    # ------------------------------------------------------------ 期限切れ削除
    def purge(
        self, retention_days: int, now: datetime | None = None, *, dry_run: bool = False
    ) -> dict[str, int]:
        """保持期間を過ぎたデータを消す。dry_run なら同じ削除をして件数だけ数え、取り消す。

        - RAW（raw_products）: 最終取得（last_seen_at）から retention_days
        - 加工済み（products・product_processing）: 最終取得から retention_days
          （RAW とは別に数える）
        - 判断記録（group_decisions）: DECISION_RETENTION_DAYS
        - 収集の履歴（collection_runs / tasks）: HISTORY_RETENTION_DAYS
        """
        now = now or datetime.now(UTC)
        # retention_days が 0 以下なら商品データは消さない（判断記録・履歴はそれぞれの期限で消す）
        cutoff = now - timedelta(days=retention_days) if retention_days > 0 else KEEP_FOREVER
        counts: dict[str, int] = {}
        with self.connect() as conn, conn.transaction():
            counts = self._purge(conn, cutoff, now)
            if dry_run:
                raise psycopg.Rollback  # transaction() がこのブロックの変更を取り消して握りつぶす
        return counts

    @staticmethod
    def _purge(conn: Any, cutoff: datetime, now: datetime) -> dict[str, int]:
        def run(sql: str, *args: Any) -> int:
            return conn.execute(sql, args).rowcount

        counts = {
            "raw_products": run("DELETE FROM raw_products WHERE last_seen_at < %s", cutoff),
            "products": run("DELETE FROM products WHERE fetched_at < %s", cutoff),
            "product_processing": run(
                "DELETE FROM product_processing WHERE last_seen_at < %s", cutoff
            ),
        }
        # 商品詳細（itemLookup）: 取得から保持期限、または RAW が消えたら消す
        detail_gone = (
            "fetched_at < %s OR NOT EXISTS (SELECT 1 FROM raw_products r "
            "WHERE r.provider = t.provider AND r.product_id = t.product_id)"
        )
        counts["item_details"] = run(f"DELETE FROM item_details t WHERE {detail_gone}", cutoff)  # noqa: S608
        counts["colorme_pages"] = run("DELETE FROM colorme_pages WHERE checked_at < %s", cutoff)
        # 加工状態がなくなった商品の判断（人・LLM）も消す（商品に連動）
        counts["product_overrides"] = run(
            "DELETE FROM product_overrides o WHERE NOT EXISTS (SELECT 1 FROM product_processing s "
            "WHERE s.source = o.source AND s.source_product_id = o.source_product_id)"
        )
        # 商品が消えたグループ・候補も消す。判断記録は DECISION_RETENTION_DAYS で消す
        run(
            "DELETE FROM product_groups g WHERE NOT EXISTS "
            "(SELECT 1 FROM products p WHERE p.group_id = g.id)"
        )
        run(
            "DELETE FROM group_candidates c WHERE NOT EXISTS (SELECT 1 FROM products p "
            "WHERE p.source || ':' || p.source_product_id IN (c.a_key, c.b_key))"
        )
        counts["group_decisions"] = run(
            "DELETE FROM group_decisions WHERE decided_at < %s",
            now - timedelta(days=DECISION_RETENTION_DAYS),
        )
        counts["collection_runs"] = run(
            "DELETE FROM collection_runs WHERE started_at < %s AND status <> 'running'",
            now - timedelta(days=HISTORY_RETENTION_DAYS),
        )
        return counts
