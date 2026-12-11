"""独自カテゴリマスタ（config/category_master.yaml）と、取得データ → 独自カテゴリの変換。

取得元のカテゴリ体系には依存しない。取得元のカテゴリ名・商品名は「判断材料」として使うだけ。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.models.product import CategoryAssignment, Gender

MASTER_FILE = Path(__file__).resolve().parent.parent / "config" / "category_master.yaml"
# 単独では意味が曖昧なカテゴリ名。親カテゴリ名と連結して照合する
GENERIC_NAMES = {"トップス", "パンツ", "上下セット", "その他"}
FALLBACK_ID = "other"


def norm(text: str | None) -> str:
    return unicodedata.normalize("NFKC", text or "").lower()


@dataclass(frozen=True)
class LengthRule:
    """実寸（股下）で丈のカテゴリを決める（例: パンツで股下 30cm 以下 → ショーツ）。"""

    category: str
    within: str
    max_inseam_cm: float
    exclude_keywords: tuple[str, ...] = ()


@dataclass
class Node:
    id: str
    name: str
    parent: str | None
    sort: int
    children: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class GenreRule:
    category: str
    patterns: tuple[str, ...]
    ignore: tuple[str, ...] = ()  # name_fallback: 先に商品名から消す語


@dataclass(frozen=True)
class PatternRule:
    """正規表現で決めるルール（取得元にカテゴリがない商品用。no_genre）。"""

    category: str
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class MoveRule:
    """主カテゴリが from_ のとき、商品名の語で別のカテゴリに移す（move_rules）。"""

    category: str
    from_: tuple[str, ...]
    pattern: re.Pattern[str]
    ignore: re.Pattern[str] | None = None  # 先に商品名から消す語（襟だけ革・シルクスエードなど）

    def hit(self, name: str) -> str | None:
        if self.ignore is not None:
            name = self.ignore.sub(" ", name)
        m = self.pattern.search(name)
        return m.group(0).strip() if m else None


# 説明文のタグの並び: カンマで区切られた、性別の語だけの項目（「, WOMENS,」「メンズ, MENS,」）
_TAG_STRIP = re.compile(r"<[^>]+>|\n")
_DESC_GENDER_TAG = re.compile(
    r"(?:^|,)\s*((?:wo)?mens|(?:wo)?men's|unisex|メンズ|レディース|ウィメンズ)\s*(?=,)",
    re.IGNORECASE,
)


def _word_re(words: list[str]) -> str:
    """英字で始まる語は前後が英数字でないときだけ当たるようにする（CAP が CAPE に当たらない）。"""
    return "|".join(
        f"(?<![a-z0-9])(?:{w})(?![a-z0-9])" if w[:1].isascii() else f"(?:{w})"
        for w in (norm(x) for x in words)
    )


# 説明文: 行頭（または改行・句点の後）から60字以内で、行末がアイテム名で終わる文
DESC_LINE = r"(?:^|<br\s*/?>|。)[^<。]{{0,60}}?(?:{})(?:です|となります|になります)?\s*(?:<br|。|$)"


@dataclass(frozen=True)
class KeywordRule:
    category: str
    within: str
    keywords: tuple[str, ...]
    refine_only: bool = False
    ignore: tuple[str, ...] = ()  # 先に商品名から消す語（sweat の規則で SWEATER を消す）
    replaces: tuple[str, ...] = ()  # 当たったら主カテゴリにし、このカテゴリは外す（hoodie → sweat）

    def hit(self, name: str) -> str | None:
        for w in self.ignore:
            name = name.replace(w, " ")
        return next((k for k in self.keywords if k in name), None)


@dataclass
class Classification:
    primary: CategoryAssignment
    ids: list[str]
    gender: Gender | None
    gender_source: str | None = None  # 補ったときの根拠（gender_fallback）


def genre_match_strings(names_leaf_to_root: list[str]) -> list[str]:
    """[葉, 親, 祖父, …] → 照合用文字列。汎用名は親名と連結する。"""
    out = []
    for i, name in enumerate(names_leaf_to_root):
        parent = names_leaf_to_root[i + 1] if i + 1 < len(names_leaf_to_root) else ""
        out.append(f"{parent} {name}" if name in GENERIC_NAMES and parent else name)
    return out


class CategoryMaster:
    def __init__(self, doc: dict[str, Any]) -> None:
        self.version = doc.get("version", 1)
        self.nodes: dict[str, Node] = {}
        self.roots: list[str] = []
        sort = 0

        def add(d: dict[str, Any], parent: str | None) -> None:
            nonlocal sort
            sort += 1
            cid = str(d["id"])
            if cid in self.nodes:
                raise ValueError(f"duplicate category id: {cid}")
            self.nodes[cid] = Node(cid, d["name"], parent, sort)
            if parent:
                self.nodes[parent].children.append(cid)
            else:
                self.roots.append(cid)
            for c in d.get("children", []):
                add(c, cid)

        for d in doc["categories"]:
            add(d, None)
        if FALLBACK_ID not in self.nodes:
            raise ValueError(f"category '{FALLBACK_ID}' is required")

        self.exclude_genre = tuple(norm(p) for p in doc.get("exclude_genre", []))
        self.genre_rules = [
            GenreRule(r["category"], tuple(norm(p) for p in r["genre"]))
            for r in doc.get("genre_rules", [])
        ]
        self.keyword_rules = [
            KeywordRule(
                r["category"],
                r["within"],
                tuple(norm(k) for k in r["keywords"]),
                bool(r.get("refine_only", False)),
                tuple(norm(k) for k in r.get("ignore", [])),
                tuple(r.get("replaces", [])),
            )
            for r in doc.get("keyword_rules", [])
        ]
        nf = doc.get("name_fallback") or {}
        self.name_fallback_genres = tuple(norm(p) for p in nf.get("genres", []))
        self.name_fallback_rules = [
            GenreRule(
                r["category"],
                tuple(norm(k) for k in r["keywords"]),
                tuple(norm(k) for k in r.get("ignore", [])),
            )
            for r in nf.get("rules", [])
        ]
        self.name_overrides = [
            PatternRule(r["category"], re.compile(_word_re(r["words"])))
            for r in doc.get("name_overrides", [])
        ]
        ng = doc.get("no_genre") or {}
        self.no_genre_non_wear = re.compile(_word_re(ng.get("non_wear") or ["(?!)"]))
        kids = doc.get("kids") or {}
        self.kids_re = re.compile(_word_re(kids.get("words") or ["(?!)"]))
        self.kids_ignore = [norm(w) for w in kids.get("ignore") or []]
        self.no_genre_name_rules = [
            PatternRule(r["category"], re.compile(_word_re(r["words"])))
            for r in ng.get("name_rules", [])
        ]
        self.no_genre_desc_rules = [
            PatternRule(r["category"], re.compile(DESC_LINE.format(_word_re(r["words"]))))
            for r in ng.get("description_rules", [])
        ]
        self.move_rules = [
            MoveRule(
                r["category"],
                tuple(r["from"]),
                re.compile(_word_re(r["words"])),
                re.compile(_word_re(r["ignore"])) if r.get("ignore") else None,
            )
            for r in doc.get("move_rules", [])
        ]
        for r in [
            *self.move_rules,
            *self.genre_rules,
            *self.keyword_rules,
            *self.name_fallback_rules,
            *self.no_genre_name_rules,
            *self.no_genre_desc_rules,
            *self.name_overrides,
        ]:
            if r.category not in self.nodes:
                raise ValueError(f"rule refers to unknown category: {r.category}")
        for r in self.keyword_rules:
            if r.within not in self.nodes or self.group(r.category) != r.within:
                raise ValueError(f"keyword rule {r.category} is not inside group {r.within}")

        # 服を作らないブランド（靴・革小物だけ）: 服のカテゴリになったら決めたカテゴリにする
        self.brand_rules = [
            (frozenset(norm(b).strip() for b in r["brands"]), r["category"])
            for r in doc.get("brand_rules", [])
        ]
        for _, cat in self.brand_rules:
            if cat not in self.nodes:
                raise ValueError(f"brand rule refers to unknown category: {cat}")
        self.length_rules = [
            LengthRule(
                r["category"],
                r["within"],
                float(r["max_inseam_cm"]),
                tuple(norm(k) for k in r.get("exclude_keywords", [])),
            )
            for r in doc.get("length_rules", [])
        ]
        for r in self.length_rules:
            if r.category not in self.nodes or self.group(r.category) != r.within:
                raise ValueError(f"length rule {r.category} is not inside group {r.within}")

        g = doc.get("gender_rules", {})
        self.unisex_keywords = tuple(norm(k) for k in g.get("unisex_keywords", []))
        self.men_prefix = tuple(norm(k) for k in g.get("men_genre_prefix", []))
        self.women_prefix = tuple(norm(k) for k in g.get("women_genre_prefix", []))
        self.men_ids = {int(i) for i in g.get("men_genre_ids", [])}
        self.women_ids = {int(i) for i in g.get("women_genre_ids", [])}
        # 取得元に性別がないときだけ補う（2026-12-11 ユーザー判断。書いてあることだけを読む）
        fb = g.get("fallback") or {}
        self.gender_women_categories = tuple(fb.get("women_categories", []))
        for cid in self.gender_women_categories:
            if cid not in self.nodes:
                raise ValueError(f"gender fallback category {cid} is not in categories")
        self.gender_women_re = re.compile(_word_re(fb.get("women_words") or ["(?!)"]))
        self.gender_men_re = re.compile(_word_re(fb.get("men_words") or ["(?!)"]))

    # ------------------------------------------------------------ 階層
    def path(self, cid: str) -> list[str]:
        names = []
        cur: str | None = cid
        while cur:
            names.append(self.nodes[cur].name)
            cur = self.nodes[cur].parent
        return list(reversed(names))

    def ancestors_and_self(self, cid: str) -> list[str]:
        out = []
        cur: str | None = cid
        while cur:
            out.append(cur)
            cur = self.nodes[cur].parent
        return out

    def group(self, cid: str) -> str:
        return self.ancestors_and_self(cid)[-1]

    def subtree(self, cid: str) -> set[str]:
        ids = {cid}
        for c in self.nodes[cid].children:
            ids |= self.subtree(c)
        return ids

    def is_generic(self, cid: str) -> bool:
        return self.nodes[cid].parent is None or cid.endswith("_other")

    def tree(self) -> list[dict[str, Any]]:
        def conv(cid: str) -> dict[str, Any]:
            n = self.nodes[cid]
            return {"id": n.id, "name": n.name, "children": [conv(c) for c in n.children]}

        return [conv(r) for r in self.roots]

    # ------------------------------------------------------------ 変換
    def match_genre(self, names_leaf_to_root: list[str]) -> tuple[str, str] | None:
        """(独自カテゴリID, 一致した取得元カテゴリ名)"""
        for raw in names_leaf_to_root:
            if any(p in norm(raw) for p in self.exclude_genre):
                return FALLBACK_ID, raw
        for raw, text in zip(
            names_leaf_to_root, genre_match_strings(names_leaf_to_root), strict=True
        ):
            t = norm(text)
            for rule in self.genre_rules:
                if any(p in t for p in rule.patterns):
                    return rule.category, raw
        return None

    def classify(
        self,
        *,
        genre_names_leaf_to_root: list[str],
        genre_ids: list[int],
        product_name: str | None,
        brand_names: list[str] | None = None,
        description: str | None = None,
        shop_category: str | None = None,
    ) -> Classification:
        name = norm(product_name)
        for b in brand_names or []:
            if b and norm(b).strip():
                # 「BRAND（読み）」の読み部分もまとめて除く
                name = re.sub(re.escape(norm(b)) + r"\s*(\([^)]*\))?", " ", name)
        genre = self.match_genre(genre_names_leaf_to_root)
        no_genre = None
        # 商品名がはっきり小物を指すなら、取得元のカテゴリより優先する（name_overrides）
        for rule in self.name_overrides:
            if m := rule.pattern.search(name):
                no_genre = (rule.category, f"name_override:{m.group(0).strip()}")
                genre = (rule.category, "")
                break
        if genre is None and not any(g and g.strip() for g in genre_names_leaf_to_root):
            no_genre = self._no_genre(name, description)
            genre = (no_genre[0], "") if no_genre else None
        if genre is None:
            primary_id, matched_by = self._name_fallback(genre_names_leaf_to_root, name)
            keyword_ids: list[tuple[str, str]] = []
        else:
            primary_id, raw = genre
            matched_by = no_genre[1] if no_genre else f"genre:{raw}"
            group = self.group(primary_id)
            keyword_ids = []
            generic = self.is_generic(primary_id)
            for rule in self.keyword_rules:
                if rule.within != group or (rule.refine_only and not generic):
                    continue
                hit = rule.hit(name)
                if hit and rule.category not in (c for c, _ in keyword_ids):
                    keyword_ids.append((rule.category, hit))
            if keyword_ids and generic:
                primary_id, kw = keyword_ids[0]
                matched_by = f"name_keyword:{kw} (genre:{raw})"
            # 「スウェット」の取得元カテゴリでも、商品名が HOODIE ならパーカーにする（replaces）
            rules = {r.category: r for r in self.keyword_rules}
            for cid, kw in keyword_ids:
                if primary_id in rules[cid].replaces:
                    primary_id = cid
                    matched_by = f"name_keyword:{kw} (genre:{raw})"
                    break

        # 主カテゴリが決まったあと、商品名で別のカテゴリに移す（ジャケット → レザーなど）。
        # 移したら元のカテゴリには入れない（2026-12-11 ユーザー決定）
        moved_from: tuple[str, ...] = ()
        for mr in self.move_rules:
            if primary_id in mr.from_ and (kw := mr.hit(name)):
                moved_from = mr.from_
                primary_id = mr.category
                matched_by = f"{matched_by} → name_move:{kw}"
                break

        ids: list[str] = []
        keep_genre = genre is not None and not (
            genre[0] != primary_id and self.is_generic(genre[0])
        )
        for cid in [primary_id, *(c for c, _ in keyword_ids)] + ([genre[0]] if keep_genre else []):
            if cid in moved_from:
                continue
            for a in self.ancestors_and_self(cid):
                if a not in ids:
                    ids.append(a)
        if primary_id in {r.category for r in self.keyword_rules}:
            drop = next(r for r in self.keyword_rules if r.category == primary_id).replaces
            ids = [i for i in ids if i not in drop]
        gender = self.gender(genre_names_leaf_to_root, genre_ids, norm(product_name))
        source = None
        fb = None
        if gender is None:
            fb = self.gender_fallback(ids, product_name, shop_category, description)
        if fb:
            gender, source = fb
        return Classification(
            primary=CategoryAssignment(
                id=primary_id,
                name=self.nodes[primary_id].name,
                path=self.path(primary_id),
                matched_by=matched_by,
            ),
            ids=ids,
            gender=gender,
            gender_source=source,
        )

    def gender_fallback(
        self,
        category_ids: list[str],
        product_name: str | None,
        shop_category: str | None,
        description: str | None = None,
    ) -> tuple[Gender, str] | None:
        """取得元に性別がない商品の性別を、書いてあることから補う。(性別, 根拠) か None。

        1. 商品名・店のカテゴリ名の「WOMEN」「レディース」/「MEN」「メンズ」など（語の区切りで照合。
           WOMEN の中の MEN には当たらない）。両方あれば決めない
        2. 説明文の、カンマで区切ったタグの並び（「UNDERCOVER,アンダーカバー, WOMENS,」）に
           性別の語が単独で入っているとき（本文中の「メンズにもおすすめ」などは見ない）
        3. 語がなければ、独自カテゴリがワンピース・スカート → women
        オールインワンなど男女どちらもありうるものは決めない（推測しない）。
        """
        found: dict[str, str] = {}
        tags = " ".join(_DESC_GENDER_TAG.findall(_TAG_STRIP.sub(",", description or "")))
        sources = (("name", product_name), ("shop_category", shop_category), ("desc_tag", tags))
        for where, text in sources:
            t = norm(text)
            if not t:
                continue
            for g, pat in (("women", self.gender_women_re), ("men", self.gender_men_re)):
                if g not in found and (m := pat.search(t)):
                    found[g] = f"word:{m.group(0)} ({where})"
        if len(found) == 1:
            g, why = next(iter(found.items()))
            return ("women" if g == "women" else "men"), why
        if found:
            return None  # 両方書いてある
        cat = next((c for c in self.gender_women_categories if c in category_ids), None)
        return ("women", f"category:{cat}") if cat else None

    def apply_brand_rules(self, product: Any) -> bool:
        """服を作らないブランドの商品が服のカテゴリなら、決めたカテゴリにする。

        人の判断で決めたカテゴリは変えない。変えたら True。
        """
        cur = product.own_category
        if cur is not None and cur.matched_by.startswith("user:"):
            return False
        brands = {norm(b).strip() for b in (product.master_brand, product.brand) if b}
        cat = next((c for names, c in self.brand_rules if names & brands), None)
        if cat is None or (cur is not None and cur.id == cat):
            return False
        # 服のカテゴリだけ変える。その他（小物・雑貨かもしれない）・バッグ・帽子はそのまま
        wear = {"outer", "tops", "pants", "onepiece"}
        if cur is None or not wear & set(self.ancestors_and_self(cur.id)):
            return False
        b = next(iter(brands & next(n for n, c in self.brand_rules if c == cat)))
        product.own_category = CategoryAssignment(
            id=cat, name=self.nodes[cat].name, path=self.path(cat), matched_by=f"brand_rule:{b}"
        )
        product.own_category_ids = list(self.ancestors_and_self(cat))
        return True

    def apply_length_rules(self, product: Any) -> None:
        """実寸（股下）で丈のカテゴリを付ける。主カテゴリもそれにし、元のカテゴリは残す。

        product は Product（own_category / own_category_ids / measurements を使う）。
        股下が1サイズもなければ何もしない（推測しない）。人の判断で決めたカテゴリは変えない。
        """
        cur = product.own_category
        if cur is not None and cur.matched_by.startswith("user:"):
            return
        inseams = [m.inseam_cm for m in product.measurements if m.inseam_cm is not None]
        if not inseams:
            return
        longest = max(inseams)
        name = norm(product.product_name)
        for rule in self.length_rules:
            if rule.within not in product.own_category_ids:
                continue
            if any(k in name for k in rule.exclude_keywords):
                continue
            if rule.category in product.own_category_ids or longest > rule.max_inseam_cm:
                continue
            product.own_category = CategoryAssignment(
                id=rule.category,
                name=self.nodes[rule.category].name,
                path=self.path(rule.category),
                matched_by=f"inseam:{longest:g}cm<={rule.max_inseam_cm:g}cm",
            )
            ids = list(product.own_category_ids)
            for a in self.ancestors_and_self(rule.category):
                if a not in ids:
                    ids.append(a)
            product.own_category_ids = ids
            return

    def _no_genre(self, name: str, description: str | None) -> tuple[str, str] | None:
        """カテゴリがない商品: 商品名 → 説明文（行末がアイテム名の文）の順に正規表現で決める。"""
        if self.is_non_wear_name(name):
            return None
        for rule in self.no_genre_name_rules:
            if m := rule.pattern.search(name):
                return rule.category, f"name_rule:{m.group(0).strip()}"
        desc = norm(description)
        for rule in self.no_genre_desc_rules:
            if m := rule.pattern.search(desc):
                return rule.category, f"description_rule:{m.group(0).strip()[-30:]}"
        return None

    def is_non_wear_name(self, product_name: str | None) -> bool:
        """取得元にカテゴリがない商品で、商品名から服以外（雑誌・食器など）と分かるか（no_genre.non_wear）。"""
        return bool(self.no_genre_non_wear.search(norm(product_name)))

    def is_kids(self, *texts: str | None) -> bool:
        """商品名・カテゴリ名のどれかがキッズ向けを指すか（2026-12-11 ユーザー決定で載せない）。"""
        for t in texts:
            n = norm(t)
            for w in self.kids_ignore:
                n = n.replace(w, " ")
            if self.kids_re.search(n):
                return True
        return False

    def _name_fallback(self, genre_names: list[str], name: str) -> tuple[str, str]:
        """取得元カテゴリが「〜その他」などで決まらないとき、商品名の語で決める（name_fallback）。"""
        if any(p in norm(g) for g in genre_names for p in self.name_fallback_genres):
            for rule in self.name_fallback_rules:
                n = name
                for w in rule.ignore:
                    n = n.replace(w, " ")
                if hit := next((k for k in rule.patterns if k in n), None):
                    return rule.category, f"name_fallback:{hit}"
        return FALLBACK_ID, "fallback"

    def gender(self, genre_names: list[str], genre_ids: list[int], name_norm: str) -> Gender | None:
        if any(k in name_norm for k in self.unisex_keywords):
            return "unisex"
        names = [norm(n) for n in genre_names]
        if set(genre_ids) & self.men_ids or any(n.startswith(self.men_prefix) for n in names):
            return "men"
        if set(genre_ids) & self.women_ids or any(n.startswith(self.women_prefix) for n in names):
            return "women"
        return None

    # ------------------------------------------------------------ 取得元カテゴリとの対応
    def has_keyword_rules(self, own_id: str) -> bool:
        sub = self.subtree(own_id)
        return any(r.category in sub for r in self.keyword_rules)

    def yahoo_ids_for(
        self, own_id: str, yahoo_tree: list[Any], root_ids: set[int] | None = None
    ) -> list[int]:
        """独自カテゴリ（配下を含む）に変換されうる Yahoo! カテゴリIDの一覧（検索APIに渡す用）。

        - 親カテゴリIDで検索すると子カテゴリも含まれる（2026-12-10 実APIで確認）ため、
          配下がすべて該当するノードは親IDだけにまとめる
        - 商品名キーワードで決まるカテゴリ（例: イージーパンツ）は取得元のどのカテゴリにも
          入りうるので、同じグループ全体のIDを返す（結果は呼び出し側で own_category_ids により絞る）
        - root_ids で取得元の最上位（例: メンズ=2495）を限定できる
        """
        target = self.group(own_id) if self.has_keyword_rules(own_id) else own_id
        wanted = self.subtree(target)
        found: list[int] = []

        def walk(node: Any, ancestors: list[str]) -> bool:
            """このノード配下がすべて該当すれば True（親にまとめてもらう）"""
            names = [node.name, *ancestors]
            m = self.match_genre(names)
            own_hit = bool(m and m[0] in wanted)
            child_results = [(c, walk(c, names)) for c in node.children]
            if own_hit and all(ok for _, ok in child_results):
                return True
            for c, ok in child_results:
                if ok:
                    found.append(c.id)
            return False

        for root in yahoo_tree:
            if root_ids and root.id not in root_ids:
                continue
            if walk(root, []):
                found.append(root.id)
        return found


@lru_cache
def get_master(path: str = str(MASTER_FILE)) -> CategoryMaster:
    return CategoryMaster(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
