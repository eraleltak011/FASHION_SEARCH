"""ブランドマスタ（テスト用の写し）・shops.yaml の整合性（推測したIDが紛れ込まないように）。"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def load(name):
    if name == "brands.yaml":  # 2026-12-19 から本物は DB。テストは固定の写しを見る
        path = ROOT / "tests" / "fixtures" / "brand_master" / name
    else:
        path = ROOT / "config" / name
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_brands_have_ids_only_when_verified():
    doc = load("brands.yaml")
    names = [b["name"] for b in doc["brands"]]
    assert len(names) == len(set(names))
    for b in doc["brands"]:
        assert b["group"] in load("brand_groups.yaml")["groups"]
        assert b["priority"] in ("top", "pick", "normal")
        if b["yahoo_brand_ids"]:
            assert b["verified"], b["name"]


def test_shops_are_user_specified_list():
    import re

    shops = load("shops.yaml")["shops"]
    names = [s["name"] for s in shops]
    assert all(bool(s.get("yahoo_seller_id")) != bool(s.get("reported_seller_id")) for s in shops)
    ids = [s.get("yahoo_seller_id") or s["reported_seller_id"] for s in shops]
    assert len(names) == len(set(names)) and len(ids) == len(set(ids))
    assert "zozo" not in ids  # 2026-12-10 ユーザー判断: ZOZOTOWN は対象外
    assert all(re.fullmatch(r"[a-z0-9\-]+", i) for i in ids)


def test_shop_focus_has_no_work_notes():
    """focus は画面のショップ紹介に出る。足した日などの作業メモは added に書く。"""
    import re

    for s in load("shops.yaml")["shops"]:
        focus = s.get("focus") or ""
        assert not re.search(r"\d{4}-\d{2}-\d{2}|ユーザー追加", focus), s["name"]


def test_options_endpoint_lists_only_verified():
    from fastapi.testclient import TestClient

    import app.main as m

    with TestClient(m.app) as c:
        data = c.get("/api/options").json()
    unverified = {b["name"] for b in load("brands.yaml")["brands"] if not b["yahoo_brand_ids"]}
    assert unverified and not unverified & {b["name"] for b in data["brands"]}
    assert all(b["brand_ids"] for b in data["brands"])
    assert all(s["seller_id"] for s in data["shops"])
    # スタイルタグの表示名（ブランド一覧のタグ・ブランドページで使う）。空だと ID がそのまま出る
    assert data["groups"] and all(isinstance(v, str) and v for v in data["groups"].values())


def test_only_master_brands_are_kept(tmp_path):
    from app.masters import load_masters

    (tmp_path / "brands.yaml").write_text(
        "brands:\n  - {name: orSlow, aliases: [オアスロウ], yahoo_brand_ids: [11030]}\n"
        "  - {name: norbit, aliases: [norbit], yahoo_brand_ids: []}\n",
        encoding="utf-8",
    )
    (tmp_path / "shops.yaml").write_text("shops: []\n", encoding="utf-8")
    m = load_masters(tmp_path)
    fashion = [{"id": 1, "name": "メンズボトムス、パンツ"}]
    movie = [{"id": 2, "name": "DVD、映像ソフト"}]
    assert m.keep_hit({"brand": {"id": 11030, "name": "x"}})
    assert m.keep_hit({"brand": {"id": 5, "name": "line"}, "parentBrands": [{"id": 11030}]})
    assert m.keep_hit({"brand": {"id": 1, "name": "ORSLOW"}})  # 名前一致
    assert not m.keep_hit({"brand": {"id": 1, "name": "NIKE"}, "name": "orSlow 風"})
    # ブランド未登録: 商品名にマスタのブランド名があり、ファッションカテゴリなら残す
    blank = {"brand": {"name": "ブランド登録なし"}, "name": "orSlow パンツ"}
    assert m.keep_hit({**blank, "parentGenreCategories": fashion})
    assert m.keep_hit(blank)  # カテゴリ情報なし → 残す
    assert not m.keep_hit({**blank, "parentGenreCategories": movie})  # 映画ソフト等は除く
    assert not m.keep_hit({"name": "無関係な商品", "parentGenreCategories": fashion})


def test_non_wear_genres_are_dropped_even_for_master_brands():
    from app.masters import is_wear_genre, load_masters

    assert is_wear_genre(["ドーム型テント", "テント", "アウトドア、釣り、旅行用品"]) is False
    assert is_wear_genre(["アウトドアウェア　フリース", "アウトドアウェア"]) is True
    assert is_wear_genre(["メンズ靴下", "メンズファッション", "ファッション"]) is True
    assert is_wear_genre(["水筒", "キッチン、日用品、文具"]) is False
    assert is_wear_genre([]) is None
    m = load_masters()
    tent = {
        "brand": {"id": 11030, "name": "x"},
        "genreCategory": {"name": "ドーム型テント"},
        "parentGenreCategories": [{"name": "アウトドア、釣り、旅行用品"}],
    }
    assert not m.keep_hit(tent)


def test_short_brand_names_need_word_boundaries():
    from app.masters import NameMatcher

    m = NameMatcher({"UES": "ues", "URU": "uru", "ARAN": "aran", "アラン": "aran", "山と道": "ymt"})
    assert m.find("CORONA FATIGUE SLACKS") is None  # 単語の途中の UES
    assert m.find("Tsurugi Jacket") is None
    assert m.find("UES デニム 400R") == "ues"
    assert m.find("ARAN アラン F.2P PT") == "aran"
    assert m.find("アラン柄ニットポンチョ") is None
    assert m.find("aran knit cardigan") is None
    assert m.find("【値下げ】山と道 UL Shirt") == "ymt"
