"""不要ブランド（DB の unwanted_brands。2026-12-19 ユーザー要望）。架空のデータだけを使う。

- デバッグ画面の API で登録・解除する（/api/debug/unwanted-brands）
- 登録すると掲載中の商品をすぐ外す。解除すると次の加工の対象に戻す
- 収集の対象外（Yahoo! は保存しない）。加工でも非掲載（hidden_brand）
"""

import pytest

from tests.test_collection import (  # noqa: F401  （fixture）
    SHOP,
    FakeProvider,
    cdb,
    collector,
    hit,
    make_cfg,
    processor,
    raw,
)
from tests.test_debug_api import (
    _processing,
    _raw,
    debug_on,  # noqa: F401  （fixture）
)
from tests.test_pages_api import client  # noqa: F401  （fixture）
from tests.test_storage import _insert


@pytest.fixture(autouse=True)
def fresh_cache():
    from app.brand_master import clear_unwanted_cache

    clear_unwanted_cache()
    yield
    clear_unwanted_cache()


def _brand(db, pid, master, brand=None):
    with db.connect() as conn:
        conn.execute(
            "UPDATE products SET master_brand = %s, brand = %s WHERE source_product_id = %s",
            (master, brand, pid),
        )


def _published(db):
    with db.connect() as conn:
        return {r[0] for r in conn.execute("SELECT source_product_id FROM products")}


def test_register_hides_products_now_and_unregister_queues_reprocess(client, db):  # noqa: F811
    for pid, master, brand in (
        ("a", "架空ブランド", "架空ブランド"),
        ("b", None, "KAKU BRAND"),  # 取得元の表記だけが別名に当たる
        ("c", "ほかのブランド", "ほかのブランド"),
    ):
        _raw(db, pid)
        _processing(db, pid, True)
        _insert(db, pid)
        _brand(db, pid, master, brand)

    r = client.post("/api/debug/unwanted-brands", json={"name": "架空ブランド", "note": "テスト"})
    assert r.status_code == 200 and r.json() == {"name": "架空ブランド", "removed": 1}
    assert _published(db) == {"b", "c"}

    # 別名つきで登録すると、取得元のブランド名が別名に当たる商品も外す
    with db.connect() as conn:
        conn.execute(
            "UPDATE unwanted_brands SET unwanted = false WHERE brand_name = '架空ブランド'"
        )
    from app.storage.repository import Repository

    assert isinstance(db, Repository)
    assert db.add_unwanted_brand("架空ブランド", ["Kaku Brand"], "unneeded", None) == 1
    assert _published(db) == {"c"}
    with db.connect() as conn:
        reasons = dict(
            conn.execute(
                "SELECT source_product_id, publish_reason FROM product_processing"
            ).fetchall()
        )
    assert reasons == {"a": "hidden_brand", "b": "hidden_brand", "c": None}

    rows = client.get("/api/debug/unwanted-brands").json()
    me = next(u for u in rows if u["name"] == "架空ブランド")
    assert me["unwanted"] is True and me["source"] == "screen" and me["aliases"] == ["Kaku Brand"]

    from app.brand_master import hidden_keys

    assert {"架空ブランド", "kakubrand"} <= hidden_keys()

    assert client.delete("/api/debug/unwanted-brands/架空ブランド").json() == {"ok": True}
    assert client.delete("/api/debug/unwanted-brands/架空ブランド").status_code == 404
    with db.connect() as conn:
        needs = dict(
            conn.execute(
                "SELECT source_product_id, needs_process FROM product_processing"
            ).fetchall()
        )
        (flag,) = conn.execute(
            "SELECT unwanted FROM unwanted_brands WHERE brand_name = '架空ブランド'"
        ).fetchone()
    assert needs == {"a": True, "b": True, "c": False} and flag is False
    assert "架空ブランド" not in hidden_keys()


def test_register_rejects_empty_name(client, db):  # noqa: F811
    assert client.post("/api/debug/unwanted-brands", json={"name": "   "}).status_code == 422
    assert client.post("/api/debug/unwanted-brands", json={"name": ""}).status_code == 422


def test_yaml_rows_are_imported_once_and_unregistering_sticks(db):
    from app.brand_master import clear_unwanted_cache, unwanted, yaml_unwanted

    first = yaml_unwanted()[0][0]  # config/hidden_brands.yaml の最初の行
    assert {r["name"]: r["source"] for r in db.unwanted_brand_rows()}[first] == "yaml"
    assert db.remove_unwanted_brand(first)
    clear_unwanted_cache()
    # 読み直しても yaml から取り込み直さない（解除のまま）
    assert first not in {n for n, _ in unwanted()}
    assert {r["name"]: r["unwanted"] for r in db.unwanted_brand_rows()}[first] is False


def test_yahoo_collection_skips_unwanted_brands(db, cdb, raw):  # noqa: F811
    db.add_unwanted_brand("架空ブランド", ["KAKU"], "unneeded", None)
    from app.brand_master import clear_unwanted_cache

    clear_unwanted_cache()
    hits = [hit("a1"), hit("k1", brand=(9100, "kaku"), name="KAKU シャツ")]
    col = collector(cdb, raw, FakeProvider(hits), make_cfg(SHOP))
    col.collect([SHOP])
    with db.connect() as conn:
        stored = {r[0] for r in conn.execute("SELECT product_id FROM raw_products")}
    assert stored == {"shop-a_shop-a_a1"}
    assert col.stats.excluded["brand_unwanted"] == 1


def test_processing_hides_unwanted_brand_in_name_when_brand_is_empty(db, cdb):  # noqa: F811
    db.add_unwanted_brand("架空ブランド", ["KAKU"], "unneeded", None)
    from app.brand_master import clear_unwanted_cache

    clear_unwanted_cache()
    proc = processor(cdb)
    assert proc.publish(hit("k1", brand=None, name="KAKU シャツ")) == (False, "hidden_brand")
    assert proc.publish(hit("k2", brand=(9100, "Kaku"), name="シャツ")) == (False, "hidden_brand")
    # 単語の区切りがないものは外さない（KAKUTEI のような別の語）
    assert proc.publish(hit("k3", brand=None, name="KAKUTEI シャツ"))[1] != "hidden_brand"
