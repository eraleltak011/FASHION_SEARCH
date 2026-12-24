"""商品名・キャッチコピー・商品説明からの簡易抽出（Phase 0 の実現可能性検証用）。

完全な解析エンジンではない。ルールベースで「どの程度拾えるか」を測るためのもの。
抽出できなかった項目は推測せず、status を not_found / unknown にする。
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass

from app.colors import colors_from_name
from app.models.product import (
    Evidence,
    ExtractionStatus,
    FabricStructure,
    MaterialComponent,
    Measurement,
    SourceField,
)

MATERIALS: dict[str, tuple[str, ...]] = {
    "cotton": ("綿", "コットン", "cotton"),
    "nylon": ("ナイロン", "nylon", "ポリアミド"),
    "polyester": ("ポリエステル", "polyester"),
    "wool": ("ウール", "毛", "wool"),
    "mohair": ("モヘア", "モヘヤ", "mohair"),
    "linen": ("リネン", "麻", "亜麻", "linen"),
    "polyurethane": ("ポリウレタン", "polyurethane", "スパンデックス", "elastane"),
    "rayon": ("レーヨン", "rayon"),
    "acrylic": ("アクリル", "acrylic"),
    "cupro": ("キュプラ", "cupro"),
    "silk": ("シルク", "絹", "silk"),
    # 革はすべて「レザー」にまとめる（2026-12-11 ユーザー判断）。合成皮革・フェイクレザーは除く
    "leather": (
        "レザー",
        "本革",
        "天然皮革",
        "皮革",
        "革",
        "牛革",
        "牛皮",
        "羊革",
        "羊皮",
        "豚革",
        "豚皮",
        "山羊革",
        "ヤギ革",
        "馬革",
        "馬皮",
        "鹿革",
        "鹿皮",
        "カウハイド",
        "ホースハイド",
        "ステアハイド",
        "ディアスキン",
        "シープスキン",
        "ラムスキン",
        "ゴートスキン",
        "カーフスキン",
        "ピッグスキン",
        "スエード",
        "スウェード",
        "leather",
        "cowhide",
        "cow leather",
        "horsehide",
        "steerhide",
        "deerskin",
        "sheepskin",
        "lambskin",
        "goatskin",
        "calfskin",
        "pigskin",
        "kipskin",
        "suede",
    ),  # fmt: skip
}
# 革の直前にこれがあれば合成皮革（レザーにしない）
_FAKE_LEATHER_RE = re.compile(
    r"(?:合成|人工|フェイク|ﾌｪｲｸ|ヴィーガン|ビーガン|シンセティック|faux|fake|synthetic|vegan|eco|pu)[\s・-]*$",
    re.IGNORECASE,
)
# 素材の部位（_PART_RE で読んだもの）の種類。大文字で比較する
# - lining: 裏地。素材を保存しない（2026-12-11 ユーザー判断: 表の素材で検索するため）
# - main: 主な生地（部位なしを含む）。素材の表示名（app/material_label.py）に使う
# - sub: リブ・ポケット・別布・中綿など
LINING_PARTS = frozenset({"裏地", "袖裏", "胴裏", "ライニング", "LINING"})
MAIN_PARTS = frozenset({"表地", "本体", "身頃", "身生地", "主素材", "SHELL", "BODY", "FACE"})


def part_kind(part: str | None) -> str:
    """部位の種類（main / lining / sub）。部位なしと「表地、裏地」（表裏共通）は main。"""
    if part is None:
        return "main"
    key = part.strip().upper()
    if key in LINING_PARTS:
        return "lining"
    return "main" if key in MAIN_PARTS or key.startswith("表地") else "sub"


FABRICS: dict[str, tuple[str, ...]] = {
    "ripstop": ("リップストップ", "ripstop", "rip stop"),
    "twill": ("ツイル", "綾織", "twill", "ギャバジン", "チノクロス"),
    "oxford": ("オックスフォード", "oxford"),
    "satin": ("サテン", "satin"),
    "jersey": ("ジャージー", "ジャージ", "天竺", "jersey"),
    "french_terry": ("裏毛", "french terry"),
    "brushed_back": ("裏起毛",),
    "weather": ("ウェザー", "weather cloth"),
    "denim": ("デニム", "denim"),
    "corduroy": ("コーデュロイ", "corduroy"),
    "seersucker": ("シアサッカー", "seersucker"),
    "taffeta": ("タフタ", "taffeta"),
    "grosgrain": ("グログラン",),
}

# 画面の表示名（素材・生地の一覧はここだけ。画面へは /js/labels.js で渡す。app/main.py）
# 並び順は検索の選択肢・HOME のチップの順。MATERIALS / FABRICS と同じキー・同じ順（テストで確認）
MATERIAL_LABELS: dict[str, str] = {
    "cotton": "コットン",
    "nylon": "ナイロン",
    "polyester": "ポリエステル",
    "wool": "ウール",
    "mohair": "モヘア",
    "linen": "リネン",
    "polyurethane": "ポリウレタン",
    "rayon": "レーヨン",
    "acrylic": "アクリル",
    "cupro": "キュプラ",
    "silk": "シルク",
    "leather": "レザー",
}
FABRIC_LABELS: dict[str, str] = {
    "ripstop": "リップストップ",
    "twill": "ツイル",
    "oxford": "オックスフォード",
    "satin": "サテン",
    "jersey": "ジャージー",
    "french_terry": "裏毛",
    "brushed_back": "裏起毛",
    "weather": "ウェザー",
    "denim": "デニム",
    "corduroy": "コーデュロイ",
    "seersucker": "シアサッカー",
    "taffeta": "タフタ",
    "grosgrain": "グログラン",
}

# 実寸項目（表記揺れ → フィールド名）
MEASURE_KEYS: dict[str, tuple[str, ...]] = {
    "waist_cm": ("ウエスト", "ウェスト", "胴囲", "Waist width"),
    "rise_cm": ("前股上", "股上", "Front riser length", "Front rise"),
    "inseam_cm": ("股下", "Inside seam length"),
    "thigh_width_cm": (
        "わたり幅",
        "ワタリ幅",
        "渡り幅",
        "渡幅",
        "わたり",
        "ワタリ",
        "もも幅",
        "腿幅",
        "もも周り",
    ),
    "hem_width_cm": ("裾幅", "すそ幅", "裾周り", "裾"),
    # 「着丈(後)」「後丈」は後ろ身頃の丈。notes に length_cm:back を付けて区別する
    "length_cm": (
        "着丈",
        "総丈",
        "パンツ丈",
        "身丈",
        "レングス",
        "着丈(後ろ)",
        "着丈(後)",
        "着丈後",
        "後丈",
        "Body length",
        "Body Length",
        "Total length",
        "Total Length",
    ),
    "chest_width_cm": ("身幅", "身巾", "Chest width", "Chest Width"),
    "shoulder_cm": ("肩幅", "肩巾", "Shoulder width", "Shoulder Width"),
    "sleeve_cm": (
        "袖丈",
        "そで丈",
        "裄丈",
        "桁丈",
        "ゆき丈",
        "内袖丈",
        "Sleeve length",
        "Sleeve Length",
    ),
}

SIZE_LABEL = (
    r"(?:XX-LARGE|X-LARGE|X-SMALL|LARGE|MEDIUM|SMALL|"
    r"XXS|XS|XXXL|XXL|XL|[2-5]XL|[3-5]L|LL|SSS|SS|S|M|L|FREE|F|フリー|"
    r"(?i:ONE ?SIZE)|ONE|W\d{2}|\d{1,2})"
)
_NUM = r"(\d{1,3}(?:\.\d)?)"
_TAG_RE = re.compile(r"<[^>]+>")
_PART_RE = re.compile(
    r"(表地\s*[、・/,]\s*裏地|表地|裏地(?!\s*[:：]?\s*(?:なし|無し|無|仕様|は))|本体|身生地|身頃|別布|配色|リブ|袖裏|胴裏|ライニング|中綿|詰め物|ポケット|主素材|副素材|"
    r"FACE|BODY|LINING|SHELL|BACK)",
    flags=re.IGNORECASE,
)


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    text = html.unescape(_TAG_RE.sub(" ", text))
    # 全角英数・記号を半角に（「２（肩幅43ｃｍ」→「2(肩幅43cm」）。【】・〜 などはそのまま残る
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("％", "%").replace("：", ":").replace("　", " ").replace("｜", "|")
    # 小数点のカンマ（「26,5cm」）は点にする。cm が続くものだけ（「4,5,6」のサイズ列は変えない）
    text = re.sub(r"(?<=\d),(?=\d\s*cm)", ".", text)
    # 「70cmcm」（単位の重複の入力ミス）は「70cm」にする
    text = re.sub(r"(?<=\d)\s*cm\s*cm", "cm", text, flags=re.IGNORECASE)
    return re.sub(r"[ \t]+", " ", text)


def _snippet(text: str, start: int, end: int, pad: int = 15) -> str:
    return text[max(0, start - pad) : min(len(text), end + pad)].strip()


@dataclass
class Extraction:
    materials: list[MaterialComponent]
    materials_status: ExtractionStatus
    fabric_structure: list[FabricStructure]
    fabric_structure_status: ExtractionStatus
    measurements: list[Measurement]
    measurements_status: ExtractionStatus
    measurement_keywords: set[str]  # 本文に出てきた実寸項目（数値の有無は問わない）
    measurement_ambiguous: bool  # 改行消失などで値を確定できず捨てた箇所がある
    model_number: str | None
    colors: list[str]


def _over_100(items: list[MaterialComponent]) -> bool:
    sums: dict[str, float] = {}
    for c in items:
        if c.percent is not None:
            sums[c.part or ""] = sums.get(c.part or "", 0) + c.percent
    return any(v > 102 for v in sums.values())


def drop_repeated_materials(items: list[MaterialComponent]) -> list[MaterialComponent]:
    """同じ組成を2回書いた商品（説明文と仕様欄・商品名と説明文など）は、同じ部位・素材・混率を1つにする。

    混率の合計が 100% を超えるときだけ（2026-12-19。素材の「矛盾」の約8割がこれだった）。
    合計が 100% 以内なら書いたとおりに残す（「ポリエステル50%・再生ポリエステル50%」を消さない）。
    """
    if not _over_100(items):
        return items
    seen: set[tuple[str, str, float | None]] = set()
    out: list[MaterialComponent] = []
    for c in items:
        key = (c.part or "", c.material, c.percent)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def extract_materials(text: str, field: SourceField) -> list[MaterialComponent]:
    found: list[tuple[int, MaterialComponent]] = []
    used: list[tuple[int, int]] = []
    for norm, words in MATERIALS.items():
        alt = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
        # 「綿100%」「Nylon 60%」「ナイロン:60%」（素材→混率）と
        # 「100% Polyester」「100%綿」（混率→素材）の両方を拾う
        patterns = (
            (rf"({alt})\s*:?\s*{_NUM}\s*%", 1, 2),
            (rf"{_NUM}\s*%\s*({alt})", 2, 1),
        )
        for pat, mat_g, num_g in patterns:
            for m in re.finditer(pat, text, flags=re.IGNORECASE):
                if any(m.start() < e and s0 < m.end() for s0, e in used):
                    continue  # 既に別パターンで拾った箇所
                word = m.group(mat_g)
                # 「毛」は「裏毛」「起毛」「羽毛」の一部のことがあるので除外
                ws = m.start(mat_g)
                if word == "毛" and ws > 0 and text[ws - 1] in "裏起羽":
                    continue
                if norm == "leather" and (
                    _FAKE_LEATHER_RE.search(text[max(0, ws - 12) : ws])
                    or (word == "革" and ws > 0 and text[ws - 1] in "合皮")
                ):
                    continue
                used.append((m.start(), m.end()))
                # 直前（80文字以内）で最も近い部位ラベル。「＜表地＞毛60% … ナイロン3%」に対応
                head = text[max(0, m.start() - 80) : m.start()]
                parts = _PART_RE.findall(head)
                found.append(
                    (
                        m.start(),
                        MaterialComponent(
                            material=norm,
                            percent=float(m.group(num_g)),
                            part=parts[-1] if parts else None,
                            evidence=Evidence(
                                source_field=field, snippet=_snippet(text, m.start(), m.end())
                            ),
                        ),
                    )
                )
    # 革は混率を書かないことが多い（「素材：ゴートスキン(山羊革)」「shell: lamb leather」）。
    # 素材の見出しの直後に革の語があれば、混率なしのレザーとする
    if not any(c.material == "leather" for _, c in found):
        alt = "|".join(re.escape(w) for w in sorted(MATERIALS["leather"], key=len, reverse=True))
        pat = (
            r"(?:素材|material|表地|shell|本体|アッパー|upper)\s*[^\w]{0,4}\s*"
            rf"(?:[a-zァ-ヶー]{{1,12}}\s?)?({alt})"
        )
        for m in re.finditer(pat, text, flags=re.IGNORECASE):
            ws = m.start(1)
            if _FAKE_LEATHER_RE.search(text[max(0, ws - 12) : ws]):
                continue
            parts = _PART_RE.findall(text[max(0, m.start() - 80) : m.end()])
            found.append(
                (
                    m.start(),
                    MaterialComponent(
                        material="leather",
                        part=parts[-1] if parts else None,
                        evidence=Evidence(
                            source_field=field, snippet=_snippet(text, m.start(), m.end())
                        ),
                    ),
                )
            )
            break
    found = [(i, c) for i, c in found if part_kind(c.part) != "lining"]
    return [c for _, c in sorted(found, key=lambda x: x[0])]  # 本文での出現順


# 店のページの説明文に混ざる、ほかの商品の一覧や店の案内（カラーミーのテンプレートの一部）。
# ここから後ろは商品の説明ではない（「最近見た商品」の他商品の素材・色・生地を拾わないように）
_PAGE_CHROME_RE = re.compile(
    r"オプションの値段詳細|この商品を友達に教える|YOUR RECENTLY VIEWED|RECOMMENDATIONS",
    re.IGNORECASE,
)


def strip_page_chrome(text: str | None) -> str | None:
    """説明文から、店のページの案内・他商品の一覧より後ろを除く（先頭近くにあるものは除かない）。"""
    if not text:
        return text
    m = _PAGE_CHROME_RE.search(text, 100)
    return text[: m.start()] if m else text


def extract_fabrics(text: str, field: SourceField) -> list[FabricStructure]:
    found: list[FabricStructure] = []
    lower = text.lower()
    for norm, words in FABRICS.items():
        for w in words:
            idx = lower.find(w.lower())
            if idx >= 0:
                found.append(
                    FabricStructure(
                        name=norm,
                        evidence=Evidence(
                            source_field=field, snippet=_snippet(text, idx, idx + len(w))
                        ),
                    )
                )
                break
    return found


_KEY_ALT = "|".join(
    re.escape(k) for ks in MEASURE_KEYS.values() for k in sorted(ks, key=len, reverse=True)
)
# サイズ表記のパターン（実測で確認した書き方）
#   「■size44 ウエスト76」「サイズ1(S) ウエスト75」「1(S/28インチ相当):股上30cm」「M: ウエスト78」
_SIZE_PATTERNS = (
    rf"(?:■\s*)?(?:size|サイズ)\s*:?\s*({SIZE_LABEL})(?:\s*\([^)]{{0,20}}\))?",
    rf"(?<![A-Za-z0-9.])({SIZE_LABEL})\s*\([^)]{{0,20}}\)\s*:",
    rf"(?:^|[\s/【\[])({SIZE_LABEL})\s*[:\]】]",
    # 「Msize 着丈」
    rf"(?<![A-Za-z0-9])({SIZE_LABEL})size\b",
    # 「1/S-Mサイズ相当 : 【着丈】55cm」は店のサイズ表記（1）を採る
    rf"(?:^|(?<=\s))({SIZE_LABEL})/[A-Z][A-Z\-]{{0,5}}サイズ相当\s*:",
    # 「S 肩幅」「17cmM 肩幅」（改行消失）「S- 肩幅」「Sサイズ ウエスト」「[サイズW29]」「2(肩幅」
    # 直後が英字のもの（「Shoulder」の S）は見出しではない
    rf"(?:^|(?<=[\s【\[(■●・/、,;<])|(?<=cm)|(?<=%))(?:サイズ\s*)?({SIZE_LABEL})"
    rf"(?:inch)?(?![A-Za-z])(?!-[A-Z][A-Z\-]{{0,5}}サイズ相当)"
    rf"(?!\s*(?:cm|%|\.\d|\d))(?:\s*\([^)]{{0,12}}\))?(?:サイズ)?\s*[:;\-=】\])(>]?",
)


_SIZE_WORDS = {
    "X-SMALL": "XS",
    "SMALL": "S",
    "MEDIUM": "M",
    "LARGE": "L",
    "X-LARGE": "XL",
    "XX-LARGE": "XXL",
}


def _size(label: str) -> str:
    """サイズ表記をそろえる（「Medium」→「M」）。"""
    u = label.upper()
    return _SIZE_WORDS.get(u, u)


# 「袖口 12 着丈 68」「ベルト幅 4 股上 30」の 12・4 は、保存しない項目の値でサイズ表記ではない
_OTHER_VALUE_RE = re.compile(
    r"(?:[ぁ-んァ-ヶー一-龠](?:幅|丈|口|深|高|径|囲|回り|周り|まわり)|後ろ?股上|ホール|ヒップ|バスト"
    r"|(?<![A-Za-z])(?i:AH|armhole|cuff|neck|bust|hip|knee))"
    r"\s*(?:\([^)\d]{1,8}\))?\s*:?\s*(?:約)?$"
)


def _find_size_labels(text: str) -> list[re.Match[str]]:
    found: list[re.Match[str]] = []
    # 「S M L 着丈 60 63 66」の L は、縦横逆の表の見出しの一部
    runs = [
        (r.start(), r.end())
        for r in _size_runs(text)
        if re.match(rf"\S+\s*:?\s*{_TBL_NUM}\s+{_TBL_NUM}", text[r.end() :])
    ]
    for pat in _SIZE_PATTERNS:
        for m in re.finditer(pat, text, flags=re.IGNORECASE):
            # 直後（15文字以内）に実寸項目が続くものだけをサイズ表の見出しとみなす
            if not re.match(rf"\s*.{{0,15}}?(?:{_KEY_ALT})", text[m.end() : m.end() + 40]):
                continue
            if any(m.start() < f.end() and f.start() < m.end() for f in found):
                continue
            # 直前が実寸項目なら、それは見出しではなく値（「股下 62 腿幅」の 62）
            before = text[max(0, m.start() - 8) : m.start()]
            # 「着丈(L) 61cm」の (L) も略号で見出しではない
            # 「身幅/55 袖丈」「着丈-67cm」の 55・67 も値
            if re.search(rf"(?:{_KEY_ALT})[)】]?(?:[/\-]|\s*(?::?\s*(?:約)?|\()\s*)$", before):
                continue
            if m.group(1).isdigit() and _OTHER_VALUE_RE.search(
                text[max(0, m.start(1) - 16) : m.start(1)]
            ):
                continue
            if any(a <= m.start(1) < b for a, b in runs):
                continue
            found.append(m)
    return sorted(found, key=lambda m: m.start())


def _parse_values(seg: str) -> tuple[dict[str, float], list[str], bool]:
    """区間内の「項目 数値」を読む。戻り値: (値, 注記, 曖昧な値を捨てたか)"""
    values: dict[str, float] = {}
    notes: list[str] = []
    ambiguous = False
    for fname, keys in MEASURE_KEYS.items():
        alt = "|".join(re.escape(k) for k in sorted(keys, key=len, reverse=True))
        # 「着丈(FrontLength)−72cm」「(着丈)60cm」「ウエスト:Waist 78cm」「【着丈】56cm」
        # 「着丈-67cm」「着丈(L)-61cm」「身幅/55」の書き方も読む
        # 「後股上」は股上ではない（表の見出しでは _SKIP_KEYS）
        no_back = r"(?<!後)(?<!後ろ)" if fname == "rise_cm" else ""
        vm = re.search(
            rf"{no_back}(?:{alt})[)】]?"
            rf"(?:\s*(\((?:cm|ぐるり|平置き)\)|\([A-Za-z][A-Za-z .+']{{0,60}}\)))?"
            rf"(?:[\-/](?=約?\d)|\s*[:−ー]?)\s*(?:[A-Z][a-z]+\s+)?(?:約)?\s*{_NUM}"
            rf"(?:\s*[-~〜]\s*{_NUM})?\s*(?:cm|ｃｍ)?",
            seg,
        )
        if not vm:
            continue
        # 「着丈(FrontLength)」は前丈。保存しない項目（着丈(前)）と同じ扱い
        if vm.group(1) and "front" in vm.group(1).lower():
            continue
        # 改行が失われ、次のサイズ表記の数字が値に連結している場合（例: 裾幅24.546）は
        # 本来の値を確定できないので推測せず捨てる
        if vm.end() < len(seg) and seg[vm.end()].isdigit():
            ambiguous = True
            continue
        v = float(vm.group(2))
        lo, hi = _RANGE[fname]
        if not lo <= v <= hi:
            # ありえない値（入力ミスなど）はその項目だけ捨て、ほかの項目は残す
            notes.append(f"{fname}:dropped {vm.group(2)}")
            continue
        values[fname] = v
        notes += _value_notes(fname, v, vm.group(0))
        if vm.group(3):
            notes.append(f"{fname}:range {vm.group(2)}-{vm.group(3)}")
        if vm.group(1) == "(ぐるり)" and f"{fname}:circumference" not in notes:
            notes.append(f"{fname}:circumference")
    return values, notes, ambiguous


def _value_notes(fname: str, v: float, matched: str) -> list[str]:
    notes = []
    if fname == "length_cm" and "後" in matched:
        notes.append("length_cm:back")
    # 「裾周り」「もも周り」など一周の長さ（どの読み方でも同じ注記を付ける）
    if re.search(r"周り|まわり|回り|ぐるり", matched):
        notes.append(f"{fname}:circumference")
    # 45cm未満のウエストは平置き（半周）で書かれている可能性が高い。値はそのまま、注記で区別
    if fname == "waist_cm" and v < 45:
        notes.append("waist_cm:maybe_flat")
    return notes


# ---------------------------------------------------------------- 表形式・単一サイズ
_FIELD_OF = {k: f for f, ks in MEASURE_KEYS.items() for k in ks}
# 表の列としては出てくるが保存しない項目。列ずれを防ぐため、見出しでは列として数える
_SKIP_KEYS = (
    "ヒップ幅",
    "ヒップ",
    "ヒザ幅",
    "膝幅",
    "ひざ幅",
    "着丈(前)",
    "着丈前",
    "前丈",
    "胸囲",
    "バスト幅",
    "バスト",
    "アームホール",
    "袖口幅",
    "袖口",
    "袖幅",
    "首回り",
    "首周り",
    "首まわり",
    "天幅",
    "後ろ股上",
    "後股上",
)
_SKIP_ALT = "|".join(re.escape(k) for k in _SKIP_KEYS)
# 項目ごとのありえる範囲（cm）。外れる値は読み違いとみなす
_RANGE = {
    "waist_cm": (25, 160),
    "rise_cm": (10, 60),
    "inseam_cm": (10, 110),
    "thigh_width_cm": (15, 90),
    "hem_width_cm": (5, 90),
    "length_cm": (20, 160),
    "chest_width_cm": (20, 110),
    "shoulder_cm": (20, 90),
    "sleeve_cm": (5, 110),
}
_TBL_SEP = r"[\s/|,、・×xX]*"
# 「肩幅(SW)」のような英字の略号の括弧も見出しの一部とみなす
# （「(L) 82」のように直後に数値が続くものは行のサイズ見出し）
# 「ウエスト(ゴム)」のような短い補足の括弧も同じ（前丈・後ろ丈の区別と、別の項目名は除く）
_KEY_NOTE = rf"(?![^)]*(?:前|後|{_SKIP_ALT}|{_KEY_ALT}))[ぁ-んァ-ヶー一-龠]{{1,8}}"
_TBL_KEY = (
    rf"(?:{_SKIP_ALT}|{_KEY_ALT})"
    rf"(?:\s*\((?:cm|{_KEY_NOTE}|[A-Za-z]{{1,3}}(?=\)\s*[^\d\s]))\))?"
)
# 項目名が2つ以上並んだ見出し（「肩幅 / 身幅 / 着丈」「着丈/身幅」「【肩幅・身幅】」「身幅×着丈」）
_HEADER_RE = re.compile(rf"{_TBL_KEY}(?:{_TBL_SEP}{_TBL_KEY}){{1,9}}")
_ROW_LABEL = (
    # 「40」の 4 や「104」の 04 をサイズ表記と読まない
    rf"[【\[(]?\s*(?:(?i:size)|サイズ)?\s*(?:(?<![\d.])|(?=\D))(?P<size>{SIZE_LABEL})(?!(?<=\d)\d)"
    r"(?:\s*\([^)]{1,12}\))?\s*[】\])]?(?:サイズ)?\s*[:;=\-/)】\]、,]?\s*[【\[(]?"
)
# 「〜80」（上限）「75-cm」「78cm~」「79〜」の書き方も1つの値として読む。
# 「52〜 127」（〜の後に空白と次の列）は範囲ではなく「52〜」と次の列の値
_TBL_NUM = (
    r"(?:約)?\s*[~〜]?\s*(\d{1,3}(?:\.\d{1,2})?)"
    r"(?:\s*-\s*\d{1,3}(?:\.\d)?|[~〜]\d{1,3}(?:\.\d)?)?"
    r"(?:-(?=cm))?\s*(?:\(F\))?\s*(?:cm)?(?:[~〜](?!\d))?\s*(?:前後)?"
)


def _header_fields(header: str) -> list[str | None] | None:
    """見出しの列 → フィールド名（保存しない列は None）。"""
    keys = re.findall(rf"{_SKIP_ALT}|{_KEY_ALT}", header)
    fields = [_FIELD_OF.get(k) for k in keys]
    # 「袖丈」と「裄丈」が両方ある表は、裄丈の列を保存しない（袖丈を採る）
    if any(k in ("袖丈", "そで丈") for k in keys):
        fields = [
            None if k in ("裄丈", "桁丈", "ゆき丈") else f
            for k, f in zip(keys, fields, strict=True)
        ]
    real = [f for f in fields if f]
    if len(real) != len(set(real)) or not real:  # 同じ項目が2回出る見出しは表ではない
        return None
    return fields


def _sane(values: dict[str, float]) -> bool:
    return all(_RANGE[f][0] <= v <= _RANGE[f][1] for f, v in values.items())


# 着丈が「前66」「前69後74」（前丈・後ろ丈）と書かれた列は、どちらを着丈とするか決められないので
# その列だけ捨て、ほかの列（身幅・肩幅・袖丈）は読む（_FRONT_ONLY に置き換えて後で除く）
_FRONT_BACK_RE = re.compile(
    r"前\s*\d{1,3}(?:\.\d{1,2})?\s*(?:cm)?\s*[/・]?\s*後ろ?\s*\d{1,3}(?:\.\d{1,2})?"
)
_FRONT_ONLY_RE = re.compile(r"前\s*\d{1,3}(?:\.\d{1,2})?")
_FRONT_ONLY = 0.25
# 「-cm」「--cm」（値なし）。「75-cm」（値の後のハイフン）は含めない
_NO_VALUE_RE = re.compile(r"(?<![\d.\-])-{1,2}\s*cm")


# 列名かもしれない語（一覧にない「カマ深」「Cuff」など）。サイズ表記と単位は除く
_COL_WORD = (
    rf"(?:(?!フリー)[ぁ-んァ-ヶー一-龠]{{2,12}}"
    rf"|(?<![A-Za-z])(?!(?:{SIZE_LABEL}|cm|size|SIZE|Size)(?![A-Za-z]))[A-Za-z]{{2,12}})"
    r"(?:\s*\([^)\d]{1,8}\))?"
)
_PREV_WORD_RE = re.compile(rf"({_COL_WORD}){_TBL_SEP}[【\[(]?\s*$")
_NEXT_WORD_RE = re.compile(rf"{_TBL_SEP}(?:{_COL_WORD}|\([^)\d]{{1,8}}\)\s*[^\s\d])")
_NOT_COLUMN = ("サイズ", "表記", "寸法", "目安", "実寸", "サイズ表", "寸法表", "実寸表", "採寸表")
_NEXT_NUMBER_RE = re.compile(rf"{_TBL_SEP}(?:約)?\d{{1,3}}(?!\d)")


def _is_column_word(m: re.Match[str] | None) -> bool:
    """列名かもしれない語か。「サイズ (cm)」「寸法目安」のような前置きは列名ではない。"""
    return bool(m) and not re.sub(r"\s*\(.*", "", m.group(1)).endswith(_NOT_COLUMN)


def _word_beside_header(text: str, h: re.Match[str]) -> bool:
    """見出しの前後に、知らない列名かもしれない語が隣り合っているか。"""
    prev = _PREV_WORD_RE.search(text[max(0, h.start() - 24) : h.start()])
    return _is_column_word(prev) or bool(_NEXT_WORD_RE.match(text, h.end()))


def _rows_fit(text: str, end: int, rows: list[Measurement]) -> bool:
    """読んだ行が、見出しの列数とちょうど合っているか。

    知らない列があると値が余り、最後の行の後に数値が残るか、値をサイズ表記と読み違えて
    サイズが順に並ばなくなる。
    """
    if _NEXT_NUMBER_RE.match(text, end):
        return False
    labels = [m.size for m in rows]
    if len(set(labels)) != len(labels):
        return False
    if any(x.isdigit() for x in labels):
        if not all(x.isdigit() for x in labels):
            return False
        nums = [int(x) for x in labels]
        return all(0 < b - a <= 4 for a, b in zip(nums, nums[1:], strict=False))
    return True


def extract_table_rows(text: str, field: SourceField) -> list[Measurement]:
    """見出し（項目名の並び）の後に「サイズ 数値 数値 …」の行が続く表。"""
    results: list[Measurement] = []
    text = _FRONT_ONLY_RE.sub(str(_FRONT_ONLY), _FRONT_BACK_RE.sub(str(_FRONT_ONLY), text))
    # 「S -cm前後 52cm前後」の「-cm」は値なし（その列だけ捨てる）
    text = _NO_VALUE_RE.sub(f"{_FRONT_ONLY}cm", text)
    for h in _HEADER_RE.finditer(text):
        fields = _header_fields(h.group(0))
        if not fields:
            continue
        # 見出しの直前にも列名らしき語がある（未知の列）なら、列の対応が取れないので使わない
        prev = re.search(
            r"([ぁ-んァ-ヶ一-龠]{2,4})\s*[/|・,、]\s*$", text[max(0, h.start() - 8) : h.start()]
        )
        if _is_column_word(prev):
            continue
        n = len(fields)
        row_re = re.compile(
            _ROW_LABEL
            + _TBL_NUM
            + "".join(rf"{_TBL_SEP}{_TBL_NUM}" for _ in range(n - 1))
            + r"\s*[】\])]?"
        )
        pos = h.end()
        rows: list[Measurement] = []
        limit = pos + 150  # 見出しと最初の行の間に注記がある場合（「輸入品の為…」）
        while True:
            m = row_re.search(text, pos, min(len(text), max(limit, pos + 120)))
            gap = text[pos : m.start()].replace("(cm)", "") if m else ""
            if not m or (rows and gap.strip(" \t/|,、")):
                break
            values = {f: float(m.group(i + 2)) for i, f in enumerate(fields) if f}
            values = {
                f: v for f, v in values.items() if v != _FRONT_ONLY
            }  # 前丈・後ろ丈の列は捨てる
            if not values or not _sane(values):
                break
            keys = re.findall(rf"{_SKIP_ALT}|{_KEY_ALT}", h.group(0))
            rows.append(
                Measurement(
                    size=_size(m.group("size")),
                    notes=[
                        n
                        for f, k in zip(fields, keys, strict=False)
                        if f in values
                        for n in _value_notes(f, values[f], k)
                    ],
                    evidence=Evidence(source_field=field, snippet=m.group(0).strip()[:120]),
                    **values,
                )
            )
            pos = m.end()
            limit = pos
        # 見出しの隣に知らない語があるときは、値の数が見出しと合う表だけを採る（列ずれ防止）
        if rows and (not _word_beside_header(text, h) or _rows_fit(text, pos, rows)):
            results += rows
    return results


_SIZE_RUN_RE = re.compile(
    rf"(?<![A-Za-z0-9])((?:{SIZE_LABEL})(?:\s*\([^)]{{1,8}}\))?)"
    rf"((?:\s+(?:{SIZE_LABEL})(?:\s*\([^)]{{1,8}}\))?){{1,7}})\s+"
    rf"(?=(?:{_SKIP_ALT}|{_KEY_ALT})|{_COL_WORD}\s*:?\s*(?:約)?\d)"
)
# 「ヒップ 100 102 104 ウエスト…」の 100 102 104 は値で、サイズの並びではない
_VALUE_NAME_RE = re.compile(rf"({_COL_WORD})\s*:?\s*$")


def _size_runs(text: str) -> list[re.Match[str]]:
    """「S M L 着丈…」のような、縦横逆の表の見出し（サイズの並び）。"""
    runs = []
    for run in _SIZE_RUN_RE.finditer(text):
        name = _VALUE_NAME_RE.search(text[max(0, run.start() - 24) : run.start()])
        if not _is_column_word(name):
            runs.append(run)
    return runs


def extract_table_columns(text: str, field: SourceField) -> list[Measurement]:
    """「M(38) L(40) XL(42) 着丈 69cm 70cm 72cm 身幅 53cm 55cm 57cm」のような縦横逆の表。

    「--cm」（そのサイズは値なし）はそのサイズの値だけ捨てる。
    """
    text = _NO_VALUE_RE.sub(f"{_FRONT_ONLY}cm", text)
    for run in _size_runs(text):
        sizes = re.findall(rf"({SIZE_LABEL})(?:\s*\([^)]{{1,8}}\))?", run.group(0))
        k = len(sizes)
        if k < 2:
            continue
        cols: list[dict[str, float]] = [{} for _ in range(k)]
        col_keys: dict[str, str] = {}
        pos = run.end()
        line_re = re.compile(
            # 一覧にない項目の行も、値の数がサイズの数と合えば読み飛ばす
            rf"\s*({_SKIP_ALT}|{_KEY_ALT}|{_COL_WORD})(?:\s*\({_KEY_NOTE}\))?\s*:?\s*"
            + _TBL_NUM
            + "".join(rf"\s+{_TBL_NUM}" for _ in range(k - 1))
        )
        while m := line_re.match(text, pos):
            f = _FIELD_OF.get(m.group(1))
            if f is None:  # 保存しない項目の行は読み飛ばす
                pos = m.end()
                continue
            if f in col_keys:
                break
            col_keys[f] = m.group(1)
            for i in range(k):
                if (v := float(m.group(i + 2))) != _FRONT_ONLY:
                    cols[i][f] = v
            pos = m.end()
        if col_keys and all(_sane(c) for c in cols):
            snippet = text[run.start() : pos][:120]
            return [
                Measurement(
                    size=_size(sz),
                    evidence=Evidence(source_field=field, snippet=snippet),
                    notes=[n for f, v in cols[i].items() for n in _value_notes(f, v, col_keys[f])],
                    **cols[i],
                )
                for i, sz in enumerate(sizes)
                if cols[i]
            ]
    return []


_KEY_ROW_RE = re.compile(rf"({_SKIP_ALT}|{_KEY_ALT})\s*:\s*(?=(?:{SIZE_LABEL})\s*\d)")
_KEY_ROW_ITEM_RE = re.compile(
    rf"\s*({SIZE_LABEL})\s*(\d{{1,3}}(?:\.\d{{1,2}})?)\s*(?:cm)?(?![\d.])\s*(?:[、,/]|(?=\s)|$)"
)


def extract_key_rows(text: str, field: SourceField) -> list[Measurement]:
    """項目ごとにサイズ別の値が並ぶ書き方。

    「ウエスト:S 76 / M 82 / L 88 股下:S 67 / M 68 / L 69」
    「ウエスト:XS 70cm、S 74cm、M 78cm」。すべての項目でサイズの並びが同じときだけ読む。
    """
    by_field: dict[str, dict[str, float]] = {}
    keys: dict[str, str] = {}
    sizes: list[str] | None = None
    for km in _KEY_ROW_RE.finditer(text):
        pos, pairs = km.end(), []
        while im := _KEY_ROW_ITEM_RE.match(text, pos):
            pairs.append((_size(im.group(1)), float(im.group(2))))
            pos = im.end()
        f = _FIELD_OF.get(km.group(1))
        if len(pairs) < 2 or f is None or f in by_field:
            continue
        order = [sz for sz, _ in pairs]
        if len(set(order)) != len(order) or (sizes is not None and order != sizes):
            return []  # サイズの並びが項目ごとに違う → 列の対応が取れないので読まない
        sizes = order
        by_field[f] = dict(pairs)
        keys[f] = km.group(1)
    if len(by_field) < 2 or sizes is None:
        return []
    out = []
    for sz in sizes:
        values = {f: col[sz] for f, col in by_field.items()}
        if not _sane(values):
            return []
        out.append(
            Measurement(
                size=sz,
                notes=[n for f, v in values.items() for n in _value_notes(f, v, keys[f])],
                evidence=Evidence(source_field=field, snippet=f"{sz}: {values}"[:120]),
                **values,
            )
        )
    return out


_SINGLE_SIZE_RE = re.compile(
    rf"(?:表記サイズ|表示サイズ|サイズ表記|サイズ表示|表記)\s*[:】]?\s*({SIZE_LABEL})(?![A-Za-z0-9])",
    flags=re.IGNORECASE,
)


def extract_single(text: str, field: SourceField) -> list[Measurement]:
    """サイズ見出しのない実寸（古着の「実寸:肩幅46cm 身幅55cm 着丈79cm」など）。

    項目が2つ以上、近い位置にまとまっている箇所だけを採用する（本文中の
    「股下を約2cm長く」のような説明は拾わない）。サイズは「表記サイズ:S」が
    あればそれ、なければ「不明」。
    """
    hits = [
        m
        for m in re.finditer(
            rf"(?:{_KEY_ALT})[)】]?(?:\s*\((?:cm|平置き|[A-Za-z][A-Za-z .]{{0,30}})\))?"
            rf"(?:[\-/](?=約?\d)|\s*[:−ー]?)\s*(?:約)?\s*\d",
            text,
        )
    ]
    if len(hits) < 2:
        return []
    start = hits[0].start()
    window = text[start : start + 160]
    values, notes, ambiguous = _parse_values(window)
    if len(values) < 2 or ambiguous or not _sane(values):
        return []
    sm = _SINGLE_SIZE_RE.search(text)
    return [
        Measurement(
            size=_size(sm.group(1)) if sm else "不明",
            notes=notes,
            evidence=Evidence(source_field=field, snippet=window[:120]),
            **values,
        )
    ]


def _has_duplicate_rows(ms: list[Measurement]) -> bool:
    """違うサイズに同じ実寸の組が付いている、または同じサイズが2回出るか。"""
    rows = [tuple(getattr(m, f) for f in MEASURE_KEYS) for m in ms]
    sizes = [m.size for m in ms]
    return len(rows) != len(set(rows)) or len(sizes) != len(set(sizes))


def _dedupe(ms: list[Measurement]) -> list[Measurement]:
    """同じ表が説明文に2回ある（説明文と商品詳細など）と同じ行が2回読まれるので、
    サイズも値もまったく同じ行は最初の1つだけ残す（値の違う同じサイズは残す）。"""
    seen: set[tuple[object, ...]] = set()
    out: list[Measurement] = []
    for m in ms:
        key = (m.size, *(getattr(m, f) for f in MEASURE_KEYS))
        if key not in seen:
            seen.add(key)
            out.append(m)
    return out


def _count(ms: list[Measurement]) -> int:
    return sum(1 for m in ms for f in MEASURE_KEYS if getattr(m, f) is not None)


def extract_measurements(text: str, field: SourceField) -> tuple[list[Measurement], bool]:
    """書き方の違う複数の読み取り方を試し、読めた値が最も多いものを採用する。"""
    labeled, ambiguous = extract_labeled(text, field)
    tables = [
        extract_table_rows(text, field),
        extract_table_columns(text, field),
        extract_key_rows(text, field),
    ]
    # 縦横逆の表（「Size 36 38 40 肩幅 41cm 43cm …」）を見出しごとの読み方で読むと、
    # 違うサイズに同じ値が付いたり同じサイズが2回出たりする（列ずれ）。
    # 表として読めたものがあればそちらを採る
    if _has_duplicate_rows(labeled) and any(tables):
        labeled = []
    candidates = [_dedupe(c) for c in (*tables, labeled)]
    best = max(candidates, key=_count)
    if not best:
        best = _dedupe(extract_single(text, field))
    for m in best:
        _hem_from_circumference(m)
    return best, ambiguous and best is candidates[-1]


def _hem_from_circumference(m: Measurement) -> None:
    """裾周り・もも周り（一周の長さ）は2で割って裾幅・わたり幅（平置き）にする
    （2026-12-11 ユーザー判断）。注記を <項目>:from_circumference にして、
    換算した値と分かるようにする。
    ウエストは一周で書くのが普通なのでそのまま。
    """
    for f in ("hem_width_cm", "thigh_width_cm"):
        note = f"{f}:circumference"
        v = getattr(m, f)
        if v is not None and note in m.notes:
            setattr(m, f, round(v / 2, 1))
            m.notes = [n for n in m.notes if n != note] + [f"{f}:from_circumference"]


def extract_labeled(text: str, field: SourceField) -> tuple[list[Measurement], bool]:
    """サイズ表記に続く実寸の並びを拾う。戻り値: (サイズ別実寸, 曖昧な箇所があったか)

    1つのサイズ見出しの後に同じ項目が繰り返し出る場合（改行消失で複数サイズが連結）、
    2ブロック目以降はサイズを特定できないため採用しない。
    """
    results: list[Measurement] = []
    ambiguous_any = False
    labels = _find_size_labels(text)
    for i, m in enumerate(labels):
        end = labels[i + 1].start() if i + 1 < len(labels) else min(len(text), m.end() + 250)
        seg = text[m.end() : end]
        first_key = re.search(rf"{_SKIP_ALT}|{_KEY_ALT}", seg)
        if first_key:
            again = re.search(re.escape(first_key.group(0)), seg[first_key.end() :])
            if again:
                seg = seg[: first_key.end() + again.start()]
                ambiguous_any = True
        values, notes, ambiguous = _parse_values(seg)
        ambiguous_any = ambiguous_any or ambiguous
        if values:
            results.append(
                Measurement(
                    size=_size(m.group(1)),
                    notes=notes,
                    evidence=Evidence(source_field=field, snippet=(m.group(0) + seg).strip()[:120]),
                    **values,
                )
            )
    return results, ambiguous_any


_MODEL_RE = re.compile(
    r"(?:ブランド品番|メーカー品番|品番|型番|Style\s*No\.?|ART\.?\s*NO\.?)(?:\s*/\s*ID)?"
    r"\s*[:.|]?\s*([A-Za-z0-9][A-Za-z0-9\-_.]{3,30})",
    flags=re.IGNORECASE,
)


# 店ごとの表の書き方の直し（2026-12-11 ユーザー判断）。
# deepinsideinc の DAIWA PIER39 のパンツ表は、見出しが全商品共通の雛形（6列）で、値が4つしかない
# 商品がある。値の大きさと他店の同じシリーズの実寸から「ウエスト / 股下 / わたり / 裾幅」と読み、
# 股上・ヒップは空欄にする。値が6つある表（大半）はそのまま読む。
_SHOP_VAL = r"\d{1,3}(?:\.\d{1,2})?(?:\s*[-~〜]\s*\d{1,3}(?:\.\d{1,2})?)?\s*cm"
_SHOP_HEADER_FIXES: dict[str, list[tuple[re.Pattern[str], str]]] = {
    "deepinsideinc": [
        (
            re.compile(
                r"ウエスト\s+股上\s+股下\s+ヒップ\s+もも幅\s+裾幅"
                rf"(?=\s+[A-Za-z0-9]{{1,5}}(?:\s+{_SHOP_VAL}){{4}}(?!\s*{_SHOP_VAL}))"
            ),
            "ウエスト 股下 もも幅 裾幅",
        )
    ],
}


def _shop_fix(text: str, shop_id: str | None) -> str:
    for pat, repl in _SHOP_HEADER_FIXES.get(shop_id or "", []):
        text = pat.sub(repl, text)
    return text


def extract_all(
    name: str | None,
    headline: str | None,
    description: str | None,
    shop_id: str | None = None,
) -> Extraction:
    sources: list[tuple[SourceField, str]] = [
        ("name", clean_text(name)),
        ("headline", clean_text(headline)),
        ("description", _shop_fix(clean_text(description), shop_id)),
    ]
    has_text = any(t for _, t in sources)
    has_desc = bool(sources[2][1])

    materials: list[MaterialComponent] = []
    fabrics: list[FabricStructure] = []
    measures: list[Measurement] = []
    keywords: set[str] = set()
    model = None
    colors: list[str] = []
    ambiguous = False
    for field, text in sources:
        if not text:
            continue
        materials += extract_materials(text, field)
        for f in extract_fabrics(text, field):
            if f.name not in {x.name for x in fabrics}:
                fabrics.append(f)
        if field == "description":
            found_m, ambiguous = extract_measurements(text, field)
            measures += found_m
            for fname, keys in MEASURE_KEYS.items():
                if any(k in text for k in keys):
                    keywords.add(fname)
        if model is None and (mm := _MODEL_RE.search(text)):
            model = mm.group(1)
        # 色は名寄せ辞書（config/color_families.yaml）で読む。漢字の色（黒・紺）も読み、
        # 英字は単語の区切りで当てる（WHITE MOUNTAINEERING などのレーベル名は辞書側で除く）
        for c in colors_from_name(text):
            if c.upper() not in {x.upper() for x in colors}:
                colors.append(c)

    materials = drop_repeated_materials(materials)

    def status(items: list, available: bool) -> ExtractionStatus:
        return "found" if items else ("not_found" if available else "unknown")

    return Extraction(
        materials=materials,
        materials_status=status(materials, has_text),
        fabric_structure=fabrics,
        fabric_structure_status=status(fabrics, has_text),
        measurements=measures,
        measurement_ambiguous=ambiguous,
        measurements_status=status(measures, has_desc),
        measurement_keywords=keywords,
        model_number=model,
        colors=colors,
    )
