"""PostgreSQL への保存・読み出し・期限切れ削除（psycopg 3、ORMなし）。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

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
    matched_sizes: dict[str, list[str]]  # source_product_id → 実寸条件に合ったサイズ


def _refinement_checks(
    *, material: str | None, fabric: str | None, color: str | None,
    color_families: list[str] | None = None,
    silhouettes: list[str] | None = None, silhouette_estimated: bool = True,
    origins: list[str] | None = None,
    stock_sizes: list[str] | None = None,
    measures: dict[str, tuple[float | None, float | None]],
) -> tuple[list[tuple[str, str]], list, str, list]:  # fmt: skip
    """抽出情報の条件を (一致のSQL, 判定できるかのSQL) の組にする。

    一致しない かつ 判定できる → 不一致。一致しない かつ 判定できない → 判定不可。
    戻り値の3・4番目は「条件に合ったサイズ」を返す列のSQLと引数（実寸条件がなければ NULL）。
    """
    checks: list[tuple[str, str]] = []
    args: list = []
    for value, field, status, key in (
        (material, "materials", "materials_status", "material"),
        (fabric, "fabric_structure", "fabric_structure_status", "name"),
    ):
        if value:
            checks.append(
                (
                    f"EXISTS (SELECT 1 FROM jsonb_array_elements(p.product->'{field}') x "  # noqa: S608
                    f"WHERE x->>'{key}' = %s)",
                    f"coalesce(p.product->>'{status}', 'unknown') = 'found'",
                )
            )
            args.append(value)
    vidx: list[int] = []  # 色・系統・在庫サイズ・実寸の判定（同じバリエーションでまとめ直す）
    if color:
        vidx.append(len(checks))
        checks.append(
            (
                "EXISTS (SELECT 1 FROM jsonb_array_elements_text("
                "coalesce(p.product->'colors', '[]'::jsonb) || "
                "coalesce(p.product->'color_families', '[]'::jsonb) || "
                "jsonb_build_array(coalesce(p.product->>'product_name', ''))) x "
                "WHERE position(lower(%s) in lower(x)) > 0)",
                "jsonb_array_length(coalesce(p.product->'colors', '[]'::jsonb)) > 0",
            )
        )
        args.append(color)
    if color_families:
        # 色の系統（複数はどれかに当たる）。系統が1つもない商品は判定不可
        vidx.append(len(checks))
        checks.append(
            (
                "coalesce(p.product->'color_families', '[]'::jsonb) ?| %s::text[]",
                "jsonb_array_length(coalesce(p.product->'color_families', '[]'::jsonb)) > 0",
            )
        )
        args.append(list(color_families))
    if silhouettes:
        # パンツのシルエット（複数はどれかに当たる）。シルエットのない商品は判定不可。
        # 推定を含めないときは、推定（estimated=true）のシルエットも判定不可にする
        # （不一致にはしない）
        known = "jsonb_typeof(p.product->'silhouette') = 'object'"
        if not silhouette_estimated:
            known += " AND coalesce((p.product->'silhouette'->>'estimated')::boolean, true) = false"
        checks.append((f"({known}) AND p.product->'silhouette'->>'value' = ANY(%s)", known))
        args.append(list(silhouettes))
    if origins:
        # 生産国（複数はどれかに当たる）。other は検索のチップにない国（config/origin.yaml の
        # facet でない国）。生産国が読めていない商品は判定不可
        country = "p.product->'origin'->>'country'"
        ors = []
        if named := [o for o in origins if o != OTHER]:
            ors.append(f"{country} = ANY(%s)")
            args.append(named)
        if OTHER in origins:
            ors.append(f"NOT ({country} = ANY(%s))")
            args.append([c.id for c in load_origins().facets()])
        known = (
            "coalesce(p.product->>'origin_status', 'unknown') = 'found' "
            "AND jsonb_typeof(p.product->'origin') = 'object'"
        )
        checks.append((f"({known}) AND (" + " OR ".join(ors) + ")", known))
    if stock_sizes:
        # 在庫のあるサイズ（複数はどれかに在庫があれば一致）。色×サイズの在庫が取れていて、
        # サイズの区別がある商品だけ判定できる（取れていない・サイズのない商品は判定不可。
        # 商品全体の在庫からサイズ別の在庫を推測しない）
        known = (
            "coalesce(p.product->>'variants_status', 'unknown') = 'found' "
            "AND jsonb_path_exists(p.product, '$.variants[*] ? (@.size != null)')"
            # 一覧では在庫ありなのに、保存した詳細では全サイズ在庫なし（詳細が古い）→ 判定不可
            " AND jsonb_array_length(coalesce(p.product->'stock_sizes', '[]'::jsonb)) > 0"
        )
        vidx.append(len(checks))
        checks.append(
            (
                f"({known}) AND coalesce(p.product->'stock_sizes', '[]'::jsonb) ?| %s::text[]",
                known,
            )
        )
        args.append(list(stock_sizes))
    ranges = [(f, lo, hi) for f, (lo, hi) in measures.items() if lo is not None or hi is not None]
    if not ranges:
        return _same_variant(
            checks, args, vidx, color=color, color_families=color_families,
            stock_sizes=stock_sizes, size_ok=None, range_args=[],
        ) + ("NULL::text[]", [])  # fmt: skip
    for f, _, _ in ranges:
        if f not in MEASURE_FIELDS:
            raise ValueError(f"unknown measure: {f}")
    # キーがない要素でも NULL にならないよう coalesce する（NOT(NULL) で判定がすり抜けないように）
    has_all = " AND ".join(f"coalesce(jsonb_typeof(m->'{f}'), '') = 'number'" for f, _, _ in ranges)
    in_range, range_args = [], []
    for f, lo, hi in ranges:
        if lo is not None:
            in_range.append(f"(m->>'{f}')::numeric >= %s")
            range_args.append(lo)
        if hi is not None:
            in_range.append(f"(m->>'{f}')::numeric <= %s")
            range_args.append(hi)
    size_ok = f"{has_all} AND " + " AND ".join(in_range)
    sizes = "jsonb_array_elements(coalesce(p.product->'measurements', '[]'::jsonb)) m"
    match_sql = f"EXISTS (SELECT 1 FROM {sizes} WHERE {size_ok})"  # noqa: S608
    # すべてのサイズに指定の項目がそろっていれば判定できる（1つでも欠けたら判定不可）
    missing = f"EXISTS (SELECT 1 FROM {sizes} WHERE NOT ({has_all}))"  # noqa: S608
    nonempty = "jsonb_array_length(coalesce(p.product->'measurements', '[]'::jsonb)) > 0"
    vidx.append(len(checks))
    checks.append((match_sql, f"{nonempty} AND NOT {missing}"))
    args += range_args
    checks, args = _same_variant(
        checks, args, vidx, color=color, color_families=color_families,
        stock_sizes=stock_sizes, size_ok=size_ok, range_args=range_args,
    )  # fmt: skip
    # 返すときは r.product を使う（同じ条件。引数も同じ順）
    sizes_r = sizes.replace("p.product", "r.product")
    sizes_sql = f"ARRAY(SELECT m->>'size' FROM {sizes_r} WHERE {size_ok})"  # noqa: S608
    return checks, args, sizes_sql, range_args


_VARIANTS = "jsonb_array_elements(coalesce(p.product->'variants', '[]'::jsonb)) v"
_MEASURES = "jsonb_array_elements(coalesce(p.product->'measurements', '[]'::jsonb)) m"
# 実寸のサイズ（正規化済みの size_key。古いデータは表記をそのまま大文字に）
_M_SIZE = (
    "coalesce(m->>'size_key', upper(regexp_replace(normalize(m->>'size', NFKC), '\\s', '', 'g')))"
)


def _same_variant(
    checks: list[tuple[str, str]], args: list, vidx: list[int], *, color: str | None,
    color_families: list[str] | None, stock_sizes: list[str] | None,
    size_ok: str | None, range_args: list,
) -> tuple[list[tuple[str, str]], list]:  # fmt: skip
    """色・在庫のあるサイズ・実寸の条件を「買える同じバリエーション」で満たすか。

    色×サイズの在庫が取れている商品では、条件ごとに別のサイズ・色で一致するのを防ぐ
    （「裾幅20以下」は S で、「在庫M」は M で…を一致にしない）。在庫のある（in_stock=true）
    同じバリエーションで、選んだサイズ・色に当たり、そのサイズの実寸が範囲内なら一致。
    在庫の表がない・色や実寸のサイズを在庫の表と突き合わせられない商品は、今までどおり
    条件ごとの判定（商品全体からサイズ別の在庫を推測しない）。
    """
    use_color = bool(color or color_families)
    if sum((use_color, bool(stock_sizes), size_ok is not None)) == 0:
        return checks, args
    # 突き合わせられるか（引数なしのSQL。判定できるか known にも使う）
    ok = [
        "coalesce(p.product->>'variants_status', 'unknown') = 'found'",
        "jsonb_array_length(coalesce(p.product->'stock_sizes', '[]'::jsonb)) > 0",
    ]
    if stock_sizes or size_ok is not None:
        ok.append(f"EXISTS (SELECT 1 FROM {_VARIANTS} WHERE v->>'size' IS NOT NULL)")  # noqa: S608
    if use_color:
        ok.append(f"EXISTS (SELECT 1 FROM {_VARIANTS} WHERE v->>'color' IS NOT NULL)")  # noqa: S608
    if size_ok is not None:
        # 実寸のサイズがすべて在庫の表のサイズに当たる（表記が食い違う商品は突き合わせない）
        ok.append(
            f"NOT EXISTS (SELECT 1 FROM {_MEASURES} WHERE NOT EXISTS (SELECT 1 FROM {_VARIANTS} "  # noqa: S608
            f"WHERE {_M_SIZE} IN (v->>'size', v->>'size_alias')))"
        )
    applicable = "(" + " AND ".join(ok) + ")"
    # 在庫のある同じバリエーションの条件
    cond, cargs = ["(v->>'in_stock')::boolean IS TRUE"], []
    if stock_sizes:
        cond.append("(v->>'size' = ANY(%s) OR v->>'size_alias' = ANY(%s))")
        cargs += [list(stock_sizes), list(stock_sizes)]
    if color:
        from app.colors import color_families as families_of

        cond.append(
            "(position(lower(%s) in lower(coalesce(v->>'color', ''))) > 0 "
            "OR coalesce(v->'families', '[]'::jsonb) ?| %s::text[])"
        )
        cargs += [color, families_of([color])]
    if color_families:
        cond.append("coalesce(v->'families', '[]'::jsonb) ?| %s::text[]")
        cargs.append(list(color_families))
    if size_ok is not None:
        cond.append(
            f"EXISTS (SELECT 1 FROM {_MEASURES} WHERE {size_ok} "  # noqa: S608
            f"AND {_M_SIZE} IN (v->>'size', v->>'size_alias'))"
        )
        cargs += range_args
    combined = f"EXISTS (SELECT 1 FROM {_VARIANTS} WHERE " + " AND ".join(cond) + ")"  # noqa: S608
    # 突き合わせられる商品では、色・系統・在庫サイズ・実寸の個別の判定を通し、まとめた判定
    # だけで決める（個別の判定の SQL は残すので、引数の順は変わらない）
    out = [
        (f"(({applicable}) OR ({m}))", f"(({applicable}) OR ({k}))") if i in vidx else (m, k)
        for i, (m, k) in enumerate(checks)
    ]
    out.append((f"(NOT {applicable}) OR {combined}", applicable))
    return out, [*args, *cargs]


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


class Repository:
    def __init__(self, conninfo: str) -> None:
        self._conninfo = conninfo

    def connect(self) -> psycopg.Connection:
        return psycopg.connect(self._conninfo)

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
        # 非表示ブランドは除く。保存先は各ブラウザ（localStorage）で、検索のたびに名前が届く
        where, args = ["TRUE"], []
        if exclude_brands:
            where.append("(master_brand IS NULL OR NOT (master_brand = ANY(%s)))")
            args.append(list(exclude_brands))
        for t in terms or []:
            # 素材・生地・カテゴリの名前そのものなら、読み取った情報でも当たる（OR）
            mats, fabs, cats = term_vocab(t)
            extra = ""
            if mats:
                extra += (
                    " OR EXISTS (SELECT 1 FROM jsonb_array_elements("
                    "coalesce(product->'materials', '[]')) m WHERE m->>'material' = ANY(%s))"
                )
            if fabs:
                extra += (
                    " OR EXISTS (SELECT 1 FROM jsonb_array_elements("
                    "coalesce(product->'fabric_structure', '[]')) f WHERE f->>'name' = ANY(%s))"
                )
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
            # 取得元（yahoo / colorme）。どれかに当たる商品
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

        checks, v_args, sizes_sql, sizes_args = _refinement_checks(
            material=material,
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
        if checks:
            no_any = " OR ".join(f"(({known}) AND NOT ({match}))" for match, known in checks)
            all_match = " AND ".join(f"({match})" for match, _ in checks)
            v_sql = f"CASE WHEN {no_any} THEN 2 WHEN {all_match} THEN 0 ELSE 1 END"
            v_args = [*v_args, *v_args]  # 各条件の一致SQLを no_any と all_match で2回使う
        else:
            v_sql, v_args = "0", []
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
        cond = " AND ".join(where)
        judged = (
            f"SELECT *, {GROUP_KEY} AS gk FROM (SELECT p.*, {v_sql} AS v FROM products p "  # noqa: S608
            f"WHERE {cond}) x WHERE v < 2"
        )
        # グループの判定（gv）は出品の最良。出品数・価格帯は gv と同じ判定の出品だけで数える
        # （一致のグループに、判定不可の出品の価格や件数を混ぜない）
        graded = f"SELECT j.*, min(v) OVER (PARTITION BY gk) AS gv FROM ({judged}) j"  # noqa: S608
        ranked = (
            "SELECT product, price, fetched_at, first_seen_at, source, source_product_id, "  # noqa: S608
            "group_id, discount_rate, sale_kind, sale_period_end, v, gk, gv, "
            "row_number() OVER (PARTITION BY gk ORDER BY v, price ASC NULLS LAST, "
            "fetched_at DESC, source, source_product_id) AS rn, "
            "count(*) FILTER (WHERE v = gv) OVER (PARTITION BY gk) AS offers, "
            "min(price) FILTER (WHERE v = gv) OVER (PARTITION BY gk) AS minp, "
            "max(price) FILTER (WHERE v = gv) OVER (PARTITION BY gk) AS maxp "
            f"FROM ({graded}) j"
        )
        base_args = [*v_args, *args]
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
                f"r.minp, r.maxp, g.shop_count, {sizes_sql}, g.offer_count "
                f"FROM ({ranked}) r LEFT JOIN product_groups g ON g.id = r.group_id "
                f"WHERE {pick} ORDER BY {order} OFFSET %s LIMIT %s",
                [*sizes_args, *base_args, target, offset, limit],
            ).fetchall()
        # キーは「取得元:ID」（product_key）
        info = {
            product_key(src, sid): {
                "group_id": gid,
                "offers": n,  # 条件に合う（代表と同じ判定の）出品数
                "total_offers": total_n,  # グループ全体の出品数（条件によらない）
                "min_price": lo,  # 条件に合う出品の価格帯
                "max_price": hi,
                "shops": shops,
            }
            for _, src, sid, gid, n, lo, hi, shops, _, total_n in rows
            if gid is not None
        }
        matched = {product_key(r[1], r[2]): r[8] for r in rows if r[8] is not None}
        return SearchResult(
            total=n_match if verdict == "match" else n_unknown,
            products=[_with_id(r[0], r[1], r[2]) for r in rows],
            latest=latest,
            groups=info,
            counts={"match": n_match, "unknown": n_unknown},
            matched_sizes=matched,
        )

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

    def category_covers(self) -> dict[str, str]:
        """独自カテゴリ（最上位）ごとの代表画像（新品・在庫ありの最新）。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT ON (c) c, product->>'image_url' FROM products, "  # noqa: S608
                "unnest(own_category_ids) c WHERE product->>'image_url' LIKE 'https://%' "
                "ORDER BY c, in_stock IS TRUE DESC, condition = 'new' DESC, "
                "fetched_at DESC"
            ).fetchall()
        return dict(rows)

    def stock_size_counts(self, tops: list[str]) -> dict[str, list[tuple[str, int]]]:
        """在庫のあるサイズの件数（掲載中の商品）。

        {最上位カテゴリ: [(サイズ, 件数)]}（件数の多い順）。"" は全体。
        """
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT c, s, count(*) FROM products, "  # noqa: S608
                "jsonb_array_elements_text(coalesce(product->'stock_sizes', '[]'::jsonb)) s, "
                "unnest(array_append(own_category_ids, '')) c "
                f"WHERE {LISTED} AND product->>'variants_status' = 'found' "
                "AND (c = '' OR c = ANY(%s)) GROUP BY 1, 2 ORDER BY 1, 3 DESC",
                (tops,),
            ).fetchall()
        out: dict[str, list[tuple[str, int]]] = {}
        for c, size, n in rows:
            out.setdefault(c, []).append((size, n))
        return out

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

    def category_counts(self) -> dict[str, int]:
        with self.connect() as conn, conn.transaction():
            rows = conn.execute(
                f"SELECT c, count(DISTINCT {GROUP_KEY}) FROM products, "  # noqa: S608
                f"unnest(own_category_ids) c WHERE {LISTED} GROUP BY c"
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

    def group_offers(self, group_id: int, limit: int = 50) -> list[Product]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT product FROM products WHERE group_id = %s "
                "ORDER BY price ASC NULLS LAST, source_product_id LIMIT %s",
                (group_id, limit),
            ).fetchall()
        return [Product.model_validate(r[0]) for r in rows]
