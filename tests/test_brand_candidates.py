"""ブランドの候補（商品名から拾う）。架空の商品名だけを使う。"""

import pytest

from app.brand_candidates import candidates, extract
from app.masters import brand_key
from tests.test_debug_api import _processing, _raw, debug_on  # noqa: F401  （debug_on は fixture）
from tests.test_pages_api import client  # noqa: F401  （client は fixture）


@pytest.mark.parametrize(
    ("name", "want"),
    [
        (
            "全2色【ZETA WORKS/ゼータワークス】2026AW「Cap」",
            ("ZETA WORKS", "ゼータワークス", "bracket"),
        ),
        ("【取り寄せ】【OMEGA｜オメガ】ウールフリース", ("OMEGA", "オメガ", "bracket")),
        ("(30% OFF)【BETA LAB】Deck Denim(Blue)", ("BETA LAB", None, "bracket")),
        ("【SALE!】kappa-co (カッパコ) Tee [BLACK]", ("kappa-co", "カッパコ", "paren")),
        (
            "LUMEN WORKS ルーメン ワークス トップス スウェット",
            ("LUMEN WORKS", "ルーメン ワークス トップス スウェット", "kana"),
        ),
        ("Nadir / Sweat Bellbottom", ("Nadir", None, "slash")),
        ("Q7X/キューセブン BACKPACK", ("Q7X", None, "slash")),
        ("全2色【Vin&amp;Tea/ヴィン&amp;ティー】Jacket", ("Vin&Tea", None, "bracket")),
        ("pogo L/S T shirt", None),  # 商品名の L/S はブランドの区切りではない
        ("【P10倍】HOODIE", None),  # 飾りの【】だけ
        ("【カナだけ】シャツ", None),
        ("sale セール 30%off", None),
        (None, None),
    ],
)
def test_extract(name, want):
    assert extract(name) == want


def test_candidates_groups_and_skips_known():
    rows = [
        ("s1", "LUMEN WORKS ルーメン ワークス トップス"),
        ("s1", "LUMEN WORKS ルーメン ワークス パンツ"),
        ("s2", "【LUMEN WORKS/ルーメンワークス】Cap"),
        ("s1", "【ALPHA/アルファ】シャツ"),  # マスタにある
        ("s1", "【ALPHA/アルファ】パンツ"),
        ("s3", "【ONCE/ワンス】1件だけ"),
    ]
    got = candidates(rows, {brand_key("ALPHA")})
    assert [c["name"] for c in got] == ["LUMEN WORKS"]
    c = got[0]
    assert c["items"] == 3 and c["shops"] == ["s1", "s2"] and c["shop_count"] == 2
    assert c["pattern"] == "kana" and c["aliases"] == [
        "ルーメンワークス"
    ]  # 【名前/読み】の読みを先に
    # 「名前 読み …」だけなら、読みは共通の先頭の語
    assert candidates(rows[:2], set())[0]["aliases"] == ["ルーメン ワークス"]


def test_brand_candidates_api_and_add(client, db):  # noqa: F811
    for pid, name in (
        ("a", "【ZETA WORKS/ゼータワークス】Cap"),
        ("b", "【ZETA WORKS/ゼータワークス】Tee"),
    ):
        _raw(db, pid, name=name)
        _processing(db, pid, False, "not_master_brand")
    _raw(db, "c", name="【ZETA WORKS/ゼータワークス】Coat")
    _processing(db, "c", True)  # 載っている商品は数えない

    res = client.get("/api/debug/brand-candidates").json()
    assert res["total"] == 1 and res["items_total"] == 2
    c = res["items"][0]
    assert (c["name"], c["aliases"], c["items"]) == ("ZETA WORKS", ["ゼータワークス"], 2)

    r = client.post(
        "/api/debug/brands", json={"name": " ZETA  WORKS ", "aliases": ["ゼータワークス"]}
    )
    assert r.status_code == 200 and r.json() == {
        "name": "ZETA WORKS",
        "aliases": ["ゼータワークス"],
    }
    with db.connect() as conn:
        row = conn.execute(
            "SELECT origin, source, aliases FROM brands WHERE name = 'ZETA WORKS'"
        ).fetchone()
        actor = conn.execute(
            "SELECT actor FROM brand_changes WHERE brand_name = 'ZETA WORKS'"
        ).fetchone()
    assert row == ("manual", "screen", ["ゼータワークス"]) and actor == ("screen",)
    assert client.get("/api/debug/brand-candidates").json()["total"] == 0  # マスタに足したら出ない
    # 同じ名前・別名は足さない
    assert client.post("/api/debug/brands", json={"name": "ゼータワークス"}).status_code == 409
    assert client.post("/api/debug/brands", json={"name": "  "}).status_code == 422
