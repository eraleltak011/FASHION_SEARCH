"""カラーミーショップの収集のテスト。実サイトには繋がない（respx と架空のページ）。"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from collection.colorme.collector import (
    ColormeConfig,
    ColormeShop,
    ColormeStore,
    ShopCollector,
    reread_list_prices,
)
from collection.colorme.convert import clean_name, in_stock, price_label, to_hit
from collection.colorme.fetcher import BlockedError, ShopFetcher
from collection.colorme.parser import (
    decode,
    list_price,
    listing,
    page_title,
    parse_product,
    sitemap_pids,
    top_categories,
)
from collection.processors.common import raw_row_from_hit
from collection.repository import CollectionRepository

BASE = "https://shop.example-colorme.test"
ROBOTS = """User-agent: *
Disallow: /cart/

User-agent: ClaudeBot
Disallow: /cart/
Disallow: /*?mode=srh
"""


def product_html(pid: int, name: str, *, stocks=(0, 2), control="option", desc=None) -> str:
    data = {
        "page": "product",
        "inventory_control": control,
        "product": {
            "id": pid,
            "name": name,
            "model_number": "T-001",
            "stock_num": sum(stocks),
            "sales_price": 10000,
            "sales_price_including_tax": 11000,
            "variants": [
                {"id": i + 1, "option1_value": s, "option2_value": "", "stock_num": n}
                for i, (s, n) in enumerate(zip(("S", "M"), stocks, strict=False))
            ],
            "category": {"id_big": 501, "id_small": 0},
        },
    }
    desc = desc or "ウエスト 80cm 股下 75cm<br>素材：コットン100%"
    return f"""<html><head><meta charset="EUC-JP"><title>{name} - テスト店</title>
<meta property="og:image" content="https://img.example/{pid}.jpg"></head><body>
<nav><a href="/?mode=cate&cbid=501&csid=0">PANTS</a></nav>
<div class="product__explain"><p>架空のパンツです。</p><p>{desc}</p>
<script>var x = 1;</script></div>
<script>var Colorme = {json.dumps(data)};</script></body></html>"""


def sitemap(*pids: int) -> str:
    locs = "".join(f"<url><loc>{BASE}/?pid={p}</loc></url>" for p in pids)
    return f"<urlset>{locs}<url><loc>{BASE}/?mode=cate&amp;cbid=501&amp;csid=0</loc></url></urlset>"


CFG = ColormeConfig(shops=(), user_agent="test-agent", min_interval_sec=1.0, max_parallel=1)
SHOP = ColormeShop(id="cm-test", name="テスト店", url=BASE + "/")


def fetcher() -> ShopFetcher:
    return ShopFetcher(BASE, user_agent="test-agent", sleep=lambda _: None, backoff=0.0)


def test_parse_product_and_hit():
    html = product_html(10, "<font color=red>SALE</font>テスト イージーパンツ")
    page = parse_product(decode(html.encode("euc-jp"), "text/html; charset=EUC-JP"))
    assert page is not None and page.pid == "10"
    assert "ウエスト 80cm" in page.description and "var x" not in page.description
    assert page.categories == {"501": "PANTS"} and page.image_url.endswith("/10.jpg")
    assert in_stock(page) is True
    hit = to_hit(page, seller_id="cm-test", shop_name="テスト店", base_url=BASE + "/",
                 condition="new", category_name="Pants(パンツ)")  # fmt: skip
    assert hit["name"] == "SALEテスト イージーパンツ" and hit["price"] == 11000
    assert hit["url"] == f"{BASE}/?pid=10"
    row = raw_row_from_hit(hit, __import__("datetime").datetime.now())
    assert row["product_id"] == "cm-test_10" and row["genre_name"] == "Pants(パンツ)"
    # 「ALL」のような服の種類でないカテゴリ名はジャンルにしない（「服以外」と判定されないように）
    other = to_hit(page, seller_id="cm-test", shop_name="t", base_url=BASE, condition="new",
                   category_name="ALL")  # fmt: skip
    assert other["genreCategory"] is None
    # 在庫管理なしは不明（推測しない）
    page.inventory_control = None
    assert in_stock(page) is None


def test_sitemap_pids_and_missing_json():
    assert sitemap_pids(sitemap(3, 1, 3)) == ["3", "1"]
    assert parse_product("<html>商品ではない</html>") is None
    # 説明文の枠のテンプレート違い（product__info / explanation）。foot_info は説明文ではない
    for box in ("product__info", "product_info", "explanation"):
        html = product_html(5, "P", desc="着丈 70cm").replace("product__explain", box)
        html = html.replace(
            "<nav>", '<div class="foot_info">住所と電話番号と営業時間のご案内です</div><nav>'
        )
        page = parse_product(decode(html.encode("euc-jp"), "text/html; charset=EUC-JP"))
        assert page is not None and "着丈 70cm" in (page.description or ""), box


@respx.mock
def test_robots_blocks_srh_and_full_disallow():
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    f = fetcher()
    f.load_robots()
    assert f.allowed(f"{BASE}/?pid=1")
    with pytest.raises(BlockedError):
        f.get("/?mode=srh&keyword=x")
    respx.get(f"{BASE}/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: ClaudeBot\nDisallow: /\n")
    )
    g = fetcher()
    g.load_robots()
    with pytest.raises(BlockedError):
        g.get("/sitemap.xml")  # ClaudeBot に全体を禁止している店は取らない


@respx.mock
def test_robots_wildcards_and_crawl_delay():
    """robots.txt の `*`・`$` と Crawl-delay（collection/robots.py。Shopify と同じ判定）。"""
    text = "User-agent: *\nDisallow: /*?mode=cart\nDisallow: /*.php$\nCrawl-delay: 5\n"
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(200, text=text))
    f = fetcher()
    f.load_robots()
    assert not f.allowed(f"{BASE}/shop/?mode=cart&x=1")
    assert not f.allowed(f"{BASE}/a/b.php")
    assert f.allowed(f"{BASE}/a/b.php?x=1")  # $ は末尾だけ
    assert f.allowed(f"{BASE}/?pid=1")
    assert f.min_interval == 5.0


@respx.mock
def test_retry_then_block_on_429():
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    route = respx.get(f"{BASE}/sitemap.xml").mock(return_value=httpx.Response(429))
    f = fetcher()
    f.load_robots()
    with pytest.raises(BlockedError):
        f.get("/sitemap.xml")
    assert route.call_count == 3  # 1回 + やり直し2回


def test_interval_per_shop():
    waits, now = [], [0.0]
    f = ShopFetcher(
        BASE, user_agent="t", min_interval=0.2, sleep=waits.append, clock=lambda: now[0]
    )
    f._wait()
    f._wait()
    assert waits == [1.0]  # 1秒未満は1秒に


def site(pages: dict[str, httpx.Response], top: str = "<html></html>", calls=None):
    """架空の店舗: robots・トップ・一覧・商品ページを1つのルートで返す。"""

    def handler(request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        if request.url.path == "/sitemap.xml":
            return pages.get("sitemap", httpx.Response(404))
        if calls is not None:
            calls.append(q)
        if not q:
            return httpx.Response(200, text=top)
        if q.get("mode") == "rss":
            return pages.get("rss", httpx.Response(404))
        if q.get("mode") == "cate":
            key = f"cate{q['cbid']}p{q.get('page')}"
            return pages.get(key, httpx.Response(200, text="<html/>"))
        return pages.get(f"pid{q.get('pid')}", httpx.Response(404))

    respx.get(url__startswith=BASE).mock(side_effect=handler)


def page_resp(pid: int, stocks=(0, 2)) -> httpx.Response:
    return httpx.Response(200, content=product_html(pid, f"P{pid}", stocks=stocks).encode("euc-jp"))


def listing_html(*items: tuple[int, bool]) -> str:
    cells = "".join(
        f'<li><a href="?pid={p}"><img></a><a href="?pid={p}">P{p}</a>'
        + ('<span class="prd-lst-soldout">SOLD OUT</span>' if so else "<span>11,000円</span>")
        + "</li>"
        for p, so in items
    )
    return f"<ul>{cells}</ul>"


@respx.mock
def test_sitemap_fallback_stores_raw(db):
    site({"sitemap": httpx.Response(200, text=sitemap(1, 2)), "pid1": page_resp(1)})
    cdb = CollectionRepository(db)
    store = ColormeStore(cdb)
    res = ShopCollector(SHOP, CFG, store, None, fetcher=fetcher()).run()
    assert res.status == "completed" and res.source == "sitemap" and res.stored == 1
    assert res.pages == {"stored": 1, "not_found": 1}
    with db.connect() as conn:
        name, price = conn.execute(
            "SELECT name, price FROM raw_products WHERE provider = 'colorme'"
        ).fetchone()
    assert (name, price) == ("P1", 11000)
    # 見たばかりの商品は refetch_days まで取り直さない
    assert store.due("cm-test", ["1", "2", "3"], 5, 10) == ["3"]


@respx.mock
def test_sitemap_does_not_refetch_known_sold_out(db):
    """在庫が一覧で分からない店（sitemap）は、一度売り切れと分かった商品を取り直さない。"""
    import dataclasses

    site({
        "sitemap": httpx.Response(200, text=sitemap(1, 2)),
        "pid1": page_resp(1, stocks=(0, 0)),
        "pid2": page_resp(2),
    })  # fmt: skip
    cfg = dataclasses.replace(CFG, refetch_days=0)
    store = ColormeStore(CollectionRepository(db))
    first = ShopCollector(SHOP, cfg, store, None, fetcher=fetcher()).run()
    assert first.stored == 2 and first.known_sold_out == 0
    again = ShopCollector(SHOP, cfg, store, None, fetcher=fetcher()).run()
    assert again.known_sold_out == 1 and again.due == 1  # 在庫ありの2だけ取り直す


def test_description_in_itemtext_id_box():
    """class のない <div id="itemtext"> に説明文がある古いテンプレート（架空の例）。"""
    html = product_html(7, "P").replace(
        '<div class="product__explain"><p>架空のパンツです。</p><p>ウエスト 80cm 股下 75cm<br>素材：コットン100%</p>',
        '<div id="itemtext"><div id="itemname">P</div><div id="itemdetail">SIZE</div><br>'
        "2:ウエスト 72,股下 68 (cm)<br>",
    )
    page = parse_product(decode(html.encode("euc-jp"), "text/html; charset=EUC-JP"))
    assert page is not None and "股下 68" in (page.description or "")


def test_char_refs_are_unescaped():
    """商品名・カテゴリ名の文字参照（&#352; など）は元の文字に戻す。"""
    html = '<a href="/?mode=cate&amp;cbid=1&amp;csid=0">&#352;P &amp; CO</a>'
    assert top_categories(html) == {"1": "ŠP & CO"}
    assert page_title("<title>&#352;P - TOY SHOP</title>") == "ŠP"
    assert clean_name("&#352;P | TEE &amp; CAP") == "ŠP | TEE & CAP"


def test_listing_parser():
    html = listing_html((30, False), (20, True), (10, False))
    assert listing(html) == [("30", False), ("20", True), ("10", False)]
    # 在庫切れの印がリンクのタグ自体に付くテンプレート（前の商品の枠に入れない）
    tagged = '<li><a href="?pid=2">P2</a></li><li><a class="soldout" href="?pid=1">P1</a></li>'
    assert listing(tagged) == [("2", False), ("1", True)]
    # 売り切れが画像だけのテンプレート（<div class="p-sold"><img src=".../sold.png">）
    img = (
        '<li><a href="?pid=5">P5</a><span>1,000円</span></li>'
        '<li><a href="?pid=4">P4</a><div class="p-sold"><img src="/etc/sold.png?t=1"></div></li>'
    )
    assert listing(img) == [("5", False), ("4", True)]


@respx.mock
def test_listing_skips_sold_out_and_fetches_newest_first(db):
    top = '<nav><a href="/?mode=cate&cbid=7&csid=0">Pants(パンツ)</a></nav>'
    calls: list = []
    site(
        {
            "cate7p1": httpx.Response(200, text=listing_html((30, False), (20, True), (10, False))),
            "cate7p2": httpx.Response(200, text=listing_html((5, False))),
            "rss": httpx.Response(200, text=f"<rss><link>{BASE}/?pid=40</link></rss>"),
            "pid40": page_resp(40),
            "pid30": page_resp(30),
            "pid10": page_resp(10),
            "pid5": page_resp(5),
        },
        top=top,
        calls=calls,
    )
    store = ColormeStore(CollectionRepository(db))
    res = ShopCollector(SHOP, CFG, store, None, fetcher=fetcher()).run()
    fetched = [c["pid"] for c in calls if "pid" in c]
    assert fetched == ["40", "30", "10", "5"]  # 在庫切れ(20)は取らない。新しい順
    counts = (res.categories, res.list_pages, res.listed, res.sold_out, res.rss_only)
    assert counts == (1, 3, 4, 1, 1)


@respx.mock
def test_listing_without_sold_marks_is_unknown_stock(db, monkeypatch):
    """一覧に売り切れの印を出さない店は在庫不明扱い: 売り切れと分かった商品を取り直さない。"""
    import dataclasses

    from collection.colorme import collector

    monkeypatch.setattr(collector, "NO_MARK_MIN_LISTED", 2)
    top = '<nav><a href="/?mode=cate&cbid=7&csid=0">Pants(パンツ)</a></nav>'
    site(
        {
            "cate7p1": httpx.Response(200, text=listing_html((2, False), (1, False))),
            "pid1": page_resp(1, stocks=(0, 0)),
            "pid2": page_resp(2),
        },
        top=top,
    )
    cfg = dataclasses.replace(CFG, refetch_days=0)
    store = ColormeStore(CollectionRepository(db))
    first = ShopCollector(SHOP, cfg, store, None, fetcher=fetcher()).run()
    assert first.listing_stock is False and first.stored == 2
    again = ShopCollector(SHOP, cfg, store, None, fetcher=fetcher()).run()
    assert again.known_sold_out == 1 and again.due == 1


def test_brand_rules():
    from collection.colorme.brands import extract

    assert extract(("category",), "COTTON PANTS", "Antwort[アントワート]") == "Antwort"
    # 服の種類のカテゴリはブランドではない
    assert extract(("category",), "X", "Pants(パンツ)") is None
    assert extract(("category",), "X", "ALL") is None
    assert extract(("name_slash",), "NICENESS / S.BORLAND - COAT (BLACK)", None) == "NICENESS"
    assert extract(("name_bracket",), "【MINE】REVERSIBLE JACKET", None) == "MINE"
    assert (
        extract(("name_paren",), "SUNDAYS BEST [サンデイズ ベスト] HAVE A NICE DAY", None)
        == "SUNDAYS BEST"
    )
    assert extract(("name_pipe",), "YAECA | UNISEX | COTTON SOCKS | KHAKI", None) == "YAECA"
    assert extract(("name_square",), "[RINEN][リネン][MILAN RIB CREW][BLUE]", None) == "RINEN"
    assert extract(("category",), None, "BATONER - MEN") == "BATONER"
    assert extract(("name_season",), "QUIITO（26FW）SCARF MULTI", None) == "QUIITO"
    assert extract(("name_season",), "HARUNOBUMURATA (26ss) TROUSERS", None) == "HARUNOBUMURATA"
    assert extract(("name_season",), "MARNI SWEAT", None) is None
    # 文字参照は元の文字に戻す
    assert extract(("name_pipe",), "&#352;P | TEE", None) == "ŠP"
    assert extract(("category",), None, "IMPORT PRODCTS") is None
    assert extract(("category",), None, "etc...") is None
    assert extract(("name_bracket",), "【USED】SILK JACKET", None) is None
    assert extract(("name_bracket",), "【S.F.C FW26】MILANO RIB CREW", None) == "S.F.C"
    assert extract(("name_paren",), "Mossir(モシール) PARENT(パーレント) Black", None) == "Mossir"
    assert extract(("name_paren",), "オマージュTee Stevie(スティービー)", None) is None


def test_register_brands_merges_and_skips(db):
    from datetime import UTC, datetime

    from app.masters import Masters
    from collection.colorme.brands import register_brands

    cdb = CollectionRepository(db)
    rows = []
    for i, (brand, name, genre) in enumerate(
        [
            ("Mossir", "Mossir(モシール) A", "Jacket"),
            ("Mossir", "Mossir(モシール) B", "Jacket"),
            ("MOSSIR", "MOSSIR C", "Jacket"),
            ("Mossir Hive", "Mossir Hive(ハイブ) D", "Coat"),  # 商品名まで読んだもの
            ("Mossir Hive", "Mossir Hive(ハイブ) E", "Coat"),
            ("Lightning", "Lightning(ライトニング) 1月号", "Accessory/Book(ブック)"),
            ("Lightning", "Lightning(ライトニング) 2月号", "Accessory/Book(ブック)"),
            ("Solo", "Solo(ソロ) F", "Shirt"),  # 1件だけ
            ("Original Coat", "Original Coat(オリジナル) G", "Coat"),
            ("Original Coat", "Original Coat(オリジナル) H", "Coat"),
        ]
    ):
        hit = {"code": str(i), "name": name, "brand": {"name": brand},
               "genreCategory": {"id": 1, "name": genre}, "seller": {"sellerId": "cm-test"}}  # fmt: skip
        rows.append(raw_row_from_hit(hit, datetime.now(UTC)))
    cdb.upsert_raw("colorme", rows)
    m = Masters(brand_ids=frozenset(), brand_names=frozenset())
    added = register_brands(cdb, m, ignore={"cm-test": ("Original Coat",)})
    assert added == ["Mossir"]
    with db.connect() as conn:
        sql = "SELECT aliases FROM brands WHERE name = 'Mossir' AND origin = 'auto'"
        aliases = conn.execute(sql).fetchone()[0]
    assert set(aliases) == {"MOSSIR", "モシール"}


def test_non_wear_colorme_item_is_not_published(db):
    from app.masters import Masters
    from collection.config import load_config
    from collection.processors.common import Processor

    m = Masters(brand_ids=frozenset(), brand_names=frozenset({"toy"}))
    proc = Processor(CollectionRepository(db), load_config(), masters=m)
    hit = {"code": "1", "name": "TOY / FLAT-BOTTOM FLASK (NATURAL)", "brand": {"name": "TOY"},
           "genreCategory": None, "seller": {"sellerId": "cm-test"}}  # fmt: skip
    assert proc.publish(hit) == (False, "non_wear")
    assert proc.publish({**hit, "name": "TOY / CUPRO SHIRT"}) == (True, None)


def test_unpublished_product_is_removed(db):
    """一度載った商品が、あとで服以外と判定されたら products から外れる。"""
    from datetime import UTC, datetime

    from app.masters import Masters
    from collection.config import load_config
    from collection.processors.common import Processor

    cdb = CollectionRepository(db)
    hit = {"code": "1", "name": "TOY / ROUND TRAY", "brand": {"name": "TOY"},
           "genreCategory": None, "seller": {"sellerId": "cm-test"}}  # fmt: skip
    cdb.upsert_raw("colorme", [raw_row_from_hit(hit, datetime.now(UTC))])
    m = Masters(brand_ids=frozenset(), brand_names=frozenset({"toy"}))
    proc = Processor(cdb, load_config(), masters=m)
    with db.connect() as conn:  # 以前のルールで載っていた状態を作る
        conn.execute(
            "INSERT INTO products (source, source_product_id, product, fetched_at, first_seen_at) "
            "VALUES ('colorme', %s, '{}'::jsonb, now(), now())",
            (raw_row_from_hit(hit, datetime.now(UTC))["product_id"],),
        )
    proc.run(force=True)
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM products").fetchone()[0] == 0


def test_og_description_is_used_when_desc_box_is_broken():
    """説明文の枠が崩れて読めないページは og:description を使う。枠が読めるときは枠を使う。"""
    good = product_html(1, "TEST PANTS")
    broken = good.replace('<div class="product__explain">', '<div class="other">').replace(
        "</head>",
        '<meta property="og:description" content="架空のパンツ 【1】ウエスト:70cm 股下:60cm">'
        "</head>",
    )
    assert "架空のパンツです" in parse_product(good).description
    assert parse_product(broken).description == "架空のパンツ 【1】ウエスト:70cm 股下:60cm"


@respx.mock
def test_product_html_is_kept_locally(db, tmp_path):
    """取った商品ページの HTML は gzip でローカルに残す（読み直し用）。"""
    import gzip

    site({"sitemap": httpx.Response(200, text=sitemap(1)), "pid1": page_resp(1)})
    store = ColormeStore(CollectionRepository(db))
    ShopCollector(SHOP, CFG, store, None, fetcher=fetcher(), html_dir=tmp_path).run()
    kept = tmp_path / SHOP.id / "1.html.gz"
    assert "var Colorme" in gzip.decompress(kept.read_bytes()).decode()


@respx.mock
def test_products_dropped_from_listing_are_checked_and_marked_gone(db):
    """一覧から消えた在庫ありの商品は商品ページを確かめ、404 なら在庫切れにする。
    ページがあれば（在庫あり）そのまま。一覧を全部見られなかったときは確かめない。"""
    import dataclasses

    top = '<nav><a href="/?mode=cate&cbid=7&csid=0">Pants(パンツ)</a></nav>'
    pages = {
        "cate7p1": httpx.Response(200, text=listing_html((30, False), (20, False), (10, False))),
        "pid30": page_resp(30),
        "pid20": page_resp(20),
        "pid10": page_resp(10),
    }
    site(pages, top=top)
    cfg = dataclasses.replace(CFG, refetch_days=30)
    store = ColormeStore(CollectionRepository(db))
    assert ShopCollector(SHOP, cfg, store, None, fetcher=fetcher()).run().stored == 3

    # 20 と 10 が一覧から消えた。10 はページもない（404）、20 はページがある
    pages["cate7p1"] = httpx.Response(200, text=listing_html((30, False)))
    del pages["pid10"]
    res = ShopCollector(SHOP, cfg, store, None, fetcher=fetcher()).run()
    assert (res.unlisted, res.gone, res.truncated) == (2, 1, False)
    with db.connect() as conn:
        rows = dict(
            conn.execute(
                "SELECT external_product_code, in_stock FROM raw_products WHERE provider = 'colorme'"
            ).fetchall()
        )
        reason = conn.execute(
            "SELECT raw_json->'_stock_update'->>'reason' FROM raw_products "
            "WHERE external_product_code = '10'"
        ).fetchone()[0]
    assert rows == {"30": True, "20": True, "10": False} and reason == "page_not_found"

    # 一覧が上限のページまで続いた（全部は見ていない）→ 消えたとは言えないので確かめない
    pages["cate7p1"] = httpx.Response(200, text=listing_html((99, False)))
    pages["pid99"] = page_resp(99)
    capped = dataclasses.replace(cfg, max_list_pages=1)
    res = ShopCollector(SHOP, capped, store, None, fetcher=fetcher()).run()
    assert res.truncated and res.unlisted == 0


def test_list_price_from_page():
    """定価はページの表示から読む（埋め込み JSON にない）。価格より高いときだけ priceLabel にする。"""
    base = product_html(10, "テスト パンツ")
    troupe = base.replace(
        "<nav>", '<span class="teika">22,000円</span><span class="sale">11,000円</span><nav>'
    )
    page = parse_product(troupe)
    assert page.list_price == 22000 and price_label(page, 11000) == {"fixedPrice": 22000}
    hit = to_hit(page, seller_id="cm-test", shop_name="t", base_url=BASE, condition="new",
                 category_name="PANTS")  # fmt: skip
    assert hit["priceLabel"] == {"fixedPrice": 22000}
    row = "<table><tr><th>定価</th><td>99,000円(税込)</td></tr></table>"
    assert list_price(row) == 99000
    # 定価が価格と同じ・数字がない・書き方がない → 入れない
    same = parse_product(base.replace("<nav>", '<div id="teika">11,000円</div><nav>'))
    assert same.list_price == 11000 and price_label(same, 11000) is None
    assert list_price('<div id="teika"></div>') is None
    assert parse_product(base).list_price is None


def test_reread_list_prices_updates_only_same_fetch(db, tmp_path):
    """保存した HTML から定価を読み直す。RAW の価格と違う（古い）HTML では直さない。"""
    import gzip
    from datetime import datetime

    cdb = CollectionRepository(db)
    teika = '<span class="teika">22,000円</span><nav>'
    rows = []
    for pid, raw_price in ((1, 11000), (2, 9900)):  # 2 は HTML より後に価格が変わった RAW
        html = product_html(pid, f"P{pid}").replace("<nav>", teika)
        (tmp_path / "cm-test").mkdir(exist_ok=True)
        (tmp_path / "cm-test" / f"{pid}.html.gz").write_bytes(gzip.compress(html.encode()))
        hit = to_hit(parse_product(html), seller_id="cm-test", shop_name="t", base_url=BASE,
                     condition="new", category_name="PANTS")  # fmt: skip
        hit.pop("priceLabel")  # 定価を読む前に保存した RAW
        rows.append(raw_row_from_hit({**hit, "price": raw_price}, datetime.now()))
    cdb.upsert_raw("colorme", rows)
    before = {r["product_id"]: r["market_hash"] for r in rows}

    assert reread_list_prices(cdb, "cm-test", tmp_path) == {
        "pages": 2, "same_fetch": 1, "updated": 1,
    }  # fmt: skip
    with db.connect() as conn:
        got = dict(
            (pid, (label, mh))
            for pid, label, mh in conn.execute(
                "SELECT product_id, price_label, market_hash FROM raw_products ORDER BY 1"
            ).fetchall()
        )
    assert got["cm-test_1"][0] == {"fixedPrice": 22000}
    assert got["cm-test_1"][1] != before["cm-test_1"]  # 次の process で価格の欄を同期する
    assert got["cm-test_2"] == (None, before["cm-test_2"])
    assert reread_list_prices(cdb, "cm-test", tmp_path)["updated"] == 0  # 2回目は何もしない


def test_not_brand_rejects_seasons_and_vintage_labels():
    from collection.colorme.brands import not_brand

    for name in (
        "25AW",
        "26ss",
        "２５ＡＷ",
        "2025 秋冬",
        "VINTAGE CLOTHING",
        "現地仕入",
        "Used & Vintage",
    ):
        assert not_brand(name), name
    for name in ("430", "20/80", "AW", "SSZ", "VINTAGE WORKS", "25"):
        assert not not_brand(name), name
