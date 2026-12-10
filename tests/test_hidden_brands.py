"""非表示ブランド（検索画面から追加 → 非同期で商品を外す）のテスト。実APIは呼ばない。"""

from datetime import UTC, datetime

import pytest

from app.storage.repository import HIDDEN_REASON
from collection.processors.common import Processor
from collection.repository import CollectionRepository
from tests.test_collection import MASTERS, hit, make_cfg
from tests.test_pages_api import _set, client  # noqa: F401  （client は fixture）
from tests.test_storage import _insert

T0 = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _clean_groups(db):
    with db.connect() as conn:
        conn.execute("TRUNCATE product_groups, group_candidates")


def _processing(db, sid, publish=True):
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO product_processing (source, source_product_id, input_hash, "
            "rules_version, publish, last_seen_at, processed_at) "
            "VALUES ('test', %s, 'h', 'v', %s, now(), now())",
            (sid, publish),
        )


def _one(db, sql, *args):
    with db.connect() as conn:
        return conn.execute(sql, args).fetchone()


def _seed(db):
    """nanamica 2件（同じグループ・別の店）と F/CE. 1件。"""
    with db.connect() as conn:
        (gid,) = conn.execute(
            "INSERT INTO product_groups (group_key, method, offer_count, shop_count, min_price, "
            "max_price, updated_at) VALUES ('model:x', 'model', 3, 2, 1000, 3000, now()) "
            "RETURNING id"
        ).fetchone()
    _insert(db, "n1", price=1000, group_id=gid, shop="a")
    _insert(db, "n2", price=2000, shop="b")
    _insert(db, "f1", price=3000, group_id=gid, shop="b")
    _set(db, "n1", master_brand="nanamica")
    _set(db, "n2", master_brand="nanamica")
    _set(db, "f1", master_brand="F/CE.")
    for sid in ("n1", "n2", "f1"):
        _processing(db, sid)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO group_candidates (a_key, b_key, score, reason, created_at) "
            "VALUES ('test:f1', 'test:n2', 0.7, 'name_similar', now())"
        )
    return gid


def test_hidden_brand_is_excluded_from_search_before_the_async_job(db):
    _seed(db)
    assert db.add_hidden_brand("nanamica") is True
    assert db.add_hidden_brand("nanamica") is False  # 二重に登録しない
    ids = {p.source_product_id for p in db.search_products().products}
    assert ids == {"f1"}  # 商品を外す前から検索に出ない
    assert db.hidden_brands()[0]["status"] == "pending"
    assert db.pending_hidden_brands() == ["nanamica"]


def test_apply_removes_products_and_fixes_groups(db):
    gid = _seed(db)
    db.add_hidden_brand("nanamica")
    assert db.apply_hidden_brand("nanamica") == 2
    assert _one(db, "SELECT count(*) FROM products WHERE master_brand = 'nanamica'")[0] == 0
    publish, reason = _one(
        db, "SELECT publish, publish_reason FROM product_processing WHERE source_product_id = 'n1'"
    )
    assert publish is False and reason == HIDDEN_REASON
    # 残った出品（F/CE. の1件）で数え直す
    assert _one(
        db, "SELECT offer_count, shop_count, min_price, max_price FROM product_groups WHERE id = %s",
        gid,
    ) == (1, 1, 3000, 3000)  # fmt: skip
    assert _one(db, "SELECT count(*) FROM group_candidates")[0] == 0
    h = db.hidden_brands()[0]
    assert h["status"] == "done" and h["removed"] == 2 and db.pending_hidden_brands() == []
    # 解除すると、外した商品は再加工の対象に戻る
    assert db.remove_hidden_brand("nanamica") is True
    assert _one(db, "SELECT needs_process FROM product_processing WHERE source_product_id = 'n1'")[
        0
    ]
    assert db.remove_hidden_brand("nanamica") is False


def test_apply_does_nothing_after_unhide(db):
    _seed(db)
    db.add_hidden_brand("nanamica")
    db.remove_hidden_brand("nanamica")
    assert db.apply_hidden_brand("nanamica") is None
    assert _one(db, "SELECT count(*) FROM products")[0] == 3


def test_empty_group_is_deleted(db):
    with db.connect() as conn:
        (gid,) = conn.execute(
            "INSERT INTO product_groups (group_key, method, offer_count, shop_count, updated_at) "
            "VALUES ('model:y', 'model', 1, 1, now()) RETURNING id"
        ).fetchone()
    _insert(db, "only", group_id=gid)
    _set(db, "only", master_brand="nanamica")
    db.add_hidden_brand("nanamica")
    db.apply_hidden_brand("nanamica")
    assert _one(db, "SELECT count(*) FROM product_groups")[0] == 0


def test_processor_does_not_publish_hidden_brands(db):
    db.add_hidden_brand("ALPHA MASTER")
    proc = Processor(CollectionRepository(db), make_cfg(), masters=MASTERS)
    assert proc.publish(hit("p1"), "ALPHA MASTER") == (False, HIDDEN_REASON)
    assert proc.publish(hit("p1"), None) == (True, None)


def test_hidden_brand_api(client, db):  # noqa: F811
    _seed(db)
    assert client.post("/api/hidden-brands", json={"name": "no-such"}).status_code == 404
    res = client.post("/api/hidden-brands", json={"name": "nanamica"})
    assert res.status_code == 202 and res.json()["name"] == "nanamica"
    # TestClient はレスポンスのあとに BackgroundTasks を実行し終えている
    listed = client.get("/api/hidden-brands").json()
    assert listed[0]["status"] == "done" and listed[0]["removed"] == 2
    assert {p["source_product_id"] for p in client.get("/api/search").json()["products"]} == {"f1"}
    assert "nanamica" not in {b["name"] for b in client.get("/api/brands").json()}
    assert client.get("/api/brands/nanamica").status_code == 404
    options = {b["name"]: b for b in client.get("/api/options").json()["brands"]}
    assert options["nanamica"]["hidden"] is True and options["F/CE."]["hidden"] is False

    assert client.delete("/api/hidden-brands", params={"name": "nanamica"}).status_code == 204
    assert client.delete("/api/hidden-brands", params={"name": "nanamica"}).status_code == 404
    assert client.get("/api/hidden-brands").json() == []
