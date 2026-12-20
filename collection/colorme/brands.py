"""カラーミーの商品のブランド名を読む・マスタにないブランドを自動で追加する。

カラーミーにはブランドの項目がない。店ごとに書き方が決まっているので、店舗の設定
（config/colorme_shops.yaml の brand_from）で読み方を選ぶ:
- category      店のカテゴリ名がブランド（thread.:「Antwort[アントワート]」）
- name_slash    商品名の「ブランド / 商品名」（TROUPE:「NICENESS / S.BORLAND …」）
- name_bracket  商品名の先頭の【ブランド】（wax:「【MINE】REVERSIBLE …」）
- name_paren    商品名の先頭の「Brand(カナ)」「Brand [カナ]」
                （Fresno:「Mossir(モシール) PARENT …」、
                SUNDAYS BEST:「SUNDAYS BEST [サンデイズ ベスト] HAVE A NICE DAY」）
- name_pipe     商品名の「ブランド | 商品名」（Stripe-inc:「YAECA | UNISEX | …」）
- name_square   商品名の先頭の[ブランド]（「[RINEN][リネン][MILAN RIB …]」）
- name_season   商品名の「ブランド（26FW）品名」のシーズン表記の前
                （W-VISION:「QUIITO（26FW）SCARF …」）

商品名・カテゴリ名の文字参照（&#352; など）は元の文字に戻してから読む。

2026-12-10 ユーザー判断: マスタにないブランドは追加して表示する。ただし読み違い（【USED】など）を
避けるため、同じ店で min_products 件以上の商品に付いている名前だけを追加する。
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections import Counter, defaultdict
from typing import Any

from psycopg.types.json import Jsonb

from app import brand_master
from app.brand_master import hidden_keys
from app.masters import Masters, brand_key, is_wear_genre
from collection.repository import CollectionRepository

RULES = (
    "category",
    "name_slash",
    "name_bracket",
    "name_paren",
    "name_pipe",
    "name_square",
    "name_season",
)
# ブランドではない語（【USED】【予約】や「ALL」カテゴリなど）
STOP = {
    "ALL", "NEW", "NEW ARRIVAL", "NEW ARRIVALS", "SALE", "USED", "VINTAGE", "OUTLET", "PICK UP",
    "RECOMMEND", "RECOMMEND ITEMS", "ITEM", "ITEMS", "LAST ONE", "SOLD OUT", "RESTOCK", "PRE ORDER",
    "予約", "先行予約", "予約商品", "再入荷", "入荷", "新入荷", "限定", "別注", "送料無料",
    "セール",
    "古着", "中古", "一点物", "ギフト", "ノベルティ", "OTHER", "OTHERS", "その他", "福袋",
    "IMPORT", "IMPORT PRODUCTS", "IMPORT PRODCTS", "IMPORT WEAR", "ETC", "ETC...",
}  # fmt: skip
# ブランドではないのに Yahoo! のブランド項目に入っている名前（2026-12-11）。マスタに足さない
# - ブランド登録なし: Yahoo! の「ブランドなし」の表示
# - OLD SKOOL（VANS）・SUPERSTAR（adidas）: 品番・モデル名。MILITARY: 一般語
# - VINTAGE CLOTHING・現地仕入・USED・古着: 古着の区分（2026-12-21。MAIDEN の vendor から足して、
#   商品名に「VINTAGE CLOTHING」のあるブランド欄が空の商品 117点に付いてしまった）
NOT_BRANDS = {
    "ブランド登録なし", "OLD SKOOL", "SUPERSTAR", "MILITARY", "VINTAGE", "ジーンズ",
    "VINTAGE CLOTHING", "現地仕入", "USED", "USED&VINTAGE", "古着",
}  # fmt: skip
# 季節の名前（25AW・26SS・2025 秋冬 など）もブランドではない（品番の「ACY-25AW-003」に当たっていた）
SEASON_NAME_RE = re.compile(r"^(?:20)?\d{2}\s*(?:AW|SS|FW|SP|SU|FA|春夏|秋冬)$", re.I)


def not_brand(name: str) -> bool:
    """マスタに自動で足さない名前か（ブランドでない一般語・古着の区分・季節）。"""
    text = unicodedata.normalize("NFKC", name or "").strip()
    return brand_key(text) in NOT_BRAND_KEYS or bool(SEASON_NAME_RE.match(text))


READING_RE = re.compile(r"\s*[\[(（［][^\])）］]*[\])）］]\s*$")  # 末尾の［カナ］・(カナ)
GENDER_RE = re.compile(r"(?:\s+[-–]\s*|\s+)(?:men'?s|women'?s|unisex|mens|womens|men|women)$", re.I)
SEASON_RE = re.compile(r"\s+(?:SS|AW|FW|S/S|A/W|F/W)\s?\d{2,4}$", re.I)
NAME_SLASH_RE = re.compile(r"^\s*([^/【】\[\]]{2,40}?)\s+/\s+\S")
NAME_BRACKET_RE = re.compile(r"^\s*【([^】]{2,40})】")
NAME_PIPE_RE = re.compile(r"^\s*([^|【】\[\]]{2,40}?)\s*\|\s*\S")
NAME_SQUARE_RE = re.compile(r"^\s*\[([^\]]{2,40})\]")
NAME_SEASON_RE = re.compile(
    r"^\s*([^()（）]{2,40}?)\s*[(（]\s*\d{2}\s*(?:SS|AW|FW|S/S|A/W|F/W)\s*[)）]", re.I
)
NAME_PAREN_RE = re.compile(
    r"^\s*([A-Za-z][A-Za-z0-9&.'’\- ]{1,40}?)\s*[(（\[［][ァ-ヶー・･ 　]+[)）\]］]"
)
NAME_RES = {
    "name_slash": NAME_SLASH_RE,
    "name_bracket": NAME_BRACKET_RE,
    "name_paren": NAME_PAREN_RE,
    "name_pipe": NAME_PIPE_RE,
    "name_square": NAME_SQUARE_RE,
    "name_season": NAME_SEASON_RE,
}
NON_WEAR_HINTS = ("BOOK", "ブック", "雑誌", "本", "MAGAZINE")


def clean(name: str | None) -> str | None:
    if not name:
        return None
    t = unicodedata.normalize("NFKC", html.unescape(name)).strip()
    for _ in range(2):
        t = READING_RE.sub("", t).strip()
        t = GENDER_RE.sub("", t).strip()
        t = SEASON_RE.sub("", t).strip()
    if len(t) < 2 or t.upper() in STOP or re.search(r"\d+\s*%|OFF$", t, re.I):
        return None
    return t


def extract(rules: tuple[str, ...], name: str | None, category: str | None) -> str | None:
    """店舗の読み方（rules の順）で、商品名・カテゴリ名からブランド名を読む。読めなければ None。"""
    for rule in rules:
        cand = None
        if rule == "category":
            if category and is_wear_genre([category]) is not True:
                cand = clean(category)
        elif name and (m := NAME_RES[rule].search(name)):
            cand = clean(m.group(1))
        if cand:
            return cand
    return None


def brand_for(
    rules: tuple[str, ...], name: str | None, category: str | None, masters: Masters | None
) -> str:
    """hit の brand.name。マスタのブランドならその表記、なければ店の書き方から読んだ名前。"""
    name = html.unescape(name) if name else name
    category = html.unescape(category) if category else category
    if masters is not None:
        for text in (category, name):
            if text and (found := masters.matcher().find(text)):
                return found
    return extract(rules, name, category) or ""


def _reading(name: str | None, brand: str) -> list[str]:
    """「Mossir(モシール)」「Antwort[アントワート]」「[RINEN][リネン]」のカナ表記を別名にする。"""
    if not name:
        return []
    m = re.search(re.escape(brand) + r"\s*[\]】]?\s*[\[(（［]([ァ-ヶー・･ 　]+)[\])）］]", name)
    return [m.group(1).strip()] if m else []


def refresh_brands(
    db: CollectionRepository, rules_by_shop: dict[str, tuple[str, ...]], masters: Masters
) -> int:
    """保存済みのカラーミーの商品のブランドを、今の読み方で付け直す（変わった行だけ）。"""
    from collection.processors.common import content_hash

    changed = 0
    with db.connect() as conn, conn.transaction():
        rows = conn.execute(
            "SELECT product_id, external_shop_id, raw_json FROM raw_products "
            "WHERE provider = 'colorme'"
        ).fetchall()
        for pid, shop, hit in rows:
            cm = hit.get("_colorme") or {}
            cat = cm.get("category_name")
            if cat is None and isinstance(hit.get("genreCategory"), dict):
                cat = hit["genreCategory"].get("name") or None
            brand = brand_for(rules_by_shop.get(shop, ()), hit.get("name"), cat, masters)
            if (hit.get("brand") or {}).get("name", "") == brand and "category_name" in cm:
                continue
            hit = {**hit, "brand": {"name": brand}, "_colorme": {**cm, "category_name": cat}}
            # 「ALL」などをジャンルにしていた古い行は、服の種類のカテゴリ名だけ残す
            genre = hit.get("genreCategory")
            if isinstance(genre, dict) and is_wear_genre([genre.get("name") or ""]) is not True:
                hit["genreCategory"] = None
            g = hit.get("genreCategory") or {}
            conn.execute(
                "UPDATE raw_products SET raw_json = %s, brand_name = %s, content_hash = %s, "
                "genre_id = %s, genre_name = %s WHERE provider = 'colorme' AND product_id = %s",
                (Jsonb(hit), brand or None, content_hash(hit), g.get("id"), g.get("name"), pid),
            )
            changed += 1
    return changed


def _norm(name: str) -> str:
    t = unicodedata.normalize("NFKC", name).upper()
    return re.sub(r"\s*[×|/]\s*|\s+X\s+|\s+", " ", t).strip()


NOT_BRAND_KEYS = {brand_key(x) for x in NOT_BRANDS}


def _word_prefix(a: str, b: str) -> bool:
    """a が b の語の頭にあるか（「MOSSIR」と「MOSSIR HIVE」、「POLER」と「POLER × FILTER017」）。"""
    return b.startswith(a + " ")


def register_brands(
    db: CollectionRepository,
    masters: Masters,
    *,
    min_products: int = 2,
    ignore: dict[str, tuple[str, ...]] | None = None,
    provider: str = "colorme",
    shops: list[str] | None = None,
) -> list[str]:
    """マスタにないブランドを DB の brands に足す（origin = auto）。

    - 大文字・小文字・記号の違いは1つにまとめ、いちばん多い書き方を表示名、ほかを別名にする
    - 同じ店で min_products 件以上あるものだけ（【USED】のような読み違いを避ける）
    - ほかのブランド名で始まるもの（「Mossir Hive」「POLeR × FILTER017」）は足さない
      （商品名・別注）。Yahoo! は登録されたブランド名なので、この確認はしない
    - 店舗の設定の brand_ignore・NOT_BRANDS（ブランドではない名前）と、本・雑誌だけの名前は足さない
    provider: colorme / shopify（Shopify は vendor をブランドとして読む。shopify/brands.py）/
      yahoo（Yahoo! に登録されたブランド名。add_brands: false の店は除く）
    shops: この店の商品だけを見る（None は全部の店）
    """
    ignore = ignore or {}
    hidden = hidden_keys()  # 不要ブランド（DB の brands.unwanted）は足し直さない
    # 店のカテゴリ名（本・雑誌かを見る）。固定の3つだけ。Yahoo! はジャンル名
    genre = {
        "colorme": "coalesce(raw_json->'_colorme'->>'category_name', genre_name)",
        "shopify": "coalesce(raw_json->'_shopify'->>'category_name', genre_name)",
        "yahoo": "genre_name",
    }[provider]
    sql = (
        f"SELECT external_shop_id, brand_name, name, {genre} FROM raw_products "  # noqa: S608
        "WHERE provider = %s AND coalesce(brand_name, '') <> ''"
        " AND (%s::text[] IS NULL OR external_shop_id = ANY(%s::text[]))"
    )
    with db.connect() as conn:
        rows = conn.execute(sql, (provider, shops, shops)).fetchall()
    spell: dict[str, Counter[str]] = defaultdict(Counter)
    per_shop: dict[str, Counter[str]] = defaultdict(Counter)
    names: dict[str, list[str]] = defaultdict(list)
    genres: dict[str, list[str]] = defaultdict(list)
    # 本・雑誌かどうかは店のカテゴリ名で見る（服の種類でないカテゴリ名はジャンルに入れていないため）
    for shop, brand, name, genre in rows:
        if brand_key(brand) in masters.brand_names:
            continue
        skip = {brand_key(x) for x in ignore.get(shop, ())} | hidden
        if brand_key(brand) in skip or not_brand(brand):
            continue
        k = brand_key(brand)  # 大文字・小文字・空白・記号の違いは同じブランド
        spell[k][brand] += 1
        per_shop[k][shop] += 1
        names[k].append(name or "")
        genres[k].append((genre or "").upper())
    accepted = [_norm(a) for a in masters.aliases]
    added = []
    order = sorted(spell, key=lambda k: (-sum(spell[k].values()), k))
    with db.connect() as conn, conn.transaction():
        for k in order:
            shop, n = per_shop[k].most_common(1)[0]
            if n < min_products:
                continue
            words = _norm(spell[k].most_common(1)[0][0])
            # Yahoo! のブランド名は登録されたブランドなので見ない（THE NORTH FACE と
            # THE NORTH FACE PURPLE LABEL、adidas と adidas Originals は別のブランド。2026-12-13）
            if provider != "yahoo" and any(
                _word_prefix(a, words) or _word_prefix(words, a) for a in accepted
            ):
                continue
            if genres[k] and all(any(h in g for h in NON_WEAR_HINTS) for g in genres[k]):
                continue
            display = spell[k].most_common(1)[0][0]
            others = {b for b in spell[k] if b != display}
            readings = {r for b in spell[k] for nm in names[k] for r in _reading(nm, b)}
            accepted.append(words)
            if conn.execute("SELECT 1 FROM brands WHERE name = %s", (display,)).fetchone():
                continue
            brand_master.upsert(
                conn,
                {
                    "name": display,
                    "aliases": sorted(others | readings),
                    "origin": "auto",
                    "source": provider,
                    "shop_id": shop,
                    "products": sum(spell[k].values()),
                },
                actor="collect",
                action="auto_add",
            )
            added.append(display)
        if added:
            brand_master.snapshot(conn, brand_master.snapshot_dir())
    return added


def shop_rules(shops: list[Any]) -> dict[str, tuple[str, ...]]:
    return {s.id: s.brand_from for s in shops}


def shop_ignores(shops: list[Any]) -> dict[str, tuple[str, ...]]:
    return {s.id: s.brand_ignore for s in shops}
