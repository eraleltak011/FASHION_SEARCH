#!/bin/sh
# バックアップを「新しい DB」に復元する（既存の DB は上書きしない）。
#   scripts/restore_db.sh data/backups/fashion_search-<日時>.dump fashion_search_restore
# 本番に戻す手順（DB の入れ替え）は collection/README.md の「移行の復旧」を参照。
set -eu
FILE="$1"
TARGET="$2"
case "$TARGET" in
  fashion_search) echo "本番の DB 名には直接復元しません。別名に復元してから入れ替えてください" >&2; exit 1;;
  *[!a-z0-9_]*|"") echo "DB 名は英小文字・数字・_ だけ" >&2; exit 1;;
esac
cd "$(dirname "$0")/.."
EXISTS=$(docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '"'"'$1'"'"'"' _ "$TARGET" | tr -d '[:space:]')
if [ "$EXISTS" = "1" ]; then
  echo "DB $TARGET は既にあります（上書きしません）" >&2
  exit 1
fi
docker compose exec -T db sh -c 'createdb -U "$POSTGRES_USER" "$1"' _ "$TARGET"
docker compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" --no-owner --exit-on-error -d "$1"' _ "$TARGET" < "$FILE"
echo "restored into $TARGET"
