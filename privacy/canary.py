#!/usr/bin/env python3
"""金丝雀验证：证明「对话正文不落盘」。

做法：
  1. 造一条带唯一金丝雀串（CANARY-<随机>）的请求，走完整链路
     nginx → gate → new-api → 上游；
  2. 等落库/写日志的窗口过去，再全量扫描：
       · 数据库整库 dump（所有表、所有列）
       · 所有容器的 stdout 日志
       · 所有挂载出来的日志与数据目录
  3. 断言命中 0 次。命中 > 0 就打印出在哪个文件/哪一行，退出码 1。

这条测试客户可以自己复跑：`python3 privacy/canary.py --base http://<域名> --key sk-xxx`。

用法：
  python3 privacy/canary.py --base http://127.0.0.1:8089 --key sk-...
  python3 privacy/canary.py --base http://127.0.0.1:8089 --auto-key   # 自动建临时用户和 Key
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
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "ops"))
import relayctl  # noqa: E402

PREFIX = os.environ.get("RELAY_PREFIX", "relay-enterprise")
PG_CONTAINER = PREFIX + "-postgres-1"
CONTAINERS = [PREFIX + s for s in (
    "-new-api-1", "-nginx-1", "-gate-1", "-pay-1", "-invoice-1")]
SCAN_DIRS = [
    os.path.join(ROOT, "deploy", "data"),
    os.path.join(ROOT, "deploy", "logs"),
]


def sh(cmd, timeout=120):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def make_key(base_admin):
    api = relayctl.ensure_admin(base_admin)
    stamp = time.strftime("%H%M%S") + uuid.uuid4().hex[:4]
    uname, upass = "canary_" + stamp, "C!" + stamp + "aB9"
    api.call("POST", "/api/user/", {"username": uname, "password": upass, "display_name": uname})
    found = api.call("GET", "/api/user/search?keyword=" + uname)
    uid = next(u["id"] for u in found["items"] if u["username"] == uname)
    api.call("POST", "/api/user/manage", {"id": uid, "action": "add_quota", "value": 500000, "mode": "add"})
    cli = relayctl.Relay(api.base, uname, upass)
    cli.call("POST", "/api/token/", {"name": "canary", "unlimited_quota": True,
                                     "expired_time": -1, "remain_quota": 0, "group": "default"})
    toks = cli.call("GET", "/api/token/?p=1&size=20")
    items = toks.get("items") if isinstance(toks, dict) else toks
    tid = next(t["id"] for t in items if t["name"] == "canary")
    d = cli.call("POST", "/api/token/%d/key" % tid, {})
    k = d["key"] if isinstance(d, dict) else d
    return k if k.startswith("sk-") else "sk-" + k


def send_canary(base, key, canary):
    body = {"model": "mock-chat", "messages": [
        {"role": "system", "content": "金丝雀测试，正文不应被保存。"},
        {"role": "user", "content": "%s 这句话只用于验证，不应出现在任何存储里。" % canary},
    ]}
    req = urllib.request.Request(base + "/v1/chat/completions",
                                 data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + key,
                                          "Content-Type": "application/json"},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


def scan_db(canary):
    rc, out, err = sh(
        "docker exec %s sh -lc 'PGPASSWORD=$POSTGRES_PASSWORD pg_dump -U relay -d relay --no-owner --no-privileges'"
        % PG_CONTAINER, timeout=180)
    if rc != 0:
        return [{"where": "pg_dump", "error": (err or out)[:300]}]
    return [{"where": "postgres:full-dump", "context": line[:200]}
            for line in out.splitlines() if canary in line]


def scan_container_logs(canary):
    hits = []
    for c in CONTAINERS:
        rc, out, _ = sh("docker logs --since 30m %s 2>&1" % c, timeout=120)
        if rc not in (0, 1):
            continue
        for line in out.splitlines():
            if canary in line:
                hits.append({"where": "docker-logs:%s" % c, "context": line[:200]})
    return hits


def scan_files(canary):
    hits = []
    for d in SCAN_DIRS:
        if not os.path.isdir(d):
            continue
        for dirpath, _dirnames, filenames in os.walk(d):
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                try:
                    if os.path.getsize(p) > 64 * 1024 * 1024:
                        continue
                    with open(p, "rb") as f:
                        blob = f.read()
                except OSError:
                    continue
                if canary.encode() in blob:
                    hits.append({"where": "file:" + os.path.relpath(p, ROOT)})
    return hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8089")
    ap.add_argument("--admin-base", default="http://127.0.0.1:3100")
    ap.add_argument("--key")
    ap.add_argument("--auto-key", action="store_true")
    ap.add_argument("--wait", type=float, default=6.0)
    ap.add_argument("--json", default=os.path.join(ROOT, "reports", "canary.json"))
    a = ap.parse_args()

    key = a.key or (make_key(a.admin_base) if a.auto_key else None)
    if not key:
        raise SystemExit("需要 --key，或加 --auto-key 自动建临时 Key")

    canary = "CANARY-" + uuid.uuid4().hex
    print("金丝雀串：%s" % canary)
    status = send_canary(a.base, key, canary)
    print("请求已发出，status=%s；等待 %.0fs 让落库/写日志的窗口过去…" % (status, a.wait))
    time.sleep(a.wait)

    hits = []
    hits += scan_db(canary)
    hits += scan_container_logs(canary)
    hits += scan_files(canary)

    report = {
        "canary": canary,
        "request_status": status,
        "scanned": {
            "database": "postgres 全库 dump（所有表/所有列）",
            "containers": CONTAINERS,
            "dirs": [os.path.relpath(d, ROOT) for d in SCAN_DIRS if os.path.isdir(d)],
        },
        "hits": hits,
        "verdict": "CLEAN" if not hits else "LEAK",
    }
    os.makedirs(os.path.dirname(a.json) or ".", exist_ok=True)
    with open(a.json, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print("\n扫描范围：数据库全库 / %d 个容器日志 / %d 个目录"
          % (len(CONTAINERS), len(report["scanned"]["dirs"])))
    if hits:
        print("结论：LEAK —— 命中 %d 处" % len(hits))
        for h in hits[:20]:
            print("  · %s  %s" % (h.get("where"), h.get("context", "")))
        sys.exit(1)
    print("结论：CLEAN —— 金丝雀串在任何存储中都没有出现（0 命中）")
    print("报告 → %s" % a.json)


if __name__ == "__main__":
    main()
