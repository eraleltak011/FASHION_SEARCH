"""カラーミーの商品ページ → RAW（raw_products）の hit。

加工（collection/processors）は Yahoo! の hit の形を前提にしているので、同じ形に写す。
写せない項目は入れない（推測しない）。元の JSON は `_colorme` に残す。
- 価格: 税込（sales_price_including_tax）。会員価格は使わない
- 在庫: オプション管理なら各オプションの在庫数、商品単位なら商品の在庫数。在庫管理なし・不明は None
- ブランド: カラーミーにはブランド項目がない。カテゴリ名・商品名にマスタのブランドがあればその表記、
  なければ店舗の読み方（brand_from。collection/colorme/brands.py）で読んだ名前。読めなければ空欄
- ジャンル: 店のカテゴリ名が服の種類（「Pants(パンツ)」など）のときだけ入れる。「ALL」やブランド名を
  Yahoo! のジャンルとして扱うと「服以外」と判定されてしまうため
- 状態（新品・中古）: ページからは分からないので、店舗の設定（config/colorme_shops.yaml）の値
"""

from __future__ import annotations

import html
import re
from typing import Any

from app.masters import Masters, is_wear_genre
from collection.colorme.brands import brand_for
from collection.colorme.parser import ProductPage

TAG_RE = re.compile(r"<[^>]+>")


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def clean_name(name: Any) -> str | None:
    if not isinstance(name, str):
        return None
    t = re.sub(r"\s+", " ", html.unescape(TAG_RE.sub("", name))).strip()
    return t or None


def in_stock(page: ProductPage) -> bool | None:
    d = page.data
    if page.inventory_control == "option":
        stocks = [_int(v.get("stock_num")) for v in d.get("variants") or [] if isinstance(v, dict)]
        known = [s for s in stocks if s is not None]
        if not known:
            return None
        return any(s > 0 for s in known)
    if page.inventory_control == "product":
        s = _int(d.get("stock_num"))
        return None if s is None else s > 0
    return None


def size_rows(page: ProductPage) -> list[dict[str, Any]]:
    """オプション（サイズ・色など）ごとの在庫。オプションで在庫管理している店だけ（値はそのまま）。"""
    if page.inventory_control != "option":
        return []
    rows = []
    for i, v in enumerate(page.data.get("variants") or []):
        if not isinstance(v, dict) or v.get("id") is None:
            continue
        opts = {k: str(v[k]) for k in ("option1_value", "option2_value") if v.get(k)}
        q = _int(v.get("stock_num"))
        rows.append(
            {
                "sub_code": str(v["id"]),
                "position": i,
                "size_label": None,  # どのオプションがサイズかはページの JSON からは分からない
                "options": opts,
                "availability": None if q is None else ("instock" if q > 0 else "outofstock"),
                "quantity": q,
            }
        )
    return rows


def to_hit(
    page: ProductPage,
    *,
    seller_id: str,
    shop_name: str,
    base_url: str,
    condition: str | None,
    category_name: str | None,
    masters: Masters | None = None,
    brand_rules: tuple[str, ...] = (),
) -> dict[str, Any]:
    d = page.data
    name = clean_name(d.get("name"))
    brand = brand_for(brand_rules, name, category_name, masters)
    genre = None
    if category_name and is_wear_genre([category_name]):
        genre = {"id": _int((d.get("category") or {}).get("id_big")), "name": category_name}
    return {
        "code": page.pid,
        "name": name,
        "description": html.unescape(page.description or ""),
        "headLine": "",
        "url": f"{base_url.rstrip('/')}/?pid={page.pid}",
        "condition": condition,
        "inStock": in_stock(page),
        "price": _int(d.get("sales_price_including_tax")),
        "exImage": {"url": page.image_url} if page.image_url else None,
        "genreCategory": genre,
        "parentGenreCategories": [],
        "brand": {"name": brand},
        "seller": {"sellerId": seller_id, "name": shop_name, "url": base_url},
        "_colorme": {
            "category_name": category_name,
            "inventory_control": page.inventory_control,
            "model_number": d.get("model_number") or None,
            "category": d.get("category"),
            "variants": d.get("variants") or [],
        },
    }
