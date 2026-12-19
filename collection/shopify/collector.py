"""Shopify の店舗の収集（python -m collection shopify）。

流れ（店舗ごと。店舗どうしは並列、店舗の中は直列で min_interval_sec 以上あける）:
1. robots.txt（`/products.json` が禁止なら取らない）
2. `/products.json?limit=250&page=N` を N=1 から。空のページが来たら終わり（最後まで取れた）。
   HTML の商品ページは読まない。一覧に在庫（variants[].available）も入っているので、これで済む
3. 在庫ありの商品と、保存済みの商品（在庫切れになったことを反映するため）を、Yahoo! と同じ形の
   hit にして RAW（raw_products, provider = shopify）へ。未保存の在庫切れの商品は保存しない
   （一覧は在庫ありだけ。2026-12-11 ユーザー判断）。バリエーションごとの在庫は product_sizes
4. 一覧を最後まで取れた店で、保存済みで在庫ありなのに一覧に出なかった商品は在庫切れにする
   （raw_json._stock_update.reason = not_listed）。最後まで取れなかった店（truncated）ではしない
5. 取った JSON は data/raw/shopify/<店舗ID>/products.json.gz に残す（最新の1つ。Git 管理外）
"""

from __future__ import annotations

import gzip
import json
import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from psycopg.types.json import Jsonb

from app.brand_master import hidden_keys
from app.category_master import CategoryMaster
from app.masters import Masters, brand_key
from collection.colorme.collector import load_colorme_config
from collection.config import CONFIG_DIR, ConfigError
from collection.processors.common import raw_row_from_hit
from collection.repository import CollectionRepository
from collection.shopify import parser
from collection.shopify.convert import size_rows, to_hit
from collection.shopify.fetcher import (
    BlockedError,
    ForbiddenError,
    RateLimitedError,
    ShopifyFetcher,
)

logger = logging.getLogger(__name__)
PROVIDER = "shopify"
PAGE_SIZE = 250  # products.json の1ページの上限
BATCH = 100


@dataclass(frozen=True)
class ShopifyShop:
    id: str
    name: str
    url: str
    enabled: bool = True
    condition: str | None = "new"
    brand_ignore: tuple[str, ...] = ()  # vendor のうちブランドではない名前（店名など）
    used_vendors: tuple[str, ...] = ()  # この vendor の商品は中古（「USED&VINTAGE」など）
    tax_excluded: bool = False  # JSON の価格が税抜き（10% を足して税込みにする）


@dataclass(frozen=True)
class ShopifyConfig:
    shops: tuple[ShopifyShop, ...]
    user_agent: str  # カラーミーと同じ設定（config/colorme_shops.yaml の settings.user_agent）
    min_interval_sec: float = 1.0
    max_parallel: int = 4
    max_list_pages: int = 100  # 1店舗で見る products.json のページ数の上限（250件 × 100）
    rate_wait_sec: float = 180.0  # 429 で Retry-After がないときに待つ秒数
    rate_retries: int = 2  # 429 のあと待って続ける回数（超えたらその店を止める）

    def select(self, ids: list[str] | None) -> list[ShopifyShop]:
        if not ids:
            return [s for s in self.shops if s.enabled]
        known = {s.id: s for s in self.shops}
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise ConfigError(f"config/shopify_shops.yaml にない店舗: {', '.join(unknown)}")
        off = [i for i in ids if not known[i].enabled]
        if off:
            raise ConfigError(f"enabled: false の店舗は取れません: {', '.join(off)}")
        return [known[i] for i in ids]


def load_shopify_config(config_dir: Path = CONFIG_DIR) -> ShopifyConfig:
    doc = yaml.safe_load((config_dir / "shopify_shops.yaml").read_text(encoding="utf-8")) or {}
    st = doc.get("settings") or {}
    shops = []
    for s in doc.get("shops") or []:
        if not s.get("id") or not str(s.get("url", "")).startswith("https://"):
            raise ConfigError(f"shopify_shops.yaml の店舗に id と https の url が必要です: {s}")
        cond = s.get("condition", "new")
        shops.append(
            ShopifyShop(
                id=str(s["id"]),
                name=str(s.get("name") or s["id"]),
                url=str(s["url"]),
                enabled=bool(s.get("enabled", True)),
                condition=cond if cond in ("new", "used") else None,
                brand_ignore=tuple(str(x) for x in s.get("brand_ignore") or ()),
                used_vendors=tuple(str(x) for x in s.get("used_vendors") or ()),
                tax_excluded=bool(s.get("tax_excluded", False)),
            )
        )
    if len({s.id for s in shops}) != len(shops):
        raise ConfigError("shopify_shops.yaml の id が重複しています")
    ua = load_colorme_config(config_dir).user_agent  # User-Agent はカラーミーと同じ
    return ShopifyConfig(
        shops=tuple(shops),
        user_agent=ua,
        min_interval_sec=max(1.0, float(st.get("min_interval_sec", 1.0))),
        max_parallel=max(1, int(st.get("max_parallel", 4))),
        max_list_pages=max(1, int(st.get("max_list_pages", 100))),
        rate_wait_sec=max(1.0, float(st.get("rate_wait_sec", 180))),
        rate_retries=max(0, int(st.get("rate_retries", 2))),
    )


# ---------------------------------------------------------------------- DB
class ShopifyStore:
    def __init__(self, db: CollectionRepository) -> None:
        self.db = db

    def stored(self, shop_id: str) -> dict[str, bool | None]:
        """この店の保存済みの商品 {商品ID: 在庫}。"""
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT external_product_code, in_stock FROM raw_products WHERE provider = %s "
                "AND external_shop_id = %s AND external_product_code IS NOT NULL",
                (PROVIDER, shop_id),
            ).fetchall()
        return {r[0]: r[1] for r in rows}

    def mark_unlisted(self, shop_id: str, codes: list[str], seen_before: datetime) -> int:
        """一覧に出なかった在庫ありの商品を在庫切れにする（価格・在庫の同期で反映）。"""
        if not codes:
            return 0
        ids = [f"{shop_id}_{c}" for c in codes]
        return self.db.mark_out_of_stock(
            PROVIDER, ids, seen_before, datetime.now(UTC), reason="not_listed"
        )

    def save(self, rows: list[tuple[dict[str, Any], list[dict[str, Any]]]]) -> None:
        """rows: [(RAW の行, バリエーションごとの在庫)]"""
        if not rows:
            return
        self.db.upsert_raw(PROVIDER, [r for r, _ in rows])
        with self.db.connect() as conn, conn.transaction():
            for row, sizes in rows:
                key = (PROVIDER, row["product_id"])
                conn.execute(
                    "DELETE FROM product_sizes WHERE provider = %s AND product_id = %s", key
                )
                for z in sizes:
                    conn.execute(
                        """
                        INSERT INTO product_sizes (provider, product_id, sub_code, position,
                            size_label, options, availability, quantity, fetched_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (provider, product_id, sub_code) DO NOTHING
                        """,
                        (
                            *key,
                            z["sub_code"],
                            z["position"],
                            z["size_label"],
                            Jsonb(z["options"]),
                            z["availability"],
                            z["quantity"],
                            row["fetched_at"],
                        ),
                    )


# ---------------------------------------------------------------------- 収集
@dataclass
class ShopResult:
    shop: str
    status: str = "completed"  # completed / rate_limited / forbidden / blocked / failed
    list_pages: int = 0
    listed: int = 0  # 一覧にあった商品（在庫切れを含む）
    in_stock: int = 0
    sold_out: int = 0
    unknown_stock: int = 0
    new: int = 0  # まだ保存していない在庫ありの商品
    skipped_sold_out: int = 0  # まだ保存していない在庫切れの商品（保存しない）
    unwanted: int = 0  # 不要ブランド（DB の brands.unwanted）の商品（保存しない）
    unlisted: int = 0  # 保存済みで在庫ありだが一覧に出なかった → 在庫切れにした（dry-run は対象数）
    truncated: bool = False  # 一覧を最後まで取れなかった（--limit・上限・エラー）
    stored: int = 0
    requests: int = 0
    rate_limited: int = 0  # 429 を受けた回数
    reason: str | None = None
    keys: list[tuple[str, str]] = field(default_factory=list)
    vendors: Counter = field(default_factory=Counter)

    def as_dict(self) -> dict[str, Any]:
        d = {
            "shop": self.shop,
            "status": self.status,
            "list_pages": self.list_pages,
            "listed": self.listed,
            "in_stock": self.in_stock,
            "sold_out": self.sold_out,
            "unknown_stock": self.unknown_stock,
            "new": self.new,
            "skipped_sold_out": self.skipped_sold_out,
            "unwanted": self.unwanted,
            "unlisted": self.unlisted,
            "truncated": self.truncated,
            "stored": self.stored,
            "requests": self.requests,
            "rate_limited": self.rate_limited,
            "vendor_kinds": len(self.vendors),
        }
        if self.reason:
            d["reason"] = self.reason
        return d


class ShopCollector:
    def __init__(
        self,
        shop: ShopifyShop,
        cfg: ShopifyConfig,
        store: ShopifyStore,
        masters: Masters | None,
        master: CategoryMaster | None = None,
        fetcher: ShopifyFetcher | None = None,
        raw_dir: Path | None = None,
    ) -> None:
        self.shop = shop
        self.cfg = cfg
        self.store = store
        self.masters = masters
        self.master = master
        self.raw_dir = raw_dir  # 取った JSON を残す場所（None なら残さない）
        self.fetcher = fetcher or ShopifyFetcher(
            shop.url,
            user_agent=cfg.user_agent,
            min_interval=cfg.min_interval_sec,
            rate_wait=cfg.rate_wait_sec,
            rate_retries=cfg.rate_retries,
        )
        self.result = ShopResult(shop.id)
        self._got: dict[str, dict[str, Any]] = {}  # 取れたページの商品（429 で止まったときに使う）
        self.unwanted = hidden_keys()  # 不要ブランド（2026-12-19 ユーザー要望: 収集の対象外）

    def run(
        self, limit: int | None = None, *, dry_run: bool = False, start_page: int = 1
    ) -> ShopResult:
        """start_page: 途中から取る（429 で止まった続き）。2以上なら一覧は途中まで扱い。"""
        res = self.result
        started = datetime.now(UTC)
        try:
            self.fetcher.load_robots()
            stopped: RateLimitedError | None = None
            try:
                items = self._list(limit, max(1, start_page))
            except RateLimitedError as e:
                # 429 で止まっても、それまでに取れたページの商品は保存する（一覧は途中まで扱い）
                stopped, items = e, self._partial()
            if items is None:
                if stopped is not None:
                    raise stopped
                return res
            stored = self.store.stored(self.shop.id)
            fetched_at = datetime.now(UTC)
            batch: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
            listed = set()
            for p in items:
                code = str(p["id"])
                listed.add(code)
                res.vendors[str(p.get("vendor") or "")] += 1
                avail = parser.available(p)
                if avail is True:
                    res.in_stock += 1
                elif avail is False:
                    res.sold_out += 1
                else:
                    res.unknown_stock += 1
                if code not in stored:
                    if avail is False:
                        res.skipped_sold_out += 1
                        continue  # まだ保存していない在庫切れは保存しない
                    res.new += 1
                if dry_run:
                    continue
                hit = to_hit(
                    p,
                    seller_id=self.shop.id,
                    shop_name=self.shop.name,
                    base_url=self.shop.url,
                    condition=self.shop.condition,
                    masters=self.masters,
                    master=self.master,
                    brand_ignore=self.shop.brand_ignore,
                    used_vendors=self.shop.used_vendors,
                    tax_excluded=self.shop.tax_excluded,
                )
                if brand_key((hit.get("brand") or {}).get("name")) in self.unwanted:
                    res.unwanted += 1
                    continue  # 一覧には出ている（listed）ので、在庫切れにもしない
                row = raw_row_from_hit(hit, fetched_at)
                if row is None:
                    continue
                if (pub := hit["_shopify"].get("published_at")) is not None:
                    row["first_seen_at"] = datetime.fromisoformat(pub)  # 新着 = 店に出た日時
                batch.append((row, size_rows(p)))
                if len(batch) >= BATCH:
                    self._flush(batch)
                    batch = []
            self._flush(batch)
            # 一覧を最後まで取れた店だけ、一覧から消えた在庫ありの商品を在庫切れにする
            # （0件の一覧は異常とみなして何もしない）
            if not res.truncated and items:
                gone = [c for c, s in stored.items() if s and c not in listed]
                res.unlisted = len(gone)
                if not dry_run:
                    res.unlisted = self.store.mark_unlisted(self.shop.id, gone, started)
            if not dry_run:
                self._keep_json(items, fetched_at)
            if stopped is not None:
                raise stopped
        except RateLimitedError as e:
            res.status, res.reason = "rate_limited", str(e)
        except ForbiddenError as e:
            res.status, res.reason = "forbidden", str(e)
        except BlockedError as e:
            res.status, res.reason = "blocked", str(e)
        except Exception as e:  # noqa: BLE001  店舗ごとに止めて、ほかの店舗は続ける
            res.status, res.reason = "failed", type(e).__name__
            logger.exception("shopify %s failed", self.shop.id)
        finally:
            res.requests = self.fetcher.requests
            res.rate_limited = self.fetcher.rate_limited
            self.fetcher.close()
        return res

    def _list(self, limit: int | None, start_page: int = 1) -> list[dict[str, Any]] | None:
        """products.json を空のページまで。商品の配列（重複を除く）。取れなければ None。"""
        res = self.result
        size = min(PAGE_SIZE, limit) if limit else PAGE_SIZE
        out = self._got = {}
        if start_page > 1:
            res.truncated = True  # 前のページを見ていない（一覧から消えた商品の判定をしない）
        for page in range(start_page, start_page + self.cfg.max_list_pages):
            r = self.fetcher.get_json(f"/products.json?limit={size}&page={page}")
            res.list_pages += 1
            items = parser.products(r.data) if r.status == 200 else None
            if items is None:
                res.truncated = True
                if page == start_page:
                    res.status = "failed"
                    res.reason = f"products.json が取れない（{r.status}）"
                    return None
                break
            if not items:
                break  # 空のページ = 最後まで取れた
            for p in items:
                out.setdefault(str(p["id"]), p)
            if limit and len(out) >= limit:
                res.truncated = True  # --limit で止めた（一覧から消えた商品の判定をしない）
                break
        else:
            res.truncated = True  # 上限のページまで商品が続いた
        items = list(out.values())[:limit] if limit else list(out.values())
        res.listed = len(items)
        return items

    def _partial(self) -> list[dict[str, Any]] | None:
        """途中で止まったときの、それまでに取れた商品（なければ None）。"""
        self.result.truncated = True
        items = list(self._got.values())
        self.result.listed = len(items)
        return items or None

    def _flush(self, batch: list[tuple[dict[str, Any], list[dict[str, Any]]]]) -> None:
        if not batch:
            return
        self.store.save(batch)
        for row, _ in batch:
            self.result.stored += 1
            self.result.keys.append((PROVIDER, row["product_id"]))

    def _keep_json(self, items: list[dict[str, Any]], fetched_at: datetime) -> None:
        """取った JSON をローカルに残す（<raw_dir>/<店舗ID>/products.json.gz。最新の1つだけ）。"""
        if self.raw_dir is None:
            return
        try:
            d = self.raw_dir / self.shop.id
            d.mkdir(parents=True, exist_ok=True)
            prods: dict[str, Any] = {}
            fetched: dict[str, str] = {}
            # 一覧が途中まで（429・--start-page・--limit）なら、前に取った分と合わせて残す
            if self.result.truncated and (old := load_kept(self.raw_dir, self.shop.id)):
                prods = {str(p["id"]): p for p in old.get("products") or [] if "id" in p}
                fetched = dict(old.get("fetched") or {})
                base = old.get("fetched_at")
                fetched = {k: fetched.get(k, base) for k in prods}
            for p in items:
                prods[str(p["id"])] = p
                fetched[str(p["id"])] = fetched_at.isoformat()
            doc = {
                "shop": self.shop.id,
                "fetched_at": fetched_at.isoformat(),
                "truncated": self.result.truncated,
                "products": list(prods.values()),
                "fetched": fetched,  # 商品ごとの取得日時（変換し直すときに使う）
            }
            tmp = d / "products.json.gz.tmp"
            tmp.write_bytes(gzip.compress(json.dumps(doc, ensure_ascii=False).encode("utf-8")))
            tmp.replace(d / "products.json.gz")
        except OSError as e:  # 残せなくても収集は続ける
            logger.warning("shopify json not kept: %s", type(e).__name__)


def load_kept(raw_dir: Path, shop_id: str) -> dict[str, Any] | None:
    """残した JSON（<raw_dir>/<店舗ID>/products.json.gz）。なければ None。"""
    path = raw_dir / shop_id / "products.json.gz"
    try:
        return json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, ValueError):
        return None


def reconvert(
    db: CollectionRepository,
    shop: ShopifyShop,
    masters: Masters | None,
    raw_dir: Path,
    master: CategoryMaster | None = None,
) -> ShopResult:
    """取り直さずに、残した JSON から保存済みの商品を変換し直す（設定・変換を直したとき）。

    保存済みの商品だけが対象（新しい商品は足さない）。取得日時は JSON を取ったときのまま。
    """
    res = ShopResult(shop.id)
    doc = load_kept(raw_dir, shop.id)
    if doc is None:
        res.status, res.reason = "failed", "残した JSON がない（先に shopify で取る）"
        return res
    store = ShopifyStore(db)
    stored = store.stored(shop.id)
    fetched = doc.get("fetched") or {}
    batch = []
    for p in doc.get("products") or []:
        code = str(p.get("id"))
        if code not in stored:
            continue
        res.listed += 1
        hit = to_hit(
            p,
            seller_id=shop.id,
            shop_name=shop.name,
            base_url=shop.url,
            condition=shop.condition,
            masters=masters,
            master=master,
            brand_ignore=shop.brand_ignore,
            used_vendors=shop.used_vendors,
            tax_excluded=shop.tax_excluded,
        )
        at = datetime.fromisoformat(fetched.get(code) or doc["fetched_at"])
        row = raw_row_from_hit(hit, at)
        if row is None:
            continue
        if (pub := hit["_shopify"].get("published_at")) is not None:
            row["first_seen_at"] = datetime.fromisoformat(pub)
        batch.append((row, size_rows(p)))
    store.save(batch)
    res.stored = len(batch)
    res.keys = [(PROVIDER, r["product_id"]) for r, _ in batch]
    return res


def collect(
    db: CollectionRepository,
    cfg: ShopifyConfig,
    shops: list[ShopifyShop],
    masters: Masters | None,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    start_page: int = 1,
) -> list[ShopResult]:
    """店舗ごとに並列（max_parallel まで）。店舗の中は直列で min_interval_sec 以上あける。"""
    from app.category_master import get_master
    from app.config import get_settings

    store = ShopifyStore(db)
    raw_dir = Path(get_settings().raw_dir) / PROVIDER
    master = get_master()

    def one(shop: ShopifyShop) -> ShopResult:
        return ShopCollector(shop, cfg, store, masters, master, raw_dir=raw_dir).run(
            limit, dry_run=dry_run, start_page=start_page
        )

    with ThreadPoolExecutor(max_workers=min(cfg.max_parallel, max(1, len(shops)))) as ex:
        return list(ex.map(one, shops))


def exit_code(results: list[ShopResult]) -> int:
    """4: 401/403 の店があった（再実行しない）/ 2: 429 で止まった店があった / 0: それ以外。"""
    statuses = {r.status for r in results}
    if "forbidden" in statuses:
        return 4
    if "rate_limited" in statuses:
        return 2
    return 0
