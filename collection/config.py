"""収集基盤の設定: config/collection.yaml と、shops.yaml の店舗ごとの collection。

店舗ごとの方針
- strategy: shop_category（店舗 × 対象カテゴリ。基本） / shop_brands（店舗 × request_brands の
  ブランドID。不要な商品が極端に多い大きな店舗だけ）
- brand_policy: all / exclude（exclude_brands を除く） / include（include_brands だけ）
  取得後に Python で判定する（API の条件ではない）。API の条件で絞るのは request_brands だけ
- enabled: false で収集を止める
ブランドはマスタ（DB の brands）の name で書く。判定はブランドID・正規化した名前・別名で行い、
除外では商品名の部分一致を使わない（誤って除外しないため）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.brand_master import load_brands
from app.categories import CategoryNode, load_categories
from app.config_files import read_yaml
from app.masters import NO_BRAND, NameMatcher, brand_key

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
STRATEGIES = ("shop_category", "shop_brands")
BRAND_POLICIES = ("all", "exclude", "include")
SHOP_COLLECTION_KEYS = {
    "strategy",
    "interval_hours",
    "brand_policy",
    "include_brands",
    "exclude_brands",
    "request_brands",
}
MIN_INTERVAL_SEC = 3.0


class ConfigError(ValueError):
    """設定の誤り（店舗IDの重複・マスタにないブランドなど）。"""


def stable_hash(value: Any, n: int = 16) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


@dataclass(frozen=True)
class BrandRef:
    """マスタのブランド1つ（ID・正規化した名前・別名）。"""

    name: str
    ids: frozenset[int]
    keys: frozenset[str]
    aliases: tuple[str, ...]

    def matches(self, ids: set[int], keys: set[str]) -> bool:
        return bool(self.ids & ids or self.keys & keys)


def hit_brand(hit: dict[str, Any]) -> tuple[set[int], set[str], bool]:
    """(ブランドID, 正規化したブランド名, ブランド未登録か)。親ブランドも含める。"""
    brands = [hit.get("brand") or {}, *(hit.get("parentBrands") or [])]
    brands = [b for b in brands if isinstance(b, dict)]
    ids = {b["id"] for b in brands if isinstance(b.get("id"), int) and b["id"] > 0}
    keys = {k for b in brands if (k := brand_key(b.get("name"))) and k not in NO_BRAND}
    own = hit.get("brand") if isinstance(hit.get("brand"), dict) else {}
    unregistered = not (own.get("id") or brand_key(own.get("name")) not in NO_BRAND)
    return ids, keys, unregistered


@dataclass(frozen=True)
class ShopPolicy:
    name: str
    seller_id: str
    enabled: bool = True
    # マスタにないブランドを DB の brands に自動追加して表示する（カラーミー・Shopify と同じ）。
    # 2026-12-13 ユーザー判断で全店が既定（止める店だけ shops.yaml に add_brands: false）
    add_brands: bool = True
    verified: bool = False
    strategy: str = "shop_category"
    interval_hours: float = 24.0
    brand_policy: str = "all"
    include: tuple[BrandRef, ...] = ()
    exclude: tuple[BrandRef, ...] = ()
    request: tuple[BrandRef, ...] = ()

    def request_brand_ids(self) -> tuple[int, ...]:
        return tuple(sorted({i for b in self.request for i in b.ids}))

    def signature(self) -> str:
        """収集の条件に効く設定のハッシュ（前回の分割を使い回してよいかの判定用）。"""
        return stable_hash(
            {
                "strategy": self.strategy,
                "request": self.request_brand_ids(),
            }
        )

    def policy_signature(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "brand_policy": self.brand_policy,
            "include": sorted(b.name for b in self.include),
            "exclude": sorted(b.name for b in self.exclude),
        }

    def allows(self, hit: dict[str, Any]) -> tuple[bool, str | None]:
        """取得した商品をこの店舗の方針で残すか。(残すか, 残さない理由)"""
        # 止めた店（enabled: false）は、保存済みの商品も載せない（2026-12-22 ユーザー判断。
        # インポートセレクトmusee を丸ごと外すため。生データは消さず、戻せば次の加工で載る）
        if not self.enabled:
            return False, "shop_disabled"
        if self.brand_policy == "all":
            return True, None
        ids, keys, unregistered = hit_brand(hit)
        if self.brand_policy == "exclude":
            if any(b.matches(ids, keys) for b in self.exclude):
                return False, "brand_excluded"
            return True, None
        if any(b.matches(ids, keys) for b in self.include):
            return True, None
        # ブランド未登録の商品だけ、商品名のブランド名（短い名前は単語の区切りつき）で判定する
        if unregistered:
            matcher = NameMatcher({a: a for b in self.include for a in b.aliases})
            if matcher.find(hit.get("name")) is not None:
                return True, None
        return False, "brand_not_included"


@dataclass(frozen=True)
class CollectionConfig:
    page_size: int
    verified_page_sizes: tuple[int, ...]
    min_interval_sec: float
    image_size: int
    target_categories: tuple[int, ...]
    category_children: dict[int, tuple[int, ...]]
    category_names: dict[int, str]
    price_min: int
    price_max: int
    price_min_width: int
    publish_unknown_brands: bool
    share_input_types: tuple[str, ...]
    shops: tuple[ShopPolicy, ...] = field(default_factory=tuple)
    # 商品詳細（itemLookup）: 対象の独自カテゴリ（空なら全部）・1回の最大件数・取り直す日数
    detail_categories: tuple[str, ...] = ("pants",)
    detail_max_items: int = 2000
    detail_refetch_days: float = 0.0  # 0 = 取り直さない
    # 一覧で在庫ありだけを取る（2026-12-11 ユーザー判断）。
    # 完了した店で一覧に出なかった商品は在庫切れにする
    in_stock_only: bool = True
    # 在庫切れにする件数が、その店の在庫あり（対象カテゴリ内）のこの割合を超えたら更新しない
    stock_out_max_ratio: float = 0.5

    def shop(self, seller_id: str) -> ShopPolicy | None:
        return next((s for s in self.shops if s.seller_id == seller_id), None)

    def publish_signature(self) -> str:
        """掲載の判定に効く設定（加工ルールのバージョンに入れる）。"""
        return stable_hash(
            {
                "unknown_brands": self.publish_unknown_brands,
                "shops": {s.seller_id: s.policy_signature() for s in self.shops},
            }
        )


def _brand_refs(brands: list[dict[str, Any]]) -> dict[str, BrandRef]:
    refs = {}
    for b in brands:
        aliases = tuple(a for a in [b["name"], *(b.get("aliases") or [])] if a)
        refs[brand_key(b["name"])] = BrandRef(
            name=b["name"],
            ids=frozenset(b.get("yahoo_brand_ids") or []),
            keys=frozenset(k for a in aliases if (k := brand_key(a))),
            aliases=aliases,
        )
    return refs


def _resolve(names: Any, refs: dict[str, BrandRef], shop: str, key: str) -> tuple[BrandRef, ...]:
    if names is None:
        return ()
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ConfigError(f"{shop}: {key} はブランド名のリストで書いてください")
    out = []
    for n in names:
        ref = refs.get(brand_key(n))
        if ref is None:
            raise ConfigError(f"{shop}: {key} の「{n}」がブランドマスタにありません")
        out.append(ref)
    return tuple(out)


def parse_shop(
    s: dict[str, Any], defaults: dict[str, Any], refs: dict[str, BrandRef]
) -> ShopPolicy:
    sid = s.get("yahoo_seller_id")
    name = s.get("name") or sid
    c = s.get("collection") or {}
    unknown = set(c) - SHOP_COLLECTION_KEYS
    if unknown:
        raise ConfigError(f"{name}: collection に未知の項目があります: {sorted(unknown)}")
    merged = {**defaults, **c}
    strategy = merged.get("strategy", "shop_category")
    policy = merged.get("brand_policy", "all")
    if strategy not in STRATEGIES:
        raise ConfigError(f"{name}: strategy は {STRATEGIES} のどれか")
    if policy not in BRAND_POLICIES:
        raise ConfigError(f"{name}: brand_policy は {BRAND_POLICIES} のどれか")
    include = _resolve(c.get("include_brands"), refs, name, "include_brands")
    exclude = _resolve(c.get("exclude_brands"), refs, name, "exclude_brands")
    request = _resolve(c.get("request_brands"), refs, name, "request_brands")
    if policy == "include" and not include:
        raise ConfigError(f"{name}: brand_policy: include には include_brands が必要です")
    if policy == "exclude" and not exclude:
        raise ConfigError(f"{name}: brand_policy: exclude には exclude_brands が必要です")
    if policy != "include" and include or policy != "exclude" and exclude:
        raise ConfigError(f"{name}: include_brands / exclude_brands が brand_policy と合いません")
    if strategy == "shop_brands":
        if not request:
            raise ConfigError(f"{name}: strategy: shop_brands には request_brands が必要です")
        missing = [b.name for b in request if not b.ids]
        if missing:
            raise ConfigError(f"{name}: request_brands にブランドIDのないブランド: {missing}")
    elif request:
        raise ConfigError(f"{name}: request_brands は strategy: shop_brands のときだけ使えます")
    hours = float(merged.get("interval_hours", 24))
    if hours <= 0:
        raise ConfigError(f"{name}: interval_hours は正の数")
    enabled = s.get("enabled", True)
    add_brands = s.get("add_brands", True)
    if not isinstance(add_brands, bool):
        raise ConfigError(f"{name}: add_brands は true / false")
    if not isinstance(enabled, bool):
        raise ConfigError(f"{name}: enabled は true / false")
    return ShopPolicy(
        name=name,
        seller_id=sid,
        enabled=enabled,
        add_brands=add_brands,
        verified=bool(s.get("verified")),
        strategy=strategy,
        interval_hours=hours,
        brand_policy=policy,
        include=include,
        exclude=exclude,
        request=request,
    )


def _walk(nodes: list[CategoryNode], children: dict[int, tuple[int, ...]], names: dict) -> None:
    for n in nodes:
        names[n.id] = n.name
        children[n.id] = tuple(c.id for c in n.children)
        _walk(n.children, children, names)


def load_config(config_dir: Path = CONFIG_DIR) -> CollectionConfig:
    doc = read_yaml(config_dir / "collection.yaml")
    shops_doc = read_yaml(config_dir / "shops.yaml")
    # 店ごとのブランドの指定（include・exclude・request）があるときだけマスタ（DB）を読む
    named = any(
        (s.get("collection") or {}).keys() & {"include_brands", "exclude_brands", "request_brands"}
        for s in shops_doc.get("shops") or []
    )
    refs = _brand_refs(load_brands(config_dir)) if named else {}

    page_size = int(doc.get("page_size", 50))
    verified = tuple(int(v) for v in doc.get("verified_page_sizes") or [])
    if page_size not in verified:
        raise ConfigError(
            f"page_size={page_size} は実APIで確認されていません（verified_page_sizes: {verified}）"
        )
    interval = float(doc.get("min_interval_sec", MIN_INTERVAL_SEC))
    if interval < MIN_INTERVAL_SEC:
        raise ConfigError(f"min_interval_sec は {MIN_INTERVAL_SEC} 秒以上")

    children: dict[int, tuple[int, ...]] = {}
    names: dict[int, str] = {}
    _walk(load_categories(config_dir / "yahoo_categories.yaml"), children, names)
    cat = doc.get("categories") or {}
    words = [w for w in cat.get("exclude_words") or [] if w]
    targets = tuple(
        c
        for root in cat.get("roots") or []
        for c in children.get(int(root), ())
        if not any(w in names.get(c, "") for w in words)
    )
    if not targets:
        raise ConfigError("対象カテゴリが空です（categories.roots と yahoo_categories.yaml）")

    defaults = doc.get("defaults") or {}
    shops: list[ShopPolicy] = []
    seen: set[str] = set()
    for s in shops_doc.get("shops") or []:
        if not s.get("yahoo_seller_id"):
            continue  # 店舗IDが未確認（reported_seller_id だけ）の店舗は収集しない
        p = parse_shop(s, defaults, refs)
        if p.seller_id in seen:
            raise ConfigError(f"店舗IDが重複しています: {p.seller_id}")
        seen.add(p.seller_id)
        shops.append(p)

    price = doc.get("price_split") or {}
    review = doc.get("review") or {}
    details = doc.get("details") or {}
    if not isinstance(details, dict):
        raise ConfigError("details は項目の辞書で書いてください")
    return CollectionConfig(
        page_size=page_size,
        verified_page_sizes=verified,
        min_interval_sec=interval,
        image_size=int(doc.get("image_size", 300)),
        target_categories=targets,
        category_children=children,
        category_names=names,
        price_min=int(price.get("min", 0)),
        price_max=int(price.get("max", 10_000_000)),
        price_min_width=int(price.get("min_width", 100)),
        publish_unknown_brands=bool((doc.get("publish") or {}).get("unknown_brands", False)),
        share_input_types=tuple(review.get("share_input_types") or ()),
        shops=tuple(shops),
        detail_categories=tuple(str(c) for c in details.get("categories") or ()),
        detail_max_items=max(1, int(details.get("max_items", 2000))),
        detail_refetch_days=float(details.get("refetch_days", 0)),
        in_stock_only=bool(doc.get("in_stock_only", True)),
        stock_out_max_ratio=float((doc.get("stock_out") or {}).get("max_ratio", 0.5)),
    )
