"""互換ラッパー: `python -m collection maintenance --apply`（API は呼ばない）。

保持期間を過ぎたデータを削除する。件数の確認だけなら python -m collection maintenance。

docker compose run --rm app python scripts/purge.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collection.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["maintenance", "--apply"]))
