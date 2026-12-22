"""验收用的「干净目录」与小工具（accept_m2 / accept_m3 共用）。

干净目录只复制 git 会交付的文件（已跟踪 + 未忽略的新文件），等价于甲方从私有仓库 clone 下来的样子：
不带 .env、管理员凭据、数据库、备份、htpasswd、前端白标产物。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 本机直连，别走系统代理
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Rows:
    def __init__(self):
        self.rows = []

    def rec(self, group, name, ok, detail=""):
        self.rows.append({"group": group, "name": name, "ok": bool(ok), "detail": str(detail)[:300]})
        print("  %s [%s] %-36s %s" % ("PASS" if ok else "FAIL", group, name, str(detail)[:110]), flush=True)
        return bool(ok)

    def dump(self, path, extra=None):
        ok = sum(1 for r in self.rows if r["ok"])
        bad = len(self.rows) - ok
        data = {"at": time.strftime("%Y-%m-%d %H:%M"), "passed": ok, "failed": bad, "rows": self.rows}
        data.update(extra or {})
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print("\n合计：%d 通过 / %d 失败（共 %d 项）\n报告 → %s" % (ok, bad, len(self.rows), os.path.relpath(path, ROOT)))
        return bad


def run(cmd, cwd=None, timeout=1800, env=None):
    t0 = time.time()
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=timeout, env=env)
    return p.returncode, p.stdout, p.stderr, time.time() - t0


def http(method, url, body=None, headers=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = r.read()
            st = r.status
    except urllib.error.HTTPError as e:
        raw, st = e.read(), e.code
    except Exception as e:  # noqa: BLE001
        return 0, {"error": str(e)}
    try:
        return st, json.loads(raw)
    except ValueError:
        return st, {"raw": raw[:2000].decode("utf-8", "replace")}


def git_files():
    out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=ROOT,
                         capture_output=True, check=True).stdout
    return [p for p in out.decode().split("\0") if p]


def make_clean_copy(name, ports, subnet, extra_env=None):
    """复制一份「从仓库 clone 下来」的干净项目，改端口/网段/compose 项目名。返回目录路径。"""
    dst = "/tmp/%s-%s" % (name, time.strftime("%m%d-%H%M%S"))
    for rel in git_files():
        src = os.path.join(ROOT, rel)
        if not os.path.isfile(src) or rel.endswith(".png") or "/__pycache__/" in rel:
            continue
        d = os.path.join(dst, rel)
        os.makedirs(os.path.dirname(d), exist_ok=True)
        shutil.copy2(src, d)
    envp = os.path.join(dst, "deploy", ".env")
    with open(envp, "w", encoding="utf-8") as f:
        for k, v in ports.items():
            f.write("%s=%s\n" % (k, v))
        f.write("RELAY_SUBNET=%s\n" % subnet)
        for k, v in (extra_env or {}).items():
            f.write("%s=%s\n" % (k, v))
    os.chmod(envp, 0o600)
    cf = os.path.join(dst, "deploy", "compose.yaml")
    s = open(cf, encoding="utf-8").read().replace("name: relay-enterprise", "name: %s" % name, 1)
    open(cf, "w", encoding="utf-8").write(s)
    return dst


def read_env(path):
    kv = {}
    if os.path.exists(path):
        for ln in open(path, encoding="utf-8"):
            ln = ln.strip()
            if "=" in ln and not ln.startswith("#"):
                k, v = ln.split("=", 1)
                kv[k] = v
    return kv


def login(base, user, password):
    """登录拿到可用于管理接口的请求头（access_token + New-Api-User）。"""
    s, r = http("POST", base + "/api/user/login", {"username": user, "password": password})
    if s != 200 or not r.get("success"):
        raise SystemExit("登录 %s 失败：%s %s" % (base, s, str(r)[:200]))
    d = r["data"]
    return {"Authorization": "Bearer " + d["access_token"], "New-Api-User": str(d["user"]["id"])}, d["user"]["id"]


def create_user(base, admin_h, username, password, quota, display=""):
    s, r = http("POST", base + "/api/user/", {"username": username, "password": password,
                                              "display_name": display or username, "group": "default",
                                              "role": 1, "status": 1}, admin_h)
    if not (s == 200 and r.get("success")):
        raise SystemExit("建用户失败：%s" % str(r)[:200])
    found = http("GET", "%s/api/user/search?keyword=%s" % (base, username), None, admin_h)[1]
    uid = next(x["id"] for x in (found.get("data") or {}).get("items", []) if x["username"] == username)
    s, r = http("POST", base + "/api/user/manage", {"id": uid, "action": "add_quota", "value": quota,
                                                    "mode": "add"}, admin_h)
    if not (s == 200 and r.get("success")):
        raise SystemExit("发额度失败：%s" % str(r)[:200])
    return uid


def create_key(base, user_h, name):
    s, r = http("POST", base + "/api/token/", {"name": name, "remain_quota": 0, "unlimited_quota": True,
                                               "expired_time": -1, "model_limits_enabled": False,
                                               "group": "default"}, user_h)
    if not (s == 200 and r.get("success")):
        raise SystemExit("建 Key 失败：%s" % str(r)[:200])
    s, r = http("GET", base + "/api/token/?p=1&size=50", None, user_h)
    items = (r.get("data") or {}).get("items") or []
    for it in items:
        if it.get("name") == name:
            s, rk = http("POST", "%s/api/token/%d/key" % (base, it["id"]), {}, user_h)
            d = rk.get("data")
            key = d.get("key") if isinstance(d, dict) else d
            return key if key.startswith("sk-") else "sk-" + key
    raise SystemExit("取不到 Key 明文")


def user_quota(base, admin_h, uid):
    s, r = http("GET", "%s/api/user/%d" % (base, uid), None, admin_h)
    return int((r.get("data") or {}).get("quota", 0))
