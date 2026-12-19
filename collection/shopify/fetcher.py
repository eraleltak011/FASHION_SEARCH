"""Shopify の店舗の取得（1店舗 = 1つのクライアント。店舗の中は直列）。

- robots.txt に従う。自分の User-Agent に加えて、ClaudeBot 向けの規則も守る（より厳しい方）。
  Shopify の robots.txt はワイルドカード（`/*.json`・`/collections/*sort_by*`）を使うので、
  標準の urllib.robotparser（前方一致だけ）ではなく、`*` と `$` を解釈する自前の判定を使う。
  Crawl-delay があれば、その秒数（と min_interval の大きい方）だけあける
- 同じ店舗へは min_interval 秒以上あける（1秒未満にはしない。店舗ごとに並列はカラーミーと同じ）
- 429: Retry-After（なければ rate_wait 秒＝既定3分）待ってから続ける。rate_retries 回を超えて
  続いたら、その店舗を止める（RateLimitedError。CLI は終了コード 2）
- 5xx・通信エラー: backoff 秒ずつ延ばしてやり直し、続いたら店舗を止める（BlockedError）
- 401・403: やり直さない（ForbiddenError。CLI は終了コード 4）
- 例外のメッセージに URL や httpx の例外の中身は入れない
"""

from __future__ import annotations

import email.utils
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from collection.robots import STRICT_AGENTS, Robots

logger = logging.getLogger(__name__)
SERVER_ERRORS = (500, 502, 503, 504)
MAX_RETRY_AFTER = 900.0  # Retry-After がこれより長ければ待たずに止める（15分）


class BlockedError(Exception):
    """この店舗の収集を止める（robots.txt で禁止・5xx が続いた・JSON でない）。"""


class RateLimitedError(BlockedError):
    """429 が続いた（終了コード 2。時間をあけて再実行）。"""


class ForbiddenError(BlockedError):
    """401・403（終了コード 4。再実行しない）。"""


# ---------------------------------------------------------------------- 取得
@dataclass
class JsonResponse:
    status: int
    data: Any  # JSON（読めなければ None）
    body: bytes = b""


def retry_after_sec(value: str | None, now: datetime | None = None) -> float | None:
    """Retry-After（秒数 か HTTP の日付）→ 秒。読めなければ None。"""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())


class ShopifyFetcher:
    def __init__(
        self,
        base_url: str,
        *,
        user_agent: str,
        min_interval: float = 1.0,
        retries: int = 2,
        backoff: float = 30.0,
        rate_retries: int = 2,
        rate_wait: float = 180.0,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base = base_url.rstrip("/")
        self.ua = user_agent
        self.min_interval = max(1.0, min_interval)  # 1秒未満にはしない
        self.retries = retries
        self.backoff = backoff
        self.rate_retries = rate_retries
        self.rate_wait = rate_wait
        self._http = client or httpx.Client(
            timeout=30.0,
            follow_redirects=True,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
        )
        self._sleep = sleep
        self._clock = clock
        self._last = -1e9
        self.robots: Robots | None = None
        self.requests = 0
        self.rate_limited = 0  # 429 を受けた回数

    def close(self) -> None:
        self._http.close()

    def _wait(self) -> None:
        gap = self._clock() - self._last
        if gap < self.min_interval:
            self._sleep(self.min_interval - gap)
        self._last = self._clock()

    def _get(self, url: str) -> httpx.Response:
        errors = 0
        limited = 0
        while True:
            self._wait()
            self.requests += 1
            try:
                r = self._http.get(url)
            except httpx.HTTPError as e:
                status: int | str = type(e).__name__
                r = None
            else:
                status = r.status_code
                if status in (401, 403):
                    raise ForbiddenError(f"{status}（再実行しない）") from None
                if status == 429:
                    self.rate_limited += 1
                    limited += 1
                    wait = retry_after_sec(r.headers.get("retry-after"))
                    wait = self.rate_wait if wait is None else wait
                    if limited > self.rate_retries or wait > MAX_RETRY_AFTER:
                        raise RateLimitedError(
                            f"429 が続いたため中断（Retry-After {wait:.0f} 秒）"
                        ) from None
                    logger.warning("shopify %s: 429; waiting %.0f sec", self.base, wait)
                    self._sleep(wait)
                    continue
                if status not in SERVER_ERRORS:
                    return r
            errors += 1
            if errors > self.retries:
                raise BlockedError(f"{status} が続いたため中断") from None
            delay = self.backoff * errors
            logger.warning("shopify %s: %s; waiting %.0f sec", self.base, status, delay)
            self._sleep(delay)

    def load_robots(self) -> Robots:
        r = self._get(f"{self.base}/robots.txt")
        text = r.content.decode("utf-8", errors="replace") if r.is_success else ""
        self.robots = Robots(text)
        delay = self.robots.max_delay((self.ua, *STRICT_AGENTS))
        if delay:
            self.min_interval = max(self.min_interval, delay)
        return self.robots

    def allowed(self, path: str) -> bool:
        if self.robots is None:
            return False
        url = f"{self.base}{path}"
        return self.robots.allows_all((self.ua, *STRICT_AGENTS), url)

    def get_json(self, path: str) -> JsonResponse:
        if not self.allowed(path):
            raise BlockedError(f"robots.txt で禁止: {path.split('?')[0]}")
        r = self._get(f"{self.base}{path}")
        data = None
        if r.status_code == 200:
            try:
                data = json.loads(r.content)
            except ValueError:
                data = None
        return JsonResponse(r.status_code, data, r.content)
