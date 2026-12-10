"""データの保持期限とクリーンアップ。既定は dry-run（件数だけ）。

保持期限（2026-12-10 時点。延ばすときはユーザーに確認する）
- 生JSON（data/raw）: 取得から RETENTION_DAYS（既定7日）
- RAW（raw_products）: 最終取得から RETENTION_DAYS
- 加工済み（products・product_processing）: 最終取得（再取得で確認できた日時）から RETENTION_DAYS
  RAW とは別の日時で数えるので、RAW が消えても加工済みは消えない
- 人・LLM の判断（product_overrides）: 商品（加工状態）と一緒に消える
- 重複まとめの判断記録: 180日（ユーザー承認済み）
- 収集の実行記録: 30日
1回検索に出なかっただけでは、販売終了・在庫なしとはみなさない（日時で数える）。

掲載しなくなった商品（マスタ・店舗の方針を変えた後の products の行）は、`--remove-unpublished` を
付けたときだけ消す（中身と件数をユーザーに見せてから）。
"""

from __future__ import annotations

from typing import Any

from app.storage.backups import backup_dir, purge_backups
from app.storage.raw_store import RawStore
from app.storage.repository import Repository

UNPUBLISHED = (
    "FROM products p JOIN product_processing s ON s.source = p.source "
    "AND s.source_product_id = p.source_product_id WHERE NOT s.publish"
)


def unpublished_listed(repo: Repository, *, delete: bool = False, sample: int = 10) -> dict:
    with repo.connect() as conn, conn.transaction():
        reasons = dict(
            conn.execute(
                f"SELECT coalesce(s.publish_reason, '?'), count(*) {UNPUBLISHED} GROUP BY 1"  # noqa: S608
            ).fetchall()
        )
        examples = [
            {"key": f"{s}:{i}", "brand": b, "reason": r}
            for s, i, b, r in conn.execute(
                f"SELECT p.source, p.source_product_id, p.brand, s.publish_reason {UNPUBLISHED} "  # noqa: S608
                "ORDER BY p.source_product_id LIMIT %s",
                (sample,),
            ).fetchall()
        ]
        deleted = 0
        if delete:
            deleted = conn.execute(
                "DELETE FROM products p USING product_processing s WHERE s.source = p.source "
                "AND s.source_product_id = p.source_product_id AND NOT s.publish"
            ).rowcount
    return {
        "count": sum(reasons.values()),
        "reasons": reasons,
        "examples": examples,
        "deleted": deleted,
    }


def run_maintenance(
    repo: Repository,
    raw: RawStore,
    retention_days: int,
    *,
    apply: bool = False,
    remove_unpublished: bool = False,
) -> dict[str, Any]:
    expired = repo.purge(retention_days, dry_run=not apply)
    expired["raw_files"] = raw.purge(retention_days, dry_run=not apply)
    expired["backups"] = purge_backups(backup_dir(raw.root), retention_days, dry_run=not apply)
    return {
        "mode": "apply" if apply else "dry-run",
        "retention_days": retention_days,
        "expired": expired,
        "unpublished_listed": unpublished_listed(repo, delete=apply and remove_unpublished),
    }
