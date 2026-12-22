#!/bin/bash
# 上游价目实时探测（root crontab 每 2 分钟）：digest 变了才跑全量同步。
# 与每小时 :05 的兜底同步共用 /tmp/relay-price-sync.lock，避免两个同步同时写渠道。
# 2026-11-30：灵鲸分时价在整点边界切换，原来每小时同步最多滞后 59 分钟；这里让边界后的
# 变更在 2–3 分钟内生效。digest 只在全量同步成功后更新，失败下一轮会自动重试。
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT" || exit 1
set -a
. /etc/relay/tokease.env
set +a

DIGEST_FILE="$ROOT/deploy/data/sync_digest.txt"
D=$(python3 ops/watch_upstream.py --upstream https://tokease.cn --print) || {
  echo "[$(date '+%F %T')] 探测失败（拉取/解析上游价目出错）"
  exit 1
}
if [ -f "$DIGEST_FILE" ] && [ "$(cat "$DIGEST_FILE")" = "$D" ]; then
  exit 0
fi

echo "[$(date '+%F %T')] 上游价目有变化，触发同步 ($D)"
flock -xn -E 99 /tmp/relay-price-sync.lock "$ROOT/ops/hourly_sync.sh"
rc=$?
if [ "$rc" -eq 0 ]; then
  if [ -f "$DIGEST_FILE" ] && [ "$(cat "$DIGEST_FILE")" = "$D" ]; then
    echo "[$(date '+%F %T')] 同步完成"
  else
    echo "[$(date '+%F %T')] 同步完成但 digest 不是本次探测值（可能同步期间上游又变了），下一轮再检查"
    exit 1
  fi
elif [ "$rc" -eq 99 ]; then
  echo "[$(date '+%F %T')] 同步锁被占用，下一轮重试"
  exit 1
else
  echo "[$(date '+%F %T')] 同步失败 rc=$rc（digest 已写失败哨兵或未更新），下一轮重试"
  exit "$rc"
fi
