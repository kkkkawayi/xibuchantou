#!/bin/bash
# 每小时价格同步（root crontab 调用，flock 锁在 crontab 行上）
# 2026-11-22：原先直接把整条命令塞进 `flock -xn ... -c '...'`，命令里的单引号把 -c 的参数截断，
# cron 拉起后立刻 rc=64（flock: -c requires exactly one command argument），16:05 起价格没再更新。
# 改成固定脚本，crontab 只写 `flock -xn /tmp/relay-price-sync.lock /home/ubuntu/xishu/ops/hourly_sync.sh`。
cd /home/ubuntu/xishu || exit 1
echo "[$(date '+%F %T')] 每小时价格同步" >> /var/log/relay-sync.log
set -a
. /etc/relay/tokease.env
set +a
python3 ops/sync_upstream.py --upstream https://tokease.cn --tag tokease --label 灵鲸 --markup 1.0 --types all >> /var/log/relay-sync.log 2>&1
rc=$?
# 2026-12-16：同步成功后刷新电信快照（原价/折扣/折扣价，从最新 catalog 回填本站售价），并自动做
# 对外价格接口字段（catalog + /pricing.json）与手册/文档/集成工具价格表/PDF 同步（sync_telecom_prices
# 内部依次调 price_interface.py、sync_price_assets.py）。失败只记日志，不影响同步结果（下一轮会重跑）。
if [ "$rc" -eq 0 ]; then
  python3 ops/sync_telecom_prices.py --apply --no-fetch >> /var/log/relay-sync.log 2>&1 || echo "! sync_telecom_prices.py --no-fetch 失败（价格接口/手册未更新）" >> /var/log/relay-sync.log
fi
# 2026-12-29：运营商（yys）渠道体检：控制台手工复制渠道时映射可能写成上游不存在的模型名（如裸 *-nd）、
# 漏映射、或挂了没进 extra_models 的模型。只自动修「映射到上游不存在且 extra_models 有正确 upstream」的情况，
# 其余只打告警；失败不影响同步结果。
python3 ops/check_yys_channels.py --fix >> /var/log/relay-sync.log 2>&1 || echo "! check_yys_channels.py 失败" >> /var/log/relay-sync.log
# 2026-11-30：sync_upstream.py 成功后会写 deploy/data/sync_digest.txt，
# ops/price_watch.sh 每 2 分钟比对它决定是否再跑；同步失败时 digest 不更新，下一轮探测会自动重试。
exit "$rc"
