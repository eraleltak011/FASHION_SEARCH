"""収集基盤の DB 操作（RAW・加工状態・収集の進捗・判断）。接続は app の Repository と共有する。

テーブルは app/storage/schema.sql（raw_products / product_processing / product_overrides /
collection_runs / collection_tasks / collection_meta）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from app.storage import search_index
from app.storage.repository import Repository

RAW_COLUMNS = (
    "external_shop_id",
    "external_product_code",
    "brand_id",
    "brand_name",
    "name",
    "description",
    "headline",
    "jan_code",
    "genre_id",
    "genre_name",
    "condition",
    "price",
    "in_stock",
    "price_label",
    "url",
    "image_url",
    "raw_json",
    "content_hash",
    "market_hash",
    "fetched_at",
)
JSON_COLUMNS = {"price_label", "raw_json"}


@dataclass
class RawRow:
    provider: str
    product_id: str
    external_shop_id: str
    raw_json: dict[str, Any]
    content_hash: str
    market_hash: str
    first_seen_at: datetime
    last_seen_at: datetime
    fetched_at: datetime


def detail_text(caption: str | None, sp: str | None, additional: str | None) -> str | None:
    """商品詳細のうち加工に使う文章（SpAdditional は Caption と違うときだけ足す）。"""
    parts: list[str] = []
    for t in (caption, sp, additional):
        if t and t.strip() and all(t.strip() != x for x in parts):
            parts.append(t.strip())
    return "<br>".join(parts) or None


def with_details(hit: dict[str, Any], text: str | None) -> dict[str, Any]:
    """RAW の hit の説明文に商品詳細の文章を足す（詳細がなければ hit のまま＝ハッシュも同じ）。"""
    if not text:
        return hit
    desc = hit.get("description") or ""
    return {**hit, "description": f"{desc}<br>{text}" if desc else text}


def _now() -> datetime:
    return datetime.now(UTC)


class CollectionRepository:
    def __init__(self, repo: Repository) -> None:
        self.repo = repo

    def connect(self):
        return self.repo.connect()

    # ------------------------------------------------------------ RAW
    def raw_states(self, provider: str, ids: list[str]) -> dict[str, dict[str, Any]]:
        """既存の RAW と加工状態。

        {product_id: {content_hash, market_hash, fetched_at, processed_hash}}
        """
        if not ids:
            return {}
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT k.id, r.content_hash, r.market_hash, r.fetched_at, s.input_hash
                FROM unnest(%s::text[]) AS k(id)
                LEFT JOIN raw_products r ON r.provider = %s AND r.product_id = k.id
                LEFT JOIN product_processing s
                    ON s.source = %s AND s.source_product_id = k.id
                """,
                (ids, provider, provider),
            ).fetchall()
        return {
            i: {"content_hash": c, "market_hash": m, "fetched_at": f, "processed_hash": s}
            for i, c, m, f, s in rows
            if c is not None or s is not None
        }

    def upsert_raw(self, provider: str, rows: list[dict[str, Any]], *, conn: Any = None) -> None:
        """商品ごとに1行。

        古い取得（fetched_at が今より前）では内容を上書きせず、確認日時だけ広げる。
        conn を渡すと、そのトランザクションの中で書く（移行で RAW と記録を一緒に確定するため）。
        """
        if not rows:
            return
        cols = ", ".join(RAW_COLUMNS)
        marks = ", ".join(["%s"] * (len(RAW_COLUMNS) + 4))
        newer = "EXCLUDED.fetched_at >= raw_products.fetched_at"
        sets = ", ".join(
            f"{c} = CASE WHEN {newer} THEN EXCLUDED.{c} ELSE raw_products.{c} END"
            for c in RAW_COLUMNS
        )
        sql = f"""
            INSERT INTO raw_products (provider, product_id, {cols}, first_seen_at, last_seen_at)
            VALUES ({marks})
            ON CONFLICT (provider, product_id) DO UPDATE SET {sets},
                first_seen_at = LEAST(raw_products.first_seen_at, EXCLUDED.first_seen_at),
                last_seen_at = GREATEST(raw_products.last_seen_at, EXCLUDED.last_seen_at)
        """  # noqa: S608
        params = [
            (
                provider,
                r["product_id"],
                *(Jsonb(r[c]) if c in JSON_COLUMNS else r[c] for c in RAW_COLUMNS),
                r.get("first_seen_at") or r["fetched_at"],
                r.get("last_seen_at") or r["fetched_at"],
            )
            for r in rows
        ]
        if conn is not None:
            with conn.cursor() as cur:
                cur.executemany(sql, params)
            return
        with self.connect() as c, c.transaction(), c.cursor() as cur:
            cur.executemany(sql, params)

    # ------------------------------------------------------------ 在庫切れ（一覧に出なかった商品）
    def in_stock_rows(self, provider: str, shop_id: str) -> list[tuple[str, list[int], datetime]]:
        """店の在庫ありの RAW: [(product_id, [カテゴリID（自身・親）], last_seen_at)]。"""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT product_id, genre_id,
                       ARRAY(SELECT (e->>'id')::int
                             FROM jsonb_array_elements(
                                 CASE WHEN jsonb_typeof(raw_json->'parentGenreCategories') = 'array'
                                      THEN raw_json->'parentGenreCategories' ELSE '[]' END) e
                             WHERE (e->>'id') ~ '^[0-9]+$'),
                       last_seen_at
                FROM raw_products
                WHERE provider = %s AND external_shop_id = %s AND in_stock IS TRUE
                """,
                (provider, shop_id),
            ).fetchall()
        return [(pid, ([g] if g is not None else []) + list(parents), seen)
                for pid, g, parents, seen in rows]  # fmt: skip

    def mark_out_of_stock(
        self,
        provider: str,
        product_ids: list[str],
        seen_before: datetime,
        at: datetime,
        *,
        reason: str = "not_listed_in_stock",
    ) -> int:
        """一覧に出なかった商品を在庫切れにする（raw_json の inStock も変え、価格・在庫の同期で
        products に反映する）。理由と日時は raw_json._stock_update に残す。
        今回の実行で一覧に出た商品（last_seen_at >= seen_before）は変えない。"""
        from collection.processors.common import market_hash

        if not product_ids:
            return 0
        note = {"in_stock": False, "reason": reason, "at": at.isoformat()}
        n = 0
        with self.connect() as conn, conn.transaction():
            rows = conn.execute(
                "SELECT product_id, raw_json FROM raw_products WHERE provider = %s "
                "AND product_id = ANY(%s) AND in_stock IS TRUE AND last_seen_at < %s",
                (provider, product_ids, seen_before),
            ).fetchall()
            for pid, raw in rows:
                hit = {**(raw or {}), "inStock": False, "_stock_update": note}
                conn.execute(
                    # 在庫切れの判定は at の時点の情報なので、取得日時も進める（products の
                    # 取得日時のほうが新しいと、価格・在庫の同期で古い情報として拒否されるため）
                    "UPDATE raw_products SET in_stock = FALSE, raw_json = %s, market_hash = %s, "
                    "fetched_at = GREATEST(fetched_at, %s) "
                    "WHERE provider = %s AND product_id = %s",
                    (Jsonb(hit), market_hash(hit), at, provider, pid),
                )
                n += 1
        return n

    # ------------------------------------------------------------ 加工
    def rows_to_process(
        self,
        version: str,
        *,
        after: tuple[str, str] = ("", ""),
        limit: int = 500,
        force: bool = False,
        keys: list[tuple[str, str]] | None = None,
    ) -> list[RawRow]:
        """加工が必要な RAW。

        加工状態がない / 入力が変わった / ルールが変わった / 再処理の指示がある /
        掲載するはずなのに products にない。
        """
        cond = (
            "TRUE"
            if force
            else """(s.source IS NULL OR s.input_hash <> r.content_hash
                    OR s.rules_version <> %(v)s OR s.needs_process
                    OR (s.publish AND NOT EXISTS (SELECT 1 FROM products p
                        WHERE p.source = r.provider AND p.source_product_id = r.product_id)))"""
        )
        key_filter = ""
        args: dict[str, Any] = {"v": version, "ap": after[0], "ai": after[1], "limit": limit}
        if keys is not None:
            key_filter = (
                "AND (r.provider, r.product_id) IN "
                "(SELECT * FROM unnest(%(kp)s::text[], %(ki)s::text[]))"
            )
            args["kp"] = [k[0] for k in keys]
            args["ki"] = [k[1] for k in keys]
        sql = f"""
            SELECT r.provider, r.product_id, r.external_shop_id, r.raw_json, r.content_hash,
                   r.market_hash, r.first_seen_at, r.last_seen_at, r.fetched_at
            FROM raw_products r
            LEFT JOIN product_processing s
                ON s.source = r.provider AND s.source_product_id = r.product_id
            WHERE (r.provider, r.product_id) > (%(ap)s, %(ai)s) AND {cond} {key_filter}
            ORDER BY r.provider, r.product_id LIMIT %(limit)s
        """  # noqa: S608
        with self.connect() as conn:
            return [RawRow(*row) for row in conn.execute(sql, args).fetchall()]

    def count_to_process(self, version: str) -> int:
        with self.connect() as conn:
            (n,) = conn.execute(
                """
                SELECT count(*) FROM raw_products r
                LEFT JOIN product_processing s
                    ON s.source = r.provider AND s.source_product_id = r.product_id
                WHERE s.source IS NULL OR s.input_hash <> r.content_hash
                    OR s.rules_version <> %s OR s.needs_process
                    OR s.market_hash IS DISTINCT FROM r.market_hash
                """,
                (version,),
            ).fetchone()
        return n

    def rows_market_changed(
        self, version: str, limit: int = 500, after: tuple[str, str] = ("", "")
    ) -> list[tuple]:
        """加工の入力は同じで、価格・在庫・セール・URL・画像だけ変わった商品（after より後）。"""
        with self.connect() as conn:
            return conn.execute(
                """
                SELECT r.provider, r.product_id, r.raw_json, r.market_hash, r.fetched_at,
                       p.product
                FROM raw_products r
                JOIN product_processing s
                    ON s.source = r.provider AND s.source_product_id = r.product_id
                LEFT JOIN products p
                    ON p.source = r.provider AND p.source_product_id = r.product_id
                WHERE s.input_hash = r.content_hash AND s.rules_version = %s
                  AND NOT s.needs_process AND s.market_hash IS DISTINCT FROM r.market_hash
                  AND (r.provider, r.product_id) > (%s, %s)
                ORDER BY r.provider, r.product_id LIMIT %s
                """,
                (version, *after, limit),
            ).fetchall()

    def overrides_for(self, keys: list[tuple[str, str]]) -> dict[tuple[str, str], dict]:
        """{(source, id): {unit: override}}"""
        if not keys:
            return {}
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT o.source, o.source_product_id, o.unit, o.input_hash, o.status, o.value,
                       o.evidence, o.decided_by
                FROM product_overrides o
                JOIN unnest(%s::text[], %s::text[]) AS k(s, i)
                    ON o.source = k.s AND o.source_product_id = k.i
                """,
                ([k[0] for k in keys], [k[1] for k in keys]),
            ).fetchall()
        out: dict[tuple[str, str], dict] = {}
        for s, i, unit, h, status, value, ev, by in rows:
            out.setdefault((s, i), {})[unit] = {
                "input_hash": h,
                "status": status,
                "value": value,
                "evidence": ev,
                "decided_by": by,
            }
        return out

    def save_processed(self, items: list[dict[str, Any]]) -> int:
        """加工結果を1トランザクションで保存。item: {raw, product(dict)|None, state}

        products.raw_hit（旧データ）には触らない。空にするのは migrate clear-raw-hit だけ。
        products のほうが新しい（取得日時が後）ときは products を書き換えず、加工の状態も
        「済み」にしない（needs_process のまま。次の加工でもう一度確かめる）。
        戻り値: そうして書き換えなかった件数。
        """
        stale = 0
        with self.connect() as conn, conn.transaction():
            for it in items:
                raw: RawRow = it["raw"]
                st = it["state"]
                p = it.get("product")
                rejected = False
                reason = str(st.get("publish_reason") or "")
                if p is None and not st.get("publish", True) and not reason.startswith("failed:"):
                    # 掲載しないと決まった商品（ルールの変更で服以外になった等）は画面から外す。
                    # 加工結果なので RAW から作り直せる
                    conn.execute(
                        "DELETE FROM products WHERE source = %s AND source_product_id = %s",
                        (raw.provider, raw.product_id),
                    )
                if p is not None:
                    cur = conn.execute(
                        """
                        INSERT INTO products
                            (source, source_product_id, brand, brand_id, shop_id, price,
                             condition, in_stock, product, raw_hit, first_seen_at, fetched_at,
                             own_category_id, own_category_ids, gender, master_brand,
                             sale_kind, discount_rate, sale_period_end)
                        VALUES (%(source)s, %(id)s, %(brand)s, %(brand_id)s, %(shop_id)s,
                                %(price)s, %(condition)s, %(in_stock)s, %(product)s, NULL,
                                %(first_seen)s, %(fetched)s, %(cat)s, %(cats)s, %(gender)s,
                                %(master_brand)s, %(sale_kind)s, %(discount)s, %(sale_end)s)
                        ON CONFLICT (source, source_product_id) DO UPDATE SET
                            brand = EXCLUDED.brand, brand_id = EXCLUDED.brand_id,
                            shop_id = EXCLUDED.shop_id, price = EXCLUDED.price,
                            condition = EXCLUDED.condition, in_stock = EXCLUDED.in_stock,
                            product = EXCLUDED.product,
                            fetched_at = EXCLUDED.fetched_at,
                            own_category_id = EXCLUDED.own_category_id,
                            own_category_ids = EXCLUDED.own_category_ids,
                            gender = EXCLUDED.gender, master_brand = EXCLUDED.master_brand,
                            sale_kind = EXCLUDED.sale_kind,
                            discount_rate = EXCLUDED.discount_rate,
                            sale_period_end = EXCLUDED.sale_period_end
                        WHERE products.fetched_at <= EXCLUDED.fetched_at
                        RETURNING 1
                        """,
                        {**p, "product": Jsonb(p["product"])},
                    )
                    if cur.fetchone():  # 書き換えたときだけ検索用の列・行も書き直す
                        search_index.write(conn, raw.provider, raw.product_id, p["product"])
                    else:
                        rejected = True
                        stale += 1
                conn.execute(
                    """
                    INSERT INTO product_processing
                        (source, source_product_id, input_hash, market_hash, rules_version,
                         units, publish, publish_reason, needs_process, last_seen_at,
                         processed_at, shop_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), %s)
                    ON CONFLICT (source, source_product_id) DO UPDATE SET
                        shop_id = EXCLUDED.shop_id,
                        input_hash = EXCLUDED.input_hash, market_hash = EXCLUDED.market_hash,
                        rules_version = EXCLUDED.rules_version, units = EXCLUDED.units,
                        publish = EXCLUDED.publish, publish_reason = EXCLUDED.publish_reason,
                        needs_process = EXCLUDED.needs_process,
                        last_seen_at = GREATEST(product_processing.last_seen_at,
                                                EXCLUDED.last_seen_at),
                        processed_at = EXCLUDED.processed_at
                    """,
                    (
                        raw.provider,
                        raw.product_id,
                        raw.content_hash,
                        raw.market_hash,
                        st["rules_version"],
                        Jsonb(st["units"]),
                        st["publish"],
                        st["publish_reason"],
                        st["needs_process"] or rejected,
                        raw.last_seen_at,
                        raw.external_shop_id,
                    ),
                )
        return stale

    def reindex_search(self, batch: int = 500) -> int:
        """全商品の検索用の列・行を products.product から書き直す（検索用の列を足した・
        作り方を変えたとき）。加工はしない。"""
        done, last = 0, ("", "")
        while True:
            with self.connect() as conn, conn.transaction():
                rows = conn.execute(
                    "SELECT source, source_product_id, product FROM products "
                    "WHERE (source, source_product_id) > (%s, %s) "
                    "ORDER BY source, source_product_id LIMIT %s",
                    (*last, batch),
                ).fetchall()
                for source, pid, product in rows:
                    search_index.write(conn, source, pid, product)
            if not rows:
                return done
            done += len(rows)
            last = (rows[-1][0], rows[-1][1])

    def save_market(self, items: list[dict[str, Any]]) -> int:
        """価格・在庫・セール・URL・画像だけを同期する（意味の判定はしない）。

        products のほうが新しい（取得日時が後）ときは書き換えず、market_hash も進めない
        （同期済みにしない。次の同期でもう一度確かめる）。戻り値: そうして書き換えなかった件数。
        """
        stale = 0
        with self.connect() as conn, conn.transaction():
            for it in items:
                if it.get("product") is not None:
                    cur = conn.execute(
                        """
                        UPDATE products SET product = %(product)s, price = %(price)s,
                            in_stock = %(in_stock)s, sale_kind = %(sale_kind)s,
                            discount_rate = %(discount)s, sale_period_end = %(sale_end)s,
                            fetched_at = %(fetched)s
                        WHERE source = %(source)s AND source_product_id = %(id)s
                          AND fetched_at <= %(fetched)s
                        RETURNING 1
                        """,
                        {**it, "product": Jsonb(it["product"])},
                    )
                    if cur.fetchone():
                        search_index.write(conn, it["source"], it["id"], it["product"])
                    else:
                        stale += 1
                        continue
                conn.execute(
                    "UPDATE product_processing SET market_hash = %s "
                    "WHERE source = %s AND source_product_id = %s",
                    (it["market_hash"], it["source"], it["id"]),
                )
        return stale

    def touch_seen(self) -> dict[str, int]:
        """再取得で確認できた商品の確認日時だけを進める（加工はしない）。"""
        with self.connect() as conn, conn.transaction():
            s = conn.execute(
                """
                UPDATE product_processing s SET last_seen_at = r.last_seen_at
                FROM raw_products r
                WHERE s.source = r.provider AND s.source_product_id = r.product_id
                  AND r.last_seen_at > s.last_seen_at
                """
            ).rowcount
            p = conn.execute(
                """
                UPDATE products p SET fetched_at = r.last_seen_at
                FROM raw_products r, product_processing s
                WHERE p.source = r.provider AND p.source_product_id = r.product_id
                  AND s.source = r.provider AND s.source_product_id = r.product_id
                  AND s.input_hash = r.content_hash
                  AND s.market_hash IS NOT DISTINCT FROM r.market_hash
                  AND r.last_seen_at > p.fetched_at
                """
            ).rowcount
        return {"processing": s, "products": p}

    # ------------------------------------------------------------ 判断（人・LLM）
    def unit_state(self, source: str, pid: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT units, input_hash FROM product_processing "
                "WHERE source = %s AND source_product_id = %s",
                (source, pid),
            ).fetchone()
        return {"units": row[0], "input_hash": row[1]} if row else None

    def save_override(
        self,
        source: str,
        pid: str,
        unit: str,
        input_hash: str,
        status: str,
        value: Any,
        evidence: str | None,
        by: str,
        note: str | None,
    ) -> None:
        with self.connect() as conn, conn.transaction():
            conn.execute(
                """
                INSERT INTO product_overrides (source, source_product_id, unit, input_hash,
                    status, value, evidence, decided_by, note, decided_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (source, source_product_id, unit) DO UPDATE SET
                    input_hash = EXCLUDED.input_hash, status = EXCLUDED.status,
                    value = EXCLUDED.value, evidence = EXCLUDED.evidence,
                    decided_by = EXCLUDED.decided_by, note = EXCLUDED.note,
                    decided_at = EXCLUDED.decided_at
                """,
                (source, pid, unit, input_hash, status, Jsonb(value), evidence, by, note),
            )
            conn.execute(
                "UPDATE product_processing SET needs_process = true "
                "WHERE source = %s AND source_product_id = %s",
                (source, pid),
            )

    def override(self, source: str, pid: str, unit: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT input_hash, status, value, decided_by FROM product_overrides "
                "WHERE source = %s AND source_product_id = %s AND unit = %s",
                (source, pid, unit),
            ).fetchone()
        if row is None:
            return None
        return {"input_hash": row[0], "status": row[1], "value": row[2], "decided_by": row[3]}

    # ------------------------------------------------------------ 商品詳細（itemLookup）
    def detail_targets(
        self, categories: list[str], limit: int, refetch_days: float
    ) -> tuple[int, list[tuple[str, str, str]]]:
        """商品詳細を取る商品: (件数, [(provider, product_id, itemcode)])。

        - 掲載中・在庫ありで、実寸が取れていない（found・not_applicable 以外）、詳細がまだない商品
          （売り切れは画面に出さないので取らない。2026-12-11）
        - 詳細を取ってから refetch_days たった商品（0 なら取り直さない。
          2026-12-11 ユーザー判断で既定 0）
        categories が空なら全カテゴリ。
        """
        cond = """
            FROM products p
            JOIN raw_products r ON r.provider = p.source AND r.product_id = p.source_product_id
            LEFT JOIN item_details d ON d.provider = r.provider AND d.product_id = r.product_id
            WHERE r.provider = 'yahoo'  -- 商品詳細 API は Yahoo! の商品だけ
              AND (cardinality(%(cats)s::text[]) = 0 OR p.own_category_ids && %(cats)s::text[])
              AND p.in_stock IS TRUE
              AND ((d.product_id IS NULL
                    AND coalesce(p.product->>'measurements_status', '')
                        NOT IN ('found', 'not_applicable'))
                   OR (%(secs)s > 0 AND d.fetched_at < now() - make_interval(secs => %(secs)s)))
        """
        args = {"cats": list(categories), "secs": refetch_days * 86400, "limit": limit}
        with self.connect() as conn:
            (total,) = conn.execute(f"SELECT count(*) {cond}", args).fetchone()  # noqa: S608
            rows = conn.execute(
                f"SELECT r.provider, r.product_id, r.external_product_code {cond} "  # noqa: S608
                "ORDER BY d.fetched_at NULLS FIRST, r.provider, r.product_id LIMIT %(limit)s",
                args,
            ).fetchall()
        return total, [tuple(r) for r in rows]

    def save_details(self, rows: list[dict[str, Any]], fetched_at: datetime) -> list[tuple]:
        """詳細とサイズ別在庫を保存する。文章が新しい・変わった商品を返す（加工し直す対象）。"""
        changed = []
        with self.connect() as conn, conn.transaction():
            for r in rows:
                key = (r["provider"], r["product_id"])
                prev = conn.execute(
                    "SELECT detail_hash FROM item_details WHERE provider = %s AND product_id = %s",
                    key,
                ).fetchone()
                h = r.get("detail_hash")
                conn.execute(
                    """
                    INSERT INTO item_details (provider, product_id, status, caption, sp_additional,
                        additional, abstract, raw_json, detail_hash, fetched_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (provider, product_id) DO UPDATE SET status = EXCLUDED.status,
                        caption = EXCLUDED.caption, sp_additional = EXCLUDED.sp_additional,
                        additional = EXCLUDED.additional, abstract = EXCLUDED.abstract,
                        raw_json = EXCLUDED.raw_json, detail_hash = EXCLUDED.detail_hash,
                        fetched_at = EXCLUDED.fetched_at
                    """,
                    (
                        *key,
                        r["status"],
                        r.get("caption"),
                        r.get("sp_additional"),
                        r.get("additional"),
                        r.get("abstract"),
                        Jsonb(r["raw_json"]) if r.get("raw_json") is not None else None,
                        h,
                        fetched_at,
                    ),
                )
                conn.execute(
                    "DELETE FROM product_sizes WHERE provider = %s AND product_id = %s", key
                )
                for z in r.get("sizes") or []:
                    conn.execute(
                        """
                        INSERT INTO product_sizes (provider, product_id, sub_code, position,
                            size_label, options, availability, quantity, fetched_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (provider, product_id, sub_code) DO NOTHING
                        """,
                        (
                            *key,
                            z["sub_code"],
                            z["position"],
                            z["size_label"],
                            Jsonb(z["options"]),
                            z["availability"],
                            z["quantity"],
                            fetched_at,
                        ),
                    )
                if (prev[0] if prev else None) != h:
                    changed.append(key)
            if changed:
                conn.execute(
                    "UPDATE product_processing s SET needs_process = true "
                    "FROM unnest(%s::text[], %s::text[]) k(src, sid) "
                    "WHERE s.source = k.src AND s.source_product_id = k.sid",
                    ([k[0] for k in changed], [k[1] for k in changed]),
                )
        return changed

    def detail_texts(self, provider: str, ids: list[str]) -> dict[str, str]:
        """{product_id: 加工に足す文章}（商品詳細があるものだけ）。"""
        if not ids:
            return {}
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT product_id, caption, sp_additional, additional FROM item_details "
                "WHERE provider = %s AND product_id = ANY(%s) AND status = 'found'",
                (provider, ids),
            ).fetchall()
        return {pid: t for pid, *parts in rows if (t := detail_text(*parts))}

    def detail_inventories(self, provider: str, ids: list[str]) -> dict[str, tuple[Any, datetime]]:
        """{product_id: (商品詳細の Inventories, 詳細の取得日時)}（商品詳細があるものだけ）。"""
        if not ids:
            return {}
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT product_id, raw_json->'Inventories', fetched_at FROM item_details "
                "WHERE provider = %s AND product_id = ANY(%s) AND status = 'found'",
                (provider, ids),
            ).fetchall()
        return {pid: (inv, at) for pid, inv, at in rows}

    def raw_json(self, source: str, pid: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT raw_json FROM raw_products WHERE provider = %s AND product_id = %s",
                (source, pid),
            ).fetchone()
        return row[0] if row else None

    def measurement_counts(self, keys: list[tuple[str, str]]) -> dict[str, int]:
        """商品の実寸の状態（processed / review / unknown …）ごとの件数。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT s.units -> 'measurements' ->> 'status', count(*) FROM product_processing s "
                "JOIN unnest(%s::text[], %s::text[]) k(src, sid) "
                "ON s.source = k.src AND s.source_product_id = k.sid GROUP BY 1",
                ([k[0] for k in keys], [k[1] for k in keys]),
            ).fetchall()
        return {st or "none": n for st, n in rows}

    def unit_hit(self, source: str, pid: str) -> dict[str, Any] | None:
        """加工・判断に使う hit（RAW に商品詳細の文章を足したもの）。"""
        hit = self.raw_json(source, pid)
        if hit is None:
            return None
        return with_details(hit, self.detail_texts(source, [pid]).get(pid))

    def group_decision(self, a: str, b: str) -> tuple[str, str] | None:
        """(decision, decided_by)。a < b に並べ替えて引く。"""
        a, b = (a, b) if a < b else (b, a)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT decision, decided_by FROM group_decisions WHERE a_key = %s AND b_key = %s",
                (a, b),
            ).fetchone()
        return (row[0], row[1]) if row else None

    def grouping_info(self, keys: list[str]) -> dict[str, dict[str, Any]]:
        """重複まとめの判断に使う値（候補の一覧と同じ項目）。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT source || ':' || source_product_id, brand, product->>'product_name', "
                "product->>'model_number', price, shop_id FROM products "
                "WHERE source || ':' || source_product_id = ANY(%s)",
                (keys,),
            ).fetchall()
        cols = ("key", "brand", "name", "model", "price", "shop")
        return {r[0]: dict(zip(cols, r, strict=True)) for r in rows}

    def review_rows(self, units: tuple[str, ...], limit: int, offset: int = 0) -> tuple[int, list]:
        """追加の判断が必要（status=review）な加工単位と、判断に使う RAW。"""
        with self.connect() as conn:
            base = """
                FROM product_processing s
                JOIN raw_products r ON r.provider = s.source AND r.product_id = s.source_product_id
                LEFT JOIN item_details d ON d.provider = r.provider
                    AND d.product_id = r.product_id AND d.status = 'found'
                CROSS JOIN unnest(%s::text[]) AS u(unit)
                WHERE s.units -> u.unit ->> 'status' = 'review' AND s.publish
            """
            (total,) = conn.execute(f"SELECT count(*) {base}", (list(units),)).fetchone()  # noqa: S608
            rows = conn.execute(
                "SELECT s.source, s.source_product_id, u.unit, "
                f"s.units -> u.unit ->> 'input_hash', "  # noqa: S608
                f"r.raw_json, r.external_shop_id, d.caption, d.sp_additional, d.additional "
                f"{base} "
                "ORDER BY u.unit, s.source, s.source_product_id OFFSET %s LIMIT %s",
                (list(units), offset, limit),
            ).fetchall()
        # (source, pid, unit, input_hash, 商品詳細の文章を足した hit, shop)
        return total, [
            (src, pid, unit, h, with_details(hit, detail_text(cap, sp, add)), shop)
            for src, pid, unit, h, hit, shop, cap, sp, add in rows
        ]

    def unit_counts(self) -> dict[str, dict[str, int]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT u.key, u.value ->> 'status', count(*)
                FROM product_processing s, jsonb_each(s.units) u
                WHERE s.publish GROUP BY 1, 2
                """
            ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for unit, status, n in rows:
            out.setdefault(unit, {})[status] = n
        return out

    def unit_summary(self) -> dict[str, Any]:
        """加工単位の状態を、単位・状態・理由・店舗ごとに数える（掲載する商品だけ）。"""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT u.key, u.value ->> 'status', coalesce(u.value ->> 'reason', '-'),
                       coalesce(s.shop_id, '-'), count(*)
                FROM product_processing s, jsonb_each(s.units) u
                WHERE s.publish GROUP BY 1, 2, 3, 4
                """
            ).fetchall()
        by_reason: dict[str, dict[str, dict[str, int]]] = {}
        review_by_shop: dict[str, dict[str, int]] = {}
        for unit, status, reason, shop, n in rows:
            r = by_reason.setdefault(unit, {}).setdefault(status, {})
            r[reason] = r.get(reason, 0) + n
            if status == "review":
                d = review_by_shop.setdefault(shop, {})
                d[unit] = d.get(unit, 0) + n
        return {"by_reason": by_reason, "review_by_shop": review_by_shop}

    # ------------------------------------------------------------ 収集の実行と進捗
    def start_run(self, shops: list[str]) -> int:
        with self.connect() as conn, conn.transaction():
            (rid,) = conn.execute(
                "INSERT INTO collection_runs (status, shops, started_at) "
                "VALUES ('running', %s, now()) RETURNING id",
                (shops,),
            ).fetchone()
        return rid

    def reopen_run(self, run_id: int) -> None:
        with self.connect() as conn, conn.transaction():
            conn.execute(
                "UPDATE collection_runs SET status = 'running', finished_at = NULL, error = NULL "
                "WHERE id = %s",
                (run_id,),
            )

    def finish_run(
        self, run_id: int, status: str, stats: dict, requests: int, error: str | None = None
    ) -> None:
        with self.connect() as conn, conn.transaction():
            conn.execute(
                "UPDATE collection_runs SET status = %s, stats = %s, error = %s, "
                "request_count = request_count + %s, finished_at = now() WHERE id = %s",
                (status, Jsonb(stats), error, requests, run_id),
            )

    def run(self, run_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id, status, shops, request_count, stats, error, started_at, finished_at "
                "FROM collection_runs WHERE id = %s",
                (run_id,),
            ).fetchone()
        keys = ("id", "status", "shops", "request_count", "stats", "error", "started", "finished")
        return dict(zip(keys, row, strict=True)) if row else None

    def latest_run(self, statuses: tuple[str, ...] | None = None) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id FROM collection_runs WHERE %s::text[] IS NULL OR status = ANY(%s) "
                "ORDER BY id DESC LIMIT 1",
                (list(statuses) if statuses else None, list(statuses) if statuses else None),
            ).fetchone()
        return self.run(row[0]) if row else None

    def add_task(
        self, run_id: int, shop: str, key: str, partition: dict, parent_id: int | None
    ) -> int | None:
        with self.connect() as conn, conn.transaction():
            row = conn.execute(
                """
                INSERT INTO collection_tasks (run_id, shop_id, partition_key, partition,
                    parent_id, status, updated_at)
                VALUES (%s, %s, %s, %s, %s, 'pending', now())
                ON CONFLICT (run_id, shop_id, partition_key) DO NOTHING RETURNING id
                """,
                (run_id, shop, key, Jsonb(partition), parent_id),
            ).fetchone()
        return row[0] if row else None

    def tasks(self, run_id: int, shop: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, partition_key, partition, parent_id, status, total, next_start, "
                "pages, items, error FROM collection_tasks WHERE run_id = %s AND shop_id = %s "
                "ORDER BY id",
                (run_id, shop),
            ).fetchall()
        keys = ("id", "key", "partition", "parent_id", "status", "total", "next_start", "pages")
        return [dict(zip((*keys, "items", "error"), r, strict=True)) for r in rows]

    def update_task(self, task_id: int, **fields: Any) -> None:
        allowed = {"status", "total", "next_start", "pages", "items", "error"}
        if not fields or set(fields) - allowed:
            raise ValueError(f"unknown task fields: {set(fields) - allowed}")
        sets = ", ".join(f"{k} = %({k})s" for k in fields)
        with self.connect() as conn, conn.transaction():
            conn.execute(
                f"UPDATE collection_tasks SET {sets}, updated_at = now() WHERE id = %(id)s",  # noqa: S608
                {**fields, "id": task_id},
            )

    # ------------------------------------------------------------ メタ情報
    def meta(self, key: str) -> Any:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value FROM collection_meta WHERE key = %s", (key,)
            ).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: Any) -> None:
        with self.connect() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO collection_meta (key, value, updated_at) VALUES (%s, %s, now()) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
                (key, Jsonb(value)),
            )

    # ------------------------------------------------------------ 状況
    def counts(self) -> dict[str, Any]:
        with self.connect() as conn:
            (raw, raw_shops) = conn.execute(
                "SELECT count(*), count(DISTINCT external_shop_id) FROM raw_products"
            ).fetchone()
            (proc, published, needs) = conn.execute(
                "SELECT count(*), count(*) FILTER (WHERE publish), "
                "count(*) FILTER (WHERE needs_process) FROM product_processing"
            ).fetchone()
            (products,) = conn.execute("SELECT count(*) FROM products").fetchone()
            (unpublished_listed,) = conn.execute(
                "SELECT count(*) FROM products p JOIN product_processing s "
                "ON s.source = p.source AND s.source_product_id = p.source_product_id "
                "WHERE NOT s.publish"
            ).fetchone()
            sizes = dict(
                conn.execute(
                    "SELECT relname, pg_total_relation_size(oid) FROM pg_class WHERE relname = "
                    "ANY(ARRAY['raw_products', 'products', 'product_processing'])"
                ).fetchall()
            )
        return {
            "raw_products": raw,
            "raw_shops": raw_shops,
            "processed": proc,
            "published": published,
            "needs_process": needs,
            "products": products,
            "unpublished_but_listed": unpublished_listed,
            "bytes": sizes,
        }
