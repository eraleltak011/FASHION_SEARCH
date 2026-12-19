"""python -m collection <コマンド>。出力はエージェント向けの短い JSON（商品の中身は出さない）。

  plan                      API を呼ばずに収集計画を確認
  collect [--shop ID ...]   収集（前回の完了から interval_hours たった店舗。--force で無視）
  resume                    中断した収集を続きから
  process [--all]           未加工・変更分の機械加工（--all は全件）
  group [--force]           重複まとめ
  run [--shop ID ...]       collect → process → group（Yahoo! だけ）
  collect-all [--sources yahoo,colorme,shopify,details] [--force]
                            全部の取得元を順に取り、最後に1回だけ加工・重複まとめ・店の警告。
                            既定は shopify 以外（Shopify の全件は許可を得てから）
  colorme [--shop ID ...] [--limit N] [--dry-run] [--refetch-days N] [--reread-prices]
                            カラーミーショップの店舗の商品ページを取る
                            （config/colorme_shops.yaml。店舗ごとに並列・同じ店舗へは1秒以上あける）
  shopify [--shop ID ...] [--limit N] [--dry-run] [--start-page N] [--reconvert]
                            Shopify の店舗の products.json を取る（config/shopify_shops.yaml。
                            店舗ごとに並列・同じ店舗へは1秒以上。429 で止まった店があれば
                            終了コード 2、401/403 なら 4）
  details [--limit N] [--dry-run]  実寸が取れなかった商品の商品詳細（説明文・サイズ別在庫）を取る
                            （商品コード検索 API。20件で1リクエスト。対象は config の details）
  review list|apply|status|summary  LLM・人の判断（summary は判断待ちを種類・理由・店舗ごとに集計）
  status                    状況
  maintenance [--apply]     保持期限のクリーンアップ（既定は dry-run）
  ingest-raw                data/raw の生JSONを RAW に取り込み直す
  brands export|set NAME [...]|list [--q 語]|candidates [--limit N]
                            ブランドマスタ（DB の brands）の書き出し・登録・検索
                            （collection/brand_admin.py）
  probe-page-size --shop ID --sizes 50,100   1回の取得件数の検証（1サイズ1リクエスト）
  colorme-probe --url URL [--pages N]  カラーミーの店を足す前の下調べ（robots・一覧の取り方・
                            カテゴリ・在庫切れの印・説明文・ブランドの読み方。商品ページは既定3・
                            上限10。DB は使わず、収集中でも実行できる）
  shopify-probe --url URL   Shopify の店を足す前の下調べ（robots.txt と products.json の1ページ目
                            だけ。JSON が取れるか・vendor・tags・在庫。DB は使わない）
  shop-probe --url URL [--pages N]  URL だけで、カラーミーか Shopify かを見分けて上の下調べをし、
                            設定ファイルに足す1行の案を出す（設定は書き換えない。DB は使わない）

終了コード: 0 正常 / 1 設定・入力の誤り / 2 中断（429・5xx。resume で再開） /
           3 別のプロセスが実行中 / 4 認証エラー（収集全体を停止） /
           5 止まった店がある（colorme・shopify。robots.txt で止めた・失敗した。
             ほかの店は取れている）
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.logging_setup import setup_logging
from app.providers.base import ProviderError
from collection import shop_health
from collection.collectors.details import DetailCollector
from collection.collectors.planner import (
    Partition,
    initial_partitions,
    is_due,
    pages_needed,
    targets_signature,
)
from collection.collectors.rate_limit import LockedError, interval_sec
from collection.collectors.yahoo import Collector, CollectStats, StopCollection
from collection.colorme.collector import collect as colorme_collect
from collection.colorme.collector import load_colorme_config
from collection.config import CONFIG_DIR, ConfigError, ShopPolicy
from collection.context import Context, open_context
from collection.grouping import run_grouping
from collection.ingest import ingest_raw_files
from collection.maintenance import run_maintenance
from collection.processors.common import Processor
from collection.review import (
    TYPES,
    ReviewError,
    apply_decisions,
    list_items,
    review_status,
    unknown_brands,
)
from collection.shopify.collector import load_shopify_config

STOPPED_SHOPS = "止まった店がある（failed_shops）。robots.txt・ページの作りの変更を確かめる"

UNCOLLECTED_SHOWN = 10


def out(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, default=str, separators=(",", ":")))


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m collection")
    ap.add_argument("--verbose", action="store_true", help="ログを INFO で出す")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--shop", nargs="*")
    for name in ("collect", "run"):
        c = sub.add_parser(name)
        c.add_argument("--shop", nargs="*", help="店舗ID（省略時は有効な全店舗）")
        c.add_argument("--force", action="store_true", help="interval_hours を無視する")
    sub.add_parser("resume")
    ca = sub.add_parser("collect-all")
    ca.add_argument(
        "--sources",
        default=",".join(DEFAULT_SOURCES),
        help=f"取る取得元（{','.join(ALL_SOURCES)} から。既定は shopify 以外）",
    )
    ca.add_argument("--force", action="store_true", help="Yahoo! の interval_hours を無視する")
    cm = sub.add_parser("colorme")
    cm.add_argument("--shop", nargs="*", help="店舗ID（省略時は enabled の全店舗）")
    cm.add_argument("--limit", type=int, help="1店舗あたりの商品ページの上限")
    cm.add_argument("--dry-run", action="store_true", help="robots と sitemap だけで件数")
    cm.add_argument(
        "--refetch-days",
        type=float,
        help="この日数より前に取った商品も取り直す（読み取りを直したとき。0 で全件）",
    )
    cm.add_argument(
        "--reread-prices",
        action="store_true",
        help="保存した HTML から定価を読み直す（ネットワークなし）→ 加工",
    )
    sp_ = sub.add_parser("shopify")
    sp_.add_argument("--shop", nargs="*", help="店舗ID（省略時は enabled の全店舗）")
    sp_.add_argument("--limit", type=int, help="1店舗あたりの商品の上限（一覧はそこで止める）")
    sp_.add_argument(
        "--dry-run", action="store_true", help="一覧（products.json）だけ見て件数（DB に書かない）"
    )
    sp_.add_argument(
        "--start-page", type=int, default=1, help="このページから取る（429 で止まった続き）"
    )
    sp_.add_argument(
        "--reconvert",
        action="store_true",
        help="取り直さずに、残した JSON から保存済みの商品を変換し直す（設定を直したとき）",
    )
    dt = sub.add_parser("details")
    dt.add_argument("--limit", type=int, help="最大件数（既定は config の details.max_items）")
    dt.add_argument("--dry-run", action="store_true", help="API を呼ばずに対象の件数だけ")
    pr = sub.add_parser("process")
    pr.add_argument("--all", action="store_true", help="変更がなくても全件を機械加工し直す")
    pr.add_argument("--limit", type=int)
    g = sub.add_parser("group")
    g.add_argument("--force", action="store_true")
    sub.add_parser("reindex", help="検索用の列・行を products.product から書き直す")
    r = sub.add_parser("review")
    rs = r.add_subparsers(dest="review_cmd", required=True)
    rl = rs.add_parser("list")
    rl.add_argument("--type", choices=TYPES, default="extraction")
    rl.add_argument("--limit", type=int, default=20)
    rl.add_argument("--offset", type=int, default=0)
    ra = rs.add_parser("apply")
    ra.add_argument("path", help="判断の JSON ファイル（- で標準入力）")
    ra.add_argument("--by", choices=("llm", "user"), default="llm")
    ra.add_argument(
        "--no-group",
        action="store_true",
        help="重複まとめを作り直さない（既定は受け付けたら作り直す）",
    )
    rs.add_parser("status")
    rs.add_parser("summary")
    sub.add_parser("status")
    m = sub.add_parser("maintenance")
    mode = m.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="件数だけ（既定）")
    mode.add_argument("--apply", action="store_true")
    m.add_argument("--remove-unpublished", action="store_true")
    sub.add_parser("ingest-raw")
    br = sub.add_parser("brands")
    bs = br.add_subparsers(dest="brands_cmd", required=True)
    bs.add_parser("export")
    bl = bs.add_parser("list")
    bl.add_argument("--q")
    bc = bs.add_parser("candidates")
    bc.add_argument("--limit", type=int, default=50)
    bset = bs.add_parser("set")
    bset.add_argument("name")
    bset.add_argument("--aliases", help="カンマ区切り（正式名を含めてよい）")
    bset.add_argument("--group")
    bset.add_argument("--priority", choices=("top", "pick", "normal"))
    bset.add_argument("--yahoo-id", type=int, action="append", dest="yahoo_ids")
    bset.add_argument("--gender", choices=("men", "women", "unisex"))
    bset.add_argument("--description")
    bset.add_argument("--feature")
    bset.add_argument("--note")
    cp = sub.add_parser("colorme-probe")
    cp.add_argument("--url", required=True)
    cp.add_argument("--pages", type=int, default=3)
    sp = sub.add_parser("shopify-probe")
    sp.add_argument("--url", required=True)
    shp = sub.add_parser("shop-probe")
    shp.add_argument("--url", required=True)
    shp.add_argument("--pages", type=int, default=3)
    pp = sub.add_parser("probe-page-size")
    pp.add_argument("--shop", required=True)
    pp.add_argument("--sizes", default="50,100")
    return ap


def select_shops(ctx: Context, ids: list[str] | None) -> list[ShopPolicy]:
    if ids:
        unknown = [i for i in ids if ctx.cfg.shop(i) is None]
        if unknown:
            raise ConfigError(f"shops.yaml にない店舗ID: {unknown}")
        return [ctx.cfg.shop(i) for i in ids]  # type: ignore[misc]
    return [s for s in ctx.cfg.shops if s.enabled]


def due(ctx: Context, shops: list[ShopPolicy], force: bool) -> tuple[list, list]:
    now = datetime.now(UTC)
    todo, skipped = [], []
    for s in shops:
        if not s.enabled:
            skipped.append({"shop": s.seller_id, "reason": "disabled"})
        elif force or is_due(s, ctx.db.meta(f"shop_completed:{s.seller_id}"), now):
            todo.append(s)
        else:
            skipped.append({"shop": s.seller_id, "reason": "interval"})
    return todo, skipped


def collect_summary(stats: dict[str, Any], requests: int) -> dict[str, Any]:
    unc = stats.get("uncollected") or []
    return {
        "shops": len(stats.get("shops") or []),
        "shops_done": len(stats.get("shops_done") or []),
        "requests": requests,
        "pages": stats.get("pages", 0),
        "hits": stats.get("hits", 0),
        "stored": stats.get("stored", 0),
        "new": stats.get("new", 0),
        "unchanged": stats.get("unchanged", 0),
        "market_changed": stats.get("market_changed", 0),
        "content_changed": stats.get("content_changed", 0),
        "stale_ignored": stats.get("stale", 0),
        "excluded": stats.get("excluded") or {},
        "errors": stats.get("errors") or {},
        "uncollected_count": len(unc),
        "uncollected": unc[:UNCOLLECTED_SHOWN],
        # 一覧に出なかったので在庫切れにした件数（店ごと）と、安全のため更新しなかった店
        "stock_out": stats.get("stock_out") or {},
        "stock_out_skipped": stats.get("stock_out_skipped") or [],
    }


def do_collect(
    ctx: Context, shops: list[ShopPolicy], run_id: int | None = None
) -> tuple[int, dict]:
    provider = ctx.provider()
    col = Collector(ctx.db, ctx.raw, provider, ctx.cfg)
    before = provider.request_count
    code, status = 0, "completed"
    try:
        res = col.collect(shops, run_id)
        run_id = res["run_id"]
    except StopCollection as e:
        code, status = (4 if e.status == "failed" else 2), e.status
        run = ctx.db.latest_run()
        run_id = run["id"] if run else None
    result = {
        "run_id": run_id,
        "status": status,
        **collect_summary(col.stats.as_dict(), provider.request_count - before),
    }
    if code == 2:
        result["next"] = "429・5xx が続いたため中断。15分以上あけて `python -m collection resume`"
    if code == 4:
        result["next"] = "認証エラー（401/403）。Client ID・利用上限を確認するまで再実行しない"
    return code, result


def do_details(ctx: Context, limit: int | None) -> tuple[int, dict]:
    """実寸が取れなかった商品の商品詳細を取り、文章が変わった商品だけ加工し直す。"""
    cfg = ctx.cfg
    n = min(limit or cfg.detail_max_items, cfg.detail_max_items)
    total, targets = ctx.db.detail_targets(list(cfg.detail_categories), n, cfg.detail_refetch_days)
    if not targets:
        return 0, {"targets": 0, "pending": total}
    provider = ctx.provider()
    col = DetailCollector(ctx.db, provider)
    code, status = 0, "completed"
    try:
        col.collect(targets)
    except StopCollection as e:
        code, status = (4 if e.status == "failed" else 2), e.status
    result: dict[str, Any] = {"status": status, "pending": total, **col.stats.as_dict()}
    if col.stats.keys:
        result["process"] = do_process(ctx, keys=col.stats.keys)
        result["measurements_found"] = ctx.db.measurement_counts(col.stats.keys)
    if code == 2:
        result["next"] = "429・5xx が続いたため中断。15分以上あけて再実行（取得済みは飛ばす）"
    if code == 4:
        result["next"] = "認証エラー（401/403）。Client ID・利用上限を確認するまで再実行しない"
    return code, result


def do_colorme(
    ctx: Context,
    shop_ids: list[str] | None,
    limit: int | None,
    dry_run: bool,
    refetch_days: float | None = None,
    reread_prices: bool = False,
    *,
    finish: bool = True,
) -> tuple[int, dict]:
    """カラーミーの店舗を取り、加工・重複まとめまで（finish=False なら加工の前まで）。

    終了コードは shop_exit_code。"""
    from app import brand_master
    from app.masters import load_masters
    from collection.colorme.brands import (
        refresh_brands,
        register_brands,
        shop_ignores,
        shop_rules,
    )
    from collection.shop_common import failed_shops, shop_exit_code

    cfg = load_colorme_config()
    if reread_prices:  # ネットワークを使わない
        from app.config import get_settings
        from collection.colorme.collector import reread_list_prices

        html_dir = Path(get_settings().raw_dir) / "colorme"
        shops = cfg.select(shop_ids)
        out_r = {s.id: reread_list_prices(ctx.db, s.id, html_dir) for s in shops}
        return 0, {"reread_prices": out_r, "process": do_process(ctx)}
    if refetch_days is not None:
        cfg = dataclasses.replace(cfg, refetch_days=max(0.0, refetch_days))
    shops = cfg.select(shop_ids)
    results = colorme_collect(
        ctx.db, cfg, shops, load_masters(CONFIG_DIR), limit=limit, dry_run=dry_run
    )
    code = shop_exit_code(results)
    out_: dict[str, Any] = {"shops": [r.as_dict() for r in results]}
    if failed := failed_shops(results):
        out_["failed_shops"] = failed
    if not dry_run:
        shop_health.record(ctx.db, "colorme", results)
        keys = [k for r in results for k in r.keys]
        out_["stored"] = len(keys)
        # ブランド: 読み方で付け直し、マスタにないブランドを追加する（2026-12-10 ユーザー判断）
        rules = shop_rules(list(cfg.shops))
        refreshed = refresh_brands(ctx.db, rules, load_masters(CONFIG_DIR))
        added = register_brands(
            ctx.db, load_masters(CONFIG_DIR), ignore=shop_ignores(list(cfg.shops))
        )
        brand_master.invalidate()
        if added:  # 追加したブランドの表記にそろえる（「Mossir Hive」→ Mossir）
            refreshed += refresh_brands(ctx.db, rules, load_masters(CONFIG_DIR))
        out_["brands_refreshed"] = refreshed
        out_["brands_added"] = added
        if finish:  # 追加したブランドがあれば加工ルールのバージョンが変わり、全件を加工し直す
            out_["process"] = do_process(ctx)
            out_["group"] = run_grouping(ctx.repo, ctx.db)
    return code, out_


def do_shopify(
    ctx: Context,
    shop_ids: list[str] | None,
    limit: int | None,
    dry_run: bool,
    start_page: int = 1,
    reconvert: bool = False,
    *,
    finish: bool = True,
) -> tuple[int, dict]:
    """Shopify の店舗の products.json を取り、加工・重複まとめまで（カラーミーと同じ流れ）。

    finish=False なら加工の前まで（collect-all で最後にまとめて加工する）。"""
    from app import brand_master
    from app.masters import load_masters
    from collection.shop_common import failed_shops
    from collection.shopify.brands import refresh_brands, register_brands, shop_ignores
    from collection.shopify.collector import collect as shopify_collect
    from collection.shopify.collector import exit_code
    from collection.shopify.collector import reconvert as shopify_reconvert

    cfg = load_shopify_config()
    shops = cfg.select(shop_ids)
    if reconvert:  # ネットワークを使わない
        from app.category_master import get_master

        raw_dir = Path(ctx.settings.raw_dir) / "shopify"
        m = load_masters(CONFIG_DIR)
        results = [shopify_reconvert(ctx.db, s, m, raw_dir, get_master()) for s in shops]
        dry_run = False
    else:
        results = shopify_collect(
            ctx.db,
            cfg,
            shops,
            load_masters(CONFIG_DIR),
            limit=limit,
            dry_run=dry_run,
            start_page=start_page,
        )
    code = exit_code(results)
    out_: dict[str, Any] = {"shops": [r.as_dict() for r in results]}
    if failed := failed_shops(results):
        out_["failed_shops"] = failed
    if code == 2:
        out_["next"] = "429 で止まった店がある。15分以上あけて再実行する"
    elif code == 4:
        out_["next"] = "401/403 の店がある。再実行しない（店の公開設定を確かめる）"
    elif code == 5:
        out_["next"] = STOPPED_SHOPS
    if not dry_run:
        if not reconvert:  # 取り直しではない（一覧を見ていない）ときは記録しない
            shop_health.record(ctx.db, "shopify", results)
        keys = [k for r in results for k in r.keys]
        out_["stored"] = len(keys)
        ignores = shop_ignores(list(cfg.shops))
        refreshed = refresh_brands(ctx.db, ignores, load_masters(CONFIG_DIR))
        added = register_brands(ctx.db, load_masters(CONFIG_DIR), ignore=ignores)
        brand_master.invalidate()
        if added:  # 追加したブランドの表記にそろえる
            refreshed += refresh_brands(ctx.db, ignores, load_masters(CONFIG_DIR))
        out_["brands_refreshed"] = refreshed
        out_["brands_added"] = added
        if finish:
            out_["process"] = do_process(ctx)
            out_["group"] = run_grouping(ctx.repo, ctx.db)
    return code, out_


ALL_SOURCES = ("yahoo", "colorme", "shopify", "details")
# Shopify は全件の収集にユーザーの許可が要る（collection-policy.md）ので、既定には入れない
DEFAULT_SOURCES = ("yahoo", "colorme", "details")
# 終了コードの重さ（大きいほうを返す）: 4 認証 > 2 中断 > 5 止まった店 > 0
_CODE_WEIGHT = {0: 0, 5: 1, 2: 2, 4: 3}


def do_collect_all(ctx: Context, sources: tuple[str, ...], force: bool = False) -> tuple[int, dict]:
    """全部の取得元を順に取り、最後に1回だけ加工・重複まとめ（python -m collection collect-all）。

    順番: Yahoo!（interval_hours たった店）→ カラーミー → Shopify → Yahoo! の商品詳細。
    Yahoo! が 429・認証エラーで止まったら、同じ API の商品詳細は取らない。ほかの取得元は続ける。
    """
    results: dict[str, Any] = {}
    codes: list[int] = []
    yahoo_stopped = False
    if "yahoo" in sources:
        shops, skipped = due(ctx, select_shops(ctx, None), force)
        code, res = do_collect(ctx, shops) if shops else (0, {"shops": 0})
        res["skipped"] = skipped
        results["yahoo"], yahoo_stopped = res, code in (2, 4)
        codes.append(code)
    if "colorme" in sources:
        code, res = do_colorme(ctx, None, None, False, finish=False)
        results["colorme"] = {k: v for k, v in res.items() if k != "shops"} | {
            "shops": len(res["shops"])
        }
        codes.append(code)
    if "shopify" in sources:
        code, res = do_shopify(ctx, None, None, False, finish=False)
        results["shopify"] = res
        codes.append(code)
    if "details" in sources:
        if yahoo_stopped:
            results["details"] = {"skipped": "Yahoo! が止まったため（同じ API）"}
        else:
            code, res = do_details(ctx, None)
            results["details"] = res
            codes.append(code)
    results["process"] = do_process(ctx)
    results["group"] = run_grouping(ctx.repo, ctx.db)
    st = status(ctx)
    results["shop_warnings"] = st["shop_warnings"]
    results["review_pending"] = st["review_pending"]
    code = max(codes, key=lambda c: _CODE_WEIGHT.get(c, 0), default=0)
    if code == 4:
        results["next"] = "認証エラー（401/403）。原因を確かめるまで再実行しない"
    elif code == 2:
        results["next"] = "429・5xx で止まった取得元がある。15分以上あけて collect-all をやり直す"
    elif code == 5:
        results["next"] = STOPPED_SHOPS
    return code, results


def add_shop_brands(ctx: Context) -> list[str]:
    """Yahoo! の店の、マスタにないブランドをマスタ（DB の brands。自動追加）に足す。

    2026-12-11 ユーザー判断、2026-12-13 から全店（shops.yaml で add_brands: false の店は除く）。
    加工の前に呼ぶ。API は呼ばない。"""
    from app import brand_master
    from app.masters import load_masters
    from collection.colorme.brands import register_brands

    shops = [s.seller_id for s in ctx.cfg.shops if s.add_brands]
    if not shops:
        return []
    added = register_brands(ctx.db, load_masters(CONFIG_DIR), provider="yahoo", shops=shops)
    brand_master.invalidate()
    return added


def do_process(ctx: Context, *, force: bool = False, limit: int | None = None, keys=None) -> dict:
    # 追加したブランドがあれば加工ルールのバージョンが変わり、全件を加工し直す
    added = add_shop_brands(ctx)
    proc = Processor(ctx.db, ctx.cfg)
    before = ctx.db.count_to_process(proc.version)
    stats = proc.run(force=force, limit=limit, keys=keys)
    out_ = {"targets": before, **stats.as_dict()}
    if added:
        out_["brands_added"] = added
    return out_


def storage(ctx: Context) -> dict[str, Any]:
    c = ctx.db.counts()
    return {**c, "raw_files_bytes": ctx.raw.size_bytes()}


def status(ctx: Context) -> dict[str, Any]:
    proc = Processor(ctx.db, ctx.cfg)
    last = ctx.db.latest_run()
    now = datetime.now(UTC)
    shops = [s for s in ctx.cfg.shops if s.enabled]
    due_n = sum(is_due(s, ctx.db.meta(f"shop_completed:{s.seller_id}"), now) for s in shops)
    review = review_status(ctx.repo, ctx.db)
    return {
        "shops": {"enabled": len(shops), "disabled": len(ctx.cfg.shops) - len(shops), "due": due_n},
        "last_run": None
        if last is None
        else {
            "id": last["id"],
            "status": last["status"],
            "started": last["started"],
            "finished": last["finished"],
            "error": last["error"],
            **collect_summary(last["stats"] or {}, last["request_count"]),
        },
        # 気づくべき店（取れなかった・一覧が空・件数の急減・429・7日以上取れていない）
        "shop_warnings": shop_health.warnings(
            ctx.db,
            {
                "colorme": [s.id for s in load_colorme_config().shops if s.enabled],
                "shopify": [s.id for s in load_shopify_config().shops if s.enabled],
            },
            [s.seller_id for s in shops],
            now,
        ),
        "to_process": ctx.db.count_to_process(proc.version),
        "review_pending": review["pending"],
        "unknown_brands": len(unknown_brands(ctx.db, top=100_000)),
        "storage": storage(ctx),
    }


def plan(ctx: Context, ids: list[str] | None) -> dict[str, Any]:
    now = datetime.now(UTC)
    shops = select_shops(ctx, ids) if ids else list(ctx.cfg.shops)
    rows, total_req, unknown = [], 0, 0
    for s in shops:
        last = ctx.db.meta(f"shop_completed:{s.seller_id}")
        saved = ctx.db.meta(f"partitions:{s.seller_id}") or {}
        reused = saved.get("signature") == targets_signature(s, ctx.cfg) and saved.get("leaves")
        leaves = (
            saved["leaves"] if reused else [p.to_dict() for p in initial_partitions(s, ctx.cfg)]
        )
        totals = [lf.get("_total") for lf in leaves]
        est = (
            sum(pages_needed(t, ctx.cfg.page_size) for t in totals)
            if all(t is not None for t in totals)
            else None
        )
        is_due_now = s.enabled and is_due(s, last, now)
        if is_due_now:
            if est is None:
                unknown += 1
            else:
                total_req += est
        rows.append(
            {
                "shop": s.seller_id,
                "name": s.name,
                "enabled": s.enabled,
                "verified": s.verified,
                "strategy": s.strategy,
                "brand_policy": s.brand_policy,
                "interval_hours": s.interval_hours,
                "last_completed": last,
                "due": is_due_now,
                "conditions": len(leaves),
                "reused_split": bool(reused),
                "estimated_requests": est,
                "first_condition": Partition.from_dict(leaves[0]).label(ctx.cfg)
                if leaves
                else None,
            }
        )
    return {
        "page_size": ctx.cfg.page_size,
        "interval_sec": interval_sec(ctx.settings, ctx.cfg),
        "target_categories": len(ctx.cfg.target_categories),
        "due_shops": sum(r["due"] for r in rows),
        "estimated_requests": total_req,
        "shops_without_estimate": unknown,
        "shops": rows,
    }


def probe(ctx: Context, shop_id: str, sizes: list[int]) -> dict[str, Any]:
    shop = ctx.cfg.shop(shop_id)
    if shop is None:
        raise ConfigError(f"shops.yaml にない店舗ID: {shop_id}")
    provider = ctx.provider()
    col = Collector(ctx.db, ctx.raw, provider, ctx.cfg)
    p = initial_partitions(shop, ctx.cfg)[0]
    results = []
    for size in sizes:
        if not 1 <= size <= 999:
            results.append({"results": size, "error": "1〜999 のみ"})
            continue
        try:
            q = p.query(shop.seller_id, 1, size, ctx.cfg.image_size, ctx.cfg.in_stock_only or None)
            page = col.fetch(q, shop=shop)
            results.append({"results": size, "returned": page.returned, "total": page.total})
        except ProviderError as e:
            results.append({"results": size, "error": f"{type(e).__name__}({e.status_code})"})
    return {
        "shop": shop_id,
        "requests": provider.request_count,
        "results": results,
        "note": "正常に返った値を config/collection.yaml の verified_page_sizes に足してから使う",
    }


def colorme_probe(url: str, pages: int) -> int:
    """店の下調べ。収集と同じく、実行前に docs/local/collection-policy.md を読んでおく
    （コンテナには docs/ をマウントしていないので、ここでは確かめない）。"""
    from collection.colorme.probe import probe_shop

    if not url.startswith("https://"):
        out({"error": "input", "message": "--url は https:// で始まる店のURL"})
        return 1
    try:
        ua = load_colorme_config().user_agent
    except ConfigError as e:
        out({"error": "config", "message": str(e)})
        return 1
    out(probe_shop(url, pages=pages, user_agent=ua))
    return 0


def shopify_probe(url: str) -> int:
    """Shopify の店の下調べ（robots.txt と products.json の1ページ目だけ。DB なし）。"""
    from collection.colorme.collector import load_colorme_config as _ua_config
    from collection.shopify.probe import probe_shop

    if not url.startswith("https://"):
        out({"error": "input", "message": "--url は https:// で始まる店のURL"})
        return 1
    try:
        ua = _ua_config().user_agent  # User-Agent はカラーミーと同じ設定
    except ConfigError as e:
        out({"error": "config", "message": str(e)})
        return 1
    res = probe_shop(url, user_agent=ua)
    out(res)
    return {"rate_limited": 2, "forbidden": 4}.get(res.get("error") or res.get("robots"), 0)


def shop_probe(url: str, pages: int) -> int:
    """URL からカラーミーか Shopify かを見分けて下調べし、設定の1行の案を出す（DB なし）。"""
    from collection.shop_probe import probe_url

    if not url.startswith("https://"):
        out({"error": "input", "message": "--url は https:// で始まる店のURL"})
        return 1
    try:
        ua = load_colorme_config().user_agent
    except ConfigError as e:
        out({"error": "config", "message": str(e)})
        return 1
    res = probe_url(url, user_agent=ua, pages=pages)
    out(res)
    err = (res.get("probe") or {}).get("error") or res.get("robots")
    return {"rate_limited": 2, "forbidden": 4, "error": 5}.get(err, 0)


def _sources(text: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in text.split(",") if x.strip())


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    setup_logging()
    if not args.verbose:
        logging.getLogger().setLevel(logging.WARNING)
    if args.cmd == "colorme-probe":  # DB を開かない（収集中でも動く）
        return colorme_probe(args.url, args.pages)
    if args.cmd == "shopify-probe":  # DB を開かない
        return shopify_probe(args.url)
    if args.cmd == "shop-probe":  # DB を開かない
        return shop_probe(args.url, args.pages)
    if args.cmd == "collect-all" and (
        bad := [x for x in _sources(args.sources) if x not in ALL_SOURCES]
    ):  # DB を開く前に確かめる
        out({"error": "input", "message": f"知らない取得元: {', '.join(bad)}"})
        return 1
    try:
        ctx = open_context()
    except ConfigError as e:
        out({"error": "config", "message": str(e)})
        return 1
    try:
        return _dispatch(ctx, args)
    except LockedError as e:
        out({"error": "locked", "message": str(e)})
        return 3
    except (ConfigError, ReviewError) as e:
        out({"error": "input", "message": str(e)})
        return 1
    finally:
        ctx.close()


def do_brands(ctx: Context, args: argparse.Namespace) -> Any:
    from collection import brand_admin

    if args.brands_cmd == "export":
        return brand_admin.export(ctx.repo)
    if args.brands_cmd == "list":
        return brand_admin.search(args.q)
    if args.brands_cmd == "candidates":
        return brand_admin.candidates(ctx.db, args.limit)
    return brand_admin.set_brand(
        ctx.repo,
        args.name,
        aliases=[a.strip() for a in args.aliases.split(",") if a.strip()] if args.aliases else None,
        group=args.group,
        priority=args.priority,
        yahoo_brand_ids=args.yahoo_ids,
        gender=args.gender,
        description=args.description,
        feature=args.feature,
        note=args.note,
    )


def _dispatch(ctx: Context, args: argparse.Namespace) -> int:
    cmd = args.cmd
    if cmd == "brands":
        out(do_brands(ctx, args))
        return 0
    if cmd == "plan":
        out(plan(ctx, args.shop))
        return 0
    if cmd == "status":
        out(status(ctx))
        return 0
    if cmd == "review" and args.review_cmd in ("list", "status", "summary"):
        if args.review_cmd == "list":
            out(list_items(ctx.repo, ctx.db, ctx.cfg, args.type, args.limit, args.offset))
        elif args.review_cmd == "summary":
            out(ctx.db.unit_summary())
        else:
            out(review_status(ctx.repo, ctx.db))
        return 0
    if cmd == "details" and args.dry_run:
        cfg = ctx.cfg
        total, _ = ctx.db.detail_targets(list(cfg.detail_categories), 0, cfg.detail_refetch_days)
        per = cfg.detail_max_items
        out(
            {
                "pending": total,
                "categories": list(cfg.detail_categories),
                "this_run": min(total, per),
                "requests": -(-min(total, per) // 20),
                "min_interval_sec": interval_sec(ctx.settings, cfg),
            }
        )
        return 0
    if cmd == "maintenance" and not args.apply:
        out(run_maintenance(ctx.repo, ctx.raw, ctx.settings.retention_days))
        return 0
    with ctx.lock():
        if cmd in ("collect", "run"):
            shops, skipped = due(ctx, select_shops(ctx, args.shop), args.force)
            code, result = do_collect(ctx, shops) if shops else (0, {"shops": 0})
            result["skipped"] = skipped
            if cmd == "run" and code == 0:
                result["process"] = do_process(ctx)
                result["group"] = run_grouping(ctx.repo, ctx.db)
                result["review_pending"] = review_status(ctx.repo, ctx.db)["pending"]
                result["storage"] = storage(ctx)
            out(result)
            return code
        if cmd == "collect-all":
            code, result = do_collect_all(ctx, _sources(args.sources), args.force)
            out(result)
            return code
        if cmd == "resume":
            run = ctx.db.latest_run(("interrupted", "running"))
            if run is None:
                out({"resumed": None, "message": "中断した収集はありません"})
                return 0
            shops = [s for i in run["shops"] if (s := ctx.cfg.shop(i)) is not None]
            code, result = do_collect(ctx, shops, run["id"])
            out({"resumed": run["id"], **result})
            return code
        if cmd == "process":
            out(do_process(ctx, force=args.all, limit=args.limit))
            return 0
        if cmd == "colorme":
            code, result = do_colorme(
                ctx, args.shop, args.limit, args.dry_run, args.refetch_days, args.reread_prices
            )
            if code == 5:
                result["next"] = STOPPED_SHOPS
            out(result)
            return code
        if cmd == "shopify":
            code, result = do_shopify(
                ctx, args.shop, args.limit, args.dry_run, args.start_page, args.reconvert
            )
            out(result)
            return code
        if cmd == "details":
            code, result = do_details(ctx, args.limit)
            out(result)
            return code
        if cmd == "group":
            out(run_grouping(ctx.repo, ctx.db, force=args.force))
            return 0
        if cmd == "reindex":
            out({"reindexed": ctx.db.reindex_search()})
            return 0
        if cmd == "review":  # apply
            text = sys.stdin.read() if args.path == "-" else Path(args.path).read_text("utf-8")
            try:
                decisions = json.loads(text)
            except json.JSONDecodeError as e:
                raise ReviewError(f"JSON として読めません（{e.lineno}行目）") from None
            res = apply_decisions(ctx.repo, ctx.db, decisions, args.by)
            keys = res.pop("keys")
            if keys:
                res["process"] = do_process(ctx, keys=keys)
            # 判断を受け付けたら重複まとめも作り直す（以前は group を別に実行していた。2026-12-19）
            if res["accepted"] and not args.no_group:
                res["group"] = run_grouping(ctx.repo, ctx.db)
            out(res)
            return 0
        if cmd == "maintenance":
            out(
                run_maintenance(
                    ctx.repo,
                    ctx.raw,
                    ctx.settings.retention_days,
                    apply=True,
                    remove_unpublished=args.remove_unpublished,
                )
            )
            return 0
        if cmd == "ingest-raw":
            out(ingest_raw_files(ctx.raw, ctx.db))
            return 0
        if cmd == "probe-page-size":
            sizes = [int(x) for x in args.sizes.split(",") if x.strip()]
            out(probe(ctx, args.shop, sizes))
            return 0
    raise ConfigError(f"unknown command: {cmd}")


__all__ = ["CollectStats", "main"]
