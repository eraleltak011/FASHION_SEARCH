"""色×サイズごとの在庫（バリエーション）を取得元のデータから読む。

- カラーミー: hit の `_colorme`（inventory_control と variants）。オプションで在庫を管理している
  商品（inventory_control = option）だけ。option1 / option2 のどちらが色・サイズかは
  店ごとに違うので、値の形（「M」「Size 1」「40サイズ(L)」はサイズ、それ以外は色）で分ける。
  「Rice / Size 1」のように1つの値に色とサイズが入っていれば分ける。
  「(SOLD OUT)」「[SOLD]」「完売」「L×」（末尾の×）は在庫なしの根拠にする（在庫数が残っていても）。
  「-------」のような区切りの行は読まない。
- Shopify: hit の `_shopify`（options の名前と variants の option1〜3・available）。
  Yahoo! の Inventories と同じ形にして読む（在庫は available だけ。個数は分からない）。
- Yahoo!: 商品詳細（itemLookup）の Inventories。オプション名（「カラー」「サイズ」）で分ける。
  Availability = instock / outofstock だけを使う。詳細は取り直さないことがあるので、
  取得日時（variants_as_of）と一緒に持つ。

商品全体の在庫からサイズ別の在庫を推測しない。データがなければ variants_status = unknown。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from app.colors import color_families
from app.models.product import ExtractionStatus, Product, Variant

# 在庫なしの表記（値から消して、在庫なしの根拠にする）
_SOLD_RE = re.compile(
    r"[(\[【]?\s*(?:(?<![A-Z])SOLD\s*OUT(?![A-Z])|(?<![A-Z])SOLD(?![A-Z])|完売|売り?切れ?|"
    r"在庫(?:なし|切れ)|入荷待ち)\s*[!！]*\s*[)\]】]?"
)
_SOLD_TAIL_RE = re.compile(r"\s*×\s*$")  # 「L×」（末尾の×。「BLACK×WHITE」の×は色の一部）
# 在庫の有無を変えない表記（消すだけ）
_NOTE_RE = re.compile(
    r"[(\[【]?\s*(?:(?<![A-Z])LAST\s*\d+(?![A-Z])|残り\s*\d+\s*点?|残りわずか|予約[^)\]】]*|"
    r"再入荷[^)\]】]*)\s*[)\]】]?|\s*[△▲]\s*$"
)
_HAS_WORD_RE = re.compile(r"[0-9A-Zぁ-んァ-ヶ一-龥々]")
_MEASURE_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:CM|MM|㎝|㎜)"
)  # 「着丈76cm」（サイズの説明。色ではない）
_NOT_COLOR = {"NONE", "なし", "選択なし", "DEFAULT", "-"}

# 英字のサイズ（小さい順）。2XL などは XXL にそろえる
LETTER_SIZES = (
    "XXXS", "XXS", "XS", "SS", "S", "M", "L", "XL", "LL", "XXL", "3L", "XXXL", "4L", "XXXXL", "5L",
)  # fmt: skip
_LETTER_ALIAS = {
    "2XS": "XXS", "3XS": "XXXS", "2XL": "XXL", "3XL": "XXXL", "4XL": "XXXXL", "2L": "LL",
    "SMALL": "S", "MEDIUM": "M", "LARGE": "L", "X-LARGE": "XL", "XLARGE": "XL",
}  # fmt: skip
FREE = "FREE"
_FREE_WORDS = {
    "F", "FREE", "FREESIZE", "FREE SIZE", "ONE", "ONESIZE", "ONE SIZE", "OS", "UNI", "OSFA",
    "ワンサイズ", "ワン", "フリー", "フリーサイズ", "FR",
}  # fmt: skip
_ROMAN = {
    "I": "1",
    "II": "2",
    "III": "3",
    "IIII": "4",
}  # 「II.」（サイズ2）。V は V ネックなどと紛れるので読まない
_RANGE_RE = re.compile(r"(.+?) ?[~〜～\-] ?(.+)")  # 「S~M」「L-XL」「1-2」「41-42」
_SIZE_NAME_RE = re.compile(r"サイズ|SIZE|寸法|ウエスト|WAIST|INCH")
_KANJI_NUM = {"一": "1", "二": "2", "三": "3", "四": "4", "五": "5", "六": "6", "七": "7"}
_COLOR_NAME_RE = re.compile(r"カラー|色|COLOU?R")


def _nfkc(s: Any) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(s or ""))).strip()


def clean_value(value: Any) -> tuple[str, bool]:
    """(在庫の表記を除いた値（NFKC・大文字）, 在庫なしの表記があったか)。"""
    t = _nfkc(value).upper()
    sold = False
    if _SOLD_RE.search(t):
        sold = True
        t = _SOLD_RE.sub(" ", t)
    if _SOLD_TAIL_RE.search(t):
        sold = True
        t = _SOLD_TAIL_RE.sub("", t)
    t = _NOTE_RE.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip(" .・:：-")
    return t, sold


def _letter(t: str) -> str | None:
    t = _LETTER_ALIAS.get(t, t)
    return t if t in LETTER_SIZES else None


def _plain_size(t: str) -> str | None:
    """括弧の外のサイズ表記 → 正規化したサイズ。サイズでなければ None。"""
    t = t.strip(" .:：-")
    if not t:
        return None
    if letter := _letter(t):
        return letter
    if t in _FREE_WORDS or t == "FITS ALL":
        return FREE
    if t in _KANJI_NUM:  # 「三」（サイズ3）
        return _KANJI_NUM[t]
    if t in _ROMAN:
        return _ROMAN[t]
    if m := re.fullmatch(r"(\d{1,2})H", t):  # 靴のハーフサイズ「8H」→ 8.5、「26H」→ 26.5
        return f"{int(m.group(1))}.5"
    if (m := re.fullmatch(r"(\d{1,3})(?:\.(\d))?", t)) and int(m.group(1)) < 200:
        whole, dec = m.groups()
        if dec and dec != "0":
            return f"{int(whole)}.{dec}"
        return str(int(whole)) if whole.strip("0") else whole  # 「02」→「2」、「00」はそのまま
    if m := re.fullmatch(r"(\d{1,2}) (\d)/(\d{1,2})", t):  # 靴「6 1/2」→ 6.5、帽子「7 3/8」
        whole, num, den = m.groups()
        return f"{int(whole)}.5" if (num, den) == ("1", "2") else f"{int(whole)} {num}/{den}"
    if m := re.fullmatch(r"W ?(\d{2})", t):  # ウエストのインチ（W32）
        return m.group(1)
    if m := re.fullmatch(r"(\d{2}) ?(?:インチ|INCH|IN|\")", t):
        return m.group(1)
    if m := re.fullmatch(r"(\d{1,2})号", t):
        return f"{int(m.group(1))}号"
    # 靴「US10.0」「US5H」「UK6」「IT38」。後ろの cm（「US8 26cm」）は捨てる
    if m := re.fullmatch(
        r"(UK|US|EU|JP|IT|FR) ?(\d{1,2})(?:\.(\d)|(H))?(?: \d{2}(?:\.\d)? ?CM)?", t
    ):
        half = ".5" if m.group(4) or m.group(3) == "5" else ""
        return f"{m.group(1)}{m.group(2)}{half}"
    if m := re.fullmatch(r"(\d{2})(?:\.(\d))? ?CM", t):  # 靴・帽子（「26.5cm」「23.0cm」）
        return f"{m.group(1)}{'.' + m.group(2) if m.group(2) not in (None, '0') else ''}cm"
    if m := re.fullmatch(
        r"(\d{2}(?:\.\d)?) ?[~〜～\-] ?(\d{2}(?:\.\d)?) ?CM", t
    ):  # 靴下「22~25cm」
        return f"{m.group(1)}-{m.group(2)}cm"
    # 範囲のサイズ「S~M」「L-XL」「1-2」「41-42」（両側がサイズのときだけ）
    if (
        (m := _RANGE_RE.fullmatch(t))
        and (a := _plain_size(m.group(1)))
        and (b := _plain_size(m.group(2)))
        and FREE not in (a, b)
        and a != b
    ):
        return f"{a}-{b}"
    return None


def normalize_size(value: Any) -> tuple[str, str | None] | None:
    """サイズの表記 → (サイズ, 併記の英字サイズ)。サイズでなければ None。

    「Size 1」「サイズ:M」「Lサイズ」「１」「02」「3.」「40サイズ(L)」「M (25cm～27cm)」
    「one(レンズ幅45mm…)」「2XL」「W32」「32インチ」を読む。
    """
    t, _ = clean_value(value)
    t = re.sub(r"^(?:SIZE|SZ|サイズ)\s*[:：.\-]?\s*", "", t)
    t = re.sub(r"[\s\-]?SIZE$", "", t)  # 「L-SIZE」「1(S)-SIZE」
    if m := re.match(r"\[([^\]]+)\]", t):  # 「[M](メンズ:Mサイズ相当)」→ M
        t = m.group(1)
    t = re.sub(r"^\(\d{1,2}\)\s*(?=\d)", "", t)  # 「(3)140」（番号つきのキッズサイズ）→ 140
    t = t.replace("サイズ", "")
    t = re.sub(r"\s*メンズ$", "", t).strip()
    alias = None
    # 括弧の前がサイズ、最初の括弧の中が英字サイズなら併記として残す
    # （後ろの括弧・寸法の説明は捨てる）
    if m := re.match(r"([^(（\[<＜]+?)\s*[(（\[<＜]([^)）\]>＞]*)[)）\]>＞]", t):
        t, inner = m.group(1), m.group(2).strip()
        alias = _letter(inner) or (FREE if inner in _FREE_WORDS else None)
    elif m := re.fullmatch(r"(\d{2})(XXS|XS|S|M|L|XL|XXL)", t):  # 「38M」
        t, alias = m.group(1), m.group(2)
    size = _plain_size(t)
    if size is None:
        return None
    return size, (alias if alias != size else None)


def normalize_color(value: Any) -> str | None:
    t, _ = clean_value(value)
    t = t.strip(" /／")
    if not t or t in _NOT_COLOR or not _HAS_WORD_RE.search(t):
        return None
    return t


def split_value(value: Any) -> tuple[tuple[str, str | None] | None, str | None]:
    """1つのオプションの値 → (サイズ, 色)。「BLACK / 46」「ブラック／Size 1」は分ける。

    区切りで分けた部分にサイズがなければ全体を色にする（「BLACK/BROWN」「18K / SILVER」）。
    """
    t, _ = clean_value(value)
    t = re.sub(r"(\d+)\s+(\d)/(\d{1,2})", r"\1 \2|\3", t)  # 「6 1/2」「7 3/8」の / で分けない
    t = re.sub(r"(?<![A-Z])O/S(?![A-Z])", "OS", t)
    # 括弧の中の / では分けない（「0(W31/L29)」）
    t = re.sub(r"[(（][^)）]*[)）]", lambda m: m.group(0).replace("/", "|"), t)
    parts = [p.replace("|", "/").strip() for p in re.split(r"[/／]", t)]
    parts = [p for p in parts if p]
    whole = t.replace("|", "/")
    if len(parts) > 1:
        sizes = [(p, s) for p in parts if (s := normalize_size(p))]
        if sizes and len(sizes) < len(parts):
            # サイズの説明（「3 ／ 着丈76cm 胸囲112cm」の寸法）は色にしない
            rest = [p for p in parts if not normalize_size(p) and not _MEASURE_RE.search(p)]
            color = "/".join(rest)
            return sizes[0][1], normalize_color(color)
        if len(sizes) == 2 and sum(s[0] in LETTER_SIZES for _, s in sizes) == 1:
            # 「2/M」「44/S」: 数字のサイズと英字のサイズの併記
            (_, a), (_, b) = sizes
            num, letter = (b, a) if a[0] in LETTER_SIZES else (a, b)
            return (num[0], letter[0]), None
        if sizes:  # 「S/M」のように全部サイズ
            return ("/".join(s[0] for _, s in sizes), None), None
        return None, normalize_color(whole)
    if size := normalize_size(whole):
        return size, None
    return None, normalize_color(whole)


def size_key(size: str) -> tuple[int, float, str]:
    """サイズの並び順: 英字（XS<S<M<L<XL…）→ 数字（0<1<2…<28<30）→ その他 → FREE。"""
    if size == FREE:
        return (3, 0.0, "")
    if size in LETTER_SIZES:
        return (0, float(LETTER_SIZES.index(size)), "")
    if (m := re.fullmatch(r"(.+?)-(.+)", size)) and not size.endswith("cm"):
        return size_key(m.group(1))  # 範囲「S-M」「1-2」は小さいほうの位置
    if m := re.fullmatch(r"(?:W|UK|US|EU|JP|IT|FR)?(\d+(?:\.\d+)?)(?:号|cm)?", size):
        return (1, float(m.group(1)), size)
    if m := re.fullmatch(r"(\d+) (\d)/(\d+)", size):
        return (1, int(m.group(1)) + int(m.group(2)) / int(m.group(3)), size)
    return (2, 0.0, size)


def sort_sizes(sizes: Iterable[str]) -> list[str]:
    return sorted(dict.fromkeys(sizes), key=size_key)


def to_int(v: Any) -> int | None:
    """数字にできなければ None（取得元の値は文字列・空・null が混ざる）。"""
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _items(obj: Any) -> list[Any]:
    """Yahoo! の v1 の JSON は配列ではなく数字キーのオブジェクト（{"0": .., "1": ..}）。"""
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        return [
            v for k, v in sorted(obj.items(), key=lambda kv: (len(kv[0]), kv[0])) if k.isdigit()
        ]
    return []


def _combine(rows: list[Variant]) -> list[Variant]:
    """同じ色×サイズの行をまとめる（どれかが在庫あり → あり。全部なし → なし。ほかは不明）。
    色は出てきた順、サイズは size_key の順に並べる。"""
    merged: dict[tuple, Variant] = {}
    for v in rows:
        key = (v.color, v.size, v.size_alias)
        if key not in merged:
            merged[key] = v.model_copy()
            continue
        cur = merged[key]
        if cur.in_stock is True or v.in_stock is True:
            cur.in_stock = True
        elif cur.in_stock is None or v.in_stock is None:
            cur.in_stock = None
    colors = list(dict.fromkeys(v.color for v in merged.values()))
    return sorted(
        merged.values(),
        key=lambda v: (colors.index(v.color), size_key(v.size) if v.size else (9, 0.0, "")),
    )


def _status(rows: list[Variant]) -> ExtractionStatus:
    if not rows:
        return "not_found"
    return "found" if any(v.in_stock is not None for v in rows) else "unknown"


def colorme_variants(hit: dict[str, Any]) -> tuple[list[Variant], ExtractionStatus]:
    """カラーミーの hit → (バリエーション, 状態)。`_colorme` がなければ unknown。"""
    cm = hit.get("_colorme")
    if not isinstance(cm, dict):
        return [], "unknown"
    raw = [v for v in cm.get("variants") or [] if isinstance(v, dict)]
    if cm.get("inventory_control") != "option":
        # 在庫を商品単位で管理（または管理なし）: オプションごとの在庫は分からない
        return [], "unknown" if raw else "not_found"
    rows = []
    for v in raw:
        values = [v.get(k) for k in ("option1_value", "option2_value") if _nfkc(v.get(k))]
        if not values and _nfkc(v.get("title")):
            values = [v.get("title")]
        size: tuple[str, str | None] | None = None
        colors: list[str] = []
        sold = False
        for val in values:
            sold = clean_value(val)[1] or sold
            s, c = split_value(val)
            if s and size is None:
                size = s  # 2つ目のサイズ（まれ）は使わない
            if c:
                colors.append(c)
        # 「BLACK 3」: 末尾がサイズで、残りが辞書の色のときだけ分ける
        if (
            size is None
            and len(colors) == 1
            and (m := re.fullmatch(r"(.+?) (\S+)", colors[0]))
            and (s := normalize_size(m.group(2)))
            and color_families([m.group(1)])
        ):
            size, colors = s, [m.group(1)]
        if size is None and not colors:
            continue  # 区切りの行（「-------」）・「NONE」など
        stock = to_int(v.get("stock_num"))
        in_stock = False if sold else (None if stock is None else stock > 0)
        rows.append(
            Variant(
                color=" / ".join(dict.fromkeys(colors)) or None,
                size=size[0] if size else None,
                size_alias=size[1] if size else None,
                in_stock=in_stock,
            )
        )
    rows = _combine(rows)
    return rows, _status(rows)


def yahoo_variants(inventories: Any) -> tuple[list[Variant], ExtractionStatus]:
    """Yahoo! の商品詳細の Inventories → (バリエーション, 状態)。"""
    rows = []
    for inv in _items(inventories):
        if not isinstance(inv, dict):
            continue
        size: tuple[str, str | None] | None = None
        color = None
        sold = False
        for o in _items(inv.get("Order")):
            if not isinstance(o, dict):
                continue
            name = _nfkc(o.get("Name")).upper()
            value = o.get("Value")
            sold = clean_value(value)[1] or sold
            is_size, is_color = bool(_SIZE_NAME_RE.search(name)), bool(_COLOR_NAME_RE.search(name))
            if is_size and is_color:
                s, c = split_value(value)
                size, color = size or s, color or c
            elif is_size and size is None:
                cleaned = clean_value(value)[0]
                size, c = split_value(value)
                if c and color is None and color_families([c]):
                    color = (
                        c  # 「サイズ」の項目に「ONE WASH / W30」「BLACK / M」のように色も入っている
                    )
                if size is None and color is None and color_families([cleaned]):
                    color = normalize_color(value)  # 「サイズ」の項目に色だけが入っている
                elif size is None and cleaned:
                    size = (cleaned, None)  # 項目名がサイズなら、読めない表記もそのまま
            elif is_color and color is None:
                color = normalize_color(value)
        if size is None and color is None:
            continue
        avail = _nfkc(inv.get("Availability")).lower()
        in_stock = {"instock": True, "outofstock": False}.get(avail)
        if sold:
            in_stock = False
        rows.append(
            Variant(
                color=color,
                size=size[0] if size else None,
                size_alias=size[1] if size else None,
                in_stock=in_stock,
            )
        )
    rows = _combine(rows)
    return rows, _status(rows)


def shopify_variants(hit: dict[str, Any]) -> tuple[list[Variant], ExtractionStatus]:
    """Shopify の hit（`_shopify`）→ (バリエーション, 状態)。

    オプション名（options[].name の「サイズ」「カラー」）があるので、Yahoo! の Inventories と
    同じ形にして読む。在庫は available（true / false）だけ。書かれていなければ不明。
    """
    sp = hit.get("_shopify")
    if not isinstance(sp, dict):
        return [], "unknown"
    names = [str(n or "") for n in sp.get("options") or []]
    inventories = []
    for v in sp.get("variants") or []:
        if not isinstance(v, dict):
            continue
        order = []
        for i in range(3):
            val = v.get(f"option{i + 1}")
            if val and val != "Default Title" and i < len(names):
                order.append({"Name": names[i], "Value": val})
        avail = {True: "instock", False: "outofstock"}.get(v.get("available"), "")
        inventories.append({"Order": order, "Availability": avail})
    return yahoo_variants(inventories)


def apply_variants(
    p: Product,
    hit: dict[str, Any],
    *,
    fetched_at: datetime | None,
    inventories: tuple[Any, datetime] | None = None,
) -> None:
    """Product に色×サイズの在庫を書き込む。

    inventories: Yahoo! の商品詳細の (Inventories, 取得日時)。詳細がなければ None。
    """
    if isinstance(hit.get("_colorme"), dict):
        rows, status = colorme_variants(hit)
        as_of = fetched_at
    elif isinstance(hit.get("_shopify"), dict):
        rows, status = shopify_variants(hit)
        as_of = fetched_at
    elif inventories is not None:
        rows, status = yahoo_variants(inventories[0])
        as_of = inventories[1]
    else:
        rows, status, as_of = [], "unknown", None
    for v in rows:
        v.families = color_families([v.color]) if v.color else []
    # 実寸のサイズも同じ書き方にしておく（在庫のあるサイズの実寸で検索するため）
    for m in p.measurements:
        n = normalize_size(m.size)
        m.size_key = n[0] if n else None
    p.variants, p.variants_status = rows, status
    p.variants_as_of = as_of if status != "unknown" or rows else None
    live = [v for v in rows if v.in_stock is True]
    p.stock_sizes = sort_sizes(s for v in live for s in (v.size, v.size_alias) if s)
    p.stock_colors = list(dict.fromkeys(v.color for v in live if v.color))
    p.stock_color_families = color_families(p.stock_colors)


def color_stock_known(status: str | None, rows: Iterable[tuple[Any, Any]]) -> bool:
    """色ごとの在庫で色を判定できるか（検索・カードのカラーパレット・商品ページで同じ意味）。

    rows: (色, 在庫) の組。色×サイズの在庫が取れていて、在庫ありの行があり、色の区別がある。
    サイズの有無は問わない（サイズを扱わない小物・色だけの商品も色ごとの在庫で判定する）。
    """
    rows = list(rows)
    return (
        status == "found"
        and any(stock is True for _, stock in rows)
        and any(color for color, _ in rows)
    )


# サイズを扱わないカテゴリ（2026-12-11 ユーザー決定: 小物はサイズ不要）
NO_SIZE_CATEGORIES = frozenset({"goods"})


def sizes_applicable(category_ids: Iterable[str] | None) -> bool:
    return not (set(category_ids or ()) & NO_SIZE_CATEGORIES)


def drop_sizes(p: Product) -> None:
    """サイズを扱わない商品（小物）: 色×サイズの在庫からサイズを外し、色ごとにまとめ直す。

    カテゴリが決まったあとに呼ぶ（app/normalize.py の finalize_product）。色のない行は残さない。
    """
    if sizes_applicable(p.own_category_ids):
        return
    rows = [v.model_copy(update={"size": None, "size_alias": None}) for v in p.variants]
    rows = [v for v in _combine(rows) if v.color]
    if p.variants_status == "found" or rows:
        p.variants_status = _status(rows)
    p.variants = rows
    live = [v for v in rows if v.in_stock is True]
    p.stock_sizes = []
    p.stock_colors = list(dict.fromkeys(v.color for v in live if v.color))
    p.stock_color_families = color_families(p.stock_colors)
