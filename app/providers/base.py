"""取得元（Provider）共通の型と例外。

楽天など取得元を追加するときは、ProductProvider を満たすクラスを
providers/ 配下に追加する。抽象化は今回必要な最小限にとどめている。
"""

from dataclasses import dataclass
from typing import Literal, Protocol

from app.models.product import Product


@dataclass(frozen=True)
class SearchQuery:
    """取得元に依存しない検索条件。取得元が対応しない条件は無視せず ValueError にする。"""

    keyword: str | None = None
    brand_ids: tuple[int, ...] = ()
    category_ids: tuple[int, ...] = ()
    shop_id: str | None = None
    condition: Literal["new", "used"] | None = None
    in_stock: bool | None = None
    price_from: int | None = None
    price_to: int | None = None
    sort: str | None = None
    image_size: int | None = None  # Yahoo: 76/106/132/146/300/600（exImage のサイズ）
    results: int = 20
    start: int = 1


@dataclass(frozen=True)
class SearchResult:
    provider: str
    total_available: int
    returned: int
    first_position: int
    products: list[Product]
    elapsed_ms: float


class ProviderError(Exception):
    """取得元APIのエラー。メッセージに認証情報やリクエストURLを含めないこと。"""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AuthenticationError(ProviderError):
    """認証・権限エラー（401/403）。再試行しない。"""


class RateLimitError(ProviderError):
    """レート制限（429）。再試行上限に達した場合に送出。"""


class BadRequestError(ProviderError):
    """リクエスト不正（400）。再試行しない。"""


class TransientError(ProviderError):
    """5xx・タイムアウト・通信断。再試行上限に達した場合に送出。"""


class InvalidResponseError(ProviderError):
    """JSON解析失敗・想定外の構造。"""


class ProductProvider(Protocol):
    name: str

    def search(self, query: SearchQuery) -> SearchResult: ...
