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
