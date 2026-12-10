"""DB・生JSON保存のテスト（テスト用DB fashion_search_test を使用。実APIは呼ばない）。"""

import os
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.providers.base import SearchQuery
from app.providers.yahoo import ENDPOINT, YahooShoppingProvider
from app.storage.raw_store import RawStore
from app.storage.repository import cache_key
from app.storage.service import SearchService
from tests.conftest import DUMMY_CLIENT_ID

Q = SearchQuery(keyword="パンツ", brand_ids=(12162,), results=30)


@pytest.fixture
def service(db, tmp_path):
    provider = YahooShoppingProvider(DUMMY_CLIENT_ID, sleep=lambda s: None)
    svc = SearchService(
        provider_factory=lambda: provider,
        repo=db,
        raw=RawStore(tmp_path / "raw", secrets=[DUMMY_CLIENT_ID]),
        cache_ttl=timedelta(hours=24),
    )
    yield svc
    provider.close()


def test_cache_key_excludes_appid():
    with pytest.raises(ValueError):
        cache_key({"appid": "x", "query": "y"})
    assert cache_key({"a": "1", "b": "2"}) == cache_key({"b": "2", "a": "1"})


@respx.mock
def test_api_result_is_written_as_raw_json_then_stored(service, ok_payload, tmp_path):
    route = respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    out = service.search(Q)
    assert out.cached is False and route.call_count == 1

    files = list(service.raw.iter_files())
    assert len(files) == 1
    text = files[0].read_text()
    assert DUMMY_CLIENT_ID not in text and "appid" not in text  # 認証情報を保存しない
    doc = service.raw.read(files[0])
    assert doc["response"]["totalResultsAvailable"] == 123  # 生JSONのまま

    stats = service.repo.stats()
    assert stats["search_requests"] == 1
    assert stats["products"] == 1  # IDもURLもない商品（fixture の2件目）は保存しない


@respx.mock
def test_second_search_is_served_from_db(service, ok_payload):
    route = respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    first = service.search(Q)
    second = service.search(Q)
    assert route.call_count == 1  # 2回目は API を呼ばない
    assert second.cached is True and second.total == first.total
    p = second.products[0]
    assert p.brand == "TEST BRAND"
    assert any(m.hem_width_cm == 21 for m in p.measurements)  # 抽出結果も保存されている
    assert second.fetched_at == first.fetched_at


@respx.mock
def test_refresh_and_expired_cache_call_api(service, ok_payload):
    route = respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    service.search(Q)
    service.search(Q, refresh=True)
    assert route.call_count == 2
    service.cache_ttl = timedelta(seconds=0)
    service.search(Q)
    assert route.call_count == 3


@respx.mock
def test_reingest_replaces_not_duplicates(service, ok_payload):
    respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    service.search(Q)
    path = next(service.raw.iter_files())
    service.ingest_file(path)
    service.ingest_file(path)
    assert service.repo.stats()["search_requests"] == 1


@respx.mock
def test_purge_removes_expired_rows_and_files(service, ok_payload):
    respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    service.search(Q)
    path = next(service.raw.iter_files())
    old = time.time() - 8 * 86400
    os.utime(path, (old, old))
    with service.repo.connect() as conn:
        conn.execute(
            "UPDATE search_requests SET fetched_at = %s", (datetime.now(UTC) - timedelta(days=8),)
        )
        conn.execute(
            "UPDATE products SET fetched_at = %s", (datetime.now(UTC) - timedelta(days=8),)
        )
    counts = service.purge(retention_days=7)
    assert counts["search_requests"] == counts["products"] == counts["raw_files"] == 1
    assert counts["group_decisions"] == 0
    assert service.repo.stats()["products"] == 0
    assert list(service.raw.iter_files()) == []


def test_purge_keeps_recent(service):
    counts = service.purge(retention_days=7)
    assert {"search_requests", "products", "raw_products", "raw_files"} <= set(counts)
    assert not any(counts.values())


@respx.mock
def test_api_search_reads_db_only_and_never_calls_yahoo(monkeypatch, service, ok_payload):
    import app.main as m

    route = respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    service.search(Q)  # 裏側の収集で1回だけ API を呼んで保存した状態
    assert route.call_count == 1
    monkeypatch.setattr(m, "_service", service)
    with TestClient(m.app) as c:
        all_ = c.get("/api/search").json()
        hit = c.get("/api/search", params={"q": "リップストップ"}).json()
        none = c.get("/api/search", params={"q": "存在しない語"}).json()
        pct = c.get("/api/search", params={"q": "100%"}).json()  # LIKE の % はエスケープ
        cheap = c.get("/api/search", params={"price_to": 1}).json()
        stats = c.get("/api/storage").json()
    assert route.call_count == 1  # 画面の検索では API を呼ばない
    assert all_["total"] == stats["products"] >= 1
    assert all_["latest_fetched_at"] is not None
    assert hit["total"] == 1 and "リップストップ" in hit["products"][0]["product_name"]
    assert none["total"] == 0 and pct["total"] == 0 and cheap["total"] == 0


@respx.mock
def test_api_search_filters(monkeypatch, service, ok_payload):
    import app.main as m

    respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    service.search(Q)
    p = service.repo.search_products().products[0]
    monkeypatch.setattr(m, "_service", service)
    with TestClient(m.app) as c:

        def total(**params):
            return c.get("/api/search", params=params).json()["total"]

        assert total(brand_ids=str(p.brand_id)) == 1
        assert total(brand_ids="1") == 0
        assert total(seller_id=p.shop.shop_id) == 1
        assert total(seller_id="other-shop") == 0
        assert total(category=p.own_category.id) == 1
        assert total(category="shoes") == 0
        assert total(price_from=p.price, price_to=p.price) == 1
        assert total(condition="used") == 0
        assert [
            x["price"] for x in c.get("/api/search", params={"sort": "+price"}).json()["products"]
        ]


@respx.mock
def test_own_category_is_stored_and_reclassify_uses_raw_hit(service, ok_payload):
    from app.models.product import CategoryAssignment
    from app.normalize import build_product
    from app.providers.yahoo import YHit

    respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    service.search(Q)
    counts = service.repo.category_counts()
    assert sum(counts.values()) > 0  # 取り込み時に独自カテゴリが付く

    def convert(raw_hit):
        p = build_product(YHit.model_validate(raw_hit))
        p.own_category = CategoryAssignment(id="other", name="その他", matched_by="test")
        p.own_category_ids = ["other"]
        return p

    n = service.repo.reclassify(convert)
    assert n == service.repo.stats()["products"]  # IDのない商品は保存されない
    assert service.repo.category_counts() == {"other": n}
    cached = service.search(Q)  # DB から返す商品にも反映される
    assert cached.cached and all(p.own_category_ids == ["other"] for p in cached.products)


@respx.mock
def test_hit_filter_drops_hits_from_raw_and_db(service, ok_payload):
    service.hit_filter = lambda hit: hit.get("index") != 1
    respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    out = service.search(Q)
    assert all("テスト リップストップ" not in (p.product_name or "") for p in out.products)
    doc = service.raw.read(next(service.raw.iter_files()))
    assert [h.get("index") for h in doc["response"]["hits"]] == [2]


def _insert(db, sid, *, categories=("pants",), price=1000, group_id=None, shop="s", **fields):
    from psycopg.types.json import Jsonb

    from app.models.product import Product

    data = Product(source="test", source_product_id=sid, price=price).model_dump(mode="json")
    data.update(fields)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO products (source, source_product_id, product, raw_hit, price, shop_id, "
            "group_id, first_seen_at, fetched_at, own_category_ids) "
            "VALUES ('test', %s, %s, %s, %s, %s, %s, now(), now(), %s)",
            (sid, Jsonb(data), Jsonb({}), price, shop, group_id, list(categories)),
        )


def test_refinements_search_all_products_before_pagination(db):
    for idx, hem in enumerate((25, 18, None)):
        ms = [{"size": "M", "hem_width_cm": hem}] if hem is not None else []
        _insert(db, str(idx), measurements=ms)
    _insert(db, "top", categories=("tops",))

    r = db.search_products(measures={"hem_width_cm": (None, 20)}, limit=1)
    assert r.total == 1 and r.products[0].source_product_id == "1"
    assert r.counts == {"match": 1, "unknown": 1}  # 25cm は不一致で除く。上着は対象外
    assert r.matched_sizes == {"test:1": ["M"]}  # キーは「取得元:ID」
    unknown = db.search_products(measures={"hem_width_cm": (None, 20)}, verdict="unknown")
    assert [p.source_product_id for p in unknown.products] == ["2"]  # 一致と混ぜない


def test_multiple_measures_must_match_the_same_size(db):
    # S は裾幅だけ、L はわたりだけ条件に合う → 同じサイズでは満たさないので不一致
    _insert(db, "split", measurements=[
        {"size": "S", "hem_width_cm": 18, "thigh_width_cm": 35},
        {"size": "L", "hem_width_cm": 24, "thigh_width_cm": 30},
    ])  # fmt: skip
    _insert(db, "same", measurements=[
        {"size": "S", "hem_width_cm": 25, "thigh_width_cm": 35},
        {"size": "M", "hem_width_cm": 19, "thigh_width_cm": 29},
    ])  # fmt: skip
    # わたりが1サイズだけ欠けている → 判定不可（欠けたサイズが合うかもしれない）
    _insert(db, "partial", measurements=[
        {"size": "S", "hem_width_cm": 25, "thigh_width_cm": 35},
        {"size": "M", "hem_width_cm": 19},
    ])  # fmt: skip
    r = db.search_products(measures={"hem_width_cm": (None, 20), "thigh_width_cm": (None, 31)})
    assert [p.source_product_id for p in r.products] == ["same"]
    assert r.matched_sizes == {"test:same": ["M"]}
    assert r.counts == {"match": 1, "unknown": 1}
    # 範囲（下限と上限）
    r = db.search_products(measures={"hem_width_cm": (24, 26)})
    assert {p.source_product_id for p in r.products} == {"split", "same", "partial"}
    assert r.matched_sizes["test:split"] == ["L"]


def test_material_unknown_is_separated_and_grouping_picks_matching_offer(db):
    cotton = {"material": "cotton", "evidence": {"source_field": "description", "snippet": "綿"}}
    nylon = {
        "material": "nylon",
        "evidence": {"source_field": "description", "snippet": "ナイロン"},
    }
    # 同じグループ: 安い出品は素材不明、高い出品は綿と確認できる → 代表は高い方（一致）
    _insert(db, "cheap", price=1000, group_id=1, materials_status="unknown")
    _insert(
        db, "known", price=2000, group_id=1, shop="t", materials=[cotton], materials_status="found"
    )
    _insert(db, "other", price=500, materials=[nylon], materials_status="found")
    _insert(db, "unk", price=700, materials_status="unknown")
    r = db.search_products(material="cotton", grouped=True)
    assert [p.source_product_id for p in r.products] == ["known"]
    assert r.groups["test:known"]["offers"] == 1  # 判定不可の cheap は数えない
    assert r.counts == {"match": 1, "unknown": 1}  # グループ1は一致側だけに出る。nylon は不一致
    u = db.search_products(material="cotton", grouped=True, verdict="unknown")
    assert [p.source_product_id for p in u.products] == ["unk"]
    # まとめないときは出品ごとに判定する
    r = db.search_products(material="cotton", grouped=False, verdict="unknown")
    assert {p.source_product_id for p in r.products} == {"cheap", "unk"}


def test_brand_tag_filter_uses_brand_tags(db):
    with db.connect() as conn:
        conn.execute("TRUNCATE brand_tags")
        conn.execute("INSERT INTO brand_tags VALUES ('A', 'work'), ('A', 'tech'), ('B', 'tech')")
    for sid, brand in (("a", "A"), ("b", "B"), ("c", "C")):
        _insert(db, sid)
        with db.connect() as conn:
            conn.execute(
                "UPDATE products SET master_brand = %s WHERE source_product_id = %s", (brand, sid)
            )
    ids = lambda r: sorted(p.source_product_id for p in r.products)  # noqa: E731
    assert ids(db.search_products(brand_tags=["work"])) == ["a"]
    assert ids(db.search_products(brand_tags=["tech"])) == ["a", "b"]
    assert ids(db.search_products(brand_tags=["work"], brands=["C"])) == ["a", "c"]


def test_api_measure_params_and_product_endpoints(monkeypatch, db):
    import app.main as m

    _insert(db, "p1", measurements=[{"size": "M", "waist_cm": 40, "hem_width_cm": 19}])
    svc = type("S", (), {"repo": db, "purge": lambda self, days: None})()
    monkeypatch.setattr(m, "_service", svc)
    with TestClient(m.app) as c:
        ok = c.get("/api/search", params={"waist_min": 38, "waist_max": 42, "hem_max": 20}).json()
        assert ok["total"] == 1 and ok["matched_sizes"] == {"test:p1": ["M"]}
        assert ok["counts"] == {"match": 1, "unknown": 0} and ok["verdict"] == "match"
        assert c.get("/api/search", params={"waist_min": 41}).json()["total"] == 0
        assert c.get("/api/search", params={"waist_min": "x"}).status_code == 400
        detail = c.get("/api/products/test/p1").json()
        assert detail["product"]["source_product_id"] == "p1" and detail["fetched_at"]
        assert c.get("/api/products/test/none").status_code == 404
        favs = c.get("/api/products", params={"ids": "test:none,test:p1"}).json()
        assert [f["product"]["source_product_id"] for f in favs] == ["p1"]
        assert c.get("/api/products", params={"ids": "a b"}).status_code == 422
