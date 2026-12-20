"""商品の検索（Repository の一部）。"""

from __future__ import annotations

from datetime import datetime

from app.models.product import Product
from app.palette import palette
from app.storage.queries import (
    FEATURE_FACET_LIMIT,
    GROUP_KEY,
    PANTS_MEASURES,
    TOPS_MEASURES,
    SearchFacets,
    SearchResult,
    _Refinement,
    _refinement_checks,
    _with_id,
    product_key,
    term_brands,
    term_vocab,
)


class SearchQueries:
    """検索・絞り込みの件数・キーで読む。self.connect() は Repository が持つ。"""

    # ------------------------------------------------------------ 検索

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
                # 商品名・ブランドは検索用の列（小文字）から。まだ書かれていない行だけ JSON から読む
                "(coalesce(s_text, lower(product->>'product_name')) LIKE %s"  # noqa: S608  extra は固定の文字列
                # キャッチコピーは RAW から
                # （raw_products に source・source_product_id 列はないので、外側の商品を指す）
                " OR EXISTS (SELECT 1 FROM raw_products r WHERE r.provider = source"
                " AND r.product_id = source_product_id AND r.headline ILIKE %s)" + extra + ")"
            )
            like = "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            args += [like.lower(), like]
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
            brand_or.append("master_brand IN (SELECT name FROM brands WHERE brand_group = ANY(%s))")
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
        # 件数は並べ替えずに数える（一覧と同じ ranked から数えると、全件を窓関数で並べるぶん遅い。
        # 2026-12-21）。まとめるときはグループの最良の判定（gv）で1つと数える
        if grouped:
            counted = (
                "SELECT count(*) FILTER (WHERE gv = 0), count(*) FILTER (WHERE gv = 1), max(fa) "  # noqa: S608
                f"FROM (SELECT min(v) AS gv, max(fetched_at) AS fa FROM ({judged}) j GROUP BY gk) g"
            )
        else:
            counted = (
                "SELECT count(*) FILTER (WHERE v = 0), count(*) FILTER (WHERE v = 1), "  # noqa: S608
                f"max(fetched_at) FROM ({judged}) j"
            )
        with self.connect() as conn:
            n_match, n_unknown, latest = conn.execute(counted, base_args).fetchone()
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
            ("shop", "shop_id", "max(s_shop_name)", "", " WHERE shop_id IS NOT NULL"),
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
            # 数えるのに使う列だけを持つ（SELECT * だと商品の JSON まで抱えて遅い。2026-12-21）
            "WITH m AS MATERIALIZED (SELECT gk, master_brand, own_category_ids, s_materials, "  # noqa: S608
            "s_material_label, s_features, shop_id, s_shop_name, s_stock_sizes, s_sizes_known, "
            f"s_color_families FROM ({judged}) j WHERE v = 0) "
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
