"""重複まとめ（Repository の一部）。"""

from __future__ import annotations

from datetime import UTC, datetime

from app.models.product import Product
from app.storage.queries import (
    _with_id,
)


class GroupStore:
    """グループ・判断・候補の読み書き。"""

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
