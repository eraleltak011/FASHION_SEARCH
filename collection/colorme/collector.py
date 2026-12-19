"""カラーミーショップの収集（python -m collection colorme）。

流れ（店舗ごと。店舗どうしは並列、店舗の中は直列）:
1. robots.txt → トップページの大カテゴリ → カテゴリ一覧（?mode=cate&sort=n&page=N。100件/ページ）
   一覧に pid と「SOLD OUT」の表示があるので、在庫ありの商品が少ないリクエストで分かる
   （2026-12-10 ユーザーの実測: 商品ページを全部取ると約1,950回、一覧なら約23回）
   + RSS（?mode=rss。一覧・sitemap より早く載る新着15件）
   カテゴリのリンクがない店だけ sitemap.xml（全商品。pid の昇順＝登録が古い順）を使う
2. 在庫ありの商品のうち、まだ見ていない・refetch_days たったものを pid の大きい順（新しい順）に
   1件ずつ取り、埋め込み JSON と説明文を読む。在庫切れは商品ページを取らない
   （保存済みで在庫ありだった商品が一覧で在庫切れになったときだけ取り直して、在庫を更新する）
3. Yahoo! と同じ形の hit にして RAW（raw_products, provider = colorme）へ。加工・重複まとめは共通
"""

from __future__ import annotations

import gzip
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb

from app.brand_master import hidden_keys
from app.config_files import read_yaml
from app.masters import Masters, brand_key
from app.variants import to_int
from collection.colorme.brands import RULES
from collection.colorme.convert import price_label, to_hit
from collection.colorme.fetcher import BlockedError, ShopFetcher
from collection.colorme.parser import (
    feed_pids,
    listing,
    page_title,
    parse_product,
    sitemap_pids,
    top_categories,
)
from collection.config import CONFIG_DIR, ConfigError
from collection.processors.common import market_hash, raw_row_from_hit
from collection.repository import CollectionRepository
from collection.shop_common import run_parallel

logger = logging.getLogger(__name__)
PROVIDER = "colorme"
BATCH = 20
# 一覧に売り切れの印が1つもないとき、在庫は分からない扱いにする最低件数
# （件数の少ない店は、本当に全部在庫ありのこともある）
NO_MARK_MIN_LISTED = 200


@dataclass(frozen=True)
class ColormeShop:
    id: str
    name: str
    url: str
    enabled: bool = True
    condition: str | None = "new"
    brand_from: tuple[str, ...] = ()  # ブランド名の読み方（collection/colorme/brands.py の RULES）
    brand_ignore: tuple[str, ...] = ()  # 読めてもブランドではない名前（自動で追加しない）


@dataclass(frozen=True)
class ColormeConfig:
    shops: tuple[ColormeShop, ...]
    user_agent: str
    min_interval_sec: float = 1.0
    max_parallel: int = 4
    refetch_days: float = 5.0
    max_pages_per_shop: int = 3000
    max_list_pages: int = 50  # 1カテゴリで見る一覧のページ数の上限（100件 × 50）

    def select(self, ids: list[str] | None) -> list[ColormeShop]:
        if not ids:
            return [s for s in self.shops if s.enabled]
        known = {s.id: s for s in self.shops}
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise ConfigError(f"config/colorme_shops.yaml にない店舗: {', '.join(unknown)}")
        off = [i for i in ids if not known[i].enabled]
        if off:
            raise ConfigError(f"enabled: false の店舗は取れません: {', '.join(off)}")
        return [known[i] for i in ids]


def load_colorme_config(config_dir: Path = CONFIG_DIR) -> ColormeConfig:
    doc = read_yaml(config_dir / "colorme_shops.yaml")
    st = doc.get("settings") or {}
    shops = []
    for s in doc.get("shops") or []:
        if not s.get("id") or not s.get("url", "").startswith("https://"):
            raise ConfigError(f"colorme_shops.yaml の店舗に id と https の url が必要です: {s}")
        cond = s.get("condition", "new")
        brand_from = tuple(s.get("brand_from") or ())
        if bad := [r for r in brand_from if r not in RULES]:
            raise ConfigError(f"colorme_shops.yaml の brand_from が不明です: {s['id']} {bad}")
        shops.append(
            ColormeShop(
                id=str(s["id"]),
                name=str(s.get("name") or s["id"]),
                url=str(s["url"]),
                enabled=bool(s.get("enabled", True)),
                condition=cond if cond in ("new", "used") else None,
                brand_from=brand_from,
                brand_ignore=tuple(str(x) for x in s.get("brand_ignore") or ()),
            )
        )
    if len({s.id for s in shops}) != len(shops):
        raise ConfigError("colorme_shops.yaml の id が重複しています")
    return ColormeConfig(
        shops=tuple(shops),
        user_agent=str(st.get("user_agent") or "fashion-search-personal/0.1"),
        min_interval_sec=max(1.0, float(st.get("min_interval_sec", 1.0))),
        max_parallel=max(1, int(st.get("max_parallel", 4))),
        refetch_days=float(st.get("refetch_days", 5)),
        max_pages_per_shop=max(1, int(st.get("max_pages_per_shop", 3000))),
        max_list_pages=max(1, int(st.get("max_list_pages", 50))),
    )


# ---------------------------------------------------------------------- DB
class ColormeStore:
    def __init__(self, db: CollectionRepository) -> None:
        self.db = db

    def due(self, shop_id: str, pids: list[str], refetch_days: float, limit: int) -> list[str]:
        """見たことがない・refetch_days より前に見た商品（未取得が先。pid の大きい順）。"""
        if not pids:
            return []
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT k.pid FROM unnest(%s::text[]) AS k(pid)
                LEFT JOIN colorme_pages c ON c.shop_id = %s AND c.pid = k.pid
                WHERE c.pid IS NULL OR c.checked_at < now() - make_interval(secs => %s)
                ORDER BY c.checked_at IS NOT NULL, length(k.pid) DESC, k.pid DESC LIMIT %s
                """,
                (pids, shop_id, refetch_days * 86400, limit),
            ).fetchall()
        return [r[0] for r in rows]

    def count_due(self, shop_id: str, pids: list[str], refetch_days: float) -> int:
        return len(self.due(shop_id, pids, refetch_days, len(pids) or 1))

    def stored_unwanted(self, shop_id: str, keys: frozenset[str]) -> set[str]:
        """保存済みで、ブランドが不要ブランド（brand_key 済みの keys）の商品。"""
        if not keys:
            return set()
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT external_product_code, brand_name FROM raw_products WHERE provider = %s "
                "AND external_shop_id = %s AND coalesce(brand_name, '') <> ''",
                (PROVIDER, shop_id),
            ).fetchall()
        return {pid for pid, brand in rows if pid and brand_key(brand) in keys}

    def stored_sold_out(self, shop_id: str, pids: list[str]) -> set[str]:
        """保存済みで在庫切れになっている商品。"""
        if not pids:
            return set()
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT external_product_code FROM raw_products WHERE provider = %s "
                "AND external_shop_id = %s AND external_product_code = ANY(%s) "
                "AND in_stock IS FALSE",
                (PROVIDER, shop_id, pids),
            ).fetchall()
        return {r[0] for r in rows}

    def stored_in_stock(self, shop_id: str, pids: list[str]) -> list[str]:
        """保存済みで在庫ありになっている商品（一覧で在庫切れになったら取り直す）。"""
        if not pids:
            return []
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT external_product_code FROM raw_products WHERE provider = %s "
                "AND external_shop_id = %s AND external_product_code = ANY(%s) AND in_stock",
                (PROVIDER, shop_id, pids),
            ).fetchall()
        return [r[0] for r in rows]

    def stored_in_stock_all(self, shop_id: str) -> list[str]:
        """この店で、保存済みで在庫ありの商品すべて（一覧から消えた商品を見つけるため）。"""
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT external_product_code FROM raw_products WHERE provider = %s "
                "AND external_shop_id = %s AND in_stock AND external_product_code IS NOT NULL",
                (PROVIDER, shop_id),
            ).fetchall()
        return [r[0] for r in rows]

    def mark_gone(self, shop_id: str, pids: list[str]) -> int:
        """商品ページがなくなった（404・410）商品を在庫切れにする（価格・在庫の同期で反映）。"""
        if not pids:
            return 0
        with self.db.connect() as conn:
            ids = [
                r[0]
                for r in conn.execute(
                    "SELECT product_id FROM raw_products WHERE provider = %s "
                    "AND external_shop_id = %s AND external_product_code = ANY(%s) AND in_stock",
                    (PROVIDER, shop_id, pids),
                ).fetchall()
            ]
        now = datetime.now(UTC)
        return self.db.mark_out_of_stock(PROVIDER, ids, now, now, reason="page_not_found")

    def save(self, shop_id: str, results: list[tuple[str, str, dict | None]]) -> None:
        """results: [(pid, status, RAW の行 or None)]"""
        now = datetime.now(UTC)
        rows = [r for _, _, r in results if r is not None]
        if rows:
            self.db.upsert_raw(PROVIDER, rows)
        with self.db.connect() as conn, conn.transaction():
            for pid, status, _ in results:
                conn.execute(
                    "INSERT INTO colorme_pages (shop_id, pid, status, checked_at) "
                    "VALUES (%s, %s, %s, %s) ON CONFLICT (shop_id, pid) DO UPDATE "
                    "SET status = EXCLUDED.status, checked_at = EXCLUDED.checked_at",
                    (shop_id, pid, status, now),
                )


# ---------------------------------------------------------------------- 収集
@dataclass
class ShopResult:
    shop: str
    status: str = "completed"  # completed / blocked / failed
    source: str = "listing"  # listing（カテゴリ一覧）/ sitemap（カテゴリのリンクがない店）
    categories: int = 0
    list_pages: int = 0
    listed: int = 0  # 一覧・sitemap にあった商品
    sold_out: int = 0  # そのうち一覧で在庫切れ（商品ページは取らない）
    sitemap: int = 0
    rss_only: int = 0  # 一覧・sitemap にまだ載っていない新着（RSS だけにある）
    refresh: int = 0  # 保存済みで在庫ありだったが一覧で在庫切れ → 取り直した
    unlisted: int = 0  # 保存済みで在庫ありだが一覧から消えた → 商品ページを確かめた
    gone: int = 0  # 商品ページがなくなっていた（404・410）→ 在庫切れにした
    truncated: bool = False  # 一覧のページ数の上限で、載っている商品を全部は見られなかった
    listing_stock: bool = True  # 一覧で在庫が分かるか（売り切れの印が1つもない店は False）
    known_sold_out: int = 0  # 在庫が一覧で分からず、保存済みで在庫切れ → 取り直さない
    unwanted: int = 0  # 保存済みで不要ブランド（DB の brands.unwanted）→ 取り直さない
    due: int = 0
    fetched: int = 0
    stored: int = 0
    requests: int = 0
    pages: Counter = field(default_factory=Counter)
    reason: str | None = None
    keys: list[tuple[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        d = {
            "shop": self.shop,
            "status": self.status,
            "source": self.source,
            "categories": self.categories,
            "list_pages": self.list_pages,
            "listed": self.listed,
            "sold_out": self.sold_out,
            "rss_only": self.rss_only,
            "refresh": self.refresh,
            "unlisted": self.unlisted,
            "gone": self.gone,
            "truncated": self.truncated,
            "known_sold_out": self.known_sold_out,
            "unwanted": self.unwanted,
            "listing_stock": self.listing_stock,
            "due": self.due,
            "fetched": self.fetched,
            "stored": self.stored,
            "requests": self.requests,
            "pages": dict(self.pages),
        }
        if self.reason:
            d["reason"] = self.reason
        return d


class ShopCollector:
    def __init__(
        self,
        shop: ColormeShop,
        cfg: ColormeConfig,
        store: ColormeStore,
        masters: Masters | None,
        fetcher: ShopFetcher | None = None,
        html_dir: Path | None = None,
    ) -> None:
        self.html_dir = html_dir  # 取った商品ページの HTML を残す場所（None なら残さない）
        self.shop = shop
        self.cfg = cfg
        self.store = store
        self._gone_pids: list[str] = []  # 商品ページが 404・410 だった pid（_flush で在庫切れに）
        self.masters = masters
        self.fetcher = fetcher or ShopFetcher(
            shop.url, user_agent=cfg.user_agent, min_interval=cfg.min_interval_sec
        )
        self.categories: dict[str, str | None] = {}
        self.result = ShopResult(shop.id)

    def run(self, limit: int | None = None, *, dry_run: bool = False) -> ShopResult:
        res = self.result
        try:
            self.fetcher.load_robots()
            sold = self._listed()  # {pid: 在庫切れか（None = 分からない）}
            rss = self.fetcher.get("/?mode=rss")
            new = [p for p in feed_pids(rss.text) if p not in sold] if rss.status == 200 else []
            res.rss_only = len(new)
            sold.update(dict.fromkeys(new))
            res.listed = len(sold) - len(new)
            res.sold_out = sum(1 for v in sold.values() if v)
            candidates = [p for p, v in sold.items() if not v]
            # 一覧で在庫が分からない商品（sitemap・RSS）は、一度在庫切れと分かったら取り直さない
            # （2026-12-10 ユーザー判断: ドメブラは再入荷がほぼない。売り切れは画面に出さない）
            known = self.store.stored_sold_out(
                self.shop.id, [p for p, v in sold.items() if v is None]
            )
            res.known_sold_out = len(known)
            candidates = [p for p in candidates if p not in known]
            # 不要ブランド（2026-12-19 ユーザー要望: 収集の対象外）の保存済みの商品は取り直さない。
            # ブランドは商品ページを見ないと分からないので、新しい商品は一度だけ取る
            unwanted = self.store.stored_unwanted(self.shop.id, hidden_keys())
            res.unwanted = sum(1 for p in sold if p in unwanted)
            candidates = [p for p in candidates if p not in unwanted]
            gone = self.store.stored_in_stock(
                self.shop.id, [p for p, v in sold.items() if v and p not in unwanted]
            )
            res.refresh = len(gone)
            # 一覧（・sitemap・RSS）から消えた在庫ありの商品は、商品ページで確かめる
            # （ページがなくなっていれば在庫切れ）。一覧を全部見られなかったときは見ない
            unlisted = []
            if not res.truncated and sold:
                unlisted = [
                    p
                    for p in self.store.stored_in_stock_all(self.shop.id)
                    if p not in sold and p not in unwanted
                ]
            res.unlisted = len(unlisted)
            gone += unlisted
            n = min(limit or self.cfg.max_pages_per_shop, self.cfg.max_pages_per_shop)
            if dry_run:
                res.due = self.store.count_due(self.shop.id, candidates, self.cfg.refetch_days)
                return res
            due = self.store.due(self.shop.id, candidates, self.cfg.refetch_days, n)
            due += [p for p in gone if p not in set(due)][: max(0, n - len(due))]
            res.due = len(due)
            batch: list[tuple[str, str, dict | None]] = []
            for pid in due:
                batch.append(self._fetch(pid))
                if len(batch) >= BATCH:
                    self._flush(batch)
                    batch = []
            self._flush(batch)
        except BlockedError as e:
            res.status, res.reason = "blocked", str(e)
        except Exception as e:  # noqa: BLE001  店舗ごとに止めて、ほかの店舗は続ける
            res.status, res.reason = "failed", type(e).__name__
            logger.exception("colorme %s failed", self.shop.id)
        finally:
            res.requests = self.fetcher.requests
            self.fetcher.close()
        return res

    def _listed(self) -> dict[str, bool | None]:
        """カテゴリ一覧から {pid: 在庫切れか}。カテゴリのリンクがなければ sitemap（在庫は不明）。"""
        res = self.result
        top = self.fetcher.get("/")
        cats = top_categories(top.text) if top.status == 200 else {}
        res.categories = len(cats)
        if not cats:
            res.source = "sitemap"
            sm = self.fetcher.get("/sitemap.xml")
            pids = sitemap_pids(sm.text) if sm.status == 200 else []
            res.sitemap = len(pids)
            return dict.fromkeys(pids)
        sold: dict[str, bool | None] = {}
        for cbid, name in cats.items():
            self.categories.setdefault(cbid, name)
            seen: set[str] = set()
            for page in range(1, self.cfg.max_list_pages + 1):
                r = self.fetcher.get(f"/?mode=cate&cbid={cbid}&csid=0&sort=n&page={page}")
                res.list_pages += 1
                if r.status != 200:
                    res.truncated = True  # 一覧を取れなかった（消えた商品の判定をしない）
                    break
                found = listing(r.text)
                items = [(p, s) for p, s in found if p not in seen]
                if not items:
                    break
                for pid, s in items:
                    seen.add(pid)
                    # 複数のカテゴリに載る商品は、どこかで在庫ありなら在庫あり
                    sold[pid] = s if pid not in sold else (sold[pid] and s)
            else:
                res.truncated = True  # 上限のページまで商品が続いた
        # 一覧に売り切れの印を出さないテンプレート（SPECS: 売り切れも印なしで並ぶ）では、
        # 「印がない = 在庫あり」とは言えないので、在庫は分からない扱いにする
        # （一度売り切れと分かった商品を取り直さないため。印が1つでもある店は今まで通り）
        if len(sold) >= NO_MARK_MIN_LISTED and not any(sold.values()):
            res.listing_stock = False
            return dict.fromkeys(sold)
        return sold

    def _flush(self, batch: list[tuple[str, str, dict | None]]) -> None:
        if not batch:
            return
        self.store.save(self.shop.id, batch)
        self.result.gone += self.store.mark_gone(self.shop.id, self._gone_pids)
        self._gone_pids = []
        for _, _, row in batch:
            if row is not None:
                self.result.stored += 1
                self.result.keys.append((PROVIDER, row["product_id"]))

    def _category(self, cbid: str | None, page_links: dict[str, str]) -> str | None:
        if not cbid or cbid == "0":
            return None
        if cbid in page_links:
            self.categories.setdefault(cbid, page_links[cbid])
        if cbid not in self.categories:
            r = self.fetcher.get(f"/?mode=cate&cbid={cbid}&csid=0")
            self.categories[cbid] = page_title(r.text) if r.status == 200 else None
        return self.categories[cbid]

    def _keep_html(self, pid: str, text: str) -> None:
        """商品ページの HTML をローカルに残す（読み取りを直したとき、取り直さずに読み直すため）。

        <raw_dir>/colorme/<店舗ID>/<pid>.html.gz（最新の1つだけ。Git・外部には出さない）。
        """
        if self.html_dir is None:
            return
        try:
            d = self.html_dir / self.shop.id
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{pid}.html.gz").write_bytes(gzip.compress(text.encode("utf-8")))
        except OSError as e:  # 残せなくても収集は続ける
            logger.warning("colorme html not kept: %s", type(e).__name__)

    def _fetch(self, pid: str) -> tuple[str, str, dict | None, list]:
        r = self.fetcher.get(f"/?pid={pid}")
        self.result.fetched += 1
        if r.status != 200:
            self.result.pages["not_found" if r.status in (404, 410) else f"http_{r.status}"] += 1
            # ページがなくなった（404・410）ことが分かったときだけ在庫切れにする（5xx 等は変えない）
            if r.status in (404, 410):
                self._gone_pids.append(pid)
            return pid, "not_found", None
        self._keep_html(pid, r.text)
        page = parse_product(r.text)
        if page is None:
            self.result.pages["no_data"] += 1
            return pid, "no_data", None
        cbid = str((page.data.get("category") or {}).get("id_big") or "")
        hit = to_hit(
            page,
            seller_id=self.shop.id,
            shop_name=self.shop.name,
            base_url=self.shop.url,
            condition=self.shop.condition,
            category_name=self._category(cbid, page.categories),
            masters=self.masters,
            brand_rules=self.shop.brand_from,
        )
        row = raw_row_from_hit(hit, datetime.now(UTC))
        if row is None:
            self.result.pages["no_data"] += 1
            return pid, "no_data", None
        self.result.pages["stored"] += 1
        return pid, "stored", row


def collect(
    db: CollectionRepository,
    cfg: ColormeConfig,
    shops: list[ColormeShop],
    masters: Masters | None,
    *,
    limit: int | None = None,
    dry_run: bool = False,
) -> list[ShopResult]:
    """店舗ごとに並列（max_parallel まで）。店舗の中は直列で min_interval_sec 以上あける。"""
    store = ColormeStore(db)
    from app.config import get_settings

    html_dir = Path(get_settings().raw_dir) / "colorme"

    def one(shop: ColormeShop) -> ShopResult:
        return ShopCollector(shop, cfg, store, masters, html_dir=html_dir).run(
            limit, dry_run=dry_run
        )

    return run_parallel(shops, cfg.max_parallel, one)


def reread_list_prices(db: CollectionRepository, shop_id: str, html_dir: Path) -> dict[str, int]:
    """保存した商品ページの HTML から定価を読み直し、RAW の priceLabel だけを直す。

    ネットワークは使わない。

    HTML の価格が RAW の価格と同じ（同じ取得の HTML）商品だけ。在庫・カテゴリなど一覧から
    決まる値は触らない。直した商品は market_hash が変わるので、次の process で価格の欄が同期される。
    """
    out = {"pages": 0, "same_fetch": 0, "updated": 0}
    d = html_dir / shop_id
    if not d.is_dir():
        return out
    pages: dict[str, tuple[int | None, dict[str, int] | None]] = {}
    for f in sorted(d.glob("*.html.gz")):
        try:
            page = parse_product(gzip.decompress(f.read_bytes()).decode("utf-8", "replace"))
        except (OSError, EOFError):
            continue
        if page is None:
            continue
        out["pages"] += 1
        price = to_int(page.data.get("sales_price_including_tax"))
        pages[f"{shop_id}_{page.pid}"] = (price, price_label(page, price))
    if not pages:
        return out
    with db.connect() as conn, conn.transaction():
        rows = conn.execute(
            "SELECT product_id, price, raw_json FROM raw_products "
            "WHERE provider = %s AND product_id = ANY(%s)",
            (PROVIDER, list(pages)),
        ).fetchall()
        for pid, price, raw in rows:
            html_price, label = pages[pid]
            if html_price is None or html_price != price:
                continue
            out["same_fetch"] += 1
            if raw.get("priceLabel") == label:
                continue
            raw = {**raw, "priceLabel": label}
            conn.execute(
                "UPDATE raw_products SET raw_json = %s, price_label = %s, market_hash = %s "
                "WHERE provider = %s AND product_id = %s",
                (Jsonb(raw), Jsonb(label), market_hash(raw), PROVIDER, pid),
            )
            out["updated"] += 1
    return out
