"""色の名寄せ（config/color_families.yaml）: 色の表記 → 系統（黒・白・グレー…）。

- 辞書にない色は推測しない（系統なし。元の表記は colors に残る）
- 商品名からは words だけで読む（ブランド名・レーベル名は先に消す）
- 色だと分かっている文字列（説明文から取り出した色・バリエーションの値）は color_words も使う
- カラーミーのバリエーション: ページの JSON には項目名（「カラー」「サイズ」）がないため、
  値そのものが辞書の色に当たるものだけを色にする（「28」「SIZE 2」「M」は当たらないので色にしない）
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

COLOR_FILE = Path(__file__).resolve().parent.parent / "config" / "color_families.yaml"
_KANA_OR_LETTER = r"゠-ヿA-Z"  # カタカナ（長音「ー」を含む）・英字


@dataclass(frozen=True)
class Family:
    id: str
    name: str
    label: str
    swatch: str


@dataclass(frozen=True)
class ColorDict:
    families: tuple[Family, ...]
    # (正規化した表記, 系統名, 商品名でも使うか, 照合の正規表現) 長い表記から
    entries: tuple[tuple[str, str, bool, re.Pattern[str]], ...]
    ignore: tuple[str, ...]

    def by_id(self) -> dict[str, Family]:
        return {f.id: f for f in self.families}


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).upper()


def _pattern(word: str, color_only: bool) -> re.Pattern[str]:
    w = re.escape(word)
    if re.fullmatch(r"[A-Z0-9 \-]+", word):
        return re.compile(rf"(?<![A-Z]){w}(?![A-Z])")
    if color_only:
        return re.compile(rf"{w}(?![{_KANA_OR_LETTER}])")
    return re.compile(w)


@lru_cache(maxsize=4)
def load_colors(path: Path = COLOR_FILE) -> ColorDict:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    fams, entries = [], []
    for f in data["families"]:
        fams.append(Family(f["id"], f["name"], f["label"], f["swatch"]))
        for kind, in_name in (("words", True), ("color_words", False)):
            for w in f.get(kind) or []:
                nw = _norm(str(w))
                entries.append((nw, f["name"], in_name, _pattern(nw, not in_name)))
    entries.sort(key=lambda e: len(e[0]), reverse=True)
    ignore = tuple(
        sorted((_norm(x) for x in data.get("ignore_in_name") or []), key=len, reverse=True)
    )
    return ColorDict(tuple(fams), tuple(entries), ignore)


def _scan(text: str, *, name_only: bool, cd: ColorDict) -> list[tuple[int, str, str]]:
    """(位置, 系統名, 当たった表記)。当たった部分は消してから次を当てる。"""
    t = _norm(text)
    found: list[tuple[int, str, str]] = []
    for _word, fam, in_name, pat in cd.entries:
        if name_only and not in_name:
            continue
        while m := pat.search(t):
            found.append((m.start(), fam, m.group(0)))
            t = t[: m.start()] + "\0" * len(m.group(0)) + t[m.end() :]
    found.sort()
    return found


def _uniq(xs: list[str]) -> list[str]:
    return list(dict.fromkeys(xs))


def color_families(colors: list[str]) -> list[str]:
    """色の文字列（色だと分かっているもの）→ 系統（出てきた順、重複なし）。"""
    cd = load_colors()
    return _uniq([fam for c in colors for _, fam, _ in _scan(c, name_only=False, cd=cd)])


def colors_from_name(name: str | None, brands: list[str] | None = None) -> list[str]:
    """商品名から色の表記を読む（words だけ。ブランド名・レーベル名は先に消す）。"""
    if not name:
        return []
    cd = load_colors()
    t = _norm(name)
    for phrase in [
        *cd.ignore,
        *sorted((_norm(b) for b in brands or [] if b), key=len, reverse=True),
    ]:
        if phrase:
            t = t.replace(phrase, " ")
    return _uniq([w for _, _, w in _scan(t, name_only=True, cd=cd)])


def colorme_option_colors(hit: dict[str, Any]) -> list[str]:
    """カラーミーのバリエーションの値のうち、辞書の色に当たるもの（在庫のある組み合わせを優先）。"""
    variants = [
        v for v in ((hit.get("_colorme") or {}).get("variants") or []) if isinstance(v, dict)
    ]

    def stock(v: dict) -> int | None:
        try:
            return int(v.get("stock_num"))
        except (TypeError, ValueError):
            return None

    # 在庫0の組み合わせの色は除く（在庫数が分からないものは残す）。全部0なら全部
    live = [v for v in variants if stock(v) != 0] or variants
    cd = load_colors()
    out: list[str] = []
    for v in live:
        for k in ("option1_value", "option2_value"):
            val = v.get(k)
            if isinstance(val, str) and val.strip() and _scan(val, name_only=False, cd=cd):
                out.append(re.sub(r"\s+", " ", val).strip())
    return _uniq(out)


def shopify_option_colors(hit: dict[str, Any]) -> list[str]:
    """Shopify のバリエーションのうち、オプション名が色（カラー・Color）の値で辞書の色に当たるもの。
    在庫のない（available = false）組み合わせの色は除く。全部なければ全部。"""
    sp = hit.get("_shopify")
    if not isinstance(sp, dict):
        return []
    names = [str(n or "") for n in sp.get("options") or []]
    idx = [i for i, n in enumerate(names) if re.search(r"カラー|色|COLOU?R", n, re.I)]
    variants = [v for v in sp.get("variants") or [] if isinstance(v, dict)]
    live = [v for v in variants if v.get("available") is not False] or variants
    cd = load_colors()
    out: list[str] = []
    for v in live:
        for i in idx:
            val = v.get(f"option{i + 1}")
            if isinstance(val, str) and val.strip() and _scan(val, name_only=False, cd=cd):
                out.append(re.sub(r"\s+", " ", val).strip())
    return _uniq(out)


def merge_colors(*groups: list[str]) -> list[str]:
    """表記の大文字・小文字の違いは同じものとしてまとめる（最初の表記を残す）。"""
    seen: set[str] = set()
    out: list[str] = []
    for g in groups:
        for c in g:
            k = _norm(c)
            if k not in seen:
                seen.add(k)
                out.append(c)
    return out
