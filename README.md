# fashion-search（Phase 0: Yahoo!ショッピングAPI検証）

国内ファッションブランドとセレクトショップの商品を横断検索する、個人向けアプリの技術検証です。
Phase 0 ではローカルの Docker 上で Yahoo!ショッピング 商品検索API v3 との疎通を確認し、どんなデータが取れるかを調べます。

- 検証結果: [docs/api-investigation.md](docs/api-investigation.md)
- API仕様メモ: [docs/api-specification.md](docs/api-specification.md)
- 規約の確認: [docs/terms-of-use.md](docs/terms-of-use.md)
- 設計: [docs/architecture.md](docs/architecture.md)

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
docker compose ps            # STATUS が healthy になること
curl -s http://127.0.0.1:8000/health
curl -s 'http://127.0.0.1:8000/search?q=STILL%20BY%20HAND%20パンツ&condition=new&in_stock=true&results=5'
docker compose logs
docker compose restart
docker compose down

# 疎通確認（1リクエスト）
docker compose run --rm app python scripts/check_connection.py

# ブランド・店舗・品質・シナリオの調査（約28リクエスト、間隔1.5秒、直列。約1分）
# ※同じURLを短時間に再送すると 429 で一定時間ロックされる。再実行は10分以上空けること
docker compose run --rm app python scripts/investigate_products.py
#   --samples 5 を付けると、説明文の抜粋を標準出力に表示する（保存はしない）

# テスト（実APIは呼ばない）と Lint
docker compose run --rm app pytest        # DBテストはテスト用DB（fashion_search_test）を使う
docker compose run --rm --no-deps app ruff check .
docker compose run --rm --no-deps app ruff format --check .
```

## 検索画面

http://127.0.0.1:8000/ を開く。

- **検索条件**（Yahoo! API で絞り込む）: キーワード、ブランド（API で確認できた brand_id のみ選べる。複数選ぶと OR 検索）、**性別・独自カテゴリ（カテゴリ → 詳細カテゴリ）**、店舗、新品/中古、並び順、価格、在庫ありのみ
  - カテゴリは **独自カテゴリマスタ `config/category_master.yaml`** で定義する（Yahoo! のカテゴリ体系には準拠しない。メンズ/レディースは1つにまとめ、性別は別項目）
  - 取り込み時に、取得元のカテゴリ名と商品名から独自カテゴリへ変換する（`app/category_master.py`）。各商品に、どのルールで決めたか（`matched_by`）を残す
  - 検索時は独自カテゴリを Yahoo! のカテゴリIDに変換して API で絞り込み、さらに結果を独自カテゴリで絞る（当てはまらず除外した件数を画面に表示）
  - マスタを編集したら、API を呼ばずに保存済みデータを再変換し、アプリを再起動する:
    ```bash
    docker compose run --rm app python scripts/reclassify.py
    docker compose restart app
    ```
  - Yahoo! のカテゴリ一覧（変換用）は `config/yahoo_categories.yaml`。更新するには（約46リクエスト。再実行は10分以上あける）:
    ```bash
    docker compose run --rm app python scripts/fetch_categories.py --out data/categories.yaml
    mv data/categories.yaml config/yahoo_categories.yaml
    ```
- **取得後の絞り込み**（説明文から抽出した値で、取得済みの結果を絞り込む）: 素材、生地、カラー、裾幅、わたり幅。情報が取れなかった商品は「条件判定不可」の印を付けて表示する（チェックを外すと非表示）
- 商品画像は API が返す画像URL（300px）を直接表示する。画像もURLも保存しない。チェックを外すと非表示
- 同じ条件の検索は30秒あける（Yahoo! API の一時ロックを防ぐため、Yahoo! に送らずに止める）
- 画面下部に Yahoo! のクレジットを表示している

API: `GET /api/search`（検索。`category`=独自カテゴリID、`gender`=men/women）、`GET /api/categories`（独自カテゴリ階層と保存済み件数）、`GET /api/options`（ブランド・店舗の選択肢）、`GET /api/storage`、`GET /health`。詳しくは http://127.0.0.1:8000/docs

## データの保存（ローカルDB）

- 検索結果は API から取得すると、まず生JSONを `data/raw/yahoo/<日付>/` に書き出し、そこから PostgreSQL のレコードを作る
- 同じ条件の検索は、保存から24時間以内ならDBから返す（API を呼ばない）。画面の「最新を取得」で取り直せる
- 7日を過ぎたDBレコードと生JSONは自動で削除する（起動中は1時間ごと）
- 設定: `.env` の `POSTGRES_PASSWORD`（必須）、`CACHE_TTL_HOURS`（既定24）、`RETENTION_DAYS`（既定7）

```bash
docker compose run --rm app python scripts/ingest_raw.py   # 生JSONからDBを作り直す（API は呼ばない。抽出ルールの改良後に）
docker compose run --rm app python scripts/purge.py        # 期限切れデータを今すぐ削除
curl -s http://127.0.0.1:8000/api/storage                  # 保存件数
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
