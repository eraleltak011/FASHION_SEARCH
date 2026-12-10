#!/bin/sh
# バックアップと復元の手順を、架空のデータだけの使い捨て DB で確かめる（本番の DB には触れない）。
#   1. fashion_search_backupcheck を作り、スキーマと架空の商品を入れる
#   2. scripts/backup_db.sh でバックアップ → scripts/restore_db.sh で fashion_search_restorecheck に復元
#   3. 主なテーブルの件数と中身のハッシュを比べる → 使い捨て DB とバックアップを消す
set -eu
cd "$(dirname "$0")/.."
SRC=fashion_search_backupcheck
DST=fashion_search_restorecheck
psql_db() { docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -v ON_ERROR_STOP=1 -q -tA -d "$1"' _ "$1"; }
cleanup() {
  for d in "$SRC" "$DST"; do
    docker compose exec -T db sh -c 'dropdb -U "$POSTGRES_USER" --if-exists "$1"' _ "$d"
  done
}
cleanup
docker compose exec -T db sh -c 'createdb -U "$POSTGRES_USER" "$1"' _ "$SRC"
psql_db "$SRC" < app/storage/schema.sql
psql_db "$SRC" <<'SQL'
INSERT INTO products (source, source_product_id, product, raw_hit, first_seen_at, fetched_at, price, group_id)
SELECT 'yahoo', 'shop-x_shop-x_' || i, jsonb_build_object('source', 'yahoo', 'product_name', '架空の商品 ' || i),
       jsonb_build_object('code', 'shop-x_' || i, 'name', '架空の商品 ' || i), now(), now(), 1000 + i, NULL
FROM generate_series(1, 50) AS i;
INSERT INTO raw_products (provider, product_id, external_shop_id, external_product_code, raw_json,
    content_hash, market_hash, first_seen_at, last_seen_at, fetched_at)
SELECT 'yahoo', 'shop-x_shop-x_' || i, 'shop-x', 'shop-x_' || i, jsonb_build_object('code', 'shop-x_' || i),
       md5(i::text), md5((i * 2)::text), now(), now(), now()
FROM generate_series(1, 50) AS i;
INSERT INTO group_decisions VALUES ('yahoo:a', 'yahoo:b', 'same', 'user', '架空', now());
INSERT INTO legacy_migration (source, source_product_id, legacy_fetched_at, raw_hit_hash, copy_status, copied_at)
VALUES ('yahoo', 'shop-x_shop-x_1', now(), md5('x'), 'copied', now());
SQL
FILE=$(scripts/backup_db.sh "$SRC")
scripts/restore_db.sh "$FILE" "$DST" > /dev/null
CHECK="SELECT 'products', count(*), md5(string_agg(source_product_id || product::text || coalesce(raw_hit::text, ''), ',' ORDER BY source_product_id)) FROM products
UNION ALL SELECT 'raw_products', count(*), md5(string_agg(product_id || raw_json::text || content_hash, ',' ORDER BY product_id)) FROM raw_products
UNION ALL SELECT 'group_decisions', count(*), md5(string_agg(a_key || b_key || decision, ',')) FROM group_decisions
UNION ALL SELECT 'legacy_migration', count(*), md5(string_agg(source_product_id || raw_hit_hash, ',')) FROM legacy_migration;"
A=$(echo "$CHECK" | psql_db "$SRC")
B=$(echo "$CHECK" | psql_db "$DST")
cleanup
rm -f "$FILE"
echo "$A"
if [ "$A" = "$B" ]; then
  echo "OK: バックアップから復元した DB の中身が一致"
else
  echo "NG: 一致しません"
  echo "$B"
  exit 1
fi
