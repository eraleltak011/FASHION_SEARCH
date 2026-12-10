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

## 商品の収集（裏側の処理）

収集の方針（対象・間隔・保存ルール）はローカル専用のメモ `docs/local/collection-policy.md`（Git 管理外）にあります。収集する前に必ず読んでください。

```bash
docker compose run --rm app python scripts/collect.py            # マスタの店舗 × ブランド
docker compose run --rm app python scripts/collect_keywords.py   # Yahoo! にブランドIDがないブランドを名前で
docker compose run --rm app python scripts/reclassify.py         # 保存データからカテゴリ・寸法・色・セール等を作り直す（API は呼ばない）
docker compose run --rm app python scripts/group_products.py     # 同じ商品のまとめを作り直す（API は呼ばない）
```

- API は1件ずつ直列、間隔は最低3秒。24時間以内に取得済みの条件はスキップ
- 未確定の「同じ商品かもしれない」組は `/resolve-groups` スキル（`scripts/group_review.py`）、寸法の読み取り改善は `/improve-extraction` スキル

## 検索画面

http://127.0.0.1:8000/ を開く。PC は左に検索条件を常設、スマホは「絞り込み」から左のドロワーで開く。

- **検索条件**（すべてサーバー側で、保存済みの全商品に適用）
  - キーワード、性別、独自カテゴリ（`config/category_master.yaml`）、ブランド、ブランド未登録のみ、価格、セール、ショップ、新品/中古、在庫あり、同じ商品をまとめる
  - **素材・生地・カラー・実寸** は商品説明文からの抽出値で判定する。結果は「一致」と「判定不可（情報が読み取れない）」に分け、判定不可は一覧の下に別枠で表示する。不一致は出さない
  - **実寸** はカテゴリで項目が変わる（パンツ: ウエスト・股上・股下・わたり幅・裾幅 / トップス・アウター: 着丈・身幅・肩幅・袖丈）。下限・上限・範囲を指定でき、**複数の項目は同じサイズがすべて満たすときだけ一致**。カードに一致したサイズと実寸を出す
  - 同じ商品をまとめるときは、条件で判定したあとでまとめ、一致した出品の最安を代表にする
- 選択中の条件は一覧の上にチップで表示（個別解除・すべて解除）。条件は URL に入るので、再読み込み・戻る・URL の共有で同じ結果になる
- **ブランド選択**: 英語名・日本語名・別名で検索（ひらがな/カタカナ・全角半角の違いは無視）、タグで絞り込み、表示中をまとめて選択/解除、☆でお気に入り、件数表示。タグのブランドをすべて選ぶと URL・API には `brand_tag` 1つで送る
- **商品詳細**（カードを押すとパネルで開く。戻ると一覧の条件・スクロール位置・読み込み済みのページはそのまま）: 型番、素材・混率、生地、カラー、サイズ別実寸（条件に一致したサイズを強調）、抽出の根拠、取得日時、同じ商品の取扱ショップと価格、ショップのページへのリンク
- **ブランド発見**（下部ナビ・ヘッダーの「ブランド」）と **お気に入り**（商品・ブランド）。お気に入りはこの端末のブラウザ（localStorage）にだけ保存し、商品データは保存期間（7日）を過ぎると表示できない
- サイズ別の在庫は取得できないため、在庫は「商品全体」として表示し、購入できるサイズとは断定しない
- 画面下部に Yahoo! のクレジットを表示している

API（すべて保存データのみ。Yahoo! API は呼ばない）:

| エンドポイント | 内容 |
|---|---|
| `GET /api/search` | 検索。`verdict`=match/unknown、実寸は `waist_min` / `hem_max` のように `<項目>_min` / `<項目>_max`、ブランドは `brand`（正式名・複数可）/ `brand_tag` |
| `GET /api/products/{id}` | 商品詳細と同じ商品の出品一覧 |
| `GET /api/products?ids=a,b` | ID の商品（お気に入り表示用、最大100件） |
| `GET /api/groups/{id}` | 同じ商品の出品一覧 |
| `GET /api/options` / `GET /api/categories` | ブランド（別名・タグ・件数）・ショップ / 独自カテゴリと件数 |
| `GET /api/storage` / `GET /health` | 保存件数 / 稼働確認 |

詳しくは http://127.0.0.1:8000/docs

## データの保存（ローカルDB）

- 収集した API のレスポンスは、まず生JSONを `data/raw/yahoo/<日付>/` に書き出し、そこから PostgreSQL のレコードを作る
- 7日を過ぎたDBレコードと生JSONは自動で削除する（起動中は1時間ごと）。同じ商品の判定記録（`group_decisions`）だけはユーザー判断で180日
- 設定: `.env` の `POSTGRES_PASSWORD`（必須）、`CACHE_TTL_HOURS`（既定24）、`RETENTION_DAYS`（既定7）
- 一時的に外部へ共有するときは `.env` に `BASIC_AUTH_USER` / `BASIC_AUTH_PASSWORD` を入れると Basic 認証がかかる（`/health` は除く）

```bash
docker compose run --rm app python scripts/ingest_raw.py   # 生JSONからDBを作り直す（API は呼ばない）
docker compose run --rm app python scripts/purge.py        # 期限切れデータを今すぐ削除
docker compose down -v                                     # DBのデータも含めてすべて削除（data/raw は手動で削除）
```

## 認証情報の扱い

- Client ID は `.env` だけに書く。ソースコード・テスト・ログ・イメージには含めない。
- リクエストURL（`appid` を含む）はログにも例外にも出さない。
- 未設定のまま実行すると `YAHOO_CLIENT_ID が設定されていません` というエラーで止まる。

## データの扱い

- 規約に保存についての記載がないため、ユーザー判断で「ローカルのみ・7日で削除」としている（`docs/terms-of-use.md`）。Git や外部には送らない。
- UIを作る場合は、Yahoo! のクレジット表示（`Webサービス by Yahoo! JAPAN` → https://developer.yahoo.co.jp/sitemap/）が必要。

<!-- Begin Yahoo! JAPAN Web Services Attribution Snippet -->
Webサービス by Yahoo! JAPAN （https://developer.yahoo.co.jp/sitemap/）
<!-- End Yahoo! JAPAN Web Services Attribution Snippet -->
