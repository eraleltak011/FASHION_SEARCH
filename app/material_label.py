"""素材の組み合わせの表示名（「TC」「ポリ混」「綿100」など）を付ける。

ルールは config/material_labels.yaml（2026-12-11 ユーザー決定）。
主な生地（部位なし・表地・本体など）の素材の組み合わせとカテゴリで、上から順に照合する。
当たらなければ付けない（None）。推測で埋めない。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.extraction import MATERIALS
from app.models.product import MaterialComponent, MaterialLabel

LABELS_FILE = Path(__file__).resolve().parent.parent / "config" / "material_labels.yaml"

# 主な生地の部位（大文字で比較）。部位なし（None）も主な生地とみなす
MAIN_PARTS = frozenset(
    {"表地", "本体", "身頃", "身生地", "主素材", "SHELL", "BODY", "FACE"}
    | {"表地・裏地", "表地、裏地", "表地/裏地", "表地,裏地"}
)
MAX_TOTAL_PERCENT = 102.0  # これを超える部位は、別の部位の素材が混ざっている


@dataclass(frozen=True)
class LabelRule:
    label: str
    materials: frozenset[str]
    percent: float | None
    categories: tuple[str, ...]


@lru_cache(maxsize=4)
def load_rules(path: Path = LABELS_FILE) -> tuple[LabelRule, ...]:
    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    rules = []
    for r in doc.get("rules") or []:
        mats = frozenset(r["materials"])
        if unknown := mats - set(MATERIALS):
            raise ValueError(f"unknown material in {Path(path).name}: {sorted(unknown)}")
        pct = r.get("percent")
        if pct is not None and len(mats) != 1:
            raise ValueError(f"percent needs exactly one material in {Path(path).name}: {r}")
        rules.append(
            LabelRule(
                label=str(r["label"]),
                materials=mats,
                percent=float(pct) if pct is not None else None,
                categories=tuple(r.get("categories") or ()),
            )
        )
    return tuple(rules)


def _is_main(part: str | None) -> bool:
    return part is None or part.strip().upper() in MAIN_PARTS


def main_composition(materials: list[MaterialComponent]) -> dict[str, float | None] | None:
    """主な生地の {素材: 混率}。主な生地が分からなければ None。

    部位なしと部位ありが混ざるときは、本文で先に出てきた主な部位（部位なしを含む）の素材だけ。
    同じ素材が2回出てきたら、混率を足す（書いていない回は数えない）。
    """
    comps = [c for c in materials if _is_main(c.part)]
    if not comps:
        return None
    first = comps[0].part
    comps = [c for c in comps if c.part == first]
    out: dict[str, float | None] = {}
    for c in comps:
        if c.percent is None:
            out.setdefault(c.material, None)
        else:
            out[c.material] = (out.get(c.material) or 0.0) + c.percent
    total = sum(v for v in out.values() if v is not None)
    if total > MAX_TOTAL_PERCENT:
        return None
    return out


def judge(
    materials: list[MaterialComponent],
    category_ids: list[str],
    rules: tuple[LabelRule, ...] | None = None,
) -> MaterialLabel | None:
    comp = main_composition(materials)
    if not comp:
        return None
    ids = set(category_ids or ())
    for r in rules if rules is not None else load_rules():
        if set(comp) != r.materials:
            continue
        if r.categories and not ids & set(r.categories):
            continue
        if r.percent is not None:
            (pct,) = comp.values()
            if pct is None or abs(pct - r.percent) > 0.01:
                continue
        return MaterialLabel(label=r.label, materials=list(comp))
    return None


def apply_material_label(product: Any, rules: tuple[LabelRule, ...] | None = None) -> None:
    """product（Product）に素材の表示名を付ける。素材・カテゴリが決まったあとに呼ぶ。"""
    product.material_label = judge(product.materials, product.own_category_ids, rules)
