#!/bin/sh
# 一次性初始化：建两个只读账号
#   gate_ro  —— 闸门按余额限并发用，只能读 tokens(key,user_id,deleted_at) 与 users(id,quota)
#   staff_ro —— 员工运营台（财务/客服）用，能读账务与用户，读不到渠道密钥、不能写
#
# 为什么要在 compose 里自动跑：红队实测发现，gate_ro 一旦没建，闸门会退化成"查不到余额就放行"，
# 整套并发透支防护静默失效，而且外部看不出来。所以不能靠人记得执行脚本。
set -eu

: "${POSTGRES_PASSWORD:?缺少 POSTGRES_PASSWORD}"
: "${GATE_DB_PASSWORD:?缺少 GATE_DB_PASSWORD}"
: "${STAFF_DB_PASSWORD:?缺少 STAFF_DB_PASSWORD}"

export PGPASSWORD="$POSTGRES_PASSWORD"
PSQL="psql -h postgres -U relay -d relay -v ON_ERROR_STOP=1 -v gate_pw=$GATE_DB_PASSWORD -v staff_pw=$STAFF_DB_PASSWORD"

echo "gate-db-init: 等待 postgres…"
i=0
until $PSQL -c 'SELECT 1' >/dev/null 2>&1; do
  i=$((i+1)); [ "$i" -gt 60 ] && { echo "postgres 不可用"; exit 1; }
  sleep 2
done

# 全新安装时 new-api 还没把表建出来，这里必须等——否则 GRANT 会因表不存在而失败，
# gate-db-init 退出码非 0，gate（fail-closed 依赖）就起不来。这个坑是干净环境实测踩到的。
echo "gate-db-init: 等待 new-api 建表…"
i=0
# new-api 是逐张建表的（2 核小机器上要十几秒），只等 tokens 不够：后面要授权的表全部出现才继续
TABLES="'users','tokens','logs','top_ups','redemptions','quota_data','channels'"
until $PSQL -At -c "SELECT bool_and(to_regclass('public.' || t) IS NOT NULL) FROM unnest(ARRAY[$TABLES]) AS t" 2>/dev/null | grep -q t; do
  i=$((i+1))
  if [ "$i" -gt 120 ]; then
    echo "gate-db-init: 等了 240 秒还没等到 new-api 建完表，new-api 可能没起来" >&2
    exit 1
  fi
  sleep 2
done
echo "gate-db-init: 表已就绪，开始建只读账号"

$PSQL <<'SQL'
-- ---------- 闸门 ----------
SELECT 'CREATE ROLE gate_ro LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gate_ro')\gexec

ALTER ROLE gate_ro WITH LOGIN PASSWORD :'gate_pw';
ALTER ROLE gate_ro SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE relay TO gate_ro;
GRANT USAGE ON SCHEMA public TO gate_ro;
GRANT SELECT (key, user_id, deleted_at, "group", model_limits_enabled, model_limits) ON tokens TO gate_ro;
-- "group" / model_limits*：代理价（agent 分组的 Key 由闸门换成代理价模型名；令牌开了模型限制且不含代理价名时不换，见 gate/agent.go）
GRANT SELECT (id, quota, "group") ON users TO gate_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM gate_ro;

-- ---------- 员工运营台 ----------
SELECT 'CREATE ROLE staff_ro LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'staff_ro')\gexec

ALTER ROLE staff_ro WITH LOGIN PASSWORD :'staff_pw';
ALTER ROLE staff_ro SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE relay TO staff_ro;
GRANT USAGE ON SCHEMA public TO staff_ro;
GRANT SELECT ON users, logs, top_ups, tokens, redemptions, quota_data TO staff_ro;
-- channels 只给非密钥列：上游密钥不能出现在员工视野里
GRANT SELECT (id, name, type, status, models, "group", used_quota, balance, priority, weight) ON channels TO staff_ro;
-- 原生取消任务要用任务所属渠道的上游 key。staff_ro 不能读 channels.key，
-- 只给它一个按渠道 ID 取单把 key 的函数，且只对 type=45 / tag=yys 的运营商渠道生效。
CREATE OR REPLACE FUNCTION relay_channel_key(cid integer) RETURNS text
LANGUAGE sql SECURITY DEFINER SET search_path = public AS $fn$
  SELECT key FROM channels WHERE id = cid AND type = 45 AND tag = 'yys'
$fn$;
REVOKE ALL ON FUNCTION relay_channel_key(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION relay_channel_key(integer) TO staff_ro;

-- ---------- 视频自动验货（monitor 用 staff_ro 读）----------
-- tasks 表里有用户 prompt（properties.input）和所用渠道的密钥（private_data.key），staff_ro 不能直接读表。
-- 视图以建库账号的权限执行，只吐出验货要用的几列：任务号、型号、完成时间、出片地址、规格与计费 tokens。
-- 包在 DO 块里且吞掉异常：视图建不出来（比如以后 new-api 改了 tasks 表结构）只影响自动验货，
-- 绝不能让 gate-db-init 失败——那会让闸门（fail-closed 依赖）起不来、整站停摆。
DO $vv$
BEGIN
  IF to_regclass('public.tasks') IS NOT NULL THEN
    EXECUTE $q$
      CREATE OR REPLACE VIEW vv_video_tasks AS
      SELECT id,
             task_id,
             status,
             submit_time,
             finish_time,
             coalesce(nullif(properties->>'origin_model_name', ''), properties->>'upstream_model_name', '') AS model,
             coalesce(nullif(private_data->>'result_url', ''),
                      nullif(data->'content'->>'video_url', ''),
                      substring(data::text from '"(https?://[^"]+?\.(?:mp4|mov)[^"]*)"')) AS result_url,
             data->>'resolution' AS resolution,
             data->>'ratio' AS ratio,
             data->>'duration' AS duration,
             data->'usage'->>'completion_tokens' AS usage_tokens,
             data->>'generate_audio' AS generate_audio
      FROM tasks
      WHERE status = 'SUCCESS'
        AND lower(coalesce(properties->>'origin_model_name', '') || ' ' || coalesce(properties->>'upstream_model_name', '')) LIKE '%seedance%'
    $q$;
    EXECUTE 'GRANT SELECT ON vv_video_tasks TO staff_ro';
  END IF;
EXCEPTION WHEN others THEN
  RAISE WARNING 'vv_video_tasks 未建（自动验货不可用）：%', SQLERRM;
END
$vv$;
-- ---------- 火山原生任务列表 / 取消（monitor 的 /api/v3/contents/generations/tasks，2026-11-18）----------
-- 同样只给视图：任务号、归属用户、渠道、状态、时间、型号名、上游任务号、出片地址和上游查询结果（不含 prompt 与渠道密钥）。
DO $vt$
BEGIN
  IF to_regclass('public.tasks') IS NOT NULL THEN
    EXECUTE $q$
      CREATE OR REPLACE VIEW vt_user_tasks AS
      SELECT id, task_id, user_id, platform, channel_id, action, status, fail_reason,
             created_at, updated_at, submit_time, finish_time, progress,
             coalesce(nullif(properties->>'origin_model_name', ''), properties->>'upstream_model_name', '') AS model,
             private_data->>'upstream_task_id' AS upstream_task_id,
             coalesce(nullif(private_data->>'result_url', ''), data->'content'->>'video_url') AS result_url,
             data,
             quota
      FROM tasks
    $q$;
    EXECUTE 'GRANT SELECT ON vt_user_tasks TO staff_ro';
  END IF;
EXCEPTION WHEN others THEN
  RAISE WARNING 'vt_user_tasks 未建（原生任务列表不可用）：%', SQLERRM;
END
$vt$;
SQL

echo "gate-db-init: gate_ro / staff_ro 就绪"
