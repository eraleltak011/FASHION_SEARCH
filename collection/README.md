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
| `run [--shop ID…] [--force]` | collect → process → group | 呼ぶ |
| `review list --type extraction\|category\|grouping\|brand` | 判断待ちの項目 | 呼ばない |
| `review apply FILE [--by llm\|user]` | 判断を検証して反映（その商品はすぐ加工し直す） | 呼ばない |
| `review status` | 判断待ち・判断済みの件数 | 呼ばない |
| `review summary` | 加工単位の状態を理由・店舗ごとに集計 | 呼ばない |
| `status` | 状況のまとめ（下記） | 呼ばない |
| `maintenance [--apply] [--remove-unpublished]` | 保持期限のクリーンアップ（既定は dry-run） | 呼ばない |
| `migrate status\|snapshot\|copy\|verify-copy\|baseline\|verify\|clear-raw-hit` | 旧データの移行（下記） | 呼ばない |
| `ingest-raw` | `data/raw` の生JSONを RAW に取り込み直す | 呼ばない |
| `probe-page-size --shop ID --sizes 50,100` | 1回の取得件数の検証（1サイズ1リクエスト） | 呼ぶ |

終了コード: 0 正常 / 1 設定・入力の誤り・移行の途中 / 2 中断（429・5xx。`resume`） / 3 別のプロセスが実行中 / 4 認証エラー

`collect`・`run` の JSON: 対象店舗数・実リクエスト数（再試行を含む）・取得件数・新規・変更なし・価格在庫の変更・
内容の変更・除外（理由別）・エラー・未収集範囲（`uncollected`）・一覧に出なかったので在庫切れにした件数
（`stock_out`、店ごと）と、安全のため在庫切れにしなかった店（`stock_out_skipped`）。`run` はさらに加工の結果（加工した件数・
掲載・判断待ち・未知ブランド）と DB・生JSONの使用量。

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
    exclude_brands: [EXAMPLE BRAND]   # brands.yaml の name。取得後に Python で除く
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
  `config/brands.yaml` ＋ 自動で足したブランド（`brand_additions`。2026-12-13 から Yahoo! も全店で足す）。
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

## 旧データからの移行（products.raw_hit → RAW）

段階ごとのコマンドに分けてある。`--apply` を付けない限り書き込まない（件数の確認だけ）。
どの段階も、途中で止まっても同じコマンドを再実行すれば続きから進む（1バッチ500件ずつ確定）。
**移行が終わる（baseline まで）までは `collect`・`run`・`process`・`review apply`・`ingest-raw` は動かない**
（旧方式の加工結果と新しい加工が混ざらないように。終了コード 1、`migration_pending`）。

| 段階 | コマンド | 書くもの | raw_hit |
|---|---|---|---|
| 0. バックアップ | `scripts/backup_db.sh`（ホストで実行） | `data/backups/*.dump` | 残す |
| 1. 移行前の記録 | `migrate snapshot --name before` | `migration_snapshots`（項目のハッシュだけ） | 残す |
| 2. コピー | `migrate copy --apply` | `raw_products`・`legacy_migration` | 残す |
| 3. 照合 | `migrate verify-copy --apply` | 照合結果（ID・内容ハッシュ・価格在庫のハッシュ・取得日時） | 残す |
| 4. 加工状態の初期化 | `migrate baseline --apply` | `product_processing`（products は書き換えない） | 残す |
| 5. 要再加工だけ加工 | `process` → `group` | products（要再加工の商品だけ） | 残す |
| 6. 整合性の検証 | `migrate verify` | 検証の結果 | 残す |
| 7. 旧 raw_hit を空にする | `migrate clear-raw-hit`（確認）→ `--apply` | products.raw_hit | **ここだけ** |

`migrate status` で、段階ごとの件数・要再加工の項目・次にやることが出る。

```bash
scripts/backup_db.sh                                              # 0
docker compose run --rm app python -m collection migrate snapshot --name before   # 1
docker compose run --rm app python -m collection migrate copy                     # 2 件数の確認
docker compose run --rm app python -m collection migrate copy --apply
docker compose run --rm app python -m collection migrate verify-copy --apply      # 3
docker compose run --rm app python -m collection migrate baseline                 # 4 現行/要再加工の件数を確認
docker compose run --rm app python -m collection migrate baseline --apply
docker compose run --rm app python -m collection process                          # 5 要再加工の商品だけ
docker compose run --rm app python -m collection group
docker compose run --rm app python -m collection migrate verify                   # 6
docker compose run --rm app python -m collection review summary                   # 判断の候補（種類・理由・店舗）
scripts/backup_db.sh                                              # 7 の前にもう一度
docker compose run --rm app python -m collection migrate clear-raw-hit            # 7 件数の確認
docker compose run --rm app python -m collection migrate clear-raw-hit --apply
```

### 各段階で確かめていること
- **copy**: RAW にまだない商品だけを写す。RAW の `first_seen_at` / `fetched_at` / `last_seen_at` は旧データの
  `first_seen_at` / `fetched_at` のまま（**保持期限を延ばさない**）。新しい収集で RAW に既にある商品は上書きしない
  （`superseded`）。商品コードがない等で RAW にできない商品は `invalid`（raw_hit は空にしない）。
  1バッチの RAW と移行の記録は同じトランザクションで確定する。`--apply` は 24 時間以内のバックアップが必要
- **verify-copy**: 商品ID（店舗ID・商品コード）、`content_hash`、`market_hash`、取得日時を、元の raw_hit から
  計算し直して比べる。結果は raw_hit の md5 と RAW の `content_hash` と一緒に記録する
- **baseline**: 照合済みの商品を、今のルールで RAW から作り直し、保存済みの加工結果（products の商品 JSON と列）
  と比べる。同じなら **現行**（今のルールのバージョンで加工済み。process で加工し直さない）。違えば **要再加工**
  （`rules_version = legacy`。違う項目を `stale:<項目>` で記録）。products・グループ・判断の記録には触らない
- **process**: 要再加工の商品と、照合に通らなかった商品（RAW から通常どおり）だけを加工する。
  `group_id`・`group_decisions`・`brand_tags`・商品ID（お気に入りの「取得元:ID」）は変わらない
- **verify**: 移行前（before）と今を比べる。商品数・商品ID・RAW の件数と内容ハッシュ・取得日時・価格在庫・
  ブランド・カテゴリ・素材と実寸（抽出件数）・グループ（数と所属）・判断待ちの件数・代表的な検索
  （新着・価格順・まとめ表示・キーワード3つ・素材・セール・実寸）の結果。差分は **意図したもの**（照合済みの
  コピー、要再加工の商品の加工結果、期限切れの削除、新しい収集での再取得、それらと同じグループの変化）と
  **意図しないもの** に分け、意図しないものが1件でもあれば clear-raw-hit を拒否する
- **clear-raw-hit**: 次をすべて満たす商品の raw_hit だけを空にする。満たさない商品は残し、理由ごとに件数を出す
  - コピー済み・照合済み・加工状態の初期化済み
  - raw_hit の md5 が照合したときと同じ（照合の後に変わっていない）
  - RAW の `content_hash` が照合したときと同じ
  - 最新の `migrate verify` に意図しない差分がなく、その後に加工・まとめ・移行の書き込みがない
  - 24 時間以内のバックアップがある

### 保持期限
- 2026-12-11 から商品データは自動で削除しない（`RETENTION_DAYS=0`）。以下は `RETENTION_DAYS` を1以上にしたときの話
- RAW・加工状態の最終取得日時は旧データのまま。保持期限の起点は変わらない
- 旧 raw_hit は、移行の途中でも、取得から保持期限を過ぎたら通常の保持期限の削除（Web の定期削除・
  `maintenance --apply`）で空になる（新しい収集で products の行が新しくなっても、古い raw_hit は残さない）
- `migration_snapshots` は項目のハッシュだけ（価格・商品名などの値は持たない）。作成から7日で削除
- バックアップ（`data/backups/*.dump`）は API 由来のデータを含むので、作成から7日で削除

### 移行の失敗からの復旧
移行の段階はどれも「足す」だけで、clear-raw-hit まで旧データ（products の加工結果と raw_hit）を消さない。

1. **途中で止まった・エラーが出た**: 同じコマンドを再実行する（続きから進む）。`migrate status` で残りを確認
2. **新しい表をやり直したい（clear-raw-hit の前）**: 旧データはそのままなので、新しい表を空にして 1 からやり直せる
   ```sql
   -- docker compose exec db psql -U fashion fashion_search
   TRUNCATE raw_products, product_processing, product_overrides, legacy_migration, migration_snapshots;
   DELETE FROM collection_meta WHERE key LIKE 'migration:%' OR key = 'data:last_write';
   ```
   process で加工し直した要再加工の商品は products の内容が新しくなっている（バックアップから戻すなら 3）
3. **バックアップから戻す**（clear-raw-hit の後など）:
   ```bash
   docker compose stop app collector                                  # DB への接続を止める
   scripts/restore_db.sh data/backups/fashion_search-<日時>.dump fashion_search_restore
   docker compose exec db psql -U fashion -d postgres \
     -c "ALTER DATABASE fashion_search RENAME TO fashion_search_failed" \
     -c "ALTER DATABASE fashion_search_restore RENAME TO fashion_search"
   docker compose up -d app
   docker compose run --rm app python -m collection maintenance --apply  # 期限切れを消す
   ```
   戻せたことを確かめたら `fashion_search_failed` を消す（`dropdb`。消す前にユーザーに確認）。
   復元の手順は `scripts/verify_backup_restore.sh`（架空のデータだけの使い捨て DB）で確かめてある。
   **古いバックアップを戻すと期限切れのデータも戻る** ので、戻したらすぐ `maintenance --apply` を実行する

## 新しい店舗の受け入れテスト（1店舗）

1. `config/shops.yaml` に店舗を追加（`yahoo_seller_id`）
2. `python -m collection plan --shop <ID>` で条件を確認（API なし）
3. `python -m collection collect --shop <ID>`（初回の収集。`requests`・`uncollected` を確認）
4. `status` で `raw_products` を確認
5. `process` で機械加工（`published`・`unpublished`・`units` を確認）
6. `review list --type extraction|category|grouping` で判断待ちを確認
7. `review apply` で判断を反映
8. 画面（`/shops/<ID>`）で商品を確認
9. 同じ店舗をもう一度（`ingest-raw` または `collect --force`。実APIを短時間に繰り返さない）→
   `process` が `processed: 0` になることを確認
10. 価格・説明の変更は、テスト（`tests/test_collection.py`）と同じく RAW を書き換えて `process` で確認
