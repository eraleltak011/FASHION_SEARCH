"""Yahoo!ショッピング商品検索APIの疎通確認（1リクエストのみ）。

docker compose run --rm app python scripts/check_connection.py
"""

import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import MissingCredentialsError, get_settings  # noqa: E402
from app.logging_setup import setup_logging  # noqa: E402
from app.providers.base import AuthenticationError, ProviderError, SearchQuery  # noqa: E402
from app.providers.yahoo import ENDPOINT, YahooShoppingProvider  # noqa: E402


def main() -> int:
    setup_logging()
    print("API provider: Yahoo Shopping")
    settings = get_settings()
    try:
        client_id = settings.require_yahoo_client_id()
    except MissingCredentialsError as e:
        print(f"Authentication: NOT CONFIGURED ({e})")
        print("Result: FAILED")
        return 2

    host = urlparse(ENDPOINT).hostname or ""
    try:
        addrs = {a[4][0] for a in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)}
        print(f"DNS: OK ({host} -> {len(addrs)} address(es))")
    except OSError as e:
        print(f"DNS: FAILED ({type(e).__name__})")
        print("Result: FAILED")
        return 1

    query = SearchQuery(keyword="STILL BY HAND パンツ", results=5, condition="new", in_stock=True)
    with YahooShoppingProvider(
        client_id,
        timeout=settings.yahoo_timeout_sec,
        min_interval=settings.yahoo_min_interval_sec,
        max_retries=0,  # 疎通確認では再試行しない
    ) as provider:
        try:
            result = provider.search(query)
        except AuthenticationError as e:
            print("Authentication: FAILED")
            print(f"HTTP status: {e.status_code}")
            print(f"Error: {e}")
            print("Result: FAILED")
            return 1
        except ProviderError as e:
            print(f"HTTP status: {e.status_code}")
            print(f"Error: {e}")
            print("Result: FAILED")
            return 1

    print("HTTPS: OK")
    print("Authentication: OK")
    print("HTTP status: 200")
    print(f"Response time: {result.elapsed_ms:.0f} ms")
    print(f"Total results: {result.total_available}")
    print(f"Fetched items: {len(result.products)}")
    for p in result.products:
        shop = p.shop.name if p.shop else None
        print(f"  - [{p.brand}] {(p.product_name or '')[:50]} / {p.price}円 / {shop}")
    print("Result: SUCCESS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
