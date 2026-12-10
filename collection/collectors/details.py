"""商品詳細（商品コード検索 API itemLookup）の収集。

itemSearch の説明文にサイズ表がない店舗があるため、実寸が取れなかった商品だけを別に取る
（python -m collection details。2026-12-10 ユーザー判断）。
- 1リクエストに itemcode を最大 20件並べる（2026-12-10 実測。仕様書には記載なし）。
  返ってきた件数・コードを毎回確かめ、返らなかった商品は not_found として記録する
- 間隔・直列・リトライは Provider（最低3秒）。429・5xx が続いたら中断、401/403 は全体を止める
- 保存するのは説明文（Caption・SpAdditional・Additional1〜3・Abstract）、API の Hit、
  サイズ別の在庫（Inventories）。在庫は API の値だけで、推測しない
- 文章が変わった商品は加工し直す（product_processing.needs_process）
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.providers.base import (
    AuthenticationError,
    ProviderError,
    RateLimitError,
    TransientError,
)
from app.providers.yahoo import ITEM_LOOKUP_MAX, YahooShoppingProvider
from collection.collectors.yahoo import StopCollection
from collection.config import stable_hash
from collection.repository import CollectionRepository

logger = logging.getLogger(__name__)
TEXT_FIELDS = ("Caption", "SpAdditional", "Additional1", "Additional2", "Additional3", "Abstract")


def _items(obj: Any) -> list[Any]:
    """v1 の JSON は配列ではなく数字キーのオブジェクト（{"0": .., "_container": ..}）。"""
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        return [v for k, v in sorted(obj.items(), key=lambda kv: kv[0]) if k.isdigit()]
    return []


def parse_lookup(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """itemLookup の生JSON → {Code: Hit}。"""
    rs = data.get("ResultSet") if isinstance(data, dict) else None
    out: dict[str, dict[str, Any]] = {}
    for block in _items(rs):
        result = block.get("Result") if isinstance(block, dict) else None
        for hit in _items(result):
            if isinstance(hit, dict) and isinstance(hit.get("Code"), str):
                out[hit["Code"]] = hit
    return out


def _text(v: Any) -> str | None:
    return v.strip() if isinstance(v, str) and v.strip() else None


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def inventory_rows(hit: dict[str, Any]) -> list[dict[str, Any]]:
    """Inventories → サイズ別の行。オプション名に「サイズ」を含むものを size_label にする。"""
    rows = []
    for i, inv in enumerate(_items(hit.get("Inventories"))):
        if not isinstance(inv, dict) or not _text(inv.get("SubCode")):
            continue
        options = {
            str(o.get("Name")): str(o.get("Value"))
            for o in _items(inv.get("Order"))
            if isinstance(o, dict) and o.get("Name") is not None
        }
        size = next((v for k, v in options.items() if "サイズ" in k or "size" in k.lower()), None)
        rows.append(
            {
                "sub_code": inv["SubCode"].strip(),
                "position": i,
                "size_label": size,
                "options": options,
                "availability": _text(inv.get("Availability")),
                "quantity": _int(inv.get("Quantity")),
            }
        )
    return rows


def detail_row(hit: dict[str, Any]) -> dict[str, Any]:
    texts = {f: _text(hit.get(f)) for f in TEXT_FIELDS}
    extra = ("Additional1", "Additional2", "Additional3")
    additional = "\n".join(t for f in extra if (t := texts[f]))
    sizes = inventory_rows(hit)
    # 色×サイズの在庫も加工に使う（変わったら加工し直す）。
    # 在庫の表がない商品はこれまでと同じハッシュ
    stock = [[z["sub_code"], z["options"], z["availability"]] for z in sizes]
    return {
        "status": "found",
        "caption": texts["Caption"],
        "sp_additional": texts["SpAdditional"],
        "additional": additional or None,
        "abstract": texts["Abstract"],
        "raw_json": hit,
        "detail_hash": stable_hash({**texts, "_stock": stock} if stock else texts, n=32),
        "sizes": sizes,
    }


@dataclass
class DetailStats:
    targets: int = 0
    requests: int = 0
    found: int = 0
    not_found: int = 0
    changed: int = 0  # 文章が新しい・変わった（加工し直す）
    sizes: int = 0
    keys: list[tuple[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "targets": self.targets,
            "requests": self.requests,
            "found": self.found,
            "not_found": self.not_found,
            "changed": self.changed,
            "size_rows": self.sizes,
        }


class DetailCollector:
    def __init__(
        self,
        db: CollectionRepository,
        provider: YahooShoppingProvider,
        *,
        batch: int = ITEM_LOOKUP_MAX,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.db = db
        self.provider = provider
        self.batch = max(1, min(batch, ITEM_LOOKUP_MAX))
        self.now = now
        self.stats = DetailStats()

    def collect(self, targets: list[tuple[str, str, str]]) -> DetailStats:
        """targets: [(provider, product_id, itemcode)]。"""
        self.stats.targets = len(targets)
        for i in range(0, len(targets), self.batch):
            chunk = targets[i : i + self.batch]
            try:
                data = self.provider.item_lookup_json([c for _, _, c in chunk])
            except AuthenticationError as e:
                raise StopCollection(f"AuthenticationError({e.status_code})", "failed") from None
            except (RateLimitError, TransientError) as e:
                raise StopCollection(type(e).__name__, "interrupted") from None
            except ProviderError as e:  # 400 など。この組だけ飛ばす（記録しないので次回また対象）
                logger.warning("itemLookup skipped %d items: %s", len(chunk), type(e).__name__)
                continue
            finally:
                self.stats.requests += 1
            self._save(chunk, parse_lookup(data))
        return self.stats

    def _save(self, chunk: list[tuple[str, str, str]], hits: dict[str, dict[str, Any]]) -> None:
        fetched = self.now()
        rows = []
        for provider, pid, code in chunk:
            hit = hits.get(code)
            if hit is None:
                self.stats.not_found += 1
                rows.append(
                    {"provider": provider, "product_id": pid, "status": "not_found", "sizes": []}
                )
                continue
            self.stats.found += 1
            row = detail_row(hit)
            self.stats.sizes += len(row["sizes"])
            rows.append({"provider": provider, "product_id": pid, **row})
        changed = self.db.save_details(rows, fetched)
        self.stats.changed += len(changed)
        self.stats.keys.extend(changed)
