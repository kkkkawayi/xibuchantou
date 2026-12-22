#!/usr/bin/env bash
# 原地恢复：用一份备份把本实例的数据库整体回滚到备份时刻（比如误删了用户、误改了价格）。
#
# 用法（在项目根目录）：
#   ops/restore.sh deploy/backups/relay-20261024-161934.tar.gz          # 只恢复主库（PostgreSQL）
#   ops/restore.sh deploy/backups/relay-…tar.gz --all                    # 连同支付/发票/运营台三个 SQLite 一起恢复
#   加 --yes 跳过确认（演练脚本用）
#
# 做的事：
#   1. 先把「当前」库导出一份到 deploy/backups/pre-restore-<时间>.sql.gz（纯 SQL，留底）
#   2. 把备份导入到一个新库 relay_restore_<时间>（这一步失败线上完全不受影响）
#   3. 停掉所有连库的服务 → 断开残留连接 → 当前库改名 relay_before_<时间>（不删）→ 新库改名为 relay
#   4. 重新给只读账号授权（备份里不带权限，不补的话闸门与运营台会读不到库）
#   5. 拉起服务并自检
# 任何一步出错都会把服务重新拉起来，并打印回滚命令。确认没问题后可手动删掉 relay_before_<时间> 释放磁盘。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FILE=""; YES=0; ALL=0
for arg in "$@"; do
  case "${arg}" in
    --yes|-y) YES=1 ;;
    --all) ALL=1 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) FILE="${arg}" ;;
  esac
done
[ -n "${FILE}" ] || { echo "用法：ops/restore.sh <备份文件.tar.gz> [--all] [--yes]"; exit 1; }
case "${FILE}" in /*) ;; *) FILE="$(pwd)/${FILE}" ;; esac
[ -f "${FILE}" ] || { echo "找不到备份文件：${FILE}"; exit 1; }
tar -tzf "${FILE}" | grep -qx './relay.sql' || { echo "这不是本系统的备份包（里面没有 relay.sql）"; exit 1; }

cd "${ROOT}/deploy"
DC=(docker compose --profile edge)
PSQL=("${DC[@]}" exec -T postgres psql -U relay -v ON_ERROR_STOP=1 -q)
ts="$(date +%Y%m%d-%H%M%S)"

echo "将把本实例的数据库恢复到：$(basename "${FILE}")"
echo "备份时刻之后产生的数据（新用户、新调用记录、充值）会丢失。"
if [ "${YES}" != 1 ]; then
  printf '确认恢复请输入 yes：'; read -r ans
  [ "${ans}" = "yes" ] || { echo "已取消"; exit 1; }
fi

echo "== 1/5 先给当前库留一份底 =="
"${DC[@]}" exec -T postgres pg_dump -U relay -d relay --no-owner --no-privileges | gzip > "backups/pre-restore-${ts}.sql.gz"
echo "  → deploy/backups/pre-restore-${ts}.sql.gz"

NEWDB="relay_restore_${ts//-/_}"
OLDDB="relay_before_${ts//-/_}"
SVC=(new-api gate staff monitor backup)
[ "${ALL}" = 1 ] && SVC+=(pay invoice)
SWAPPED=0
on_err() {
  echo "" >&2
  echo "✗ 恢复中途出错。正在把服务拉起来…" >&2
  "${DC[@]}" up -d "${SVC[@]}" >/dev/null 2>&1 || true
  if [ "${SWAPPED}" = 1 ]; then
    echo "  库已切换。要回到恢复前的状态：" >&2
    echo "    cd ${ROOT}/deploy && docker compose --profile edge stop ${SVC[*]}" >&2
    echo "    docker compose --profile edge exec -T postgres psql -U relay -d postgres -c 'ALTER DATABASE relay RENAME TO relay_failed_${ts//-/_};' -c 'ALTER DATABASE ${OLDDB} RENAME TO relay;'" >&2
    echo "    docker compose --profile edge run --rm --no-deps gate-db-init && docker compose --profile edge up -d" >&2
  else
    echo "  线上库没有被改动。临时库 ${NEWDB} 可以留着排查，也可以删掉。" >&2
  fi
}
trap on_err ERR

echo "== 2/5 导入到新库 ${NEWDB}（线上照常运行）=="
"${PSQL[@]}" -d postgres -c "CREATE DATABASE ${NEWDB} OWNER relay;" >/dev/null
gunzip -c "${FILE}" | tar -xO ./relay.sql | "${PSQL[@]}" -d "${NEWDB}" >/dev/null
echo "  导入完成：$("${PSQL[@]}" -d "${NEWDB}" -tA -c 'SELECT count(*) FROM users;') 个用户"

echo "== 3/5 停服务并切换 =="
"${DC[@]}" stop "${SVC[@]}" >/dev/null 2>&1
echo "  已停：${SVC[*]}"
# 监控面板之类的外部连接可能随时连上来，断开后立刻改名，失败重试几次
for i in 1 2 3 4 5; do
  if "${PSQL[@]}" -d postgres \
      -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'relay' AND pid <> pg_backend_pid();" \
      -c "ALTER DATABASE relay RENAME TO ${OLDDB};" >/dev/null 2>&1; then break; fi
  [ "${i}" = 5 ] && { echo "  ✗ 库一直被占用，改名失败" >&2; false; }
  sleep 1
done
SWAPPED=1
"${PSQL[@]}" -d postgres -c "ALTER DATABASE ${NEWDB} RENAME TO relay;" >/dev/null
echo "  已切换（原库保留为 ${OLDDB}）"

if [ "${ALL}" = 1 ]; then
  tmp="$(mktemp -d)"
  tar -xzf "${FILE}" -C "${tmp}"
  for pair in "pay.sqlite:data/pay/pay.sqlite" "invoice.db:data/invoice/invoice.db" "staff.db:data/staff/staff.db"; do
    src="${tmp}/${pair%%:*}"; dst="${pair#*:}"
    if [ -f "${src}" ]; then
      # 原文件连同 -wal/-shm 一起挪到一边（不删）；用 cat 覆盖内容，保留原文件属主（容器以 65534 运行）
      [ -f "${dst}" ] && cp "${dst}" "${dst}.pre-restore-${ts}"
      for x in -wal -shm; do [ -f "${dst}${x}" ] && mv "${dst}${x}" "${dst}${x}.pre-restore-${ts}"; done
      if [ -f "${dst}" ]; then cat "${src}" > "${dst}"; else cp "${src}" "${dst}"; fi
      echo "  已恢复 ${dst}（原文件留在 ${dst}.pre-restore-${ts}）"
    fi
  done
  rm -rf "${tmp}"
fi

echo "== 4/5 重新给只读账号授权 =="
"${DC[@]}" run --rm --no-deps gate-db-init >/dev/null 2>&1 && echo "  gate_ro / staff_ro 授权完成" \
  || { echo "  ✗ 授权失败：docker compose --profile edge run --rm gate-db-init 看输出" >&2; false; }

echo "== 5/5 拉起服务并自检 =="
"${DC[@]}" up -d "${SVC[@]}" >/dev/null 2>&1
ENVF=.env
NEWAPI_PORT=$(grep '^NEWAPI_PORT=' "${ENVF}" | cut -d= -f2); NEWAPI_PORT=${NEWAPI_PORT:-3100}
GATE_PORT=$(grep '^GATE_PORT=' "${ENVF}" | cut -d= -f2); GATE_PORT=${GATE_PORT:-3101}
for i in $(seq 1 60); do
  curl -sf -m 3 "http://127.0.0.1:${NEWAPI_PORT}/api/status" >/dev/null 2>&1 && break; sleep 2
done
users="$("${PSQL[@]}" -d relay -tA -c 'SELECT count(*) FROM users;')"
ready="$(curl -s -m 5 "http://127.0.0.1:${GATE_PORT}/gate/readyz" || true)"
echo "  用户数：${users}"
echo "  闸门：${ready}"
trap - ERR
echo "${ready}" | grep -q '"ready":true' || { echo "  ✗ 闸门没就绪，看 docker compose logs gate"; exit 1; }
echo "恢复完成。确认业务正常后，可释放旧库占用的磁盘："
echo "  cd ${ROOT}/deploy && docker compose --profile edge exec -T postgres psql -U relay -d postgres -c 'DROP DATABASE ${OLDDB};'"
