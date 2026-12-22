#!/usr/bin/env bash
# 给一套已装好的实例开 HTTPS（Let's Encrypt 免费证书），并把公网入口切到 80/443。
#
# 前提：install.sh 已跑完；域名的 4 条解析（裸域、www、api、staff）都已指向本机公网 IP；
#       国内服务器还必须先完成 ICP 备案，否则 80/443 会被云厂商拦截，证书签不下来。
#
# 用法（服务器上）：
#   tools/enable_https.sh --domain example.com --email ops@example.com
# 先用 Let's Encrypt 测试环境走一遍（不占正式额度）：
#   tools/enable_https.sh --domain example.com --email ops@example.com --staging
# 80 端口用不了（国内未备案、或被拦）时改用 DNS 验证签证书（腾讯云 DNSPod，需要只挂 QcloudDNSPodFullAccess 的子账号密钥），
# 公网入口可以先放在非标端口上，备案后再去掉两个端口变量重跑一次即可：
#   TENCENTCLOUD_SECRET_ID=… TENCENTCLOUD_SECRET_KEY=… HTTP_PUBLIC_PORT=8080 HTTPS_PUBLIC_PORT=8443 \
#     tools/enable_https.sh --domain example.com --email ops@example.com --dns-tencent --install-cron
# 本机预演（不需要真域名，签自签名证书；accept_m2.py 用的就是这个）：
#   LETSENCRYPT_DIR=${PWD}/deploy/data/letsencrypt HTTP_PUBLIC_PORT=18080 HTTPS_PUBLIC_PORT=18443 \
#     tools/enable_https.sh --domain xishu.localhost --self-signed
#
# 做的事：生成只回应证书挑战的 nginx 配置 → 起 80 端口 → certbot 签证书 → 切到 prod 配置（443 + 强制跳转 + HSTS）
#        → 自检 → 打印自动续期的 crontab 行（加 --install-cron 直接装上）
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "${ROOT}"

DOMAIN=""; EMAIL=""; SELF_SIGNED=0; STAGING=0; INSTALL_CRON=0; DNS_TENCENT=0
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="$2"; shift 2 ;;
    --email) EMAIL="$2"; shift 2 ;;
    --self-signed) SELF_SIGNED=1; shift ;;
    --staging) STAGING=1; shift ;;
    --install-cron) INSTALL_CRON=1; shift ;;
    --dns-tencent) DNS_TENCENT=1; shift ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) echo "未知参数：$1"; exit 1 ;;
  esac
done
[ -n "${DOMAIN}" ] || { echo "缺 --domain"; exit 1; }
echo "${DOMAIN}" | grep -Eq '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$' \
  || { echo "域名格式不对：${DOMAIN}（只写主域名，如 example.com，不带 www/https）"; exit 1; }
[ "${SELF_SIGNED}" = 1 ] || [ -n "${EMAIL}" ] || { echo "缺 --email（证书到期提醒发到这里）"; exit 1; }

if [ "${DNS_TENCENT}" = 1 ]; then
  [ -n "${TENCENTCLOUD_SECRET_ID:-}" ] && [ -n "${TENCENTCLOUD_SECRET_KEY:-}" ] \
    || [ -s "${ROOT}/deploy/data/acme.sh/account.conf" ] \
    || { echo "--dns-tencent 需要环境变量 TENCENTCLOUD_SECRET_ID / TENCENTCLOUD_SECRET_KEY（首次签发时；之后保存在 deploy/data/acme.sh，续期自动用）"; exit 1; }
fi
ACME_IMG="neilpang/acme.sh:3.1.1"
ACME_DIR="${ROOT}/deploy/data/acme.sh"
LE_DIR="${LETSENCRYPT_DIR:-/etc/letsencrypt}"
export LETSENCRYPT_DIR="${LE_DIR}"
HOSTS=("${DOMAIN}" "www.${DOMAIN}" "api.${DOMAIN}" "staff.${DOMAIN}")
DC=(docker compose -f deploy/compose.yaml -f deploy/compose.prod.yaml --profile edge)
say() { printf '\033[1m%s\033[0m\n' "$*"; }
# 改 deploy/.env 的一项（保持 600）
set_env() {
  python3 - "$1" "$2" <<'PY'
import os, sys
k, v = sys.argv[1], sys.argv[2]
p = "deploy/.env"
lines = [l for l in open(p, encoding="utf-8").read().splitlines() if not l.startswith(k + "=")]
lines.append("%s=%s" % (k, v))
open(p, "w", encoding="utf-8").write("\n".join(lines) + "\n")
os.chmod(p, 0o600)
PY
}
# compose.prod.yaml 用了 `!override`，需要 Compose ≥ 2.24.4
CV="$(docker compose version --short 2>/dev/null | sed 's/^v//')"
python3 -c "import sys; v=[int(x) for x in sys.argv[1].split('-')[0].split('.')[:3]]; sys.exit(0 if v >= [2,24,4] else 1)" "${CV:-0.0.0}" \
  || { echo "docker compose 版本 ${CV:-未知} 太旧（需要 ≥ 2.24.4），先升级：https://docs.docker.com/compose/install/"; exit 1; }
LIVE="${LE_DIR}/live/${DOMAIN}"
# 已经是 HTTPS 形态且证书在：重跑（比如补装自动续期、续签）时不要再切回「只回应挑战」，否则全站 503
ALREADY_PROD=0
if [ -s "${LIVE}/fullchain.pem" ] && grep -q "listen 443 ssl" deploy/nginx/conf.d/relay.conf 2>/dev/null; then ALREADY_PROD=1; fi

# ---------- 1. 解析检查 ----------
say "== 1/5 检查域名解析 =="
if [ "${SELF_SIGNED}" = 1 ]; then
  echo "  自签名预演，跳过"
else
  MYIP="$(curl -4 -s -m 8 https://ifconfig.me || curl -4 -s -m 8 https://api.ipify.org || true)"
  echo "  本机公网 IP：${MYIP:-查不到}"
  bad=0
  for h in "${HOSTS[@]}"; do
    got="$( (command -v dig >/dev/null && dig +short "${h}" A | tail -1) || getent hosts "${h}" | awk '{print $1}' || true)"
    if [ -n "${MYIP}" ] && [ "${got}" != "${MYIP}" ]; then echo "  ✗ ${h} → ${got:-没解析}"; bad=1; else echo "  ✓ ${h} → ${got}"; fi
  done
  [ "${bad}" = 0 ] || { echo "  解析还没生效（或没加齐 4 条 A 记录），先去域名控制台加好再重跑"; exit 1; }
fi

# ---------- 2. 先起一个只回应证书挑战的 nginx ----------
say "== 2/5 起 80 端口（只回应证书挑战）=="
mkdir -p deploy/nginx/acme "${LE_DIR}"
if [ "${DNS_TENCENT}" = 1 ]; then
  echo "  DNS 验证不需要 80 端口，跳过"
elif [ "${ALREADY_PROD}" = 1 ]; then
  echo "  已是 HTTPS 形态，现有配置的 80 端口就能回应挑战，跳过"
else
  python3 tools/gen_nginx_conf.py acme --domain "${DOMAIN}" >/dev/null
  "${DC[@]}" up -d --no-deps --force-recreate nginx >/dev/null
  echo "  ok"
fi

# ---------- 3. 签证书 ----------
say "== 3/5 签证书 =="
if [ "${SELF_SIGNED}" = 1 ]; then
  mkdir -p "${LIVE}"
  SAN="DNS:${DOMAIN},DNS:www.${DOMAIN},DNS:api.${DOMAIN},DNS:staff.${DOMAIN}"
  openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=${DOMAIN}" \
    -addext "subjectAltName=${SAN}" -keyout "${LIVE}/privkey.pem" -out "${LIVE}/fullchain.pem" 2>/dev/null
  chmod 644 "${LIVE}/fullchain.pem"; chmod 644 "${LIVE}/privkey.pem"  # 仅本机预演；真证书由 certbot 管权限
  echo "  自签名证书 → ${LIVE}（30 天，仅用于预演）"
elif [ "${DNS_TENCENT}" = 1 ]; then
  # acme.sh 的 dns_tencent：在 DNSPod 临时加 _acme-challenge TXT，签完自动删；密钥与账户存 deploy/data/acme.sh（600）
  mkdir -p "${ACME_DIR}" "${LIVE}"; chmod 700 "${ACME_DIR}"
  issue=(--issue --dns dns_tencent --dnssleep 60 --server "$([ "${STAGING}" = 1 ] && echo letsencrypt_test || echo letsencrypt)"
         --keylength 2048 -m "${EMAIL}")
  for h in "${HOSTS[@]}"; do issue+=(-d "${h}"); done
  set +e
  docker run --rm -v "${ACME_DIR}:/acme.sh" -e Tencent_SecretId="${TENCENTCLOUD_SECRET_ID:-}" -e Tencent_SecretKey="${TENCENTCLOUD_SECRET_KEY:-}" \
    "${ACME_IMG}" "${issue[@]}"
  rc=$?
  set -e
  # 0 = 新签成功；2 = 证书还没到续期时间（已有），都算可用
  [ "${rc}" = 0 ] || [ "${rc}" = 2 ] || { echo "  ✗ 证书签发失败（acme.sh 退出码 ${rc}）"; exit 1; }
  docker run --rm -v "${ACME_DIR}:/acme.sh" -v "${LE_DIR}:/le" "${ACME_IMG}" --install-cert -d "${DOMAIN}" \
    --fullchain-file "/le/live/${DOMAIN}/fullchain.pem" --key-file "/le/live/${DOMAIN}/privkey.pem" >/dev/null
  chmod 600 "${LIVE}/privkey.pem"
  echo "  证书 → ${LIVE}（DNS 验证，90 天，续期见下方 crontab）"
else
  # 先验证 80 端口从公网真的通：放一个探针文件
  probe="probe-$(date +%s)"
  mkdir -p deploy/nginx/acme/.well-known/acme-challenge
  echo ok > "deploy/nginx/acme/.well-known/acme-challenge/${probe}"
  code="$(curl -s -o /dev/null -w '%{http_code}' -m 10 "http://www.${DOMAIN}/.well-known/acme-challenge/${probe}" || true)"
  rm -f "deploy/nginx/acme/.well-known/acme-challenge/${probe}"
  if [ "${code}" != "200" ]; then
    echo "  ✗ 从外面访问 http://www.${DOMAIN}/ 不通（HTTP ${code}）。常见原因："
    echo "    ① 云服务器安全组/防火墙没放行 80、443；② 国内服务器域名未完成 ICP 备案被拦截；③ 解析还没生效"
    exit 1
  fi
  args=(certonly --webroot -w /var/www --non-interactive --agree-tos --no-eff-email -m "${EMAIL}")
  [ "${STAGING}" = 1 ] && args+=(--staging)
  for h in "${HOSTS[@]}"; do args+=(-d "${h}"); done
  docker run --rm -v "${LE_DIR}:/etc/letsencrypt" -v "${ROOT}/deploy/nginx/acme:/var/www" \
    certbot/certbot:v3.0.1 "${args[@]}" --cert-name "${DOMAIN}"
fi
[ -s "${LIVE}/fullchain.pem" ] || { echo "  证书没生成：${LIVE}/fullchain.pem"; exit 1; }

# ---------- 4. 切到正式配置 ----------
say "== 4/5 切换到 HTTPS 配置 =="
# 先生成到暂存目录、用一次性容器 nginx -t 校验，过了才替换线上配置——配置有错时线上不受影响
STAGE="$(mktemp -d)"
python3 tools/gen_nginx_conf.py prod --domain "${DOMAIN}" --out-dir "${STAGE}" >/dev/null
if ! docker run --rm -v "${ROOT}/deploy/nginx/nginx.conf:/etc/nginx/nginx.conf:ro" -v "${STAGE}:/etc/nginx/conf.d:ro" \
     -v "${LE_DIR}:/etc/letsencrypt:ro" -v "${ROOT}/deploy/nginx/.htpasswd-demo:/etc/nginx/.htpasswd-demo:ro" \
     nginx:1.27.5-alpine nginx -t >/dev/null 2>"${STAGE}/test.err"; then
  echo "  ✗ 新配置校验失败，线上配置没动："; cat "${STAGE}/test.err"; exit 1
fi
cp "${STAGE}/relay.conf" "${STAGE}/security-headers.inc" deploy/nginx/conf.d/
echo "  配置校验通过并已替换"
# 以后在 deploy/ 里直接敲 docker compose …（比如重启 monitor）也会自动带上生产叠加文件，
# 否则 nginx 会按本地形态重建：证书没挂进来，整站起不来
set_env COMPOSE_FILE "compose.yaml:compose.prod.yaml"
set_env SITE_DOMAIN "${DOMAIN}"

# 控制台里「服务器地址」改成正式域名（文档链接、回调地址都靠它）
ENVF=deploy/.env
NEWAPI_PORT=$(grep '^NEWAPI_PORT=' "${ENVF}" | cut -d= -f2); NEWAPI_PORT=${NEWAPI_PORT:-3100}
# 公网 HTTPS 不在 443（备案前先用非标端口）时，所有对外地址都要带上端口，否则回跳 / 文档 / 按钮都会指到打不开的 443
PORT_SUFFIX=""; [ "${HTTPS_PUBLIC_PORT:-443}" = "443" ] || PORT_SUFFIX=":${HTTPS_PUBLIC_PORT}"
python3 - "${DOMAIN}" "${NEWAPI_PORT}" "${PORT_SUFFIX}" <<'PY' || echo "  ! 服务器地址没改成功，请到后台 系统设置 → 服务器地址 手动填 https://api.域名"
import os, sys
sys.path.insert(0, os.path.join(os.getcwd(), "ops"))
import relayctl
dom, port, suffix = sys.argv[1], sys.argv[2], sys.argv[3]
api = relayctl.ensure_admin("http://127.0.0.1:%s" % port)
api.apply({"ServerAddress": "https://api.%s%s" % (dom, suffix)})
print("  服务器地址 → https://api.%s%s" % (dom, suffix))
PY

# 营销站「控制台」按钮改指正式控制台
SLUG_NOW=$(grep '^BRAND_SLUG=' deploy/.env | cut -d= -f2)
HP_NOW="${HTTPS_PUBLIC_PORT:-443}"
python3 - "${DOMAIN}" "${SLUG_NOW}" "${HP_NOW}" <<'PY' || true
import json, os, re, sys
dom, slug, port = sys.argv[1:4]
if re.fullmatch(r"[a-z0-9-]+", slug or ""):
    p = os.path.join("brands", slug, "brand.json")
    if os.path.exists(p):
        b = json.load(open(p, encoding="utf-8"))
        b["console_url"] = "https://api.%s%s/" % (dom, "" if port == "443" else ":" + port)
        www = "https://www.%s%s" % (dom, "" if port == "443" else ":" + port)
        b["marketing_url"] = www
        api_base = b["console_url"].rstrip("/")
        for k, path in (("docs_url", "/#docs"), ("source_url", "/legal/source"), ("issues_url", "/support"), ("releases_url", "/legal/source")):
            b[k] = (api_base if k == "docs_url" else www) + path
        json.dump(b, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
PY
# 控制台首页 / 关于 / 文档改指正式域名下的模型广场（relayctl brand 按 brand.json 的 console_url 下发）
[ -n "${SLUG_NOW}" ] && python3 ops/relayctl.py --base "http://127.0.0.1:${NEWAPI_PORT}" brand "${SLUG_NOW}" >/dev/null 2>&1 || true

# 运营台「预览」链接改成正式官网地址
set_env MARKETING_URL "https://www.${DOMAIN}${PORT_SUFFIX}"
set_env HEALTH_SITE "http://nginx/healthz"
"${DC[@]}" up -d --no-deps staff >/dev/null 2>&1 || true
"${DC[@]}" up -d --no-deps --force-recreate nginx >/dev/null
"${DC[@]}" up -d --no-deps monitor >/dev/null 2>&1 || true
# 等运营台健康（刚重建的话要几秒）
for i in $(seq 1 30); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' "$("${DC[@]}" ps -q staff)" 2>/dev/null)" = healthy ] && break; sleep 2
done

# ---------- 5. 自检 ----------
say "== 5/5 自检 =="
HP="${HTTPS_PUBLIC_PORT:-443}"; P="${HTTP_PUBLIC_PORT:-80}"
CURL=(curl -s -m 10 -o /dev/null -w '%{http_code}')
if [ "${SELF_SIGNED}" = 1 ]; then CURL+=(--cacert "${LIVE}/fullchain.pem"); fi
for h in "${HOSTS[@]}"; do CURL+=(--resolve "${h}:${HP}:127.0.0.1" --resolve "${h}:${P}:127.0.0.1"); done
fail=0
chk() { local want=$1 url=$2 got; got="$("${CURL[@]}" "${url}" || true)"; if [ "${got}" = "${want}" ]; then echo "  ✓ ${url} → ${got}"; else echo "  ✗ ${url} → ${got}（应为 ${want}）"; fail=1; fi; }
chk 301 "http://www.${DOMAIN}:${P}/"
chk 200 "https://www.${DOMAIN}:${HP}/"
chk 200 "https://api.${DOMAIN}:${HP}/api/status"
chk 200 "https://staff.${DOMAIN}:${HP}/login"

RENEW="0 3 * * * cd '${ROOT}' && docker run --rm -v '${LE_DIR}':/etc/letsencrypt -v '${ROOT}/deploy/nginx/acme':/var/www certbot/certbot:v3.0.1 renew --webroot -w /var/www -q && cd deploy && docker compose --profile edge exec -T nginx nginx -s reload"
if [ "${DNS_TENCENT}" = 1 ]; then
  RENEW="0 3 * * * cd '${ROOT}' && docker run --rm -v '${ACME_DIR}':/acme.sh -v '${LE_DIR}':/le ${ACME_IMG} --cron >/dev/null && docker run --rm -v '${ACME_DIR}':/acme.sh -v '${LE_DIR}':/le ${ACME_IMG} --install-cert -d ${DOMAIN} --fullchain-file /le/live/${DOMAIN}/fullchain.pem --key-file /le/live/${DOMAIN}/privkey.pem >/dev/null && cd deploy && docker compose --profile edge exec -T nginx nginx -s reload"
fi
if [ "${SELF_SIGNED}" = 0 ]; then
  if [ "${INSTALL_CRON}" = 1 ]; then
    # 新服务器没有 crontab 时 crontab -l / grep -v 都返回非 0，必须兜住，否则 pipefail 下会装进一个空 crontab
    # 两种续期方式（certbot / acme.sh）互斥：先去掉旧的任何一种，再装当前这种
    { crontab -l 2>/dev/null | grep -v -e 'certbot/certbot' -e 'neilpang/acme.sh' || true; echo "${RENEW}"; } | crontab -
    crontab -l | grep -q -e 'certbot/certbot' -e 'neilpang/acme.sh' || { echo "  ✗ 自动续期没装上，请手动 crontab -e 加：${RENEW}"; fail=1; }
    echo "  已装自动续期：每天 03:00"
  else
    echo "  自动续期（证书 90 天到期）：加 --install-cron 重跑，或手动 crontab -e 加这一行："
    echo "  ${RENEW}"
  fi
fi
[ "${fail}" = 0 ] && say "HTTPS 已开启：https://www.${DOMAIN}  https://api.${DOMAIN}  https://staff.${DOMAIN}" || { echo "自检有失败项，见上"; exit 1; }
