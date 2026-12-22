"""Shopify の収集（collection/shopify）のテスト。実サイトには繋がない（respx と架空の JSON）。"""

from __future__ import annotations

import copy
import gzip
import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from collection.processors.common import raw_row_from_hit
from collection.repository import CollectionRepository
from collection.shopify import parser
from collection.shopify.collector import (
    ShopCollector,
    ShopifyConfig,
    ShopifyShop,
    ShopifyStore,
    exit_code,
)
from collection.shopify.convert import price_of, to_hit, vendor_brand
from collection.shopify.fetcher import (
    BlockedError,
    ForbiddenError,
    RateLimitedError,
    Robots,
    ShopifyFetcher,
    retry_after_sec,
)
from tests.conftest import FIXTURES

BASE = "https://shop.example-shopify.test"
ROBOTS = """User-agent: *
Disallow: /admin
Disallow: /cart
Disallow: /collections/*sort_by*
Disallow: /*/products/*.json

User-agent: ClaudeBot
Disallow: /checkout
"""
SHOP = ShopifyShop(
    id="sp-test",
    name="TEST",
    url=BASE + "/",
    brand_ignore=("USED&VINTAGE",),
    used_vendors=("USED&VINTAGE",),
)
CFG = ShopifyConfig(shops=(SHOP,), user_agent="test-agent")


def page1() -> dict:
    return json.loads((FIXTURES / "shopify_products_page1.json").read_text(encoding="utf-8"))


def fetcher(**kw) -> ShopifyFetcher:
    return ShopifyFetcher(BASE, user_agent="test-agent", sleep=lambda _: None, backoff=0.0, **kw)


def site(pages: dict[int, httpx.Response], calls: list | None = None, robots: str = ROBOTS):
    """架空の店: robots.txt と products.json?page=N（pages にないページは空）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots)
        if request.url.path == "/products.json":
            n = int(request.url.params.get("page", "1"))
            if calls is not None:
                calls.append(dict(request.url.params))
            return pages.get(n, httpx.Response(200, json={"products": []}))
        return httpx.Response(404)

    respx.get(url__startswith=BASE).mock(side_effect=handler)


# ---------------------------------------------------------------------- robots・取得
def test_robots_wildcards_and_strict_agent():
    r = Robots(ROBOTS + "\nUser-agent: *\nCrawl-delay: 3\n")
    assert r.can_fetch("x", f"{BASE}/products.json?limit=250&page=2")
    assert not r.can_fetch("x", f"{BASE}/collections/all?sort_by=price")
    assert not r.can_fetch("x", f"{BASE}/en/products/foo.json")
    # ClaudeBot の規則は ClaudeBot のグループだけ（* のグループは使わない）
    assert r.can_fetch("ClaudeBot", f"{BASE}/admin")
    assert not r.can_fetch("ClaudeBot", f"{BASE}/checkout")
    assert r.crawl_delay("x") == 3
    # 長い規則が勝つ・$ は末尾
    r2 = Robots("User-agent: *\nDisallow: /*.json$\nAllow: /products.json$\n")
    assert r2.can_fetch("x", f"{BASE}/products.json")
    assert not r2.can_fetch("x", f"{BASE}/collections.json")
    assert r2.can_fetch("x", f"{BASE}/collections.json?x=1")


@respx.mock
def test_disallowed_products_json_is_not_fetched():
    site({1: httpx.Response(200, json=page1())}, robots="User-agent: ClaudeBot\nDisallow: /\n")
    f = fetcher()
    f.load_robots()
    with pytest.raises(BlockedError):
        f.get_json("/products.json?limit=250&page=1")
    assert f.requests == 1  # robots.txt だけ


@respx.mock
def test_crawl_delay_raises_interval():
    site({}, robots="User-agent: *\nCrawl-delay: 5\n")
    f = fetcher()
    f.load_robots()
    assert f.min_interval == 5


def test_retry_after_values():
    now = datetime(2026, 12, 11, 0, 0, 0, tzinfo=UTC)
    assert retry_after_sec("120") == 120
    assert retry_after_sec("Fri, 11 Dec 2026 00:02:00 GMT", now) == 120
    assert retry_after_sec("soon") is None and retry_after_sec(None) is None


@respx.mock
def test_429_waits_retry_after_then_continues():
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    route = respx.get(f"{BASE}/products.json").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "42"}),
            httpx.Response(200, json=page1()),
        ]
    )
    waits: list[float] = []
    f = ShopifyFetcher(BASE, user_agent="t", sleep=waits.append, clock=lambda: 1e6)
    f.load_robots()
    r = f.get_json("/products.json?limit=250&page=1")
    assert r.status == 200 and len(parser.products(r.data)) == 3
    assert 42 in waits and route.call_count == 2 and f.rate_limited == 1


@respx.mock
def test_429_without_retry_after_waits_default_and_stops_when_repeated():
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    route = respx.get(f"{BASE}/products.json").mock(return_value=httpx.Response(429))
    waits: list[float] = []
    f = ShopifyFetcher(BASE, user_agent="t", sleep=waits.append, clock=lambda: 1e6, rate_wait=180)
    f.load_robots()
    with pytest.raises(RateLimitedError):
        f.get_json("/products.json?limit=250&page=1")
    assert route.call_count == 3 and waits.count(180) == 2  # 1回 + 待って2回


@respx.mock
def test_long_retry_after_stops_without_waiting():
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    respx.get(f"{BASE}/products.json").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "86400"})
    )
    waits: list[float] = []
    f = ShopifyFetcher(BASE, user_agent="t", sleep=waits.append, clock=lambda: 1e6)
    f.load_robots()
    with pytest.raises(RateLimitedError):
        f.get_json("/products.json?limit=250&page=1")
    assert 86400 not in waits


@respx.mock
@pytest.mark.parametrize("status", [401, 403])
def test_401_403_are_not_retried(status):
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    route = respx.get(f"{BASE}/products.json").mock(return_value=httpx.Response(status))
    f = fetcher()
    f.load_robots()
    with pytest.raises(ForbiddenError):
        f.get_json("/products.json?limit=250&page=1")
    assert route.call_count == 1


@respx.mock
def test_5xx_retries_then_blocks():
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    route = respx.get(f"{BASE}/products.json").mock(return_value=httpx.Response(503))
    f = fetcher()
    f.load_robots()
    with pytest.raises(BlockedError) as e:
        f.get_json("/products.json?limit=250&page=1")
    assert not isinstance(e.value, RateLimitedError)
    assert route.call_count == 3
    assert BASE not in str(e.value)  # URL を例外に出さない


def test_interval_per_shop():
    waits, now = [], [0.0]
    f = ShopifyFetcher(
        BASE, user_agent="t", min_interval=0.2, sleep=waits.append, clock=lambda: now[0]
    )
    f._wait()
    f._wait()
    assert waits == [1.0]  # 1秒未満は1秒に


# ---------------------------------------------------------------------- 変換
def test_to_hit_maps_fields():
    coat, shirt, used = page1()["products"]
    hit = to_hit(coat, seller_id="sp-test", shop_name="TEST", base_url=BASE + "/",
                 condition="new", brand_ignore=SHOP.brand_ignore)  # fmt: skip
    assert hit["code"] == "9001" and hit["url"] == f"{BASE}/products/foobar-wool-coat-navy"
    assert hit["inStock"] is True  # 1つでも available
    assert hit["price"] == 60500
    assert hit["priceLabel"] == {"defaultPrice": 77000, "discountedPrice": 60500}
    assert hit["exImage"] == {"url": "https://cdn.example-shopify.test/a.jpg"}  # position 順
    assert hit["brand"] == {"name": "FOOBAR"}
    assert "着丈 100cm" in hit["description"] and "<" not in hit["description"]
    assert hit["genreCategory"]["name"] == "コート"  # アウターよりコートが具体的
    assert hit["_shopify"]["gender_tags"] == ["MENS", "WOMENS"]
    assert to_hit(shirt, seller_id="sp-test", shop_name="T", base_url=BASE,
                  condition="new")["inStock"] is False  # fmt: skip
    u = to_hit(used, seller_id="sp-test", shop_name="T", base_url=BASE, condition="new",
               brand_ignore=SHOP.brand_ignore, used_vendors=SHOP.used_vendors)  # fmt: skip
    assert u["brand"] == {"name": ""} and u["condition"] == "used" and u["priceLabel"] is None
    row = raw_row_from_hit(hit, datetime.now(UTC))
    assert row["product_id"] == "sp-test_9001" and row["in_stock"] is True


def test_price_compare_and_unknown_stock():
    p = {"id": 1, "variants": [{"price": "1000", "compare_at_price": "900"}]}
    assert price_of(p) == (1000, None)  # 定価が安ければ値引きにしない
    assert parser.available(p) is None  # available がなければ不明


def test_vendor_brand_strips_note_and_ignores():
    assert vendor_brand("PH.D.(常設委託)", (), None, None) == "PH.D."
    assert vendor_brand("used&vintage", ("USED&VINTAGE",), None, None) == ""
    # 括弧の注記が付いた名前も、外した名前で brand_ignore に当てる
    assert vendor_brand("現地仕入 (BRIMFIELD / NY)", ("現地仕入",), None, None) == ""
    assert vendor_brand("", (), None, None) == ""


def test_variants_and_colors_from_shopify_hit():
    from app.colors import shopify_option_colors
    from app.models.product import Product
    from app.variants import apply_variants

    hit = to_hit(page1()["products"][0], seller_id="sp-test", shop_name="T", base_url=BASE,
                 condition="new")  # fmt: skip
    p = Product(source="shopify")
    apply_variants(p, hit, fetched_at=datetime.now(UTC))
    assert p.variants_status == "found"
    assert [(v.size, v.color, v.in_stock) for v in p.variants] == [
        ("1", "NAVY", False),
        ("2", "NAVY", True),
    ]
    assert p.stock_sizes == ["2"]
    assert shopify_option_colors(hit) == ["NAVY"]


# ---------------------------------------------------------------------- 収集（DB）
def _run(db, pages, *, limit=None, dry_run=False, raw_dir=None, calls=None, shop=SHOP):
    site(pages, calls)
    store = ShopifyStore(CollectionRepository(db))
    c = ShopCollector(shop, CFG, store, None, fetcher=fetcher(), raw_dir=raw_dir)
    return c.run(limit, dry_run=dry_run)


@respx.mock
def test_collect_stores_in_stock_until_empty_page(db, tmp_path):
    calls: list = []
    res = _run(db, {1: httpx.Response(200, json=page1())}, raw_dir=tmp_path, calls=calls)
    assert res.status == "completed" and not res.truncated
    assert [c["page"] for c in calls] == ["1", "2"] and calls[0]["limit"] == "250"
    assert (res.listed, res.in_stock, res.sold_out, res.skipped_sold_out) == (3, 2, 1, 1)
    assert res.stored == 2 and exit_code([res]) == 0
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT external_product_code, in_stock, price, condition, first_seen_at "
            "FROM raw_products WHERE provider = 'shopify' ORDER BY 1"
        ).fetchall()
    assert [(r[0], r[1], r[2], r[3]) for r in rows] == [
        ("9001", True, 60500, "new"),
        ("9003", True, 15400, "used"),
    ]
    assert rows[0][4] == datetime.fromisoformat("2026-12-01T10:00:00+09:00")  # 新着 = 公開日時
    kept = json.loads(gzip.decompress((tmp_path / "sp-test" / "products.json.gz").read_bytes()))
    assert len(kept["products"]) == 3 and kept["truncated"] is False


@respx.mock
def test_sold_out_and_unlisted_products_are_updated(db):
    _run(db, {1: httpx.Response(200, json=page1())})
    respx.reset()
    data = page1()
    coat = data["products"][0]
    for v in coat["variants"]:
        v["available"] = False  # 在庫切れになった（保存済みなので保存し直す）
    data["products"] = [coat]  # 9003 は一覧から消えた
    res = _run(db, {1: httpx.Response(200, json=data)})
    assert res.unlisted == 1 and not res.truncated
    with db.connect() as conn:
        rows = dict(
            conn.execute(
                "SELECT external_product_code, in_stock FROM raw_products "
                "WHERE provider = 'shopify'"
            ).fetchall()
        )
        reason = conn.execute(
            "SELECT raw_json->'_stock_update'->>'reason' FROM raw_products "
            "WHERE product_id = 'sp-test_9003'"
        ).fetchone()[0]
    assert rows == {"9001": False, "9003": False} and reason == "not_listed"


@respx.mock
def test_limit_truncates_and_does_not_mark_unlisted(db):
    _run(db, {1: httpx.Response(200, json=page1())})
    respx.reset()
    calls: list = []
    res = _run(db, {1: httpx.Response(200, json=page1())}, limit=1, calls=calls)
    assert res.truncated and res.listed == 1 and res.unlisted == 0
    assert calls == [{"limit": "1", "page": "1"}]
    with db.connect() as conn:
        n = conn.execute(
            "SELECT count(*) FROM raw_products WHERE provider = 'shopify' AND in_stock"
        ).fetchone()[0]
    assert n == 2


@respx.mock
def test_failed_page_truncates(db):
    _run(db, {1: httpx.Response(200, json=page1())})
    respx.reset()
    data = copy.deepcopy(page1())
    data["products"] = data["products"][:1]
    res = _run(db, {1: httpx.Response(200, json=data), 2: httpx.Response(404)})
    assert res.truncated and res.unlisted == 0


@respx.mock
def test_dry_run_writes_nothing(db, tmp_path):
    res = _run(db, {1: httpx.Response(200, json=page1())}, dry_run=True, raw_dir=tmp_path)
    assert res.new == 2 and res.stored == 0
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM raw_products").fetchone()[0] == 0
    assert not (tmp_path / "sp-test").exists()


@respx.mock
def test_rate_limited_shop_stops_with_exit_code_2(db):
    site({1: httpx.Response(429, headers={"Retry-After": "1"})})
    store = ShopifyStore(CollectionRepository(db))
    res = ShopCollector(SHOP, CFG, store, None, fetcher=fetcher(rate_retries=1)).run()
    assert res.status == "rate_limited" and res.rate_limited == 2
    assert exit_code([res]) == 2


@respx.mock
def test_rate_limit_mid_listing_keeps_fetched_pages(db):
    """2ページ目で 429 が続いても、1ページ目の商品は保存する（一覧は途中まで扱い）。"""
    _run(db, {1: httpx.Response(200, json=page1())})
    respx.reset()
    data = page1()
    data["products"] = data["products"][:1]  # 9003 は1ページ目にない（でも途中なので消さない）
    site({1: httpx.Response(200, json=data), 2: httpx.Response(429, headers={"Retry-After": "1"})})
    store = ShopifyStore(CollectionRepository(db))
    res = ShopCollector(SHOP, CFG, store, None, fetcher=fetcher(rate_retries=0)).run()
    assert res.status == "rate_limited" and res.truncated and exit_code([res]) == 2
    assert res.stored == 1 and res.unlisted == 0
    with db.connect() as conn:
        n = conn.execute(
            "SELECT count(*) FROM raw_products WHERE provider = 'shopify' AND in_stock"
        ).fetchone()[0]
    assert n == 2


@respx.mock
def test_forbidden_shop_exit_code_4(db):
    site({1: httpx.Response(403)})
    store = ShopifyStore(CollectionRepository(db))
    res = ShopCollector(SHOP, CFG, store, None, fetcher=fetcher()).run()
    assert res.status == "forbidden" and res.requests == 2
    assert exit_code([res]) == 4


def test_shopify_item_is_processed_and_published(db):
    from app.masters import Masters
    from collection.config import load_config
    from collection.processors.common import Processor

    cdb = CollectionRepository(db)
    hit = to_hit(page1()["products"][0], seller_id="sp-test", shop_name="T", base_url=BASE,
                 condition="new")  # fmt: skip
    cdb.upsert_raw("shopify", [raw_row_from_hit(hit, datetime.now(UTC))])
    m = Masters(brand_ids=frozenset(), brand_names=frozenset({"foobar"}))
    Processor(cdb, load_config(), masters=m).run(force=True)
    with db.connect() as conn:
        product = conn.execute(
            "SELECT product FROM products WHERE source = 'shopify' "
            "AND source_product_id = 'sp-test_9001'"
        ).fetchone()[0]
    assert product["own_category"]["id"] == "coat"
    assert product["sale"]["kind"] == "sale" and product["sale"]["discount_rate"] == 21
    assert product["stock_sizes"] == ["2"]


def test_register_brands_from_vendor(db):
    from app.masters import Masters
    from collection.shopify.brands import refresh_brands, register_brands

    cdb = CollectionRepository(db)
    now = datetime.now(UTC)
    rows = []
    for i, vendor in enumerate(["NEWBRAND", "NEWBRAND", "USED&VINTAGE", "USED&VINTAGE"]):
        p = {"id": i, "title": f"ITEM {i}", "vendor": vendor, "tags": ["ジャケット"],
             "variants": [{"id": i, "price": "1000", "available": True}]}  # fmt: skip
        rows.append(raw_row_from_hit(to_hit(p, seller_id="sp-test", shop_name="T",
                                            base_url=BASE, condition="new"), now))  # fmt: skip
    cdb.upsert_raw("shopify", rows)
    m = Masters(brand_ids=frozenset(), brand_names=frozenset())
    ignore = {"sp-test": SHOP.brand_ignore}
    assert refresh_brands(cdb, ignore, m) == 2  # USED&VINTAGE を空欄に
    assert register_brands(cdb, m, ignore=ignore) == ["NEWBRAND"]
    with db.connect() as conn:
        assert conn.execute("SELECT source FROM brands").fetchone()[0] == "shopify"


# ---------------------------------------------------------------------- 下調べ・CLI
@respx.mock
def test_probe_reports_vendors_and_tags():
    from collection.shopify.probe import probe_shop

    site({1: httpx.Response(200, json=page1())})
    res = probe_shop(BASE + "/", user_agent="test-agent", fetcher=fetcher())
    assert res["robots"] == "ok" and res["products_json"]["is_shopify_json"]
    assert res["page1_products"] == 3 and res["vendors"]["FOOBAR"] == 2
    assert res["in_stock"] == {"True": 2, "False": 1} and res["discounted"] == 1
    assert res["option_names"]["サイズ"] == 2 and res["requests"] == 2


@respx.mock
def test_probe_stops_on_429_without_waiting():
    from collection.shopify.probe import probe_shop

    site({1: httpx.Response(429, headers={"Retry-After": "60"})})
    waits: list[float] = []
    f = ShopifyFetcher(BASE, user_agent="t", sleep=waits.append, clock=lambda: 1e6,
                       rate_retries=0)  # fmt: skip
    res = probe_shop(BASE, user_agent="t", fetcher=f)
    assert res["error"] == "rate_limited" and "60" in res["message"] and 60 not in waits


@respx.mock
def test_probe_not_shopify_json():
    from collection.shopify.probe import probe_shop

    site({1: httpx.Response(200, text="<html></html>")})
    res = probe_shop(BASE, user_agent="t", fetcher=fetcher())
    assert res["products_json"]["is_shopify_json"] is False and res["check"]


def test_cli_shopify_probe_rejects_http(capsys):
    from collection.cli import shopify_probe

    assert shopify_probe("http://example.test/") == 1
    assert json.loads(capsys.readouterr().out)["error"] == "input"


def test_config_loads():
    from collection.shopify.collector import load_shopify_config

    cfg = load_shopify_config()
    ids = [s.id for s in cfg.select(None)]
    assert "sp-maiden" in ids and len(ids) == len(set(ids))  # 店が増えても壊れない
    assert cfg.user_agent.startswith("fashion-search-personal")


# ---------------------------------------------------------------------- 税抜き・続きから・変換し直し
def test_tax_excluded_prices_add_10_percent_and_floor():
    coat = page1()["products"][0]
    hit = to_hit(coat, seller_id="sp-test", shop_name="T", base_url=BASE, condition="new",
                 tax_excluded=True)  # fmt: skip
    assert hit["price"] == 66550 and hit["priceLabel"]["defaultPrice"] == 84700
    assert hit["_shopify"]["tax_added"] is True
    assert hit["_shopify"]["variants"][0]["price"] == "60500.00"  # 元の値は残す
    p = {"id": 1, "variants": [{"price": "999", "available": True}]}
    assert price_of(p, add_tax=True) == (1098, None)  # 1098.9 → 切り捨て


@respx.mock
def test_start_page_continues_and_merges_kept_json(db, tmp_path):
    data = page1()
    first, rest = dict(data), dict(data)
    first["products"], rest["products"] = data["products"][:1], data["products"][1:]
    _run(db, {1: httpx.Response(200, json=first)}, limit=1, raw_dir=tmp_path)
    respx.reset()
    calls: list = []
    site({4: httpx.Response(200, json=rest)}, calls)
    store = ShopifyStore(CollectionRepository(db))
    res = ShopCollector(SHOP, CFG, store, None, fetcher=fetcher(), raw_dir=tmp_path).run(
        start_page=4
    )
    assert [c["page"] for c in calls] == ["4", "5"]
    assert res.truncated and res.unlisted == 0 and res.stored == 1  # 9002 は在庫切れ
    kept = json.loads(gzip.decompress((tmp_path / "sp-test" / "products.json.gz").read_bytes()))
    assert sorted(p["id"] for p in kept["products"]) == [9001, 9002, 9003]
    assert set(kept["fetched"]) == {"9001", "9002", "9003"}


@respx.mock
def test_reconvert_from_kept_json_updates_stored_only(db, tmp_path):
    import dataclasses

    from collection.shopify.collector import reconvert

    _run(db, {1: httpx.Response(200, json=page1())}, raw_dir=tmp_path)
    shop = dataclasses.replace(SHOP, tax_excluded=True)
    calls_before = len(respx.calls)
    res = reconvert(CollectionRepository(db), shop, None, tmp_path)
    assert len(respx.calls) == calls_before  # ネットワークを使わない
    assert res.status == "completed" and res.listed == 2 and res.stored == 2
    with db.connect() as conn:
        prices = dict(
            conn.execute(
                "SELECT external_product_code, price FROM raw_products WHERE provider = 'shopify'"
            ).fetchall()
        )
    assert prices == {"9001": 66550, "9003": 16940}
    assert reconvert(CollectionRepository(db), shop, None, tmp_path / "none").status == "failed"


def test_both_gender_tags_make_unisex():
    from app.models.product import Product
    from app.normalize import apply_shopify_unisex

    both = {"_shopify": {"gender_tags": ["MENS", "WOMENS"]}}
    p = Product(source="shopify")
    apply_shopify_unisex(p, both)
    assert (p.gender, p.gender_source) == ("unisex", "shopify_tags:men+women")
    p = Product(source="shopify", gender="women")
    apply_shopify_unisex(p, both)  # 商品名などで決まっていれば変えない
    assert p.gender == "women"
    p = Product(source="shopify")
    apply_shopify_unisex(p, {"_shopify": {"gender_tags": ["MENS"]}})
    assert p.gender is None
    apply_shopify_unisex(p, {"_colorme": {}})
    assert p.gender is None


def test_outer_tag_without_rule_leaves_category_to_name():
    from app.category_master import get_master
    from collection.shopify.convert import category_of

    vest = {"title": "X ''DEERSKIN VEST''", "tags": ["OUTERWEAR", "アウター", "ベスト"]}
    assert category_of(vest, get_master()) is None  # 「アウター」はジャンルにしない
    coat = {"tags": ["アウター", "コート"]}
    assert category_of(coat, get_master()) == "コート"


def test_goods_name_rule_and_new_color_words():
    from app.category_master import get_master
    from app.colors import color_families

    m = get_master()
    for name in ("CORGI ''CASHMERE HAIRBAND'' (BLACK)", "TORY LEATHER ''HOOF PICK KEY FOB''",
                 "PATAGONIA ''POWDER TOWN HEADBAND''"):  # fmt: skip
        c = m.classify(genre_names_leaf_to_root=[], genre_ids=[], product_name=name)
        assert c.primary.id == "goods_other", name
    c = m.classify(genre_names_leaf_to_root=[], genre_ids=[], product_name="A ''RIVER GILET''")
    assert c.primary.id == "vest"
    assert color_families(["HAVANA/BRASS"]) == ["茶"]
    assert color_families(["LODEN"]) == ["カーキ・オリーブ"]
    assert color_families(["BLACKBERRY"]) == ["紫"]


@respx.mock
def test_too_many_unlisted_products_are_not_marked_sold_out(db):
    """一覧から消えた在庫ありが多すぎる（上限の割合を超えた）ときは在庫切れにしない（2026-12-19）。"""
    import dataclasses

    _run(db, {1: httpx.Response(200, json=page1())})
    respx.reset()
    data = page1()
    data["products"] = data["products"][:1]  # 在庫あり2件のうち 9003 が消えた（半分）
    site({1: httpx.Response(200, json=data)})
    store = ShopifyStore(CollectionRepository(db))
    cfg = dataclasses.replace(CFG, stock_out_max_ratio=0.4)
    res = ShopCollector(SHOP, cfg, store, None, fetcher=fetcher()).run()
    assert res.stock_out_skipped and res.as_dict()["stock_out_skipped"] is True
    with db.connect() as conn:
        (in_stock,) = conn.execute(
            "SELECT in_stock FROM raw_products WHERE product_id = 'sp-test_9003'"
        ).fetchone()
    assert in_stock is True


def test_shop_exit_code_and_failed_shops():
    from types import SimpleNamespace as R

    from collection.shop_common import failed_shops, shop_exit_code

    ok = R(shop="a", status="completed", reason=None)
    blocked = R(shop="b", status="blocked", reason="robots.txt")
    assert shop_exit_code([ok]) == 0
    assert shop_exit_code([ok, blocked]) == 5  # 以前は 0 で終わっていた
    assert shop_exit_code([blocked, R(shop="c", status="rate_limited", reason=None)]) == 2
    assert shop_exit_code([R(shop="d", status="forbidden", reason=None), blocked]) == 4
    assert failed_shops([ok, blocked]) == [
        {"shop": "b", "status": "blocked", "reason": "robots.txt"}
    ]


@respx.mock
def test_exclude_tags_skips_new_and_drops_stored(db):
    """店の exclude_tags（器・雑貨の「HOME」など）: 新しい商品は保存せず、保存済みは在庫切れにする。"""
    from dataclasses import replace

    _run(db, {1: httpx.Response(200, json=page1())})  # 9001・9003 を保存
    respx.reset()
    data = page1()
    data["products"][0]["tags"] = [*data["products"][0]["tags"], "HOME"]
    cup = {"id": 9100, "title": "CUP", "vendor": "POTTER", "tags": ["HOME", "CUPS"],
           "variants": [{"id": 1, "price": "3300", "available": True}]}  # fmt: skip
    data["products"].append(cup)
    shop = replace(SHOP, exclude_tags=("HOME",))
    res = _run(db, {1: httpx.Response(200, json=data)}, shop=shop)
    assert res.excluded_tags == 2 and res.unlisted == 0 and not res.stock_out_skipped
    with db.connect() as conn:
        rows = dict(
            conn.execute(
                "SELECT external_product_code, in_stock FROM raw_products "
                "WHERE provider = 'shopify'"
            ).fetchall()
        )
    assert rows == {"9001": False, "9003": True}  # 9100 は保存しない
