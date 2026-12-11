"""消して探す（/narrow）のテスト。実APIは呼ばない（架空の商品をテスト用DBに入れる）。

除外（素材・特徴・生地・カテゴリ・ショップ）は、当たる商品だけを消し、読み取れていない商品は
消さずに残す。件数（/api/narrow/facets）は条件に一致する商品を、まとめた単位で数える。
"""

import pytest

from tests.test_pages_api import _set, client  # noqa: F401  （client は fixture）
from tests.test_storage import _insert

EV = {"snippet": "x", "source_field": "description"}


def _mat(name, pct):
    return {"material": name, "percent": pct, "part": None, "evidence": EV}


@pytest.fixture(autouse=True)
def _clean_groups(db):
    with db.connect() as conn:
        conn.execute("TRUNCATE product_groups, group_candidates")


def _seed(db):
    """綿100のスウェット・TC のシャツ・素材不明のパンツ・GORE-TEX のジャケット・靴下（小物）。"""
    _insert(db, "sweat", categories=("tops", "sweat"), shop="a", materials=[_mat("cotton", 100)],
            materials_status="found", material_label={"label": "綿100", "materials": ["cotton"]})  # fmt: skip
    _insert(db, "shirt", categories=("tops", "shirt"), shop="b",
            materials=[_mat("cotton", 65), _mat("polyester", 35)], materials_status="found",
            material_label={"label": "TC", "materials": ["cotton", "polyester"]})  # fmt: skip
    _insert(db, "pants", categories=("pants",), shop="b")  # 素材が読めていない
    _insert(db, "jacket", categories=("outer", "jacket"), shop="c",
            materials=[_mat("nylon", 100)], materials_status="found",
            fabric_features=[{"label": "GORE-TEX", "evidence": EV}],
            fabric_structure=[{"name": "ripstop", "evidence": EV}], fabric_structure_status="found")  # fmt: skip
    _insert(db, "socks", categories=("goods", "goods_other"), shop="a",
            materials=[_mat("wool", 80), _mat("polyester", 20)], materials_status="found")  # fmt: skip
    _set(db, "sweat", master_brand="LOOPWHEELER")
    _set(db, "shirt", master_brand="COMOLI")
    _set(db, "jacket", master_brand="COMOLI")


def _ids(result):
    return {p.source_product_id for p in result.products}


ALL = {"sweat", "shirt", "pants", "jacket", "socks"}


def test_exclude_material_keeps_unread_products(db):
    _seed(db)
    assert _ids(db.search_products()) == ALL
    # ポリエステルが少しでも入っている服を消す。素材が読めていないパンツは残す
    assert _ids(db.search_products(exclude_materials=["polyester"])) == {"sweat", "pants", "jacket"}


def test_exclude_category_shop_blend_fabric(db):
    _seed(db)
    # 大きいまとまり（トップス）で消すと、その下のアイテムもまとめて消える
    assert _ids(db.search_products(exclude_categories=["tops"])) == {"pants", "jacket", "socks"}
    assert _ids(db.search_products(exclude_categories=["goods_other"])) == ALL - {"socks"}
    assert _ids(db.search_products(exclude_shops=["b"])) == {"sweat", "jacket", "socks"}
    # 特徴は素材の組み合わせ（TC）と生地の名前（GORE-TEX）のどちらでも消せる
    assert _ids(db.search_products(exclude_blends=["TC", "GORE-TEX"])) == {
        "sweat",
        "pants",
        "socks",
    }
    assert _ids(db.search_products(exclude_fabrics=["ripstop"])) == ALL - {"jacket"}
    # 組み合わせると、どれかに当たる商品が消える
    got = db.search_products(exclude_categories=["goods"], exclude_brands=["COMOLI"], grouped=True)
    assert _ids(got) == {"sweat", "pants"}


def test_facets_count_what_is_left(db):
    _seed(db)
    f = db.search_facets(exclude_categories=["goods"])
    assert f.total == 4
    brands = {x["value"]: x["count"] for x in f.facets["brand"]}
    assert brands == {"COMOLI": 2, "LOOPWHEELER": 1}
    cats = {x["value"]: x["count"] for x in f.facets["category"]}
    assert cats["tops"] == 2 and cats["pants"] == 1 and "goods" not in cats
    assert {x["value"] for x in f.facets["material"]} == {"cotton", "polyester", "nylon"}
    assert {x["value"] for x in f.facets["blend"]} == {"綿100", "TC", "GORE-TEX"}
    shops = {x["value"]: x["count"] for x in f.facets["shop"]}
    assert shops == {"a": 1, "b": 2, "c": 1}
    # 多い順に並ぶ
    assert f.facets["brand"][0]["value"] == "COMOLI"


def test_narrow_api(client, db):  # noqa: F811
    _seed(db)
    res = client.get(
        "/api/search",
        params=[
            ("exclude_material", "polyester"),
            ("exclude_category", "outer"),
            ("grouped", "false"),
        ],
    )
    assert res.status_code == 200
    assert {p["source_product_id"] for p in res.json()["products"]} == {"sweat", "pants"}
    res = client.get("/api/narrow/facets", params=[("exclude_shop", "a"), ("limit", "5")])
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 3
    assert {x["value"] for x in body["facets"]["shop"]} == {"b", "c"}
    # 知らないカテゴリ・特徴、形の違う値は 400
    assert client.get("/api/search", params={"exclude_category": "nope"}).status_code == 400
    assert client.get("/api/narrow/facets", params={"exclude_blend": "なにか"}).status_code == 400
    assert client.get("/api/narrow/facets", params={"exclude_shop": "a b"}).status_code == 400
    assert client.get("/narrow").status_code == 200


def test_keep_material_and_shop(db):
    _seed(db)
    # 素材で残す: どれかが入っている服だけ。素材が読めていないパンツは判定不可（一覧には出ない）
    r = db.search_products(keep_materials=["polyester", "nylon"])
    assert _ids(r) == {"shirt", "jacket", "socks"}
    assert r.counts == {"match": 3, "unknown": 1}
    unknown = db.search_products(keep_materials=["polyester", "nylon"], verdict="unknown")
    assert _ids(unknown) == {"pants"}
    # ショップで残す（どれか）と、カテゴリで残す（既存の category）を組み合わせる
    assert _ids(db.search_products(keep_shops=["a", "c"])) == {"sweat", "jacket", "socks"}
    assert _ids(db.search_products(keep_shops=["a", "c"], category=["tops"])) == {"sweat"}
    # 残すと消すを一緒に使う（トップスを残して、ポリエステル入りを消す）
    got = db.search_products(category=["tops"], exclude_materials=["polyester"])
    assert _ids(got) == {"sweat"}


def test_facets_follow_keep_conditions(client, db):  # noqa: F811
    _seed(db)
    res = client.get(
        "/api/narrow/facets",
        params=[("category", "tops"), ("brand", "COMOLI"), ("keep_material", "cotton")],
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 1  # COMOLI のトップスで綿が入っている服は TC のシャツだけ
    assert [x["value"] for x in body["facets"]["shop"]] == ["b"]
    res = client.get("/api/search", params=[("keep_shop", "b"), ("grouped", "false")])
    assert {p["source_product_id"] for p in res.json()["products"]} == {"shirt", "pants"}
    assert client.get("/api/search", params={"keep_shop": "b c"}).status_code == 400


def _variants(*rows):
    return [{"color": c, "size": s, "size_alias": None, "in_stock": st} for c, s, st in rows]


def test_color_cut_removes_only_single_color_products(db):
    _insert(db, "blk", color_families=["黒"])
    _insert(db, "blk_nvy", color_families=["黒", "紺"])
    _insert(db, "nocolor", colors=["FADED"], color_families=[])
    # 黒を消す: 黒しかない服だけ消える（紺もある服・色が分からない服は残る）
    r = db.search_products(exclude_color_families=["黒"])
    assert _ids(r) == {"blk_nvy", "nocolor"}
    assert _ids(db.search_products(exclude_color_families=["黒", "紺"])) == {"nocolor"}


def test_size_and_color_facets_and_keep(client, db):  # noqa: F811
    _insert(db, "ml", variants=_variants(("黒", "M", True), ("黒", "L", True)),
            variants_status="found", stock_sizes=["M", "L"], color_families=["黒"])  # fmt: skip
    _insert(db, "s", variants=_variants(("紺", "S", True), ("紺", "M", False)),
            variants_status="found", stock_sizes=["S"], color_families=["紺"])  # fmt: skip
    _insert(db, "nodata", color_families=["紺"])  # 色×サイズの在庫が取れていない
    f = db.search_facets()
    sizes = {x["value"]: x["count"] for x in f.facets["size"]}
    assert sizes == {"M": 1, "L": 1, "S": 1}  # 在庫が取れていない服は数えない
    colors = {x["value"]: x["count"] for x in f.facets["color"]}
    assert colors == {"黒": 1, "紺": 2}
    # 残す（サイズ・色）は既存の stock_size・color_family。件数も同じ条件で数える
    body = client.get("/api/narrow/facets", params=[("stock_size", "M")]).json()
    assert body["total"] == 1
    body = client.get("/api/narrow/facets", params=[("color_family", "navy")]).json()
    assert body["total"] == 2
    res = client.get(
        "/api/search", params=[("exclude_color_family", "black"), ("grouped", "false")]
    )
    assert {p["source_product_id"] for p in res.json()["products"]} == {"s", "nodata"}
    assert client.get("/api/narrow/facets", params={"color_family": "nope"}).status_code == 400
    assert client.get("/api/search", params={"exclude_color_family": "nope"}).status_code == 400
