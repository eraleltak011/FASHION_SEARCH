"""ブランド・店舗・データ品質・検索シナリオの調査（少量・直列リクエスト）。

docker compose run --rm app python scripts/investigate_products.py [--samples N]

- 生レスポンスはメモリ上でのみ扱い、ファイル・DB・Gitには保存しない。
- 出力は集計値（件数・率・店舗名・ブランドID等）のみ。--samples 指定時のみ、
  抽出ロジック確認用に説明文の短い抜粋を標準出力へ表示する（保存はしない）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from statistics import median

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402
from app.extraction import clean_text, extract_all  # noqa: E402
from app.logging_setup import setup_logging  # noqa: E402
from app.providers.base import ProviderError, SearchQuery  # noqa: E402
from app.providers.yahoo import YahooShoppingProvider, YHit  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RESULTS_PER_BRAND = 50


PHASE0_SHOPS = {
    "ROCOCO",
    "CROUKA",
    "ARKnets",
    "Golden State",
    "SOUTH STORE",
    "WOODY HOUSE",
    "COTYLE",
    "Fuzz",
    "ZOZOTOWN",
}


def norm(s: str | None) -> str:
    return re.sub(r"[\s.\-_/・]", "", (s or "")).lower()


def brand_matches(hit: YHit, aliases: list[str]) -> tuple[bool, bool]:
    """(brandフィールドが完全一致, 商品名にブランド表記を単語として含む)

    部分一致にすると「ARAN」が「aran WOOLLEN MILLS」や「コラントッテ」に一致してしまうため、
    brand フィールドは正規化後の完全一致、商品名は前後が英数字でない場合だけ一致とする。
    """
    keys = {norm(a) for a in aliases}
    names = [hit.brand.name if hit.brand else None] + [b.name for b in hit.parent_brands]
    by_field = any(n and norm(n) in keys for n in names)
    name = (hit.name or "").lower()
    by_name = False
    for a in aliases:
        a_l = a.lower()
        if re.fullmatch(r"[\x00-\x7f]+", a_l):
            pat = rf"(?<![a-z0-9]){re.escape(a_l)}(?![a-z0-9])"
            by_name = by_name or re.search(pat, name) is not None
        # カタカナ表記は他の語の一部になりやすい（例: アラン）ので名前一致には使わない
    return by_field, by_name


class Investigator:
    def __init__(self, provider: YahooShoppingProvider, samples: int) -> None:
        self.p = provider
        self.samples = samples
        self.brand_hits: dict[str, list[YHit]] = {}  # ブランド一致した商品（品質調査用）
        self.all_hits: list[YHit] = []
        self.errors: list[str] = []
        self.elapsed: list[float] = []
        # 同一条件の再送を避けるための、この実行中だけのメモ（ファイルには保存しない）。
        # 同一URLへの短時間の再送が 429 の原因になることを実測で確認したため。
        self._memo: dict[SearchQuery, tuple[int, list[YHit]]] = {}

    def run(self, q: SearchQuery) -> tuple[int, list[YHit]] | None:
        if q in self._memo:
            return self._memo[q]
        try:
            resp, ms = self.p.search_raw(q)
        except ProviderError as e:
            self.errors.append(f"{q}: {e}")
            print(f"  ! error: {e}")
            return None
        self.elapsed.append(ms)
        self.all_hits += resp.hits
        self._memo[q] = (resp.total_results_available, resp.hits)
        return self._memo[q]

    # ---------------------------------------------------------------- brands
    def brands(self, targets: list[dict]) -> list[dict]:
        rows = []
        for t in targets:
            name, aliases = t["name"], t["aliases"]
            print(f"\n## brand: {name}")
            r = self.run(SearchQuery(keyword=name, condition="new", results=RESULTS_PER_BRAND))
            if r is None:
                rows.append({"brand": name, "error": True})
                continue
            total, hits = r
            flags = [brand_matches(h, aliases) for h in hits]
            field_match = sum(1 for f, _ in flags if f)
            any_match = sum(1 for f, n in flags if f or n)
            matched = [h for h, (f, n) in zip(hits, flags, strict=True) if f or n]
            # 品質調査には brand フィールドが一致した商品だけを使う（名前一致はノイズを含むため）
            self.brand_hits[name] = [h for h, (f, _) in zip(hits, flags, strict=True) if f]
            brand_ids = Counter(
                (h.brand.id, h.brand.name)
                for h, (f, _) in zip(hits, flags, strict=True)
                if f and h.brand and h.brand.id
            )
            row = {
                "brand": name,
                "query_total": total,
                "fetched": len(hits),
                "brand_field_match": field_match,
                "brand_field_match_rate": round(field_match / len(hits), 3) if hits else None,
                "brand_field_or_name_match": any_match,
                "brand_field_or_name_rate": round(any_match / len(hits), 3) if hits else None,
                "in_stock_true": sum(1 for h in hits if h.in_stock),
                "condition_new": sum(1 for h in hits if h.condition == "new"),
                "yahoo_brand_ids": [
                    {"id": i, "name": n, "count": c} for (i, n), c in brand_ids.most_common(3)
                ],
                "top_sellers": [
                    {"seller_id": s, "name": n, "count": c}
                    for (s, n), c in Counter(
                        (h.seller.seller_id, h.seller.name) for h in matched if h.seller
                    ).most_common(8)
                ],
                "top_categories": [
                    {"id": i, "name": n, "count": c}
                    for (i, n), c in Counter(
                        (h.genre_category.id, h.genre_category.name)
                        for h in matched
                        if h.genre_category
                    ).most_common(5)
                ],
                "name_only_match": any_match - field_match,
                "brand_names_all_hits": [
                    {"name": n, "count": c}
                    for n, c in Counter(
                        (h.brand.name if h.brand else None) for h in hits
                    ).most_common(8)
                ],
                "categories_name_only_match": [
                    {"name": n, "count": c}
                    for n, c in Counter(
                        (h.genre_category.name if h.genre_category else None)
                        for h, (f, nm) in zip(hits, flags, strict=True)
                        if nm and not f
                    ).most_common(5)
                ],
                "noise_count": len(hits) - any_match,
                "noise_brand_names": [
                    {"name": n, "count": c}
                    for n, c in Counter(
                        (h.brand.name if h.brand else None)
                        for h, (f, nm) in zip(hits, flags, strict=True)
                        if not (f or nm)
                    ).most_common(5)
                ],
                "noise_categories": [
                    {"name": n, "count": c}
                    for n, c in Counter(
                        (h.genre_category.name if h.genre_category else None)
                        for h, (f, nm) in zip(hits, flags, strict=True)
                        if not (f or nm)
                    ).most_common(5)
                ],
            }
            # ブランドIDによる検索の可否
            if brand_ids:
                bid = brand_ids.most_common(1)[0][0][0]
                r2 = self.run(SearchQuery(brand_ids=(bid,), condition="new", results=30))
                if r2 is not None:
                    t2, h2 = r2
                    m2 = sum(1 for h in h2 if any(brand_matches(h, aliases)))
                    row["brand_id_search"] = {
                        "brand_id": bid,
                        "total": t2,
                        "fetched": len(h2),
                        "match": m2,
                        "match_rate": round(m2 / len(h2), 3) if h2 else None,
                    }
                    self.brand_hits[name] += [h for h in h2 if brand_matches(h, aliases)[0]]
            print(json.dumps(row, ensure_ascii=False, indent=1))
            rows.append(row)
        return rows

    # ----------------------------------------------------------------- shops
    def shops(self, shops: list[dict]) -> list[dict]:
        rows = []
        for s in shops:
            print(f"\n## shop: {s['name']}")
            keys = [norm(m) for m in s["match"]]

            def find(hits: list[YHit], keys: list[str] = keys) -> Counter:
                return Counter(
                    (h.seller.seller_id, h.seller.name)
                    for h in hits
                    if h.seller and any(k in norm(h.seller.name) for k in keys)
                )

            found = find(self.all_hits)
            via = "brand_search_results"
            if not found:
                r = self.run(SearchQuery(keyword=s["name"], results=50))
                found = find(r[1]) if r else Counter()
                via = "shop_name_query"
            row: dict = {"shop": s["name"], "found_via": via if found else None}
            row["candidates"] = [
                {"seller_id": i, "name": n, "hits": c} for (i, n), c in found.most_common(3)
            ]
            if found:
                sid = found.most_common(1)[0][0][0]
                r = self.run(SearchQuery(keyword="パンツ", shop_id=sid, results=30))
                if r:
                    total, hits = r
                    others = [h for h in hits if not (h.seller and h.seller.seller_id == sid)]
                    stats = quality_stats(hits)
                    row["seller_id_search"] = {
                        "seller_id": sid,
                        "total": total,
                        "fetched": len(hits),
                        "other_seller_hits": len(others),
                        "target_brand_hits": {
                            t: sum(1 for h in hits if any(brand_matches(h, a)))
                            for t, a in BRAND_ALIASES.items()
                        },
                        "quality": stats,
                    }
            print(json.dumps(row, ensure_ascii=False, indent=1))
            rows.append(row)
        return rows


BRAND_ALIASES: dict[str, list[str]] = {}


def quality_stats(hits: list[YHit]) -> dict:
    n = len(hits)
    if n == 0:
        return {"n": 0}
    exs = [extract_all(h.name, h.head_line, h.description) for h in hits]
    desc_len = [len(clean_text(h.description)) for h in hits]

    def cnt(pred) -> int:
        return sum(1 for h, e in zip(hits, exs, strict=True) if pred(h, e))

    measure_kw = Counter(k for e in exs for k in e.measurement_keywords)
    return {
        "n": n,
        "brand_field": cnt(lambda h, e: bool(h.brand and h.brand.name)),
        "brand_id": cnt(lambda h, e: bool(h.brand and h.brand.id)),
        "jan_code": cnt(lambda h, e: bool(h.jan_code)),
        "model_number_extracted": cnt(lambda h, e: bool(e.model_number)),
        "category": cnt(lambda h, e: bool(h.genre_category and h.genre_category.id)),
        "price": cnt(lambda h, e: h.price is not None),
        "url": cnt(lambda h, e: bool(h.url)),
        "image": cnt(lambda h, e: bool(h.image and h.image.medium)),
        "seller": cnt(lambda h, e: bool(h.seller and h.seller.seller_id)),
        "condition": cnt(lambda h, e: h.condition in ("new", "used")),
        "in_stock_field": cnt(lambda h, e: h.in_stock is not None),
        "description_nonempty": sum(1 for d in desc_len if d > 0),
        "description_len_median": median(desc_len),
        "description_len_max": max(desc_len),
        "materials_any": cnt(lambda h, e: bool(e.materials)),
        "materials_with_percent": cnt(lambda h, e: any(m.percent is not None for m in e.materials)),
        "materials_with_part": cnt(lambda h, e: any(m.part for m in e.materials)),
        "fabric_structure": cnt(lambda h, e: bool(e.fabric_structure)),
        "measurement_keyword_any": cnt(lambda h, e: bool(e.measurement_keywords)),
        "measurements_by_size": cnt(lambda h, e: bool(e.measurements)),
        "measurement_ambiguous": cnt(lambda h, e: e.measurement_ambiguous),
        "measurements_multi_size": cnt(lambda h, e: len({m.size for m in e.measurements}) >= 2),
        "hem_width": cnt(lambda h, e: any(m.hem_width_cm is not None for m in e.measurements)),
        "hem_keyword": cnt(lambda h, e: "hem_width_cm" in e.measurement_keywords),
        "size_stock_api": 0,  # v3 itemSearch に該当フィールドなし（仕様確認済み）
        "color_extracted": cnt(lambda h, e: bool(e.colors)),
        "measurement_keyword_breakdown": dict(measure_kw),
        "fabric_breakdown": dict(Counter(f.name for e in exs for f in e.fabric_structure)),
        "material_breakdown": dict(Counter(m.material for e in exs for m in e.materials)),
    }


def dedupe(hits: list[YHit]) -> list[YHit]:
    seen, out = set(), []
    for h in hits:
        key = h.url or (h.seller.seller_id if h.seller else "", h.code)
        if key not in seen:
            seen.add(key)
            out.append(h)
    return out


def scenarios(inv: Investigator, brand_rows: list[dict], shop_rows: list[dict]) -> list[dict]:
    ids = {
        r["brand"]: r["yahoo_brand_ids"][0]["id"] for r in brand_rows if r.get("yahoo_brand_ids")
    }
    sellers = {
        r["shop"]: r["seller_id_search"]["seller_id"]
        for r in shop_rows
        if r.get("seller_id_search")
    }
    out = []

    def q(brand: str, kw: str, **kw2) -> SearchQuery:
        if brand in ids:
            return SearchQuery(keyword=kw, brand_ids=(ids[brand],), condition="new", **kw2)
        return SearchQuery(keyword=f"{brand} {kw}", condition="new", **kw2)

    def record(name: str, query: SearchQuery, judge, aliases: list[str] | None = None) -> None:
        print(f"\n## scenario {name}")
        r = inv.run(query)
        if r is None:
            out.append({"scenario": name, "error": True})
            return
        total, hits = r
        hits_b = [h for h in hits if any(brand_matches(h, aliases))] if aliases else hits
        exs = [extract_all(h.name, h.head_line, h.description) for h in hits_b]
        res = judge(hits_b, exs)
        row = {
            "scenario": name,
            "api_params": {k: v for k, v in vars(query).items() if v not in (None, (), 20, 1)},
            "total": total,
            "fetched": len(hits),
            "brand_matched": len(hits_b),
            **res,
        }
        print(json.dumps(row, ensure_ascii=False, indent=1, default=str))
        out.append(row)

    # A: STILL BY HAND パンツ 裾幅 <= 23cm
    def judge_a(hits, exs):
        hem = [m.hem_width_cm for e in exs for m in e.measurements if m.hem_width_cm is not None]
        items_with_hem = sum(1 for e in exs if any(m.hem_width_cm for m in e.measurements))
        items_le23 = sum(
            1 for e in exs if any(m.hem_width_cm and m.hem_width_cm <= 23 for m in e.measurements)
        )
        return {
            "items_with_hem_width": items_with_hem,
            "items_with_any_size_hem_le_23": items_le23,
            "hem_values_count": len(hem),
        }

    record("A", q("STILL BY HAND", "パンツ", results=30), judge_a, BRAND_ALIASES["STILL BY HAND"])

    # B: ARAN カーゴパンツ オリーブ
    def judge_b(hits, exs):
        olive = sum(1 for e in exs if any(c.upper() in ("オリーブ", "OLIVE") for c in e.colors))
        cargo = sum(
            1 for h in hits if "カーゴ" in (h.name or "") or "cargo" in (h.name or "").lower()
        )
        return {"cargo_in_name": cargo, "olive_mentioned": olive}

    record("B", q("ARAN", "カーゴパンツ", results=30), judge_b, BRAND_ALIASES["ARAN"])

    # C: F/CE. イージーパンツ リップストップ
    def judge_c(hits, exs):
        easy = sum(
            1 for h in hits if "イージー" in (h.name or "") or "easy" in (h.name or "").lower()
        )
        rip = sum(1 for e in exs if any(f.name == "ripstop" for f in e.fabric_structure))
        return {"easy_in_name": easy, "ripstop_extracted": rip}

    record("C", q("F/CE.", "イージーパンツ", results=30), judge_c, BRAND_ALIASES["F/CE."])

    # D: 指定ブランド群 スウェット ブラック コットン
    def judge_d(hits, exs):
        black = sum(1 for e in exs if any(c.upper() in ("ブラック", "BLACK") for c in e.colors))
        cotton = sum(1 for e in exs if any(m.material == "cotton" for m in e.materials))
        both = sum(
            1
            for e in exs
            if any(c.upper() in ("ブラック", "BLACK") for c in e.colors)
            and any(m.material == "cotton" for m in e.materials)
        )
        return {"black_mentioned": black, "cotton_extracted": cotton, "black_and_cotton": both}

    if ids:
        dq = SearchQuery(
            keyword="スウェット", brand_ids=tuple(ids.values()), condition="new", results=50
        )
        all_aliases = [a for v in BRAND_ALIASES.values() for a in v]
        record("D", dq, judge_d, all_aliases)
    else:
        out.append({"scenario": "D", "skipped": "brand_id を1件も確認できなかった"})

    # E: ROCOCO または CROUKA のパンツ 実寸
    def judge_e(hits, exs):
        return {
            "measurement_keyword_any": sum(1 for e in exs if e.measurement_keywords),
            "measurements_by_size": sum(1 for e in exs if e.measurements),
            "multi_size": sum(1 for e in exs if len({m.size for m in e.measurements}) >= 2),
        }

    done = False
    for shop in ("ROCOCO", "CROUKA"):
        if shop in sellers:
            record(
                f"E({shop})",
                SearchQuery(keyword="パンツ", shop_id=sellers[shop], results=30),
                judge_e,
            )
            done = True
    if not done:
        out.append({"scenario": "E", "skipped": "ROCOCO/CROUKA の seller_id を確認できなかった"})
    return out


def show_samples(hits: list[YHit], n: int) -> None:
    print(f"\n## description samples (stdout only, not saved) n={n}")
    for h in hits[:n]:
        d = clean_text(h.description)
        print(f"--- [{h.brand.name if h.brand else None}] {(h.name or '')[:60]}")
        print(f"headLine: {(h.head_line or '')[:120]}")
        print(f"description({len(d)}): {d[:600]}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", type=int, default=0)
    args = ap.parse_args()
    setup_logging()
    s = get_settings()
    # Phase 0 の調査対象（brands.yaml の phase0: true）と、当初の9店舗
    brands = [
        b
        for b in yaml.safe_load((ROOT / "config/brands.yaml").read_text())["brands"]
        if b.get("phase0")
    ]
    shops = [
        s
        for s in yaml.safe_load((ROOT / "config/shops.yaml").read_text())["shops"]
        if s["name"] in PHASE0_SHOPS
    ]
    BRAND_ALIASES.update({b["name"]: b["aliases"] for b in brands})

    with YahooShoppingProvider(
        s.require_yahoo_client_id(),
        timeout=s.yahoo_timeout_sec,
        min_interval=s.yahoo_min_interval_sec,
        max_retries=s.yahoo_max_retries,
    ) as p:
        inv = Investigator(p, args.samples)
        brand_rows = inv.brands(brands)
        shop_rows = inv.shops(shops)
        scen_rows = scenarios(inv, brand_rows, shop_rows)

        quality_pool = dedupe([h for hs in inv.brand_hits.values() for h in hs])
        quality = quality_stats(quality_pool)
        per_brand_quality = {b: quality_stats(dedupe(hs)) for b, hs in inv.brand_hits.items()}
        if args.samples:
            show_samples(quality_pool, args.samples)

        summary = {
            "requests_sent": p.request_count,
            "errors": inv.errors,
            "response_ms": {
                "min": round(min(inv.elapsed)) if inv.elapsed else None,
                "median": round(median(inv.elapsed)) if inv.elapsed else None,
                "max": round(max(inv.elapsed)) if inv.elapsed else None,
            },
            "brands": brand_rows,
            "shops": shop_rows,
            "scenarios": scen_rows,
            "quality_overall_brand_matched_unique": quality,
            "quality_per_brand": per_brand_quality,
        }
    print("\n## SUMMARY_JSON")
    print(json.dumps(summary, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
