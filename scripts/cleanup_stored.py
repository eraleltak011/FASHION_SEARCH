"""保存済みデータから不要なものを削除する（API は呼ばない）。

2026-12-10 ユーザー判断で削除するもの:
  1. ブランド・店舗・キーワードのどれも指定していない検索（カテゴリだけ等）の結果
     → 検索記録・生JSONファイル・その検索でしか出てこない商品
  2. マスタにないブランドの商品（ブランド不明で、商品名にマスタのブランド名もないものを含む）
     → DB の商品と、残す生JSONファイル内の該当 hit（app/masters.py の keep_product で判定）

docker compose run --rm app python scripts/cleanup_stored.py          # 件数だけ表示
docker compose run --rm app python scripts/cleanup_stored.py --apply  # 削除する

（2026-12-10 の一度きりの掃除用。収集基盤に移行した後は、掲載しなくなった商品の削除は
 `python -m collection maintenance --remove-unpublished` で行う）
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.masters import load_masters  # noqa: E402
from collection.context import open_context  # noqa: E402

CONDITION_KEYS = ("query", "brand_id", "seller_id")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    apply = ap.parse_args().apply
    masters = load_masters()
    svc = open_context()
    raw_root = svc.raw.root

    with svc.repo.connect() as conn, conn.transaction():
        reqs = conn.execute("SELECT id, params, raw_path FROM search_requests").fetchall()
        no_cond = [(i, p, path) for i, p, path in reqs if not any(p.get(k) for k in CONDITION_KEYS)]
        no_cond_ids = [i for i, _, _ in no_cond]
        # 条件なし検索でしか出てこない商品
        only_no_cond = conn.execute(
            """
            SELECT p.source, p.source_product_id FROM products p
            WHERE EXISTS (SELECT 1 FROM search_results r WHERE r.source = p.source
                          AND r.source_product_id = p.source_product_id
                          AND r.request_id = ANY(%s))
              AND NOT EXISTS (SELECT 1 FROM search_results r WHERE r.source = p.source
                          AND r.source_product_id = p.source_product_id
                          AND NOT (r.request_id = ANY(%s)))
            """,
            (no_cond_ids, no_cond_ids),
        ).fetchall()
        rows = conn.execute("SELECT source, source_product_id, raw_hit FROM products").fetchall()
        brand_drop = [(s, i) for s, i, hit in rows if not masters.keep_hit(hit)]
        targets = set(map(tuple, only_no_cond)) | set(brand_drop)

        print(f"条件なしの検索: {len(no_cond)} 件")
        for _, p, path in no_cond:
            print(f"  - {json.dumps(p, ensure_ascii=False)}  ({path})")
        print(f"条件なしの検索でしか出てこない商品: {len(only_no_cond)} 件")
        print(f"マスタにないブランド（ブランド不明を含む）の商品: {len(brand_drop)} 件")
        print(f"削除する商品（重複除く）: {len(targets)} 件")

        if not apply:
            print("（--apply なし: 何も削除していません）")
            return 0
        conn.execute("DELETE FROM search_requests WHERE id = ANY(%s)", (no_cond_ids,))
        for src, sid in targets:
            conn.execute(
                "DELETE FROM products WHERE source = %s AND source_product_id = %s", (src, sid)
            )

    removed_files = 0
    for _, _, path in no_cond:
        if path and (raw_root / path).exists():
            (raw_root / path).unlink()
            removed_files += 1
    # 残す生JSONから、保存対象外の hit を取り除く
    rewritten = dropped = 0
    for f in svc.raw.iter_files():
        doc = json.loads(f.read_text(encoding="utf-8"))
        hits = doc["response"].get("hits") or []
        kept = [h for h in hits if not isinstance(h, dict) or masters.keep_hit(h)]
        n = len(hits) - len(kept)
        doc["response"]["hits"] = kept
        if n:
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            tmp.replace(f)
            rewritten += 1
            dropped += n
    print(
        f"削除: 検索記録 {len(no_cond)} 件、商品 {len(targets)} 件、生JSON {removed_files} ファイル"
    )
    print(f"生JSONから除いた hit: {dropped} 件（{rewritten} ファイルを書き換え）")
    print(f"storage: {svc.repo.stats()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
