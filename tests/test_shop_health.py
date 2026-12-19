"""店ごとの取得の記録と警告（collection/shop_health.py）。API は呼ばない。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from collection import shop_health
from collection.repository import CollectionRepository

NOW = datetime(2026, 12, 19, tzinfo=UTC)


def _res(shop, status="completed", listed=100, **kw):
    return SimpleNamespace(
        shop=shop, status=status, listed=listed, stored=listed, requests=3, reason=None, **kw
    )


def test_warnings_by_kind(db):
    cdb = CollectionRepository(db)
    shop_health.record(cdb, "colorme", [_res("cm-a"), _res("cm-b"), _res("cm-c")], NOW)
    later = NOW + timedelta(days=1)
    shop_health.record(
        cdb,
        "colorme",
        [
            _res("cm-a", listed=40),  # 100 → 40（半分未満）
            _res("cm-b", status="blocked", listed=0),
            _res("cm-c", listed=0),
        ],
        later,
    )
    shop_health.record(
        cdb, "shopify", [_res("sp-a", rate_limited=2, stock_out_skipped=True)], later
    )
    cdb.set_meta("shop_completed:old-yahoo", (NOW - timedelta(days=10)).isoformat())
    cdb.set_meta("shop_completed:new-yahoo", later.isoformat())
    w = shop_health.warnings(
        cdb,
        {"colorme": ["cm-a", "cm-b", "cm-c", "cm-never"], "shopify": ["sp-a"]},
        ["old-yahoo", "new-yahoo", "never-yahoo"],
        later,
    )
    assert w == {
        "failed": ["colorme:cm-b（blocked）"],
        "empty": ["colorme:cm-c"],
        "listed_drop": ["colorme:cm-a（100→40）"],
        "rate_limited": ["shopify:sp-a（2回）"],
        "stock_out_skipped": ["shopify:sp-a"],
        "stale": ["yahoo:old-yahoo"],
        "never": ["colorme:cm-never", "yahoo:never-yahoo"],
    }
    # 失敗した回の件数とは比べない（前回の完了と比べる）
    assert cdb.meta("shop_result:colorme:cm-b")["prev_listed"] == 100


def test_stale_uses_last_completed(db):
    cdb = CollectionRepository(db)
    shop_health.record(cdb, "colorme", [_res("cm-a")], NOW - timedelta(days=8))
    shop_health.record(cdb, "colorme", [_res("cm-a", status="failed")], NOW)
    w = shop_health.warnings(cdb, {"colorme": ["cm-a"]}, [], NOW)
    assert set(w) == {"failed", "stale"}
