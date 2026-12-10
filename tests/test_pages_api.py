"""ページ（HOME・ブランド・ショップ・セール）用の API と画面ルートのテスト。実APIは呼ばない。"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.catalog import brand_master, brand_slug, similar_brands
from tests.test_storage import _insert


def _set(db, sid, **cols):
    keys = ", ".join(f"{k} = %s" for k in cols)
    with db.connect() as conn:
        conn.execute(
            f"UPDATE products SET {keys} WHERE source_product_id = %s",  # noqa: S608
            (*cols.values(), sid),
        )


@pytest.fixture
def client(monkeypatch, db):
    import app.main as m

    svc = type("S", (), {"repo": db, "purge": lambda self, days: None})()
    monkeypatch.setattr(m, "_service", svc)
    with TestClient(m.app) as c:
        yield c


def test_brand_slugs_are_unique_and_not_empty():
    slugs = [b["slug"] for b in brand_master()["brands"]]
    assert all(slugs) and len(slugs) == len(set(slugs))
    assert brand_slug("F/CE.") == "f-ce"
    assert brand_slug("ＣＯＲＯＮＡ") == "corona"  # 全角も同じ ID
    assert brand_slug("山と道") == "山と道"


def test_similar_brands_use_tags_and_shared_shops():
    tags = {"A": ["work"], "B": ["work"], "C": ["tech"], "D": ["tech"]}
    shops = {"A": {"s1", "s2"}, "C": {"s1", "s2"}, "D": {"s9"}}
    tags["C"] = ["work"]  # C はタグもショップも重なる → いちばん近い
    assert similar_brands("A", tags, shops) == ["C", "B"]
    assert "D" not in similar_brands("A", tags, shops)  # タグもショップも重ならない


def test_page_routes_serve_html_with_credit(client):
    for path in ("/", "/search", "/brands", "/brands/nanamica", "/shops", "/shops/rococo",
                 "/products/x_1", "/sale", "/favorites"):  # fmt: skip
        res = client.get(path)
        assert res.status_code == 200, path
        assert "Webサービス by Yahoo! JAPAN" in res.text  # クレジット表示を残す
        assert "script-src 'self'" in res.headers["content-security-policy"]


def test_sale_filters_and_discount_sort_skip_ended_sales(db):
    past = datetime.now(UTC) - timedelta(days=1)
    _insert(db, "regular", price=700)
    _set(db, "regular", sale_kind="sale", discount_rate=30)
    _insert(db, "list", price=800)
    _set(db, "list", sale_kind="below_list", discount_rate=20)
    _insert(db, "label", price=900)
    _set(db, "label", sale_kind="label_only")
    _insert(db, "ended", price=500)
    _set(db, "ended", sale_kind="sale", discount_rate=90, sale_period_end=past)
    _insert(db, "none", price=100)

    ids = lambda r: [p.source_product_id for p in r.products]  # noqa: E731
    assert ids(db.search_products(sale_kinds=["sale"])) == ["regular"]
    assert ids(db.search_products(sale_kinds=["below_list"])) == ["list"]
    assert ids(db.search_products(sale_kinds=["label_only"])) == ["label"]
    assert ids(db.search_products(min_discount=25)) == ["regular"]
    assert ids(db.search_products(sale="price", sort="-discount")) == ["regular", "list"]
    # 割引率順でも、終了したセール（90%）は先頭に来ない
    assert ids(db.search_products(sort="-discount"))[:2] == ["regular", "list"]


def test_group_summary_separates_matching_and_total_offers(db):
    with db.connect() as conn:
        conn.execute("TRUNCATE product_groups")
        conn.execute(
            "INSERT INTO product_groups (id, group_key, method, offer_count, shop_count, updated_at) "
            "VALUES (7, 'model:x', 'model', 3, 3, now())"
        )
    _insert(db, "g1", price=1000, group_id=7, shop="a")
    _insert(db, "g2", price=1200, group_id=7, shop="b")
    _insert(db, "g3", price=9000, group_id=7, shop="c")
    r = db.search_products(price_to=2000, grouped=True)
    assert r.groups["g1"]["offers"] == 2 and r.groups["g1"]["total_offers"] == 3


def test_brand_shop_home_apis(client, db):
    _insert(db, "a1", shop="rococo")
    _set(db, "a1", master_brand="nanamica", condition="new", in_stock=True, gender="men")
    _insert(db, "a2", shop="rococo")
    _set(db, "a2", master_brand="nanamica", sale_kind="sale", discount_rate=40, condition="new",
         in_stock=True, gender="men")  # fmt: skip

    brands = {b["name"]: b for b in client.get("/api/brands").json()}
    assert brands["nanamica"]["count"] == 2 and brands["nanamica"]["sale_count"] == 1
    detail = client.get("/api/brands/nanamica").json()
    assert detail["shops"] == [{"seller_id": "rococo", "name": "ROCOCO", "count": 2}]
    assert detail["description"] is None  # 紹介文は登録がなければ作らない
    assert client.get("/api/brands/no-such-brand").status_code == 404

    shops = {s["seller_id"]: s for s in client.get("/api/shops").json()}
    assert shops["rococo"]["registered"] and shops["rococo"]["count"] == 2
    shop = client.get("/api/shops/rococo").json()
    assert shop["brands"] == [{"name": "nanamica", "slug": "nanamica", "count": 2}]
    assert client.get("/api/shops/none").status_code == 404

    home = client.get("/api/home").json()
    assert [p["source_product_id"] for p in home["sale_items"]] == ["a2"]
    assert len(home["new_items"]) == 2
    assert home["brands"][0]["name"] == "nanamica"

    res = client.get("/api/search", params={"sale_kind": "sale", "min_discount": 30}).json()
    assert res["total"] == 1
    assert client.get("/api/search", params={"sale_kind": "x"}).status_code == 422
