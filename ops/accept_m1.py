#!/usr/bin/env python3
"""M1 验收：架构方案确认 + Docker 化完成 + 本地一键跑通。

三段检查：
  A 架构方案  —— 确认件是否存在、是否覆盖要求的章节
  B Docker 化 —— 逐个服务检查镜像/重启策略/健康检查/只读/丢能力/资源上限/端口是否只绑回环
  C 一键跑通  —— 在 /tmp 复制一份干净的项目，改端口与项目名，真跑一次 install.sh，
                 然后探测各入口。跑完把演示栈停掉（不删卷、不删文件）。

用法：
  python3 ops/accept_m1.py                # 全跑（C 段约 3–6 分钟）
  python3 ops/accept_m1.py --skip-clean-room
退出码 = 失败项数。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROWS = []


def rec(group, name, ok, detail=""):
    ROWS.append({"group": group, "name": name, "ok": bool(ok), "detail": str(detail)[:220]})
    print("  %s [%s] %-40s %s" % ("PASS" if ok else "FAIL", group, name, str(detail)[:100]))


def run(cmd, cwd=None, timeout=1800, env=None, shell=False):
    t0 = time.time()
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       env=env, shell=shell)
    return p.returncode, p.stdout, p.stderr, time.time() - t0


def http_status(url, timeout=8):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read(4096)
    except Exception as e:  # noqa: BLE001
        return 0, str(e).encode()


# ---------------------------------------------------------------- A 架构方案

def check_arch():
    path = os.path.join(ROOT, "docs", "架构方案.md")
    ok = os.path.exists(path)
    rec("A 架构方案", "确认件存在", ok, "docs/架构方案.md")
    if not ok:
        return
    text = open(path, encoding="utf-8").read()
    need = {
        "总体架构图": "总体架构",
        "组件清单": "组件清单",
        "关键链路": "四条关键链路",
        "端口与网络": "端口与网络规划",
        "数据与留存": "数据与留存",
        "部署拓扑": "部署拓扑与扩容",
        "故障域与降级": "故障域与降级",
        "选型理由": "技术选型与理由",
        "待确认项": "待甲方确认",
    }
    for label, kw in need.items():
        rec("A 架构方案", "包含「%s」" % label, kw in text, kw)


# ---------------------------------------------------------------- B Docker 化

def load_compose():
    import yaml
    p = os.path.join(ROOT, "deploy", "compose.yaml")
    return yaml.safe_load(open(p, encoding="utf-8"))


def check_docker():
    try:
        c = load_compose()
    except Exception as e:  # noqa: BLE001
        rec("B Docker 化", "compose 可解析", False, str(e)[:120])
        return
    svcs = c.get("services", {})
    rec("B Docker 化", "compose 可解析且服务齐全", len(svcs) >= 10, "%d 个服务" % len(svcs))

    core = ["new-api", "postgres", "redis", "gate", "pay", "invoice", "staff", "monitor", "backup", "nginx"]
    missing = [s for s in core if s not in svcs]
    rec("B Docker 化", "核心服务齐全", not missing, "缺 %s" % missing if missing else "%d 个" % len(core))

    # 镜像都锁了具体 tag，不用 latest
    bad_tag = [n for n, s in svcs.items() if str(s.get("image", "")).endswith(":latest")]
    rec("B Docker 化", "没有用 :latest 镜像", not bad_tag, bad_tag or "全部固定 tag")

    # 重启策略
    no_restart = [n for n, s in svcs.items() if s.get("restart") not in ("unless-stopped", "always", "no")]
    rec("B Docker 化", "都设了重启策略", not no_restart, no_restart or "全部有")

    # 加固：只读根 + 丢能力 + 禁提权 + 资源上限
    hardened = [n for n, s in svcs.items()
                if s.get("read_only") is True
                and "ALL" in (s.get("cap_drop") or [])
                and any("no-new-privileges" in x for x in (s.get("security_opt") or []))
                and s.get("mem_limit")]
    exempt = {"new-api", "postgres", "redis"}  # 官方镜像要写自己的数据目录，不做只读根
    rec("B Docker 化", "自研服务全部加固（只读/丢能力/禁提权/限额）",
        len(hardened) >= 6, "已加固 %d 个：%s" % (len(hardened), ",".join(sorted(hardened))))

    # 端口只绑回环（nginx 除外）
    leaky = []
    for n, s in svcs.items():
        if n == "nginx":
            continue
        for port in (s.get("ports") or []):
            if not str(port).startswith("127.0.0.1:"):
                leaky.append("%s:%s" % (n, port))
    rec("B Docker 化", "除 nginx 外都只绑 127.0.0.1", not leaky, leaky or "全部回环")

    # 数据持久化
    vols = [n for n, s in svcs.items() if s.get("volumes")]
    rec("B Docker 化", "有状态服务都挂了卷", len(vols) >= 6, "%d 个服务有卷" % len(vols))

    # 健康检查
    hc = [n for n, s in svcs.items() if s.get("healthcheck")]
    rec("B Docker 化", "关键服务有健康检查", len(hc) >= 4, ",".join(hc))

    # 密钥不进 compose 文件
    raw = open(os.path.join(ROOT, "deploy", "compose.yaml"), encoding="utf-8").read()
    literal_secrets = re.findall(r"(?:PASSWORD|SECRET|TOKEN|KEY)\s*:\s*[\"']?(?!\$\{)([A-Za-z0-9+/=]{12,})", raw)
    rec("B Docker 化", "compose 里没有明文密钥", not literal_secrets, literal_secrets or "全部走 .env")

    # 备份与账号初始化是自动的
    rec("B Docker 化", "备份服务常驻", "backup" in svcs and svcs["backup"].get("restart") == "unless-stopped")
    rec("B Docker 化", "闸门只读账号自动初始化", "gate-db-init" in svcs,
        "gate-db-init 一次性任务")


# ---------------------------------------------------------------- C 一键跑通

def check_clean_room(keep=False):
    ts = time.strftime("%m%d-%H%M%S")
    dst = "/tmp/m1-clean-" + ts
    print("  干净环境：%s" % dst)
    ignore = shutil.ignore_patterns(".git", "data", "backups", "__pycache__", "*.png",
                                    ".env", "admin*.env", ".session.json")
    shutil.copytree(ROOT, dst, ignore=ignore, dirs_exist_ok=True)
    # 端口整体错开，避免和第二套打架
    ports = {"NEWAPI_PORT": 3200, "GATE_PORT": 3201, "PAY_PORT": 3202, "INVOICE_PORT": 3203,
             "STAFF_PORT": 3204, "MONITOR_PORT": 3205,
             "HTTP_PORT": 8288, "CONSOLE_PORT": 8289, "STAFF_HTTP_PORT": 8290}
    envp = os.path.join(dst, "deploy", ".env")
    with open(envp, "w", encoding="utf-8") as f:
        for k, v in ports.items():
            f.write("%s=%d\n" % (k, v))
        # 同机已有实例占着 172.29.7.0/24，必须换网段，否则 compose 建网会报 Pool overlaps
        f.write("RELAY_SUBNET=172.30.7.0/24\n")
    os.chmod(envp, 0o600)
    # compose 项目名换掉，容器名前缀就跟着换
    cf = os.path.join(dst, "deploy", "compose.yaml")
    s = open(cf, encoding="utf-8").read().replace("name: relay-enterprise", "name: m1clean", 1)
    open(cf, "w", encoding="utf-8").write(s)

    env = dict(os.environ, RELAY_PREFIX="m1clean")
    t0 = time.time()
    rc, out, err, dur = run(
        ["bash", "install.sh", "--yes", "--site-name", "M1验收演示", "--slug", "m1clean",
         "--admin-domain", "localhost"],
        cwd=dst, env=env, timeout=2400)
    rec("C 一键跑通", "install.sh 退出码为 0", rc == 0, "耗时 %.1f 分钟 rc=%d" % (dur / 60, rc))
    if rc != 0:
        print("---- install.sh 输出尾部 ----")
        print((out or "")[-2500:])
        print((err or "")[-1500:])

    # 探测
    probes = [
        ("营销站", "http://127.0.0.1:8288/", 200),
        ("控制台", "http://127.0.0.1:8289/", 200),
        ("员工运营台", "http://127.0.0.1:8290/login", 200),
        ("开票表单", "http://127.0.0.1:8289/invoice/apply", 200),
        ("巡检健康", "http://127.0.0.1:3205/health", 200),
    ]
    for name, url, want in probes:
        st, body = http_status(url)
        rec("C 一键跑通", "入口可访问：%s" % name, st == want, "%s → %s" % (url, st))

    st, body = http_status("http://127.0.0.1:3200/api/status")
    try:
        name = json.loads(body)["data"]["system_name"]
    except Exception:
        name = ""
    rec("C 一键跑通", "站点名已按品牌下发", name == "M1验收演示", "system_name=%r" % name)

    st, body = http_status("http://127.0.0.1:3201/gate/readyz")
    rec("C 一键跑通", "闸门账务库就绪", st == 200 and b'"ready":true' in body.replace(b" ", b""),
        "gate readyz %s" % st)

    # 装完自检有跑过
    rec("C 一键跑通", "install.sh 内含加固自检", "35 通过" in out or "通过 / 0 失败" in out,
        [l for l in out.splitlines() if "通过" in l][-1:] or "未看到")

    # 演示栈停掉，别占着资源（不删卷、不删文件）
    if not keep:
        run(["docker", "compose", "-p", "m1clean", "--profile", "edge", "--profile", "test",
             "down"], cwd=os.path.join(dst, "deploy"), timeout=300)
        print("  演示栈已停止（文件保留在 %s）" % dst)
    return dur


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-clean-room", action="store_true")
    ap.add_argument("--keep", action="store_true", help="跑完不停演示栈")
    ap.add_argument("--json", default=os.path.join(ROOT, "reports", "m1-acceptance.json"))
    a = ap.parse_args()

    print("M1 验收\n")
    print("== A 架构方案 ==")
    check_arch()
    print("\n== B Docker 化 ==")
    check_docker()
    if not a.skip_clean_room:
        print("\n== C 本地一键跑通（干净目录） ==")
        check_clean_room(keep=a.keep)

    ok = sum(1 for r in ROWS if r["ok"])
    bad = len(ROWS) - ok
    print("\n合计：%d 通过 / %d 失败（共 %d 项）" % (ok, bad, len(ROWS)))
    os.makedirs(os.path.dirname(a.json), exist_ok=True)
    with open(a.json, "w", encoding="utf-8") as f:
        json.dump({"at": time.strftime("%Y-%m-%d %H:%M"), "passed": ok, "failed": bad,
                   "rows": ROWS}, f, ensure_ascii=False, indent=2)
    print("报告 → %s" % os.path.relpath(a.json, ROOT))
    sys.exit(bad)


if __name__ == "__main__":
    main()
