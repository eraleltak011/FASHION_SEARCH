# アーキテクチャ（Phase 0）

## 構成

```
compose.yaml ── app（python:3.12-slim、非root uid 10001）
             │   ├─ FastAPI（/ 検索画面, /api/search, /api/options, /api/storage, /health）127.0.0.1:8000 のみに公開
             │   └─ scripts/*.py（docker compose run --rm app python ...）
             └── db（postgres:18.7-alpine。ポート非公開、volume pgdata）

検索の流れ: DBに24時間以内の同じ条件の結果がある → それを返す
            ない／「最新を取得」 → Yahoo! API → data/raw/ に生JSONを書き出す → そのファイルから DB に保存 → 返す
app/
├─ config.py          環境変数 → Settings（Client ID は SecretStr）
├─ logging_setup.py   ログ設定と Client ID の伏せ字フィルタ
├─ providers/
│   ├─ base.py        SearchQuery / SearchResult / 例外 / ProductProvider(Protocol)
│   └─ yahoo.py       Yahoo v3 クライアント（レート制御・再試行・型検証・正規化）
├─ models/product.py  正規化後の商品モデル
├─ extraction.py      名前・説明文から素材・生地構造・実寸を抽出する簡易ルール
├─ normalize.py       hit → Product（構造化項目 + 説明文からの抽出）
├─ storage/
│   ├─ schema.sql     search_requests / products / search_results
│   ├─ raw_store.py   生JSONの書き出し・読み込み・期限切れ削除
│   ├─ repository.py  PostgreSQL（psycopg 3、ORMなし）
│   └─ service.py     DB → なければ API → 生JSON → DB
└─ static/            検索画面（index.html / app.js / style.css。ビルド不要の素のJS）
```

## 設計判断と理由

| 判断 | 理由 |
|---|---|
| Provider は `Protocol` と、例外・検索条件の共通型だけにした | 楽天を追加するときに `providers/rakuten.py` を足すだけで済む。今回は1社だけなので、基底クラスやレジストリは作らない |
| HTTPは同期の `httpx.Client` で直列に送る | 公式の上限が1クエリ/秒で、並列にする意味がない。コードも単純になる |
| リクエスト間隔の既定を1.5秒にし、1.0秒未満は拒否する | 公式の上限を超えないようにするため |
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
| 生JSONをまずファイルに書き出し、そのファイルからDBのレコードを作る | 抽出ルールを改良したときに、API を呼ばずに `scripts/ingest_raw.py` で作り直せるようにするため |
| products には正規化結果（jsonb）と API の hit（jsonb）を両方保存する | 表示はそのまま使い、再抽出は raw_hit から行えるようにするため |
| 保持7日・再利用24時間で、起動中に1時間ごとに削除する | ユーザー判断。価格や在庫が古くなりすぎないようにし、規約が未確定な保存を最小限にするため |
| DBのポートはホストに公開せず、テストは別のDB（fashion_search_test）を使う | 最小権限にするため、また本番データを壊さないため |
| コンテナは `read_only` + `cap_drop: ALL` + `no-new-privileges`、ポートは127.0.0.1にだけバインド、Dockerソケットはマウントしない | 要件どおり最小権限にするため |
| `.env` は compose の `env_file` で実行時に注入し、`.dockerignore` でイメージから除外する | 認証情報をイメージに含めないため。将来はクラウドのシークレット管理から環境変数として注入すればよく、コードは変えなくて済む |
| 依存のバージョンは pyproject に固定し、Dockerfile では pyproject から requirements を生成する | 定義を1か所にまとめるため。ロックツール（uv など）は Phase 0 では入れない |

## 将来の拡張ポイント

- 楽天: `providers/rakuten.py` に `ProductProvider` を満たすクラスを足す。`to_product` 相当の写像も用意する。
- DB: 保存条件が確定したら PostgreSQL を compose に追加する。`Product` をそのままテーブル設計の土台にできる。
- 抽出: `extraction.py` はルールベースの試作。本番では、店舗ごとのテンプレート対応と表形式の解析が必要（`api-investigation.md` を参照）。

## 独自カテゴリ（2026-12-10 追加）
- 定義: `config/category_master.yaml`（カテゴリ階層・変換ルール）。取得元のカテゴリ体系には準拠しない
- 変換: 取り込み時（`app/normalize.py` → `app/category_master.py`）
  1. `exclude_genre`: 下着・水着・着物などは other
  2. `genre_rules`: 取得元のカテゴリ名（葉 → 親の順）で決める。メンズ/レディースは同じカテゴリになる
  3. `keyword_rules`: 商品名（ブランド名と読みは除く）で「その他」を詳細化し、該当する他カテゴリも `own_category_ids` に追加
  4. 性別は別項目（`gender`: men/women/unisex/null）
- 保存: `products.own_category_id` / `own_category_ids`（GIN索引）/ `gender`。product JSON にも `own_category.matched_by`（根拠）を持つ
- 検索: 独自カテゴリ → Yahoo! カテゴリID（配下がすべて該当する場合は親IDにまとめる。60件まで）で API を絞り、結果を `own_category_ids` で再度絞る
- マスタ変更後は `scripts/reclassify.py`（DB の raw_hit から再変換。API は呼ばない）
