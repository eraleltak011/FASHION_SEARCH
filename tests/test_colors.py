"""色の名寄せ（config/color_families.yaml）。データは架空。"""

from app.colors import color_families, colorme_option_colors, colors_from_name, load_colors


def test_families_have_unique_ids_and_names():
    fams = load_colors().families
    assert len({f.id for f in fams}) == len({f.name for f in fams}) == len(fams)
    assert {"黒", "白", "グレー", "紺", "カーキ・オリーブ", "マルチ"} <= {f.name for f in fams}


def test_spelling_variants_are_grouped():
    assert color_families(["BLACK", "ブラック", "黒", "BLK", "ｸﾛ", "墨黒"]) == ["黒"]
    assert color_families(["チャコール"]) == ["グレー"]
    assert color_families(["ＮＡＶＹ"]) == ["紺"]  # 全角
    assert color_families(["FADED INDIGO"]) == ["青"]


def test_longest_word_first_and_multiple_families():
    assert color_families(["オフホワイト"]) == ["オフホワイト"]  # 「ホワイト」と二重にしない
    assert color_families(["BLACK×WHITE"]) == ["黒", "白"]
    assert color_families(["マルチカラー"]) == ["マルチ"]


def test_unknown_colors_are_not_guessed():
    assert color_families(["謎の色", "FADED", "28", "SIZE 2", "M"]) == []
    # 英字は単語の区切りで当てる / color_words は後ろにカナが続けば当てない
    assert color_families(["STANDARD", "TAILORED", "クロップド", "モカシン", "エンジニア"]) == []


def test_colors_from_name_skips_brand_and_risky_words():
    assert colors_from_name("フィクション 黒 ワイドパンツ") == ["黒"]
    assert colors_from_name("WHITE MOUNTAINEERING ジャケット") == []
    assert colors_from_name("BLUE TONE COAT", ["BLUE TONE"]) == []  # 商品のブランド名は消す
    # 商品名では color_words を使わない（ボタン・マルチポケット・サンドウォッシュ）
    assert colors_from_name("タンカラー マルチポケット サンドウォッシュ シャツ") == []
    assert colors_from_name(None) == []


def _v(o1, o2="", stock=1):
    return {"id": 1, "option1_value": o1, "option2_value": o2, "stock_num": stock}


def test_colorme_option_colors():
    hit = {
        "_colorme": {
            "variants": [
                _v("FADED BLACK", "28"),
                _v("FADED BLACK", "30"),
                _v("ネイビー", "M"),
                _v("ホワイト", "M", stock=0),  # 在庫0の色は除く
            ]
        }
    }
    # サイズ（28・30・M）は色の辞書に当たらないので色にしない
    assert colorme_option_colors(hit) == ["FADED BLACK", "ネイビー"]
    sizes_only = {"_colorme": {"variants": [_v("S"), _v("M"), _v("SIZE 2"), _v("FREE")]}}
    assert colorme_option_colors(sizes_only) == []
    # 全部在庫0なら全部（売り切れの商品は検索に出ないが、色は残す）
    sold = {"_colorme": {"variants": [_v("グレー", stock=0)]}}
    assert colorme_option_colors(sold) == ["グレー"]
    assert colorme_option_colors({}) == []


def test_build_product_reads_colorme_variant_colors():
    from app.normalize import build_product
    from app.providers.yahoo import YHit

    hit = {
        "code": "cm-x_1",
        "name": "架空のワイドパンツ",
        "description": "",
        "headLine": "",
        "inStock": True,
        "price": 10000,
        "brand": {"name": "FICTION WORKS"},
        "_colorme": {"variants": [_v("FADED BLACK", "28"), _v("TOP DARK OLIVE", "30")]},
    }
    p = build_product(YHit.model_validate(hit), raw=hit)
    assert p.colors == ["FADED BLACK", "TOP DARK OLIVE"]
    assert p.color_families == ["黒", "カーキ・オリーブ"]
    # raw を渡さないとき（Yahoo!）はバリエーションを読まない
    assert build_product(YHit.model_validate(hit)).color_families == []


def test_extract_all_reads_colors_with_dictionary():
    """本文の色も名寄せ辞書で読む（漢字の色を読み、OFF WHITE を白と二重に数えない）。"""
    from app.colors import color_families
    from app.extraction import extract_all

    ex = extract_all("テストシャツ", None, "カラー：黒 / OFF WHITE / 紺")
    assert color_families(ex.colors) == ["黒", "オフホワイト", "紺"]
    assert extract_all("WHITE MOUNTAINEERING パーカー", None, None).colors == []
