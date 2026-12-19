"""ブランドマスタ（DB の brands）の管理コマンド。python -m collection brands ...

- export            data/brand_snapshots/ に YAML で書き出す（控え。変更のたびにも自動で書く）
- set NAME [...]    1ブランドを足す・直す（人の登録。--aliases・--group・--priority・--yahoo-id・
                    --gender・--description・--feature・--note）
- list [--q 語]     名前・別名で探す

変更は brand_changes に前後の値を残す（actor = cli）。API は呼ばない。
"""

from __future__ import annotations

from typing import Any

from app import brand_master
from app.masters import brand_key
from app.storage.repository import Repository
from collection.config import ConfigError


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


def candidates(db: Any, limit: int = 50) -> dict[str, Any]:
    """ブランドが空で載らない商品の商品名から拾ったブランドの候補（app/brand_candidates.py）。

    出すのは名前・読み・件数・店だけ（商品名は出さない。例は /debug/brand-candidates で見る）。
    """
    from app.brand_candidates import SOURCE_SQL, known_keys
    from app.brand_candidates import candidates as find

    with db.connect() as conn:
        names = conn.execute(SOURCE_SQL).fetchall()
    known = known_keys(brand_master.rows())
    found = find(names, known)
    keep = ("name", "aliases", "items", "shops", "shop_count", "pattern")
    return {
        "candidates": len(found),
        "items": sum(c["items"] for c in found),
        "top": [{k: c[k] for k in keep} for c in found[:limit]],
        "next": "確かめて brands set 名前 --aliases 読み で足す"
        "（または /debug/brand-candidates）→ process → group",
    }
