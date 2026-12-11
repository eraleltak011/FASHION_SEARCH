"""Shopify の商品のブランド（vendor）を付け直す・マスタにないブランドを自動で追加する。

Shopify には商品ごとに vendor（ブランド）がある。カラーミーと同じく（2026-12-10 ユーザー判断）、
マスタにないブランドは brand_additions に追加して表示する（同じ店で2件以上ある名前だけ）。
店の名前・「USED&VINTAGE」のようなブランドでない vendor は、店ごとの brand_ignore で除く。
「PH.D.(常設委託)」のような末尾の括弧書きは外して読む（colorme.brands.clean と同じ）。
"""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from app.masters import Masters
from collection.colorme.brands import register_brands as _register
from collection.repository import CollectionRepository
from collection.shopify.convert import vendor_brand

PROVIDER = "shopify"


def refresh_brands(
    db: CollectionRepository, ignore_by_shop: dict[str, tuple[str, ...]], masters: Masters
) -> int:
    """保存済みの Shopify の商品のブランドを、今のマスタ・brand_ignore で付け直す。"""
    from collection.processors.common import content_hash

    changed = 0
    with db.connect() as conn, conn.transaction():
        rows = conn.execute(
            "SELECT product_id, external_shop_id, raw_json FROM raw_products WHERE provider = %s",
            (PROVIDER,),
        ).fetchall()
        for pid, shop, hit in rows:
            sp = hit.get("_shopify") or {}
            brand = vendor_brand(sp.get("vendor"), ignore_by_shop.get(shop, ()), masters, None)
            if (hit.get("brand") or {}).get("name", "") == brand:
                continue
            hit = {**hit, "brand": {"name": brand}}
            conn.execute(
                "UPDATE raw_products SET raw_json = %s, brand_name = %s, content_hash = %s "
                "WHERE provider = %s AND product_id = %s",
                (Jsonb(hit), brand or None, content_hash(hit), PROVIDER, pid),
            )
            changed += 1
    return changed


def register_brands(
    db: CollectionRepository, masters: Masters, *, ignore: dict[str, tuple[str, ...]]
) -> list[str]:
    return _register(db, masters, ignore=ignore, provider=PROVIDER)


def shop_ignores(shops: list[Any]) -> dict[str, tuple[str, ...]]:
    return {s.id: s.brand_ignore for s in shops}
