"""DB に保存済みの raw_hit から、独自カテゴリ・抽出結果を作り直す（Yahoo! API は呼ばない）。

config/category_master.yaml や app/extraction.py を編集したあとに実行する。
docker compose run --rm app python scripts/reclassify.py [--after ID]
  ID（source_product_id）の順に500件ずつ反映する。途中で止めても --after で続きから再開できる。
"""

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.category_master import get_master  # noqa: E402
from app.logging_setup import setup_logging  # noqa: E402
from app.main import get_service  # noqa: E402
from app.normalize import build_product  # noqa: E402
from app.providers.yahoo import YHit  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--after", default=None, help="この source_product_id の次から再開")
    args = ap.parse_args()
    setup_logging()
    master = get_master()
    service = get_service()
    matched: Counter[str] = Counter()

    def convert(raw_hit: dict):
        p = build_product(YHit.model_validate(raw_hit), master=master)
        if p.own_category:
            matched[p.own_category.matched_by.split(":")[0]] += 1
        return p

    def progress(done: int, last: str) -> None:
        print(f"  {done} 件反映（最後のID {last}）", flush=True)

    n = service.repo.reclassify(convert, after=args.after, progress=progress)
    counts = service.repo.category_counts()
    print(f"reclassified {n} products  (matched_by: {dict(matched)})")
    for cid in master.nodes:
        if counts.get(cid):
            print(f"  {' > '.join(master.path(cid))}: {counts[cid]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
