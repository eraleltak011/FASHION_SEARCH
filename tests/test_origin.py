"""生産国（原産国）の読み取り（app/origin.py）と検索。例はすべて架空の文章。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.origin import OTHER, extract_origin, facet_of, load_origins
from tests.test_storage import _insert


def _country(name=None, headline=None, description=None):
    r = extract_origin(name, headline, description)
    return r.origin.country if r.origin else None


# ------------------------------------------------------------------ 読める書き方
@pytest.mark.parametrize(
    ("description", "want"),
    [
        ("■素材：綿100％ ■生産国：日本 ■サイズ：M", "japan"),
        ("【素材】 コットン100% 【原産国】 ベトナム 【サイズ詳細】", "vietnam"),
        ("原産国:中国製 カラー:ブラック", "china"),
        ("country：  日本製    fabric：  綿100％", "japan"),
        ("country of origin: 中国 ■寸法", "china"),
        ("生産国  MADE IN VIETNAM    洗濯表記", "vietnam"),
        ("【生産国】 MADE IN JAPAN (日本製)", "japan"),
        ("Etc ・ Made in China ・ 国内正規取扱店", "china"),
        ("Cotton 100%    Made In Portugal", "portugal"),
        ("■Made in ポルトガル", "portugal"),
        ("生産国 Spain", "spain"),
        ("■生産国：日本（岐阜県の工場）", "japan"),
        ("生産国：米国 発売：2026年", "usa"),
        ("MADE IN U.S.A 素材:Cotton 100%", "usa"),
        ("原産国:インドネシア カラー", "indonesia"),
        ("生産国：アイルランド", "ireland"),
        ("■原産国  ホンジュラス共和国  ※", "honduras"),
        ("裾にゴム。日本製。サイズ1〜3展開。", "japan"),
        ("ポリエステル100% ・日本製 ・水洗い可", "japan"),
        ("■ウール原産国：ニュージーランド ■製品製造国：日本", "japan"),
    ],
)
def test_reads_origin(description, want):
    assert _country(description=description) == want


def test_name_and_headline():
    assert _country(name="サンプル ワークシャツ MADE IN JAPAN メンズ") == "japan"
    assert _country(name="サンプル デニム 日本製 ワンウォッシュ") == "japan"
    assert _country(headline="【正規取扱店】【日本製】") == "japan"
    r = extract_origin("サンプル トート Made in U.S.A", None, None)
    assert r.status == "found" and r.origin.label == "アメリカ"
    assert r.origin.evidence.source_field == "name"
    assert "Made in U.S.A" in r.origin.evidence.snippet


def test_evidence_and_status():
    r = extract_origin("サンプルパンツ", None, "素材 綿100% 生産国：日本")
    assert r.status == "found"
    assert (r.origin.country, r.origin.label) == ("japan", "日本")
    assert r.origin.evidence.source_field == "description"
    assert "生産国" in r.origin.evidence.snippet
    # 本文はあるが記載がない → not_found。本文がない → unknown
    assert extract_origin("サンプルパンツ", None, "素材 綿100%").status == "not_found"
    assert extract_origin(None, None, None).status == "unknown"


# ------------------------------------------------------------------ 読まない（誤検出の防止）
@pytest.mark.parametrize(
    "description",
    [
        "日本製の生地を使用しています",
        "生地: 日本製",
        "【生地】 日本製",
        "生地は日本製です",
        "生地原産国：イタリア",
        "生地の生産国: 日本",
        "日本の工場で丁寧に縫製しています",
        "日本製ならではの高い完成度",
        "日本製にこだわったブランドです",
        "Deadstock fabric Made in BELGIUM",
        "ソール:合成ゴム(イタリア製 サンプル社)",
        "RE MADE IN TOKYO JAPAN 一覧はこちら",
        "Made in USAらしい質実剛健な作り",
        "当時はMADE IN USAのソックスだけを販売していました",
        "仕様変更（※内ポケットの仕様、位置、生産国、品番等）がある場合がございます",
        "■生産国：―",
        "原産国:別紙表記",
        "生産国：タイトなシルエット",
        "アメリカ製ポケTをイメージしたTシャツ",
        "国産デニムを使ったジーンズ",
        "MADE IN STANDARD / サンプル 700 FP",
    ],
)
def test_does_not_read_fabric_or_brand_story(description):
    r = extract_origin("サンプル", None, description)
    assert r.origin is None
    assert r.status == "not_found"


def test_no_guess_from_brand():
    """ブランドの国（日本のブランド）から日本製にしない。"""
    assert _country(name="サンプル(日本のブランド) シャツ", description="綿100%") is None


def test_conflict_is_not_decided():
    """国が2つ以上に分かれたら決めない（どちらかに寄せない）。"""
    r = extract_origin("サンプル ダウン 日本製", None, "◆生産国：ベトナム")
    assert r.origin is None and r.status == "not_found"
    assert set(r.conflict) == {"japan", "vietnam"}
    r = extract_origin(None, None, "■生産国：中国／インドネシア")
    assert r.origin is None and set(r.conflict) == {"china", "indonesia"}


def test_same_country_twice_is_fine():
    r = extract_origin("サンプル 日本製", None, "生産国 made in JAPAN (日本製)")
    assert r.origin.country == "japan"
    # 根拠は項目名つきの記載を優先する
    assert "生産国" in r.origin.evidence.snippet


def test_dictionary_and_facets():
    od = load_origins()
    facets = [c.id for c in od.facets()]
    assert facets[:2] == ["japan", "china"]
    assert {"usa", "italy", "portugal", "vietnam", "india"} <= set(facets)
    assert facet_of("japan") == "japan"
    assert facet_of("france") == OTHER
    assert facet_of(None) is None


def test_rule_files_include_origin():
    from collection.processors.common import RULE_FILES

    assert "app/origin.py" in RULE_FILES and "config/origin.yaml" in RULE_FILES


def test_build_product_sets_origin():
    from app.normalize import build_product
    from app.providers.yahoo import YHit

    hit = YHit.model_validate(
        {
            "name": "Sample Work Shirt",
            "description": "素材：綿100% ■生産国：ポルトガル",
            "genreCategory": {"id": 1, "name": "シャツ", "depth": 2},
        }
    )
    p = build_product(hit)
    assert p.origin is not None and p.origin.country == "portugal"
    assert p.origin_status == "found"
    p = build_product(YHit.model_validate({"name": "Sample Shirt", "description": "綿100%"}))
    assert p.origin is None and p.origin_status == "not_found"


# ------------------------------------------------------------------ 検索
def _origin(country, label):
    return {
        "country": country,
        "label": label,
        "evidence": {"source_field": "description", "snippet": f"生産国：{label}"},
    }


def test_search_filter(monkeypatch, db):
    import app.main as m

    _insert(db, "jp", origin=_origin("japan", "日本"), origin_status="found")
    _insert(db, "cn", origin=_origin("china", "中国"), origin_status="found")
    _insert(db, "fr", origin=_origin("france", "フランス"), origin_status="found")
    _insert(db, "none", origin=None, origin_status="not_found")
    _insert(db, "old")  # 生産国を読む前の加工（origin なし・status unknown）
    ids = lambda r: sorted(p.source_product_id for p in r.products)  # noqa: E731

    r = db.search_products(origins=["japan"], grouped=False)
    assert ids(r) == ["jp"]
    # 読めていない商品は判定不可（不一致にしない）
    assert r.counts == {"match": 1, "unknown": 2}
    assert ids(db.search_products(origins=["japan"], grouped=False, verdict="unknown")) == [
        "none",
        "old",
    ]
    # その他 = 選択肢にない国
    assert ids(db.search_products(origins=["other"], grouped=False)) == ["fr"]
    assert ids(db.search_products(origins=["china", "other"], grouped=False)) == ["cn", "fr"]

    svc = type("S", (), {"repo": db, "purge": lambda self, days: None})()
    monkeypatch.setattr(m, "_service", svc)
    with TestClient(m.app) as c:
        res = c.get("/api/search", params={"origin": "japan,china", "grouped": "false"})
        assert res.status_code == 200
        assert {p["source_product_id"] for p in res.json()["products"]} == {"jp", "cn"}
        res = c.get(
            "/api/search", params=[("origin", "other"), ("origin", "japan"), ("grouped", "false")]
        )
        assert {p["source_product_id"] for p in res.json()["products"]} == {"jp", "fr"}
        # 選択肢にない値（facet でない国の id を含む）は 400
        assert c.get("/api/search", params={"origin": "atlantis"}).status_code == 400
        assert c.get("/api/search", params={"origin": "france"}).status_code == 400
        opts = c.get("/api/options").json()["origins"]
        assert opts[0] == {"id": "japan", "label": "日本"}
        assert opts[-1] == {"id": "other", "label": "その他"}
        detail = c.get("/api/products/test/jp").json()["product"]
        assert detail["origin"]["label"] == "日本"
        assert detail["origin_status"] == "found"
