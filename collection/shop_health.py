"""店ごとの取得の記録と警告（2026-12-19）。API は呼ばない。

カラーミー・Shopify は、店ごとの結果を collection_meta の `shop_result:<取得元>:<店ID>` に残す
（前回の一覧の件数も持つ）。`status` はこれと Yahoo! の `shop_completed:<店ID>` を見て、
気づくべき店を種類ごとに並べる:

- failed: 前回の取得が完了しなかった（robots.txt で止めた・失敗・429・401/403）
- empty: 一覧に商品が1件もなかった（ページの作りが変わった疑い）
- listed_drop: 一覧の件数が前回の半分を下回った
- rate_limited: 429 を受けた（完了していても）
- stock_out_skipped: 一覧から消えた在庫ありが多すぎて、在庫切れにしなかった（Shopify）
- stale: 最後に取れてから STALE_DAYS 日以上たった（記録がない店は保存済みの商品の取得日時で見る）
- never: 一度も取れていない
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

STALE_DAYS = 7
DROP_RATIO = 0.5


def _key(provider: str, shop: str) -> str:
    return f"shop_result:{provider}:{shop}"


def record(db: Any, provider: str, results: list[Any], now: datetime | None = None) -> None:
    """取得の結果を店ごとに残す（dry-run では呼ばない）。"""
    at = (now or datetime.now(UTC)).isoformat()
    for r in results:
        prev = db.meta(_key(provider, r.shop)) or {}
        done = r.status == "completed"
        db.set_meta(
            _key(provider, r.shop),
            {
                "at": at,
                "status": r.status,
                "reason": r.reason,
                "listed": r.listed,
                "stored": r.stored,
                "requests": r.requests,
                "rate_limited": getattr(r, "rate_limited", 0),
                "truncated": bool(getattr(r, "truncated", False)),
                "stock_out_skipped": bool(getattr(r, "stock_out_skipped", False)),
                # 件数の比較は、最後に完了した取得とする（失敗した回の件数とは比べない）
                "prev_listed": prev.get("listed")
                if prev.get("status") == "completed"
                else prev.get("prev_listed"),
                "last_completed": at if done else prev.get("last_completed"),
            },
        )


def _last_fetched(db: Any) -> dict[tuple[str, str], datetime]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT provider, external_shop_id, max(fetched_at) FROM raw_products "
            "WHERE provider IN ('colorme', 'shopify') GROUP BY 1, 2"
        ).fetchall()
    return {(p, s): t for p, s, t in rows}


def warnings(
    db: Any,
    shops: dict[str, list[str]],
    yahoo_shops: list[str],
    now: datetime | None = None,
) -> dict[str, list[str]]:
    """shops: {取得元: [有効な店ID]}（colorme・shopify）。yahoo_shops: 有効な Yahoo! の店ID。"""
    now = now or datetime.now(UTC)
    old = now - timedelta(days=STALE_DAYS)
    out: dict[str, list[str]] = {
        k: []
        for k in (
            "failed",
            "empty",
            "listed_drop",
            "rate_limited",
            "stock_out_skipped",
            "stale",
            "never",
        )
    }
    fetched = _last_fetched(db)
    for provider, ids in shops.items():
        for shop in ids:
            name = f"{provider}:{shop}"
            rec = db.meta(_key(provider, shop))
            if rec is None:  # 記録を残す前に取った店は、保存済みの商品の取得日時で見る
                last = fetched.get((provider, shop))
                if last is None:
                    out["never"].append(name)
                elif last < old:
                    out["stale"].append(name)
                continue
            if rec["status"] != "completed":
                why = f": {rec['reason']}" if rec.get("reason") else ""
                out["failed"].append(f"{name}（{rec['status']}{why}）")
            elif rec["listed"] == 0:
                out["empty"].append(name)
            elif (prev := rec.get("prev_listed")) and rec["listed"] < prev * DROP_RATIO:
                out["listed_drop"].append(f"{name}（{prev}→{rec['listed']}）")
            if rec.get("stock_out_skipped"):
                out["stock_out_skipped"].append(name)
            if rec.get("rate_limited"):
                out["rate_limited"].append(f"{name}（{rec['rate_limited']}回）")
            last_done = rec.get("last_completed")
            if last_done is None:
                out["never"].append(name)
            elif datetime.fromisoformat(last_done) < old:
                out["stale"].append(name)
    for shop in yahoo_shops:
        last_done = db.meta(f"shop_completed:{shop}")
        if last_done is None:
            out["never"].append(f"yahoo:{shop}")
        elif datetime.fromisoformat(last_done) < old:
            out["stale"].append(f"yahoo:{shop}")
    return {k: v for k, v in out.items() if v}
