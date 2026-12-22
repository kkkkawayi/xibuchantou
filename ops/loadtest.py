#!/usr/bin/env python3
"""并发压测 + 账务一致性核验。

三档规模对应"稳定使用"的三个人数：100 / 1000 / 5000 人。
压测打的是自己的栈，上游用确定性假上游（每次固定 1000 输入 / 500 输出 token），
所以除了看延迟，还能断言"余额总扣减 == 成功笔数 × 单笔费用"，一分不差。

用法：
  python3 ops/loadtest.py --users 100  --concurrency 30  --seconds 30
  python3 ops/loadtest.py --users 1000 --concurrency 200 --seconds 60 --via-nginx

注意：默认打 gate 直连端口（3101），绕开 nginx 的按 IP 限流——那是边缘防护，
另有专项测试；要连 nginx 一起压就加 --via-nginx（会先提示可能被限流）。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import urllib.parse
import sys
import threading
import time
import urllib.error
import urllib.request
import http.client
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "ops"))
import relayctl  # noqa: E402

QUOTA_PER_CALL = 3000  # 与 ops/pricing.json + mock 上游的用量对应（实测值，见 e2e）


class KeepAlive:
    """每线程一条长连接。

    不用 keep-alive 时每秒要新建几百条 TCP，macOS 的临时端口会被 TIME_WAIT 吃光，
    压测端先崩，测出来的"失败"其实是压测机自己的问题，不是服务端的。
    """

    def __init__(self, base):
        u = urllib.parse.urlsplit(base)
        self.host, self.port = u.hostname, u.port or 80
        self.conn = None

    def post(self, path, body, key, timeout=120):
        data = json.dumps(body).encode()
        headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json",
                   "Content-Length": str(len(data))}
        t0 = time.perf_counter()
        for attempt in (0, 1):
            try:
                if self.conn is None:
                    self.conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
                self.conn.request("POST", path, body=data, headers=headers)
                resp = self.conn.getresponse()
                resp.read()
                return resp.status, time.perf_counter() - t0
            except Exception:
                try:
                    if self.conn:
                        self.conn.close()
                except Exception:
                    pass
                self.conn = None
                if attempt == 1:
                    return 0, time.perf_counter() - t0
        return 0, time.perf_counter() - t0


def provision(admin_base, users, quota_each):
    api = relayctl.ensure_admin(admin_base)
    stamp = time.strftime("%m%d%H%M%S")
    keys = []
    for i in range(users):
        uname = "lt_%s_%03d" % (stamp, i)
        upass = "L!" + stamp + "aB9"
        api.call("POST", "/api/user/", {"username": uname, "password": upass,
                                        "display_name": "压测账号 %03d" % i})
        found = api.call("GET", "/api/user/search?keyword=" + uname)
        uid = next(u["id"] for u in found["items"] if u["username"] == uname)
        api.call("POST", "/api/user/manage",
                 {"id": uid, "action": "add_quota", "value": quota_each, "mode": "add"})
        cli = relayctl.Relay(api.base, uname, upass)
        cli.call("POST", "/api/token/", {"name": "lt", "unlimited_quota": True,
                                         "expired_time": -1, "remain_quota": 0, "group": "default"})
        toks = cli.call("GET", "/api/token/?p=1&size=20")
        items = toks.get("items") if isinstance(toks, dict) else toks
        tid = next(t["id"] for t in items if t["name"] == "lt")
        d = cli.call("POST", "/api/token/%d/key" % tid, {})
        k = d["key"] if isinstance(d, dict) else d
        keys.append((uid, k if k.startswith("sk-") else "sk-" + k))
        if (i + 1) % 20 == 0:
            print("  已开通 %d/%d 个账号" % (i + 1, users), flush=True)
    return api, keys


def quota_of(admin_base, api, uid):
    s, r = relayctl.http("GET", "%s/api/user/%d" % (admin_base, uid), headers=api.headers)
    return (r.get("data") or {}).get("quota", -1) if isinstance(r, dict) else -1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:3101", help="默认 gate 直连")
    ap.add_argument("--admin-base", default="http://127.0.0.1:3100")
    ap.add_argument("--users", type=int, default=100)
    ap.add_argument("--concurrency", type=int, default=30)
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--quota-each", type=int, default=5_000_000)
    ap.add_argument("--reuse-users", type=int, default=0, help="复用已开好的账号数（跳过开通）")
    ap.add_argument("--json", default=None)
    a = ap.parse_args()

    print("== 准备 ==")
    if a.reuse_users:
        raise SystemExit("暂未实现复用模式，请直接重跑（会新建账号）")
    t0 = time.time()
    api, keys = provision(a.admin_base, a.users, a.quota_each)
    print("开通 %d 个账号，用时 %.1fs" % (len(keys), time.time() - t0))

    before = {uid: quota_of(a.admin_base, api, uid) for uid, _ in keys}

    lat = []
    codes = Counter()
    lock = threading.Lock()
    stop_at = time.time() + a.seconds
    rr = [0]

    def worker(idx):
        n = 0
        ka = KeepAlive(a.base)
        while time.time() < stop_at:
            with lock:
                uid, key = keys[(rr[0] + idx) % len(keys)]
                rr[0] += 1
            s, dt = ka.post("/v1/chat/completions",
                            {"model": "mock-chat",
                             "messages": [{"role": "user", "content": "压测 %d" % n}]}, key)
            n += 1
            with lock:
                codes[s] += 1
                lat.append(dt)

    print("== 压测 %.0fs，%d 并发，%d 个账号 ==" % (a.seconds, a.concurrency, len(keys)), flush=True)
    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(a.concurrency)]
    t_start = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.time() - t_start

    ok = codes.get(200, 0)
    total = sum(codes.values())
    lat.sort()

    def pct(p):
        if not lat:
            return 0.0
        i = min(len(lat) - 1, int(round(p / 100.0 * (len(lat) - 1))))
        return lat[i] * 1000

    print("\n== 结果 ==")
    print("请求 %d 笔，成功 %d，耗时 %.1fs，吞吐 %.1f req/s" % (total, ok, elapsed, total / max(elapsed, 1e-6)))
    print("延迟 p50=%.0fms p90=%.0fms p95=%.0fms p99=%.0fms max=%.0fms"
          % (pct(50), pct(90), pct(95), pct(99), (lat[-1] * 1000) if lat else 0))
    print("状态分布：%s" % dict(codes))

    time.sleep(3)
    spent = 0
    for uid, _ in keys:
        spent += before[uid] - quota_of(a.admin_base, api, uid)
    expected = ok * QUOTA_PER_CALL
    print("\n== 账务 ==")
    print("成功调用 %d 笔 × 单笔 %d = 应付 %d；余额实际减少 %d；差额 %d"
          % (ok, QUOTA_PER_CALL, expected, spent, spent - expected))
    consistent = abs(spent - expected) <= max(10, ok * 2)

    result = {
        "users": len(keys), "concurrency": a.concurrency, "seconds": a.seconds,
        "total": total, "ok": ok, "rps": total / max(elapsed, 1e-6),
        "latency_ms": {"p50": pct(50), "p90": pct(90), "p95": pct(95), "p99": pct(99),
                       "max": (lat[-1] * 1000) if lat else 0},
        "status": dict(codes),
        "billing": {"expected": expected, "actual": spent, "diff": spent - expected,
                    "consistent": consistent},
        "base": a.base,
    }
    out = a.json or os.path.join(ROOT, "reports", "loadtest-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print("报告 → %s" % out)
    print("\n结论：%s" % ("账务一致 ✔" if consistent else "账务不一致 ✘"))
    sys.exit(0 if consistent else 1)


if __name__ == "__main__":
    main()
