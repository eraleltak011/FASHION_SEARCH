import pytest

from app.categories import CategoryNode
from app.category_master import CategoryMaster, genre_match_strings, get_master
from app.normalize import build_product
from app.providers.yahoo import YHit

MINI = {
    "categories": [
        {
            "id": "pants",
            "name": "パンツ",
            "children": [
                {"id": "cargo", "name": "カーゴパンツ"},
                {"id": "easy", "name": "イージーパンツ"},
                {"id": "pants_other", "name": "その他パンツ"},
            ],
        },
        {"id": "other", "name": "その他"},
    ],
    "exclude_genre": ["下着"],
    "genre_rules": [
        {"category": "cargo", "genre": ["カーゴ"]},
        {"category": "pants_other", "genre": ["パンツ"]},
    ],
    "keyword_rules": [
        {"category": "easy", "within": "pants", "keywords": ["イージー"]},
        {"category": "cargo", "within": "pants", "keywords": ["cargo"]},
    ],
    "gender_rules": {
        "unisex_keywords": ["ユニセックス"],
        "men_genre_prefix": ["メンズ"],
        "women_genre_prefix": ["レディース"],
        "men_genre_ids": [2495],
        "women_genre_ids": [2494],
    },
}


def classify(master, genres, name, ids=(), brands=None):
    return master.classify(
        genre_names_leaf_to_root=genres,
        genre_ids=list(ids),
        product_name=name,
        brand_names=brands,
    )


def test_genre_rule_maps_men_and_women_to_same_category():
    m = CategoryMaster(MINI)
    a = classify(m, ["メンズカーゴパンツ", "メンズボトムス、パンツ"], "X")
    b = classify(m, ["レディースカーゴパンツ", "レディースボトムス、パンツ"], "X")
    assert a.primary.id == b.primary.id == "cargo"
    assert a.primary.path == ["パンツ", "カーゴパンツ"]
    assert (a.gender, b.gender) == ("men", "women")
    assert a.ids == ["cargo", "pants"]


def test_keyword_refines_generic_genre_and_drops_generic_from_ids():
    m = CategoryMaster(MINI)
    c = classify(m, ["その他メンズボトムス、パンツ"], "リラックス イージーパンツ")
    assert c.primary.id == "easy"
    assert c.primary.matched_by.startswith("name_keyword:")
    assert "pants_other" not in c.ids


def test_keyword_on_specific_genre_is_added_as_secondary():
    m = CategoryMaster(MINI)
    c = classify(m, ["メンズカーゴパンツ"], "イージーカーゴ")
    assert c.primary.id == "cargo" and "easy" in c.ids


def test_brand_name_and_reading_are_ignored_for_keywords():
    m = CategoryMaster(MINI)
    c = classify(
        m,
        ["その他メンズボトムス、パンツ"],
        "CARGO WORKS（カーゴワークス） パンツ",
        brands=["CARGO WORKS"],
    )
    assert c.primary.id == "pants_other"


def test_exclude_genre_and_fallback():
    m = CategoryMaster(MINI)
    assert classify(m, ["ボクサーパンツ", "メンズ下着"], "X").primary.id == "other"
    unknown = classify(m, ["腕時計"], "X")
    assert unknown.primary.id == "other" and unknown.primary.matched_by == "fallback"
    assert unknown.gender is None


def test_gender_unisex_keyword_and_genre_id():
    m = CategoryMaster(MINI)
    assert classify(m, ["メンズカーゴパンツ"], "ユニセックス cargo").gender == "unisex"
    assert classify(m, ["カーゴパンツ"], "X", ids=[2494, 1]).gender == "women"


def test_generic_names_are_joined_with_parent():
    assert genre_match_strings(["パンツ", "ジャージ、スウェット", "メンズ"]) == [
        "ジャージ、スウェット パンツ",
        "ジャージ、スウェット",
        "メンズ",
    ]


def test_master_validation():
    bad = {**MINI, "genre_rules": [{"category": "nope", "genre": ["x"]}]}
    with pytest.raises(ValueError, match="unknown category"):
        CategoryMaster(bad)
    with pytest.raises(ValueError, match="required"):
        CategoryMaster({"categories": [{"id": "a", "name": "A"}]})


def yahoo_tree():
    return [
        CategoryNode(
            2495,
            "メンズファッション",
            [
                CategoryNode(
                    36624,
                    "ボトムス、パンツ",
                    [
                        CategoryNode(36645, "カーゴパンツ"),
                        CategoryNode(36659, "その他ボトムス、パンツ"),
                    ],
                ),
                CategoryNode(1, "下着", [CategoryNode(2, "ボクサーパンツ")]),
            ],
        ),
        CategoryNode(2494, "レディースファッション", [CategoryNode(37000, "カーゴパンツ")]),
    ]


def test_yahoo_ids_collapse_to_parent_and_respect_gender():
    m = CategoryMaster(MINI)
    assert m.yahoo_ids_for("cargo", yahoo_tree(), {2495}) == [
        36624
    ]  # キーワード規則あり → グループ全体
    assert sorted(m.yahoo_ids_for("pants", yahoo_tree())) == [36624, 37000]
    no_kw = {**MINI, "keyword_rules": []}
    assert CategoryMaster(no_kw).yahoo_ids_for("cargo", yahoo_tree()) == [36645, 37000]


def test_real_master_loads_and_classifies_fixture(ok_payload):
    master = get_master()
    assert master.nodes["other"]
    products = [build_product(YHit.model_validate(h)) for h in ok_payload["hits"]]
    assert all(p.own_category is not None for p in products)


def test_refine_only_keyword_is_not_added_to_specific_category():
    doc = {
        **MINI,
        "keyword_rules": [
            {"category": "easy", "within": "pants", "refine_only": True, "keywords": ["イージー"]}
        ],
    }
    m = CategoryMaster(doc)
    assert "easy" not in classify(m, ["メンズカーゴパンツ"], "イージーカーゴ").ids
    assert classify(m, ["その他メンズボトムス、パンツ"], "イージー").primary.id == "easy"


def test_name_fallback_only_for_listed_genres():
    doc = {
        **MINI,
        "name_fallback": {
            "genres": ["アウトドアウエアその他"],
            "rules": [
                {"category": "cargo", "keywords": ["カーゴ"]},
                {"category": "pants_other", "keywords": ["パンツ"]},
            ],
        },
    }
    m = CategoryMaster(doc)
    outdoor = ["アウトドアウエアその他", "アウトドアウェア"]
    c = classify(m, outdoor, "ナイロン カーゴパンツ")
    assert c.primary.id == "cargo"
    assert c.primary.matched_by == "name_fallback:カーゴ"
    assert classify(m, outdoor, "ネックウォーマー").primary.id == "other"
    # 対象外の取得元カテゴリでは商品名を見ない
    assert classify(m, ["メンズ腕時計"], "パンツ").primary.id == "other"


def test_name_fallback_rule_must_refer_to_known_category():
    doc = {
        **MINI,
        "name_fallback": {"genres": ["x"], "rules": [{"category": "nope", "keywords": ["a"]}]},
    }
    with pytest.raises(ValueError):
        CategoryMaster(doc)


@pytest.mark.parametrize(
    ("genres", "name", "expected"),
    [
        (
            ["メンズワイシャツ、フォーマルシャツ", "メンズスーツ、フォーマル"],
            "オックスフォード シャツ",
            "shirt",
        ),
        (["メンズカジュアルスーツ", "メンズスーツ、フォーマル"], "ジャケット＆パンツ", "allinone"),
        (["メンズビジネスジャケット", "メンズスーツ、フォーマル"], "ウール ジャケット", "tailored"),
        (["メンズ礼服、喪服", "メンズスーツ、フォーマル"], "ブラックスーツ", "other"),
        (
            ["メンズレインコート、レインジャケット", "メンズレイングッズ、雨具"],
            "防水 ジャケット",
            "mountain",
        ),
        (["アウトドアウェア　フリース", "アウトドアウェア"], "フリース ベスト", "vest"),
        (["アウトドアウエアその他", "アウトドアウェア"], "ボタンダウンシャツ", "shirt"),
        (["アウトドアウエアその他", "アウトドアウェア"], "メッシュ Tシャツ", "tshirt"),
        (["アウトドアウエアその他", "アウトドアウェア"], "ウール ニット帽", "hats"),
        (["アウトドアウエアその他", "アウトドアウェア"], "ネックゲイター", "other"),
    ],
)
def test_real_master_formal_rain_fleece_and_name_fallback(genres, name, expected):
    assert classify(get_master(), genres, name).primary.id == expected


def test_no_genre_name_and_description_rules():
    """取得元にカテゴリがない商品（カラーミー）は、商品名 → 説明文の正規表現で決める。"""
    m = get_master()

    def cls(name, desc=None, brand=None):
        c = m.classify(
            genre_names_leaf_to_root=[],
            genre_ids=[],
            product_name=name,
            brand_names=[brand] if brand else None,
            description=desc,
        )
        return c.primary.id, c.ids

    assert cls("【MINE】ZIP-UP HOODIE", brand="MINE")[0] == "hoodie"
    assert cls("TOY / GARMENT DYED DOWN JACKET (BLACK)")[0] == "down"
    assert cls("TOY / BUTTON DOWN SHIRT")[0] == "shirt"  # ボタンダウンはダウンではない
    assert cls("CHINO BUCKET HAT")[0] == "hats"
    assert cls("3-PACK SOCKS")[0] == "goods_other"
    assert cls("COTTON CAPE")[0] == "other"  # CAP は語の区切りでだけ当たる
    pid, ids = cls("CORDUROY 5P WIDE PANTS")
    assert pid == "wide" and "pants" in ids  # keyword_rules（ワイド）も付く
    assert cls("MODEL-X", "当店の注意書きです。<BR>ウールを使用したVネックニット<BR>")[0] == "knit"
    assert cls("MODEL-Y", "補強されたトーキャップ<BR>キャップ付きのジップ")[0] == "other"
    assert cls("Lightning 2024年 10月号 Vol.366", "タフなジャケット。")[0] == "other"
    assert m.is_non_wear_name("TOY / FLAT-BOTTOM FLASK / 300ml (NATURAL)")
    assert m.is_non_wear_name("【TOY】3D LOGO ASH TRAY")
    assert not m.is_non_wear_name("TOY / LEATHER WALLET")
    assert not m.is_non_wear_name("TOY / CUPRO SHIRT")  # cups は語の区切りでだけ当たる
    assert m.is_non_wear_name("TOY / FLOWER VASE")
    assert m.is_non_wear_name("TOY / DESK LUMP")
    assert not m.is_non_wear_name("TOY / CLAMP BELT")  # lamp は語の区切りでだけ当たる
    assert cls("TOY / 5 POCKETS DENIM")[0] == "denim"
    assert cls("TOY / 5PANEL")[0] == "hats"
    assert cls("TOY / TRACK SUIT")[0] == "sweatpants"
    assert cls("TOY / WOOL KNITWEAR")[0] == "knit"
    assert cls("TOY / TURTLENECK")[0] == "knit"
    assert cls("TOY / LINEN TUNIC")[0] == "tops_other"
    assert cls("TOY / LINEN ROBE")[0] == "dress"
    # ブランド名の ROBE de PEAU と wardrobe は dress にしない
    assert cls("ROBE de PEAU / WARDROBE NO.1")[0] == "other"
    assert cls("TOY | Sweet Shirts | Gray")[0] == "sweat"  # Sweat の綴り違い（shirt にしない）
    assert cls("TOY / KINCHAKU")[0] == "bags_other"
    assert cls("TOY / SILVER NECKLESS")[0] == "accessory"
    assert cls("TOY / ARM WARMERS")[0] == "goods_other"
    # 取得元のカテゴリがある商品には使わない
    c = m.classify(genre_names_leaf_to_root=["バッグ"], genre_ids=[], product_name="KNIT CAP")
    assert c.primary.id == "bags_other"


def test_gender_fallback_for_items_without_source_gender():
    """取得元に性別がない商品（カラーミー）だけ、商品名・店のカテゴリ名・独自カテゴリから補う。"""
    m = get_master()

    def g(name, shop_category=None, genres=None, ids=None):
        c = m.classify(
            genre_names_leaf_to_root=genres or [],
            genre_ids=ids or [],
            product_name=name,
            shop_category=shop_category,
        )
        return c.gender, c.gender_source

    assert g("TOY / LINEN LONG DRESS") == ("women", "category:dress")
    assert g("TOY / WOOL FLARE SKIRT")[0] == "women"
    assert g("TOY / COTTON SHIRT", "BATONER - WOMEN") == ("women", "word:women (shop_category)")
    assert g("TOY / COTTON SHIRT", "BATONER - MEN") == ("men", "word:men (shop_category)")
    assert g("TOY WOMEN'S TEE")[0] == "women"  # WOMEN の中の MEN には当たらない
    assert g("ウィメンズ スウェット")[0] == "women"  # ウィメンズの中のメンズにも当たらない
    assert g("メンズ スウェット")[0] == "men"
    assert g("TOY / COTTON SHIRT") == (None, None)  # 根拠なし → 決めない
    assert g("MEN & WOMEN TEE") == (None, None)  # 両方書いてある → 決めない
    assert g("TOY / LINEN ALL IN ONE")[0] is None  # オールインワンは決めない
    assert g("TOY MEN'S DRESS SHIRT")[0] == "men"  # 語がカテゴリより先
    # 取得元のカテゴリで性別が決まる商品（Yahoo!）は変えない
    assert g("ワンピース", genres=["ワンピース", "メンズファッション"], ids=[2495])[0] == "men"
    assert g("ユニセックス ワンピース")[0] == "unisex"


def test_sweater_is_not_tagged_as_sweat():
    """SWEATER の中の SWEAT でスウェットを足さない（SWEAT SHIRT は従来どおり）。"""
    m = get_master()
    knit = classify(m, ["ニット、セーター"], "MOHAIR CREW NECK SWEATER")
    assert knit.primary.id == "knit" and "sweat" not in knit.ids
    sweat = classify(m, ["ニット、セーター"], "SWEAT SHIRT KNIT")
    assert "sweat" in sweat.ids


def test_hoodie_in_sweat_genre_becomes_hoodie():
    """取得元がトレーナーでも、商品名が HOODIE / HOODY ならパーカー（スウェットから外す）。"""
    m = get_master()
    c = classify(m, ["メンズトレーナー"], "TECH SWEAT HOODIE BLACK")
    assert c.primary.id == "hoodie" and "sweat" not in c.ids
    c = classify(m, ["メンズトレーナー"], "SOLID BIG HEAVY ZIP HOODY")
    assert c.primary.id == "hoodie" and "sweat" not in c.ids
    plain = classify(m, ["メンズトレーナー"], "HEAVY CREW NECK SWEAT")
    assert plain.primary.id == "sweat"


def test_hooded_sweat_shirt_without_genre_is_hoodie():
    m = get_master()
    c = classify(m, [], "PULLOVER HOODED SWEAT SHIRT")
    assert c.primary.id == "hoodie" and "sweat" not in c.ids


def test_parka_without_long_vowel_is_hoodie():
    """「パーカ」（長音なし）もパーカー。"""
    c = classify(get_master(), [], "SP加工3飛び裏毛パーカ(TEST)")
    assert c.primary.id == "hoodie" and "sweat" not in c.ids


def test_crew_neck_t_is_tshirt():
    """「CREW NECK T」は T シャツ（「CREW NECK」だけのスウェット扱いにしない）。"""
    m = get_master()
    assert classify(m, [], "STILL TEST CREW NECK T [AB01][BLACK]").primary.id == "tshirt"
    assert classify(m, [], "HEAVY CREW NECK TOPS").primary.id != "tshirt"


def test_mohair_crew_neck_is_knit_and_women_label_sets_gender():
    """モヘアのクルーネックはニット（CREW NECK だけでスウェットにしない）。店のカテゴリ WOMEN は女性。"""
    m = get_master()
    c = m.classify(
        genre_names_leaf_to_root=[],
        genre_ids=[],
        product_name="TESTBRAND - WOMEN / PURE MOHAIR CREW NECK AB-01",
        brand_names=["TESTBRAND"],
        shop_category="TESTBRAND - WOMEN",
    )
    assert c.primary.id == "knit" and c.gender == "women"
    assert classify(m, [], "MOHAIR STOLE").primary.id == "neckwear"
    assert classify(m, [], "HEAVY CREW NECK").primary.id == "sweat"
    w = m.classify(genre_names_leaf_to_root=[], genre_ids=[], product_name="TEST WOMAN TEE")
    assert w.gender == "women"


def test_sweat_zip_parka_is_hoodie():
    m = get_master()
    for genres in ([], ["メンズトレーナー"]):
        c = classify(m, genres, "HIGH-TWIST COMPACT SWEAT ZIP PARKA(BLACK)")
        assert c.primary.id == "hoodie" and "sweat" not in c.ids


def test_gender_symbols_and_sleeve_t():
    """♀ / ♂ の記号で性別を決める。「〜 SLEEVE T」は T シャツ。"""
    m = get_master()
    w = classify(m, [], "TESTBRAND ♀CREW NECK DOLMAN SLEEVE T [000][NAVY]")
    assert w.gender == "women" and w.primary.id == "tshirt"
    assert classify(m, [], "TESTBRAND ♂CREW NECK T").gender == "men"


def test_german_trainer_is_shoes():
    m = get_master()
    assert classify(m, [], "TESTBRAND GERMAN TRAINER [AB01][BLACK]").primary.id == "shoes"
    assert classify(m, [], "ジャーマントレーナー TEST").primary.id == "shoes"
    assert classify(m, [], "HEAVY TRAINER").primary.id == "sweat"


def test_brand_rule_makes_shoe_brand_items_shoes():
    """服を作らないブランド（brand_rules）は、服のカテゴリになっても靴にする。バッグはそのまま。"""
    from types import SimpleNamespace

    m = CategoryMaster(
        {
            **MINI,
            "categories": [*MINI["categories"], {"id": "shoes", "name": "シューズ"},
                           {"id": "bags", "name": "バッグ"}],
            "brand_rules": [{"brands": ["Test Shoemaker"], "category": "shoes"}],
        }
    )  # fmt: skip
    pants = classify(m, ["メンズパンツ"], "CITIZEN TRAINER")
    p = SimpleNamespace(own_category=pants.primary, own_category_ids=pants.ids,
                        master_brand="TEST SHOEMAKER", brand=None)  # fmt: skip
    assert (
        m.apply_brand_rules(p) and p.own_category.id == "shoes" and p.own_category_ids == ["shoes"]
    )
    bag = classify(m, [], "X")
    bag.primary.id = "bags"
    q = SimpleNamespace(own_category=bag.primary, own_category_ids=["bags"],
                        master_brand="Test Shoemaker", brand=None)  # fmt: skip
    assert not m.apply_brand_rules(q) and q.own_category.id == "bags"


def test_check_shirt_in_sweat_genre_is_shirt():
    m = get_master()
    c = classify(m, ["メンズトレーナー"], "2023AW「Signal Check Shirts/シグナルチェックシャツ」")
    assert c.primary.id == "shirt" and "sweat" not in c.ids
    assert classify(m, ["メンズトレーナー"], "HEAVY SWEAT SHIRT").primary.id == "sweat"


def test_gender_from_description_tags():
    """説明文のタグの並び（カンマ区切り）の性別の語は使う。本文中の語は使わない。"""
    m = get_master()

    def g(desc):
        return m.classify(
            genre_names_leaf_to_root=[], genre_ids=[], product_name="TEST DENIM PANTS",
            description=desc,
        ).gender  # fmt: skip

    assert g("本体:コットン100%<br>TESTBRAND,テストブランド, WOMENS, <br> 10,000円") == "women"
    assert g("説明<br> メンズ, MENS,Tシャツ、 TESTBRAND <br> 9,000円") == "men"
    assert g("TESTBRAND,テストブランド,MENS,, <br> 9,000円") == "men"
    assert g("メンズにもレディースにもおすすめです。") is None
    assert g("TESTBRAND, MENS, WOMENS, <br>") is None


def test_chino_or_cargo_jacket_is_not_pants():
    m = get_master()
    assert classify(m, [], "TESTBRAND | CORPORATE CHINO JACKET | BLACK").primary.id == "jacket"
    assert classify(m, [], "CARGO SHIRT").primary.id == "shirt"
    assert classify(m, [], "WIDE CHINO TROUSERS").primary.id == "chino"
    assert classify(m, [], "チノジャケット").primary.id == "jacket"


def test_goods_subcategories():
    """小物の種類（取得元のカテゴリ・商品名）。服のカテゴリでも商品名が指輪・サングラスなら小物。"""
    m = get_master()

    def c(genres, name):
        return m.classify(genre_names_leaf_to_root=genres, genre_ids=[], product_name=name)

    assert c(["メンズリング、指輪", "メンズアクセサリー"], "SILVER RING").primary.id == "accessory"
    assert c(["レディースサングラス", "レディースファッション小物"], "FLIP-UP GLASSES").primary.id == (
        "eyewear")  # fmt: skip
    assert c(["メンズ手袋", "メンズファッション小物"], "LEATHER GLOVE").primary.id == "gloves"
    assert c(["メンズ二つ折り財布", "メンズ財布"], "WALLET").primary.id == "wallet"
    assert c(["メンズマフラー", "メンズファッション小物"], "WOOL MUFFLER").primary.id == "neckwear"
    assert c(["レディースキーホルダー、キーリング", "レディースファッション小物"], "KEY RING").primary.id == (
        "goods_other")  # fmt: skip
    # 「その他ファッション小物」は商品名で種類を決める
    assert c(["その他メンズファッション小物"], "レザー グローブ").primary.id == "gloves"
    # 店が「その他トップス」に登録した指輪
    r = c(["レディースその他トップス", "レディーストップス"], "ボタンリング 指輪 11号")
    assert r.primary.id == "accessory" and "tops" not in r.ids and "goods" in r.ids
    # 服の名前の「リング」「グラス」では小物にしない
    assert c(["メンズTシャツ、カットソー"], "リンガーTシャツ").primary.id == "tshirt"
    assert c(["アウトドアウェア　パンツ"], "ニーパンツ 保温 レイヤリング").primary.id != "accessory"
    # カテゴリのない商品（カラーミー）
    assert c([], "TEST / LEATHER GLOVES").primary.id == "gloves"
    assert c([], "TEST / KEY RING").primary.id == "goods_other"
    assert c([], "TEST / SILVER RING").primary.id == "accessory"
    # 服の語（THERMAL・CREW）より小物の語を優先
    assert c([], "THERMAL RIB KNIT FINGERLESS GLOVES").primary.id == "gloves"
    assert c([], "THERMAL RIB KNIT SCARF").primary.id == "neckwear"
    assert c([], "THERMAL RIB KNIT WATCH CAP").primary.id == "hats"
    assert c([], "CAMP CREW Nylon Sack (L)").primary.id == "bags_other"
    # 服の名前の一部（WALLET PANTS・バンダナ柄・スカーフ使いのカーディガン）は服のまま
    assert c([], "WALLET PANTS RESORT").primary.id != "wallet"
    assert c([], "Track Jacket - Bandana Print").primary.id == "jacket"
    assert c([], "Scarf Detail Wool Cardigan").primary.id == "cardigan"


def test_kids_are_detected():
    m = get_master()
    for name in [
        "MARNI KIDS マルニ キッズ Tシャツ",
        "Kids Dry Active T-Shirt",
        "NANGA MAGIC FLASH Jr. BACKPACK",
        "ジュニアバックパック",
        "子供服 Tシャツ",
    ]:
        assert m.is_kids(name), name
    # 服の名前に混ざる語・ブランド名では当たらない
    for name in [
        "KID MOHAIR KNIT",
        "royal baby alpaca knit",
        "1942P Bataan Boys チノパン",
        "KIDS LOVE GAITE レザーシューズ",
        "SKIDS SWEAT",
    ]:
        assert not m.is_kids(name), name
    # 取得元・店のカテゴリ名
    assert m.is_kids(None, "ベビー、キッズ、マタニティ")
    assert m.is_kids("LOGO TEE", "KIDS")


def test_jackets_move_to_leather_coverall_denim_coach():
    """ジャケット・ブルゾンのうち、商品名でレザー・カバーオール・デニムを分ける（元のカテゴリには入れない）。"""
    m = get_master()

    def cat(name, genres=()):
        c = m.classify(genre_names_leaf_to_root=list(genres), genre_ids=[], product_name=name)
        return c.primary.id, c.ids

    pid, ids = cat("【ラスト１点 (L) 】SYNTHETIC LEATHER JACKET")
    assert pid == "leather_jacket" and "jacket" not in ids and "outer" in ids
    assert cat("LEATHER COACH JACKET", ["ジャケット"])[0] == "leather_jacket"
    assert cat("ホースハイド ライダースジャケット")[0] == "leather_jacket"
    assert cat("orSlow Relax Fit Oxford Coverall")[0] == "coverall"
    assert cat("Denim Coverall Jacket")[0] == "coverall"  # デニムのカバーオールはカバーオール
    assert cat("3rd Type Denim Jacket")[0] == "denim_jacket"
    assert cat("デニム", ["Gジャン"])[0] == "denim_jacket"
    # ジャンルが Gジャン・カバーオールでも、商品名に語がなければジャケットのまま
    assert cat("LINEN WORK JACKET", ["メンズGジャン、デニムジャケット"])[0] == "jacket"
    assert cat("HUNTING JACKET", ["メンズカバーオール"])[0] == "jacket"
    assert cat("LEOPARD TRUCKER JACKET", ["ジャケット"])[0] == "jacket"
    # コーチジャケット。レザーのコーチジャケットはレザー
    assert cat("NYLON COACH JACKET", ["ジャケット"])[0] == "coach_jacket"
    assert cat("ナイロン コーチジャケット")[0] == "coach_jacket"
    assert cat("COACHES JKT")[0] == "coach_jacket"
    assert cat("COACH'S JACKET")[0] == "coach_jacket"
    # 襟だけ革はデニム、ブレザー・シルクスエードは革にしない
    assert cat("LEATHER COLLAR DENIM JACKET")[0] == "denim_jacket"
    assert cat("ナイロン ブレザー ジャケット", ["ジャケット"])[0] == "jacket"
    assert cat("SILK SUEDE SHIRTS JACKET", ["ジャケット"])[0] == "jacket"
    assert cat("WOOL JACKET (DENIM BLUE)", ["ジャケット"])[0] == "jacket"
    # ジャケット・ブルゾン以外は移さない
    assert cat("HORSEHIDE CAR COAT", ["コート"])[0] == "coat"
    assert cat("DEERSKIN VEST")[0] == "vest"
