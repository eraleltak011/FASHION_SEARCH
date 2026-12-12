# AGENTS.md

このリポジトリで作業するエージェント・開発者向けのルールです。

## 必ず守ること
- `YAHOO_CLIENT_ID` などの認証情報をコード・テスト・ログ・ドキュメント・コミットに含めない。値を画面に再表示しない（`cat .env` もしない）。
- Yahoo! へのリクエストURLには `appid` が含まれる。URLや httpx の例外をそのままログ・例外に出さない（`raise ... from None`）。
- 実APIのレスポンスはローカルの `data/raw/` と PostgreSQL にだけ保存する（2026-12-11 ユーザー判断: 自動では削除せずローカルに残す。`RETENTION_DAYS=0`）。Git・外部サービスには入れない。保持の扱いを変えるときはユーザーに確認する。
- Yahoo! の API は直列で、間隔3秒以上（`config/collection.yaml`。コードが3秒未満を拒否する。2026-12-10 に1.5秒で 429 が続いたため）。大量取得や並列リクエストはしない。
  - 例外: カラーミーショップの店舗ページ（`collection/colorme/`）は、同じ店舗へ1秒以上・店舗ごとに並列（2026-12-10 ユーザー判断）。robots.txt に従う。
  - 例外: Shopify の店舗（`collection/shopify/`）も、同じ店舗へ1秒以上・店舗ごとに並列。今の設定は3秒（2026-12-11、MAIDEN で 429 が続いたため。`config/shopify_shops.yaml`）。robots.txt に従う。
- 自動テストでは実APIを呼ばない。respx のモックと架空のフィクスチャを使う。
- 取得できない情報は推測せず、None / "unknown" にする。商品全体の在庫からサイズ別の在庫を推測しない。
- ユーザーの許可なく push や公開をしない。有料サービスを契約しない。

## コマンド
- テスト: `docker compose run --rm app pytest`（DBテストは fashion_search_test を使う。本番DBに触れない）
- Lint: `docker compose run --rm --no-deps app ruff check . && docker compose run --rm --no-deps app ruff format --check .`
- 疎通確認: `docker compose run --rm app python scripts/check_connection.py`

## 構成
- 取得元ごとの処理は `app/providers/<name>.py` に分ける。共通の型は `app/providers/base.py`。
- Web アプリは `app/`、収集・加工の基盤は `collection/`（`python -m collection`）。
- 正規化後のモデルは `app/models/product.py`。素材と生地構造は別の項目として扱う。

## 収集作業
- 商品収集を行う前に `docs/local/collection-policy.md`（ローカル専用・Git管理外）を読む。ファイルがない環境では収集を行わず、ユーザーに確認する。
- 収集・加工・判断の作業は `collection/AGENTS.md` だけを読めば進められる（Web の画面・CSS・JS は読まなくてよい）。
- 収集基盤（`collection/`）から `app.main`（Web）を import しない。
