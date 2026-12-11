"""Shopify の products.json の商品 → RAW（raw_products）の hit。

加工（collection/processors）は Yahoo! の hit の形を前提にしているので、同じ形に写す。
写せない項目は入れない（推測しない）。元の値は `_shopify` に残す。
- 価格: variants[].price（在庫のあるバリエーションの最安。全部在庫なしなら全体の最安）。
  定価: compare_at_price が価格より高ければ値引き（priceLabel の defaultPrice / discountedPrice）。
  税込かどうかは店の設定による（公開の JSON からは分からない）。税抜きの店（設定の tax_excluded）は
  10% を足して1円未満を切り捨てる。円の整数にする
- 在庫: variants[].available。どれか1つでも true なら在庫あり。available が1つもなければ None
- サイズ別在庫: variants → product_sizes（available しか分からないので個数は入れない）
- ブランド: vendor（マスタのブランドならその表記。店ごとの brand_ignore にある名前は空欄）
- ジャンル: tags・product_type のうち服の種類の名前（「アウター」「ジャケット」）があるときだけ。
  いちばん具体的なもの（カテゴリ判定の genre_rules で上にあるもの）
- 新着: published_at（なければ created_at）を初めて見た日時にする（RAW の first_seen_at）
- 状態（新品・中古）: 店舗の設定。vendor が used_vendors にある商品は中古
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal, InvalidOperation
from typing import Any

from app.category_master import CategoryMaster, get_master, norm
from app.masters import Masters, brand_key, is_wear_genre
from collection.colorme.brands import clean as clean_brand
from collection.shopify import parser

SIZE_OPTION_RE = re.compile(r"サイズ|SIZE|寸法|ウエスト|WAIST|INCH", re.I)
GENDER_TAG_RE = re.compile(
    r"^(?:MEN'?S|WOMEN'?S|MEN|WOMEN|LADIES|LADY'?S|UNISEX|KIDS|メンズ|レディース|ウィメンズ|キッズ|ユニセックス)$",
    re.I,
)


TAX_RATE = Decimal("0.10")  # 消費税（標準税率）。税抜きの店（tax_excluded）だけ足す


def yen(v: Any, *, add_tax: bool = False) -> int | None:
    """「12100.00」→ 12100。add_tax なら 10% を足して1円未満を切り捨てる。読めなければ None。"""
    if v is None or v == "":
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    if add_tax:
        d = d * (1 + TAX_RATE)
    return int(d.quantize(Decimal(1), rounding=ROUND_FLOOR))


def price_of(p: dict[str, Any], *, add_tax: bool = False) -> tuple[int | None, int | None]:
    """(価格, 定価)。定価は compare_at_price が価格より高いときだけ。add_tax: 税抜きの店。"""
    vs = parser.variants_of(p)
    live = [v for v in vs if v.get("available") is True] or vs
    pairs = [
        (yen(v.get("price"), add_tax=add_tax), yen(v.get("compare_at_price"), add_tax=add_tax))
        for v in live
    ]
    pairs = [x for x in pairs if x[0] is not None]
    if not pairs:
        return None, None
    price, compare = min(pairs, key=lambda x: x[0])
    return price, compare if compare and compare > price else None


def _rule_index(master: CategoryMaster, text: str) -> int | None:
    t = norm(text)
    for i, rule in enumerate(master.genre_rules):
        if any(pat in t for pat in rule.patterns):
            return i
    return None


def category_of(p: dict[str, Any], master: CategoryMaster | None) -> str | None:
    """tags・product_type のうち服の種類の名前（いちばん具体的なもの）。なければ None。

    カテゴリ判定の genre_rules に当たり、かつ服のジャンルと分かる名前だけ（「コート」「シャツ」）。
    「アウター」のように genre_rules にない名前をジャンルにすると、商品名のルール（VEST など）が
    使われずに other になるので使わない（その商品は商品名で決める）。
    """
    cands = [str(p.get("product_type") or "").strip(), *parser.tags_of(p)]
    cands = [c for c in dict.fromkeys(cands) if c and is_wear_genre([c]) is True]
    if not cands:
        return None
    master = master or get_master()
    ranked = [(i, n, c) for n, c in enumerate(cands) if (i := _rule_index(master, c)) is not None]
    return min(ranked)[2] if ranked else None


def gender_tags(p: dict[str, Any]) -> list[str]:
    return [t for t in parser.tags_of(p) if GENDER_TAG_RE.match(unicodedata.normalize("NFKC", t))]


def vendor_brand(vendor: Any, ignore: tuple[str, ...], masters: Masters | None, name: str | None):
    """vendor → ブランド名。マスタにあればその表記、ブランドでない名前（brand_ignore）は空欄。"""
    v = str(vendor or "").strip()
    if not v or brand_key(v) in {brand_key(x) for x in ignore}:
        return ""
    if masters is not None and (found := masters.matcher().find(v)):
        return found
    return clean_brand(v) or ""


def published(p: dict[str, Any]) -> datetime | None:
    for k in ("published_at", "created_at"):
        if isinstance(p.get(k), str):
            try:
                return datetime.fromisoformat(p[k].replace("Z", "+00:00"))
            except ValueError:
                continue
    return None


def size_rows(p: dict[str, Any]) -> list[dict[str, Any]]:
    """バリエーションごとの在庫（available だけ。個数は分からないので None）。"""
    names = parser.option_names(p)
    rows = []
    for i, v in enumerate(parser.variants_of(p)):
        if v.get("id") is None:
            continue
        opts = {}
        size = None
        for n in range(3):
            val = v.get(f"option{n + 1}")
            if not val or val == "Default Title":
                continue
            key = names[n] if n < len(names) and names[n] else f"option{n + 1}"
            opts[key] = str(val)
            if size is None and SIZE_OPTION_RE.search(key):
                size = str(val)
        a = v.get("available")
        rows.append(
            {
                "sub_code": str(v["id"]),
                "position": i,
                "size_label": size,
                "options": opts,
                "availability": {True: "instock", False: "outofstock"}.get(a),
                "quantity": None,
            }
        )
    return rows


def to_hit(
    p: dict[str, Any],
    *,
    seller_id: str,
    shop_name: str,
    base_url: str,
    condition: str | None,
    masters: Masters | None = None,
    master: CategoryMaster | None = None,
    brand_ignore: tuple[str, ...] = (),
    used_vendors: tuple[str, ...] = (),
    tax_excluded: bool = False,
) -> dict[str, Any]:
    name = re.sub(r"\s+", " ", str(p.get("title") or "")).strip() or None
    vendor = str(p.get("vendor") or "").strip()
    price, compare = price_of(p, add_tax=tax_excluded)
    cat = category_of(p, master)
    images = parser.image_urls(p)
    if vendor and brand_key(vendor) in {brand_key(x) for x in used_vendors}:
        condition = "used"
    handle = str(p.get("handle") or "")
    when = published(p)
    return {
        "code": str(p["id"]),
        "name": name,
        "description": parser.text_of(p.get("body_html")),
        "headLine": "",
        "url": f"{base_url.rstrip('/')}/products/{handle}" if handle else None,
        "condition": condition,
        "inStock": parser.available(p),
        "price": price,
        "priceLabel": (
            {"defaultPrice": compare, "discountedPrice": price} if compare is not None else None
        ),
        "exImage": {"url": images[0]} if images else None,
        "genreCategory": {"id": None, "name": cat} if cat else None,
        "parentGenreCategories": [],
        "brand": {"name": vendor_brand(vendor, brand_ignore, masters, name)},
        "seller": {"sellerId": seller_id, "name": shop_name, "url": base_url},
        "_shopify": {
            "vendor": vendor or None,
            "product_type": p.get("product_type") or None,
            "tags": parser.tags_of(p),
            "category_name": cat,
            "gender_tags": gender_tags(p),
            "options": parser.option_names(p),
            "variants": [
                {
                    "id": v.get("id"),
                    "option1": v.get("option1"),
                    "option2": v.get("option2"),
                    "option3": v.get("option3"),
                    "available": v.get("available"),
                    "price": v.get("price"),
                    "compare_at_price": v.get("compare_at_price"),
                }
                for v in parser.variants_of(p)
            ],
            "tax_added": tax_excluded,  # 税抜きの価格に 10% を足した（variants の price は元の値）
            "published_at": when.isoformat() if when else None,
            "created_at": p.get("created_at"),
            "updated_at": p.get("updated_at"),
        },
    }
