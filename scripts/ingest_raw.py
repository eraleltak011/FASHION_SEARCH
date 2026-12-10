"""互換ラッパー: `python -m collection ingest-raw`（API は呼ばない）。

data/raw の生JSONを RAW（raw_products）に取り込み直す。続けて process を実行する。

docker compose run --rm app python scripts/ingest_raw.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collection.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["ingest-raw"]))
