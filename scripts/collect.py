"""互換ラッパー: `python -m collection collect` を呼ぶ（店舗駆動の収集）。

docker compose run --rm app python scripts/collect.py                 # 収集の時期が来た全店舗
docker compose run --rm app python scripts/collect.py --shops rococo  # 店舗を指定
新しい使い方は collection/README.md を参照。
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collection.cli import main  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--shops", nargs="*", help="対象の店舗ID（省略時はすべて）")
    ap.add_argument("--force", action="store_true", help="interval_hours を無視する")
    args = ap.parse_args()
    argv = ["collect"] + (["--shop", *args.shops] if args.shops else [])
    sys.exit(main(argv + (["--force"] if args.force else [])))
