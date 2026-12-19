"""共通の加工バッチ: RAW → 加工済みマスター（products ＋ product_processing）。

優先順位（加工単位ごと）:
  1. 人の判断（product_overrides, decided_by=user）
  2. 店舗固有の機械加工（processors/shops/）
  3. 共通の機械加工（app/normalize.py の build_product：抽出・分類・ブランド・セール）
  4. LLM の判断（product_overrides, decided_by=llm。根拠の確認済み）
  5. 不明（unknown）・保留（review）
人・LLM の判断は、判断したときの入力（加工単位の input_hash）が変わったら使わない（失効）。

変更の見分け方
- content_hash: 加工に使う項目（商品名・説明・ブランド・カテゴリ・JAN 等）。変わったら加工し直す
- market_hash: 価格・在庫・セール・URL・画像。これだけ変わったら該当の項目だけを同期する
- rules_version: 加工に使うコードとマスタのハッシュ。変わったら全件を機械加工し直す
  （LLM は使わない）
"""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.brand_master import hidden_keys
from app.brand_master import rows as brand_rows
from app.brand_master import signature as brand_signature
from app.category_master import FALLBACK_ID, CategoryMaster, get_master
from app.extraction import clean_text
from app.masters import (
    AUTO_NO_NAME_SEARCH,
    Masters,
    NameMatcher,
    brand_key,
    is_wear_genre,
    load_masters,
)
from app.models.product import (
    CategoryAssignment,
    Evidence,
    MaterialComponent,
    Measurement,
    Product,
)
from app.normalize import build_product, finalize_product
from app.normalize_extra import sale_info
from app.providers.yahoo import YHit, to_product
from app.variants import apply_variants, drop_sizes
from collection.config import CONFIG_DIR, CollectionConfig, stable_hash
from collection.processors.shops import parser_for, parser_sources
from collection.repository import CollectionRepository, RawRow, with_details

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]

# 加工に使う項目（価格・在庫・取得日時・レビュー等は含めない）
CONTENT_KEYS = (
    "code",
    "name",
    "description",
    "headLine",
    "janCode",
    "condition",
    "brand",
    "parentBrands",
    "genreCategory",
    "parentGenreCategories",
)
MARKET_KEYS = ("price", "priceLabel", "inStock", "url", "exImage", "image")
# 加工単位ごとの入力（判断の失効はこの単位で見る）
UNITS: dict[str, tuple[str, ...]] = {
    "brand": ("name", "brand", "parentBrands"),
    "category": ("name", "brand", "parentBrands", "genreCategory", "parentGenreCategories"),
    "measurements": ("name", "headLine", "description"),
    "materials": ("name", "headLine", "description"),
}
# LLM・人が判断を入れられる単位（brand はマスタの編集で直す）
DECIDABLE_UNITS = ("measurements", "materials", "category")
STATUSES = ("pending", "processed", "unknown", "review", "failed")
SOURCES = ("batch", "shop_parser", "llm", "user")

MEASURE_WORDS = (
    "着丈",
    "身幅",
    "肩幅",
    "袖丈",
    "股下",
    "裾幅",
    "ウエスト",
    "わたり",
    "ワタリ",
    "股上",
)
MATERIAL_WORDS = ("素材", "組成", "混率", "品質表示")
# 加工ルールのバージョンに入れるファイル（中身が変わったら全件を機械加工し直す）
RULE_FILES = (
    "app/normalize.py",
    "app/normalize_extra.py",
    "app/colors.py",
    "app/extraction.py",
    "app/category_master.py",
    "app/masters.py",
    "app/grouping.py",
    "app/providers/yahoo.py",
    "app/models/product.py",
    "collection/processors/common.py",
    "config/category_master.yaml",
    "config/color_families.yaml",
    "app/silhouette.py",
    "config/silhouette.yaml",
    "app/material_label.py",
    "config/material_labels.yaml",
    "app/origin.py",
    "config/origin.yaml",
    "app/fabric_features.py",
    "config/fabric_features.yaml",
    "config/detail_features.yaml",
    "app/variants.py",
)


def _pick(hit: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: hit.get(k) for k in keys}


def content_hash(hit: dict[str, Any]) -> str:
    seller = hit.get("seller") if isinstance(hit.get("seller"), dict) else {}
    return stable_hash({**_pick(hit, CONTENT_KEYS), "seller": seller.get("sellerId")}, n=32)


def colorme_stock(hit: dict[str, Any]) -> list[list[Any]] | None:
    """カラーミーのオプション別在庫（変わったら価格・在庫の同期で色×サイズの在庫も更新する）。"""
    cm = hit.get("_colorme")
    if not isinstance(cm, dict):
        return None
    return [
        [v.get("id"), v.get("stock_num"), v.get("option1_value"), v.get("option2_value")]
        for v in cm.get("variants") or []
        if isinstance(v, dict)
    ]


def shopify_stock(hit: dict[str, Any]) -> list[list[Any]] | None:
    """Shopify のバリエーションごとの在庫（available。変わったら色×サイズの在庫も更新する）。"""
    sp = hit.get("_shopify")
    if not isinstance(sp, dict):
        return None
    return [
        [v.get("id"), v.get("available"), v.get("option1"), v.get("option2"), v.get("option3")]
        for v in sp.get("variants") or []
        if isinstance(v, dict)
    ]


def variant_stock(hit: dict[str, Any]) -> list[list[Any]] | None:
    """取得元のバリエーションごとの在庫（カラーミー・Shopify）。Yahoo! の hit は None。"""
    stock = colorme_stock(hit)
    return stock if stock is not None else shopify_stock(hit)


def shop_category(hit: dict[str, Any]) -> str | None:
    """店のカテゴリ名（カラーミー: 大カテゴリ名 / Shopify: 服の種類のタグと性別のタグ）。"""
    if isinstance(hit.get("_colorme"), dict):
        return hit["_colorme"].get("category_name")
    sp = hit.get("_shopify")
    if isinstance(sp, dict):
        words = [sp.get("category_name"), *(sp.get("gender_tags") or [])]
        return " ".join(w for w in words if w) or None
    return None


def market_hash(hit: dict[str, Any]) -> str:
    market = _pick(hit, MARKET_KEYS)
    if (stock := colorme_stock(hit)) is not None:  # Yahoo! の hit はこれまでと同じハッシュ
        market["_colorme_stock"] = stock
    elif (stock := shopify_stock(hit)) is not None:
        market["_shopify_stock"] = stock
    return stable_hash(market, n=32)


def unit_hash(hit: dict[str, Any], unit: str) -> str:
    return stable_hash({"unit": unit, **_pick(hit, UNITS[unit])}, n=32)


@lru_cache(maxsize=8)
def _file_hashes(paths: tuple[str, ...]) -> str:
    h = hashlib.sha256()
    for p in paths:
        path = ROOT / p
        h.update(p.encode())
        h.update(path.read_bytes() if path.exists() else b"-")
    return h.hexdigest()[:16]


def rules_version(cfg: CollectionConfig) -> str:
    return stable_hash(
        {
            "files": _file_hashes(RULE_FILES),
            "shop_parsers": _file_hashes(tuple(parser_sources())),
            "publish": cfg.publish_signature(),
            # ブランドマスタ（DB）の名前・別名・ID が変わったら加工し直す
            "brands": brand_signature(),
        }
    )


def raw_row_from_hit(hit: dict[str, Any], fetched_at: datetime) -> dict[str, Any] | None:
    """API の hit → raw_products の行。

    商品コード・店舗IDがない hit は None（別商品として登録しない）。
    """
    code = hit.get("code")
    seller = hit.get("seller") if isinstance(hit.get("seller"), dict) else {}
    sid = seller.get("sellerId")
    if not isinstance(code, str) or not code or not isinstance(sid, str) or not sid:
        return None
    y = YHit.model_validate(hit)
    image = (y.ex_image.url if y.ex_image else None) or (y.image.medium if y.image else None)
    return {
        "product_id": f"{sid}_{code}",  # 既存の source_product_id と同じ作り方（to_product）
        "external_shop_id": sid,
        "external_product_code": code,
        "brand_id": y.brand.id if y.brand else None,
        "brand_name": y.brand.name if y.brand else None,
        "name": y.name,
        "description": y.description,
        "headline": y.head_line,
        "jan_code": y.jan_code,
        "genre_id": y.genre_category.id if y.genre_category else None,
        "genre_name": y.genre_category.name if y.genre_category else None,
        "condition": y.condition,
        "price": y.price,
        "in_stock": y.in_stock,
        "price_label": hit.get("priceLabel"),
        "url": y.url,
        "image_url": image,
        "raw_json": hit,
        "content_hash": content_hash(hit),
        "market_hash": market_hash(hit),
        "fetched_at": fetched_at,
    }


def unit_text(hit: dict[str, Any]) -> str:
    return " ".join(
        clean_text(hit.get(k)) for k in ("name", "headLine", "description") if hit.get(k)
    )


def norm_text(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"\s+", " ", t).strip()


def genre_names(hit: dict[str, Any]) -> list[str]:
    genres = [hit.get("genreCategory") or {}, *(hit.get("parentGenreCategories") or [])]
    return [str(g.get("name") or "") for g in genres if isinstance(g, dict)]


# ---------------------------------------------------------------------------
# 加工単位の状態
# ---------------------------------------------------------------------------
# 情報があるかどうかの手がかり（抽出できなかったときに、LLM に回すかを決める）
WINDOW_CHARS = 40
_DIGIT_RE = re.compile(r"\d")
_IMAGE_RE = re.compile(r"画像|写真|イメージ図")
_MATERIAL_NAME = (
    r"綿|コットン|ポリエステル|ナイロン|ウール|毛|麻|リネン|レーヨン|アクリル|ポリウレタン|"
    r"シルク|絹|カシミヤ|キュプラ|モダール|テンセル|リヨセル|アセテート|牛革|羊革|豚革"
)
_PERCENT_RE = re.compile(r"\d{1,3}(?:\.\d)?\s*[%％]")
_MATERIAL_PERCENT_RE = re.compile(rf"(?:{_MATERIAL_NAME})\s*[:：]?\s*\d{{1,3}}(?:\.\d)?\s*[%％]")
_MATERIAL_NAME_RE = re.compile(_MATERIAL_NAME)


def _windows(text: str, words: tuple[str, ...]) -> list[str]:
    out = []
    for w in words:
        start = 0
        while (i := text.find(w, start)) >= 0:
            out.append(text[i + len(w) : i + len(w) + WINDOW_CHARS])
            start = i + len(w)
    return out


def measurement_signal(text: str) -> str:
    """寸法の情報が本文にあるか: detected（数字がある）/ see_image / mention_only / absent。"""
    wins = _windows(text, MEASURE_WORDS)
    if not wins:
        return "absent"
    if any(_DIGIT_RE.search(w) for w in wins):
        return "detected"
    if any(_IMAGE_RE.search(w) for w in wins) or _IMAGE_RE.search(text):
        return "see_image"
    return "mention_only"


def material_signal(text: str) -> str:
    """素材の情報が本文にあるか: detected（混率・素材名がある）/ mention_only / absent。"""
    if _MATERIAL_PERCENT_RE.search(text):
        return "detected"
    wins = _windows(text, MATERIAL_WORDS)
    if not wins:
        return "absent"
    if any(_PERCENT_RE.search(w) or _MATERIAL_NAME_RE.search(w) for w in wins):
        return "detected"
    if any(_IMAGE_RE.search(w) for w in wins):
        return "see_image"
    return "mention_only"


def measurement_conflict(p: Product) -> bool:
    """同じサイズに違う値が付いている（表の読み違いの疑い）。"""
    seen: dict[tuple[str, str], float] = {}
    for m in p.measurements:
        for f, v in m.model_dump(exclude={"size", "evidence", "availability"}).items():
            if isinstance(v, bool) or not isinstance(v, int | float):
                continue
            key = ((m.size or "").strip(), f)
            if key in seen and seen[key] != v:
                return True
            seen[key] = v
    return False


def material_conflict(p: Product) -> bool:
    """同じ部位の混率の合計が 100% を大きく超える（複数の組成が混ざった疑い）。"""
    sums: Counter = Counter()
    for c in p.materials:
        if c.percent is not None:
            sums[c.part or ""] += c.percent
    return any(v > 102 for v in sums.values())


def _unit(status: str, reason: str, source: str = "batch") -> dict[str, str]:
    return {"status": status, "source": source, "reason": reason}


def _extraction_unit(found: bool, status: str, conflict: bool, signal: str) -> dict[str, str]:
    if status == "not_applicable":
        return _unit("processed", "not_applicable")  # 服以外の実寸: 扱わない（判断に回さない）
    if found:
        return _unit("review", "conflict") if conflict else _unit("processed", "extracted")
    if status == "unknown":
        return _unit("unknown", "no_text")  # 解析する本文がない
    if signal == "detected":
        return _unit("review", "unparsed")  # 情報はありそうだが読めなかった → 判断の候補
    return _unit("unknown", signal)  # absent / mention_only / see_image → 判断に回さない


def machine_units(p: Product, hit: dict[str, Any]) -> dict[str, dict[str, str]]:
    """共通の機械加工の結果から、加工単位ごとの状態と理由を決める。

    status: processed（決まった）/ unknown（情報がない・本文にない。判断に回さない）/
            review（情報はあるが読めない・矛盾 → 判断の候補）/ failed（技術的な失敗）
    reason: extracted / conflict / unparsed / absent / mention_only / see_image / no_text /
            not_applicable / matched / unmatched / master / not_master
    """
    text = unit_text(hit)
    return {
        "brand": _unit("processed", "master") if p.master_brand else _unit("unknown", "not_master"),
        "category": _unit("review", "unmatched")
        if p.own_category is None or p.own_category.matched_by == "fallback"
        else _unit("processed", "matched"),
        "measurements": _extraction_unit(
            p.measurements_status == "found",
            p.measurements_status,
            measurement_conflict(p),
            measurement_signal(text),
        ),
        "materials": _extraction_unit(
            p.materials_status == "found",
            p.materials_status,
            material_conflict(p),
            material_signal(text),
        ),
    }


def apply_override(p: Product, unit: str, ov: dict[str, Any], master: CategoryMaster) -> None:
    """人・LLM の判断を Product に書き込む（値の検証は review.apply で済んでいる）。"""
    by = ov["decided_by"]
    if ov["status"] == "unknown":
        if unit == "measurements":
            p.measurements, p.measurements_status = [], "not_found"
        elif unit == "materials":
            p.materials, p.materials_status = [], "not_found"
        return
    ev = Evidence(source_field="description", snippet=(ov.get("evidence") or "")[:200])
    if unit == "measurements":
        p.measurements = [Measurement(**m, evidence=ev) for m in ov["value"]]
        p.measurements_status = "found"
    elif unit == "materials":
        p.materials = [MaterialComponent(**m, evidence=ev) for m in ov["value"]]
        p.materials_status = "found"
    elif unit == "category":
        cid = ov["value"]
        p.own_category = CategoryAssignment(
            id=cid,
            name=master.nodes[cid].name,
            path=master.path(cid),
            matched_by=f"{by}:override",
        )
        p.own_category_ids = master.ancestors_and_self(cid)


@dataclass
class ProcessStats:
    processed: int = 0
    new: int = 0
    published: int = 0
    unpublished: dict[str, int] = field(default_factory=Counter)
    market_synced: int = 0
    # products のほうが新しく書き換えなかった件数（同期済み・加工済みにせず、次の実行で確かめる）
    stale_skipped: int = 0
    failed: int = 0
    overrides_applied: int = 0
    overrides_expired: int = 0
    units: dict[str, Counter] = field(default_factory=dict)
    touched: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "processed": self.processed,
            "new": self.new,
            "published": self.published,
            "unpublished": dict(self.unpublished),
            "market_synced": self.market_synced,
            "stale_skipped": self.stale_skipped,
            "failed": self.failed,
            "overrides_applied": self.overrides_applied,
            "overrides_expired": self.overrides_expired,
            "units": {u: dict(c) for u, c in self.units.items()},
            "touched": self.touched,
        }


class Processor:
    def __init__(
        self,
        db: CollectionRepository,
        cfg: CollectionConfig,
        master: CategoryMaster | None = None,
        masters: Masters | None = None,
    ) -> None:
        self.db = db
        self.cfg = cfg
        self.master = master or get_master()
        self.masters = masters or load_masters(CONFIG_DIR)
        self.hidden = hidden_keys(CONFIG_DIR)
        # ブランド欄が空の商品は、商品名の不要ブランド名（単語の区切りつき）で外す（2026-12-19）。
        # ブランドではない名前（not_brand の CAMP・BIKE など）とふつうの語（CHROME など）は
        # 商品名から探さない（「NYLON CAMP SHIRT」を外していた）。
        # マスタのブランドも名前にあれば載せる（_unwanted_name_only）
        names = [
            a
            for r in brand_rows(CONFIG_DIR)
            if r["unwanted"] and r["unwanted_reason"] != "not_brand"
            for a in [r["name"], *(r["aliases"] or [])]
            if brand_key(a) not in AUTO_NO_NAME_SEARCH
        ]
        self.hidden_names = NameMatcher(dict.fromkeys(names, ""), frozenset(names))
        self.version = rules_version(cfg)

    def _unwanted_name_only(self, name: str | None) -> bool:
        """商品名に不要ブランドの名前があり、マスタのブランドの名前がないか。

        マスタのブランドが名前にあれば載せる（2026-12-19 ユーザー判断。「NEW ERA ... MLB」の
        キャップや「Santa Cruz × SEDAN ALL-PURPOSE」のようなコラボを外さないため）。
        """
        if self.hidden_names.find(name) is None:
            return False
        return self.masters.matcher().find(name) is None

    # -- 1件 ---------------------------------------------------------------
    def publish(self, hit: dict[str, Any]) -> tuple[bool, str | None]:
        seller = (hit.get("seller") or {}).get("sellerId")
        shop = self.cfg.shop(seller) if seller else None
        if shop is not None:
            ok, reason = shop.allows(hit)
            if not ok:
                return False, reason
        genres = genre_names(hit)
        # キッズは載せない（2026-12-11 ユーザー決定）。商品名・取得元のカテゴリ・店のカテゴリで判定
        shop_cat = shop_category(hit)
        if self.master.is_kids(hit.get("name"), shop_cat, *genres):
            return False, "kids"
        # 取得元にカテゴリがない商品（カラーミー）は、商品名で服以外と分かれば載せない
        if not any(genres) and self.master.is_non_wear_name(hit.get("name")):
            return False, "non_wear"
        # 不要ブランド（DB の brands.unwanted。2026-12-13 ユーザー判断）は載せない
        brand = (hit.get("brand") or {}).get("name")
        if brand_key(brand) in self.hidden:
            return False, "hidden_brand"
        if not brand and self._unwanted_name_only(hit.get("name")):
            return False, "hidden_brand"
        if self.masters.keep_hit(hit):
            return True, None
        if is_wear_genre(genres) is False:
            return False, "non_wear"
        if self.cfg.publish_unknown_brands:
            return True, None
        return False, "not_master_brand"

    def build(
        self,
        raw: RawRow,
        overrides: dict[str, dict],
        detail: str | None = None,
        inventories: tuple[Any, datetime] | None = None,
    ) -> tuple[Product, dict, Counter]:
        # 商品詳細（itemLookup）の文章があれば説明文に足して加工する（実寸・素材の入力が変わる）
        # inventories: 商品詳細の (Inventories, 取得日時)。色×サイズの在庫に使う
        hit = with_details(raw.raw_json, detail)
        p = build_product(
            YHit.model_validate(hit),
            raw.fetched_at,
            self.master,
            shop_category(hit),
            raw=hit,
            inventories=inventories,
        )
        p.source, p.source_product_id = raw.provider, raw.product_id
        units = machine_units(p, hit)
        parser = parser_for(raw.external_shop_id)
        if parser is not None:
            for unit in parser(hit, p) or ():
                units[unit] = _unit("processed", "extracted", "shop_parser")
        events: Counter = Counter()
        for unit, ov in overrides.items():
            if unit not in units:
                continue
            if ov["input_hash"] != unit_hash(hit, unit):
                events["expired"] += 1  # 判断したときと入力が違う → 使わない
                continue
            machine_done = units[unit]["status"] == "processed"
            if ov["decided_by"] == "user" or not machine_done:
                apply_override(p, unit, ov, self.master)
                units[unit] = _unit(ov["status"], "decided", ov["decided_by"])
                events["applied"] += 1
        # 店舗固有の加工・人や LLM の判断のあとで、もう一度仕上げる（app/normalize.py）。
        # 丈のルールは実寸・カテゴリの判断を反映したときだけ。人が実寸を入れた商品は、
        # 服以外でも実寸を消さない
        if finalize_product(
            p,
            self.master,
            length_rules=bool(events["applied"]),
            measure_scope=units["measurements"].get("source") != "user",
        ):
            units["measurements"] = _unit("processed", "not_applicable")
        for unit in units:
            units[unit]["input_hash"] = unit_hash(hit, unit)
        return p, units, events

    # -- バッチ ------------------------------------------------------------
    def run(
        self,
        *,
        force: bool = False,
        keys: list[tuple[str, str]] | None = None,
        limit: int | None = None,
        batch: int = 500,
    ) -> ProcessStats:
        stats = ProcessStats()
        after = ("", "")
        done = 0
        while limit is None or done < limit:
            size = batch if limit is None else min(batch, limit - done)
            rows = self.db.rows_to_process(
                self.version, after=after, limit=size, force=force, keys=keys
            )
            if not rows:
                break
            self._process_rows(rows, stats)
            done += len(rows)
            after = (rows[-1].provider, rows[-1].product_id)
        self._sync_market(stats)
        stats.touched = self.db.touch_seen()
        return stats

    def _process_rows(self, rows: list[RawRow], stats: ProcessStats) -> None:
        keys = [(r.provider, r.product_id) for r in rows]
        overrides = self.db.overrides_for(keys)
        # 1回分に複数の取得元が混ざることがある（取得元・ID 順に区切るため境目で混ざる）。
        # 取得元ごとに読み、(取得元, ID) で引く（先頭の行の取得元だけで読むと、残りの詳細が欠ける）
        existing: dict[tuple[str, str], dict] = {}
        details: dict[tuple[str, str], Any] = {}
        inventories: dict[tuple[str, str], Any] = {}
        for prov in dict.fromkeys(r.provider for r in rows):
            ids = [r.product_id for r in rows if r.provider == prov]
            for dst, got in (
                (existing, self.db.raw_states(prov, ids)),
                (details, self.db.detail_texts(prov, ids)),
                (inventories, self.db.detail_inventories(prov, ids)),
            ):
                dst.update({(prov, pid): v for pid, v in got.items()})
        items = []
        for raw in rows:
            ovs = overrides.get((raw.provider, raw.product_id), {})
            try:
                p, units, events = self.build(
                    raw,
                    ovs,
                    details.get((raw.provider, raw.product_id)),
                    inventories.get((raw.provider, raw.product_id)),
                )
                publish, reason = self.publish(raw.raw_json)
            except Exception as e:  # noqa: BLE001  1件の失敗で全体を止めない（再試行できる）
                logger.warning("process failed %s: %s", raw.product_id, type(e).__name__)
                stats.failed += 1
                items.append(
                    {
                        "raw": raw,
                        "product": None,
                        "state": {
                            "rules_version": self.version,
                            "units": {u: _unit("failed", type(e).__name__) for u in UNITS},
                            "publish": False,
                            "publish_reason": f"failed:{type(e).__name__}",
                            "needs_process": True,
                        },
                    }
                )
                continue
            stats.processed += 1
            prev = existing.get((raw.provider, raw.product_id), {})
            stats.new += prev.get("processed_hash") is None
            stats.overrides_applied += events["applied"]
            stats.overrides_expired += events["expired"]
            for u, st in units.items():
                stats.units.setdefault(u, Counter())[st["status"]] += 1
            if publish:
                stats.published += 1
            else:
                stats.unpublished[reason or "unknown"] += 1
            items.append(
                {
                    "raw": raw,
                    "product": product_columns(p, raw) if publish else None,
                    "state": {
                        "rules_version": self.version,
                        "units": units,
                        "publish": publish,
                        "publish_reason": reason,
                        "needs_process": False,
                    },
                }
            )
        stats.stale_skipped += self.db.save_processed(items)

    def _sync_market(self, stats: ProcessStats) -> None:
        # 書き換えなかった（products のほうが新しい）商品は同期済みにならず残るので、
        # 先頭から取り直さずに順に進める
        after = ("", "")
        while True:
            rows = self.db.rows_market_changed(self.version, after=after)
            if not rows:
                return
            after = (rows[-1][0], rows[-1][1])
            items = []
            for source, pid, hit, mhash, fetched, product in rows:
                item: dict[str, Any] = {
                    "source": source,
                    "id": pid,
                    "market_hash": mhash,
                    "product": None,
                }
                if product is not None:
                    y = YHit.model_validate(hit)
                    p = Product.model_validate(product)
                    base = to_product(y, fetched)
                    p.price = y.price
                    p.sale = sale_info(y.price, y.price_label, y.name)
                    p.availability.item_in_stock = y.in_stock
                    if variant_stock(hit) is not None:
                        # カラーミー・Shopify のバリエーション別在庫は取るたびに変わる
                        apply_variants(p, hit, fetched_at=fetched)
                        drop_sizes(p)  # 小物はサイズを扱わない（finalize_product と同じ）
                    p.product_url, p.image_url, p.fetched_at = (
                        base.product_url,
                        base.image_url,
                        fetched,
                    )
                    s = p.sale
                    item.update(
                        product=p.model_dump(mode="json"),
                        price=p.price,
                        in_stock=y.in_stock,
                        sale_kind=s.kind if s else None,
                        discount=s.discount_rate if s else None,
                        sale_end=s.period_end if s else None,
                        fetched=fetched,
                    )
                items.append(item)
            stale = self.db.save_market(items)
            stats.market_synced += len(items) - stale
            stats.stale_skipped += stale


def product_columns(p: Product, raw: RawRow) -> dict[str, Any]:
    s = p.sale
    return {
        "source": raw.provider,
        "id": raw.product_id,
        "brand": p.brand,
        "brand_id": p.brand_id,
        "shop_id": p.shop.shop_id if p.shop else raw.external_shop_id,
        "price": p.price,
        "condition": p.condition,
        "in_stock": p.availability.item_in_stock,
        "product": p.model_dump(mode="json"),
        "first_seen": raw.first_seen_at,
        "fetched": raw.fetched_at,
        "cat": p.own_category.id if p.own_category else None,
        "cats": p.own_category_ids,
        "gender": p.gender,
        "master_brand": p.master_brand,
        "sale_kind": s.kind if s else None,
        "discount": s.discount_rate if s else None,
        "sale_end": s.period_end if s else None,
    }


__all__ = [
    "DECIDABLE_UNITS",
    "FALLBACK_ID",
    "Processor",
    "content_hash",
    "market_hash",
    "raw_row_from_hit",
    "rules_version",
    "unit_hash",
    "unit_text",
]
