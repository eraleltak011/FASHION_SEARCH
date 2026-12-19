"""不要ブランド（DB の brands.unwanted。2026-12-19 ユーザー要望）。架空のデータだけを使う。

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


def _unwanted(db, name, aliases):
    from app import brand_master

    with db.connect() as conn:
        brand_master.upsert(conn, {"name": name, "aliases": aliases, "origin": "manual"}, actor="t")
    db.add_unwanted_brand(name, "unneeded", None)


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

    # マスタの別名で登録すると正式名の行に印をつけ、取得元のブランド名が別名に当たる商品も外す
    from app import brand_master

    with db.connect() as conn:
        brand_master.upsert(
            conn,
            {"name": "架空ブランド", "aliases": ["Kaku Brand"], "unwanted": False},
            actor="test",
        )
    assert db.add_unwanted_brand("kaku brand", "unneeded", None) == ("架空ブランド", 1)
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
    assert (
        me["unwanted"] is True and me["origin"] == "name_only" and me["aliases"] == ["Kaku Brand"]
    )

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
        flag, reason = conn.execute(
            "SELECT unwanted, unwanted_reason FROM brands WHERE name = '架空ブランド'"
        ).fetchone()
        actions = [a for (a,) in conn.execute("SELECT action FROM brand_changes ORDER BY id")]
    assert needs == {"a": True, "b": True, "c": False} and flag is False
    assert reason == "unneeded"  # 解除しても理由は残す（画面の「解除したもの」）
    assert actions == ["unwanted", "upsert", "unwanted", "restore"]
    assert "架空ブランド" not in hidden_keys()


def test_register_rejects_empty_name(client, db):  # noqa: F811
    assert client.post("/api/debug/unwanted-brands", json={"name": "   "}).status_code == 422
    assert client.post("/api/debug/unwanted-brands", json={"name": ""}).status_code == 422


def test_import_legacy_merges_and_is_idempotent(db, tmp_path):
    """以前の置き場所（YAML・brand_additions・unwanted_brands）を brands に1回だけ取り込む。"""
    from app import brand_master
    from collection.brand_admin import import_legacy

    (tmp_path / "brands.yaml").write_text(
        "brands:\n- name: MANUAL\n  aliases: [MANUAL, マニュアル]\n  group: tech_outdoor\n"
        "  priority: top\n  yahoo_brand_ids: [1]\n  verified: 2026-12-10\n",
        encoding="utf-8",
    )
    (tmp_path / "hidden_brands.yaml").write_text(
        "brands:\n- name: 店名\n  reason: not_brand\n", encoding="utf-8"
    )
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO brand_additions (name, aliases, source, shop_id, products) VALUES "
            "('AUTO', '[\"オート\"]', 'colorme', 'cm-x', 3), "
            "('manual', '[]', 'colorme', 'cm-x', 2)"
        )
        conn.execute(
            "INSERT INTO unwanted_brands (brand_name, aliases, unwanted, reason, source, updated_at) "
            "VALUES ('オート', '{}', true, 'unneeded', 'screen', now())"
        )
    assert import_legacy(db, tmp_path)["auto"] == 1  # 確認だけ（書かない）
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM brands").fetchone()[0] == 0
    brand_master.SNAPSHOT_DIR = tmp_path / "snap"
    try:
        out = import_legacy(db, tmp_path, apply=True)
        again = import_legacy(db, tmp_path, apply=True)  # 2回目は何もしない
        assert (again["manual"], again["auto"], again["name_only"]) == (0, 0, 0)
    finally:
        brand_master.SNAPSHOT_DIR = None
    assert out | {"apply": True} == {
        "apply": True, "manual": 1, "auto": 1, "name_only": 1, "unwanted": 2,
        "already": 0, "skipped_auto_same_as_manual": 1,
    }  # fmt: skip
    with db.connect() as conn:
        rows = {
            r[0]: r[1:]
            for r in conn.execute(
                "SELECT name, origin, unwanted, brand_group, yahoo_brand_ids, "
                "extra->>'verified' FROM brands"
            )
        }
    assert rows == {
        "MANUAL": ("manual", False, "tech_outdoor", [1], "2026-12-10"),
        "AUTO": ("auto", True, None, [], None),  # 画面で不要にした（別名で当たる）
        "店名": ("name_only", True, None, [], None),
    }


def test_yahoo_collection_skips_unwanted_brands(db, cdb, raw):  # noqa: F811
    _unwanted(db, "架空ブランド", ["KAKU"])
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
    _unwanted(db, "架空ブランド", ["KAKU"])
    from app.brand_master import clear_unwanted_cache

    clear_unwanted_cache()
    proc = processor(cdb)
    assert proc.publish(hit("k1", brand=None, name="KAKU シャツ")) == (False, "hidden_brand")
    assert proc.publish(hit("k2", brand=(9100, "Kaku"), name="シャツ")) == (False, "hidden_brand")
    # 単語の区切りがないものは外さない（KAKUTEI のような別の語）
    assert proc.publish(hit("k3", brand=None, name="KAKUTEI シャツ"))[1] != "hidden_brand"


def test_name_rule_skips_not_brand_and_common_words(db, cdb):  # noqa: F811
    """商品名から探すのは不要（unneeded）のブランド名だけ。ブランドではない名前（not_brand）と
    ふつうの語（CHROME など）は探さない（「NYLON CAMP SHIRT」を外していた。2026-12-19）。"""
    for name in ("CAMP", "CHROME"):
        _unwanted(db, name, [])
    with db.connect() as conn:
        conn.execute("UPDATE brands SET unwanted_reason = 'not_brand' WHERE name = 'CAMP'")
    from app.brand_master import clear_unwanted_cache

    clear_unwanted_cache()
    proc = processor(cdb)
    assert proc.publish(hit("c1", brand=None, name="NYLON CAMP SHIRT"))[1] != "hidden_brand"
    assert proc.publish(hit("c2", brand=None, name="CHROME ECO HORSE JACKET"))[1] != "hidden_brand"
    # ブランド欄に入っていれば、今までどおり外す
    assert proc.publish(hit("c3", brand=(9100, "CAMP"), name="シャツ")) == (False, "hidden_brand")
