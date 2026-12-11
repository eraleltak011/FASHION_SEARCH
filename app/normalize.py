"""APIの商品(hit) → 正規化 Product（構造化項目の写像 + 説明文からの抽出）。"""

import re
from datetime import datetime
from typing import Any

from app.category_master import CategoryMaster, get_master
from app.colors import (
    colorme_option_colors,
    colors_from_name,
    merge_colors,
    shopify_option_colors,
)
from app.extraction import extract_all, strip_page_chrome
from app.fabric_features import apply_fabric_features, apply_feature_scope
from app.material_label import apply_material_label
from app.models.product import Product
from app.normalize_extra import (
    brand_resolver,
    color_families,
    master_brand,
    model_from_name,
    sale_info,
)
from app.origin import apply_origin
from app.providers.yahoo import YHit, to_product
from app.silhouette import apply_silhouette
from app.variants import apply_variants, drop_sizes


def classify_hit(
    hit: YHit,
    product: Product,
    master: CategoryMaster | None = None,
    shop_category: str | None = None,
) -> None:
    """取得元のカテゴリ・商品名 → 独自カテゴリマスタへ変換して product に書き込む。"""
    master = master or get_master()
    chain = sorted((c for c in hit.parent_genre_categories if c.name), key=lambda c: c.depth or 0)
    names = [c.name for c in chain]
    ids = [c.id for c in chain if c.id is not None]
    if hit.genre_category and hit.genre_category.name:
        names.append(hit.genre_category.name)
        if hit.genre_category.id is not None:
            ids.append(hit.genre_category.id)
    c = master.classify(
        genre_names_leaf_to_root=list(reversed(names)),
        genre_ids=ids,
        product_name=hit.name,
        brand_names=[b.name for b in [hit.brand, *hit.parent_brands] if b and b.name],
        description=hit.description,
        shop_category=shop_category,
    )
    product.own_category, product.own_category_ids, product.gender = c.primary, c.ids, c.gender
    product.gender_source = c.gender_source


# 実寸を扱わない独自カテゴリ（服以外。2026-12-11 ユーザー判断: 服以外は採寸なし）
NO_MEASURE_CATEGORIES = frozenset({"bags", "shoes", "hats", "goods"})
# 実寸が読めなかったときだけ採寸不要にする独自カテゴリ（2026-12-11 ユーザー判断）。
# other には服以外（雑貨・本など）が多いが、カテゴリが決まらなかった服もあり、読めた実寸は残す
NO_MEASURE_IF_MISSING = frozenset({"other"})


def measurements_applicable(p: Product, master: CategoryMaster | None = None) -> bool:
    """実寸を扱う商品か。主カテゴリが服以外（バッグ・靴・帽子・小物）なら False。

    カテゴリ未決定（None・その他）は従来どおり扱う（服かどうか分からないため）。
    """
    if p.own_category is None:
        return True
    master = master or get_master()
    if p.own_category.id not in master.nodes:
        return True
    return master.group(p.own_category.id) not in NO_MEASURE_CATEGORIES


def _missing_and_optional(p: Product, master: CategoryMaster | None) -> bool:
    """実寸が読めておらず、主カテゴリが other（採寸不要）。"""
    if p.measurements or p.own_category is None:
        return False
    master = master or get_master()
    cid = p.own_category.id
    return cid in master.nodes and master.group(cid) in NO_MEASURE_IF_MISSING


def apply_measure_scope(p: Product, master: CategoryMaster | None = None) -> bool:
    """服以外の商品は実寸を持たない（not_applicable）。対象外にしたら True。

    主カテゴリが other の商品は、実寸が読めなかったときだけ not_applicable にする。"""
    if measurements_applicable(p, master) and not _missing_and_optional(p, master):
        return False
    p.measurements, p.measurements_status = [], "not_applicable"
    return True


_MEN_TAG = re.compile(r"^(?:MEN'?S|MEN|メンズ)$", re.I)
_WOMEN_TAG = re.compile(r"^(?:WOMEN'?S|WOMEN|LADIES|LADY'?S|レディース|ウィメンズ)$", re.I)


def apply_shopify_unisex(p: Product, raw: dict[str, Any]) -> None:
    """Shopify の商品で、性別のタグが MENS 系と WOMENS 系の両方なら unisex
    （2026-12-11 ユーザー判断）。商品名などで性別が決まっていれば変えない。"""
    sp = raw.get("_shopify")
    if p.gender is not None or not isinstance(sp, dict):
        return
    tags = [str(t).strip() for t in sp.get("gender_tags") or []]
    if any(_MEN_TAG.match(t) for t in tags) and any(_WOMEN_TAG.match(t) for t in tags):
        p.gender, p.gender_source = "unisex", "shopify_tags:men+women"


def build_product(
    hit: YHit,
    fetched_at: datetime | None = None,
    master: CategoryMaster | None = None,
    shop_category: str | None = None,
    raw: dict[str, Any] | None = None,
    inventories: tuple[Any, datetime] | None = None,
) -> Product:
    """shop_category: 店のカテゴリ名（カラーミー。性別の根拠に使う）。
    raw: 元の hit（dict）。カラーミーのバリエーション（_colorme）から色・在庫を読むときに使う。
    inventories: Yahoo! の商品詳細の (Inventories, 取得日時)。色×サイズの在庫に使う。"""
    p = to_product(hit, fetched_at)
    if (desc := strip_page_chrome(hit.description)) != hit.description:
        hit = hit.model_copy(update={"description": desc})
    seller_id = hit.seller.seller_id if hit.seller else None
    ex = extract_all(hit.name, hit.head_line, hit.description, seller_id)
    p.materials, p.materials_status = ex.materials, ex.materials_status
    p.fabric_structure, p.fabric_structure_status = ex.fabric_structure, ex.fabric_structure_status
    p.measurements, p.measurements_status = ex.measurements, ex.measurements_status
    p.model_number = ex.model_number
    apply_origin(p, hit.name, hit.head_line, hit.description)
    apply_fabric_features(p, hit.name, hit.head_line, hit.description)
    p.sale = sale_info(hit.price, hit.price_label, hit.name)
    resolver = brand_resolver()
    brand_names = [b.name for b in [hit.brand, *hit.parent_brands] if b and b.name]
    p.master_brand = master_brand(resolver, p.brand_id, p.brand, hit.name)
    # 色: 本文から取り出した色 ＋ 商品名の色（名寄せ辞書） ＋ カラーミーのバリエーションの色
    p.colors = merge_colors(
        ex.colors,
        colors_from_name(hit.name, [*brand_names, p.master_brand or ""]),
        colorme_option_colors(raw or {}),
        shopify_option_colors(raw or {}),
    )
    p.color_families = color_families(p.colors)
    apply_variants(p, raw or {}, fetched_at=fetched_at, inventories=inventories)
    if p.model_number:
        p.model_number_source = "text"
    elif m := model_from_name(resolver, hit.name, brand_names + [p.master_brand or ""]):
        p.model_number, p.model_number_source = m, "name"
    classify_hit(hit, p, master, shop_category)
    apply_shopify_unisex(p, raw or {})
    finalize_product(p, master)
    return p


def finalize_product(
    p: Product,
    master: CategoryMaster | None = None,
    *,
    length_rules: bool = True,
    measure_scope: bool = True,
) -> bool:
    """カテゴリ・実寸・素材が決まったあとの仕上げ。取り込み（build_product）と加工バッチ
    （店舗固有の加工・人や LLM の判断のあと）の両方から、同じ順で呼ぶ。

    1. 服を作らないブランド（靴など）のルール
    2. 股下による丈（ショーツ）のルール（length_rules=False なら飛ばす）
    3. 服以外は実寸を扱わない（measure_scope=False なら飛ばす。人が実寸を入れた商品）。
       小物は色×サイズの在庫からサイズも外す
    4. パンツのシルエット・素材の表示名（実寸・カテゴリ・素材が決まったあとで付ける）
    5. 特徴（ダブルニー・ラグラン など）をアイテムで絞る
    実寸を対象外（not_applicable）にしたら True。
    """
    master = master or get_master()
    master.apply_brand_rules(p)
    if length_rules:
        master.apply_length_rules(p)
    scoped = measure_scope and apply_measure_scope(p, master)
    drop_sizes(p)  # 小物はサイズを扱わない
    apply_silhouette(p)
    apply_material_label(p)
    apply_feature_scope(p)  # 特徴をアイテムで絞る（カテゴリの判断を反映したあと）
    return scoped
