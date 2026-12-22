# collection/AGENTS.md — 収集・加工の担当者向け（これだけ読めばよい）

## 守ること
- 収集の前に `docs/local/collection-policy.md`（Git 管理外）を読む。ない環境では収集しない。
- 認証情報（`YAHOO_CLIENT_ID` 等）を表示・記録しない。`cat .env` もしない。
- API は直列・最低3秒間隔（コードが強制する）。並列にしない。大量の収集・定期実行の登録はユーザーの許可を得てから
  （2026-12-20 ユーザー判断で collect-all を毎日1回。下の「定期実行」）。
- 401/403 が出たら（終了コード 4）再実行しない。Client ID・利用上限をユーザーに確認する。
- 429・5xx で止まったら（終了コード 2）、15分以上あけて `resume`。
- 取れない情報は推測しない（unknown のまま）。サイズ別の在庫を推測しない。
- 削除（`maintenance --apply --remove-unpublished`）は、件数と例をユーザーに見せて承認を得てから。
- 保持（RAW・加工済みは自動で削除しない＝2026-12-11 ユーザー判断、判断記録180日）を変えるときはユーザーに確認する。
- API の商品データを外部（クラウドの LLM を含む）に渡す範囲は `config/collection.yaml` の
  `review.share_input_types` だけ。広げるときはユーザーに確認する。

## いつもの流れ（Web の CSS・JS・画面のコードは読まなくてよい）
```bash
docker compose run --rm app python -m collection status   # 状況（JSON）
docker compose run --rm app python -m collection plan     # API を呼ばずに計画（時期・推定リクエスト数）
docker compose run --rm app python -m collection run      # 収集 → 機械加工 → 重複まとめ（Yahoo! だけ）
docker compose run --rm app python -m collection collect-all  # Yahoo!・カラーミー・商品詳細を順に → 最後に1回だけ加工・重複まとめ・店の警告
```
- `collect-all` の既定は Shopify を含まない（全件の収集は許可を得てから）。入れるときは `--sources yahoo,colorme,shopify,details`。
  Yahoo! が 429・認証エラーで止まったら商品詳細は取らない。終了コードは止まった取得元のうちいちばん重いもの（4 > 2 > 5）
出力は短い JSON。商品の中身は出ない。リポジトリ全体・DB 全体・API の生レスポンスを読む必要はない。
- 一覧は在庫ありだけを取る（`in_stock_only`、2026-12-11 ユーザー判断）。完了した店で一覧に出なかった商品は
  在庫切れになる（`stock_out`）。`stock_out_skipped` の `too_many` は一覧の異常の疑い → 件数と例を確かめる
- ブランド（2026-12-13 ユーザー判断）: Yahoo! の全店で、マスタにない登録ブランドをブランドマスタ
  （DB の `brands`、origin = auto・source = yahoo）に自動で足して表示する（加工の前。同じ店で2件以上ある名前だけ）。足さない店は
  `shops.yaml` に `add_brands: false`。「ブランド登録なし」・一般語（`NOT_BRANDS`）は足さない

## カラーミーショップの店舗（`collection/colorme/`。Yahoo! の収集とは別）
```bash
docker compose run --rm app python -m collection shop-probe --url https://xxx/   # カラーミーか Shopify かを見分けて下調べ・設定の1行の案（DB なし）
docker compose run --rm app python -m collection colorme-probe --url https://xxx/ --pages 3  # 店を足す前の下調べ（DB なし）
docker compose run --rm app python -m collection colorme --dry-run --shop cm-troupe  # 一覧だけ見て件数
docker compose run --rm app python -m collection colorme --shop cm-troupe cm-fresno   # 取得 → 加工 → 重複まとめ
```
- 店を足すとき: まず `shop-probe`（または `colorme-probe`）で一覧の取り方・在庫切れの印・説明文の枠・ブランドの読み方の候補を見る
  （手順は `.claude/skills/add-colorme-shop/SKILL.md`）
- 店舗: `config/colorme_shops.yaml`（`enabled: false` で止める。RADICAL は AI 系クローラーを拒否しているので取らない）
- 流れ: robots.txt → トップの大カテゴリ → カテゴリ一覧（`sort=n`。在庫切れの表示を読む）＋ RSS →
  在庫ありの商品ページだけを新しい順に → RAW（`provider = colorme`）。カテゴリのリンクがない店は sitemap.xml
- 掲載終了: 保存済みで在庫ありなのに一覧・sitemap・RSS のどれにもない商品は、商品ページを確かめる
  （`unlisted`）。404・410 なら在庫切れ（`gone`、raw_json._stock_update.reason = page_not_found）。
  一覧が上限のページまで続いた・一覧を取れなかった店（`truncated`）では確かめない（推測で消さない）
- 頻度（2026-12-10 ユーザー判断）: 同じ店舗へは1秒以上、店舗ごとに並列（`max_parallel`）。robots.txt に従い、
  `?mode=srh` は使わない。扱いの根拠は `docs/terms-of-use.md`、ページの作りは `docs/api-specification.md`
- 取った商品ページの HTML は `data/raw/colorme/<店舗ID>/<pid>.html.gz` に残す（最新の1つ。Git 管理外。
  読み取りを直したとき、取り直さずに確かめるため）。取った商品ページの記録は `colorme_pages`（商品データと同じく自動では削除しない）。オプション別の在庫は RAW（商品ページの JSON）から加工で読む
- 定価（2026-12-19）: 埋め込み JSON には売値しかないので、ページの定価の表示（`class="teika"`・`id="teika"`・
  `<th>定価</th>`）を読み、売値より高ければ「定価より安い」セールにする（`collection/colorme/parser.py` の `list_price`）。
  書き方の違う店を足したら、そこに書き方を足して `colorme --reread-prices` で読み直す（保存した HTML だけ。ネットワークなし）
- ブランド: 店ごとの読み方（`brand_from`）で読み、マスタになければ `brands`（origin = auto）に自動で追加して表示する
  （2026-12-10 ユーザー判断）。ブランドでない名前が入ったら、その店の `brand_ignore` に足して
  不要ブランド（理由 not_brand）にする（`brands` の行を消すのはユーザーに確認してから）

## Shopify の店舗（`collection/shopify/`。カラーミーと同じ作り）
```bash
docker compose run --rm app python -m collection shopify-probe --url https://xxx/  # 店を足す前の下調べ（DB なし・2リクエスト）
docker compose run --rm app python -m collection shopify --dry-run --shop sp-maiden   # 一覧だけ見て件数（DB に書かない）
docker compose run --rm app python -m collection shopify --shop sp-maiden --limit 20  # 少しだけ取る → 加工 → 重複まとめ
```
- 店を足すとき: `shop-probe` → `.claude/skills/add-shopify-shop/SKILL.md` の手順。
- 店ごとの `exclude_tags`: その tags が付いた商品は取らない（COVERCHORD の器・雑貨「HOME」など）。保存済みなら在庫切れにする
- 店舗: `config/shopify_shops.yaml`。取るのは公開の `/products.json?limit=250&page=N` だけ（HTML は読まない）。
  空のページで終わり。robots.txt（ワイルドカード・Crawl-delay・ClaudeBot 向けの規則）に従う
- 頻度: 同じ店へ1秒以上（今の設定は3秒。MAIDEN で 429 が続いたため）、店舗ごとに並列（`max_parallel`）。429 は Retry-After（なければ3分）待って続け、
  続いたらその店を止める（終了コード 2。15分以上あけて再実行）。401/403 は終了コード 4（再実行しない）
- 在庫: variants[].available（どれか1つ true で在庫あり。個数は分からない）。
  まだ保存していない在庫切れの商品は保存しない。一覧を最後まで取れた店で、一覧に出なくなった在庫ありの商品は
  在庫切れ（`unlisted`、raw_json._stock_update.reason = not_listed）。`--limit`・エラーで一覧が途中（`truncated`）なら何もしない
- ブランド: `vendor`。マスタになければ `brands`（origin = auto、source = shopify）に自動で追加。ブランドでない vendor
  （店名・「USED&VINTAGE」）は店の `brand_ignore` に。`used_vendors` の商品は中古
- カテゴリ: tags・product_type のうち服の種類の名前（「アウター」「コート」）。性別は MENS / WOMENS のタグ
- 新着: published_at（なければ created_at）。取った JSON は `data/raw/shopify/<店舗ID>/products.json.gz`（最新の1つ）
- Shopify の利用規約 1.9（自動アクセスの禁止）の扱いは未決定（`docs/terms-of-use.md`）。全件の収集・定期実行はユーザーの許可を得てから

## 商品詳細（実寸が取れなかった商品だけ。商品コード検索 API itemLookup）
```bash
docker compose run --rm app python -m collection details --dry-run   # API を呼ばずに対象件数
docker compose run --rm app python -m collection details             # 取得 → 変わった商品だけ加工し直す
```
- 対象: 掲載中で実寸が取れていない、`details.categories`（今の設定は outer・tops・pants・onepiece。書かなければ pants）の商品。取って
  一度取った詳細は取り直さない（`details.refetch_days: 0`。2026-12-11 ユーザー判断）。20件で1リクエスト・最低3秒間隔・直列。
- 保存先: `item_details`（説明文 Caption・SpAdditional・Additional1〜3、Hit。サイズ別在庫の Inventories も Hit の中）。
  RAW と同じく自動では消さない。
- 加工では、説明文に詳細の文章を足して実寸・素材を読む。読めなかったものは `review list --type extraction`
  に出る（実寸 measurements は 2026-12-10 のユーザー判断で本文を渡す）。
- 終了コード は collect と同じ（2 は 15分以上あけて再実行、4 は再実行しない）。
- 定期実行: `scheduler` の collect-all に含まれる（下の「定期実行」）。

## 定期実行（2026-12-20 ユーザー判断で始めた。それまでは依頼されたときだけ回していた）
```bash
docker compose --profile scheduler up -d scheduler     # 始める（毎日 日本時間 4時。起動した直後には回さない）
docker compose --profile scheduler stop scheduler      # 止める
tail -n 50 data/logs/collect-all.log                    # 結果（collect-all の JSON と終了コード）
```
- 回すのは `collect-all`（Yahoo! の時期の来た店・カラーミー・商品詳細 → 加工 → 重複まとめ）。Shopify は入れない
  （全件・定期の収集はユーザーの許可を得てから）。Shopify は依頼されたときに `shopify` で回す。
- 終了コード 4（401/403）が出たら、次の回からは回さずに待つ。Client ID を確かめてから `restart` する。
- ほかの収集と同じロックを使うので、手で回しているときに重なっても片方は終了コード 3 で止まる。
  定期実行のほうは30分おきに3回までやり直し、それでも重なるなら次の日に回る。
- ログを読んで、`next`・`shop_warnings`（止まった店・取り直しが古い店）・`review_pending` を見る。

## LLM の判断（機械で決められなかった項目だけ）
```bash
python -m collection review status
python -m collection review summary                     # 種類・理由・店舗ごとの件数
python -m collection review list --type grouping --limit 20
python -m collection review apply decisions.json        # --by user は人の判断。受け付けたら重複まとめも作り直す（--no-group で止める）
python -m collection reindex                            # 検索用の列・行を products.product から書き直す（列を足したとき）
```
- 検索用の列の作り方（`app/storage/search_index.py`・`app/variants.py` の `color_stock_known` など）を
  変えたときの既存商品への反映: DBのダンプ → `python -m collection reindex`（加工はしない。5万件で約30秒）
  → `docker compose restart app`。加工ルール（RULE_FILES）も変えたときは reindex の代わりに
  `python -m collection process` → `python -m collection group`（process が検索用の列も書き直す）。
  検索の判定・カードのパレット（`app/palette.py`）は検索時に計算するので、app の再起動だけで反映される。
- 色違い（色の語だけが違う商品名・同じブランド・同じ価格）は `app/grouping.py` が自動でまとめる。
  価格だけが違う色違い（価格の比 0.6 以上）も自動でまとめる（2026-12-11 ユーザー決定。1ページで価格を並べる）。
  同じ店・同じ型番で名前の違いが色だけの出品（辞書にない色名1語まで）も自動でまとめる。袖丈・柄・W's の違いは結ばない。
  同じ店・同じブランド・同じ商品名（英数字8文字以上）・同じ価格で、色の系統が1つずつ全部違う出品もまとめる（商品名に色がなく、色はバリエーションにだけある店）。店のカテゴリ名がブランドになった「SELECT」は使わない。
- `list` の `output_format` の形で JSON の配列を作る。`id` と `input_hash` はそのまま写す。
- 実寸・素材は `evidence` に入力の原文をそのまま入れる（値の数字を含むこと。ないと受け付けない）。
- 実寸を扱わない商品（`measurements_status=not_applicable`。判断待ちにも出さない）: 主カテゴリが
  バッグ・靴・帽子・小物の商品と、主カテゴリが other（その他）で実寸が読めなかった商品
  （2026-12-11 ユーザー判断。other でも読めた実寸は残す。`app/normalize.py` の `apply_measure_scope`）。
- 迷うものは書かない（保留）。同じパターンが何十件も続くなら、判断を積むより機械のルール
  （`app/extraction.py`・`app/grouping.py`・`collection/processors/shops/`）を直す。

## Google スプレッドシートへの書き出し（2026-12-13 ユーザー依頼）
- 店・ブランドを足した作業（店の追加、`add_brands` の店・カラーミー・Shopify の収集）の最後に、増えた分を
  スプレッドシートに書き足す。URL は `.env` の `GOOGLE_SHEETS_URL`（`grep '^GOOGLE_SHEETS_URL=' .env` で読む。
  `.env` のほかの行は表示しない）。書き込みは Claude の Google Sheets の連携で行う。
- 書くのは店とブランドの一覧だけ（商品ごとの価格・商品名などの商品データは書かない）。シートの書き方に合わせて、末尾に足す:
  - 「ショップ一覧」: ショップ名・Yahoo!店舗ID・API確認状況（確認済み／未確認、カラーミー・Shopify は「〇〇（Yahoo!対象外）」）・
    特徴（shops.yaml の focus）・確認記録・Yahoo!ショップURL・メモ
    （focus は画面のショップ紹介に出るので、店の特徴だけを書く。足した日などの作業メモは `added:` に書く。2026-12-18）
  - 「ブランド一覧」の列（2026-12-13 時点）: A ブランド名・B 要/不要・C 正しいブランド名か・D タグ・E カテゴリ・
    F Yahoo!ブランドID・G ID確認状況・H 優先度・I 別名・J 特徴・K 確認記録・L API調査メモ・M 取り扱っている店・N 商品数。
    B と C は人が書く列。人が登録したブランド（`brands` の origin = manual）の行と、自動で足したブランド（origin = auto）の行がある。自動の行は
    ブランド名・（空）×5・「自動追加」・（空）・別名（名前と同じなら空）・（空）・「<日付> <取得元>から自動追加」・（空）・取り扱っている店（4店まで＋「ほかN店」）・「商品 N点」
  - 書いたら「Research_Log」に1行（日付・対象・結果・備考）
- シートにある名前とは足さない（名前で突き合わせる）。ブランドでない名前（「Used Books」などの商品区分）と、
  不要ブランド（`brands.unwanted`）は足さない。先頭が `'` `+` `=` の名前は `'` を付けて文字として書く
- 既存の行は書き換えない（人が書いた列がある）。例外は人が B・C 列に書いた指示に従うとき（下）

### シートの B・C 列の指示を反映する（2026-12-13 ユーザー依頼）
- C 列（正しいブランド名か）に書かれた候補は、商品の実物（ブランド欄・商品名）と公式表記を見て確認し、
  正しい名前への改名・別名の追加・同じブランドの行のまとめ（`python -m collection brands set 名前 --aliases ...`）を行う。
  結果は C 列に「対応: …」と書き、A 列の名前も直す。判断できないものは C 列に「要確認: …」と書いてユーザーに聞く。
- B 列が「不要」のブランドと、ブランドでない名前（商品区分・店名など）は不要ブランドにする（デバッグ画面
  `/debug/brands`、理由 `unneeded` / `not_brand`）。シートの「非表示ブランド」タブにも同じ行を足す。不要ブランドは
  マスタの読み込み（`app/brand_master.load_brands`）で除かれ、`publish` で `hidden_brand` として検索に出ない。
  自動追加（`add_brands`）でも足さない。消すのではなく印なので、戻すときは画面で解除する。
  不要ブランドは収集の対象外: Yahoo!・Shopify は保存しない（Yahoo! の除外理由 `brand_unwanted`）、カラーミーは
  保存済みの商品を取り直さない。ブランド欄が空の商品は商品名のブランド名（単語の区切りつき）で外す

### ブランドマスタ（2026-12-19 ユーザー判断: DB の `brands` に一本化）
- 人の登録（origin = manual。以前の `config/brands.yaml`）・自動追加（auto。以前の `brand_additions`）・
  不要の印だけの名前（name_only）を1つの表に持つ。不要は `unwanted` 列（以前の `unwanted_brands`・`config/hidden_brands.yaml`）
- 載っていない商品の商品名から拾ったブランドの候補: `python -m collection brands candidates`（名前・読み・件数・店。
  例の商品名はデバッグ画面 `/debug/brand-candidates` で見て、そこから足せる）。足したら `process` → `group`
- 足す・直す: `python -m collection brands set 名前 [--aliases A,B] [--group タグ] [--priority top|pick|normal]
  [--yahoo-id N] [--gender men|women|unisex] [--feature 文] [--note 文]`。探す: `brands list --q 語`。
  Yahoo! のブランドIDは API のレスポンスで確かめたものだけ（推測しない）。分類の名前は `config/brand_groups.yaml`
- 変更は `brand_changes` に前後の値が残り、`data/brand_snapshots/`（latest と日付ごと30個。Git 管理外）に YAML で書き出す。
  DB が壊れたときはバックアップ（`data/backups/`）かこの控えから戻す
- テストは DB ではなく `tests/fixtures/brand_master/`（一本化した日の写し。固定）を読む
- 名前・別名・ブランドIDを変えたら `process` → `group` をやり直す（ルールの版が変わるため。不要の登録・解除は版を変えない）。

## 設定
- 店舗: `config/shops.yaml`（`enabled`。`false` にすると収集を止め、保存済みの商品も載せない＝`shop_disabled`。生データは消さない。2026-12-22 に インポートセレクトmusee を外した、`collection: {strategy, interval_hours, brand_policy, include_brands, exclude_brands, request_brands}`）
- 収集全体: `config/collection.yaml`（取得件数・対象カテゴリ・掲載範囲・LLM に渡す範囲）
- 店舗を足したら `plan` で確認してから `collect --shop <ID>`。
