"""brands.yaml / shops.yaml の未確認ID を Yahoo! API で確認する（1件ずつ直列、1.5秒間隔）。

- ブランド: query=<ブランド名> で検索し、brand.name が名前・別名と一致した brand.id を採用
- 店舗: reported_seller_id で seller_id 検索し、結果の seller.sellerId が一致すれば採用
- レスポンスは収集基盤（collection/）と同じく data/raw（生JSON）と RAW（raw_products）に保存する
  （7日で削除）。間隔は収集と同じ最低3秒。収集・加工と同時には動かない（排他制御）
- config はコンテナ内で読み取り専用のため、更新版を data/ に書き出す。確認してから config/ へ移す:

    docker compose run --rm app python scripts/verify_masters.py
    mv data/brands.yaml config/brands.yaml && mv data/shops.yaml config/shops.yaml

途中で止まっても、出力済みの data/*.yaml を入力にして再開できる（--from-data）。
"""

import argparse
import re
import sys
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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
TODAY = date.today().isoformat()


def key(text: str | None) -> str:
    t = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[^0-9a-z぀-ヿ一-鿿]", "", t)


def header_of(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    return "".join(line for line in lines if line.startswith("#"))


def dump(path: Path, header: str, doc: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        header + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=200),
        encoding="utf-8",
    )
    tmp.replace(path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-data", action="store_true", help="data/*.yaml から再開する")
    ap.add_argument("--limit", type=int, default=0, help="確認する件数の上限（0=すべて）")
    args = ap.parse_args()
    setup_logging()
    ctx = open_context()
    collector = Collector(ctx.db, ctx.raw, ctx.provider(), ctx.cfg)
    keep = load_masters().keep_hit

    def search(q: SearchQuery):
        return collector.fetch(q, hit_filter=keep)

    with ctx.lock():
        return run(args, search, ctx)


def run(args, search, ctx) -> int:

    src = ROOT / ("data" if args.from_data else "config")
    out_b, out_s = ROOT / "data" / "brands.yaml", ROOT / "data" / "shops.yaml"
    hb, hs = header_of(ROOT / "config/brands.yaml"), header_of(ROOT / "config/shops.yaml")
    brands_doc = yaml.safe_load((src / "brands.yaml").read_text(encoding="utf-8"))
    shops_doc = yaml.safe_load((src / "shops.yaml").read_text(encoding="utf-8"))

    def save() -> None:
        dump(out_b, hb, brands_doc)
        dump(out_s, hs, shops_doc)

    done = Counter()
    budget = args.limit or 10**9
    try:
        # ---------------------------------------------------------------- 店舗
        for s in shops_doc["shops"]:
            sid = s.get("reported_seller_id")
            if s.get("yahoo_seller_id") or not sid or s.get("api_check") or budget <= 0:
                continue
            budget -= 1
            try:
                out = search(SearchQuery(shop_id=sid, condition="new", results=30))
            except RateLimitError:
                raise
            except (AuthenticationError, TransientError):
                raise
            except ProviderError as e:
                s["api_check"] = f"{TODAY} 確認できず（{type(e).__name__}）"
                done["shop_ng"] += 1
                continue
            hit = next((p for p in out.products if p.shop and p.shop.shop_id == sid), None)
            if hit:
                s["yahoo_seller_id"] = sid
                s["verified"] = (
                    f"{TODAY} APIで確認（seller.name: {hit.shop.name}、商品数 {out.total}）"
                )
                s.pop("reported_seller_id")
                s.pop("api_check", None)
                done["shop_ok"] += 1
            else:
                s["api_check"] = f"{TODAY} 保存対象の新品から店舗IDを確認できず"
                done["shop_ng"] += 1
            print(f"shop  {s['name']:<24} {sid:<18} -> {'OK' if hit else 'NG'}", flush=True)
            save()

        # ---------------------------------------------------------------- ブランド
        for b in brands_doc["brands"]:
            if b.get("yahoo_brand_ids") or b.get("api_check") or b.get("phase0") or budget <= 0:
                continue
            budget -= 1
            try:
                out = search(SearchQuery(keyword=b["name"], condition="new", results=30))
            except RateLimitError:
                raise
            except (AuthenticationError, TransientError):
                raise
            except ProviderError as e:
                b["api_check"] = f"{TODAY} 確認できず（{type(e).__name__}）"
                done["brand_ng"] += 1
                continue
            wanted = {key(a) for a in [b["name"], *b.get("aliases", [])]}
            ids, other, sellers = Counter(), Counter(), Counter()
            for p in out.products:
                if p.brand_id and key(p.brand) in wanted:
                    ids[(p.brand_id, p.brand)] += 1
                    if p.shop and p.shop.shop_id:
                        sellers[p.shop.shop_id] += 1
                elif p.brand:
                    other[p.brand] += 1
            if ids:
                b["yahoo_brand_ids"] = sorted({i for i, _ in ids})
                names = "、".join(sorted({n for _, n in ids}))
                b["verified"] = f"{TODAY} APIで確認（brand.name: {names}、検索総件数 {out.total}）"
                b["seen_sellers"] = [s for s, _ in sellers.most_common(8)]
                b.pop("api_check", None)
                done["brand_ok"] += 1
            else:
                top = "、".join(n for n, _ in other.most_common(3)) or "なし"
                b["api_check"] = (
                    f"{TODAY} 一致するbrand.idなし（総件数 {out.total}、主なbrand: {top}）"
                )
                done["brand_ng"] += 1
            print(
                f"brand {b['name']:<28} total={out.total:<6} -> {b['yahoo_brand_ids'] or '-'}",
                flush=True,
            )
            save()
    except RateLimitError:
        print("429で停止。15分後以降に --from-data で再開（Retry-Afterを優先）。")
        save()
        print(dict(done))
        return 2
    save()
    print(f"done {dict(done)} requests={ctx.provider().request_count}")
    print("RAW に保存した分は python -m collection process で加工済みマスターに反映する")
    return 0


if __name__ == "__main__":
    sys.exit(main())
