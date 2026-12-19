---
name: add-shopify-shop
description: Shopify の店舗を新しく収集対象に足す（shop-probe で見分け・robots・vendor・tags の確認 → 設定 → 少しだけ取る → 確かめる → 全件）。「この店追加して」で URL が Shopify の店だったとき、「Shopify の店を足して」「/add-shopify-shop」で使う。
---

# Shopify の店舗を足す

前提: `docs/local/collection-policy.md` を読む。取るのは公開の `/products.json` だけ（HTML は読まない）・
robots.txt に従う（ClaudeBot 向けの規則も）・同じ店へ1秒以上（今の設定は3秒）。
**Shopify の全件の収集はユーザーの許可を得てから**（利用規約 1.9 の扱いが未決定。`docs/terms-of-use.md`）。

## 1. 見分けて下調べする（外部アクセス4回ほど。DB なし）
```bash
docker compose run --rm app python -m collection shop-probe --url https://xxx/
```
- `platform` が `colorme` なら `/add-colorme-shop` の手順に移る。`null` なら `links`（移転先の候補）を見て、
  そのURLでやり直す（C.E.L.STORE は shop-pro.jp に移転の案内だけが残っていた）。
- `probe.robots` が `disallowed` / `forbidden` なら **取らない**。
- `config_line` は設定の1行の案。そのまま足さず、下の表で確かめてから直す。

| 確かめること | probe の項目 | 対応 |
|---|---|---|
| ブランド | `vendors` | ブランド名なら何もしない。店名・区分名（「USED&VINTAGE」）は `brand_ignore`。中古の区分は `used_vendors` |
| カテゴリ | `product_types`・`tags_top` | 服の種類の名前（トップス・アウター）が tags か product_type にあれば読める。シーズン（26AW）だけなら tags を見る |
| 新品・中古 | 店の説明・vendor | `condition: used`。分からなければ new のまま「要確認」とコメント |
| 税抜き | 商品ページの表示と JSON の price | 税抜きなら `tax_excluded: true`（**ユーザーに確認**。MAIDEN は税抜きだった） |
| 寸法・素材 | `description` | 0 なら寸法が画像だけでないか確かめる |
| 件数 | `page1_products`・`maybe_more_pages` | 250件なら2ページ目以降もある |

## 2. 設定してテスト
- `config/shopify_shops.yaml` に1行足す（id は `sp-<短い名前>`）。調べた結果をコメントに残す。
  全件の許可がまだなら `enabled: false` で足す。
- 読み取りを変えたら `tests/test_shopify.py` に架空の JSON で足し、テストと lint を通す。

## 3. 少しだけ取って確かめる（許可を得てから）
```bash
docker compose run --rm app python -m collection shopify --shop sp-xxx --dry-run    # 一覧だけ（DB に書かない）
docker compose run --rm app python -m collection shopify --shop sp-xxx --limit 20   # 20件だけ → 加工 → 重複まとめ
```
デバッグ画面 `/debug/shops` で、在庫・ブランド・カテゴリ・寸法を確かめる。自動で追加されたブランド
（DB の `brands` の origin = auto、source = shopify）にブランドでない名前があれば `brand_ignore` に足す
（`brands` の行を消すのはユーザーに確認してから）。

## 4. 全件を取る（許可を得てから）
```bash
docker compose run --rm app python -m collection shopify --shop sp-xxx
```
- 429 が続いたら止まる（終了コード 2）。15分以上あけて再実行。途中から続けるときは `--start-page N`。
- 終わったら、店とブランドを Google スプレッドシートに書き足す（`collection/AGENTS.md` の「Google スプレッドシートへの書き出し」）。

## 5. 報告する（日本語）
取った件数・在庫あり・画面に出る件数・ブランド数・寸法が取れた割合、決めた設定（brand_ignore・used_vendors・
tax_excluded・condition）と、決められなかったこと（ユーザーに確認すること）。

## やらないこと
- robots.txt で拒否されている店を取る。HTML の商品ページを読む。1秒未満の間隔。
- 許可なく全件を取る・定期実行に入れる。推測でブランド・中古・税抜きを決める。
