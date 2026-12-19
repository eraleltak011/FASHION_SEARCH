---
name: add-colorme-shop
description: カラーミーショップの店舗を新しく収集対象に足す（URL探し・robots・説明文の枠・ブランドの読み方・売り切れ表示の確認 → 設定 → 試し取り → 反映）。「この店追加して」「カラーミーの店を足して」「/add-colorme-shop」で使う。
---

# カラーミーの店舗を足す

初回の取り込みで毎回つまずいた点（2026-12-10〜11）を、取る前に確かめる手順。
**一度に全件を取らず、必ず「調べる → 設定 → 少しだけ取る → 確かめる → 全件」の順で進める。**

前提: `docs/local/collection-policy.md` を読む。外部アクセスはカラーミーの店舗ページだけ・同じ店へ1秒以上・
robots.txt に従う（ClaudeBot 向けの規則も）・`?mode=srh` は使わない。収集・加工は排他（同時に1つ）。

## 1. 店を特定する（外部アクセス少し）
- まず `python -m collection shop-probe --url URL` で、カラーミーか Shopify かを見分ける（Shopify なら
  `/add-shopify-shop`、どちらでもなければ `links` に移転先が出ることがある）。
- ユーザーから URL がなければ、検索で「店名 + 公式 / オンラインストア」。shop-pro.jp のサブドメインを推測するときは、
  トップの `<title>` が「お探しのページは見つかりませんでした」なら存在しない。独自ドメインの店も多い
  （例: chantilly-2f.com、jimscity.com）。HTML に `shop-pro` / `Colorme` が出ればカラーミー。
- `robots.txt` を読む。`User-agent: *` / `ClaudeBot` / `anthropic-ai` でサイト全体が Disallow なら **取らない**
  （例: RADICAL）。`enabled: false` で残し、理由をコメントに書く。

## 2. ページの作りを見る（1店あたり 5〜10ページまで）
**まず colorme-probe を実行する**（robots → トップ → 一覧1ページ（なければ sitemap）→ 商品ページ N 件。
DB は使わないので収集中でも動く。1店1回まで）:
```bash
docker compose run --rm app python -m collection colorme-probe --url https://xxx.shop-pro.jp/ --pages 3
```
出力（JSON）の `listing_method`・`categories.brand_like_examples`・`soldout_marks`・`products[]`
（`desc_len`・`measurements`・`material`・説明文がないときの `text_boxes`）・`brand_rules`・
`recommend_brand_from`・`check` を下の表に当てはめる。`check` に出た点と、probe で分からない点
（売り切れの見え方・新品か中古か）だけ、ページを直接見て確かめる。HTML は scratchpad に置き、Git に入れない。

| 確かめること | 見方 | よくある形と対応 |
|---|---|---|
| 一覧の取り方 | トップに `mode=cate&cbid=` のリンクがあるか（`collection.colorme.parser.top_categories`） | なければ sitemap.xml で全件（在庫は分からない） |
| カテゴリ名 | top_categories の値 | ブランド名なら `brand_from: [category]`。服の種類（Coat/Tops…）なら使わない |
| 売り切れの表示 | 在庫切れの商品が一覧でどう見えるか（`parser.listing` の結果に True が出るか） | 文字（SOLD OUT）・class（soldout）・画像（`sold.png`、`p-sold`）。**印が出ない店もある**（SPECS）→ 自動で「一覧では在庫不明」扱い |
| 説明文の枠 | 服の商品ページ 2〜3件を `parse_product` に通し、`description` に寸法・素材が入るか | 枠の class / id が想定外なら `parser.py` の `DESC_CLASS_RE` / `DESC_ID_RE` に足す（例: `product__info`、`explanation`、`#itemtext`）。説明が2つの枠に分かれる店もある（つないで読む） |
| ブランドの書き方 | 商品名・カテゴリ・説明文のどこにあるか | 下の表 |
| 新品・中古 | 店の説明・商品名（USED・古着） | `condition: used`。分からなければ new のまま「要確認」とコメント |

ブランドの読み方（`config/colorme_shops.yaml` の `brand_from`。`collection/colorme/brands.py`）:

| 書き方の例 | ルール |
|---|---|
| カテゴリ名 = ブランド（`Antwort[アントワート]`、`BATONER - MEN`） | `category` |
| `NICENESS / S.BORLAND …` | `name_slash` |
| `【MINE】REVERSIBLE …` | `name_bracket` |
| `Mossir(モシール) …`、`SUNDAYS BEST [サンデイズ ベスト] …` | `name_paren` |
| `YAECA \| UNISEX \| …` | `name_pipe` |
| `[RINEN][リネン][…]`（ページの title ではなく **商品データの name** で確かめる） | `name_square` |
| `IRENISA（26FW）…` | `name_season` |
| 書き方が揃っていない | 設定しない（マスタのブランドだけ載る）。多い名前はマスタに足す |

- 店のオリジナル名・コラボ表記・作家名（雑貨）など、ブランドではない名前は `brand_ignore` に足す。
- 一般語（IMPORT、ETC など）が拾われたら `brands.py` の `STOP` に足す。
- どのルールにも合わない書き方が多ければ、`brands.py` にルールを足す（テストは架空の例）。

## 3. 設定してテスト
- `config/colorme_shops.yaml` に1行足す（id は `cm-<短い名前>`）。調べた結果（robots・売り切れ表示・説明文の枠）を
  コメントに残す。
- パーサやルールを変えたら `tests/test_colorme.py` に架空の HTML / 商品名で足し、テストと lint を通す。

## 4. 少しだけ取って確かめる
```bash
docker compose run --rm app python -m collection colorme --shop cm-xxx --dry-run      # 件数だけ
docker compose run --rm app python -m collection colorme --shop cm-xxx --limit 40     # 40ページだけ
```
デバッグ画面 `http://localhost:8000/debug/shops/colorme/cm-xxx` で確かめる:
- 在庫あり／売り切れの割合（売り切ればかりなら、一覧の売り切れ表示を読めていない）
- 説明文が入っているか、寸法（独自カテゴリ・実寸）が取れているか
- ブランド（マスタのブランド / 取得元のブランド）。「非掲載: not_master_brand」が多ければ読み方を見直す
- 自動で追加されたブランド（DB の `brands` の origin = auto）にブランドでない名前がないか。あれば `brand_ignore` に足し、
  消すのはユーザーに確認してから

## 5. 全件を取る
```bash
docker compose run --rm app python -m collection colorme --shop cm-xxx
```
- 初回は在庫ありの商品ページを全部取る（1店で最大 `max_pages_per_shop`＝3,000。1秒間隔で最大55分）。
  2回目からは新着・取ってから5日たった商品だけ。一度売り切れと分かった商品は（一覧で在庫が分からない店では）取り直さない。
- 読み取りを直したあとに保存済みのページを読み直すときは `--refetch-days 0`。

## 6. 報告する（日本語）
店ごとに: 取った件数・在庫あり・画面に出る件数・ブランド数・寸法が取れた割合・ブランドが読めず載らなかった件数、
決めた設定（brand_from・brand_ignore・condition）と、決められなかったこと（ユーザーに確認すること）。

## やらないこと
- robots.txt で拒否されている店を取る。`?mode=srh`（店内検索）を使う。1秒未満の間隔・店の負荷試験。
- 推測でブランド・性別・中古を決める。
- 調べずにいきなり全件を取る（初回の取り直しが一番時間がかかる）。
