"""服以外（バッグ・靴・帽子・小物）は実寸を扱わない（2026-12-11 ユーザー判断）。DB は使わない。"""

from __future__ import annotations

from datetime import UTC, datetime

from collection.processors.common import Processor, unit_hash
from collection.repository import RawRow
from tests.test_collection import hit, make_cfg

T0 = datetime(2026, 12, 1, tzinfo=UTC)
SIZES = "サイズ M 着丈 70cm 身幅 52cm 肩幅 45cm / 幅 30cm 高さ 40cm マチ 12cm"


def _hit(genre: str, name: str, desc: str = SIZES) -> dict:
    h = hit("p1", name=name, desc=desc)
    h["genreCategory"] = {"id": 555, "name": genre, "depth": 3}
    h["parentGenreCategories"] = [{"id": 2495, "name": "メンズファッション", "depth": 1}]
    return h


def _build(h: dict, overrides: dict | None = None):
    raw = RawRow("yahoo", "shop-a_p1", "shop-a", h, "c", "m", T0, T0, T0)
    return Processor(None, make_cfg()).build(raw, overrides or {})  # type: ignore[arg-type]


def test_bag_measurements_are_not_applicable():
    p, units, _ = _build(_hit("トートバッグ", "ALPHA キャンバストート"))
    assert p.own_category is not None and p.own_category.id == "tote"
    assert p.measurements == [] and p.measurements_status == "not_applicable"
    # 判断待ち（review）にも、情報なし（unknown）にも数えない
    assert units["measurements"]["status"] == "processed"
    assert units["measurements"]["reason"] == "not_applicable"


def test_shoes_hats_goods_are_not_applicable():
    cases = [
        ("スニーカー", "ALPHA スニーカー"),
        ("帽子", "ALPHA キャップ"),
        ("財布", "ALPHA ウォレット"),
    ]
    for genre, name in cases:
        p, units, _ = _build(_hit(genre, name, desc="サイズ M 着丈 70cm 身幅 52cm"))
        assert p.measurements_status == "not_applicable", genre
        assert units["measurements"]["reason"] == "not_applicable", genre


def test_pants_keep_measurements():
    p, units, _ = _build(
        _hit("パンツ", "ALPHA ワイドパンツ", desc="サイズ M ウエスト 80cm 股下 75cm")
    )
    assert p.own_category is not None
    assert p.measurements_status == "found"
    assert units["measurements"]["status"] == "processed"
    assert units["measurements"]["reason"] == "extracted"


def test_llm_measurement_decision_is_not_applied_to_bags():
    h = _hit("トートバッグ", "ALPHA キャンバストート")
    ov = {
        "measurements": {
            "input_hash": unit_hash(h, "measurements"),
            "status": "processed",
            "value": [{"size": "M", "length": 70}],
            "decided_by": "llm",
            "evidence": "着丈 70",
        }
    }
    p, units, events = _build(h, ov)
    assert events["applied"] == 0
    assert p.measurements_status == "not_applicable"
    assert units["measurements"]["reason"] == "not_applicable"


def test_other_category_without_measurements_is_not_applicable():
    # カテゴリが other（その他）で実寸が読めない → 採寸不要（2026-12-11 ユーザー判断）
    p, units, _ = _build(_hit("靴下", "ALPHA ソックス", desc="綿100%"))
    assert p.own_category is not None and p.own_category.id == "other"
    assert p.measurements_status == "not_applicable"
    assert units["measurements"]["reason"] == "not_applicable"


def test_other_category_keeps_measurements_when_found():
    # カテゴリが決まらなかった服もあるので、読めた実寸は残す
    p, units, _ = _build(_hit("靴下", "ALPHA ルームウェア", desc="サイズ M 着丈 70cm 身幅 52cm"))
    assert p.own_category is not None and p.own_category.id == "other"
    assert p.measurements_status == "found" and p.measurements
