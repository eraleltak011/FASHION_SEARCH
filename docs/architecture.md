# アーキテクチャ

## 構成

```
compose.yaml ── app（python:3.12-slim、非root uid 10001）
             │   ├─ FastAPI（/ /search /brands /shops /products /sale /favorites の画面, /api/search, /api/products, /api/groups, /api/options, /api/categories, /api/home, /api/brands, /api/shops, /api/storage, /health）127.0.0.1:8000 のみに公開
             │   ├─ collection/（収集・加工の基盤。python -m collection。app.main を import しない）
             │   └─ scripts/*.py（互換ラッパーと調査用。docker compose run --rm app python ...）
             └── db（postgres:18.7-alpine。ポート非公開、volume pgdata）

収集の流れ（collection/）: Yahoo! API → data/raw/ に生JSON → raw_products（RAW）
                         → 変わった商品だけ機械加工 → products（加工済み）＋ product_processing（加工状態）
画面の流れ: ブラウザ → /api/*（DBだけを検索。Yahoo! API は呼ばない）
app/
├─ main.py            FastAPI のアプリ・認証・セキュリティヘッダ・get_service（テストが差し替える）
├─ routes/            画面（pages）・検索（search）・商品（products）・ブランドとショップと HOME（catalog）のルート
├─ web_common.py      ルートで共通の部品（DB エラー → 503・集計のキャッシュ・非表示ブランドの受け取り）
├─ debug.py           デバッグ画面の API（DEBUG_PAGES=true のときだけ）
├─ config.py          環境変数 → Settings（Client ID は SecretStr）
├─ logging_setup.py   ログ設定と Client ID の伏せ字フィルタ
├─ providers/
│   ├─ base.py        SearchQuery / SearchResult / 例外 / ProductProvider(Protocol)
│   └─ yahoo.py       Yahoo v3 クライアント（レート制御・再試行・型検証・正規化）
├─ models/product.py  正規化後の商品モデル
├─ extraction.py      名前・説明文から素材・生地構造・実寸を抽出する簡易ルール
├─ normalize.py       hit → Product（構造化項目 + 説明文からの抽出）
├─ storage/
│   ├─ schema.sql     テーブル定義（起動時に毎回実行。冪等）
│   ├─ raw_store.py   生JSONの書き出し・読み込み・期限切れ削除
│   ├─ repository.py  PostgreSQL（psycopg 3、ORMなし）。接続・スキーマ・期限切れ削除と、下を合わせた Repository
│   ├─ repo_search.py / repo_catalog.py / repo_brands.py / repo_groups.py  検索・集計・不要ブランド・重複まとめ
│   ├─ queries.py     検索の SQL の部品と定数
│   └─ service.py     DB → なければ API → 生JSON → DB
├─ grouping.py        同じ商品のまとめ（JAN・型番・商品名。純粋なロジック）
├─ masters.py / normalize_extra.py  ブランドマスタ・色の系統・型番補完・セール情報
├─ catalog.py         ブランド・ショップのマスタ（slug・紹介文・特徴メモ）と近いブランド
└─ static/            画面（ビルド不要の素のJS。ES モジュール）
    ├─ page.html      HOME・ブランド・ショップ・商品・セール・お気に入りの共通の骨組み
    ├─ search.html    検索画面の骨組み（検索条件パネル・ブランド選択ダイアログ）
    ├─ js/core.js     共通部品（API 呼び出し・商品カード・価格・お気に入り・アイコン・ヘッダー）
    ├─ js/search.js   検索の状態管理・URL同期・一覧の復元
    ├─ js/pages.js    検索以外のページ（パスで描き分ける）
    └─ css/           tokens（色・余白・書体）/ base / components / layout（検索）/ editorial（サイト共通・各ページ）/ responsive / tool（2026-12-21 の「探す道具」の見た目。最後に読み込んで上書きする）
```

## 設計判断と理由

| 判断 | 理由 |
|---|---|
| Provider は `Protocol` と、例外・検索条件の共通型だけにした | 楽天を追加するときに `providers/rakuten.py` を足すだけで済む。今回は1社だけなので、基底クラスやレジストリは作らない |
| HTTPは同期の `httpx.Client` で直列に送る | 公式の上限が1クエリ/秒で、並列にする意味がない。コードも単純になる |
| リクエスト間隔を3秒にし、3秒未満は拒否する | 公式の上限を超えないようにするため。1.5秒では 429 が続いた（2026-12-10） |
| 401/403/400 は再試行しない。429・5xx・タイムアウトだけ限定的に再試行する | 認証エラーで再試行を続けるのは無駄で、規約上も好ましくない |
| `raise ... from None` で httpx の例外連鎖を切る | httpx の例外は `request.url`（`appid` を含む）を持っているため |
| httpx のロガーを WARNING に下げ、伏せ字フィルタも付ける | httpx は INFO レベルで完全なURLをログに出すため。フィルタは多層防御 |
| レスポンスモデルは `extra="ignore"` で、全項目を任意にした | 項目の追加や欠損で処理が落ちないように。必須なのは件数の2項目だけ |
| 抽出結果に `Evidence(source_field, snippet)` と `status`（found / not_found / unknown）を持たせる | 元データ・抽出の根拠・欠損の状態を区別するため |
| `Availability.by_size` の既定値は `"unknown"` | 商品全体の在庫からサイズ別の在庫を推測しないため |
| 検索画面は FastAPI から静的ファイルとして配信する（素のJS、ビルドなし） | Phase 0 で追加のコンテナやツールを増やさないため。本格版は Next.js などで別に作る |
| 画面は CSP（script-src 'self'）と textContent での描画、https のURLだけを許可する | 商品名や説明文は外部から来るデータなので、XSS を防ぐため |
| 同じ検索条件は30秒あけないと Yahoo! に送らない（429を返す） | 同じURLの再送で一時ロックされることを実測で確認したため。結果をキャッシュするわけではないので、規約上未確定の「保存」には当たらない |
| Provider はロックで直列化する | 画面から同時にリクエストが来ても、Yahoo! への送信間隔を守るため |
| PostgreSQL を入れ、ORM は使わず psycopg 3 で SQL を直接書く | 2026-12-10 のユーザー判断で保存することになったため。テーブルが3つしかなく ORM は過剰 |
| 生JSONをまずファイルに書き出し、そのファイルからDBのレコードを作る | 抽出ルールを改良したときに、API を呼ばずに `python -m collection ingest-raw` で作り直せるようにするため |
| products には正規化結果（jsonb）を、API の hit は raw_products に保存する | 表示はそのまま使い、再抽出は RAW から行えるようにするため |
| 商品データは自動で削除しない（`RETENTION_DAYS=0`）・再利用24時間 | 2026-12-11 ユーザー判断（ローカル用に残す）。以前は保持7日で、起動中に1時間ごとに削除していた |
| DBのポートはホストに公開せず、テストは別のDB（fashion_search_test）を使う | 最小権限にするため、また本番データを壊さないため |
| コンテナは `read_only` + `cap_drop: ALL` + `no-new-privileges`、ポートは127.0.0.1にだけバインド、Dockerソケットはマウントしない | 要件どおり最小権限にするため |
| `.env` は compose の `env_file` で実行時に注入し、`.dockerignore` でイメージから除外する | 認証情報をイメージに含めないため。将来はクラウドのシークレット管理から環境変数として注入すればよく、コードは変えなくて済む |
| 依存のバージョンは pyproject に固定し、Dockerfile では pyproject から requirements を生成する | 定義を1か所にまとめるため。ロックツール（uv など）は Phase 0 では入れない |

## 将来の拡張ポイント

- 楽天: `providers/rakuten.py` に `ProductProvider` を満たすクラスを足す。`to_product` 相当の写像も用意する。
- DB: 保存条件が確定したら PostgreSQL を compose に追加する。`Product` をそのままテーブル設計の土台にできる。
- 抽出: `extraction.py` はルールベースの試作。本番では、店舗ごとのテンプレート対応と表形式の解析が必要（`api-investigation.md` を参照）。

## 色の系統（2026-12-11 追加）
- 定義: `config/color_families.yaml`（名寄せ辞書。BLACK / ブラック / 黒 / BLK / ｸﾛ → 黒 など）。辞書にない色は推測せず系統なし
- 読む場所（`app/colors.py`、加工時に `app/normalize.py` から）
  1. 説明文などから取り出した色（`app/extraction.py`）
  2. 商品名（`words` だけ。ブランド名・`ignore_in_name` を先に消す）
  3. カラーミーのバリエーションの値（ページの JSON に項目名がないため、値が辞書の色に当たるものだけ。在庫0の組み合わせは除く）
- 保存: product JSON の `colors`（表記のまま）と `color_families`（系統名）
- 検索: `/api/search?color_family=black&color_family=navy`（どれかに当たる）。系統がない商品は判定不可。画面は色見本つきのチップ（選択肢は `/api/options` の `colors`）
- 辞書を変えると加工ルールのバージョンが変わり、次の `process` で全件を加工し直す

## パンツのシルエット（2026-12-11 追加。ルールはユーザー決定）
- 定義: `config/silhouette.yaml`（数値・商品名の語）。判定は `app/silhouette.py`。対象は `pants` を含み `shorts` / `skirt` を含まない商品
- 判定に使うサイズ: ウエスト順に並べた真ん中の行。一周の長さから換算した値（`from_circumference`）も使う
  1. 裾幅あり（実寸。`source: measured`）: 裾24以上 → ワイド / 裾18以下かつわたり31以下 → スリム / 裾÷わたり < 0.6 → テーパード / それ以外 → ストレート
  2. 裾幅なし（推定。`estimated: true`）: 商品名の語（`source: name`）→ わたり幅（`source: thigh`。38以上 → ワイド、30以下 → スリム）
  3. どれにも当たらなければ付けない（`silhouette: null`）
- 保存: product JSON の `silhouette: {value, source, estimated}`。加工（`build_product` と `Processor.build` の最後）で付ける
- 検索: `/api/search?silhouette=straight,wide`（どれかに当たる）。`silhouette_estimated=false` で推定を一致にしない（判定不可の側に出す）。シルエットのない商品は判定不可
- 設定を変えると加工ルールのバージョンが変わり、次の `process` で全件を加工し直す

## 生産国（2026-12-11 追加）
- 商品名・キャッチコピー・説明文（商品詳細を含む）の「生産国：日本」「MADE IN JAPAN」「日本製」を `app/origin.py` で読み、product JSON の `origin: {country, label, evidence}` と `origin_status` に入れる（国の辞書・検索に出す国は `config/origin.yaml`、RULE_FILES に入っている）。生地・付属の産地（「生地: 日本製」）やブランドの国からは決めない。国が2つ以上に分かれたら決めない
- 検索: `/api/search?origin=japan,other`（どれかに当たる。other は選択肢にない国）。生産国が読めない商品は判定不可

## 色×サイズの在庫（2026-12-11 追加）
- `app/variants.py` で、カラーミーのオプション別在庫（`_colorme.variants`。SOLD OUT・末尾の×・[SOLD] 表記は在庫なし）と Yahoo! の商品詳細の `Inventories`（instock / outofstock）を読み、product JSON の `variants: [{color, size, size_alias, in_stock}]`・`stock_sizes`・`stock_colors`・`variants_status`・`variants_as_of`（Yahoo! は商品詳細の取得日時で古いことがある）に入れる。サイズは「Size 1」「１」「40サイズ(L)」などを正規化。商品全体の在庫からは推測しない（データがなければ unknown）。カラーミーのオプション別在庫が変わったら価格・在庫の同期で更新する
- 検索: `/api/search?stock_size=S,M`（どれかに在庫があれば一致）。色×サイズの在庫がない・サイズの区別がない商品は判定不可。候補は `/api/options` の `stock_sizes`（最上位カテゴリごとに多いサイズ）。カードに「在庫 S・M・L」、商品ページに色×サイズの在庫表
- 同じバリエーションでの判定（2026-12-11）: 色×サイズの在庫が取れている商品では、色・色の系統・在庫のあるサイズ・実寸の条件を「在庫のある同じバリエーション」で満たすときだけ一致（「裾幅20以下」は S、「在庫M」は M で一致…を防ぐ）。実寸のサイズは `size_key`（在庫の表と同じ正規化）で在庫の表と突き合わせ、突き合わせられない商品・在庫の表がない商品は条件ごとの判定のまま（`_same_variant`）

## デバッグ・管理用のページ（2026-12-11 追加）
- `DEBUG_PAGES=true`（.env）のときだけ、メニュー（お気に入りの隣）に「デバッグ」を出し、`/debug`・`/debug/*`・`/api/debug/*` を開ける。オフ（既定）ではすべて 404 で、メニューにも出さない。画面は `/api/site` の `debug_pages` で出し分ける
- `/debug`: 管理用のページの一覧（`pages.js` の `DEBUG_PAGES` に足していく）と、データの状態（`/api/debug/overview`: 取得元ごとの件数・実寸/素材/色/生産国の読み取り割合・名寄せの理由ごとの数・判断待ち・Yahoo! の収集の実行）
  - ショップ一覧（`/debug/shops`）: カラーミー（colorme_shops.yaml）／Shopify（shopify_shops.yaml）／Yahoo! 店舗マスタ（shops.yaml）／Yahoo! そのほか、に分けて件数・見たページ数・最終取得。設定にあって未取得の店・停止中の店も出す。ショップの全商品
  - 名寄せ（`/debug/groups`）: 出品が2つ以上のグループと出品（取得元・まとめの理由・キーワードで絞る）
  - ブランドと不要ブランド（`/debug/brands`。2026-12-19 ユーザー要望）: ブランドごとの掲載数・店の数と、不要ブランドの登録・解除。
    不要ブランドは DB の `brands.unwanted` に持つ（マスタにない名前は origin = name_only の行。解除しても `unwanted_reason` を残し、「解除したもの」に出す）。
    登録すると掲載中の商品をすぐ外し（`publish_reason = hidden_brand`。商品データは消さない）、グループの件数を数え直す。
    これからの収集では、Yahoo!・Shopify は保存せず（Yahoo! の除外理由 `brand_unwanted`）、カラーミーは保存済みの商品を取り直さない（新しい商品はブランドが分からないので一度だけ取る）。
    解除すると非掲載（hidden_brand）の商品を再加工の対象に戻し、次の `python -m collection process` で画面に戻る。
    デバッグ画面の書き込みは、このページの登録・解除と、ブランドの候補からのマスタへの追加だけ（`DEBUG_PAGES=true` のときだけ使える）
  - ブランドの候補（`/debug/brand-candidates`。2026-12-19）: ブランドの欄が空で載らない商品（not_master_brand）の
    商品名の先頭から、ブランド名らしい書き方（【名前/読み】・名前(読み)・名前 読み・名前 / …）を拾って多い順に並べる
    （`app/brand_candidates.py`。同じ名前が2点以上）。名前・別名を直して「マスタに足す」（origin = manual・source = screen）か、
    「ブランドではない」（不要ブランドの not_brand）にする。CLI は `python -m collection brands candidates`（商品名は出さない）
  - 採寸がない商品（`/debug/no-measurements`）: 掲載中で実寸を扱う商品（not_applicable 以外）のうち実寸が読めていないもの。在庫・取得元（カラーミー／Yahoo!）・状態・カテゴリ・ショップで絞れる。「ショップごとにまとめて表示」で、一覧の上にショップ別の集計（件数・状態別・在庫あり）を出し、件数の多いショップから見出しをはさんで並べる（見出しで折りたたみ）
- DB を読むだけ（外部のサイト・API は呼ばない）

## 在庫のカラーパレット（2026-12-11 追加）
- `app/palette.py`: 同じ商品の在庫ありの出品を合わせた「買える色」（色の系統。色見本は `config/color_families.yaml` の swatch）
  - 色×サイズの在庫が取れて色の区別がある出品 → 在庫のあるバリエーションの色（在庫あり）
  - 色が1つだけの在庫ありの出品 → その色（在庫あり）
  - 色が複数で色ごとの在庫が分からない出品 → その色（在庫は不明。枠線だけで表示。推測しない）
  - 売り切れの出品・色が読めていない出品は使わない
- 検索: `groups[...].palette`（まとめるときはグループの在庫ありの出品。表示する行のグループだけ取り出す）。カードに小さな色の丸。トップページの新着・セールのカードも同じ（`/api/home` の `groups`）
- 商品ページ: `palette` と `offer_colors`（出品ごとの系統 ID）。色を押すと「取扱ショップと価格」をその色の出品に絞る

## ブランドの対象（gender。2026-12-11 追加）
- ブランドマスタに `gender`（men / women / unisex / null）。DB の `brands.gender`。まだ判定・検索には使わない（加工ルールのバージョンにも入れない）
- 2026-12-11 ユーザー決定: DOSA はレディース（women）

## 独自カテゴリ（2026-12-10 追加）
- 定義: `config/category_master.yaml`（カテゴリ階層・変換ルール）。取得元のカテゴリ体系には準拠しない
- 変換: 取り込み時（`app/normalize.py` → `app/category_master.py`）
  1. `exclude_genre`: 下着・水着・着物などは other
  2. `genre_rules`: 取得元のカテゴリ名（葉 → 親の順）で決める。メンズ/レディースは同じカテゴリになる
  3. `keyword_rules`: 商品名（ブランド名と読みは除く）で「その他」を詳細化し、該当する他カテゴリも `own_category_ids` に追加
  4. 性別は別項目（`gender`: men/women/unisex/null）
- 保存: `products.own_category_id` / `own_category_ids`（GIN索引）/ `gender`。product JSON にも `own_category.matched_by`（根拠）を持つ
- 検索: 独自カテゴリ → Yahoo! カテゴリID（配下がすべて該当する場合は親IDにまとめる。60件まで）で API を絞り、結果を `own_category_ids` で再度絞る
- マスタ変更後は `python -m collection process --all`（RAW から再変換。API は呼ばない）

## 検索（2026-12-10 リニューアル）

### 抽出情報の条件（素材・生地・カラー・実寸）
- `Repository.search_products` が出品ごとに **一致(0) / 判定不可(1) / 不一致(2)** を SQL で判定する。不一致は除き、`verdict` で一致か判定不可のどちらかを返す（混ぜない）
  - 素材・生地: `*_status = found` なら判定できる。found でなければ判定不可
  - カラー: 抽出した色・色の系統・商品名に含まれれば一致。色が1つも取れていなければ判定不可
  - 実寸: **同じサイズの行（measurements の1要素）がすべての範囲を満たせば一致**。どのサイズも満たさず、全サイズに指定項目がそろっていれば不一致。項目が欠けたサイズがあれば判定不可
  - 実寸の項目でカテゴリを限定する（パンツの項目 → パンツ、上半身の項目 → トップス・アウター）
- まとめる（grouped）ときは、判定のあとで `group_id` ごとにまとめる。グループの判定は出品の最良（一致があれば一致）、代表は「最良の判定の中で最安」の出品。件数はグループ数
- 条件に合ったサイズ名を `matched_sizes` で返す

### 検索用の列と子テーブル（2026-12-11）
- 検索のたびに商品の JSON（`products.product`。平均1.6KBの圧縮済み）を展開すると、1行の判定で何度も展開し直して遅かった（在庫サイズの指定で約7秒）。加工バッチが保存のときに、検索で使う値を書き出す（`app/storage/search_index.py`）
  - `products` の `s_*` 列: 素材・生地（と読めているか）、色・色の系統・色の文字列（色×サイズの在庫の色も含む）、シルエット、生産国、在庫のあるサイズ（GIN インデックス）、サイズ・色・実寸を在庫の表と突き合わせられるか
  - `product_variants`（色×サイズの在庫の1行ずつ。色の系統つき）と `product_measurements`（サイズ別の実寸。在庫の表と同じ書き方の `size_key`）
- 書くのは `search_index.write()` だけ（加工の保存 `save_processed`・価格と在庫の同期 `save_market`）。products.product を書き換えたら必ず書き直す。列を足した・作り方を変えたときは `python -m collection reindex`（加工はしない。5万件で約30秒）
- キーワード検索は `s_text`（商品名・ブランド・マスタのブランドを小文字でつないだ列。2026-12-21）に LIKE で当てる。それまでは JSON から商品名を取り出して ILIKE していて、12.8万件で約2秒かかっていた（→ 約0.35秒）。キャッチコピーだけは RAW を見る
- ブランド・カテゴリの代表画像と店の名前・URL も列に出した（`s_image`・`s_shop_name`・`s_shop_url`。2026-12-21）。キャッシュが切れたあとの HOME が約2.2秒 → 約0.7秒、絞り込みの候補（/narrow）が約1.1秒 → 約0.6秒
- 件数は一覧と別の SQL で、並べ替えずに数える（グループごとの最良の判定を GROUP BY で出す。2026-12-21）
- ブランド・ショップごとの集計は全件を数えるので、Web 側で10分キャッシュする（`app/web_common.py` の `_cached`。確認画面から変えたときは空にする）。ブランドとショップの詳細ページも同じ集計を使う
- 検索の SQL は JSON を見ず、これらの列とテーブルだけで判定する。接続では JIT を切る（見積もりのコストが大きくなると JIT のコンパイルに1秒以上かかるため）。グループの店数・出品数は表示する行だけ主キーで引く
- 色だけの検索でも、色×サイズの在庫が取れている商品は「在庫のある色」で判定する（売り切れの色だけでは一致しない）。実寸が1つもない商品は、実寸の条件では判定不可（以前は不一致になっていた）

### 画面の状態管理
- 検索条件は1つの状態（`S.query`）に持ち、URL のクエリと相互に変換する（`queryToParams` / `paramsToQuery`）。`history.pushState` と `popstate` で戻る・進むに対応
- ブランドの選択はマスタの正式名をキーにした1つの `Set`。タグをまたいで同じブランドが出ても選択はそろう。URL・API へは、タグのブランドがすべて選ばれていれば `brand_tag` にまとめる（個別は100ブランドまで）
- 商品詳細は `/products/{取得元}/{id}` の別ページ（2026-12-10 Phase 2 で変更）。一覧に戻ったときは、bfcache が効けばそのまま、効かなければ sessionStorage の `{url, count, unknown, y}` から読み込み済みの件数（最大100件ずつ）を読み直してスクロール位置へ戻す（`history.scrollRestoration = "manual"`）
- 検索条件フォーム（スマホのドロワー）の値は下書きで、`readForm()` して「この条件で表示」で `S.query` に適用する。閉じたら `writeForm(S.query)` で捨てる
- 検索条件パネルは PC（1024px〜）では非モーダルで常設、スマホではモーダルのドロワー。モーダルは `showModal()` でフォーカスを閉じ込め、ESC で閉じ、背景のスクロールを止める
- 通信は `AbortController` と検索ごとの番号で、古い結果を捨てる
- お気に入りは localStorage に「取得元:ID」だけを持ち、表示時に `/api/products?ids=` で DB から読む（API の商品データを端末に長く残さない）。以前の ID だけの値は読み込み時に `yahoo:` を付けて読み替える

| 判断 | 理由 |
|---|---|
| 判定不可を一致と別の一覧にした | 情報がないだけの商品を「条件に合う」と誤解させないため。かといって隠すと探せる商品が減るので、別枠で見られるようにした |
| 実寸の複数条件を同じサイズで判定する | 「裾幅はSで合うがわたりはLで合う」商品を一致にしないため |
| 素の JS と CSS のまま、CSS を役割ごとのファイルに分けた | ビルドを増やさずに、上書きの重なりをなくすため |
| 列数の切り替えはスマホだけ | タブレット以上は画面幅で3〜5列に決めるため、ボタンの「n列」と実際がずれないように |


## サイトのページ構成（2026-12-10 Phase 2）

- サーバーは `/`, `/brands`, `/shops`, `/sale`, `/favorites`, `/brands/{slug}`, `/shops/{id}`, `/products/{取得元}/{id}` に同じ `page.html` を返し、`js/pages.js` がパスで描き分ける。`/search` は `search.html`
- データはすべて保存データの API（`/api/home`, `/api/brands`, `/api/shops`, `/api/search`, `/api/products`）から。Yahoo! API は呼ばない
- 見た目（2026-12-11〜 KLEP チャコール）: 既定はチャコール（地 #202224・面 #292b2d・文字 #f2ede3・線 #454749・差し色 #e9d8b8）、ヘッダーのボタンでライトに切り替え（`js/theme.js`、このブラウザに保存）。赤系はセールだけ。英字の小見出しは字間を空けた大文字、角丸 8–12px、商品写真は白い台に載せて加工しない。アイコンは `core.js` の `icon()` の SVG にそろえた
  - イラスト素材は `static/img/klep/`（ヒーロー・ガイドの小バナー・ロゴ・favicon）。トップと小バナーだけに使い、検索画面には入れない。ロゴ「KLEP」の名称・商標の確認は未実施
- `/static/` には `Cache-Control: no-cache` を付ける（ETag で確認）。ES モジュールの import（`./core.js`）にはバージョンを付けないので、古いファイルが残らないようにするため
- 期限切れのセールは、セールの絞り込み・割引率順の両方で除く（`sale_period_end IS NULL OR > now()`）

| 判断 | 理由 |
|---|---|
| ブランド・ショップの紹介文は登録されたものだけ | 推測で文章を作ると誤った情報になるため。未登録は「未登録」と表示する |
| ページごとに HTML を分けず、1つの page.html を JS で描き分けた | ビルドなしのまま、ヘッダー・フッターの重複を2ファイル（page / search）にとどめるため |
| セールページは新品・在庫ありだけ | 中古品の定価比の割引率は、値引きとして誤解されやすいため |
| 一覧の復元は件数とスクロール位置だけを sessionStorage に保存 | 商品データを端末に残さないため（タブを閉じると消える） |

## レビュー対応（2026-12-10）

- **商品の識別**: DB の主キーは (source, source_product_id)。画面・API・お気に入り・検索結果の `groups` / `matched_sizes` のキーも「取得元:ID」（`product_key`）にそろえた。楽天などを追加しても ID が重ならない
- **グループの集計**: 判定（一致 / 判定不可）を先に出品ごとに付け、グループの判定 `gv` は出品の最良。出品数・価格帯は `v = gv` の出品だけで数える（`count(*) FILTER (WHERE v = gv) OVER ...`）
- **新着順**: `first_seen_at`（初めて保存した日時。再取得では変えない）
- **件数のそろえ方**: `LISTED`（新品・在庫あり）で、同じ商品は `GROUP_KEY` で1つと数える。ブランド・ショップ・カテゴリの件数と、そこから開く検索（初期条件）の件数が同じになる
- **一覧の読み込み**: 検索以外のページは `core.js` の `productList` に共通化。条件の変更で前の通信を止め（AbortController）、世代番号で古い結果を捨てる。「さらに表示」は通信中は押せず、同じ商品は1回だけ表示し、追加読み込みに失敗しても表示済みの商品は残す

## 収集・加工基盤（2026-12-10 リファクタリング）

詳しい使い方は `collection/README.md`。担当エージェント向けのルールは `collection/AGENTS.md`。

```
collection/
├─ cli.py / __main__.py   python -m collection（plan / collect / resume / process / group / run / review /
│                          status / maintenance / ingest-raw / probe-page-size）
├─ config.py              config/collection.yaml と shops.yaml の collection（店舗ごとの方針）の読み込み・検証
├─ context.py             設定・DB・生JSON・Provider（app.main に依存しない）
├─ repository.py          RAW・加工状態・判断・収集の進捗の SQL
├─ collectors/            planner（条件と分割。API なし）/ yahoo（ページ取得・RAW 保存・中断と再開）/
│                          rate_limit（3秒以上の間隔・advisory lock）
├─ processors/            common（変更の見分け・機械加工・判断の反映・掲載）/ shops/（店舗固有の加工）
├─ review/                LLM・人の判断（一覧・検証・反映）
├─ grouping/              重複まとめの実行（入力が同じなら価格帯の更新だけ）
├─ maintenance/           保持期限（dry-run つき）
└─ ingest.py              生JSONの再取り込み
```

### テーブル

| テーブル | 中身 | 保持 |
|---|---|---|
| `raw_products` | API の商品（商品ごとに1行。`external_product_code` = `hits.code`、`raw_json`、`content_hash`、`market_hash`、`first_seen_at` / `last_seen_at` / `fetched_at`） | 自動削除なし（`RETENTION_DAYS` が1以上ならその日数） |
| `products` | 加工済み（画面が読む。API の hit は持たない。2026-12-19 に旧列 `raw_hit` を削除） | 同上 |
| `product_processing` | 加工状態（`input_hash`・`rules_version`・加工単位ごとの状態・掲載するか） | 同上 |
| `product_overrides` | 人・LLM の判断（加工単位ごと。`input_hash` が変わったら使わない） | 商品と一緒 |
| `collection_runs` / `collection_tasks` | 収集の実行と条件ごとの進捗（次の開始位置） | 30日 |
| `collection_meta` | 店舗の最終完了日時・前回の分割・重複まとめの入力の署名 | — |
| `brands` | ブランドマスタ（人の登録・自動追加・不要の印。2026-12-19 に YAML と DB の3つの表から一本化） | 消さない（解除は unwanted = false） |
| `brand_changes` | ブランドマスタの変更記録（前後の値・誰が） | 消さない |
| `data/backups/*.dump` | pg_dump のバックアップ（ローカルだけ） | 7日 |

使わなくなった表（`search_requests`・`search_results`・`brand_additions`・`unwanted_brands`・`brand_tags`・
`hidden_brands`・`legacy_migration`・`migration_snapshots`）と `products.raw_hit` は、2026-12-19 ユーザー判断で削除した。

| 判断 | 理由 |
|---|---|
| RAW と加工済みを別テーブルにし、加工済みかは加工側の `input_hash`・`rules_version` で決める | RAW のフラグだと、RAW を消して取り直したときに加工結果を使い回せないため。入力が同じなら加工し直さない |
| 画面が読む `products` はそのまま残し、加工状態は `product_processing` に分けた | 検索 API・画面を変えずに済む。掲載しない商品の加工状態も持てる |
| ハッシュを `content_hash`（加工の入力）と `market_hash`（価格・在庫・セール・URL・画像）に分けた | 価格・在庫だけの変更で、素材・実寸・カテゴリを判定し直さないため |
| `rules_version` は加工に使うコードとマスタのファイルの中身から自動で作る | バージョンの上げ忘れで古いルールの結果が残らないように。変わると全件を機械で加工し直す（数万件で数分、LLM なし） |
| 判断の失効は加工単位ごとの入力のハッシュで見る | 説明文が変わっても、カテゴリの判断（商品名・カテゴリが入力）は失効させないため |
| LLM の判断より機械の加工を優先する（人の判断だけが機械を上書きできる） | 根拠のある機械の結果を、確率的な判断で崩さないため |
| 実寸・素材の LLM の判断は、根拠（原文）に値の数字があることを機械で確かめる | 推測で埋めた値を受け付けないため |
| 収集の進捗は `collection_tasks` に持つ（旧方式の検索キャッシュは 2026-12-19 に削除） | 中断したページから再開するため |
| 非表示ブランドは各ブラウザの localStorage（`fs:hidden-brands`）に保存し、検索・HOME の API に `exclude_brand`（500件まで）で送って除く。サーバーには保存しない（2026-12-11 ユーザー判断） | 全員共通にしないため。グループ・候補・収集の対象はブランドの非表示に左右されない |
| 排他制御は PostgreSQL の advisory lock | 新しいインフラ（Redis 等）を足さずに、cron の重なりを防げる |
| 条件の分割はカテゴリ → 価格帯 → ブランドID、分割は次回も使う | 少ないリクエストで上限を避けるため。商品が増えれば、使い回した条件をさらに分ける |
| 重複まとめで「別」と判断された組は、ほかの商品を介しても同じグループにしない（`app/grouping.py`） | JAN 一致・型番一致の連鎖で、別と判断した商品がまとまってしまうのを防ぐため |
| 色違い（商品名から `config/color_families.yaml` の色の語を除くと同じ・同じブランド・新品・同じカテゴリ・価格の比 0.6 以上）は自動でまとめる（`method=color_variant`）。価格だけ違うものもまとめ、商品ページで出品ごとの価格を並べる。別の店の「ブランド名 / 」の有無は無視し、メンズとレディースは分ける。同じ店・同じ型番（数字3つ以上）で名前の違いが色だけの出品もまとめる。同じ店・同じ商品名・同じ価格で色の系統だけが違う出品（色はバリエーションにだけある）もまとめる（同じ色が2つある・短い一般名・「SELECT」は除く） | 色違いは同じ商品グループにする。価格だけ違う色違いも1ページにまとめる（2026-12-11 ユーザー決定）。差が大きすぎるものは別の商品の可能性が高いので結ばない |
| 既存の加工結果は、今のルールで作り直した結果と同じときだけ「現行」として引き継ぐ | 古いルールの結果を最新とみなさず、全件の加工し直しもしないため。違う商品だけを要再加工にする |
| 移行が baseline まで終わるまで collect・process を止める | 旧方式の加工結果と新しい加工結果が混ざらないため |
| 実寸・素材が読めなかった理由を本文の手がかりで分け、情報がありそうなもの・矛盾だけを判断の候補にする | 情報がないものを LLM に何度も回さないため |
| キーワード検索のキャッチコピーは RAW から読む | products に API の hit を持たないため |

## 商品詳細（item_details。2026-12-10）
- itemSearch の説明文にサイズ表がない店舗があるため、実寸が取れなかった商品だけ商品コード検索 API
  （itemLookup）で説明文とサイズ別在庫を取る（`python -m collection details`）。
- 加工では RAW の説明文に詳細の文章を足して読む（`collection.repository.with_details`）。詳細のない商品は
  入力も `input_hash` も今までと同じなので、既存の判断記録はそのまま使える。
- 詳細の文章が変わったときだけ `needs_process` を立てて加工し直す。保持は RAW と同じ。
- サイズ別在庫は加工で RAW・詳細（Inventories）から読む。以前は写しを `product_sizes` に書いていたが、
  どこからも読んでいなかったので 2026-12-19 に書くのをやめ、2026-12-20 に表も消した（ユーザー判断。
  消す前の中身は data/backups/product_sizes-20261220.dump）。

## ブランドマスタ（DB の brands。2026-12-19 に一本化）
- 2026-12-19 ユーザー判断: ブランドは約2,000件あり、ほとんどが自動追加と画面の操作で増えるため、YAML（人の登録・不要）と
  DB（自動追加・不要・タグ）の二重管理をやめ、DB の `brands` 1つにした（取り込みのコマンドは使い終えて削除）。
- 読み込みは `app/brand_master.py`（30秒ごとに読み直す）。人の登録が先、自動追加は人の登録・不要と同じ名前・別名なら出さない。
- 変更: CLI（`python -m collection brands set`）・デバッグ画面（不要の登録・解除）・収集（自動追加）。どれも `brand_changes` に
  前後の値を残し、`data/brand_snapshots/` に YAML で書き出す（DB が壊れたときの控え）。
- 分類（タグ）は `brands.brand_group`（表示名は `config/brand_groups.yaml`）。検索のタグ絞り込みもこの列を読む
  （以前の `brand_tags` は YAML から作る写しで、ずれていた）。
- 加工ルールの版には、名前・別名・ブランドID・人か自動かのハッシュを入れる（不要の印・性別・説明は入れない）。

## ブランドの自動追加（2026-12-10）
- ショップ駆動で取った商品（カラーミー・Shopify の店舗、2026-12-13 から Yahoo! の全店）は、マスタにないブランドを
  自動で追加して表示する（ユーザー判断。Yahoo! は `shops.yaml` の `add_brands: false` の店だけ除く）。
- 自動の追加は `brands` に origin = auto で入れる（収集のマスタ判定・正式名への変換・画面のブランド一覧・重複まとめは
  人の登録と同じに読む）。
- ブランド名の読み方は店ごと（`config/colorme_shops.yaml` の `brand_from`）。読み違いを避けるため、同じ店で
  2件以上の名前だけ追加し、ほかのブランド名で始まる名前（商品名・別注）と `brand_ignore` は足さない。
  Yahoo! のブランド名は登録されたブランドなので、ほかのブランド名で始まっていても足す（THE NORTH FACE と
  THE NORTH FACE PURPLE LABEL は別のブランド）。
- 追加したブランドが増えると加工ルールのバージョンが変わり、全件を加工し直す（Yahoo! の商品にも効く）。

## 画面の作り（2026-12-21「黒のまま、探す道具に振り切る」）
- 検索画面: PC は検索条件を上の帯に横並びにし、項目を押すと下に開く（開くのは1つ。選んだ数を項目名の横に出す）。商品は幅に応じて 5〜7列。スマホは今までどおり左からのドロワー。
- 商品カード: ブランドを別の行に出すので、題からブランド名と読みを省く（`core.js` の `tidyName`。全文はリンクの title と商品ページ）。在庫のあるサイズは枠つきで並べ、サイズ表を読み取れた商品は真ん中のサイズの実寸を1行出す（読み取れない項目は出さない）。
- 読みは `/api/brand-aliases`（マスタの別名 + 商品名でブランド名のすぐ前後に続くカタカナの語。`app/brand_readings.py`）。表示から省くためだけに使い、マスタ・検索・ブランド判定には使わない。ブラウザは1日に1回だけ読み込む。
- HOME: 検索窓と近道（カテゴリ・実寸・素材）だけの検索台にして、すぐ下に新着と値引きを出す。看板の絵と3つのガイドは外した（画像は `static/img/klep/` に残してある）。
- 黒い地で商品画像の白がまぶしすぎないよう、カードの画像に薄い幕（7%）を CSS で重ねる。画像そのものは加工しない。触れたら外れる。ライトでは重ねない。
- 元に戻すとき: `tool.css` の `<link>` を外すと色・列数・カードの見た目は戻る。帯の開閉・短い題・HOME の組み立ては JS 側（`search.js` / `core.js` / `pages.js`）。
