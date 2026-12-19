# fashion-search

国内デザイナーズブランドとセレクトショップの商品を、素材・生地・実寸で横断検索する個人向けアプリです。
商品データは裏側の収集スクリプトが Yahoo!ショッピング 商品検索API v3 から取得してローカルに保存し、画面はその保存データだけを検索します（画面から Yahoo! API は呼びません）。

- 設計: [docs/architecture.md](docs/architecture.md)
- API仕様メモ: [docs/api-specification.md](docs/api-specification.md)
- 規約の確認: [docs/terms-of-use.md](docs/terms-of-use.md)
- 初期の検証結果: [docs/api-investigation.md](docs/api-investigation.md)

## 前提

- Docker（Docker Desktop など）と Docker Compose v2.24 以上（`env_file` の `required: false` を使うため）
- Yahoo!デベロッパーネットワークの Client ID（サーバーサイド、ID連携なし）
- ホスト側に Python は不要

## セットアップ

```bash
cp .env.example .env
# エディタで .env を開き、YAHOO_CLIENT_ID= の後に自分の Client ID を書く（.env は Git 管理外）
docker compose build
```

## 実行

```bash
# Webアプリ（127.0.0.1:8000 のみ）
docker compose up -d
open http://127.0.0.1:8000/          # 検索画面
docker compose ps                    # STATUS が healthy になること
docker compose logs app

# テスト（実APIは呼ばない）と Lint
docker compose run --rm app pytest   # DBテストはテスト用DB（fashion_search_test）を使う
docker compose run --rm --no-deps app ruff check .
docker compose run --rm --no-deps app ruff format --check .
```

## 商品の収集・加工（裏側の処理。`collection/`）

収集の方針（対象・間隔・保存ルール）はローカル専用のメモ `docs/local/collection-policy.md`（Git 管理外）にあります。収集する前に必ず読んでください。収集基盤の使い方は [`collection/README.md`](collection/README.md)、担当エージェント向けの最小限のルールは [`collection/AGENTS.md`](collection/AGENTS.md)。

```bash
docker compose run --rm app python -m collection plan        # API を呼ばずに収集計画を確認
docker compose run --rm app python -m collection run         # 収集 → 機械加工 → 重複まとめ（時期の来た店舗だけ）
docker compose run --rm app python -m collection status      # 状況（JSON）
docker compose run --rm app python -m collection review list --type grouping --limit 20   # 判断待ち
docker compose run --rm app python -m collection maintenance # 保持期限の確認（--apply で削除）
```

- 店舗駆動: `config/shops.yaml` の店舗 × 対象カテゴリ（`config/collection.yaml`）で、新品をすべて集める。店舗ごとに `brand_policy`（all / exclude / include）・`interval_hours`・`enabled` を設定できる
- API は1件ずつ直列、間隔は最低3秒。1条件 1,000 件の上限を超えたら、カテゴリ → 価格帯 → ブランドIDの順に条件を分ける
- RAW（`raw_products`）と加工済み（`products`・`product_processing`）を分け、変わった商品だけ加工し直す。価格・在庫だけの変更は加工せずに同期する
- LLM がいなくても収集・加工は終わる。機械で決められなかった項目だけを `review` で判断する
- カラーミー（`python -m collection colorme`、`config/colorme_shops.yaml`）と Shopify（`python -m collection shopify`、`config/shopify_shops.yaml`。公開の `/products.json` だけを読む）の店舗も同じ RAW・加工に入る。店を足す前は `colorme-probe` / `shopify-probe` で下調べする
- `scripts/collect.py`・`reclassify.py`・`group_products.py`・`ingest_raw.py`・`purge.py` は互換ラッパー（`python -m collection` を呼ぶ）

## 画面

http://127.0.0.1:8000/ を開く。ヘッダー（PC）・下部ナビ（スマホ）から各ページへ移動する。

| URL | 内容 |
|---|---|
| `/` | HOME。新着の商品写真・カテゴリ・新着・スタイル別ブランド・値引き中・注目ブランド・ショップ |
| `/search` | 検索（下記）。以前の `/?category=...` などの URL は `/search?...` へ転送する |
| `/brands` / `/brands/{slug}` | ブランド一覧（名前・頭文字・タグ・並び順、URL に状態を保存）/ ブランドページ（件数・タグ・取扱ショップ・近いブランド・商品・値引き中） |
| `/shops` / `/shops/{seller_id}` | ショップ一覧（登録ショップとそのほか）/ ショップページ（取扱ブランド・新着・値引き中・Yahoo!ショッピングのショップページ） |
| `/products/{取得元}/{id}` | 商品ページ（例: `/products/yahoo/abc_123`）。`?fit=S,M` で条件に合ったサイズの行を強調。以前の `/products/{id}` は `yahoo` として転送 |
| `/sale` | セール。値引きの根拠（通常価格から / 定価から / SALE表記のみ）・割引率・ブランド・カテゴリ・性別・並び順。新品・在庫ありのみ |
| `/favorites` | お気に入り（商品・ブランド） |

- ブランド・ショップ・カテゴリの件数は「在庫ありの新品、同じ商品は1点」で数える。検索画面の初期条件と同じなので、件数とリンク先の検索結果の件数がそろう
- ブランドの紹介文（DB のブランドマスタ `brands`）・ショップの紹介文（`config/` のマスタ）は登録されたものだけを表示し、ないときは「未登録」と出す（自動で文章を作らない）。特徴のメモは「登録メモ」と明記する
- ブランドの URL（slug）はブランド名から自動で決める（`app/catalog.py` の `brand_slug`。JS の `brandSlug` と同じ規則）。`python -m collection brands set` で足すときに重複を確かめる
- 「近いブランド」は、同じタグと同じショップでの取扱の重なりで選ぶ

### 検索（/search）

PC は左に検索条件を常設、スマホは「絞り込み」（または下部ナビの「検索」）から左のドロワーで開く。ドロワーで変えた条件は「この条件で表示」を押すまで適用しない（閉じると捨てる）。PC は変えるとすぐ適用する。

- **検索条件**（すべてサーバー側で、保存済みの全商品に適用）
  - キーワード、性別、独自カテゴリ（`config/category_master.yaml`）、ブランド、ブランド未登録のみ、価格、セール、ショップ、新品/中古、在庫あり、同じ商品をまとめる
  - **素材・生地・カラー・実寸** は商品説明文からの抽出値で判定する。結果は「一致」と「判定不可（情報が読み取れない）」に分け、判定不可は一覧の下に別枠で表示する。不一致は出さない
  - **実寸** はカテゴリで項目が変わる（パンツ: ウエスト・股上・股下・わたり幅・裾幅 / トップス・アウター: 着丈・身幅・肩幅・袖丈）。下限・上限・範囲を指定でき、**複数の項目は同じサイズがすべて満たすときだけ一致**。カードに一致したサイズと実寸を出す
  - 同じ商品をまとめるときは、条件で判定したあとでまとめ、一致した出品の最安を代表にする。カードには「ほかN出品（全M出品）」と、条件に合う出品数と全出品数を分けて出す。出品数・価格帯は代表と同じ判定（一致なら一致の出品だけ）で数え、判定不可の出品を混ぜない
  - 新着順は初めて見つけた日時の順（再取得では並びが変わらない）
  - 割引率順は、値引きが確認でき、期限が切れていない商品だけを上に並べる（期限切れのセールは並び順に使わない）
- 選択中の条件は一覧の上にチップで表示（個別解除・すべて解除）。「すべて解除」（検索条件パネル）は実寸・素材などの詳細条件も含めて初期値に戻す
- 条件は URL に入るので、再読み込み・戻る・URL の共有で同じ結果になる。商品ページから戻ると、読み込み済みの件数・判定不可の一覧の開閉と件数・スクロール位置を戻す（sessionStorage に URL・件数・位置だけを保存）
- **ブランド選択**: 英語名・日本語名・別名で検索（ひらがな/カタカナ・全角半角の違いは無視）、タグで絞り込み、表示中をまとめて選択/解除、☆でお気に入り、件数表示。選択は正式名で1つにまとめているので、複数のタグに出るブランドも選択がそろう。タグのブランドをすべて選ぶと URL・API には `brand_tag` 1つで送る
- ドロワーとブランド選択は `<dialog>` のモーダルで、Tab / Shift+Tab のフォーカスを中で循環させる
- お気に入りはこの端末のブラウザ（localStorage）に ID だけを保存し、商品データが削除されると表示できない
- サイズ別の在庫は取得できないため、在庫は「商品全体」として表示し、購入できるサイズとは断定しない
- 画面下部に Yahoo! のクレジットを表示している

API（すべて保存データのみ。Yahoo! API は呼ばない）:

| エンドポイント | 内容 |
|---|---|
| `GET /api/search` | 検索。`verdict`=match/unknown、`sale_kind`=sale/below_list/label_only（複数可）、`min_discount`（%）、実寸は `waist_min` / `hem_max` のように `<項目>_min` / `<項目>_max`、ブランドは `brand`（正式名・複数可）/ `brand_tag` |
| `GET /api/products/{取得元}/{id}` | 商品詳細と同じ商品の出品一覧。商品は (取得元, ID) で識別する |
| `GET /api/products?ids=yahoo:a,yahoo:b` | 「取得元:ID」の商品（お気に入り表示用、最大100件） |
| `GET /api/groups/{id}` | 同じ商品の出品一覧 |
| `GET /api/options` / `GET /api/categories` | ブランド（別名・タグ・件数）・ショップ / 独自カテゴリと件数 |
| `GET /api/home` | HOME 用（新着・値引き中・カテゴリ・タグ・ブランド・ショップ） |
| `GET /api/brands` / `GET /api/brands/{slug}` | ブランド一覧（件数・値引き数・ショップ数・代表画像・登録済みの紹介文）/ ブランド詳細（取扱ショップ・近いブランド） |
| `GET /api/shops` / `GET /api/shops/{seller_id}` | ショップ一覧 / ショップ詳細（取扱ブランド） |
| `GET /api/storage` / `GET /health` | 保存件数 / 稼働確認 |

詳しくは http://127.0.0.1:8000/docs

## データの保存（ローカルDB）

- 収集した API のレスポンスは、生JSONを `data/raw/yahoo/<日付>/` に書き出し、商品ごとに `raw_products`（RAW）へ保存する。画面は加工済みの `products` だけを読む
- RAW・加工済みの商品と生JSONは自動では削除しない（2026-12-11 ユーザー判断。`RETENTION_DAYS=0`。1以上にするとその日数で削除）。同じ商品の判定記録（`group_decisions`）だけはユーザー判断で180日
- 設定: `.env` の `POSTGRES_PASSWORD`（必須）、`CACHE_TTL_HOURS`（既定24）、`RETENTION_DAYS`（既定0＝自動で削除しない）
- 一時的に外部へ共有するときは `.env` に `BASIC_AUTH_USER` / `BASIC_AUTH_PASSWORD` を入れると Basic 認証がかかる（`/health` は除く）

```bash
scripts/backup_db.sh                                                # DB のバックアップ（data/backups。7日で削除）
docker compose run --rm app python -m collection ingest-raw         # 生JSONから RAW を作り直す（API は呼ばない）
docker compose run --rm app python -m collection maintenance --apply # 期限切れデータを今すぐ削除
docker compose down -v                                     # DBのデータも含めてすべて削除（data/raw は手動で削除）
```

## 認証情報の扱い

- Client ID は `.env` だけに書く。ソースコード・テスト・ログ・イメージには含めない。
- リクエストURL（`appid` を含む）はログにも例外にも出さない。
- 未設定のまま実行すると `YAHOO_CLIENT_ID が設定されていません` というエラーで止まる。

## データの扱い

- 規約に保存についての記載がないため、ユーザー判断で「ローカルのみ」とし、2026-12-11 から自動削除をやめた（`docs/terms-of-use.md`）。Git や外部には送らない。
- UIを作る場合は、Yahoo! のクレジット表示（`Webサービス by Yahoo! JAPAN` → https://developer.yahoo.co.jp/sitemap/）が必要。

<!-- Begin Yahoo! JAPAN Web Services Attribution Snippet -->
Webサービス by Yahoo! JAPAN （https://developer.yahoo.co.jp/sitemap/）
<!-- End Yahoo! JAPAN Web Services Attribution Snippet -->
