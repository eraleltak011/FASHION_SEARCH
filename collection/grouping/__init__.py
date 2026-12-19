"""同じ商品のまとめ（app/grouping.py の判定）を DB に反映する。API は呼ばない。

- 入力（ブランド・商品名・型番・JAN・状態・カテゴリ・店舗・判断記録）が前回と同じなら、まとめ直さず
  グループの価格帯だけを更新する（価格だけの変更で判定をやり直さない）
- 価格は候補を出す条件（価格の比）に使うので、前回のまとめ直しから REBUILD_HOURS たったら、
  入力が同じでもまとめ直す（判断記録はそのまま使うので、同じ組を再び判断する必要はない）
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from app.brand_master import load_brands
from app.brand_master import signature as brand_signature
from app.category_master import get_master
from app.grouping import BrandResolver, Item, build_groups, norm_model
from app.storage.repository import Repository
from collection.config import stable_hash
from collection.processors.common import _file_hashes
from collection.repository import CollectionRepository

REBUILD_HOURS = 24
GROUPING_FILES = (
    "app/grouping.py",
    "config/category_master.yaml",
    "config/color_families.yaml",  # 色違いの判定に使う
)
META_KEY = "grouping"


def signature(rows: list[tuple], decisions: dict) -> str:
    # 価格（6番目）と画像（11番目）は入れない
    inputs = sorted(
        (r[0], r[1], r[2], r[3], r[4], r[5], r[7], r[8], r[9], r[11], sorted(r[12] or []))
        for r in rows
    )
    return stable_hash(
        {
            "rows": stable_hash(inputs, n=32),
            "decisions": stable_hash(sorted(f"{a}|{b}|{d}" for (a, b), d in decisions.items())),
            "rules": _file_hashes(GROUPING_FILES),
            "brands": brand_signature(),  # ブランドマスタ（DB）の名前・別名・ID
        },
        n=32,
    )


def refresh_prices(repo: Repository) -> int:
    with repo.connect() as conn, conn.transaction():
        return conn.execute(
            """
            UPDATE product_groups g SET min_price = s.mn, max_price = s.mx
            FROM (SELECT group_id,
                         -- 価格の幅は買える（在庫ありの）出品で。全部売り切れなら全出品で
                         coalesce(min(price) FILTER (WHERE in_stock), min(price)) mn,
                         coalesce(max(price) FILTER (WHERE in_stock), max(price)) mx
                  FROM products WHERE group_id IS NOT NULL GROUP BY group_id) s
            WHERE g.id = s.group_id
              AND (g.min_price IS DISTINCT FROM s.mn OR g.max_price IS DISTINCT FROM s.mx)
            """
        ).rowcount


def run_grouping(
    repo: Repository, db: CollectionRepository, *, force: bool = False
) -> dict[str, Any]:
    rows = repo.grouping_rows()
    decisions = repo.group_decisions()
    sig = signature(rows, decisions)
    prev = db.meta(META_KEY) or {}
    fresh = prev.get("at") and datetime.fromisoformat(prev["at"]) > datetime.now(UTC) - timedelta(
        hours=REBUILD_HOURS
    )
    if not force and prev.get("signature") == sig and fresh:
        return {"rebuilt": False, "price_refreshed": refresh_prices(repo), "products": len(rows)}

    master = get_master()
    resolver = BrandResolver(load_brands())  # ブランドマスタ（DB）
    items, extra = [], {}
    for key, bid, brand, name, model, jan, price, cond, cat, shop, image, msrc, fams in rows:
        top = master.group(cat) if cat and cat in master.nodes else None
        items.append(
            Item(
                key,
                bid,
                brand,
                name,
                model,
                jan,
                price,
                cond,
                top,
                shop,
                msrc,
                frozenset(fams or []),
            )
        )
        extra[key] = (brand, name, model, price, shop, image)
    result = build_groups(items, resolver, decisions)

    pending = {k for c in result.candidates for k in (c.a, c.b)}
    groups, assignments = [], []
    for g in result.groups:
        offers = sorted((extra[k] for k in g.members), key=lambda e: (e[3] is None, e[3] or 0))
        cheapest = offers[0]
        prices = [o[3] for o in offers if o[3] is not None]
        groups.append(
            {
                "group_key": g.key,
                "method": g.method,
                "brand": cheapest[0],
                "model_number": next((o[2] for o in offers if norm_model(o[2])), None),
                "name": cheapest[1],
                "image_url": cheapest[5],
                "min_price": min(prices) if prices else None,
                "max_price": max(prices) if prices else None,
                "offer_count": len(offers),
                "shop_count": len({o[4] for o in offers}),
            }
        )
        for k in g.members:
            status = (
                "pending" if k in pending else ("single" if g.method == "single" else "confirmed")
            )
            assignments.append((k, g.key, g.method, status))
    repo.save_groups(groups, assignments, result.candidates)
    refresh_prices(repo)  # 価格の幅は在庫ありの出品で（上の min/max は全出品）
    db.set_meta(META_KEY, {"signature": sig, "at": datetime.now(UTC).isoformat()})

    multi = [g for g in result.groups if len(g.members) > 1]
    return {
        "rebuilt": True,
        "products": len(items),
        "groups": len(result.groups),
        "multi_groups": len(multi),
        "multi_products": sum(len(g.members) for g in multi),
        "methods": dict(Counter(g.method for g in multi)),
        "candidates": len(result.candidates),
        "candidate_reasons": dict(Counter(c.reason.split(":")[0] for c in result.candidates)),
        "decisions": len(decisions),
    }
