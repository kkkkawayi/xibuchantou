#!/usr/bin/env bash
# 建/更新闸门用的数据库只读账号 gate_ro。
#
# 为什么必须单独建：闸门要按 API Key 查「这个 Key 属于谁、这个人还剩多少余额」。
# 它不需要、也不应该拿管理员凭据去写库——给它一个只能 SELECT 两列的最小账号。
#
# 这个账号建不出来时闸门会「fail-open」（查不到余额就放行），并发透支防护等于关掉了。
# 所以部署完必须跑一遍，并确认闸门日志里没有 "balance lookup failed"。
set -euo pipefail
cd "$(dirname "$0")"

[ -f .env ] || { echo "缺少 .env，先跑 gen-env.sh"; exit 1; }
set -a; . ./.env; set +a
: "${GATE_DB_PASSWORD:?缺少 GATE_DB_PASSWORD}"

PG=${RELAY_PREFIX:-relay-enterprise}-postgres-1

# 表还没建出来时 GRANT 会失败，先等一会儿（新装机第一次起时常见）
for _ in $(seq 1 60); do
  docker exec "$PG" psql -U relay -d relay -Atc "SELECT to_regclass('public.tokens') IS NOT NULL" 2>/dev/null | grep -q t && break
  sleep 2
done

docker exec -i "$PG" psql -U relay -d relay -v ON_ERROR_STOP=1 -v gate_pw="$GATE_DB_PASSWORD" <<'SQL'
-- 角色不存在才建
SELECT 'CREATE ROLE gate_ro LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gate_ro')\gexec

ALTER ROLE gate_ro WITH LOGIN PASSWORD :'gate_pw';
ALTER ROLE gate_ro SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE relay TO gate_ro;
GRANT USAGE ON SCHEMA public TO gate_ro;

-- 只给闸门真正用得上的两列：tokens(key,user_id,deleted_at) 与 users(id,quota)
GRANT SELECT (key, user_id, deleted_at) ON tokens TO gate_ro;
GRANT SELECT (id, quota) ON users TO gate_ro;

-- 后面的表以后新建时也保持一致的最小授权
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM gate_ro;
SQL

echo "gate_ro 已就绪（只读、仅两表两列）"
