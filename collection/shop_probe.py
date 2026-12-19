"""店の URL から、カラーミーか Shopify かを見分けて下調べする（python -m collection shop-probe）。

DB は使わない・書かない。robots.txt に従い、トップページを1回取って見分けたあと、
それぞれの下調べ（colorme-probe / shopify-probe）を行い、設定ファイルに足す1行の案を出す。
案は案のまま（設定ファイルは書き換えない）。ブランドの読み方・condition は人が確かめて決める。

見分け方（トップページの HTML）:
- Shopify: `cdn.shopify.com`・`Shopify.shop`・`shopify-section` のどれか
- カラーミー: `shop-pro.jp`・`var Colorme`・`colorme` の画像・スクリプト
- どちらでもない: 別のサイトに移った店（C.E.L.STORE は shop-pro.jp に移転の案内だけが残っていた）
  のこともあるので、ページ内の外部リンクを出す
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from collection.colorme.fetcher import BlockedError, ShopFetcher

SHOPIFY_RE = re.compile(r"cdn\.shopify\.com|Shopify\.shop\b|shopify-section", re.I)
COLORME_RE = re.compile(r"shop-pro\.jp|var Colorme\b|colorme", re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_HREF_RE = re.compile(r'href="(https?://[^"]+)"', re.I)
_ID_DROP = {"www", "shop", "store", "online", "onlinestore", "jp", "com", "net", "shop-pro"}


def detect(html: str) -> str | None:
    """トップページの HTML → "shopify" / "colorme" / None（分からない）。"""
    if SHOPIFY_RE.search(html):
        return "shopify"
    if COLORME_RE.search(html):
        return "colorme"
    return None


def shop_slug(url: str) -> str:
    """URL のホスト名から id の候補（celstore.shop-pro.jp・www.celstore.jp → celstore）。"""
    host = (urlsplit(url).hostname or "").lower()
    labels = [x for x in host.split(".") if x and x not in _ID_DROP]
    return re.sub(r"[^a-z0-9-]", "", labels[0]) if labels else "shop"


def page_name(html: str) -> str | None:
    """<title> の先頭（「店名 | 説明」「店名 - 説明」の店名）。"""
    m = _TITLE_RE.search(html)
    if not m:
        return None
    t = re.sub(r"\s+", " ", m.group(1)).strip()
    return re.split(r"\s+[|｜\-–—]\s+", t)[0].strip() or None


def external_links(html: str, base: str, limit: int = 5) -> list[str]:
    host = urlsplit(base).hostname
    seen: list[str] = []
    for u in _HREF_RE.findall(html):
        if urlsplit(u).hostname not in (host, None) and u not in seen:
            seen.append(u)
    return seen[:limit]


def config_line(platform: str, url: str, name: str | None, probe: dict[str, Any]) -> str:
    """設定ファイルに足す1行の案（YAML のフロースタイル。既存の行と同じ形）。"""
    prefix = {"colorme": "cm", "shopify": "sp"}[platform]
    base = url.split("?")[0].rstrip("/") + "/"
    parts = [
        f"id: {prefix}-{shop_slug(url)}",
        f"name: {name or shop_slug(url)}",
        f'url: "{base}"',
        "condition: new",
    ]
    if platform == "colorme" and (rec := probe.get("recommend_brand_from")):
        parts.append(f"brand_from: [{', '.join(rec)}]")
    if platform == "shopify":
        vendors = probe.get("vendors") or {}
        if len(vendors) == 1 and (v := next(iter(vendors))):
            parts.append(f'brand_ignore: ["{v}"]')
    return "- {" + ", ".join(parts) + "}"


def probe_url(url: str, *, user_agent: str, pages: int = 3) -> dict[str, Any]:
    from collection.colorme.probe import probe_shop as colorme_probe
    from collection.shopify.probe import probe_shop as shopify_probe

    base = url.split("?")[0].rstrip("/")
    f = ShopFetcher(base, user_agent=user_agent, retries=0)
    res: dict[str, Any] = {"url": base}
    try:
        f.load_robots()
        if not f.allowed(f"{base}/"):
            return {**res, "robots": "disallowed", "requests": f.requests,
                    "message": "robots.txt でトップページが禁止。取らない"}  # fmt: skip
        top = f.get("/")
    except BlockedError as e:
        return {**res, "robots": "error", "message": str(e), "requests": f.requests}
    finally:
        f.close()
    platform = detect(top.text)
    name = page_name(top.text)
    res.update({"robots": "ok", "status": top.status, "platform": platform, "name": name})
    res["requests"] = f.requests
    if platform is None:
        res["links"] = external_links(top.text, base)
        res["check"] = [
            "カラーミーでも Shopify でもない（移転した店なら links の先で shop-probe をやり直す）"
        ]
        return res
    if platform == "colorme":
        probe = colorme_probe(base, pages=pages, user_agent=user_agent)
        config = "config/colorme_shops.yaml"
    else:
        probe = shopify_probe(base, user_agent=user_agent)
        config = "config/shopify_shops.yaml"
    res["requests"] += probe.get("requests") or 0
    res["probe"] = probe
    res["config_file"] = config
    res["config_line"] = config_line(platform, base, name, probe)
    res["next"] = (
        f"案の行を {config} に足す（name・condition・ブランドの読み方は確かめてから）→ "
        f"python -m collection {platform} --shop <id> --dry-run"
    )
    return res
