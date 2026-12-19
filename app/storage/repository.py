"""PostgreSQL への保存・読み出し・期限切れ削除（psycopg 3、ORMなし）。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from app.fabric_features import feature_labels
from app.models.product import Product
from app.origin import OTHER, load_origins
from app.palette import palette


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


class LegacyWriteDisabledError(RuntimeError):
    """廃止した旧方式の書き込み（収集基盤 collection/ と二重に DB を書き換えないため）。"""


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


def storage_id(p: Product) -> str | None:
    if p.source_product_id:
        return p.source_product_id
    if p.product_url:
        return "url_" + hashlib.sha256(p.product_url.encode("utf-8")).hexdigest()[:24]
    return None  # 識別できない商品は保存しない


# 件数の「特徴」の上限（素材の組み合わせ＋特徴の辞書の数より多く）
FEATURE_FACET_LIMIT = 200


class Repository:
    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def connect(self) -> psycopg.Connection:
        # JIT は切る: 検索の SQL は見積もりのコストが大きくなりやすく、JIT のコンパイル
        # （1秒以上）が実行より長くかかる。件数は数万なので JIT の得はない
        return psycopg.connect(self._conninfo, options="-c jit=off")

    def migrate(self) -> None:
        with self.connect() as conn:
            conn.execute(SCHEMA)

    def seed_brand_tags(self, brands: list[dict]) -> None:
        """設定済みの分類を追加する。既存のタグは変更しない。"""
        with self.connect() as conn:
            for brand in brands:
                tag = brand.get("group")
                if tag:
                    conn.execute(
                        "INSERT INTO brand_tags (brand_name, tag) "
                        "SELECT %s, %s WHERE NOT EXISTS "
                        "(SELECT 1 FROM brand_tags WHERE brand_name = %s AND tag = %s)",
                        (brand["name"], tag, brand["name"], tag),
                    )

    def brand_tags(self) -> dict[str, list[str]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT DISTINCT brand_name, tag FROM brand_tags").fetchall()
        tags: dict[str, list[str]] = {}
        for name, tag in rows:
            tags.setdefault(name, []).append(tag)
        return tags

    def ping(self) -> bool:
        try:
            with self.connect() as conn:
                conn.execute("SELECT 1")
            return True
        except psycopg.Error:
            return False

    # ------------------------------------------------------------ 旧方式（廃止）
    def save_search(self, **_: Any) -> None:
        """廃止（2026-12-10）。products に raw_hit 付きで書く旧方式の保存。"""
        raise LegacyWriteDisabledError(
            "旧方式の保存は廃止しました。python -m collection collect（収集）/ ingest-raw を使う"
        )

    def stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            req, oldest = conn.execute(
                "SELECT count(*), min(fetched_at) FROM search_requests"
            ).fetchone()
            prod = conn.execute("SELECT count(*) FROM products").fetchone()[0]
        return {"search_requests": req, "products": prod, "oldest_fetched_at": oldest}

    def reclassify(self, *_: Any, **__: Any) -> int:
        """廃止（2026-12-10）。raw_hit から作り直す旧方式の再加工。"""
        raise LegacyWriteDisabledError(
            "旧方式の再加工は廃止しました。python -m collection process --all を使う"
        )

    # ------------------------------------------------------------ 期限切れ削除

    def _judged(
        self,
        *,
        terms: list[str] | None = None,
        brand_ids: list[int] | None = None,
        brands: list[str] | None = None,
        brand_tags: list[str] | None = None,
        brand_unknown: bool = False,
        sources: list[str] | None = None,
        sale: str | None = None,
        sale_kinds: list[str] | None = None,
        min_discount: int | None = None,
        material: str | None = None,
        blend: list[str] | None = None,
        fabric: str | None = None,
        color: str | None = None,
        color_families: list[str] | None = None,
        silhouettes: list[str] | None = None,
        silhouette_estimated: bool = True,
        origins: list[str] | None = None,
        stock_sizes: list[str] | None = None,
        measures: dict[str, tuple[float | None, float | None]] | None = None,
        shop_id: str | None = None,
        category: str | list[str] | None = None,
        length: str | None = None,
        gender: str | None = None,
        condition: str | None = None,
        in_stock: bool | None = None,
        price_from: int | None = None,
        price_to: int | None = None,
        exclude_brands: list[str] | None = None,
        exclude_materials: list[str] | None = None,
        exclude_blends: list[str] | None = None,
        exclude_fabrics: list[str] | None = None,
        exclude_categories: list[str] | None = None,
        exclude_shops: list[str] | None = None,
        keep_materials: list[str] | None = None,
        keep_shops: list[str] | None = None,
        exclude_color_families: list[str] | None = None,
    ) -> tuple[str, list, _Refinement]:
        """検索の条件を「判定つきの出品」の SQL（列 v: 0=一致 1=判定不可、gk: まとめのキー）にする。

        search_products と search_facets で同じ条件を使うため。戻り値は (SQL, 引数, 抽出条件)。
        """
        # 非表示ブランドは除く。保存先は各ブラウザ（localStorage）で、検索のたびに名前が届く
        where, args = ["TRUE"], []
        if exclude_brands:
            where.append("(master_brand IS NULL OR NOT (master_brand = ANY(%s)))")
            args.append(list(exclude_brands))
        # 消して探す（/narrow）の除外。読み取れていない商品（素材が空など）は消さずに残す
        if exclude_materials:
            where.append("NOT (s_materials && %s::text[])")
            args.append(list(exclude_materials))
        if exclude_fabrics:
            where.append("NOT (s_fabrics && %s::text[])")
            args.append(list(exclude_fabrics))
        if exclude_blends:
            # 特徴: 素材の組み合わせ（綿100・ポリ混 など）と生地の名前（GORE-TEX など）
            where.append(
                "(s_material_label IS NULL OR NOT s_material_label = ANY(%s))"
                " AND NOT (s_features && %s::text[])"
            )
            args += [list(exclude_blends), list(exclude_blends)]
        if exclude_categories:
            where.append("NOT (own_category_ids && %s::text[])")
            args.append(list(exclude_categories))
        if exclude_shops:
            where.append("(shop_id IS NULL OR NOT shop_id = ANY(%s))")
            args.append(list(exclude_shops))
        # 消して探すの「残す」（譲れない条件）。ショップはどれかに当たる商品
        if keep_shops:
            where.append("shop_id = ANY(%s)")
            args.append(list(keep_shops))
        if exclude_color_families:
            # 色を消す: 色の系統がすべて消した色の服だけを消す
            # （黒とネイビーがあればネイビーで残る）。色が分からない服は残す
            where.append(
                "NOT (cardinality(s_color_families) > 0 AND s_color_families <@ %s::text[])"
            )
            args.append(list(exclude_color_families))
        for t in terms or []:
            # 素材・生地・カテゴリの名前そのものなら、読み取った情報でも当たる（OR）
            mats, fabs, cats = term_vocab(t)
            # ブランドの日本語名・別表記なら、そのブランドの商品にも当たる
            brands_t = term_brands(t)
            extra = " OR master_brand = ANY(%s)" if brands_t else ""
            if mats:
                extra += " OR s_materials && %s::text[]"
            if fabs:
                extra += " OR s_fabrics && %s::text[]"
            if cats:
                extra += " OR own_category_ids && %s::text[]"
            where.append(
                "(product->>'product_name' ILIKE %s OR brand ILIKE %s"  # noqa: S608  extra は固定の文字列
                " OR master_brand ILIKE %s OR raw_hit->>'headLine' ILIKE %s"
                # キャッチコピーは RAW から（移行後は raw_hit が空になる）
                # （raw_products に source・source_product_id 列はないので、外側の商品を指す）
                " OR EXISTS (SELECT 1 FROM raw_products r WHERE r.provider = source"
                " AND r.product_id = source_product_id AND r.headline ILIKE %s)" + extra + ")"
            )
            like = "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            args += [like, like, like, like, like]
            if brands_t:
                args.append(brands_t)
            args += [x for x in (mats, fabs, cats) if x]
        # ブランド: Yahoo! のID・マスタの正式名・ブランドタグのどれかに当たれば対象
        brand_or = []
        if brand_ids:
            brand_or.append("brand_id = ANY(%s)")
            args.append(list(brand_ids))
        if brands:
            brand_or.append("master_brand = ANY(%s)")
            args.append(list(brands))
        if brand_tags:
            brand_or.append(
                "master_brand IN (SELECT brand_name FROM brand_tags WHERE tag = ANY(%s))"
            )
            args.append(list(brand_tags))
        if brand_or:
            where.append("(" + " OR ".join(brand_or) + ")")
        if sources:
            # 取得元（yahoo / colorme / shopify）。どれかに当たる商品
            where.append("source = ANY(%s)")
            args.append(list(sources))
        if brand_unknown:
            # Yahoo! でブランド未登録（空欄・「ブランド登録なし」）。ブランドは商品名から判定
            where.append("coalesce(brand, '') IN ('', 'ブランド登録なし')")
        # セール期間が終わったものは除く（期間のないものは対象）
        active = "(sale_period_end IS NULL OR sale_period_end > now())"
        if sale == "price":  # 価格の根拠がある（セール価格 or 定価より安い）
            where.append(f"sale_kind IN ('sale', 'below_list') AND {active}")
        elif sale == "any":  # 商品名の「SALE」表記だけのものも含む
            where.append(f"sale_kind IS NOT NULL AND {active}")
        if (
            sale_kinds
        ):  # sale=通常価格からの値引き / below_list=定価より安い / label_only=SALE表記のみ
            where.append(f"sale_kind = ANY(%s) AND {active}")
            args.append(list(sale_kinds))
        if min_discount:  # 割引率の下限（価格の根拠があり、期間内のものだけ）
            where.append(
                f"sale_kind IN ('sale', 'below_list') AND {active} AND discount_rate >= %s"
            )
            args.append(min_discount)
        if shop_id:
            where.append("shop_id = %s")
            args.append(shop_id)
        # カテゴリは複数指定できる（どれかに当たれば対象。例: カーゴ・ワークパンツ）
        cats = [category] if isinstance(category, str) else list(category or [])
        if cats:
            where.append("own_category_ids && %s::text[]")
            args.append(cats)
        # パンツの丈（ショーツ = shorts カテゴリ。商品名・取得元カテゴリ・股下の実寸で付く）
        if length == "shorts":
            where.append("own_category_ids @> ARRAY['shorts']::text[]")
        elif length == "full":
            where.append(
                "own_category_ids @> ARRAY['pants']::text[] "
                "AND NOT own_category_ids @> ARRAY['shorts']::text[]"
            )
        if gender:
            # ユニセックスはメンズ・レディースどちらにも出す
            # 性別が分からない商品（カラーミーは取得元に性別がない）も、推測で外さず両方に出す
            where.append("(gender IN (%s, 'unisex') OR gender IS NULL)")
            args.append(gender)
        if condition:
            where.append("condition = %s")
            args.append(condition)
        # 売り切れ・在庫不明は載せない（2026-12-10 ユーザー判断: ドメブラは再入荷がほぼない）。
        # in_stock は互換のために受け取るだけで、false を渡しても在庫ありだけを返す
        where.append("in_stock IS TRUE")
        if price_from is not None:
            where.append("price >= %s")
            args.append(price_from)
        if price_to is not None:
            where.append("price <= %s")
            args.append(price_to)

        ref = _refinement_checks(
            material=material,
            materials_any=keep_materials,
            blend=blend,
            fabric=fabric,
            color=color,
            color_families=color_families,
            silhouettes=silhouettes,
            silhouette_estimated=silhouette_estimated,
            origins=origins,
            stock_sizes=stock_sizes,
            measures=measures or {},
        )
        if silhouettes:
            # シルエットはパンツ（ショーツ・スカートを除く）だけに付く
            where.append(
                "own_category_ids @> ARRAY['pants']::text[] "
                "AND NOT own_category_ids && ARRAY['shorts', 'skirt']::text[]"
            )
        if measures:
            fields = {f for f, (lo, hi) in measures.items() if lo is not None or hi is not None}
            if fields & PANTS_MEASURES:
                where.append("own_category_ids @> ARRAY['pants']::text[]")
            elif fields & TOPS_MEASURES:
                where.append("own_category_ids && ARRAY['tops', 'outer']::text[]")
        # v: 0=一致 1=判定不可 2=不一致
        checks = ref.checks
        if checks:
            no_any = " OR ".join(f"(({c.known}) AND NOT ({c.match}))" for c in checks)
            all_match = " AND ".join(f"({c.match})" for c in checks)
            v_sql = f"CASE WHEN {no_any} THEN 2 WHEN {all_match} THEN 0 ELSE 1 END"
            # 引数は SQL に出てくる順（no_any: 条件ごとに 判定できるか → 一致、all_match: 一致）
            v_args = [
                *(x for c in checks for x in (*c.kargs, *c.margs)),
                *(x for c in checks for x in c.margs),
            ]
        else:
            v_sql, v_args = "0", []
        cond = " AND ".join(where)
        judged = (
            f"SELECT *, {GROUP_KEY} AS gk FROM (SELECT p.*, {v_sql} AS v FROM products p "  # noqa: S608
            f"WHERE {cond}) x WHERE v < 2"
        )
        return judged, [*v_args, *args], ref

    def search_products(
        self,
        *,
        terms: list[str] | None = None,
        brand_ids: list[int] | None = None,
        brands: list[str] | None = None,
        brand_tags: list[str] | None = None,
        brand_unknown: bool = False,
        sources: list[str] | None = None,
        sale: str | None = None,
        sale_kinds: list[str] | None = None,
        min_discount: int | None = None,
        material: str | None = None,
        blend: list[str] | None = None,
        fabric: str | None = None,
        color: str | None = None,
        color_families: list[str] | None = None,
        silhouettes: list[str] | None = None,
        silhouette_estimated: bool = True,
        origins: list[str] | None = None,
        stock_sizes: list[str] | None = None,
        measures: dict[str, tuple[float | None, float | None]] | None = None,
        verdict: str = "match",
        shop_id: str | None = None,
        category: str | list[str] | None = None,
        length: str | None = None,
        gender: str | None = None,
        condition: str | None = None,
        in_stock: bool | None = None,
        price_from: int | None = None,
        price_to: int | None = None,
        sort: str = "new",
        offset: int = 0,
        limit: int = 30,
        grouped: bool = False,
        exclude_brands: list[str] | None = None,
        exclude_materials: list[str] | None = None,
        exclude_blends: list[str] | None = None,
        exclude_fabrics: list[str] | None = None,
        exclude_categories: list[str] | None = None,
        exclude_shops: list[str] | None = None,
        keep_materials: list[str] | None = None,
        keep_shops: list[str] | None = None,
        exclude_color_families: list[str] | None = None,
    ) -> SearchResult:
        """保存済みの商品を検索する（外部APIは呼ばない）。

        - 基本条件（キーワード・ブランド・価格など）は通常の WHERE。
        - 抽出情報の条件（素材・生地・カラー・シルエット・生産国・在庫のあるサイズ・実寸）は
          出品ごとに一致 / 判定不可 / 不一致 を全件に対して判定する。
          不一致は除き、一致と判定不可は混ぜずに verdict で選んで返す。
        - 実寸の複数条件は、同じサイズの行（measurements の1要素）がすべてを満たすときだけ一致。
        - grouped=True のときは判定のあとで同じ商品をまとめる。代表は「一致の出品のうち最安」。
          グループ内に一致の出品が1件でもあれば、そのグループは一致の一覧に出る。
        """
        judged, base_args, ref = self._judged(
            terms=terms,
            brand_ids=brand_ids,
            brands=brands,
            brand_tags=brand_tags,
            brand_unknown=brand_unknown,
            sources=sources,
            sale=sale,
            sale_kinds=sale_kinds,
            min_discount=min_discount,
            material=material,
            blend=blend,
            fabric=fabric,
            color=color,
            color_families=color_families,
            silhouettes=silhouettes,
            silhouette_estimated=silhouette_estimated,
            origins=origins,
            stock_sizes=stock_sizes,
            measures=measures,
            shop_id=shop_id,
            category=category,
            length=length,
            gender=gender,
            condition=condition,
            in_stock=in_stock,
            price_from=price_from,
            price_to=price_to,
            exclude_brands=exclude_brands,
            exclude_materials=exclude_materials,
            exclude_blends=exclude_blends,
            exclude_fabrics=exclude_fabrics,
            exclude_categories=exclude_categories,
            exclude_shops=exclude_shops,
            keep_materials=keep_materials,
            keep_shops=keep_shops,
            exclude_color_families=exclude_color_families,
        )
        active = "(sale_period_end IS NULL OR sale_period_end > now())"
        order = {
            # 新着 = 初めて見つけた日時（再取得で並びが変わらないように）
            "new": "first_seen_at DESC, source, source_product_id",
            "+price": "price ASC NULLS LAST, source, source_product_id",
            "-price": "price DESC NULLS LAST, source, source_product_id",
            # 終了したセール・SALE表記だけのものは割引率がないものとして後ろへ
            "-discount": f"CASE WHEN sale_kind IN ('sale', 'below_list') AND {active} "
            "THEN discount_rate END DESC NULLS LAST, first_seen_at DESC, source, source_product_id",
            # 値引き中（価格の根拠あり・期間内）を先に、その中を価格の安い順
            "+sale": "(sale_kind IN ('sale', 'below_list') AND (sale_period_end IS NULL "
            "OR sale_period_end > now())) IS TRUE DESC, price ASC NULLS LAST, "
            "source, source_product_id",
        }[sort]
        # グループの判定（gv）は出品の最良。出品数・価格帯は gv と同じ判定の出品だけで数える
        # （一致のグループに、判定不可の出品の価格や件数を混ぜない）
        graded = f"SELECT j.*, min(v) OVER (PARTITION BY gk) AS gv FROM ({judged}) j"  # noqa: S608
        ranked = (
            "SELECT product, price, fetched_at, first_seen_at, source, source_product_id, "  # noqa: S608
            "group_id, discount_rate, sale_kind, sale_period_end, v, gk, gv, "
            "s_sizes_known, s_variant_colors, "
            "row_number() OVER (PARTITION BY gk ORDER BY v, price ASC NULLS LAST, "
            "fetched_at DESC, source, source_product_id) AS rn, "
            "count(*) FILTER (WHERE v = gv) OVER (PARTITION BY gk) AS offers, "
            "min(price) FILTER (WHERE v = gv) OVER (PARTITION BY gk) AS minp, "
            "max(price) FILTER (WHERE v = gv) OVER (PARTITION BY gk) AS maxp "
            f"FROM ({graded}) j"
        )
        target = {"match": 0, "unknown": 1}[verdict]
        pick = "rn = 1 AND gv = %s" if grouped else "v = %s"
        count_by = "rn = 1 AND gv" if grouped else "v"
        with self.connect() as conn:
            n_match, n_unknown, latest = conn.execute(
                f"SELECT count(*) FILTER (WHERE {count_by} = 0), "  # noqa: S608
                f"count(*) FILTER (WHERE {count_by} = 1), max(fetched_at) FROM ({ranked}) r",
                base_args,
            ).fetchone()
            rows = conn.execute(
                f"SELECT r.product, r.source, r.source_product_id, r.group_id, r.offers, "  # noqa: S608
                # グループの店数・出品数は表示する行だけ主キーで引く（JOIN にすると件数の
                # 見積もりが外れたとき product_groups を行ごとに全件読むことがある）
                f"r.minp, r.maxp, "
                f"(SELECT g.shop_count FROM product_groups g WHERE g.id = r.group_id), "
                f"{ref.sizes_sql}, "
                f"(SELECT g.offer_count FROM product_groups g WHERE g.id = r.group_id), "
                f"{ref.hits_sql} "
                f"FROM ({ranked}) r "
                f"WHERE {pick} ORDER BY {order} OFFSET %s LIMIT %s",
                [*ref.sizes_args, *ref.hits_args, *base_args, target, offset, limit],
            ).fetchall()
        products = [_with_id(r[0], r[1], r[2]) for r in rows]
        # 在庫のカラーパレット: まとめるときはグループの在庫ありの出品を合わせ、まとめない
        # ときはその出品だけ（app/palette.py）
        if grouped:
            members = self.in_stock_members([r[3] for r in rows if r[3] is not None])
            palettes = {product_key(r[1], r[2]): palette(members.get(r[3], [])) for r in rows}
        else:
            palettes = {product_key(p.source, p.source_product_id): palette([p]) for p in products}
        # キーは「取得元:ID」（product_key）
        info = {
            product_key(src, sid): {
                "group_id": gid,
                "offers": n,  # 条件に合う（代表と同じ判定の）出品数
                "total_offers": total_n,  # グループ全体の出品数（条件によらない）
                "min_price": lo,  # 条件に合う出品の価格帯
                "max_price": hi,
                "shops": shops,
                "palette": [c.model_dump() for c in palettes.get(product_key(src, sid), [])],
            }
            for _, src, sid, gid, n, lo, hi, shops, _, total_n, _ in rows
            if gid is not None
        }
        matched = {product_key(r[1], r[2]): r[8] for r in rows if r[8] is not None}
        hits = {product_key(r[1], r[2]): r[10] for r in rows if r[10] is not None}
        return SearchResult(
            total=n_match if verdict == "match" else n_unknown,
            products=products,
            latest=latest,
            groups=info,
            counts={"match": n_match, "unknown": n_unknown},
            matched_sizes=matched,
            hit_sizes=hits,
        )

    def search_facets(self, *, limit: int = 30, **filters) -> SearchFacets:
        """条件に一致する商品（まとめた件数）を、ブランド・カテゴリ・素材・特徴・ショップ別に数える。

        「消して探す」（/narrow）で、いま多いもの＝消す候補を出すため。filters は
        search_products と同じ条件（並び・件数・まとめの指定は除く）。判定不可の商品は数えない。
        """
        judged, args, _ = self._judged(**filters)
        part = (
            "(SELECT %s::text AS kind, {v} AS value, {label} AS label, count(DISTINCT gk) AS n "
            "FROM m{join}{where} GROUP BY 2 ORDER BY 4 DESC, 2 LIMIT %s)"
        )
        parts = [
            ("brand", "master_brand", "NULL", "", " WHERE master_brand IS NOT NULL"),
            ("category", "c", "NULL", " CROSS JOIN LATERAL unnest(m.own_category_ids) AS u(c)", ""),
            ("material", "x", "NULL", " CROSS JOIN LATERAL unnest(m.s_materials) AS u(x)", ""),
            ("blend", "s_material_label", "NULL", "", " WHERE s_material_label IS NOT NULL"),
            ("blend", "f", "NULL", " CROSS JOIN LATERAL unnest(m.s_features) AS u(f)", ""),
            ("shop", "shop_id", "max(product->'shop'->>'name')", "", " WHERE shop_id IS NOT NULL"),
            # 在庫のあるサイズ（色×サイズの在庫が取れている服だけ）と色の系統
            (
                "size",
                "x",
                "NULL",
                " CROSS JOIN LATERAL unnest(m.s_stock_sizes) AS u(x)",
                " WHERE m.s_sizes_known",
            ),
            ("color", "x", "NULL", " CROSS JOIN LATERAL unnest(m.s_color_families) AS u(x)", ""),
        ]
        sql = (
            f"WITH m AS MATERIALIZED (SELECT * FROM ({judged}) j WHERE v = 0) "  # noqa: S608
            "SELECT 'total', NULL, NULL, count(DISTINCT gk) FROM m UNION ALL "
            + " UNION ALL ".join(
                part.format(v=v, label=label, join=join, where=where)
                for _, v, label, join, where in parts
            )
        )
        # 特徴（素材の組み合わせ・生地の名前・つくり…）は種類が多いので、辞書の数まで数える
        lim = {"blend": FEATURE_FACET_LIMIT}
        part_args = [x for kind, *_ in parts for x in (kind, max(limit, lim.get(kind, 0)))]
        out: dict[str, list[dict]] = {}
        total = 0
        with self.connect() as conn:
            for kind, value, label, n in conn.execute(sql, [*args, *part_args]).fetchall():
                if kind == "total":
                    total = n
                elif value:
                    out.setdefault(kind, []).append({"value": value, "label": label, "count": n})
        out["blend"] = sorted(out.get("blend", []), key=lambda f: -f["count"])[:FEATURE_FACET_LIMIT]
        return SearchFacets(total=total, facets=out)

    def products_by_keys(self, keys: list[tuple[str, str]]) -> list[tuple[Product, datetime]]:
        """保存期間内の商品を (取得元, ID) で取り出す（お気に入り・詳細用）。

        見つからないものは返さない。
        """
        if not keys:
            return []
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT p.product, p.fetched_at, p.source, p.source_product_id FROM products p "
                "JOIN unnest(%s::text[], %s::text[]) k(src, sid) "
                "ON p.source = k.src AND p.source_product_id = k.sid",
                ([k[0] for k in keys], [k[1] for k in keys]),
            ).fetchall()
        return [(_with_id(p, src, sid), f) for p, f, src, sid in rows]

    def brand_stats(self) -> dict[str, dict]:
        """ブランドごとの掲載件数・セール件数・取扱ショップ・代表画像。

        件数は LISTED（新品・在庫あり）で、同じ商品は1つと数える（検索画面の初期条件と同じ）。
        """
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT master_brand, count(DISTINCT {GROUP_KEY}),
                       count(DISTINCT {GROUP_KEY}) FILTER (
                           WHERE sale_kind IN ('sale', 'below_list') AND {ACTIVE_SALE}),
                       array_agg(DISTINCT shop_id) FILTER (WHERE shop_id IS NOT NULL)
                FROM products WHERE master_brand IS NOT NULL AND {LISTED}
                GROUP BY 1
                """  # noqa: S608
            ).fetchall()
            covers = dict(
                conn.execute(
                    "SELECT DISTINCT ON (master_brand) master_brand, product->>'image_url' "
                    "FROM products WHERE master_brand IS NOT NULL AND product->>'image_url' "
                    "LIKE 'https://%' ORDER BY master_brand, in_stock IS TRUE DESC, "
                    "condition = 'new' DESC, fetched_at DESC"
                ).fetchall()
            )
        return {
            name: {
                "count": n,
                "sale_count": sale_n,
                "shops": shops or [],
                "cover": covers.get(name),
            }
            for name, n, sale_n, shops in rows
        }

    def shop_stats(self) -> dict[str, dict]:
        """ショップごとの名前（保存データで最も多い表記）・掲載件数・ブランド数・セール件数・主なブランド。

        件数は brand_stats と同じ数え方（LISTED、同じ商品は1つ）。
        """
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT shop_id, mode() WITHIN GROUP (ORDER BY product->'shop'->>'name'),
                       mode() WITHIN GROUP (ORDER BY product->'shop'->>'url'),
                       count(DISTINCT {GROUP_KEY}) FILTER (WHERE {LISTED}),
                       count(DISTINCT master_brand) FILTER (WHERE {LISTED}),
                       count(DISTINCT {GROUP_KEY}) FILTER (
                           WHERE {LISTED} AND sale_kind IN ('sale', 'below_list') AND {ACTIVE_SALE})
                FROM products WHERE shop_id IS NOT NULL GROUP BY 1
                """  # noqa: S608
            ).fetchall()
            brands = conn.execute(
                f"SELECT shop_id, master_brand, count(DISTINCT {GROUP_KEY}) FROM products "  # noqa: S608
                f"WHERE shop_id IS NOT NULL AND master_brand IS NOT NULL AND {LISTED} "
                "GROUP BY 1, 2 ORDER BY 1, 3 DESC, 2"
            ).fetchall()
        by_shop: dict[str, list] = {}
        for sid, name, n in brands:
            by_shop.setdefault(sid, []).append({"name": name, "count": n})
        return {
            sid: {
                "name": name,
                "url": url,
                "count": n,
                "brand_count": bn,
                "sale_count": sale_n,
                "brands": by_shop.get(sid, []),
            }
            for sid, name, url, n, bn, sale_n in rows
        }

    def brand_shop_counts(self, brand: str) -> list[tuple[str, int]]:
        with self.connect() as conn:
            return conn.execute(
                f"SELECT shop_id, count(DISTINCT {GROUP_KEY}) FROM products "  # noqa: S608
                f"WHERE master_brand = %s AND shop_id IS NOT NULL AND {LISTED} "
                "GROUP BY 1 ORDER BY 2 DESC, 1",
                (brand,),
            ).fetchall()

    def category_covers(self, per: int = 4) -> dict[str, list[str]]:
        """独自カテゴリ（最上位）ごとの代表画像の候補（新品・在庫ありの新しい順に per 件）。

        画像がショップ側で消えていることがあるので、画面は読めなかったら次の候補を使う。
        """
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT c, url FROM (SELECT c, product->>'image_url' url, row_number() OVER ("  # noqa: S608
                "PARTITION BY c ORDER BY in_stock IS TRUE DESC, condition = 'new' DESC, "
                "fetched_at DESC) n FROM products, unnest(own_category_ids) c "
                "WHERE product->>'image_url' LIKE 'https://%%') x WHERE n <= %s ORDER BY c, n",
                (per,),
            ).fetchall()
        out: dict[str, list[str]] = {}
        for c, url in rows:
            out.setdefault(c, []).append(url)
        return out

    def stock_size_counts(self, tops: list[str]) -> dict[str, list[tuple[str, int]]]:
        """在庫のあるサイズの件数（掲載中の商品）。

        {最上位カテゴリ: [(サイズ, 件数)]}（件数の多い順）。"" は全体。
        """
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT c, s, count(*) FROM products, "  # noqa: S608
                "unnest(s_stock_sizes) s, unnest(array_append(own_category_ids, '')) c "
                f"WHERE {LISTED} AND s_sizes_known "
                "AND (c = '' OR c = ANY(%s)) GROUP BY 1, 2 ORDER BY 1, 3 DESC",
                (tops,),
            ).fetchall()
        out: dict[str, list[tuple[str, int]]] = {}
        for c, size, n in rows:
            out.setdefault(c, []).append((size, n))
        return out

    # ------------------------------------------------------------ 不要ブランド
    # 2026-12-19 ユーザー要望: DB の unwanted_brands をデバッグ画面から登録・解除する
    def unwanted_brand_rows(self) -> list[dict[str, Any]]:
        """不要ブランド（解除したものも含む）と、いま非掲載になっている商品の数。"""
        from app.brand_master import sync_unwanted_yaml

        with self.connect() as conn:
            sync_unwanted_yaml(conn)
            rows = conn.execute(
                "SELECT brand_name, aliases, unwanted, reason, note, source, removed, updated_at "
                "FROM unwanted_brands ORDER BY unwanted DESC, updated_at DESC, brand_name"
            ).fetchall()
        keys = ("name", "aliases", "unwanted", "reason", "note", "source", "removed", "updated_at")
        return [dict(zip(keys, r, strict=True)) for r in rows]

    def add_unwanted_brand(
        self, name: str, aliases: list[str], reason: str, note: str | None
    ) -> int:
        """不要ブランドに登録し、その掲載中の商品をすぐ外す。外した件数を返す。

        - ブランド（products.master_brand）か、取得元のブランド名（products.brand。別名も見る）が
          当たる商品を products から外し、加工状態を publish=false（理由 hidden_brand）にする。
          商品データ（raw_products）は消さない。次の加工でも非掲載のまま
        - 外した商品を含むグループの件数・価格帯を数え直し、出品のなくなったグループは消す。
          外した商品を含む未確定の候補（group_candidates）は消す。判断記録は残す
        """
        from app.masters import brand_key

        keys = {k for a in [name, *aliases] if (k := brand_key(a))}
        with self.connect() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO unwanted_brands (brand_name, aliases, unwanted, reason, note, source, "
                "updated_at) VALUES (%s, %s, true, %s, %s, 'screen', now()) "
                "ON CONFLICT (brand_name) DO UPDATE SET unwanted = true, "
                "aliases = EXCLUDED.aliases, reason = EXCLUDED.reason, note = EXCLUDED.note, "
                "source = 'screen', updated_at = now()",
                (name, aliases, reason, note),
            )
            # 取得元のブランド名は表記が揺れるので、比較用キー（brand_key）で当てる
            raw_names = [
                b
                for (b,) in conn.execute(
                    "SELECT DISTINCT brand FROM products WHERE brand IS NOT NULL AND brand <> ''"
                )
                if brand_key(b) in keys
            ]
            rows = conn.execute(
                "DELETE FROM products WHERE master_brand = %s OR brand = ANY(%s) "
                "RETURNING source, source_product_id, group_id",
                (name, raw_names),
            ).fetchall()
            sources = [r[0] for r in rows]
            ids = [r[1] for r in rows]
            pkeys = [f"{src}:{sid}" for src, sid in zip(sources, ids, strict=True)]
            gids = sorted({r[2] for r in rows if r[2] is not None})
            conn.execute(
                "UPDATE product_processing s SET publish = false, publish_reason = 'hidden_brand', "
                "processed_at = now() FROM unnest(%s::text[], %s::text[]) k(src, sid) "
                "WHERE s.source = k.src AND s.source_product_id = k.sid",
                (sources, ids),
            )
            if gids:
                conn.execute(
                    """
                    UPDATE product_groups g SET offer_count = c.n, shop_count = c.shops,
                        min_price = c.lo, max_price = c.hi, updated_at = now()
                    FROM (SELECT group_id, count(*) AS n, count(DISTINCT shop_id) AS shops,
                                 min(price) AS lo, max(price) AS hi
                          FROM products WHERE group_id = ANY(%s) GROUP BY group_id) c
                    WHERE g.id = c.group_id
                    """,
                    (gids,),
                )
                conn.execute(
                    "DELETE FROM product_groups g WHERE g.id = ANY(%s) AND NOT EXISTS "
                    "(SELECT 1 FROM products p WHERE p.group_id = g.id)",
                    (gids,),
                )
            if pkeys:
                conn.execute(
                    "DELETE FROM group_candidates WHERE a_key = ANY(%s) OR b_key = ANY(%s)",
                    (pkeys, pkeys),
                )
            conn.execute(
                "UPDATE unwanted_brands SET removed = %s WHERE brand_name = %s",
                (len(rows), name),
            )
        return len(rows)

    def remove_unwanted_brand(self, name: str) -> bool:
        """不要ブランドを解除する（unwanted = false で残す）。外した商品は再加工の対象に戻す。

        product_processing にブランド名はないので、理由 hidden_brand の商品をすべて再加工の
        対象にする（ほかの不要ブランドの商品は、加工でまた非掲載になる）。
        商品が画面に戻るのは次の加工（python -m collection process）のあと。
        """
        with self.connect() as conn, conn.transaction():
            row = conn.execute(
                "UPDATE unwanted_brands SET unwanted = false, updated_at = now() "
                "WHERE brand_name = %s AND unwanted RETURNING brand_name",
                (name,),
            ).fetchone()
            if row is None:
                return False
            conn.execute(
                "UPDATE product_processing SET needs_process = true "
                "WHERE publish_reason = 'hidden_brand'"
            )
        return True

    def master_brand_counts(self) -> dict[str, int]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT master_brand, count(*) FROM products WHERE master_brand IS NOT NULL "
                "GROUP BY 1"
            ).fetchall()
        return dict(rows)

    def brand_counts(self) -> dict[int, int]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT brand_id, count(*) FROM products WHERE brand_id IS NOT NULL GROUP BY 1"
            ).fetchall()
        return {b: n for b, n in rows}

    def category_counts(self, gender: str | None = None) -> dict[str, int]:
        """独自カテゴリごとの掲載件数（同じ商品は1件）。gender は検索と同じ条件
        （ユニセックスと性別が分からない商品はどちらにも数える）。"""
        where, args = LISTED, []
        if gender:
            where += " AND (gender IN (%s, 'unisex') OR gender IS NULL)"
            args.append(gender)
        with self.connect() as conn, conn.transaction():
            rows = conn.execute(
                f"SELECT c, count(DISTINCT {GROUP_KEY}) FROM products, "  # noqa: S608
                f"unnest(own_category_ids) c WHERE {where} GROUP BY c",
                args,
            ).fetchall()
        return {c: n for c, n in rows}

    def purge(
        self, retention_days: int, now: datetime | None = None, *, dry_run: bool = False
    ) -> dict[str, int]:
        """保持期間を過ぎたデータを消す。dry_run なら同じ削除をして件数だけ数え、取り消す。

        - RAW（raw_products）: 最終取得（last_seen_at）から retention_days
        - 加工済み（products・product_processing）: 最終取得から retention_days
          （RAW とは別に数える）
        - 判断記録（group_decisions）: DECISION_RETENTION_DAYS
        - 収集の履歴（collection_runs / tasks）: HISTORY_RETENTION_DAYS
        """
        now = now or datetime.now(UTC)
        # retention_days が 0 以下なら商品データは消さない（判断記録・履歴はそれぞれの期限で消す）
        cutoff = now - timedelta(days=retention_days) if retention_days > 0 else KEEP_FOREVER
        counts: dict[str, int] = {}
        with self.connect() as conn, conn.transaction():
            counts = self._purge(conn, cutoff, now)
            if dry_run:
                raise psycopg.Rollback  # transaction() がこのブロックの変更を取り消して握りつぶす
        return counts

    @staticmethod
    def _purge(conn: Any, cutoff: datetime, now: datetime) -> dict[str, int]:
        def run(sql: str, *args: Any) -> int:
            return conn.execute(sql, args).rowcount

        counts = {
            "search_requests": run("DELETE FROM search_requests WHERE fetched_at < %s", cutoff),
            "raw_products": run("DELETE FROM raw_products WHERE last_seen_at < %s", cutoff),
            "products": run("DELETE FROM products WHERE fetched_at < %s", cutoff),
            "product_processing": run(
                "DELETE FROM product_processing WHERE last_seen_at < %s", cutoff
            ),
        }
        # 商品詳細（itemLookup）・サイズ別在庫: 取得から保持期限、または RAW が消えたら消す
        detail_gone = (
            "fetched_at < %s OR NOT EXISTS (SELECT 1 FROM raw_products r "
            "WHERE r.provider = t.provider AND r.product_id = t.product_id)"
        )
        counts["item_details"] = run(f"DELETE FROM item_details t WHERE {detail_gone}", cutoff)  # noqa: S608
        counts["product_sizes"] = run(f"DELETE FROM product_sizes t WHERE {detail_gone}", cutoff)  # noqa: S608
        counts["colorme_pages"] = run("DELETE FROM colorme_pages WHERE checked_at < %s", cutoff)
        # 旧データ（raw_hit）: 取得から保持期限を過ぎたら空にする（加工済みの行が新しい取得で
        # 残っていても、古い raw_hit を期限より長く持たない）。移行の clear-raw-hit とは別
        counts["legacy_raw_hit"] = run(
            "UPDATE products p SET raw_hit = NULL FROM legacy_migration m "
            "WHERE m.source = p.source AND m.source_product_id = p.source_product_id "
            "AND p.raw_hit IS NOT NULL AND m.legacy_fetched_at < %s",
            cutoff,
        )
        run(
            "DELETE FROM legacy_migration m WHERE NOT EXISTS (SELECT 1 FROM products p "
            "WHERE p.source = m.source AND p.source_product_id = m.source_product_id)"
        )
        counts["migration_snapshots"] = run(
            "DELETE FROM migration_snapshots WHERE created_at < %s", cutoff
        )
        # 加工状態がなくなった商品の判断（人・LLM）も消す（商品に連動）
        counts["product_overrides"] = run(
            "DELETE FROM product_overrides o WHERE NOT EXISTS (SELECT 1 FROM product_processing s "
            "WHERE s.source = o.source AND s.source_product_id = o.source_product_id)"
        )
        # 商品が消えたグループ・候補も消す。判断記録は DECISION_RETENTION_DAYS で消す
        run(
            "DELETE FROM product_groups g WHERE NOT EXISTS "
            "(SELECT 1 FROM products p WHERE p.group_id = g.id)"
        )
        run(
            "DELETE FROM group_candidates c WHERE NOT EXISTS (SELECT 1 FROM products p "
            "WHERE p.source || ':' || p.source_product_id IN (c.a_key, c.b_key))"
        )
        counts["group_decisions"] = run(
            "DELETE FROM group_decisions WHERE decided_at < %s",
            now - timedelta(days=DECISION_RETENTION_DAYS),
        )
        counts["collection_runs"] = run(
            "DELETE FROM collection_runs WHERE started_at < %s AND status <> 'running'",
            now - timedelta(days=HISTORY_RETENTION_DAYS),
        )
        return counts

    # ------------------------------------------------------------ 重複まとめ
    def grouping_rows(self) -> list[tuple]:
        """グループ判定に使う列: (key, brand_id, brand, name, model, jan, price, condition,
        own_category_id, shop_id, image_url, model_number_source, color_families)"""
        with self.connect() as conn:
            return conn.execute(
                "SELECT source || ':' || source_product_id, brand_id, brand, "  # noqa: S608
                "product->>'product_name', product->>'model_number', product->>'jan_code', "
                "price, condition, own_category_id, shop_id, "
                "product->>'image_url', product->>'model_number_source', "
                "product->'color_families' FROM products"
            ).fetchall()

    def group_decisions(self) -> dict[tuple[str, str], str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT a_key, b_key, decision FROM group_decisions").fetchall()
        return {(a, b): d for a, b, d in rows}

    def save_decision(self, a: str, b: str, decision: str, by: str, note: str | None) -> None:
        a, b = (a, b) if a < b else (b, a)
        with self.connect() as conn, conn.transaction():
            conn.execute(
                """
                INSERT INTO group_decisions (a_key, b_key, decision, decided_by, note, decided_at)
                VALUES (%s, %s, %s, %s, %s, now())
                ON CONFLICT (a_key, b_key) DO UPDATE SET decision = EXCLUDED.decision,
                    decided_by = EXCLUDED.decided_by, note = EXCLUDED.note,
                    decided_at = EXCLUDED.decided_at
                """,
                (a, b, decision, by, note),
            )
            conn.execute("DELETE FROM group_candidates WHERE a_key = %s AND b_key = %s", (a, b))

    def save_groups(self, groups: list[dict], assignments: list[tuple], candidates: list) -> None:
        """グループを作り直す。

        groups: [{group_key, method, brand, model_number, name, image_url, min_price,
                  max_price, offer_count, shop_count}]
        assignments: [(product_key, group_key, method, status)]
        candidates: [Candidate]
        """
        now = datetime.now(UTC)
        with self.connect() as conn, conn.transaction():
            ids: dict[str, int] = {}
            for g in groups:
                (gid,) = conn.execute(
                    """
                    INSERT INTO product_groups (group_key, method, brand, model_number, name,
                        image_url, min_price, max_price, offer_count, shop_count, updated_at)
                    VALUES (%(group_key)s, %(method)s, %(brand)s, %(model_number)s, %(name)s,
                        %(image_url)s, %(min_price)s, %(max_price)s, %(offer_count)s,
                        %(shop_count)s, %(now)s)
                    ON CONFLICT (group_key) DO UPDATE SET method = EXCLUDED.method,
                        brand = EXCLUDED.brand, model_number = EXCLUDED.model_number,
                        name = EXCLUDED.name, image_url = EXCLUDED.image_url,
                        min_price = EXCLUDED.min_price, max_price = EXCLUDED.max_price,
                        offer_count = EXCLUDED.offer_count, shop_count = EXCLUDED.shop_count,
                        updated_at = EXCLUDED.updated_at
                    RETURNING id
                    """,
                    {**g, "now": now},
                ).fetchone()
                ids[g["group_key"]] = gid
            conn.execute(
                "CREATE TEMP TABLE tmp_assign (k text, gid bigint, m text, s text) ON COMMIT DROP"
            )
            with conn.cursor().copy("COPY tmp_assign (k, gid, m, s) FROM STDIN") as cp:
                for key, gkey, how, status in assignments:
                    cp.write_row((key, ids[gkey], how, status))
            conn.execute(
                "UPDATE products p SET group_id = t.gid, group_method = t.m, group_status = t.s "
                "FROM tmp_assign t WHERE p.source || ':' || p.source_product_id = t.k"
            )
            conn.execute("DELETE FROM product_groups WHERE updated_at < %s", (now,))
            conn.execute("DELETE FROM group_candidates")
            with conn.cursor().copy(
                "COPY group_candidates (a_key, b_key, score, reason, created_at) FROM STDIN"
            ) as cp:
                for c in candidates:
                    cp.write_row((c.a, c.b, c.score, c.reason, now))

    def pending_candidates(self, limit: int = 30, offset: int = 0) -> tuple[int, list[dict]]:
        """未確定の候補と、両方の商品の情報（判断用）。"""
        cols = (
            "p.source || ':' || p.source_product_id, p.brand, p.product->>'product_name', "
            "p.product->>'model_number', p.price, p.shop_id, p.product->>'product_url', "
            "p.product->'colors', p.product->>'category'"
        )
        with self.connect() as conn:
            (total,) = conn.execute("SELECT count(*) FROM group_candidates").fetchone()
            rows = conn.execute(
                "SELECT a_key, b_key, score, reason FROM group_candidates "
                "ORDER BY score DESC, a_key, b_key OFFSET %s LIMIT %s",
                (offset, limit),
            ).fetchall()
            out = []
            for a, b, score, reason in rows:
                info = {
                    r[0]: dict(
                        zip(
                            (
                                "key",
                                "brand",
                                "name",
                                "model",
                                "price",
                                "shop",
                                "url",
                                "colors",
                                "yahoo_category",
                            ),
                            r,
                            strict=True,
                        )
                    )
                    for r in conn.execute(
                        f"SELECT {cols} FROM products p "  # noqa: S608
                        "WHERE p.source || ':' || p.source_product_id IN (%s, %s)",
                        (a, b),
                    ).fetchall()
                }
                out.append({"a": info.get(a), "b": info.get(b), "score": score, "reason": reason})
        return total, out

    def group_id_of(self, source: str, source_product_id: str) -> int | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT group_id FROM products WHERE source = %s AND source_product_id = %s",
                (source, source_product_id),
            ).fetchone()
        return row[0] if row else None

    def group_offers_with_time(self, group_id: int, limit: int = 50) -> list[tuple]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT product, fetched_at, source, source_product_id FROM products "  # noqa: S608
                "WHERE group_id = %s "
                "ORDER BY price ASC NULLS LAST, source, source_product_id LIMIT %s",
                (group_id, limit),
            ).fetchall()
        return [(_with_id(p, src, sid), f) for p, f, src, sid in rows]

    def in_stock_members(self, group_ids: list[int]) -> dict[int, list[Product]]:
        """グループごとの在庫ありの出品（パレット用）。"""
        if not group_ids:
            return {}
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT group_id, product FROM products "
                "WHERE group_id = ANY(%s) AND in_stock IS TRUE",
                (list(set(group_ids)),),
            ).fetchall()
        out: dict[int, list[Product]] = {}
        for gid, product in rows:
            p = Product.model_validate(product)
            p.availability.item_in_stock = True  # 在庫は products.in_stock の列で選んでいる
            out.setdefault(gid, []).append(p)
        return out

    def group_offers(self, group_id: int, limit: int = 50) -> list[Product]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT product FROM products WHERE group_id = %s "
                "ORDER BY price ASC NULLS LAST, source_product_id LIMIT %s",
                (group_id, limit),
            ).fetchall()
        return [Product.model_validate(r[0]) for r in rows]
