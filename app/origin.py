"""生産国（原産国）を商品名・キャッチコピー・説明文から読む。

辞書は config/origin.yaml。読み方（強い順ではなく、すべて集めて国がそろえば採用）:
1. 項目名つき: 「生産国：日本」「【原産国】 ベトナム」「country: 日本製」「生産国 MADE IN JAPAN」
2. 「MADE IN JAPAN」「Made in Portugal」（商品名でも使う）
3. 単独の「日本製」「中国製」（前後が区切り。「日本製の生地」「日本製ならでは」は読まない）

生地・付属の産地（「生地原産国: イタリア」「生地: 日本製」「fabric Made in Italy」）は
生産国にしない。
読めた国が2つ以上に分かれたら決めない（not_found）。ブランドの国などから推測しない。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.extraction import clean_text
from app.models.product import Evidence, ExtractionStatus, Origin, SourceField

ORIGIN_FILE = Path(__file__).resolve().parent.parent / "config" / "origin.yaml"
OTHER = "other"  # 検索の「その他」（facet でない国）

_WORD = r"ぁ-んァ-ヶ一-龥々A-Z"  # 語の続き（ひらがな・カタカナ・漢字・英字）
_DELIMS = r"\s・■◆●▼▽★☆※＊*【】\[\]()（）〔〕「」『』<>＜＞|/、。,!！?？"
# 項目名と値のあいだに入る記号
_SEP = r"[\s:：・\-‐–—=＝…\.』】」\]）)＞>|/〕]*"


@dataclass(frozen=True)
class Country:
    id: str
    label: str
    facet: bool


@dataclass(frozen=True)
class OriginDict:
    countries: tuple[Country, ...]
    by_alias: dict[str, str]  # 正規化した表記 → id
    labeled: re.Pattern[str]
    made_in: re.Pattern[str]
    standalone: re.Pattern[str]
    part_labels: frozenset[str]  # 生地・付属を指す項目名（生地・素材・fabric）
    part_words: frozenset[str]  # part_labels ＋ 素材・部位の語（ウール・ソール）
    made_in_ignore_after: tuple[str, ...]

    def by_id(self) -> dict[str, Country]:
        return {c.id: c for c in self.countries}

    def facets(self) -> list[Country]:
        return [c for c in self.countries if c.facet]


def _norm(text: str | None) -> str:
    return unicodedata.normalize("NFKC", text or "").upper()


def _alt(words: list[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True))


@lru_cache(maxsize=4)
def load_origins(path: Path = ORIGIN_FILE) -> OriginDict:
    d = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    countries, by_alias = [], {}
    for c in d["countries"]:
        countries.append(Country(id=c["id"], label=c["label"], facet=bool(c.get("facet"))))
        for a in [c["label"], *(c.get("aliases") or [])]:
            key = _norm(str(a))
            if key in by_alias and by_alias[key] != c["id"]:
                raise ValueError(f"duplicate origin alias in {Path(path).name}: {a}")
            by_alias[key] = c["id"]
    if OTHER in by_alias.values():
        raise ValueError(f"'{OTHER}' is reserved in {Path(path).name}")
    country = rf"(?:{_alt(list(by_alias))})"
    # 国名のあとに語が続くもの（「タイト」「日本企画」「インドネシア」の途中）は国にしない
    end = rf"(?:共和国|製|産)?(?![{_WORD}])"
    one = rf"{country}{end}"
    labels = _alt([_norm(str(x)) for x in d["labels"]])
    part_labels = {_norm(str(w)) for w in d.get("part_labels") or ()}
    value = rf"(?P<value>{one}(?:\s*(?:/|・|、|,|&|OR|または|及び|および)\s*{one})*)"
    return OriginDict(
        countries=tuple(countries),
        by_alias=by_alias,
        labeled=re.compile(
            rf"(?<![A-Z])(?P<label>{labels}){_SEP}(?:MADE\s*IN\s*(?:THE\s+)?)?{value}"
        ),
        made_in=re.compile(rf"(?<![A-Z])MADE\s*IN\s*(?:THE\s+)?(?P<value>{country})(?![A-Z])"),
        standalone=re.compile(rf"(?<![{_WORD}])(?P<value>{country})製(?![{_WORD}0-9])"),
        part_labels=frozenset(part_labels),
        part_words=frozenset(part_labels | {_norm(str(w)) for w in d.get("part_words") or ()}),
        made_in_ignore_after=tuple(_norm(str(w)) for w in d.get("made_in_ignore_after") or ()),
    )


def _countries_in(value: str, od: OriginDict) -> list[str]:
    alias = re.compile(rf"(?:{_alt(list(od.by_alias))})")
    out: list[str] = []
    for m in alias.finditer(value):
        cid = od.by_alias[m.group(0)]
        if cid not in out:
            out.append(cid)
    return out


def _attached_prefix(text: str, start: int) -> str:
    """項目名の直前にくっついている語（「生地原産国」の「生地」、「生地の原産国」の「生地の」）。"""
    m = re.search(rf"[^{_DELIMS}:：]*$", text[max(0, start - 12) : start])
    return m.group(0) if m else ""


def _prev_token(text: str, start: int) -> tuple[str, bool]:
    """直前の語と、その語のあとにコロンがあったか（「生地: 日本製」→ ("生地", True)）。"""
    before = text[max(0, start - 30) : start]
    m = re.search(rf"([^{_DELIMS}:：]*)([\s:：\-=]*)$", before)
    if not m:
        return "", False
    token, sep = m.group(1), m.group(2)
    if not token and sep.strip() == "":
        # 「■生地 日本製」のように区切り記号の手前の語も見る（例: 【生地】 日本製）
        m2 = re.search(rf"([^{_DELIMS}:：]+)[】\]』」)）:：\s]*$", before)
        if m2:
            return m2.group(1), ":" in before[m2.end(1) :] or "：" in before[m2.end(1) :]
    return token, ":" in sep or "：" in sep


def _is_part_label(text: str, start: int, od: OriginDict) -> bool:
    """「X製」「MADE IN X」が生地・付属の産地を指しているか。"""
    # 空白・■ などまでの同じ語の中に「ソール:」「生地：」がある（「ソール:合成ゴム(イタリア製」）
    seg = re.search(r"[^\s■◆●▼★☆【】『』「」|]*$", text[max(0, start - 30) : start])
    if seg and any(re.search(rf"{re.escape(w)}[^:：]*[:：]", seg.group(0)) for w in od.part_words):
        return True
    token, colon = _prev_token(text, start)
    token = token.strip()
    if not token:
        return False
    if token in od.part_labels:
        return True
    if colon:
        return any(w in token for w in od.part_words)
    # 「生地は日本製」
    return any(token.endswith(w + s) for w in od.part_labels for s in ("は", "も", "の", "が"))


@dataclass(frozen=True)
class _Hit:
    countries: tuple[str, ...]
    field: SourceField
    snippet: str
    rank: int  # 根拠の強さ（0=項目名つき 1=MADE IN 2=単独の「X製」）


def _snippet(text: str, start: int, end: int, pad: int = 12) -> str:
    return text[max(0, start - pad) : min(len(text), end + pad)].strip()


def _scan(text: str, shown: str, field: SourceField, od: OriginDict) -> list[_Hit]:
    """text: 大文字にした本文（照合用）。shown: 根拠の抜粋に使う本文（text と同じ長さ）。"""
    hits: list[_Hit] = []
    taken: list[tuple[int, int]] = []

    def overlaps(s: int, e: int) -> bool:
        return any(s < te and ts < e for ts, te in taken)

    for m in od.labeled.finditer(text):
        prefix = _attached_prefix(text, m.start())
        if any(w in prefix for w in od.part_words):
            continue
        cs = _countries_in(m.group("value"), od)
        if cs:
            hits.append(_Hit(tuple(cs), field, _snippet(shown, m.start(), m.end()), 0))
            taken.append((m.start(), m.end()))
    for m in od.made_in.finditer(text):
        if overlaps(m.start(), m.end()) or _is_part_label(text, m.start(), od):
            continue
        after = text[m.end() : m.end() + 8].lstrip()
        if after.startswith(od.made_in_ignore_after):
            continue
        cid = od.by_alias[m.group("value")]
        hits.append(_Hit((cid,), field, _snippet(shown, m.start(), m.end()), 1))
        taken.append((m.start(), m.end()))
    for m in od.standalone.finditer(text):
        if overlaps(m.start(), m.end()) or _is_part_label(text, m.start(), od):
            continue
        cid = od.by_alias[m.group("value")]
        hits.append(_Hit((cid,), field, _snippet(shown, m.start(), m.end()), 2))
    return hits


@dataclass(frozen=True)
class OriginResult:
    origin: Origin | None
    status: ExtractionStatus
    conflict: tuple[str, ...] = ()  # 国が分かれて決めなかったとき、その国（確認用）


def extract_origin(
    name: str | None,
    headline: str | None,
    description: str | None,
    od: OriginDict | None = None,
) -> OriginResult:
    od = od or load_origins()
    sources: list[tuple[SourceField, str]] = [
        ("name", clean_text(name)),
        ("headline", clean_text(headline)),
        ("description", clean_text(description)),
    ]
    hits: list[_Hit] = []
    for field, text in sources:
        if text:
            upper = _norm(text)
            # 大文字にして長さが変わる文字（ß など）があるときは、抜粋も大文字のまま
            hits += _scan(upper, text if len(upper) == len(text) else upper, field, od)
    if not any(t for _, t in sources):
        return OriginResult(None, "unknown")
    found = list(dict.fromkeys(c for h in hits for c in h.countries))
    if len(found) != 1:
        return OriginResult(None, "not_found", tuple(found))
    best = min(hits, key=lambda h: h.rank)
    country = od.by_id()[found[0]]
    origin = Origin(
        country=country.id,
        label=country.label,
        evidence=Evidence(source_field=best.field, snippet=best.snippet[:200]),
    )
    return OriginResult(origin, "found")


def apply_origin(
    product: Any, name: str | None, headline: str | None, description: str | None
) -> None:
    """product（Product）に生産国を付ける。"""
    r = extract_origin(name, headline, description)
    product.origin, product.origin_status = r.origin, r.status


def facet_of(country: str | None, od: OriginDict | None = None) -> str | None:
    """検索のチップの値（facet の国はその id、それ以外の国は other）。"""
    if not country:
        return None
    od = od or load_origins()
    c = od.by_id().get(country)
    return country if c and c.facet else OTHER
