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


@dataclass(frozen=True)
class KeywordRule:
    category: str
    within: str
    keywords: tuple[str, ...]
    refine_only: bool = False


@dataclass
class Classification:
    primary: CategoryAssignment
    ids: list[str]
    gender: Gender | None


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
            )
            for r in doc.get("keyword_rules", [])
        ]
        nf = doc.get("name_fallback") or {}
        self.name_fallback_genres = tuple(norm(p) for p in nf.get("genres", []))
        self.name_fallback_rules = [
            GenreRule(r["category"], tuple(norm(k) for k in r["keywords"]))
            for r in nf.get("rules", [])
        ]
        for r in [*self.genre_rules, *self.keyword_rules, *self.name_fallback_rules]:
            if r.category not in self.nodes:
                raise ValueError(f"rule refers to unknown category: {r.category}")
        for r in self.keyword_rules:
            if r.within not in self.nodes or self.group(r.category) != r.within:
                raise ValueError(f"keyword rule {r.category} is not inside group {r.within}")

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
    ) -> Classification:
        name = norm(product_name)
        for b in brand_names or []:
            if b and norm(b).strip():
                # 「BRAND（読み）」の読み部分もまとめて除く
                name = re.sub(re.escape(norm(b)) + r"\s*(\([^)]*\))?", " ", name)
        genre = self.match_genre(genre_names_leaf_to_root)
        if genre is None:
            primary_id, matched_by = self._name_fallback(genre_names_leaf_to_root, name)
            keyword_ids: list[tuple[str, str]] = []
        else:
            primary_id, raw = genre
            matched_by = f"genre:{raw}"
            group = self.group(primary_id)
            keyword_ids = []
            generic = self.is_generic(primary_id)
            for rule in self.keyword_rules:
                if rule.within != group or (rule.refine_only and not generic):
                    continue
                hit = next((k for k in rule.keywords if k in name), None)
                if hit and rule.category not in (c for c, _ in keyword_ids):
                    keyword_ids.append((rule.category, hit))
            if keyword_ids and generic:
                primary_id, kw = keyword_ids[0]
                matched_by = f"name_keyword:{kw} (genre:{raw})"

        ids: list[str] = []
        keep_genre = genre is not None and not (
            genre[0] != primary_id and self.is_generic(genre[0])
        )
        for cid in [primary_id, *(c for c, _ in keyword_ids)] + ([genre[0]] if keep_genre else []):
            for a in self.ancestors_and_self(cid):
                if a not in ids:
                    ids.append(a)
        return Classification(
            primary=CategoryAssignment(
                id=primary_id,
                name=self.nodes[primary_id].name,
                path=self.path(primary_id),
                matched_by=matched_by,
            ),
            ids=ids,
            gender=self.gender(genre_names_leaf_to_root, genre_ids, norm(product_name)),
        )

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

    def _name_fallback(self, genre_names: list[str], name: str) -> tuple[str, str]:
        """取得元カテゴリが「〜その他」などで決まらないとき、商品名の語で決める（name_fallback）。"""
        if any(p in norm(g) for g in genre_names for p in self.name_fallback_genres):
            for rule in self.name_fallback_rules:
                if hit := next((k for k in rule.patterns if k in name), None):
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
