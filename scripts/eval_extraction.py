"""寸法抽出のカバー率と、取りこぼし・怪しい結果を表示する。

RAW（raw_products）の説明文を読むだけ（API・DB更新なし）。
  docker compose run --rm app python scripts/eval_extraction.py \\
      [--misses N] [--seed S]
  --misses N  寸法の語があるのに読めなかった説明文を、店舗ごとに最大 N 件表示
"""

import argparse
import random
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.extraction import _KEY_ALT, MEASURE_KEYS, clean_text, extract_all  # noqa: E402
from collection.context import open_context  # noqa: E402

WORDS = ("着丈", "身幅", "肩幅", "袖丈", "股下", "裾幅", "ウエスト", "わたり", "ワタリ")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--misses", type=int, default=0)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    random.seed(args.seed)

    with open_context().repo.connect() as conn:
        rows = conn.execute(
            "SELECT r.external_shop_id, p.product->>'measurements_status', r.name, r.headline, "
            "r.description FROM raw_products r LEFT JOIN products p "
            "ON p.source = r.provider AND p.source_product_id = r.product_id"
        ).fetchall()
    if not rows:
        print(
            "RAW（raw_products）が空です。"
            "旧データは移行（python -m collection migrate status）の後に使えます"
        )
        return 1

    stored = sum(1 for r in rows if r[1] == "found")
    found = unknown_size = with_word = 0
    fields: Counter[str] = Counter()
    odd: list[tuple[str, str, list[float]]] = []
    misses: dict[str, list[str]] = {}
    for shop, _st, name, head, desc in rows:
        ex = extract_all(name, head, desc)
        ms = ex.measurements
        text = clean_text(desc)
        has_word = any(w in text for w in WORDS)
        with_word += has_word
        if not ms:
            if has_word and args.misses:
                misses.setdefault(shop, []).append(text)
            continue
        found += 1
        unknown_size += ms[0].size == "不明"
        for m in ms:
            fields.update(f for f in MEASURE_KEYS if getattr(m, f) is not None)
        # サイズが大きくなるほど値も大きくなるはず。2回以上逆転していたら読み違いを疑う
        for f in ("length_cm", "chest_width_cm", "waist_cm"):
            v = [getattr(m, f) for m in ms if getattr(m, f) is not None]
            if len(v) >= 3 and sum(1 for a, b in zip(v, v[1:], strict=False) if b < a) >= 2:
                odd.append((shop, f, v))
                break

    n = len(rows) or 1
    print(f"商品 {len(rows)} 件")
    print(f"  DBに保存済みの寸法あり: {stored} ({stored / n:.1%})")
    print(f"  今のコードで読める:     {found} ({found / n:.1%})  うちサイズ不明 {unknown_size}")
    print(f"  説明文に寸法の語あり:   {with_word} ({with_word / n:.1%})")
    print(f"  項目別（サイズ行の数）: {dict(fields)}")
    print(f"  サイズ順に値が並ばない（要確認）: {len(odd)}")
    for o in odd[:10]:
        print("   ", o)
    for shop, texts in sorted(misses.items(), key=lambda x: -len(x[1])):
        print(f"\n### {shop}（取りこぼし {len(texts)} 件）")
        for t in random.sample(texts, min(args.misses, len(texts))):
            m = re.search(_KEY_ALT, t)
            s = max(0, (m.start() if m else 0) - 80)
            print("  ", repr(t[s : s + 260]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
