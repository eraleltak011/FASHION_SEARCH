#!/bin/sh
# 毎日1回 collect-all（Yahoo!・カラーミー・商品詳細 → 加工 → 重複まとめ）を回す。
# compose の scheduler から起動する（2026-12-20 ユーザー判断で定期実行を始めた）。
#   COLLECT_AT_UTC: 回す時刻（UTC の時。既定 19 = 日本時間 4時）。起動した直後には回さない
#   ログ: data/logs/collect-all.log（Git 管理外。Client ID は出ない）
# 終了コード 4（401/403）のときは、Client ID を確かめるまで次の回を回さない（AGENTS.md）。
set -u
hour=${COLLECT_AT_UTC:-19}
log=/app/data/logs/collect-all.log
mkdir -p "$(dirname "$log")"
while true; do
  now=$(date -u +%s)
  wait=$(( (hour * 3600 - now % 86400 + 86400) % 86400 ))
  [ "$wait" -eq 0 ] && wait=86400
  echo "$(date -u +%FT%TZ) next run in ${wait}s" >> "$log"
  sleep "$wait"
  echo "$(date -u +%FT%TZ) start collect-all" >> "$log"
  python -m collection collect-all >> "$log" 2>&1
  code=$?
  echo "$(date -u +%FT%TZ) exit $code" >> "$log"
  if [ "$code" -eq 4 ]; then
    echo "認証エラー（401/403）。Client ID を確かめてから docker compose --profile scheduler restart scheduler" >> "$log"
    while true; do sleep 86400; done
  fi
done
