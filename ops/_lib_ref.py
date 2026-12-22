"""api-hub 运维脚本公共库（仅用标准库）。

- 上游密钥从 secrets/upstream.env 读取，任何脚本都不得打印密钥。
- NewApi: new-api 管理接口的薄封装，所有配置脚本都通过它做幂等写入。
"""
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECRETS_DIR = os.path.join(ROOT, "secrets")
CONFIG_DIR = os.path.join(ROOT, "config")
REPORTS_DIR = os.path.join(ROOT, "reports")
RIGHTCODE_ORIGIN = "https://www.right.codes"
UA = "api-hub-ops/1.0"


def load_env(path):
    out = {}
    if not os.path.exists(path):
        return out
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def secret(name):
    val = os.environ.get(name) or load_env(os.path.join(SECRETS_DIR, "upstream.env")).get(name)
    if not val:
        raise SystemExit("缺少密钥 %s（放到 secrets/upstream.env）" % name)
    return val


def redact(text):
    return re.sub(r"sk-[A-Za-z0-9_-]{8,}", "sk-<redacted>", str(text))


def http(method, url, body=None, headers=None, timeout=180, raw=False, retries=0):
    """返回 (status, 解析后的 JSON 或原始文本)。网络层异常按 retries 重试。"""
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("User-Agent", UA)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                text, status = r.read().decode("utf-8", "replace"), r.status
        except urllib.error.HTTPError as e:
            text, status = e.read().decode("utf-8", "replace"), e.code
        except (urllib.error.URLError, ssl.SSLError, TimeoutError, ConnectionError, OSError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
            continue
        if raw:
            return status, text
        try:
            return status, json.loads(text)
        except ValueError:
            return status, text
    return 0, "network error: %r" % (last,)


def now_stamp():
    return time.strftime("%Y%m%d-%H%M%S")


def write_report(name, obj):
    os.makedirs(REPORTS_DIR, exist_ok=True)
    path = os.path.join(REPORTS_DIR, name)
    with open(path, "w", encoding="utf-8") as f:
        if isinstance(obj, str):
            f.write(obj)
        else:
            json.dump(obj, f, ensure_ascii=False, indent=2)
    return path


def rightcode_balance():
    """RightCode 账户余额（6 位小数），用 API key 即可查询。"""
    s, r = http("GET", RIGHTCODE_ORIGIN + "/account/summary",
                headers={"Authorization": "Bearer " + secret("RIGHTCODE_API_KEY")}, timeout=30, retries=3)
    if s != 200 or not isinstance(r, dict):
        raise RuntimeError("查询 RightCode 余额失败: %s %s" % (s, redact(r)[:200]))
    return float(r["balance"])


def env_name(name=None):
    return name or os.environ.get("APIHUB_ENV") or "local"


def admin_env_path(name=None):
    return os.path.join(SECRETS_DIR, "admin.%s.env" % env_name(name))


def admin_env(name=None):
    env = load_env(admin_env_path(name))
    if not env.get("ADMIN_PASS"):
        raise SystemExit("缺少 %s，先跑 python3 ops/apply.py --env %s" % (admin_env_path(name), env_name(name)))
    return env


class ApiError(RuntimeError):
    pass


class NewApi:
    """new-api 管理端客户端。base 形如 http://127.0.0.1:3000"""

    def __init__(self, base, username=None, password=None):
        self.base = base.rstrip("/")
        self.headers = {}
        self.user = None
        self._creds = None
        if username:
            self.login(username, password)

    @classmethod
    def for_env(cls, name=None):
        """按环境名登录。凭据在 secrets/admin.<环境>.env（APIHUB_BASE / ADMIN_USER / ADMIN_PASS）。

        登录接口有按 IP 的限流（默认 20 次/20 分钟），所以把会话缓存到 secrets/.session.<环境>.json 复用。
        """
        env = admin_env(name)
        cache = os.path.join(SECRETS_DIR, ".session.%s.json" % env_name(name))
        self = cls(env["APIHUB_BASE"])
        if env.get("ADMIN_ACCESS_TOKEN"):
            # 管理员开了两步验证后，密码登录走不通；用站长在后台生成的"系统访问令牌"（长期有效，不过期）。
            self.headers = {"Authorization": "Bearer " + env["ADMIN_ACCESS_TOKEN"]}
            s, r = http("GET", self.base + "/api/user/self", headers=self.headers, timeout=30, retries=2)
            if s != 200 or not (isinstance(r, dict) and r.get("success")):
                raise ApiError("系统访问令牌无效（%s）：请站长在后台重新生成并更新 %s" % (s, admin_env_path(name)))
            self.user = r["data"]
            self.headers["New-Api-User"] = str(self.user["id"])
            return self
        self._creds = (env["ADMIN_USER"], env["ADMIN_PASS"])
        try:
            c = json.load(open(cache))
            if c.get("base") == self.base and c.get("expires_at", 0) > time.time() + 120:
                self.headers, self.user = c["headers"], c["user"]
                s, r = http("GET", self.base + "/api/user/self", headers=self.headers, timeout=20)
                if s == 200 and isinstance(r, dict) and r.get("success"):
                    return self
        except (OSError, ValueError, KeyError):
            pass
        data = self.login(env["ADMIN_USER"], env["ADMIN_PASS"])
        fd = os.open(cache, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"base": self.base, "headers": self.headers, "user": self.user,
                       "expires_at": data.get("access_expires_at", 0)}, f)
        return self

    def login(self, username, password):
        self._creds = (username, password)  # 访问令牌 15 分钟过期，长时间运行的脚本需要自动重新登录
        s, r = http("POST", self.base + "/api/user/login", {"username": username, "password": password}, retries=2)
        if s != 200 or not isinstance(r, dict) or not r.get("success"):
            raise ApiError("登录失败: %s %s" % (s, redact(r)[:300]))
        data = r["data"]
        if data.get("require_verification"):
            raise ApiError("这个账号开了两步验证，脚本不能用密码登录。管理员请在 secrets/admin.<环境>.env 里配 ADMIN_ACCESS_TOKEN。")
        self.user = data["user"]
        self.headers = {"Authorization": "Bearer " + data["access_token"], "New-Api-User": str(self.user["id"])}
        return data

    def call(self, method, path, body=None, ok_only=True, timeout=120):
        for attempt in range(4):
            s, r = http(method, self.base + path, body, self.headers, timeout=timeout, retries=1)
            if s == 401 and attempt == 0 and getattr(self, "_creds", None) and isinstance(r, dict) \
                    and r.get("code") in ("AUTH_TOKEN_EXPIRED", "AUTH_SESSION_EXPIRED"):
                self.login(*self._creds)
                continue
            if s != 429:
                break
            time.sleep(15 * (attempt + 1))  # 管理接口按 IP 限流，退避后重试
        if ok_only and (s != 200 or not isinstance(r, dict) or not r.get("success")):
            raise ApiError("%s %s -> %s %s" % (method, path, s, redact(r)[:400]))
        return r.get("data") if (ok_only and isinstance(r, dict)) else (s, r)

    # ---- 配置项 ----
    def options(self):
        return {o["key"]: o["value"] for o in self.call("GET", "/api/option/")}

    def set_option(self, key, value):
        if isinstance(value, bool):
            value = "true" if value else "false"
        elif isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        else:
            value = str(value)
        self.call("PUT", "/api/option/", {"key": key, "value": value})

    def set_channel_status(self, channel_id, enabled):
        """启用/停用渠道。更新渠道的 PUT 接口不接受 status 字段，必须走这个专用接口。"""
        self.call("POST", "/api/channel/%d/status" % channel_id, {"status": 1 if enabled else 2})

    def channels(self):
        return {c["name"]: c for c in self.items(self.call("GET", "/api/channel/?p=1&page_size=100"))}

    @staticmethod
    def items(data):
        if isinstance(data, dict):
            return data.get("items") or data.get("data") or []
        return data or []


class OptionOverrides:
    """测试期间临时改配置项，结束时按安全顺序还原。

    还原顺序有讲究：billing_mode 必须先于 billing_expr 还原，否则服务端校验
    "启用了表达式计费的模型必须有表达式"会拒绝写入，留下半还原的状态。
    """

    ORDER = ["billing_setting.billing_mode", "billing_setting.billing_expr"]

    def __init__(self, api):
        self.api = api
        self.saved = {}
        self._opts = None

    def _current(self, key):
        if self._opts is None:
            self._opts = self.api.options()
        return self._opts.get(key, "")

    def set(self, key, value):
        self.saved.setdefault(key, self._current(key))
        self.api.set_option(key, value)

    def merge(self, key, patch):
        """对 JSON 映射型配置项做增量合并。"""
        self.saved.setdefault(key, self._current(key))
        cur = json.loads(self._current(key) or "{}")
        cur.update(patch)
        self.api.set_option(key, cur)

    def restore(self):
        keys = [k for k in self.ORDER if k in self.saved] + [k for k in self.saved if k not in self.ORDER]
        errors = []
        for k in keys:
            try:
                self.api.call("PUT", "/api/option/", {"key": k, "value": self.saved[k]})
            except ApiError as e:
                errors.append("%s: %s" % (k, e))
        self.saved.clear()
        self._opts = None
        if errors:
            raise ApiError("还原配置失败（请跑 ops/apply.py 修复）: " + "; ".join(errors))


def make_test_user(admin, prefix, quota, group=None, token_group=None):
    """注册一个测试用户并给额度，返回 (已登录客户端, 用户 id, API Key)。

    管理员修改用户分组会吊销该用户的现有会话，所以先改完再登录。
    """
    import secrets as _s
    user, pw = prefix + _s.token_hex(4), _s.token_urlsafe(12)
    s, r = http("POST", admin.base + "/api/user/register", {"username": user, "password": pw})
    if not (isinstance(r, dict) and r.get("success")):
        # 站点开了"注册需邮箱验证"时公开注册走不通，改用管理员建号（后台"添加用户"同一个接口）。
        s, r = admin.call("POST", "/api/user/", {"username": user, "password": pw, "display_name": user}, ok_only=False)
        if not (isinstance(r, dict) and r.get("success")):
            raise ApiError("创建测试用户失败: %s %s" % (s, redact(r)[:200]))
    found = NewApi.items(admin.call("GET", "/api/user/search?keyword=%s" % user))
    uid = next(u["id"] for u in found if u["username"] == user)
    u = admin.call("GET", "/api/user/%d" % uid)
    if group and group != u["group"]:
        admin.call("PUT", "/api/user/", {"id": uid, "username": user, "display_name": u.get("display_name") or user,
                                         "group": group})
    # 编辑用户的接口不改余额，余额只能走专门的 manage 接口（服务端有审计）。
    if quota:
        admin.call("POST", "/api/user/manage", {"id": uid, "action": "add_quota", "value": quota, "mode": "add"})
    cli = NewApi(admin.base, user, pw)
    if cli.call("GET", "/api/user/self")["quota"] != quota:
        raise ApiError("测试用户额度没有到账")
    cli.call("POST", "/api/token/", {"name": "auto", "unlimited_quota": True, "expired_time": -1, "remain_quota": 0,
                                     "group": token_group or group or "default"})
    # 按名字找：开启"注册即送默认 Key"后，用户名下还会有一个系统自动建的 Key。
    tok = next(t for t in NewApi.items(cli.call("GET", "/api/token/?p=1&size=20")) if t["name"] == "auto")
    key = cli.call("POST", "/api/token/%d/key" % tok["id"])
    key = key["key"] if isinstance(key, dict) else key
    return cli, uid, (key if key.startswith("sk-") else "sk-" + key)


def pause_signup_guards(admin):
    """自动化测试期间临时关掉"人机验证"和"注册需邮箱验证"，进程退出时自动还原。

    这两项开着时，脚本没法用用户名密码注册和登录（拿不到 Turnstile 的验证结果，也收不了验证码）。
    只在跑测试的这几分钟关闭；真实的"邮箱验证码注册"流程要人工或专门的脚本另测。
    """
    import atexit
    ov = OptionOverrides(admin)
    cur = admin.options()
    for key in ("TurnstileCheckEnabled", "EmailVerificationEnabled"):
        if cur.get(key) == "true":
            ov.set(key, False)
    if ov.saved:
        print("（测试期间临时关闭：%s，结束后自动还原）" % "、".join(ov.saved), flush=True)
        atexit.register(ov.restore)
        time.sleep(1.5)
    return ov
