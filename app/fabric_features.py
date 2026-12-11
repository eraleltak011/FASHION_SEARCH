"""生地の名前（GORE-TEX・SUPPLEX など機能素材のブランド）の「特徴」を付ける。

辞書は config/fabric_features.yaml（2026-12-11 ユーザー決定）。商品名・キャッチコピー・説明文に
書いてあれば付ける。比べる書き方（「ゴアテックスの2倍」）や打ち消しは読まない。推測で付けない。
素材の組み合わせ（app/material_label.py の 綿100・TC など）と同じ「特徴」として画面・検索に出す。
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

FEATURES_FILE = Path(__file__).resolve().parent.parent / "config" / "fabric_features.yaml"

# 語のすぐ後ろ（句点・改行まで）がこれなら付けない: 比べる書き方・打ち消し
NEGATIVE_AFTER = re.compile(
    r"^[^。\n]{0,8}?(?:の\s*[0-9.〜~\-]+\s*倍|より|並み|なみの|に匹敵|と同等|同等の|に近い|のような|"
    r"ライク|風の|では(?:な|あ)|じゃな|不使用|は使用して(?:い|お)りません|like)"
)
SNIPPET = 30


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

    def find(self, text: str) -> re.Match[str] | None:
        """text（norm 済み）で語が使われている最初の箇所。ignore の語は同じ長さの空白にして消す。"""
        if self.ignore is not None:
            text = self.ignore.sub(lambda m: " " * len(m.group(0)), text)
        for m in self.pattern.finditer(text):
            if not NEGATIVE_AFTER.search(text[m.end() :]):
                return m
        return None


@lru_cache(maxsize=4)
def load_rules(path: Path = FEATURES_FILE) -> tuple[FeatureRule, ...]:
    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    rules = []
    for r in doc.get("features") or []:
        ign = r.get("ignore")
        rules.append(
            FeatureRule(
                label=str(r["label"]),
                pattern=re.compile(_word_re(r["words"])),
                ignore=re.compile(_word_re(ign)) if ign else None,
            )
        )
    if len({r.label for r in rules}) != len(rules):
        raise ValueError(f"duplicate label in {Path(path).name}")
    return tuple(rules)


def extract_features(
    name: str | None,
    headline: str | None,
    description: str | None,
    rules: tuple[FeatureRule, ...] | None = None,
) -> list[FabricFeature]:
    """設定ファイルの順に、書いてある特徴を返す（根拠は最初に見つけた箇所）。"""
    fields: list[tuple[SourceField, str]] = [
        (f, norm(t))
        for f, t in (("name", name), ("headline", headline), ("description", description))
        if t
    ]
    out = []
    for r in rules if rules is not None else load_rules():
        for field, text in fields:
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
    """product（Product）に生地の名前の特徴を付ける。"""
    product.fabric_features = extract_features(name, headline, description)


def feature_labels() -> list[str]:
    """生地の名前の特徴の表示名（設定ファイルの順）。検索の選択肢に使う。"""
    return [r.label for r in load_rules()]
