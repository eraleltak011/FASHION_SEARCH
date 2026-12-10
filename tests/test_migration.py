"""旧データ（products.raw_hit）の移行のテスト。架空の商品だけを使う（実APIは呼ばない）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from psycopg.types.json import Jsonb

from collection import migration
from collection.migration import MigrationError
from collection.processors.common import Processor, product_columns, raw_row_from_hit
from collection.repository import CollectionRepository, RawRow
from tests.test_collection import MASTERS, hit, make_cfg

NOW = datetime.now(UTC).replace(microsecond=0)
AT = NOW - timedelta(days=2)


@pytest.fixture
def cdb(db):
    with db.connect() as conn:
        conn.execute("TRUNCATE product_groups, group_candidates, group_decisions")
    return CollectionRepository(db)


def proc(cdb):
    return Processor(cdb, make_cfg(), masters=MASTERS)


def legacy(db, cdb, hits, *, at=AT, tweak=None, group=None):
    """旧方式で保存された状態を作る: products に加工結果と raw_hit がある（RAW・加工状態はない）。"""
    p = proc(cdb)
    for h in hits:
        row = raw_row_from_hit(h, at)
        raw = RawRow("yahoo", row["product_id"], row["external_shop_id"], h, "", "", at, at, at)
        product, _, _ = p.build(raw, {})
        cols = product_columns(product, raw)
        if tweak:
            tweak(cols)
        with db.connect() as conn:
            conn.execute(
                """
                INSERT INTO products (source, source_product_id, brand, brand_id, shop_id, price,
                    condition, in_stock, product, raw_hit, first_seen_at, fetched_at,
                    own_category_id, own_category_ids, gender, master_brand, sale_kind,
                    discount_rate, sale_period_end)
                VALUES (%(source)s, %(id)s, %(brand)s, %(brand_id)s, %(shop_id)s, %(price)s,
                    %(condition)s, %(in_stock)s, %(product)s, %(raw_hit)s, %(first_seen)s,
                    %(fetched)s, %(cat)s, %(cats)s, %(gender)s, %(master_brand)s, %(sale_kind)s,
                    %(discount)s, %(sale_end)s)
                """,
                {**cols, "product": Jsonb(cols["product"]), "raw_hit": Jsonb(h)},
            )
    if group:
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO product_groups (id, group_key, method, offer_count, shop_count, "
                "updated_at) VALUES (1, %s, 'model', 2, 1, now())",
                (group,),
            )
            conn.execute("UPDATE products SET group_id = 1, group_status = 'confirmed'")


def one(db, sql, *args):
    with db.connect() as conn:
        return conn.execute(sql, args).fetchone()


def run_all(db, cdb):
    """snapshot → copy → verify-copy → baseline → process → verify。"""
    migration.snapshot(db, cdb, "before")
    migration.copy(db, cdb, apply=True)
    migration.verify_copy(db, cdb, apply=True)
    migration.baseline(db, cdb, make_cfg(), apply=True, processor=proc(cdb))
    stats = proc(cdb).run()
    return stats, migration.verify(db, cdb, retention_days=7)


WOOL = {
    "material": "wool",
    "percent": 100.0,
    "part": None,
    "evidence": {"source_field": "description", "snippet": "毛100%"},
}


def stale_materials(cols):
    cols["product"]["materials"] = [WOOL]
    cols["product"]["materials_status"] = "found"


# ---------------------------------------------------------------------------
# 段階ごとの冪等性・再開
# ---------------------------------------------------------------------------
def test_copy_is_idempotent_resumable_and_keeps_dates(db, cdb):
    legacy(db, cdb, [hit(f"p{i}") for i in range(5)])
    dry = migration.copy(db, cdb)
    assert dry["copied"] == 5 and one(db, "SELECT count(*) FROM raw_products")[0] == 0
    first = migration.copy(db, cdb, apply=True, limit=2)  # 途中で止まった
    assert first["checked"] == 2 and migration.pending(db)["uncopied"] == 3
    migration.copy(db, cdb, apply=True)  # 続きから
    again = migration.copy(db, cdb, apply=True)
    assert again["checked"] == 0  # 2回目は何もしない
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 5
    # 取得日時は旧データのまま（保持期限を延ばさない）
    first_seen, last_seen, fetched = one(
        db, "SELECT min(first_seen_at), max(last_seen_at), max(fetched_at) FROM raw_products"
    )
    assert first_seen == last_seen == fetched == AT
    # コピーでは raw_hit を消さない
    assert one(db, "SELECT count(*) FROM products WHERE raw_hit IS NOT NULL")[0] == 5


def test_copy_batch_is_atomic_when_interrupted(db, cdb, monkeypatch):
    legacy(db, cdb, [hit(f"p{i}") for i in range(4)])
    real = cdb.upsert_raw
    calls = {"n": 0}

    def flaky(provider, rows, *, conn=None):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("中断")
        return real(provider, rows, conn=conn)

    monkeypatch.setattr(cdb, "upsert_raw", flaky)
    with pytest.raises(RuntimeError):
        migration.copy(db, cdb, apply=True, batch=2)
    # 1バッチ目は RAW と記録の両方、2バッチ目はどちらもない
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 2
    assert one(db, "SELECT count(*) FROM legacy_migration")[0] == 2
    monkeypatch.setattr(cdb, "upsert_raw", real)
    migration.copy(db, cdb, apply=True, batch=2)
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 4
    assert migration.pending(db)["uncopied"] == 0


def test_copy_does_not_overwrite_newer_raw(db, cdb):
    legacy(db, cdb, [hit("p1", price=10000)])
    newer = NOW
    cdb.upsert_raw("yahoo", [raw_row_from_hit(hit("p1", price=8000), newer)])
    res = migration.copy(db, cdb, apply=True)
    assert res["superseded"] == 1
    assert one(db, "SELECT price, fetched_at FROM raw_products")[0:2] == (8000, newer)


def test_verify_copy_detects_mismatch_and_is_resumable(db, cdb):
    legacy(db, cdb, [hit("p1"), hit("p2")])
    migration.copy(db, cdb, apply=True)
    with db.connect() as conn:  # コピーの後で RAW が壊れた（別の内容になった）
        conn.execute("UPDATE raw_products SET content_hash = 'broken' WHERE product_id LIKE '%p2'")
    dry = migration.verify_copy(db, cdb)
    assert dry["verified"] == 1 and dry["mismatch_content_hash"] == 1
    assert one(db, "SELECT count(*) FROM legacy_migration WHERE verify_status IS NOT NULL")[0] == 0
    migration.verify_copy(db, cdb, apply=True)
    assert migration.verify_copy(db, cdb, apply=True).get("verified", 0) == 0  # 照合済みは飛ばす
    statuses = dict(
        db.connect().execute("SELECT source_product_id, verify_status FROM legacy_migration")
    )
    assert statuses["shop-a_shop-a_p1"] == "verified"
    assert statuses["shop-a_shop-a_p2"].startswith("mismatch:")


# ---------------------------------------------------------------------------
# 既存の加工結果の維持（無条件に再加工しない）
# ---------------------------------------------------------------------------
def test_baseline_keeps_current_results_and_marks_only_stale(db, cdb):
    legacy(db, cdb, [hit("p1", desc="綿100%"), hit("p2", desc="綿100%")])
    with db.connect() as conn:  # p2 だけ古いルールの結果（素材が違う）
        (product,) = conn.execute(
            "SELECT product FROM products WHERE source_product_id LIKE '%p2'"
        ).fetchone()
        product["materials"] = [WOOL]
        conn.execute(
            "UPDATE products SET product = %s WHERE source_product_id LIKE '%%p2'",
            (Jsonb(product),),
        )
    migration.copy(db, cdb, apply=True)
    migration.verify_copy(db, cdb, apply=True)
    res = migration.baseline(db, cdb, make_cfg(), apply=True, processor=proc(cdb))
    assert res["current"] == 1 and res["stale"] == 1
    assert res["stale_fields"] == {"materials": 1}
    st = dict(
        db.connect().execute("SELECT source_product_id, baseline_status FROM legacy_migration")
    )
    assert st["shop-a_shop-a_p1"] == "current" and st["shop-a_shop-a_p2"] == "stale:materials"
    # 再実行しても何もしない（初期化済み）
    assert migration.baseline(db, cdb, make_cfg(), apply=True, processor=proc(cdb)) == {
        "mode": "apply",
        "stale_fields": {},
        "examples": [],
        "rules_version": proc(cdb).version,
    }
    # process は要再加工の商品だけを加工し直す
    stats = proc(cdb).run()
    assert stats.processed == 1
    mats = dict(
        db.connect().execute(
            "SELECT source_product_id, product->'materials'->0->>'material' FROM products"
        )
    )
    assert mats == {"shop-a_shop-a_p1": "cotton", "shop-a_shop-a_p2": "cotton"}


def test_identifiers_groups_and_favorites_survive_migration(db, cdb, monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as m

    legacy(db, cdb, [hit("p1"), hit("p2")], group="model:alpha:x1")
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO group_decisions VALUES ('yahoo:a', 'yahoo:b', 'same', 'user', NULL, now())"
        )
        conn.execute("INSERT INTO brand_tags VALUES ('ALPHA', 'テストタグ')")
    (tags,) = one(db, "SELECT count(*) FROM brand_tags")
    stats, res = run_all(db, cdb)
    assert stats.processed == 0  # すべて現行の結果 → 加工し直さない
    assert res["ok"], res
    keys, gids = zip(
        *db.connect().execute("SELECT source_product_id, group_id FROM products ORDER BY 1"),
        strict=True,
    )
    assert keys == ("shop-a_shop-a_p1", "shop-a_shop-a_p2") and set(gids) == {1}
    assert one(db, "SELECT count(*) FROM group_decisions")[0] == 1
    assert one(db, "SELECT count(*) FROM brand_tags")[0] == tags
    # お気に入り（ブラウザに「取得元:ID」で保存）から同じ商品を開ける
    svc = type("S", (), {"repo": db, "purge": lambda self, days: None})()
    monkeypatch.setattr(m, "_service", svc)
    with TestClient(m.app) as c:
        assert c.get("/api/products/yahoo/shop-a_shop-a_p1").status_code == 200


# ---------------------------------------------------------------------------
# raw_hit を空にする（明示的な別コマンド。条件を満たすものだけ）
# ---------------------------------------------------------------------------
def test_process_and_copy_never_clear_raw_hit(db, cdb):
    legacy(db, cdb, [hit("p1")], tweak=stale_materials)
    run_all(db, cdb)
    assert one(db, "SELECT count(*) FROM products WHERE raw_hit IS NOT NULL")[0] == 1


def test_clear_requires_verify_and_clears_only_unchanged_rows(db, cdb):
    legacy(db, cdb, [hit("p1"), hit("p2"), hit("p3")])
    migration.snapshot(db, cdb, "before")
    migration.copy(db, cdb, apply=True)
    migration.verify_copy(db, cdb, apply=True)
    migration.baseline(db, cdb, make_cfg(), apply=True, processor=proc(cdb))
    # verify の前は拒否
    assert "verify" in migration.clear_raw_hit(db, cdb)["refused"]
    with pytest.raises(MigrationError):
        migration.clear_raw_hit(db, cdb, apply=True)
    assert migration.verify(db, cdb, retention_days=7)["ok"]
    # 照合の後で p2 の raw_hit が、p3 の RAW が変わった → どちらも消さない
    with db.connect() as conn:
        conn.execute(
            'UPDATE products SET raw_hit = raw_hit || \'{"name": "x"}\' '
            "WHERE source_product_id LIKE '%p2'"
        )
        conn.execute("UPDATE raw_products SET content_hash = 'other' WHERE product_id LIKE '%p3'")
    dry = migration.clear_raw_hit(db, cdb)
    assert dry["clearable"] == 1 and dry["kept"] == {"raw_hit_changed": 1, "raw_changed": 1}
    res = migration.clear_raw_hit(db, cdb, apply=True)
    assert res["cleared"] == 1
    left = [
        r[0]
        for r in db.connect().execute(
            "SELECT source_product_id FROM products WHERE raw_hit IS NOT NULL ORDER BY 1"
        )
    ]
    assert left == ["shop-a_shop-a_p2", "shop-a_shop-a_p3"]
    assert migration.clear_raw_hit(db, cdb, apply=True)["cleared"] == 0  # 再実行しても同じ


def test_clear_refused_when_data_changed_after_verify(db, cdb):
    legacy(db, cdb, [hit("p1")])
    run_all(db, cdb)
    migration.mark_write(cdb, datetime.now(UTC) + timedelta(seconds=1))  # verify の後に加工した
    assert "もう一度" in migration.clear_raw_hit(db, cdb)["refused"]


def test_unintended_difference_blocks_clear(db, cdb):
    legacy(db, cdb, [hit("p1"), hit("p2")])
    migration.snapshot(db, cdb, "before")
    migration.copy(db, cdb, apply=True)
    migration.verify_copy(db, cdb, apply=True)
    migration.baseline(db, cdb, make_cfg(), apply=True, processor=proc(cdb))
    with db.connect() as conn:  # 加工し直していない商品の価格・ブランドが変わった（意図しない差分）
        conn.execute(
            "UPDATE products SET price = 1, master_brand = 'X' WHERE source_product_id LIKE '%p1'"
        )
    res = migration.verify(db, cdb, retention_days=7)
    assert not res["ok"]
    assert res["unintended"]["market"] == 1 and res["unintended"]["brand"] == 1
    assert res["examples"]["market"] == ["yahoo:shop-a_shop-a_p1"]
    assert "意図しない差分" in migration.clear_raw_hit(db, cdb)["refused"]


def test_verify_allows_reprocessed_and_expired_products(db, cdb):
    legacy(db, cdb, [hit("p1", desc="綿100%")], tweak=stale_materials)
    legacy(db, cdb, [hit("old")], at=NOW - timedelta(days=9))
    _, res = run_all(db, cdb)
    assert res["ok"], res["unintended"]
    assert res["allowed"]["materials_reprocessed"] == 1
    assert res["totals"]["materials_found"] == [1, 1]
    # 期限切れの商品が保持期限の削除で消えても、意図しない差分にはならない
    db.purge(7)
    res = migration.verify(db, cdb, retention_days=7)
    assert res["ok"] and res["allowed"]["expired"] == 1


# ---------------------------------------------------------------------------
# 旧方式と新方式を混ぜない・保持期限
# ---------------------------------------------------------------------------
def test_new_pipeline_waits_until_migration_is_baselined(db, cdb):
    legacy(db, cdb, [hit("p1")])
    with pytest.raises(MigrationError, match="移行が途中"):
        proc(cdb).run()
    migration.copy(db, cdb, apply=True)
    with pytest.raises(MigrationError):
        proc(cdb).run()  # 照合・初期化の前も動かない
    migration.verify_copy(db, cdb, apply=True)
    migration.baseline(db, cdb, make_cfg(), apply=True, processor=proc(cdb))
    assert proc(cdb).run().processed == 0


def test_cli_refuses_gated_commands_and_copy_without_backup(db, cdb, capsys, monkeypatch, tmp_path):
    from collection import cli, context

    legacy(db, cdb, [hit("p1")])

    real_open = context.open_context

    def fake_open():
        ctx = real_open()
        ctx.cfg = make_cfg()
        return ctx

    monkeypatch.setattr(cli, "open_context", fake_open)
    assert cli.main(["process"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "migration_pending"
    assert cli.main(["migrate", "copy", "--apply"]) == 1  # バックアップがない
    assert "バックアップ" in json.loads(capsys.readouterr().out)["message"]
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 0
    backups = tmp_path / "backups"  # RAW_DIR（tmp_path/raw）の隣
    backups.mkdir()
    (backups / "fashion_search-x.dump").write_bytes(b"x")
    assert cli.main(["migrate", "copy", "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["copied"] == 1
    assert cli.main(["migrate", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["next"] == "migrate verify-copy --apply"


def test_legacy_raw_hit_expires_with_retention_even_if_product_is_refreshed(db, cdb):
    old = NOW - timedelta(days=9)
    legacy(db, cdb, [hit("p1")], at=old)
    migration.copy(db, cdb, apply=True)
    migration.verify_copy(db, cdb, apply=True)
    migration.baseline(db, cdb, make_cfg(), apply=True, processor=proc(cdb))
    cdb.upsert_raw("yahoo", [raw_row_from_hit(hit("p1"), NOW)])  # 新しい収集で再取得
    proc(cdb).run()
    assert one(db, "SELECT fetched_at FROM products")[0] == NOW
    counts = db.purge(7)
    assert counts["legacy_raw_hit"] == 1  # 古い raw_hit は取得から7日で空にする
    assert one(db, "SELECT raw_hit IS NULL, fetched_at FROM products") == (True, NOW)


# ---------------------------------------------------------------------------
# 判断の候補を絞る（情報なし・矛盾・読めない を分ける）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("desc", "status", "reason"),
    [
        ("シンプルなジャケットです", "unknown", "absent"),
        ("着丈は画像をご確認ください", "unknown", "see_image"),
        ("身幅はゆったりめ", "unknown", "mention_only"),
        ("サイズ M 着丈 七十 / L 着丈 七十二 寸法 M:70x52", "review", "unparsed"),
    ],
)
def test_measurement_reasons(db, cdb, monkeypatch, desc, status, reason):
    from collection.processors import common

    real = common.build_product

    def no_measure(*a, **k):
        p = real(*a, **k)
        if p.measurements_status == "found":
            p.measurements, p.measurements_status = [], "not_found"
        return p

    monkeypatch.setattr(common, "build_product", no_measure)
    cdb.upsert_raw("yahoo", [raw_row_from_hit(hit("p1", desc=desc), AT)])
    proc(cdb).run()
    (units,) = one(db, "SELECT units FROM product_processing")
    assert (units["measurements"]["status"], units["measurements"]["reason"]) == (status, reason)


def test_material_conflict_and_summary(db, cdb, monkeypatch):
    from app.models.product import Evidence, MaterialComponent
    from collection.processors import common

    ev = Evidence(source_field="description", snippet="綿100% ポリエステル100%")

    real = common.build_product

    def doubled(*a, **k):
        p = real(*a, **k)
        if "p2" in (p.source_product_id or "") or "二重" in (p.product_name or ""):
            p.materials = [
                MaterialComponent(material="cotton", percent=100, evidence=ev),
                MaterialComponent(material="polyester", percent=100, evidence=ev),
            ]
            p.materials_status = "found"
        return p

    monkeypatch.setattr(common, "build_product", doubled)
    cdb.upsert_raw(
        "yahoo",
        [
            raw_row_from_hit(hit("p1", desc="綿100%"), AT),
            raw_row_from_hit(
                hit("p2", name="ALPHA 二重の組成", desc="素材 綿100% ポリエステル100%"), AT
            ),
            raw_row_from_hit(hit("p3", seller="shop-b", desc="素材は綿です"), AT),
        ],
    )
    proc(cdb).run()
    s = cdb.unit_summary()
    mats = s["by_reason"]["materials"]
    assert mats["processed"]["extracted"] == 1
    assert mats["review"]["conflict"] == 1  # 合計 200% → 矛盾として判断の候補
    assert s["review_by_shop"]["shop-a"]["materials"] == 1


def test_first_grouping_of_ungrouped_products_is_allowed_but_breaking_a_group_is_not(db, cdb):
    legacy(db, cdb, [hit("p1"), hit("p2"), hit("p3")])
    with db.connect() as conn:  # p1・p2 はまとめ済み、p3 は前回のまとめの後に集めた（グループなし）
        conn.execute(
            "INSERT INTO product_groups (id, group_key, method, offer_count, shop_count, "
            "updated_at) VALUES (1, 'model:alpha:x1', 'model', 2, 1, now()), "
            "(2, 'item:yahoo:shop-a_shop-a_p3', 'single', 1, 1, now())"
        )
        conn.execute("UPDATE products SET group_id = 1 WHERE source_product_id NOT LIKE '%p3'")
    migration.snapshot(db, cdb, "before")
    with db.connect() as conn:  # p3 が初めてまとめられ、p1 のグループに入った
        conn.execute("UPDATE products SET group_id = 1")
    res = migration.verify(db, cdb, retention_days=7)
    assert res["allowed"]["group_first_assigned"] == 1
    assert "group" not in res["unintended"]
    with db.connect() as conn:  # まとめ済みの p2 がグループから外れた → 意図しない
        conn.execute("UPDATE products SET group_id = 2 WHERE source_product_id LIKE '%p2'")
        conn.execute("UPDATE products SET group_id = NULL WHERE source_product_id LIKE '%p3'")
    res = migration.verify(db, cdb, retention_days=7)
    assert res["unintended"]["group"] == 1
