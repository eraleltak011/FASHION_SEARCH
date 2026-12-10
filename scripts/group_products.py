"""同じ商品の出品をグループにまとめ直す（DBだけで処理。Yahoo! API は呼ばない）。

- 機械的に決められるもの（JAN一致・同じブランドで型番一致・判断記録で「同じ」）は自動でまとめる
- 迷うもの（型番の頭だけ一致・商品名が似ている）は group_candidates に未確定として積む
  → scripts/group_review.py で確認・判断する（スキル /resolve-groups）
収集・再処理のあとに実行する。
  docker compose run --rm app python scripts/group_products.py
"""

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml  # noqa: E402

from app.category_master import get_master  # noqa: E402
from app.grouping import BrandResolver, Item, build_groups, norm_model  # noqa: E402
from app.main import get_service  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    repo = get_service().repo
    master = get_master()
    brands = yaml.safe_load((ROOT / "config/brands.yaml").read_text(encoding="utf-8"))["brands"]
    resolver = BrandResolver(brands)
    rows = repo.grouping_rows()
    items, extra = [], {}
    for key, bid, brand, name, model, jan, price, cond, cat, shop, image, msrc in rows:
        top = master.group(cat) if cat and cat in master.nodes else None
        items.append(Item(key, bid, brand, name, model, jan, price, cond, top, shop, msrc))
        extra[key] = (brand, name, model, price, shop, image)
    decisions = repo.group_decisions()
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

    multi = [g for g in result.groups if len(g.members) > 1]
    methods = Counter(g.method for g in multi)
    reasons = Counter(c.reason.split(":")[0] for c in result.candidates)
    print(f"商品 {len(items)} 件 → グループ {len(result.groups)} 件")
    print(
        f"  2件以上をまとめたグループ: {len(multi)} 件（{sum(len(g.members) for g in multi)} 商品）"
    )
    print(f"  まとめた理由: {dict(methods)}")
    print(f"  未確定の候補: {len(result.candidates)} 組 {dict(reasons)}")
    print(f"  判断記録: {len(decisions)} 件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
