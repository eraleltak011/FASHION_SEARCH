"""廃止（2026-12-10）。保存済みデータの一度きりの掃除（products.raw_hit を読む旧方式）。

収集基盤（collection/）に移ったため、誤って実行しても何もしない。代わりのコマンド:
  掲載しなくなった商品の確認・削除: python -m collection maintenance [--apply --remove-unpublished]
  保持期限を過ぎたデータの削除:     python -m collection maintenance --apply
"""

import sys

if __name__ == "__main__":
    print(
        "scripts/cleanup_stored.py は廃止しました。代わりに "
        "`python -m collection maintenance`（dry-run）→ "
        "`--apply --remove-unpublished` を使ってください。",
        file=sys.stderr,
    )
    sys.exit(1)
