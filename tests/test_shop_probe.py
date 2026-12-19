"""shop-probe: URL からカラーミーか Shopify かを見分け、設定の1行の案を出す（架空の店・respx）。"""

from __future__ import annotations

import json

import httpx
import respx

from collection.shop_probe import (
    config_line,
    detect,
    external_links,
    page_name,
    probe_url,
    shop_slug,
)

UA = "test-agent"


def test_detect_and_names():
    assert detect('<script src="//cdn.shopify.com/s/x.js"></script>') == "shopify"
    assert detect('<img src="https://img21.shop-pro.jp/PA01/x.jpg">') == "colorme"
    assert detect("<html>ふつうのページ</html>") is None
    assert shop_slug("https://celstore.shop-pro.jp/") == "celstore"
    assert shop_slug("https://www.celstore.jp") == "celstore"
    assert shop_slug("https://store-maiden.com/") == "store-maiden"
    assert page_name("<title>TEST STORE | 公式通販</title>") == "TEST STORE"
    links = external_links(
        '<a href="https://www.moved.example">新しい店</a>', "https://old.example"
    )
    assert links == ["https://www.moved.example"]


def test_config_line_suggests_brand_rules():
    line = config_line("shopify", "https://shop.example/?x=1", "SHOP", {"vendors": {"SHOP": 3}})
    assert line == ('- {id: sp-example, name: SHOP, url: "https://shop.example/", '
                    'condition: new, brand_ignore: ["SHOP"]}')  # fmt: skip
    cm = config_line(
        "colorme", "https://abc.shop-pro.jp", None, {"recommend_brand_from": ["name_slash"]}
    )
    assert cm == ('- {id: cm-abc, name: abc, url: "https://abc.shop-pro.jp/", condition: new, '
                  "brand_from: [name_slash]}")  # fmt: skip


@respx.mock
def test_probe_url_moved_shop_lists_links():
    base = "https://old.example"
    respx.get(f"{base}/robots.txt").mock(return_value=httpx.Response(200, text="User-agent: *\n"))
    respx.get(f"{base}/").mock(
        return_value=httpx.Response(
            200, text='<title>移転しました</title><a href="https://new.example">新しい店</a>'
        )
    )
    res = probe_url(base, user_agent=UA)
    assert res["platform"] is None and res["links"] == ["https://new.example"]
    assert res["requests"] == 2 and "config_line" not in res


@respx.mock
def test_probe_url_shopify_runs_shopify_probe():
    base = "https://sp.example"
    robots = httpx.Response(200, text="User-agent: *\nDisallow: /cart\n")
    respx.get(f"{base}/robots.txt").mock(return_value=robots)
    respx.get(f"{base}/").mock(
        return_value=httpx.Response(
            200, text='<title>SP SHOP</title><link href="//cdn.shopify.com/a.css">'
        )
    )
    products = {"products": [{"id": 1, "title": "コート", "vendor": "BRAND A", "variants": []}]}
    respx.get(f"{base}/products.json").mock(
        return_value=httpx.Response(200, text=json.dumps(products))
    )
    res = probe_url(base, user_agent=UA)
    assert res["platform"] == "shopify" and res["config_file"] == "config/shopify_shops.yaml"
    assert res["probe"]["page1_products"] == 1
    assert res["config_line"].startswith("- {id: sp-sp, name: SP SHOP,")


@respx.mock
def test_probe_url_respects_robots():
    base = "https://no.example"
    respx.get(f"{base}/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: *\nDisallow: /\n")
    )
    res = probe_url(base, user_agent=UA)
    assert res["robots"] == "disallowed" and res["requests"] == 1
