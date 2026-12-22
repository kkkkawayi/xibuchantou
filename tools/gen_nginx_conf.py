#!/usr/bin/env python3
"""从 nginx/relay.conf.tmpl 生成实际使用的 nginx 配置。

四种模式：
  local —— 本机/还没域名。bridge 网络 + 发布端口 8088/8089/8090，上游走容器名。
  acme  —— 上线第一步：证书还没签下来，只开 80 端口回应 ACME 挑战（其余请求 503）。
           prod 配置引用的证书文件不存在时 nginx 根本起不来，所以必须先过这一步。
  prod  —— 证书已签好。80 只做 ACME 与跳转，www/api/staff 三个子域走 443，强制 HTTPS + HSTS。
           仍是 bridge 网络、上游走容器名；对外端口由 deploy/compose.prod.yaml 发布。
  host  —— 备用：nginx 用 host 网络时，上游走宿主回环端口。

一般不用手动跑 acme/prod，tools/enable_https.sh 会按顺序调用。

用法：
  python3 tools/gen_nginx_conf.py local
  python3 tools/gen_nginx_conf.py acme --domain example.com
  python3 tools/gen_nginx_conf.py prod --domain example.com
"""
import argparse
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMPL = os.path.join(ROOT, "deploy", "nginx", "relay.conf.tmpl")
OUT_DIR = os.path.join(ROOT, "deploy", "nginx", "conf.d")
ENV = os.path.join(ROOT, "deploy", ".env")

# bridge 网络里按容器名找上游。不能直接写 proxy_pass http://gate:8080 ——nginx 只在启动时解析一次，
# 后端容器重启后换了 IP（restore.sh 停起一轮就会发生）就一直 502，直到重启 nginx。
# 改用 upstream + `server … resolve`（nginx ≥1.27.3 开源版支持），走 Docker 内置 DNS 动态解析。
CONTAINER_HOSTS = {"NEWAPI": "new-api:3000", "GATE": "gate:8080", "PAY": "pay:8090",
                   "INVOICE": "invoice:8091", "STAFF": "staff:8092", "VVERIFY": "vverify:8094",
                   "MONITOR": "monitor:8093", "SMS": "sms:8095"}
CONTAINERS = {k: "http://relay_%s" % k.lower() for k in CONTAINER_HOSTS}
# 长连接只给 Go 写的 new-api / gate。pay / invoice / staff / vverify / sms 是 Python http.server：
# 处理器没读完请求体就返回时（比如 /setup 已关闭直接跳转），剩下的字节留在复用的连接上，
# 下一个请求（可能是别的用户的）会被当成乱码请求行，回 501。不复用就没有这个问题。
KEEPALIVE = {"NEWAPI", "GATE"}
UPSTREAM_BLOCKS = "resolver 127.0.0.11 valid=10s ipv6=off;\n" + "".join(
    "upstream relay_%s {\n    zone relay_%s 64k;\n    server %s resolve;\n%s}\n"
    % (k.lower(), k.lower(), v, "    keepalive 16;\n" if k in KEEPALIVE else "")
    for k, v in CONTAINER_HOSTS.items())
# 公网 HTTPS 端口（备案前先挂非标端口时由 enable_https.sh 传入），HTTP→HTTPS 跳转要带上它
_HP = os.environ.get("HTTPS_PUBLIC_PORT", "443").strip() or "443"
HTTPS_SUFFIX = "" if _HP == "443" else ":" + _HP
UPSTREAMS = {
    "local": CONTAINERS,
    "prod": CONTAINERS,
    "host": {"NEWAPI": "http://127.0.0.1:3100", "GATE": "http://127.0.0.1:3101",
             "PAY": "http://127.0.0.1:3102", "INVOICE": "http://127.0.0.1:3103",
             "STAFF": "http://127.0.0.1:3104", "VVERIFY": "http://127.0.0.1:3106",
             "MONITOR": "http://127.0.0.1:3105", "SMS": "http://127.0.0.1:3108"},
}

ACME = """# ACME 挑战与 HTTP 跳转（certbot --webroot 会写到 deploy/nginx/acme）
server {
    listen 80;
    server_name @HOSTS@;
    location /.well-known/acme-challenge/ { root /srv/acme; default_type text/plain; }
    # monitor 的存活探针（prod 下没有明文 8088 了；走 443 又要对证书域名，内网探 80 最省事）
    location = /healthz { access_log off; default_type text/plain; return 200 "ok\n"; }
    location / { return 301 https://$host@HTTPS_SUFFIX@$request_uri; }
}
"""

ACME_ONLY = """# 证书签发阶段：只回应 ACME 挑战。签完证书后由 enable_https.sh 切到 prod 配置。
server {
    listen 80 default_server;
    server_name _;
    location /.well-known/acme-challenge/ { root /srv/acme; default_type text/plain; }
    location / { default_type text/plain; return 503 "certificate pending\\n"; }
}
"""

TLS = """    ssl_certificate     /etc/letsencrypt/live/@DOMAIN@/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/@DOMAIN@/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_prefer_server_ciphers off;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 1d;"""

# 营销站根路径直接是本品牌首页（地址栏不跳转）。品牌页里的相对路径按根目录补齐：
# theme.css 单独映射；brand.js 在根路径靠 <html data-brand> 找配置，用 sub_filter 注入。
BRAND_ROOT = """    # 首页是「模型广场」（site/market，所有品牌共用一套，品牌名 / 配色 / 轮播 / 联系方式取 brand.json）
    location = / {
        root /srv/site/market;
        try_files /index.html =404;
        sub_filter_once on;
        sub_filter '<html lang="zh-CN">' '<html lang="zh-CN" data-brand="@SLUG@">';
        include /etc/nginx/conf.d/security-headers.inc;
        add_header Cache-Control "no-cache";
    }
    location = /theme.css {
        alias /srv/brands/@SLUG@/theme.css;
        include /etc/nginx/conf.d/security-headers.inc;
        add_header Cache-Control "no-cache";
    }
"""

# 首页 iframe 读品牌配置：运营台「品牌设置」改过的覆盖版优先，没有就用仓库里的品牌包
MARKET_BRAND = """    location = /market/brand.json {
        root /srv/override;
        try_files /@SLUG@.json @market_brand_repo;
        default_type application/json;
        include /etc/nginx/conf.d/security-headers.inc;
        add_header Cache-Control "no-store";
        add_header Access-Control-Allow-Origin "*" always;
    }
    location @market_brand_repo {
        root /srv;
        try_files /brands/@SLUG@/brand.json =404;
        default_type application/json;
        include /etc/nginx/conf.d/security-headers.inc;
        add_header Cache-Control "no-store";
        add_header Access-Control-Allow-Origin "*" always;
    }
"""

# 营销站根路径直接跳到控制台首页（模型广场在控制台里，顶栏与控制台同一套）
MKT_ROOT_REDIRECT = """    location = / {
        return 302 @CONSOLE@;
    }
"""

# 交付给经销商的实例：只露出自己的品牌包，仓库里其他品牌（含方案稿、客户 logo 演示变体）一律 404。
# 正则 location 按出现顺序匹配，必须排在 brand.json 那条正则之前。
BRAND_ISOLATION = """    location ~ ^/brands/(?!@SLUG@/) { return 404; }
    location = /index.html { return 404; }
"""

HSTS = 'add_header Strict-Transport-Security "max-age=31536000" always;'

SEC_HEADERS = """# 由 tools/gen_nginx_conf.py 生成。营销站与控制台的公共安全响应头。
add_header X-Content-Type-Options "nosniff" always;
add_header X-Frame-Options "SAMEORIGIN" always;
add_header Referrer-Policy "strict-origin-when-cross-origin" always;
add_header Permissions-Policy "geolocation=(), microphone=(), camera=()" always;
"""


def read_env(path):
    kv = {}
    if os.path.exists(path):
        for ln in open(path, encoding="utf-8"):
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                kv[k.strip()] = v.strip()
    return kv


def nginx_str(s, limit=120):
    """塞进 nginx 双引号字符串：去掉引号/反斜杠/换行，$ 会被当成变量，一并去掉。"""
    s = re.sub(r'[\\"$\r\n;{}]', "", s or "").strip()
    return s[:limit]


def brand_text(env):
    # 与控制台 SystemName 同源（relayctl brand 取的是 brand.json 的 name），.env 的 SITE_NAME 兜底
    name, desc = "", ""
    slug = env.get("BRAND_SLUG", "")
    p = os.path.join(ROOT, "brands", slug, "brand.json")
    if slug and re.fullmatch(r"[a-z0-9-]+", slug) and os.path.exists(p):
        try:
            b = json.load(open(p, encoding="utf-8"))
            name = b.get("name", "")
            desc = b.get("tagline") or b.get("description") or ""
        except ValueError:
            pass
    name = name or env.get("SITE_NAME", "")
    return nginx_str(name, 40) or "模型服务平台", nginx_str(desc) or "统一接入大模型 API，按量计费，正文不留存。"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", nargs="?", default="local", choices=["local", "acme", "prod", "host"])
    ap.add_argument("--domain", default=os.environ.get("SITE_DOMAIN", "example.com"))
    ap.add_argument("--port-offset", type=int, default=0,
                    help="把 8088/8089/8090 整体加上这个偏移（同机跑第二套时用）")
    ap.add_argument("--out-dir", default=OUT_DIR)
    ap.add_argument("--isolate-brand", action="store_true",
                    help="只对外提供本品牌（install.sh 与 prod 模式默认开；本机开发栈不开，方便看全部方案）")
    a = ap.parse_args()

    os.makedirs(a.out_dir, exist_ok=True)
    out = os.path.join(a.out_dir, "relay.conf")
    sec = os.path.join(a.out_dir, "security-headers.inc")

    if a.mode == "acme":
        open(out, "w", encoding="utf-8").write(ACME_ONLY)
        open(sec, "w", encoding="utf-8").write(SEC_HEADERS)
        print("已生成 %s（mode=acme，只回应证书挑战）" % out)
        return

    env = read_env(ENV)
    title, desc = brand_text(env)

    text = open(TMPL, encoding="utf-8").read()
    for k, v in UPSTREAMS[a.mode].items():
        text = text.replace("{{%s}}" % k, v)
    text = text.replace("{{SITE_TITLE}}", title).replace("{{SITE_DESC}}", desc)

    slug = env.get("BRAND_SLUG", "")
    console = ""
    if slug and re.fullmatch(r"[a-z0-9-]+", slug) and os.path.exists(os.path.join(ROOT, "brands", slug, "brand.json")):
        try:
            console = json.load(open(os.path.join(ROOT, "brands", slug, "brand.json"), encoding="utf-8")).get("console_url") or ""
        except ValueError:
            console = ""
    console = nginx_str(console, 200)
    if slug and re.fullmatch(r"[a-z0-9-]+", slug) and os.path.exists(os.path.join(ROOT, "brands", slug, "index.html")):
        block = MKT_ROOT_REDIRECT.replace("@CONSOLE@", console) if console.startswith("http") else BRAND_ROOT
        if a.isolate_brand or a.mode == "prod":
            block = BRAND_ISOLATION + block
        text = text.replace("{{BRAND_ROOT}}", block.replace("@SLUG@", slug))
    else:
        text = text.replace("{{BRAND_ROOT}}", "")
    text = text.replace("{{MARKET_BRAND}}", MARKET_BRAND.replace("@SLUG@", slug) if slug and re.fullmatch(r"[a-z0-9-]+", slug) else "")

    if a.mode == "prod":
        d = a.domain
        www, api, staff = "www." + d, "api." + d, "staff." + d
        text = text.replace("{{ACME_SERVER}}", ACME.replace("@HTTPS_SUFFIX@", HTTPS_SUFFIX).replace("@HOSTS@", " ".join([d, www, api, staff])))
        # 裸域也指向营销站
        text = text.replace("{{MKT_HOST}}", "%s %s" % (www, d)).replace("{{CON_HOST}}", api)
        text = text.replace("{{MKT_LISTEN}}", "443 ssl").replace("{{CON_LISTEN}}", "443 ssl")
        text = text.replace("{{STAFF_LISTEN}}", "443 ssl").replace("{{STAFF_HOST}}", staff)
        tls = TLS.replace("@DOMAIN@", d)
        text = text.replace("{{MKT_TLS}}", tls).replace("{{CON_TLS}}", tls)
        # 运营台没有自带 add_header 的 location，HSTS 放 server 级即可继承
        text = text.replace("{{STAFF_TLS}}", tls + "\n    " + HSTS + "\n")
        sec_text = SEC_HEADERS + HSTS + "\n"
    else:
        text = text.replace("{{ACME_SERVER}}", "")
        text = text.replace("{{MKT_HOST}}", "_").replace("{{CON_HOST}}", "_")
        o = a.port_offset
        text = text.replace("{{MKT_LISTEN}}", str(8088 + o)).replace("{{CON_LISTEN}}", str(8089 + o))
        text = text.replace("{{STAFF_LISTEN}}", str(8090 + o)).replace("{{STAFF_HOST}}", "_")
        text = text.replace("{{MKT_TLS}}", "").replace("{{CON_TLS}}", "")
        text = text.replace("{{STAFF_TLS}}", "")
        sec_text = SEC_HEADERS

    if a.mode in ("local", "prod"):
        text = "# 上游（容器名动态解析）\n" + UPSTREAM_BLOCKS + "\n" + text

    if "{{" in text:
        raise SystemExit("模板里还有未替换的占位符：%s" % text[text.index("{{"):text.index("{{") + 40])
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    with open(sec, "w", encoding="utf-8") as f:
        f.write(sec_text)
    print("已生成 %s（mode=%s，站名=%s）" % (out, a.mode, title))


if __name__ == "__main__":
    main()
