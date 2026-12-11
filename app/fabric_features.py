"""商品名・キャッチコピー・説明文に書いてある「特徴」を付ける。

辞書（2026-12-11 ユーザー決定）:
- config/fabric_features.yaml: 生地の名前（GORE-TEX・SUPPLEX など機能素材のブランド）。
  どのアイテムにも付ける
- config/detail_features.yaml: つくり・ディテール・機能・加工（ダブルニー・ラグラン・撥水 など）。
  軸（首元・袖 など）ごとに対象のアイテムがあり、そのアイテムの商品にだけ付ける
比べる書き方（「ゴアテックスの2倍」）・打ち消し・ほかの商品のこと（「同生地のパンツ」）は読まない。
推測で付けない。素材の組み合わせ（app/material_label.py の 綿100・TC など）と同じ「特徴」として
画面・検索に出す。

読むのは取り込み時（apply_fabric_features。全部の候補を持つ）、アイテムで絞るのはカテゴリが
決まったあと（apply_feature_scope。人・LLM がカテゴリを直したあとにも絞り直す）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.extraction import clean_text
from app.models.product import Evidence, FabricFeature, SourceField

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
FEATURES_FILE = CONFIG_DIR / "fabric_features.yaml"
DETAILS_FILE = CONFIG_DIR / "detail_features.yaml"
# 生地の名前の軸（config/fabric_features.yaml。どのアイテムにも付ける）
FABRIC_AXIS = {"id": "fabric", "name": "生地の名前", "categories": None}

# 語のすぐ後ろ（句点・改行まで）がこれなら付けない: 比べる書き方・打ち消し
NEGATIVE_AFTER = re.compile(
    r"^[^。\n]{0,8}?(?:の\s*[0-9.〜~\-]+\s*倍|より|並み|なみの|に匹敵|と同等|同等の|に近い|のような|"
    r"ライク|風の|では(?:な|あ)|じゃな|不使用|は使用して(?:い|お)りません|like|"
    r"(?:施して|ついて|付いて|して)(?:おりません|いません|いない)|とは一線|とは異な|とは違)"
)
# 語のすぐ後ろがこれでも付けない: 「撥水なし」「ストレッチ無し」
# （「シワなし」の「なし」は別の語なので、すぐ後ろだけ）
NEGATIVE_RIGHT_AFTER = re.compile(r"^(?:加工|機能|仕様|性)?\s*(?:なし|無し|ナシ)")
# 語のすぐ前（同じ文の中）がこれなら付けない: ほかの商品のこと（「同生地のダブルニーパンツ」）。
# 詳細の特徴（config/detail_features.yaml）だけに使う
OTHER_ITEM_BEFORE = re.compile(
    r"(?:同生地|共生地|共地|同素材|セットアップ|お揃い|おそろい|別売り?|関連商品|"
    r"こちらの|色違い|同シリーズ)[^。\n]{0,14}$"
)
SNIPPET = 30
FIELDS: tuple[SourceField, ...] = ("name", "headline", "description")


def norm(text: str) -> str:
    """タグを消し、全角半角をそろえて小文字に（app/extraction.py の clean_text）。"""
    return clean_text(text).lower()


def _word_re(words: list[str]) -> str:
    """英字で始まる語は前後が英数字でないときだけ当たるようにする。"""
    return "|".join(
        f"(?<![a-z0-9])(?:{w})(?![a-z0-9])" if w[:1].isascii() else f"(?:{w})"
        for w in (norm(x) for x in words)
    )


@dataclass(frozen=True)
class FeatureRule:
    label: str
    pattern: re.Pattern[str]
    ignore: re.Pattern[str] | None
    axis: str = "fabric"
    # このアイテム（own_category_ids のどれか）の商品にだけ付ける。None はどのアイテムにも
    categories: frozenset[str] | None = None
    fields: tuple[SourceField, ...] = FIELDS
    # ほかの商品のことを書いている箇所（OTHER_ITEM_BEFORE）は読まない
    skip_other_items: bool = False

    def find(self, text: str) -> re.Match[str] | None:
        """text（norm 済み）で語が使われている最初の箇所。ignore の語は同じ長さの空白にして消す。"""
        if self.ignore is not None:
            text = self.ignore.sub(lambda m: " " * len(m.group(0)), text)
        for m in self.pattern.finditer(text):
            rest = text[m.end() :]
            if NEGATIVE_AFTER.search(rest) or NEGATIVE_RIGHT_AFTER.search(rest):
                continue
            if self.skip_other_items and OTHER_ITEM_BEFORE.search(
                text[max(0, m.start() - 40) : m.start()]
            ):
                continue
            return m
        return None

    def applies_to(self, category_ids: list[str]) -> bool:
        return self.categories is None or not self.categories.isdisjoint(category_ids)


@dataclass(frozen=True)
class FeatureAxis:
    id: str
    name: str
    categories: tuple[str, ...] | None  # 軸の対象アイテム（None はどのアイテムも）
    labels: tuple[str, ...]


def _rule(r: dict[str, Any], **kw: Any) -> FeatureRule:
    ign = r.get("ignore")
    return FeatureRule(
        label=str(r["label"]),
        pattern=re.compile(_word_re(r["words"])),
        ignore=re.compile(_word_re(ign)) if ign else None,
        **kw,
    )


@lru_cache(maxsize=4)
def _load(
    fabric_path: Path = FEATURES_FILE, details_path: Path = DETAILS_FILE
) -> tuple[tuple[FeatureRule, ...], tuple[FeatureAxis, ...]]:
    fabric = yaml.safe_load(Path(fabric_path).read_text(encoding="utf-8")) or {}
    rules = [_rule(r) for r in fabric.get("features") or []]
    axes_doc: list[dict[str, Any]] = [FABRIC_AXIS]
    if Path(details_path).exists():
        details = yaml.safe_load(Path(details_path).read_text(encoding="utf-8")) or {}
        axes_doc += list(details.get("axes") or [])
        axis_cats = {a["id"]: a.get("categories") for a in axes_doc}
        for r in details.get("features") or []:
            if r["axis"] not in axis_cats:
                raise ValueError(f"unknown axis {r['axis']!r} for {r['label']!r}")
            cats = r.get("categories") or axis_cats[r["axis"]]
            fields = tuple(r.get("fields") or FIELDS)
            if not set(fields) <= set(FIELDS):
                raise ValueError(f"unknown fields for {r['label']!r}: {fields}")
            rules.append(
                _rule(
                    r,
                    axis=r["axis"],
                    categories=frozenset(cats) if cats else None,
                    fields=fields,
                    skip_other_items=True,
                )
            )
    if len({r.label for r in rules}) != len(rules):
        raise ValueError("duplicate feature label")
    axes = tuple(
        FeatureAxis(
            id=a["id"],
            name=a["name"],
            categories=tuple(a["categories"]) if a.get("categories") else None,
            labels=tuple(r.label for r in rules if r.axis == a["id"]),
        )
        for a in axes_doc
    )
    return tuple(rules), axes


def load_rules(
    path: Path = FEATURES_FILE, details_path: Path = DETAILS_FILE
) -> tuple[FeatureRule, ...]:
    """生地の名前 → つくり・ディテール… の順の読み方。"""
    return _load(path, details_path)[0]


def feature_axes() -> tuple[FeatureAxis, ...]:
    """特徴の軸（画面の見出し。生地の名前 → config/detail_features.yaml の順）。"""
    return _load()[1]


def extract_features(
    name: str | None,
    headline: str | None,
    description: str | None,
    rules: tuple[FeatureRule, ...] | None = None,
) -> list[FabricFeature]:
    """設定ファイルの順に、書いてある特徴を返す（根拠は最初に見つけた箇所）。
    アイテムでは絞らない（全部の候補。絞るのは apply_feature_scope）。"""
    fields: list[tuple[SourceField, str]] = [
        (f, norm(t))
        for f, t in (("name", name), ("headline", headline), ("description", description))
        if t
    ]
    out = []
    for r in rules if rules is not None else load_rules():
        for field, text in fields:
            if field not in r.fields:
                continue
            if m := r.find(text):
                snippet = text[max(0, m.start() - SNIPPET) : m.end() + SNIPPET]
                snippet = re.sub(r"\s+", " ", snippet).strip()
                out.append(
                    FabricFeature(
                        label=r.label, evidence=Evidence(source_field=field, snippet=snippet)
                    )
                )
                break
    return out


def apply_fabric_features(
    product: Any, name: str | None, headline: str | None, description: str | None
) -> None:
    """product（Product）に本文から読んだ特徴の候補を持たせ、今のカテゴリで絞って付ける。"""
    product._feature_candidates = extract_features(name, headline, description)
    apply_feature_scope(product)


def apply_feature_scope(product: Any) -> None:
    """候補の特徴を、アイテム（own_category_ids）で絞って fabric_features に入れる。
    カテゴリが決まったあと（finalize_product）に呼ぶ。候補がない（保存した商品を読み直した）ときは
    今の特徴のまま絞る。"""
    by_label = {r.label: r for r in load_rules()}
    candidates = product._feature_candidates
    if candidates is None:
        candidates = list(product.fabric_features)
    cats = list(product.own_category_ids or [])
    product.fabric_features = [
        f for f in candidates if (r := by_label.get(f.label)) is not None and r.applies_to(cats)
    ]


def feature_labels() -> list[str]:
    """特徴の表示名（生地の名前 → つくり・ディテール… の順）。検索の選択肢に使う。"""
    return [r.label for r in load_rules()]
