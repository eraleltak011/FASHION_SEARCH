"""重複まとめの未確定候補を確認し、判断を記録する（DBだけ。Yahoo! API は呼ばない）。

  一覧:   docker compose run --rm app python scripts/group_review.py list [--limit 20] [--offset 0]
  判断:   docker compose run --rm app python scripts/group_review.py decide A B same|different \
              [--by claude|user] [--note "理由"]
  まとめて判断（1行に "A B same|different 理由" ）:
          docker compose run --rm -T app python scripts/group_review.py \\
              decide-file - < decisions.txt
判断のあとに scripts/group_products.py を実行すると、グループに反映される。
新しい作業口（入力ハッシュの確認・重複防止つき）: python -m collection review list --type grouping
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collection.context import open_context  # noqa: E402

DECISIONS = ("same", "different")


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--limit", type=int, default=20)
    ls.add_argument("--offset", type=int, default=0)
    ls.add_argument("--json", action="store_true")
    d = sub.add_parser("decide")
    d.add_argument("a")
    d.add_argument("b")
    d.add_argument("decision", choices=DECISIONS)
    d.add_argument("--by", default="claude", choices=("claude", "user"))
    d.add_argument("--note")
    f = sub.add_parser("decide-file")
    f.add_argument("path")
    f.add_argument("--by", default="claude", choices=("claude", "user"))
    args = ap.parse_args()
    repo = open_context().repo

    if args.cmd == "list":
        total, items = repo.pending_candidates(args.limit, args.offset)
        if args.json:
            print(json.dumps({"total": total, "candidates": items}, ensure_ascii=False, indent=1))
            return 0
        print(f"未確定の候補 {total} 組（{args.offset + 1}〜{args.offset + len(items)} を表示）")
        for c in items:
            print(f"\n[{c['score']:.2f} {c['reason']}]")
            for side in ("a", "b"):
                p = c[side] or {}
                print(
                    f"  {side}: {p.get('key')} | {p.get('brand')} | {p.get('model')} | "
                    f"¥{p.get('price')} | {p.get('shop')}\n"
                    f"     {p.get('name')}\n     {p.get('url')}"
                )
        return 0

    if args.cmd == "decide":
        repo.save_decision(args.a, args.b, args.decision, args.by, args.note)
        print(f"記録しました: {args.a} {args.b} {args.decision}")
        return 0

    text = sys.stdin.read() if args.path == "-" else Path(args.path).read_text(encoding="utf-8")
    n = 0
    for line in text.splitlines():
        parts = line.split(maxsplit=3)
        if len(parts) < 3 or line.lstrip().startswith("#"):
            continue
        if parts[2] not in DECISIONS:
            print(f"スキップ（判断が same/different でない）: {line}")
            continue
        repo.save_decision(
            parts[0], parts[1], parts[2], args.by, parts[3] if len(parts) > 3 else None
        )
        n += 1
    print(f"記録しました: {n} 件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
