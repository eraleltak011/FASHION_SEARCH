"""ブランドマスタの対象の性別（gender。2026-12-11 追加、まだ判定には使わない）。"""

import app.brand_master as bm


def test_gender_from_yaml_and_additions(monkeypatch):
    monkeypatch.setattr(
        bm, "additions", lambda: [("FICTION LADIES", ["フィクションレディース"], "women")]
    )
    brands = bm.load_brands()
    by_name = {b["name"]: b for b in brands}
    assert by_name["FICTION LADIES"]["gender"] == "women"
    # brands.yaml で書いていないブランドは None
    assert all("gender" in b for b in brands)
    assert by_name["F/CE."]["gender"] is None


def test_gender_does_not_change_rule_signature(monkeypatch):
    monkeypatch.setattr(bm, "additions", lambda: [("X", [], None)])
    a = bm.signature()
    monkeypatch.setattr(bm, "additions", lambda: [("X", [], "women")])
    assert bm.signature() == a  # 対象の性別を変えても加工し直さない


def test_hidden_brands_are_left_out(tmp_path):
    """非表示ブランド（config/hidden_brands.yaml）は、名前か別名が当たればマスタから外す（2026-12-13）。"""
    from app.brand_master import hidden_keys, load_brands

    (tmp_path / "brands.yaml").write_text(
        "brands:\n- name: KEEP\n  aliases: [KEEP]\n- name: DROP\n  aliases: [DROP, ドロップ]\n",
        encoding="utf-8",
    )
    (tmp_path / "hidden_brands.yaml").write_text(
        "brands:\n- name: ドロップ\n  reason: unneeded\n", encoding="utf-8"
    )
    assert [b["name"] for b in load_brands(tmp_path)] == ["KEEP"]
    assert hidden_keys(tmp_path) == frozenset({"ドロップ"})
