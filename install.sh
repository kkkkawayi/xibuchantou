#!/usr/bin/env bash
# 一套经销商平台的安装脚本。
#
# 交互式：
#   ./install.sh
# 非交互（给批量部署用）：
#   ./install.sh --yes --site-name "西枢词元" --slug xishu \
#                --admin-domain api.example.com --admin-user ops \
#                --upstream-url https://api.主平台.com --upstream-key-file /root/.upstream.key \
#                --upstream-models "qwen-max,qwen-plus,deepseek-chat"
# 演示/验收再加 --with-mock（起假上游 + 建 mock-upstream 渠道，正式交付不要加）
#
# 做的事：检查环境 → 生成密钥 → 写品牌包 → 起容器 → 初始化 → 下发品牌/价目/安全配置 → 预置上游 → 前端白标化
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

YES=0
SITE_NAME=""
SLUG=""
ADMIN_DOMAIN=""
ADMIN_USER="opsadmin"
UPSTREAM_URL=""
UPSTREAM_KEY_FILE=""
UPSTREAM_MODELS=""
UPSTREAM_NAME="主平台货源"
WECOM=""
WITH_MOCK=0

while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) YES=1; shift ;;
    --site-name) SITE_NAME="$2"; shift 2 ;;
    --slug) SLUG="$2"; shift 2 ;;
    --admin-domain) ADMIN_DOMAIN="$2"; shift 2 ;;
    --admin-user) ADMIN_USER="$2"; shift 2 ;;
    --upstream-url) UPSTREAM_URL="$2"; shift 2 ;;
    --upstream-key-file) UPSTREAM_KEY_FILE="$2"; shift 2 ;;
    --upstream-models) UPSTREAM_MODELS="$2"; shift 2 ;;
    --upstream-name) UPSTREAM_NAME="$2"; shift 2 ;;
    --wecom) WECOM="$2"; shift 2 ;;
    --with-mock) WITH_MOCK=1; shift ;;  # 演示/验收用：起一个假上游并建 mock-upstream 渠道
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "未知参数：$1"; exit 1 ;;
  esac
done

say() { printf '\033[1m%s\033[0m\n' "$*"; }
ask() { # ask <提示> <默认值> -> 回显答案
  local prompt=$1 def=${2:-} ans
  if [ "$YES" = 1 ]; then echo "$def"; return; fi
  if [ -n "$def" ]; then printf '%s [%s]: ' "$prompt" "$def" >&2; else printf '%s: ' "$prompt" >&2; fi
  read -r ans
  echo "${ans:-$def}"
}

# ---------- 1. 环境检查 ----------
say "== 1/7 环境检查 =="
command -v docker >/dev/null || { echo "没装 docker，请先装：https://docs.docker.com/engine/install/"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "docker compose 插件不可用"; exit 1; }
docker info >/dev/null 2>&1 || { echo "docker 守护进程没起来"; exit 1; }
command -v python3 >/dev/null || { echo "需要 python3（用于配置下发）"; exit 1; }
echo "  docker $(docker version --format '{{.Server.Version}}')  ✓"

MEM_MB=$(docker info --format '{{.MemTotal}}' 2>/dev/null | awk '{print int($1/1048576)}')
[ "${MEM_MB:-0}" -lt 1800 ] && echo "  ! 内存只有 ${MEM_MB}MB，建议 ≥2GB，否则 Postgres 与 new-api 会抢内存"

# ---------- 2. 收集信息 ----------
say "== 2/7 站点信息 =="
[ -n "$SITE_NAME" ] || SITE_NAME=$(ask "站点名称（显示在页面和标题上）" "智算云")
[ -n "$SLUG" ] || SLUG=$(ask "品牌标识（小写字母/数字/短横线，用于目录名）" "$(echo "$SITE_NAME" | tr -cd 'a-z0-9' | head -c 12)" )
[ -n "$SLUG" ] || SLUG="default"
[ -n "$ADMIN_DOMAIN" ] || ADMIN_DOMAIN=$(ask "控制台域名（没有就先填 localhost）" "localhost")
[ -n "$UPSTREAM_URL" ] || UPSTREAM_URL=$(ask "上游（主平台）地址，留空则跳过预置" "")
if [ -n "$UPSTREAM_URL" ]; then
  [ -n "$UPSTREAM_KEY_FILE" ] || UPSTREAM_KEY_FILE=$(ask "上游密钥文件路径（密钥不写进仓库，建议放在 /root/.upstream.key）" "/root/.upstream.key")
  [ -n "$UPSTREAM_MODELS" ] || UPSTREAM_MODELS=$(ask "上游模型清单（逗号分隔，* 表示全部）" "*")
fi
[ -n "$WECOM" ] || WECOM=$(ask "企业微信机器人 webhook（告警用，可留空）" "")

# ---------- 3. 生成密钥 ----------
say "== 3/7 生成密钥（deploy/.env，权限 600）=="
( cd deploy && bash gen-env.sh >/dev/null )
# 用 python 改 .env：macOS 的 sed -i 与 GNU sed 语法不同，容易在不同机器上翻车
SITE_NAME="$SITE_NAME" SITE_SLUG="$SLUG" WECOM="$WECOM" python3 - <<'PY2'
import os, re
p = "deploy/.env"
lines = open(p, encoding="utf-8").read().splitlines()
want = {"SITE_NAME": os.environ["SITE_NAME"], "BRAND_SLUG": os.environ["SITE_SLUG"]}
if os.environ.get("WECOM"):
    want["WECOM_WEBHOOK_URL"] = os.environ["WECOM"]
seen = set()
out = []
for ln in lines:
    k = ln.split("=", 1)[0] if "=" in ln else None
    if k in want:
        out.append("%s=%s" % (k, want[k])); seen.add(k)
    else:
        out.append(ln)
for k, v in want.items():
    if k not in seen:
        out.append("%s=%s" % (k, v))
open(p, "w", encoding="utf-8").write("\n".join(out) + "\n")
os.chmod(p, 0o600)
PY2
chmod 600 deploy/.env
echo "  完成"

# ---------- 4. 品牌包 ----------
say "== 4/7 写品牌包 brands/$SLUG =="
python3 - "$SLUG" "$SITE_NAME" "$ADMIN_DOMAIN" <<'PY'
import json, os, sys
slug, name, domain = sys.argv[1], sys.argv[2], sys.argv[3]
root = os.getcwd()
src = os.path.join(root, "brands", "guoyun-zhishu")
dst = os.path.join(root, "brands", slug)
os.makedirs(dst, exist_ok=True)
# 页面向导：复制一套现成模板，后续由后台改文案
import shutil
if not os.path.exists(os.path.join(dst, "index.html")):
    import html
    page = open(os.path.join(src, "index.html"), encoding="utf-8").read()
    # 模板里的示例品牌名、演示声明、占位备案号在静态 HTML 里也要换掉：
    # brand.js 只在脚本加载后改写，搜索引擎、分享卡片、禁用脚本的浏览器看到的是静态内容
    page = page.replace("国云智枢", html.escape(name))
    page = page.replace("示例品牌，用于界面演示。本站不提供真实服务。", html.escape("%s · 技术支持请联系客服" % name))
    page = page.replace("京 ICP 备 00000000 号 · 京公网安备 00000000000000 号", "")
    open(os.path.join(dst, "index.html"), "w", encoding="utf-8").write(page)
    shutil.copy2(os.path.join(src, "theme.css"), os.path.join(dst, "theme.css"))
meta = json.load(open(os.path.join(src, "brand.json"), encoding="utf-8"))
# 重装时保留已有品牌包里后加的内容（关于页 about_page、联系方式、备案号等），只刷新下面这几项
_old = os.path.join(dst, "brand.json")
if os.path.exists(_old):
    try:
        meta.update(json.load(open(_old, encoding="utf-8")))
    except ValueError:
        pass
meta.update({
    "slug": slug, "name": name,
    "marketing_url": "https://%s" % domain,
    "docs_url": "https://%s/docs" % domain,
    "source_url": "https://%s/legal/source" % domain,
    "issues_url": "https://%s/support" % domain,
    "releases_url": "https://%s/legal/source" % domain,
    "footer_html": "%s · 技术支持请联系客服" % name,
    "legal_icp": meta.get("legal_icp", ""),   # 备案号拿到后在 员工运营台 → 品牌设置 里填
    # 营销站「控制台」按钮：还没开 HTTPS 时指本机控制台端口，enable_https.sh 会改成 https://api.域名
    "console_url": "http://127.0.0.1:%s/" % (
        dict(l.split("=", 1) for l in open("deploy/.env", encoding="utf-8").read().splitlines() if "=" in l)
        .get("CONSOLE_PORT", "8089")),
})
json.dump(meta, open(os.path.join(dst, "brand.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("  brand.json 写入 brands/%s" % slug)
PY

# ---------- 4.5 生成 nginx 配置 ----------
say "== 4.5/7 生成 nginx 配置（端口偏移 ${PORT_OFFSET:-0}）=="
# 已开过 HTTPS 的实例（enable_https.sh 写了 COMPOSE_FILE/SITE_DOMAIN）重跑本脚本时保持生产配置，别退回本地形态
if grep -q '^COMPOSE_FILE=.*compose.prod.yaml' deploy/.env && grep -q '^SITE_DOMAIN=' deploy/.env; then
  python3 tools/gen_nginx_conf.py prod --domain "$(grep '^SITE_DOMAIN=' deploy/.env | cut -d= -f2)" >/dev/null
else
  python3 tools/gen_nginx_conf.py local --isolate-brand >/dev/null
fi
MKT_PORT=$(grep '^HTTP_PORT=' deploy/.env | cut -d= -f2); MKT_PORT=${MKT_PORT:-8088}
CON_PORT=$(grep '^CONSOLE_PORT=' deploy/.env | cut -d= -f2); CON_PORT=${CON_PORT:-8089}
STAFF_PORT_PUB=$(grep '^STAFF_HTTP_PORT=' deploy/.env | cut -d= -f2); STAFF_PORT_PUB=${STAFF_PORT_PUB:-8090}
MON_PORT=$(grep '^MONITOR_PORT=' deploy/.env | cut -d= -f2); MON_PORT=${MON_PORT:-3105}
NEWAPI_PORT=$(grep '^NEWAPI_PORT=' deploy/.env | cut -d= -f2)
echo "  营销站 :$MKT_PORT  控制台 :$CON_PORT  new-api :$NEWAPI_PORT"
# 演示变体的 Basic Auth 文件不进仓库；缺了它 docker 会把挂载点建成空目录，nginx 读不到
if [ ! -e deploy/nginx/.htpasswd-demo ]; then
  printf 'demo:%s\n' "$(openssl passwd -apr1 "$(openssl rand -base64 18)")" > deploy/nginx/.htpasswd-demo
  chmod 644 deploy/nginx/.htpasswd-demo
fi

# Linux 上 bind mount 沿用宿主目录的属主：pay / invoice / staff / vverify 以 65534 运行，
# 目录若由 docker 以 root 身份自动创建，它们写不了自己的 SQLite / 结果文件，起来就崩（Mac 上看不出来）
mkdir -p deploy/data/pay deploy/data/invoice deploy/data/staff/brand deploy/data/vverify deploy/data/sms deploy/data/monitor
if [ "$(uname -s)" = "Linux" ]; then
  chown -R 65534:65534 deploy/data/pay deploy/data/invoice deploy/data/staff deploy/data/vverify deploy/data/sms 2>/dev/null \
    || sudo -n chown -R 65534:65534 deploy/data/pay deploy/data/invoice deploy/data/staff deploy/data/vverify deploy/data/sms \
    || echo "  ! 无法把数据目录交给 65534，请用 root 重跑或手动 chown"
fi

# ---------- 5. 起容器 ----------
say "== 5/7 启动容器（首次要拉镜像，几分钟）=="
( cd deploy && docker compose --profile edge up -d --build )
echo "  等待服务就绪…"
for i in $(seq 1 90); do
  if curl -sf -m 3 "http://127.0.0.1:${NEWAPI_PORT}/api/status" >/dev/null 2>&1; then break; fi
  sleep 2
done
curl -sf -m 3 "http://127.0.0.1:${NEWAPI_PORT}/api/status" >/dev/null || { echo "new-api 没起来，看：docker compose logs new-api"; exit 1; }

# ---------- 6. 初始化与配置 ----------
say "== 6/7 初始化站点 =="
python3 ops/relayctl.py --base "http://127.0.0.1:${NEWAPI_PORT}" setup >/dev/null
echo "  管理员：$(grep '^ADMIN_USER=' deploy/admin.local.env | cut -d= -f2)（密码在 deploy/admin.local.env）"
ADMIN_BASE="http://127.0.0.1:${NEWAPI_PORT}"
python3 ops/relayctl.py --base "$ADMIN_BASE" brand "$SLUG" | tail -1
python3 ops/relayctl.py --base "$ADMIN_BASE" guard | tail -1
python3 ops/relayctl.py --base "$ADMIN_BASE" dilige | tail -1
python3 ops/relayctl.py --base "$ADMIN_BASE" pricing | tail -1
# 假上游只给演示/验收用；交付给经销商的实例不带它（否则后台会多一个连不通的假渠道）
if [ "$WITH_MOCK" = 1 ]; then
  ( cd deploy && docker compose --profile test up -d mock-upstream >/dev/null )
  python3 ops/relayctl.py --base "$ADMIN_BASE" channels | tail -2
fi

if [ -n "$UPSTREAM_URL" ]; then
  if [ ! -f "$UPSTREAM_KEY_FILE" ]; then
    echo "  ! 找不到上游密钥文件 ${UPSTREAM_KEY_FILE}，跳过预置渠道"
  else
    UPSTREAM_BASE_URL="$UPSTREAM_URL" \
    UPSTREAM_API_KEY_FILE="$UPSTREAM_KEY_FILE" \
    UPSTREAM_MODELS="$UPSTREAM_MODELS" \
    UPSTREAM_NAME="$UPSTREAM_NAME" \
    python3 ops/relayctl.py --base "$ADMIN_BASE" upstream | tail -3
  fi
fi

# 从 new-api 直连取原版前端再本地化；不能走 nginx（那里返回的已是上一次本地化过的 dist，重装时会二次替换）
python3 tools/vendor_frontend.py --base "${ADMIN_BASE}" --brand "$SLUG" >/dev/null 2>&1 || true

# ---------- 7. 自检 ----------
say "== 7/7 自检 =="
python3 ops/smoke_delivery.py --base "http://127.0.0.1:${CON_PORT}" --marketing "http://127.0.0.1:${MKT_PORT}"
python3 ops/verify_hardening.py --base "http://127.0.0.1:${CON_PORT}" --admin-base "$ADMIN_BASE" 2>/dev/null | tail -2 || true
python3 privacy/canary.py --base "http://127.0.0.1:${CON_PORT}" --admin-base "$ADMIN_BASE" --auto-key 2>/dev/null | tail -1 || true

cat <<EOF

============================================================
安装完成。

  营销站      http://127.0.0.1:${MKT_PORT}/
  控制台      http://127.0.0.1:${CON_PORT}/
  员工运营台  http://127.0.0.1:${STAFF_PORT_PUB}/（首次打开 /setup，凭 deploy/.env 里的 STAFF_ADMIN_TOKEN 建主管账号）
  模型真伪验证 http://127.0.0.1:${CON_PORT}/dashboard/overview#vverify（控制台侧栏「常规」）
  开发票      http://127.0.0.1:${CON_PORT}/dashboard/overview#invoice（控制台侧栏「常规」）
  发票管理    http://127.0.0.1:${CON_PORT}/dashboard/overview#invoices（侧栏「管理员」，仅超级管理员可见）
  管理员账号  deploy/admin.local.env
  巡检状态    http://127.0.0.1:${MON_PORT}/health
  备份目录    deploy/backups/（每天一份，保留 7 天）

上线前还要做（详见 docs/一页纸部署说明.md）：
  1. 域名 4 条解析（裸域/www/api/staff）指向本机、备案完成后，开 HTTPS：
     tools/enable_https.sh --domain 你的域名 --email 你的邮箱 --install-cron
  2. 在后台把管理员密码改掉、开启两步验证
  3. 在后台"支付"里填支付宝/易支付的商户信息，并在 设置 → 支付网关 点「确认合规」
     （new-api 要求管理员亲自确认合规声明；不点的话充值回调一律被拒、钱付了不到账）
  4. 填 WECOM_WEBHOOK_URL 后重启 monitor，点 http://127.0.0.1:${MON_PORT}/test-alert 验证告警能到群

换另一个经销商：复制整个目录（不含 deploy/data 与 deploy/.env），重跑本脚本即可。
============================================================
EOF
