"""互換ラッパー: `python -m collection group --force`（API は呼ばない）。

同じ商品の出品をグループにまとめ直す。

docker compose run --rm app python scripts/group_products.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collection.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["group", "--force"]))
