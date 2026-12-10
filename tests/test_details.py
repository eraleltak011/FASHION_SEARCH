"""商品詳細（商品コード検索 API itemLookup）の収集・保存・加工のテスト。実APIは呼ばない。"""

from __future__ import annotations

import copy
from datetime import UTC, datetime

import httpx
import pytest
import respx

from app.providers.base import RateLimitError
from app.providers.yahoo import ITEM_LOOKUP_ENDPOINT, YahooShoppingProvider
from collection.collectors.details import DetailCollector, inventory_rows, parse_lookup
from collection.collectors.yahoo import StopCollection
from collection.processors.common import Processor
from collection.repository import CollectionRepository
from collection.review import list_items
from tests.conftest import DUMMY_CLIENT_ID
from tests.test_collection import MASTERS, hit, make_cfg, upsert

T0 = datetime(2026, 12, 1, tzinfo=UTC)
CAPTION = (
    "ルーズシルエットのトラックパンツ。<br>"
    "サイズ  ウエスト  股下  股上  渡り幅  裾幅<br>"
    "2(S)  78  73  29  37  18<br>3(M)  86  76  30  38  19"
)


def lookup_hit(code: str, caption: str = CAPTION) -> dict:
    """架空の itemLookup の Hit（v1 の数字キーのオブジェクト形式）。"""
    return {
        "Name": "テストパンツ",
        "Code": code,
        "Caption": caption,
        "SpAdditional": caption,
        "Additional1": "",
        "Abstract": "",
        "Inventories": {
            "0": {
                "SubCode": f"{code}01",
                "Order": {"0": {"Name": "サイズ", "Value": "2(S)"}, "_container": "Option"},
                "Availability": "outofstock",
                "Quantity": "0",
            },
            "1": {
                "SubCode": f"{code}02",
                "Order": {"0": {"Name": "サイズ", "Value": "3(M)"}, "_container": "Option"},
                "Availability": "instock",
                "Quantity": "1",
            },
            "_container": "Inventory",
        },
    }


def lookup_json(hits: list[dict]) -> dict:
    result = {str(i): h for i, h in enumerate(hits)}
    return {
        "ResultSet": {
            "totalResultsReturned": len(hits),
            "firstResultPosition": "1",
            "0": {"Result": result},
        }
    }


class FakeLookup:
    def __init__(self, hits: dict[str, dict], error: Exception | None = None):
        self.hits = hits
        self.error = error
        self.calls: list[list[str]] = []

    def item_lookup_json(self, codes):
        self.calls.append(list(codes))
        if self.error:
            raise self.error
        return lookup_json([copy.deepcopy(self.hits[c]) for c in codes if c in self.hits])


@pytest.fixture
def cdb(db):
    with db.connect() as conn:
        conn.execute("TRUNCATE item_details, product_sizes")
    return CollectionRepository(db)


def one(db, sql, *args):
    with db.connect() as conn:
        return conn.execute(sql, args).fetchone()


def test_parse_lookup_and_inventories():
    data = lookup_json([lookup_hit("shop-a_p1")])
    hits = parse_lookup(data)
    assert list(hits) == ["shop-a_p1"]
    rows = inventory_rows(hits["shop-a_p1"])
    assert [(r["size_label"], r["availability"], r["quantity"]) for r in rows] == [
        ("2(S)", "outofstock", 0),
        ("3(M)", "instock", 1),
    ]
    assert parse_lookup({"ResultSet": {"totalResultsReturned": 0}}) == {}


@respx.mock
def test_provider_repeats_itemcode_and_hides_appid():
    route = respx.get(ITEM_LOOKUP_ENDPOINT).mock(
        return_value=httpx.Response(200, json=lookup_json([lookup_hit("s_a"), lookup_hit("s_b")]))
    )
    p = YahooShoppingProvider(DUMMY_CLIENT_ID, min_interval=1.0, sleep=lambda _: None)
    data = p.item_lookup_json(["s_a", "s_b"])
    assert set(parse_lookup(data)) == {"s_a", "s_b"}
    q = route.calls[0].request.url.params
    assert q.get_list("itemcode") == ["s_a", "s_b"] and q["responsegroup"] == "large"
    with pytest.raises(ValueError):
        p.item_lookup_json([f"s_{i}" for i in range(21)])  # 1回20件まで


def test_details_fill_measurements_and_sizes(db, cdb):
    pants = hit("p1", name="ALPHA トラックパンツ", desc="軽い素材のパンツ")
    other = hit("p2", name="ALPHA テストパンツ2")
    upsert(cdb, [pants, other], T0)
    proc = Processor(cdb, make_cfg(), masters=MASTERS)
    proc.run()
    status = "SELECT product->>'measurements_status' FROM products WHERE source_product_id = %s"
    assert one(db, status, "shop-a_shop-a_p1")[0] != "found"

    total, targets = cdb.detail_targets([], 100, 5)
    assert total == 2 and {t[2] for t in targets} == {"shop-a_p1", "shop-a_p2"}
    fake = FakeLookup({"shop-a_p1": lookup_hit("shop-a_p1")})  # p2 は API が返さない
    stats = DetailCollector(cdb, fake).collect(targets)
    assert stats.found == 1 and stats.not_found == 1 and stats.requests == 1
    assert stats.keys == [("yahoo", "shop-a_shop-a_p1")]
    assert one(db, "SELECT count(*) FROM product_sizes")[0] == 2

    # 文章が変わった商品だけ加工し直し、説明文のサイズ表から実寸が取れる
    Processor(cdb, make_cfg(), masters=MASTERS).run(keys=stats.keys)
    assert one(db, status, "shop-a_shop-a_p1")[0] == "found"
    ms = one(db, "SELECT product->'measurements' FROM products WHERE source_product_id = %s",
             "shop-a_shop-a_p1")[0]  # fmt: skip
    assert [(m["waist_cm"], m["inseam_cm"]) for m in ms] == [(78.0, 73.0), (86.0, 76.0)]

    # 取得済み（found / not_found とも）は refetch_days までは対象にしない
    assert cdb.detail_targets([], 100, 5)[0] == 0
    # refetch_days 0（既定）は、どれだけ日がたっても取り直さない
    with cdb.connect() as conn:
        conn.execute("UPDATE item_details SET fetched_at = now() - interval '400 days'")
    assert cdb.detail_targets([], 100, 0)[0] == 0
    assert cdb.detail_targets([], 100, 5)[0] == 2
    # 同じ文章を取り直しても加工し直さない
    again = DetailCollector(cdb, fake).collect([("yahoo", "shop-a_shop-a_p1", "shop-a_p1")])
    assert again.changed == 0


def test_rate_limit_stops_details(db, cdb):
    fake = FakeLookup({}, error=RateLimitError("429", 429))
    with pytest.raises(StopCollection) as e:
        DetailCollector(cdb, fake).collect([("yahoo", "x", "shop-a_x")])
    assert e.value.status == "interrupted"


def test_review_shares_only_measurement_text(db, cdb):
    # 実寸の値はあるが機械では読めない書き方 → 判断待ち（review）
    # （項目ごとにサイズの並びが違うので、機械では読まない）
    caption = "ウエスト：S 76 / M 82 / L 88<br>ワタリ：L 39 / S 36 / M 37.5"
    upsert(cdb, [hit("p1", name="ALPHA パンツ", desc="")], T0)
    Processor(cdb, make_cfg(), masters=MASTERS).run()
    DetailCollector(cdb, FakeLookup({"shop-a_p1": lookup_hit("shop-a_p1", caption)})).collect(
        [("yahoo", "shop-a_shop-a_p1", "shop-a_p1")]
    )
    Processor(cdb, make_cfg(), masters=MASTERS).run()
    cfg = make_cfg()
    shared = type(cfg)(**{**cfg.__dict__, "share_input_types": ("grouping", "measurements")})
    res = list_items(db, cdb, shared, "extraction")
    assert res["units"] == ["measurements"] and res["input_shared"]
    item = res["items"][0]
    assert item["unit"] == "measurements" and "ワタリ" in item["input"]["text"]
    withheld = list_items(db, cdb, cfg, "extraction")
    assert not withheld["input_shared"] and "input" not in withheld["items"][0]
