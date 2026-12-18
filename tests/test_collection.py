"""収集基盤（collection/）のテスト。実APIは呼ばない（架空の商品を返す FakeProvider）。"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta

import pytest

from app.masters import Masters
from app.providers.base import AuthenticationError, BadRequestError, RateLimitError
from app.providers.yahoo import MAX_POSITION, YSearchResponse
from app.storage.raw_store import RawStore
from collection.collectors.planner import FETCHABLE, Partition, split, split_price
from collection.collectors.rate_limit import CollectionLock, LockedError
from collection.collectors.yahoo import Collector, StopCollection
from collection.config import BrandRef, CollectionConfig, ConfigError, ShopPolicy, parse_shop
from collection.ingest import ingest_raw_files
from collection.processors import shops as shop_parsers
from collection.processors.common import Processor, raw_row_from_hit, unit_hash
from collection.repository import CollectionRepository
from collection.review import apply_decisions, list_items, unknown_brands

T0 = datetime(2026, 12, 1, tzinfo=UTC)


# ---------------------------------------------------------------------------
# 架空のデータ
# ---------------------------------------------------------------------------
def hit(
    code: str,
    *,
    seller: str = "shop-a",
    cat: int = 101,
    parent: int = 100,
    price: int = 10000,
    brand: tuple[int, str] | None = (9001, "ALPHA"),
    name: str = "ALPHA テストジャケット",
    desc: str = "",
    stock: bool = True,
) -> dict:
    genres = [{"id": 2495, "name": "メンズファッション", "depth": 1}]
    if parent != cat:
        genres.append({"id": parent, "name": "コート、ジャケット", "depth": 2})
    return {
        "code": f"{seller}_{code}",
        "name": name,
        "description": desc,
        "headLine": "",
        "url": f"https://store.example/{seller}/{code}",
        "condition": "new",
        "inStock": stock,
        "price": price,
        "exImage": {"url": f"https://img.example/{code}.jpg"},
        "genreCategory": {"id": cat, "name": "ジャケット", "depth": 3},
        "parentGenreCategories": genres,
        "brand": {"id": brand[0], "name": brand[1]} if brand else {"name": ""},
        "seller": {"sellerId": seller, "name": "テスト店"},
    }


class FakeProvider:
    """条件（店舗・カテゴリ・ブランド・価格）で絞って、ページを返す。"""

    def __init__(self, hits: list[dict], errors: dict[int, Exception] | None = None):
        self.hits = hits
        self.errors = errors or {}  # n 回目（1始まり）のリクエストで送出する例外
        self.request_count = 0
        self.queries: list = []

    def _match(self, h: dict, q) -> bool:
        if q.shop_id and h["seller"]["sellerId"] != q.shop_id:
            return False
        if q.category_ids:
            ids = {h["genreCategory"]["id"], *(g["id"] for g in h["parentGenreCategories"])}
            if not ids & set(q.category_ids):
                return False
        if q.brand_ids and h["brand"].get("id") not in q.brand_ids:
            return False
        if q.price_from is not None and h["price"] < q.price_from:
            return False
        if q.in_stock is not None and h["inStock"] != q.in_stock:
            return False
        return q.price_to is None or h["price"] <= q.price_to

    def search_with_json(self, q):
        assert q.start + q.results <= MAX_POSITION  # API の制約を守る
        self.request_count += 1
        self.queries.append(q)
        if self.request_count in self.errors:
            raise self.errors[self.request_count]
        sel = [h for h in self.hits if self._match(h, q)]
        page = copy.deepcopy(sel[q.start - 1 : q.start - 1 + q.results])
        data = {
            "totalResultsAvailable": len(sel),
            "totalResultsReturned": len(page),
            "firstResultsPosition": q.start,
            "hits": page,
        }
        return data, YSearchResponse.model_validate(data), 1.0


SHOP = ShopPolicy(name="テスト店", seller_id="shop-a", verified=True)


def make_cfg(*shops: ShopPolicy, publish_unknown: bool = False) -> CollectionConfig:
    return CollectionConfig(
        page_size=50,
        verified_page_sizes=(50,),
        min_interval_sec=3.0,
        image_size=300,
        target_categories=(100, 200),
        category_children={100: (101, 102), 101: (), 102: (), 200: ()},
        category_names={100: "コート、ジャケット", 101: "ジャケット", 102: "コート", 200: "パンツ"},
        price_min=0,
        price_max=1_000_000,
        price_min_width=100,
        publish_unknown_brands=publish_unknown,
        share_input_types=("grouping",),
        shops=shops or (SHOP,),
    )


MASTERS = Masters(
    brand_ids=frozenset({9001}),
    brand_names=frozenset({"alpha"}),
    brand_only_sellers=frozenset(),
    aliases=("ALPHA",),
)


@pytest.fixture
def cdb(db):
    with db.connect() as conn:
        conn.execute("TRUNCATE product_groups, group_candidates, group_decisions")
    return CollectionRepository(db)


@pytest.fixture
def raw(tmp_path):
    return RawStore(tmp_path / "raw")


def collector(cdb, raw, provider, cfg=None, now=T0):
    return Collector(cdb, raw, provider, cfg or make_cfg(), now=lambda: now)


def processor(cdb, cfg=None):
    return Processor(cdb, cfg or make_cfg(), masters=MASTERS)


def upsert(cdb, hits, at):
    cdb.upsert_raw("yahoo", [raw_row_from_hit(h, at) for h in hits])


def one(db, sql, *args):
    with db.connect() as conn:
        return conn.execute(sql, args).fetchone()


# ---------------------------------------------------------------------------
# 冪等性・変更の見分け
# ---------------------------------------------------------------------------
def test_same_products_fetched_twice_are_not_duplicated(db, cdb, raw):
    hits = [hit(f"p{i}") for i in range(3)]
    collector(cdb, raw, FakeProvider(hits)).collect([SHOP])
    processor(cdb).run()
    collector(cdb, raw, FakeProvider(hits), now=T0 + timedelta(hours=1)).collect([SHOP])
    processor(cdb).run()
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 3
    assert one(db, "SELECT count(*) FROM products")[0] == 3
    # 同じ生JSONを取り込み直しても行は増えない
    upsert(cdb, hits, T0)
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 3


def test_older_raw_does_not_overwrite_newer_price_or_stock(db, cdb):
    upsert(cdb, [hit("p1", price=9000, stock=False)], T0 + timedelta(days=1))
    upsert(cdb, [hit("p1", price=10000, stock=True)], T0)  # 古い取得をあとから取り込む
    price, stock, first, last = one(
        db, "SELECT price, in_stock, first_seen_at, last_seen_at FROM raw_products"
    )
    assert (price, stock) == (9000, False)
    assert first == T0 and last == T0 + timedelta(days=1)
    processor(cdb).run()
    assert one(db, "SELECT price, in_stock FROM products")[0:2] == (9000, False)


def test_ingest_raw_files_replay_keeps_latest_published_record(db, cdb, raw):
    latest_at = T0 + timedelta(days=1)
    latest = hit("p1", price=12000, stock=True, desc="綿100%")
    old = hit("p1", price=9000, stock=False, desc="ナイロン100%")
    raw.write("yahoo", "new", {}, {"hits": [latest]}, latest_at)
    assert ingest_raw_files(raw, cdb) == {"files": 1, "hits": 1}
    processor(cdb).run()

    # 遅れて届いた古いファイルを含めて再実行する。
    raw.write("yahoo", "old", {}, {"hits": [old]}, T0)
    assert ingest_raw_files(raw, cdb) == {"files": 2, "hits": 2}
    stats = processor(cdb).run()
    assert stats.processed == stats.market_synced == 0
    assert one(db, "SELECT price, in_stock, fetched_at, raw_json FROM raw_products") == (
        12000,
        True,
        latest_at,
        latest,
    )
    price, stock, fetched, product = one(
        db, "SELECT price, in_stock, fetched_at, product FROM products"
    )
    assert (price, stock, fetched) == (12000, True, latest_at)
    assert product["price"] == 12000
    assert product["availability"]["item_in_stock"] is True
    assert [m["material"] for m in product["materials"]] == ["cotton"]

    # 最新の取得時刻と同じデータの訂正・再加工は引き続き可能。
    corrected = {**latest, "description": "毛100%"}
    raw.write("yahoo", "new", {}, {"hits": [corrected]}, latest_at)
    ingest_raw_files(raw, cdb)
    assert processor(cdb).run().processed == 1
    price, stock, fetched, product = one(
        db, "SELECT price, in_stock, fetched_at, product FROM products"
    )
    assert (price, stock, fetched) == (12000, True, latest_at)
    assert [m["material"] for m in product["materials"]] == ["wool"]


def test_price_only_change_syncs_without_reprocessing(db, cdb):
    upsert(cdb, [hit("p1", price=10000)], T0)
    processor(cdb).run()
    (processed_at,) = one(db, "SELECT processed_at FROM product_processing")
    upsert(cdb, [hit("p1", price=7000, stock=False)], T0 + timedelta(hours=1))
    stats = processor(cdb).run()
    assert stats.processed == 0 and stats.market_synced == 1
    assert one(db, "SELECT processed_at FROM product_processing")[0] == processed_at
    price, stock, product = one(db, "SELECT price, in_stock, product FROM products")
    assert (price, stock, product["price"]) == (7000, False, 7000)
    assert product["availability"]["item_in_stock"] is False


def test_description_change_reprocesses(db, cdb):
    upsert(cdb, [hit("p1", desc="綿100%")], T0)
    processor(cdb).run()
    upsert(cdb, [hit("p1", desc="ナイロン100%")], T0 + timedelta(hours=1))
    stats = processor(cdb).run()
    assert stats.processed == 1
    (product,) = one(db, "SELECT product FROM products")
    assert [m["material"] for m in product["materials"]] == ["nylon"]


def test_unchanged_refetch_only_moves_seen_dates(db, cdb):
    upsert(cdb, [hit("p1")], T0)
    processor(cdb).run()
    upsert(cdb, [hit("p1")], T0 + timedelta(days=2))
    stats = processor(cdb).run()
    assert stats.processed == 0 and stats.market_synced == 0
    assert one(db, "SELECT fetched_at FROM products")[0] == T0 + timedelta(days=2)
    assert one(db, "SELECT last_seen_at FROM product_processing")[0] == T0 + timedelta(days=2)


def test_processed_result_is_reused_after_raw_is_deleted(db, cdb):
    upsert(cdb, [hit("p1", desc="着丈 70cm")], T0)
    processor(cdb).run()
    with db.connect() as conn:
        conn.execute("DELETE FROM raw_products")
    upsert(cdb, [hit("p1", desc="着丈 70cm")], T0 + timedelta(days=1))
    stats = processor(cdb).run()
    assert stats.processed == 0  # 同じ入力なので加工し直さない
    assert one(db, "SELECT count(*) FROM products")[0] == 1


def test_rules_version_change_reprocesses_all(db, cdb, monkeypatch):
    upsert(cdb, [hit("p1"), hit("p2")], T0)
    processor(cdb).run()
    p = processor(cdb)
    p.version = "changed"
    assert p.run().processed == 2


# ---------------------------------------------------------------------------
# 加工単位の状態・判断（LLM・人）
# ---------------------------------------------------------------------------
def test_unknown_is_not_sent_for_review_again(db, cdb):
    upsert(cdb, [hit("p1", desc="シンプルなジャケットです")], T0)
    processor(cdb).run()
    (units,) = one(db, "SELECT units FROM product_processing")
    assert units["measurements"]["status"] == "unknown"  # 寸法の語がない → 確認済み・情報なし
    total, _ = cdb.review_rows(("measurements",), 10)
    assert total == 0


def test_review_list_apply_and_dedupe(db, cdb, monkeypatch):
    from collection.processors import common

    real = common.build_product

    def unread(*a, **k):  # 寸法の数字はあるが、機械では読めなかった状態にする
        p = real(*a, **k)
        p.measurements, p.measurements_status = [], "not_found"
        return p

    monkeypatch.setattr(common, "build_product", unread)
    cfg = make_cfg()
    h = hit("p1", desc="サイズ M 着丈 70 身幅 52")
    upsert(cdb, [h], T0)
    processor(cdb, cfg).run()
    listed = list_items(db, cdb, cfg, "extraction")
    assert listed["total"] == 1 and "input" not in listed["items"][0]  # 本文は出さない（設定）
    item = next(i for i in listed["items"] if i["unit"] == "measurements")
    d = {
        "id": item["id"],
        "input_hash": item["input_hash"],
        "status": "unknown",
        "value": None,
    }
    res = apply_decisions(db, cdb, [d], "llm")
    assert res["accepted"] == 1
    processor(cdb, cfg).run(keys=res["keys"])
    assert cdb.review_rows(("measurements",), 10)[0] == 0  # unknown は2度と出ない
    assert apply_decisions(db, cdb, [d], "llm")["duplicate"] == 1  # 同じ判断の二重登録はしない


def test_llm_values_need_evidence_and_matching_hash(db, cdb, monkeypatch):
    import collection.processors.common as common

    real = common.build_product

    def unreadable(*args, **kwargs):  # 機械の抽出では実寸を読めなかったことにする
        p = real(*args, **kwargs)
        p.measurements, p.measurements_status = [], "not_found"
        return p

    monkeypatch.setattr(common, "build_product", unreadable)
    h = hit("p1", desc="サイズ M 着丈 72 身幅 55 素材は表示の通り")
    upsert(cdb, [h], T0)
    processor(cdb).run()
    (units,) = one(db, "SELECT units FROM product_processing")
    assert units["measurements"]["status"] == "review"
    pid = "shop-a_shop-a_p1"
    good_hash = unit_hash(h, "measurements")
    base = {"id": f"measurements:yahoo:{pid}", "input_hash": good_hash, "status": "processed"}
    bad = [
        {
            **base,
            "value": [{"size": "M", "length_cm": 99}],
            "evidence": "M 着丈 72",
        },  # 値が根拠にない
        {**base, "value": [{"size": "M", "length_cm": 72}], "evidence": "どこにもない文"},
        {
            **base,
            "input_hash": "x",
            "value": [{"size": "M", "length_cm": 72}],
            "evidence": "着丈 72",
        },
    ]
    for d in bad:
        res = apply_decisions(db, cdb, [d], "llm")
        assert res["accepted"] == 0 and res["rejected"], d
    ok = {**base, "value": [{"size": "M", "length_cm": 72, "chest_width_cm": 55}],
          "evidence": "サイズ M 着丈 72 身幅 55"}  # fmt: skip
    res = apply_decisions(db, cdb, [ok], "llm")
    assert res["accepted"] == 1
    processor(cdb).run(keys=res["keys"])
    (product,) = one(db, "SELECT product FROM products")
    assert product["measurements"][0]["length_cm"] == 72
    (units,) = one(db, "SELECT units FROM product_processing")
    assert units["measurements"]["source"] == "llm"


def test_user_decision_is_protected_and_expires_with_input(db, cdb):
    h = hit("p1", name="ALPHA 謎の商品")
    upsert(cdb, [h], T0)
    processor(cdb).run()
    pid = "shop-a_shop-a_p1"
    with db.connect() as conn:
        conn.execute(
            "UPDATE product_processing SET units = jsonb_set(units, '{category,status}', "
            "'\"review\"')"
        )
    d = {
        "id": f"category:yahoo:{pid}",
        "input_hash": unit_hash(h, "category"),
        "status": "processed",
        "value": "coat",
    }
    assert apply_decisions(db, cdb, [d], "user")["accepted"] == 1
    res = apply_decisions(db, cdb, [{**d, "value": "vest"}], "llm")
    assert res["rejected"] and "人の判断" in res["rejected"][0]["reason"]
    processor(cdb).run(keys=[("yahoo", pid)])
    assert one(db, "SELECT own_category_id FROM products")[0] == "coat"
    # 商品名が変わったら人の判断も使わない（失効）
    upsert(cdb, [hit("p1", name="ALPHA ダウンベスト")], T0 + timedelta(hours=1))
    stats = processor(cdb).run()
    assert stats.overrides_expired == 1
    assert one(db, "SELECT own_category_id FROM products")[0] != "coat"


def test_grouping_decisions_are_validated(db, cdb):
    upsert(cdb, [hit("p1"), hit("p2", seller="shop-b")], T0)
    processor(cdb, make_cfg(SHOP, ShopPolicy("B", "shop-b"))).run()
    a, b = "yahoo:shop-a_shop-a_p1", "yahoo:shop-b_shop-b_p2"
    from collection.review import pair_hash

    h = pair_hash(cdb.grouping_info([a, b]), a, b)
    d = {"id": f"grouping:{a}|{b}", "input_hash": h, "decision": "different", "note": "test"}
    assert apply_decisions(db, cdb, [d], "llm")["accepted"] == 1
    assert apply_decisions(db, cdb, [d], "llm")["duplicate"] == 1
    assert apply_decisions(db, cdb, [{**d, "input_hash": "old"}], "llm")["rejected"]
    assert apply_decisions(db, cdb, [{**d, "decision": "same"}], "user")["accepted"] == 1
    assert apply_decisions(db, cdb, [{**d, "decision": "different"}], "llm")["rejected"]


# ---------------------------------------------------------------------------
# 店舗固有の加工・店舗ごとのブランド方針・未知ブランド
# ---------------------------------------------------------------------------
def test_shop_parser_is_applied(db, cdb, monkeypatch):
    calls = []

    def parse(h, product):
        calls.append(h["code"])
        product.measurements_status = "found"
        return {"measurements"}

    monkeypatch.setitem(shop_parsers._PARSERS, "shop-p", parse)
    monkeypatch.setattr(shop_parsers, "_LOADED", True)
    upsert(cdb, [hit("p1", seller="shop-p"), hit("p2")], T0)
    processor(cdb, make_cfg(SHOP, ShopPolicy("P", "shop-p"))).run()
    assert calls == ["shop-p_p1"]
    rows = dict(
        db.connect().execute(
            "SELECT source_product_id, units->'measurements'->>'source' FROM product_processing"
        )
    )
    assert rows == {"shop-p_shop-p_p1": "shop_parser", "shop-a_shop-a_p2": "batch"}


def _ref(name, ids=(), aliases=()):
    from app.masters import brand_key

    al = (name, *aliases)
    return BrandRef(name, frozenset(ids), frozenset(brand_key(a) for a in al), al)


def test_shop_brand_policy_exclude_and_include(db, cdb, raw):
    alpha = _ref("ALPHA", (9001,))
    hits = [
        hit("a1"),
        hit("b1", brand=(9002, "BETA"), name="BETA シャツ"),
        hit("c1", brand=(9003, "ALPHABET"), name="ALPHABET パンツ"),  # 名前の部分一致では除かない
        hit("n1", brand=None, name="ALPHA ノーブランド表記"),
    ]
    excl = ShopPolicy("A", "shop-a", brand_policy="exclude", exclude=(alpha,))
    col = collector(cdb, raw, FakeProvider(hits), make_cfg(excl))
    col.collect([excl])
    stored = {r[0] for r in db.connect().execute("SELECT product_id FROM raw_products")}
    assert stored == {"shop-a_shop-a_b1", "shop-a_shop-a_c1", "shop-a_shop-a_n1"}
    assert col.stats.excluded["brand_excluded"] == 1

    with db.connect() as conn:
        conn.execute("TRUNCATE raw_products, collection_runs, collection_tasks, collection_meta")
    incl = ShopPolicy("A", "shop-a", brand_policy="include", include=(alpha,))
    col = collector(cdb, raw, FakeProvider(hits), make_cfg(incl))
    col.collect([incl])
    stored = {r[0] for r in db.connect().execute("SELECT product_id FROM raw_products")}
    assert stored == {"shop-a_shop-a_a1", "shop-a_shop-a_n1"}  # ブランド未登録は商品名で判定


def test_shop_policy_config_is_validated():
    refs = {"alpha": _ref("ALPHA", (9001,)), "beta": _ref("BETA")}
    s = {"name": "A", "yahoo_seller_id": "a"}
    with pytest.raises(ConfigError):
        parse_shop({**s, "collection": {"brand_policy": "exclude"}}, {}, refs)
    with pytest.raises(ConfigError):
        parse_shop(
            {**s, "collection": {"brand_policy": "include", "include_brands": ["X"]}}, {}, refs
        )
    with pytest.raises(ConfigError):  # ブランドIDのないブランドは API の条件にできない
        parse_shop({**s, "collection": {"strategy": "shop_brands", "request_brands": ["BETA"]}},
                   {}, refs)  # fmt: skip
    with pytest.raises(ConfigError):
        parse_shop({**s, "collection": {"unknown_key": 1}}, {}, refs)
    p = parse_shop({**s, "enabled": False, "collection": {"strategy": "shop_brands",
                    "request_brands": ["ALPHA"]}}, {}, refs)  # fmt: skip
    assert p.request_brand_ids() == (9001,) and not p.enabled


def test_unknown_brands_are_stored_but_not_published(db, cdb, raw):
    hits = [hit("a1"), hit("z1", brand=(7777, "ZETA LABEL"), name="ZETA シャツ")]
    collector(cdb, raw, FakeProvider(hits)).collect([SHOP])
    stats = processor(cdb).run()
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 2  # RAW には入れる
    assert stats.published == 1 and stats.unpublished["not_master_brand"] == 1
    assert one(db, "SELECT count(*) FROM products")[0] == 1
    names = [c["brand"] for c in unknown_brands(cdb)]
    assert "ZETA LABEL" in names
    # 設定で未知ブランドも載せられる（既定は載せない）
    processor(cdb, make_cfg(publish_unknown=True)).run()
    assert one(db, "SELECT count(*) FROM products")[0] == 2


# ---------------------------------------------------------------------------
# ページの上限と条件の分割
# ---------------------------------------------------------------------------
def test_split_by_category_then_children_and_report_gap(db, cdb, raw):
    hits = [hit(f"j{i}", cat=101) for i in range(700)]
    hits += [hit(f"c{i}", cat=102) for i in range(500)]
    hits += [hit(f"x{i}", cat=100, parent=100) for i in range(30)]  # 子カテゴリのない商品
    hits += [hit(f"p{i}", cat=200, parent=200) for i in range(20)]
    prov = FakeProvider(hits)
    col = collector(cdb, raw, prov)
    col.collect([SHOP])
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 1220  # 子カテゴリのない30件は取れない
    gaps = col.stats.uncollected
    assert [(g["missing"], g["reason"]) for g in gaps] == [(30, "category_children")]
    # 分割が必要と分かった条件は2ページ目以降を取らない
    first = [q for q in prov.queries if q.category_ids == (100, 200)]
    assert [q.start for q in first] == [1]


def test_price_split_has_no_overlap_or_gap():
    cfg = make_cfg()
    ranges = split_price(None, None, cfg)
    assert ranges[0][0] == 0 and ranges[-1][1] == cfg.price_max
    assert all(a[1] + 1 == b[0] for a, b in zip(ranges, ranges[1:], strict=False))
    lo, hi = split_price(1000, 1999, cfg)
    assert lo == (1000, 1499) and hi == (1500, 1999)
    assert split_price(1000, 1100, cfg) is None  # これより狭くは分けない
    assert split(Partition((101,), (), 1000, 1100), cfg) is None


def test_unsplittable_condition_is_reported_as_uncollected(db, cdb, raw):
    hits = [hit(f"j{i}", cat=200, parent=200, price=5000) for i in range(1050)]
    cfg = make_cfg()
    cfg = CollectionConfig(**{**cfg.__dict__, "price_min_width": 10_000_000})
    col = collector(cdb, raw, FakeProvider(hits), cfg)
    col.collect([SHOP])
    assert one(db, "SELECT count(*) FROM raw_products")[0] == FETCHABLE
    assert [(g["missing"], g["reason"]) for g in col.stats.uncollected] == [(51, "limit")]


def test_split_is_reused_next_time(db, cdb, raw):
    hits = [hit(f"j{i}", cat=101) for i in range(700)] + [hit(f"c{i}", cat=102) for i in range(500)]
    collector(cdb, raw, FakeProvider(hits)).collect([SHOP])
    prov = FakeProvider(hits)
    collector(cdb, raw, prov, now=T0 + timedelta(days=1)).collect([SHOP])
    assert {q.category_ids for q in prov.queries} == {(101,), (102,), (200,)}  # 分割を最初から使う


# ---------------------------------------------------------------------------
# 在庫ありだけを取る・一覧に出なかった商品を在庫切れにする（2026-12-11）
# ---------------------------------------------------------------------------
def _stock(db, code):
    row = one(
        db, "SELECT in_stock FROM raw_products WHERE product_id = %s", f"shop-a_shop-a_{code}"
    )
    return row[0]


def test_listing_requests_only_in_stock_items(db, cdb, raw):
    prov = FakeProvider([hit("p1"), hit("p2", stock=False)])
    collector(cdb, raw, prov).collect([SHOP])
    assert prov.queries and all(q.in_stock is True for q in prov.queries)
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 1


def test_unlisted_items_become_out_of_stock_after_complete_run(db, cdb, raw):
    collector(cdb, raw, FakeProvider([hit(f"p{i}") for i in range(4)])).collect([SHOP])
    later = T0 + timedelta(days=1)
    hits = [hit(f"p{i}") for i in range(3)]  # p3 が一覧から消えた（売り切れ）
    col = collector(cdb, raw, FakeProvider(hits), now=later)
    col.collect([SHOP])
    assert col.stats.stock_out == {"shop-a": 1}
    assert _stock(db, "p3") is False and _stock(db, "p0") is True
    note = one(db, "SELECT raw_json->'_stock_update'->>'reason', raw_json->>'inStock' "
               "FROM raw_products WHERE product_id = 'shop-a_shop-a_p3'")  # fmt: skip
    assert note == ("not_listed_in_stock", "false")
    # 価格・在庫の同期で products にも反映される
    processor(cdb).run()
    assert (
        one(db, "SELECT in_stock FROM products WHERE source_product_id = 'shop-a_shop-a_p3'")[0]
        is False
    )


def test_failed_condition_keeps_stock(db, cdb, raw):
    collector(cdb, raw, FakeProvider([hit("p1"), hit("p2")])).collect([SHOP])
    prov = FakeProvider([hit("p1")], errors={1: BadRequestError("400", 400)})
    col = collector(cdb, raw, prov, now=T0 + timedelta(days=1))
    col.collect([SHOP])
    assert col.stats.stock_out == {} and _stock(db, "p2") is True


def test_uncollected_range_keeps_stock(db, cdb, raw):
    base = [hit(f"j{i}", cat=101) for i in range(700)] + [hit(f"c{i}", cat=102) for i in range(500)]
    gap = [hit(f"x{i}", cat=100, parent=100) for i in range(30)]  # 子カテゴリのない商品は取れない
    first = collector(cdb, raw, FakeProvider(base + gap))
    first.collect([SHOP])
    assert first.stats.stock_out_skipped[0]["reason"] == "uncollected"
    # 次の回は分割を使い回すので未収集範囲は報告されないが、引き継いで更新しない
    col = collector(cdb, raw, FakeProvider(base[:-1] + gap), now=T0 + timedelta(days=1))
    col.collect([SHOP])
    assert col.stats.uncollected == []
    assert col.stats.stock_out_skipped == [{"shop": "shop-a", "reason": "uncollected", "count": 0}]
    assert _stock(db, "c499") is True


def test_too_many_missing_items_are_not_marked(db, cdb, raw):
    collector(cdb, raw, FakeProvider([hit(f"p{i}") for i in range(4)])).collect([SHOP])
    col = collector(cdb, raw, FakeProvider([hit("p0")]), now=T0 + timedelta(days=1))
    col.collect([SHOP])  # 4件中3件が消えた → 一覧の異常かもしれないので更新しない
    assert col.stats.stock_out_skipped[0]["reason"] == "too_many"
    assert _stock(db, "p3") is True


def test_items_outside_target_categories_are_not_touched(db, cdb, raw):
    collector(cdb, raw, FakeProvider([hit("p1"), hit("p2")])).collect([SHOP])
    upsert(cdb, [hit("bag", cat=900, parent=900)], T0)  # 対象カテゴリの外（別の経路で入った）
    col = collector(cdb, raw, FakeProvider([hit("p1"), hit("p2")]), now=T0 + timedelta(days=1))
    col.collect([SHOP])
    assert col.stats.stock_out == {"shop-a": 0} and _stock(db, "bag") is True


def test_in_stock_only_off_keeps_old_behaviour(db, cdb, raw):
    cfg = CollectionConfig(**{**make_cfg().__dict__, "in_stock_only": False})
    prov = FakeProvider([hit("p1"), hit("p2", stock=False)])
    col = collector(cdb, raw, prov, cfg)
    col.collect([SHOP])
    assert all(q.in_stock is None for q in prov.queries) and col.stats.stock_out == {}
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 2


# ---------------------------------------------------------------------------
# 中断・再開・エラー・排他
# ---------------------------------------------------------------------------
def test_interrupted_collection_resumes_without_refetching(db, cdb, raw):
    hits = [hit(f"p{i}") for i in range(120)]  # 3ページ
    prov = FakeProvider(hits, errors={2: RateLimitError("429", 429)})
    with pytest.raises(StopCollection) as e:
        collector(cdb, raw, prov).collect([SHOP])
    assert e.value.status == "interrupted"
    run = cdb.latest_run()
    assert run["status"] == "interrupted" and run["request_count"] == 2
    prov2 = FakeProvider(hits)
    res = collector(cdb, raw, prov2).collect([SHOP], run["id"])
    assert res["status"] == "completed"
    assert [q.start for q in prov2.queries] == [51, 101]  # 1ページ目は取り直さない
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 120
    assert cdb.run(run["id"])["request_count"] == 4


def test_auth_error_stops_everything(db, cdb, raw):
    other = ShopPolicy("B", "shop-b")
    prov = FakeProvider([hit("p1")], errors={1: AuthenticationError("403", 403)})
    with pytest.raises(StopCollection) as e:
        collector(cdb, raw, prov, make_cfg(SHOP, other)).collect([SHOP, other])
    assert e.value.status == "failed" and prov.request_count == 1  # 次の店舗にも進まない
    assert cdb.latest_run()["status"] == "failed"


def test_bad_request_fails_only_that_condition(db, cdb, raw):
    other = ShopPolicy("B", "shop-b")
    prov = FakeProvider([hit("p1", seller="shop-b")], errors={1: BadRequestError("400", 400)})
    col = collector(cdb, raw, prov, make_cfg(SHOP, other))
    col.collect([SHOP, other])
    assert col.stats.errors["BadRequestError"] == 1
    assert col.stats.shops_done == ["shop-b"]  # 失敗した店舗は完了にしない
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 1


def test_lock_prevents_parallel_runs(db):
    from app.config import get_settings

    info = get_settings().database_conninfo()
    with CollectionLock(info), pytest.raises(LockedError), CollectionLock(info):
        pass
    with CollectionLock(info):  # 解放後は取れる
        pass


def test_items_without_code_are_not_registered(db, cdb, raw):
    bad = hit("p1")
    bad["code"] = None
    col = collector(cdb, raw, FakeProvider([bad, hit("p2")]))
    col.collect([SHOP])
    assert col.stats.errors["missing_code"] == 1
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 1


# ---------------------------------------------------------------------------
# 保持期限・移行
# ---------------------------------------------------------------------------
def test_retention_dry_run_and_apply(db, cdb, raw):
    old = datetime.now(UTC) - timedelta(days=10)
    upsert(cdb, [hit("old")], old)
    upsert(cdb, [hit("new")], datetime.now(UTC))
    processor(cdb).run()
    dry = db.purge(7, dry_run=True)
    assert dry["raw_products"] == 1 and dry["products"] == 1 and dry["product_processing"] == 1
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 2  # dry-run は消さない
    db.purge(7)
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 1
    assert one(db, "SELECT count(*) FROM products")[0] == 1


def test_raw_retention_does_not_delete_processed_master(db, cdb):
    now = datetime.now(UTC)
    upsert(cdb, [hit("p1")], now - timedelta(days=10))
    processor(cdb).run()
    with db.connect() as conn:  # 加工済みは最近の再取得で確認できている
        conn.execute("UPDATE products SET fetched_at = now()")
        conn.execute("UPDATE product_processing SET last_seen_at = now()")
    db.purge(7)
    assert one(db, "SELECT count(*) FROM raw_products")[0] == 0
    assert one(db, "SELECT count(*) FROM products")[0] == 1


# ---------------------------------------------------------------------------
# Web との互換
# ---------------------------------------------------------------------------
def test_processed_products_are_served_by_existing_api(db, cdb, monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as m

    upsert(cdb, [hit("p1", price=12000)], datetime.now(UTC))
    processor(cdb).run()
    svc = type("S", (), {"repo": db, "purge": lambda self, days: None})()
    monkeypatch.setattr(m, "_service", svc)
    with TestClient(m.app) as c:
        res = c.get("/api/products/yahoo/shop-a_shop-a_p1")
        assert res.status_code == 200
        assert res.json()["product"]["price"] == 12000
        found = c.get("/api/search", params={"q": "テストジャケット"}).json()
        assert found["total"] >= 1


def test_add_brands_registers_only_flagged_yahoo_shops(db):
    """Yahoo! の店のマスタにないブランドをマスタに足す（2026-12-13 から全店が既定）。"""
    from collection.colorme.brands import register_brands

    assert parse_shop({"name": "A", "yahoo_seller_id": "a"}, {}, {}).add_brands
    assert not parse_shop(
        {"name": "B", "yahoo_seller_id": "b", "add_brands": False}, {}, {}
    ).add_brands
    with pytest.raises(ConfigError):
        parse_shop({"name": "C", "yahoo_seller_id": "c", "add_brands": "yes"}, {}, {})

    cdb = CollectionRepository(db)
    rows = []
    for i, (shop, brand) in enumerate(
        [("shop-new", "NEWBRAND"), ("shop-new", "NEWBRAND"), ("shop-old", "OLDBRAND"),
         ("shop-old", "OLDBRAND"), ("shop-new", "ONCE"),
         ("shop-new", "ブランド登録なし"), ("shop-new", "ブランド登録なし")]
    ):  # fmt: skip
        hit = {"code": f"y{i}", "name": f"{brand} JACKET", "brand": {"name": brand},
               "genreCategory": {"id": 1, "name": "ジャケット"}, "seller": {"sellerId": shop}}  # fmt: skip
        rows.append(raw_row_from_hit(hit, datetime.now(UTC)))
    cdb.upsert_raw("yahoo", rows)
    m = Masters(brand_ids=frozenset(), brand_names=frozenset(), brand_only_sellers=frozenset())
    try:
        assert register_brands(cdb, m, provider="yahoo", shops=["shop-new"]) == ["NEWBRAND"]
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM brand_additions")


def test_yahoo_brands_skip_prefix_rule(db):
    """Yahoo! の登録ブランドは、ほかのブランド名で始まっていても足す（THE NORTH FACE と
    THE NORTH FACE PURPLE LABEL は別。2026-12-13）。カラーミーは今までどおり足さない。"""
    from collection.colorme.brands import register_brands

    cdb = CollectionRepository(db)
    rows = []
    for i, brand in enumerate(["NORTH SIDE", "NORTH SIDE", "NORTH SIDE LAB", "NORTH SIDE LAB"]):
        hit = {"code": f"z{i}", "name": f"{brand} JACKET", "brand": {"name": brand},
               "genreCategory": {"id": 1, "name": "ジャケット"}, "seller": {"sellerId": "shop-z"}}  # fmt: skip
        rows.append(raw_row_from_hit(hit, datetime.now(UTC)))
    cdb.upsert_raw("yahoo", rows)
    m = Masters(brand_ids=frozenset(), brand_names=frozenset(), brand_only_sellers=frozenset())
    try:
        added = register_brands(cdb, m, provider="yahoo", shops=["shop-z"])
        assert sorted(added) == ["NORTH SIDE", "NORTH SIDE LAB"]
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM brand_additions")
