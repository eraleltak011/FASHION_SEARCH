"""ブランドが空の商品の商品名から、ブランド名の候補を拾う（2026-12-19。デバッグ画面と CLI）。

ブランド項目が空でマスタのブランドも商品名にない商品は載らない（not_master_brand）。その商品名の
先頭にブランド名らしい書き方があるものを数えて、人が確かめてマスタに足せるようにする。
候補は候補のまま（自動では足さない。取れない情報は推測しない）。

拾う書き方（商品名の先頭だけ）:
- bracket: 【RED TAiL/レッドテイル】・【CAPERTICA｜カペルチカ】・【BLESS n°】
- paren:   AUGUSTE-PRESENTATION(オーギュストプレゼンテーション)・usedig (ユーズディッグ)
- kana:    CONTE STRUT コンテ ストラット・ANOTHER OFFICE アナザーオフィス（英字の後に読みのカナ）
- slash:   Lamrof / Sweat Bellbottom・L4K3/レーク（英字の後に「/」）
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterable
from typing import Any

from app.masters import brand_key

# 先頭の【…】のうち、ブランドではない飾り（取り寄せ・SALE など）
_TAGS = re.compile(
    r"^(取り?寄せ|予約|先行予約|受注|即納|送料無料|ポイント|クーポン|LAST ONE|SALE|セール|"
    r"並行輸入品?|正規品|正規取扱|国内正規品?|新品|NEW|再入荷|限定|別注|アウトレット|OUTLET|"
    r"\d+%\s*OFF|\d+色|全\d+色|返品|交換|メール便|ネコポス|ゆうパケット|P\d+倍|ポイント\d+倍|"
    r"即納|即日|在庫|NEW ARRIVAL|LIMITED|SPECIAL|ITEM|商品)",
    re.I,
)
# 先頭の飾り（(30% OFF)・全2色・[並行輸入品]）。【】はブランドのことがあるので、ここでは飛ばさない
_NOISE = re.compile(r"^(?:\([^)]*\)|（[^）]*）|\[[^\]]*\]|〔[^〕]*〕|全\d+色|[\s　])*")
_LATIN = r"[A-Za-z][A-Za-z0-9&'.\-+°·]*(?: [A-Za-z0-9&'.\-+°·]+){0,4}"
_KANA = r"[ァ-ヴー・゠]+(?:[ 　][ァ-ヴー・]+){0,3}"
_BRACKET_RE = re.compile(r"【([^】]{2,60})】\s*")
_PREFIX = r"^(?:【[^】]*】\s*)*"  # 飾りの【取り寄せ】【SALE!】などは飛ばす
_PAREN_RE = re.compile(_PREFIX + rf"({_LATIN})\s*[(（]\s*({_KANA})\s*[)）]")
_KANA_RE = re.compile(_PREFIX + rf"({_LATIN})[ 　]+({_KANA})(?=[ 　]|$)")
# 「L/S」「Beaker/500ml」のような商品名の / と分けるため、前後に空白があるか、後ろが読みのカナ
_SLASH_RE = re.compile(_PREFIX + rf"({_LATIN})(?:\s+/\s+\S|\s*/\s*[ァ-ヴ])")


# 候補を探す商品: 載っていない（not_master_brand）・ブランドの欄が空
SOURCE_SQL = (
    "SELECT r.external_shop_id, r.name FROM product_processing pp JOIN raw_products r "
    "ON r.provider = pp.source AND r.product_id = pp.source_product_id "
    "WHERE pp.publish IS FALSE AND pp.publish_reason = 'not_master_brand' "
    "AND coalesce(r.brand_name, '') = ''"
)


def known_keys(master_rows: Iterable[dict[str, Any]]) -> set[str]:
    """マスタの名前・別名・不要ブランド（印だけの名前も。brand_master.rows()）と、ブランドでない語。"""
    from app.masters import NO_BRAND

    keys = set(NO_BRAND)
    for b in master_rows:
        keys |= {k for a in [b["name"], *(b.get("aliases") or [])] if (k := brand_key(a))}
    return keys


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s)).strip(" /|｜")


def extract(name: str | None) -> tuple[str, str | None, str] | None:
    """商品名 → (ブランド名の候補, 読み（カナ） or None, 書き方)。見つからなければ None。"""
    if not name:
        return None
    text = unicodedata.normalize("NFKC", html.unescape(name)).strip()
    text = _NOISE.sub("", text)
    # 先頭に続く【取り寄せ】【BRAND/カナ】… は飾りを飛ばして最初のブランドらしい【】を見る
    pos = 0
    while m := _BRACKET_RE.match(text, pos):
        pos = m.end()
        inner = _norm(m.group(1))
        if _TAGS.match(inner):
            continue
        parts = re.split(r"\s*[/｜|]\s*", inner, maxsplit=1)
        latin = parts[0]
        if not re.match(r"^[A-Za-z0-9]", latin):
            return None  # 【カナだけ】は読みとブランド名の区別がつかない
        kana = parts[1] if len(parts) > 1 and re.fullmatch(_KANA, parts[1]) else None
        return latin, kana, "bracket"
    for pat, kind in ((_PAREN_RE, "paren"), (_KANA_RE, "kana"), (_SLASH_RE, "slash")):
        if (m := pat.match(text)) is None:
            continue
        brand = _norm(m.group(1))
        if _TAGS.match(brand):
            return None
        kana = _norm(m.group(2)) if kind != "slash" else None
        return brand, kana, kind
    return None


def _common_words(texts: list[str]) -> str | None:
    """読みのカナの共通の先頭の語（「コンテ ストラット トップス」「コンテ ストラット パンツ」→
    「コンテ ストラット」）。1件だけなら最初の語。"""
    words = [t.split(" ") for t in texts if t]
    if not words:
        return None
    if len(words) == 1:
        return words[0][0]
    out = []
    for parts in zip(*words, strict=False):
        if len(set(parts)) != 1:
            break
        out.append(parts[0])
    if out:
        return " ".join(out)
    # 表記が揃っていない（「ティス カスタム」「ティスカスタム」）ときは、いちばん多い書き方
    counts: dict[str, int] = {}
    for t in texts:
        counts[t] = counts.get(t, 0) + 1
    return max(counts, key=lambda t: counts[t])


def _reading(exact: list[str], loose: list[str]) -> str | None:
    if exact:
        counts: dict[str, int] = {}
        for t in exact:
            counts[t] = counts.get(t, 0) + 1
        return max(counts, key=lambda t: counts[t])
    return _common_words(loose[:50])


def candidates(
    rows: Iterable[tuple[str, str | None]],
    known: set[str],
    *,
    min_items: int = 2,
) -> list[dict[str, Any]]:
    """rows: (店ID, 商品名)。known: マスタ・不要ブランド・ブランドでない語の brand_key。

    同じ名前（brand_key）の候補をまとめ、min_items 件以上あるものを多い順に返す。
    """
    agg: dict[str, dict[str, Any]] = {}
    for shop, name in rows:
        got = extract(name)
        if got is None:
            continue
        brand, kana, kind = got
        k = brand_key(brand)
        if len(k) < 2 or k in known or k.isdigit():
            continue
        a = agg.setdefault(
            k,
            {
                "name": brand,
                "exact": [],
                "kana": [],
                "items": 0,
                "shops": {},
                "patterns": {},
                "examples": [],
            },
        )
        a["items"] += 1
        a["shops"][shop] = a["shops"].get(shop, 0) + 1
        a["patterns"][kind] = a["patterns"].get(kind, 0) + 1
        if kana:  # 【名前/読み】・名前(読み) の読みは区切りがはっきりしているので、そちらを先に使う
            (a["exact"] if kind in ("bracket", "paren") else a["kana"]).append(kana)
        if len(a["examples"]) < 3 and name not in a["examples"]:
            a["examples"].append(name)
    out = []
    for a in agg.values():
        if a["items"] < min_items:
            continue
        top = lambda d: [x for x, _ in sorted(d.items(), key=lambda kv: -kv[1])]  # noqa: E731
        out.append(
            {
                "name": a["name"],
                "aliases": [x] if (x := _reading(a["exact"], a["kana"])) else [],
                "items": a["items"],
                "shops": top(a["shops"])[:4],
                "shop_count": len(a["shops"]),
                "pattern": top(a["patterns"])[0],
                "examples": a["examples"],
            }
        )
    out.sort(key=lambda c: (-c["items"], c["name"]))
    return out
