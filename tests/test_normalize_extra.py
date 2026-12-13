"""色の系統・型番の補完・ブランド正式名（データは架空）。"""

from app.grouping import BrandResolver
from app.normalize_extra import color_families, master_brand, model_from_name

R = BrandResolver(
    [
        {"name": "FICTION WORKS", "aliases": ["フィクションワークス"], "yahoo_brand_ids": [9001]},
        {"name": "DUMMY PIER77", "aliases": ["ダミーピア77"], "yahoo_brand_ids": [9002]},
        {"name": "NOID BRAND"},  # ID なし
    ]
)


def test_color_families():
    assert color_families(["BLACK", "ブラック", "Black"]) == ["黒"]
    assert color_families(["オフホワイト", "WHITE"]) == ["オフホワイト", "白"]
    assert color_families(["OLIVE", "カーキ"]) == ["カーキ・オリーブ"]
    assert color_families(["チャコール"]) == ["グレー"]
    assert color_families(["謎の色"]) == []


def test_master_brand():
    assert master_brand(R, 9001, "x", None) == "FICTION WORKS"
    assert master_brand(R, None, "フィクションワークス", None) == "FICTION WORKS"
    assert master_brand(R, None, "ブランド登録なし", "NOID BRAND シャツ") == "NOID BRAND"
    assert master_brand(R, 1234, "OTHER", "NOID BRAND シャツ") is None  # 他ブランドとして登録


def test_model_from_name():
    assert (
        model_from_name(R, "FICTION WORKS パンツ FW-2210 オリーブ", ["FICTION WORKS"]) == "FW2210"
    )
    # ブランド名の一部（PIER77）は型番にしない
    assert model_from_name(R, "DUMMY PIER77 ジャケット DP-5501", ["DUMMY PIER77"]) == "DP5501"
    # 型番らしき語が2つ以上なら決めない
    assert model_from_name(R, "FICTION WORKS FW-2210 × FW-3310 セット", ["FICTION WORKS"]) is None
    assert model_from_name(R, "FICTION WORKS パンツ", ["FICTION WORKS"]) is None


def test_sale_info():
    from app.normalize_extra import sale_info
    from app.providers.yahoo import YPriceLabel

    lab = YPriceLabel.model_validate(
        {"defaultPrice": 20000, "discountedPrice": 15000, "periodEnd": 1900000000}
    )
    s = sale_info(15000, lab, "パンツ")
    assert s.kind == "sale" and s.discount_rate == 25 and s.period_end.year == 2030
    below = sale_info(
        8000, YPriceLabel.model_validate({"defaultPrice": 8000, "fixedPrice": 10000}), "x"
    )
    assert below.kind == "below_list" and below.discount_rate == 20
    assert sale_info(
        10000, YPriceLabel.model_validate({"fixedPrice": 10000}), "【SALE】シャツ"
    ).kind == ("label_only")
    assert sale_info(10000, YPriceLabel.model_validate({"fixedPrice": 10000}), "シャツ") is None
    assert sale_info(10000, None, "シャツ 30%OFF").discount_rate is None  # 表記だけでは率を作らない


def test_auto_brands_with_plain_words_are_not_searched_in_names():
    """自動で足したブランドのふつうの語は、ブランド項目と同じときだけ当てる（2026-12-11）。"""
    r = BrandResolver(
        [
            {"name": "COLOR COMMUNICATIONS", "aliases": ["Color"], "auto": True},
            {"name": "DETAIL", "auto": True},
            {"name": "CAMP", "aliases": ["CAMP"]},  # 人が管理するマスタは今までどおり探す
        ]
    )
    assert master_brand(r, None, "Color", None) == "COLOR COMMUNICATIONS"
    assert master_brand(r, None, "", "COLOR COMMUNICATIONS T-SHIRT") == "COLOR COMMUNICATIONS"
    assert master_brand(r, None, "", "COLOR DENIM SLACKS") is None
    assert master_brand(r, None, "ブランド登録なし", "POCKET DETAIL PANT") is None
    assert master_brand(r, None, "DETAIL", None) == "DETAIL"
    assert master_brand(r, None, "", "CAMP SHIRT") == "CAMP"


def test_auto_plain_words_do_not_publish_by_name(monkeypatch):
    """保存・表示の判定（Masters）でも、自動で足したふつうの語は商品名から探さない。"""
    import app.brand_master
    from app.masters import load_masters

    brands = [
        {"name": "COLOR COMMUNICATIONS", "aliases": ["Color"], "auto": True},
        {"name": "CAMP", "aliases": []},
    ]
    monkeypatch.setattr(app.brand_master, "load_brands", lambda config_dir=None: brands)
    m = load_masters()
    assert m.keep_product(None, "Color", "BACKPACK")
    assert m.keep_product(None, "", "COLOR COMMUNICATIONS CAP")
    assert not m.keep_product(None, "", "LIMITED COLOR ver. BLACK")
    assert m.keep_product(None, "", "CAMP SHIRT")


def test_auto_brands_are_searched_with_word_edges():
    """自動で足したブランドは、長い名前でも区切りがあるときだけ商品名から当てる（2026-12-13。
    「Lace Line」→ CELINE、「BACKPACKING」→ PACKING の誤りがあった）。人が管理するマスタは今までどおり。"""
    r = BrandResolver(
        [
            {"name": "CELINE", "auto": True},
            {"name": "BRIEFING", "auto": True},
            {"name": "SSSTEIN", "aliases": []},
        ]
    )
    assert master_brand(r, None, "", "Tule Lace Line Sleeve Dress") is None
    assert master_brand(r, None, "", "CELINE ロゴ Tシャツ") == "CELINE"
    assert master_brand(r, None, "", "MOBILE POUCH M／BRIEFING（ブリーフィング）") == "BRIEFING"
    assert master_brand(r, None, "", "SSSTEINコート") == "SSSTEIN"


def test_auto_brand_edges_in_publish_check(monkeypatch):
    import app.brand_master
    from app.masters import load_masters

    brands = [{"name": "CELINE", "aliases": [], "auto": True}]
    monkeypatch.setattr(app.brand_master, "load_brands", lambda config_dir=None: brands)
    m = load_masters()
    assert not m.keep_product(None, "", "Tule Lace Line Sleeve Dress")
    assert m.keep_product(None, "", "[CELINE] トリオンフ Tシャツ")


def test_auto_plain_word_brand_readings_are_not_searched():
    """ふつうの語の自動ブランドは、読み（別名）でも商品名から探さない（PRAS の「プラス」）。"""
    r = BrandResolver([{"name": "PRAS", "aliases": ["プラス"], "auto": True}])
    assert master_brand(r, None, "", "ハーフジップニット ニット プラス") is None
    assert master_brand(r, None, "PRAS", None) == "PRAS"
