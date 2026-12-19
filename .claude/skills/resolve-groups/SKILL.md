---
name: resolve-groups
description: 重複まとめ（同じ商品の複数店舗の出品）の未確定候補を確認し、同じ商品かどうかを判断して記録する。「重複候補を片付けて」「同じ商品の判定」「/resolve-groups」で使う。Yahoo! API は呼ばない。
---

# 重複まとめの未確定候補を判断する

自動でまとめられるもの（JAN一致・型番一致・商品名の型番＋名前がほぼ同じ・色の語だけ違う名前＋同じ価格）は
`python -m collection group` が済ませている。ここでは残った「未確定の候補」だけを判断する。

## 手順

1. **候補を出す**（スコアの高い順）
   `docker compose run --rm app python -m collection review list --type grouping --limit 30`
   続きは `--offset 30` など。件数が多いときは1回30〜50組ずつ進める。
   出力の `items[].id` / `input_hash` / `input`（両方の商品の情報）と `output_format` を使う。

2. **組ごとに判断する**。根拠は表示された情報だけ（商品名・型番・価格・店舗・URL）。
   - **same（同じ商品）**: 型番が同じで色コードだけ違う／同じ商品名で店の装飾語だけ違う／
     色違い（ユーザー判断: 同じ型番の色違いは同じグループにする）
   - **different（別の商品）**: 型番・品番が違う／プリント・柄・素材・丈・モデル年が違う／
     片方が別注・コラボ・セットアップの片方・キッズなど
   - **迷うものは判断しない**（書かずに残す）。推測で same にしない。
   - 商品ページを開いて確かめたりはしない（API・外部アクセスなし）。

3. **まとめて記録する**。scratchpad に JSON の配列を作る:
   `[{"id": "<list の id>", "input_hash": "<list の input_hash>", "decision": "same", "note": "理由"}]`
   `docker compose run --rm -T app python -m collection review apply - < <ファイル>`
   （`--by llm` が既定。ユーザーが判断したものは `--by user`）
   入力ハッシュが違う（判断の後に商品が変わった）・同じ判断の二重登録・人の判断の上書きは、
   `rejected` / `duplicate` として返る。

4. **反映する**
   `review apply` が受け付けたら重複まとめも作り直す（2026-12-19 から。`--no-group` で止められる）。
   判断記録は再実行しても残る（group_decisions、180日で削除）。一度判断した組は二度と候補に出ない。
   「別」と判断した組は、ほかの商品を介した連鎖でも同じグループにならない。

5. **報告する**（日本語で）: 判断した件数（same / different / 保留）、残りの候補数、
   判断に迷ったパターン（ルールにできそうなら app/grouping.py の改善案として挙げる）。

## ルールを直したいとき
同じ理由の判断が何十件も続くなら、判断を積むより `app/grouping.py` のルールを直す。
変更したら `tests/test_grouping.py` に架空の例を足し、テスト → `python -m collection group --force` を
実行して候補数とまとめ数の変化を確認する。
