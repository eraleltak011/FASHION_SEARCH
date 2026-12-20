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
  # ほかの収集・加工と重なったら（終了コード 3）、30分おきに3回までやり直す。
  # それでも重なるなら次の日に回す（2026-12-21。それまでは1回重なると丸1日見送っていた）
  try=0
  while true; do
    echo "$(date -u +%FT%TZ) start collect-all" >> "$log"
    python -m collection collect-all >> "$log" 2>&1
    code=$?
    echo "$(date -u +%FT%TZ) exit $code" >> "$log"
    try=$((try + 1))
    if [ "$code" -ne 3 ] || [ "$try" -gt "${COLLECT_RETRIES:-3}" ]; then break; fi
    echo "$(date -u +%FT%TZ) locked. retry $try in ${COLLECT_RETRY_SEC:-1800}s" >> "$log"
    sleep "${COLLECT_RETRY_SEC:-1800}"
  done
  if [ "$code" -eq 4 ]; then
    echo "認証エラー（401/403）。Client ID を確かめてから docker compose --profile scheduler restart scheduler" >> "$log"
    while true; do sleep 86400; done
  fi
done
