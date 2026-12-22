#!/usr/bin/env bash
# 生成 deploy/.env（幂等：已存在的键不覆盖）。所有密钥用 openssl 随机生成。
set -euo pipefail
cd "$(dirname "$0")"

ENV_FILE=.env
[ -f "$ENV_FILE" ] && echo "已存在 ${ENV_FILE}，只补齐缺失项。" || : > "$ENV_FILE"
chmod 600 "$ENV_FILE"

rand() { openssl rand -hex "${1:-32}"; }

have() { grep -qE "^$1=" "$ENV_FILE" 2>/dev/null; }

put() {
  local k=$1 v=$2
  if have "$k"; then return; fi
  printf '%s=%s\n' "$k" "$v" >> "$ENV_FILE"
  echo "  + $k"
}

put POSTGRES_PASSWORD      "$(rand 24)"
put REDIS_PASSWORD         "$(rand 24)"
put SESSION_SECRET         "$(rand 32)"
put CRYPTO_SECRET          "$(rand 32)"
put GATE_DB_PASSWORD       "$(rand 24)"
put PAY_EPAY_KEY           "$(rand 24)"
put PAY_ADMIN_TOKEN        "$(rand 24)"
put PAY_HOOK_TOKEN         "$(rand 24)"
put DEMO_PASSWORD          "$(rand 12)"
put STAFF_DB_PASSWORD      "$(rand 24)"
put STAFF_ADMIN_TOKEN      "$(rand 24)"

# 非密钥项
add_default() { have "$1" || { printf '%s=%s\n' "$1" "$2" >> "$ENV_FILE"; echo "  + $1"; }; }
add_default NEWAPI_PORT        3000
add_default GATE_PORT          3001
add_default PAY_PORT           3002
add_default INVOICE_PORT       3003
add_default HTTP_PORT          8088
add_default CONSOLE_PORT       8089
add_default STAFF_HTTP_PORT    8090
add_default MONITOR_PORT       3105
add_default RELAY_SUBNET       172.29.7.0/24
add_default SITE_ADDRESS       localhost
add_default SITE_NAME          聚合中转站演示
add_default BRAND_SLUG         guoyun-zhishu
# 运营台「预览」链接指向本实例营销站；开 HTTPS 时 enable_https.sh 会改成 https://www.域名
add_default MARKETING_URL      "http://127.0.0.1:$(grep '^HTTP_PORT=' "$ENV_FILE" | cut -d= -f2)"
add_default NEWAPI_MEM_LIMIT   768m
add_default POSTGRES_MEM_LIMIT 320m
add_default REDIS_MEM_LIMIT    96m
# 本机自动化测试要放宽限流；生产用收紧值
add_default CRITICAL_RATE_LIMIT 60
add_default GLOBAL_API_RATE_LIMIT 1200

echo "完成：$(pwd)/$ENV_FILE"
