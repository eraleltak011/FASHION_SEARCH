"""検索の流れ: DBに新しい結果があればそれを返す。なければ API → 生JSONファイル → DB。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.models.product import Product
from app.normalize import build_product
from app.providers.base import SearchQuery
from app.providers.yahoo import PROVIDER_NAME, YahooShoppingProvider, YSearchResponse
from app.storage.raw_store import RawStore
from app.storage.repository import Repository, cache_key

logger = logging.getLogger(__name__)


@dataclass
class SearchOutcome:
    total: int
    start: int
    returned: int
    products: list[Product]
    cached: bool
    fetched_at: datetime


class SearchService:
    def __init__(
        self,
        provider_factory: Callable[[], YahooShoppingProvider],
        repo: Repository,
        raw: RawStore,
        cache_ttl: timedelta,
        hit_filter: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        # 保存する hit の判定（例: ZOZOTOWN はマスタのブランドの商品だけ）。生JSON・DB の両方に効く
        self.hit_filter = hit_filter
        self._provider_factory = provider_factory
        self.repo = repo
        self.raw = raw
        self.cache_ttl = cache_ttl

    def search(
        self,
        query: SearchQuery,
        *,
        refresh: bool = False,
        before_api_call: Callable[[], None] | None = None,
    ) -> SearchOutcome:
        params = YahooShoppingProvider.build_params(query)
        key = cache_key(params)
        if not refresh:
            cached = self.repo.find_cached(PROVIDER_NAME, key, self.cache_ttl)
            if cached is not None:
                logger.info("cache hit key=%s age=%s", key, datetime.now(UTC) - cached.fetched_at)
                return SearchOutcome(
                    total=cached.total,
                    start=cached.first_position,
                    returned=cached.returned,
                    products=cached.products,
                    cached=True,
                    fetched_at=cached.fetched_at,
                )
        if before_api_call:
            before_api_call()
        data, _, _ = self._provider_factory().search_with_json(query)
        fetched_at = datetime.now(UTC)
        self._drop_hits(data)
        # まず生JSONをファイルに書き出し、そのファイルからDBレコードを作る
        path = self.raw.write(PROVIDER_NAME, key, params, data, fetched_at)
        parsed, products = self.ingest_file(path)
        return SearchOutcome(
            total=parsed.total_results_available,
            start=parsed.first_results_position,
            returned=parsed.total_results_returned,
            products=products,
            cached=False,
            fetched_at=fetched_at,
        )

    def ingest_file(self, path: Path) -> tuple[YSearchResponse, list[Product]]:
        """生JSONファイル1つをDBへ取り込む（API は呼ばない。再抽出にも使う）。"""
        doc = self.raw.read(path)
        self._drop_hits(doc["response"])
        fetched_at = datetime.fromisoformat(doc["fetched_at"])
        parsed = YSearchResponse.model_validate(doc["response"])
        raw_hits = doc["response"].get("hits", [])
        products = [build_product(h, fetched_at) for h in parsed.hits]
        self.repo.save_search(
            provider=doc["provider"],
            key=cache_key(doc["params"]),
            params=doc["params"],
            total=parsed.total_results_available,
            returned=parsed.total_results_returned,
            first_position=parsed.first_results_position,
            raw_path=self.raw.relative(path),
            fetched_at=fetched_at,
            items=list(zip(products, raw_hits, strict=True)),
        )
        return parsed, products

    def _drop_hits(self, response: dict[str, Any]) -> int:
        """保存対象外の hit を取り除く（件数メタデータ totalResultsReturned 等はそのまま）。"""
        hits = response.get("hits")
        if self.hit_filter is None or not isinstance(hits, list):
            return 0
        kept = [h for h in hits if not isinstance(h, dict) or self.hit_filter(h)]
        response["hits"] = kept
        if len(kept) != len(hits):
            logger.info("dropped %d hits by hit_filter", len(hits) - len(kept))
        return len(hits) - len(kept)

    def purge(self, retention_days: int) -> dict[str, int]:
        counts = self.repo.purge(retention_days)
        counts["raw_files"] = self.raw.purge(retention_days)
        if any(counts.values()):
            logger.info("purged expired data: %s", counts)
        return counts
