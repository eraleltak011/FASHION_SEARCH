"""カラーミーショップのページの読み取り（HTML・sitemap.xml）。ネットワークは使わない。

- 商品ページには `var Colorme = {...};` の JSON が埋め込まれている（商品名・型番・税込価格・
  オプションごとの在庫・カテゴリID）。説明文・画像は HTML 側（テンプレートによって枠の名前が違う）
- 文字コードは EUC-JP の店が多い（Content-Type か <meta charset> を見る）
"""

from __future__ import annotations

import html as _html
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

PID_RE = re.compile(r"[?&]pid=(\d+)")
CHARSET_RE = re.compile(rb"""<meta[^>]+charset=["']?([A-Za-z0-9_-]+)""", re.I)
# 説明文の枠: class の単語が exp / explain / explanation / description で終わるもの、または
# product__info / product_info そのもの（テンプレートごとに違う。foot_info などは対象外）
# 例: product_exp / product__explain / p-product-explain__body / product-order-exp / description /
#     explanation（Stripe-inc）/ product__info（INS・JIMS CITY・SPECS）
DESC_CLASS_RE = re.compile(
    r"(?:^|[-_])(?:exp|explain|explanation|description)(?:__body)?$|^product_{1,2}info$"
)
# class ではなく id で説明文の枠を表すテンプレート（VIOLA STELLA: <div id="itemtext"> の中に
# 商品名・価格と DETAIL / SIZE / MATERIAL の見出しが並ぶ。class の付いた枠がない）
DESC_ID_RE = re.compile(r"^itemtext$")
CATE_LINK_RE = re.compile(
    r"mode=cate&(?:amp;)?cbid=(\d+)&(?:amp;)?csid=(\d+)[^>]*>\s*([^<]{1,60}?)\s*<"
)
BLOCK_END = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "dl", "dd", "dt", "table", "ul"}
CELL_END = {"td", "th"}
SKIP = {"script", "style", "noscript", "iframe", "svg", "button", "form", "select"}
VOID = {"br", "img", "hr", "input", "meta", "link", "source", "wbr"}


def decode(body: bytes, content_type: str | None = None) -> str:
    """HTTP の Content-Type → <meta charset> → UTF-8 の順で文字コードを決める。"""
    enc = None
    if content_type and "charset=" in content_type.lower():
        enc = content_type.lower().split("charset=")[-1].split(";")[0].strip().strip("\"'")
    if not enc and (m := CHARSET_RE.search(body[:4096])):
        enc = m.group(1).decode("ascii", "ignore")
    try:
        return body.decode(enc or "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def sitemap_pids(xml: str) -> list[str]:
    """sitemap.xml の商品URL（?pid=）の商品ID。重複を除いて出てきた順。"""
    seen: dict[str, None] = {}
    for loc in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", xml):
        if "mode=srh" in loc:
            continue
        if m := PID_RE.search(loc.replace("&amp;", "&")):
            seen.setdefault(m.group(1), None)
    return list(seen)


# 一覧の在庫切れ表示（テンプレートで違う: prd-lst-soldout / product-list__soldout / 「SOLD OUT」/
# CHANTILLY-2F の <div class="p-sold"><img src=".../etc/sold.png">）
SOLDOUT_RE = re.compile(
    r"""class=["'][^"']*(?:sold[-_ ]?out|\bp-sold\b)|/sold(?:[-_]?out)?\.(?:png|gif|jpe?g|svg)"""
    r"""|SOLD\s*OUT|売り切れ|在庫切れ""",
    re.I,
)


def top_categories(html: str) -> dict[str, str]:
    """ページ内の大カテゴリのリンク {cbid: 名前}（csid=0）。"""
    cats: dict[str, str] = {}
    for big, small, name in CATE_LINK_RE.findall(html):
        if small == "0" and name.strip():
            cats.setdefault(big, _html.unescape(name).strip())
    return cats


def listing(html: str) -> list[tuple[str, bool]]:
    """カテゴリ一覧（?mode=cate）→ [(pid, 在庫切れか)]。

    商品ごとに、pid が最初に出るタグから次の商品の pid のタグの手前までを1つの枠とみなし、
    枠の中に在庫切れの表示があれば在庫切れ。表示がなければ在庫あり（商品ページで確かめる）。
    """
    text = html.replace("&amp;", "&")
    firsts: list[tuple[int, str]] = []
    seen: set[str] = set()
    for m in PID_RE.finditer(text):
        if m.group(1) not in seen:
            seen.add(m.group(1))
            # 枠の始まりは pid を含むタグの先頭（<a class="soldout" href="?pid=.."> のように
            # 在庫切れの印がリンクのタグ自体に付くテンプレートがある）
            firsts.append((max(0, text.rfind("<", 0, m.start())), m.group(1)))
    out = []
    for i, (pos, pid) in enumerate(firsts):
        end = firsts[i + 1][0] if i + 1 < len(firsts) else min(len(text), pos + 3000)
        out.append((pid, bool(SOLDOUT_RE.search(text[pos:end]))))
    return out


def feed_pids(xml: str) -> list[str]:
    """RSS（?mode=rss）・Atom の商品ID。sitemap.xml より新着が早く載る。"""
    return list(dict.fromkeys(PID_RE.findall(xml.replace("&amp;", "&"))))


def colorme_json(html: str) -> dict[str, Any] | None:
    i = html.find("var Colorme = ")
    if i < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(html[i + len("var Colorme = ") :])
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


class _DescParser(HTMLParser):
    """説明文の枠（DESC_CLASS_RE）の中の文字。改行は <br>、表のセルは2つの空白で区切る。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self.depth = 0  # 説明文の枠の中での深さ（0 = 枠の外）
        self.skip = 0
        self.buf: list[str] = []
        self.meta: dict[str, str] = {}
        self.title: list[str] = []
        self.in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag == "meta" and (k := a.get("property") or a.get("name")) and "content" in a:
            self.meta.setdefault(k.lower(), a["content"])
        if tag == "title":
            self.in_title = True
        if tag in VOID:
            if self.depth and tag == "br":
                self.buf.append("<br>")
            return
        if self.depth:
            self.depth += 1
            if tag in SKIP:
                self.skip += 1
            return
        if any(DESC_CLASS_RE.search(c) for c in a.get("class", "").split()) or DESC_ID_RE.match(
            a.get("id", "")
        ):
            self.depth, self.buf = 1, []

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        if not self.depth or tag in VOID:
            return
        if tag in SKIP and self.skip:
            self.skip -= 1
        if tag in CELL_END:
            self.buf.append("  ")
        elif tag in BLOCK_END:
            self.buf.append("<br>")
        self.depth -= 1
        if self.depth == 0:
            text = re.sub(r"(?:\s*<br>\s*){3,}", "<br><br>", "".join(self.buf)).strip()
            text = re.sub(r"^(?:<br>\s*)+|(?:\s*<br>)+$", "", text)
            if text:
                self.blocks.append(text)

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title.append(data)
        if self.depth and not self.skip:
            self.buf.append(re.sub(r"[ \t\r\n　]+", " ", data))


@dataclass
class ProductPage:
    pid: str
    data: dict[str, Any]  # var Colorme の product
    inventory_control: str | None
    description: str | None
    image_url: str | None
    title: str | None
    # ページ内のカテゴリリンク {cbid: 名前}
    categories: dict[str, str] = field(default_factory=dict)
    # ページに出ている定価（円。埋め込み JSON にはない。読めなければ None）
    list_price: int | None = None


# 定価の表示。テンプレートは店ごとに違うので、見つけた書き方だけ（2026-12-19）:
# TROUPE <span class="teika">46,200円</span>・Revolution <div id="teika">・
# CHANTILLY-2F <th>定価</th><td>99,000円(税込)</td>
_LIST_PRICE_RES = (
    re.compile(r'<(?:span|div|p|td|dd|del|s)\b[^>]*\b(?:class|id)="teika"[^>]*>([^<]*)<', re.I),
    re.compile(r"<th[^>]*>\s*定価\s*</th>\s*<td[^>]*>([^<]*)<", re.I),
)
_YEN_RE = re.compile(r"([0-9][0-9,]{2,})\s*円")


def list_price(html: str) -> int | None:
    """ページの定価（円）。書き方が見つからない・数字がないときは None。"""
    for pat in _LIST_PRICE_RES:
        if m := pat.search(html):
            y = _YEN_RE.search(m.group(1))
            return int(y.group(1).replace(",", "")) if y else None
    return None


_OG_DESC_RE = re.compile(r'<meta\s+property="og:description"\s+content="([^"]*)"', re.IGNORECASE)


def parse_product(html: str) -> ProductPage | None:
    """商品ページ → ProductPage。埋め込み JSON がない（商品ページでない・削除済み）なら None。"""
    obj = colorme_json(html)
    product = (obj or {}).get("product")
    if not isinstance(product, dict) or product.get("id") is None:
        return None
    p = _DescParser()
    p.feed(html)
    p.close()
    # 説明文が複数の枠に分かれる店（Stripe-inc: 素材・サイズの枠とブランド紹介の枠）があるので
    # 全部つなぐ。PC用・スマホ用で同じ枠が2つある店もあるので、ほかの枠に含まれる枠は除く
    blocks = [b for b in p.blocks if b.strip()]

    def covered(i: int, b: str) -> bool:  # 別の枠に含まれる（同じ枠なら先のものを残す）
        return any(b in o and (len(o) > len(b) or j < i) for j, o in enumerate(blocks) if j != i)

    kept = [b for i, b in enumerate(blocks) if not covered(i, b)]
    desc = "<br>".join(kept) if kept else None
    if desc is None:
        # 枠の HTML が崩れていて読めないページ（Auggie: alt="…” の閉じ引用符が全角）は、
        # カラーミーが説明文から作る og:description（改行なしの本文）を使う
        og = _OG_DESC_RE.search(html)
        desc = _html.unescape(og.group(1)).strip() or None if og else None
    cats: dict[str, str] = {}
    for big, small, name in CATE_LINK_RE.findall(html):
        if small == "0" and name.strip():
            cats.setdefault(big, _html.unescape(name).strip())
    title = "".join(p.title).strip() or None
    return ProductPage(
        pid=str(product["id"]),
        data=product,
        inventory_control=(obj or {}).get("inventory_control"),
        description=desc,
        image_url=p.meta.get("og:image") or None,
        title=title,
        categories=cats,
        list_price=list_price(html),
    )


def page_title(html: str) -> str | None:
    """カテゴリページなどの <title>（「名前 - ショップ名」の前半）。"""
    m = re.search(r"<title[^>]*>([^<]*)</title>", html, re.I | re.S)
    if not m:
        return None
    t = re.sub(r"\s+", " ", _html.unescape(m.group(1))).strip()
    t = re.split(r"\s+[-|｜]\s+", t)[0].strip()
    return t or None
