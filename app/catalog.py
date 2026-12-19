"""ブランド・ショップのマスタ（config/brands.yaml, config/shops.yaml）を画面用にまとめる。

- 紹介文などは、マスタに登録された値（管理者・ユーザーが書いたもの）だけを返す。推測で作らない。
  - ブランド: description（紹介文。未登録なら None）/ feature（ユーザー提供リストの特徴メモ）
  - ショップ: description / focus（ユーザー指定の特徴メモ）
- ページのURLに使う ID（slug）はブランド名から決める。
  app/static/js/core.js の brandSlug と同じ規則。
"""

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
_SLUG_RE = re.compile(r"[^a-z0-9぀-ヿ一-鿿]+")


def brand_slug(name: str) -> str:
    """ブランド名 → URL用の ID（英数字と日本語を残し、ほかは - にする）。"""
    return _SLUG_RE.sub("-", unicodedata.normalize("NFKC", name).lower()).strip("-")


def brand_master() -> dict:
    """brands.yaml ＋ 自動で追加したブランド（auto: True）。"""
    from app.brand_master import hidden_keys, signature

    # 不要ブランド（DB。デバッグ画面で登録・解除）が変わったら読み直す
    return _brand_master(f"{signature()}:{hash(hidden_keys())}")


@lru_cache(maxsize=2)
def _brand_master(sig: str) -> dict:
    from app.brand_master import load_brands, yaml_doc

    doc = yaml_doc()
    brands = []
    for b in load_brands():
        brands.append(
            {
                "name": b["name"],
                "slug": brand_slug(b["name"]),
                "aliases": [a for a in b.get("aliases") or [] if a != b["name"]],
                "brand_ids": b.get("yahoo_brand_ids") or [],
                "group": b.get("group"),
                "priority": b.get("priority", "normal"),
                "description": b.get("description"),
                "feature": b.get("feature"),
                "auto": bool(b.get("auto")),
            }
        )
    return {"groups": doc.get("groups", {}), "brands": brands}


@lru_cache(maxsize=1)
def shop_master() -> list[dict]:
    doc = yaml.safe_load((ROOT / "config/shops.yaml").read_text(encoding="utf-8"))
    return [
        {
            "seller_id": s["yahoo_seller_id"],
            "name": s["name"],
            "description": s.get("description"),
            "focus": s.get("focus"),
        }
        for s in doc["shops"]
        if s.get("yahoo_seller_id")
    ]


def similar_brands(
    name: str, tags: dict[str, list[str]], shops: dict[str, set[str]], limit: int = 6
) -> list[str]:
    """同じタグ・同じショップでの取扱が多いブランドを近い順に返す（保存データとマスタだけで判定）。"""
    my_tags, my_shops = set(tags.get(name, [])), shops.get(name, set())
    scored = []
    for other in set(tags) | set(shops):
        if other == name:
            continue
        tag_overlap = len(my_tags & set(tags.get(other, [])))
        other_shops = shops.get(other, set())
        shop_overlap = (
            len(my_shops & other_shops) / len(my_shops | other_shops)
            if my_shops and other_shops
            else 0.0
        )
        score = tag_overlap + shop_overlap
        if score > 0:
            scored.append((-score, other))
    return [n for _, n in sorted(scored)[:limit]]
