#!/bin/sh
# DB のバックアップ（pg_dump の custom 形式）を data/backups に作る。ローカルだけ・Git 管理外。
#   scripts/backup_db.sh                 # fashion_search（本番）
#   scripts/backup_db.sh <DB名>          # 別の DB（復元の確認用など）
# バックアップには API 由来のデータが入るので、保持期限（7日）で自動削除される
# （python -m collection maintenance --apply、Web アプリの定期削除）。
# 認証情報は表示しない（db コンテナ内の環境変数を使う）。
set -eu
DB="${1:-fashion_search}"
cd "$(dirname "$0")/.."
mkdir -p data/backups
umask 077
TS=$(date -u +%Y%m%dT%H%M%SZ)
OUT="data/backups/${DB}-${TS}.dump"
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" --format=custom "$1"' _ "$DB" > "$OUT.part"
# 読めることを確かめてから名前を確定する
docker compose exec -T db pg_restore --list < "$OUT.part" > /dev/null
mv "$OUT.part" "$OUT"
echo "$OUT"
