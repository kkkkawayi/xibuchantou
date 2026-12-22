#!/usr/bin/env python3
"""M3 验收：品牌配置化 + 第二套实例 1 小时内复制 + 出厂预置上游实测调通（真实模型）。

角色对应（本机模拟，结构与线上一致）：
  甲方主平台   = 本机开发栈 relay-enterprise（控制台 :8089），它的上游接一个真实模型：
                 DeepSeek，经本机 magpie 网关（host.docker.internal:3425，密钥不经过本项目）
  经销商实例   = /tmp/m3dealer-*：从「仓库 clone 下来」的干净目录，install.sh 一条命令装好，
                 出厂预置上游 = 主平台，填的是主平台给该经销商签发的专属密钥（密钥文件放在项目目录之外）
  终端客户     = 经销商实例里新开的用户，调 deepseek-chat → 经销商 → 主平台 → DeepSeek

计时口径（需求书 M3 / 争议清单 D2）：空目录开始复制 → 首次真实模型调用成功。

用法：
  python3 ops/accept_m3.py          # 跑完保留经销商实例，浏览器可审核（营销站 :8488 控制台 :8489 运营台 :8490）
  python3 ops/accept_m3.py --down
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import re
import secrets
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleanroom as cr  # noqa: E402
import relayctl  # noqa: E402  主平台（本机开发栈）的管理入口

NAME = "m3dealer"
SLUG = "qinchuan"
SITE = "秦川智算"
ACCENT = "#9E2A2B"
PORTS = {"NEWAPI_PORT": 3400, "GATE_PORT": 3401, "PAY_PORT": 3402, "INVOICE_PORT": 3403,
         "STAFF_PORT": 3404, "MONITOR_PORT": 3405,
         "HTTP_PORT": 8488, "CONSOLE_PORT": 8489, "STAFF_HTTP_PORT": 8490}
MAIN_ADMIN = "http://127.0.0.1:3100"
MAIN_EDGE_FROM_CONTAINER = "http://host.docker.internal:8089"   # 经销商容器看主平台的对外入口
MAGPIE = "http://127.0.0.1:3425"
REAL_CH = "DeepSeek 真实上游（经本机 magpie）"
MODEL = "deepseek-chat"


def ensure_real_channel(R):
    """主平台：确保有一条真实模型渠道（deepseek-chat → magpie 的 deepseek/deepseek-flash）。"""
    s, r = cr.http("GET", MAGPIE + "/v1/models", headers={"Authorization": "Bearer magpie"}, timeout=8)
    ids = [m.get("id") for m in (r.get("data") or [])] if s == 200 else []
    if not R.rec("A 主平台", "真实模型网关可用（magpie）", "deepseek/deepseek-flash" in ids,
                 "HTTP %s，%d 个模型" % (s, len(ids))):
        return False
    api = relayctl.ensure_admin(MAIN_ADMIN)
    body = {"name": REAL_CH, "type": 1, "key": "magpie", "base_url": "http://host.docker.internal:3425",
            "models": MODEL, "group": "default",
            "model_mapping": json.dumps({MODEL: "deepseek/deepseek-flash"}),
            "priority": 0, "weight": 0}
    items = api.call("GET", "/api/channel/?p=1&page_size=100").get("items", [])
    cur = next((c for c in items if c["name"] == REAL_CH), None)
    if cur:
        body["id"] = cur["id"]
        api.call("PUT", "/api/channel/", body)
    else:
        body["status"] = 1
        api.call("POST", "/api/channel/", {"mode": "single", "channel": body})
    items = api.call("GET", "/api/channel/?p=1&page_size=100").get("items", [])
    cur = next((c for c in items if c["name"] == REAL_CH), None)
    s, r = cr.http("GET", "%s/api/channel/test/%d?model=%s" % (MAIN_ADMIN, cur["id"], MODEL),
                   headers=api.headers, timeout=120)
    return R.rec("A 主平台", "主平台真实渠道测试通过", isinstance(r, dict) and r.get("success"),
                 "渠道 #%d %s" % (cur["id"], (r.get("message") or "")[:60] if isinstance(r, dict) else r))


def staff_session(base):
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))

    def go(path, form=None):
        # 运营台在 nginx 上是 1 次/秒、突发 5 的严格限流（防爆破）；脚本连点会被 503，按人手速度来
        time.sleep(1.1)
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        req = urllib.request.Request(base + path, data=data)
        try:
            with op.open(req, timeout=20) as r:
                return r.status, r.read().decode("utf-8", "replace"), r.geturl()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace"), base + path
    return go


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--down", action="store_true")
    ap.add_argument("--json", default=os.path.join(cr.ROOT, "reports", "m3-acceptance.json"))
    a = ap.parse_args()
    R = cr.Rows()
    print("M3 验收：第二套品牌实例复制 + 出厂预置上游 + 真实模型调用\n")

    # ---------------- A 主平台：真实上游 + 给经销商签发专属密钥
    print("== A 主平台准备（甲方侧）==")
    if not ensure_real_channel(R):
        return R.dump(a.json)
    main_api = relayctl.ensure_admin(MAIN_ADMIN)
    stamp = time.strftime("%m%d%H%M%S")
    dealer_user, dealer_pass = "dealer_qc_%s" % stamp, "Dq!%s%sZ" % (stamp, secrets.token_hex(3))
    dealer_uid = cr.create_user(MAIN_ADMIN, main_api.headers, dealer_user, dealer_pass, 5_000_000, "经销商·秦川智算")
    dh, _ = cr.login(MAIN_ADMIN, dealer_user, dealer_pass)
    dealer_key = cr.create_key(MAIN_ADMIN, dh, "经销商出厂密钥-%s" % SLUG)
    keyfile = "/tmp/m3-upstream-%s.key" % stamp          # 项目目录之外，模拟 /root/.upstream.key
    fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, dealer_key.encode())
    os.close(fd)
    R.rec("A 主平台", "签发经销商专属密钥（主平台账号 + Key）", dealer_key.startswith("sk-"),
          "账号 %s，额度 10 元，密钥文件 %s（600）" % (dealer_user, keyfile))
    main_q0 = cr.user_quota(MAIN_ADMIN, main_api.headers, dealer_uid)

    # ---------------- B 从空目录复制第二套实例
    print("\n== B 第二套实例：空目录 → 一键安装（计时开始）==")
    t0 = time.time()
    dst = cr.make_clean_copy(NAME, PORTS, "172.30.8.0/24")
    print("  干净目录：%s" % dst)
    env = dict(os.environ, RELAY_PREFIX=NAME)
    rc, out, err, dur = cr.run(
        ["bash", "install.sh", "--yes", "--site-name", SITE, "--slug", SLUG, "--admin-domain", "qinchuan.localhost",
         "--upstream-url", MAIN_EDGE_FROM_CONTAINER, "--upstream-key-file", keyfile,
         "--upstream-models", MODEL, "--upstream-name", "西枢主平台（出厂预置）"],
        cwd=dst, env=env, timeout=2400)
    R.rec("B 复制", "install.sh 退出码 0", rc == 0, "安装耗时 %.1f 分钟" % (dur / 60))
    if rc != 0:
        print(out[-3000:], err[-1500:])
        return R.dump(a.json)
    R.rec("B 复制", "安装时预置渠道连通性测试通过", "渠道连通性测试：通过" in out,
          ([l.strip() for l in out.splitlines() if "连通性" in l] or ["未见"])[-1])

    adm = cr.read_env(os.path.join(dst, "deploy", "admin.local.env"))
    nb = "http://127.0.0.1:%d" % PORTS["NEWAPI_PORT"]
    ah, _ = cr.login(nb, adm["ADMIN_USER"], adm["ADMIN_PASS"])
    s, r = cr.http("GET", nb + "/api/channel/?p=1&page_size=50", None, ah)
    chans = (r.get("data") or {}).get("items") or []
    pre = [c for c in chans if c["base_url"].rstrip("/") == MAIN_EDGE_FROM_CONTAINER]
    R.rec("B 复制", "出厂即有且只有主平台这一条货源", len(pre) == 1 and len(chans) == 1,
          "; ".join("%s → %s" % (c["name"], c["base_url"]) for c in chans))

    # 密钥不入库：除运行数据目录外，任何文件里都不能出现密钥明文
    leaked = []
    for dirpath, dirs, files in os.walk(dst):
        rel = os.path.relpath(dirpath, dst)
        if rel.startswith(os.path.join("deploy", "data")) or rel.startswith(os.path.join("deploy", "backups")):
            continue
        for fn in files:
            p = os.path.join(dirpath, fn)
            try:
                if dealer_key.encode() in open(p, "rb").read():
                    leaked.append(os.path.relpath(p, dst))
            except OSError:
                pass
    R.rec("B 复制", "密钥明文不出现在项目文件里（只在数据库）", not leaked, leaked or "0 处")

    # ---------------- C 终端客户真实调用
    print("\n== C 终端客户 → 经销商 → 主平台 → DeepSeek 真实调用 ==")
    cuser, cpass = "cust_%s" % stamp, "Cu!%s%sQ" % (stamp, secrets.token_hex(3))
    cuid = cr.create_user(nb, ah, cuser, cpass, 2_000_000, "终端客户")
    ch, _ = cr.login(nb, cuser, cpass)
    ckey = cr.create_key(nb, ch, "客户Key")
    cq0 = cr.user_quota(nb, ah, cuid)
    edge = "http://127.0.0.1:%d" % PORTS["CONSOLE_PORT"]
    t_call = time.time()
    while True:
        s, r = cr.http("POST", edge + "/v1/chat/completions", {
            "model": MODEL, "max_tokens": 800,
            "messages": [{"role": "user", "content": "用一句话（30 字以内）介绍你自己。"}]},
            {"Authorization": "Bearer " + ckey}, timeout=120)
        if s == 200 or time.time() - t_call > 45:
            break
        time.sleep(3)
    elapsed = (time.time() - t0) / 60
    content = ""
    if s == 200:
        content = ((r.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    R.rec("C 调用", "终端客户调用 deepseek-chat 成功（真实模型回复）", s == 200 and content.strip(),
          "HTTP %s：%s" % (s, (content or str(r))[:70].replace("\n", " ")))
    R.rec("C 调用", "从空目录到首次真实调用 ≤ 60 分钟", s == 200 and elapsed <= 60, "%.1f 分钟" % elapsed)
    time.sleep(2)
    cq1 = cr.user_quota(nb, ah, cuid)
    main_q1 = cr.user_quota(MAIN_ADMIN, main_api.headers, dealer_uid)
    R.rec("C 计费", "经销商实例向终端客户扣费", cq1 < cq0, "%d → %d" % (cq0, cq1))
    R.rec("C 计费", "主平台向经销商扣费（批发收入）", main_q1 < main_q0, "%d → %d" % (main_q0, main_q1))

    # ---------------- D 品牌：独立 + 换皮不改代码
    print("\n== D 品牌配置化 ==")
    s, r = cr.http("GET", nb + "/api/status")
    R.rec("D 品牌", "控制台站名是经销商品牌", (r.get("data") or {}).get("system_name") == SITE,
          (r.get("data") or {}).get("system_name"))
    mk = "http://127.0.0.1:%d" % PORTS["HTTP_PORT"]
    st, home = cr.http("GET", mk + "/")
    home = home.get("raw", "") if isinstance(home, dict) else ""
    R.rec("D 品牌", "营销站首页就是本品牌（静态 HTML 无模板品牌名）",
          SITE in home and "国云智枢" not in home and "示例品牌" not in home and "00000000" not in home,
          (re.search(r"<title>([^<]*)", home) or [None, "无标题"])[1])
    for path in ("/brands/guoyun-zhishu/", "/brands/demo-client/", "/index.html"):
        st, _ = cr.http("GET", mk + path)
        R.rec("D 品牌", "看不到其他品牌/方案稿 %s" % path, st == 404, st)
    st, ctl = cr.http("GET", edge + "/")
    ctl = ctl.get("raw", "") if isinstance(ctl, dict) else ""
    R.rec("D 品牌", "控制台首屏标题是本品牌", "<title>%s</title>" % SITE in ctl,
          (re.search(r"<title>([^<]*)", ctl) or [None, "无"])[1])

    # 员工运营台：引导管理员 → 登录 → 品牌设置改主题色/轮播/客服微信（等价于运营人员在后台点保存）
    staff = "http://127.0.0.1:%d" % PORTS["STAFF_HTTP_PORT"]
    envkv = cr.read_env(os.path.join(dst, "deploy", ".env"))
    go = staff_session(staff)
    su, sp = "qcadmin", "Qc-%s!a9%s" % (secrets.token_urlsafe(9), secrets.token_hex(2))
    st, body, _ = go("/setup", {"token": envkv.get("STAFF_ADMIN_TOKEN", ""), "username": su,
                                "password": sp, "password2": sp})
    sf = os.path.join(dst, "deploy", "admin.staff.env")
    fd = os.open(sf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, ("%s / %s\n" % (su, sp)).encode())
    os.close(fd)
    go("/login", {"username": su, "password": sp})
    st, body, _ = go("/brand-settings")
    m = re.search(r'name="csrf" value="([^"]+)"', body)
    # 以「登录后能打开仅 admin 可见的品牌设置页」为准，不看登录跳转本身（跳转那一下可能撞上限流）
    R.rec("D 品牌", "运营台管理员引导 + 登录", st == 200 and m, "品牌设置页 HTTP %s" % st)
    form = {"csrf": m.group(1) if m else "", "name": SITE, "tagline": "秦川大地的模型出口",
            "wechat": "qinchuan-ai", "footer": "%s · 技术支持请联系客服" % SITE, "legal_icp": "",
            "theme_color": ACCENT, "theme_color_text": ACCENT}
    for i, (t, x) in enumerate([("一个地址接全部模型", "DeepSeek / 通义千问统一接入"),
                                ("按量计费 对公开票", "企业充值、月度对账、发票自助申请"),
                                ("正文不留存", "只记 token 数，不存对话内容")], start=1):
        form["slide_title_%d" % i], form["slide_text_%d" % i] = t, x
    st, body, url = go("/brand-settings", form)
    R.rec("D 品牌", "后台品牌设置保存成功", "ok=saved" in url, "HTTP %s %s" % (st, url.replace(staff, "")))
    st, cfg = cr.http("GET", mk + "/brands/%s/brand.json" % SLUG)
    envkv = cr.read_env(os.path.join(dst, "deploy", ".env"))
    R.rec("D 品牌", "官网「控制台」按钮指向本实例控制台", cfg.get("console_url") == edge + "/", cfg.get("console_url"))
    R.rec("D 品牌", "运营台预览链接指向本实例营销站", envkv.get("MARKETING_URL") == mk, envkv.get("MARKETING_URL"))
    R.rec("D 品牌", "营销站立即生效：主题色/轮播/客服微信",
          (cfg.get("theme") or {}).get("accent", "").lower() == ACCENT.lower()
          and len(cfg.get("carousel") or []) == 3 and cfg.get("wechat") == "qinchuan-ai",
          "accent=%s 轮播=%d 微信=%s" % ((cfg.get("theme") or {}).get("accent"), len(cfg.get("carousel") or []),
                                     cfg.get("wechat")))

    if a.down:
        cr.run(["docker", "compose", "-p", NAME, "--profile", "edge", "down"], cwd=os.path.join(dst, "deploy"))
    else:
        print("\n  经销商实例保留运行：营销站 %s/  控制台 %s/  运营台 %s/login" % (mk, edge, staff))
        print("  管理员凭据：%s/deploy/admin.local.env、admin.staff.env" % dst)
    return R.dump(a.json, {"dir": dst, "minutes_to_first_real_call": round(elapsed, 1),
                           "dealer_main_account": dealer_user, "key_file": keyfile,
                           "sample_reply": content[:200]})


if __name__ == "__main__":
    sys.exit(main())
