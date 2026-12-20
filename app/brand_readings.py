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
# 題に読みしかないブランド向け（ブランド名のそばに限らない）。条件を厳しくする
SOLO_PRODUCTS = 5
SOLO_SHARE = 0.5
SOLO_OWN = 0.8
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
_ITEM_ENDS = tuple(ITEM_WORDS)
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
    total: dict[str, int] = defaultdict(int)
    for brand, name in rows:
        key, text = _norm(brand), _norm(name)
        total[brand] += 1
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
        top = words.most_common(1)[0][1]
        hit = [
            w
            for i, (w, n) in enumerate(words.most_common(2))
            if n >= need
            and used[w][brand] >= used[w].total() * MIN_OWN
            # 2つめは表記違い（ノースフェイス / ザ・ノース・フェイス）だけを拾いたいので厳しくする
            and (i == 0 or (n >= top / 2 and not w.endswith(_ITEM_ENDS)))
        ]
        if hit:
            out[brand] = hit
    # 題に読みしか書かれていないブランド（「パーカー ラーキングクラス Look Back …」）:
    # そのブランドの商品の半分以上に出て、ほかのブランドの題にはほとんど出ない語
    for word, brands in used.items():
        if not brands:  # 上の照合で作られた空の欄
            continue
        (brand, n), all_n = brands.most_common(1)[0], brands.total()
        if (
            n >= max(SOLO_PRODUCTS, total[brand] * SOLO_SHARE)
            and n >= all_n * SOLO_OWN
            # 「デニムヤードコート」のようにアイテムの名前で終わる語は、商品の名前のことが多い
            and not word.endswith(_ITEM_ENDS)
            and word not in out.get(brand, [])
            and len(out.get(brand, [])) < 2
        ):
            out.setdefault(brand, []).append(word)
    return out
