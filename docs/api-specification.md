# Yahoo!ショッピング 商品検索API v3 仕様メモ

- 確認日: 2026-12-10
- 一次情報: https://developer.yahoo.co.jp/webapi/shopping/v3/itemsearch.html （ページ上の最終更新 2026-07-31）
- 共通エラー: https://developer.yahoo.co.jp/appendix/errors.html
- ショッピングAPI概要: https://developer.yahoo.co.jp/webapi/shopping/
- FAQ: https://developer.yahoo.co.jp/webapi/shopping/faq.html

第三者ブログは参照していない。ここに書いた内容は上記の公式ページと、実際のAPIレスポンス（`docs/api-investigation.md`）に基づく。

## エンドポイント・認証

| 項目 | 内容 |
|---|---|
| URL | `https://shopping.yahooapis.jp/ShoppingWebService/V3/itemSearch` |
| メソッド | GET（クエリ文字列） |
| 形式 | JSON のみ |
| 認証 | クエリパラメータ `appid` に Client ID（アプリケーションID）を指定 |
| Yahoo! ID連携 | 不要（商品検索の場合） |

`appid` はURLに含まれるため、本実装ではリクエストURLをログや例外に出さない（`app/providers/yahoo.py` 冒頭のコメントを参照）。

## 主なリクエストパラメータ

| パラメータ | 型 | 内容 | 本アプリでの扱い |
|---|---|---|---|
| `query` | string | キーワード（UTF-8） | `SearchQuery.keyword` |
| `jan_code` | string | JANコード | 未使用 |
| `brand_id` | int（カンマ区切りでOR） | ブランドID | `SearchQuery.brand_ids` |
| `genre_category_id` | int（カンマ区切りでOR） | カテゴリID | `SearchQuery.category_ids` |
| `seller_id` | string | ストアID | `SearchQuery.shop_id` |
| `condition` | `new` / `used` | 新品・中古 | `SearchQuery.condition` |
| `in_stock` | bool | `true`=在庫ありのみ、`false`=在庫なしのみ | `SearchQuery.in_stock` |
| `price_from` / `price_to` | int | 価格の範囲（両端を含む） | 対応 |
| `sort` | string | `-score`（既定）, `+price`, `-price`, `-review_count` | 対応 |
| `results` | int | 取得件数（既定20、上限はページ上に記載なし。`results=50` が正常に動くことは実測で確認） | 対応 |
| `start` | int | 開始位置（既定1）。**`start + results` は1,000が上限** | 超える場合はクライアント側で `ValueError` |
| `image_size` | int | 76/106/132/146/300/600。`exImage` のサイズ | 未使用 |
| `shipping`, `payment`, `is_discounted`, `preorder`, `delivery_*`, `sale_*`, `user_rank`, `affiliate_*`, `is_cross_border_agency` | — | 送料・決済・セール・配送・アフィリエイトなど | 未使用 |

**素材・カラー・サイズ・実寸・サイズ別在庫を指定するパラメータは存在しない。**

## レスポンス構造（主要項目）

```
totalResultsAvailable, totalResultsReturned, firstResultsPosition(※), request.query
hits[]:
  index, name, description, headLine, url, code, condition, imageId, inStock, janCode,
  releaseDate, price, premiumPrice, priceLabel{...}, point{...}, shipping{code,name},
  image{small,medium}, exImage{url,width,height}, review{rate,count,url}, affiliateRate,
  genreCategory{id,name,depth}, parentGenreCategories[], brand{id,name}, parentBrands[],
  seller{sellerId,name,url,isBestSeller,review{rate,count},imageId}, delivery{area,deadLine,day}
```

※ 仕様表では `firstResultsPosition`、サンプルでは `firstResultPosition` と表記が揺れている。実装では両方を受け付ける。

**サイズ・カラーのバリエーション（SKU）や、SKUごとの在庫を表す項目は存在しない。** 在庫は商品単位の `inStock`（bool）だけ。

## 利用制限

| 制限 | 根拠 |
|---|---|
| 1クエリ/秒（短時間に同じURLへ大量にアクセスすると、一定時間使えなくなることがある） | v3仕様ページ・ショッピング概要 |
| 1日50,000リクエスト / Client ID（超えると403 "Your Request was Forbidden"） | FAQ |
| 短時間に大量のリクエストがあると制限されることがあり、その場合 HTTP 500 が返る（条件は非公開） | FAQ |
| 429 Too Many Requests（一時的な制限時） | v3仕様ページ |
| **実測**: 1.5秒間隔でも、同一URLを約20秒後に再送したところ 429 になり、数分後に送った別のURLも 429 だった（約15分後には解除）。本文にメッセージなし、`Retry-After` なし | `api-investigation.md` 2章 |

本実装のリクエスト間隔は3秒・直列のみ。3秒未満には設定できない（2026-12-10 に1.5秒で 429 が4回出たため、1.5秒から延ばした）。

## エラー

| ステータス | 意味（公式） | 本実装の挙動 |
|---|---|---|
| 400 | パラメータ不正 | `BadRequestError`、再試行しない |
| 401 | 許可されていないアクセス | `AuthenticationError`、すぐに停止 |
| 403 | 権限なし・利用上限超過・Client ID削除 | `AuthenticationError`、すぐに停止 |
| 404 | リソースなし | `ProviderError` |
| 429 | 一時的な制限 | 30秒・60秒…（上限120秒。`Retry-After` の方が長ければそちら）待ってから、最大 `YAHOO_MAX_RETRIES` 回再試行 |
| 500 / 502 / 503 / 504 | 内部エラー（レート制限の場合もある） | 指数バックオフ（2s, 4s, …、上限30s）で限定的に再試行 |
| タイムアウト・接続エラー | — | 同上 |

エラー本文の形式: `{"Error": {"Message": "..."}}`。メッセージは200文字に切り詰め、Client ID を伏せ字にしてから例外に入れる。

## 関連API（今回は使わない）

| API | 理由 |
|---|---|
| SHPブランドコード検索API（`getShopBrandList`） | `seller_id` が必須で、Yahoo! ID連携（Bearerトークン）が必要な出店者向けAPI。今回の前提（ID連携なし）では使えない |
| （使用中）カテゴリID取得（v1 `json/categorySearch`） | 2026-12-10 にカテゴリ絞り込みのため採用した。`category_id` を指定すると、そのカテゴリと直下の子カテゴリが返る。JSON は `{"ResultSet": {"0": {"Result": {"Categories": {"Current", "Children": {"0": .., "_container": "Child"}}}}}}` のように、配列ではなく数字キーのオブジェクトで返る。メンズファッション=2495、レディースファッション=2494（ファッション=13457 の子） |
| genre_category_id の親子関係 | 2026-12-10 実APIで確認: 親カテゴリID（メンズボトムス、パンツ=36624）を指定すると、子カテゴリ（ジーンズ、ワーク、カーゴ等）の商品も返る。仕様書には記載なし |
| 旧 v1 itemSearch | v3 が推奨されているため |

### 商品コード検索（商品詳細, v1 `json/itemLookup`）— 2026-12-10 に1件だけ試した（未採用）

- 一次情報: https://developer.yahoo.co.jp/webapi/shopping/shopping/v1/itemlookup.html （確認日 2026-12-10、変更履歴の最新 2026-02-06）
- URL: `https://shopping.yahooapis.jp/ShoppingWebService/V1/json/itemLookup`（GET。`appid` 必須。`callback` なしで JSON が返る: `application/json`）
- `itemcode`: 「ストアID_ストア商品コード」。v3 itemSearch の `code` をそのまま使う
- `responsegroup`: small（既定）/ medium / large。large で `Caption`（商品説明）・`Abstract`・`SpAdditional`・`Additional1〜3`・`Inventories` などが返る
- 利用制限: 1クエリ/秒（ページの記載）。後継（v2/v3）の記載はない
- 実測（5minutes の商品1件）: itemSearch v3 の `description` は約70文字でサイズ表がなかったが、itemLookup の
  `Caption`（約1,400文字）と `SpAdditional` にはサイズ表（ウエスト・股下・股上・渡り幅・裾幅）があった。
  `Inventories` にはサイズ別の `SubCode`・オプション（サイズ名）・`Availability`・`Quantity` が入っていた（サイズ別在庫）
- JSON は v1 categorySearch と同じく、配列ではなく数字キーのオブジェクト（`{"0": {...}, "_container": "..."}`）
- 複数指定（2026-12-10 実測。仕様書には記載なし）: `itemcode` をカンマ区切りにすると 0件。
  `itemcode=a&itemcode=b` のようにパラメータを繰り返すと、まとめて返る。50件指定しても返るのは **20件まで**
  （`totalResultsReturned: 20`。large で約275KB・1.5秒）。20件とも Caption（サイズ表あり）と Inventories が入っていた


## セール情報（priceLabel 等）

- 確認日: 2026-12-10
- URL: https://developer.yahoo.co.jp/webapi/shopping/v3/itemsearch.html （変更履歴の最新: 2026年7月31日「レスポンスフィールドの説明を追記しました」）

| フィールド | 仕様の説明（原文） | このアプリでの扱い |
|---|---|---|
| hits/price | 価格 | 表示価格 |
| hits/priceLabel/taxable | 税込み価格かどうか | 保存のみ |
| hits/priceLabel/defaultPrice | 通常価格 | `SaleInfo.regular_price` |
| hits/priceLabel/discountedPrice | セール価格 | `SaleInfo.sale_price`。通常価格より安ければ kind=`sale` |
| hits/priceLabel/fixedPrice | 定価（メーカー小売希望価格） | `SaleInfo.list_price`。price がこれより安ければ kind=`below_list` |
| hits/priceLabel/periodStart / periodEnd | セール期間開始／終了日時（タイムスタンプ） | `SaleInfo.period_start/end`。終了後は「セール」の絞り込み・表示から外す |
| hits/premiumPrice ほか premium* | プレミアム会員価格・割引率・割引種別 | 使わない（会員向け価格のため） |
| リクエスト is_discounted | セール対象商品に絞り込み | 未使用（収集で使う場合は要検討） |

- 割引率で並べ替えるソートは API にない（sort は おすすめ・価格・レビュー数のみ）。並べ替えは保存済みデータで行う。
- 商品名の「SALE」「%OFF」表記は店の記載で、価格の根拠がない。kind=`label_only` とし、割引率は作らない。
- `premiumPriceStatus` はレスポンス例にのみあり、フィールド表に説明がない。

## 収集基盤での使い方（2026-12-10 リファクタリング）

- 確認日: 2026-12-10。一次情報: https://developer.yahoo.co.jp/webapi/shopping/v3/itemsearch.html
- 条件: `seller_id` ＋ `genre_category_id`（対象カテゴリのカンマ区切り OR）＋ `condition=new` ＋ `in_stock=true`
  （2026-12-11 ユーザー判断で変更。以前は在庫を指定せず在庫なしも取っていた。売り切れは画面に出さず、
  リクエストも減る: s-musee は保存済み 35,489件のうち 24,551件が売り切れだった。`in_stock` の仕様は
  上の表のとおり（2026-12-10 確認。実 API での動作は次の収集で確かめる）。一覧に出なくなった商品の扱いは `collection/README.md` の「在庫切れの更新」）
- `results`: 50（既存の収集で実績あり）。仕様ページに上限の記載がないため、100 などは
  `python -m collection probe-page-size` で指定値・返却件数・エラーを確かめ、正常だった値だけを
  `config/collection.yaml` の `verified_page_sizes` に足す（未確認の値は設定できない）
- `start + results <= 1000`（仕様）。1条件で取れるのは 999 件まで。超えたら条件を分ける（`collection/README.md`）
- `price_from` / `price_to` は両端を含む（仕様）。価格帯の分割は `[a, m]` と `[m+1, b]` にして重複・欠落を防ぐ
- 親カテゴリIDの指定で子カテゴリの商品も返る（2026-12-10 実APIで確認。仕様書には記載なし）。
  子カテゴリの合計が親の件数より少ない場合、その差は「子カテゴリに属さない商品」として未収集範囲に報告する
- `hits.code`: 加工せず `raw_products.external_product_code` に保存する。2026-12-10 時点の保存データ
  27,042件では、`code` は「<店舗ID>_<商品コード>」の形で、すべて異なっていた（仕様書に一意性の記載はない）。
  一意制約は (provider, 店舗ID, code)。商品ID（`source_product_id`）は従来どおり「<店舗ID>_<code>」

## カラーミーショップの店舗ページ（2026-12-10 確認）

API ではなく、公開されているページを読む（扱いは `docs/terms-of-use.md` の「カラーミーショップの店舗」）。
確認日: 2026-12-10。SUNDAYS BEST・TROUPE・thread.・wax clothing・Fresno ほか16店舗のページで確認。

| ページ | 内容 |
|---|---|
| `/sitemap.xml` | 全商品の `?pid=`（pid の昇順＝登録が古い順）。更新日時はない。新着は少し遅れて載る |
| `/?mode=rss`・`/?mode=atom` | 新着15件。商品名・URL・説明文・サムネイル（価格はない） |
| `/?mode=cate&cbid=<大>&csid=0&sort=n&page=N` | カテゴリ一覧。1ページ100件まで。pid・商品名・価格と「SOLD OUT」の表示 |
| `/?pid=<pid>`（商品ページ） | `var Colorme = {...};` の JSON（下記）と、説明文・画像（HTML） |

- 埋め込み JSON（`Colorme.product`）: `id`・`name`・`model_number`・`sales_price_including_tax`（税込）・
  `stock_num`・`variants[]`（`option1_value`・`option2_value`・`stock_num`）・`category.id_big`。
  `Colorme.inventory_control` は `option`（オプション別の在庫）/ `product`（商品単位）。ブランドの項目はない。
- 説明文の枠はテンプレートで名前が違う: `product_exp`・`product__explain`・`p-product-explain__body`・
  `product-order-exp` など。在庫切れの印も違う: `prd-lst-soldout`・`product-list__soldout`・`<a class="soldout">`。
- 文字コードは EUC-JP の店が多い。
- sitemap に商品がない店がある（INS ONLINE STORE・Auggie・VIOLA STELLA・C.E.L.STORE・FLAGS。原因は未確認）。
  カテゴリ一覧を使うので、その店でも取れる見込み（未検証）。

## Shopify の店舗の products.json（2026-12-11 確認）

API キーなしで公開されている店の JSON を読む（扱いは `docs/terms-of-use.md` の「Shopify の店舗」）。
確認日: 2026-12-11。MAIDEN（store-maiden.com）で `shopify-probe` を1回（robots.txt と1ページ目の2リクエスト）。

- 公式の文書: Ajax API https://shopify.dev/docs/api/ajax ・商品 https://shopify.dev/docs/api/ajax/reference/product
  （確認日 2026-12-11。更新日の表示なし）。文書にあるのは1商品の `/{locale}/products/{handle}.js` だけで、
  **店全体の `/products.json?limit=&page=` は公式の文書にない**（どの店でも動く公開の JSON だが、仕様は保証されない）。
  Ajax API は「認証なし」「決まったレート制限はないが、Shopify の乱用防止の対象」と書かれている。
- `/products.json?limit=250&page=N`: `{"products": [...]}`。1ページ250件まで。空の配列で終わり。
  在庫切れの商品も載る（非公開の商品は載らない）。
- 商品: `id`・`title`・`handle`（URL は `/products/<handle>`）・`body_html`・`vendor`・`product_type`・
  `tags`（配列。古い形は「, 」区切りの文字列）・`published_at`・`created_at`・`updated_at`・`options[].name`・
  `images[].src`（`position` 順）・`variants[]`。
- variant: `id`・`option1`〜`option3`・`price`・`compare_at_price`（文字列の「60500.00」。円）・`available`（真偽）。
  在庫数は出ない。1つの商品で variants は250件まで（公式文書）。税込かどうかは店の設定で、JSON からは分からない。
- MAIDEN での実際: vendor はブランド名（ほかに区分名「USED&VINTAGE」、委託の注記つき「PH.D.(常設委託)」）。
  `product_type` はシーズン（26AW など）。カテゴリ・性別は tags（「アウター」「トップス」「MENS」「WOMENS」）。
  options は「サイズ」「カラー」。
- robots.txt の既定（https://help.shopify.com/en/manual/promoting-marketing/seo/editing-robots-txt 、
  確認日 2026-12-11）: `/admin`・`/cart`・`/checkout`・`/account` などを禁止し、`/collections/*sort_by*` のような
  ワイルドカードを使う。店ごとに Crawl-delay や特定のクローラーの禁止を足せる。
  標準の `urllib.robotparser` はワイルドカードを解釈しないので、`collection/shopify/fetcher.py` の `Robots` で判定する。
- 2026-12-10 に MAIDEN の products.json へ1回アクセスしたとき 429 が返った（2026-12-11 の下調べでは 200）。

### ボットの名乗り（Web Bot Auth）と回数制限（2026-12-11 確認）

- 公式: https://shopify.dev/changelog/bots-and-agents-should-identify-themselves-via-web-bot-auth ・
  https://help.shopify.com/en/manual/promoting-marketing/seo/crawling-your-store （確認日 2026-12-11）
- 署名も名乗りもないボットは最も厳しく制限される。Web Bot Auth（HTTP Message Signatures）で署名すると、
  より緩い制限の対象になりうる。さらに緩い制限が必要な運用者向けに申請フォームがある。
- Cloudflare のプログラムへの登録は不要（Cloudflare の案内は背景と署名の例として紹介されているだけ）。
- 署名には鍵の作成と、公開鍵を自分の管理する公開 URL に置くことが必要。
- 開発者フォーラムには「署名しても登録が有効になるまで 429 が続いた」という報告が複数ある（利用者の体験談で、公式の説明ではない）。
  例: https://community.shopify.dev/t/third-party-web-bot-auth-request-still-receives-429-across-shopify-storefronts/38215
- **本プロジェクトの扱い（2026-12-11 ユーザー判断）**: 個人の利用規模なので署名はしない。User-Agent で名乗り、
  同じ店へ1秒以上（今の設定は3秒）あけ、429 は Retry-After を待つか止める（今の実装のまま）。全件の収集で 429 が繰り返し出たら考え直す。
