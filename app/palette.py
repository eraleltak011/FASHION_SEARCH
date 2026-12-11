"""在庫のカラーパレット（2026-12-11）: 同じ商品の出品を合わせた「買える色」。

出品ごとの色（色の系統。config/color_families.yaml）と、その色に在庫があると言えるか:
- 売り切れの出品は使わない
- 色×サイズの在庫が取れていて色の区別がある → 在庫のあるバリエーションの色（在庫あり）
- 色が1つだけの出品が在庫あり → その色（在庫あり。色違いを別の出品にしている店）
- 色が複数あり色ごとの在庫が分からない → それぞれの色（在庫は分からない）
  商品全体の在庫から色ごとの在庫を推測しない
- 色が読めていない出品は使わない
"""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel

from app.colors import color_families, load_colors
from app.models.product import Product
from app.variants import color_stock_known


class PaletteColor(BaseModel):
    id: str  # 系統の ID（color_family=black の値）
    label: str
    swatch: str
    in_stock: bool  # True: 在庫あり / False: 色はあるが在庫は分からない


def listing_colors(p: Product) -> tuple[list[str], bool]:
    """出品の色の系統（保存名）と、その色に在庫があると言えるか。"""
    if p.availability.item_in_stock is not True:
        return [], False
    if color_stock_known(p.variants_status, ((v.color, v.in_stock) for v in p.variants)):
        names: dict[str, None] = {}
        for v in p.variants:
            if v.in_stock is True and v.color:
                for f in v.families or color_families([v.color]):
                    names.setdefault(f)
        return list(names), True
    fams = list(p.color_families)
    return fams, len(fams) == 1


def palette(products: Iterable[Product]) -> list[PaletteColor]:
    """出品を合わせたパレット（系統の辞書の順。在庫ありがどれか1つでもあれば在庫あり）。"""
    state: dict[str, bool] = {}
    for p in products:
        names, known = listing_colors(p)
        for n in names:
            state[n] = state.get(n, False) or known
    return [
        PaletteColor(id=f.id, label=f.label, swatch=f.swatch, in_stock=state[f.name])
        for f in load_colors().families
        if f.name in state
    ]


def listing_family_ids(p: Product) -> list[str]:
    """出品の色の系統の ID（商品ページで色を選んだときの絞り込み用）。"""
    names = set(listing_colors(p)[0])
    return [f.id for f in load_colors().families if f.name in names]
