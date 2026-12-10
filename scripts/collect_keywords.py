"""ブランドIDが見つからないマスタのブランドを、ブランド名のキーワードで収集する（補助）。

収集の基本は店舗駆動（python -m collection collect）。新しいブランドは、そのブランドを扱う店舗を
shops.yaml に足して集める。これは Yahoo! にブランドが未登録の商品（例: HATSKI、EEL Products、
山と道）を、店舗を問わずに探すための補助。
- 検索: query=<ブランド名>、新品、1ブランド最大 --pages ページ（1ページ50件）
- 保存: マスタのブランドの商品（app/masters.py の keep_hit）だけ RAW（raw_products）に保存する
- 同じブランドは24時間以内なら取り直さない（--refresh で取り直す）
- 1件ずつ直列、間隔は最低3秒。収集・加工と同時には動かない（排他制御）
- 保存したら python -m collection process で加工済みマスターに反映する

docker compose run --rm app python scripts/collect_keywords.py
"""

import argparse
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml  # noqa: E402

from app.logging_setup import setup_logging  # noqa: E402
from app.masters import load_masters  # noqa: E402
from app.providers.base import (  # noqa: E402
    AuthenticationError,
    ProviderError,
    RateLimitError,
    SearchQuery,
    TransientError,
)
from collection.collectors.yahoo import Collector  # noqa: E402
from collection.context import open_context  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PAGE_SIZE = 50
INTERVAL = timedelta(hours=24)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=2)
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()
    setup_logging()
    brands = yaml.safe_load((ROOT / "config/brands.yaml").read_text(encoding="utf-8"))["brands"]
    ctx = open_context()
    collector = Collector(ctx.db, ctx.raw, ctx.provider(), ctx.cfg)
    keep = load_masters().keep_hit
    targets = [b for b in brands if not b.get("yahoo_brand_ids")]
    print(f"対象ブランド {len(targets)} 件（店舗は問わない）")
    skipped = total_saved = 0
    now = datetime.now(UTC)
    with ctx.lock():
        for b in targets:
            meta = f"keyword_completed:{b['name']}"
            last = ctx.db.meta(meta)
            if not args.refresh and last and now - datetime.fromisoformat(last) < INTERVAL:
                skipped += 1
                continue
            saved, start, ok = 0, 1, True
            for _ in range(args.pages):
                q = SearchQuery(
                    keyword=b["name"],
                    condition="new",
                    image_size=300,
                    results=PAGE_SIZE,
                    start=start,
                )
                try:
                    page = collector.fetch(q, hit_filter=keep)
                except RateLimitError:
                    print("429で停止。再開は15分後以降（Retry-Afterを優先）。")
                    return 2
                except (AuthenticationError, TransientError):
                    raise
                except ProviderError as e:
                    print(f"  {b['name']}: 失敗（{type(e).__name__}）")
                    ok = False
                    break
                saved += page.kept
                start += PAGE_SIZE
                if start > page.total:
                    break
            if ok:
                ctx.db.set_meta(meta, now.isoformat())
            total_saved += saved
            print(f"  {b['name']:<24} 保存 {saved} 件", flush=True)
    print(
        f"完了: API {ctx.provider().request_count} 回 / スキップ {skipped} ブランド / "
        f"RAW に保存 {total_saved} 件。続けて python -m collection process"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
