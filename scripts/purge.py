"""保持期間（RETENTION_DAYS, 既定7日）を過ぎた DB レコードと生JSONを削除する。

アプリ起動中は1時間ごとに自動実行される。手動実行:
docker compose run --rm app python scripts/purge.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402
from app.logging_setup import setup_logging  # noqa: E402
from app.main import get_service  # noqa: E402


def main() -> int:
    setup_logging()
    days = get_settings().retention_days
    counts = get_service().purge(days)
    print(f"retention_days={days} removed={counts}")
    print(f"storage: {get_service().repo.stats()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
