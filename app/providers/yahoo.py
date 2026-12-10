"""Yahoo!ショッピング 商品検索API（v3）クライアント。

公式仕様: https://developer.yahoo.co.jp/webapi/shopping/v3/itemsearch.html （2026-12-10 確認）
- GET https://shopping.yahooapis.jp/ShoppingWebService/V3/itemSearch
- 認証: クエリパラメータ appid（Client ID）
- 利用制限: 1クエリ/秒、1日 50,000 リクエスト / Client ID
- start + results <= 1000

セキュリティ上の注意:
- appid はリクエストURLに含まれるため、URL・httpx の例外・httpx のログを外に出さない。
  httpx は INFO レベルでリクエストURLをログ出力するので WARNING に下げている。
- 例外は `from None` で httpx の例外連鎖を切り、メッセージから Client ID を除去する。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError

from app.models.product import Availability, Product, Shop
from app.providers.base import (
    AuthenticationError,
    BadRequestError,
    InvalidResponseError,
    ProviderError,
    RateLimitError,
    SearchQuery,
    SearchResult,
    TransientError,
)

ENDPOINT = "https://shopping.yahooapis.jp/ShoppingWebService/V3/itemSearch"
# カテゴリID取得 API（v1, JSON）: https://developer.yahoo.co.jp/webapi/shopping/shopping/v1/categorysearch.html
CATEGORY_ENDPOINT = "https://shopping.yahooapis.jp/ShoppingWebService/V1/json/categorySearch"
# 商品コード検索（商品詳細, v1, JSON）: https://developer.yahoo.co.jp/webapi/shopping/shopping/v1/itemlookup.html
# itemcode を繰り返すとまとめて返る（2026-12-10 実測。1回 20件まで。仕様書には記載なし）
ITEM_LOOKUP_ENDPOINT = "https://shopping.yahooapis.jp/ShoppingWebService/V1/json/itemLookup"
ITEM_LOOKUP_MAX = 20
PROVIDER_NAME = "yahoo"
MAX_POSITION = 1000  # start + results の上限（公式仕様）
RETRYABLE_STATUS = {500, 502, 503, 504}
BACKOFF_BASE_SEC = 2.0
BACKOFF_MAX_SEC = 30.0
# 429 は「同一URLへの短時間の集中」で発生し、一定時間ロックされることを実測で確認した。
# 短い間隔で同じURLを再送するとロックが延びるおそれがあるため、長めに待つ。
RATE_LIMIT_BACKOFF_SEC = 30.0
RATE_LIMIT_BACKOFF_MAX_SEC = 120.0

logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


# ---------------------------------------------------------------------------
# レスポンスの型（必要な項目のみ。未知の項目は無視し、欠損は None を許容）
# ---------------------------------------------------------------------------
class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class YImage(_Lenient):
    small: str | None = None
    medium: str | None = None


class YExImage(_Lenient):
    url: str | None = None
    width: int | None = None
    height: int | None = None


class YIdName(_Lenient):
    id: int | None = None
    name: str | None = None
    depth: int | None = None


class YSeller(_Lenient):
    seller_id: str | None = Field(default=None, alias="sellerId")
    name: str | None = None
    url: str | None = None
    is_best_seller: bool | None = Field(default=None, alias="isBestSeller")


class YPriceLabel(_Lenient):
    """priceLabel（仕様 2026-12-10 確認。docs/api-specification.md）"""

    taxable: bool | None = None  # 税込み価格かどうか
    default_price: int | None = Field(default=None, alias="defaultPrice")  # 通常価格
    discounted_price: int | None = Field(default=None, alias="discountedPrice")  # セール価格
    fixed_price: int | None = Field(
        default=None, alias="fixedPrice"
    )  # 定価（メーカー小売希望価格）
    period_start: int | None = Field(
        default=None, alias="periodStart"
    )  # セール期間開始（UNIX時刻）
    period_end: int | None = Field(default=None, alias="periodEnd")  # セール期間終了（UNIX時刻）


class YHit(_Lenient):
    index: int | None = None
    name: str | None = None
    description: str | None = None
    head_line: str | None = Field(default=None, alias="headLine")
    url: str | None = None
    code: str | None = None
    condition: str | None = None
    in_stock: bool | None = Field(default=None, alias="inStock")
    jan_code: str | None = Field(default=None, alias="janCode")
    price: int | None = None
    price_label: YPriceLabel | None = Field(default=None, alias="priceLabel")
    image: YImage | None = None
    ex_image: YExImage | None = Field(default=None, alias="exImage")
    genre_category: YIdName | None = Field(default=None, alias="genreCategory")
    parent_genre_categories: list[YIdName] = Field(
        default_factory=list, alias="parentGenreCategories"
    )
    brand: YIdName | None = None
    parent_brands: list[YIdName] = Field(default_factory=list, alias="parentBrands")
    seller: YSeller | None = None


class YSearchResponse(_Lenient):
    total_results_available: int = Field(alias="totalResultsAvailable")
    total_results_returned: int = Field(alias="totalResultsReturned")
    # 仕様表は firstResultsPosition、サンプルは firstResultPosition と表記揺れがあるため両対応
    first_results_position: int = Field(
        default=1,
        validation_alias=AliasChoices("firstResultsPosition", "firstResultPosition"),
    )
    hits: list[YHit] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 補助
# ---------------------------------------------------------------------------
class RateLimiter:
    """直前のリクエストから min_interval 秒空ける単純な制御（並列リクエストはしない前提）。"""

    def __init__(
        self,
        min_interval: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        now = self._clock()
        if self._last is not None:
            remaining = self.min_interval - (now - self._last)
            if remaining > 0:
                self._sleep(remaining)
        self._last = self._clock()


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def _error_message(response: httpx.Response, secret: str) -> str:
    """公式エラー形式 {"Error": {"Message": "..."}} からメッセージを取り出す。"""
    try:
        body = response.json()
        msg = body.get("Error", {}).get("Message") if isinstance(body, dict) else None
    except (json.JSONDecodeError, ValueError):
        msg = None
    msg = str(msg) if msg else "(no message)"
    return _redact(msg[:200], secret)


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# クライアント
# ---------------------------------------------------------------------------
class YahooShoppingProvider:
    name = PROVIDER_NAME

    def __init__(
        self,
        client_id: str,
        *,
        timeout: float = 10.0,
        min_interval: float = 1.5,
        max_retries: int = 2,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not client_id:
            raise ValueError("client_id is required")
        if min_interval < 1.0:
            raise ValueError("min_interval must be >= 1.0 sec (公式上限 1クエリ/秒)")
        self._client_id = client_id
        self._max_retries = max_retries
        self._sleep = sleep
        self._rate = RateLimiter(min_interval, clock=clock, sleep=sleep)
        self._http = http_client or httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "fashion-search-phase0/0.0.1"},
        )
        self.request_count = 0  # 実際に送信したHTTPリクエスト数（検証記録用）
        # Webアプリから同時に呼ばれても、Yahoo! へのリクエストは常に直列・間隔を空けて送る
        self._lock = threading.Lock()

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> YahooShoppingProvider:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- パラメータ組み立て ------------------------------------------------
    @staticmethod
    def build_params(query: SearchQuery) -> dict[str, str]:
        if query.results < 1:
            raise ValueError("results must be >= 1")
        if query.start < 1:
            raise ValueError("start must be >= 1")
        if query.start + query.results > MAX_POSITION:
            raise ValueError(f"start + results must be <= {MAX_POSITION}")
        params: dict[str, str] = {"results": str(query.results), "start": str(query.start)}
        if query.keyword:
            params["query"] = query.keyword
        if query.brand_ids:
            params["brand_id"] = ",".join(str(b) for b in query.brand_ids)
        if query.category_ids:
            params["genre_category_id"] = ",".join(str(c) for c in query.category_ids)
        if query.shop_id:
            params["seller_id"] = query.shop_id
        if query.condition:
            params["condition"] = query.condition
        if query.in_stock is not None:
            params["in_stock"] = "true" if query.in_stock else "false"
        if query.price_from is not None:
            params["price_from"] = str(query.price_from)
        if query.price_to is not None:
            params["price_to"] = str(query.price_to)
        if query.sort:
            params["sort"] = query.sort
        if query.image_size is not None:
            if query.image_size not in (76, 106, 132, 146, 300, 600):
                raise ValueError("image_size must be one of 76/106/132/146/300/600")
            params["image_size"] = str(query.image_size)
        return params

    # -- 送信 -------------------------------------------------------------
    def search_raw(self, query: SearchQuery) -> tuple[YSearchResponse, float]:
        """型検証済みレスポンスと所要時間(ms)を返す。"""
        _, parsed, ms = self.search_with_json(query)
        return parsed, ms

    def search_with_json(self, query: SearchQuery) -> tuple[dict[str, Any], YSearchResponse, float]:
        """(生JSON, 型検証済みレスポンス, 所要時間ms)。生JSONの保存は呼び出し側の責任。"""
        params = self.build_params(query)
        with self._lock:
            data, elapsed_ms = self._send(params)
        return data, self._validate(data), elapsed_ms

    def category_json(self, category_id: int) -> dict[str, Any]:
        """カテゴリID取得 API の生JSON（指定カテゴリと直下の子カテゴリ）。"""
        if category_id < 1:
            raise ValueError("category_id must be >= 1")
        with self._lock:
            data, _ = self._send(
                {"category_id": str(category_id)}, url=CATEGORY_ENDPOINT, label="categorySearch"
            )
        return data

    def item_lookup_json(self, codes: list[str]) -> dict[str, Any]:
        """商品詳細 API の生JSON（responsegroup=large。説明文・サイズ別在庫を含む）。

        codes は「ストアID_ストア商品コード」（itemSearch の code）。1回 ITEM_LOOKUP_MAX 件まで。
        """
        if not codes or len(codes) > ITEM_LOOKUP_MAX:
            raise ValueError(f"codes must be 1..{ITEM_LOOKUP_MAX}")
        params = [("itemcode", c) for c in codes] + [("responsegroup", "large")]
        with self._lock:
            data, _ = self._send(params, url=ITEM_LOOKUP_ENDPOINT, label="itemLookup")
        return data

    def _send(
        self,
        params: dict[str, str] | list[tuple[str, str]],
        url: str = ENDPOINT,
        label: str = "itemSearch",
    ) -> tuple[dict[str, Any], float]:
        attempt = 0
        while True:
            self._rate.wait()
            started = time.perf_counter()
            try:
                self.request_count += 1
                pairs = list(params.items()) if isinstance(params, dict) else list(params)
                response = self._http.get(url, params=[*pairs, ("appid", self._client_id)])
            except httpx.TimeoutException:
                err: ProviderError = TransientError("Yahoo API request timed out")
            except httpx.TransportError as e:
                err = TransientError(f"Yahoo API connection error: {type(e).__name__}")
            else:
                elapsed_ms = (time.perf_counter() - started) * 1000
                logger.info(
                    "yahoo %s status=%s elapsed_ms=%.0f params=%s",
                    label,
                    response.status_code,
                    elapsed_ms,
                    params if isinstance(params, dict) else f"{len(params)} pairs",  # appid なし
                )
                status = response.status_code
                if status == 200:
                    return self._json(response), elapsed_ms
                msg = _error_message(response, self._client_id)
                if status in (401, 403):
                    raise AuthenticationError(
                        f"Yahoo API authentication/permission error ({status}): {msg}", status
                    ) from None
                if status == 400:
                    raise BadRequestError(f"Yahoo API bad request (400): {msg}", status) from None
                if status == 429:
                    err = RateLimitError(f"Yahoo API rate limited (429): {msg}", status)
                elif status in RETRYABLE_STATUS:
                    err = TransientError(f"Yahoo API server error ({status}): {msg}", status)
                else:
                    raise ProviderError(f"Yahoo API error ({status}): {msg}", status) from None

                if attempt < self._max_retries:
                    if status == 429:
                        self._backoff_rate_limited(attempt, _retry_after(response))
                    else:
                        self._backoff(attempt, None)
                    attempt += 1
                    continue
                raise err from None

            # 例外系（タイムアウト・通信断）
            if attempt < self._max_retries:
                logger.warning("yahoo %s transient failure: %s (retrying)", label, err)
                self._backoff(attempt, None)
                attempt += 1
                continue
            raise err from None

    def _backoff(self, attempt: int, retry_after: float | None) -> None:
        delay = retry_after if retry_after is not None else BACKOFF_BASE_SEC * (2**attempt)
        self._sleep(min(delay, BACKOFF_MAX_SEC))

    def _backoff_rate_limited(self, attempt: int, retry_after: float | None) -> None:
        delay = min(RATE_LIMIT_BACKOFF_SEC * (2**attempt), RATE_LIMIT_BACKOFF_MAX_SEC)
        if retry_after is not None:
            delay = max(delay, retry_after)
        logger.warning("yahoo rate limited (429); waiting %.0f sec", delay)
        self._sleep(delay)

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            data: Any = response.json()
        except (json.JSONDecodeError, ValueError):
            raise InvalidResponseError("Yahoo API returned invalid JSON", 200) from None
        if not isinstance(data, dict):
            raise InvalidResponseError("Yahoo API returned unexpected JSON type", 200)
        return data

    @staticmethod
    def _validate(data: dict[str, Any]) -> YSearchResponse:
        try:
            return YSearchResponse.model_validate(data)
        except ValidationError as e:
            fields = sorted({".".join(str(p) for p in err["loc"]) for err in e.errors()})
            raise InvalidResponseError(
                f"Yahoo API response did not match expected schema: {fields[:5]}", 200
            ) from None

    def search(self, query: SearchQuery) -> SearchResult:
        resp, elapsed_ms = self.search_raw(query)
        fetched_at = datetime.now(UTC)
        return SearchResult(
            provider=self.name,
            total_available=resp.total_results_available,
            returned=resp.total_results_returned,
            first_position=resp.first_results_position,
            products=[to_product(h, fetched_at) for h in resp.hits],
            elapsed_ms=elapsed_ms,
        )


def to_product(hit: YHit, fetched_at: datetime | None = None) -> Product:
    """APIの構造化項目だけを写す。説明文の解析は app/extraction.py で別途行う。"""
    seller = hit.seller
    shop = Shop(shop_id=seller.seller_id, name=seller.name, url=seller.url) if seller else None
    source_id = None
    if seller and seller.seller_id and hit.code:
        source_id = f"{seller.seller_id}_{hit.code}"
    image_url = (hit.ex_image.url if hit.ex_image else None) or (
        hit.image.medium if hit.image else None
    )
    condition = hit.condition if hit.condition in ("new", "used") else None
    category_path = [c.name for c in hit.parent_genre_categories if c.name]
    if hit.genre_category and hit.genre_category.name:
        category_path.append(hit.genre_category.name)
    return Product(
        source=PROVIDER_NAME,
        source_product_id=source_id,
        brand=hit.brand.name if hit.brand and hit.brand.name else None,
        brand_id=hit.brand.id if hit.brand and hit.brand.id else None,
        product_name=hit.name or None,
        jan_code=hit.jan_code or None,
        category=hit.genre_category.name if hit.genre_category else None,
        category_id=hit.genre_category.id if hit.genre_category else None,
        category_path=category_path,
        price=hit.price,
        condition=condition,  # type: ignore[arg-type]
        shop=shop,
        product_url=hit.url or None,
        image_url=image_url,
        availability=Availability(item_in_stock=hit.in_stock),
        fetched_at=fetched_at,
    )
