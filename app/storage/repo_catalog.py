"""ブランド・ショップ・カテゴリの集計（Repository の一部）。"""

from __future__ import annotations

from app.storage.queries import (
    ACTIVE_SALE,
    GROUP_KEY,
    LISTED,
)


class CatalogQueries:
    """画面の一覧・選択肢に出す件数。"""

    def brand_name_rows(self) -> list[tuple[str, str]]:
        """（ブランド名, 商品名）。掲載中の商品だけ（題に書かれた読みを見つけるのに使う）。"""
        with self.connect() as conn:
            return conn.execute(
                "SELECT master_brand, product->>'product_name' FROM products "  # noqa: S608
                f"WHERE master_brand IS NOT NULL AND {LISTED}"
            ).fetchall()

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
                    "SELECT DISTINCT ON (master_brand) master_brand, s_image "
                    "FROM products WHERE master_brand IS NOT NULL AND s_image IS NOT NULL "
                    "ORDER BY master_brand, in_stock IS TRUE DESC, "
                    # 同じ時刻に取った商品が多いので、最後は ID で決める（代表画像が入れ替わらない）
                    "condition = 'new' DESC, fetched_at DESC, source, source_product_id"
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
                SELECT shop_id, mode() WITHIN GROUP (ORDER BY s_shop_name),
                       mode() WITHIN GROUP (ORDER BY s_shop_url),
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
                "SELECT c, url FROM (SELECT c, s_image url, row_number() OVER ("  # noqa: S608
                "PARTITION BY c ORDER BY in_stock IS TRUE DESC, condition = 'new' DESC, "
                "fetched_at DESC, source, source_product_id) n "
                "FROM products, unnest(own_category_ids) c "
                "WHERE s_image IS NOT NULL) x WHERE n <= %s ORDER BY c, n",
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

    def master_brand_counts(self) -> dict[str, int]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT master_brand, count(*) FROM products WHERE master_brand IS NOT NULL "
                "GROUP BY 1"
            ).fetchall()
        return dict(rows)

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
