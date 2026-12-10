"""収集計画: 店舗ごとの検索条件（Partition）と、上限を超えたときの分割。API は呼ばない。

API の制約は start + results <= 1000。1つの条件で取れるのは 999 件まで（FETCHABLE）。
最初のページで総件数が FETCHABLE を超えたら、残りのページは取らずに条件を分ける:
  1. カテゴリ: 複数カテゴリの OR は半分に、1カテゴリは子カテゴリ（yahoo_categories.yaml）に
     子カテゴリの合計が親より少なければ、その差は子カテゴリのない商品（未収集範囲として報告）
  2. 価格帯: 両端を含む範囲を重ならないように分ける（[a, m] と [m+1, b]）
  3. ブランドID（strategy: shop_brands のとき）: OR を半分に
それでも分けられなければ、取れる 999 件だけ取り、残りを未収集範囲として報告する。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from app.providers.base import SearchQuery
from app.providers.yahoo import MAX_POSITION
from collection.config import CollectionConfig, ShopPolicy, stable_hash

FETCHABLE = MAX_POSITION - 1
# 最初の価格分割の境界（円）。広い範囲を二分するより、商品の多い価格帯を少ない回数で分けられる
PRICE_STEPS = (5000, 10000, 20000, 40000, 80000)


@dataclass(frozen=True)
class Partition:
    categories: tuple[int, ...] = ()
    brands: tuple[int, ...] = ()
    price_from: int | None = None
    price_to: int | None = None

    @property
    def key(self) -> str:
        return stable_hash(asdict(self))

    def to_dict(self) -> dict:
        return {
            "categories": list(self.categories),
            "brands": list(self.brands),
            "price_from": self.price_from,
            "price_to": self.price_to,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Partition:
        return cls(
            categories=tuple(d.get("categories") or ()),
            brands=tuple(d.get("brands") or ()),
            price_from=d.get("price_from"),
            price_to=d.get("price_to"),
        )

    def query(
        self,
        seller_id: str,
        start: int,
        results: int,
        image_size: int,
        in_stock: bool | None = None,
    ) -> SearchQuery:
        """in_stock=True で在庫ありだけ（2026-12-11 ユーザー判断。None なら在庫を指定しない）。"""
        return SearchQuery(
            shop_id=seller_id,
            category_ids=self.categories,
            brand_ids=self.brands,
            price_from=self.price_from,
            price_to=self.price_to,
            condition="new",
            in_stock=in_stock,
            image_size=image_size,
            results=results,
            start=start,
        )

    def label(self, cfg: CollectionConfig) -> str:
        cats = ",".join(cfg.category_names.get(c, str(c)) for c in self.categories[:3])
        if len(self.categories) > 3:
            cats += f" 他{len(self.categories) - 3}"
        parts = [f"カテゴリ[{cats}]"]
        if self.brands:
            parts.append(f"ブランドID {len(self.brands)}個")
        if self.price_from is not None or self.price_to is not None:
            parts.append(f"価格 {self.price_from or 0}〜{self.price_to or ''}")
        return " ".join(parts)


@dataclass(frozen=True)
class Split:
    kind: str  # categories / category_children / price / brands
    children: tuple[Partition, ...]


def initial_partitions(shop: ShopPolicy, cfg: CollectionConfig) -> list[Partition]:
    brands = shop.request_brand_ids() if shop.strategy == "shop_brands" else ()
    return [Partition(categories=cfg.target_categories, brands=brands)]


def targets_signature(shop: ShopPolicy, cfg: CollectionConfig) -> str:
    """前回の分割を使い回してよいか（店舗の条件・対象カテゴリ・在庫の指定が同じか）。

    在庫ありだけを取るかどうかで件数が変わるので、変えたら分割をやり直す
    （古い分割を使っても各条件で 999 件を超えれば分け直すので取りこぼしはないが、
    リクエストが多くなる）。
    """
    sig: dict = {"shop": shop.signature(), "targets": list(cfg.target_categories)}
    if cfg.in_stock_only:
        sig["in_stock"] = True
    return stable_hash(sig)


def category_scope(cfg: CollectionConfig) -> frozenset[int]:
    """収集の対象カテゴリと、その子孫のカテゴリID（在庫切れの更新はこの範囲の商品だけ）。"""
    out: set[int] = set()
    stack = list(cfg.target_categories)
    while stack:
        c = stack.pop()
        if c in out:
            continue
        out.add(c)
        stack.extend(cfg.category_children.get(c, ()))
    return frozenset(out)


def split(p: Partition, cfg: CollectionConfig) -> Split | None:
    if len(p.categories) > 1:
        mid = len(p.categories) // 2
        return Split(
            "categories",
            (
                Partition(p.categories[:mid], p.brands, p.price_from, p.price_to),
                Partition(p.categories[mid:], p.brands, p.price_from, p.price_to),
            ),
        )
    if len(p.categories) == 1 and p.price_from is None and p.price_to is None:
        kids = cfg.category_children.get(p.categories[0], ())
        if kids:
            return Split(
                "category_children",
                tuple(Partition((c,), p.brands, None, None) for c in kids),
            )
    price = split_price(p.price_from, p.price_to, cfg)
    if price:
        return Split(
            "price",
            tuple(Partition(p.categories, p.brands, lo, hi) for lo, hi in price),
        )
    if len(p.brands) > 1:
        mid = len(p.brands) // 2
        return Split(
            "brands",
            (
                Partition(p.categories, p.brands[:mid], p.price_from, p.price_to),
                Partition(p.categories, p.brands[mid:], p.price_from, p.price_to),
            ),
        )
    return None


def split_price(
    lo: int | None, hi: int | None, cfg: CollectionConfig
) -> list[tuple[int, int]] | None:
    """両端を含む価格帯を、重ならず隙間もないように分ける。分けられなければ None。"""
    if lo is None and hi is None:
        lo, hi = cfg.price_min, cfg.price_max
        bounds = [b for b in PRICE_STEPS if lo < b <= hi]
        ranges, start = [], lo
        for b in bounds:
            ranges.append((start, b - 1))
            start = b
        ranges.append((start, hi))
        return ranges if len(ranges) > 1 else None
    lo = cfg.price_min if lo is None else lo
    hi = cfg.price_max if hi is None else hi
    if hi - lo + 1 < 2 * cfg.price_min_width:
        return None
    mid = (lo + hi) // 2
    return [(lo, mid), (mid + 1, hi)]


def is_due(shop: ShopPolicy, last_completed: str | None, now: datetime) -> bool:
    if last_completed is None:
        return True
    return now - datetime.fromisoformat(last_completed) >= timedelta(hours=shop.interval_hours)


def pages_needed(total: int, page_size: int) -> int:
    n = min(total, FETCHABLE)
    return max(1, -(-n // page_size))
