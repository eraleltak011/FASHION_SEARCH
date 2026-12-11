"""Shopify の `/products.json` の読み取り。ネットワークは使わない。

- `/products.json?limit=250&page=N` は `{"products": [...]}`。空の配列が来たら終わり
- 商品: id・title・handle・body_html（説明文の HTML）・vendor（ブランド）・product_type・tags・
  created_at・published_at・updated_at・variants・images・options
- variant: id・title・option1〜3・price（文字列。税込かは店の設定による）・compare_at_price・
  available。
  在庫数（inventory_quantity）は公開の JSON には出ない（available だけ）
"""

from __future__ import annotations

import html as _html
import re
from typing import Any

TAG_RE = re.compile(r"<[^>]+>")
BLOCK_RE = re.compile(r"<\s*(?:br|/p|/div|/li|/tr|/h\d|/dt|/dd)\b[^>]*>", re.I)


def products(data: Any) -> list[dict[str, Any]] | None:
    """products.json の JSON → 商品の配列。形が違えば None（Shopify の JSON ではない）。"""
    if not isinstance(data, dict) or not isinstance(data.get("products"), list):
        return None
    return [p for p in data["products"] if isinstance(p, dict) and p.get("id") is not None]


def text_of(body_html: Any) -> str:
    """body_html → 改行を残したテキスト（寸法・素材を読むため）。"""
    if not isinstance(body_html, str) or not body_html:
        return ""
    t = BLOCK_RE.sub("\n", body_html)
    t = _html.unescape(TAG_RE.sub("", t)).replace("\xa0", " ")
    lines = [re.sub(r"[ \t　]+", " ", x).strip() for x in t.splitlines()]
    return "\n".join(x for x in lines if x)


def tags_of(p: dict[str, Any]) -> list[str]:
    """tags は配列（新しい形）か「, 」区切りの文字列（古い形）。"""
    t = p.get("tags")
    if isinstance(t, list):
        return [str(x).strip() for x in t if str(x).strip()]
    if isinstance(t, str):
        return [x.strip() for x in t.split(",") if x.strip()]
    return []


def variants_of(p: dict[str, Any]) -> list[dict[str, Any]]:
    return [v for v in p.get("variants") or [] if isinstance(v, dict)]


def option_names(p: dict[str, Any]) -> list[str]:
    """options[].name（「サイズ」「Color」など。option1〜3 の順）。"""
    out = []
    for o in p.get("options") or []:
        if isinstance(o, dict):
            out.append(str(o.get("name") or ""))
        elif isinstance(o, str):
            out.append(o)
    return out


def available(p: dict[str, Any]) -> bool | None:
    """どれか1つでも available なら在庫あり。available が1つも書かれていなければ None。"""
    known = [v["available"] for v in variants_of(p) if isinstance(v.get("available"), bool)]
    if not known:
        return None
    return any(known)


def image_urls(p: dict[str, Any]) -> list[str]:
    imgs = sorted(
        (i for i in p.get("images") or [] if isinstance(i, dict) and i.get("src")),
        key=lambda i: i.get("position") or 0,
    )
    return [str(i["src"]) for i in imgs]
