"""colorme-probe（カラーミーの店の下調べ）のテスト。実サイトには繋がない（respx と架空のページ）。DB なし。"""

from __future__ import annotations

import json

import httpx
import respx

from collection.cli import colorme_probe
from collection.colorme.fetcher import ShopFetcher
from collection.colorme.probe import probe_shop, text_boxes

BASE = "https://shop.example.test"
ROBOTS = "User-agent: *\nDisallow: /?mode=srh\n"

TOP = """<html><body><nav>
<a href="/?mode=cate&cbid=1&csid=0">ブランドA</a>
<a href="/?mode=cate&cbid=4&csid=0">BRANDB women's</a>
<a href="/?mode=cate&cbid=2&csid=0">TOPS</a>
<a href="/?mode=cate&cbid=3&csid=0">アウター</a>
</nav></body></html>"""

LISTING = """<ul>
<li><a href="?pid=11">a</a><span class="soldout">SOLD OUT</span></li>
<li><a href="?pid=12">b</a></li>
<li><a href="?pid=13">c</a></li>
<li><a href="?pid=14">d</a></li>
</ul>"""


def product(pid: int, name: str, desc: str | None, box: str = "product__explain") -> str:
    data = {
        "product": {
            "id": pid,
            "name": name,
            "sales_price_including_tax": 10000,
            "category": {"id_big": 1, "id_small": 0},
        }
    }
    body = f'<div class="{box}"><p>{desc}</p></div>' if desc else ""
    return f"""<html><head><title>{name}</title></head><body>
<nav><a href="/?mode=cate&cbid=1&csid=0">ブランドA</a></nav>{body}
<script>var Colorme = {json.dumps(data)};</script></body></html>"""


def fetcher() -> ShopFetcher:
    return ShopFetcher(BASE, user_agent="test-agent", sleep=lambda _: None, backoff=0.0)


def mock_shop(products: dict[int, str]) -> None:
    # 商品ページ・一覧を先に登録する（"/" のルートは ?pid= にも当たる）
    for pid, html in products.items():
        respx.get(f"{BASE}/", params={"pid": str(pid)}).mock(
            return_value=httpx.Response(200, text=html)
        )
    respx.get(url__regex=rf"{BASE}/\?mode=cate.*").mock(
        return_value=httpx.Response(200, text=LISTING)
    )
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    respx.get(f"{BASE}/").mock(return_value=httpx.Response(200, text=TOP))


@respx.mock
def test_probe_reports_listing_soldout_desc_and_brand_rules():
    mock_shop(
        {
            12: product(12, "Foo Bar / ウールコート", "着丈 100cm 身幅 50cm 素材: ウール100%"),
            13: product(13, "Foo Bar / シャツ", "綿100%。" + "あ" * 60),
        }
    )
    res = probe_shop(BASE + "/", pages=2, user_agent="test-agent", fetcher=fetcher())
    assert res["robots"] == "ok"
    assert res["listing_method"] == "listing"
    # 服のカテゴリ（TOPS / アウター）を見る。ブランドらしいのは「ブランドA」だけ
    assert res["listed_category"] in ("TOPS", "アウター")
    assert res["categories"]["brand_like_examples"] == ["ブランドA", "BRANDB women's"]
    assert res["soldout_marks"]["soldout"] == 1 and res["soldout_marks"]["listed"] == 4
    # 在庫切れ（11）は飛ばして 12・13 を見る
    assert [p["pid"] for p in res["products"]] == ["12", "13"]
    p12, p13 = res["products"]
    assert p12["measurements"] and p12["material"]
    assert not p13["measurements"] and p13["material"]
    assert len(p13["desc_head"]) <= 41  # 説明文は40文字まで
    assert res["brand_rules"]["name_slash"] == {"read": 2, "of": 2, "examples": ["Foo Bar"] * 2}
    assert res["brand_rules"]["category"]["read"] == 2
    assert p12["category"] == "ブランドA"
    assert res["recommend_brand_from"] == ["name_slash", "category"]
    assert res["requests"] == 5  # robots・トップ・一覧・商品2件


@respx.mock
def test_probe_lists_text_boxes_when_no_description():
    html = product(12, "シャツ", None).replace(
        "</nav>", '</nav><div class="item-body"><p>' + "説明" * 40 + "</p></div>"
    )
    mock_shop({12: html, 13: html})
    res = probe_shop(BASE, pages=1, user_agent="test-agent", fetcher=fetcher())
    p = res["products"][0]
    assert p["desc_len"] == 0
    assert p["text_boxes"][0]["box"] == ".item-body"
    assert any("説明文が取れない" in c for c in res["check"])


@respx.mock
def test_probe_uses_sitemap_without_categories():
    sm = "".join(f"<url><loc>{BASE}/?pid={p}</loc></url>" for p in (1, 2, 3))
    respx.get(f"{BASE}/sitemap.xml").mock(return_value=httpx.Response(200, text=f"<u>{sm}</u>"))
    respx.get(f"{BASE}/", params={"pid": "3"}).mock(
        return_value=httpx.Response(200, text=product(3, "[BRANDX] コート", "着丈 90cm"))
    )
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    respx.get(f"{BASE}/").mock(return_value=httpx.Response(200, text="<html></html>"))
    res = probe_shop(BASE, pages=1, user_agent="test-agent", fetcher=fetcher())
    assert res["listing_method"] == "sitemap" and res["sitemap_items"] == 3
    assert res["products"][0]["pid"] == "3"  # 新しい順（pid の大きい方）
    assert res["brand_rules"]["name_square"]["examples"] == ["BRANDX"]


@respx.mock
def test_probe_stops_when_robots_disallows():
    respx.get(f"{BASE}/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: ClaudeBot\nDisallow: /\n")
    )
    top = respx.get(f"{BASE}/")
    res = probe_shop(BASE, user_agent="test-agent", fetcher=fetcher())
    assert res["robots"] == "disallowed"
    assert res["requests"] == 1 and not top.called


def test_cli_rejects_non_https(capsys):
    assert colorme_probe("http://shop.example.test", 3) == 1
    assert "https" in capsys.readouterr().out


def test_text_boxes_picks_innermost():
    html = '<div id="wrap"><div class="desc-x">' + "日本語" * 30 + "</div><p>短い</p></div>"
    assert text_boxes(html)[0]["box"] == ".desc-x"
