"""ブランドマスタ = config/brands.yaml ＋ 自動で追加したブランド（DB の brand_additions）。

2026-12-10 ユーザー判断: ショップ駆動で取った商品（カラーミーの店舗）は、ブランドがマスタになければ
マスタに追加して表示する。config/brands.yaml は人が管理する（Git 管理・コンテナからは読み取り専用）
ので、自動の追加は DB に入れ、読むときに合わせる。brands.yaml と同じ名前・別名のものは足さない。

DB に繋がらないとき（テスト・DB なしの起動）は brands.yaml だけを返す。
"""

from __future__ import annotations

import hashlib
import logging
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.masters import brand_key

logger = logging.getLogger(__name__)
CONFIG = Path(__file__).resolve().parent.parent / "config"
TTL_SEC = 30.0  # 自動追加の読み直し間隔（Web は再起動なしで反映される）
_cache: dict[str, Any] = {"at": -1e9, "rows": []}


@lru_cache(maxsize=4)
def _yaml_doc(path: str, mtime: float) -> dict[str, Any]:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def yaml_doc(config_dir: Path = CONFIG) -> dict[str, Any]:
    p = config_dir / "brands.yaml"
    return _yaml_doc(str(p), p.stat().st_mtime)


def _query_additions() -> list[tuple[str, list[str], str | None]]:
    import psycopg

    from app.config import get_settings

    try:
        with psycopg.connect(get_settings().database_conninfo(), connect_timeout=3) as conn:
            rows = conn.execute(
                "SELECT name, aliases, gender FROM brand_additions ORDER BY added_at, name"
            ).fetchall()
    except Exception as e:  # noqa: BLE001  DB なし・表がまだない → brands.yaml だけ
        logger.debug("brand_additions unavailable: %s", type(e).__name__)
        return []
    return [(n, list(a or []), g) for n, a, g in rows]


def invalidate() -> None:
    """自動追加を書いたあとに呼ぶ（次の読み込みで DB を読み直す）。"""
    _cache["at"] = -1e9


def additions() -> list[tuple[str, list[str], str | None]]:
    """自動追加: [(表示名, 別名, 対象の性別 or None)]"""
    now = time.monotonic()
    if now - _cache["at"] > TTL_SEC:
        _cache["rows"] = _query_additions()
        _cache["at"] = now
    return _cache["rows"]


def hidden_doc(config_dir: Path = CONFIG) -> dict[str, Any]:
    p = config_dir / "hidden_brands.yaml"
    if not p.exists():
        return {"brands": []}
    return _yaml_doc(str(p), p.stat().st_mtime) or {"brands": []}


def hidden_keys(config_dir: Path = CONFIG) -> frozenset[str]:
    """非表示ブランド（config/hidden_brands.yaml）の名前・別名（brand_key 済み）。2026-12-13"""
    return frozenset(
        k
        for b in hidden_doc(config_dir).get("brands") or []
        for a in [b["name"], *(b.get("aliases") or [])]
        if (k := brand_key(a))
    )


def load_brands(config_dir: Path = CONFIG) -> list[dict[str, Any]]:
    """brands.yaml のブランド ＋ 自動追加（auto: True。グループ・ブランドIDなし）。

    gender（men / women / unisex / None）はブランドの対象。2026-12-11 追加、まだ判定には使わない。
    非表示ブランド（hidden_brands.yaml。2026-12-13）は名前か別名が当たれば外す。
    """
    hidden = hidden_keys(config_dir)

    def shown(b: dict[str, Any]) -> bool:
        return not ({brand_key(a) for a in [b["name"], *(b.get("aliases") or [])]} & hidden)

    brands = [{**b, "gender": b.get("gender")} for b in yaml_doc(config_dir)["brands"] if shown(b)]
    if config_dir != CONFIG:  # テスト用の別ディレクトリには自動追加を混ぜない
        return brands
    known = {brand_key(a) for b in brands for a in [b["name"], *(b.get("aliases") or [])]}
    known |= hidden  # 非表示の名前を別名に持つ自動追加も出さない
    for name, aliases, gender in additions():
        keys = {brand_key(a) for a in [name, *aliases]}
        if keys & known:
            continue
        known |= keys
        brands.append(
            {
                "name": name,
                "aliases": [name, *[a for a in aliases if a != name]],
                "group": None,
                "priority": "normal",
                "yahoo_brand_ids": [],
                "gender": gender,
                "auto": True,
            }
        )
    return brands


_alias_cache: dict[str, Any] = {"sig": None, "index": {}}


def name_index() -> dict[str, str]:
    """比較用キー（brand_key）→ ブランドの正式名。正式名と別名のどちらからでも引ける。

    キーワード検索で、ブランドの日本語名・別表記（「ナナミカ」→ nanamica）を当てるのに使う。
    """
    doc = yaml_doc()
    sig = (id(doc), id(additions()), str(hidden_keys()))
    if _alias_cache["sig"] != sig:
        index: dict[str, str] = {}
        for b in load_brands():
            for a in [b["name"], *(b.get("aliases") or [])]:
                index.setdefault(brand_key(a), b["name"])
        index.pop("", None)
        _alias_cache.update(sig=sig, index=index)
    return _alias_cache["index"]


def signature() -> str:
    """自動追加の中身（加工ルールのバージョンに入れる。増えたら加工し直す）。"""
    # gender は判定に使っていないので入れない（変えても加工し直さない）
    text = "\n".join(f"{n}\t{','.join(a)}" for n, a, _ in additions())
    return hashlib.sha256(text.encode()).hexdigest()[:16]
