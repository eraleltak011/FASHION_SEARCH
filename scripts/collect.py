"""マスタの店舗 × マスタのブランドの商品を Yahoo! API から収集し、生JSONとDBに貯める（裏側の処理）。

画面（フロント）は API を呼ばず、ここで貯めたデータだけを検索する。

- 対象店舗: config/shops.yaml（2026-12-10 ユーザー指定の35店舗）
- 対象ブランド: config/brands.yaml で yahoo_brand_ids を確認済みのブランド
- 検索: seller_id=<店舗> & brand_id=<ブランドIDをカンマ区切りでOR> & 新品。1ページ50件
  ブランドIDは全部を1回でORに指定する（2026-12-10 実測: 134個でも20個ずつの合計と一致）。
  1つの条件で取れるのは約1000件までなので、超える場合はブランドを半分ずつに分けて取り直す
- 店舗IDが未確認の店舗は、最初に店舗IDだけで1件検索して実在を確認する
- 1件ずつ直列。間隔は最低3秒（YAHOO_MIN_INTERVAL_SEC で長くすることだけできる）
- 同じ条件を24時間以内に取得済みならスキップ（DBキャッシュ）。保存データは7日で自動削除
- 429 が続いたら中断する（再実行すれば、取得済みの分はキャッシュでスキップされる）

docker compose run --rm app python scripts/collect.py                 # すべて
docker compose run --rm app python scripts/collect.py --shops rococo  # 店舗を指定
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
from app.providers.yahoo import MAX_POSITION  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PAGE_SIZE = 50


def load() -> tuple[list[dict], list[int]]:
    shops = yaml.safe_load((ROOT / "config/shops.yaml").read_text(encoding="utf-8"))["shops"]
    brands = yaml.safe_load((ROOT / "config/brands.yaml").read_text(encoding="utf-8"))["brands"]
    ids = sorted({i for b in brands for i in b.get("yahoo_brand_ids") or []})
    return [s for s in shops if s.get("yahoo_seller_id")], ids


class Stop(Exception):
    pass


def pages(run, sid: str, ids: tuple[int, ...], sort: str | None = None) -> tuple[int, int]:
    """1つの条件で取れるところまでページをめくる。(総件数, 保存した件数)"""
    start, saved, total = 1, 0, 0
    while True:
        # API の制約: start + results <= 1000
        size = min(PAGE_SIZE, MAX_POSITION - start)
        if size <= 0:
            break
        q = SearchQuery(
            shop_id=sid,
            brand_ids=ids,
            condition="new",
            sort=sort,
            image_size=300,
            results=size,
            start=start,
        )
        out = run(q)
        total = out.total
        saved += len(out.products)
        start += size
        if start > total:
            break
    return total, saved


def collect_group(run, shop: dict, ids: tuple[int, ...], stats: dict) -> int:
    """取れる上限（約1000件）を超える場合は、ブランドを半分に分けて取り直す。

    1ブランドだけで上限を超える場合は、安い順と高い順で両端から取る（最大約2000件）。
    """
    sid = shop["yahoo_seller_id"]
    try:
        total, saved = pages(run, sid, ids)
        if total < MAX_POSITION:
            return saved
        if len(ids) > 1:
            mid = len(ids) // 2
            return collect_group(run, shop, ids[:mid], stats) + collect_group(
                run, shop, ids[mid:], stats
            )
        saved += pages(run, sid, ids, "+price")[1] + pages(run, sid, ids, "-price")[1]
        if total >= 2 * MAX_POSITION:
            stats["truncated"].append(f"{shop['name']} brand_id={ids[0]}（{total}件）")
        return saved
    except ProviderError as e:
        if isinstance(e, RateLimitError):
            raise
        print(f"  {shop['name']}: 失敗（{type(e).__name__}）")
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shops", nargs="*", help="対象の店舗ID（省略時はすべて）")
    args = ap.parse_args()
    setup_logging()
    service = get_service()
    shops, brand_ids = load()
    if args.shops:
        shops = [s for s in shops if s["yahoo_seller_id"] in set(args.shops)]
    print(
        f"店舗 {len(shops)} 件 × ブランドID {len(brand_ids)} 個、"
        f"間隔 {os.environ['YAHOO_MIN_INTERVAL_SEC']} 秒"
    )
    stats = {"api": 0, "cached": 0, "items": 0, "truncated": []}
    shop_check: dict[str, str] = {}

    def run(q: SearchQuery):
        try:
            out = service.search(q)
        except RateLimitError:
            raise Stop from None
        stats["api" if not out.cached else "cached"] += 1
        return out

    try:
        for s in shops:
            sid = s["yahoo_seller_id"]
            if not s.get("verified"):
                try:
                    probe = run(SearchQuery(shop_id=sid, results=1))
                except ProviderError as e:
                    shop_check[sid] = f"確認できず（{type(e).__name__}）"
                    continue
                # 保存ルールで probe の商品は落ちることがあるので total で判定
                ok = probe.total > 0
                shop_check[sid] = (
                    f"OK（商品数 {probe.total}）" if ok else "該当なし（商品0件。IDが違うか未出店）"
                )
                print(f"  店舗ID確認 {s['name']} ({sid}): {shop_check[sid]}", flush=True)
                if not ok:
                    continue
            shop_items = 0
            shop_items += collect_group(run, s, tuple(brand_ids), stats)
            stats["items"] += shop_items
            print(f"  {s['name']:<24} 保存 {shop_items} 件", flush=True)
    except Stop:
        print("429 が続いたため中断しました。10分以上あけて再実行してください。")
        print(stats, shop_check)
        return 2
    print(
        f"完了: API取得 {stats['api']} 回 / 保存済みでスキップ {stats['cached']} 回 / "
        f"保存した商品 {stats['items']} 件"
    )
    if stats["truncated"]:
        print("1000件の上限で打ち切り:", "、".join(stats["truncated"]))
    if shop_check:
        print("店舗ID確認:", shop_check)
    print(f"storage: {service.repo.stats()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
