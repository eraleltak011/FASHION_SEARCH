"""ブランドマスタ（DB の brands。2026-12-19 ユーザー判断で DB に一本化）。

- 人が登録したブランド（origin = manual。以前の config/brands.yaml）と、収集で自動追加したブランド
  （origin = auto。以前の brand_additions）を同じ表に持つ
- 不要ブランドは同じ表の unwanted 列（以前の unwanted_brands・config/hidden_brands.yaml）。
  マスタにない名前を不要にするときは origin = name_only の行を作る（マスタには出さない）
- 変更は brand_changes に前後の値を残し、data/brand_snapshots/ に YAML で書き出す
  （DB が壊れたときの控え）
- 読み込みは30秒ごとに読み直す（Web は再起動なしで反映される）

テスト・DB なしの起動: config_dir に別のディレクトリを渡すと、そこの brands.yaml・
hidden_brands.yaml を読む。DB に人が登録したブランドがない（テスト用の空の DB）ときは
FALLBACK_DIR（テストが設定）の YAML を読む。
"""

from __future__ import annotations

import hashlib
import logging
import time
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.masters import brand_key

logger = logging.getLogger(__name__)
CONFIG = Path(__file__).resolve().parent.parent / "config"
TTL_SEC = 30.0
FALLBACK_DIR: Path | None = None  # テスト用: DB に人の登録がないときに読む YAML の場所
SNAPSHOT_DIR: Path | None = None  # テスト用: 控えの書き出し先（本物の data/ に書かない）

# 画面・加工が使う項目（そのほかの項目は extra に入れる）
FIELDS = (
    "name",
    "aliases",
    "origin",
    "source",
    "group",
    "priority",
    "yahoo_brand_ids",
    "gender",
    "description",
    "feature",
    "unwanted",
    "unwanted_reason",
    "note",
    "shop_id",
    "products",
    "extra",
)
COLUMNS = {"group": "brand_group"}  # 項目名 → 列名（group は SQL の予約語）
_cache: dict[str, Any] = {"at": -1e9, "rows": None}


# ------------------------------------------------------------ YAML（テスト・取り込み用）
@lru_cache(maxsize=8)
def _yaml(path: str, mtime: float) -> dict[str, Any]:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def _read_yaml(path: Path) -> dict[str, Any]:
    return _yaml(str(path), path.stat().st_mtime) if path.exists() else {}


def groups(config_dir: Path = CONFIG) -> dict[str, str]:
    """ブランドの分類（タグID → 表示名）。config/brand_groups.yaml。"""
    return dict(_read_yaml(config_dir / "brand_groups.yaml").get("groups") or {})


def _plain(v: Any) -> Any:
    """YAML の日付を文字列にする（extra は JSON で持つため）。"""
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, list):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    return v


def yaml_rows(config_dir: Path) -> list[dict[str, Any]]:
    """brands.yaml・hidden_brands.yaml を DB の行の形にする（テスト用・取り込み用）。"""
    rows: list[dict[str, Any]] = []
    for i, b in enumerate(_read_yaml(config_dir / "brands.yaml").get("brands") or []):
        known = {"name", "aliases", "group", "priority", "yahoo_brand_ids", "gender"}
        known |= {"description", "feature"}
        rows.append(
            {
                "name": b["name"],
                "aliases": list(b.get("aliases") or []),
                "origin": "manual",
                "source": "yaml",
                "group": b.get("group"),
                "priority": b.get("priority") or "normal",
                "yahoo_brand_ids": [int(x) for x in b.get("yahoo_brand_ids") or []],
                "gender": b.get("gender"),
                "description": b.get("description"),
                "feature": b.get("feature"),
                "unwanted": False,
                "unwanted_reason": None,
                "note": None,
                "shop_id": None,
                "products": None,
                "extra": {"position": i, **{k: _plain(v) for k, v in b.items() if k not in known}},
            }
        )
    by_key = {brand_key(a): r for r in rows for a in [r["name"], *r["aliases"]]}
    for h in _read_yaml(config_dir / "hidden_brands.yaml").get("brands") or []:
        aliases = list(h.get("aliases") or [])
        note = str(h["decided"]) if h.get("decided") else None
        hit = next(
            (by_key[k] for a in [h["name"], *aliases] if (k := brand_key(a)) in by_key), None
        )
        if hit is None:
            hit = {
                **{f: None for f in FIELDS},
                "name": h["name"],
                "aliases": aliases,
                "origin": "name_only",
                "source": "yaml",
                "priority": "normal",
                "yahoo_brand_ids": [],
                "extra": {},
            }
            rows.append(hit)
        hit.update(unwanted=True, unwanted_reason=h.get("reason") or "unneeded", note=note)
    return rows


# ------------------------------------------------------------ DB
def _db_rows() -> list[dict[str, Any]] | None:
    import psycopg

    from app.config import get_settings

    cols = ", ".join(COLUMNS.get(f, f) for f in FIELDS)
    try:
        with psycopg.connect(get_settings().database_conninfo(), connect_timeout=3) as conn:
            rows = conn.execute(
                f"SELECT {cols} FROM brands "  # noqa: S608  列名は固定
                "ORDER BY origin <> 'manual', (extra->>'position')::int NULLS LAST, "
                "created_at, name"
            ).fetchall()
    except Exception as e:  # noqa: BLE001  DB なし・表がまだない
        logger.debug("brands unavailable: %s", type(e).__name__)
        return None
    return [dict(zip(FIELDS, r, strict=True)) for r in rows]


def rows(config_dir: Path = CONFIG) -> list[dict[str, Any]]:
    """マスタの全行（不要・name_only を含む）。"""
    if config_dir != CONFIG:
        return yaml_rows(config_dir)
    now = time.monotonic()
    if now - _cache["at"] > TTL_SEC:
        db = _db_rows()
        if FALLBACK_DIR is not None and not any(r["origin"] == "manual" for r in db or []):
            db = [*yaml_rows(FALLBACK_DIR), *(db or [])]  # テスト用の空の DB
        _cache["rows"] = db or []
        _cache["at"] = now
    return _cache["rows"]


def invalidate() -> None:
    """マスタを書き換えたあとに呼ぶ（次の読み込みで DB を読み直す）。"""
    _cache["at"] = -1e9


clear_unwanted_cache = invalidate  # 以前の名前


# ------------------------------------------------------------ 読み出し
def unwanted(config_dir: Path = CONFIG) -> list[tuple[str, list[str]]]:
    """不要ブランドの [(名前, 別名)]。"""
    return [(r["name"], list(r["aliases"] or [])) for r in rows(config_dir) if r["unwanted"]]


def hidden_keys(config_dir: Path = CONFIG) -> frozenset[str]:
    """不要ブランドの名前・別名（brand_key 済み）。"""
    return frozenset(
        k for name, aliases in unwanted(config_dir) for a in [name, *aliases] if (k := brand_key(a))
    )


def load_brands(config_dir: Path = CONFIG) -> list[dict[str, Any]]:
    """マスタのブランド（不要・name_only を除く）。人の登録が先、自動追加はあと。

    自動追加は、人の登録・不要ブランドと同じ名前・別名のものを出さない。
    返す dict: name, aliases（正式名を含む）, group, priority, yahoo_brand_ids, gender,
    description, feature, auto（自動追加か）
    """
    all_rows = rows(config_dir)
    known = set(hidden_keys(config_dir))
    out = []
    for r in sorted(all_rows, key=lambda r: r["origin"] != "manual"):
        if r["unwanted"] or r["origin"] == "name_only":
            continue
        aliases = [r["name"], *[a for a in r["aliases"] or [] if a != r["name"]]]
        keys = {brand_key(a) for a in aliases} - {""}
        auto = r["origin"] == "auto"
        if auto and keys & known:
            continue
        known |= keys
        out.append(
            {
                "name": r["name"],
                "aliases": aliases if auto else list(r["aliases"] or []),
                "group": r["group"],
                "priority": r["priority"] or "normal",
                "yahoo_brand_ids": list(r["yahoo_brand_ids"] or []),
                "gender": r["gender"],
                "description": r["description"],
                "feature": r["feature"],
                "auto": auto,
            }
        )
    return out


_alias_cache: dict[str, Any] = {"sig": None, "index": {}}


def name_index() -> dict[str, str]:
    """比較用キー（brand_key）→ ブランドの正式名。正式名と別名のどちらからでも引ける。

    キーワード検索で、ブランドの日本語名・別表記（「ナナミカ」→ nanamica）を当てるのに使う。
    """
    sig = cache_key()
    if _alias_cache["sig"] != sig:
        index: dict[str, str] = {}
        for b in load_brands():
            for a in [b["name"], *(b.get("aliases") or [])]:
                index.setdefault(brand_key(a), b["name"])
        index.pop("", None)
        _alias_cache.update(sig=sig, index=index)
    return _alias_cache["index"]


def _hash(items: list[Any]) -> str:
    text = "\n".join(repr(x) for x in items)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def cache_key() -> str:
    """マスタの中身（表示に使う項目と不要を含む）。画面のキャッシュの鍵。"""
    return _hash([tuple(str(r[f]) for f in FIELDS if f != "extra") for r in rows()])


def signature() -> str:
    """加工に効く中身（名前・別名・ブランドID・人か自動か）。加工ルールの版に入れる。

    不要の印は入れない（登録・解除は掲載だけをすぐ変え、全件の加工し直しはしない）。
    """
    return _hash(
        sorted(
            (r["name"], tuple(r["aliases"] or []), tuple(r["yahoo_brand_ids"] or []), r["origin"])
            for r in rows()
        )
    )


# ------------------------------------------------------------ 書き込み
def _jsonable(r: dict[str, Any] | None) -> dict[str, Any] | None:
    if r is None:
        return None
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in r.items()}


def _row(conn: Any, name: str) -> dict[str, Any] | None:
    cols = ", ".join(COLUMNS.get(f, f) for f in FIELDS)
    r = conn.execute(
        f"SELECT {cols} FROM brands WHERE name = %s",  # noqa: S608  列名は固定
        (name,),
    ).fetchone()
    return dict(zip(FIELDS, r, strict=True)) if r else None


def find(conn: Any, text: str) -> dict[str, Any] | None:
    """名前か別名が当たる行（brand_key で比べる）。人の登録を先に見る。"""
    key = brand_key(text)
    if not key:
        return None
    cols = ", ".join(COLUMNS.get(f, f) for f in FIELDS)
    for r in conn.execute(
        f"SELECT {cols} FROM brands ORDER BY origin <> 'manual', name"  # noqa: S608
    ):
        d = dict(zip(FIELDS, r, strict=True))
        if key in {brand_key(a) for a in [d["name"], *(d["aliases"] or [])]}:
            return d
    return None


def upsert(conn: Any, row: dict[str, Any], *, actor: str, action: str = "upsert") -> None:
    """1行を書く（ある名前は渡した項目だけ変える）。変更は brand_changes に残す。"""
    from psycopg.types.json import Jsonb

    before = _row(conn, row["name"])
    merged = {**(before or {}), **row}
    merged.setdefault("aliases", [])
    merged.setdefault("priority", "normal")
    merged.setdefault("yahoo_brand_ids", [])
    merged.setdefault("unwanted", False)
    merged.setdefault("extra", {})
    if before is not None and all(before.get(k) == merged.get(k) for k in row):
        return  # 変わらない
    cols = [f for f in FIELDS if f in merged]
    vals = [Jsonb(merged[f]) if f == "extra" else merged[f] for f in cols]
    names = [COLUMNS.get(f, f) for f in cols]
    sets = ", ".join(f"{n} = EXCLUDED.{n}" for n in names if n != "name")
    conn.execute(
        f"INSERT INTO brands ({', '.join(names)}, updated_at) "  # noqa: S608  列名は固定
        f"VALUES ({', '.join(['%s'] * len(names))}, now()) "
        f"ON CONFLICT (name) DO UPDATE SET {sets}, updated_at = now()",
        vals,
    )
    conn.execute(
        "INSERT INTO brand_changes (brand_name, action, before, after, actor) "
        "VALUES (%s, %s, %s, %s, %s)",
        (
            row["name"],
            action,
            Jsonb(_jsonable(before)) if before else None,
            Jsonb(_jsonable(merged)),
            actor,
        ),
    )


# ------------------------------------------------------------ 控え（YAML）
def snapshot(conn: Any, out_dir: Path, keep: int = 30) -> Path | None:
    """マスタの全行を YAML に書き出す（latest と日付ごと。日付のものは keep 個まで残す）。

    DB が壊れたときに戻すための控え。書けなければ警告だけ（画面・収集は止めない）。
    """
    cols = ", ".join(COLUMNS.get(f, f) for f in FIELDS)
    data = [
        {k: v for k, v in zip(FIELDS, r, strict=True) if v not in (None, [], {})}
        for r in conn.execute(f"SELECT {cols} FROM brands ORDER BY name")  # noqa: S608
    ]
    text = yaml.safe_dump(
        {"exported_at": datetime.now(UTC).isoformat(), "brands": data},
        allow_unicode=True,
        sort_keys=False,
    )
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        day = out_dir / f"brands-{datetime.now(UTC):%Y%m%d}.yaml"
        for p in (out_dir / "brands-latest.yaml", day):
            tmp = p.with_suffix(".part")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(p)
        for old in sorted(out_dir.glob("brands-2*.yaml"))[:-keep]:
            old.unlink()
    except OSError as e:
        logger.warning("brand snapshot skipped: %s", type(e).__name__)
        return None
    return day


def snapshot_dir() -> Path:
    """data/brand_snapshots（生JSON の置き場所 data/raw の隣）。"""
    from app.config import get_settings

    if SNAPSHOT_DIR is not None:
        return SNAPSHOT_DIR
    return Path(get_settings().raw_dir).parent / "brand_snapshots"
