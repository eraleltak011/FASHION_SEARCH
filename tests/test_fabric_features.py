"""生地の名前の特徴（GORE-TEX・SUPPLEX など。app/fabric_features.py）。文章はすべて架空。"""

from app.fabric_features import extract_features, feature_labels


def labels(name=None, headline=None, description=None):
    """生地の名前の特徴だけ（つくり・ディテールは all_labels）。"""
    return [f for f in all_labels(name, headline, description) if f in _fabric()]


def all_labels(name=None, headline=None, description=None):
    return [f.label for f in extract_features(name, headline, description)]


def _fabric():
    from app.fabric_features import feature_axes

    return set(feature_axes()[0].labels)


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
    # 生地の名前 → つくり・機能（中綿）の順
    assert [f.label for f in fs] == ["PERTEX", "PRIMALOFT", "中綿"]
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


# ---------------------------------------------------------------- つくり・ディテール（config/detail_features.yaml）
from types import SimpleNamespace  # noqa: E402

from app.fabric_features import apply_feature_scope, feature_axes, load_rules  # noqa: E402


def test_detail_features_are_read():
    assert all_labels("W KNEE PAINTER PANTS") == ["ダブルニー", "ペインター"]
    assert all_labels("ダブルニーワークパンツ") == ["ダブルニー"]
    assert all_labels("SWEAT", description="ラグランスリーブのクルーネックスウェット。") == [
        "クルーネック",
        "ラグラン",
    ]
    assert all_labels("ﾜﾝﾀｯｸ ﾜｲﾄﾞﾊﾟﾝﾂ") == ["1タック"]  # 半角カナ
    assert all_labels("2TUCK WIDE TROUSERS") == ["2タック"]
    # 英字の語の途中では当たらない（raglan の中の... / painterly）
    assert all_labels("PAINTERLY PRINT TEE") == []


def test_other_items_and_negations_are_not_read():
    # ほかの商品のこと（同生地の〜・セットアップの〜）
    assert all_labels("COACH JACKET", description="同生地のダブルニーパンツもございます。") == []
    assert all_labels("JACKET", description="セットアップのペインターパンツと合わせて。") == []
    # 同じ本文で、その商品のこととして書いていれば付ける
    assert all_labels("JACKET", description="同生地のパンツもあります。<br>撥水加工の生地。") == [
        "撥水"
    ]
    assert all_labels("JACKET", description="撥水加工は施していません。") == []
    assert all_labels("JACKET", description="撥水なし") == []


def _p(labels_, cats):
    from app.models.product import FabricFeature

    fs = [FabricFeature(label=x, evidence={"source_field": "name", "snippet": x}) for x in labels_]
    p = SimpleNamespace(fabric_features=[], own_category_ids=cats, _feature_candidates=fs)
    apply_feature_scope(p)
    return [f.label for f in p.fabric_features]


def test_features_are_scoped_to_items():
    """特徴は、その軸の対象アイテムの商品にだけ付ける。アイテムが決まっていなければ付けない。
    生地の名前はどのアイテムにも付ける。"""
    feats = ["GORE-TEX", "ダブルニー", "ラグラン", "クルーネック", "撥水"]
    assert _p(feats, ["pants", "denim"]) == ["GORE-TEX", "ダブルニー", "撥水"]
    assert _p(feats, ["tops", "sweat"]) == ["GORE-TEX", "ラグラン", "クルーネック", "撥水"]
    assert _p(feats, ["outer", "jacket"]) == ["GORE-TEX", "ラグラン", "撥水"]
    assert _p(feats, []) == ["GORE-TEX"]
    # 特徴ごとの対象（中綿はアウターだけ）
    assert _p(["中綿"], ["bags"]) == [] and _p(["中綿"], ["outer"]) == ["中綿"]


def test_scope_is_reapplied_when_category_changes():
    """候補を持っているので、カテゴリが変わっても絞り直せる（人・LLM のカテゴリの判断）。"""
    from app.models.product import Product

    p = Product(source="t", own_category_ids=["tops", "tshirt"])
    from app.fabric_features import apply_fabric_features

    apply_fabric_features(p, "RAGLAN DOUBLE KNEE", None, None)
    assert [f.label for f in p.fabric_features] == ["ラグラン"]
    p.own_category_ids = ["pants"]
    apply_feature_scope(p)
    assert [f.label for f in p.fabric_features] == ["ダブルニー"]
    assert "_feature_candidates" not in p.model_dump()  # 候補は保存しない


def test_detail_dictionary_is_consistent():
    from app.category_master import get_master

    master = get_master()
    rules = load_rules()
    assert len({r.label for r in rules}) == len(rules)
    for r in rules:
        assert r.categories is None or r.categories <= set(master.nodes), r.label
    axes = feature_axes()
    assert axes[0].id == "fabric" and "GORE-TEX" in axes[0].labels
    assert all(a.labels for a in axes)
    assert sum(len(a.labels) for a in axes) == len(rules)
    assert "ダブルニー" in feature_labels() and "ラグラン" in feature_labels()


def test_collar_and_contrast():
    assert all_labels("STAND COLLAR DOWN VEST") == ["スタンドカラー"]
    assert all_labels("BAND COLLAR SHIRT") == ["バンドカラー"]
    # 「〜とは一線を画し」はその商品の特徴ではない
    assert all_labels("KNIT", description="ビッグシルエットとは一線を画し、すっきりした形。") == []
