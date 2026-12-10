"""非表示ブランドのテスト。実APIは呼ばない。

2026-12-11 から、非表示ブランドは各ブラウザ（localStorage）に保存し、検索のたびに
exclude_brand で名前を送る。サーバーの表 hidden_brands は全員の検索には効かず、
ブラウザへ1回だけ取り込むための読み出し専用。
"""

from datetime import UTC, datetime

import pytest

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
    return gid


def _ids(result):
    return {p.source_product_id for p in result.products}


def _old_row(db, name):
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO hidden_brands (brand_name, status, hidden_at) VALUES (%s, 'done', %s)",
            (name, T0),
        )


def test_exclude_brands_removes_only_those_brands(db):
    _seed(db)
    assert _ids(db.search_products()) == {"n1", "n2", "f1"}
    assert _ids(db.search_products(exclude_brands=["nanamica"])) == {"f1"}
    # まとめても、除いたブランドの出品は代表にならない
    assert _ids(db.search_products(exclude_brands=["nanamica"], grouped=True)) == {"f1"}


def test_server_table_no_longer_hides_for_everyone(db):
    _seed(db)
    _old_row(db, "nanamica")
    assert _ids(db.search_products()) == {"n1", "n2", "f1"}
    assert len(db.grouping_rows()) == 3
    assert db.hidden_brands()[0]["name"] == "nanamica"


def test_exclude_brand_api(client, db):  # noqa: F811
    _seed(db)
    ids = {p["source_product_id"] for p in client.get("/api/search").json()["products"]}
    assert ids == {"n1", "n2"}  # n1 と f1 は同じグループ（代表は安い n1）
    res = client.get("/api/search", params=[("exclude_brand", "nanamica")])
    assert {p["source_product_id"] for p in res.json()["products"]} == {"f1"}
    # ブランド一覧・ブランドページはサーバーでは隠さない（ブラウザが非表示を知っている）
    assert "nanamica" in {b["name"] for b in client.get("/api/brands").json()}
    assert client.get("/api/brands/nanamica").status_code == 200
    too_many = [("exclude_brand", f"b{i}") for i in range(501)]
    assert client.get("/api/search", params=too_many).status_code == 400


def test_old_hidden_list_is_read_only(client, db):  # noqa: F811
    _old_row(db, "nanamica")
    assert [h["name"] for h in client.get("/api/hidden-brands").json()] == ["nanamica"]
    assert client.post("/api/hidden-brands", json={"name": "nanamica"}).status_code == 405
    assert client.delete("/api/hidden-brands", params={"name": "nanamica"}).status_code == 405
