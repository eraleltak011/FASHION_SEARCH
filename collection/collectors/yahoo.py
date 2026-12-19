"""Yahoo! API からの収集: 店舗 × 条件（Partition）のページを取り、RAW に商品ごとに保存する。

- API は直列・最低3秒間隔（Provider のレート制御）。再試行を含む実リクエスト数を記録する
- 401/403: 収集全体を止める（run は failed）
- 429・5xx・タイムアウト: Provider が待って再試行し、それでもだめなら収集を中断する（interrupted）
  進捗（条件ごとの次の開始位置）は1ページごとに DB に保存し、`resume` で取得済みのページを
  飛ばして続ける
- 400・不正なレスポンス: その条件だけ failed にして次へ進む
- 保存しない商品: 服以外のカテゴリ、店舗の brand_policy で除く商品、商品コードのない商品
  （マスタにないブランドの商品は RAW に保存する。画面に載せるかは加工で決める）
- 在庫ありだけを取る（in_stock_only。2026-12-11 ユーザー判断）。店の条件がすべて正常に終わり、
  未収集範囲がないときだけ、対象カテゴリ内で今回の一覧に出なかった在庫ありの商品を在庫切れにする
  （理由 not_listed_in_stock。件数が在庫ありの stock_out_max_ratio を超えたら更新せず警告）
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from app.brand_master import hidden_keys
from app.masters import brand_key, is_wear_genre
from app.models.product import Product
from app.providers.base import (
    AuthenticationError,
    ProviderError,
    RateLimitError,
    SearchQuery,
    TransientError,
)
from app.providers.yahoo import (
    MAX_POSITION,
    PROVIDER_NAME,
    YahooShoppingProvider,
    YHit,
    to_product,
)
from app.storage.raw_store import RawStore
from app.storage.repository import cache_key
from collection.collectors.planner import (
    FETCHABLE,
    Partition,
    category_scope,
    initial_partitions,
    split,
    targets_signature,
)
from collection.config import CollectionConfig, ShopPolicy
from collection.processors.common import genre_names, raw_row_from_hit
from collection.repository import CollectionRepository

logger = logging.getLogger(__name__)


class StopCollection(Exception):
    """収集全体を止める（認証エラー・429 や 5xx が続いた）。"""

    def __init__(self, reason: str, status: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status  # failed / interrupted


@dataclass
class CollectStats:
    shops: list[str] = field(default_factory=list)
    shops_done: list[str] = field(default_factory=list)
    pages: int = 0
    hits: int = 0
    stored: int = 0
    new: int = 0
    unchanged: int = 0
    market_changed: int = 0
    content_changed: int = 0
    stale: int = 0
    excluded: Counter = field(default_factory=Counter)
    errors: Counter = field(default_factory=Counter)
    uncollected: list[dict[str, Any]] = field(default_factory=list)
    # 店ごとの在庫切れ更新: {店舗ID: 件数}、更新しなかった店 [{shop, reason, count}]
    stock_out: dict[str, int] = field(default_factory=dict)
    stock_out_skipped: list[dict[str, Any]] = field(default_factory=list)
    started_at: str | None = (
        None  # 実行の開始（収集側の時計。一覧に出たかは last_seen_at と比べる）
    )

    def as_dict(self) -> dict[str, Any]:
        return {
            "shops": self.shops,
            "shops_done": self.shops_done,
            "pages": self.pages,
            "hits": self.hits,
            "stored": self.stored,
            "new": self.new,
            "unchanged": self.unchanged,
            "market_changed": self.market_changed,
            "content_changed": self.content_changed,
            "stale": self.stale,
            "excluded": dict(self.excluded),
            "errors": dict(self.errors),
            "uncollected": self.uncollected,
            "stock_out": self.stock_out,
            "stock_out_skipped": self.stock_out_skipped,
            "started_at": self.started_at,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> CollectStats:
        s = cls()
        for k, v in (d or {}).items():
            if k in ("excluded", "errors"):
                setattr(s, k, Counter(v))
            elif hasattr(s, k):
                setattr(s, k, v)
        return s


@dataclass
class PageResult:
    total: int
    returned: int
    kept: int
    products: list[Product]


class Collector:
    def __init__(
        self,
        db: CollectionRepository,
        raw: RawStore,
        provider: YahooShoppingProvider,
        cfg: CollectionConfig,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.db = db
        self.raw = raw
        self.provider = provider
        self.cfg = cfg
        self.now = now
        self.stats = CollectStats()
        self._inherited_gap: dict[str, int] = {}
        # 不要ブランド（DB の unwanted_brands。2026-12-19 ユーザー要望）の商品は保存しない
        self.unwanted = hidden_keys()
        self._unwanted_seen: set[str] = (
            set()
        )  # 一覧に出た不要ブランドの商品（在庫切れの判定から外す）

    # ------------------------------------------------------------ 1ページ
    def fetch(
        self,
        query: SearchQuery,
        *,
        shop: ShopPolicy | None = None,
        hit_filter: Callable[[dict[str, Any]], bool] | None = None,
    ) -> PageResult:
        """1リクエストを送り、残す商品を生JSON（data/raw）と RAW（raw_products）に保存する。"""
        params = YahooShoppingProvider.build_params(query)
        data, parsed, _ = self.provider.search_with_json(query)
        fetched_at = self.now()
        hits = data.get("hits") if isinstance(data.get("hits"), list) else []
        self.stats.pages += 1
        self.stats.hits += len(hits)
        kept_hits, rows = [], []
        for hit in hits:
            reason = self._exclude_reason(hit, shop, hit_filter)
            if reason is None:
                try:
                    row = raw_row_from_hit(hit, fetched_at)
                except ValidationError:
                    row, reason = None, "invalid_hit"
                if row is None and reason is None:
                    reason = "missing_code"
            if reason is not None:
                errors = reason in ("missing_code", "invalid_hit")
                (self.stats.errors if errors else self.stats.excluded)[reason] += 1
                continue
            kept_hits.append(hit)
            rows.append(row)
        data = {**data, "hits": kept_hits}
        self.raw.write(PROVIDER_NAME, cache_key(params), params, data, fetched_at)
        self._classify(rows)
        self.db.upsert_raw(PROVIDER_NAME, rows)
        self.stats.stored += len(rows)
        products = [to_product(YHit.model_validate(h), fetched_at) for h in kept_hits]
        return PageResult(
            total=parsed.total_results_available,
            returned=parsed.total_results_returned,
            kept=len(rows),
            products=products,
        )

    def _exclude_reason(
        self,
        hit: Any,
        shop: ShopPolicy | None,
        hit_filter: Callable[[dict[str, Any]], bool] | None,
    ) -> str | None:
        if not isinstance(hit, dict):
            return "invalid_hit"
        if shop is not None:
            seller = (hit.get("seller") or {}).get("sellerId")
            if seller != shop.seller_id:
                return "seller_mismatch"
        if is_wear_genre(genre_names(hit)) is False:
            return "non_wear"
        if shop is not None:
            ok, reason = shop.allows(hit)
            if not ok:
                return reason
        if brand_key((hit.get("brand") or {}).get("name")) in self.unwanted:
            seller = (hit.get("seller") or {}).get("sellerId")
            self._unwanted_seen.add(f"{seller}_{hit.get('code')}")
            return "brand_unwanted"
        if hit_filter is not None and not hit_filter(hit):
            return "filtered"
        return None

    def _classify(self, rows: list[dict[str, Any]]) -> None:
        states = self.db.raw_states(PROVIDER_NAME, [r["product_id"] for r in rows])
        for r in rows:
            st = states.get(r["product_id"])
            if st is None:
                self.stats.new += 1
                continue
            known = st["content_hash"] or st["processed_hash"]
            if st["fetched_at"] is not None and st["fetched_at"] > r["fetched_at"]:
                self.stats.stale += 1
            elif known != r["content_hash"]:
                self.stats.content_changed += 1
            elif st["market_hash"] is not None and st["market_hash"] != r["market_hash"]:
                self.stats.market_changed += 1
            else:
                self.stats.unchanged += 1

    # ------------------------------------------------------------ 収集
    def collect(self, shops: list[ShopPolicy], run_id: int | None = None) -> dict[str, Any]:
        """店舗ごとに条件をたどって収集する。run_id を渡すと、その実行の続きから再開する。"""
        if run_id is None:
            self.stats.started_at = self.now().isoformat()
            run_id = self.db.start_run([s.seller_id for s in shops])
            self.stats.shops = [s.seller_id for s in shops]
        else:
            prev = self.db.run(run_id) or {}
            self.stats = CollectStats.from_dict(prev.get("stats"))
            self.stats.shops = list(prev.get("shops") or [s.seller_id for s in shops])
            self.db.reopen_run(run_id)
        before = self.provider.request_count
        status, error = "completed", None
        try:
            for shop in shops:
                if shop.seller_id in self.stats.shops_done:
                    continue
                self._collect_shop(run_id, shop)
        except AuthenticationError as e:
            status, error = "failed", f"AuthenticationError({e.status_code})"
            raise StopCollection(error, status) from None
        except (RateLimitError, TransientError) as e:
            status, error = "interrupted", f"{type(e).__name__}({e.status_code})"
            raise StopCollection(error, status) from None
        except BaseException as e:  # Ctrl-C などでも進捗を残して再開できるようにする
            status, error = "interrupted", type(e).__name__
            raise
        finally:
            self.db.finish_run(
                run_id, status, self.stats.as_dict(), self.provider.request_count - before, error
            )
        return {"run_id": run_id, "status": status}

    def _collect_shop(self, run_id: int, shop: ShopPolicy) -> None:
        sid = shop.seller_id
        tasks = self.db.tasks(run_id, sid)
        if not tasks:
            parts = initial_partitions(shop, self.cfg)
            saved = self.db.meta(f"partitions:{sid}")
            sig = targets_signature(shop, self.cfg)
            if saved and saved.get("signature") == sig and saved.get("leaves"):
                parts = [Partition.from_dict(d) for d in saved["leaves"]]  # 前回の分割を使い回す
                # 分割を作ったときに未収集範囲があった（子カテゴリのない商品など）なら、使い回す
                # 分割でもその範囲は取らない → 在庫切れの更新をしない
                if saved.get("uncollected"):
                    self._inherited_gap[sid] = int(saved["uncollected"])
            for p in parts:
                self.db.add_task(run_id, sid, p.key, p.to_dict(), None)
            tasks = self.db.tasks(run_id, sid)
        queue = [t for t in tasks if t["status"] in ("pending", "running")]
        while queue:
            t = queue.pop(0)
            if self._run_task(t, shop) != "split":
                continue
            sp = split(Partition.from_dict(t["partition"]), self.cfg)
            assert sp is not None  # _run_task が分けられるときだけ split を返す
            new = []
            for c in sp.children:
                tid = self.db.add_task(run_id, sid, c.key, c.to_dict(), t["id"])
                if tid is not None:
                    new.append(
                        {
                            "id": tid,
                            "partition": c.to_dict(),
                            "status": "pending",
                            "total": None,
                            "next_start": 1,
                            "pages": 0,
                            "items": 0,
                        }
                    )
            self.db.update_task(t["id"], status="split", error=sp.kind)
            queue[0:0] = new
        self._finish_shop(run_id, shop)

    def _run_task(self, t: dict[str, Any], shop: ShopPolicy) -> str:
        p = Partition.from_dict(t["partition"])
        can_split = split(p, self.cfg) is not None
        total, start = t["total"], t["next_start"]
        pages, items = t["pages"], t["items"]
        if total is not None and total > FETCHABLE and can_split:
            return "split"  # 前回、最初のページで分割が必要と分かっていた
        self.db.update_task(t["id"], status="running")
        while True:
            size = min(self.cfg.page_size, MAX_POSITION - start)
            if size <= 0:
                break
            q = p.query(
                shop.seller_id, start, size, self.cfg.image_size, self.cfg.in_stock_only or None
            )
            try:
                page = self.fetch(q, shop=shop)
            except (AuthenticationError, RateLimitError, TransientError):
                raise
            except ProviderError as e:
                self.stats.errors[type(e).__name__] += 1
                self.db.update_task(t["id"], status="failed", error=type(e).__name__)
                return "failed"
            first = start == 1
            total = page.total
            pages, items, start = pages + 1, items + page.kept, start + size
            self.db.update_task(t["id"], total=total, next_start=start, pages=pages, items=items)
            if first and total > FETCHABLE and can_split:
                return "split"  # 残りのページは取らずに条件を分ける
            if start > total or page.returned == 0:
                break
        status = "truncated" if (total or 0) > FETCHABLE else "done"
        self.db.update_task(t["id"], status=status)
        return status

    def _finish_shop(self, run_id: int, shop: ShopPolicy) -> None:
        sid = shop.seller_id
        tasks = self.db.tasks(run_id, sid)
        unc_before = sum(1 for u in self.stats.uncollected if u["shop"] == sid)
        for t in tasks:
            p = Partition.from_dict(t["partition"])
            if t["status"] == "truncated":
                self._uncollected(sid, p, t["total"] - FETCHABLE, "limit")
            elif t["status"] == "split" and t["total"] is not None:
                kids = [c for c in tasks if c["parent_id"] == t["id"]]
                if kids and all(c["total"] is not None for c in kids):
                    missing = t["total"] - sum(c["total"] for c in kids)
                    if missing > 0:  # 子カテゴリのない商品・価格の範囲外の商品
                        self._uncollected(sid, p, missing, t["error"] or "split")
            elif t["status"] == "failed":
                self._uncollected(sid, p, t["total"], f"failed:{t['error']}")
        if any(t["status"] == "failed" for t in tasks):
            return
        leaves = [
            {**t["partition"], "_total": t["total"]}
            for t in tasks
            if t["status"] in ("done", "truncated")
        ]
        unc = sum(1 for u in self.stats.uncollected if u["shop"] == sid) - unc_before
        unc += self._inherited_gap.get(sid, 0)
        self.db.set_meta(
            f"partitions:{sid}",
            {"signature": targets_signature(shop, self.cfg), "leaves": leaves, "uncollected": unc},
        )
        self.db.set_meta(f"shop_completed:{sid}", self.now().isoformat())
        self.stats.shops_done.append(sid)
        self._stock_out(run_id, sid, unc)

    def _stock_out(self, run_id: int, sid: str, uncollected: int) -> None:
        """今回の一覧に出なかった在庫ありの商品を在庫切れにする（安全条件を満たすときだけ）。"""
        if not self.cfg.in_stock_only:
            return
        if uncollected:
            self.stats.stock_out_skipped.append({"shop": sid, "reason": "uncollected", "count": 0})
            return
        if not self.stats.started_at:
            return  # 開始時刻が分からない（古い実行の再開など）→ 更新しない
        started = datetime.fromisoformat(self.stats.started_at)
        scope = category_scope(self.cfg)
        rows = [r for r in self.db.in_stock_rows(PROVIDER_NAME, sid) if scope & set(r[1])]
        gone = [
            pid
            for pid, _, seen in rows
            if seen is not None and seen < started and pid not in self._unwanted_seen
        ]
        if not gone:
            self.stats.stock_out[sid] = 0
            return
        if len(gone) > len(rows) * self.cfg.stock_out_max_ratio:
            logger.warning(
                "在庫切れの候補が多すぎるため更新しません: %s %d/%d", sid, len(gone), len(rows)
            )
            self.stats.stock_out_skipped.append(
                {"shop": sid, "reason": "too_many", "count": len(gone), "in_stock": len(rows)}
            )
            return
        self.stats.stock_out[sid] = self.db.mark_out_of_stock(
            PROVIDER_NAME, gone, started, self.now()
        )

    def _uncollected(self, sid: str, p: Partition, missing: int | None, reason: str) -> None:
        self.stats.uncollected.append(
            {"shop": sid, "condition": p.label(self.cfg), "missing": missing, "reason": reason}
        )
