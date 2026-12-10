"""パンツの丈（股下の実寸 → ショーツ）と、検索の丈の絞り込みのテスト。実APIは呼ばない。"""

from app.category_master import get_master
from app.models.product import CategoryAssignment, Measurement, Product
from tests.test_storage import _insert


def _pants(cid="chino", inseams=(), matched_by="genre:チノパンツ"):
    m = get_master()
    p = Product(source="test", source_product_id="x")
    p.own_category = CategoryAssignment(
        id=cid, name=m.nodes[cid].name, path=m.path(cid), matched_by=matched_by
    )
    p.own_category_ids = m.ancestors_and_self(cid)
    p.measurements = [Measurement(size=f"S{i}", inseam_cm=v) for i, v in enumerate(inseams)]
    return p


def test_short_inseam_makes_shorts_and_keeps_the_original_category():
    p = _pants(inseams=(22, 24.5))
    get_master().apply_length_rules(p)
    assert p.own_category.id == "shorts" and p.own_category.matched_by.startswith("inseam:24.5cm")
    assert {"pants", "chino", "shorts"} <= set(p.own_category_ids)  # チノでも探せる


def test_long_or_unknown_inseam_is_not_changed():
    for inseams in ((28, 31), (47,), ()):  # 1サイズでも30cmを超える / ワイド / 実寸なし
        p = _pants(inseams=inseams)
        get_master().apply_length_rules(p)
        assert p.own_category.id == "chino" and "shorts" not in p.own_category_ids


def test_long_pants_words_in_name_are_not_changed_by_inseam():
    p = _pants(cid="denim", inseams=(26,))
    p.product_name = "スリムストレートジーンズ 1108W"  # サイズ表の列ずれで股下が短く読めた例
    get_master().apply_length_rules(p)
    assert p.own_category.id == "denim" and "shorts" not in p.own_category_ids


def test_user_decision_and_other_groups_are_not_changed():
    p = _pants(inseams=(20,), matched_by="user:override")
    get_master().apply_length_rules(p)
    assert p.own_category.id == "chino"
    top = _pants(cid="tshirt", inseams=(20,))
    get_master().apply_length_rules(top)
    assert top.own_category.id == "tshirt"


def test_search_length_filter(db):
    _insert(db, "full", categories=("pants", "chino"))
    _insert(db, "short", categories=("pants", "chino", "shorts"))
    _insert(db, "top", categories=("tops",))
    ids = lambda **kw: {p.source_product_id for p in db.search_products(**kw).products}  # noqa: E731
    assert ids(length="shorts") == {"short"}
    assert ids(length="full") == {"full"}
    assert ids(category="pants") == {"full", "short"}
