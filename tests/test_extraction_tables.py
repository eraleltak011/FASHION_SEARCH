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
