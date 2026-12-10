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
