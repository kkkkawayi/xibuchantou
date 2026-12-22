#!/bin/bash
# 电信（yys）价格配置变更探测（root crontab 每 2 分钟）：
#   · 比对 ops/price_guard.json（telecom_settlement / telecom_points / telecom_promo / min_margin_rate）
#     与 ops/extra_models.json 里的 official_* 档位 → 摘要变了就触发 ops/sync_telecom_prices.py --apply --no-fetch --force-sync
#   · 不抓火山官方页（那由每日 cron 的 sync_telecom_prices.py 做）；只负责「有人改了折扣/官方价 → 2 分钟内全站生效」。
# 摘要一致直接退出 0，不产生任何同步；同步失败不写 stamp，下一轮自动重试（与 ops/price_watch.sh 同思路）。
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT" || exit 1
STAMP_FILE="$ROOT/deploy/data/telecom_sync_stamp.txt"

NEW=$(python3 ops/sync_telecom_prices.py --print-stamp 2>/dev/null) || {
  echo "[$(date '+%F %T')] 计算 telecom stamp 失败"
  exit 1
}
if [ -f "$STAMP_FILE" ] && [ "$(cat "$STAMP_FILE" 2>/dev/null)" = "$NEW" ]; then
  exit 0
fi

echo "[$(date '+%F %T')] 电信价格配置/官方原价有变化（stamp ${NEW:0:12}），触发同步"
flock -xn -E 99 /tmp/relay-price-sync.lock python3 ops/sync_telecom_prices.py --apply --no-fetch --force-sync
rc=$?
if [ "$rc" -eq 0 ]; then
  echo "[$(date '+%F %T')] 电信价格同步完成"
elif [ "$rc" -eq 99 ]; then
  echo "[$(date '+%F %T')] 同步锁被占用，下一轮重试"
  exit 1
else
  echo "[$(date '+%F %T')] 电信价格同步失败 rc=$rc，下一轮重试"
  exit "$rc"
fi
