"""寸法の読み取り（表形式・単一サイズ）。例文はすべて架空。"""

from app.extraction import extract_all


def sizes(desc: str) -> dict[str, dict[str, float]]:
    ex = extract_all(None, None, desc)
    return {
        m.size: {k: v for k, v in m.model_dump().items() if k.endswith("_cm") and v is not None}
        for m in ex.measurements
    }


def test_slash_table():
    d = "サイズ / 肩幅 / 身幅 / 着丈 / 袖丈 S / 45.0cm前後 / 52.5cm前後 / 72.0cm前後 / 61.0cm前後 M / 46.5cm前後 / 56.0cm前後 / 75.0cm前後 / 63.5cm前後"
    r = sizes(d)
    assert r["S"] == {
        "shoulder_cm": 45.0,
        "chest_width_cm": 52.5,
        "length_cm": 72.0,
        "sleeve_cm": 61.0,
    }
    assert r["M"]["sleeve_cm"] == 63.5


def test_bracket_table_and_compact_rows():
    d = "■サイズ 着丈/身幅/肩幅/袖丈 【S】70/59/62/14.5 【M】71/61/63/15 モデル:179cm"
    assert sizes(d)["M"] == {
        "length_cm": 71,
        "chest_width_cm": 61,
        "shoulder_cm": 63,
        "sleeve_cm": 15,
    }
    d2 = "サイズ:【肩幅・身幅・着丈・袖丈】 M :【約47cm・約53cm・約66cm・約43cm】 L :【約50cm・約55cm・約69cm・約45cm】"
    assert sizes(d2)["L"]["length_cm"] == 69


def test_vertical_table():
    d = "■SIZE M(38) L(40) XL(42) 着丈 69cm 70cm 72cm 身幅 53cm 55cm 57cm ヒップ 90 92 94 袖丈 59cm 61cm 62cm ※誤差"
    r = sizes(d)
    assert r["XL"] == {"length_cm": 72, "chest_width_cm": 57, "sleeve_cm": 62}


def test_skip_column_keeps_alignment():
    d = "サイズ ウエスト/ヒップ/股上/股下 (L) 82 / 100 / 30 / 81 (XL) 86 / 104 / 31 / 82"
    r = sizes(d)
    assert r["L"] == {"waist_cm": 82, "rise_cm": 30, "inseam_cm": 81}


def test_unknown_column_header_is_not_used():
    # 「ヒザ下」は未知の列。列の対応が取れないので表として読まない
    d = "サイズ ヒザ下/股上/股下 [0] 52 34 43"
    assert "0" not in sizes(d)


def test_lost_newline_and_fullwidth():
    d = "コットン100%S 肩幅37.5cm 身幅45cm 着丈61cmM 肩幅42cm 身幅49.5cm 着丈64cm"
    r = sizes(d)
    assert r["S"]["shoulder_cm"] == 37.5 and r["M"]["chest_width_cm"] == 49.5
    d2 = (
        "ＳＩＺＥ ２（肩幅43ｃｍ 身幅 51ｃｍ 着丈 69ｃｍ） ３（肩幅46ｃｍ 身幅 54ｃｍ 着丈 72ｃｍ）"
    )
    assert sizes(d2)["3"]["length_cm"] == 72


def test_single_size_used_items():
    d = "表記サイズ:S 実寸:肩幅46cm 身幅55cm 着丈79cm 素材:コットン"
    assert sizes(d) == {"S": {"shoulder_cm": 46, "chest_width_cm": 55, "length_cm": 79}}
    d2 = "実寸 ウエスト:86 股上:24 股下:64 ワタリ幅:30"
    assert sizes(d2)["不明"]["inseam_cm"] == 64


def test_prose_is_not_measurement():
    d = "従来モデルより股下を約2cm長く設定。ゆったりした身幅で着丈は短め。"
    assert extract_all(None, None, d).measurements == []


def test_out_of_range_value_dropped():
    d = "M 股上 134cm 股下 70cm 裾幅 20cm"
    r = sizes(d)
    assert "rise_cm" not in r["M"] and r["M"]["inseam_cm"] == 70


def notes(desc: str) -> dict[str, list[str]]:
    return {m.size: m.notes for m in extract_all(None, None, desc).measurements}


def test_bad_value_drops_only_that_field():
    d = "表記サイズ:29 実寸サイズ:ウエスト:74cm もも幅:29cm 裾幅:19.5cm 股上:6.5cm 股下:66.5cm"
    r = sizes(d)["29"]
    assert "rise_cm" not in r and r["inseam_cm"] == 66.5 and r["waist_cm"] == 74
    assert "rise_cm:dropped 6.5" in notes(d)["29"]


def test_wide_hem_for_outer():
    d = "表記サイズ:3 ラグラン計測 着丈:約75.5cm 裄丈:約91cm 身幅:約69cm 裾幅:約66cm"
    assert sizes(d)["3"]["hem_width_cm"] == 66


def test_flat_waist_is_kept_with_note():
    d = "サイズ:1 ウエスト:約37-42cm 股上:約29cm 股下:約63cm"
    assert sizes(d)["1"]["waist_cm"] == 37
    assert "waist_cm:maybe_flat" in notes(d)["1"]


def test_front_back_length():
    d = "サイズ 4 着丈前71.5 着丈後74 肩幅45 身幅54 袖丈62 5 着丈前73.5 着丈後76 肩幅47 身幅56 袖丈64 品番"
    r = sizes(d)
    assert r["4"] == {"length_cm": 74, "shoulder_cm": 45, "chest_width_cm": 54, "sleeve_cm": 62}
    assert "length_cm:back" in notes(d)["5"]
    d2 = "size(cm) 46 / 着丈(前)67 着丈(後)71 肩幅59 袖丈25 身幅61 48 / 着丈(前)69 着丈(後)73 肩幅61 袖丈26 身幅63"
    assert sizes(d2)["48"]["length_cm"] == 73


def test_free_size_row_after_size_word():
    d = "素材 : 綿 100% サイズ 着丈 身幅 肩幅 袖丈 フリー 61cm 63cm 65cm 45cm 個体差があります。"
    assert sizes(d) == {
        "フリー": {"length_cm": 61, "chest_width_cm": 63, "shoulder_cm": 65, "sleeve_cm": 45}
    }


def test_open_ended_values_in_table():
    d = "サイズ ウエスト 股下 股上 ワタリ幅 M 77cm~ 25cm 26cm 31cm L 81cm~ 27cm 27cm 32cm"
    assert sizes(d)["L"] == {"waist_cm": 81, "inseam_cm": 27, "rise_cm": 27, "thigh_width_cm": 32}
    d2 = "サイズ ウエスト 股下 股上 1(S) 〜79 67 32 2(M) 〜83 70 33"
    assert sizes(d2)["2"] == {"waist_cm": 83, "inseam_cm": 70, "rise_cm": 33}
    d3 = "サイズ ウエスト 股上 股下 S 74-cm 30cm 28cm M 79-cm 31cm 28cm"
    assert sizes(d3)["M"] == {"waist_cm": 79, "rise_cm": 31, "inseam_cm": 28}


def test_english_labels():
    d = (
        "1 - Body length72 Shoulder width52 Chest width56 Sleeve length21 "
        "2 - Body length74 Shoulder width54 Chest width58 Sleeve length22 ・平置きで測定"
    )
    assert sizes(d)["2"] == {
        "length_cm": 74,
        "shoulder_cm": 54,
        "chest_width_cm": 58,
        "sleeve_cm": 22,
    }
    d2 = "2 - Waist width75-104 Front riser length27 Inside seam length18.5"
    assert sizes(d2)["2"] == {"waist_cm": 75, "rise_cm": 27, "inseam_cm": 18.5}


def test_english_key_with_japanese_in_parens():
    d = "Size 1 Total length (着丈)61cm Shoulder width (肩幅)45cm Bust width (バスト幅)50cm"
    # 「Shoulder」の S をサイズ見出しと読まない
    assert sizes(d) == {"1": {"length_cm": 61, "shoulder_cm": 45}}


def test_japanese_key_then_english_word():
    d = "S-Short size:ウエスト:Waist 77cm,股上:Rise 23cm,股下:Inseam 66cm,裾幅:Hem 15cm"
    assert sizes(d)["S"] == {"waist_cm": 77, "rise_cm": 23, "inseam_cm": 66, "hem_width_cm": 15}


def test_kanji_variants_haba():
    d = "サイズ M 着丈 68 / 身巾 51 / 肩巾 46 / 袖丈 27 L 着丈 70 / 身巾 53 / 肩巾 48 / 袖丈 28"
    assert sizes(d)["L"] == {
        "length_cm": 70,
        "chest_width_cm": 53,
        "shoulder_cm": 48,
        "sleeve_cm": 28,
    }


def test_size_suffix_and_english_parens():
    d = (
        "Msize 裄丈(Sleeve length + The length of center back neck point)−79.5cm "
        "Lsize 裄丈(Sleeve length + The length of center back neck point)−82.5cm"
    )
    assert sizes(d) == {"M": {"sleeve_cm": 79.5}, "L": {"sleeve_cm": 82.5}}


def test_front_length_in_english_parens_not_stored():
    d = "Msize 着丈(FrontLength)−71cm 肩幅(Shoulder)−50cm"
    assert sizes(d) == {"M": {"shoulder_cm": 50}}
    d2 = "Ssize ウエスト(Waist)ー76cm 股上(Rise)ー30cm"
    assert sizes(d2) == {"S": {"waist_cm": 76, "rise_cm": 30}}


def test_one_size_lowercase_row():
    d = "■サイズ(cm) 実寸 裄丈 身幅 着丈 [one size] 70.5 56 60 ■素材 綿100%"
    assert sizes(d) == {"ONE SIZE": {"sleeve_cm": 70.5, "chest_width_cm": 56, "length_cm": 60}}


def test_header_prefix_meyasu_and_dash_rows():
    d = (
        "寸法目安/ウエスト/レングス/股上/ワタリ/裾幅 W28 / - / - / - / - / - (cm) "
        "W30 / 77 / 84 / 27 / 32 / 20 (cm) W32 / 81 / 84 / 28.5 / 33 / 21 (cm)"
    )
    r = sizes(d)
    assert "W28" not in r
    assert r["W32"] == {
        "waist_cm": 81,
        "length_cm": 84,
        "rise_cm": 28.5,
        "thigh_width_cm": 33,
        "hem_width_cm": 21,
    }
    d2 = "■サイズ表記/着丈/身幅/肩幅/袖丈 38/57cm/52cm/42cm/62cm 40/59cm/54cm/44cm/63cm"
    assert sizes(d2)["40"] == {
        "length_cm": 59,
        "chest_width_cm": 54,
        "shoulder_cm": 44,
        "sleeve_cm": 63,
    }
    d3 = "サイズ目安/肩幅/身幅/着丈/袖丈/ SIZE36 / 42 / 50 / 56 / 56 / (cm) SIZE38 / 44 / 52 / 57 / 58 / (cm)"
    assert sizes(d3)["38"] == {
        "shoulder_cm": 44,
        "chest_width_cm": 52,
        "length_cm": 57,
        "sleeve_cm": 58,
    }


def test_abbreviation_parens_in_header():
    d = "サイズ/cm 肩幅(SW) 身幅(C) 着丈(L) 袖丈(S) S 43 51.5 68 58 M 45.5 54.5 71 60"
    assert sizes(d)["S"] == {
        "shoulder_cm": 43,
        "chest_width_cm": 51.5,
        "length_cm": 68,
        "sleeve_cm": 58,
    }
    # 「(L) 81」は見出しの略号ではなく行のサイズ
    d2 = "サイズ ウエスト/ワタリ/股上/裾幅/股下 (L) 81 / 35 / 37 / 20 / 80 (XL) 85 / 36 / 38 / 21 / 80"
    assert sizes(d2)["L"]["waist_cm"] == 81


def test_abbreviation_parens_is_not_size_label():
    d = "S:着丈(L) 60cm 身幅(C) 54cm M:着丈 62cm 身幅 57cm"
    assert sizes(d) == {
        "S": {"length_cm": 60, "chest_width_cm": 54},
        "M": {"length_cm": 62, "chest_width_cm": 57},
    }


def test_angle_bracket_and_word_sizes():
    # HTML では「&lt;XS&gt;」と書かれている
    d = "■Size &lt;XS&gt; ウエスト75cm, 股上30cm、股下69cm &lt;S&gt; ウエスト78cm, 股上31cm、股下69cm"
    assert sizes(d)["XS"] == {"waist_cm": 75, "rise_cm": 30, "inseam_cm": 69}
    d2 = "【実寸】 MEDIUM:身幅61 肩幅46 着丈70 LARGE:身幅64 肩幅48 着丈73 X-LARGE:身幅67 肩幅50 着丈76"
    assert set(sizes(d2)) == {"M", "L", "XL"}
    d3 = "【実寸】 30inch:ウエスト75 股上31 股下71 32inch:ウエスト84 股上32 股下72"
    assert sizes(d3)["32"] == {"waist_cm": 84, "rise_cm": 32, "inseam_cm": 72}


def test_unreadable_patterns_stay_empty():
    # 値の入っていない表、前後丈の併記、列数と値の数が合わない表は読まない
    assert sizes("・2(M) ウエスト cm 股上 cm 股下 cm ワタリ cm") == {}
    assert sizes("サイズ ウエスト 股上 股下 ヒップ もも幅 裾幅 S 71cm 17cm 34cm 33cm") == {}
    # 前丈・後ろ丈の列は捨て、身幅だけ読む
    assert sizes("■サイズ(着丈/身幅) M:前68後73/60 L:前72後76/61") == {
        "M": {"chest_width_cm": 60.0},
        "L": {"chest_width_cm": 61.0},
    }


def test_front_and_back_length_in_slash_rows():
    """着丈が「前66」「前69後74」の列は読まない（ほかの列は読む）。"""
    from app.extraction import clean_text, extract_measurements

    t = "■サイズ（着丈/身幅/肩幅/袖丈）<br> M：前60/55/45/60cm<br> L：前62/57/46/61cm<br>"
    ms, _ = extract_measurements(clean_text(t), "description")
    assert [(m.size, m.length_cm, m.chest_width_cm, m.sleeve_cm) for m in ms] == [
        ("M", None, 55.0, 60.0),
        ("L", None, 57.0, 61.0),
    ]
    t2 = "■サイズ（着丈/身幅/肩幅/袖丈）<br> M：前65後70/58/48/60cm<br>"
    (m,), _ = extract_measurements(clean_text(t2), "description")
    assert (m.length_cm, m.chest_width_cm) == (None, 58.0)


def test_open_ended_value_without_cm():
    """「79〜/141/…」（〜の後に数値がない）も値として読む。"""
    got = sizes("サイズ (cm) ウエスト/ヒップ/股上/股下/わたり Size1:70〜/120/30.5/50.5/30.5")
    assert got == {
        "1": {"waist_cm": 70.0, "rise_cm": 30.5, "inseam_cm": 50.5, "thigh_width_cm": 30.5}
    }


def test_no_value_dash_cm_column_is_dropped():
    """「-cm前後」は値なし。その列だけ捨て、ほかの列は読む。"""
    d = (
        "サイズ 肩幅 身幅 着丈 裄丈 S -cm前後 50cm前後 60cm前後 80cm前後 "
        "M -cm前後 52cm前後 62cm前後 82cm前後"
    )
    assert sizes(d) == {
        "S": {"chest_width_cm": 50, "length_cm": 60, "sleeve_cm": 80},
        "M": {"chest_width_cm": 52, "length_cm": 62, "sleeve_cm": 82},
    }


def test_one_size_label():
    d = "サイズ 着丈 身幅 肩幅 袖丈 ONE 90cm 60cm 50cm 20cm"
    assert sizes(d) == {
        "ONE": {"length_cm": 90, "chest_width_cm": 60, "shoulder_cm": 50, "sleeve_cm": 20}
    }


def test_equivalent_size_with_bracket_keys():
    """「1/S-Mサイズ相当 : 【着丈】55cm」はショップの表記（1）で読む。胸囲は保存しない。"""
    d = (
        "2/Mサイズ相当 : 【着丈】60cm / 【肩幅】40cm / 【胸囲】96cm "
        "1/S-Mサイズ相当 : 【着丈】58cm / 【肩幅】38cm / 【胸囲】90cm"
    )
    assert sizes(d) == {
        "2": {"length_cm": 60, "shoulder_cm": 40},
        "1": {"length_cm": 58, "shoulder_cm": 38},
    }


def test_bracket_key_rows_with_dot_labels():
    d = "●Sサイズ詳細:【着丈】66cm 【身幅】52cm ●LLサイズ詳細:【着丈】70cm 【身幅】58cm"
    assert sizes(d) == {
        "S": {"length_cm": 66, "chest_width_cm": 52},
        "LL": {"length_cm": 70, "chest_width_cm": 58},
    }


def test_single_size_with_slash_and_back_length():
    d = "表記サイズ 2 実寸(cm) 着丈(後ろ)/70 肩幅/44 身幅/54 袖丈/60"
    (m,) = extract_all(None, None, d).measurements
    assert (m.size, m.length_cm, m.shoulder_cm, m.chest_width_cm, m.sleeve_cm) == (
        "2",
        70,
        44,
        54,
        60,
    )
    assert "length_cm:back" in m.notes


def test_single_size_english_paren_and_long_dash():
    d = "ウエスト(Waist)ー80cm 股上(Rise)−30cm 股下(Inseam)ー70cm"
    assert sizes(d) == {"不明": {"waist_cm": 80, "rise_cm": 30, "inseam_cm": 70}}


def test_dash_separator_rows():
    d = (
        "SIZE S(着丈-66cm,身幅-48cm,袖丈-60cm) SIZE M(着丈-68cm,身幅-51cm,袖丈-62cm) "
        "【Size30】ウエスト-76cm 前股上-26,5cm 【Size32】ウエスト-80cm 前股上-27cm"
    )
    got = sizes(d)
    assert got["S"] == {"length_cm": 66, "chest_width_cm": 48, "sleeve_cm": 60}
    assert got["M"] == {"length_cm": 68, "chest_width_cm": 51, "sleeve_cm": 62}
    assert got["30"] == {"waist_cm": 76, "rise_cm": 26.5}


def test_dash_with_space_is_not_a_separator():
    """「ウエスト -90cm」（空白の後のハイフン）は区切りか範囲か決められないので読まない。"""
    got = sizes("サイズ 1 ウエスト -90cm 股下 60cm 総丈 95cm")
    assert "waist_cm" not in got.get("1", {})
    # 「股下- 2:」の 2 は次のサイズ表記で、股下の値ではない
    got = sizes("1:ウエスト- 股上- 股下- 2:ウエスト68 股上35 股下71 3:ウエスト72 股上36 股下75")
    assert got == {
        "2": {"waist_cm": 68, "rise_cm": 35, "inseam_cm": 71},
        "3": {"waist_cm": 72, "rise_cm": 36, "inseam_cm": 75},
    }


def test_per_key_size_lists():
    d = "ウエスト:S 76 / M 82 / L 88 股下:S 67 / M 68 / L 69 裾幅:S 21.5 / M 22.5 / L 23.5"
    assert sizes(d) == {
        "S": {"waist_cm": 76, "inseam_cm": 67, "hem_width_cm": 21.5},
        "M": {"waist_cm": 82, "inseam_cm": 68, "hem_width_cm": 22.5},
        "L": {"waist_cm": 88, "inseam_cm": 69, "hem_width_cm": 23.5},
    }
    d2 = "ウエスト:XS 70cm、S 74cm、M 78cm 股下:XS 67cm、S 69cm、M 71cm"
    assert sizes(d2)["S"] == {"waist_cm": 74, "inseam_cm": 69}


def test_per_key_size_lists_with_different_sizes_are_not_read():
    """項目ごとにサイズの並びが違うと列の対応が取れないので読まない。"""
    assert sizes("ウエスト:S 76 / M 82 / L 88 股下:M 68 / L 69 / XL 70") == {}


def test_both_sleeve_and_yuki_columns_keep_sleeve():
    d = "サイズ 肩幅 袖丈 裄丈 身幅 着丈 S 40 58 78 50 66 M 42 60 81 52 68"
    assert sizes(d)["M"] == {
        "shoulder_cm": 42,
        "sleeve_cm": 60,
        "chest_width_cm": 52,
        "length_cm": 68,
    }


def test_open_ended_value_followed_by_next_column():
    """「52〜 127」は範囲ではなく「52〜」と次の列。"""
    d = "サイズ ウエスト ヒップ 股上 股下 SS 60〜 100 25 63 S 62〜 104 26 64"
    assert sizes(d)["SS"] == {"waist_cm": 60, "rise_cm": 25, "inseam_cm": 63}


def test_vertical_table_skips_missing_size():
    """縦横逆の表で「--cm」のサイズは値なし。違うサイズに同じ値を付けない。"""
    d = (
        "サイズ S M L XXL 着丈 60cm 63cm 66cm --cm 身幅 50cm 53cm 56cm --cm "
        "袖丈 70cm 72cm 74cm --cm"
    )
    assert sizes(d) == {
        "S": {"length_cm": 60, "chest_width_cm": 50, "sleeve_cm": 70},
        "M": {"length_cm": 63, "chest_width_cm": 53, "sleeve_cm": 72},
        "L": {"length_cm": 66, "chest_width_cm": 56, "sleeve_cm": 74},
    }


def test_vertical_table_preferred_over_shifted_labels():
    d = (
        "サイズ:36(S)・38(M)・40(L)】 Size 36(S) 38(M) 40(L) "
        "肩幅 41cm 43cm 45cm 身幅 50cm 52cm 54cm 着丈 60cm 62cm 64cm"
    )
    assert sizes(d) == {
        "36": {"shoulder_cm": 41, "chest_width_cm": 50, "length_cm": 60},
        "38": {"shoulder_cm": 43, "chest_width_cm": 52, "length_cm": 62},
        "40": {"shoulder_cm": 45, "chest_width_cm": 54, "length_cm": 64},
    }


def test_out_of_range_and_mismatched_rows_are_not_read():
    """範囲外の値・列数が合わない行・空欄は読まない。"""
    # 股上 66.5 は範囲外（つなぎの総股上）→ その項目は捨てる
    got = sizes("■サイズ(cm) ウエスト ヒップ ワタリ 股上 股下 裾幅 [1] 106 120 36 66.5 67 24")
    assert "rise_cm" not in got.get("1", {})
    # 6列の見出しに4つの値 → 読まない
    assert sizes("サイズ ウエスト 股上 股下 ヒップ もも幅 裾幅 S 80cm 68cm 41cm 28cm") == {}
    # 「身幅:/ /」の空欄
    assert sizes("表示サイズ M 実寸サイズ(cm) 肩幅:/ 身幅:/ 着丈:/ 袖丈:/") == {}


def test_hem_circumference_is_halved():
    """裾周り・もも周り（一周）は2で割って裾幅・わたり幅にする。"""
    got = sizes("Size46:ウエスト 70cm もも周り 60cm 股下 60cm 裾周り 40cm")
    assert got == {"46": {"waist_cm": 70.0, "thigh_width_cm": 30.0, "inseam_cm": 60.0,
                          "hem_width_cm": 20.0}}  # fmt: skip
    t = sizes("サイズ ウエスト 股下 裾周り<br>M 70 60 40<br>L 74 62 42")
    assert t["M"]["hem_width_cm"] == 20.0 and t["L"]["hem_width_cm"] == 21.0
    assert sizes("サイズ ウエスト 股下 裾幅<br>M 70 60 20")["M"]["hem_width_cm"] == 20.0


def test_size_table_caption_before_header_and_doubled_unit():
    """「サイズ表 / 肩幅 …」の「サイズ表」は見出しの前置き。「70cmcm」は単位の重複として読む。"""
    t = sizes(
        "JACKET サイズ表 / 肩幅 身幅 着丈 袖丈 "
        "46(XXXL) 50cm前後 60.5cm前後 70cm前後 68cmcm前後 "
        "48(XXXXL) 51.5cm前後 62cm前後 72cm前後 69cm前後 綿の説明文"
    )
    assert t["46"] == {"shoulder_cm": 50.0, "chest_width_cm": 60.5, "length_cm": 70.0,
                       "sleeve_cm": 68.0}  # fmt: skip
    assert t["48"]["sleeve_cm"] == 69.0
    # 前置きでない未知の列名（「重量 / 肩幅 …」）は従来どおり使わない
    assert sizes("重量 / 肩幅 身幅 着丈 袖丈 M 50cm 60cm 70cm 68cm") == {}


def test_same_table_twice_is_read_once():
    """説明文に同じサイズ表が2回あっても、同じ行は1回だけ。"""
    one = "サイズ 肩幅 身幅 着丈 M 44cm 52cm 66cm L 46cm 55cm 68cm"
    e = extract_all("x", None, f"{one}<br>素材の説明<br>{one}")
    assert [m.size for m in e.measurements] == ["M", "L"]


def test_deepinsideinc_template_header_with_four_values():
    """deepinsideinc の雛形の見出し（6列）に値が4つ → ウエスト/股下/わたり/裾幅（店限定）。"""
    hdr = "サイズ ウエスト 股上 股下 ヒップ もも幅 裾幅 "
    four = hdr + "S 70cm 20cm 33cm 31cm M 74-90cm 21cm 34cm 32cm"
    e = extract_all("x", None, four, "deepinsideinc")
    got = {m.size: m for m in e.measurements}
    assert (got["S"].waist_cm, got["S"].inseam_cm, got["S"].thigh_width_cm, got["S"].hem_width_cm) == (
        70.0, 20.0, 33.0, 31.0)  # fmt: skip
    assert got["S"].rise_cm is None and got["M"].inseam_cm == 21.0
    # ほかの店では従来どおり読まない
    assert extract_all("x", None, four, "other-shop").measurements == []
    # 値が6つそろった表は見出しどおり読む
    six = hdr + "S 70cm 28cm 60cm 50cm 33cm 22cm"
    m = extract_all("x", None, six, "deepinsideinc").measurements[0]
    assert (m.rise_cm, m.inseam_cm, m.thigh_width_cm) == (28.0, 60.0, 33.0)


def test_leather_and_lining():
    """革はレザーにまとめる。裏地の素材は保存しない。合成皮革はレザーにしない。"""
    e = extract_all("x", None, "MATERIAL<br>表地 : Sheepskin100%<br>裏地 : Polyester100%")
    assert [(m.material, m.percent) for m in e.materials] == [("leather", 100.0)]
    e = extract_all("x", None, "素材: 牛革 100%")
    assert [m.material for m in e.materials] == ["leather"]
    e = extract_all("x", None, "素材: 合成皮革 100%")
    assert e.materials == []
    e = extract_all("x", None, "素材: フェイクレザー 100%")
    assert e.materials == []
    # 裏地だけの記載は素材なし。「裏地なし」の後の素材は表の素材
    assert extract_all("x", None, "裏地: ポリエステル100%").materials == []
    e = extract_all("x", None, "裏地なし。素材: 綿100%")
    assert [m.material for m in e.materials] == ["cotton"]


def test_page_chrome_is_not_description():
    """店のページの「最近見た商品」などより後ろ（他商品の素材・色）は読まない。"""
    from app.extraction import strip_page_chrome

    body = "コーチジャケット。" * 20 + "表地: 綿100%"
    text = body + "<br>オプションの値段詳細<br>YOUR RECENTLY VIEWED ITEMS<br>Denim Pants - INDIGO"
    assert strip_page_chrome(text) == body + "<br>"
    assert strip_page_chrome("オプションの値段詳細 短い") == "オプションの値段詳細 短い"


def test_leather_without_percent():
    """革は混率なしで書かれることが多い。素材の見出しの直後の革の語だけを読む。"""
    for text in (
        "素材：ゴートスキン(山羊革)",
        "Material ・ ラムレザー",
        "-素材- 馬革",
        "shell:lamb leather / lining:silk100%",
    ):
        mats = extract_all("x", None, text).materials
        assert [(m.material, m.percent) for m in mats if m.material == "leather"] == [
            ("leather", None)
        ], text
    assert extract_all("x", None, "素材：フェイクレザー").materials == []
    assert extract_all("x", None, "素材：PU leather").materials == []
    assert extract_all("x", None, "素材はイタリア製のレザーです").materials == []
    # ライニングは裏地
    assert (
        extract_all("x", None, "表地: 綿100% ライニング: ポリエステル100%").materials[-1].material
        == "cotton"
    )


def test_lining_label_variants():
    """「表地、裏地:ナイロン100%」は表地の素材。「裏地:なし」の後の素材は表の素材。"""
    assert [
        m.material for m in extract_all("x", None, "■素材:50D 表地、裏地:ナイロン 100%").materials
    ] == ["nylon"]
    assert [
        m.material
        for m in extract_all("x", None, "裏地:なし、透け感:あり ■ 素材 麻:100%").materials
    ] == ["linen"]


def test_same_composition_written_twice_is_kept_once():
    """説明文と仕様欄に同じ組成がある商品は、同じ部位・素材・混率を1つにする（2026-12-19）。"""
    e = extract_all("ナイロンジャケット", None, "素材:ナイロン100% … ■素材:ナイロン100%（日本製）")
    assert [(m.material, m.percent) for m in e.materials] == [("nylon", 100.0)]
    e = extract_all("Tシャツ 綿97% ポリウレタン3%", None, "綿97% ポリウレタン3%")
    assert [(m.material, m.percent) for m in e.materials] == [
        ("cotton", 97.0),
        ("polyurethane", 3.0),
    ]
    # 合計が 100% 以内なら、同じ素材・混率が2つあっても書いたとおりに残す
    e = extract_all("x", None, "ポリエステル50% ポリエステル50%")
    assert [m.percent for m in e.materials] == [50.0, 50.0]
    # 違う組成が混ざっているものは残す（判断に回る）
    e = extract_all("x", None, "綿100% ／ ポリエステル100%")
    assert sorted(m.material for m in e.materials) == ["cotton", "polyester"]


def test_columns_we_do_not_store_keep_alignment():
    """アームホール・袖口など保存しない列が混ざっても、ほかの列は正しい値で読む。"""
    d = "サイズ 着丈 身幅 アームホール 肩幅 袖丈 S 68 52 24 44 60 M 70 54 25 46 61"
    assert sizes(d) == {
        "S": {"length_cm": 68, "chest_width_cm": 52, "shoulder_cm": 44, "sleeve_cm": 60},
        "M": {"length_cm": 70, "chest_width_cm": 54, "shoulder_cm": 46, "sleeve_cm": 61},
    }
    # 先頭の列・数字のサイズ表記（次の行のサイズが値に見えるので、ずれやすい）
    d2 = "サイズ バスト 着丈 肩幅 袖丈 46 104 68 44 60 48 108 70 46 61"
    assert sizes(d2) == {
        "46": {"length_cm": 68, "shoulder_cm": 44, "sleeve_cm": 60},
        "48": {"length_cm": 70, "shoulder_cm": 46, "sleeve_cm": 61},
    }
    # 最後の列
    d3 = "サイズ/着丈/身幅/袖口幅 1/68cm/52cm/12cm 2/70cm/54cm/13cm"
    assert sizes(d3) == {
        "1": {"length_cm": 68, "chest_width_cm": 52},
        "2": {"length_cm": 70, "chest_width_cm": 54},
    }


def test_front_and_back_rise_columns():
    """股上は前股上を採る（項目ごとの書き方と同じ）。後股上の列は保存しない。"""
    d = "サイズ ウエスト 前股上 後股上 股下 裾幅 S 76 30 40 70 20 M 80 31 41 71 21"
    assert sizes(d)["M"] == {"waist_cm": 80, "rise_cm": 31, "inseam_cm": 71, "hem_width_cm": 21}
    d2 = "S:ウエスト76cm 後股上40cm 前股上30cm 股下70cm"
    assert sizes(d2)["S"] == {"waist_cm": 76, "rise_cm": 30, "inseam_cm": 70}


def test_unlisted_column_never_shifts_values():
    """一覧にない列名（カマ深など）で見出しと値の数が合わない表は、ずれた値を入れずに読まない。"""
    # 途中
    assert sizes("サイズ 着丈 身幅 カマ深 肩幅 袖丈 S 68 52 24 44 60 M 70 54 25 46 61") == {}
    # 先頭（数字のサイズ表記）
    assert sizes("サイズ カマ深 着丈 肩幅 袖丈 46 24 68 44 60 48 25 70 46 61") == {}
    # 最後
    assert sizes("サイズ 着丈 身幅 肩幅 カマ深 46 68 52 44 24 48 70 54 46 25") == {}


def test_note_beside_header_is_not_a_column():
    """見出しの隣の語が列名でなければ（値の数が見出しと合えば）、今までどおり読む。"""
    d = "ゆったり 着丈 身幅 肩幅 平置き採寸 46 68 52 44 48 70 54 46 50 72 56 48 素材 綿"
    assert sizes(d)["50"] == {"length_cm": 72, "chest_width_cm": 56, "shoulder_cm": 48}


def test_vertical_table_skips_rows_we_do_not_store():
    """縦横逆の表は、保存しない項目（一覧にない語も）の行を飛ばして読む。"""
    expected = {
        "46": {"length_cm": 68, "shoulder_cm": 44, "sleeve_cm": 60},
        "48": {"length_cm": 70, "shoulder_cm": 46, "sleeve_cm": 62},
    }
    # 最初の行（「100 102」をサイズの並びと読まない）・途中の行
    d = "サイズ 46 48 ヒップ 100 102 着丈 68 70 カマ深 24 25 肩幅 44 46 Cuff 12 13 袖丈 60 62"
    assert sizes(d) == expected
    # サイズが1つの表。12・15 はサイズ表記ではない
    d2 = "サイズ FREE 袖口 12 着丈 68 ポケット口 15 肩幅 44 袖丈 60"
    assert set(sizes(d2)) <= {"FREE"}


def test_size_label_is_not_cut_out_of_a_number():
    """「40」の 4 をサイズ表記と読まない。サイズの後の読点は区切りとして読む。"""
    d = "サイズ、首回り、着丈、身幅 FREE、40、68、52"
    assert sizes(d) == {"FREE": {"length_cm": 68, "chest_width_cm": 52}}


def test_header_with_note_in_parens():
    d = "サイズ ウエスト(ゴム) 股上 股下 S 76 30 70 M 80 31 71"
    assert sizes(d)["M"] == {"waist_cm": 80, "rise_cm": 31, "inseam_cm": 71}
