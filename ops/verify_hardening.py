#!/usr/bin/env python3
"""加固项逐条核验：输出 PASS/FAIL 表 + JSON 报告，退出码 = 失败数（0 为全通过）。

检查分三类：
  A. 对外暴露面（经 nginx 实测）
  B. 应用配置（读 new-api 的 option / 环境变量）
  C. 容器与主机加固（docker inspect / 文件权限）

用法：python3 ops/verify_hardening.py --base http://127.0.0.1:8089
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "ops"))
import relayctl  # noqa: E402

ROWS = []
PREFIX = os.environ.get("RELAY_PREFIX", "relay-enterprise")


def rec(group, name, ok, detail=""):
    ROWS.append({"group": group, "name": name, "ok": bool(ok), "detail": str(detail)[:200]})
    print("  %s [%s] %-42s %s" % ("PASS" if ok else "FAIL", group, name, str(detail)[:110]))


def req(url, method="GET", body=None, headers=None, timeout=15, noredirect=True):
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"User-Agent": "hardening-check/1.0"}
    if data:
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    r = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()
    except Exception as e:  # noqa: BLE001
        return 0, {}, str(e).encode()


def docker(*args):
    p = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)
    return p.stdout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8089")
    ap.add_argument("--admin-base", default="http://127.0.0.1:3100")
    ap.add_argument("--json", default=os.path.join(ROOT, "reports", "hardening.json"))
    a = ap.parse_args()
    base = a.base.rstrip("/")

    print("加固核验 @ %s\n" % base)

    # ---------- A. 对外暴露面 ----------
    s, h, _ = req(base + "/api/status")
    low = {k.lower(): v for k, v in h.items()}
    rec("暴露面", "不泄露上游版本响应头",
        "x-new-api-version" not in low and "x-oneapi-request-id" not in low, str(list(low)))
    rec("暴露面", "Server 头不含版本号", "nginx" in low.get("server", "").lower() and "/" not in low.get("server", ""),
        low.get("server", ""))
    body = json.loads(req(base + "/api/status")[2] or b"{}")
    ver = (body.get("data") or {}).get("version", "")
    rec("暴露面", "/api/status 版本号已改写", not re.match(r"^v?\d+\.\d+\.\d+-rc\.", ver), ver)

    s, _, _ = req(base + "/mj/image/1")
    rec("暴露面", "未修复的 /mj/image IDOR 已封", s == 404, "status=%s" % s)

    s, _, _ = req(base + "/v1/chat/completions", "POST", {"model": "mock-chat", "messages": []})
    rec("暴露面", "模型接口无 Key 时拒绝", s in (401, 403), "status=%s" % s)

    s, h2, _ = req(base + "/")
    hs = {k.lower() for k in h2}
    rec("暴露面", "安全响应头齐备",
        {"x-content-type-options", "x-frame-options", "referrer-policy"} <= hs, ",".join(sorted(hs & {
            "x-content-type-options", "x-frame-options", "referrer-policy"})))

    # 登录限流：连续快速打，应出现 429
    # 登录口现在用的是"10 分钟 20 次"的硬限流（突发 18），所以要打够 25 次才看得到 429
    codes = []
    for _ in range(25):
        codes.append(req(base + "/api/user/login", "POST",
                         {"username": "nosuchuser", "password": "x" * 8})[0])
    rec("暴露面", "登录接口有按 IP 限流", 429 in codes,
        "25 次里出现 429：%s" % sorted(set(codes)))

    # 端口暴露
    out = docker("ps", "--format", "{{.Names}}\t{{.Ports}}")
    pub = {}
    for line in out.splitlines():
        if not line.strip():
            continue
        name, _, ports = line.partition("\t")
        pub[name] = ports
    na = pub.get(PREFIX + "-new-api-1", "")
    rec("暴露面", "new-api 只绑回环", "127.0.0.1" in na and "0.0.0.0" not in na, na)
    # 容器自身的 EXPOSE（形如 5432/tcp）不是"发布到宿主"，要看有没有 "->" 映射
    pg = pub.get(PREFIX + "-postgres-1", "")
    rec("暴露面", "数据库不对宿主发布", "->" not in pg, pg or "未发布")
    rd = pub.get(PREFIX + "-redis-1", "")
    rec("暴露面", "Redis 不对宿主发布", "->" not in rd, rd or "未发布")

    # ---------- B. 应用配置 ----------
    api = relayctl.ensure_admin(a.admin_base)
    o = api.options()

    def opt(k, default=""):
        return o.get(k, default)

    rec("应用配置", "注册默认关闭", opt("RegisterEnabled") != "true", opt("RegisterEnabled"))
    rec("应用配置", "新用户不送额度", opt("QuotaForNewUser") in ("0", ""), opt("QuotaForNewUser"))
    rec("应用配置", "邀请返利关闭", opt("QuotaForInviter") in ("0", "") and opt("QuotaForInvitee") in ("0", ""),
        "%s/%s" % (opt("QuotaForInviter"), opt("QuotaForInvitee")))
    rec("应用配置", "签到关闭", opt("CheckInEnabled") != "true", opt("CheckInEnabled"))
    rec("应用配置", "passkey 关闭", opt("passkey.enabled") != "true", opt("passkey.enabled"))
    rec("应用配置", "SSRF 防护开启", opt("fetch_setting.enable_ssrf_protection") == "true",
        opt("fetch_setting.enable_ssrf_protection"))
    rec("应用配置", "禁止私网地址", opt("fetch_setting.allow_private_ip") != "true",
        opt("fetch_setting.allow_private_ip"))
    rec("应用配置", "未定价模型不默认放行", opt("allow_unset_model_ratio_model") != "true",
        opt("allow_unset_model_ratio_model"))
    rec("应用配置", "关闭免预扣旁路 (trust_quota_usd)", opt("quota_setting.trust_quota_usd") in ("0", ""),
        opt("quota_setting.trust_quota_usd"))
    rec("应用配置", "关掉渠道自动测活（防意外外呼）",
        opt("monitor_setting.auto_test_channel_enabled") != "true",
        opt("monitor_setting.auto_test_channel_enabled"))
    rec("应用配置", "敏感词占位配置已关", opt("CheckSensitiveEnabled") != "true", opt("CheckSensitiveEnabled"))

    # 闸门的账务库连通性：这一项查不出来时，整套防并发透支会静默失效（红队 RT-02）
    try:
        gate_port = "3101"
        try:   # 端口以本实例 deploy/.env 为准（gen-env 默认 3001，开发栈用 3101）
            for ln in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "deploy", ".env"), encoding="utf-8"):
                if ln.startswith("GATE_PORT="):
                    gate_port = ln.strip().split("=", 1)[1] or gate_port
        except OSError:
            pass
        s_rz, _, b_rz = req("http://127.0.0.1:%s/gate/readyz" % gate_port)
        rz = json.loads(b_rz or b"{}")
    except Exception:
        s_rz, rz = 0, {}
    rec("应用配置", "闸门账务库就绪（未降级）", s_rz == 200 and rz.get("ready") is True,
        "%s %s" % (s_rz, rz))

    env = docker("inspect", PREFIX + "-new-api-1",
                 "--format", "{{range .Config.Env}}{{println .}}{{end}}")
    envd = dict(l.split("=", 1) for l in env.splitlines() if "=" in l)
    rec("应用配置", "DEBUG 关闭（否则会打印完整请求体）", envd.get("DEBUG") != "true", envd.get("DEBUG"))
    rec("应用配置", "错误日志不落库", envd.get("ERROR_LOG_ENABLED") != "true", envd.get("ERROR_LOG_ENABLED"))
    rec("应用配置", "批量延迟落库关闭（对账即时）", envd.get("BATCH_UPDATE_ENABLED") != "true",
        envd.get("BATCH_UPDATE_ENABLED"))
    rec("应用配置", "限流已启用", envd.get("GLOBAL_API_RATE_LIMIT_ENABLED") != "false",
        "api=%s critical=%s" % (envd.get("GLOBAL_API_RATE_LIMIT"), envd.get("CRITICAL_RATE_LIMIT")))

    # ---------- C. 容器与文件 ----------
    insp = json.loads(docker("inspect", PREFIX + "-new-api-1") or "[{}]")[0]
    hc = insp.get("HostConfig", {})
    rec("容器加固", "根文件系统只读", hc.get("ReadonlyRootfs") is True, hc.get("ReadonlyRootfs"))
    rec("容器加固", "禁止提权 no-new-privileges",
        any("no-new-privileges" in s for s in (hc.get("SecurityOpt") or [])), hc.get("SecurityOpt"))
    rec("容器加固", "丢弃全部 capability", (hc.get("CapDrop") or []) == ["ALL"], hc.get("CapDrop"))
    rec("容器加固", "内存上限已设", bool(hc.get("Memory")), hc.get("Memory"))

    for c in (PREFIX + "-gate-1", PREFIX + "-pay-1", PREFIX + "-invoice-1"):
        try:
            i = json.loads(docker("inspect", c) or "[{}]")[0]["HostConfig"]
            rec("容器加固", "%s 只读+丢能力" % c.split("-")[-2],
                i.get("ReadonlyRootfs") is True and (i.get("CapDrop") or []) == ["ALL"], "")
        except Exception:
            rec("容器加固", "%s 未运行" % c, False, "")

    p = os.path.join(ROOT, "deploy", ".env")
    mode = stat.S_IMODE(os.stat(p).st_mode) if os.path.exists(p) else 0
    rec("密钥卫生", "deploy/.env 权限 600", mode == 0o600, oct(mode))
    ap2 = os.path.join(ROOT, "deploy", "admin.local.env")
    mode2 = stat.S_IMODE(os.stat(ap2).st_mode) if os.path.exists(ap2) else 0
    rec("密钥卫生", "管理员凭据权限 600", mode2 == 0o600, oct(mode2))

    ok = sum(1 for r in ROWS if r["ok"])
    bad = len(ROWS) - ok
    print("\n合计：%d 通过 / %d 失败（共 %d 项）" % (ok, bad, len(ROWS)))
    os.makedirs(os.path.dirname(a.json) or ".", exist_ok=True)
    with open(a.json, "w", encoding="utf-8") as f:
        json.dump({"base": base, "passed": ok, "failed": bad, "rows": ROWS}, f,
                  ensure_ascii=False, indent=2)
    print("报告 → %s" % a.json)
    sys.exit(bad)


if __name__ == "__main__":
    main()
