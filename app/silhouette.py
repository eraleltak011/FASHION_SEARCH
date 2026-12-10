"""パンツのシルエット（ワイド / ストレート / スリム / テーパード）を付ける。

ルールと数値は config/silhouette.yaml（2026-12-11 ユーザー決定）。
1. 裾幅の実寸がある → 実寸で判定（source: measured, estimated: False）
2. 裾幅がない → 商品名の語（source: name）→ わたり幅（source: thigh）で推定（estimated: True）
3. どれにも当たらなければ付けない（None）。推測で埋めない。

判定は真ん中のサイズ（ウエスト順に並べた中央の行）の値で行う。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.models.product import Measurement, Silhouette

SILHOUETTE_FILE = Path(__file__).resolve().parent.parent / "config" / "silhouette.yaml"
SILHOUETTES = ("wide", "straight", "slim", "tapered")
LABELS = {"wide": "ワイド", "straight": "ストレート", "slim": "スリム", "tapered": "テーパード"}


@dataclass(frozen=True)
class SilhouetteRules:
    within: str
    exclude: tuple[str, ...]
    wide_min_hem: float
    slim_max_hem: float
    slim_max_thigh: float
    tapered_max_ratio: float
    name_keywords: tuple[tuple[str, tuple[str, ...]], ...]  # 判定の順（上から）
    thigh_wide_min: float
    thigh_slim_max: float


def _norm(text: str | None) -> str:
    return unicodedata.normalize("NFKC", text or "").upper()


@lru_cache(maxsize=4)
def load_rules(path: Path = SILHOUETTE_FILE) -> SilhouetteRules:
    d = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    m, t = d["measured"], d["thigh"]
    words = d.get("name_keywords") or {}
    kws = tuple((k, tuple(_norm(str(w)) for w in v or ())) for k, v in words.items())
    for k, _ in kws:
        if k not in SILHOUETTES:
            raise ValueError(f"unknown silhouette in {path.name}: {k}")
    return SilhouetteRules(
        within=d["within"],
        exclude=tuple(d.get("exclude") or ()),
        wide_min_hem=float(m["wide_min_hem_cm"]),
        slim_max_hem=float(m["slim_max_hem_cm"]),
        slim_max_thigh=float(m["slim_max_thigh_cm"]),
        tapered_max_ratio=float(m["tapered_max_ratio"]),
        name_keywords=kws,
        thigh_wide_min=float(t["wide_min_cm"]),
        thigh_slim_max=float(t["slim_max_cm"]),
    )


def middle_size(measurements: list[Measurement]) -> Measurement | None:
    """ウエスト順に並べた真ん中の行。ウエストがない行があれば、書かれた順のまま真ん中を取る。"""
    rows = list(measurements)
    if not rows:
        return None
    if all(r.waist_cm is not None for r in rows):
        rows.sort(key=lambda r: r.waist_cm or 0)
    return rows[(len(rows) - 1) // 2]


def _width(m: Measurement, field: str) -> float | None:
    """平置きの幅。一周の長さのまま（<項目>:circumference）なら2で割る。

    抽出では2で割って <項目>:from_circumference にしている（そのまま使う）。
    人・LLM の判断や店舗固有の加工で一周のまま残った値にも同じ換算をする。
    """
    v = getattr(m, field)
    if v is None:
        return None
    if f"{field}:circumference" in m.notes:
        return round(v / 2, 1)
    return v


def _by_name(name: str, rules: SilhouetteRules) -> str | None:
    n = _norm(name)
    for value, words in rules.name_keywords:
        if any(w and w in n for w in words):
            return value
    return None


def _tapered_word(name: str, rules: SilhouetteRules) -> bool:
    n = _norm(name)
    return any(w in n for k, words in rules.name_keywords if k == "tapered" for w in words)


def judge(
    product_name: str | None,
    measurements: list[Measurement],
    rules: SilhouetteRules | None = None,
) -> Silhouette | None:
    """シルエットを判定する（対象カテゴリかどうかは見ない）。"""
    rules = rules or load_rules()
    mid = middle_size(measurements)
    hem = _width(mid, "hem_width_cm") if mid else None
    thigh = _width(mid, "thigh_width_cm") if mid else None
    if hem is not None:
        if hem >= rules.wide_min_hem:
            value = "wide"
        elif hem <= rules.slim_max_hem and thigh is not None and thigh <= rules.slim_max_thigh:
            value = "slim"
        elif thigh and hem / thigh < rules.tapered_max_ratio:
            value = "tapered"
        else:
            value = "straight"
        return Silhouette(value=value, source="measured", estimated=False)
    if value := _by_name(product_name or "", rules):
        return Silhouette(value=value, source="name", estimated=True)
    if thigh is not None:
        if thigh >= rules.thigh_wide_min and not _tapered_word(product_name or "", rules):
            return Silhouette(value="wide", source="thigh", estimated=True)
        if thigh <= rules.thigh_slim_max:
            return Silhouette(value="slim", source="thigh", estimated=True)
    return None


def apply_silhouette(product: Any, rules: SilhouetteRules | None = None) -> None:
    """product（Product）にシルエットを付ける。対象外のカテゴリは None にする。

    実寸・カテゴリが確定したあと（丈のルール・人や LLM の判断・店舗固有の加工のあと）に呼ぶ。
    """
    rules = rules or load_rules()
    ids = set(product.own_category_ids or ())
    if rules.within not in ids or ids & set(rules.exclude):
        product.silhouette = None
        return
    product.silhouette = judge(product.product_name, product.measurements, rules)
