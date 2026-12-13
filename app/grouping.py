"""同じ商品（複数店舗の出品）を1つのグループにまとめる判定。DB・API に依存しない純粋なロジック。

機械的に決められるものだけ自動でまとめ、迷うものは候補（Candidate）として返す。
- JAN コードが一致                         → 自動で確定（method=jan）
- 同じブランド・同じ状態で、型番が一致      → 自動で確定（method=model）
  型番は英数字以外と大文字小文字の違いを無視して比べる
  商品名の中の型番らしき語（6文字以上）が、別商品の型番の欄と一致するときも同じ（型番の欄が
  ない店が多いため）。店のシステム番号らしい値（UNRELIABLE_MODEL）は型番として使わない
- 判断記録（Decision）で「同じ」とされた組   → まとめる（method=decision）
- 型番の欄が空でも、別の店どうしで商品名に同じ型番らしき語があり、
  商品名もかなり似ていて（AUTO_NAME_SIMILARITY 以上）価格も近い → 自動（method=name_model）
  両方の商品名の型番らしき語（6文字以上）がその1語だけなら、商品名が似ていなくても自動
  （片方にだけ「別注」等があるときは除く）
- 同じブランドで、型番の片方がもう片方の頭に一致（色コード付きなど）、
  商品名に同じ型番らしき語がある、または（別の店どうしで）商品名が似ていて価格も近い
                                           → 候補（自動ではまとめない）
  同じ店の中で名前が似ているだけの組（プリント違いなど）は候補にしない
  カテゴリが違う組は比べない。ただし「その他」（未分類）はどのカテゴリとも比べる
- 色違い: 商品名から色の語（config/color_families.yaml）を除くと同じで、同じブランド・
  新品どうし・同じカテゴリ・価格の比が PRICE_RATIO 以上 → 自動（method=color_variant。
  価格だけ違う色違いもまとめる: ユーザー決定）。色が違う組（別の店なら同じ色でも）だけを結ぶ。
  ブランド名（「Graphpaper / 」「AURALEE men's / 」）は除いて比べる。メンズとレディースは結ばない
- 同じ店・同じ型番（商品名から補った型番も。数字3つ以上）で、商品名の違いが色だけ（辞書の色＋
  辞書にない色名1語まで。袖丈・柄・数字・別注・W's などの違いは除く）→ 自動（method=color_variant）
  色の位置（「BLACK COMOLI SHIRTS (BLACK)」と「COMOLI SHIRTS (NAVY)」）や色以外の語
  （丈・別注・生地の略号）が違うもの、型番の欄が両方あって明確に違うものはまとめない
- 型番らしき語のうち、一般語（TYPE1・6PANEL・9THIRTY・SALE30 等）や、3ブランド以上の
  商品名に出る語は型番として使わない
- 判断記録で「別」とされた組は候補に出さない。ほかの商品を介した推移的な結合でも同じグループにしない

新品と中古は同じグループにしない（価格比較が意味を持たないため）。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from app.colors import load_colors
from app.masters import NO_BRAND, NameMatcher, auto_aliases, brand_key, name_searchable

# 候補にする商品名の類似度（文字3-gram の Jaccard 係数）と、価格の比の下限
NAME_SIMILARITY = 0.55
AUTO_NAME_SIMILARITY = 0.7
# 1ブランドでこれより多くの商品名に出る語は型番でなくシリーズ名とみなす（TYPE1・9THIRTY 等）
MAX_TOKEN_ITEMS = 15
# これ以上のブランドの商品名に出る語は一般語とみなす（6PANEL・LEVEL7 等）
MAX_TOKEN_BRANDS = 3
# 商品名の型番語を、別商品の型番の欄と突き合わせて自動でまとめるときの最低の長さ
MIN_NAME_MODEL_LEN = 6
# どのカテゴリとも比べる独自カテゴリ（大分類）。未分類のため
WILDCARD_CATEGORIES = frozenset({"other"})
# 店ごとの、型番の欄に入るがメーカーの型番ではない値（店のシステム番号）
UNRELIABLE_MODEL = {
    "zozo": re.compile(r"^(?:\d{9}|\d{3}-\d{7}|\d{11,14})$"),
}
PRICE_RATIO = 0.6
# 色違いとしてまとめるときの、色の語とブランド名を除いた商品名の最低の長さ
# （「KOREMO | BLACK」のようなブランド名と色だけの商品名を除く）
MIN_COLOR_VARIANT_LEN = 5
# 同じ店・同じ型番の出品がこれより多いときは、型番がシリーズ名など（色違いの判定に使わない）
MAX_SHOP_MODEL_VARIANTS = 12
# 同じ店・同じ商品名・同じ価格の色違い（商品名に色がない）: 商品名の英数字・かなの最低の長さ
# （「T-SHIRT」「パンツ」のような一般的な商品名は別の商品のことが多いので使わない）
MIN_SAME_NAME_LEN = 8
# ブランドではない（店のカテゴリ名がブランドとして読まれた: Revolution の「SELECT」=セレクト品）。
# 中身は色々なブランドなので、同じ商品名でも同じ商品とは言えない（3d で使わない）
_NOT_A_BRAND = {"SELECT", "SELECTITEMS", "SELECTED", "SELECTSHOP"}
MAX_PAIRS_PER_BRAND = (
    3_000_000  # 1ブランドの比較回数の上限（極端に大きいブランドで止まらないように）
)


@dataclass(frozen=True)
class Item:
    key: str  # "yahoo:<source_product_id>"
    brand_id: int | None
    brand: str | None
    product_name: str | None
    model_number: str | None
    jan_code: str | None
    price: int | None
    condition: str | None
    category: str | None = None  # 独自カテゴリ（大分類の比較に使う）
    shop: str | None = None
    model_source: str | None = None  # "name" なら商品名から補った型番（自動の型番一致には使わない）
    color_families: frozenset[str] = frozenset()  # 色の系統（product.color_families）


@dataclass(frozen=True)
class Candidate:
    a: str
    b: str
    score: float
    reason: str


@dataclass
class Group:
    key: str  # 安定したグループキー（jan:… / model:… / item:…）
    method: str  # jan / model / decision / single
    members: list[str] = field(default_factory=list)


@dataclass
class Result:
    groups: list[Group]
    candidates: list[Candidate]


def norm_model(model: str | None) -> str | None:
    """型番の比較用キー。短すぎる・数字を含まないものは型番として使わない。"""
    if not model:
        return None
    m = re.sub(r"[^0-9A-Z]", "", unicodedata.normalize("NFKC", model).upper())
    if len(m) < 5 or not re.search(r"\d", m) or not re.search(r"[A-Z]", m) and len(m) < 7:
        return None
    return m


def norm_jan(jan: str | None) -> str | None:
    j = re.sub(r"\D", "", jan or "")
    if len(j) not in (8, 13) or set(j) == {"0"}:
        return None
    return j


class BrandResolver:
    """商品のブランドを、マスタの正式名（brand_key 済み）にそろえる。"""

    def __init__(self, brands: Iterable[dict]):
        self.by_id: dict[int, str] = {}
        self.by_name: dict[str, str] = {}
        self.display: dict[str, str] = {}  # 正式名のキー → 表示名（brands.yaml の name）
        for b in brands:
            canon = brand_key(b["name"])
            self.display[canon] = b["name"]
            for i in b.get("yahoo_brand_ids") or []:
                self.by_id[i] = canon
            for a in [b["name"], *(b.get("aliases") or [])]:
                if k := brand_key(a):
                    self.by_name[k] = canon
        # 商品名から探すときは長い名前から（「STEIN」より「SSSTEIN」を優先）。短い名前は単語単位。
        # 自動で足したブランドのふつうの語（AUTO_NO_NAME_SEARCH）は商品名から探さない
        self.matcher = NameMatcher(
            {
                a: brand_key(b["name"])
                for b in brands
                for a in [b["name"], *(b.get("aliases") or [])]
                if name_searchable(b, a)
            },
            auto_aliases(brands),
        )

    def resolve(self, item: Item) -> str | None:
        if item.brand_id is not None and item.brand_id in self.by_id:
            return self.by_id[item.brand_id]
        k = brand_key(item.brand)
        if k in self.by_name:
            return self.by_name[k]
        if k in NO_BRAND:
            return self.matcher.find(item.product_name)
        return f"other:{k}"


_NOISE_RE = re.compile(
    r"送料無料|正規取扱店?|正規品|国内正規|ポイント\d*倍|\d+%off|セール|sale|新作|再入荷|"
    r"メンズ|レディース|ユニセックス|men'?s|women'?s|(?<![a-z])(?:wo)?men(?![a-z])|unisex|20\d\d|"
    r"[0-9]{2}(?:ss|aw|fw)",
    flags=re.IGNORECASE,
)


def _name_grams(name: str | None, brand_words: Iterable[str]) -> frozenset[str]:
    t = unicodedata.normalize("NFKC", name or "").lower()
    t = re.sub(r"【[^】]*】|\[[^\]]*\]|★|☆|◆|■", " ", t)
    t = _NOISE_RE.sub(" ", t)
    for w in brand_words:
        t = t.replace(w, " ")
    t = re.sub(r"[^0-9a-z぀-ヿ一-鿿]", "", t)
    return frozenset(t[i : i + 3] for i in range(max(0, len(t) - 2)))


_TOKEN_RE = re.compile(r"[A-Z0-9][A-Z0-9\-./]{3,}[A-Z0-9]")
_NOT_MODEL_RE = re.compile(
    r"^(?:20\d\d|\d+(?:OZ|CM|MM|G|KG|%|SS|AW|FW)|\d{1,4}"
    # 一般語: TYPE1・LEVEL7・SALE30 / 6PANEL・5POCKET・9THIRTY・59FIFTY・760FP・30OFF・3LAYER
    r"|(?:TYPE|LEVEL|SALE|VOL|SIZE|GEN|MARK|MK)\d+"
    r"|\d+(?:PANELS?|POCKETS?|THIRTY|FORTY|FIFTY|TWENTY|FP|OFF|WAY|TUCKS?|LAYERS?|PCS|PACK|SET)"
    # 型番ではない語: 年数・年代（2YEAR・1920S・1945MODEL）、軍の規格名（MIL-838D・MIL-J-7823・
    # M-1943）、契約番号（No.W535）、店名（CA4LA）
    r"|\d+YEARS?|(?:18|19|20)\d\d(?:S|MODEL)|MODEL\d+|MIL[A-Z]?\d+[A-Z]?|M19\d\d|NO[A-Z]?\d+"
    r"|CA4LA)$"
)


def name_model_tokens(name: str | None) -> frozenset[str]:
    """商品名の中の型番らしき語（「26W-PCK1」「JM7607」「SC42025」）。"""
    t = unicodedata.normalize("NFKC", name or "").upper()
    out = set()
    for raw in _TOKEN_RE.findall(t):
        tok = re.sub(r"[^0-9A-Z]", "", raw)
        if _NOT_MODEL_RE.match(tok) or not re.search(r"\d", tok):
            continue
        if len(tok) >= 5:
            out.add(tok)
    return frozenset(out)


# 片方にだけあれば別の商品のことがある語（別注は型番が同じでも色・仕様が違う）
_SPECIAL_RE = re.compile(r"別注|エクスクルーシブ|exclusive", flags=re.IGNORECASE)


# 色の前に付く修飾語（「DARK OLIVE」「Lt. Gray」「H.GRAY」「杢グレー」）。色といっしょに除く
_COLOR_MOD = (
    r"(?:DARK|LIGHT|LT\.?|DK\.?|PALE|DEEP|BRIGHT|DUSTY|SMOKY|MID|WASHED|FADED|MIX|HEATHER|"
    r"ダーク|ライト|ペール|ディープ|スモーキー|くすみ|ミックス|ヘザー|杢|モク|[MH]\.)"
)
_COLOR_SEG_RE = re.compile(r"\[([^\[\]]*)\]|\(([^()]*)\)|【([^【】]*)】|「([^「」]*)」|<([^<>]*)>")
_COLOR_SEP_RE = re.compile(r"\s(?:\||/|-|–|—|:)\s|\|")
_COLOR_REST_RE = re.compile(r"[\s/×*&・,、.\-+_#]|(?<![A-Z])X(?![A-Z])|" + _COLOR_MOD)
_MARK = "\x01"  # 色のあった位置


def _strip_colors(text: str, *, name_only: bool, found: list[str]) -> str:
    """色の語（修飾語ごと）を印に置き換える。name_only なら商品名でも使ってよい表記だけ。"""
    for _w, _fam, in_name, pat in load_colors().entries:
        if name_only and not in_name:
            continue
        while m := pat.search(text):
            start, end = m.start(), m.end()
            if pre := re.search(_COLOR_MOD + r"[\s\-]*$", text[:start]):
                start = pre.start()
            if name_only and (code := re.match(r"\s*\([A-Z0-9]{1,3}\)", text[end:])):
                end += code.end()  # 「Khaki(KK)」の色コード
            found.append(re.sub(r"\s+", "", text[start:end]))
            text = text[:start] + _MARK + text[end:]
    return text


def _only_colors(text: str, found: list[str]) -> bool:
    """カッコ・区切りの中身が色（と修飾語・区切り記号）だけなら True（色を found に足す）。"""
    f: list[str] = []
    rest = _strip_colors(text, name_only=False, found=f).replace(_MARK, "")
    if f and not _COLOR_REST_RE.sub("", rest.replace("COLOR", "").replace("カラー", "")):
        found.append(re.sub(r"\s+", "", text))
        return True
    return False


def color_variant_key(name: str | None) -> tuple[str, frozenset[str]] | None:
    """色違いの比較用キー: (色の位置を印にした商品名, 色の表記)。商品名に色がなければ None。

    - カッコ（[BLACK]・(NAVY)）や区切り（| BLACK・/ KHAKI）の中が色だけなら、その区間を色とみなす
      （ここでは「SAND」「STONE」など色だと分かっている文字列用の表記も使う）
    - 残りの商品名の中では、商品名でも使ってよい表記（words）だけを色とみなす
    - 「BLACK LABEL」などの色ではない語句は先に除く。数字を含む【】（【JP73102】）は残す
    """
    cd = load_colors()
    t = unicodedata.normalize("NFKC", name or "").upper()
    for phrase in cd.ignore:
        t = t.replace(phrase, " ")
    found: list[str] = []

    def seg(m: re.Match[str]) -> str:
        inner = next(g for g in m.groups() if g is not None)
        return f" {_MARK} " if _only_colors(inner, found) else m.group(0)

    t = _COLOR_SEG_RE.sub(seg, t)
    parts = _COLOR_SEP_RE.split(t)
    t = " ".join([parts[0], *(f" {_MARK} " if _only_colors(p, found) else p for p in parts[1:])])
    t = _strip_colors(t, name_only=True, found=found)
    if not found:
        return None
    t = re.sub(r"【[^】0-9]*】|★|☆|◆|■", " ", t)
    t = _NOISE_RE.sub(" ", t)
    t = re.sub(r"[^0-9A-Z぀-ヿ一-鿿" + _MARK + "]", "", t)
    return re.sub(_MARK + "+", _MARK, t), frozenset(found)


# 型番の欄に入っているが型番ではない値（「Cotton100％」→ COTTON100）
_MATERIAL_MODEL_RE = re.compile(r"^(?:COTTON|WOOL|LINEN|NYLON|POLYESTER|SILK|HEMP|CASHMERE)\d+$")
_WORD_SPLIT_RE = re.compile(r"[^0-9A-Z぀-ヿ一-鿿.']+")


def _variant_words(name: str | None, model: str, brand_words: Iterable[str]) -> frozenset[str]:
    """同じ型番の出品の商品名を、型番・ブランド名・店の飾り（【P10倍】等）を除いた語の集まりにする。"""
    t = unicodedata.normalize("NFKC", name or "").upper()
    t = re.sub(r"【[^】]*】|＼[^／]*／|\\[^/]*/|★|☆|◆|■", " ", t)
    t = _NOISE_RE.sub(" ", t)
    # L/S・S/S・N/S は1語にする（袖丈の違いを見落とさない）
    t = re.sub(r"\b([LSN])/S\b", r" \1SLEEVE ", t)
    for raw in _TOKEN_RE.findall(t):
        if re.sub(r"[^0-9A-Z]", "", raw) == model:
            t = t.replace(raw, " ")
    # ブランド名は登録上スペースを詰めた形（FICTIONWORKS）なので、間の空白・記号を許して除く
    for w in sorted(brand_words, key=len, reverse=True):
        if core := re.sub(r"[^0-9A-Z぀-ヿ一-鿿]", "", w):
            t = re.sub(r"[\s\-.'’]*".join(map(re.escape, core)), " ", t)
    return frozenset(w.strip(".'") for w in _WORD_SPLIT_RE.split(t) if w.strip(".'"))


_WOMEN_RE = re.compile(r"WOMEN|WOMAN|W'S|W’S|WMNS|レディース|ウィメンズ", flags=re.IGNORECASE)
_MEN_RE = re.compile(r"(?<![A-Z])MEN(?:'S)?(?![A-Z])|メンズ", flags=re.IGNORECASE)


def gender_mark(name: str | None) -> str | None:
    """商品名のメンズ／レディースの印（両方・どちらもなければ None）。"""
    t = unicodedata.normalize("NFKC", name or "")
    w, m = bool(_WOMEN_RE.search(t)), bool(_MEN_RE.search(t))
    return "w" if w and not m else "m" if m and not w else None


def _models_conflict(x: Item, y: Item) -> bool:
    """型番が両方あって明確に違う（色コード等の4文字以内の付け足しは同じとみなす）。商品名から補った型番も使う。"""
    mx = norm_model(x.model_number) if x.model_number else None
    my = norm_model(y.model_number) if y.model_number else None
    if not (mx and my) or mx == my:
        return False
    short, long_ = sorted((mx, my), key=len)
    return not (long_.startswith(short) and len(long_) - len(short) <= 4)


# 違えば色違いではない語: 柄・袖丈・丈
_PATTERN_RE = re.compile(
    r"柄|ストライプ|STRIPE|CHECK|チェック|PRINT|プリント|BORDER|ボーダー|PLAID|"
    r"SLEEVE|半袖|長袖|丈|LONG|SHORT|ロング|ショート"
)


def _differs_only_by_color(a: frozenset[str], b: frozenset[str]) -> bool:
    """商品名の違いが色だけか。違う語に辞書の色があり、色以外に残る語は片側1語まで
    （「Steel Gray」の STEEL、「Oatmeal」のような辞書にない色名を1語だけ許す）。
    数字・別注・柄の語が違うもの（L/S と S/S、千鳥柄）は色違いとみなさない。"""
    da, db = a - b, b - a
    if not (da or db):  # 共通の語がなくてもよい（「UNDERCOVER UP2F9901 BLK」: 型番が共通）
        return False
    diff = da | db
    if any(re.search(r"\d", w) or _SPECIAL_RE.search(w) or _PATTERN_RE.search(w) for w in diff):
        return False
    if any(len(w) == 1 for w in diff):  # 「グレー K」と「グレー Q」のような仕様の記号
        return False
    if any(_WOMEN_RE.search(w) or _MEN_RE.search(w) for w in diff):  # 片方だけ W's 等
        return False
    found: list[str] = []
    rest = []
    for side in (da, db):
        left = _strip_colors(" ".join(sorted(side)), name_only=False, found=found)
        rest.append([w for w in _COLOR_REST_RE.split(left.replace(_MARK, " ")) if w.strip()])
    return bool(found) and all(len(r) <= 1 for r in rest)


def field_model(item: Item) -> str | None:
    """型番の欄の値（比較用キー）。商品名から補ったもの・店のシステム番号は使わない。"""
    if item.model_source == "name" or not item.model_number:
        return None
    pat = UNRELIABLE_MODEL.get(item.shop or "")
    if pat and pat.match(unicodedata.normalize("NFKC", item.model_number).strip()):
        return None
    return norm_model(item.model_number)


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


class _UnionFind:
    """「別の商品」と判断された組（different）が同じグループに入る結合はしない。

    A=B（JAN一致）, B=C（型番一致）でも A≠C と判断されていれば、A と C は推移的にもまとめない。
    """

    def __init__(self, keys: Iterable[str], different: Iterable[tuple[str, str]] = ()):
        self.parent = {k: k for k in keys}
        self.members: dict[str, set[str]] = {k: {k} for k in self.parent}
        self.apart: dict[str, set[str]] = defaultdict(set)
        for a, b in different:
            if a in self.parent and b in self.parent:
                self.apart[a].add(b)
                self.apart[b].add(a)

    def find(self, k: str) -> str:
        while self.parent[k] != k:
            self.parent[k] = self.parent[self.parent[k]]
            k = self.parent[k]
        return k

    def union(self, a: str, b: str) -> bool:
        """まとめられたら True。different の組をまたぐなら何もしないで False。"""
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        small, big = sorted((self.members[ra], self.members[rb]), key=len)
        if any(self.apart.get(x, set()) & big for x in small):
            return False
        keep, drop = min(ra, rb), max(ra, rb)
        self.parent[drop] = keep
        self.members[keep] |= self.members.pop(drop)
        return True


def _specific_tokens(
    items: list[Item], brand_of: dict[str, str | None], resolver: BrandResolver
) -> dict[str, frozenset[str]]:
    """商品ごとの、型番として使える商品名の語。

    同じブランドの MAX_TOKEN_ITEMS 件より多くの商品名に出る語（シリーズ名）、
    MAX_TOKEN_BRANDS 以上のブランドに出る語（一般語）、ブランド名を含む語は除く。
    """
    raw = {it.key: name_model_tokens(it.product_name) for it in items}
    per_brand: Counter[tuple[str | None, str]] = Counter()
    brands_of: dict[str, set[str | None]] = defaultdict(set)
    for it in items:
        for t in raw[it.key]:
            per_brand[(brand_of[it.key], t)] += 1
            brands_of[t].add(brand_of[it.key])
    brand_words: dict[str, set[str]] = defaultdict(set)
    for w, canon in resolver.by_name.items():
        if len(w) >= 2:
            brand_words[canon].add(re.sub(r"[^0-9A-Z]", "", w.upper()))
    out = {}
    for it in items:
        b = brand_of[it.key]
        bw = brand_words.get(b or "", set())
        out[it.key] = frozenset(
            t
            for t in raw[it.key]
            if per_brand[(b, t)] <= MAX_TOKEN_ITEMS
            and len(brands_of[t]) < MAX_TOKEN_BRANDS
            and not any(t in w for w in bw if w)
        )
    return out


def _pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


def build_groups(
    items: list[Item],
    resolver: BrandResolver,
    decisions: dict[tuple[str, str], str] | None = None,
) -> Result:
    """items をグループにまとめる。decisions: {(a, b): "same" | "different"}（a < b）。"""
    decisions = decisions or {}
    by_key = {it.key: it for it in items}
    uf = _UnionFind(by_key, (pair for pair, d in decisions.items() if d == "different"))
    method: dict[str, str] = {}  # メンバー → まとめた理由（強い順に上書きしない）
    auto_key: dict[str, str] = {}  # メンバー → グループキーの候補
    brand_of = {it.key: resolver.resolve(it) for it in items}

    def link(keys: list[str], how: str, gkey: str) -> None:
        if len(keys) < 2:
            return
        for k in keys[1:]:
            if uf.union(keys[0], k):
                for m in (keys[0], k):
                    method.setdefault(m, how)
                    auto_key.setdefault(m, gkey)

    # 1. JAN 一致（新品・中古は分ける）
    by_jan: dict[tuple[str, str], list[str]] = defaultdict(list)
    for it in items:
        if j := norm_jan(it.jan_code):
            by_jan[(j, it.condition or "")].append(it.key)
    for (j, cond), keys in by_jan.items():
        link(sorted(keys), "jan", f"jan:{j}" + (":used" if cond == "used" else ""))

    # 2. 同じブランド・同じ状態で型番一致
    by_model: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    fmodel = {it.key: field_model(it) for it in items}
    for it in items:
        b, m = brand_of[it.key], fmodel[it.key]
        # 商品名から補った型番はシリーズ名のことがあるので、ここでは使わない（下の2b.・4.で判定）
        if b and m:
            by_model[(b, m, it.condition or "")].append(it.key)
    for (b, m, cond), keys in by_model.items():
        link(sorted(keys), "model", f"model:{b}:{m}" + (":used" if cond == "used" else ""))

    # 2b. 商品名の型番語（一般語・頻出語を除く）が、同じブランドの別商品の型番の欄と一致
    tokens = _specific_tokens(items, brand_of, resolver)
    for it in items:
        b, cond = brand_of[it.key], it.condition or ""
        if not b:
            continue
        found = {t for t in tokens[it.key] if len(t) >= MIN_NAME_MODEL_LEN}
        # 商品名に型番らしき語が2つ以上あるもの（「ジャケット＆パンツ [BJ-1 / BP-1]」のセット出品、
        # 「BJ-50026 とセットアップ」等）はまとめない。自分の型番の欄と同じ語も数に入れる
        if len(found) != 1:
            continue
        t = next(iter(found))
        if t == fmodel[it.key] or (b, t, cond) not in by_model:
            continue
        own = norm_model(it.model_number) if it.model_source == "name" else None
        if own and own != t:  # 商品名から補った型番が別の値
            continue
        keys = sorted(by_model[(b, t, cond)])
        link([keys[0], it.key], "model", f"model:{b}:{t}" + (":used" if cond == "used" else ""))

    # 3. 判断記録で「同じ」
    for (a, b), d in decisions.items():
        if d == "same" and a in by_key and b in by_key and uf.union(a, b):
            for k in (a, b):
                method.setdefault(k, "decision")

    # 4. 候補（別グループどうし・同じブランド・同じ状態）
    candidates: dict[tuple[str, str], Candidate] = {}

    def offer(a: str, b: str, score: float, reason: str) -> None:
        ra, rb = uf.find(a), uf.find(b)
        if ra == rb or decisions.get(_pair(a, b)) == "different":
            return
        gp = _pair(ra, rb)
        cur = candidates.get(gp)
        if cur is None or score > cur.score:
            pa, pb = _pair(a, b)
            candidates[gp] = Candidate(pa, pb, round(score, 3), reason)

    # 3b. 色違い（色の語を除いた商品名が同じ・同じブランド・新品どうし・同じカテゴリ・同じ価格）
    by_color: dict[tuple[str, str, str], list[tuple[Item, frozenset[str]]]] = defaultdict(list)
    brand_words_of: dict[str, list[str]] = defaultdict(list)
    for w, canon in resolver.by_name.items():
        if len(w) >= 2:
            brand_words_of[canon].append(w.upper())
    for it in items:
        b = brand_of[it.key]
        if not b or b.startswith("other:") or it.condition == "used":
            continue  # 中古は「スウェット/XS/コットン/ブラック」のような一般的な商品名が多い
        if (cv := color_variant_key(it.product_name)) is None:
            continue
        # ブランド名は除いて比べる（別の店で「Graphpaper / 」「AURALEE men's / 」が付く・付かない）
        key = cv[0]
        for w in sorted(brand_words_of[b], key=len, reverse=True):
            key = key.replace(re.sub(r"[^0-9A-Z぀-ヿ一-鿿]", "", w), "")
        key = re.sub(_MARK + "+", _MARK, key).strip(_MARK)
        if len(key.replace(_MARK, "")) >= MIN_COLOR_VARIANT_LEN:
            by_color[(b, it.condition or "", key)].append((it, cv[1]))
    for vs in by_color.values():
        for i, (x, cx) in enumerate(vs):
            for y, cy in vs[i + 1 :]:
                if cx == cy and x.shop == y.shop:
                    continue  # 同じ店・同じ色・同じ名前は別の商品（柄違い等）のことがある
                if (
                    x.category
                    and y.category
                    and x.category != y.category
                    and not {x.category, y.category} & WILDCARD_CATEGORIES
                ):
                    continue
                if _models_conflict(x, y):
                    continue  # 型番が明確に違う（商品名から補った型番も見る: 年度違いの品番）
                gx, gy = gender_mark(x.product_name), gender_mark(y.product_name)
                if gx and gy and gx != gy:
                    continue  # メンズとレディース
                if decisions.get(_pair(x.key, y.key)) == "different":
                    continue
                if not (x.price and y.price):
                    continue
                # 価格が少し違う色違いもまとめる（2026-12-11 ユーザー決定: セール等の差は
                # 1ページで価格を並べて見せる）。差が大きすぎるもの（PRICE_RATIO 未満）は結ばない
                if min(x.price, y.price) / max(x.price, y.price) >= PRICE_RATIO:
                    link([x.key, y.key], "color_variant", f"item:{min(x.key, y.key)}")

    # 3c. 同じ店・同じ型番（商品名から補った型番も使う）で、商品名の違いが色の語だけ
    # （「… Steel Gray【ZZ-0802】」と「… Black【ZZ-0802】」、「UP2F9901 BLK」と「… N.GRY」）。
    # 店が色ごとに出品を分けているもの。違う語に辞書の色が1つもない組（プリント名違い等）は結ばない
    by_shop_model: dict[tuple[str, str, str, str], list[Item]] = defaultdict(list)
    for it in items:
        b = brand_of[it.key]
        if not b or b.startswith("other:") or it.condition == "used" or not it.shop:
            continue
        m = (norm_model(it.model_number) if it.model_number else None) or ""
        # 数字3つ以上の型番だけ（「2PLEATS」「FLP26」のような品名・シリーズの語は使わない）
        if len(m) < 5 or len(re.findall(r"\d", m)) < 3 or _MATERIAL_MODEL_RE.match(m):
            continue
        by_shop_model[(b, it.shop, m, it.condition or "")].append(it)
    for (b, _shop, m, _c), vs in by_shop_model.items():
        if len(vs) < 2 or len(vs) > MAX_SHOP_MODEL_VARIANTS:
            continue
        words = {it.key: _variant_words(it.product_name, m, brand_words_of[b]) for it in vs}
        for i, x in enumerate(vs):
            for y in vs[i + 1 :]:
                if uf.find(x.key) == uf.find(y.key):
                    continue
                if not (x.price and y.price) or (
                    min(x.price, y.price) / max(x.price, y.price) < PRICE_RATIO
                ):
                    continue
                if (
                    x.category
                    and y.category
                    and x.category != y.category
                    and not {x.category, y.category} & WILDCARD_CATEGORIES
                ):
                    continue
                gx, gy = gender_mark(x.product_name), gender_mark(y.product_name)
                if (gx and gy and gx != gy) or decisions.get(_pair(x.key, y.key)) == "different":
                    continue
                if _differs_only_by_color(words[x.key], words[y.key]):
                    link([x.key, y.key], "color_variant", f"item:{min(x.key, y.key)}")

    # 3d. 同じ店・同じブランド・同じ商品名・同じ価格で、色の系統だけが違う出品（店が色ごとに
    # 商品を分け、色は商品名でなくバリエーションにだけ書いている: 「Rip Stop Pants」の黒と茶）。
    # 出品どうしの色の系統が1つずつで全部違うときだけ（同じ色が2つあれば柄違い等の別商品の疑い）
    by_shop_name: dict[tuple[str, str, str, int, str], list[Item]] = defaultdict(list)
    for it in items:
        b = brand_of[it.key]
        if not b or b.startswith("other:") or it.condition == "used" or not it.shop:
            continue
        if not it.price or len(it.color_families) != 1:
            continue
        if re.sub(r"[^0-9A-Z]", "", b.upper()) in _NOT_A_BRAND:
            continue
        n = re.sub(
            r"[^0-9A-Z぀-ヿ一-鿿]", "", unicodedata.normalize("NFKC", it.product_name or "").upper()
        )
        if len(n) >= MIN_SAME_NAME_LEN:
            by_shop_name[(b, it.shop, n, it.price, it.condition or "")].append(it)
    for vs in by_shop_name.values():
        if not 2 <= len(vs) <= MAX_SHOP_MODEL_VARIANTS:
            continue
        if len({it.color_families for it in vs}) != len(vs):
            continue
        cats = {it.category for it in vs if it.category} - WILDCARD_CATEGORIES
        if len(cats) > 1:
            continue
        keep = [vs[0]]
        for y in vs[1:]:
            if any(
                decisions.get(_pair(x.key, y.key)) == "different" or _models_conflict(x, y)
                for x in keep
            ):
                continue
            keep.append(y)
        link([it.key for it in keep], "color_variant", f"item:{min(it.key for it in keep)}")

    by_brand: dict[tuple[str, str], list[Item]] = defaultdict(list)
    for it in items:
        b = brand_of[it.key]
        if b and not b.startswith("other:"):
            by_brand[(b, it.condition or "")].append(it)
    for (b, _cond), group_items in by_brand.items():
        words = [w for w, c in resolver.by_name.items() if c == b and len(w) >= 2]
        grams = {it.key: _name_grams(it.product_name, words) for it in group_items}
        models = {it.key: fmodel[it.key] for it in group_items}
        toks = {it.key: tokens[it.key] | ({models[it.key]} - {None}) for it in group_items}
        long_toks = {k: {t for t in v if len(t) >= MIN_NAME_MODEL_LEN} for k, v in toks.items()}
        special = {it.key: bool(_SPECIAL_RE.search(it.product_name or "")) for it in group_items}
        n = len(group_items)
        if n * (n - 1) // 2 > MAX_PAIRS_PER_BRAND:
            continue
        for i in range(n):
            x = group_items[i]
            for j in range(i + 1, n):
                y = group_items[j]
                mx, my = models[x.key], models[y.key]
                # 型番の頭が一致（片方に色コード等が付いている）
                if mx and my and mx != my and len(min(mx, my, key=len)) >= 6:
                    short, long_ = sorted((mx, my), key=len)
                    if long_.startswith(short) and len(long_) - len(short) <= 4:
                        offer(x.key, y.key, 0.9, f"model_prefix:{short}/{long_}")
                        continue
                if mx and my and mx != my:
                    continue  # 型番が両方あって違う → 別の商品
                if (
                    x.category
                    and y.category
                    and x.category != y.category
                    and not {x.category, y.category} & WILDCARD_CATEGORIES
                ):
                    continue
                if (
                    x.price
                    and y.price
                    and min(x.price, y.price) / max(x.price, y.price) < PRICE_RATIO
                ):
                    continue
                s = _jaccard(grams[x.key], grams[y.key])
                other_shop = x.shop != y.shop
                shared = toks[x.key] & toks[y.key]
                if shared:
                    tok = max(shared, key=len)
                    # 両方の商品名にある型番らしき語（6文字以上）がこの1語だけなら、言い回しが
                    # 違っても同じ商品（「01-6144-81」「FN-THCL-202」等）。
                    # 2語以上はセット等のため除く
                    only = (
                        len(tok) >= MIN_NAME_MODEL_LEN
                        and long_toks[x.key] == {tok}
                        and long_toks[y.key] == {tok}
                        and special[x.key] == special[y.key]
                    )
                    if other_shop and (s >= AUTO_NAME_SIMILARITY or only):
                        if decisions.get(_pair(x.key, y.key)) != "different":
                            link([x.key, y.key], "name_model", f"item:{min(x.key, y.key)}")
                        continue
                    if other_shop:  # 同じ店で型番が共通なのはロット違い・プリント違いが多い
                        offer(x.key, y.key, max(s, 0.8), f"name_model:{tok}")
                elif other_shop and s >= NAME_SIMILARITY:
                    offer(x.key, y.key, s, "name_similar")

    # 後から自動でまとまった組は候補から外す（グループの組ごとに最高スコアの1組だけ残す）
    final: dict[tuple[str, str], Candidate] = {}
    for c in candidates.values():
        gp = _pair(uf.find(c.a), uf.find(c.b))
        if gp[0] != gp[1] and (gp not in final or c.score > final[gp].score):
            final[gp] = c
    candidates = final

    # グループを組み立てる
    members: dict[str, list[str]] = defaultdict(list)
    for k in by_key:
        members[uf.find(k)].append(k)
    groups: list[Group] = []
    used_keys: set[str] = set()
    for keys in sorted(members.values(), key=min):
        keys.sort()
        if len(keys) == 1:
            k = keys[0]
            groups.append(Group(key=f"item:{k}", method="single", members=keys))
            continue
        gkeys = sorted({auto_key[k] for k in keys if k in auto_key})
        jan = [g for g in gkeys if g.startswith("jan:")]
        model = [g for g in gkeys if g.startswith("model:")]
        # different で分かれた2つのグループが同じ JAN・型番のキーを取り合わないようにする
        gkey = next((g for g in jan + model if g not in used_keys), f"item:{keys[0]}")
        used_keys.add(gkey)
        how = "jan" if jan else "model" if model else None
        if how is None:
            how = next(
                (
                    m
                    for m in ("name_model", "color_variant")
                    if any(method.get(k) == m for k in keys)
                ),
                "decision",
            )
        if any(method.get(k) == "decision" for k in keys) and (jan or model):
            how = f"{how}+decision"
        groups.append(Group(key=gkey, method=how, members=keys))
    return Result(groups=groups, candidates=sorted(candidates.values(), key=lambda c: -c.score))
