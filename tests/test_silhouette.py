"""パンツのシルエット（config/silhouette.yaml）の判定と検索のテスト。

値はすべて架空。実APIは呼ばない。
"""

import pytest
from fastapi.testclient import TestClient

from app.models.product import Measurement, Product
from app.silhouette import apply_silhouette, judge, load_rules, middle_size
from tests.test_storage import _insert


def ms(*rows: dict) -> list[Measurement]:
    return [Measurement(size=str(i), **r) for i, r in enumerate(rows)]


def one(hem=None, thigh=None, notes=()) -> list[Measurement]:
    return ms({"hem_width_cm": hem, "thigh_width_cm": thigh, "notes": list(notes)})


def tag(name="PANTS", measurements=()):
    s = judge(name, list(measurements))
    return (s.value, s.source, s.estimated) if s else None


# ------------------------------------------------------------------ 実寸（裾幅あり）
@pytest.mark.parametrize(
    ("hem", "thigh", "want"),
    [
        (24, 40, "wide"),  # 裾幅 24 以上 → ワイド
        (24, None, "wide"),
        (23.9, 30, "straight"),  # 24 未満はワイドにしない
        (23.9, None, "straight"),
        (18, 31, "slim"),  # 裾幅 18 以下 かつ わたり 31 以下
        (18.1, 25, "straight"),  # 裾が 18 を超える → スリムにしない（比 0.72）
        (18.1, 31, "tapered"),  # スリムは外れ、比 0.584 < 0.6 → テーパード
        (18, 31.1, "tapered"),  # わたりが 31 を超える → 比 0.579 < 0.6 → テーパード
        (18, None, "slim"),  # わたりがなくても裾幅 18 以下ならスリム（2026-12-11 ユーザー決定）
        (18.1, None, "straight"),  # わたりがないとテーパードは判定できない
        (21, 35, "straight"),  # 比 0.6 ちょうど → テーパードにしない
        (20.9, 35, "tapered"),  # 比 0.597 < 0.6
    ],
)
def test_measured_rules(hem, thigh, want):
    assert tag(measurements=one(hem, thigh)) == (want, "measured", False)


def test_measured_beats_name():
    """裾幅の実寸があれば商品名の語より実寸を使う。"""
    assert tag("WIDE PANTS", one(20, 30)) == ("straight", "measured", False)


def test_middle_size_by_waist():
    """ウエスト順に並べた真ん中の行で判定する（書かれた順ではない）。"""
    rows = ms(
        {"waist_cm": 90, "hem_width_cm": 26, "thigh_width_cm": 36},
        {"waist_cm": 70, "hem_width_cm": 19, "thigh_width_cm": 30},
        {"waist_cm": 80, "hem_width_cm": 22, "thigh_width_cm": 33},
    )
    assert middle_size(rows).waist_cm == 80
    assert tag(measurements=rows) == ("straight", "measured", False)
    # 偶数のときは小さいほうの真ん中
    assert middle_size(rows + ms({"waist_cm": 100})).waist_cm == 80


def test_circumference_is_halved():
    """一周の長さのまま残った値（:circumference）は2で割る。換算済み（from_circumference）はそのまま。"""
    assert tag(measurements=one(48, 70, ["hem_width_cm:circumference"])) == (
        "wide",
        "measured",
        False,
    )
    assert tag(measurements=one(23, 30, ["hem_width_cm:from_circumference"])) == (
        "straight",
        "measured",
        False,
    )


# ------------------------------------------------------------------ 推定（裾幅なし）
@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("Baggy Denim", "wide"),
        ("フレアパンツ", "wide"),
        ("ＷＩＤＥ　ＳＬＡＣＫＳ", "wide"),  # 全角も読む
        ("Jogger Pants", "tapered"),
        ("バルーンパンツ", "tapered"),
        ("スリムテーパード", "tapered"),  # ワイド → テーパード → スリム → ストレートの順
        ("SKINNY JEANS", "slim"),
        ("narrow chino", "slim"),
        ("ストレートデニム", "straight"),
    ],
)
def test_name_words(name, want):
    assert tag(name, one(None, 40)) == (want, "name", True)  # わたりより名前を優先


def test_thigh_only():
    assert tag("PANTS", one(None, 38)) == ("wide", "thigh", True)
    assert tag("PANTS", one(None, 37.9)) is None
    assert tag("PANTS", one(None, 30)) == ("slim", "thigh", True)
    assert tag("PANTS", one(None, 30.1)) is None


def test_nothing_is_none():
    assert tag("PANTS", []) is None
    assert tag("PANTS", one(None, None)) is None
    assert tag(None, []) is None


def test_rules_come_from_config():
    r = load_rules()
    assert (r.wide_min_hem, r.slim_max_hem, r.slim_max_thigh, r.tapered_max_ratio) == (
        24,
        18,
        31,
        0.6,
    )
    assert (r.thigh_wide_min, r.thigh_slim_max) == (38, 30)


def test_rule_files_include_config():
    from collection.processors.common import RULE_FILES

    assert "config/silhouette.yaml" in RULE_FILES and "app/silhouette.py" in RULE_FILES


# ------------------------------------------------------------------ 対象カテゴリ
@pytest.mark.parametrize(
    ("cats", "tagged"),
    [
        (["pants", "denim"], True),
        (["pants", "shorts"], False),
        (["onepiece", "skirt"], False),
        (["tops"], False),
    ],
)
def test_apply_only_to_pants(cats, tagged):
    p = Product(source="t", product_name="WIDE", own_category_ids=cats)
    apply_silhouette(p)
    assert (p.silhouette is not None) is tagged


def test_build_product_tags_silhouette():
    """正規化（build_product）で付く。"""
    from app.normalize import build_product
    from app.providers.yahoo import YHit

    hit = YHit.model_validate(
        {
            "name": "Sample Wide Trousers",
            "description": "サイズ M ウエスト80 わたり幅34 裾幅25",
            "genreCategory": {"id": 1, "name": "パンツ", "depth": 2},
            "parentGenreCategories": [{"id": 2, "name": "メンズファッション", "depth": 1}],
        }
    )
    p = build_product(hit)
    assert "pants" in p.own_category_ids
    assert p.silhouette is not None
    assert (p.silhouette.value, p.silhouette.source) == ("wide", "measured")


# ------------------------------------------------------------------ 検索
def _sil(value, estimated):
    source = "name" if estimated else "measured"
    return {"value": value, "source": source, "estimated": estimated}


def test_search_filter_and_estimated(monkeypatch, db):
    import app.main as m

    _insert(db, "w", silhouette=_sil("wide", False))
    _insert(db, "we", silhouette=_sil("wide", True))
    _insert(db, "s", silhouette=_sil("straight", False))
    _insert(db, "t", silhouette=_sil("tapered", False))
    _insert(db, "none", silhouette=None)
    _insert(db, "short", categories=("pants", "shorts"), silhouette=None)
    _insert(db, "top", categories=("tops",))
    ids = lambda r: sorted(p.source_product_id for p in r.products)  # noqa: E731

    r = db.search_products(silhouettes=["wide", "straight"], grouped=False)
    assert ids(r) == ["s", "w", "we"]
    # シルエットなしは判定不可。ショーツ・上着は対象外
    assert r.counts == {"match": 3, "unknown": 1}
    # 推定を含めない → 推定は一致にしない（判定不可へ）
    r = db.search_products(silhouettes=["wide"], silhouette_estimated=False, grouped=False)
    assert ids(r) == ["w"]
    u = db.search_products(
        silhouettes=["wide"], silhouette_estimated=False, grouped=False, verdict="unknown"
    )
    assert ids(u) == ["none", "we"]

    svc = type("S", (), {"repo": db, "purge": lambda self, days: None})()
    monkeypatch.setattr(m, "_service", svc)
    with TestClient(m.app) as c:
        res = c.get("/api/search", params={"silhouette": "straight,wide", "grouped": "false"})
        assert res.status_code == 200
        assert {p["source_product_id"] for p in res.json()["products"]} == {"s", "w", "we"}
        res = c.get(
            "/api/search",
            params=[("silhouette", "wide"), ("silhouette", "tapered"),
                    ("silhouette_estimated", "false"), ("grouped", "false")],
        )  # fmt: skip
        assert {p["source_product_id"] for p in res.json()["products"]} == {"t", "w"}
        assert c.get("/api/search", params={"silhouette": "baggy"}).status_code == 400
        detail = c.get("/api/products/test/w").json()["product"]
        assert detail["silhouette"] == {"value": "wide", "source": "measured", "estimated": False}
