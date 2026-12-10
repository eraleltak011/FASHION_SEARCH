---
name: resolve-groups
description: 重複まとめ（同じ商品の複数店舗の出品）の未確定候補を確認し、同じ商品かどうかを判断して記録する。「重複候補を片付けて」「同じ商品の判定」「/resolve-groups」で使う。Yahoo! API は呼ばない。
---

# 重複まとめの未確定候補を判断する

自動でまとめられるもの（JAN一致・型番一致・商品名の型番＋名前がほぼ同じ）は
`scripts/group_products.py` が済ませている。ここでは残った「未確定の候補」だけを判断する。

## 手順

1. **候補を出す**（スコアの高い順）
   `docker compose run --rm app python scripts/group_review.py list --limit 30`
   続きは `--offset 30` など。件数が多いときは1回30〜50組ずつ進める。

2. **組ごとに判断する**。根拠は表示された情報だけ（商品名・型番・価格・店舗・URL）。
   - **same（同じ商品）**: 型番が同じで色コードだけ違う／同じ商品名で店の装飾語だけ違う／
     色違い（ユーザー判断: 同じ型番の色違いは同じグループにする）
   - **different（別の商品）**: 型番・品番が違う／プリント・柄・素材・丈・モデル年が違う／
     片方が別注・コラボ・セットアップの片方・キッズなど
   - **迷うものは判断しない**（記録せず残す）。推測で same にしない。
   - 商品ページを開いて確かめたりはしない（API・外部アクセスなし）。

3. **まとめて記録する**。1行に `A B same|different 理由` のファイルを scratchpad に作り、
   `docker compose run --rm -T app python scripts/group_review.py decide-file - < <ファイル>`
   （`--by claude` が既定。ユーザーが判断したものは `--by user`）

4. **反映する**
   `docker compose run --rm app python scripts/group_products.py`
   判断記録は再実行しても残る（group_decisions、180日で削除）。一度判断した組は二度と候補に出ない。

5. **報告する**（日本語で）: 判断した件数（same / different / 保留）、残りの候補数、
   判断に迷ったパターン（ルールにできそうなら app/grouping.py の改善案として挙げる）。

## ルールを直したいとき
同じ理由の判断が何十件も続くなら、判断を積むより `app/grouping.py` のルールを直す。
変更したら `tests/test_grouping.py` に架空の例を足し、テスト → `group_products.py` を再実行して
候補数とまとめ数の変化を確認する。
