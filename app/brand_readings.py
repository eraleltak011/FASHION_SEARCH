"""商品名に書かれたブランドの読み（カタカナ）を見つける。表示用。

ショップの付けた題は「POLAR SKATE CO. ポーラースケートカンパニー BIG BOY PANTS」のように、
ブランド名のすぐあとに読みが続くことが多い。カードではブランドを別の行に出すので、題から省く。
マスタに別名のないブランドが多いので、そのブランドの商品の多くで名前のすぐ前後に続く
カタカナの語を読みとみなす。表示から省くためだけに使い、マスタ・検索・ブランド判定には使わない。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable

MIN_PRODUCTS = 3  # これより少ない商品でしか続かない語は読みとみなさない
MIN_SHARE = 0.1  # ブランド名のある題のうち、この割合以上で続く語だけ
# その語が出てくる商品のうち、このブランドの商品が占める割合。低い語はアイテムの名前
# （「ダウンジャケット」「レザージャケット」はどのブランドの題にも出る）
MIN_OWN = 0.6
# 読みではなくアイテムの名前（「STORMY パーカー …」のパーカーを省かない）
_ITEMS = (
    "パーカー パーカ ジャケット パンツ シャツ スウェット スエット コート "
    "キャップ ハット バッグ シューズ スニーカー ベスト ニット セーター "
    "デニム ショーツ トレーナー ブルゾン カーディガン ワンピース スカート "
    "ソックス ベルト マフラー グローブ サンダル ブーツ リュック ポーチ "
    "ウォレット ビーニー トート フーディ フーディー プルオーバー ジーンズ "
    "ダウン フリース ジャージ タンクトップ ポロシャツ カットソー "
    "ロンティー ティーシャツ テーシャツ ショルダー バックパック "
    "ニットキャップ メンズ レディース ユニセックス キッズ アウター "
    "トップス ボトムス セットアップ スラックス チノ カーゴ オーバーオール"
)
ITEM_WORDS = frozenset(_ITEMS.split())
_AFTER = re.compile(r"^[\s/・:|()\[\]【】「」『』.,-]*([ァ-ヶー・]{3,})(?=[\s)\]】」』/|,]|$)")
_WORD = re.compile(r"[ァ-ヶー・]{3,}")
_BEFORE = re.compile(r"(?:^|[\s(\[【「『/|,])([ァ-ヶー・]{3,})[\s/・:|()\[\]【】「」『』.,-]*$")


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").upper()


def readings(rows: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """rows: (ブランド名, 商品名)。返り値: ブランド名 → 読み（多い順に2つまで）。"""
    seen: dict[str, int] = defaultdict(int)
    after: dict[str, Counter[str]] = defaultdict(Counter)
    used: dict[str, Counter[str]] = defaultdict(Counter)  # 語 → ブランドごとの商品数
    for brand, name in rows:
        key, text = _norm(brand), _norm(name)
        for word in {w.strip("・") for w in _WORD.findall(text)}:
            used[word][brand] += 1
        at = text.find(key) if key else -1
        if at < 0:
            continue
        seen[brand] += 1
        # 名前のすぐあと（BRAND ブランド …）か、すぐ前（ブランド BRAND …）に続くカタカナの語
        for m in (_AFTER.match(text[at + len(key) :]), _BEFORE.search(text[:at])):
            word = m.group(1).strip("・") if m else ""
            if len(word) >= 3 and word not in ITEM_WORDS:
                after[brand][word] += 1
    out = {}
    for brand, words in after.items():
        need = max(MIN_PRODUCTS, seen[brand] * MIN_SHARE)
        hit = [
            w
            for w, n in words.most_common(2)
            if n >= need and used[w][brand] >= used[w].total() * MIN_OWN
        ]
        if hit:
            out[brand] = hit
    return out
