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
                 "/products/x_1", "/products/yahoo/x_1", "/sale", "/favorites"):  # fmt: skip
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
    assert r.groups["test:g1"]["offers"] == 2 and r.groups["test:g1"]["total_offers"] == 3


def test_brand_shop_home_apis(client, db):
    _insert(db, "a1", shop="rococo")
    _set(db, "a1", master_brand="nanamica", condition="new", in_stock=True, gender="men")
    _insert(db, "a2", shop="rococo")
    _set(db, "a2", master_brand="nanamica", sale_kind="sale", discount_rate=40, condition="new",
         in_stock=True, gender="men")  # fmt: skip

    brands = {b["name"]: b for b in client.get("/api/brands").json()}
    assert brands["nanamica"]["count"] == 2 and brands["nanamica"]["sale_count"] == 1
    # 別名は商品のあるブランドだけ（カードの商品名からブランド名と読みを省くのに使う）
    aliases = client.get("/api/brand-aliases").json()
    assert aliases["nanamica"] == brands["nanamica"]["aliases"] != []
    assert all(brands[name]["count"] for name in aliases)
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


def test_group_price_range_and_offers_count_only_the_groups_verdict(db):
    """一致のグループの価格帯・出品数に、判定不可の出品を混ぜない（レビュー P1）。"""
    ms_ok = [{"size": "M", "hem_width_cm": 18}]
    _insert(db, "a", price=24000, group_id=3, shop="a", measurements=ms_ok)
    _insert(db, "b", price=18000, group_id=3, shop="b", measurements=[])  # 判定不可
    _insert(db, "c", price=26000, group_id=3, shop="c", measurements=ms_ok)
    r = db.search_products(measures={"hem_width_cm": (None, 20)}, grouped=True)
    g = r.groups["test:a"]
    assert (g["min_price"], g["max_price"], g["offers"]) == (24000, 26000, 2)
    assert r.counts == {"match": 1, "unknown": 0}  # グループは一致側にだけ出る


def test_new_order_uses_first_seen_not_refetch_time(db):
    _insert(db, "old")
    _insert(db, "fresh")
    _set(
        db, "old", first_seen_at=datetime.now(UTC) - timedelta(days=3), fetched_at=datetime.now(UTC)
    )
    _set(db, "fresh", first_seen_at=datetime.now(UTC) - timedelta(hours=1),
         fetched_at=datetime.now(UTC) - timedelta(hours=1))  # fmt: skip
    r = db.search_products(sort="new")
    assert [p.source_product_id for p in r.products] == ["fresh", "old"]  # 再取得では上に来ない


def test_product_ids_are_scoped_by_source(client, db):
    """同じ ID でも取得元が違えば別の商品（楽天などの追加に備える。レビュー P1）。"""
    _insert(db, "same_id", price=1000)
    from psycopg.types.json import Jsonb

    from app.models.product import Product

    other = Product(source="other", source_product_id="same_id", price=5000).model_dump(mode="json")
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO products (source, source_product_id, product, price, "
            "first_seen_at, fetched_at) VALUES ('other', 'same_id', %s, 5000, now(), now())",
            (Jsonb(other),),
        )
    assert client.get("/api/products/test/same_id").json()["product"]["price"] == 1000
    assert client.get("/api/products/other/same_id").json()["product"]["price"] == 5000
    assert client.get("/api/products/nope/same_id").status_code == 404
    res = client.get("/api/products", params={"ids": "other:same_id,test:same_id,test:none"})
    assert [x["product"]["price"] for x in res.json()] == [5000, 1000]  # 指定の順、ないものは除く
    assert client.get("/api/products", params={"ids": "same_id"}).status_code == 422  # 取得元が必須
    keys = db.search_products().groups  # まとめていないので groups は空
    assert keys == {}


def test_listed_counts_match_the_default_search(client, db):
    """ブランド・ショップ・カテゴリの件数は、遷移先の検索（新品・在庫あり・まとめる）と同じ数（レビュー P2）。"""
    for sid, cond, stock, gid in (("n1", "new", True, 5), ("n2", "new", True, 5),
                                  ("n3", "new", True, None), ("u1", "used", True, None),
                                  ("o1", "new", False, None)):  # fmt: skip
        _insert(db, sid, group_id=gid, shop="rococo")
        _set(db, sid, master_brand="nanamica", condition=cond, in_stock=stock)
    brand = {b["name"]: b for b in client.get("/api/brands").json()}["nanamica"]
    shop = {s["seller_id"]: s for s in client.get("/api/shops").json()}["rococo"]
    cats = {c["id"]: c for c in client.get("/api/categories").json()}
    option = {b["name"]: b for b in client.get("/api/options").json()["brands"]}["nanamica"]
    search = client.get("/api/search", params={"brand": "nanamica", "condition": "new",
                                               "in_stock": "true", "grouped": "true"}).json()  # fmt: skip
    assert search["total"] == 2  # n1+n2 は同じ商品、n3。中古・在庫なしは除く
    assert brand["count"] == shop["count"] == cats["pants"]["count"] == search["total"]
    assert option["count"] == search["total"]  # ブランドを選ぶ画面の件数も同じ


def test_category_counts_follow_the_gender_filter(client, db):
    """検索画面の性別（既定はメンズ）と、カテゴリの選択肢の件数をそろえる。"""
    for sid, gender in (("m", "men"), ("w", "women"), ("u", "unisex"), ("x", None)):
        _insert(db, sid)
        _set(db, sid, gender=gender, condition="new", in_stock=True)

    def pants(**params):
        cats = {c["id"]: c for c in client.get("/api/categories", params=params).json()}
        return cats["pants"]["count"]

    assert pants() == 4
    assert pants(gender="men") == 3  # ユニセックス・性別不明はどちらにも入る
    assert pants(gender="women") == 3
    search = client.get("/api/search", params={"category": "pants", "gender": "men"}).json()
    assert search["counts"]["match"] == pants(gender="men")
    assert client.get("/api/categories", params={"gender": "kids"}).status_code == 422


def test_home_rows_do_not_fill_with_one_brand():
    """HOME の新着・セールは、同じブランドを2件までにして並べる（足りなければ残りで埋める）。"""
    from app.main import _varied
    from app.models.product import Product

    items = [Product(source="t", source_product_id=str(i), master_brand=b)
             for i, b in enumerate(["A", "A", "A", "B", "A", "C"])]  # fmt: skip
    assert [p.source_product_id for p in _varied(items, limit=4)] == ["0", "1", "3", "5"]
    assert [p.source_product_id for p in _varied(items[:3], limit=4)] == ["0", "1", "2"]


def test_brand_readings_from_product_names():
    from app.brand_readings import readings

    rows = [
        ("POLAR SKATE CO.", f"POLAR SKATE CO. ポーラースケートカンパニー BIG BOY PANTS {i}")
        for i in range(4)
    ]
    rows += [("POLAR SKATE CO.", "POLAR SKATE CO. パーカー DEFAULT HOODIE")]
    # アイテムの名前・少ない商品にしか続かない語は読みにしない
    rows += [("STORMY", f"STORMY パーカー BEAR {i}") for i in range(5)]
    rows += [("ROARK", "ROARK ロアーク キャップ"), ("ROARK", "ROARK REVIVAL CAP")]
    # 【STORMY（ストーミー）】のようにかっこの中に続く読み
    rows += [("NOID", f"【NOID（ノイド）】SHIRT {i}") for i in range(3)]
    # 読みが先に来る題（アップルバム パンツ APPLEBUM …）は、すぐ前の語がアイテムの名前なので拾わない
    rows += [("APPLEBUM", f"アップルバム パンツ APPLEBUM Pants {i}") for i in range(3)]
    rows += [("Acy", f"エーシーワイ Acy COAT {i}") for i in range(3)]
    # どのブランドの題にも出る語（アイテムの名前）は読みにしない
    rows += [(b, f"{b} レザージャケット {i}") for b in ("Bootes", "NAKED SUN") for i in range(3)]
    # 題に読みしかないブランド。商品の半分以上に出て、ほかのブランドには出ない語だけ
    rows += [("LURKING CLASS", f"パーカー ラーキングクラス HOOD {i}") for i in range(5)]
    rows += [("LURKING CLASS", "トレーナー スケーター CREW"), ("ROARK", "スケーター CAP")]
    rows += [("destin", f"バンダナシャツ {i}") for i in range(6)]  # 商品の名前
    assert readings(rows) == {
        "POLAR SKATE CO.": ["ポーラースケートカンパニー"], "NOID": ["ノイド"], "Acy": ["エーシーワイ"],
        "LURKING CLASS": ["ラーキングクラス"],
    }  # fmt: skip
