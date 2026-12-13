"""ブランド・店舗マスタ（config/brands.yaml, shops.yaml）の読み込みと、保存対象の判定。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

CONFIG = Path(__file__).resolve().parent.parent / "config"


def brand_key(text: str | None) -> str:
    """表記揺れを吸収した比較用キー（大文字小文字・記号・空白を無視）。"""
    t = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[^0-9a-z぀-ヿ一-鿿]", "", t)


# 商品名からブランドを探すとき、短い名前（キー5文字以下）は単語の区切りを必要とする
# （「FATIGUE SLACKS」の中の UES、「Tsurugi」の中の URU などを拾わない）
SHORT_NAME_LEN = 5
# ブランド名と同じ綴りの一般語。後ろにこれらが続くときはブランドとみなさない（アラン柄のニット等）
GENERIC_FOLLOWERS: dict[str, str] = {
    "aran": r"\s*(?:柄|ケーブル|cable|knit|ニット|セーター|模様|編み)",
    "アラン": r"\s*(?:柄|ケーブル|ニット|セーター|模様|編み)",
}


def _norm_text(text: str | None) -> str:
    return unicodedata.normalize("NFKC", text or "").lower()


def _alias_pattern(alias: str, bounded: bool = False) -> re.Pattern[str] | None:
    """短い別名用の正規表現（区切りつき）。長い別名は None（brand_key の部分一致で探す）。

    bounded: 長さによらず区切りつきで探す（自動で足したブランド。「Lace Line」→ CELINE を避ける）"""
    key = brand_key(alias)
    if len(key) < 2 or (len(key) > SHORT_NAME_LEN and not bounded):
        return None
    t = _norm_text(alias).strip()
    body = r"\s*".join(re.escape(ch) for ch in t if not ch.isspace())

    def edge(ch: str, side: str) -> str:
        if re.match(r"[a-z0-9]", ch):
            cls = "[a-z0-9]"
        elif re.match(r"[ァ-ヿ]", ch):
            cls = "[ァ-ヿ]"
        else:
            return ""  # 漢字・ひらがなは区切りなし（「山と道」）
        return f"(?<!{cls})" if side == "l" else f"(?!{cls})"

    tail = f"(?!{GENERIC_FOLLOWERS[t]})" if t in GENERIC_FOLLOWERS else ""
    return re.compile(edge(t[0], "l") + body + edge(t[-1], "r") + tail)


# 自動で足したブランドのうち、ふつうの語・数字の名前（2026-12-11）。ブランド項目と同じときだけ当て、
# 商品名からは探さない（「SLIP ON」→ On、「MONOCHROME」→ CHROME などの誤りがあった）
# 2026-12-13 に Yahoo! の全店で足したときの分（「COACH JKT」→ COACH、「KEY NECK」→ KEY、
# 壁掛けミラー → ミラー など）
AUTO_NO_NAME_SEARCH = frozenset(
    {
        "color", "on", "47", "430", "detail", "pan", "baker", "chrome", "fat", "ace", "bless",
        "camp", "save", "theory", "mine", "rig", "dope", "breath", "electric", "hockey", "joker",
        "bring", "milestone", "スケーター",
        "coach", "key", "sugar", "ミラー", "gold", "offwhite", "works", "sml", "layered", "another",
        "hunter", "indian", "blanc", "wp", "moto", "logos", "packing", "porter", "si", "db",
        "liberty", "slow", "source", "connect", "cheers", "pras", "patrick", "bigmac", "joseph",
        "ponti", "denime", "plan c", "planc", "musictee", "something", "rag", "float", "grin",
        "audience", "unlikely", "acoustic", "drifter", "opus", "harmonie", "curly", "mural",
        "sublime", "supplier", "story", "noname", "666", "cece", "bie", "c17", "ccu", "htc",
        "lee", "ichi", "cloche", "neutral", "mother", "dip", "craft", "woven", "munich",
        "beyond", "onestar", "dragon", "fox", "own", "higher", "coal", "soil", "addict",
    }
)  # fmt: skip


def name_searchable(brand: dict[str, Any], alias: str) -> bool:
    """商品名から探してよい別名か。自動で足したブランドのふつうの語は、読み（別名）も含めて
    ブランドごと探さない（PRAS の「プラス」、BLANC.. の「ブラン」。2026-12-13）。"""
    if not alias:
        return False
    if not brand.get("auto"):
        return True
    return not ({brand_key(alias), brand_key(brand["name"])} & AUTO_NO_NAME_SEARCH)


class NameMatcher:
    """商品名に入っているブランド名（別名）を探す。長い名前を優先する。"""

    def __init__(self, aliases: dict[str, str], bounded: frozenset[str] = frozenset()):
        """aliases: 別名の表記 → 返す値（正式名のキーなど）
        bounded: 区切りつきで探す別名（自動で足したブランド）"""
        self.items: list[tuple[str, re.Pattern[str] | None, str]] = []
        for alias, value in aliases.items():
            key = brand_key(alias)
            pat = _alias_pattern(alias, alias in bounded)
            if len(key) >= 2 and (len(key) >= 3 or pat):
                self.items.append((key, pat, value))
        self.items.sort(key=lambda x: len(x[0]), reverse=True)

    def find(self, product_name: str | None) -> str | None:
        key_text, text = brand_key(product_name), _norm_text(product_name)
        for key, pat, value in self.items:
            if pat.search(text) if pat else key in key_text:
                return value
        return None


# ブランド未登録の商品で、これらを含むカテゴリは服ではないので残さない（同名の映画ソフト等）
NON_APPAREL_GENRES = (
    "本、雑誌",
    "DVD",
    "ブルーレイ",
    "映像",
    "CD",
    "音楽",
    "ゲーム",
    "おもちゃ",
    "家電",
)
# 服・靴・バッグ・帽子など身につけるものと判断するカテゴリ名の語（「靴下」は靴に含めない）
_WEAR_GENRE_RE = re.compile(
    r"ファッション|ウェア|ウエア|シューズ|靴(?!下)|ブーツ|スニーカー|サンダル|バッグ|リュック|"
    r"帽子|キャップ|ハット|手袋|グローブ|マフラー|ストール|"
    r"トップス|ボトムス|パンツ|シャツ|ジャケット|コート|アウター|ニット|スカート|ワンピース"
)


def is_wear_genre(genre_names: list[str] | None) -> bool | None:
    """Yahoo! のカテゴリ（葉〜親）が身につけるものか。カテゴリ情報がなければ None（判定しない）。

    2026-12-10 ユーザー判断: 服以外（テント・寝袋・食器・家具など）は保存しない。
    """
    names = [g for g in genre_names or [] if g]
    if not names:
        return None
    return bool(_WEAR_GENRE_RE.search(" ".join(names)))


# Yahoo! で「ブランドなし」を表す値（空欄・ブランド登録なし）
NO_BRAND = {"", "ブランド登録なし"}


@dataclass(frozen=True)
class Masters:
    brand_ids: frozenset[int]
    brand_names: frozenset[str]  # brand_key 済み
    brand_only_sellers: frozenset[str]  # 旧設定（現在は全店舗でマスタのブランドだけ保存する）
    aliases: tuple[str, ...] = ()  # 別名の表記そのまま（商品名から探す用）
    bounded: frozenset[str] = (
        frozenset()
    )  # 自動で足したブランドの別名（商品名からは区切りつきで探す）

    def is_master_brand(self, brand_id: int | None, brand_name: str | None) -> bool:
        return (brand_id is not None and brand_id in self.brand_ids) or (
            brand_key(brand_name) in self.brand_names
        )

    def keep_product(
        self,
        brand_id: int | None,
        brand_name: str | None,
        product_name: str | None,
        genre_names: list[str] | None = None,
    ) -> bool:
        """保存してよい商品か（2026-12-10 ユーザー判断: マスタのブランドだけ残す）。

        - 服以外のカテゴリ（テント・寝袋・食器・家具など）→ 残さない
        - マスタのブランド（ID または名前が一致）→ 残す
        - ブランド未登録で、商品名にマスタのブランド名（3文字以上）が入っている → 残す
          ただし本・映像・音楽など服ではないカテゴリは除く（同名の映画ソフト等）
        - それ以外（他ブランド・ブランド不明）→ 残さない
        """
        if is_wear_genre(genre_names) is False:
            return False  # 服以外（マスタのブランドでも残さない）
        if self.is_master_brand(brand_id, brand_name):
            return True
        if brand_key(brand_name) not in NO_BRAND:
            return False
        if any(x in g for g in genre_names or [] for x in NON_APPAREL_GENRES):
            return False
        return self.matcher().find(product_name) is not None

    def matcher(self) -> NameMatcher:
        m = _MATCHERS.get((self.aliases, self.bounded))
        if m is None:
            m = _MATCHERS[(self.aliases, self.bounded)] = NameMatcher(
                {a: a for a in self.aliases}, self.bounded
            )
        return m

    def keep_hit(self, hit: dict[str, Any]) -> bool:
        """API の hit（生JSON）を保存するか。"""
        brand = hit.get("brand") or {}
        genres = [hit.get("genreCategory") or {}, *(hit.get("parentGenreCategories") or [])]
        names = [str(g.get("name") or "") for g in genres if isinstance(g, dict)]
        if is_wear_genre(names) is False:
            return False
        # brand_id で検索すると、親ブランドがマスタのIDに一致する子ブランド（ライン）の商品も返る
        parents = [p.get("id") for p in hit.get("parentBrands") or [] if isinstance(p, dict)]
        if any(i is not None and i in self.brand_ids for i in parents):
            return True
        return self.keep_product(brand.get("id"), brand.get("name"), hit.get("name"), names)


def load_masters(config_dir: Path = CONFIG) -> Masters:
    from app.brand_master import load_brands  # brands.yaml ＋ 自動で追加したブランド

    brands = load_brands(config_dir)
    shops = yaml.safe_load((config_dir / "shops.yaml").read_text(encoding="utf-8"))
    return Masters(
        brand_ids=frozenset(i for b in brands for i in b.get("yahoo_brand_ids") or []),
        brand_names=frozenset(
            k for b in brands for a in [b["name"], *b.get("aliases", [])] if (k := brand_key(a))
        ),
        brand_only_sellers=frozenset(shops.get("brand_only_sellers") or []),
        # 商品名から探す名前。自動で足したブランドのふつうの語は除く（BrandResolver と同じ）
        aliases=tuple(
            a for b in brands for a in [b["name"], *b.get("aliases", [])] if name_searchable(b, a)
        ),
        bounded=auto_aliases(brands),
    )


def auto_aliases(brands: list[dict[str, Any]]) -> frozenset[str]:
    """自動で足したブランドの別名（商品名からは区切りつきで探す。2026-12-13）。
    マスタ（brands.yaml）にも同じ表記があれば、マスタの探し方（部分一致）のまま。"""
    manual = {a for b in brands if not b.get("auto") for a in [b["name"], *b.get("aliases", [])]}
    return frozenset(
        a
        for b in brands
        if b.get("auto")
        for a in [b["name"], *b.get("aliases", [])]
        if a and a not in manual
    )


_MATCHERS: dict[tuple[tuple[str, ...], frozenset[str]], NameMatcher] = {}
