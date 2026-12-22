#!/usr/bin/env python3
"""端到端验收：注册 → 开 Key → 调用 → 计量 → 充值 → 开票 → 对账。

全部打在自己的实例上，上游用确定性假上游（mock-upstream），不花钱。

用法：
  python3 ops/e2e.py --base http://127.0.0.1:8089 --admin-base http://127.0.0.1:3100
  python3 ops/e2e.py --skip-invoice          # 没起 invoice 服务时
退出码 0 = 全部通过。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relayctl  # noqa: E402

ROOT = relayctl.ROOT
RESULTS = []


def step(name, ok, detail=""):
    RESULTS.append({"step": name, "ok": bool(ok), "detail": str(detail)[:400]})
    print("  %s %-28s %s" % ("PASS" if ok else "FAIL", name, str(detail)[:150]))
    return ok


def http_json(method, url, body=None, headers=None, timeout=60):
    data = None
    hdrs = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"{}")
        except ValueError:
            return e.code, {"raw": raw[:200].decode("utf-8", "replace")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8089", help="对外入口（经 nginx）")
    ap.add_argument("--admin-base", default="http://127.0.0.1:3100", help="管理面直连")
    ap.add_argument("--skip-invoice", action="store_true")
    ap.add_argument("--json", default=None)
    a = ap.parse_args()

    admin = relayctl.ensure_admin(a.admin_base)
    stamp = time.strftime("%H%M%S")
    uname = "e2e_%s" % stamp
    upass = "T%s!aB9" % stamp
    print("端到端验收 @ %s" % a.base)

    # 1. 建用户（管理员代建，等价于企业内开通账号）
    s, r = http_json("POST", a.admin_base + "/api/user/", {
        "username": uname, "password": upass, "display_name": "验收账号 " + stamp,
        "group": "default", "role": 1, "status": 1,
    }, admin.headers)
    if not step("创建企业账号", s == 200 and r.get("success"), r.get("message", "")):
        return finish(a)
    # 余额只能走专门的管理接口（服务端有审计），编辑用户接口不改钱
    found = http_json("GET", "%s/api/user/search?keyword=%s" % (a.admin_base, uname), None, admin.headers)[1]
    uid = next(x["id"] for x in (found.get("data") or {}).get("items", []) if x["username"] == uname)
    s, r = http_json("POST", a.admin_base + "/api/user/manage", {
        "id": uid, "action": "add_quota", "value": 2_000_000, "mode": "add"}, admin.headers)
    step("发放额度", s == 200 and r.get("success"), r.get("message", ""))

    # 2. 该账号登录
    s, r = http_json("POST", a.admin_base + "/api/user/login", {"username": uname, "password": upass})
    ok = s == 200 and r.get("success")
    if not step("账号登录", ok, r.get("message", "")):
        return finish(a)
    u = r["data"]
    uh = {"Authorization": "Bearer " + u["access_token"], "New-Api-User": str(u["user"]["id"])}

    # 3. 开 Key
    s, r = http_json("POST", a.admin_base + "/api/token/", {
        "name": "e2e-" + stamp, "remain_quota": 0, "unlimited_quota": True,
        "expired_time": -1, "model_limits_enabled": False, "group": "default",
    }, uh)
    ok = s == 200 and r.get("success")
    if not step("创建 API Key", ok, r.get("message", "")):
        return finish(a)
    # 列出拿明文 key
    s, r = http_json("GET", a.admin_base + "/api/token/?p=1&size=20", None, uh)
    items = (r.get("data") or {}).get("items") or (r.get("data") or [])
    key = None
    for it in items:
        if it.get("name") == "e2e-" + stamp:
            # 列表里的 key 是脱敏的，明文要走专门的接口
            s, rk = http_json("POST", "%s/api/token/%d/key" % (a.admin_base, it["id"]), {}, uh)
            key = rk.get("data", {}).get("key") if isinstance(rk.get("data"), dict) else rk.get("data")
    if not step("取得 Key 明文", bool(key), "找到 %d 把" % len(items)):
        return finish(a)
    if key and not key.startswith("sk-"):
        key = "sk-" + key

    # 4. 经 nginx → gate → new-api → 假上游 调用
    before = user_quota(a.admin_base, admin, uid)
    s, r = http_json("POST", a.base + "/v1/chat/completions", {
        "model": "mock-chat", "messages": [{"role": "user", "content": "端到端验收"}],
    }, {"Authorization": "Bearer " + key})
    ok = s == 200 and (r.get("choices") or r.get("usage"))
    step("模型调用（非流式）", ok, "status=%s usage=%s" % (s, (r.get("usage") or {})))
    time.sleep(1.5)
    after = user_quota(a.admin_base, admin, uid)
    spent = before - after
    step("按 token 扣费", spent > 0, "余额 %s → %s，扣 %s" % (before, after, spent))

    # 5. 流式调用
    s2 = http_raw_post_status(a.base + "/v1/chat/completions", {
        "model": "mock-chat", "messages": [{"role": "user", "content": "流式"}], "stream": True,
    }, {"Authorization": "Bearer " + key})
    step("模型调用（流式）", s2 == 200, "status=%s" % s2)

    # 6. 无 Key 必须被拒
    s3, _ = http_json("POST", a.base + "/v1/chat/completions", {
        "model": "mock-chat", "messages": [{"role": "user", "content": "x"}],
    })
    step("无 Key 被拒", s3 in (401, 403), "status=%s" % s3)

    # 7. 越权：普通用户读管理员配置
    s4, _ = http_json("GET", a.admin_base + "/api/option/", None, uh)
    step("普通用户读配置被拒", s4 in (401, 403), "status=%s" % s4)

    # 8. 注册默认关闭
    s5, r5 = http_json("POST", a.admin_base + "/api/user/register", {
        "username": "reg_" + stamp, "password": "T!aB9" + stamp, "password2": "T!aB9" + stamp,
    })
    step("注册默认关闭", s5 in (401, 403) or not r5.get("success"), r5.get("message", ""))

    # 9. 开票
    if not a.skip_invoice:
        order = "E2E-" + stamp
        s6, r6 = http_json("POST", a.base + "/invoice/apply", {
            "order_id": order, "buyer_name": "验收科技有限公司",
            "buyer_taxno": "91110000MA0000000X", "amount": 128.5,
        }, admin.headers)
        ok = s6 == 200 and r6.get("invoice_no")
        step("开票申请", ok, r6.get("invoice_no") or r6)
        if ok:
            s7 = http_raw_status(a.base + r6["url"])
            step("发票页面渲染", s7 == 200, "status=%s" % s7)
        s8, r8 = http_json("GET", a.base + "/invoice/list", None, uh)
        step("普通用户不能归集发票", s8 == 403,
             "status=%s %s" % (s8, r8.get("error", "")))

    # 10. 账务一致性：再打 4 笔，总扣费应为单笔的整数倍
    q0 = user_quota(a.admin_base, admin, uid)
    for _ in range(4):
        http_json("POST", a.base + "/v1/chat/completions", {
            "model": "mock-chat", "messages": [{"role": "user", "content": "对账"}],
        }, {"Authorization": "Bearer " + key})
    time.sleep(2)
    q1 = user_quota(a.admin_base, admin, uid)
    step("多笔扣费线性一致", (q0 - q1) == spent * 4, "4 笔共扣 %s，单笔 %s" % (q0 - q1, spent))

    return finish(a)


def http_raw_post_status(url, body, headers=None):
    data = json.dumps(body).encode()
    hdrs = {"Content-Type": "application/json"}
    hdrs.update(headers or {})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=hdrs, method="POST"),
                                    timeout=60) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


def http_raw_status(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "e2e/1.0"}), timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


def user_quota(admin_base, admin, uid):
    s, r = http_json("GET", "%s/api/user/%d" % (admin_base, uid), None, admin.headers)
    if s == 200 and r.get("success"):
        return r["data"].get("quota", 0)
    return -1


def finish(a):
    ok = sum(1 for x in RESULTS if x["ok"])
    bad = len(RESULTS) - ok
    print("\n结果：%d 通过 / %d 失败" % (ok, bad))
    if a.json:
        os.makedirs(os.path.dirname(a.json) or ".", exist_ok=True)
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump({"base": a.base, "passed": ok, "failed": bad, "steps": RESULTS},
                      f, ensure_ascii=False, indent=2)
        print("报告 → %s" % a.json)
    sys.exit(0 if bad == 0 else 1)


if __name__ == "__main__":
    main()
