#!/usr/bin/env python3
"""备份恢复演练：拿最近一份备份，恢复到一台**临时**容器里，逐表核对行数。

为什么要单独起容器：在正式库上建库再删库既危险又会污染数据。临时容器 `--rm`，
跑完自动消失，本机不留任何东西。

用法：
  python3 ops/restore_drill.py                 # 用 deploy/backups 里最新的一份
  python3 ops/restore_drill.py --file x.tar.gz
退出码 0 = 恢复成功且关键表行数一致。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shlex
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKUP_DIR = os.path.join(ROOT, "deploy", "backups")
PREFIX = os.environ.get("RELAY_PREFIX", "relay-enterprise")
NAME = PREFIX + "-restore-drill"
NET = PREFIX + "_relay"
PROD = PREFIX + "-postgres-1"

# 关键表：一张少一行都说明备份不完整
TABLES = ["users", "tokens", "channels", "logs", "top_ups", "options", "redemptions"]


def sh(cmd, timeout=300, stdin=None):
    p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True,
                       text=True, timeout=timeout, input=stdin)
    return p.returncode, p.stdout, p.stderr


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file")
    ap.add_argument("--json", default=os.path.join(ROOT, "reports", "restore-drill.json"))
    a = ap.parse_args()

    path = a.file or (sorted(glob.glob(os.path.join(BACKUP_DIR, "relay-*.tar.gz")))[-1]
                      if glob.glob(os.path.join(BACKUP_DIR, "relay-*.tar.gz")) else None)
    if not path:
        raise SystemExit("找不到备份文件")
    size = os.path.getsize(path)
    print("演练对象：%s（%.1f MB）" % (os.path.relpath(path, ROOT), size / 1048576))

    # 1. 起临时库
    sh("docker rm -f %s >/dev/null 2>&1 || true" % NAME)
    rc, out, err = sh([
        "docker", "run", "-d", "--rm", "--name", NAME,
        "--network", NET,
        "-e", "POSTGRES_PASSWORD=drill-only-not-a-secret",
        "-e", "POSTGRES_DB=relay",
        "postgres:16-alpine",
    ])
    if rc != 0:
        raise SystemExit("临时容器起不来：%s" % err[:300])
    print("临时库已启动（跑完自动销毁）")

    # 2. 等就绪
    for _ in range(60):
        rc, _, _ = sh(["docker", "exec", NAME, "pg_isready", "-U", "postgres", "-d", "relay"])
        if rc == 0:
            break
        time.sleep(2)
    else:
        raise SystemExit("临时库没就绪")

    # 3. 解出 SQL 并恢复
    print("解包并恢复…")
    rc, sql, err = sh(["sh", "-c", "gunzip -c %s | tar -xO ./relay.sql" % shlex.quote(path)], timeout=600)
    if rc != 0 or len(sql) < 1000:
        raise SystemExit("解包失败：%s" % err[:300])
    rc, out, err = sh(["docker", "exec", "-i", NAME, "psql", "-U", "postgres", "-d", "relay",
                       "-v", "ON_ERROR_STOP=1", "-q"], stdin=sql, timeout=900)
    ok = rc == 0
    print("恢复 psql 返回码：%d%s" % (rc, "" if ok else "（%s）" % err.strip().splitlines()[-1][:200] if err.strip() else ""))

    # 4. 逐表核对
    rows = []
    all_match = True
    for t in TABLES:
        q = "SELECT count(*) FROM %s" % t
        _, p, _ = sh(["docker", "exec", PROD, "psql", "-U", "relay", "-d", "relay", "-Atc", q])
        _, d, _ = sh(["docker", "exec", NAME, "psql", "-U", "postgres", "-d", "relay", "-Atc", q])
        pv, dv = p.strip(), d.strip()
        # 备份是"当时"的快照，生产库一直在写，所以恢复出来的行数应当**不大于**生产、
        # 且关键表不能是 0（那说明备份是空的）。相等与否取决于备份后有没有新写入。
        if pv.isdigit() and dv.isdigit():
            match = int(dv) <= int(pv) and (int(dv) > 0 or int(pv) == 0)
        else:
            match = False
        all_match = all_match and match
        rows.append({"table": t, "prod": pv, "restored": dv, "match": match})
        print("  %-14s 生产 %-9s 恢复 %-9s %s" % (t, pv, dv, "✓" if match else "✗"))

    # 5. 业务级抽查：随便挑一个用户，看余额与 Key 数量是否一致
    # 挑一个"备份里也有、生产里也有"的老用户做逐字段比对：新用户备份里当然没有
    _, p, _ = sh(["docker", "exec", NAME, "psql", "-U", "postgres", "-d", "relay", "-Atc",
                  "SELECT id FROM users ORDER BY id ASC LIMIT 1"])
    pick = p.strip()
    spot = None
    if pick:
        uid = pick.split(",")[0]
        _, p2, _ = sh(["docker", "exec", PROD, "psql", "-U", "relay", "-d", "relay", "-Atc",
                       "SELECT username||','||quota||','||(SELECT count(*) FROM tokens WHERE user_id=%s) FROM users WHERE id=%s"
                       % (uid, uid)])
        _, d2, _ = sh(["docker", "exec", NAME, "psql", "-U", "postgres", "-d", "relay", "-Atc",
                       "SELECT username||','||quota||','||(SELECT count(*) FROM tokens WHERE user_id=%s) FROM users WHERE id=%s"
                       % (uid, uid)])
        spot = {"user_id": uid, "prod": p2.strip(), "restored": d2.strip(),
                "match": p2.strip() == d2.strip()}
        print("  抽查用户 #%s：生产 %s / 恢复 %s %s"
              % (uid, spot["prod"], spot["restored"], "✓" if spot["match"] else "✗"))

    sh("docker rm -f %s >/dev/null 2>&1 || true" % NAME)

    result = {
        "backup": os.path.relpath(path, ROOT), "size_mb": round(size / 1048576, 1),
        "restore_ok": ok, "tables": rows, "spot_check": spot,
        "all_match": all_match and ok and (spot["match"] if spot else True),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    os.makedirs(os.path.dirname(a.json), exist_ok=True)
    with open(a.json, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print("\n结论：%s（报告 → %s）" % ("恢复成功、数据一致 ✔" if result["all_match"] else "有问题 ✘",
                                     os.path.relpath(a.json, ROOT)))
    sys.exit(0 if result["all_match"] else 1)


if __name__ == "__main__":
    main()
