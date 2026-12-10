"""PostgreSQL への保存・読み出し・期限切れ削除（psycopg 3、ORMなし）。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from app.models.product import Product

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
    matched_sizes: dict[str, list[str]]  # source_product_id → 実寸条件に合ったサイズ


def _refinement_checks(
    *, material: str | None, fabric: str | None, color: str | None,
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
    if color:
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
    ranges = [(f, lo, hi) for f, (lo, hi) in measures.items() if lo is not None or hi is not None]
    if not ranges:
        return checks, args, "NULL::text[]", []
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
    checks.append((match_sql, f"{nonempty} AND NOT {missing}"))
    args += range_args
    # 返すときは r.product を使う（同じ条件。引数も同じ順）
    sizes_r = sizes.replace("p.product", "r.product")
    sizes_sql = f"ARRAY(SELECT m->>'size' FROM {sizes_r} WHERE {size_ok})"  # noqa: S608
    return checks, args, sizes_sql, range_args


def _sale_columns(product: Product) -> tuple:
    s = product.sale
    return (s.kind, s.discount_rate, s.period_end) if s else (None, None, None)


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


@dataclass
class CachedSearch:
    request_id: int
    total: int
    returned: int
    first_position: int
    fetched_at: datetime
    products: list[Product]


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

    # ------------------------------------------------------------ 保存
    def save_search(
        self,
        *,
        provider: str,
        key: str,
        params: dict[str, str],
        total: int,
        returned: int,
        first_position: int,
        raw_path: str | None,
        fetched_at: datetime,
        items: list[tuple[Product, dict[str, Any]]],
    ) -> int:
        """1回の検索結果を1トランザクションで保存（商品は upsert）。"""
        with self.connect() as conn, conn.transaction():
            if raw_path:  # 同じ生JSONの再取り込みでは古い記録を置き換える
                conn.execute("DELETE FROM search_requests WHERE raw_path = %s", (raw_path,))
            request_id = conn.execute(
                """
                INSERT INTO search_requests
                    (provider, cache_key, params, total, returned, first_position,
                     raw_path, fetched_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    provider,
                    key,
                    Jsonb(params),
                    total,
                    returned,
                    first_position,
                    raw_path,
                    fetched_at,
                ),
            ).fetchone()[0]
            position = 0
            for product, raw_hit in items:
                sid = storage_id(product)
                if sid is None:
                    continue
                conn.execute(
                    """
                    INSERT INTO products
                        (source, source_product_id, brand, brand_id, shop_id, price,
                         condition, in_stock, product, raw_hit, first_seen_at, fetched_at,
                         own_category_id, own_category_ids, gender, master_brand,
                         sale_kind, discount_rate, sale_period_end)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s)
                    ON CONFLICT (source, source_product_id) DO UPDATE SET
                        brand = EXCLUDED.brand, brand_id = EXCLUDED.brand_id,
                        shop_id = EXCLUDED.shop_id, price = EXCLUDED.price,
                        condition = EXCLUDED.condition, in_stock = EXCLUDED.in_stock,
                        product = EXCLUDED.product, raw_hit = EXCLUDED.raw_hit,
                        own_category_id = EXCLUDED.own_category_id,
                        own_category_ids = EXCLUDED.own_category_ids,
                        gender = EXCLUDED.gender, master_brand = EXCLUDED.master_brand,
                        sale_kind = EXCLUDED.sale_kind, discount_rate = EXCLUDED.discount_rate,
                        sale_period_end = EXCLUDED.sale_period_end,
                        fetched_at = GREATEST(products.fetched_at, EXCLUDED.fetched_at)
                    """,
                    (
                        product.source,
                        sid,
                        product.brand,
                        product.brand_id,
                        product.shop.shop_id if product.shop else None,
                        product.price,
                        product.condition,
                        product.availability.item_in_stock,
                        Jsonb(product.model_dump(mode="json")),
                        Jsonb(raw_hit),
                        fetched_at,
                        fetched_at,
                        product.own_category.id if product.own_category else None,
                        product.own_category_ids,
                        product.gender,
                        product.master_brand,
                        *_sale_columns(product),
                    ),
                )
                position += 1
                conn.execute(
                    "INSERT INTO search_results VALUES (%s, %s, %s, %s)",
                    (request_id, position, product.source, sid),
                )
            return request_id

    # ------------------------------------------------------------ 読み出し
    def find_cached(
        self, provider: str, key: str, max_age: timedelta, now: datetime | None = None
    ) -> CachedSearch | None:
        now = now or datetime.now(UTC)
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT id, total, returned, first_position, fetched_at
                FROM search_requests
                WHERE provider = %s AND cache_key = %s AND fetched_at > %s
                ORDER BY fetched_at DESC LIMIT 1
                """,
                (provider, key, now - max_age),
            ).fetchone()
            if row is None:
                return None
            rows = conn.execute(
                """
                SELECT p.product FROM search_results r
                JOIN products p USING (source, source_product_id)
                WHERE r.request_id = %s ORDER BY r.position
                """,
                (row[0],),
            ).fetchall()
        return CachedSearch(
            request_id=row[0],
            total=row[1],
            returned=row[2],
            first_position=row[3],
            fetched_at=row[4],
            products=[Product.model_validate(r[0]) for r in rows],
        )

    def stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            req, oldest = conn.execute(
                "SELECT count(*), min(fetched_at) FROM search_requests"
            ).fetchone()
            prod = conn.execute("SELECT count(*) FROM products").fetchone()[0]
        return {"search_requests": req, "products": prod, "oldest_fetched_at": oldest}

    # ------------------------------------------------------------ 期限切れ削除
    def reclassify(
        self,
        convert: Any,
        after: str | None = None,
        batch: int = 500,
        progress: Any = None,
    ) -> int:
        """保存済みの raw_hit から product を作り直す（マスタ・抽出変更後用。APIなし）。

        convert(raw_hit: dict) -> Product。source_product_id の順に batch 件ずつコミットするので、
        収集と同時に動かしても長くロックしない。after を渡すとその ID の次から再開する。
        progress(処理済み件数, 最後のID) はバッチごとに呼ぶ。
        """
        n = 0
        last = after or ""
        while True:
            with self.connect() as conn, conn.transaction():
                rows = conn.execute(
                    "SELECT source, source_product_id, raw_hit FROM products "
                    "WHERE source_product_id > %s ORDER BY source_product_id LIMIT %s",
                    (last, batch),
                ).fetchall()
                if not rows:
                    return n
                self._reclassify_rows(conn, rows, convert)
            n += len(rows)
            last = rows[-1][1]
            if progress:
                progress(n, last)

    @staticmethod
    def _reclassify_rows(conn: Any, rows: list, convert: Any) -> None:
        for source, sid, raw_hit in rows:
            product: Product = convert(raw_hit)
            conn.execute(
                """
                UPDATE products SET product = %s, own_category_id = %s,
                    own_category_ids = %s, gender = %s, master_brand = %s,
                    sale_kind = %s, discount_rate = %s, sale_period_end = %s
                WHERE source = %s AND source_product_id = %s
                """,
                (
                    Jsonb(product.model_dump(mode="json")),
                    product.own_category.id if product.own_category else None,
                    product.own_category_ids,
                    product.gender,
                    product.master_brand,
                    *_sale_columns(product),
                    source,
                    sid,
                ),
            )

    def search_products(
        self,
        *,
        terms: list[str] | None = None,
        brand_ids: list[int] | None = None,
        brands: list[str] | None = None,
        brand_tags: list[str] | None = None,
        brand_unknown: bool = False,
        sale: str | None = None,
        sale_kinds: list[str] | None = None,
        min_discount: int | None = None,
        material: str | None = None,
        fabric: str | None = None,
        color: str | None = None,
        measures: dict[str, tuple[float | None, float | None]] | None = None,
        verdict: str = "match",
        shop_id: str | None = None,
        category: str | None = None,
        gender: str | None = None,
        condition: str | None = None,
        in_stock: bool | None = None,
        price_from: int | None = None,
        price_to: int | None = None,
        sort: str = "new",
        offset: int = 0,
        limit: int = 30,
        grouped: bool = False,
    ) -> SearchResult:
        """保存済みの商品を検索する（外部APIは呼ばない）。

        - 基本条件（キーワード・ブランド・価格など）は通常の WHERE。
        - 抽出情報の条件（素材・生地・カラー・実寸）は出品ごとに 一致 / 判定不可 / 不一致 を
          全件に対して判定する。不一致は除き、一致と判定不可は混ぜずに verdict で選んで返す。
        - 実寸の複数条件は、同じサイズの行（measurements の1要素）がすべてを満たすときだけ一致。
        - grouped=True のときは判定のあとで同じ商品をまとめる。代表は「一致の出品のうち最安」。
          グループ内に一致の出品が1件でもあれば、そのグループは一致の一覧に出る。
        """
        where, args = ["TRUE"], []
        for t in terms or []:
            where.append(
                "(product->>'product_name' ILIKE %s OR brand ILIKE %s"
                " OR master_brand ILIKE %s OR raw_hit->>'headLine' ILIKE %s)"
            )
            like = "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            args += [like, like, like, like]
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
        if category:
            where.append("own_category_ids @> ARRAY[%s]::text[]")
            args.append(category)
        if gender:
            # ユニセックスはメンズ・レディースどちらにも出す
            where.append("gender IN (%s, 'unisex')")
            args.append(gender)
        if condition:
            where.append("condition = %s")
            args.append(condition)
        if in_stock:
            where.append("in_stock IS TRUE")
        if price_from is not None:
            where.append("price >= %s")
            args.append(price_from)
        if price_to is not None:
            where.append("price <= %s")
            args.append(price_to)

        checks, v_args, sizes_sql, sizes_args = _refinement_checks(
            material=material, fabric=fabric, color=color, measures=measures or {}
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
                FROM products WHERE master_brand IS NOT NULL AND {LISTED} GROUP BY 1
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
                "SELECT DISTINCT ON (c) c, product->>'image_url' FROM products, "
                "unnest(own_category_ids) c WHERE product->>'image_url' LIKE 'https://%' "
                "ORDER BY c, in_stock IS TRUE DESC, condition = 'new' DESC, fetched_at DESC"
            ).fetchall()
        return dict(rows)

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
        cutoff = now - timedelta(days=retention_days)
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
        own_category_id, shop_id, image_url)"""
        with self.connect() as conn:
            return conn.execute(
                "SELECT source || ':' || source_product_id, brand_id, brand, "
                "product->>'product_name', product->>'model_number', product->>'jan_code', "
                "price, condition, own_category_id, shop_id, "
                "product->>'image_url', product->>'model_number_source' FROM products"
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
                "SELECT product, fetched_at, source, source_product_id FROM products "
                "WHERE group_id = %s ORDER BY price ASC NULLS LAST, source, source_product_id "
                "LIMIT %s",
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
