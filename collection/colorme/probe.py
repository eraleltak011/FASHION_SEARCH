"""カラーミーの店の下調べ（python -m collection colorme-probe）。DB は使わない・書かない。

店を config/colorme_shops.yaml に足す前に、数ページだけ見て次を短くまとめる:
robots.txt の可否 / 一覧の取り方（カテゴリ一覧か sitemap か）/ カテゴリ名（ブランドらしいか）/
一覧の在庫切れ表示の有無 / 商品ページの説明文（長さ・寸法や素材の語があるか。取れなければ
日本語の長い文が入っている枠の class・id の候補）/ 商品名の例 / brands.py の読み方ごとの読めた数。

取得の順: robots.txt → トップ → カテゴリ一覧1ページ（カテゴリがなければ sitemap.xml）→
商品ページ N 件（既定3・上限10）。同じ店へは1秒以上あける（ShopFetcher）。?mode=srh は使わない。
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any

from app.masters import is_wear_genre
from collection.colorme.brands import RULES, clean, extract
from collection.colorme.fetcher import BlockedError, ShopFetcher
from collection.colorme.parser import listing, parse_product, sitemap_pids, top_categories

MAX_PAGES = 10
MEASURE_RE = re.compile(
    r"着丈|身幅|肩幅|袖丈|裄丈|ウエスト|ウェスト|股下|股上|ヒップ|総丈|\d\s*cm", re.I
)
MATERIAL_RE = re.compile(
    r"素材|組成|生地|綿|コットン|ポリエステル|ウール|リネン|麻|ナイロン|レーヨン|カシミヤ|\d+\s*%",
    re.I,
)
# 英語のカテゴリ名の服の種類（is_wear_genre は日本語だけ見る）。ブランドらしさの集計だけに使う
GENRE_EN_RE = re.compile(
    r"\b(?:TOPS?|BOTTOMS?|OUTERS?|PANTS|SHIRTS?|KNITS?|SKIRTS?|DRESS|ONE ?PIECE|JACKETS?|COATS?|"
    r"SHOES|BAGS?|ACCESSOR(?:Y|IES)|GOODS|HATS?|CAPS?|CUT ?SEWN?|T-?SHIRTS?|SWEAT|"
    r"LADIES|KIDS|INNER|LEGWEAR|SOCKS|CATEGORY|BRANDS?)\b",
    re.I,
)
JA_RE = re.compile(r"[ぁ-んァ-ヶ一-龠]")
VOID = {"br", "img", "hr", "input", "meta", "link", "source", "wbr", "area", "base", "col"}
SKIP = {"script", "style", "noscript", "svg"}


def short(text: str | None, n: int = 40) -> str | None:
    if text is None:
        return None
    t = re.sub(r"\s+", " ", text.replace("<br>", " ")).strip()
    return t if len(t) <= n else t[:n] + "…"


class _TextBoxes(HTMLParser):
    """日本語の文字が多く入っている一番内側の枠（class・id があるもの）を集める。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[dict[str, Any]] = [{"tag": "", "label": None, "n": 0, "child": 0}]
        self.found: list[tuple[str, int]] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in VOID:
            return
        if tag in SKIP:
            self.skip += 1
        a = dict(attrs)
        label = None
        if a.get("id"):
            label = f"#{a['id']}"
        elif a.get("class"):
            label = "." + ".".join((a["class"] or "").split())
        self.stack.append({"tag": tag, "label": label, "n": 0, "child": 0})

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID or not any(f["tag"] == tag for f in self.stack[1:]):
            return
        while len(self.stack) > 1:
            f = self.stack.pop()
            if f["tag"] in SKIP:
                self.skip = max(0, self.skip - 1)
            parent = self.stack[-1]
            parent["n"] += f["n"]
            # child: 中にある class・id 付きの枠のうち一番多い文字数
            parent["child"] = max(parent["child"], f["n"] if f["label"] else f["child"])
            # 中の枠に文字の大半が入っていれば、中の枠の方を候補にする
            if f["label"] and f["n"] >= 50 and f["child"] < f["n"] * 0.8:
                self.found.append((f["label"], f["n"]))
            if f["tag"] == tag:
                break

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.stack[-1]["n"] += len(JA_RE.findall(data))


def text_boxes(html: str, limit: int = 5) -> list[dict[str, Any]]:
    p = _TextBoxes()
    p.feed(html)
    p.close()
    best: dict[str, int] = {}
    for label, n in p.found:
        best[label] = max(n, best.get(label, 0))
    top = sorted(best.items(), key=lambda x: -x[1])[:limit]
    return [{"box": label, "ja_chars": n} for label, n in top]


def _category_info(cats: dict[str, str]) -> dict[str, Any]:
    names = list(cats.values())
    brand_like = [
        n
        for n in names
        # 「AURALEE men's」の性別は clean で外してから、服の種類の名前か見る
        if (c := clean(n)) and is_wear_genre([c]) is not True and not GENRE_EN_RE.search(c)
    ]
    return {
        "count": len(names),
        "examples": names[:20],
        "brand_like": len(brand_like),
        "brand_like_examples": brand_like[:10],
    }


def _rules_report(products: list[dict[str, Any]], cats: dict[str, str]) -> dict[str, Any]:
    """読み方ごとに、商品名（category は商品の大カテゴリ名）から読めた数と例。"""
    rep: dict[str, Any] = {}
    for rule in RULES:
        got: list[str] = []
        if rule == "category":
            for p in products:
                if b := extract((rule,), None, p["category"]):
                    got.append(b)
            top = [b for c in cats.values() if (b := extract((rule,), None, c))]
            rep[rule] = {"read": len(got), "of": len(products), "examples": got[:5]}
            rep[rule]["top_categories_read"] = len(top)
            continue
        for p in products:
            if b := extract((rule,), p["name"], None):
                got.append(b)
        rep[rule] = {"read": len(got), "of": len(products), "examples": got[:5]}
    return rep


def _recommend(rules: dict[str, Any], n: int) -> list[str]:
    """読めた割合が半分以上の読み方を、読めた数の多い順に（category は最後）。"""
    if not n:
        return []
    ok = [(r, v["read"]) for r, v in rules.items() if v["read"] * 2 >= n and r != "category"]
    out = [r for r, _ in sorted(ok, key=lambda x: -x[1])]
    if rules.get("category", {}).get("read", 0) * 2 >= n:
        out.append("category")
    return out


def probe_shop(url: str, *, pages: int = 3, user_agent: str, fetcher: ShopFetcher | None = None):
    """店を下調べして短い dict を返す。fetcher はテスト用。"""
    pages = max(1, min(MAX_PAGES, pages))
    base = url.split("?")[0].rstrip("/")
    f = fetcher or ShopFetcher(base, user_agent=user_agent)
    res: dict[str, Any] = {"url": base}
    try:
        try:
            f.load_robots()
        except BlockedError as e:
            return {**res, "robots": "blocked", "message": str(e), "requests": f.requests}
        if not f.allowed(f"{base}/") or not f.allowed(f"{base}/?pid=1"):
            res["robots"] = "disallowed"
            res["message"] = "robots.txt でトップか商品ページが禁止。取得しない"
            res["requests"] = f.requests
            return res
        res["robots"] = "ok"
        top = f.get("/")
        cats = top_categories(top.text)
        res["categories"] = _category_info(cats)
        pids: list[tuple[str, bool]] = []
        if cats:
            # 服らしいカテゴリを優先して1ページだけ見る
            wear = [c for c, n in cats.items() if is_wear_genre([n]) or GENRE_EN_RE.search(n)]
            cbid = (wear or list(cats))[0]
            res["listing_method"] = "listing"
            res["listed_category"] = cats[cbid]
            r = f.get(f"/?mode=cate&cbid={cbid}&csid=0&sort=n")
            pids = listing(r.text) if r.status == 200 else []
            sold = sum(1 for _, s in pids if s)
            res["soldout_marks"] = {
                "soldout": sold,
                "listed": len(pids),
                "note": "印なし → 一覧では在庫が分からない（在庫不明扱い）" if not sold else None,
            }
        else:
            res["listing_method"] = "sitemap"
            sm = f.get("/sitemap.xml")
            ids = sitemap_pids(sm.text) if sm.status == 200 else []
            res["sitemap_items"] = len(ids)
            pids = [(p, False) for p in reversed(ids)]  # 新しい順
        chosen = [p for p, s in pids if not s][:pages] or [p for p, _ in pids][:pages]
        products: list[dict[str, Any]] = []
        for pid in chosen:
            r = f.get(f"/?pid={pid}")
            pp = parse_product(r.text) if r.status == 200 else None
            if pp is None:
                products.append({"pid": pid, "status": r.status, "parsed": False})
                continue
            desc = pp.description
            cbid = str((pp.data.get("category") or {}).get("id_big") or "")
            item: dict[str, Any] = {
                "pid": pid,
                "name": str(pp.data.get("name") or ""),
                # 収集と同じく、埋め込み JSON の大カテゴリ ID の名前（ページ内のリンク・トップから）
                "category": (pp.categories | cats).get(cbid) if cbid else None,
                "desc_len": len(desc or ""),
                "desc_head": short(desc),
                "measurements": bool(desc and MEASURE_RE.search(desc)),
                "material": bool(desc and MATERIAL_RE.search(desc)),
            }
            if not desc:
                item["text_boxes"] = text_boxes(r.text)
            products.append(item)
        parsed = [p for p in products if "name" in p]
        rules = _rules_report(parsed, cats)
        res["names"] = [p["name"] for p in parsed]
        res["products"] = products
        res["brand_rules"] = rules
        rec = _recommend(rules, len(parsed))
        res["recommend_brand_from"] = rec
        res["check"] = _checks(res, parsed, rec)
        res["requests"] = f.requests
        return res
    except BlockedError as e:
        return {**res, "error": "blocked", "message": str(e), "requests": f.requests}
    finally:
        if fetcher is None:
            f.close()


def _checks(res: dict[str, Any], parsed: list[dict[str, Any]], rec: list[str]) -> list[str]:
    out: list[str] = []
    if res.get("listing_method") == "sitemap":
        out.append("カテゴリのリンクがない → sitemap で取る（在庫は商品ページで判断）")
    if res.get("soldout_marks", {}).get("listed", 0) and not res["soldout_marks"]["soldout"]:
        out.append("一覧に在庫切れの印がない → 売り切れの表示方法を目で確かめる")
    if parsed and not any(p["desc_len"] for p in parsed):
        out.append(
            "説明文が取れない → text_boxes の枠を parser.py の DESC_CLASS_RE / DESC_ID_RE に"
        )
    elif parsed and not any(p["measurements"] for p in parsed):
        out.append("説明文に寸法の語がない → 寸法が画像だけ・別の枠にないか確かめる")
    if not rec:
        out.append("読み方でブランドが読めない → 説明文・カテゴリを目で見て brand_from を決める")
    if not parsed:
        out.append("商品ページが読めない（カラーミーの商品ページでない？）")
    return out
