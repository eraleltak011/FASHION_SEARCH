"""カテゴリID取得 API からメンズ・レディースのカテゴリ階層（2階層下まで）を取得し、
config/yahoo_categories.yaml に書き出す。

docker compose run --rm app python scripts/fetch_categories.py --out data/categories.yaml
mv data/categories.yaml config/yahoo_categories.yaml
（コンテナ内の config は読み取り専用のため、書き込み可能な data/ に出力してから移す）
リクエスト数: 2 + 中カテゴリ数（2026-12-10 時点で46件、1.5秒間隔の直列）。
同じURLを短時間に再送すると 429 でロックされるため、再実行は10分以上あけること。
"""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.categories import CATEGORIES_FILE, parse_category_json  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.logging_setup import setup_logging  # noqa: E402
from app.providers.yahoo import YahooShoppingProvider  # noqa: E402

ROOTS = [2495, 2494]  # メンズファッション, レディースファッション（2026-12-10 APIで確認）


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(CATEGORIES_FILE))
    out = Path(ap.parse_args().out)
    setup_logging()
    s = get_settings()
    roots = []
    with YahooShoppingProvider(
        s.require_yahoo_client_id(), min_interval=s.yahoo_min_interval_sec, max_retries=1
    ) as p:
        for root_id in ROOTS:
            current, mids = parse_category_json(p.category_json(root_id))
            node = {"id": current["id"], "name": current["name"], "children": []}
            for mid in mids:
                _, smalls = parse_category_json(p.category_json(mid["id"]))
                node["children"].append(
                    {
                        "id": mid["id"],
                        "name": mid["name"],
                        "children": [{"id": c["id"], "name": c["name"]} for c in smalls],
                    }
                )
                print(f"  {current['name']} > {mid['name']} ({len(smalls)})")
            roots.append(node)
        requests = p.request_count
    doc = {
        "source": "Yahoo!ショッピング カテゴリID取得API (V1/json/categorySearch)",
        "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "roots": roots,
    }
    header = "# 自動生成: scripts/fetch_categories.py（手で編集しない）\n"
    out.write_text(
        header + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    print(f"wrote {out} (requests={requests})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
