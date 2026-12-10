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

from app.masters import NO_BRAND, NameMatcher, brand_key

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
        # 商品名から探すときは長い名前から（「STEIN」より「SSSTEIN」を優先）。短い名前は単語単位
        self.matcher = NameMatcher(
            {
                a: brand_key(b["name"])
                for b in brands
                for a in [b["name"], *(b.get("aliases") or [])]
                if a
            }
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
    r"メンズ|レディース|ユニセックス|men'?s|women'?s|unisex|20\d\d|[0-9]{2}(?:ss|aw|fw)",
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
            how = "name_model" if any(method.get(k) == "name_model" for k in keys) else "decision"
        if any(method.get(k) == "decision" for k in keys) and (jan or model):
            how = f"{how}+decision"
        groups.append(Group(key=gkey, method=how, members=keys))
    return Result(groups=groups, candidates=sorted(candidates.values(), key=lambda c: -c.score))
