"""在庫のカラーパレット（app/palette.py）。"""

from app.models.product import Product, Variant
from app.palette import listing_colors, listing_family_ids, palette


def _p(sid, *, stock=True, families=(), variants=None, sizes=()):
    p = Product(source="test", source_product_id=sid, price=1000)
    p.availability.item_in_stock = stock
    p.color_families = list(families)
    if variants is not None:
        p.variants = [Variant(color=c, size=s, in_stock=st, families=f) for c, s, st, f in variants]
        p.variants_status = "found"
        p.stock_sizes = list(sizes)
    return p


def test_listing_colors_rules():
    # 色×サイズの在庫: 在庫のあるバリエーションの色だけ（売り切れの紺は出さない）
    v = _p("v", families=["黒", "紺"], sizes=["M"],
           variants=[("BLACK", "M", True, ["黒"]), ("NAVY", "M", False, ["ネイビー"])])  # fmt: skip
    assert listing_colors(v) == (["黒"], True)
    # 色が1つだけの在庫ありの出品 → その色は在庫あり
    assert listing_colors(_p("one", families=["茶"])) == (["茶"], True)
    # 色が複数で色ごとの在庫が分からない → 在庫は分からない（推測しない）
    assert listing_colors(_p("multi", families=["黒", "白"])) == (["黒", "白"], False)
    # 売り切れの出品は使わない
    assert listing_colors(_p("sold", stock=False, families=["黒"])) == ([], False)


def test_group_palette_merges_listings_in_family_order():
    got = palette([_p("a", families=["白", "黒"]), _p("b", families=["黒"])])
    assert [(c.id, c.in_stock) for c in got] == [("black", True), ("white", False)]
    assert got[0].label == "ブラック" and got[0].swatch.startswith("#")
    assert listing_family_ids(_p("b", families=["黒"])) == ["black"]


def test_search_and_product_api_return_palettes(db, monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as m
    from tests.test_storage import _insert

    yes, no = {"item_in_stock": True}, {"item_in_stock": False}
    _insert(db, "blk", group_id=7, color_families=["黒"], availability=yes)
    _insert(db, "brn", group_id=7, color_families=["茶"], price=1200, availability=yes)
    _insert(db, "gone", group_id=7, color_families=["白"], in_stock=False, availability=no)
    (g,) = db.search_products(grouped=True).groups.values()
    assert [(c["id"], c["in_stock"]) for c in g["palette"]] == [("black", True), ("brown", True)]

    svc = type("S", (), {"repo": db, "purge": lambda self, days: None})()
    monkeypatch.setattr(m, "_service", svc)
    with TestClient(m.app) as c:
        d = c.get("/api/products/test/blk").json()
    assert [x["id"] for x in d["palette"]] == ["black", "brown"]  # 売り切れの白は出さない
    assert d["offer_colors"]["test:brn"] == ["brown"] and d["offer_colors"]["test:gone"] == []


def test_home_returns_group_palettes(db, monkeypatch):
    """トップページの新着・セールのカードにも在庫のカラーパレットを出す（groups で返す）。"""
    from fastapi.testclient import TestClient

    import app.main as m
    from tests.test_storage import _insert

    yes = {"item_in_stock": True}
    _insert(db, "h1", group_id=9, color_families=["黒"], availability=yes, condition="new")
    _insert(db, "h2", group_id=9, color_families=["白"], availability=yes, price=900)
    with db.connect() as conn:
        conn.execute("UPDATE products SET condition = 'new', gender = 'men'")
    svc = type("S", (), {"repo": db, "purge": lambda self, days: None})()
    monkeypatch.setattr(m, "_service", svc)
    with TestClient(m.app) as c:
        home = c.get("/api/home").json()
    (item,) = home["new_items"]
    g = home["groups"][f"test:{item['source_product_id']}"]
    assert [x["id"] for x in g["palette"]] == ["black", "white"]
