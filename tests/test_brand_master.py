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
