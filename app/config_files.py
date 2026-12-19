"""設定ファイル（config/*.yaml）の読み込み。Web・収集・加工で共通に使う。

ファイルの更新日時ごとに覚える（直したファイルは再起動なしで読み直す）。返す値は写しなので、
呼び出し側で書き換えてもよい。
"""

from __future__ import annotations

import copy
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

CONFIG = Path(__file__).resolve().parent.parent / "config"


@lru_cache(maxsize=64)
def _load(path: str, mtime_ns: int) -> Any:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def read_yaml(path: Path | str, *, missing_ok: bool = False) -> Any:
    """YAML を読む（空のファイルは {}）。missing_ok ならファイルがなくても {}。"""
    p = Path(path)
    if missing_ok and not p.exists():
        return {}
    data = _load(str(p.resolve()), p.stat().st_mtime_ns)
    return {} if data is None else copy.deepcopy(data)


def config_yaml(name: str, *, missing_ok: bool = False) -> Any:
    """config/<name> を読む。"""
    return read_yaml(CONFIG / name, missing_ok=missing_ok)
