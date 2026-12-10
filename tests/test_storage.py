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
    assert counts == {"search_requests": 1, "products": 1, "group_decisions": 0, "raw_files": 1}
    assert service.repo.stats()["products"] == 0
    assert list(service.raw.iter_files()) == []


def test_purge_keeps_recent(service):
    assert service.purge(retention_days=7) == {
        "search_requests": 0,
        "products": 0,
        "group_decisions": 0,
        "raw_files": 0,
    }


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
    p = service.repo.search_products()[1][0]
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


def test_refinements_search_all_products_before_pagination(db):
    from psycopg.types.json import Jsonb

    from app.models.product import Product

    with db.connect() as conn:
        for idx, hem in enumerate((25, 18, None)):
            product = Product(source="test", source_product_id=str(idx))
            data = product.model_dump(mode="json")
            if hem is not None:
                data["measurements"] = [{"size": "M", "hem_width_cm": hem}]
            conn.execute(
                "INSERT INTO products "
                "(source, source_product_id, product, raw_hit, first_seen_at, fetched_at, own_category_ids) "
                "VALUES (%s, %s, %s, %s, now(), now(), ARRAY['pants'])",
                ("test", str(idx), Jsonb(data), Jsonb({})),
            )

    with db.connect() as conn:
        conn.execute(
            "INSERT INTO products "
            "(source, source_product_id, product, raw_hit, first_seen_at, fetched_at) "
            "VALUES (%s, %s, %s, %s, now(), now())",
            (
                "test",
                "top",
                Jsonb(Product(source="test", source_product_id="top").model_dump(mode="json")),
                Jsonb({}),
            ),
        )

    total, first, _, _ = db.search_products(hem=20, include_unknown=False, limit=1)
    assert total == 1
    assert first[0].source_product_id == "1"
    total, _, _, _ = db.search_products(hem=20, include_unknown=True, limit=1)
    assert total == 2
    total, _, _, _ = db.search_products(hem=20, thigh=20, include_unknown=False)
    assert total == 0
