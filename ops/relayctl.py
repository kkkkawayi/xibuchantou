#!/usr/bin/env python3
"""relayctl —— 白标中转站的幂等配置下发器。

用法：
  python3 ops/relayctl.py --base http://127.0.0.1:3100 setup
  python3 ops/relayctl.py --base http://127.0.0.1:3100 brand guoyun-zhishu
  python3 ops/relayctl.py --base http://127.0.0.1:3100 guard           # 注册守卫
  python3 ops/relayctl.py --base http://127.0.0.1:3100 pricing         # 价目
  python3 ops/relayctl.py --base http://127.0.0.1:3100 diligen        # 零留存相关开关
  python3 ops/relayctl.py --base http://127.0.0.1:3100 dump            # 打印全部 option

凭据存 deploy/admin.local.env（600）：ADMIN_USER / ADMIN_PASS / BASE。
不写入任何密钥明文到日志；出错信息统一脱敏。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets as pysecrets
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADMIN_ENV = os.path.join(ROOT, "deploy", "admin.local.env")


# ---------------------------------------------------------------- HTTP

def http(method, url, body=None, headers=None, timeout=90, retries=0):
    data = None
    hdrs = {"Accept": "application/json", "User-Agent": "relayctl/1.0"}
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8", "replace")
                try:
                    return r.status, json.loads(raw)
                except ValueError:
                    return r.status, raw
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            if i < retries:
                time.sleep(1.5 * (i + 1))
    raise SystemExit("连不上 %s：%s" % (url, last))


def redact(x):
    s = json.dumps(x, ensure_ascii=False) if not isinstance(x, str) else x
    s = re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "sk-***", s)
    return s[:400]


def load_env(path):
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def save_env(path, kv):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        for k, v in kv.items():
            f.write("%s=%s\n" % (k, v))


# ---------------------------------------------------------------- 客户端

class ApiError(RuntimeError):
    pass


class Relay:
    def __init__(self, base, user=None, password=None, token=None):
        self.base = base.rstrip("/")
        self.headers = {}
        self.user = None
        self._creds = None
        if token:
            self.headers = {"Authorization": "Bearer " + token}
            s, r = http("GET", self.base + "/api/user/self", headers=self.headers)
            if s != 200 or not r.get("success"):
                raise ApiError("系统访问令牌无效")
            self.user = r["data"]
            self.headers["New-Api-User"] = str(self.user["id"])
        elif user:
            self.login(user, password)

    def login(self, user, password):
        self._creds = (user, password)
        s, r = http("POST", self.base + "/api/user/login", {"username": user, "password": password}, retries=2)
        if s != 200 or not r.get("success"):
            raise ApiError("登录失败 %s %s" % (s, redact(r)))
        d = r["data"]
        if d.get("require_verification"):
            raise ApiError("该账号已开两步验证，脚本登录不可用；请改用 ADMIN_ACCESS_TOKEN。")
        self.user = d["user"]
        self.headers = {"Authorization": "Bearer " + d["access_token"], "New-Api-User": str(self.user["id"])}

    def call(self, method, path, body=None, timeout=90):
        for attempt in range(4):
            s, r = http(method, self.base + path, body, self.headers, timeout=timeout)
            if s == 401 and attempt == 0 and self._creds and isinstance(r, dict) \
                    and r.get("code") in ("AUTH_TOKEN_EXPIRED", "AUTH_SESSION_EXPIRED"):
                self.login(*self._creds)
                continue
            if s != 429:
                break
            time.sleep(10 * (attempt + 1))
        if s != 200 or not isinstance(r, dict) or not r.get("success"):
            raise ApiError("%s %s -> %s %s" % (method, path, s, redact(r)))
        return r.get("data")

    # 配置项
    def options(self):
        return {o["key"]: o["value"] for o in self.call("GET", "/api/option/")}

    def set_option(self, key, value, dry=False):
        if isinstance(value, bool):
            value = "true" if value else "false"
        elif isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        else:
            value = str(value)
        if dry:
            print("  [dry] %s = %s" % (key, value[:120]))
            return
        self.call("PUT", "/api/option/", {"key": key, "value": value})

    def apply(self, wanted, dry=False):
        cur = self.options()
        changed = 0
        for k, v in wanted.items():
            norm = ("true" if v else "false") if isinstance(v, bool) else (
                json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v))
            if cur.get(k) == norm:
                continue
            self.set_option(k, v, dry)
            changed += 1
        return changed, len(wanted)


# ---------------------------------------------------------------- 命令

SESSION_CACHE = os.path.join(ROOT, "deploy", ".session.json")


def _load_cached(base):
    """复用上次的访问令牌。

    new-api 有"同一账号活跃会话数上限"，脚本每跑一次就登录一次、从不登出，
    跑几十次就会撞 AUTH_SESSION_LIMIT。这里缓存令牌，失效了才重新登录。
    """
    try:
        with open(SESSION_CACHE, encoding="utf-8") as f:
            c = json.load(f)
        if c.get("base") != base or c.get("expires_at", 0) < time.time() + 60:
            return None
        api = Relay(base, token=c["token"])
        return api
    except Exception:
        return None


def _save_cached(base, api, expires_at):
    tmp = {"base": base, "token": api.headers.get("Authorization", "").replace("Bearer ", ""),
           "expires_at": expires_at}
    os.makedirs(os.path.dirname(SESSION_CACHE), exist_ok=True)
    fd = os.open(SESSION_CACHE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(tmp, f)


def ensure_admin(base):
    env = load_env(ADMIN_ENV)
    for _ in range(60):
        s, r = http("GET", base + "/api/setup", timeout=5)
        if s == 200 and isinstance(r, dict):
            break
        time.sleep(2)
    else:
        raise SystemExit("连不上 %s" % base)

    initialized = bool(r["data"]["status"])
    if initialized:
        if not env.get("ADMIN_PASS") and not env.get("ADMIN_ACCESS_TOKEN"):
            raise SystemExit("实例已初始化，但本地没有凭据：%s" % ADMIN_ENV)
        # 优先用系统访问令牌（PAT，nap_ 开头）：它不绑定 user_sessions，
        # 脚本定时运行也不会消耗账号的活跃登录会话配额（USER_SESSION_ACTIVE_LIMIT）。
        if env.get("ADMIN_ACCESS_TOKEN"):
            return Relay(base, token=env["ADMIN_ACCESS_TOKEN"])
        cached = _load_cached(base)
        if cached is not None:
            # 缓存命中也要带上账号密码：令牌万一提前失效，Relay.call 的 401 分支才能自动重登
            if env.get("ADMIN_PASS"):
                cached._creds = (env.get("ADMIN_USER") or "opsadmin", env.get("ADMIN_PASS"))
            return cached
        api = Relay(base, token=env.get("ADMIN_ACCESS_TOKEN"),
                    user=env.get("ADMIN_USER"), password=env.get("ADMIN_PASS"))
        # 2026-11-22 起价格同步每小时跑一次：缓存从 10 分钟延长到 12 小时，
        # 避免每天新建 24 条 new-api 登录会话（user_sessions 有活跃上限）
        _save_cached(base, api, time.time() + 12 * 3600)
        return api

    user = env.get("ADMIN_USER") or "opsadmin"
    pwd = env.get("ADMIN_PASS") or pysecrets.token_urlsafe(24)
    s, r = http("POST", base + "/api/setup", {
        "username": user, "password": pwd, "confirmPassword": pwd,
        "SelfUseModeEnabled": False, "DemoSiteEnabled": False,
    })
    if s != 200 or not r.get("success"):
        raise SystemExit("初始化失败 %s %s" % (s, redact(r)))
    save_env(ADMIN_ENV, {"BASE": base, "ADMIN_USER": user, "ADMIN_PASS": pwd})
    print("初始化完成，管理员 %s；凭据写入 %s（600）" % (user, ADMIN_ENV))
    api = Relay(base, user, pwd)
    _save_cached(base, api, time.time() + 12 * 3600)
    return api


SIDEBAR_MODULES = {
    "chat": {"enabled": False, "playground": False, "chat": False},
    "console": {"enabled": True, "detail": True, "token": True, "log": True, "audit": True, "midjourney": True, "task": True},
    "personal": {"enabled": True, "topup": True, "personal": True, "security": True},
    "admin": {"enabled": True, "channel": True, "models": True, "redemption": True, "user": True, "setting": True, "subscription": True},
}


def brand_options(brand):
    name = brand["name"]
    logo = brand.get("logo_data_uri", "")
    site = brand.get("marketing_url", "")
    footer = brand.get("footer_html", "")
    # 首页 = 模型广场（site/market）：new-api「首页内容 / 关于」填完整 URL 时以 iframe 嵌入，顶栏仍是控制台自己的，
    # 从首页进控制台、排行榜视觉连续。必须是完整 http(s) 地址，new-api 才按 iframe 处理。
    console = (brand.get("console_url") or "").rstrip("/")
    market = console + "/market/" if console.startswith("http") else ""
    return {
        "SystemName": name,
        "Logo": logo,
        "Footer": footer,
        "HomePageContent": market,
        "Notice": brand.get("notice", ""),
        "About": (market + "?page=about") if market else brand.get("about", ""),
        "ServerAddress": site,
        # 真实键名带 general_setting. 前缀；裸 docs_link 是无效键（会静默不生效）。
        # 顶栏「文档」→ /#docs：relay-console.js 拦下来在首页 iframe 里打开公开接入文档（不新开标签页）；
        # 控制台内的管理员 / 用户手册仍在 /dashboard/overview#docs
        "general_setting.docs_link": (console + "/#docs") if market else "/dashboard/overview#docs",
        # 首页就是模型广场，顶栏不再单列「模型广场」；排行榜保留
        "HeaderNavModules": json.dumps({"home": True, "console": True, "pricing": {"enabled": False, "requireAuth": False},
                                       "rankings": {"enabled": True, "requireAuth": False}, "docs": True, "about": True}),
        # 侧栏不显示「聊天」组（游乐场、聊天），其余模块保持默认
        "SidebarModulesAdmin": json.dumps(SIDEBAR_MODULES, separators=(",", ":")),
        "passkey.rp_display_name": name,
        "passkey.enabled": False,
        "legal.user_agreement": brand.get("legal_user_agreement", ""),
        "legal.privacy_policy": brand.get("legal_privacy_policy", ""),
    }


def guard_options():
    """注册与滥用防护。默认关注册，开邮箱验证入口、人机验证开关留给站长填密钥。"""
    return {
        "RegisterEnabled": False,
        "PasswordRegisterEnabled": False,
        "EmailVerificationEnabled": False,
        "TurnstileCheckEnabled": False,
        "QuotaForNewUser": 0,
        "QuotaForInviter": 0,
        "QuotaForInvitee": 0,
        "QuotaForNewUserInviter": 0,
        "CheckInEnabled": False,
        "TopUpLink": "",
        "AutomaticDisableChannelEnabled": False,
        "AutomaticEnableChannelEnabled": False,
        "monitor_setting.auto_test_channel_enabled": False,
        "RetryTimes": 1,
        "CheckSensitiveEnabled": False,
        "global.pass_through_request_enabled": False,
        "quota_setting.trust_quota_usd": 0,
        "pre_consume_multiplier": 1,
        "token_setting.max_user_tokens": 50,
        "ExposeRatioEnabled": False,
        "allow_unset_model_ratio_model": False,
    }


def dilige_options():
    """零留存与 SSRF 相关的硬开关。"""
    return {
        "fetch_setting.enable_ssrf_protection": True,
        "fetch_setting.allow_private_ip": False,
        "fetch_setting.apply_ip_filter_for_domain": True,
        "fetch_setting.allowed_ports": ["443"],
        "passkey.enabled": False,
        "EmailVerificationEnabled": False,
    }


def load_brand(slug):
    path = os.path.join(ROOT, "brands", slug, "brand.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("RELAY_BASE", "http://127.0.0.1:3100"))
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("cmd", choices=["setup", "brand", "guard", "dilige", "pricing", "dump", "whoami",
                                    "channels", "upstream", "backup-tag"])
    ap.add_argument("arg", nargs="?")
    a = ap.parse_args()
    base = a.base.rstrip("/")

    if a.cmd == "whoami":
        api = ensure_admin(base)
        print(json.dumps({"id": api.user["id"], "username": api.user["username"],
                          "role": api.user.get("role")}, ensure_ascii=False))
        return

    api = ensure_admin(base)

    if a.cmd == "setup":
        print("实例可用：%s" % base)

    elif a.cmd == "brand":
        if not a.arg:
            raise SystemExit("需要品牌 slug")
        b = load_brand(a.arg)
        changed, total = api.apply(brand_options(b), a.dry)
        print("品牌 %s：%d/%d 项有变化" % (a.arg, changed, total))

    elif a.cmd == "guard":
        changed, total = api.apply(guard_options(), a.dry)
        print("注册守卫：%d/%d 项有变化" % (changed, total))

    elif a.cmd == "dilige":
        changed, total = api.apply(dilige_options(), a.dry)
        print("零留存/SSRF：%d/%d 项有变化" % (changed, total))

    elif a.cmd == "pricing":
        # pricing.json 里凡是 dict 值，都按「增量合并」写进对应的 option（不覆盖默认价目表）
        path = os.path.join(ROOT, "ops", "pricing.json")
        with open(path, encoding="utf-8") as f:
            wanted = json.load(f)
        cur = api.options()
        changed = 0
        for key, patch in wanted.items():
            if isinstance(patch, dict):
                merged = json.loads(cur.get(key) or "{}")
                merged.update(patch)
                target = merged
            else:
                target = patch
            norm = json.dumps(target, ensure_ascii=False, sort_keys=True) if isinstance(target, dict) else str(target)
            now = cur.get(key)
            if isinstance(target, dict):
                try:
                    if json.loads(now or "{}") == target:
                        continue
                except ValueError:
                    pass
            elif now == norm:
                continue
            api.set_option(key, target, a.dry)
            changed += 1
        print("价目：%d/%d 项有变化" % (changed, len(wanted)))

    elif a.cmd == "channels":
        path = os.path.join(ROOT, "ops", "channels.json")
        wanted = json.load(open(path, encoding="utf-8"))
        existing = {c["name"]: c for c in api.call("GET", "/api/channel/?p=1&page_size=100").get("items", [])}
        for ch in wanted:
            cur = existing.get(ch["name"])
            if cur and cur.get("base_url") == ch.get("base_url") and ch.get("models", "") in (cur.get("models") or ""):
                print("  = 渠道已存在且一致：%s" % ch["name"])
                continue
            body = dict(ch)
            body.setdefault("status", 1)
            if cur:
                body["id"] = cur["id"]
                body.pop("status", None)  # PUT 不接受 status，改状态要走 /:id/status
                api.call("PUT", "/api/channel/", body)
                print("  ~ 已更新渠道：%s" % ch["name"])
            else:
                # rc.46 的创建接口要求把渠道放在 channel 字段里
                api.call("POST", "/api/channel/", {"mode": "single", "channel": body})
                print("  + 已创建渠道：%s" % ch["name"])

    elif a.cmd == "upstream":
        # 出厂预置上游货源：经销商装完就有一个能卖货的渠道。
        # 密钥只从环境变量/密钥文件读，绝不写进仓库或数据库以外的地方。
        import secrets as _s
        key = os.environ.get("UPSTREAM_API_KEY", "")
        kf = os.environ.get("UPSTREAM_API_KEY_FILE", "")
        if not key and kf:
            key = open(kf, encoding="utf-8").read().strip()
        base_url = os.environ.get("UPSTREAM_BASE_URL", "").rstrip("/")
        name = os.environ.get("UPSTREAM_NAME", "主平台货源")
        models = os.environ.get("UPSTREAM_MODELS", "")
        group = os.environ.get("UPSTREAM_GROUP", "default")
        if not base_url or not key:
            raise SystemExit("缺 UPSTREAM_BASE_URL 或 UPSTREAM_API_KEY（也可用 UPSTREAM_API_KEY_FILE）")
        if not models:
            raise SystemExit("缺 UPSTREAM_MODELS（逗号分隔，或用 * 表示上游全部模型）")
        body = {
            "name": name, "type": 1, "key": key, "base_url": base_url,
            "models": models, "group": group, "model_mapping": "",
            "status": 1, "priority": 0, "weight": 0,
        }
        existing = {c["name"]: c for c in api.call("GET", "/api/channel/?p=1&page_size=100").get("items", [])}
        cur = existing.get(name)
        if cur:
            body["id"] = cur["id"]
            body.pop("status", None)  # PUT 不接受 status
            api.call("PUT", "/api/channel/", body)
            print("已更新预置渠道：%s → %s（%s）" % (name, base_url, models))
        else:
            api.call("POST", "/api/channel/", {"mode": "single", "channel": body})
            print("已预置渠道：%s → %s（%s）" % (name, base_url, models))
        # 立刻做一次连通性测试，确认"开箱可用"
        cid = {c["name"]: c for c in api.call("GET", "/api/channel/?p=1&page_size=100").get("items", [])}.get(name, {}).get("id")
        if cid:
            s2, r2 = http("GET", "%s/api/channel/test/%d" % (base, cid), headers=api.headers, timeout=60)
            ok = isinstance(r2, dict) and r2.get("success")
            print("渠道连通性测试：%s" % ("通过" if ok else "未通过（%s）" % str(r2)[:160]))

    elif a.cmd == "dump":
        opts = api.options()
        keep = {k: v for k, v in opts.items() if not re.search(r"(secret|key|token|password)", k, re.I)}
        print(json.dumps(keep, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
