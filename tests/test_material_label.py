"""素材の組み合わせの表示名（app/material_label.py・config/material_labels.yaml）。架空の例。"""

from fastapi.testclient import TestClient

from app.extraction import (
    FABRIC_LABELS,
    FABRICS,
    MATERIAL_LABELS,
    MATERIALS,
    extract_all,
    part_kind,
)
from app.main import app
from app.material_label import judge, main_composition
from app.models.product import Evidence, MaterialComponent


def _c(material, percent=None, part=None):
    return MaterialComponent(
        material=material,
        percent=percent,
        part=part,
        evidence=Evidence(source_field="description", snippet="-"),
    )


def _label(mats, cats):
    r = judge(mats, cats)
    return r.label if r else None


def test_cotton_polyester_depends_on_category():
    tc = [_c("cotton", 65), _c("polyester", 35)]
    assert _label(tc, ["pants", "chino"]) == "TC"
    assert _label(tc, ["tops", "sweat"]) == "ポリ混"
    assert _label(tc, ["tops", "tshirt"]) == "ポリ混"
    assert _label(tc, ["tops", "hoodie"]) == "ポリ混"
    # スウェットパンツはパンツでも「ポリ混」（上の行が先）
    assert _label(tc, ["pants", "sweatpants"]) == "ポリ混"
    assert _label(tc, ["tops", "shirt"]) == "TC"
    assert _label(tc, ["outer", "jacket"]) == "TC"
    # 決めていないカテゴリには付けない
    assert _label(tc, ["tops", "knit"]) is None


def test_single_material_100():
    assert _label([_c("cotton", 100)], ["tops", "tshirt"]) == "綿100"
    assert _label([_c("wool", 100)], ["tops", "knit"]) == "ウール100"
    assert _label([_c("cotton", 95)], ["tops", "tshirt"]) is None
    # 混率が書いていなければ 100 とみなさない
    assert _label([_c("cotton")], ["tops", "tshirt"]) is None


def test_nylon_cotton_any_category():
    assert _label([_c("nylon", 60), _c("cotton", 40)], ["outer", "jacket"]) == "ナイロン混"
    assert _label([_c("cotton", 60), _c("nylon", 40)], ["pants", "cargo"]) == "ナイロン混"


def test_extra_material_does_not_match():
    mats = [_c("cotton", 60), _c("polyester", 35), _c("polyurethane", 5)]
    assert _label(mats, ["pants"]) is None


def test_main_part_only():
    # リブ・ポケットは見ない
    mats = [_c("cotton", 100, "本体"), _c("cotton", 95, "リブ"), _c("polyurethane", 5, "リブ")]
    assert _label(mats, ["tops", "sweat"]) == "綿100"
    # 主な部位が2つ → 先に出てきた部位
    mats = [_c("nylon", 100, "表地"), _c("polyester", 100, "中綿")]
    assert main_composition(mats) == {"nylon": 100.0}
    # 部位なしで合計が 100% を超える（表地と中綿の区別が読めていない）→ 付けない
    mats = [_c("nylon", 100), _c("polyester", 100)]
    assert main_composition(mats) is None
    # 主な部位がない
    assert main_composition([_c("cotton", 100, "ポケット")]) is None


def test_mohair_extracted():
    e = extract_all("ニット", None, "素材：モヘア 60% ウール 30% ナイロン 10%")
    assert [(m.material, m.percent) for m in e.materials] == [
        ("mohair", 60.0),
        ("wool", 30.0),
        ("nylon", 10.0),
    ]


def test_labels_cover_every_material_and_fabric():
    assert list(MATERIAL_LABELS) == list(MATERIALS)
    assert list(FABRIC_LABELS) == list(FABRICS)


def test_part_kind():
    assert part_kind(None) == "main"
    for p in ("表地", "本体", "身頃", "shell", "Body", "FACE", "表地、裏地", "表地 / 裏地"):
        assert part_kind(p) == "main", p
    for p in ("裏地", "袖裏", "胴裏", "ライニング", "lining"):
        assert part_kind(p) == "lining", p
    for p in ("リブ", "ポケット", "別布", "中綿", "BACK"):
        assert part_kind(p) == "sub", p


def test_labels_js(monkeypatch):
    monkeypatch.delenv("BASIC_AUTH_USER", raising=False)
    monkeypatch.delenv("BASIC_AUTH_PASSWORD", raising=False)
    r = TestClient(app).get("/js/labels.js")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/javascript")
    assert 'export const MATERIALS = {"cotton": "コットン"' in r.text
    assert '"mohair": "モヘア"' in r.text
    assert "export const FABRICS = {" in r.text
    assert 'export const BLENDS = ["ポリ混", "TC", "ナイロン混", "綿100", "ウール100"]' in r.text


def test_search_by_blend_label(db):
    """素材の組み合わせ（綿100・TC など）で絞り込む。素材が読めていない商品は判定不可、
    読めていて表示名が違う・ない商品は不一致。"""
    from tests.test_storage import _insert

    def mat(name, pct):
        return {"material": name, "percent": pct, "part": None,
                "evidence": {"snippet": "x", "source_field": "description"}}  # fmt: skip

    _insert(db, "tc", materials=[mat("cotton", 65), mat("polyester", 35)],
            materials_status="found", material_label={"label": "TC",
            "materials": ["cotton", "polyester"]})  # fmt: skip
    _insert(db, "c100", materials=[mat("cotton", 100)], materials_status="found",
            material_label={"label": "綿100", "materials": ["cotton"]})  # fmt: skip
    _insert(db, "silk", materials=[mat("silk", 100)], materials_status="found")
    _insert(db, "unread")
    r = db.search_products(grouped=False, blend=["TC"])
    assert [p.source_product_id for p in r.products] == ["tc"]
    assert r.counts == {"match": 1, "unknown": 1}
    # 複数はどれかに当たる商品
    r = db.search_products(grouped=False, blend=["TC", "綿100"])
    assert sorted(p.source_product_id for p in r.products) == ["c100", "tc"]
    r = db.search_products(grouped=False, blend=["TC"], verdict="unknown")
    assert [p.source_product_id for p in r.products] == ["unread"]
