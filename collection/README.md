# 収集・加工基盤（collection/）

Yahoo!ショッピングの商品を店舗ごとに集め、RAW に保存し、変わった商品だけを機械で加工して、
Web アプリ（`app/`）が読む加工済みマスター（`products`）を作る。LLM は収集を担当しない。
機械で決められなかった項目だけを判断する。

```
cron / 手動
  ↓ python -m collection run
店舗マスター（config/shops.yaml）＋ 収集設定（config/collection.yaml）
  ↓ collectors/planner.py   条件（店舗 × カテゴリ、上限を超えたら分割）
  ↓ collectors/yahoo.py     API（直列・3秒以上）→ 生JSON（data/raw）→ raw_products（商品ごとに1行）
  ↓ processors/common.py    変更の見分け → 共通の機械加工 → 店舗固有の加工（processors/shops/）
  ↓                         → 人・LLM の判断（product_overrides）→ 掲載するか
  ↓ grouping/               同じ商品のまとめ（判断記録を使い回す）
products（加工済みマスター） → Web アプリ（app/。変更なし）
```

## コマンド

`docker compose run --rm app python -m collection <コマンド>`。出力は短い JSON。

| コマンド | 内容 | API |
|---|---|---|
| `plan [--shop ID…]` | 店舗ごとの方針・時期・前回の分割・推定リクエスト数 | 呼ばない |
| `collect [--shop ID…] [--force]` | 収集。前回の完了から `interval_hours` たった店舗だけ（`--force` で無視） | 呼ぶ |
| `resume` | 中断した収集を、取得済みのページを飛ばして続ける | 呼ぶ |
| `process [--all] [--limit N]` | 未加工・変更分の機械加工（`--all` は全件） | 呼ばない |
| `group [--force]` | 重複まとめ（入力が同じなら価格帯の更新だけ） | 呼ばない |
| `run [--shop ID…] [--force]` | collect → process → group（Yahoo! だけ） | 呼ぶ |
| `collect-all [--sources yahoo,colorme,shopify,details] [--force]` | 全部の取得元を順に取り、最後に1回だけ加工・重複まとめ・店の警告（既定は Shopify 以外） | 呼ぶ |
| `colorme [--shop ID…] [--limit N] [--dry-run] [--refetch-days N]` | カラーミーの店舗の商品ページを取り、加工・重複まとめまで | 店舗ページ |
| `colorme --reread-prices [--shop ID…]` | 保存した商品ページの HTML から定価を読み直して加工（取り直さない） | なし |
| `shopify [--shop ID…] [--limit N] [--dry-run] [--start-page N] [--reconvert]` | Shopify の店舗の `/products.json` を取り、加工・重複まとめまで（`--reconvert` は残した JSON から作り直す） | 店舗ページ |
| `details [--limit N] [--dry-run]` | 実寸が取れなかった商品の商品詳細（説明文・サイズ別在庫） | 呼ぶ |
| `reindex` | 検索用の列・行を products.product から書き直す（加工はしない） | 呼ばない |
| `review list --type extraction\|category\|grouping\|brand` | 判断待ちの項目 | 呼ばない |
| `review apply FILE [--by llm\|user] [--no-group]` | 判断を検証して反映（その商品はすぐ加工し直し、受け付けたら重複まとめも作り直す） | 呼ばない |
| `review status` | 判断待ち・判断済みの件数 | 呼ばない |
| `review summary` | 加工単位の状態を理由・店舗ごとに集計 | 呼ばない |
| `status` | 状況のまとめ（下記） | 呼ばない |
| `maintenance [--apply] [--remove-unpublished]` | 保持期限のクリーンアップ（既定は dry-run） | 呼ばない |
| `ingest-raw` | `data/raw` の生JSONを RAW に取り込み直す | 呼ばない |
| `brands export\|list [--q 語]\|set NAME […]` | ブランドマスタ（DB の brands）の書き出し・検索・登録 | 呼ばない |
| `probe-page-size --shop ID --sizes 50,100` | 1回の取得件数の検証（1サイズ1リクエスト） | 呼ぶ |
| `colorme-probe --url URL [--pages N]` / `shopify-probe --url URL` | 店を足す前の下調べ（DB は使わない） | 店舗ページ |
| `shop-probe --url URL [--pages N]` | カラーミーか Shopify かを見分けて下調べし、設定の1行の案を出す（DB は使わない） | 店舗ページ |

終了コード: 0 正常 / 1 設定・入力の誤り / 2 中断（429・5xx。`resume`） / 3 別のプロセスが実行中 / 4 認証エラー /
5 止まった店がある（`colorme`・`shopify`。robots.txt で止めた・失敗した。`failed_shops` に店と理由。ほかの店は取れている）

`collect`・`run` の JSON: 対象店舗数・実リクエスト数（再試行を含む）・取得件数・新規・変更なし・価格在庫の変更・
内容の変更・除外（理由別）・エラー・未収集範囲（`uncollected`）・一覧に出なかったので在庫切れにした件数
（`stock_out`、店ごと）と、安全のため在庫切れにしなかった店（`stock_out_skipped`）。`run` はさらに加工の結果（加工した件数・
掲載・判断待ち・未知ブランド）と DB・生JSONの使用量。

`status` の `shop_warnings`（2026-12-19 から）: 気づくべき店を種類ごとに並べる（`collection/shop_health.py`）。
`failed`（前回が完了しなかった）・`empty`（一覧が0件）・`listed_drop`（一覧の件数が前回の半分未満）・
`rate_limited`（429 を受けた）・`stock_out_skipped`（Shopify で一覧から消えた商品が多すぎて在庫切れにしなかった）・
`stale`（7日以上取れていない）・`never`（一度も取れていない）。カラーミー・Shopify は取得のたびに店ごとの結果を
`collection_meta` の `shop_result:<取得元>:<店ID>` に残す。Shopify の在庫切れの上限は
`config/shopify_shops.yaml` の `settings.stock_out_max_ratio`（既定 0.5。Yahoo! と同じ考え方）。

## 収集

- 条件: `seller_id` ＋ 対象カテゴリ（`genre_category_id` の OR）＋ `condition=new` ＋ `in_stock=true`
  （在庫ありだけ。`config/collection.yaml` の `in_stock_only`、2026-12-11 ユーザー判断。売り切れは画面に出さず、
  リクエストも減る）。`results` は `config/collection.yaml` の `page_size`（50）。
  `verified_page_sizes` にない値は使えない（`probe-page-size` で確かめてから足す）
- 在庫切れの更新: 店の条件がすべて正常に終わり、未収集範囲がない（使い回した分割の未収集範囲も含む）ときだけ、
  対象カテゴリ（とその子孫）の在庫ありの商品のうち、今回の一覧に出なかったもの（`last_seen_at` が実行開始より前）を
  在庫切れにする。RAW の `in_stock` と `raw_json.inStock` を false にし、理由と日時を `raw_json._stock_update`
  （`not_listed_in_stock`）に残す。加工の価格・在庫の同期で products に反映される。件数が在庫ありの
  `stock_out.max_ratio`（50%）を超えたら一覧の異常に備えて更新しない。条件の失敗・中断（429・5xx）の店も変えない。
  再び一覧に出たら、新しい取得で在庫ありに戻る
- 上限（`start + results <= 1000`）: 最初のページで総件数が 999 を超えたら、残りのページは取らずに分ける
  1. カテゴリ（OR を半分に → 1カテゴリは子カテゴリに）。子の合計が親より少なければ、その差は未収集範囲
  2. 価格帯（両端を含む範囲を、重ならず隙間なく分ける）
  3. ブランドID（`strategy: shop_brands` のとき）
  それでも分けられなければ 999 件だけ取り、残りを未収集範囲として報告する（完全取得とはみなさない）
- 分割は店舗ごとに保存し、次回は分けた条件から始める（商品が増えて上限を超えれば、さらに分ける）
- 保存しない: 服以外のカテゴリ、店舗の `brand_policy` で除く商品、商品コード（`hits.code`）のない商品。
  マスタにないブランドの商品も RAW には保存する（画面に載せるかは加工で決める）
- 401/403 で全体を停止、429・5xx は Provider が待って再試行し、だめなら中断。進捗は1ページごとに保存
- `collect`・`process`・`group`・`maintenance --apply` などは PostgreSQL の advisory lock で同時に1つだけ

### 店舗の設定（`config/shops.yaml`）

```yaml
- name: EXAMPLE SHOP B          # 架空の例
  yahoo_seller_id: example-b
  enabled: true                 # false で収集を止める
  collection:
    strategy: shop_category     # 既定。shop_brands は不要な商品が極端に多い大きな店舗だけ
    interval_hours: 24
    brand_policy: exclude       # all（既定） / exclude / include
    exclude_brands: [EXAMPLE BRAND]   # ブランドマスタ（DB の brands）の name。取得後に Python で除く
    # request_brands: [...]     # strategy: shop_brands のときの API の条件（取得後の除外とは別）
```
除外・許可はブランドID・正規化したブランド名・別名で判定する。除外では商品名の部分一致を使わない。

## 加工

| 状況 | 処理 |
|---|---|
| 新しい商品 | RAW に登録し、機械で加工する |
| 変更なし | 確認日時（`last_seen_at` / `products.fetched_at`）だけ進める |
| 価格・在庫・セール・URL・画像だけ変わった | その項目だけ同期する（素材・実寸・カテゴリは判定し直さない） |
| 商品名・説明・ブランド・カテゴリ等が変わった | 加工し直す。判断（人・LLM）は入力が変わった単位だけ失効 |
| 加工ルール（コード・マスタ）が変わった | 全件を機械で加工し直す（LLM は使わない） |
| 古い取得の再取り込み | 新しい価格・在庫・説明を上書きしない |

- 加工済みかどうかは RAW のフラグではなく、`product_processing` の `input_hash`（加工に使った RAW の
  `content_hash`）と `rules_version` で決める。RAW が消えた後に同じ商品を取り直しても、入力が同じなら
  加工し直さない
- 加工単位: `brand`・`category`・`measurements`・`materials`。状態は pending / processed / unknown（確認済み・
  情報なし。LLM に再び出さない） / review（追加の判断が必要） / failed（技術的な失敗。再試行する）。
  加工元は batch / shop_parser / llm / user
- 優先順位: 人 > 店舗固有の加工 > 共通の加工 > LLM > 不明
- 実寸・素材が読めなかったときは、本文の手がかりで理由を分ける。**判断の候補（review）にするのは、情報がありそうなのに
  読めなかった・矛盾しているものだけ**。情報がない可能性が高いものは unknown にして、判断に回さない

  | 状態 | 理由 | 意味 |
  |---|---|---|
  | processed | extracted | 読めた |
  | unknown | no_text | 本文がない |
  | unknown | absent | 寸法・素材の語がない |
  | unknown | mention_only | 語はあるが近くに数字・素材名がない（「身幅はゆったり」等） |
  | unknown | see_image | 「画像参照」等（本文に値がない） |
  | review | unparsed | 語の近くに数字・混率があるのに読めなかった |
  | review | conflict | 同じサイズに違う値／同じ部位の混率の合計が 100% を大きく超える |
  | review | unmatched | カテゴリが決まらない |
  | failed | 例外の名前 | 技術的な失敗（次の process で再試行） |

  `review summary` で、種類・状態・理由ごとと、店舗ごとの判断待ちを数えられる
- 掲載（`products` に載せる）: マスタのブランド（`app/masters.py` の `keep_hit`）だけ。マスタは
  DB の `brands`（人の登録 ＋ 自動で足したブランド。2026-12-13 から Yahoo! も全店で足す）。
  ブランドの登録がない商品は、商品名にマスタのブランド名があるときだけ載せる。未知ブランドを一律に載せるかは
  `config/collection.yaml` の `publish.unknown_brands`（既定 false、現行の方針）

### 店舗固有の加工

`processors/shops/` に `@shop_parser("<店舗ID>")` を付けた関数を足す（`processors/shops/__init__.py`）。
決められた加工単位だけを返す。すべての店舗に作る必要はない。

## 判断（LLM・人）

1. `review list --type <種類>`: 判断待ちと `output_format`。商品の本文を出すのは
   `review.share_input_types` にある種類だけ（2026-12-10 時点は grouping のみ）
2. 判断を JSON の配列で書く。`id`・`input_hash` はそのまま写す
3. `review apply`: ID の存在・入力ハッシュの一致・値の形と範囲・根拠（実寸・素材は `evidence` の原文に
   値の数字があること）・重複・人の判断の保護を機械的に確かめてから反映する

## 定期実行（受け入れテストの後に登録する）

```cron
# 例: 毎時0分に、時期の来た店舗だけ収集 → 加工 → まとめ。毎日4時に保持期限の削除
0 * * * * cd /path/to/fashion_search && docker compose run --rm -T app python -m collection run >> data/collection.log 2>&1
0 4 * * * cd /path/to/fashion_search && docker compose run --rm -T app python -m collection maintenance --apply >> data/collection.log 2>&1
```
重なって起動しても advisory lock で片方は終了コード 3 で止まる。LLM は cron から呼ばない。

## 旧データからの移行（終わった）
2026-12-10 に旧データ（products.raw_hit）を RAW へ移した（検証済み）。移行のコマンド（`migrate`）と
collection/migration.py は 2026-12-19 のリファクタで削除した。手順は Git の履歴にある。
移行の記録の表（`legacy_migration`・`migration_snapshots`）と `products.raw_hit` も同じ日に削除した。

## 新しい店舗の受け入れテスト（1店舗）

1. `config/shops.yaml` に店舗を追加（`yahoo_seller_id`）
2. `python -m collection plan --shop <ID>` で条件を確認（API なし）
3. `python -m collection collect --shop <ID>`（初回の収集。`requests`・`uncollected` を確認）
4. `status` で `raw_products` を確認
5. `process` で機械加工（`published`・`unpublished`・`units` を確認）
6. `review list --type extraction|category|grouping` で判断待ちを確認
7. `review apply` で判断を反映（重複まとめも作り直す）
8. 画面（`/shops/<ID>`）で商品を確認
9. 同じ店舗をもう一度（`ingest-raw` または `collect --force`。実APIを短時間に繰り返さない）→
   `process` が `processed: 0` になることを確認
10. 価格・説明の変更は、テスト（`tests/test_collection.py`）と同じく RAW を書き換えて `process` で確認
