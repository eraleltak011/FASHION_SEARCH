"""ブランドマスタ（DB の brands。2026-12-19 に一本化）。架空のデータだけを使う。"""

import app.brand_master as bm


def _auto(name, aliases=(), gender=None, origin="auto", **kw):
    return {
        **dict.fromkeys(bm.FIELDS),
        "name": name,
        "aliases": list(aliases),
        "origin": origin,
        "priority": "normal",
        "yahoo_brand_ids": [],
        "gender": gender,
        "unwanted": False,
        "extra": {},
        **kw,
    }


def test_gender_from_manual_and_auto(monkeypatch):
    fixture = bm.yaml_rows(bm.FALLBACK_DIR)
    monkeypatch.setattr(
        bm,
        "rows",
        lambda config_dir=bm.CONFIG: [
            *fixture,
            _auto("FICTION LADIES", ["フィクションレディース"], "women"),
        ],
    )
    by_name = {b["name"]: b for b in bm.load_brands()}
    assert by_name["FICTION LADIES"]["gender"] == "women"
    assert by_name["FICTION LADIES"]["auto"] is True
    assert by_name["F/CE."]["gender"] is None  # 書いていないブランドは None


def test_gender_and_unwanted_do_not_change_rule_signature(monkeypatch):
    rows = [_auto("X")]
    monkeypatch.setattr(bm, "rows", lambda config_dir=bm.CONFIG: rows)
    a = bm.signature()
    rows[0] = _auto("X", gender="women", unwanted=True)
    assert bm.signature() == a  # 性別・不要の印を変えても加工し直さない
    rows[0] = _auto("X", ["エックス"])
    assert bm.signature() != a  # 別名が変われば加工し直す


def test_unwanted_and_name_only_are_left_out(tmp_path):
    """不要ブランドは、名前か別名が当たればマスタから外す。マスタにない名前は印だけの行。"""
    (tmp_path / "brands.yaml").write_text(
        "brands:\n- name: KEEP\n  aliases: [KEEP]\n- name: DROP\n  aliases: [DROP, ドロップ]\n",
        encoding="utf-8",
    )
    (tmp_path / "hidden_brands.yaml").write_text(
        "brands:\n- name: ドロップ\n  reason: unneeded\n- name: 店名\n  reason: not_brand\n",
        encoding="utf-8",
    )
    assert [b["name"] for b in bm.load_brands(tmp_path)] == ["KEEP"]
    assert bm.hidden_keys(tmp_path) == frozenset({"drop", "ドロップ", "店名"})
    origins = {r["name"]: r["origin"] for r in bm.rows(tmp_path)}
    assert origins == {"KEEP": "manual", "DROP": "manual", "店名": "name_only"}


def test_auto_brand_with_manual_alias_is_not_shown(monkeypatch):
    fixture = bm.yaml_rows(bm.FALLBACK_DIR)
    monkeypatch.setattr(bm, "rows", lambda config_dir=bm.CONFIG: [*fixture, _auto("f/ce")])
    assert [b["name"] for b in bm.load_brands() if b["name"] == "f/ce"] == []


def test_upsert_logs_changes_and_snapshot(db, tmp_path):
    with db.connect() as conn:
        bm.upsert(conn, _auto("架空", ["カクウ"]), actor="test")
        bm.upsert(conn, {"name": "架空", "group": "tech_outdoor"}, actor="test")
        bm.upsert(conn, {"name": "架空", "group": "tech_outdoor"}, actor="test")  # 変わらない
        log = conn.execute(
            "SELECT action, before IS NULL, after->>'group' FROM brand_changes ORDER BY id"
        ).fetchall()
        path = bm.snapshot(conn, tmp_path / "snap")
    assert log == [("upsert", True, None), ("upsert", False, "tech_outdoor")]
    assert path is not None and "架空" in (tmp_path / "snap" / "brands-latest.yaml").read_text()


def test_cli_set_adds_manual_brand_and_rejects_slug_clash(db, tmp_path, monkeypatch):
    import pytest

    from collection.brand_admin import set_brand
    from collection.config import ConfigError

    monkeypatch.setattr(bm, "SNAPSHOT_DIR", tmp_path)
    out = set_brand(
        db, "架空テスト", aliases=["カクウテスト"], group="tech_outdoor", priority="pick"
    )
    assert {"aliases", "group", "priority"} <= set(out["changed"])
    bm.invalidate()
    me = next(b for b in bm.load_brands() if b["name"] == "架空テスト")
    assert (me["group"], me["priority"], me["auto"]) == ("tech_outdoor", "pick", False)
    with pytest.raises(ConfigError):
        set_brand(db, "架空テスト!")  # ブランドページの URL（slug）が「架空テスト」と同じ
