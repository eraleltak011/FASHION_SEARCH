"""互換ラッパー: `python -m collection process --all`（API は呼ばない）。

保存済みの RAW から全件を機械加工し直す（マスタ・抽出ルールを変えた後）。

docker compose run --rm app python scripts/reclassify.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collection.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["process", "--all"]))
