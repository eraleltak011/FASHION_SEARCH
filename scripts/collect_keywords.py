"""ブランドIDが見つからないマスタのブランドを、ブランド名のキーワードで収集する（裏側の処理）。

Yahoo! でブランドが未登録の商品（例: HATSKI、EEL Products、山と道）は brand_id で検索できない。
- 検索: query=<ブランド名>、新品、1ブランド最大 --pages ページ（1ページ50件）
- 保存: 保存ルール（app/masters.py。ブランド名が商品名に含まれる等）に合うもの。店舗は問わない
  （IDのないブランドは35店舗以外の公式店・小さなセレクトで売られていることが多いため）
- --refresh: 24時間以内の取得済みでも取り直す（保存ルールを変えたとき用）
- 1件ずつ直列、間隔は最低3秒。同じ条件を24時間以内に取得済みならスキップ

docker compose run --rm app python scripts/collect_keywords.py
"""

import argparse
import os
import sys
from pathlib import Path

# 裏の収集は最低3秒あける（.env の画面用の値 1.5秒 が入っていても上書きする）
COLLECT_MIN_INTERVAL = 3.0
os.environ["YAHOO_MIN_INTERVAL_SEC"] = str(
    max(COLLECT_MIN_INTERVAL, float(os.environ.get("YAHOO_MIN_INTERVAL_SEC") or 0))
)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml  # noqa: E402

from app.logging_setup import setup_logging  # noqa: E402
from app.main import get_service  # noqa: E402
from app.providers.base import ProviderError, RateLimitError, SearchQuery  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PAGE_SIZE = 50


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=2)
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()
    setup_logging()
    brands = yaml.safe_load((ROOT / "config/brands.yaml").read_text(encoding="utf-8"))["brands"]
    service = get_service()  # 保存ルールは get_service の hit_filter（masters.keep_hit）
    targets = [b for b in brands if not b.get("yahoo_brand_ids")]
    print(f"対象ブランド {len(targets)} 件（店舗は問わない）")
    api = cached = total_saved = 0
    for b in targets:
        saved = 0
        start = 1
        for _ in range(args.pages):
            try:
                out = service.search(
                    SearchQuery(
                        keyword=b["name"],
                        condition="new",
                        image_size=300,
                        results=PAGE_SIZE,
                        start=start,
                    ),
                    refresh=args.refresh,
                )
            except RateLimitError:
                print("429 が続いたため中断しました。10分以上あけて再実行してください。")
                return 2
            except ProviderError as e:
                print(f"  {b['name']}: 失敗（{type(e).__name__}）")
                break
            api += not out.cached
            cached += out.cached
            saved += len(out.products)
            start += PAGE_SIZE
            if start > out.total:
                break
        total_saved += saved
        print(f"  {b['name']:<24} 保存 {saved} 件", flush=True)
    print(f"完了: API取得 {api} 回 / スキップ {cached} 回 / 保存した商品 {total_saved} 件")
    print(f"storage: {service.repo.stats()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
