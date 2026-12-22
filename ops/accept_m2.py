#!/usr/bin/env python3
"""M2 本机预演：首套「生产形态」部署 —— HTTPS 强制 + 域名访问。

M2 的正式验收必须在甲方买的云服务器 + 已备案域名上做（本机做不了）。这里把能提前验证的全部验掉：
从「仓库 clone 下来」的干净目录 → install.sh → tools/enable_https.sh（自签名证书代替 Let's Encrypt）
→ 按生产形态检查：80 只做跳转与证书挑战、www/api/staff 三个子域走 443、HSTS、TLS 版本、
旧的 8088/8089/8090 不再对外、经 HTTPS 完成一次计费调用。

域名用 xishu.localhost：*.localhost 在 Chrome/curl 里天然指向 127.0.0.1，不用改 hosts。

用法：
  python3 ops/accept_m2.py           # 跑完保留预演栈，浏览器可打开 https://www.xishu.localhost:18543/
  python3 ops/accept_m2.py --down    # 跑完停掉
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleanroom as cr  # noqa: E402

NAME = "m2rehearsal"
DOMAIN = "xishu.localhost"
HTTP_PUB, HTTPS_PUB = 18580, 18543
PORTS = {"NEWAPI_PORT": 3300, "GATE_PORT": 3301, "PAY_PORT": 3302, "INVOICE_PORT": 3303,
         "STAFF_PORT": 3304, "MONITOR_PORT": 3305,
         "HTTP_PORT": 8388, "CONSOLE_PORT": 8389, "STAFF_HTTP_PORT": 8390}
SITE = "西枢词元（M2预演）"


def curl(dst, args, timeout=20):
    cacert = os.path.join(dst, "deploy", "data", "letsencrypt", "live", DOMAIN, "fullchain.pem")
    base = ["curl", "-s", "-m", str(timeout), "--noproxy", "*", "--cacert", cacert]
    for h in (DOMAIN, "www." + DOMAIN, "api." + DOMAIN, "staff." + DOMAIN):
        base += ["--resolve", "%s:%d:127.0.0.1" % (h, HTTPS_PUB), "--resolve", "%s:%d:127.0.0.1" % (h, HTTP_PUB)]
    p = subprocess.run(base + args, capture_output=True, text=True, timeout=timeout + 5)
    return p.returncode, p.stdout, p.stderr


def head(dst, url):
    rc, out, _ = curl(dst, ["-D", "-", "-o", "/dev/null", url])
    m = re.match(r"HTTP/\S+ (\d+)", out or "")
    hdrs = {}
    for ln in (out or "").splitlines()[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()
    return (int(m.group(1)) if m else 0), hdrs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--down", action="store_true", help="跑完停掉预演栈")
    ap.add_argument("--json", default=os.path.join(cr.ROOT, "reports", "m2-rehearsal.json"))
    a = ap.parse_args()
    R = cr.Rows()
    print("M2 本机预演（生产形态：HTTPS + 域名）\n")

    le_dir_rel = "deploy/data/letsencrypt"
    dst = cr.make_clean_copy(NAME, PORTS, "172.31.7.0/24", {
        "HTTP_PUBLIC_PORT": HTTP_PUB, "HTTPS_PUBLIC_PORT": HTTPS_PUB})
    le_dir = os.path.join(dst, le_dir_rel)
    print("  干净目录：%s" % dst)
    env = dict(os.environ, RELAY_PREFIX=NAME, LETSENCRYPT_DIR=le_dir,
               HTTP_PUBLIC_PORT=str(HTTP_PUB), HTTPS_PUBLIC_PORT=str(HTTPS_PUB))

    # 1. 一键安装
    print("\n== A 一键安装 ==")
    rc, out, err, dur = cr.run(["bash", "install.sh", "--yes", "--site-name", SITE, "--slug", "xishu",
                                "--admin-domain", DOMAIN, "--with-mock"], cwd=dst, env=env, timeout=2400)
    R.rec("A 安装", "install.sh 退出码 0", rc == 0, "耗时 %.1f 分钟" % (dur / 60))
    if rc != 0:
        print(out[-2500:], err[-1500:])
        return R.dump(a.json)
    R.rec("A 安装", "htpasswd 自动生成（仓库不带）",
          os.path.isfile(os.path.join(dst, "deploy", "nginx", ".htpasswd-demo")), "deploy/nginx/.htpasswd-demo")

    # 2. 开 HTTPS
    print("\n== B 开 HTTPS（enable_https.sh，自签名代替 Let's Encrypt）==")
    rc, out, err, dur = cr.run(["bash", "tools/enable_https.sh", "--domain", DOMAIN, "--self-signed"],
                               cwd=dst, env=env, timeout=600)
    R.rec("B HTTPS", "enable_https.sh 退出码 0", rc == 0, "耗时 %.0f 秒" % dur)
    print("\n".join("    " + l for l in out.splitlines()[-8:]))
    if rc != 0:
        print(err[-1500:])

    # 3. 生产形态检查
    print("\n== C 生产形态检查 ==")
    st, h = head(dst, "http://www.%s:%d/pricing?x=1" % (DOMAIN, HTTP_PUB))
    R.rec("C 入口", "HTTP 一律 301 跳 HTTPS", st == 301 and h.get("location", "").startswith(
        "https://www.%s/pricing?x=1" % DOMAIN), "%s → %s" % (st, h.get("location")))

    chal = os.path.join(dst, "deploy", "nginx", "acme", ".well-known", "acme-challenge")
    os.makedirs(chal, exist_ok=True)
    open(os.path.join(chal, "m2probe"), "w").write("acme-ok")
    rc, body, _ = curl(dst, ["http://www.%s:%d/.well-known/acme-challenge/m2probe" % (DOMAIN, HTTP_PUB)])
    os.remove(os.path.join(chal, "m2probe"))
    R.rec("C 入口", "80 端口能回应证书续期挑战", body.strip() == "acme-ok", repr(body[:40]))

    for host, path, label in (("www", "/", "营销站"), (DOMAIN, "/", "裸域 → 营销站"),
                              ("api", "/", "控制台"), ("staff", "/login", "员工运营台")):
        hn = DOMAIN if host == DOMAIN else "%s.%s" % (host, DOMAIN)
        st, h = head(dst, "https://%s:%d%s" % (hn, HTTPS_PUB, path))
        R.rec("C 入口", "%s https://%s 200" % (label, hn), st == 200, st)
        R.rec("C 安全头", "%s 带 HSTS" % label, "max-age=31536000" in h.get("strict-transport-security", ""),
              h.get("strict-transport-security", "缺"))
        if label != "员工运营台":
            R.rec("C 安全头", "%s 带 nosniff + 防嵌套" % label,
                  h.get("x-content-type-options") == "nosniff" and h.get("x-frame-options") == "SAMEORIGIN",
                  "%s / %s" % (h.get("x-content-type-options"), h.get("x-frame-options")))

    rc, body, _ = curl(dst, ["https://api.%s:%d/" % (DOMAIN, HTTPS_PUB)])
    m = re.search(r"<title>([^<]*)</title>", body or "")
    R.rec("C 品牌", "控制台首屏标题是本品牌", m and m.group(1) == SITE, m.group(1) if m else "无 title")

    rc, body, _ = curl(dst, ["https://api.%s:%d/api/status" % (DOMAIN, HTTPS_PUB)])
    R.rec("C 品牌", "服务器地址已改成 https 正式域名", '"server_address":"https://api.%s"' % DOMAIN in (body or "")
          .replace(" ", ""), re.search(r'"server_address":"[^"]*"', body or "") and
          re.search(r'"server_address":"[^"]*"', body).group(0))

    envkv = cr.read_env(os.path.join(dst, "deploy", ".env"))
    R.rec("C 品牌", "运营台预览链接已改成 https 官网", envkv.get("MARKETING_URL") == "https://www.%s" % DOMAIN,
          envkv.get("MARKETING_URL"))

    rc, body, _ = curl(dst, ["https://www.%s:%d/brands/xishu/brand.json" % (DOMAIN, HTTPS_PUB)])
    try:
        cu = json.loads(body).get("console_url")
    except ValueError:
        cu = None
    R.rec("C 品牌", "官网「控制台」按钮指向 https 控制台", cu == "https://api.%s:%d/" % (DOMAIN, HTTPS_PUB), cu)

    # TLS 版本
    rc11, _, _ = curl(dst, ["--tls-max", "1.1", "-o", "/dev/null", "https://api.%s:%d/" % (DOMAIN, HTTPS_PUB)])
    R.rec("C TLS", "拒绝 TLS 1.0/1.1", rc11 != 0, "curl rc=%s" % rc11)
    # macOS 自带 curl 不支持 --tlsv1.3，用 openssl 握手确认
    p13 = subprocess.run(["openssl", "s_client", "-connect", "127.0.0.1:%d" % HTTPS_PUB, "-servername",
                          "api." + DOMAIN, "-tls1_3"], input="", capture_output=True, text=True, timeout=15)
    R.rec("C TLS", "支持 TLS 1.3", "TLSv1.3" in p13.stdout, (re.findall(r"Protocol\s*:\s*\S+|New, \S+", p13.stdout)
                                                         or ["握手失败"])[0])
    p = subprocess.run(["openssl", "x509", "-noout", "-ext", "subjectAltName", "-in",
                        os.path.join(le_dir, "live", DOMAIN, "fullchain.pem")], capture_output=True, text=True)
    sans = re.findall(r"DNS:([^,\s]+)", p.stdout)
    R.rec("C TLS", "证书覆盖 裸域/www/api/staff 四个名字",
          set(sans) >= {DOMAIN, "www." + DOMAIN, "api." + DOMAIN, "staff." + DOMAIN}, ",".join(sans))

    # 旧端口不再对外
    for port in (PORTS["HTTP_PORT"], PORTS["CONSOLE_PORT"], PORTS["STAFF_HTTP_PORT"]):
        rc, _, _ = curl(dst, ["-o", "/dev/null", "http://127.0.0.1:%d/" % port], timeout=4)
        R.rec("C 端口", "旧端口 %d 不再对外" % port, rc != 0, "curl rc=%s" % rc)

    # 4. 经 HTTPS 完成一次计费调用（--with-mock 的假上游代替货源，真实模型调用在 M3 做）
    print("\n== D 经 HTTPS 的计费调用 ==")
    adm = cr.read_env(os.path.join(dst, "deploy", "admin.local.env"))
    nb = "http://127.0.0.1:%d" % PORTS["NEWAPI_PORT"]
    ah, _ = cr.login(nb, adm["ADMIN_USER"], adm["ADMIN_PASS"])
    stamp = time.strftime("%H%M%S")
    uid = cr.create_user(nb, ah, "m2user%s" % stamp, "M2p!%sxY" % stamp, 2_000_000)
    uh, _ = cr.login(nb, "m2user%s" % stamp, "M2p!%sxY" % stamp)
    key = cr.create_key(nb, uh, "m2-%s" % stamp)
    q0 = cr.user_quota(nb, ah, uid)
    # 新渠道要等 new-api 内存缓存刷新（compose 里 SYNC_FREQUENCY=15 秒）才可用
    t0 = time.time()
    while True:
        rc, body, _ = curl(dst, ["-H", "Authorization: Bearer " + key, "-H", "Content-Type: application/json",
                                 "-d", '{"model":"mock-chat","messages":[{"role":"user","content":"m2"}]}',
                                 "https://api.%s:%d/v1/chat/completions" % (DOMAIN, HTTPS_PUB)], timeout=60)
        if '"choices"' in (body or "") or time.time() - t0 > 40:
            break
        time.sleep(3)
    R.rec("D 调用", "https://api…/v1/chat/completions 成功", '"choices"' in (body or ""),
          "%s（装完 %.0f 秒内可用）" % ((body or "")[:60], time.time() - t0))
    time.sleep(1.5)
    q1 = cr.user_quota(nb, ah, uid)
    R.rec("D 调用", "按 token 扣费", q1 < q0, "%d → %d" % (q0, q1))

    if a.down:
        cr.run(["docker", "compose", "-p", NAME, "--profile", "edge", "down"], cwd=os.path.join(dst, "deploy"))
        print("  预演栈已停止（文件保留在 %s）" % dst)
    else:
        print("\n  预演栈保留运行，浏览器打开（自签名证书会提示不安全，点「高级 → 继续前往」）：")
        print("    https://www.%s:%d/   https://api.%s:%d/   https://staff.%s:%d/login"
              % (DOMAIN, HTTPS_PUB, DOMAIN, HTTPS_PUB, DOMAIN, HTTPS_PUB))
        print("  停止：cd %s/deploy && docker compose -p %s --profile edge down" % (dst, NAME))
    return R.dump(a.json, {"dir": dst, "domain": DOMAIN, "https_port": HTTPS_PUB})


if __name__ == "__main__":
    sys.exit(main())
