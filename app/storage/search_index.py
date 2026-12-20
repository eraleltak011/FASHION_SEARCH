"""検索用の列・行（products の search 列、product_variants、product_measurements）。

商品の JSON（products.product）を検索のたびに展開すると遅いので、加工バッチ（保存のとき）に
検索で使う値を普通の列と子テーブルに書き出す。中身は products.product と同じ情報で、
products.product を書き換えたら必ず write() で書き直す（ここ以外で書かない）。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from psycopg import Connection

from app.colors import color_families
from app.variants import color_stock_known, normalize_size, sizes_applicable

MEASURE_FIELDS = (
    "waist_cm", "rise_cm", "inseam_cm", "thigh_width_cm", "hem_width_cm",
    "length_cm", "chest_width_cm", "shoulder_cm", "sleeve_cm",
)  # fmt: skip

# products の検索用の列（write() が入れる）
COLUMNS = (
    "s_materials",  # 素材名の配列
    "s_materials_known",  # 素材が読めているか（materials_status = found）
    "s_material_label",  # 素材の組み合わせの表示名（綿100・TC など。当たらない商品は NULL）
    "s_features",  # 生地の名前の特徴（GORE-TEX・SUPPLEX など）
    "s_fabrics",  # 生地構造の配列
    "s_fabrics_known",
    "s_colors",  # 色の表記（商品の色＋色×サイズの在庫の色）
    "s_color_text",  # 色の文字列検索用（色・系統・商品名を小文字でつないだもの）
    "s_text",  # キーワード検索用（商品名・ブランド・マスタのブランドを小文字でつないだもの）
    "s_image",  # 画像の URL（https のものだけ。ブランド・カテゴリの代表画像に使う）
    "s_shop_name",  # 店の名前・URL（ショップの集計・絞り込みの表示名に使う）
    "s_shop_url",
    "s_color_families",  # 色の系統
    "s_silhouette",  # シルエット（ない商品は NULL）
    "s_silhouette_estimated",
    "s_origin",  # 生産国（読めていない商品は NULL）
    "s_stock_sizes",  # 在庫のあるサイズ（併記の英字サイズを含む）
    "s_sizes_known",  # 色×サイズの在庫が取れていて、サイズの区別があり、在庫のあるサイズがある
    # （小物は常に True。サイズの条件に当たらない）
    "s_variant_colors",  # 色×サイズの在庫が取れていて、色の区別があり、在庫のある行がある
    "s_measures_on_variants",  # 実寸のサイズがすべて在庫の表のサイズに当たる
)


def search_text(*parts: Any) -> str:
    """キーワード検索用の文字列（小文字）。検索する言葉も同じく小文字にして LIKE で当てる。"""
    return "\n".join(str(x) for x in parts if x).lower()


def _texts(v: Any) -> list[str]:
    return [str(x) for x in v if x is not None] if isinstance(v, list) else []


def size_key(m: dict[str, Any]) -> str | None:
    """実寸のサイズを在庫の表と同じ書き方に（size_key がない古いデータは読み直す）。"""
    if m.get("size_key"):
        return str(m["size_key"])
    raw = m.get("size")
    if raw is None:
        return None
    n = normalize_size(raw)
    return n[0] if n else re.sub(r"\s", "", unicodedata.normalize("NFKC", str(raw))).upper()


def build(product: dict[str, Any]) -> tuple[dict[str, Any], list[tuple], list[tuple]]:
    """products.product（dict）→ (検索用の列, バリエーションの行, 実寸の行)。"""
    p = product
    variants = [v for v in p.get("variants") or [] if isinstance(v, dict)]
    measures = [m for m in p.get("measurements") or [] if isinstance(m, dict)]
    stock = _texts(p.get("stock_sizes"))
    image = str(p.get("image_url") or "")
    shop = p.get("shop") if isinstance(p.get("shop"), dict) else {}
    found = (p.get("variants_status") or "unknown") == "found" and bool(
        stock
    )  # 在庫のあるサイズがある
    v_rows = []
    for v in variants:
        fam = v.get("families")
        if not isinstance(fam, list):  # families がない古いデータ
            fam = color_families([v["color"]]) if v.get("color") else []
        v_rows.append(
            (v.get("color"), v.get("size"), v.get("size_alias"), v.get("in_stock"), _texts(fam))
        )
    m_rows = []
    for m in measures:
        nums = [
            m.get(f) if isinstance(m.get(f), (int, float)) and not isinstance(m.get(f), bool)
            else None
            for f in MEASURE_FIELDS
        ]  # fmt: skip
        m_rows.append((str(m.get("size") or ""), size_key(m), *nums))
    v_sizes = {s for _, size, alias, _, _ in v_rows for s in (size, alias) if s}
    sil = p.get("silhouette") if isinstance(p.get("silhouette"), dict) else None
    origin = p.get("origin") if isinstance(p.get("origin"), dict) else None
    # 色は商品の色と、色×サイズの在庫の色を合わせる（在庫の表にだけある色もある）
    colors = list(dict.fromkeys([*_texts(p.get("colors")), *(r[0] for r in v_rows if r[0])]))
    families = list(
        dict.fromkeys([*_texts(p.get("color_families")), *(f for r in v_rows for f in r[4])])
    )
    cols = {
        "s_materials": [
            str(x["material"])
            for x in p.get("materials") or []
            if isinstance(x, dict) and x.get("material")
        ],
        "s_materials_known": (p.get("materials_status") or "unknown") == "found",
        "s_material_label": (p.get("material_label") or {}).get("label") or None,
        "s_features": [
            str(x["label"])
            for x in p.get("fabric_features") or []
            if isinstance(x, dict) and x.get("label")
        ],
        "s_fabrics": [
            str(x["name"])
            for x in p.get("fabric_structure") or []
            if isinstance(x, dict) and x.get("name")
        ],
        "s_fabrics_known": (p.get("fabric_structure_status") or "unknown") == "found",
        "s_colors": colors,
        "s_color_text": "\n".join([*colors, *families, str(p.get("product_name") or "")]).lower(),
        "s_text": search_text(p.get("product_name"), p.get("brand"), p.get("master_brand")),
        "s_image": image if image.startswith("https://") else None,
        "s_shop_name": shop.get("name") or None,
        "s_shop_url": shop.get("url") or None,
        "s_color_families": families,
        "s_silhouette": sil.get("value") if sil else None,
        "s_silhouette_estimated": (sil.get("estimated") is not False) if sil else None,
        "s_origin": (
            origin.get("country")
            if origin and (p.get("origin_status") or "unknown") == "found"
            else None
        ),
        "s_stock_sizes": stock,
        # 小物はサイズを扱わない（サイズの条件では「判定不可」ではなく「当たらない」）
        "s_sizes_known": (found and any(r[1] for r in v_rows))
        or not sizes_applicable(_texts(p.get("own_category_ids"))),
        "s_variant_colors": color_stock_known(
            p.get("variants_status"), ((r[0], r[3]) for r in v_rows)
        ),
        "s_measures_on_variants": bool(m_rows) and all(r[1] in v_sizes for r in m_rows),
    }
    return cols, v_rows, m_rows


def write(conn: Connection, source: str, product_id: str, product: dict[str, Any]) -> None:
    """1商品の検索用の列・行を書き直す（products の行があること）。"""
    cols, v_rows, m_rows = build(product)
    sets = ", ".join(f"{c} = %({c})s" for c in COLUMNS)
    conn.execute(
        f"UPDATE products SET {sets} WHERE source = %(source)s AND source_product_id = %(id)s",  # noqa: S608
        {**cols, "source": source, "id": product_id},
    )
    conn.execute(
        "DELETE FROM product_variants WHERE source = %s AND source_product_id = %s",
        (source, product_id),
    )
    conn.execute(
        "DELETE FROM product_measurements WHERE source = %s AND source_product_id = %s",
        (source, product_id),
    )
    if v_rows:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO product_variants (source, source_product_id, color, size, size_alias, "
                "in_stock, families) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [(source, product_id, *r) for r in v_rows],
            )
    if m_rows:
        names = ", ".join(MEASURE_FIELDS)
        marks = ", ".join(["%s"] * (4 + len(MEASURE_FIELDS)))
        with conn.cursor() as cur:
            cur.executemany(
                f"INSERT INTO product_measurements (source, source_product_id, size, size_key, "  # noqa: S608
                f"{names}) VALUES ({marks})",
                [(source, product_id, *r) for r in m_rows],
            )
