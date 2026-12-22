#!/usr/bin/env python3
"""红队问题的回归验证：把 reports/redteam-before.md 里确认的问题逐条重打一遍。

跑法：python3 ops/redteam_regress.py --base http://127.0.0.1:3101 --admin-base http://127.0.0.1:3100
退出码 0 = 全部已修（攻击不再成立）。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "ops"))
import relayctl  # noqa: E402

OUT = []


def rec(rid, name, fixed, detail=""):
    OUT.append({"id": rid, "name": name, "fixed": bool(fixed), "detail": str(detail)[:300]})
    print("  %s %-6s %-38s %s" % ("PASS" if fixed else "FAIL", rid, name, str(detail)[:120]))


def call(url, method="GET", body=None, headers=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"Content-Type": "application/json"} if data else {}
    hdrs.update(headers or {})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=hdrs, method=method),
                                    timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:  # noqa: BLE001
        return 0, str(e).encode()


def make_user(admin_base, quota, tag):
    api = relayctl.ensure_admin(admin_base)
    st = time.strftime("%H%M%S")
    u, p = "%s_%s" % (tag, st), "R!" + st + "aB9"
    api.call("POST", "/api/user/", {"username": u, "password": p, "display_name": u})
    f = api.call("GET", "/api/user/search?keyword=" + u)
    uid = next(x["id"] for x in f["items"] if x["username"] == u)
    api.call("POST", "/api/user/manage", {"id": uid, "action": "add_quota", "value": quota, "mode": "add"})
    cli = relayctl.Relay(api.base, u, p)
    cli.call("POST", "/api/token/", {"name": "rt", "unlimited_quota": True,
                                     "expired_time": -1, "remain_quota": 0, "group": "default"})
    t = cli.call("GET", "/api/token/?p=1&size=20")
    tid = next(x["id"] for x in (t.get("items") if isinstance(t, dict) else t) if x["name"] == "rt")
    k = cli.call("POST", "/api/token/%d/key" % tid, {})
    k = k["key"] if isinstance(k, dict) else k
    return api, uid, (k if k.startswith("sk-") else "sk-" + k)


def quota(admin_base, api, uid):
    s, r = relayctl.http("GET", "%s/api/user/%d" % (admin_base, uid), headers=api.headers)
    return (r.get("data") or {}).get("quota", -1) if isinstance(r, dict) else -1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:3101", help="gate 直连")
    ap.add_argument("--public", default="http://127.0.0.1:8089")
    ap.add_argument("--admin-base", default="http://127.0.0.1:3100")
    ap.add_argument("--invoice-base", default="http://127.0.0.1:3103")
    a = ap.parse_args()

    print("红队问题回归 @ %s\n" % a.base)

    # ---- RT-01 首笔免检导致余额打成负数 ----
    api, uid, key = make_user(a.admin_base, 4000, "rt01")
    codes = []
    for _ in range(4):
        s, _b = call(a.base + "/v1/chat/completions", "POST",
                     {"model": "mock-chat", "messages": [{"role": "user", "content": "rt01"}]},
                     {"Authorization": "Bearer " + key})
        codes.append(s)
    time.sleep(2)
    q = quota(a.admin_base, api, uid)
    rec("RT-01", "小额账户不会被扣成负余额", q >= 0,
        "状态=%s 余额=4000→%d" % (codes, q))

    # ---- RT-02 闸门降级检测 ----
    s, b = call("http://127.0.0.1:3101/gate/readyz")
    try:
        ready = json.loads(b)
    except ValueError:
        ready = {}
    rec("RT-02", "闸门 readyz 能反映账务库状态",
        s == 200 and ready.get("ready") is True, "%s %s" % (s, b[:80]))

    p = subprocess.run(["docker", "logs", "--since", "60s", (os.environ.get("RELAY_PREFIX", "relay-enterprise") + "-gate-1")],
                       capture_output=True, text=True)
    degraded = "DEGRADED" in p.stdout or "balance lookup failed" in p.stdout
    rec("RT-02", "闸门日志没有降级/查库失败记录", not degraded, "degraded=%s" % degraded)

    # ---- RT-03 发票号可预测 + 匿名遍历 ----
    s, b = call(a.invoice_base + "/apply", "POST",
                {"order_id": "RT03-" + time.strftime("%H%M%S"), "buyer_name": "回归测试",
                 "amount": 10}, api.headers)
    try:
        d = json.loads(b)
    except ValueError:
        d = {}
    no, url = d.get("invoice_no", ""), d.get("url", "")
    # 号码里应当带 12 位随机段（DEMO + 8 位日期 + ≥10 位随机）
    random_part = no[12:] if no.startswith("DEMO") else ""
    rec("RT-03", "发票号不可预测", len(random_part) >= 10, no)
    s_nokey, _ = call(a.invoice_base + url.split("?")[0])
    rec("RT-03", "无访问密钥读不到发票", s_nokey == 404, "status=%s" % s_nokey)
    s_ok, _ = call(a.invoice_base + url)
    rec("RT-03", "带访问密钥可正常打开", s_ok == 200, "status=%s" % s_ok)

    # ---- RT-04 渠道 base_url SSRF（需管理员；此处只验配置层兜底） ----
    o = api.options()
    forced = o.get("fetch_setting.enable_ssrf_protection") == "true" and \
        o.get("fetch_setting.allow_private_ip") != "true"
    rec("RT-04", "SSRF 防护开关处于收紧状态", forced,
        "enable=%s allow_private=%s" % (o.get("fetch_setting.enable_ssrf_protection"),
                                        o.get("fetch_setting.allow_private_ip")))

    ok = sum(1 for r in OUT if r["fixed"])
    bad = len(OUT) - ok
    print("\n结果：%d 已修复 / %d 仍可复现" % (ok, bad))
    path = os.path.join(ROOT, "reports", "redteam-regress.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"base": a.base, "rows": OUT, "fixed": ok, "open": bad}, f,
                  ensure_ascii=False, indent=2)
    print("报告 → %s" % path)
    sys.exit(0 if bad == 0 else 1)


if __name__ == "__main__":
    main()
