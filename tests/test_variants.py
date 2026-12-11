"""色×サイズごとの在庫（app/variants.py）と「在庫のあるサイズ」の検索。例はすべて架空のデータ。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.models.product import Product
from app.variants import (
    apply_variants,
    colorme_variants,
    drop_sizes,
    normalize_size,
    sort_sizes,
    split_value,
    yahoo_variants,
)
from tests.test_storage import _insert

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _cm(variants, control="option"):
    return {"_colorme": {"inventory_control": control, "variants": variants}}


def _v(o1, o2="", stock=1, title=None):
    return {"id": 1, "title": title or o1, "option1_value": o1, "option2_value": o2,
            "stock_num": stock}  # fmt: skip


def _rows(vs):
    return [(v.color, v.size, v.size_alias, v.in_stock) for v in vs]


# ------------------------------------------------------------------ サイズの正規化
@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("M", ("M", None)),
        ("ｍ", ("M", None)),
        ("１", ("1", None)),
        ("Size 1", ("1", None)),
        ("サイズ:M", ("M", None)),
        ("Lサイズ", ("L", None)),
        ("02", ("2", None)),
        ("00", ("00", None)),
        ("3.", ("3", None)),
        ("2XL", ("XXL", None)),
        ("SMALL", ("S", None)),
        ("FREE", ("FREE", None)),
        ("F", ("FREE", None)),
        ("ONE SIZE", ("FREE", None)),
        ("ワンサイズ", ("FREE", None)),
        ("one(レンズ幅45mm ブリッジ幅22mm)", ("FREE", None)),
        ("40サイズ(L)", ("40", "L")),
        ("3(L)", ("3", "L")),
        ("M (25cm～27cm)", ("M", None)),
        ("[M](メンズ:Mサイズ相当)", ("M", None)),
        ("L-SIZE", ("L", None)),
        ("三(M)", ("3", "M")),
        ("W32", ("32", None)),
        ("32インチ", ("32", None)),
        ("6 1/2(24.5cm)", ("6.5", None)),
        ("26.0cm", ("26cm", None)),
        ("US9.5", ("US9.5", None)),
        ("M SOLD OUT!!!", ("M", None)),
        # 靴のハーフサイズ・US/UK 表記（後ろの cm・括弧は捨てる）
        ("8H(26.5cm)", ("8.5", None)),
        ("28H 残り1", ("28.5", None)),
        ("US10.0(JP28.0)", ("US10", None)),
        ("US8.5 26.5cm", ("US8.5", None)),
        ("US5H(JP23.5cm)", ("US5.5", None)),
        # 範囲・FITS ALL・ローマ数字・番号つきのキッズサイズ
        ("S~M", ("S-M", None)),
        ("L-XL", ("L-XL", None)),
        ("41-42（26cm）", ("41-42", None)),
        ("FITS ALL", ("FREE", None)),
        ("FR", ("FREE", None)),
        ("II.", ("2", None)),
        ("(3)140", ("140", None)),
    ],
)
def test_normalize_size(raw, want):
    assert normalize_size(raw) == want


@pytest.mark.parametrize(
    "raw", ["BLACK", "ネイビー", "925 SILVER", "ONE WASH", "-----", "", "BLACK-WHITE", "V", "1.4M"]
)
def test_not_a_size(raw):
    assert normalize_size(raw) is None


def test_size_order():
    assert sort_sizes(["XL", "S", "FREE", "M", "XS", "L", "XXL"]) == [
        "XS", "S", "M", "L", "XL", "XXL", "FREE",
    ]  # fmt: skip
    assert sort_sizes(["3", "0", "2", "1"]) == ["0", "1", "2", "3"]
    assert sort_sizes(["32", "30", "28", "34"]) == ["28", "30", "32", "34"]
    # 英字 → 数字 → FREE
    assert sort_sizes(["FREE", "2", "M"]) == ["M", "2", "FREE"]


def test_split_value():
    assert split_value("Rice / Size 1") == (("1", None), "RICE")
    assert split_value("ブラック／Size M") == (("M", None), "ブラック")
    assert split_value("BLACK/BROWN") == (None, "BLACK/BROWN")  # 2色の組み合わせは分けない
    assert split_value("18K / SILVER") == (None, "18K / SILVER")
    assert split_value("2/M") == (("2", "M"), None)
    assert split_value("3 ／ 着丈76cm 胸囲112cm") == (("3", None), None)  # 寸法は色にしない
    assert split_value("0(W31/L29)") == (("0", None), None)  # 括弧の中の / では分けない
    assert split_value("OFF/4") == (("4", None), "OFF")
    assert split_value("UK6/IT38") == (("UK6/IT38", None), None)
    assert sort_sizes(["L-XL", "S-M", "FREE", "M-L"]) == ["S-M", "M-L", "L-XL", "FREE"]


# ------------------------------------------------------------------ カラーミー
def test_colorme_option_order_differs_by_shop():
    # 店A: option1 = 色、option2 = サイズ
    a, st = colorme_variants(_cm([_v("Black", "S", 0), _v("Black", "M", 2), _v("Navy", "M", 1)]))
    assert st == "found"
    assert _rows(a) == [
        ("BLACK", "S", None, False),
        ("BLACK", "M", None, True),
        ("NAVY", "M", None, True),
    ]
    # 店B: option1 = サイズ、option2 = 色
    b, _ = colorme_variants(_cm([_v("M", "Black", 2), _v("S", "Black", 0)]))
    assert _rows(b) == [("BLACK", "S", None, False), ("BLACK", "M", None, True)]


def test_colorme_sold_out_marks_and_separators():
    vs, st = colorme_variants(
        _cm(
            [
                _v("Rice / Size 1(SOLD OUT)", stock=0),
                _v("Rice / Size 2", stock=3),
                _v("-------------", stock=0),  # 区切りの行
                _v(
                    "Rice / Size 3(SOLD OUT)", stock=2
                ),  # 在庫数が残っていても SOLD OUT 表記は在庫なし
                _v("Ink", "L×", stock=1),  # 末尾の × は在庫なし
                _v("Ink", "M 残り1", stock=1),
                _v("Ink", "S[SOLD]", stock=0),
            ]
        )
    )
    assert st == "found"
    assert _rows(vs) == [
        ("RICE", "1", None, False),
        ("RICE", "2", None, True),
        ("RICE", "3", None, False),
        ("INK", "S", None, False),
        ("INK", "M", None, True),
        ("INK", "L", None, False),
    ]


def test_colorme_without_option_stock_is_not_guessed():
    # 在庫を商品単位で管理: オプションごとの在庫は分からない（商品全体の在庫から推測しない）
    vs, st = colorme_variants(_cm([_v("S", stock=None), _v("M", stock=None)], control="product"))
    assert (vs, st) == ([], "unknown")
    assert colorme_variants(_cm([], control="product")) == ([], "not_found")
    assert colorme_variants({"name": "Yahoo! の hit"}) == ([], "unknown")


# ------------------------------------------------------------------ Yahoo!
def _inv(rows):
    out = {}
    for i, (color, size, avail) in enumerate(rows):
        order = {}
        if color is not None:
            order[str(len(order))] = {"Name": "カラー", "Value": color}
        if size is not None:
            order[str(len(order))] = {"Name": "サイズ", "Value": size}
        out[str(i)] = {"SubCode": f"x{i}", "Order": {**order, "_container": "Option"},
                       "Quantity": "0" if avail == "outofstock" else "", "Availability": avail}  # fmt: skip
    return {**out, "_container": "Inventory"}


def test_yahoo_inventories():
    inv = _inv(
        [
            ("ブラック", "１", "outofstock"),
            ("ブラック", "２", "instock"),
            ("ネイビー", "１", "instock"),
            ("ネイビー", "２", "outofstock"),
        ]
    )
    vs, st = yahoo_variants(inv)
    assert st == "found"
    assert _rows(vs) == [
        ("ブラック", "1", None, False),
        ("ブラック", "2", None, True),
        ("ネイビー", "1", None, True),
        ("ネイビー", "2", None, False),
    ]
    # 10件以上でも数字キーの順に読む
    many = _inv([(None, str(i), "instock") for i in range(12)])
    assert [v.size for v in yahoo_variants(many)[0]] == [str(i) for i in range(12)]
    assert yahoo_variants(None) == ([], "not_found")  # バリエーションのない商品


def test_apply_variants_as_of():
    p = Product(source="yahoo")
    at = T0 - timedelta(days=5)
    apply_variants(p, {}, fetched_at=T0, inventories=(_inv([("黒", "M", "instock"),
                                                           ("黒", "L", "outofstock"),
                                                           ("白", "S", "instock")]), at))  # fmt: skip
    assert p.variants_status == "found"
    assert p.variants_as_of == at  # Yahoo! は商品詳細の取得日時
    assert p.stock_sizes == ["S", "M"]
    assert p.stock_colors == ["黒", "白"]
    assert p.stock_color_families == ["黒", "白"]

    q = Product(source="yahoo")
    apply_variants(q, {}, fetched_at=T0)  # 商品詳細がない
    assert (q.variants, q.variants_status, q.variants_as_of, q.stock_sizes) == ([], "unknown",
                                                                                None, [])  # fmt: skip

    c = Product(source="colorme")
    apply_variants(c, _cm([_v("BLACK", "40サイズ(L)", 1)]), fetched_at=T0)
    assert c.variants_as_of == T0  # カラーミーは商品ページの取得日時
    assert c.stock_sizes == ["L", "40"]  # 併記の英字サイズでも当たる


# ------------------------------------------------------------------ 加工（Processor）
def test_processor_uses_detail_inventories_and_colorme_stock_updates(db):
    from collection.config import load_config
    from collection.processors.common import Processor, raw_row_from_hit
    from collection.repository import CollectionRepository
    from tests.test_collection import MASTERS, hit, make_cfg, upsert

    cdb = CollectionRepository(db)
    upsert(cdb, [hit("p1", name="ALPHA テストパンツ")], T0)
    at = T0 - timedelta(days=3)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO item_details (provider, product_id, status, raw_json, fetched_at) "
            "VALUES ('yahoo', 'shop-a_shop-a_p1', 'found', %s, %s)",
            (__import__("psycopg").types.json.Jsonb(
                {"Inventories": _inv([("BLACK", "M", "instock"), ("BLACK", "L", "outofstock")])}
            ), at),
        )  # fmt: skip
    Processor(cdb, make_cfg(), masters=MASTERS).run()
    with db.connect() as conn:
        p = conn.execute(
            "SELECT product FROM products WHERE source_product_id = 'shop-a_shop-a_p1'"
        ).fetchone()[0]
    assert p["variants_status"] == "found" and p["stock_sizes"] == ["M"]
    assert datetime.fromisoformat(p["variants_as_of"]) == at

    # カラーミー: オプション別在庫だけが変わっても（商品全体は在庫ありのまま）色×サイズの在庫を更新する
    from app.masters import Masters

    cm_hit = {"code": "9", "name": "TOY / CUPRO SHIRT", "brand": {"name": "TOY"},
              "genreCategory": None, "seller": {"sellerId": "cm-test"}, "inStock": True,
              **_cm([_v("BLACK", "M", 1), _v("BLACK", "L", 0)])}  # fmt: skip
    cdb.upsert_raw("colorme", [raw_row_from_hit(cm_hit, T0)])
    m = Masters(
        brand_ids=frozenset(), brand_names=frozenset({"toy"}), brand_only_sellers=frozenset()
    )
    Processor(cdb, load_config(), masters=m).run()
    changed = {**cm_hit, **_cm([_v("BLACK", "M", 0), _v("BLACK", "L", 2)])}
    cdb.upsert_raw("colorme", [raw_row_from_hit(changed, T0 + timedelta(hours=1))])
    stats = Processor(cdb, load_config(), masters=m).run()
    assert stats.market_synced == 1
    with db.connect() as conn:
        p = conn.execute(
            "SELECT product FROM products WHERE source = 'colorme' AND source_product_id = %s",
            (raw_row_from_hit(cm_hit, T0)["product_id"],),
        ).fetchone()[0]
    assert p["stock_sizes"] == ["L"]


# ------------------------------------------------------------------ 検索
def _variants(*rows):
    return [{"color": c, "size": s, "size_alias": None, "in_stock": st} for c, s, st in rows]


def test_search_stock_size(monkeypatch, db):
    import app.main as m

    _insert(db, "ml", variants=_variants(("黒", "M", True), ("黒", "L", True), ("黒", "S", False)),
            variants_status="found", stock_sizes=["M", "L"])  # fmt: skip
    _insert(db, "s_only", variants=_variants(("黒", "S", True), ("黒", "M", False)),
            variants_status="found", stock_sizes=["S"])  # fmt: skip
    # 色だけのバリエーション（サイズの区別がない）→ 判定不可
    _insert(db, "color_only", variants=_variants(("黒", None, True)), variants_status="found",
            stock_sizes=[], stock_colors=["黒"])  # fmt: skip
    _insert(db, "no_data")  # 色×サイズの在庫が取れていない（商品全体は在庫あり）→ 判定不可
    # 一覧では在庫ありなのに、保存した詳細では全サイズ在庫なし（詳細が古い）→ 判定不可
    _insert(db, "stale", variants=_variants(("黒", "M", False)), variants_status="found",
            stock_sizes=[])  # fmt: skip
    ids = lambda r: sorted(p.source_product_id for p in r.products)  # noqa: E731

    r = db.search_products(stock_sizes=["M"], grouped=False)
    assert ids(r) == ["ml"]
    assert r.counts == {"match": 1, "unknown": 3}  # s_only は不一致（M は在庫なし）
    assert ids(db.search_products(stock_sizes=["M"], grouped=False, verdict="unknown")) == [
        "color_only",
        "no_data",
        "stale",
    ]
    assert ids(db.search_products(stock_sizes=["S", "L"], grouped=False)) == ["ml", "s_only"]

    svc = type("S", (), {"repo": db, "purge": lambda self, days: None})()
    monkeypatch.setattr(m, "_service", svc)
    m.clear_summary_cache()
    with db.connect() as conn:
        conn.execute("UPDATE products SET condition = 'new'")
    with TestClient(m.app) as c:
        # 正規化してから当てる（「ｍ」→ M、「Size S」→ S）
        res = c.get("/api/search", params={"stock_size": "ｍ,Size S", "grouped": "false"})
        assert res.status_code == 200
        assert {p["source_product_id"] for p in res.json()["products"]} == {"ml", "s_only"}
        assert c.get("/api/search", params={"stock_size": "X" * 21}).status_code == 400
        opts = c.get("/api/options").json()["stock_sizes"]
        assert opts[""] == ["S", "M", "L"] and opts["pants"] == ["S", "M", "L"]
        assert c.get("/api/products/test/ml").json()["product"]["stock_sizes"] == ["M", "L"]


def test_processor_reads_details_per_source_in_a_mixed_batch(db):
    """1回分（batch）にカラーミーと Yahoo! が混ざっても、Yahoo! の詳細（在庫の表）を読む。"""
    from app.masters import Masters
    from collection.processors.common import Processor, raw_row_from_hit
    from collection.repository import CollectionRepository
    from tests.test_collection import MASTERS, hit, make_cfg, upsert

    cdb = CollectionRepository(db)
    # 取得元・ID 順で colorme が先に来る → 1回分の先頭はカラーミー
    cm_hit = {"code": "9", "name": "TOY / CUPRO SHIRT", "brand": {"name": "TOY"},
              "genreCategory": None, "seller": {"sellerId": "cm-test"}, "inStock": True,
              **_cm([_v("BLACK", "M", 1)])}  # fmt: skip
    cdb.upsert_raw("colorme", [raw_row_from_hit(cm_hit, T0)])
    upsert(cdb, [hit("p1", name="ALPHA テストパンツ")], T0)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO item_details (provider, product_id, status, raw_json, fetched_at) "
            "VALUES ('yahoo', 'shop-a_shop-a_p1', 'found', %s, %s)",
            (__import__("psycopg").types.json.Jsonb(
                {"Inventories": _inv([("BLACK", "M", "instock")])}
            ), T0),
        )  # fmt: skip
    m = Masters(
        brand_ids=MASTERS.brand_ids,
        brand_names=MASTERS.brand_names | {"toy"},
        brand_only_sellers=MASTERS.brand_only_sellers,
    )
    Processor(cdb, make_cfg(), masters=m).run(batch=10)
    with db.connect() as conn:
        rows = dict(conn.execute("SELECT source, product FROM products").fetchall())
    assert rows["colorme"]["variants_status"] == "found"
    assert rows["yahoo"]["variants_status"] == "found" and rows["yahoo"]["stock_sizes"] == ["M"]
    # 加工の保存で検索用の列・行も書かれる（検索は JSON ではなくこちらを見る）
    with db.connect() as conn:
        cols = dict(conn.execute("SELECT source, s_stock_sizes FROM products").fetchall())
        (nv,) = conn.execute("SELECT count(*) FROM product_variants").fetchone()
    assert cols == {"colorme": ["M"], "yahoo": ["M"]} and nv == 2
    assert db.search_products(stock_sizes=["M"], grouped=False).total == 2


def test_search_conditions_hold_on_the_same_in_stock_variant(db):
    """色×サイズの在庫が取れている商品では、色・在庫のあるサイズ・実寸の条件を、在庫のある
    同じバリエーションで満たすときだけ一致にする（条件ごとに別のサイズ・色で一致させない）。"""
    ev = {"snippet": "x", "source_field": "description"}

    def var(color, size, stock):
        fam = {"BLACK": ["黒"], "NAVY": ["ネイビー"]}[color]
        return {
            "color": color,
            "size": size,
            "size_alias": None,
            "in_stock": stock,
            "families": fam,
        }

    # M（黒・在庫あり、裾幅22）/ S（紺・在庫あり、裾幅18）/ L（黒・在庫なし、裾幅19）
    _insert(
        db, "a",
        variants=[var("BLACK", "M", True), var("NAVY", "S", True), var("BLACK", "L", False)],
        variants_status="found", stock_sizes=["S", "M"], colors=["BLACK", "NAVY"],
        color_families=["黒", "ネイビー"],
        measurements=[{"size": s, "size_key": s, "hem_width_cm": h, "evidence": ev}
                      for s, h in (("S", 18), ("M", 22), ("L", 19))],
        measurements_status="found",
    )  # fmt: skip
    # 在庫の表がない商品は今までどおり条件ごと（サイズ別の在庫を推測しない）
    _insert(
        db, "b", colors=["BLACK"], color_families=["黒"],
        measurements=[{"size": "M", "hem_width_cm": 18, "evidence": ev}],
        measurements_status="found",
    )  # fmt: skip

    def ids(**kw):
        r = db.search_products(grouped=False, **kw)
        return sorted(p.source_product_id for p in r.products), r.counts

    hem20 = {"hem_width_cm": (None, 20)}
    # 「在庫M＋裾幅20以下」: M の裾幅は22 → a は不一致。b は在庫が分からない → 判定不可
    assert ids(stock_sizes=["M"], measures=hem20) == ([], {"match": 0, "unknown": 1})
    assert ids(stock_sizes=["S"], measures=hem20)[0] == ["a"]
    # 「裾幅20以下」だけ: 在庫のある S が当たる（L も19だが在庫なし）
    assert ids(measures=hem20)[0] == ["a", "b"]
    # 「黒＋在庫S」: S は紺だけ → 不一致。「紺＋在庫S」は一致
    assert ids(color_families=["黒"], stock_sizes=["S"])[0] == []
    assert ids(color_families=["ネイビー"], stock_sizes=["S"])[0] == ["a"]
    assert ids(color="NAVY", stock_sizes=["S"])[0] == ["a"]
    # 「黒＋裾幅20以下」: 黒で在庫のある M は22、黒の L(19) は在庫なし → a は不一致
    assert ids(color_families=["黒"], measures=hem20)[0] == ["b"]


def test_apply_variants_sets_size_keys_and_variant_families():
    from app.models.product import Measurement

    p = Product(source="colorme", source_product_id="x")
    p.measurements = [Measurement(size="02"), Measurement(size="Ｆ")]
    apply_variants(p, _cm([_v("BLACK", "2", 1)]), fetched_at=T0)
    assert [m.size_key for m in p.measurements] == ["2", "FREE"]
    assert p.variants[0].families == ["黒"]


def test_reindex_rebuilds_search_columns_from_product_json(db):
    """検索用の列がない（古い）行は reindex で products.product から書き直す。"""
    from psycopg.types.json import Jsonb

    from app.models.product import Product
    from collection.repository import CollectionRepository

    data = Product(source="test", source_product_id="old", price=1000).model_dump(mode="json")
    data.update(
        variants=_variants(("黒", "M", True), ("黒", "S", False)),
        variants_status="found",
        stock_sizes=["M"],
        measurements=[{"size": "02", "hem_width_cm": 18}],
    )
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO products (source, source_product_id, product, raw_hit, price, "
            "first_seen_at, fetched_at, in_stock) VALUES ('test', 'old', %s, %s, 1000, now(), "
            "now(), true)",
            (Jsonb(data), Jsonb({})),
        )
    assert db.search_products(stock_sizes=["M"], grouped=False).total == 0
    assert CollectionRepository(db).reindex_search() == 1
    assert db.search_products(stock_sizes=["M"], grouped=False).total == 1
    with db.connect() as conn:
        assert conn.execute("SELECT size, size_key FROM product_measurements").fetchall() == [
            ("02", "2")
        ]


def test_goods_have_no_sizes():
    from app.models.product import Variant

    p = Product.model_validate(
        {"source": "colorme", "source_product_id": "x", "product_name": "WALLET",
         "own_category_ids": ["goods", "wallet"], "variants_status": "found"}
    )  # fmt: skip
    p.variants = [
        Variant(color="BLACK", size="M", in_stock=False),
        Variant(color="BLACK", size="L", in_stock=True),
        Variant(color="BROWN", size="M", in_stock=False),
    ]
    p.stock_sizes = ["L"]
    drop_sizes(p)
    assert [(v.color, v.size, v.in_stock) for v in p.variants] == [
        ("BLACK", None, True),
        ("BROWN", None, False),
    ]
    assert p.stock_sizes == []
    assert p.stock_colors == ["BLACK"]
    # 服はそのまま
    q = p.model_copy(update={"own_category_ids": ["tops", "tshirt"]})
    q.variants = [Variant(color="BLACK", size="M", in_stock=True)]
    drop_sizes(q)
    assert q.variants[0].size == "M"


# ------------------------------------------------------------------ レビューの指摘（2026-12-11）
def _ev():
    return {"snippet": "x", "source_field": "description"}


def _var(color, size, stock, fam=("黒",)):
    return {"color": color, "size": size, "size_alias": None, "in_stock": stock,
            "families": list(fam)}  # fmt: skip


def _ms(*rows):
    return [{"size": s, "size_key": k, "hem_width_cm": h, "evidence": _ev()} for s, k, h in rows]


def _search(db, **kw):
    r = db.search_products(grouped=False, **kw)
    return sorted(p.source_product_id for p in r.products), r.counts, r.hit_sizes


def test_hit_sizes_satisfy_every_condition_on_the_same_variant(db):
    """強調するサイズは、在庫サイズ・色・実寸の条件を同じ在庫ありのバリエーションで満たすものだけ
    （在庫サイズの条件と実寸の条件を別々のサイズで満たしたものを足し合わせない）。"""
    _insert(
        db, "a",
        variants=[_var("BLACK", "M", True), _var("BLACK", "L", True), _var("BLACK", "S", False)],
        variants_status="found", stock_sizes=["M", "L"], colors=["BLACK"], color_families=["黒"],
        measurements=_ms(("S", "S", 17), ("M", "M", 18), ("L", "L", 19)),
        measurements_status="found",
    )  # fmt: skip
    hem20 = {"hem_width_cm": (None, 20)}
    ids, counts, hits = _search(db, stock_sizes=["M"], measures=hem20)
    assert ids == ["a"] and hits == {"test:a": ["M"]}  # L も裾幅は合うが、選んだのは M
    _, _, hits = _search(db, measures=hem20)
    assert sorted(hits["test:a"]) == ["L", "M"]  # S も裾幅は合うが在庫なし
    _, _, hits = _search(db, stock_sizes=["L"])
    assert hits == {"test:a": ["L"]}
    # 実寸の条件に合った実寸の行（「一致: M」の表示）も同じバリエーションに限る
    r = db.search_products(grouped=False, stock_sizes=["M"], measures=hem20)
    assert r.matched_sizes == {"test:a": ["M"]}


def test_partial_measurements_are_unknown_not_mismatch(db):
    """在庫のあるサイズの実寸が欠けているときは、不一致ではなく判定不可。"""
    # S: 在庫なし 18 / M: 在庫あり 22 / L: 在庫あり 裾幅不明（行はある）
    _insert(
        db, "a",
        variants=[_var("BLACK", "S", False), _var("BLACK", "M", True), _var("BLACK", "L", True)],
        variants_status="found", stock_sizes=["M", "L"], colors=["BLACK"],
        measurements=_ms(("S", "S", 18), ("M", "M", 22), ("L", "L", None)),
        measurements_status="found",
    )  # fmt: skip
    # XL は在庫ありだが実寸の行がない
    _insert(
        db, "b",
        variants=[_var("BLACK", "M", True), _var("BLACK", "XL", True)],
        variants_status="found", stock_sizes=["M", "XL"], colors=["BLACK"],
        measurements=_ms(("M", "M", 22)),
        measurements_status="found",
    )  # fmt: skip
    # 実寸表のサイズ名が在庫の表と合わない（Size 1 / S）: 別のサイズで一致させず判定不可
    _insert(
        db, "c",
        variants=[_var("BLACK", "S", True), _var("BLACK", "M", False)],
        variants_status="found", stock_sizes=["S"], colors=["BLACK"],
        measurements=_ms(("Size 1", "1", 18), ("Size 2", "2", 23)),
        measurements_status="found",
    )  # fmt: skip
    # 在庫のあるサイズの実寸がそろっていて範囲外 → 不一致
    _insert(
        db, "d",
        variants=[_var("BLACK", "S", False), _var("BLACK", "M", True)],
        variants_status="found", stock_sizes=["M"], colors=["BLACK"],
        measurements=_ms(("S", "S", 18), ("M", "M", 22)),
        measurements_status="found",
    )  # fmt: skip
    hem20 = {"hem_width_cm": (None, 20)}
    assert db.search_products(grouped=False, measures=hem20).counts == {"match": 0, "unknown": 3}
    r = db.search_products(grouped=False, measures=hem20, verdict="unknown")
    assert sorted(p.source_product_id for p in r.products) == ["a", "b", "c"]
    # 実寸の分かる在庫ありのサイズが範囲外でも、分からないサイズがあれば判定不可のまま（d だけ不一致）
    assert db.search_products(grouped=False, measures={"hem_width_cm": (None, 10)}).counts == {
        "match": 0,
        "unknown": 3,
    }


def test_sizeless_goods_use_color_stock(db):
    """サイズを扱わない小物でも、色ごとの在庫で色の条件を判定する。"""
    _insert(
        db, "g", categories=("goods", "wallet"), own_category_ids=["goods", "wallet"],
        variants=[_var("BLACK", None, True), _var("BROWN", None, False, fam=("ブラウン",))],
        variants_status="found", stock_sizes=[], stock_colors=["BLACK"],
        colors=["BLACK", "BROWN"], color_families=["黒", "ブラウン"],
    )  # fmt: skip
    assert _search(db, color_families=["黒"])[0] == ["g"]
    assert _search(db, color_families=["ブラウン"])[:2] == ([], {"match": 0, "unknown": 0})
    # サイズの条件には当たらない（判定不可にもしない）
    assert _search(db, stock_sizes=["M"])[:2] == ([], {"match": 0, "unknown": 0})


def test_market_sync_keeps_goods_sizeless_and_stale_rows_are_not_marked_done(db):
    """価格・在庫だけの同期でも小物のサイズを外す。products のほうが新しくて書き換えなかった
    ときは同期済みにしない（次の同期でもう一度確かめる）。売り切れの判定は取得日時も進める。"""
    from app.masters import Masters
    from collection.config import load_config
    from collection.processors.common import Processor, raw_row_from_hit
    from collection.repository import CollectionRepository

    cdb = CollectionRepository(db)
    m = Masters(
        brand_ids=frozenset(), brand_names=frozenset({"toy"}), brand_only_sellers=frozenset()
    )
    cm_hit = {"code": "7", "name": "TOY / LEATHER WALLET", "brand": {"name": "TOY"},
              "genreCategory": None, "seller": {"sellerId": "cm-test"}, "inStock": True,
              **_cm([_v("BLACK", "F", 1), _v("BROWN", "F", 0)])}  # fmt: skip
    pid = raw_row_from_hit(cm_hit, T0)["product_id"]
    cdb.upsert_raw("colorme", [raw_row_from_hit(cm_hit, T0)])
    Processor(cdb, load_config(), masters=m).run()

    def product():
        with db.connect() as conn:
            return conn.execute(
                "SELECT product, in_stock FROM products WHERE source = 'colorme' "
                "AND source_product_id = %s",
                (pid,),
            ).fetchone()

    p, _ = product()
    assert "goods" in p["own_category_ids"]
    assert {v["size"] for v in p["variants"]} == {None} and p["stock_sizes"] == []
    # 在庫だけが変わる → 価格・在庫の同期の経路でもサイズを外したまま
    changed = {**cm_hit, **_cm([_v("BLACK", "F", 0), _v("BROWN", "F", 2)])}
    cdb.upsert_raw("colorme", [raw_row_from_hit(changed, T0 + timedelta(hours=1))])
    stats = Processor(cdb, load_config(), masters=m).run()
    assert stats.market_synced == 1
    p, _ = product()
    assert {v["size"] for v in p["variants"]} == {None} and p["stock_sizes"] == []
    assert p["stock_colors"] == ["BROWN"]

    # products のほうが新しい → 書き換えず、同期済みにしない
    with db.connect() as conn:
        conn.execute(
            "UPDATE products SET fetched_at = %s WHERE source = 'colorme' "
            "AND source_product_id = %s",
            (T0 + timedelta(days=30), pid),
        )
    newer = {**cm_hit, "price": 999}
    cdb.upsert_raw("colorme", [raw_row_from_hit(newer, T0 + timedelta(hours=2))])
    stats = Processor(cdb, load_config(), masters=m).run()
    assert stats.market_synced == 0 and stats.stale_skipped == 1
    assert cdb.rows_market_changed(Processor(cdb, load_config(), masters=m).version)

    # 売り切れの判定は取得日時も進めるので、products より新しくなって同期される
    cdb.mark_out_of_stock(
        "colorme", [pid], T0 + timedelta(days=31), T0 + timedelta(days=31), reason="test"
    )
    stats = Processor(cdb, load_config(), masters=m).run()
    assert stats.market_synced == 1 and stats.stale_skipped == 0
    _, in_stock = product()
    assert in_stock is False


def test_unknown_stock_variants_make_the_result_unknown_not_mismatch(db):
    """在庫が不明（in_stock=None）のバリエーションがあると、一致がなければ判定不可。
    在庫が不明のサイズは強調しない（買えるとは言えない）。"""
    # S: 在庫あり 裾幅22 / M: 在庫不明 裾幅18 / L: 在庫なし 裾幅19
    _insert(
        db, "a",
        variants=[_var("BLACK", "S", True), _var("BLACK", "M", None), _var("BLACK", "L", False)],
        variants_status="found", stock_sizes=["S"], colors=["BLACK"], color_families=["黒"],
        measurements=_ms(("S", "S", 22), ("M", "M", 18), ("L", "L", 19)),
        measurements_status="found",
    )  # fmt: skip
    hem20 = {"hem_width_cm": (None, 20)}
    ids, counts, hits = _search(db, measures=hem20)
    assert (ids, counts) == ([], {"match": 0, "unknown": 1})
    r = db.search_products(grouped=False, measures=hem20, verdict="unknown")
    assert r.hit_sizes == {"test:a": []} and r.matched_sizes == {"test:a": []}
    # サイズだけの検索も同じ: M は在庫不明 → 判定不可、S は一致、XL（ない）は不一致
    assert _search(db, stock_sizes=["M"])[:2] == ([], {"match": 0, "unknown": 1})
    assert _search(db, stock_sizes=["S"]) == (["a"], {"match": 1, "unknown": 0}, {"test:a": ["S"]})
    assert _search(db, stock_sizes=["L"])[:2] == ([], {"match": 0, "unknown": 0})
    assert _search(db, stock_sizes=["XL"])[:2] == ([], {"match": 0, "unknown": 0})
    # 色だけ: 黒の S が在庫あり → 一致
    assert _search(db, color_families=["黒"])[0] == ["a"]


def test_goods_palette_uses_color_stock():
    """サイズのない小物でも、カードのカラーパレットは色ごとの在庫で在庫ありを示す
    （検索の色の判定と同じ意味）。"""
    from app.models.product import Product, Variant
    from app.palette import palette

    p = Product.model_validate(
        {"source": "colorme", "source_product_id": "w", "product_name": "WALLET",
         "own_category_ids": ["goods", "wallet"], "variants_status": "found",
         "colors": ["BLACK", "BROWN"], "color_families": ["黒", "ブラウン"]}
    )  # fmt: skip
    p.availability.item_in_stock = True
    p.variants = [
        Variant(color="BLACK", in_stock=True, families=["黒"]),
        Variant(color="BROWN", in_stock=False, families=["ブラウン"]),
    ]
    assert [(c.label, c.in_stock) for c in palette([p])] == [("ブラック", True)]
