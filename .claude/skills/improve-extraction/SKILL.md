---
name: improve-extraction
description: 商品説明文からのサイズ別寸法の読み取り（app/extraction.py）を、保存済みデータの取りこぼしを見ながら改善する。「寸法の取りこぼしを減らして」「寸法抽出を改善」「/improve-extraction」で使う。Yahoo! API は呼ばない。
---

# 寸法抽出の改善

保存済みの説明文（DBの raw_products）だけを使い、読み取りルールを足して再処理する。API は呼ばない。

## 手順

1. **現状を測る**
   `docker compose run --rm app python scripts/eval_extraction.py --misses 2`
   カバー率、サイズ不明の件数、「サイズ順に値が並ばない」件数、店舗ごとの取りこぼし例を見る。

2. **取りこぼしを分類する**
   取りこぼしの多い店舗から順に、書き方のパターンを分ける。
   - 本文の説明文中の語（「股下を約2cm長く」「ゆったりした身幅」）→ 寸法ではない。対応しない。
   - 「実寸は画像参照」など、文字で書かれていない → 取れない。対応しない（推測で埋めない）。
   - 書き方のパターン（表の区切り、サイズ見出しの書き方、項目名の別名）→ ルール追加の対象。

3. **ルールを足す**（`app/extraction.py`）
   - 項目名の別名 → `MEASURE_KEYS`
   - 保存しないが表の列として出てくる項目（ヒップ・ヒザ幅など）→ `_SKIP_KEYS`（列ずれ防止）
   - サイズ見出し → `SIZE_LABEL` / `_SIZE_PATTERNS`
   - 表形式 → `extract_table_rows`（横） / `extract_table_columns`（縦）
   - ありえない値は `_RANGE` で弾く。迷う値は捨てる（None のまま）。

4. **テストを書く**（`tests/test_extraction_tables.py`）
   実データの文面をそのまま貼らず、数値や商品名を変えた架空の例文にする。誤読しやすい例
   （本文の説明、列ずれ）は「読まない」ことを確かめるテストも足す。

5. **確認する**
   - `docker compose run --rm -e YAHOO_CLIENT_ID= app pytest -p no:cacheprovider`
   - lint（AGENTS.md のコマンド）
   - もう一度 `eval_extraction.py`。カバー率が上がり、「値が並ばない」件数が増えていないこと。
     新しく読めた例をいくつか目で見て、列ずれ・桁違いがないこと。

6. **DBに反映する**
   `docker compose run --rm app python -m collection process`
   `app/extraction.py` を変えると加工ルールのバージョンが変わるので、全件が機械で加工し直される
   （LLM は使わない）。収集と同時には動かない（排他制御。終了コード 3 なら少し待つ）。
   機械で読めるようになった項目は、LLM の判断より優先される。
   判断待ちの件数の変化は `python -m collection review status` で見る。

7. **報告する**（日本語で）：改善前後のカバー率、追加したパターン、取れないと判断したもの。

## 守ること
- 推測で値を埋めない。サイズが特定できない値は「不明」サイズか、捨てる。
- 商品全体の在庫からサイズ別の在庫を推測しない。
- 説明文の実文は Git に入れない（テストは架空の例文）。
