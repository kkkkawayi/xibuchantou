"""sms：注册验证网关（手机号短信 / 邮箱验证码二选一）。仅用标准库。

new-api rc.46 没有手机号注册，邮箱验证又是全局开关，做不到「二选一」，所以在它前面加一层，
new-api 自己的「注册需邮箱验证」要关掉（EmailVerificationEnabled=false），由本服务把关：
  POST /sms/send            {"phone": "138…"} 发短信码，或 {"email": "a@b.com"} 发邮件码
  GET  /sms/config          前端读：是否启用、重发间隔
  GET  /sms/health          健康检查（今日发送数、已注册数、最近一次通道错误；只在内网）
  POST /api/user/register   校验 {phone, sms_code} 或 {email, email_code}，用户名定为该手机号 / 邮箱，
                            去掉这些字段后转给 new-api（邀请码等原样带上），注册成功才记「账号标识 → 用户名」
  POST /api/user/login      用户名填的是本服务注册过的邮箱，就换成注册时定下的用户名再转给 new-api

new-api 用户名最长 20 个字符：邮箱不超过 20 个字符时用户名就是邮箱，超过就生成一个，照样能用邮箱登录。
注意：走本服务注册的账号，new-api 里不存邮箱（开关已关），所以「忘记密码」邮件找不到这些账号。

短信通道按 SMS_PROVIDERS 顺序依次尝试，前一个失败就换下一个：
  spug       push.spug.cc 官方验证码模板（码由本服务生成，本地校验）
  cloudbase  腾讯云 CloudBase 身份认证默认通道（码由 CloudBase 生成，调它的接口校验）
  mock       只打印到日志，本地测试用；SMS_ALLOW_MOCK=1 才生效
邮件码走 SMTP_*（与 new-api 发信同一套，SMTP_PORT=465 隐式 TLS，其它端口 STARTTLS）；SMTP_SERVER=mock 只打日志（测试用）。

SMS_REQUIRED=0 时注册、登录都原样透传，前端也不显示（一键回退；回退时记得把 new-api 的邮箱验证开回来）。
一个手机号 / 邮箱只能注册一个账号；验证码 5 分钟有效、错 5 次作废。
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr, make_msgid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENV = os.environ.get
DB_PATH = ENV("SMS_DB_PATH", "/data/sms.db")
NEWAPI = ENV("SMS_NEWAPI_BASE", "http://new-api:3000").rstrip("/")
MONITOR = ENV("SMS_MONITOR_BASE", "http://monitor:8093").rstrip("/")   # 查老账号（staff_ro 只读库），见 account_exists()
REQUIRED = ENV("SMS_REQUIRED", "0") == "1"
PROVIDERS = [p.strip() for p in ENV("SMS_PROVIDERS", "spug,cloudbase").split(",") if p.strip()]
TTL = int(ENV("SMS_CODE_TTL", "300"))
INTERVAL = int(ENV("SMS_INTERVAL", "60"))
ID_DAY = int(ENV("SMS_PHONE_DAILY", "5"))
# 同一出口 IP 的上限：单位 / 学校 / 手机热点常常很多人共用一个 IP，别设太紧；防刷主要靠单号限制和全站日上限
IP_HOUR = max(1, int(ENV("SMS_IP_HOURLY", "10")))
IP_DAY = int(ENV("SMS_IP_DAILY", "30"))
SMS_CAP = int(ENV("SMS_DAILY_CAP", "100"))
MAIL_CAP = int(ENV("SMS_EMAIL_DAILY_CAP", "80"))
MAX_TRIES = 5
MAX_BODY = 16 * 1024
SECRET = b""   # init_db() 里定：优先 SMS_SECRET，否则库里存一份，重启后旧码仍可校验
SPUG_TEMPLATE = ENV("SPUG_SMS_TEMPLATE", "")
CB_ENV, CB_KEY = ENV("CLOUDBASE_ENV_ID", ""), ENV("CLOUDBASE_PUBLISH_KEY", "")
SITE = ENV("SITE_NAME") or "西枢词元"
PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
EMAIL_RE = re.compile(r"^[a-z0-9._%+-]{1,64}@[a-z0-9-]+(\.[a-z0-9-]+)+$")
NAME_MAX = 20

lock = threading.Lock()
last_error = {"provider": "", "error": "", "at": 0}


class Fail(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


@contextlib.contextmanager
def db():
    c = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)   # 自动提交，用完即关
    c.row_factory = sqlite3.Row
    try:
        yield c
    finally:
        c.close()


def init_db():
    # 列名 phone 沿用第一版，现在存的是「账号标识」：手机号或小写邮箱
    with db() as c:
        c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS codes (
            id INTEGER PRIMARY KEY, phone TEXT NOT NULL, ip TEXT NOT NULL, provider TEXT NOT NULL,
            code_hash TEXT, remote_id TEXT, created REAL NOT NULL, expires REAL NOT NULL,
            tries INTEGER NOT NULL DEFAULT 0, verified INTEGER NOT NULL DEFAULT 0, used INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS codes_phone ON codes(phone, created);
        CREATE INDEX IF NOT EXISTS codes_ip ON codes(ip, created);
        CREATE TABLE IF NOT EXISTS bindings (
            phone TEXT PRIMARY KEY, username TEXT NOT NULL, state TEXT NOT NULL, ip TEXT, created REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS bindings_user ON bindings(username);
        CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
        """)
        c.execute("INSERT OR IGNORE INTO meta(k, v) VALUES('secret', ?)", (secrets.token_hex(32),))
        global SECRET
        SECRET = (ENV("SMS_SECRET") or c.execute("SELECT v FROM meta WHERE k='secret'").fetchone()[0]).encode()


def code_hash(ident, code):
    return hmac.new(SECRET, ("%s:%s" % (ident, code)).encode(), hashlib.sha256).hexdigest()


def identify(phone, email):
    """返回 (标识, 类型)；格式不对抛 Fail。"""
    phone = (phone or "").strip()
    email = (email or "").strip().lower()
    if phone:
        if not PHONE_RE.match(phone):
            raise Fail("请输入 11 位中国大陆手机号")
        return phone, "phone"
    if email:
        if len(email) > 100 or not EMAIL_RE.match(email):
            raise Fail("请输入正确的邮箱地址")
        return email, "email"
    raise Fail("请填写手机号或邮箱")


def mask(ident):
    if "@" in ident:
        name, dom = ident.split("@", 1)
        return name[:2] + "***@" + dom
    return ident[:3] + "****" + ident[-4:]


def http_json(url, body, headers=None, timeout=10):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers=dict({"Content-Type": "application/json"}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


# ---------------------------------------------------------------- 通道

def new_code():
    return "%06d" % secrets.randbelow(10 ** 6)


def send_spug(phone):
    if not SPUG_TEMPLATE:
        raise RuntimeError("未配置 SPUG_SMS_TEMPLATE")
    code = new_code()
    st, r = http_json("https://push.spug.cc/sms/" + urllib.parse.quote(SPUG_TEMPLATE, safe=""),
                      {"to": phone, "code": code, "number": str(TTL // 60)})
    if st != 200 or r.get("code") != 200:
        raise RuntimeError("spug %s %s" % (r.get("code", st), r.get("msg", "")))
    return {"code_hash": code_hash(phone, code), "remote_id": r.get("request_id", ""), "ttl": TTL}


def send_cloudbase(phone):
    if not (CB_ENV and CB_KEY):
        raise RuntimeError("未配置 CLOUDBASE_ENV_ID / CLOUDBASE_PUBLISH_KEY")
    st, r = http_json("https://%s.api.tcloudbasegateway.com/auth/v1/verification" % CB_ENV,
                      {"phone_number": "+86 " + phone}, {"Authorization": "Bearer " + CB_KEY})
    if st != 200 or not r.get("verification_id"):
        raise RuntimeError("cloudbase %s %s" % (st, r.get("error_code") or r.get("error") or r.get("code") or ""))
    return {"code_hash": None, "remote_id": r["verification_id"], "ttl": min(TTL, int(r.get("expires_in") or TTL))}


def send_mock(phone):
    if ENV("SMS_ALLOW_MOCK") != "1":
        raise RuntimeError("mock 未启用")
    code = ENV("SMS_MOCK_CODE") or new_code()
    print("[mock] %s 验证码 %s" % (phone, code), flush=True)
    return {"code_hash": code_hash(phone, code), "remote_id": "", "ttl": TTL}


SENDERS = {"spug": send_spug, "cloudbase": send_cloudbase, "mock": send_mock}


def send_mail(email):
    server, sender = ENV("SMTP_SERVER", ""), ENV("SMTP_FROM", "")
    code = ENV("SMS_MOCK_CODE") if server == "mock" else new_code()
    if server == "mock":
        print("[mock] %s 邮件验证码 %s" % (email, code), flush=True)
        return {"code_hash": code_hash(email, code), "remote_id": "", "ttl": TTL}
    if not (server and sender):
        raise RuntimeError("未配置 SMTP_SERVER / SMTP_FROM")
    msg = MIMEText("<p>您好，您正在注册%s。</p><p>验证码：<strong style=\"font-size:20px\">%s</strong></p>"
                   "<p>%d 分钟内有效。如非本人操作，请忽略本邮件。</p>" % (SITE, code, TTL // 60), "html", "utf-8")
    msg["Subject"] = Header("%s注册验证码" % SITE, "utf-8")
    msg["From"] = formataddr((str(Header(SITE, "utf-8")), sender))
    msg["To"] = email
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    port = int(ENV("SMTP_PORT") or 465)
    ctx = ssl.create_default_context()
    smtp = smtplib.SMTP_SSL(server, port, context=ctx, timeout=20) if port == 465 else smtplib.SMTP(server, port, timeout=20)
    with smtp as s:
        if port != 465:
            s.starttls(context=ctx)
        if ENV("SMTP_ACCOUNT"):
            s.login(ENV("SMTP_ACCOUNT"), ENV("SMTP_TOKEN", ""))
        s.sendmail(sender, [email], msg.as_string())
    return {"code_hash": code_hash(email, code), "remote_id": "", "ttl": TTL}


def check_code(row, code):
    """True=正确，False=错误；通道故障抛 Fail(503)，不计错误次数。"""
    if row["code_hash"]:
        return hmac.compare_digest(row["code_hash"], code_hash(row["phone"], code))
    if row["provider"] == "cloudbase":
        try:
            st, _ = http_json("https://%s.api.tcloudbasegateway.com/auth/v1/verification/verify" % CB_ENV,
                              {"verification_id": row["remote_id"], "verification_code": code},
                              {"Authorization": "Bearer " + CB_KEY})
        except (urllib.error.URLError, OSError, ValueError):
            raise Fail("短信校验服务暂时不可用，请稍后再试", 503)
        if st >= 500:
            raise Fail("短信校验服务暂时不可用，请稍后再试", 503)
        return st == 200
    return False


# ---------------------------------------------------------------- 业务

def do_send(phone, email, ip):
    ident, kind = identify(phone, email)
    word = "手机号" if kind == "phone" else "邮箱"
    if account_exists(ident):
        raise Fail("该%s已注册，请直接登录" % word)
    now = time.time()
    day0 = now - 86400
    with lock, db() as c:
        if c.execute("SELECT 1 FROM bindings WHERE phone=? AND state='done'", (ident,)).fetchone():
            raise Fail("该%s已注册，请直接登录" % word)
        last = c.execute("SELECT created FROM codes WHERE phone=? ORDER BY created DESC LIMIT 1", (ident,)).fetchone()
        if last and now - last["created"] < INTERVAL:
            raise Fail("发送太频繁，请 %d 秒后再试" % (INTERVAL - (now - last["created"]) + 1), 429)
        # 次数只算真发出去的（通道全失败的占位只用来卡重发间隔）
        n = lambda where, *a: c.execute("SELECT count(*) FROM codes WHERE provider!='failed' AND " + where, a).fetchone()[0]
        if n("phone=? AND created>?", ident, day0) >= ID_DAY:
            raise Fail("该%s今天的验证码次数已用完，请明天再试" % word, 429)
        hour = [r[0] for r in c.execute("SELECT created FROM codes WHERE provider!='failed' AND ip=? AND created>? "
                                        "ORDER BY created", (ip, now - 3600))]
        if len(hour) >= IP_HOUR:
            wait = hour[len(hour) - IP_HOUR] + 3600 - now
            raise Fail("当前网络这一小时发送次数过多，请 %d 分钟后再试" % max(1, int((wait + 59) // 60)), 429)
        if n("ip=? AND created>?", ip, day0) >= IP_DAY:
            raise Fail("当前网络今天发送次数过多，请明天再试或换个网络", 429)
        if kind == "phone" and n("provider!='smtp' AND created>?", day0) >= SMS_CAP:
            raise Fail("今日短信额度已用完，请改用邮箱注册或明天再试", 429)
        if kind == "email" and n("provider='smtp' AND created>?", day0) >= MAIL_CAP:
            raise Fail("今日邮件额度已用完，请改用手机号注册或明天再试", 429)
        # 先占位再发，防并发绕过间隔；发送失败把占位改成不可用
        rid = c.execute("INSERT INTO codes(phone, ip, provider, created, expires) VALUES(?,?,?,?,?)",
                        (ident, ip, "pending", now, now)).lastrowid
    senders = [(p, SENDERS[p]) for p in PROVIDERS if p in SENDERS] if kind == "phone" else [("smtp", send_mail)]
    errors = []
    for name, fn in senders:
        try:
            r = fn(ident)
        except Exception as e:  # 通道失败就换下一个
            errors.append("%s: %s" % (name, e))
            last_error.update(provider=name, error=str(e)[:200], at=int(time.time()))
            continue
        with db() as c:
            c.execute("UPDATE codes SET provider=?, code_hash=?, remote_id=?, expires=? WHERE id=?",
                      (name, r["code_hash"], r["remote_id"], now + r["ttl"], rid))
        print("sent %s via=%s ip=%s" % (mask(ident), name, ip), flush=True)
        return {"success": True, "message": "验证码已发送", "interval": INTERVAL}
    with db() as c:
        c.execute("UPDATE codes SET provider='failed', used=1 WHERE id=?", (rid,))
    print("send failed %s %s" % (mask(ident), "; ".join(errors)), flush=True)
    raise Fail(("短信" if kind == "phone" else "邮件") + "发送失败，请稍后再试", 502)


def verify(ident, code):
    """校验通过返回 codes 行 id（注册成功后才标记已用）。"""
    code = (code or "").strip()
    if not re.fullmatch(r"\d{4,8}", code):
        raise Fail("请输入验证码")
    now = time.time()
    with db() as c:
        row = c.execute("SELECT * FROM codes WHERE phone=? AND used=0 AND provider NOT IN ('pending','failed') "
                        "ORDER BY created DESC LIMIT 1", (ident,)).fetchone()
    if not row or row["expires"] < now:
        raise Fail("验证码已过期，请重新获取")
    if row["tries"] >= MAX_TRIES:
        raise Fail("验证码错误次数过多，请重新获取")
    if row["verified"]:
        # CloudBase 的码只能校验一次：校验过就认本地记录，同一个码重试注册不再调它
        if row["code_hash"] is None or hmac.compare_digest(row["code_hash"], code_hash(ident, code)):
            return row["id"]
    ok = check_code(row, code)
    with db() as c:
        if ok:
            c.execute("UPDATE codes SET verified=1, code_hash=? WHERE id=?", (code_hash(ident, code), row["id"]))
        else:
            c.execute("UPDATE codes SET tries=tries+1 WHERE id=?", (row["id"],))
    if not ok:
        raise Fail("验证码错误")
    return row["id"]


def reserve(ident, ip):
    now = time.time()
    with lock, db() as c:
        b = c.execute("SELECT * FROM bindings WHERE phone=?", (ident,)).fetchone()
        if b and (b["state"] == "done" or now - b["created"] < 60):
            raise Fail("该%s已注册，请直接登录" % ("邮箱" if "@" in ident else "手机号") if b["state"] == "done"
                       else "正在注册，请稍后再试")
        c.execute("INSERT OR REPLACE INTO bindings(phone, username, state, ip, created) VALUES(?,?,?,?,?)",
                  (ident, "", "pending", ip, now))


def finish(ident, username, code_id, ok):
    with db() as c:
        if ok:
            c.execute("UPDATE bindings SET state='done', username=?, created=? WHERE phone=?", (username, time.time(), ident))
            c.execute("UPDATE codes SET used=1 WHERE id=?", (code_id,))
        else:
            c.execute("DELETE FROM bindings WHERE phone=? AND state='pending'", (ident,))


def usernames(ident):
    """依次要试的用户名：标识本身（不超过 20 个字符时），否则邮箱前缀 + 随机后缀。"""
    if len(ident) <= NAME_MAX:
        yield ident
        return
    stem = re.sub(r"[^a-z0-9_]", "", ident.split("@")[0])[:12] or "user"
    for _ in range(3):
        yield "%s_%s" % (stem, secrets.token_hex(3))


def account_exists(ident):
    """老账号里有没有用户名或邮箱等于这个标识的。查不到（monitor 没起）就当没有，别挡注册。"""
    try:
        with urllib.request.urlopen(MONITOR + "/internal/account-exists?name=" + urllib.parse.quote(ident), timeout=5) as r:
            return bool(json.loads(r.read()).get("exists"))
    except Exception as e:
        print("account check unavailable: %r" % e, file=sys.stderr, flush=True)
        return False


def login_name(ident):
    with db() as c:
        b = c.execute("SELECT username FROM bindings WHERE phone=? AND state='done'", (ident,)).fetchone()
    return b["username"] if b and b["username"] else None


# ---------------------------------------------------------------- HTTP

def _private(ip):
    try:
        a = ipaddress.ip_address(ip)
        return a.is_private or a.is_loopback
    except ValueError:
        return False


def _taken(msg):
    m = (msg or "").lower()
    return "exist" in m or "存在" in m or "已被" in m


class H(BaseHTTPRequestHandler):
    server_version = "sms"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):  # 不写请求参数
        return

    def send(self, status, data, ctype="application/json; charset=utf-8", extra=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def json(self, status, obj):
        self.send(status, json.dumps(obj, ensure_ascii=False).encode())

    def client_ip(self):
        peer = self.client_address[0]
        xri = (self.headers.get("X-Real-IP") or "").strip()
        if _private(peer) and xri:
            try:
                ipaddress.ip_address(xri)
                return xri
            except ValueError:
                pass
        return peer

    def body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            raise Fail("请求体过大", 413)
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path in ("/sms/health", "/health"):
            day0 = time.time() - 86400
            with db() as c:
                q = lambda w: c.execute("SELECT count(*) FROM codes WHERE created>? AND " + w, (day0,)).fetchone()[0]
                sms, mail = q("provider NOT IN ('pending','failed','smtp')"), q("provider='smtp'")
                bound = c.execute("SELECT count(*) FROM bindings WHERE state='done'").fetchone()[0]
            return self.json(200, {"ok": True, "required": REQUIRED, "providers": PROVIDERS, "sms_24h": sms,
                                   "sms_cap": SMS_CAP, "mail_24h": mail, "mail_cap": MAIL_CAP, "bound": bound,
                                   "last_error": last_error})
        if path == "/sms/config":
            return self.json(200, {"required": REQUIRED, "interval": INTERVAL, "ttl": TTL})
        return self.json(404, {"success": False, "message": "not found"})

    def do_POST(self):
        u = urllib.parse.urlsplit(self.path)
        try:
            raw = self.body()
            if u.path == "/api/user/login":
                return self.login(raw, u.query)
            if u.path == "/sms/send":
                if not REQUIRED:
                    raise Fail("未开启注册验证", 404)
                try:
                    d = json.loads(raw or b"{}")
                    assert isinstance(d, dict)
                except (ValueError, AssertionError):
                    raise Fail("请求格式错误")
                return self.json(200, do_send(str(d.get("phone") or ""), str(d.get("email") or ""), self.client_ip()))
            if u.path == "/api/user/register":
                return self.register(raw, u.query)
            return self.json(404, {"success": False, "message": "not found"})
        except Fail as e:
            # 和 new-api 一样回 {success,message}，前端会把 message 弹出来
            return self.json(e.status if u.path == "/sms/send" else 200, {"success": False, "message": str(e)})
        except Exception as e:
            print("error %s: %r" % (u.path, e), file=sys.stderr, flush=True)
            return self.json(500, {"success": False, "message": "服务暂时不可用，请稍后再试"})

    def register(self, raw, query):
        if not REQUIRED:
            st, hdrs, out = self.forward("/api/user/register", raw, query)
            return self.reply(st, hdrs, out)
        try:
            data = json.loads(raw or b"{}")
            assert isinstance(data, dict)
        except (ValueError, AssertionError):
            raise Fail("请求格式错误")
        phone, sms_code = str(data.pop("phone", "") or ""), str(data.pop("sms_code", "") or "")
        email, email_code = str(data.pop("email", "") or ""), str(data.pop("email_code", "") or "")
        data.pop("verification_code", None)       # new-api 自己的邮箱码，不用了
        if not (phone or email):
            raise Fail("请用手机号或邮箱获取验证码后再注册")
        ident, kind = identify(phone, "" if phone else email)
        code_id = verify(ident, sms_code if kind == "phone" else email_code)
        if account_exists(ident):
            raise Fail("该%s已注册，请直接登录" % ("手机号" if kind == "phone" else "邮箱"))
        reserve(ident, self.client_ip())
        ok, username, st, hdrs, out = False, "", 200, {}, b""
        try:
            for username in usernames(ident):
                data["username"] = username
                st, hdrs, out = self.forward("/api/user/register", json.dumps(data, ensure_ascii=False).encode(), query)
                try:
                    j = json.loads(out)
                except ValueError:
                    j = {}
                ok = st == 200 and j.get("success") is True
                if ok or not _taken(j.get("message")):
                    break
                if username == ident:   # 用户名就是手机号 / 邮箱本身却被占了：说明已有同名老账号
                    out = json.dumps({"success": False, "message": "该%s已注册，请直接登录" % ("手机号" if kind == "phone" else "邮箱")},
                                     ensure_ascii=False).encode()
                    break
        finally:
            finish(ident, username, code_id, ok)
        if ok:
            print("registered user=%s via=%s" % (username if kind == "email" else mask(username), mask(ident)), flush=True)
        self.reply(st, hdrs, out)

    def login(self, raw, query):
        if REQUIRED:
            try:
                d = json.loads(raw or b"{}")
                name = str(d.get("username") or "").strip().lower()
                if "@" in name:      # 邮箱登录：换成注册时定下的用户名（超长被截短的、大小写不同的）
                    real = login_name(name)
                    if real:
                        d["username"] = real
                        raw = json.dumps(d, ensure_ascii=False).encode()
            except (ValueError, AttributeError):
                pass   # 不是 JSON 就原样交给 new-api 去报错
        st, hdrs, out = self.forward("/api/user/login", raw, query)
        self.reply(st, hdrs, out)

    def reply(self, st, hdrs, out):
        cookies = hdrs.get_all("Set-Cookie") if hasattr(hdrs, "get_all") else None
        self.send(st, out, (hdrs.get("Content-Type") if hdrs else None) or "application/json; charset=utf-8",
                  [("Set-Cookie", v) for v in cookies or []])

    def forward(self, path, raw, query):
        url = NEWAPI + path + ("?" + query if query else "")
        headers = {"Content-Type": self.headers.get("Content-Type") or "application/json"}
        for k in ("X-Real-IP", "X-Forwarded-For", "X-Forwarded-Proto", "User-Agent", "Accept-Language", "Cookie", "Host"):
            if self.headers.get(k):
                headers[k] = self.headers[k]
        req = urllib.request.Request(url, data=raw, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()


def main():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    init_db()
    port = int(ENV("SMS_LISTEN_PORT", "8095"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    srv.daemon_threads = True
    print("sms service on :%d required=%s providers=%s mail=%s" % (port, REQUIRED, ",".join(PROVIDERS),
                                                                  "on" if ENV("SMTP_SERVER") else "off"), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
