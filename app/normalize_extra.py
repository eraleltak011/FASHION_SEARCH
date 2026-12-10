"""正規化の補助: 色の系統・型番の補完・ブランドの正式名（DB・API に依存しない）。"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from app.grouping import BrandResolver, Item, name_model_tokens
from app.masters import brand_key
from app.models.product import SaleInfo

CONFIG = Path(__file__).resolve().parent.parent / "config"

# 色の表記 → 系統。どれにも当たらない表記は系統なし（元の表記は colors に残る）
COLOR_FAMILIES: dict[str, tuple[str, ...]] = {
    "黒": ("ブラック", "BLACK", "BLK", "黒"),
    "白": ("ホワイト", "WHITE", "白"),
    "オフホワイト": (
        "オフホワイト",
        "OFF WHITE",
        "OFFWHITE",
        "エクリュ",
        "ECRU",
        "アイボリー",
        "IVORY",
        "生成",
        "キナリ",
        "NATURAL",
        "ナチュラル",
    ),
    "グレー": ("グレー", "グレイ", "GRAY", "GREY", "チャコール", "CHARCOAL", "杢"),
    "紺": ("ネイビー", "NAVY", "紺"),
    "青": ("ブルー", "BLUE", "インディゴ", "INDIGO", "サックス"),
    "茶": ("ブラウン", "BROWN", "茶", "モカ", "チョコ"),
    "ベージュ": ("ベージュ", "BEIGE", "キャメル", "CAMEL", "サンド", "SAND", "TAN", "タン"),
    "カーキ・オリーブ": ("カーキ", "KHAKI", "オリーブ", "OLIVE"),
    "緑": ("グリーン", "GREEN", "緑"),
    "赤": ("レッド", "RED", "赤", "ボルドー", "BURGUNDY", "ワイン"),
    "黄": ("イエロー", "YELLOW", "黄", "マスタード", "MUSTARD"),
    "ピンク": ("ピンク", "PINK"),
    "紫": ("パープル", "PURPLE", "紫"),
    "オレンジ": ("オレンジ", "ORANGE"),
}
# 長い表記から当てる（「オフホワイト」を「ホワイト」より先に）
_COLOR_WORDS = sorted(
    ((w.upper(), fam) for fam, ws in COLOR_FAMILIES.items() for w in ws),
    key=lambda x: len(x[0]),
    reverse=True,
)


def color_families(colors: list[str]) -> list[str]:
    out: list[str] = []
    for c in colors:
        t = unicodedata.normalize("NFKC", c).upper()
        for w, fam in _COLOR_WORDS:
            if w in t:
                if fam not in out:
                    out.append(fam)
                break
    return out


def brand_resolver() -> BrandResolver:
    """brands.yaml ＋ 自動で追加したブランド。中身が変わったら作り直す。"""
    from app.brand_master import signature

    return _brand_resolver(signature())


@lru_cache(maxsize=2)
def _brand_resolver(sig: str) -> BrandResolver:
    from app.brand_master import load_brands

    return BrandResolver(load_brands())


def master_brand(
    resolver: BrandResolver, brand_id: int | None, brand: str | None, product_name: str | None
) -> str | None:
    """マスタの正式名（表示名）。マスタにないブランドは None。"""
    key = resolver.resolve(Item("", brand_id, brand, product_name, None, None, None, None))
    if not key or key.startswith("other:"):
        return None
    return resolver.display.get(key)


def model_from_name(
    resolver: BrandResolver, product_name: str | None, brand_names: list[str]
) -> str | None:
    """商品名の中の型番らしき語が1つだけなら、それを型番とする（2つ以上なら決めない）。

    ブランド名に含まれる語（「PIER39」など）は除く。
    """
    words = {
        re.sub(r"[^0-9A-Z]", "", unicodedata.normalize("NFKC", b).upper()) for b in brand_names
    }
    for b in brand_names:
        canon = resolver.by_name.get(brand_key(b))
        if canon:
            words |= {
                re.sub(r"[^0-9A-Z]", "", unicodedata.normalize("NFKC", w).upper())
                for w, c in resolver.by_name.items()
                if c == canon
            }
    words.discard("")
    toks = [t for t in name_model_tokens(product_name) if not any(t in w for w in words)]
    return toks[0] if len(toks) == 1 else None


_SALE_NAME_RE = re.compile(r"SALE|セール|\d{1,2}\s*%\s*OFF|値下|割引|OUTLET|アウトレット", re.I)


def _ts(v: int | None) -> datetime | None:
    return datetime.fromtimestamp(v, UTC) if v else None


def sale_info(price: int | None, label, product_name: str | None) -> SaleInfo | None:
    """price: hit.price、label: YPriceLabel | None。"""
    name = unicodedata.normalize("NFKC", product_name or "")
    if label is not None:
        reg, disc, fixed = label.default_price, label.discounted_price, label.fixed_price
        if reg and disc and 0 < disc < reg:
            return SaleInfo(
                kind="sale",
                discount_rate=round((1 - disc / reg) * 100),
                regular_price=reg,
                sale_price=disc,
                list_price=fixed,
                period_start=_ts(label.period_start),
                period_end=_ts(label.period_end),
            )
        if fixed and price and 0 < price < fixed:
            return SaleInfo(
                kind="below_list",
                discount_rate=round((1 - price / fixed) * 100),
                regular_price=reg,
                list_price=fixed,
            )
    if _SALE_NAME_RE.search(name):
        return SaleInfo(kind="label_only")
    return None
