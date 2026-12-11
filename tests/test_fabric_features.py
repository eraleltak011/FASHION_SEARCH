"""生地の名前の特徴（GORE-TEX・SUPPLEX など。app/fabric_features.py）。文章はすべて架空。"""

from app.fabric_features import extract_features, feature_labels


def labels(name=None, headline=None, description=None):
    return [f.label for f in extract_features(name, headline, description)]


def test_reads_names_in_product_name_and_description():
    assert labels("3L SHELL JACKET GORE-TEX") == ["GORE-TEX"]
    assert labels("ＧＯＲＥ－ＴＥＸ パーカー") == ["GORE-TEX"]  # 全角
    assert labels("TRAIL SHOES GTX") == ["GORE-TEX"]
    assert labels("TRACK PANTS", description="速乾性に優れたサプレックスナイロンを使用。") == [
        "SUPPLEX"
    ]
    # 複数付く（設定ファイルの順）。根拠の箇所を残す
    fs = extract_features(
        "PUFFER JACKET",
        None,
        "<p>表地はPERTEX&reg; QUANTUM、中綿にPrimaLoft® Goldを封入。</p>",
    )
    assert [f.label for f in fs] == ["PERTEX", "PRIMALOFT"]
    assert fs[0].evidence.source_field == "description"
    assert "pertex" in fs[0].evidence.snippet


def test_comparisons_and_negations_are_not_read():
    assert labels("JACKET", description="ゴアテックスの2倍〜3倍の透湿性を持つ生地です。") == []
    assert labels("JACKET", description="GORE-TEXより軽い独自の防水生地。") == []
    assert labels("JACKET", description="こちらはGORE-TEXではありません。") == []
    # 同じ本文の別の箇所で使っていれば付ける
    assert labels("JACKET", description="ゴアテックスの2倍の透湿性。<br>表地: GORE-TEX 3層") == [
        "GORE-TEX"
    ]


def test_gore_family_is_not_doubled():
    assert labels("GORE-TEX INFINIUM COACH JACKET") == ["GORE-TEX INFINIUM"]
    assert labels("WINDSTOPPER JACKET", description="WINDSTOPPER products by GORE-TEX LABS") == [
        "WINDSTOPPER"
    ]


def test_word_boundaries():
    assert labels("SUPPLEXABLE PANTS") == []  # 英字の語の途中では当たらない
    assert labels("COOL MAXI DRESS") == []
    assert "GORE-TEX" in feature_labels() and "SUPPLEX" in feature_labels()


def test_search_by_fabric_feature(db):
    """生地の名前は書いてなければ不一致。素材の組み合わせと混ぜたら、どれかに当たる商品。"""
    from tests.test_storage import _insert

    def feat(label):
        return {"label": label, "evidence": {"source_field": "name", "snippet": label.lower()}}

    _insert(db, "gtx", fabric_features=[feat("GORE-TEX")])
    _insert(db, "supplex", fabric_features=[feat("SUPPLEX")], materials_status="found",
            material_label={"label": "綿100", "materials": ["cotton"]})  # fmt: skip
    _insert(db, "plain", materials_status="found")
    _insert(db, "unread")
    r = db.search_products(grouped=False, blend=["GORE-TEX"])
    assert [p.source_product_id for p in r.products] == ["gtx"]
    assert r.counts.get("match") == 1 and not r.counts.get("unknown")
    # 綿100 は素材が読めていない商品が判定不可。GORE-TEX の商品は素材が読めていなくても一致
    r = db.search_products(grouped=False, blend=["GORE-TEX", "綿100"])
    assert sorted(p.source_product_id for p in r.products) == ["gtx", "supplex"]
    assert r.counts == {"match": 2, "unknown": 1}
