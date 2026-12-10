"""重複まとめの判定（app/grouping.py）。データはすべて架空。"""

from app.grouping import BrandResolver, Item, build_groups, norm_jan, norm_model

BRANDS = [
    {"name": "FICTION WORKS", "aliases": ["フィクションワークス"], "yahoo_brand_ids": [9001]},
    {"name": "DUMMY OUTDOOR", "yahoo_brand_ids": [9002]},
]
R = BrandResolver(BRANDS)


def item(
    key,
    name="商品",
    brand_id=9001,
    brand="FICTION WORKS",
    model=None,
    jan=None,
    price=10000,
    condition="new",
    category="pants",
    shop=None,
):
    # 店舗を指定しなければ商品ごとに別の店にする
    return Item(
        key, brand_id, brand, name, model, jan, price, condition, category, shop or f"shop-{key}"
    )


def groups_of(result):
    return {tuple(g.members): g.method for g in result.groups}


def test_norm_model_and_jan():
    assert norm_model("fw-123 a") == "FW123A"
    assert norm_model("12") is None  # 短すぎる
    assert norm_model("ABCDEF") is None  # 数字がない
    assert norm_jan("4900000000017") == "4900000000017"
    assert norm_jan("123") is None


def test_jan_and_model_are_grouped_automatically():
    r = build_groups(
        [
            item("y:1", jan="4900000000017"),
            item("y:2", jan="4900000000017", brand_id=None, brand="ブランド登録なし"),
            item("y:3", model="FW-1234"),
            item("y:4", model="fw1234", brand_id=None, brand="フィクションワークス"),
            item("y:5", model="FW1234", brand_id=9002, brand="DUMMY OUTDOOR"),  # 別ブランド
        ],
        R,
    )
    g = groups_of(r)
    assert g[("y:1", "y:2")] == "jan"
    assert g[("y:3", "y:4")] == "model"
    assert g[("y:5",)] == "single"


def test_new_and_used_are_not_mixed():
    r = build_groups(
        [item("y:1", model="FW1234"), item("y:2", model="FW1234", condition="used")], R
    )
    assert len(r.groups) == 2


def test_brandless_item_uses_brand_in_name():
    r = build_groups(
        [
            item("y:1", model="FW1234"),
            item("y:2", model="FW1234", brand_id=None, brand="", name="FICTION WORKS カーゴパンツ"),
        ],
        R,
    )
    assert groups_of(r)[("y:1", "y:2")] == "model"


def test_candidates_model_prefix_and_similar_name():
    r = build_groups(
        [
            item("y:1", model="FW123456"),
            item("y:2", model="FW123456BK"),  # 色コード付き → 候補
            item("y:3", name="【送料無料】FICTION WORKS ベイカーパンツ リップストップ オリーブ"),
            item("y:4", name="フィクションワークス ベイカーパンツ リップストップ オリーブ メンズ"),
            item(
                "y:5", name="FICTION WORKS ベイカーパンツ リップストップ", price=3000
            ),  # 価格が離れすぎ
        ],
        R,
    )
    pairs = {(c.a, c.b): c.reason for c in r.candidates}
    assert pairs[("y:1", "y:2")].startswith("model_prefix")
    assert pairs[("y:3", "y:4")] == "name_similar"
    assert all("y:5" not in p for p in pairs)
    assert len(r.groups) == 5  # 候補は自動ではまとめない


def test_different_models_are_not_candidates():
    r = build_groups(
        [
            item("y:1", name="FICTION WORKS ベイカーパンツ", model="FW1111"),
            item("y:2", name="FICTION WORKS ベイカーパンツ", model="FW2222"),
        ],
        R,
    )
    assert r.candidates == []


def test_decisions():
    a = item("y:1", name="FICTION WORKS ベイカーパンツ リップストップ")
    b = item("y:2", name="FICTION WORKS ベイカーパンツ リップストップ 別注")
    assert build_groups([a, b], R).candidates
    same = build_groups([a, b], R, {("y:1", "y:2"): "same"})
    assert groups_of(same)[("y:1", "y:2")] == "decision" and not same.candidates
    diff = build_groups([a, b], R, {("y:1", "y:2"): "different"})
    assert len(diff.groups) == 2 and not diff.candidates


def test_model_in_name_across_shops_is_automatic():
    r = build_groups(
        [
            item("y:1", name="FICTION WORKS ニット 26W-PCK1 コットンニット 肉厚"),
            item(
                "y:2", name="【送料無料】FICTION WORKS ニット 26W-PCK1 コットンニット 肉厚 メンズ"
            ),
        ],
        R,
    )
    assert groups_of(r)[("y:1", "y:2")] == "name_model"


def test_model_in_name_with_different_wording_is_candidate():
    r = build_groups(
        [
            item("y:1", name="FICTION WORKS チノパンツ CP-1210 ネイビー"),
            item("y:2", name="【正規取扱店】ワーク トラウザー 別注カラー CP1210 FICTION WORKS"),
        ],
        R,
    )
    assert [c.reason for c in r.candidates] == ["name_model:CP1210"]


def test_same_shop_similar_names_are_not_candidates():
    r = build_groups(
        [
            item("y:1", name="FICTION WORKS プリントTEE 粗挽き スラブ DOG", shop="s1"),
            item("y:2", name="FICTION WORKS プリントTEE 粗挽き スラブ CAT", shop="s1"),
        ],
        R,
    )
    assert r.candidates == []


def test_different_decision_blocks_transitive_merge():
    # A=B（JAN一致）、B=C（型番一致）でも、A≠C と判断されていれば A と C は同じグループにしない
    a = item("y:1", jan="4900000000017", model="FW-1001")
    b = item("y:2", jan="4900000000017", model="FW-2002")
    c = item("y:3", model="FW-2002")
    merged = build_groups([a, b, c], R)
    assert groups_of(merged).get(("y:1", "y:2", "y:3"))
    split = build_groups([a, b, c], R, {("y:1", "y:3"): "different"})
    members = [tuple(g.members) for g in split.groups]
    assert not any("y:1" in m and "y:3" in m for m in members)
    keys = [g.key for g in split.groups]
    assert len(keys) == len(set(keys))  # グループキーが重ならない（保存時に混ざらない）


def test_same_decision_does_not_override_different_chain():
    a, b, c = item("y:1"), item("y:2"), item("y:3")
    d = {("y:1", "y:2"): "same", ("y:2", "y:3"): "same", ("y:1", "y:3"): "different"}
    members = [tuple(g.members) for g in build_groups([a, b, c], R, d).groups]
    assert not any("y:1" in m and "y:3" in m for m in members)
