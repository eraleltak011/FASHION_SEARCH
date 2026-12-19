"""不要ブランドの登録・解除（Repository の一部）。"""

from __future__ import annotations

from typing import Any


class UnwantedBrands:
    """DB の brands.unwanted を画面から変える。"""

    # ------------------------------------------------------------ 不要ブランド
    # 2026-12-19 ユーザー要望: 不要ブランド（DB の brands.unwanted）をデバッグ画面から登録・解除する
    def unwanted_brand_rows(self) -> list[dict[str, Any]]:
        """不要ブランド（解除したものも含む＝ unwanted_reason がある行）。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT name, aliases, unwanted, unwanted_reason, note, origin, source, "
                "coalesce((extra->>'removed')::int, 0), updated_at FROM brands "
                "WHERE unwanted_reason IS NOT NULL ORDER BY unwanted DESC, updated_at DESC, name"
            ).fetchall()
        keys = ("name", "aliases", "unwanted", "reason", "note", "origin", "source")
        keys += ("removed", "updated_at")
        return [dict(zip(keys, r, strict=True)) for r in rows]

    def add_unwanted_brand(
        self, text: str, reason: str, note: str | None, *, actor: str = "screen"
    ) -> tuple[str, int]:
        """不要ブランドに登録し、その掲載中の商品をすぐ外す。外した件数を返す。

        - ブランド（products.master_brand）か、取得元のブランド名（products.brand。別名も見る）が
          当たる商品を products から外し、加工状態を publish=false（理由 hidden_brand）にする。
          商品データ（raw_products）は消さない。次の加工でも非掲載のまま
        - 外した商品を含むグループの件数・価格帯を数え直し、出品のなくなったグループは消す。
          外した商品を含む未確定の候補（group_candidates）は消す。判断記録は残す
        """
        from app import brand_master
        from app.masters import brand_key

        with self.connect() as conn, conn.transaction():
            # マスタの名前・別名に当たればその行に印をつける。なければ印だけの行（name_only）
            hit = brand_master.find(conn, text)
            name = hit["name"] if hit else text
            aliases = list(hit["aliases"] or []) if hit else []
            row: dict[str, Any] = {
                "name": name,
                "unwanted": True,
                "unwanted_reason": reason,
                "note": note,
            }
            if hit is None:
                row.update(origin="name_only", source=actor)
            brand_master.upsert(conn, row, actor=actor, action="unwanted")
            keys = {k for a in [name, *aliases] if (k := brand_key(a))}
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
                "UPDATE brands SET extra = extra || jsonb_build_object('removed', %s::int) "
                "WHERE name = %s",
                (len(rows), name),
            )
            brand_master.snapshot(conn, brand_master.snapshot_dir())
        brand_master.invalidate()
        return name, len(rows)

    def remove_unwanted_brand(self, name: str, *, actor: str = "screen") -> bool:
        """不要ブランドを解除する（unwanted = false で残す）。外した商品は再加工の対象に戻す。

        product_processing にブランド名はないので、理由 hidden_brand の商品をすべて再加工の
        対象にする（ほかの不要ブランドの商品は、加工でまた非掲載になる）。
        商品が画面に戻るのは次の加工（python -m collection process）のあと。
        """
        from app import brand_master

        with self.connect() as conn, conn.transaction():
            if not conn.execute(
                "SELECT 1 FROM brands WHERE name = %s AND unwanted", (name,)
            ).fetchone():
                return False
            brand_master.upsert(
                conn, {"name": name, "unwanted": False}, actor=actor, action="restore"
            )
            conn.execute(
                "UPDATE product_processing SET needs_process = true "
                "WHERE publish_reason = 'hidden_brand'"
            )
            brand_master.snapshot(conn, brand_master.snapshot_dir())
        brand_master.invalidate()
        return True
