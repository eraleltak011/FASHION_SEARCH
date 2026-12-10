"""旧データ（products.raw_hit）から収集基盤への移行。段階ごとに分け、どこで止まっても再実行できる。

  0. バックアップ        scripts/backup_db.sh（pg_dump。data/backups、7日で削除）
  1. snapshot --name before   移行前の状態を記録（商品ごとの項目のハッシュと、代表的な検索の結果）
  2. copy                raw_hit → raw_products（RAW にない商品だけ。取得日時はそのまま）
  3. verify-copy         商品ID・内容ハッシュ・価格在庫のハッシュ・取得日時を照合
  4. baseline            照合済みの商品の加工状態を初期登録。今のルールで作り直した結果と保存済みの
                         加工結果が同じなら「現行」、違えば「要再加工（stale）」として区別する
  5. process / group     要再加工の商品だけを加工し直す（現行の商品は加工しない）
  6. verify              移行前（before）と今を比べる。意図しない差分があれば 7 を拒否する
  7. clear-raw-hit       照合済みで、照合後に変わっていない raw_hit だけを空にする
                         （明示的な別コマンド）

raw_hit を空にするのは 7 だけ。copy・照合・process では消さない。
保持期限: RAW の last_seen_at は products.fetched_at のまま（延ばさない）。期限を過ぎた raw_hit は
通常の保持期限の削除（Repository.purge）で消える（移行の段階とは別）。
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app.storage.repository import KEEP_FOREVER, Repository
from collection.config import CollectionConfig, stable_hash
from collection.processors.common import Processor, product_columns, raw_row_from_hit
from collection.repository import CollectionRepository, RawRow

logger = logging.getLogger(__name__)
BATCH = 500
EXAMPLES = 10
LAST_WRITE = "data:last_write"
VERIFY_META = "migration:verify"
SNAPSHOT_META = "migration:snapshot:"

# 代表的な画面の検索（移行前後で結果を比べる）
QUERIES: dict[str, dict[str, Any]] = {
    "new": {"sort": "new"},
    "price_asc": {"sort": "+price"},
    "grouped": {"grouped": True},
    "q_jacket": {"terms": ["ジャケット"]},
    "q_pants": {"terms": ["パンツ"]},
    "q_shirt": {"terms": ["シャツ"]},
    "cotton": {"material": "cotton"},
    "sale": {"sale": "price"},
    "length_60_75": {"measures": {"length_cm": (60.0, 75.0)}},
}
SEARCH_LIMIT = 30

# products の列（加工結果）。比較で使う
COMPARED_COLUMNS = (
    "brand",
    "brand_id",
    "shop_id",
    "price",
    "condition",
    "in_stock",
    "own_category_id",
    "own_category_ids",
    "gender",
    "master_brand",
    "sale_kind",
    "discount_rate",
    "sale_period_end",
)
_COLUMN_KEYS = {
    "own_category_id": "cat",
    "own_category_ids": "cats",
    "discount_rate": "discount",
    "sale_period_end": "sale_end",
}


class MigrationError(ValueError):
    """前の段階が終わっていない・検証に通っていない等で、その段階を実行できない。"""


def _now() -> datetime:
    return datetime.now(UTC)


def mark_write(db: CollectionRepository, at: datetime | None = None) -> None:
    """加工済みデータを書き換えた日時（verify はこれより後でないと clear-raw-hit を許さない）。"""
    db.set_meta(LAST_WRITE, (at or _now()).isoformat())


# ---------------------------------------------------------------------------
# 状況・ゲート
# ---------------------------------------------------------------------------
def pending(repo: Repository) -> dict[str, int]:
    """移行が終わっていない件数。"""
    with repo.connect() as conn:
        (uncopied,) = conn.execute(
            """
            SELECT count(*) FROM products p
            WHERE p.raw_hit IS NOT NULL AND NOT EXISTS (SELECT 1 FROM legacy_migration m
                WHERE m.source = p.source AND m.source_product_id = p.source_product_id)
            """
        ).fetchone()
        (unverified, unbaselined) = conn.execute(
            """
            SELECT count(*) FILTER (WHERE m.copy_status = 'copied' AND m.verify_status IS NULL),
                   count(*) FILTER (WHERE m.baseline_at IS NULL)
            FROM legacy_migration m
            JOIN products p ON p.source = m.source AND p.source_product_id = m.source_product_id
            """
        ).fetchone()
    return {"uncopied": uncopied, "unverified": unverified, "unbaselined": unbaselined}


def gate_message(repo: Repository) -> str | None:
    """新しい収集・加工を始めてよいか。旧データの移行が途中なら理由を返す。

    旧方式の加工結果と新方式の加工が混ざらないように、baseline が終わるまで
    collect / process を止める。
    """
    p = pending(repo)
    if not any(p.values()):
        return None
    return (
        f"旧データ（products.raw_hit）の移行が途中です {p}。"
        "python -m collection migrate status で次の段階を確認してください"
    )


def status(repo: Repository, db: CollectionRepository) -> dict[str, Any]:
    with repo.connect() as conn:
        (legacy,) = conn.execute(
            "SELECT count(*) FROM products WHERE raw_hit IS NOT NULL"
        ).fetchone()
        rows = conn.execute(
            """
            SELECT copy_status, coalesce(verify_status, '-'),
                   coalesce(split_part(baseline_status, ':', 1), '-'),
                   cleared_at IS NOT NULL, count(*)
            FROM legacy_migration GROUP BY 1, 2, 3, 4
            """
        ).fetchall()
        stale = conn.execute(
            """
            SELECT f, count(*) FROM legacy_migration,
                   unnest(string_to_array(split_part(baseline_status, ':', 2), ',')) AS f
            WHERE baseline_status LIKE 'stale:%' GROUP BY 1 ORDER BY 2 DESC
            """
        ).fetchall()
    copy, verify, baseline = Counter(), Counter(), Counter()
    cleared = 0
    for c, v, b, cl, n in rows:
        copy[c] += n
        verify[v] += n
        baseline[b] += n
        cleared += n if cl else 0
    snapshots = {
        name: (db.meta(SNAPSHOT_META + name) or {}).get("at") for name in ("before", "after")
    }
    p = pending(repo)
    return {
        "products_with_raw_hit": legacy,
        "pending": p,
        "copy": dict(copy),
        "verify_copy": dict(verify),
        "baseline": dict(baseline),
        "stale_fields": dict(stale),
        "cleared": cleared,
        "snapshots": snapshots,
        "verify": db.meta(VERIFY_META),
        "last_write": db.meta(LAST_WRITE),
        "next": _next_step(p, snapshots, db),
    }


def _next_step(p: dict[str, int], snapshots: dict[str, Any], db: CollectionRepository) -> str:
    if p["uncopied"] and not snapshots.get("before"):
        return "バックアップ（scripts/backup_db.sh）→ migrate snapshot --name before"
    if p["uncopied"]:
        return "migrate copy --apply"
    if p["unverified"]:
        return "migrate verify-copy --apply"
    if p["unbaselined"]:
        return "migrate baseline --apply"
    v = db.meta(VERIFY_META) or {}
    last = db.meta(LAST_WRITE)
    if not v or (last and v.get("at", "") < last):
        return "process → group → migrate verify"
    if not v.get("ok"):
        return "migrate verify の unintended を調べる（clear-raw-hit はできない）"
    return "migrate clear-raw-hit（dry-run で件数を確認してから --apply）"


# ---------------------------------------------------------------------------
# 2. copy
# ---------------------------------------------------------------------------
def copy(
    repo: Repository,
    db: CollectionRepository,
    *,
    apply: bool = False,
    limit: int | None = None,
    batch: int = BATCH,
) -> dict[str, Any]:
    """raw_hit を raw_products へコピーする（RAW にまだない商品だけ。元の raw_hit は消さない）。

    1バッチ（RAW の行と移行の記録）を1トランザクションで書く。途中で止まっても、再実行すると
    記録のない商品から続ける。RAW に既に同じ商品がある（新しい収集で取得済み）ときは上書きしない。
    """
    stats: Counter = Counter()
    last = ("", "")
    done = 0
    now = _now()
    while limit is None or done < limit:
        size = batch if limit is None else min(batch, limit - done)
        with repo.connect() as conn:
            rows = conn.execute(
                """
                SELECT p.source, p.source_product_id, p.raw_hit, p.first_seen_at, p.fetched_at,
                       md5(p.raw_hit::text),
                       EXISTS (SELECT 1 FROM raw_products r
                           WHERE r.provider = p.source AND r.product_id = p.source_product_id)
                FROM products p
                WHERE p.raw_hit IS NOT NULL AND (p.source, p.source_product_id) > (%s, %s)
                  AND NOT EXISTS (SELECT 1 FROM legacy_migration m
                      WHERE m.source = p.source AND m.source_product_id = p.source_product_id)
                ORDER BY p.source, p.source_product_id LIMIT %s
                """,
                (*last, size),
            ).fetchall()
        if not rows:
            break
        last = (rows[-1][0], rows[-1][1])
        done += len(rows)
        raw_rows: dict[str, list[dict[str, Any]]] = {}
        records = []
        for source, sid, hit, first_seen, fetched, h, in_raw in rows:
            try:
                row = raw_row_from_hit(hit, fetched)
            except ValidationError:
                row = None
            if row is None or row["product_id"] != sid:
                status_ = "invalid"  # 商品コード・店舗IDがない、または ID の作り方が違う
            elif in_raw:
                status_ = (
                    "superseded"  # 新しい収集で RAW に入っている（古い raw_hit で上書きしない）
                )
            else:
                status_ = "copied"
                row["first_seen_at"] = first_seen
                row["last_seen_at"] = fetched  # 保持期限を延ばさない
                raw_rows.setdefault(source, []).append(row)
            stats[status_] += 1
            records.append((source, sid, fetched, h, status_, now))
        if apply:
            with repo.connect() as conn, conn.transaction():
                for source, rs in raw_rows.items():
                    db.upsert_raw(source, rs, conn=conn)
                with conn.cursor() as cur:
                    cur.executemany(
                        """
                        INSERT INTO legacy_migration (source, source_product_id,
                            legacy_fetched_at, raw_hit_hash, copy_status, copied_at)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (source, source_product_id) DO NOTHING
                        """,
                        records,
                    )
    if apply and done:
        mark_write(db)
    return {"mode": "apply" if apply else "dry-run", "checked": done, **stats}


# ---------------------------------------------------------------------------
# 3. verify-copy
# ---------------------------------------------------------------------------
def verify_copy(
    repo: Repository,
    db: CollectionRepository,
    *,
    apply: bool = False,
    recheck: bool = False,
    batch: int = BATCH,
) -> dict[str, Any]:
    """コピーした RAW と元の raw_hit を照合する。

    照合する項目: 商品ID・内容ハッシュ・価格在庫のハッシュ・取得日時。

    照合結果は raw_hit の md5 と RAW の content_hash と一緒に記録する。
    照合の後にどちらかが変わったら、
    clear-raw-hit はその商品を空にしない。
    """
    stats: Counter = Counter()
    examples: list[dict[str, Any]] = []
    last = ("", "")
    cond = "TRUE" if recheck else "m.verify_status IS NULL"
    while True:
        with repo.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT m.source, m.source_product_id, p.raw_hit, md5(p.raw_hit::text),
                       m.raw_hit_hash, p.fetched_at, m.legacy_fetched_at,
                       r.product_id, r.content_hash, r.market_hash, r.fetched_at,
                       r.external_shop_id, r.external_product_code
                FROM legacy_migration m
                JOIN products p ON p.source = m.source AND p.source_product_id = m.source_product_id
                LEFT JOIN raw_products r
                    ON r.provider = m.source AND r.product_id = m.source_product_id
                WHERE m.copy_status = 'copied' AND p.raw_hit IS NOT NULL AND {cond}
                  AND (m.source, m.source_product_id) > (%s, %s)
                ORDER BY m.source, m.source_product_id LIMIT %s
                """,  # noqa: S608
                (*last, batch),
            ).fetchall()
        if not rows:
            break
        last = (rows[-1][0], rows[-1][1])
        results = []
        for (
            source,
            sid,
            hit,
            hit_md5,
            copied_md5,
            _p_fetched,
            legacy_fetched,
            r_id,
            r_content,
            r_market,
            r_fetched,
            r_shop,
            r_code,
        ) in rows:
            bad = []
            try:
                expected = raw_row_from_hit(hit, legacy_fetched)
            except ValidationError:
                expected = None
            if r_id is None:
                bad.append("raw_missing")
            elif expected is None:
                bad.append("invalid")
            else:
                if hit_md5 != copied_md5:
                    bad.append("raw_hit_changed")
                if r_id != sid or (r_shop, r_code) != (
                    expected["external_shop_id"],
                    expected["external_product_code"],
                ):
                    bad.append("id")
                if r_content != expected["content_hash"]:
                    bad.append("content_hash")
                if r_market != expected["market_hash"]:
                    bad.append("market_hash")
                if r_fetched != legacy_fetched:
                    bad.append("fetched_at")
            status_ = "verified" if not bad else "mismatch:" + ",".join(bad)
            stats["verified" if not bad else "mismatch"] += 1
            for b in bad:
                stats[f"mismatch_{b}"] += 1
            if bad and len(examples) < EXAMPLES:
                examples.append({"id": sid, "fields": bad})
            results.append((status_, r_content if not bad else None, source, sid))
        if apply:
            with repo.connect() as conn, conn.transaction(), conn.cursor() as cur:
                cur.executemany(
                    """
                    UPDATE legacy_migration SET verify_status = %s, verified_hash = %s,
                        verified_at = now()
                    WHERE source = %s AND source_product_id = %s
                    """,
                    results,
                )
    return {"mode": "apply" if apply else "dry-run", **stats, "examples": examples}


# ---------------------------------------------------------------------------
# 4. baseline
# ---------------------------------------------------------------------------
def _norm(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.astimezone(UTC).isoformat()
    if isinstance(v, str) and len(v) >= 19 and v[4] == "-" and v[10] == "T":
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(UTC).isoformat()
        except ValueError:
            return v
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_norm(x) for x in v]
    return v


def diff_fields(stored: dict[str, Any], built: dict[str, Any]) -> list[str]:
    """保存済みの加工結果と、今のルールで作り直した結果の違う項目。"""
    out = []
    sp, bp = _norm(stored["product"]), _norm(built["product"])
    for k in sorted(set(sp) | set(bp)):
        if sp.get(k) != bp.get(k):
            out.append(k)
    for col in COMPARED_COLUMNS:
        key = _COLUMN_KEYS.get(col, col)
        if _norm(stored[col]) != _norm(built[key]) and f"col:{col}" not in out:
            out.append(f"col:{col}")
    return out


def baseline(
    repo: Repository,
    db: CollectionRepository,
    cfg: CollectionConfig,
    *,
    apply: bool = False,
    processor: Processor | None = None,
    batch: int = BATCH,
) -> dict[str, Any]:
    """照合済みの商品の加工状態を初期登録する（products は書き換えない）。

    今のルールで RAW から作り直した結果が保存済みの加工結果と同じなら、
    現行の加工済み（rules_version =
    今のバージョン）として登録する（process で加工し直さない）。違えば rules_version = "legacy" の
    「要再加工（stale）」として登録し、違う項目を記録する（process がその商品だけ加工し直す）。
    照合に通らなかった商品は skipped（加工状態を作らない。
    RAW があれば process が通常どおり加工する）。
    """
    proc = processor or Processor(db, cfg)
    stats: Counter = Counter()
    fields: Counter = Counter()
    examples: list[dict[str, Any]] = []
    last = ("", "")
    while True:
        with repo.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT m.source, m.source_product_id, m.copy_status, m.verify_status,
                       p.product, {", ".join("p." + c for c in COMPARED_COLUMNS)},
                       r.external_shop_id, r.raw_json, r.content_hash, r.market_hash,
                       r.first_seen_at, r.last_seen_at, r.fetched_at,
                       EXISTS (SELECT 1 FROM product_processing s WHERE s.source = m.source
                           AND s.source_product_id = m.source_product_id)
                FROM legacy_migration m
                JOIN products p ON p.source = m.source AND p.source_product_id = m.source_product_id
                LEFT JOIN raw_products r
                    ON r.provider = m.source AND r.product_id = m.source_product_id
                WHERE m.baseline_at IS NULL AND (m.source, m.source_product_id) > (%s, %s)
                ORDER BY m.source, m.source_product_id LIMIT %s
                """,  # noqa: S608
                (*last, batch),
            ).fetchall()
        if not rows:
            break
        last = (rows[-1][0], rows[-1][1])
        marks, states = [], []
        for row in rows:
            source, sid, copy_status, verify_status, product = row[:5]
            stored = dict(zip(COMPARED_COLUMNS, row[5 : 5 + len(COMPARED_COLUMNS)], strict=True))
            stored["product"] = product
            shop, hit, chash, mhash, first, seen, fetched, has_state = row[
                5 + len(COMPARED_COLUMNS) :
            ]
            if has_state:
                result = "skipped:already_processed"  # 新しい加工が既にある（触らない）
            elif copy_status != "copied":
                result = f"skipped:{copy_status}"
            elif verify_status != "verified" or hit is None:
                result = "skipped:not_verified"
            else:
                raw = RawRow(source, sid, shop, hit, chash, mhash, first, seen, fetched)
                try:
                    p, units, _ = proc.build(raw, {})
                    publish, reason = proc.publish(hit)
                except Exception as e:  # noqa: BLE001  1件の失敗で全体を止めない
                    result = f"stale:build_failed_{type(e).__name__}"
                    p, units, publish, reason = None, {}, False, None
                    diff = ["build_failed"]
                else:
                    built = product_columns(p, raw)
                    diff = diff_fields(stored, built)
                    if not publish:
                        diff.append(f"unpublished_{reason}")
                    result = "current" if not diff else "stale:" + ",".join(diff)
                if result == "current":
                    version, state_units = proc.version, units
                else:
                    version = "legacy"
                    state_units = {
                        u: {"status": "pending", "source": "legacy", "reason": "stale"}
                        for u in ("brand", "category", "measurements", "materials")
                    }
                    for f in diff:
                        fields[f] += 1
                    if len(examples) < EXAMPLES:
                        examples.append({"id": sid, "fields": diff[:8]})
                states.append(
                    (
                        source,
                        sid,
                        chash,
                        mhash,
                        version,
                        Jsonb(state_units),
                        True,
                        None,
                        False,
                        seen,
                        shop,
                    )
                )
            stats[result.split(":")[0]] += 1
            if result.startswith("skipped"):
                stats[result] += 1
            marks.append((result, source, sid))
        if apply:
            with repo.connect() as conn, conn.transaction(), conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO product_processing
                        (source, source_product_id, input_hash, market_hash, rules_version,
                         units, publish, publish_reason, needs_process, last_seen_at,
                         processed_at, shop_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), %s)
                    ON CONFLICT (source, source_product_id) DO NOTHING
                    """,
                    states,
                )
                cur.executemany(
                    "UPDATE legacy_migration SET baseline_status = %s, baseline_at = now() "
                    "WHERE source = %s AND source_product_id = %s",
                    marks,
                )
    if apply and stats:
        mark_write(db)
    return {
        "mode": "apply" if apply else "dry-run",
        **stats,
        "stale_fields": dict(fields.most_common()),
        "examples": examples,
        "rules_version": proc.version,
    }


# ---------------------------------------------------------------------------
# 1・6. snapshot / verify
# ---------------------------------------------------------------------------
_SNAPSHOT_SQL = """
SELECT p.source, p.source_product_id,
       p.fetched_at, p.first_seen_at,
       md5(concat_ws('|', p.price, p.in_stock, p.sale_kind, p.discount_rate)),
       md5(concat_ws('|', p.brand, p.brand_id, p.master_brand)),
       md5(concat_ws('|', p.own_category_id, p.own_category_ids::text, p.gender)),
       md5(coalesce(p.product -> 'materials', 'null'::jsonb)::text
           || coalesce(p.product ->> 'materials_status', '')),
       md5(coalesce(p.product -> 'measurements', 'null'::jsonb)::text
           || coalesce(p.product ->> 'measurements_status', '')),
       g.group_key,
       CASE WHEN r.content_hash IS NOT NULL THEN 'r:' || r.content_hash
            WHEN p.raw_hit IS NOT NULL THEN 'l:' || md5(p.raw_hit::text) END,
       p.product ->> 'materials_status', p.product ->> 'measurements_status'
FROM products p
LEFT JOIN product_groups g ON g.id = p.group_id
LEFT JOIN raw_products r ON r.provider = p.source AND r.product_id = p.source_product_id
"""
FIELD_NAMES = (
    "f",
    "fs",
    "market",
    "brand",
    "category",
    "materials",
    "measurements",
    "group",
    "raw",
)


def collect_fields(repo: Repository) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    with repo.connect() as conn, conn.cursor(name="migration_snapshot") as cur:
        cur.itersize = 2000
        cur.execute(_SNAPSHOT_SQL)
        for row in cur:
            key = f"{row[0]}:{row[1]}"
            vals = list(row[2:11])
            vals[0] = _norm(vals[0])
            vals[1] = _norm(vals[1])
            d = dict(zip(FIELD_NAMES, vals, strict=True))
            d["mats"], d["meas"] = row[11], row[12]
            out[key] = d
    return out


def _searches(repo: Repository) -> dict[str, dict[str, Any]]:
    res = {}
    for name, q in QUERIES.items():
        r = repo.search_products(**q, limit=SEARCH_LIMIT)
        res[name] = {
            "total": r.total,
            "keys": [f"{p.source}:{p.source_product_id}" for p in r.products],
        }
    return res


def summary(repo: Repository, db: CollectionRepository, fields: dict[str, dict]) -> dict:
    from collection.review import review_status

    with repo.connect() as conn:
        (raw_n,) = conn.execute("SELECT count(*) FROM raw_products").fetchone()
        (legacy_n,) = conn.execute(
            "SELECT count(*) FROM products WHERE raw_hit IS NOT NULL"
        ).fetchone()
    groups: dict[str, int] = Counter(d["group"] for d in fields.values() if d["group"])
    return {
        "products": len(fields),
        "ids_hash": stable_hash(sorted(fields), n=32),
        "raw_products": raw_n,
        "products_with_raw_hit": legacy_n,
        "raw_hash": stable_hash(sorted(f"{k}={d['raw']}" for k, d in fields.items()), n=32),
        "groups": len(groups),
        "grouped_products": sum(n for n in groups.values() if n > 1),
        "materials_found": sum(d["mats"] == "found" for d in fields.values()),
        "measurements_found": sum(d["meas"] == "found" for d in fields.values()),
        "review_pending": review_status(repo, db)["pending"],
        "searches": _searches(repo),
    }


def snapshot(repo: Repository, db: CollectionRepository, name: str) -> dict[str, Any]:
    """今の状態を記録する（商品ごとの項目のハッシュ・取得日時と、全体の集計・代表的な検索結果）。"""
    if name not in ("before", "after"):
        raise MigrationError("name は before / after")
    fields = collect_fields(repo)
    now = _now()
    with repo.connect() as conn, conn.transaction():
        conn.execute("DELETE FROM migration_snapshots WHERE name = %s", (name,))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO migration_snapshots (name, source, source_product_id, fields, "
                "created_at) VALUES (%s, %s, %s, %s, %s)",
                [(name, *k.split(":", 1), Jsonb(d), now) for k, d in fields.items()],
            )
    s = summary(repo, db, fields)
    db.set_meta(SNAPSHOT_META + name, {"at": now.isoformat(), "summary": s})
    return {"name": name, "at": now.isoformat(), **{k: v for k, v in s.items() if k != "searches"}}


def _load_snapshot(repo: Repository, name: str) -> dict[str, dict[str, Any]]:
    with repo.connect() as conn:
        rows = conn.execute(
            "SELECT source, source_product_id, fields FROM migration_snapshots WHERE name = %s",
            (name,),
        ).fetchall()
    return {f"{s}:{i}": f for s, i, f in rows}


def _legacy_info(repo: Repository) -> dict[str, tuple]:
    with repo.connect() as conn:
        rows = conn.execute(
            "SELECT source, source_product_id, raw_hit_hash, verify_status, verified_hash, "
            "baseline_status FROM legacy_migration"
        ).fetchall()
    return {f"{r[0]}:{r[1]}": r[2:] for r in rows}


def _ts(v: str | None) -> datetime:
    return datetime.fromisoformat(v) if v else datetime.min.replace(tzinfo=UTC)


def compare(
    before: dict[str, dict[str, Any]],
    after: dict[str, dict[str, Any]],
    legacy: dict[str, tuple],
    *,
    before_at: datetime,
    expire_before: datetime,
) -> dict[str, Any]:
    """移行前（before）と今（after）の差分を、意図したもの（allowed）と意図しないもの（unintended）に分ける。

    意図した差分:
    - raw: 旧 raw_hit（l:<md5>）→ RAW（r:<hash>）で、照合済み（md5・content_hash が記録と一致）
    - 期限切れで消えた商品（保持期限の削除）
    - 新しい収集で再取得された商品（取得日時が進んだ）の価格・在庫・内容
    - baseline で「要再加工」とした商品の加工結果（ブランド・カテゴリ・素材・実寸）
    - まだグループのなかった商品が初めてまとめられた（前回のまとめの後に集めた商品）
    - 上の商品と同じグループ（前後どちらか）にいる商品のグループの変化
    """
    allowed: Counter = Counter()
    unintended: Counter = Counter()
    examples: dict[str, list[str]] = {}

    def bad(kind: str, key: str) -> None:
        unintended[kind] += 1
        ex = examples.setdefault(kind, [])
        if len(ex) < EXAMPLES:
            ex.append(key)

    changed: set[str] = set()
    group_diff: list[str] = []
    for key, b in before.items():
        a = after.get(key)
        if a is None:
            if _ts(b["f"]) < expire_before:
                allowed["expired"] += 1
                changed.add(key)
            else:
                bad("missing", key)
            continue
        lg = legacy.get(key)
        refetched = _ts(a["f"]) > _ts(b["f"])
        stale = bool(lg and (lg[3] or "").startswith("stale"))
        if a["raw"] != b["raw"]:
            if (
                b["raw"]
                and b["raw"].startswith("l:")
                and lg
                and lg[0] == b["raw"][2:]
                and lg[1] == "verified"
                and a["raw"] == f"r:{lg[2]}"
            ):
                allowed["raw_copied_verified"] += 1
            elif refetched:
                allowed["raw_refetched"] += 1
                changed.add(key)
            else:
                bad("raw", key)
        for f in ("f", "market"):
            if a[f] != b[f]:
                if refetched:
                    allowed[f"{f}_refetched"] += 1
                    changed.add(key)
                else:
                    bad(f, key)
        for f in ("brand", "category", "materials", "measurements"):
            if a[f] != b[f]:
                if stale or refetched:
                    allowed[f"{f}_reprocessed"] += 1
                    changed.add(key)
                else:
                    bad(f, key)
        if a["group"] != b["group"]:
            if b["group"] is None:
                # 前回のまとめの後に集めた、まだグループのなかった商品が初めてまとめられた
                allowed["group_first_assigned"] += 1
                changed.add(key)
            else:
                group_diff.append(key)
    for key in after.keys() - before.keys():
        a = after[key]
        if _ts(a["fs"]) >= before_at:
            allowed["added_after_snapshot"] += 1
            changed.add(key)
        else:
            bad("added", key)
    # グループ: 前後どちらかのグループに、意図して変わった商品がいれば許す
    members_b: dict[str, set[str]] = {}
    members_a: dict[str, set[str]] = {}
    for k, d in before.items():
        members_b.setdefault(d["group"] or f"none:{k}", set()).add(k)
    for k, d in after.items():
        members_a.setdefault(d["group"] or f"none:{k}", set()).add(k)
    for key in group_diff:
        gb = members_b.get(before[key]["group"] or f"none:{key}", {key})
        ga = members_a.get(after[key]["group"] or f"none:{key}", {key})
        if (gb | ga) & changed or key in changed:
            allowed["group_regrouped"] += 1
        else:
            bad("group", key)
    return {
        "allowed": dict(allowed),
        "unintended": dict(unintended),
        "examples": examples,
        "changed_keys": changed,
    }


def verify(
    repo: Repository, db: CollectionRepository, *, retention_days: int, against: str = "before"
) -> dict[str, Any]:
    """移行前の snapshot と今を比べ、結果を記録する。

    意図しない差分があれば clear-raw-hit を拒否する。
    """
    meta = db.meta(SNAPSHOT_META + against)
    if not meta:
        raise MigrationError(
            f"snapshot {against} がありません（migrate snapshot --name {against}）"
        )
    now = _now()  # 比べ始めた時刻（これより後の書き込みがあれば clear-raw-hit は拒否される）
    before_at = datetime.fromisoformat(meta["at"])
    before = _load_snapshot(repo, against)
    after = collect_fields(repo)
    res = compare(
        before,
        after,
        _legacy_info(repo),
        before_at=before_at,
        expire_before=now - timedelta(days=retention_days) if retention_days > 0 else KEEP_FOREVER,
    )
    changed = res.pop("changed_keys")
    s_before = meta["summary"]
    s_after = summary(repo, db, after)
    # 代表的な検索: 結果の違いが、意図して変わった・消えた・増えた商品で説明できるなら許す
    search_diff = {}
    for name, b in s_before.get("searches", {}).items():
        a = s_after["searches"].get(name, {"total": None, "keys": []})
        same = a == b
        unexplained = sorted((set(a["keys"]) ^ set(b["keys"])) - changed)
        search_diff[name] = {
            "same": same,
            "total": [b["total"], a["total"]],
            "unexplained": unexplained[:EXAMPLES],
        }
        if unexplained:
            res["unintended"]["search_" + name] = len(unexplained)
        elif not same and not changed:
            res["unintended"]["search_order_" + name] = 1  # 変わった商品がないのに順番・件数が違う
    ok = not res["unintended"]
    keys = ("products", "raw_products", "products_with_raw_hit", "groups", "grouped_products")
    totals = {
        k: [s_before.get(k), s_after.get(k)]
        for k in (*keys, "materials_found", "measurements_found", "ids_hash", "raw_hash")
    }
    result = {
        "ok": ok,
        "at": now.isoformat(),
        "against": against,
        "totals": totals,
        "review_pending": [s_before.get("review_pending"), s_after.get("review_pending")],
        **res,
        "searches": search_diff,
    }
    db.set_meta(
        VERIFY_META,
        {"ok": ok, "at": now.isoformat(), "unintended": res["unintended"]},
    )
    return result


# ---------------------------------------------------------------------------
# 7. clear-raw-hit
# ---------------------------------------------------------------------------
_CLEARABLE = """
    FROM legacy_migration m
    JOIN products p ON p.source = m.source AND p.source_product_id = m.source_product_id
    JOIN raw_products r ON r.provider = m.source AND r.product_id = m.source_product_id
    WHERE p.raw_hit IS NOT NULL AND m.copy_status = 'copied' AND m.verify_status = 'verified'
      AND m.baseline_at IS NOT NULL AND md5(p.raw_hit::text) = m.raw_hit_hash
      AND r.content_hash = m.verified_hash
"""


def clear_check(db: CollectionRepository) -> str | None:
    """clear-raw-hit を実行できない理由（なければ None）。"""
    v = db.meta(VERIFY_META)
    if not v:
        return "migrate verify がまだです"
    if not v.get("ok"):
        return f"migrate verify に意図しない差分があります: {v.get('unintended')}"
    last = db.meta(LAST_WRITE)
    if last and v["at"] < last:
        return "verify の後にデータが書き換わりました。もう一度 migrate verify を実行してください"
    return None


def clear_raw_hit(
    repo: Repository, db: CollectionRepository, *, apply: bool = False, batch: int = BATCH
) -> dict[str, Any]:
    """照合済みで、照合の後に変わっていない raw_hit だけを空にする。

    条件（1件ずつ SQL で確かめる）: コピー済み・照合済み・加工状態の初期化済み、raw_hit の md5 が
    照合したときと同じ、RAW の content_hash が照合したときと同じ。どれかに外れる商品は残す。
    """
    with repo.connect() as conn:
        (total,) = conn.execute(
            "SELECT count(*) FROM products WHERE raw_hit IS NOT NULL"
        ).fetchone()
        (clearable,) = conn.execute(f"SELECT count(*) {_CLEARABLE}").fetchone()  # noqa: S608
        kept = dict(
            conn.execute(
                """
                SELECT CASE
                    WHEN m.source IS NULL THEN 'not_copied'
                    WHEN m.copy_status <> 'copied' THEN m.copy_status
                    WHEN m.verify_status IS DISTINCT FROM 'verified' THEN 'not_verified'
                    WHEN m.baseline_at IS NULL THEN 'not_baselined'
                    WHEN md5(p.raw_hit::text) <> m.raw_hit_hash THEN 'raw_hit_changed'
                    WHEN r.content_hash IS NULL THEN 'raw_missing'
                    WHEN r.content_hash <> m.verified_hash THEN 'raw_changed'
                    ELSE 'clearable' END, count(*)
                FROM products p
                LEFT JOIN legacy_migration m
                    ON m.source = p.source AND m.source_product_id = p.source_product_id
                LEFT JOIN raw_products r
                    ON r.provider = p.source AND r.product_id = p.source_product_id
                WHERE p.raw_hit IS NOT NULL GROUP BY 1
                """
            ).fetchall()
        )
    kept.pop("clearable", None)
    reason = clear_check(db)
    result: dict[str, Any] = {
        "mode": "apply" if apply else "dry-run",
        "with_raw_hit": total,
        "clearable": clearable,
        "kept": kept,
    }
    if reason:
        result["refused"] = reason
        if apply:
            raise MigrationError(reason)
        return result
    if not apply:
        return result
    cleared = 0
    while True:
        with repo.connect() as conn, conn.transaction():
            keys = conn.execute(
                f"SELECT m.source, m.source_product_id {_CLEARABLE} "  # noqa: S608
                "ORDER BY m.source, m.source_product_id LIMIT %s FOR UPDATE OF p",
                (batch,),
            ).fetchall()
            if not keys:
                break
            srcs, ids = [k[0] for k in keys], [k[1] for k in keys]
            conn.execute(
                """
                UPDATE products p SET raw_hit = NULL
                FROM unnest(%s::text[], %s::text[]) AS k(s, i)
                WHERE p.source = k.s AND p.source_product_id = k.i
                """,
                (srcs, ids),
            )
            conn.execute(
                """
                UPDATE legacy_migration m SET cleared_at = now()
                FROM unnest(%s::text[], %s::text[]) AS k(s, i)
                WHERE m.source = k.s AND m.source_product_id = k.i
                """,
                (srcs, ids),
            )
            cleared += len(keys)
    result["cleared"] = cleared
    return result
