"""ブランドマスタ（DB の brands）の管理コマンド。python -m collection brands ...

- import [--apply]  以前の置き場所（config/brands.yaml・config/hidden_brands.yaml・
                    DB の brand_additions・unwanted_brands）から brands に取り込む
                    （2026-12-19 の一本化で一度だけ使う。すでにある名前は変えない）
- export            data/brand_snapshots/ に YAML で書き出す（控え。変更のたびにも自動で書く）
- set NAME [...]    1ブランドを足す・直す（人の登録。--aliases・--group・--priority・--yahoo-id・
                    --gender・--description・--feature・--note）
- list [--q 語]     名前・別名で探す

変更は brand_changes に前後の値を残す（actor = cli / import）。API は呼ばない。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app import brand_master
from app.masters import brand_key
from app.storage.repository import Repository
from collection.config import ConfigError


def _table_rows(conn: Any, sql: str) -> list[tuple]:
    try:
        with conn.transaction():
            return conn.execute(sql).fetchall()
    except Exception:  # noqa: BLE001  表がない（新しい環境）
        return []


def import_legacy(repo: Repository, config_dir: Path, *, apply: bool = False) -> dict[str, Any]:
    """以前の置き場所を brands に取り込む。すでにある名前は変えない。"""
    rows = brand_master.yaml_rows(config_dir)  # 人の登録 ＋ hidden_brands.yaml の不要
    by_key: dict[str, dict[str, Any]] = {}
    for r in rows:
        for a in [r["name"], *(r["aliases"] or [])]:
            by_key.setdefault(brand_key(a), r)
    skipped: list[str] = []
    with repo.connect() as conn:
        additions = _table_rows(
            conn,
            "SELECT name, aliases, source, shop_id, products, added_at, gender "
            "FROM brand_additions ORDER BY added_at, name",
        )
        unwanted = _table_rows(
            conn,
            "SELECT brand_name, aliases, unwanted, reason, note FROM unwanted_brands "
            "ORDER BY brand_name",
        )
        existing: set[str] = set()
        for name, aliases in conn.execute("SELECT name, aliases FROM brands"):
            existing.add(name)
            for a in [name, *(aliases or [])]:  # 取り込み済みの行とも同じ名前を足さない
                by_key.setdefault(brand_key(a), {"name": name})
    for name, aliases, source, shop, products, added_at, gender in additions:
        keys = {brand_key(a) for a in [name, *(aliases or [])]} - {""}
        if keys & set(by_key):
            skipped.append(name)  # 人の登録・不要と同じ名前（以前も画面に出していない）
            continue
        r = {
            **dict.fromkeys(brand_master.FIELDS),
            "name": name,
            "aliases": [a for a in aliases or [] if a != name],
            "origin": "auto",
            "source": source,
            "priority": "normal",
            "yahoo_brand_ids": [],
            "gender": gender,
            "unwanted": False,
            "shop_id": shop,
            "products": products,
            "extra": {"added_at": added_at.isoformat()} if added_at else {},
        }
        rows.append(r)
        for k in keys:
            by_key[k] = r
    # 画面で登録・解除した不要ブランド（unwanted_brands）は yaml より新しいので上書きする
    for name, aliases, flag, reason, note in unwanted:
        hit = next(
            (by_key[k] for a in [name, *(aliases or [])] if (k := brand_key(a)) in by_key), None
        )
        if hit is None:
            hit = {
                **dict.fromkeys(brand_master.FIELDS),
                "name": name,
                "aliases": list(aliases or []),
                "origin": "name_only",
                "source": "screen",
                "priority": "normal",
                "yahoo_brand_ids": [],
                "extra": {},
            }
            rows.append(hit)
            for a in [name, *(aliases or [])]:
                by_key[brand_key(a)] = hit
        hit.update(unwanted=bool(flag), unwanted_reason=reason, note=note or hit.get("note"))
    new = [r for r in rows if r["name"] not in existing]
    out = {
        "apply": apply,
        "manual": sum(r["origin"] == "manual" for r in new),
        "auto": sum(r["origin"] == "auto" for r in new),
        "name_only": sum(r["origin"] == "name_only" for r in new),
        "unwanted": sum(bool(r["unwanted"]) for r in new),
        "already": len(rows) - len(new),
        "skipped_auto_same_as_manual": len(skipped),
    }
    if apply and new:
        with repo.connect() as conn, conn.transaction():
            for r in new:
                brand_master.upsert(conn, r, actor="import", action="import")
            brand_master.snapshot(conn, brand_master.snapshot_dir())
        brand_master.invalidate()
    return out


def export(repo: Repository) -> dict[str, Any]:
    with repo.connect() as conn:
        path = brand_master.snapshot(conn, brand_master.snapshot_dir())
    return {"file": str(path) if path else None}


def set_brand(repo: Repository, name: str, **fields: Any) -> dict[str, Any]:
    """人の登録として1ブランドを足す・直す。渡した項目だけ変える。"""
    from app.catalog import brand_slug

    row: dict[str, Any] = {"name": name, **{k: v for k, v in fields.items() if v is not None}}
    same = [b["name"] for b in brand_master.load_brands() if b["name"] != name]
    clash = [n for n in same if brand_slug(n) == brand_slug(name)]
    if clash:  # ブランドページの URL が重なる
        raise ConfigError(f"URL が「{clash[0]}」と同じになります（名前を変えてください）")
    with repo.connect() as conn, conn.transaction():
        before = conn.execute("SELECT origin FROM brands WHERE name = %s", (name,)).fetchone()
        if before is None:
            row.setdefault("origin", "manual")
            row.setdefault("source", "cli")
        elif before[0] != "manual":
            row["origin"] = "manual"  # 自動追加を人が直したら人の登録にする
        brand_master.upsert(conn, row, actor="cli", action="set")
        brand_master.snapshot(conn, brand_master.snapshot_dir())
    brand_master.invalidate()
    return {"name": name, "changed": sorted(k for k in row if k != "name")}


def search(q: str | None) -> list[dict[str, Any]]:
    key = brand_key(q) if q else ""
    return [
        {k: r[k] for k in ("name", "aliases", "origin", "group", "unwanted") if r.get(k)}
        for r in brand_master.rows()
        if not key or any(key in brand_key(a) for a in [r["name"], *(r["aliases"] or [])])
    ][:200]
