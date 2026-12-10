"""デバッグ用の商品一覧の API（/api/debug/shops）。架空のデータだけを使う。"""

from psycopg.types.json import Jsonb

from tests.test_pages_api import client  # noqa: F401  （client は fixture）
from tests.test_storage import _insert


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
