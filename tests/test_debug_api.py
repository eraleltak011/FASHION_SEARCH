"""デバッグ用の商品一覧の API（/api/debug/shops）。架空のデータだけを使う。"""

import pytest
from psycopg.types.json import Jsonb

from tests.test_pages_api import client  # noqa: F401  （client は fixture）
from tests.test_storage import _insert


@pytest.fixture(autouse=True)
def debug_on(monkeypatch):
    """デバッグページを有効にする（DEBUG_PAGES=true）。"""
    from app.config import get_settings

    monkeypatch.setenv("DEBUG_PAGES", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _raw(db, pid, *, shop="cm-x", name="P", in_stock=True):
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO raw_products (provider, product_id, external_shop_id, external_product_code, "
            "name, in_stock, raw_json, content_hash, market_hash, first_seen_at, last_seen_at, "
            "fetched_at) VALUES ('test', %s, %s, %s, %s, %s, %s, 'h', 'm', now(), now(), now())",
            (pid, shop, pid, name, in_stock, Jsonb({"seller": {"name": "架空ショップ"}})),
        )


def _processing(db, pid, publish, reason=None):
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO product_processing (source, source_product_id, input_hash, rules_version, "
            "publish, publish_reason, last_seen_at, processed_at) "
            "VALUES ('test', %s, 'i', 'v', %s, %s, now(), now())",
            (pid, publish, reason),
        )


def test_debug_shop_counts_and_filters(client, db):  # noqa: F811
    _raw(db, "a", name="COAT")
    _processing(db, "a", True)
    _insert(db, "a", categories=("outer",))
    _raw(db, "b", name="MUG", in_stock=False)
    _processing(db, "b", False, "non_wear")
    _raw(db, "c", name="SHIRT")  # 未加工

    shops = client.get("/api/debug/shops").json()
    s = next(x for x in shops if x["shop_id"] == "cm-x")
    assert (s["name"], s["raw"], s["published"], s["shown"]) == ("架空ショップ", 3, 1, 1)
    assert (s["non_wear"], s["unprocessed"], s["in_stock"]) == (1, 1, 2)

    d = client.get("/api/debug/shops/test/cm-x").json()
    assert d["total"] == 3 and {i["product_id"] for i in d["items"]} == {"a", "b", "c"}
    assert d["reasons"] == [{"value": "non_wear", "count": 1}]
    one = client.get("/api/debug/shops/test/cm-x?status=unpublished").json()
    assert [i["product_id"] for i in one["items"]] == ["b"]
    assert one["items"][0]["publish_reason"] == "non_wear"
    unp = client.get("/api/debug/shops/test/cm-x?status=unprocessed").json()
    assert [i["publish"] for i in unp["items"]] == [None]
    assert client.get("/api/debug/shops/test/cm-x?q=coa").json()["total"] == 1
    assert client.get("/api/debug/shops/test/cm-x?stock=out").json()["total"] == 1
    assert client.get("/api/debug/shops/test/cm-x?status=nope").status_code == 422


def test_debug_pages_are_hidden_when_flag_is_off(client, monkeypatch):  # noqa: F811
    from app.config import get_settings

    assert client.get("/api/site").json() == {"debug_pages": True}
    assert client.get("/debug").status_code == 200
    monkeypatch.setenv("DEBUG_PAGES", "false")
    get_settings.cache_clear()
    assert client.get("/api/site").json() == {"debug_pages": False}
    for path in ("/debug", "/debug/shops", "/debug/no-measurements", "/api/debug/shops",
                 "/api/debug/no-measurements", "/debug/shops/test/cm-x"):  # fmt: skip
        assert client.get(path).status_code == 404, path


def test_debug_no_measurements(client, db):  # noqa: F811
    ms = [{"size": "M", "hem_width_cm": 20}]
    _insert(db, "has", measurements=ms, measurements_status="found", product_name="A PANTS")
    _insert(db, "none", measurements_status="not_found", product_name="B PANTS")
    _insert(db, "unk", measurements_status="unknown", product_name="C PANTS", categories=("tops",))
    _insert(db, "bag", measurements_status="not_applicable", product_name="D BAG")
    _insert(db, "sold", measurements_status="not_found", in_stock=False, product_name="E PANTS")
    with db.connect() as conn:
        conn.execute("UPDATE products SET own_category_id = own_category_ids[1]")
    d = client.get("/api/debug/no-measurements").json()
    assert [i["product_id"] for i in d["items"]] == ["unk", "none"]  # 新しい順・在庫ありだけ
    assert {c["value"]: c["count"] for c in d["statuses"]} == {"not_found": 1, "unknown": 1}
    assert client.get("/api/debug/no-measurements?stock=all").json()["total"] == 3
    one = client.get("/api/debug/no-measurements?category=tops&q=c%20pants").json()
    assert [i["product_id"] for i in one["items"]] == ["unk"]


def test_debug_shops_are_grouped_by_platform(client, db):  # noqa: F811
    _raw(db, "a", shop="cm-x")
    shops = client.get("/api/debug/shops").json()
    groups = {(s["source"], s["shop_id"]): s["group"] for s in shops}
    assert groups[("test", "cm-x")] == "other"  # 取得元が yahoo / colorme 以外
    # 設定（config/colorme_shops.yaml）にあるがまだ取れていない店も「未取得」として出る
    cm = [s for s in shops if s["group"] == "colorme"]
    assert cm and all(s["raw"] == 0 and s["configured_name"] for s in cm)


def test_debug_overview_and_groups(client, db):  # noqa: F811
    _insert(db, "g1", group_id=None, product_name="SAME PANTS")
    _insert(db, "g2", group_id=None, product_name="SAME PANTS", price=1200)
    with db.connect() as conn:
        (gid,) = conn.execute(
            "INSERT INTO product_groups (group_key, method, brand, name, min_price, max_price, "
            "offer_count, shop_count, updated_at) VALUES ('k', 'color_variant', 'B', 'SAME PANTS', "
            "1000, 1200, 2, 1, now()) RETURNING id"
        ).fetchone()
        conn.execute("UPDATE products SET group_id = %s", (gid,))
    ov = client.get("/api/debug/overview").json()
    assert ov["multi_groups"] == 1 and ov["coverage"][0]["products"] == 2
    d = client.get("/api/debug/groups?method=color_variant").json()
    assert d["total"] == 1 and [m["product_id"] for m in d["items"][0]["members"]] == ["g1", "g2"]
    assert client.get("/api/debug/groups?method=model").json()["total"] == 0


def test_debug_no_measurements_source_and_shop_order(client, db):  # noqa: F811
    for sid, src, shop in [("y1", "yahoo", "b"), ("c1", "colorme", "a"), ("y2", "yahoo", "a")]:
        _insert(db, sid, shop=shop, measurements_status="not_found")
        with db.connect() as conn:
            conn.execute("UPDATE products SET source = %s WHERE source_product_id = %s", (src, sid))
    d = client.get("/api/debug/no-measurements?source=yahoo").json()
    assert {i["product_id"] for i in d["items"]} == {"y1", "y2"}
    assert {s["value"]: s["count"] for s in d["sources"]} == {"yahoo": 2, "colorme": 1}
    d = client.get("/api/debug/no-measurements?group=shop").json()
    # 件数の多いショップから（同数なら取得元・ショップID順）
    assert [(i["source"], i["shop_id"]) for i in d["items"]] == [
        ("colorme", "a"), ("yahoo", "a"), ("yahoo", "b")]  # fmt: skip


def test_debug_no_measurements_shop_groups(client, db):  # noqa: F811
    for sid, shop, st in [
        ("a1", "a", "not_found"),
        ("a2", "a", "unknown"),
        ("b1", "b", "not_found"),
    ]:
        _insert(db, sid, shop=shop, measurements_status=st)
    assert client.get("/api/debug/no-measurements").json()["shop_groups"] == []
    g = client.get("/api/debug/no-measurements?group=shop").json()["shop_groups"]
    assert [(x["shop_id"], x["count"], x["not_found"], x["unknown"]) for x in g] == [
        ("a", 2, 1, 1), ("b", 1, 1, 0)]  # fmt: skip
    g = client.get("/api/debug/no-measurements?group=shop&status=unknown").json()["shop_groups"]
    assert [(x["shop_id"], x["count"]) for x in g] == [("a", 1)]
