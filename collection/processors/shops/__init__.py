"""店舗固有の機械加工（店舗ごとの説明文の書式など）。

すべての店舗にパーサーを作る必要はない。共通の加工（app/normalize.py）で取れない書式が
店舗ごとに決まっているときだけ、このフォルダに `<店舗IDなど>.py` を足して登録する:

    from collection.processors.shops import shop_parser

    @shop_parser("example-shop")
    def parse(hit: dict, product: Product) -> set[str]:
        ...  # product を書き換え、決められた加工単位（"measurements" など）を返す
        return {"measurements"}

- 返した加工単位は source=shop_parser・status=processed になる（共通の加工より優先）
- 取れなかった単位は返さない（推測で埋めない）
- このフォルダのファイルを変えると加工ルールのバージョンが変わり、全件を機械加工し直す
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.models.product import Product

ShopParser = Callable[[dict[str, Any], Product], set[str] | None]
_PARSERS: dict[str, ShopParser] = {}
_LOADED = False
_DIR = Path(__file__).resolve().parent


def shop_parser(*seller_ids: str) -> Callable[[ShopParser], ShopParser]:
    def register(fn: ShopParser) -> ShopParser:
        for sid in seller_ids:
            if sid in _PARSERS and _PARSERS[sid] is not fn:
                raise ValueError(f"shop parser already registered: {sid}")
            _PARSERS[sid] = fn
        return fn

    return register


def _load() -> None:
    global _LOADED
    if _LOADED:
        return
    for m in pkgutil.iter_modules([str(_DIR)]):
        importlib.import_module(f"{__name__}.{m.name}")
    _LOADED = True


def parser_for(seller_id: str | None) -> ShopParser | None:
    _load()
    return _PARSERS.get(seller_id or "")


def parser_sources() -> list[str]:
    """加工ルールのバージョンに入れるファイル（リポジトリからの相対パス）。"""
    root = _DIR.parents[2]
    return sorted(str(p.relative_to(root)) for p in _DIR.glob("*.py"))
