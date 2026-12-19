"""カラーミーの店舗ページの取得（1店舗 = 1つのクライアント。店舗の中は直列）。

- robots.txt に従う（collection/robots.py。`*`・`$` を解釈し、Crawl-delay があればその秒数あける）。
  自分の User-Agent に加えて、ClaudeBot 向けの規則も守る（より厳しい方）
- ショップ内検索（?mode=srh）は使わない（多くの店で AI 系クローラーに禁止されている）
- 同じ店舗へは min_interval 秒以上あける（2026-12-10 ユーザー判断: 1秒。店舗ごとに並列）
- 429・503 は待ってやり直し、続いたら店舗の収集を止める（BlockedError）
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from collection.colorme.parser import decode
from collection.robots import STRICT_AGENTS, Robots

logger = logging.getLogger(__name__)
RETRY_STATUS = (429, 500, 502, 503, 504)


class BlockedError(Exception):
    """この店舗の収集を止める（robots.txt で禁止・429 や 5xx が続いた）。"""


@dataclass
class Response:
    status: int
    text: str


class ShopFetcher:
    def __init__(
        self,
        base_url: str,
        *,
        user_agent: str,
        min_interval: float = 1.0,
        retries: int = 2,
        backoff: float = 30.0,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base = base_url.rstrip("/")
        self.ua = user_agent
        self.min_interval = max(1.0, min_interval)  # 1秒未満にはしない
        self.retries = retries
        self.backoff = backoff
        self._http = client or httpx.Client(
            timeout=20.0, follow_redirects=True, headers={"User-Agent": user_agent}
        )
        self._sleep = sleep
        self._clock = clock
        self._last = -1e9
        self._robots: Robots | None = None
        self.requests = 0

    def close(self) -> None:
        self._http.close()

    def _wait(self) -> None:
        gap = self._clock() - self._last
        if gap < self.min_interval:
            self._sleep(self.min_interval - gap)
        self._last = self._clock()

    def _get(self, url: str) -> httpx.Response:
        attempt = 0
        while True:
            self._wait()
            self.requests += 1
            try:
                r = self._http.get(url)
            except httpx.HTTPError as e:
                status, r = type(e).__name__, None
            else:
                status = r.status_code
                if status not in RETRY_STATUS:
                    return r
            attempt += 1
            if attempt > self.retries:
                raise BlockedError(f"{status} が続いたため中断") from None
            delay = self.backoff * attempt
            logger.warning("colorme %s: %s; waiting %.0f sec", self.base, status, delay)
            self._sleep(delay)

    def load_robots(self) -> None:
        r = self._get(f"{self.base}/robots.txt")
        if r.status_code in (401, 403):
            raise BlockedError(f"robots.txt が {r.status_code}（全体を禁止とみなす）")
        text = decode(r.content, r.headers.get("content-type")) if r.is_success else ""
        self._robots = Robots(text)
        delay = self._robots.max_delay((self.ua, *STRICT_AGENTS))
        if delay:
            self.min_interval = max(self.min_interval, delay)

    def allowed(self, url: str) -> bool:
        if "mode=srh" in url:
            return False
        if self._robots is None:
            return False
        return self._robots.allows_all((self.ua, *STRICT_AGENTS), url)

    def get(self, path: str) -> Response:
        url = f"{self.base}{path}"
        if not self.allowed(url):
            raise BlockedError(f"robots.txt で禁止: {path}")
        r = self._get(url)
        return Response(r.status_code, decode(r.content, r.headers.get("content-type")))
