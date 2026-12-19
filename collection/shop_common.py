"""ショップ駆動の収集（カラーミー・Shopify）で共通の部品。

- PoliteFetcher: 同じ店舗へ min_interval 秒以上あける・robots.txt（ClaudeBot 向けの規則も守る・
  Crawl-delay があればその秒数あける）。やり直しの決まりは取得元ごとに違うので、
  `_get` は各 fetcher に置く
- save_sizes: オプション（バリエーション）別の在庫（product_sizes）を商品ごとに入れ直す
- run_parallel: 店舗ごとに並列（店舗の中は直列）
- shop_exit_code / failed_shops: 店舗の結果から終了コードと止まった店を出す
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from collection.robots import STRICT_AGENTS, Robots


class PoliteFetcher:
    """1店舗 = 1つのクライアント。店舗の中は直列で min_interval 秒（1秒以上）あける。"""

    def __init__(
        self,
        base_url: str,
        *,
        user_agent: str,
        min_interval: float,
        client: httpx.Client,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base = base_url.rstrip("/")
        self.ua = user_agent
        self.min_interval = max(1.0, min_interval)
        self._http = client
        self._sleep = sleep
        self._clock = clock
        self._last = -1e9
        self.robots: Robots | None = None
        self.requests = 0

    def close(self) -> None:
        self._http.close()

    def _wait(self) -> None:
        gap = self._clock() - self._last
        if gap < self.min_interval:
            self._sleep(self.min_interval - gap)
        self._last = self._clock()

    def _use_robots(self, text: str) -> Robots:
        """robots.txt を読む。Crawl-delay（自分か ClaudeBot 向けの長い方）があれば間隔を延ばす。"""
        self.robots = Robots(text)
        delay = self.robots.max_delay((self.ua, *STRICT_AGENTS))
        if delay:
            self.min_interval = max(self.min_interval, delay)
        return self.robots

    def _robots_allow(self, url: str) -> bool:
        """robots.txt をまだ読んでいなければ取らない。"""
        if self.robots is None:
            return False
        return self.robots.allows_all((self.ua, *STRICT_AGENTS), url)


def save_sizes(
    conn: Any, provider: str, product_id: str, sizes: list[dict[str, Any]], fetched_at: datetime
) -> None:
    """商品のオプション別の在庫を入れ直す（前の行は消す）。"""
    key = (provider, product_id)
    conn.execute("DELETE FROM product_sizes WHERE provider = %s AND product_id = %s", key)
    for z in sizes:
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


def run_parallel[S, R](shops: Iterable[S], max_parallel: int, one: Callable[[S], R]) -> list[R]:
    """店舗ごとに並列（max_parallel まで）。結果は店舗の順。"""
    shops = list(shops)
    with ThreadPoolExecutor(max_workers=min(max_parallel, max(1, len(shops)))) as ex:
        return list(ex.map(one, shops))


# 店舗の結果（ShopResult.status）→ 終了コード。強いものを先に見る
_EXIT_BY_STATUS = (("forbidden", 4), ("rate_limited", 2), ("blocked", 5), ("failed", 5))


def shop_exit_code(results: Iterable[Any]) -> int:
    """4: 401/403 の店があった（再実行しない）/ 2: 429 で止まった店があった /
    5: robots.txt で止めた・失敗した店があった（2026-12-19 から。以前は 0 で終わっていた）/
    0: それ以外。"""
    statuses = {r.status for r in results}
    return next((code for status, code in _EXIT_BY_STATUS if status in statuses), 0)


def failed_shops(results: Iterable[Any]) -> list[dict[str, Any]]:
    """完了しなかった店（status が completed 以外）と理由。"""
    return [
        {"shop": r.shop, "status": r.status, "reason": r.reason}
        for r in results
        if r.status != "completed"
    ]
