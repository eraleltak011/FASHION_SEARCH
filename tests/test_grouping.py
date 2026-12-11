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
    colors=(),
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
        frozenset(colors),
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
            # 色の語がない（色違いの規則には当たらない）ので候補
            item("y:3", name="【送料無料】FICTION WORKS ベイカーパンツ リップストップ"),
            item("y:4", name="FICTION WORKS ベイカーパンツ リップストップ メンズ"),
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


def test_color_variants_across_shops_ignore_brand_prefix_and_gender_word():
    """別の店で「FICTION WORKS | Men | 」が付く・付かないだけの色違いもまとめる。"""
    r = build_groups(
        [
            item("y:1", name="Sample Easy Pants(BLACK)", shop="s1"),
            item("y:2", name="FICTION WORKS | Men | Sample Easy Pants | Navy", shop="s2"),
            item("y:3", name="FICTION WORKS / SAMPLE EASY PANTS (BLACK)", shop="s3"),
        ],
        R,
    )
    assert groups_of(r)[("y:1", "y:2", "y:3")] == "color_variant"


def test_color_variants_keep_men_and_women_apart():
    r = build_groups(
        [
            item("y:1", name="FICTION WORKS - MEN / SAMPLE TEE [BLACK]", shop="s1"),
            item("y:2", name="FICTION WORKS - WOMEN / SAMPLE TEE [NAVY]", shop="s1"),
        ],
        R,
    )
    assert len(r.groups) == 2


def test_same_shop_same_model_color_variants():
    """同じ店・同じ型番（商品名から補った型番も）で、名前の違いが色だけの出品をまとめる。"""

    def run(a, b, model="FW-1234", **kw):
        return build_groups(
            [
                item("y:1", name=a, model=model, model_source="name", shop="s1", **kw),
                item("y:2", name=b, model=model, model_source="name", shop="s1"),
            ],
            R,
        )

    # 辞書の色＋辞書にない色名（Oatmeal / Steel Gray）、店の飾り【P10倍】
    for a, b in (
        (
            "【P10倍】SAMPLE HOODIE - BLACK (FW-1234) FICTION WORKS",
            "SAMPLE HOODIE - OATMEAL (FW-1234)",
        ),
        ("Sample Sweater Steel Gray【FW-1234】", "Sample Sweater Black【FW-1234】"),
        ("FICTION WORKS FW1234 BLK", "FICTION WORKS FW1234 N.GRY NAVY"),
    ):
        assert groups_of(run(a, b))[("y:1", "y:2")] == "color_variant", a
    # まとめない: 色以外の語の違い（袖丈・柄・プリント名）、型番が品名の語、メンズとレディース
    for a, b, model in (
        ("SAMPLE TEE L/S FW-1234 [BLACK]", "SAMPLE TEE S/S FW-1234 [WHITE]", "FW-1234"),
        ("SAMPLE SLACKS FW-1234 グレー 千鳥柄", "SAMPLE SLACKS FW-1234 ブラック", "FW-1234"),
        ("SAMPLE TEE FW-1234 Preppie Alligator", "SAMPLE TEE FW-1234 East Coast Guild", "FW-1234"),
        ('"GEORGE" 2-PLEATS TROUSERS (NAVY)', '"AARON" 2-PLEATS TROUSERS (BLACK)', "2PLEATS"),
        ("W's SAMPLE PARKA - BLACK (FW-1234)", "SAMPLE PARKA - NAVY (FW-1234)", "FW-1234"),
    ):
        assert len(run(a, b, model=model).groups) == 2, a
    # 別の店どうしはこの規則では結ばない（型番一致・候補の規則に任せる）
    r = build_groups(
        [
            item(
                "y:1",
                name="Sample Sweater Steel Gray【FW-1234】",
                model="FW-1234",
                model_source="name",
                shop="s1",
            ),  # fmt: skip
            item(
                "y:2",
                name="Sample Sweater Desert【FW-1234】",
                model="FW-1234",
                model_source="name",
                shop="s2",
            ),  # fmt: skip
        ],
        R,
    )
    assert "color_variant" not in groups_of(r).values()


def test_color_variants_respect_name_derived_model_numbers():
    """商品名から補った型番が明確に違う（年度違いの品番）なら、名前が同じ色違いでもまとめない。"""
    r = build_groups(
        [
            item(
                "y:1",
                name="SAMPLE HOODIE - BLACK (FW-51023)",
                model="FW-51023",
                model_source="name",
                shop="s1",
            ),  # fmt: skip
            item(
                "y:2",
                name="SAMPLE HOODIE - NAVY (FW-52024)",
                model="FW-52024",
                model_source="name",
                shop="s1",
            ),  # fmt: skip
        ],
        R,
    )
    assert len(r.groups) == 2


def test_same_shop_same_name_listings_that_differ_only_by_variant_color():
    """商品名に色がなく、色はバリエーションにだけある出品（店が色ごとに分けている）。
    同じ店・同じ名前・同じ価格で色の系統が1つずつ違えばまとめる。"""
    kw = {"shop": "s1", "price": 88000}
    r = build_groups(
        [
            item("c:1", "Rip Stop Pants", colors=["黒"], **kw),
            item("c:2", "Rip Stop Pants", colors=["茶"], **kw),
            item("c:3", "Rip Stop Pants", colors=["黒"], **{**kw, "shop": "s2"}),  # 別の店
            item("c:4", "Rip Stop Pants", colors=["紺"], **{**kw, "price": 99000}),  # 別の価格
        ],
        R,
    )
    multi = [set(m) for m in groups_of(r) if len(m) > 1]
    assert multi == [{"c:1", "c:2"}]


def test_same_shop_same_name_is_not_grouped_when_colors_repeat_or_name_is_generic():
    kw = {"shop": "s1", "price": 16500}
    r = build_groups(
        [
            # 同じ名前で黒が2つ → プリント違い等の別商品の疑い。まとめない
            item("d:1", "Graphic Long Tee", colors=["黒"], **kw),
            item("d:2", "Graphic Long Tee", colors=["黒"], **kw),
            item("d:3", "Graphic Long Tee", colors=["白"], **kw),
            # 一般的な短い商品名はまとめない
            item("e:1", "T-SHIRT", colors=["黒"], **kw),
            item("e:2", "T-SHIRT", colors=["白"], **kw),
            # 店のカテゴリ名がブランドとして読まれたもの（セレクト品）は使わない
            item("g:1", "Fleece Zip Jacket", brand_id=None, brand="SELECT", colors=["黒"], **kw),
            item("g:2", "Fleece Zip Jacket", brand_id=None, brand="SELECT", colors=["白"], **kw),
            # 色が分からない・複数の色は使わない
            item("f:1", "Easy Wide Trousers", colors=[], **kw),
            item("f:2", "Easy Wide Trousers", colors=["黒", "白"], **kw),
        ],
        R,
    )
    assert [m for m in groups_of(r) if len(m) > 1] == []


def test_same_shop_model_with_abbreviated_purple():
    """「K.GRAY」「G.PPL」のように略号の色だけが違う同じ店・同じ型番の出品はまとめる。"""
    kw = {"shop": "s1", "price": 38500, "model": "UC1F4501", "model_source": "name"}
    r = build_groups(
        [
            item("u:1", "FICTION WORKS UC1F4501 K.GRAY", **kw),
            item("u:2", "FICTION WORKS UC1F4501 G.PPL", **kw),
        ],
        R,
    )
    assert [set(m) for m in groups_of(r) if len(m) > 1] == [{"u:1", "u:2"}]
