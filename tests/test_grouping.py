"""重複まとめの判定（app/grouping.py）。データはすべて架空。"""

from app.grouping import (
    BrandResolver,
    Item,
    build_groups,
    color_variant_key,
    field_model,
    name_model_tokens,
    norm_jan,
    norm_model,
)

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
    model_source=None,
):
    # 店舗を指定しなければ商品ごとに別の店にする
    return Item(
        key,
        brand_id,
        brand,
        name,
        model,
        jan,
        price,
        condition,
        category,
        shop or f"shop-{key}",
        model_source,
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


def test_model_in_name_matches_model_field_of_other_item():
    # 片方は型番の欄、もう片方は商品名にだけ型番。カテゴリが「その他」でもまとめる
    r = build_groups(
        [
            item(
                "y:1",
                name="FICTION WORKS メッシュTシャツ FX66142 半袖",
                model="FX66142",
                category="other",
            ),
            item(
                "y:2",
                name="フィクションワークス Tシャツ メッシュ ワッフル FX66142",
                category="tops",
            ),
            item(
                "y:3",
                name="FICTION WORKS Mesh Tee / 全3色",
                model="FX66142",
                category="tops",
                model_source="name",
            ),
        ],
        R,
    )
    assert groups_of(r)[("y:1", "y:2")] == "model"


def test_model_in_name_matching_two_models_is_not_merged():
    # セット商品など、商品名が2つの型番に当たるものは自動でまとめない
    r = build_groups(
        [
            item("y:1", model="FX10001"),
            item("y:2", model="FX20002"),
            item("y:3", name="FICTION WORKS セット FX10001 + FX20002"),
            # 片方の型番だけが欄にある別商品を、商品名で参照しているもの（セットアップのパンツ）
            item("y:4", name="FICTION WORKS パンツ FX30003 ジャケット FX10001 とセットアップ"),
            # セット出品: 型番の欄はジャケット、商品名に両方（パンツのグループとつながない）
            item(
                "y:5", name="FICTION WORKS JACKET & TROUSERS [FX10001 / FX20002]", model="FX10001"
            ),
        ],
        R,
    )
    g = groups_of(r)
    assert g[("y:3",)] == "single"
    assert g[("y:4",)] == "single"
    assert g[("y:2",)] == "single"  # セット出品を介してジャケットとまとまらない


def test_generic_words_are_not_model_tokens():
    assert name_model_tokens("TYPE1 6PANEL CAP 9THIRTY SALE30 760FP 5POCKET LEVEL7") == set()
    assert name_model_tokens("FICTION WORKS FX-66142 TYPE2") == {"FX66142"}
    # 年数・年代・軍の規格名・契約番号・店名は型番にしない
    assert (
        name_model_tokens("2YEAR 1920S 1945MODEL MIL-838D MIL-J-7823 M-1943 No.W535 CA4LA") == set()
    )
    assert name_model_tokens("LOT801 S806XX BR80593") == {"LOT801", "S806XX", "BR80593"}


def test_token_used_by_many_brands_is_not_a_model():
    common = "XK-99217"
    r = build_groups(
        [
            item("y:1", name=f"FICTION WORKS ジャケット {common} 中綿"),
            item("y:2", name=f"FICTION WORKS パーカー {common} フード付き 裏起毛"),
            item("y:3", name=f"DUMMY OUTDOOR {common}", brand_id=9002, brand="DUMMY OUTDOOR"),
            item("y:4", name=f"ANOTHER {common}", brand_id=None, brand="ANOTHER LABEL"),
        ],
        R,
    )
    assert not [c for c in r.candidates if c.reason.startswith("name_model")]


def test_shop_system_number_is_not_a_model():
    assert field_model(item("y:1", model="123456789", shop="zozo")) is None
    assert field_model(item("y:2", model="781-6257203", shop="zozo")) is None
    assert field_model(item("y:3", model="FCRB-260166", shop="zozo")) == "FCRB260166"
    assert field_model(item("y:4", model="123456789", shop="other-shop")) == "123456789"
    assert field_model(item("y:5", model="FX-1001", model_source="name")) is None


def test_system_number_does_not_block_name_match():
    # 型番の欄が店のシステム番号でも「型番が違う」とはみなさない
    r = build_groups(
        [
            item("y:1", name="FICTION WORKS ニット 2603-001 モスステッチ", model="2603-001"),
            item("y:2", name="セーター ニット 2603-001 メンズ", model="126400587", shop="zozo"),
        ],
        R,
    )
    assert groups_of(r)[("y:1", "y:2")] == "model"


def test_other_category_is_compared_with_any_category():
    names = (
        "FICTION WORKS ウールワイドパンツ グレー 秋冬",
        "FICTION WORKS ウール ワイド パンツ 秋冬 メンズ",
    )
    r = build_groups([item("y:1", name=names[0], category="other"), item("y:2", name=names[1])], R)
    diff = build_groups(
        [item("y:1", name=names[0], category="tops"), item("y:2", name=names[1])], R
    )
    assert r.candidates or len(r.groups) == 1
    assert not diff.candidates and len(diff.groups) == 2


def test_same_single_model_token_in_both_names_is_automatic():
    # 言い回しは違うが、両方の商品名の型番らしき語が同じ1語だけ
    r = build_groups(
        [
            item("y:1", name="FICTION WORKS ウールライナー カバーオール (01-6144-81)"),
            item("y:2", name="FICTION WORKS 01-6144-81 Wool Liner Relax Fit Coverall メンズ"),
            # 型番らしき語が2つある商品名はまとめない（候補にはなる）
            item("y:3", name="FICTION WORKS 上下 01-6144-81 / 01-7000-81"),
        ],
        R,
    )
    g = groups_of(r)
    assert g[("y:1", "y:2")] == "name_model"
    assert g[("y:3",)] == "single"


def test_color_variant_key():
    def key(name):
        return color_variant_key(name)[0]

    assert color_variant_key("FICTION WORKS / SAMPLE JACKET [DARK NAVY]")[1] == {"DARKNAVY"}
    assert key("FICTION WORKS / SAMPLE JACKET [DARK NAVY]") == key(
        "FICTION WORKS | Sample Jacket | Black"
    )
    # カッコの中が色だけのとき（SAND は色だと分かっている文字列でだけ使う表記）
    assert color_variant_key("FICTION WORKS サンプルパンツ（SAND）")[1] == {"SAND"}
    assert key("FICTION WORKS サンプルパンツ (ブラック)") == key(
        "FICTION WORKS サンプルパンツ (ネイビー)"
    )
    # 色の位置が違えば別のキー（「BLACK ○○ (BLACK)」は別ライン）
    assert key("FICTION WORKS BLACK SAMPLE SHIRTS (BLACK)") != key(
        "FICTION WORKS SAMPLE SHIRTS (NAVY)"
    )
    # 色以外の語（生地の略号）は残す。数字を含む【】（品番）も残す
    assert key("FICTION WORKS SHIRTS [LC BLACK]") != key("FICTION WORKS SHIRTS [ST WHITE]")
    assert key("FICTION WORKS シャツ ブラック【FW73102】") != key(
        "FICTION WORKS シャツ 白【FW81123】"
    )
    # 色の語がない・レーベル名だけ
    assert color_variant_key("FICTION WORKS SAMPLE JACKET") is None
    assert color_variant_key("FICTION WORKS BLACK LABEL SAMPLE JACKET") is None


def test_color_variants_with_same_price_are_grouped():
    r = build_groups(
        [
            item("y:1", name="FICTION WORKS / SAMPLE JACKET [BLACK]", shop="s1"),
            item("y:2", name="FICTION WORKS / SAMPLE JACKET [NAVY]", shop="s1"),
            item("y:3", name="FICTION WORKS | Sample Jacket | Dk.Olive", shop="s2"),
            item("y:4", name="FICTION WORKS サンプルパンツ（ブラック）", shop="s1"),
            item("y:5", name="FICTION WORKS サンプルパンツ（ネイビー）", shop="s1"),
        ],
        R,
    )
    g = groups_of(r)
    assert g[("y:1", "y:2", "y:3")] == "color_variant"
    assert g[("y:4", "y:5")] == "color_variant"


def test_color_variants_with_slightly_different_price_are_grouped():
    """価格だけ違う色違い（セールなど）もまとめる（ユーザー決定）。"""
    black = "FICTION WORKS / SAMPLE JACKET [BLACK]"
    navy = "FICTION WORKS / SAMPLE JACKET [NAVY]"
    r = build_groups(
        [item("y:1", name=black, shop="s1"), item("y:2", name=navy, price=12000, shop="s1")], R
    )
    assert groups_of(r)[("y:1", "y:2")] == "color_variant" and not r.candidates


def test_color_variants_not_grouped_when_unsure():
    def run(*items, decisions=None):
        return build_groups(list(items), R, decisions)

    black = "FICTION WORKS / SAMPLE JACKET [BLACK]"
    navy = "FICTION WORKS / SAMPLE JACKET [NAVY]"
    # 価格の差が大きすぎる → 候補にもしない
    r = run(item("y:1", name=black, shop="s1"), item("y:2", name=navy, price=30000, shop="s1"))
    assert len(r.groups) == 2 and not r.candidates
    # 別ブランド・中古・カテゴリ違い・型番の欄が明確に違う
    for other in (
        item("y:2", name=navy, brand_id=9002, brand="DUMMY OUTDOOR"),
        item("y:2", name=navy, category="tops"),
        item("y:2", name=navy, model="FW-9999"),
    ):
        r = run(item("y:1", name=black, model="FW-1111" if other.model_number else None), other)
        assert len(r.groups) == 2, other
    r = run(item("y:1", name=black, condition="used"), item("y:2", name=navy, condition="used"))
    assert len(r.groups) == 2
    # 色以外の語が違う（丈・別注）・ブランド名と色だけの商品名
    for a, b in (
        ("FICTION WORKS / SAMPLE JACKET LONG [BLACK]", navy),
        ("FICTION WORKS / SAMPLE JACKET 別注 [BLACK]", navy),
        ("FICTION WORKS | BLACK", "FICTION WORKS | NAVY"),
    ):
        assert len(run(item("y:1", name=a), item("y:2", name=b)).groups) == 2, a
    # 同じ店・同じ色・同じ名前（柄違いのことがある）は直接は結ばない
    r = run(item("y:1", name=black, shop="s1"), item("y:2", name=black, shop="s1"))
    assert len(r.groups) == 2
    # 判断記録で「別」とされた組
    r = run(
        item("y:1", name=black, shop="s1"),
        item("y:2", name=navy, shop="s1"),
        decisions={("y:1", "y:2"): "different"},
    )
    assert len(r.groups) == 2 and not r.candidates
