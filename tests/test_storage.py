"""DB・生JSON保存のテスト（テスト用DB fashion_search_test を使用。実APIは呼ばない）。"""

import os
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.providers.yahoo import ENDPOINT, YahooShoppingProvider
from app.storage.raw_store import RawStore
from app.storage.repository import LegacyWriteDisabledError, cache_key
from app.storage.service import SearchService
from tests.conftest import DUMMY_CLIENT_ID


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


def seed(db, payload, at=None) -> int:
    """収集基盤（RAW → 機械加工）で架空の商品を保存する（API は呼ばない）。"""
    from collection.processors.common import Processor, raw_row_from_hit
    from collection.repository import CollectionRepository
    from tests.test_collection import make_cfg

    cdb = CollectionRepository(db)
    at = at or datetime.now(UTC)
    rows = [r for h in payload["hits"] if (r := raw_row_from_hit(h, at)) is not None]
    cdb.upsert_raw("yahoo", rows)
    return Processor(cdb, make_cfg(publish_unknown=True)).run().published


def test_cache_key_excludes_appid():
    with pytest.raises(ValueError):
        cache_key({"appid": "x", "query": "y"})
    assert cache_key({"a": "1", "b": "2"}) == cache_key({"b": "2", "a": "1"})


def test_legacy_write_paths_are_disabled(service, tmp_path):
    """旧方式（API → products に raw_hit 付きで保存・raw_hit から再加工）は呼べない。"""
    with pytest.raises(LegacyWriteDisabledError, match="collection collect"):
        service.search(object())
    with pytest.raises(LegacyWriteDisabledError, match="ingest-raw"):
        service.ingest_file(tmp_path / "x.json")
    with pytest.raises(LegacyWriteDisabledError):
        service.repo.save_search(provider="yahoo")
    with pytest.raises(LegacyWriteDisabledError, match="process --all"):
        service.repo.reclassify(lambda h: h)


def test_purge_removes_expired_rows_and_files(service, ok_payload):
    old_at = datetime.now(UTC) - timedelta(days=8)
    assert seed(service.repo, ok_payload, at=old_at) == 1  # IDのない商品（2件目）は保存しない
    path = service.raw.write("yahoo", "k" * 32, {"q": "x"}, {"hits": []}, old_at)
    old = time.time() - 8 * 86400
    os.utime(path, (old, old))
    service.backups.mkdir(parents=True)
    dump = service.backups / "fashion_search-old.dump"
    dump.write_bytes(b"x")
    os.utime(dump, (old, old))
    counts = service.purge(retention_days=7)
    assert counts["products"] == counts["raw_products"] == counts["raw_files"] == 1
    assert counts["backups"] == 1 and not dump.exists()  # API 由来のデータを含むバックアップも消す
    assert counts["group_decisions"] == 0
    assert service.repo.stats()["products"] == 0
    assert list(service.raw.iter_files()) == []


def test_purge_with_zero_retention_keeps_products(service, ok_payload):
    """RETENTION_DAYS=0（2026-12-11 ユーザー判断）: 商品データ・生JSONは消さない。バックアップは7日で入れ替え。"""
    old_at = datetime.now(UTC) - timedelta(days=400)
    assert seed(service.repo, ok_payload, at=old_at) == 1
    path = service.raw.write("yahoo", "k" * 32, {"q": "x"}, {"hits": []}, old_at)
    old = time.time() - 400 * 86400
    os.utime(path, (old, old))
    service.backups.mkdir(parents=True)
    dump = service.backups / "fashion_search-old.dump"
    dump.write_bytes(b"x")
    os.utime(dump, (old, old))
    counts = service.purge(retention_days=0)
    assert counts["products"] == counts["raw_products"] == counts["raw_files"] == 0
    assert counts["backups"] == 1 and not dump.exists()
    assert service.repo.stats()["products"] == 1 and path.exists()


def test_purge_keeps_recent(service):
    counts = service.purge(retention_days=7)
    assert {"search_requests", "products", "raw_products", "raw_files", "backups"} <= set(counts)
    assert not any(counts.values())


@respx.mock
def test_api_search_reads_db_only_and_never_calls_yahoo(monkeypatch, service, ok_payload):
    import app.main as m

    route = respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    seed(service.repo, ok_payload)  # 裏側の収集で保存した状態
    monkeypatch.setattr(m, "_service", service)
    with TestClient(m.app) as c:
        all_ = c.get("/api/search").json()
        hit = c.get("/api/search", params={"q": "リップストップ"}).json()
        none = c.get("/api/search", params={"q": "存在しない語"}).json()
        pct = c.get("/api/search", params={"q": "100%"}).json()  # LIKE の % はエスケープ
        cheap = c.get("/api/search", params={"price_to": 1}).json()
        stats = c.get("/api/storage").json()
    assert route.call_count == 0  # 画面の検索では API を呼ばない
    assert all_["total"] == stats["products"] >= 1
    assert all_["latest_fetched_at"] is not None
    assert hit["total"] == 1 and "リップストップ" in hit["products"][0]["product_name"]
    assert none["total"] == 0 and pct["total"] == 0 and cheap["total"] == 0


def test_keyword_search_reads_headline_from_raw_after_raw_hit_is_cleared(db, ok_payload):
    payload = {"hits": [dict(ok_payload["hits"][0], headLine="キャッチコピーだけの語")]}
    seed(db, payload)
    with db.connect() as conn:
        (raw_hit,) = conn.execute("SELECT raw_hit FROM products").fetchone()
    assert raw_hit is None  # 新しい加工は raw_hit を持たない
    assert db.search_products(terms=["キャッチコピーだけの語"]).total == 1


def test_api_search_filters(monkeypatch, service, ok_payload):
    import app.main as m

    seed(service.repo, ok_payload)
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


def test_own_category_is_stored(service, ok_payload):
    seed(service.repo, ok_payload)
    counts = service.repo.category_counts()
    assert sum(counts.values()) > 0  # 加工時に独自カテゴリが付く


def _insert(
    db, sid, *, categories=("pants",), price=1000, group_id=None, shop="s", in_stock=True, **fields
):
    from psycopg.types.json import Jsonb

    from app.models.product import Product
    from app.storage import search_index

    data = Product(source="test", source_product_id=sid, price=price).model_dump(mode="json")
    data.update(fields)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO products (source, source_product_id, product, raw_hit, price, shop_id, "
            "group_id, first_seen_at, fetched_at, own_category_ids, in_stock) "
            "VALUES ('test', %s, %s, %s, %s, %s, %s, now(), now(), %s, %s)",
            (sid, Jsonb(data), Jsonb({}), price, shop, group_id, list(categories), in_stock),
        )
        search_index.write(conn, "test", sid, data)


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


def test_search_never_shows_sold_out(db):
    """売り切れ・在庫不明は載せない（2026-12-10 ユーザー判断）。in_stock=false を渡しても同じ。"""
    _insert(db, "ok")
    _insert(db, "sold", in_stock=False)
    _insert(db, "unknown", in_stock=None)
    for flag in (None, False, True):
        r = db.search_products(in_stock=flag)
        assert [p.source_product_id for p in r.products] == ["ok"]


def test_search_filters_by_source(db):
    """取得元（yahoo / colorme）で絞る。省略・両方はすべて。"""
    _insert(db, "y1")
    _insert(db, "c1")
    with db.connect() as conn:
        conn.execute("UPDATE products SET source = 'yahoo' WHERE source_product_id = 'y1'")
        conn.execute("UPDATE products SET source = 'colorme' WHERE source_product_id = 'c1'")
    ids = lambda r: sorted(p.source_product_id for p in r.products)  # noqa: E731
    assert ids(db.search_products()) == ["c1", "y1"]
    assert ids(db.search_products(sources=["colorme"])) == ["c1"]
    assert ids(db.search_products(sources=["yahoo"])) == ["y1"]
    assert ids(db.search_products(sources=["yahoo", "colorme"])) == ["c1", "y1"]


def test_gender_filter_keeps_unknown_gender(db):
    """性別不明（カラーミーなど）はメンズ・レディースどちらにも出す。別の性別だけ外す。"""
    _insert(db, "m")
    _insert(db, "w")
    _insert(db, "u")
    with db.connect() as conn:
        conn.execute("UPDATE products SET gender = 'men' WHERE source_product_id = 'm'")
        conn.execute("UPDATE products SET gender = 'women' WHERE source_product_id = 'w'")
    ids = lambda r: sorted(p.source_product_id for p in r.products)  # noqa: E731
    assert ids(db.search_products(gender="men")) == ["m", "u"]
    assert ids(db.search_products(gender="women")) == ["u", "w"]


def test_color_families_any_of_and_unknown(monkeypatch, db):
    """色の系統は複数選ぶと「どれかに当たる」。系統がない商品は判定不可（不一致にしない）。"""
    import app.main as m

    _insert(db, "blk", color_families=["黒"])
    _insert(db, "nvy", color_families=["紺", "白"])
    _insert(db, "red", color_families=["赤"])
    _insert(db, "none", colors=["FADED"], color_families=[])
    r = db.search_products(color_families=["黒", "紺"], grouped=False)
    assert {p.source_product_id for p in r.products} == {"blk", "nvy"}
    assert r.counts == {"match": 2, "unknown": 1}
    u = db.search_products(color_families=["黒"], grouped=False, verdict="unknown")
    assert [p.source_product_id for p in u.products] == ["none"]
    svc = type("S", (), {"repo": db, "purge": lambda self, days: None})()
    monkeypatch.setattr(m, "_service", svc)
    with TestClient(m.app) as c:
        res = c.get("/api/search", params=[("color_family", "navy"), ("color_family", "red")])
        assert {p["source_product_id"] for p in res.json()["products"]} == {"nvy", "red"}
        assert c.get("/api/search", params={"color_family": "nope"}).status_code == 400
        colors = c.get("/api/options").json()["colors"]
        assert {"id": "black", "name": "黒"}.items() <= colors[0].items()


def test_keyword_matches_extracted_material_fabric_and_category(db):
    """キーワードが素材・生地・カテゴリの名前そのものなら、読み取った情報でも当たる。"""
    from app.storage.repository import term_vocab

    assert term_vocab("ウール")[0] == ["wool"]
    assert term_vocab("Ripstop")[1] == ["ripstop"]
    assert term_vocab("ウールっぽい") == ([], [], [])  # 部分一致にはしない
    ev = {"snippet": "x", "source_field": "description"}
    _insert(db, "w", product_name="EASY PANTS", materials=[{"material": "wool", "evidence": ev}])
    _insert(db, "r", product_name="JACKET", fabric_structure=[{"name": "ripstop", "evidence": ev}])
    _insert(db, "n", product_name="WOOL SHIRT")  # 商品名に書いてあれば従来どおり当たる
    _insert(
        db, "x", product_name="COTTON PANTS", materials=[{"material": "cotton", "evidence": ev}]
    )
    ids = lambda r: {p.source_product_id for p in r.products}  # noqa: E731
    assert ids(db.search_products(terms=["ウール"])) == {"w"}
    assert ids(db.search_products(terms=["wool"])) == {"w", "n"}
    assert ids(db.search_products(terms=["リップストップ"])) == {"r"}
    assert ids(db.search_products(terms=["ウール", "PANTS"])) == {"w"}


def test_keyword_matches_brand_aliases(db):
    """キーワードがブランドの日本語名・別表記そのものなら、商品名に書かれていなくても当たる。"""
    from app.storage.repository import term_brands

    assert term_brands("ナナミカ") == ["nanamica"]
    assert term_brands("NANAMICA") == ["nanamica"]
    assert term_brands("ナナ") == []  # 部分一致・短い語は当てない
    _insert(db, "n1", product_name="Wide Denim Pants")
    _insert(db, "x1", product_name="Wide Denim Pants")
    with db.connect() as conn:
        conn.execute("UPDATE products SET master_brand = 'nanamica' WHERE source_product_id = 'n1'")
    r = db.search_products(terms=["ナナミカ"])
    assert [p.source_product_id for p in r.products] == ["n1"]


def test_group_price_range_uses_in_stock_offers(db):
    """グループの価格の幅は買える（在庫ありの）出品で。全部売り切れなら全出品で。"""
    from collection.grouping import refresh_prices

    with db.connect() as conn:
        g1, g2 = (
            conn.execute(
                "INSERT INTO product_groups (group_key, method, offer_count, shop_count, "
                "min_price, max_price, updated_at) VALUES (%s, 'model', 2, 2, 0, 0, now()) "
                "RETURNING id",
                (k,),
            ).fetchone()[0]
            for k in ("model:a", "model:b")
        )
    _insert(db, "a1", price=8000, group_id=g1, in_stock=False)  # 売り切れの方が安い
    _insert(db, "a2", price=12000, group_id=g1)
    _insert(db, "b1", price=5000, group_id=g2, in_stock=False)
    _insert(db, "b2", price=6000, group_id=g2, in_stock=False)
    refresh_prices(db)
    with db.connect() as conn:
        got = dict(
            (k, (lo, hi))
            for k, lo, hi in conn.execute(
                "SELECT group_key, min_price, max_price FROM product_groups"
            )
        )
    assert got == {"model:a": (12000, 12000), "model:b": (5000, 6000)}


def test_shop_options_include_colorme_shops(monkeypatch, db):
    """検索の店の選択肢に、カラーミーの店（商品が掲載中のもの）も出る。"""
    import app.main as m

    _insert(db, "c1", shop="cm-fixture")
    with db.connect() as conn:
        conn.execute("UPDATE products SET condition = 'new'")
    svc = type("S", (), {"repo": db, "purge": lambda self, days: None})()
    monkeypatch.setattr(m, "_service", svc)
    m.clear_summary_cache()
    with TestClient(m.app) as c:
        shops = c.get("/api/options").json()["shops"]
        cm = [s for s in shops if s["seller_id"] == "cm-fixture"]
        assert cm and cm[0]["platform"] == "colorme" and cm[0]["count"] == 1
        assert c.get("/api/search", params={"seller_id": "cm-fixture"}).json()["total"] == 1
