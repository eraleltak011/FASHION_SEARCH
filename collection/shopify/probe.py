"""Shopify の店の下調べ（python -m collection shopify-probe）。DB は使わない・書かない。

店を config/shopify_shops.yaml に足す前に、2回だけ取って短くまとめる:
robots.txt（/products.json を取ってよいか・関係する規則・Crawl-delay）→
`/products.json?limit=250&page=1`（JSON が取れるか・件数・vendor・product_type・tags・在庫・
値引き・説明文に寸法や素材の語があるか・バリエーションの項目名）。

429 が来たら待たずに止めて、Retry-After を報告する（下調べで店に負荷をかけない）。
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from collection.colorme.probe import MATERIAL_RE, MEASURE_RE, short
from collection.shopify import parser
from collection.shopify.fetcher import (
    BlockedError,
    ForbiddenError,
    RateLimitedError,
    ShopifyFetcher,
)

PAGE = "/products.json?limit=250&page=1"


def probe_shop(url: str, *, user_agent: str, fetcher: ShopifyFetcher | None = None):
    base = url.split("?")[0].rstrip("/")
    f = fetcher or ShopifyFetcher(base, user_agent=user_agent, rate_retries=0)
    res: dict[str, Any] = {"url": base}
    try:
        try:
            robots = f.load_robots()
        except ForbiddenError as e:
            return {**res, "robots": "forbidden", "message": str(e), "requests": f.requests}
        except BlockedError as e:
            return {**res, "robots": "error", "message": str(e), "requests": f.requests}
        res["robots_agents"] = sorted({a for g in robots.groups for a in g.agents})
        res["crawl_delay"] = max(
            (d for a in (f.ua, "ClaudeBot") if (d := robots.crawl_delay(a))), default=None
        )
        res["min_interval_sec"] = f.min_interval
        if not f.allowed(PAGE) or not f.allowed("/products.json?limit=250&page=2"):
            res["robots"] = "disallowed"
            res["message"] = "robots.txt で /products.json が禁止。取得しない"
            res["requests"] = f.requests
            return res
        res["robots"] = "ok"
        r = f.get_json(PAGE)
        items = parser.products(r.data)
        res["products_json"] = {"status": r.status, "is_shopify_json": items is not None}
        if items is None:
            res["check"] = ["/products.json が Shopify の JSON ではない → 取らない（相談する）"]
            res["requests"] = f.requests
            return res
        res.update(_summary(items))
        res["check"] = _checks(res)
        res["requests"] = f.requests
        return res
    except RateLimitedError as e:
        return {**res, "error": "rate_limited", "message": str(e), "requests": f.requests}
    except ForbiddenError as e:
        return {**res, "error": "forbidden", "message": str(e), "requests": f.requests}
    except BlockedError as e:
        return {**res, "error": "blocked", "message": str(e), "requests": f.requests}
    finally:
        if fetcher is None:
            f.close()


def _summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    vendors = Counter(str(p.get("vendor") or "").strip() for p in items)
    types = Counter(str(p.get("product_type") or "").strip() for p in items)
    tags = Counter(t for p in items for t in parser.tags_of(p))
    opts = Counter(n for p in items for n in parser.option_names(p))
    stock = Counter(str(parser.available(p)) for p in items)
    texts = [parser.text_of(p.get("body_html")) for p in items]
    discounted = 0
    for p in items:
        for v in parser.variants_of(p):
            try:
                if float(v.get("compare_at_price") or 0) > float(v.get("price") or 0):
                    discounted += 1
                    break
            except (TypeError, ValueError):
                continue
    created = sorted(str(p.get("created_at") or "") for p in items if p.get("created_at"))
    return {
        "page1_products": len(items),
        "maybe_more_pages": len(items) >= 250,
        "vendors": dict(vendors.most_common(20)),
        "vendor_kinds": len(vendors),
        "product_types": dict(types.most_common(20)),
        "tags_top": dict(tags.most_common(20)),
        "option_names": dict(opts.most_common(10)),
        "in_stock": dict(stock),
        "discounted": discounted,
        "with_images": sum(1 for p in items if parser.image_urls(p)),
        "description": {
            "nonempty": sum(1 for t in texts if t),
            "measurements": sum(1 for t in texts if MEASURE_RE.search(t)),
            "material": sum(1 for t in texts if MATERIAL_RE.search(t)),
            "examples": [short(t, 60) for t in texts if t][:3],
        },
        "created_at": {
            "oldest": created[0] if created else None,
            "newest": created[-1] if created else None,
        },
        "has_published_at": sum(1 for p in items if p.get("published_at")),
        "names": [str(p.get("title") or "") for p in items[:10]],
    }


def _checks(res: dict[str, Any]) -> list[str]:
    out = []
    if not res["page1_products"]:
        out.append("商品が0件（非公開・別の URL の店？）")
        return out
    v = res["vendors"]
    if len(v) == 1:
        out.append(f"vendor が1種類だけ（{next(iter(v))}）→ 店の名前なら brand_ignore に入れる")
    if "" in v:
        out.append("vendor が空の商品がある → ブランドは空欄（推測しない）")
    if not res["description"]["measurements"]:
        out.append("説明文に寸法の語がない → 寸法が画像だけでないか確かめる")
    if "None" in res["in_stock"]:
        out.append("available が書かれていない商品がある → 在庫は unknown")
    return out
