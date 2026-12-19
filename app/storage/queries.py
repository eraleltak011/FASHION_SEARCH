"""検索の SQL の部品と、Repository の定数（2026-12-19 に repository.py から分けた）。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.fabric_features import feature_labels
from app.models.product import Product
from app.origin import OTHER, load_origins


def term_vocab(term: str) -> tuple[list[str], list[str], list[str]]:
    """キーワード1語が素材・生地・カテゴリの名前そのものなら、その ID を返す。

    例: 「ウール」→ 素材 wool、「リップストップ」→ 生地 ripstop、「カーゴパンツ」→ カテゴリ cargo。
    商品名に書かれていなくても、説明文から読み取った素材・生地・分類で当たるようにする。
    部分一致にはしない（「綿」で「綿麻」の商品名…のような広がりすぎを避ける）。
    """
    from app.category_master import get_master
    from app.extraction import FABRICS, MATERIALS

    t = term.strip().lower()
    if not t:
        return [], [], []
    mats = [k for k, names in MATERIALS.items() if t in {n.lower() for n in names}]
    fabs = [k for k, names in FABRICS.items() if t in {n.lower() for n in names}]
    try:
        cats = [cid for cid, n in get_master().nodes.items() if n.name.lower() == t]
    except Exception:  # noqa: BLE001  カテゴリマスタが読めなくてもキーワード検索は続ける
        cats = []
    return mats, fabs, cats


def term_brands(term: str) -> list[str]:
    """キーワード1語がブランドの名前か別名そのもの（表記揺れは無視）なら、その正式名を返す。

    例: 「ナナミカ」→ nanamica。商品名に日本語の読みが書かれていない商品も、ブランドで当たる。
    部分一致にはしない（2文字以下の語も当てない。広がりすぎを避ける）。
    """
    from app.brand_master import name_index
    from app.masters import brand_key

    key = brand_key(term)
    if len(key) < 3:
        return []
    try:
        name = name_index().get(key)
    except Exception:  # noqa: BLE001  マスタが読めなくてもキーワード検索は続ける
        return []
    return [name] if name else []


MEASURE_FIELDS = (
    "waist_cm", "rise_cm", "inseam_cm", "thigh_width_cm", "hem_width_cm",
    "length_cm", "chest_width_cm", "shoulder_cm", "sleeve_cm",
)  # fmt: skip
# 実寸で絞り込むときの対象カテゴリ（パンツの項目があればパンツ、上半身の項目ならトップス・アウター）
PANTS_MEASURES = {"waist_cm", "rise_cm", "inseam_cm", "thigh_width_cm", "hem_width_cm"}
TOPS_MEASURES = {"chest_width_cm", "shoulder_cm", "sleeve_cm"}


def _with_id(product: dict, source: str, sid: str) -> Product:
    """保存した商品に、DB の識別子（取得元・ID）を入れて返す（URL から作った ID の商品のため）。"""
    p = Product.model_validate(product)
    if p.source_product_id != sid or p.source != source:
        p = p.model_copy(update={"source": source, "source_product_id": sid})
    return p


@dataclass
class SearchResult:
    total: int  # verdict で選んだ一覧の件数（grouped のときはグループ数）
    products: list[Product]
    latest: datetime | None
    groups: dict[str, dict]  # source_product_id → 同じ商品のまとめ
    counts: dict[str, int]  # {"match": 一致, "unknown": 判定不可}
    matched_sizes: dict[str, list[str]]  # 「取得元:ID」→ 実寸条件に合った実寸の行のサイズ
    # 「取得元:ID」→ 条件（在庫サイズ・色・実寸）をすべて満たす在庫ありのサイズ（正規化名）
    hit_sizes: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class SearchFacets:
    total: int  # 条件に一致する商品の数（同じ商品はまとめて1つ）
    # 種類（brand / category / material / blend / shop）→ [{value, label, count}]（多い順）
    facets: dict[str, list[dict]]


@dataclass
class _Check:
    """条件1つ: 一致のSQL・判定できるかのSQLと、それぞれの引数。"""

    match: str
    known: str
    margs: list = field(default_factory=list)
    kargs: list = field(default_factory=list)


@dataclass
class _Refinement:
    checks: list[_Check]
    # 実寸の条件に合った実寸の行のサイズ（表記のまま。「一致: M（身幅55）」・商品ページへ）。
    # 色×サイズの在庫と突き合わせられる商品では、条件に合う在庫ありのバリエーションのサイズだけ
    sizes_sql: str
    sizes_args: list
    # 条件（在庫サイズ・色・実寸）をすべて満たす在庫ありのバリエーションのサイズ（正規化した
    # サイズ名。カードの強調）。突き合わせられない商品は NULL
    hits_sql: str
    hits_args: list


def _variants_of(a: str) -> str:
    return (
        f"product_variants v WHERE v.source = {a}.source "
        f"AND v.source_product_id = {a}.source_product_id"
    )


def _measures_of(a: str) -> str:
    return (
        f"product_measurements m WHERE m.source = {a}.source "
        f"AND m.source_product_id = {a}.source_product_id"
    )


def _refinement_checks(
    *, material: str | None, fabric: str | None, color: str | None,
    materials_any: list[str] | None = None,
    blend: list[str] | None = None,
    color_families: list[str] | None = None,
    silhouettes: list[str] | None = None, silhouette_estimated: bool = True,
    origins: list[str] | None = None,
    stock_sizes: list[str] | None = None,
    measures: dict[str, tuple[float | None, float | None]],
) -> _Refinement:  # fmt: skip
    """抽出情報の条件を _Check（一致のSQL・判定できるかのSQL）の並びにする。

    一致しない かつ 判定できる → 不一致。一致しない かつ 判定できない → 判定不可。
    商品の JSON は見ず、加工バッチが書き出した検索用の列（products.s_*）と子テーブル
    （product_variants・product_measurements）だけで判定する（app/storage/search_index.py）。
    """
    checks: list[_Check] = []
    if material:
        checks.append(_Check("%s = ANY(p.s_materials)", "p.s_materials_known", [material]))
    if materials_any:
        # 消して探すの「残す」の素材（どれかが入っている商品）。素材が読めていない商品は判定不可
        checks.append(
            _Check("p.s_materials && %s::text[]", "p.s_materials_known", [list(materials_any)])
        )
    if blend:
        # 特徴（複数はどれか）。2種類ある:
        # - 素材の組み合わせ（綿100・TC など。config/material_labels.yaml）: 素材が読めている商品は
        #   表示名が違う・ない → 不一致、素材が読めていない商品は判定不可
        # - 生地の名前（GORE-TEX など。config/fabric_features.yaml）: 書いてなければ不一致
        values = [blend] if isinstance(blend, str) else list(blend)
        fabric_names = set(feature_labels())
        feats = [v for v in values if v in fabric_names]
        labels = [v for v in values if v not in fabric_names]
        hit_feat = "p.s_features && %s::text[]"
        ors, margs = [], []
        if labels:
            ors.append("COALESCE(p.s_material_label = ANY(%s), false)")
            margs.append(labels)
        if feats:
            ors.append(hit_feat)
            margs.append(feats)
        if labels:
            known, kargs = (
                ("(p.s_materials_known OR " + hit_feat + ")", [feats])
                if feats
                else ("p.s_materials_known", [])
            )
        else:
            known, kargs = "TRUE", []
        checks.append(_Check("(" + " OR ".join(ors) + ")", known, margs, kargs))
    if fabric:
        checks.append(_Check("%s = ANY(p.s_fabrics)", "p.s_fabrics_known", [fabric]))
    vidx: list[int] = []  # 色・系統・在庫サイズ・実寸の判定（同じバリエーションでまとめ直す）
    if color:
        vidx.append(len(checks))
        checks.append(
            _Check("position(lower(%s) in p.s_color_text) > 0", "cardinality(p.s_colors) > 0",
                   [color])
        )  # fmt: skip
    if color_families:
        # 色の系統（複数はどれかに当たる）。系統が1つもない商品は判定不可
        vidx.append(len(checks))
        checks.append(
            _Check("p.s_color_families && %s::text[]", "cardinality(p.s_color_families) > 0",
                   [list(color_families)])
        )  # fmt: skip
    if silhouettes:
        # パンツのシルエット（複数はどれかに当たる）。シルエットのない商品は判定不可。
        # 推定を含めないときは、推定のシルエットも判定不可にする（不一致にはしない）
        known = "p.s_silhouette IS NOT NULL"
        if not silhouette_estimated:
            known += " AND p.s_silhouette_estimated IS FALSE"
        checks.append(_Check(f"({known}) AND p.s_silhouette = ANY(%s)", known, [list(silhouettes)]))
    if origins:
        # 生産国（複数はどれかに当たる）。other は検索のチップにない国（config/origin.yaml の
        # facet でない国）。生産国が読めていない商品は判定不可
        ors, oargs = [], []
        if named := [o for o in origins if o != OTHER]:
            ors.append("p.s_origin = ANY(%s)")
            oargs.append(named)
        if OTHER in origins:
            ors.append("NOT (p.s_origin = ANY(%s))")
            oargs.append([c.id for c in load_origins().facets()])
        known = "p.s_origin IS NOT NULL"
        checks.append(_Check(f"({known}) AND (" + " OR ".join(ors) + ")", known, oargs))
    if stock_sizes:
        # 在庫のあるサイズ（複数はどれかに在庫があれば一致）。色×サイズの在庫が取れていて、
        # サイズの区別があり、在庫のあるサイズがある商品だけ判定できる（一覧では在庫ありなのに
        # 保存した詳細では全サイズ在庫なし＝詳細が古い商品も判定不可。商品全体の在庫から
        # サイズ別の在庫を推測しない）
        vidx.append(len(checks))
        checks.append(
            _Check("p.s_sizes_known AND p.s_stock_sizes && %s::text[]", "p.s_sizes_known",
                   [list(stock_sizes)])
        )  # fmt: skip
    ranges = [(f, lo, hi) for f, (lo, hi) in measures.items() if lo is not None or hi is not None]
    size_ok = has_all = None
    range_args: list = []
    if ranges:
        for f, _, _ in ranges:
            if f not in MEASURE_FIELDS:
                raise ValueError(f"unknown measure: {f}")
        has_all = " AND ".join(f"m.{f} IS NOT NULL" for f, _, _ in ranges)
        in_range = []
        for f, lo, hi in ranges:
            if lo is not None:
                in_range.append(f"m.{f} >= %s")
                range_args.append(lo)
            if hi is not None:
                in_range.append(f"m.{f} <= %s")
                range_args.append(hi)
        size_ok = f"{has_all} AND " + " AND ".join(in_range)
        # どのサイズかを問わない判定（すべてのサイズに指定の項目がそろっていれば判定できる）。
        # 在庫の表と突き合わせられる商品では使わない（実寸の行がない在庫ありのサイズがあれば
        # 判定不可にするため。_same_variant）
        vidx.append(len(checks))
        checks.append(
            _Check(
                f"EXISTS (SELECT 1 FROM {_measures_of('p')} AND {size_ok})",  # noqa: S608
                f"EXISTS (SELECT 1 FROM {_measures_of('p')}) "  # noqa: S608
                f"AND NOT EXISTS (SELECT 1 FROM {_measures_of('p')} AND NOT ({has_all}))",
                list(range_args),
            )
        )
    return _same_variant(
        checks, vidx, color=color, color_families=color_families, stock_sizes=stock_sizes,
        size_ok=size_ok, has_all=has_all, range_args=range_args,
    )  # fmt: skip


def _same_variant(
    checks: list[_Check], vidx: list[int], *, color: str | None,
    color_families: list[str] | None, stock_sizes: list[str] | None,
    size_ok: str | None, has_all: str | None, range_args: list,
) -> _Refinement:  # fmt: skip
    """色・在庫のあるサイズ・実寸の条件を「買える同じバリエーション」で判定する。

    色×サイズの在庫が取れている商品では、条件ごとに別のサイズ・色で一致するのを防ぐ
    （「裾幅20以下」は S で、「在庫M」は M で…を一致にしない）。
    バリエーションごとに 在庫・サイズ・色・実寸 を3値（真 / 偽 / 不明＝NULL）で見て AND する
    （SQL の3値論理: 偽が1つでもあれば偽、すべて真なら真、それ以外は不明）:
    - 在庫: in_stock（不明なら不明）
    - サイズ: 選んだサイズか（サイズのない行は偽）
    - 色: 選んだ色・系統か（色のない行は不明）
    - 実寸: そのサイズの実寸がそろっていて範囲内なら真、そろっていて範囲外なら偽、
      行がない・項目が欠けているなら不明（実寸表と在庫表のサイズ名が合わない場合も不明）
    商品は、真のバリエーションが1つでもあれば一致、なければ不明が1つでもあれば判定不可、
    すべて偽なら不一致。在庫が不明のバリエーションは、強調する（買える）サイズには入れない。
    在庫の表がない商品は、今までどおり条件ごとの判定（商品全体からサイズ別の在庫を推測しない）。
    """
    use_color = bool(color or color_families)
    if size_ok is None and not use_color and not stock_sizes:
        return _Refinement(checks, "NULL::text[]", [], "NULL::text[]", [])
    ok = []
    if stock_sizes or size_ok is not None:
        ok.append("{a}.s_sizes_known")
    if use_color:
        ok.append("{a}.s_variant_colors")

    def applicable(a: str) -> str:
        return "(" + " AND ".join(x.format(a=a) for x in ok) + ")"

    def judged(a: str) -> tuple[str, list]:
        """バリエーション v の3値（真 / 偽 / NULL）と引数。"""
        parts, eargs = ["v.in_stock"], []
        if stock_sizes:
            parts.append("coalesce(v.size = ANY(%s) OR v.size_alias = ANY(%s), false)")
            eargs += [list(stock_sizes), list(stock_sizes)]
        if color:
            from app.colors import color_families as families_of

            parts.append(
                "CASE WHEN v.color IS NULL THEN NULL ELSE "
                "(position(lower(%s) in lower(v.color)) > 0 OR v.families && %s::text[]) END"
            )
            eargs += [color, families_of([color])]
        if color_families:
            parts.append("CASE WHEN v.color IS NULL THEN NULL ELSE v.families && %s::text[] END")
            eargs.append(list(color_families))
        if size_ok is not None:
            same = "m.size_key IN (v.size, v.size_alias)"
            parts.append(
                f"CASE WHEN EXISTS (SELECT 1 FROM {_measures_of(a)} AND {size_ok} AND {same}) "  # noqa: S608
                f"THEN TRUE WHEN EXISTS (SELECT 1 FROM {_measures_of(a)} AND {has_all} "
                f"AND {same}) THEN FALSE END"
            )
            eargs += range_args
        return "(" + " AND ".join(parts) + ")", eargs

    e_r, eargs_r = judged("r")
    # 強調するサイズ: 真のバリエーション（在庫あり・条件をすべて満たす）のサイズだけ
    hits_sql = (
        f"CASE WHEN {applicable('r')} THEN ARRAY(SELECT DISTINCT v.size FROM {_variants_of('r')} "  # noqa: S608
        f"AND v.size IS NOT NULL AND {e_r} IS TRUE) END"
    )
    hits_args = list(eargs_r)
    sizes_sql, sizes_args = "NULL::text[]", []
    if size_ok is not None:
        sizes_sql = (
            f"ARRAY(SELECT m.size FROM {_measures_of('r')} AND {size_ok} "  # noqa: S608
            f"AND (NOT {applicable('r')} OR EXISTS (SELECT 1 FROM {_variants_of('r')} "
            f"AND m.size_key IN (v.size, v.size_alias) AND {e_r} IS TRUE)))"
        )
        sizes_args = [*range_args, *eargs_r]
    app = applicable("p")
    e_p, eargs_p = judged("p")
    # 突き合わせられる商品では、色・系統・在庫サイズ・実寸の個別の判定を通し、まとめた判定だけで
    # 決める（個別の判定の SQL と引数はそのまま残す）
    out = [
        _Check(f"({app} OR ({c.match}))", f"({app} OR ({c.known}))", c.margs, c.kargs)
        if i in vidx
        else c
        for i, c in enumerate(checks)
    ]
    out.append(
        _Check(
            f"(NOT {app}) OR EXISTS (SELECT 1 FROM {_variants_of('p')} AND {e_p} IS TRUE)",  # noqa: S608
            f"{app} AND NOT EXISTS (SELECT 1 FROM {_variants_of('p')} AND {e_p} IS NULL)",  # noqa: S608
            list(eargs_p),
            list(eargs_p),
        )
    )
    return _Refinement(out, sizes_sql, sizes_args, hits_sql, hits_args)


# 保持期限なし（retention_days = 0）のときの削除の基準日時（これより古いデータはない）
KEEP_FOREVER = datetime(1970, 1, 1, tzinfo=UTC)
# 重複まとめの判断記録の保持日数（2026-12-10 ユーザー判断: 商品の7日より長く残してよい）
DECISION_RETENTION_DAYS = 180
# 収集の実行記録（件数・条件だけで、API の商品データは含まない）の保持日数
HISTORY_RETENTION_DAYS = 30

SCHEMA = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")


def cache_key(params: dict[str, str]) -> str:
    """appid を含まないパラメータから決まるキー。"""
    if "appid" in params:
        raise ValueError("params must not contain appid")
    canonical = json.dumps(params, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


# 「掲載中」の数え方。検索画面の初期条件（新品・在庫あり・同じ商品をまとめる）と同じにして、
# ブランド・ショップ・カテゴリの件数と、そこから開く検索結果の件数をそろえる
LISTED = "condition = 'new' AND in_stock IS TRUE"
GROUP_KEY = "coalesce('g' || group_id, source || ':' || source_product_id)"
ACTIVE_SALE = "(sale_period_end IS NULL OR sale_period_end > now())"


def product_key(source: str, source_product_id: str) -> str:
    """画面・API で使う商品のID。取得元ごとに ID が重ならないよう「取得元:ID」にする。"""
    return f"{source}:{source_product_id}"


# 件数の「特徴」の上限（素材の組み合わせ＋特徴の辞書の数より多く）
FEATURE_FACET_LIMIT = 200
