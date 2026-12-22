"""invoice：电子发票服务（演示模式）。仅用标准库。

为什么是 HTML 而不是直接吐 PDF：容器里没有中文字体、也没有 PDF 库，硬拼出来的 PDF
要么是乱码、要么是空白；而浏览器「打印 → 另存为 PDF」出来的就是标准 A4 票面。
所以这里生成一张可打印的 HTML 发票，页面顶部提供「打印 / 另存为 PDF」按钮。

真实开票接的是诺诺 / 百望这类服务，接口在 adapter 里留好了位置：
  INVOICE_MODE=demo      本服务自己出票（演示）
  INVOICE_MODE=nuonuo    调诺诺开放平台（需要 appKey/appSecret/税号）
  INVOICE_MODE=baiwang   调百望（同上）

接口：
  GET  /health                     健康检查（含待开具数量 pending_count）
  GET  /apply                      用户端开票申请表单（简体中文，无需登录）
  POST /apply-form                 表单提交（与 /apply 共用同一套校验与幂等）
  GET  /r/<invoice_no>?k=<key>     提交成功后的结果页（发票号 + 可访问链接）
  GET  /i/<invoice_no>?k=<key>     发票页面（可打印）
  POST /apply                      开票申请（JSON，仅 new-api 超级管理员）
  GET  /list?limit=50              开票记录（仅 new-api 超级管理员）
  GET  /admin                      超级管理员发票归集页（new-api 登录态，role=100）
  GET  /console/api/admin/context  超级管理员读取归集数据
  GET  /console/api/admin/export.csv?month=YYYY-MM  超级管理员导出 CSV
  POST /console/api/admin/status   超级管理员改状态（issued → billed → void，幂等）

路径前缀：nginx 的 location /invoice/ 用 proxy_pass http://invoice:8091/ 剥掉了前缀，
浏览器看到的地址是 /invoice/xxx 而应用收到的是 /xxx。为了让「复制出来的发票链接」
在浏览器里能用、同时本机 3103 直连也能用，本服务两头都接：收到带 INV0ICE_PATH_PREFIX
（默认 /invoice）的路径会先剥掉，生成链接时再统一加回去。

安全约定（沿用上一轮红队整改后的基线）：
  - 发票号随机 + access_key 双校验，任一不匹配一律 404（不做存在性泄露）
  - 所有用户可控文本一律 html.escape；CSV 里再防一次 Excel 公式注入
  - X-Content-Type-Options: nosniff / Cache-Control: no-store / Referrer-Policy: no-referrer
  - 用户端申请限流：同 IP 每小时最多 INVOICE_RATE_LIMIT 张（默认 5），另有总提交次数上限
  - 公开表单按「订单号」幂等；重复提交且购买方身份不一致时不再回吐访问密钥（防撞号读票）
"""
from __future__ import annotations

import contextlib
import csv
import html
import io
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODE = os.environ.get("INVOICE_MODE", "demo")
DB_PATH = os.environ.get("INVOICE_DB_PATH", "/data/invoice.db")
CONSOLE_URL = "/dashboard/overview#invoice"
NEWAPI_BASE = (os.environ.get("INVOICE_NEWAPI_BASE", "http://new-api:3000") or "").rstrip("/")
SELLER_NAME = os.environ.get("INVOICE_SELLER_NAME", "演示主体")
SELLER_TAXNO = os.environ.get("INVOICE_SELLER_TAXNO", "00000000000000000X")
SELLER_ADDR = os.environ.get("INVOICE_SELLER_ADDR", "北京市海淀区示例路 1 号")
SELLER_BANK = os.environ.get("INVOICE_SELLER_BANK", "示例银行示例支行 0000000000")

PREFIX = (os.environ.get("INVOICE_PATH_PREFIX", "/invoice") or "").strip()
if PREFIX and not PREFIX.startswith("/"):
    PREFIX = "/" + PREFIX
PREFIX = PREFIX.rstrip("/")

RATE_LIMIT = max(1, int(os.environ.get("INVOICE_RATE_LIMIT", "5") or 5))       # 每 IP 每小时出票上限
ATTEMPT_LIMIT = max(RATE_LIMIT, int(os.environ.get("INVOICE_ATTEMPT_LIMIT", "60") or 60))
MAX_CENTS = 100_000_000          # 100 万元
MAX_BODY = 64 * 1024
RATE_WINDOW = 3600
LOG_KEEP = 2 * 86400             # 限流用的 IP 记录只留两天，够算窗口就行

STATUS_LABEL = {"issued": "已申请", "billed": "已开具", "void": "已作废"}
# 状态机：issued → billed → void；作废可以从任何状态进，同一状态重复设置是幂等的
ALLOWED_TRANSITIONS = {
    "issued": {"issued", "billed", "void"},
    "billed": {"billed", "void"},
    "void": {"void"},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoice (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  invoice_no    TEXT UNIQUE NOT NULL,
  access_key    TEXT NOT NULL DEFAULT '',
  order_id      TEXT NOT NULL,
  buyer_name    TEXT NOT NULL,
  buyer_taxno   TEXT NOT NULL DEFAULT '',
  buyer_email   TEXT NOT NULL DEFAULT '',
  item_name     TEXT NOT NULL DEFAULT '信息技术服务*API 调用服务费',
  amount_cents  INTEGER NOT NULL,
  tax_rate      REAL NOT NULL DEFAULT 0.06,
  status        TEXT NOT NULL DEFAULT 'issued',
  mode          TEXT NOT NULL DEFAULT 'demo',
  created_at    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS apply_log (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  ip      TEXT NOT NULL,
  ts      INTEGER NOT NULL,
  created INTEGER NOT NULL DEFAULT 0   -- 1 = 真的出了票，0 = 只是提交了一次
);
CREATE TABLE IF NOT EXISTS invoice_profile (
  user_id       INTEGER PRIMARY KEY,
  buyer_name    TEXT NOT NULL DEFAULT '',
  buyer_taxno   TEXT NOT NULL DEFAULT '',
  buyer_email   TEXT NOT NULL DEFAULT '',
  buyer_bank    TEXT NOT NULL DEFAULT '',
  remark        TEXT NOT NULL DEFAULT '',
  updated_at    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS invoice_orders (
  order_id      TEXT PRIMARY KEY,
  invoice_no    TEXT NOT NULL,
  user_id       INTEGER NOT NULL,
  amount_cents  INTEGER NOT NULL,
  created_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_apply_log_ip_ts ON apply_log(ip, ts);
CREATE INDEX IF NOT EXISTS idx_invoice_created ON invoice(created_at);
CREATE INDEX IF NOT EXISTS idx_invoice_status ON invoice(status);
CREATE INDEX IF NOT EXISTS idx_invoice_orders_user ON invoice_orders(user_id);
"""

# 迁移清单：(列名, 列定义)。都是常量默认值，SQLite 的 ADD COLUMN 才允许。
MIGRATIONS = [
    ("buyer_bank", "TEXT NOT NULL DEFAULT ''"),
    ("remark", "TEXT NOT NULL DEFAULT ''"),
    ("source", "TEXT NOT NULL DEFAULT 'api'"),        # api / form
    ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
    ("billed_at", "INTEGER NOT NULL DEFAULT 0"),
    ("user_id", "INTEGER NOT NULL DEFAULT 0"),
]

_db_lock = threading.Lock()


@contextlib.contextmanager
def db():
    """一次性连接：退出时提交并关闭（出错则回滚）。"""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    with _db_lock, db() as c:
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(invoice)")}
        # 老库没有 access_key 列，补上（红队 RT-03 整改；ADD COLUMN 不能带非常量默认值）
        if "access_key" not in cols:
            c.execute("ALTER TABLE invoice ADD COLUMN access_key TEXT NOT NULL DEFAULT ''")
            cols.add("access_key")
        for name, ddl in MIGRATIONS:
            if name not in cols:
                c.execute("ALTER TABLE invoice ADD COLUMN %s %s" % (name, ddl))
                cols.add(name)
        c.execute("CREATE INDEX IF NOT EXISTS idx_invoice_user ON invoice(user_id)")
        # 老发票补发随机密钥，避免继续可遍历
        for r in c.execute("SELECT id FROM invoice WHERE access_key=''").fetchall():
            c.execute("UPDATE invoice SET access_key=? WHERE id=?", (secrets.token_urlsafe(24), r["id"]))
        # 订单号唯一索引：并发提交同一订单时靠它兜底（老库若已有重复则建不上，忽略）
        try:
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_invoice_order ON invoice(order_id)")
        except sqlite3.DatabaseError:
            pass


# ---------------------------------------------------------------- 工具函数

def money(cents):
    return "%.2f" % (cents / 100.0)


def next_no():
    """随机发票号。
    早先的 "DEMO+日期+自增序号" 可以被匿名遍历：红队实测不带任何凭据就能读别人的
    购买方全称、税号和金额（RT-03）。现在号码本身带 60 bit 随机，且访问还要带 access_key。
    """
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    body = "".join(secrets.choice(alphabet) for _ in range(12))
    return "DEMO%s%s" % (time.strftime("%Y%m%d"), body)


def route_path(raw):
    """剥掉反向代理解释不到的前缀：nginx 已经剥过一次，这里兜住「直连 3103 也带前缀」的情况。"""
    p = raw or "/"
    if PREFIX and (p == PREFIX or p.startswith(PREFIX + "/")):
        p = p[len(PREFIX):] or "/"
    return p


def fmt_ts(ts):
    if not ts:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(ts)))


def esc(v):
    return html.escape("" if v is None else str(v))


class ValidationError(ValueError):
    def __init__(self, msg, field=""):
        super().__init__(msg)
        self.field = field


class ConsoleAuthError(Exception):
    def __init__(self, message="请先登录控制台", status=401):
        super().__init__(message)
        self.status = int(status)


class RateLimited(Exception):
    def __init__(self, retry_after=600):
        super().__init__("too many requests")
        self.retry_after = int(retry_after)


# ---------------------------------------------------------------- 校验

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WS = re.compile(r"\s+")
ORDER_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")
TAXNO_RE = re.compile(r"^[0-9A-Za-z]{6,40}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,20}$")


def clean_text(v, field, maxlen, label, required=False):
    s = "" if v is None else str(v)
    s = _CTRL.sub("", s)
    s = _WS.sub(" ", s).strip()
    if len(s) > maxlen:
        raise ValidationError("%s不能超过 %d 个字符" % (label, maxlen), field)
    if required and not s:
        raise ValidationError("请填写%s" % label, field)
    return s


def parse_amount(v):
    """金额一律走 Decimal，避免 0.1+0.2 那类浮点误差把分算错。"""
    s = "" if v is None else str(v)
    s = s.strip().replace(",", "").replace("，", "")
    for ch in ("￥", "¥", "$", " "):
        s = s.replace(ch, "")
    if not s:
        raise ValidationError("请填写金额", "amount")
    if len(s) > 20:
        raise ValidationError("金额格式不正确", "amount")
    try:
        d = Decimal(s)
    except InvalidOperation:
        raise ValidationError("金额格式不正确", "amount")
    if not d.is_finite() or d <= 0:
        raise ValidationError("金额必须大于 0", "amount")
    if d > Decimal("100000000"):
        raise ValidationError("金额超过上限，单张发票不能超过 1,000,000 元", "amount")
    try:
        d = d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ValidationError("金额格式不正确", "amount")
    cents = int(d * 100)
    if cents <= 0:
        raise ValidationError("金额必须大于 0", "amount")
    if cents > MAX_CENTS:
        raise ValidationError("金额超过上限，单张发票不能超过 1,000,000 元", "amount")
    return cents


def validate_application(p, require_email=False, require_taxno=False):
    """JSON 接口与表单共用的唯一一套校验。返回规范化后的字段。"""
    v = {}
    v["order_id"] = clean_text(p.get("order_id"), "order_id", 64, "订单号 / 充值单号", True)
    if not ORDER_RE.match(v["order_id"]):
        raise ValidationError("订单号只能包含字母、数字和 _ . : - 这几种符号", "order_id")
    v["buyer_name"] = clean_text(p.get("buyer_name"), "buyer_name", 100, "购买方名称", True)
    v["buyer_taxno"] = clean_text(p.get("buyer_taxno"), "buyer_taxno", 40, "纳税人识别号", require_taxno)
    if v["buyer_taxno"] and not TAXNO_RE.match(v["buyer_taxno"]):
        raise ValidationError("纳税人识别号应为 6–40 位字母或数字", "buyer_taxno")
    v["buyer_email"] = clean_text(p.get("buyer_email"), "buyer_email", 120, "邮箱", require_email)
    if v["buyer_email"] and not EMAIL_RE.match(v["buyer_email"]):
        raise ValidationError("邮箱格式不正确", "buyer_email")
    v["buyer_bank"] = clean_text(p.get("buyer_bank"), "buyer_bank", 200, "开户行及账号")
    v["remark"] = clean_text(p.get("remark"), "remark", 500, "备注")
    v["amount_cents"] = parse_amount(p.get("amount"))
    return v


# ---------------------------------------------------------------- 控制台发票（受登录态保护）

def bearer_token(headers):
    raw = (headers.get("Authorization") or "").strip()
    if not raw.lower().startswith("bearer "):
        raise ConsoleAuthError()
    token = raw[7:].strip()
    if not token or len(token) > 4096 or any(c in token for c in "\r\n"):
        raise ConsoleAuthError()
    return token


def newapi_json(token, path):
    """用当前用户的 access token 调 new-api，所有身份和金额都以这里返回的数据为准。"""
    if not NEWAPI_BASE:
        raise ConsoleAuthError("发票服务未配置 new-api 地址", 503)
    req = urllib.request.Request(
        NEWAPI_BASE + path,
        headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            body = r.read(1024 * 1024)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise ConsoleAuthError()
        raise ConsoleAuthError("暂时无法读取充值订单（%d）" % e.code, 502)
    except Exception:
        raise ConsoleAuthError("暂时无法连接计费服务", 502)
    try:
        obj = json.loads(body)
    except ValueError:
        raise ConsoleAuthError("计费服务返回格式异常", 502)
    if not isinstance(obj, dict) or obj.get("success") is not True:
        raise ConsoleAuthError("登录状态无效，请重新登录")
    return obj.get("data") or {}


def console_identity(token):
    user = console_user(token)
    items = _user_topups(token)
    return user, items


def console_user(token):
    """只读取当前登录用户；管理鉴权不需要拉取充值订单。"""
    user = newapi_json(token, "/api/user/self")
    try:
        uid = int(user.get("id") or 0)
    except (TypeError, ValueError):
        uid = 0
    if uid <= 0:
        raise ConsoleAuthError()
    return {
        "id": uid,
        "username": clean_text(user.get("username"), "username", 80, "用户名"),
        "display_name": clean_text(user.get("display_name"), "display_name", 100, "显示名称"),
        "role": int(user.get("role") or 1),
    }


def _user_topups(token):
    items, page_no = [], 1
    while page_no <= 5:
        data = newapi_json(
            token, "/api/user/topup/self?" + urllib.parse.urlencode(
                {"p": page_no, "page_size": 100}))
        batch = data.get("items") or []
        if not isinstance(batch, list):
            batch = []
        items.extend(batch)
        total = int(data.get("total") or 0)
        if not batch or len(items) >= total:
            break
        page_no += 1
    return items


def require_root(token):
    """所有发票归集、状态变更和导出操作的服务端唯一入口。"""
    user = console_user(token)
    if user["role"] != 100:
        raise ConsoleAuthError("仅超级管理员可处理发票归集", 403)
    return user


def _money_cents(v):
    try:
        d = Decimal(str(v if v is not None else "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return 0
    if not d.is_finite() or d <= 0 or d > Decimal("100000000"):
        return 0
    return int(d * 100)


def normalize_topups(items):
    out = []
    for item in items:
        if not isinstance(item, dict) or item.get("status") != "success":
            continue
        order_id = str(item.get("trade_no") or "").strip()
        if not order_id or len(order_id) > 255:
            continue
        cents = _money_cents(item.get("money"))
        if cents <= 0:
            continue
        try:
            complete_time = int(item.get("complete_time") or item.get("create_time") or 0)
        except (TypeError, ValueError):
            complete_time = 0
        out.append({
            "order_id": order_id,
            "amount_cents": cents,
            "payment_method": clean_text(item.get("payment_method"), "payment_method", 40, "支付方式"),
            "payment_provider": clean_text(item.get("payment_provider"), "payment_provider", 40, "支付渠道"),
            "complete_time": complete_time,
        })
    out.sort(key=lambda x: (-x["complete_time"], x["order_id"]))
    return out


def claimed_order_ids():
    """已经被任何一张发票占用的充值单号，跨用户全局防重复。"""
    with db() as c:
        rows = c.execute("SELECT order_id FROM invoice_orders").fetchall()
        legacy = c.execute(
            "SELECT order_id FROM invoice WHERE user_id<>0 AND order_id NOT LIKE 'MERGE-%'"
        ).fetchall()
    return {r["order_id"] for r in rows} | {r["order_id"] for r in legacy}


def profile_row(user_id):
    with db() as c:
        row = c.execute("SELECT * FROM invoice_profile WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return {"buyer_name": "", "buyer_taxno": "", "buyer_email": "", "buyer_bank": "", "remark": ""}
    return {k: row[k] for k in ("buyer_name", "buyer_taxno", "buyer_email", "buyer_bank", "remark")}


def validate_profile(p):
    v = {}
    v["buyer_name"] = clean_text(p.get("buyer_name"), "buyer_name", 100, "购买方名称", True)
    v["buyer_taxno"] = clean_text(p.get("buyer_taxno"), "buyer_taxno", 40, "纳税人识别号", True)
    if not TAXNO_RE.match(v["buyer_taxno"]):
        raise ValidationError("纳税人识别号应为 6–40 位字母或数字", "buyer_taxno")
    v["buyer_email"] = clean_text(p.get("buyer_email"), "buyer_email", 120, "收票邮箱", True)
    if not EMAIL_RE.match(v["buyer_email"]):
        raise ValidationError("收票邮箱格式不正确", "buyer_email")
    v["buyer_bank"] = clean_text(p.get("buyer_bank"), "buyer_bank", 200, "开户行及账号")
    v["remark"] = clean_text(p.get("remark"), "remark", 500, "备注")
    return v


def save_profile(user_id, values):
    now = int(time.time())
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute(
            "INSERT INTO invoice_profile(user_id,buyer_name,buyer_taxno,buyer_email,buyer_bank,remark,updated_at)"
            " VALUES(?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET"
            " buyer_name=excluded.buyer_name,buyer_taxno=excluded.buyer_taxno,"
            " buyer_email=excluded.buyer_email,buyer_bank=excluded.buyer_bank,"
            " remark=excluded.remark,updated_at=excluded.updated_at",
            (user_id, values["buyer_name"], values["buyer_taxno"], values["buyer_email"],
             values["buyer_bank"], values["remark"], now),
        )


def user_invoices(user_id):
    with db() as c:
        rows = c.execute(
            "SELECT i.invoice_no,i.order_id,i.buyer_name,i.amount_cents,i.status,i.created_at,"
            "i.billed_at,i.access_key,"
            "(SELECT COUNT(*) FROM invoice_orders io WHERE io.invoice_no=i.invoice_no) AS order_count "
            "FROM invoice i WHERE i.user_id=? ORDER BY i.id DESC LIMIT 200",
            (user_id,),
        ).fetchall()
    out = []
    for r in rows:
        key = urllib.parse.quote(r["access_key"] or "", safe="")
        out.append({
            "invoice_no": r["invoice_no"],
            "order_id": r["order_id"],
            "buyer_name": r["buyer_name"],
            "amount_cents": r["amount_cents"],
            "status": r["status"],
            "status_label": STATUS_LABEL.get(r["status"], r["status"]),
            "created_at": r["created_at"],
            "billed_at": r["billed_at"],
            "order_count": r["order_count"] or 1,
            "view_url": "%s/i/%s?k=%s" % (
                PREFIX, urllib.parse.quote(r["invoice_no"], safe=""), key),
        })
    return out


def console_context(token):
    user, raw_topups = console_identity(token)
    claimed = claimed_order_ids()
    orders = [x for x in normalize_topups(raw_topups) if x["order_id"] not in claimed]
    invoices = user_invoices(user["id"])
    pending = sum(x["amount_cents"] for x in invoices if x["status"] == "issued")
    billed = sum(x["amount_cents"] for x in invoices if x["status"] == "billed")
    available = sum(x["amount_cents"] for x in orders)
    return {
        "ok": True,
        "user": user,
        "profile": profile_row(user["id"]),
        "orders": orders,
        "invoices": invoices,
        "stats": {
            "pending_cents": pending,
            "billed_cents": billed,
            "available_cents": available,
        },
    }


def apply_console_invoice(token, payload):
    user, raw_topups = console_identity(token)
    profile = profile_row(user["id"])
    if not all(profile.get(k) for k in ("buyer_name", "buyer_taxno", "buyer_email")):
        raise ValidationError("请先补全开票信息", "profile")

    raw_ids = payload.get("order_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ValidationError("请选择要开票的订单", "order_ids")
    ids = []
    for value in raw_ids[:50]:
        oid = str(value or "").strip()
        if oid and oid not in ids:
            ids.append(oid)
    if not ids:
        raise ValidationError("请选择要开票的订单", "order_ids")

    available = {x["order_id"]: x for x in normalize_topups(raw_topups)}
    chosen = []
    for oid in ids:
        item = available.get(oid)
        if not item:
            raise ValidationError("订单不存在、未到账或不属于当前用户", "order_ids")
        chosen.append(item)
    amount_cents = sum(x["amount_cents"] for x in chosen)
    if amount_cents <= 0 or amount_cents > MAX_CENTS:
        raise ValidationError("开票金额超出允许范围", "order_ids")

    now = int(time.time())
    no, key = next_no(), secrets.token_urlsafe(24)
    order_id = ids[0] if len(ids) == 1 else "MERGE-" + no
    try:
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            placeholders = ",".join("?" for _ in ids)
            conflict = c.execute(
                "SELECT order_id FROM invoice_orders WHERE order_id IN (%s) LIMIT 1" % placeholders,
                ids,
            ).fetchone()
            if conflict:
                raise ValidationError("订单 %s 已经申请过发票" % conflict["order_id"], "order_ids")
            legacy = c.execute(
                "SELECT order_id FROM invoice WHERE order_id IN (%s) LIMIT 1" % placeholders,
                ids,
            ).fetchone()
            if legacy:
                raise ValidationError("订单 %s 已经申请过发票" % legacy["order_id"], "order_ids")
            c.execute(
                "INSERT INTO invoice(invoice_no,access_key,order_id,buyer_name,buyer_taxno,"
                "buyer_email,buyer_bank,remark,amount_cents,mode,status,source,created_at,updated_at,user_id)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,'issued','console',?,?,?)",
                (no, key, order_id, profile["buyer_name"], profile["buyer_taxno"],
                 profile["buyer_email"], profile["buyer_bank"], profile["remark"],
                 amount_cents, MODE, now, now, user["id"]),
            )
            c.executemany(
                "INSERT INTO invoice_orders(order_id,invoice_no,user_id,amount_cents,created_at)"
                " VALUES(?,?,?,?,?)",
                [(x["order_id"], no, user["id"], x["amount_cents"], now) for x in chosen],
            )
    except sqlite3.IntegrityError:
        raise ValidationError("所选订单已被其他申请占用，请刷新后重试", "order_ids")

    return {
        "ok": True,
        "invoice": {
            "invoice_no": no,
            "amount_cents": amount_cents,
            "order_count": len(ids),
            "created_at": now,
            "buyer_name": profile["buyer_name"],
            "view_url": "%s/i/%s?k=%s" % (
                PREFIX, urllib.parse.quote(no, safe=""), urllib.parse.quote(key, safe="")),
        },
    }


# ---------------------------------------------------------------- 限流

def _count(c, ip, since, created=None):
    sql = "SELECT COUNT(*) FROM apply_log WHERE ip=? AND ts>=?"
    args = [ip, since]
    if created is not None:
        sql += " AND created=?"
        args.append(1 if created else 0)
    return c.execute(sql, args).fetchone()[0]


def _retry_after(c, ip, since, now, created=1):
    row = c.execute(
        "SELECT MIN(ts) FROM apply_log WHERE ip=? AND ts>=? AND created=?", (ip, since, created)
    ).fetchone()
    oldest = (row and row[0]) or now
    return max(60, int(oldest) + RATE_WINDOW - now)


def record_attempt(ip):
    """每次公开表单提交都记一笔，防止有人拿表单刷 CPU。"""
    if not ip:
        return
    now = int(time.time())
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if _count(c, ip, now - RATE_WINDOW) >= ATTEMPT_LIMIT:
            raise RateLimited(_retry_after(c, ip, now - RATE_WINDOW, now, created=None))
        c.execute("INSERT INTO apply_log(ip,ts,created) VALUES(?,?,0)", (ip, now))
        c.execute("DELETE FROM apply_log WHERE ts < ?", (now - LOG_KEEP,))


# ---------------------------------------------------------------- 开票

def _same_identity(row, v):
    """公开表单重复提交时的身份比对（只比购买方身份，不比金额）。"""
    def norm(s):
        return (s or "").strip().casefold()
    if norm(row["buyer_name"]) != norm(v["buyer_name"]):
        return False
    if norm(row["buyer_taxno"]) != norm(v["buyer_taxno"]):
        return False
    if (row["buyer_email"] or "").strip() and norm(row["buyer_email"]) != norm(v["buyer_email"]):
        return False
    return True


def submit_application(p, source="api", ip="", enforce_limit=False, identity_check=False,
                       require_email=False, require_taxno=False):
    """创建或返回同一订单的既有发票。

    返回 dict：invoice_no / access_key(冲突时为空) / created / conflict
    """
    v = validate_application(p, require_email=require_email, require_taxno=require_taxno)
    now = int(time.time())

    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM invoice WHERE order_id=?", (v["order_id"],)).fetchone()
        if row:
            conflict = bool(identity_check and not _same_identity(row, v))
            return {"invoice_no": row["invoice_no"],
                    "access_key": "" if conflict else row["access_key"],
                    "created": False, "conflict": conflict}
        if enforce_limit and ip:
            if _count(c, ip, now - RATE_WINDOW, created=1) >= RATE_LIMIT:
                raise RateLimited(_retry_after(c, ip, now - RATE_WINDOW, now))
        no, key = next_no(), secrets.token_urlsafe(24)
        try:
            c.execute(
                "INSERT INTO invoice(invoice_no,access_key,order_id,buyer_name,buyer_taxno,"
                "buyer_email,buyer_bank,remark,amount_cents,mode,status,source,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,'issued',?,?,?)",
                (no, key, v["order_id"], v["buyer_name"], v["buyer_taxno"], v["buyer_email"],
                 v["buyer_bank"], v["remark"], v["amount_cents"], MODE, source, now, now),
            )
        except sqlite3.IntegrityError:
            # 并发下同一订单被另一线程抢先插进去了：回到幂等分支
            row = c.execute("SELECT * FROM invoice WHERE order_id=?", (v["order_id"],)).fetchone()
            if not row:
                raise
            return {"invoice_no": row["invoice_no"], "access_key": row["access_key"],
                    "created": False, "conflict": False}
        if ip:
            c.execute("INSERT INTO apply_log(ip,ts,created) VALUES(?,?,1)", (ip, now))
            c.execute("DELETE FROM apply_log WHERE ts < ?", (now - LOG_KEEP,))
    return {"invoice_no": no, "access_key": key, "created": True, "conflict": False}


def apply_invoice(p):
    """老接口的兼容包装：管理端 JSON 申请，不做身份比对、不占用户端限流额度。"""
    r = submit_application(p, source="api", enforce_limit=False, identity_check=False)
    return r["invoice_no"], r["access_key"], r["created"]


def invoice_row(no):
    with db() as c:
        return c.execute("SELECT * FROM invoice WHERE invoice_no=?", (no,)).fetchone()


def list_rows(limit=50, status=None):
    sql = ("SELECT invoice_no,order_id,buyer_name,buyer_taxno,amount_cents,status,"
           "created_at,updated_at,source FROM invoice")
    args = []
    if status in STATUS_LABEL:
        sql += " WHERE status=?"
        args.append(status)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with db() as c:
        return [dict(r) for r in c.execute(sql, args)]


def status_counts():
    with db() as c:
        return {r["status"]: r["n"] for r in
                c.execute("SELECT status, COUNT(*) AS n FROM invoice GROUP BY status")}


def set_status(no, new):
    """状态机（幂等）：重复设置同一状态返回原状态；非法迁移抛 ValueError。"""
    if new not in STATUS_LABEL:
        raise ValidationError("未知状态", "status")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT status FROM invoice WHERE invoice_no=?", (no,)).fetchone()
        if not row:
            return None
        cur = row["status"] or "issued"
        if new not in ALLOWED_TRANSITIONS.get(cur, {cur}):
            raise ValidationError("不允许的状态变更：%s → %s" % (
                STATUS_LABEL.get(cur, cur), STATUS_LABEL.get(new, new)), "status")
        if cur == new:
            return cur
        now = int(time.time())
        if new == "billed":
            c.execute("UPDATE invoice SET status=?,updated_at=?,billed_at=? WHERE invoice_no=?",
                      (new, now, now, no))
        else:
            c.execute("UPDATE invoice SET status=?,updated_at=? WHERE invoice_no=?", (new, now, no))
    return new


def admin_rows(status, page, per):
    where, args = "", []
    if status in STATUS_LABEL:
        where, args = " WHERE status=?", [status]
    with db() as c:
        total = c.execute("SELECT COUNT(*) FROM invoice" + where, args).fetchone()[0]
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM invoice" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            args + [per, (page - 1) * per])]
    return total, rows


def admin_records(status, page, per, search=""):
    """分页归集列表。搜索只做参数化 LIKE，管理数据也仅 root 可读。"""
    clauses, args = [], []
    if status in STATUS_LABEL:
        clauses.append("status=?")
        args.append(status)
    search = clean_text(search, "q", 80, "搜索词")
    if search:
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = "%" + escaped + "%"
        clauses.append(
            "(invoice_no LIKE ? ESCAPE '\\' OR order_id LIKE ? ESCAPE '\\' "
            "OR buyer_name LIKE ? ESCAPE '\\' OR buyer_taxno LIKE ? ESCAPE '\\')"
        )
        args.extend([like, like, like, like])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    page = max(1, int(page))
    per = min(100, max(1, int(per)))
    with db() as c:
        total = c.execute("SELECT COUNT(*) FROM invoice" + where, args).fetchone()[0]
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM invoice" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            args + [per, (page - 1) * per])]
    return total, rows


def admin_context(token, status_filter="all", page_no=1, per=50, search=""):
    user = require_root(token)
    total, rows = admin_records(
        status_filter if status_filter in STATUS_LABEL else None,
        page_no, per, search)
    counts = status_counts()
    order_counts = {}
    if rows:
        with db() as c:
            nos = [r["invoice_no"] for r in rows]
            for x in c.execute("SELECT invoice_no, COUNT(*) AS n FROM invoice_orders WHERE invoice_no IN (%s)"
                               " GROUP BY invoice_no" % ",".join("?" for _ in nos), nos):
                order_counts[x["invoice_no"]] = x["n"]
    items = []
    for r in rows:
        key = urllib.parse.quote(r["access_key"] or "", safe="")
        items.append({
            "invoice_no": r["invoice_no"],
            "order_id": r["order_id"],
            "buyer_name": r["buyer_name"],
            "buyer_taxno": r["buyer_taxno"],
            "buyer_email": r["buyer_email"],
            "buyer_bank": r.get("buyer_bank") or "",
            "remark": r.get("remark") or "",
            "user_id": r.get("user_id") or 0,
            "order_count": order_counts.get(r["invoice_no"], 1),
            "amount_cents": r["amount_cents"],
            "status": r["status"],
            "status_label": STATUS_LABEL.get(r["status"], r["status"]),
            "created_at": r["created_at"],
            "billed_at": r["billed_at"],
            "view_url": "%s/i/%s?k=%s" % (
                PREFIX, urllib.parse.quote(r["invoice_no"], safe=""), key),
        })
    return {
        "ok": True,
        "user": user,
        "items": items,
        "counts": {
            "issued": counts.get("issued", 0),
            "billed": counts.get("billed", 0),
            "void": counts.get("void", 0),
            "all": sum(counts.values()),
        },
        "page": max(1, int(page_no)),
        "per": min(100, max(1, int(per))),
        "total": total,
    }


def month_bounds(month):
    """"YYYY-MM" → [start, end) 时间戳（按容器 TZ，compose 里是 Asia/Shanghai）。"""
    m = re.fullmatch(r"(\d{4})-(\d{2})", month or "")
    if not m:
        raise ValidationError("month 参数应为 YYYY-MM", "month")
    y, mo = int(m.group(1)), int(m.group(2))
    if not (2000 <= y <= 2100 and 1 <= mo <= 12):
        raise ValidationError("month 参数超出范围", "month")
    y2, mo2 = (y + 1, 1) if mo == 12 else (y, mo + 1)
    start = int(time.mktime((y, mo, 1, 0, 0, 0, 0, 0, -1)))
    end = int(time.mktime((y2, mo2, 1, 0, 0, 0, 0, 0, -1)))
    return start, end


def export_rows(month):
    if month == "all":
        sql, args = "SELECT * FROM invoice ORDER BY id", []
    else:
        start, end = month_bounds(month)
        sql, args = "SELECT * FROM invoice WHERE created_at>=? AND created_at<? ORDER BY id", [start, end]
    with db() as c:
        return [dict(r) for r in c.execute(sql, args)]


def csv_cell(v):
    """Excel 公式注入：以 = + - @ 或制表/回车开头的单元格前面垫一个单引号。"""
    s = "" if v is None else str(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        s = "'" + s
    return s


def build_csv(rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow(["发票号码", "订单号", "购买方名称", "纳税人识别号", "邮箱", "开户行及地址电话",
                "金额(元)", "状态", "申请时间", "开具时间", "备注"])
    for r in rows:
        w.writerow([
            csv_cell(r["invoice_no"]), csv_cell(r["order_id"]), csv_cell(r["buyer_name"]),
            csv_cell(r["buyer_taxno"]), csv_cell(r["buyer_email"]), csv_cell(r["buyer_bank"]),
            csv_cell(money(r["amount_cents"])),
            csv_cell(STATUS_LABEL.get(r["status"], r["status"])),
            csv_cell(fmt_ts(r["created_at"])),
            csv_cell(fmt_ts(r["billed_at"])),
            csv_cell(r["remark"]),
        ])
    return "\ufeff" + buf.getvalue()

# ---------------------------------------------------------------- 票面（保持原样）

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>电子发票 {no}</title>
<style>
  :root {{ --ink:#14120F; --line:#DCD9D0; --muted:#8C877C; }}
  * {{ box-sizing:border-box }}
  body {{ margin:0; padding:32px 16px; background:#F1F1EC; color:var(--ink);
         font:14px/1.7 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif; }}
  .sheet {{ width:min(820px,100%); margin:0 auto; background:#fff; padding:48px 56px;
            border:1px solid var(--line); }}
  h1 {{ font-size:22px; letter-spacing:.18em; text-align:center; margin:0 0 6px;
        font-weight:600; }}
  .sub {{ text-align:center; color:var(--muted); font-size:12px; letter-spacing:.08em;
          margin-bottom:28px; }}
  table {{ width:100%; border-collapse:collapse; }}
  td,th {{ border:1px solid var(--line); padding:9px 12px; text-align:left; font-size:13px;
           vertical-align:top; }}
  th {{ background:#FAFAF7; font-weight:500; width:110px; color:#4A4740; }}
  .num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  .total {{ font-size:15px; font-weight:600; }}
  .foot {{ margin-top:26px; display:flex; justify-content:space-between; gap:24px;
           font-size:12px; color:var(--muted); }}
  .seal {{ border:1px solid #A8332A; color:#A8332A; padding:6px 10px; font-size:11px;
           letter-spacing:.1em; }}
  .bar {{ width:min(820px,100%); margin:0 auto 16px; display:flex; justify-content:flex-end; }}
  button {{ font:inherit; padding:8px 18px; border:1px solid var(--ink); background:var(--ink);
            color:#fff; border-radius:2px; cursor:pointer; }}
  @media print {{ body {{ background:#fff; padding:0 }} .bar {{ display:none }}
                  .sheet {{ border:0; padding:0 }} }}
</style></head>
<body>
<div class="bar"><button onclick="window.print()">打印 / 另存为 PDF</button></div>
<div class="sheet">
  <h1>电子发票（普通发票）</h1>
  <div class="sub">{mode_note}　发票号码 {no}　开票日期 {date}</div>
  <table>
    <tr><th>购买方</th><td>{buyer}</td></tr>
    <tr><th>纳税人识别号</th><td>{taxno}</td></tr>
    <tr><th>销售方</th><td>{seller}　税号 {stax}</td></tr>
    <tr><th>项目名称</th><td>{item}</td></tr>
    <tr><th>金额</th><td class="num">{net}</td></tr>
    <tr><th>税率</th><td class="num">{rate}</td></tr>
    <tr><th>税额</th><td class="num">{tax}</td></tr>
    <tr><th>价税合计</th><td class="num total">￥{total}</td></tr>
    <tr><th>订单号</th><td>{order}</td></tr>
  </table>
  <div class="foot">
    <div>{seller}<br>{addr}<br>{bank}</div>
    <div class="seal">演示票据 · 不可报销</div>
  </div>
</div>
</body></html>"""


def render(row):
    total = row["amount_cents"]
    rate = row["tax_rate"]
    net = int(round(total / (1 + rate)))
    tax = total - net
    return PAGE.format(
        no=html.escape(row["invoice_no"]),
        date=time.strftime("%Y-%m-%d", time.localtime(row["created_at"])),
        buyer=html.escape(row["buyer_name"]),
        taxno=html.escape(row["buyer_taxno"] or "—"),
        seller=html.escape(SELLER_NAME),
        stax=html.escape(SELLER_TAXNO),
        item=html.escape(row["item_name"]),
        net=money(net), rate="%.0f%%" % (rate * 100), tax=money(tax), total=money(total),
        order=html.escape(row["order_id"]),
        addr=html.escape(SELLER_ADDR), bank=html.escape(SELLER_BANK),
        mode_note="演示票样" if MODE == "demo" else "电子发票",
    )


# ---------------------------------------------------------------- 页面骨架

CSS = """
  :root { --ink:#14120F; --line:#DCD9D0; --muted:#8C877C; --paper:#fff;
          --bg:#F1F1EC; --red:#A8332A; --green:#2F6B4F; }
  * { box-sizing:border-box }
  body { margin:0; padding:32px 16px 64px; background:var(--bg); color:var(--ink);
         font:14px/1.7 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif; }
  .wrap { width:min(720px,100%); margin:0 auto }
  .wide { width:min(1180px,100%) }
  .sheet { background:var(--paper); border:1px solid var(--line); padding:40px 44px }
  h1 { font-size:20px; letter-spacing:.14em; font-weight:600; margin:0 0 6px }
  .sub { color:var(--muted); font-size:12px; letter-spacing:.05em; margin:0 0 28px }
  .field { margin:0 0 18px }
  label { display:block; font-size:12px; letter-spacing:.06em; color:#4A4740; margin-bottom:6px }
  .req { color:var(--red) } .opt { color:var(--muted); font-size:11px }
  input[type=text], input[type=email], input[type=month], textarea {
    width:100%; font:inherit; padding:10px 12px; border:1px solid var(--line);
    background:#fff; color:var(--ink); border-radius:0; }
  input:focus, textarea:focus { outline:none; border-color:var(--ink) }
  textarea { min-height:80px; resize:vertical }
  .hint { font-size:12px; color:var(--muted); margin:6px 0 0 }
  .btn { font:inherit; padding:11px 26px; border:1px solid var(--ink); background:var(--ink);
         color:#fff; border-radius:0; cursor:pointer; letter-spacing:.08em; }
  .btn:hover { background:#000 }
  .btn.ghost { background:#fff; color:var(--ink) }
  .btn.ghost:hover { background:#FAFAF7 }
  .btn.sm { padding:5px 12px; font-size:12px; letter-spacing:0 }
  .btn.danger { border-color:var(--red); color:var(--red); background:#fff }
  .btn.danger:hover { background:#FBF2F1 }
  a { color:var(--ink) }
  .alert { border:1px solid var(--red); background:#FBF2F1; color:var(--red);
           padding:12px 16px; margin:0 0 22px; font-size:13px }
  .okbox { border:1px solid var(--green); background:#F2F7F4; padding:18px 20px; margin:0 0 24px }
  .okbox b { color:var(--green); letter-spacing:.08em }
  dl { margin:0 0 22px; border-top:1px solid var(--line) }
  dl div { display:flex; gap:16px; padding:9px 0; border-bottom:1px solid var(--line); font-size:13px }
  dt { width:110px; color:var(--muted); margin:0; flex:none }
  dd { margin:0; word-break:break-all }
  .linkbox { display:flex; gap:8px; margin:0 0 10px; flex-wrap:wrap }
  .linkbox input { flex:1 1 220px; min-width:0; font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace }
  .linkbox .btn { flex:0 0 auto }
  .warn { font-size:12px; color:var(--red); margin:0 0 24px }
  .foot { margin-top:28px; font-size:12px; color:var(--muted) }
  .topbar { display:flex; align-items:flex-end; justify-content:space-between; gap:16px;
            flex-wrap:wrap; margin-bottom:8px }
  .stats { font-size:13px; color:#4A4740; margin:0 0 18px }
  .stats b { font-variant-numeric:tabular-nums }
  .tabs { display:flex; gap:8px; flex-wrap:wrap; margin:0 0 16px }
  .tabs a { padding:5px 14px; border:1px solid var(--line); background:#fff;
            text-decoration:none; font-size:12px }
  .tabs a.on { border-color:var(--ink); background:var(--ink); color:#fff }
  .scroll { overflow-x:auto; -webkit-overflow-scrolling:touch }
  table.grid { width:100%; border-collapse:collapse; background:#fff; min-width:900px }
  table.grid th, table.grid td { border-bottom:1px solid var(--line); padding:10px 12px;
                                 text-align:left; font-size:13px; vertical-align:middle }
  table.grid th { background:#FAFAF7; font-weight:500; color:#4A4740; font-size:12px;
                  letter-spacing:.05em; white-space:nowrap }
  table.grid td.n { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap }
  .mono { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px }
  .tag { font-size:11px; padding:2px 8px; border:1px solid var(--line); white-space:nowrap }
  .tag.issued { border-color:#B08A2E; color:#8A6A1E }
  .tag.billed { border-color:var(--green); color:var(--green) }
  .tag.void { border-color:var(--muted); color:var(--muted) }
  .rowform { display:flex; gap:6px; flex-wrap:wrap }
  .pager { display:flex; gap:12px; align-items:center; margin-top:18px; font-size:13px }
  .empty { padding:34px 12px; text-align:center; color:var(--muted); font-size:13px }
  @media (max-width:640px) {
    .sheet { padding:26px 20px } body { padding:16px 12px 48px }
  }
"""

HEAD_TMPL = string.Template("""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>${title}</title>
<style>${css}</style>
</head><body>
""")

FOOT = "</body></html>"


def page(title, body, wide=False):
    head = HEAD_TMPL.safe_substitute(title=esc(title), css=CSS)
    return head + ('<div class="wrap wide">' if wide else '<div class="wrap">') + body + "</div>" + FOOT


# ---------------------------------------------------------------- 用户端表单

APPLY_TMPL = string.Template("""<div class="sheet">
  <h1>电子发票申请</h1>
  <p class="sub">${seller}　提交后立即生成电子发票凭证，浏览器可打印或另存为 PDF</p>
  ${error}
  <form method="post" action="${action}">
    ${fields}
    <button class="btn" type="submit">提交申请</button>
  </form>
  <p class="foot">同一订单号只会开具一张发票，重复提交会返回同一张。<br>
  本页只需要订单号即可申请，无需登录；一个 IP 每小时最多申请 ${limit} 次。</p>
</div>""")


def _field(name, label, value="", required=False, maxlength=64, placeholder="",
           hint="", typ="text", inputmode="", extra=""):
    mark = '<span class="req">*</span>' if required else '<span class="opt">选填</span>'
    attrs = 'maxlength="%d"' % maxlength
    if placeholder:
        attrs += ' placeholder="%s"' % esc(placeholder)
    if inputmode:
        attrs += ' inputmode="%s"' % inputmode
    if extra:
        attrs += " " + extra
    if required:
        attrs += " required"
    out = ('<div class="field"><label for="f-%s">%s %s</label>'
           '<input id="f-%s" name="%s" type="%s" value="%s" %s autocomplete="off">'
           % (name, esc(label), mark, name, name, typ, esc(value), attrs))
    if hint:
        out += '<p class="hint">%s</p>' % esc(hint)
    return out + "</div>"


def render_apply_form(values=None, error="", status=200):
    v = values or {}
    fields = "".join([
        _field("order_id", "订单号 / 充值单号", v.get("order_id", ""), True, 64,
               "例如 20261021000123",
               "在控制台「充值记录」里可以查到。同一订单号只开一张发票。"),
        _field("buyer_name", "购买方名称", v.get("buyer_name", ""), True, 100,
               "营业执照上的企业全称"),
        _field("buyer_taxno", "纳税人识别号", v.get("buyer_taxno", ""), True, 40,
               "18 位统一社会信用代码", inputmode=""),
        _field("buyer_email", "邮箱", v.get("buyer_email", ""), True, 120,
               "invoice@example.com", "用于接收发票（演示环境不实际发信）", typ="email"),
        _field("amount", "开票金额（元）", v.get("amount", ""), True, 20, "例如 1280.00",
               "以实际到账金额为准，单张上限 1,000,000 元", inputmode="decimal"),
        _field("buyer_bank", "开户行及地址电话", v.get("buyer_bank", ""), False, 200,
               "选填，填写在发票备注栏"),
    ])
    remark = ('<div class="field"><label for="f-remark">备注 <span class="opt">选填</span></label>'
              '<textarea id="f-remark" name="remark" maxlength="500" '
              'placeholder="其他需要说明的信息">%s</textarea></div>' % esc(v.get("remark", "")))
    err = '<div class="alert">%s</div>' % esc(error) if error else ""
    body = APPLY_TMPL.safe_substitute(
        seller=esc(SELLER_NAME), action=esc(PREFIX + "/apply-form"), fields=fields + remark,
        error=err, limit=str(RATE_LIMIT))
    return status, page("电子发票申请", body)


RESULT_TMPL = string.Template("""<div class="sheet" data-invoice-no="${no}" data-invoice-buyer="${buyer}" data-invoice-amount="${amount}" data-invoice-url="${view}">
  <div class="okbox"><b>申请已提交</b><br>
    发票凭证已经生成，状态为「已申请」，财务开具后会更新为「已开具」。</div>
  <dl>
    <div><dt>发票号码</dt><dd class="mono">${no}</dd></div>
    <div><dt>购买方</dt><dd>${buyer}</dd></div>
    <div><dt>价税合计</dt><dd>￥${amount}</dd></div>
    <div><dt>申请时间</dt><dd>${date}</dd></div>
  </dl>
  <p class="sub" style="margin-bottom:10px">这张发票的可访问链接（含访问密钥）：</p>
  <div class="linkbox">
    <input id="link" type="text" readonly value="${url}">
    <button class="btn ghost sm" type="button" id="copy">复制链接</button>
  </div>
  <p class="warn">请立即保存此链接（截图或加入收藏）。链接是查看这张发票的唯一凭据，丢失后只能凭订单号联系客服人工找回。</p>
  <a class="btn ghost" href="${view}">查看发票</a>
  <p class="foot">可以关闭本页。重复提交同一订单号会返回到同一张发票。</p>
</div>
<script>
(function () {
  var sheet = document.querySelector('[data-invoice-no]');
  if (sheet) {
    try {
      var key = 'relay:invoices:v1';
      var item = {
        no: sheet.getAttribute('data-invoice-no'),
        buyer: sheet.getAttribute('data-invoice-buyer'),
        amount: sheet.getAttribute('data-invoice-amount'),
        url: sheet.getAttribute('data-invoice-url'),
        t: Date.now()
      };
      var items = JSON.parse(localStorage.getItem(key) || '[]');
      if (!Array.isArray(items)) items = [];
      items = [item].concat(items.filter(function (x) { return x && x.no !== item.no; })).slice(0, 50);
      localStorage.setItem(key, JSON.stringify(items));
    } catch (e) {}
  }
  var btn = document.getElementById('copy');
  if (!btn) return;
  btn.addEventListener('click', function () {
    var input = document.getElementById('link');
    input.select();
    var done = false;
    try { done = document.execCommand('copy'); } catch (e) { done = false; }
    if (!done && navigator.clipboard) {
      navigator.clipboard.writeText(input.value).then(function () {
        btn.textContent = '已复制';
      }, function () { btn.textContent = '请手动复制'; });
      return;
    }
    btn.textContent = done ? '已复制' : '请手动复制';
  });
})();
</script>""")


def render_result(row, key):
    q = urllib.parse.quote(key, safe="")
    view = "%s/i/%s?k=%s" % (PREFIX, urllib.parse.quote(row["invoice_no"], safe=""), q)
    body = RESULT_TMPL.safe_substitute(
        no=esc(row["invoice_no"]), buyer=esc(row["buyer_name"]),
        amount=money(row["amount_cents"]), date=fmt_ts(row["created_at"]),
        url=esc(view), view=esc(view))
    return 200, page("申请已提交", body)


def message_page(title, msg, status=200, extra=""):
    body = ('<div class="sheet"><h1>%s</h1><p class="sub">%s</p>%s'
            '<p class="foot"><a href="%s/apply">返回开票申请</a></p></div>'
            % (esc(title), esc(msg), extra, esc(PREFIX)))
    return status, page(title, body)


# ---------------------------------------------------------------- HTTP

def _is_private(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private or a.is_loopback or a.is_link_local


class H(BaseHTTPRequestHandler):
    server_version = "invoice"
    sys_version = ""

    def log_message(self, fmt, *args):  # 不把请求参数写进日志
        return

    # ---------- 基础响应 ----------
    def send(self, status, body, ctype="text/html; charset=utf-8", headers=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def json(self, status, obj, headers=None):
        self.send(status, json.dumps(obj, ensure_ascii=False),
                  "application/json; charset=utf-8", headers)

    def redirect(self, location, headers=None):
        h = {"Location": location}
        h.update(headers or {})
        self.send(303, "", "text/plain; charset=utf-8", h)

    # ---------- 请求上下文 ----------
    def read_body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n < 0 or n > MAX_BODY:
            self.close_connection = True
            return None
        return self.rfile.read(n) if n else b""

    def form(self, raw):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in ("application/x-www-form-urlencoded", ""):
            raise ValidationError("只接受普通表单提交（application/x-www-form-urlencoded）")
        txt = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else (raw or "")
        return {k: v[0] for k, v in urllib.parse.parse_qs(txt, keep_blank_values=True).items()}

    def client_ip(self):
        peer = self.client_address[0]
        if _is_private(peer):
            # 只在可信来源（容器内网 / 回环）才采信反代给的客户端地址，防伪造 X-Real-IP 绕限流
            xri = (self.headers.get("X-Real-IP") or "").strip()
            if xri:
                try:
                    ipaddress.ip_address(xri)
                    return xri
                except ValueError:
                    pass
        return peer

    # ---------- 路由 ----------
    def do_GET(self):
        try:
            self.route_get()
        except ConsoleAuthError as e:
            self.json(e.status, {"ok": False, "error": str(e)})
        except RateLimited as e:
            self.json(429, {"error": "too many requests"},
                      {"Retry-After": str(e.retry_after)})
        except ValidationError as e:
            self.json(400, {"error": str(e)})
        except Exception:
            self.json(500, {"error": "internal"})

    def do_POST(self):
        raw = self.read_body()
        if raw is None:                       # 请求体过大或不合理：不读、不复用连接
            return self.json(413, {"error": "too large"})
        try:
            self.route_post(raw)
        except ConsoleAuthError as e:
            self.json(e.status, {"ok": False, "error": str(e)})
        except RateLimited as e:
            retry = str(e.retry_after)
            status, body = message_page(
                "提交太频繁", "同一 IP 每小时最多申请 %d 次，请 %s 秒后再试。" % (RATE_LIMIT, retry),
                429, '<div class="alert">如需加急，请联系客服人工处理。</div>')
            self.send(status, body, headers={"Retry-After": retry})
        except ValidationError as e:
            self.json(400, {"error": str(e)})
        except Exception:
            self.json(500, {"error": "internal"})

    def do_HEAD(self):
        return self.do_GET()

    def route_get(self):
        u = urllib.parse.urlsplit(self.path)
        path = route_path(u.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}

        if path == "/health":
            counts = status_counts()
            return self.json(200, {"ok": True, "mode": MODE,
                                   "pending_count": counts.get("issued", 0),
                                   "billed_count": counts.get("billed", 0),
                                   "void_count": counts.get("void", 0),
                                   "total_count": sum(counts.values())})

        if path == "/console/api/context":
            token = bearer_token(self.headers)
            return self.json(200, console_context(token))

        if path == "/console/api/admin/context":
            token = bearer_token(self.headers)
            try:
                page_no = max(1, int(q.get("page") or 1))
            except ValueError:
                page_no = 1
            try:
                per = min(100, max(1, int(q.get("per") or 50)))
            except ValueError:
                per = 50
            status_filter = q.get("status") if q.get("status") in STATUS_LABEL else "all"
            return self.json(200, admin_context(
                token, status_filter, page_no, per, q.get("q") or ""))

        if path == "/console/api/admin/export.csv":
            token = bearer_token(self.headers)
            require_root(token)
            month = q.get("month") or time.strftime("%Y-%m")
            try:
                data = build_csv(export_rows(month))
            except ValidationError as e:
                return self.json(400, {"ok": False, "error": str(e)})
            name = "invoice-%s.csv" % (time.strftime("%Y%m%d") if month == "all" else month)
            return self.send(200, data, "text/csv; charset=utf-8",
                             {"Content-Disposition": 'attachment; filename="%s"' % name})

        # 旧的独立页面（匿名申请表、口令管理页、独立控制台页）一律回到控制台里的「开发票」：
        # 申请必须登录并从本人已到账订单发起；归集/改状态/导出只对超级管理员开放（接口里 require_root）。
        if path in ("/admin", "/admin/"):
            return self.redirect("/dashboard/overview#invoices")
        if path in ("/", "/apply", "/console", "/console/"):
            return self.redirect(CONSOLE_URL)

        if path.startswith("/i/"):
            return self.show_invoice(path[3:], q)

        if path.startswith("/r/"):
            no = path[3:]
            key = q.get("k") or ""
            row = invoice_row(no)
            if not row or not key or not secrets.compare_digest(key, row["access_key"] or ""):
                return self.send(404, message_page(
                    "发票不存在或链接已失效", "请检查链接是否完整（包括 ?k= 后面的访问密钥）。", 404)[1])
            status, body = render_result(row, key)
            return self.send(status, body)

        if path == "/list":
            require_root(bearer_token(self.headers))
            try:
                limit = min(max(1, int(q.get("limit") or 50)), 500)
            except ValueError:
                limit = 50
            return self.json(200, {"items": list_rows(limit, q.get("status"))})

        return self.json(404, {"error": "not found"})

    def show_invoice(self, no, q):
        row = invoice_row(no)
        given = q.get("k") or ""
        # 号码与访问密钥都校验；任一不匹配一律 404，避免"存在与否"被枚举出来
        if not row or not given or not secrets.compare_digest(given, row["access_key"] or ""):
            status, body = message_page("发票不存在或链接已失效",
                                        "请检查链接是否完整（包括 ?k= 后面的访问密钥）。", 404)
            return self.send(status, body)
        return self.send(200, render(row))

    # ---------- 写 ----------
    def route_post(self, raw):
        u = urllib.parse.urlsplit(self.path)
        path = route_path(u.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}

        if path == "/console/api/profile":
            token = bearer_token(self.headers)
            if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
                return self.json(415, {"ok": False, "error": "需要 JSON 请求"})
            try:
                p = json.loads(raw or b"{}")
                if not isinstance(p, dict):
                    raise ValueError("body must be an object")
                values = validate_profile(p)
            except ValueError as e:
                return self.json(400, {"ok": False, "error": str(e)})
            user, _ = console_identity(token)
            save_profile(user["id"], values)
            return self.json(200, {"ok": True, "profile": values})

        if path == "/console/api/apply":
            token = bearer_token(self.headers)
            if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
                return self.json(415, {"ok": False, "error": "需要 JSON 请求"})
            try:
                p = json.loads(raw or b"{}")
                if not isinstance(p, dict):
                    raise ValueError("body must be an object")
                return self.json(200, apply_console_invoice(token, p))
            except ValidationError as e:
                return self.json(400, {"ok": False, "error": str(e), "field": e.field})
            except ValueError as e:
                return self.json(400, {"ok": False, "error": str(e)})

        if path == "/console/api/admin/status":
            token = bearer_token(self.headers)
            require_root(token)
            if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
                return self.json(415, {"ok": False, "error": "需要 JSON 请求"})
            try:
                p = json.loads(raw or b"{}")
                if not isinstance(p, dict):
                    raise ValueError("body must be an object")
                no = clean_text(p.get("invoice_no"), "invoice_no", 80, "发票号", True)
                new = (p.get("status") or "").strip()
                got = set_status(no, new)
            except ValidationError as e:
                return self.json(400, {"ok": False, "error": str(e), "field": e.field})
            except ValueError as e:
                return self.json(400, {"ok": False, "error": str(e)})
            if got is None:
                return self.json(404, {"ok": False, "error": "发票不存在"})
            return self.json(200, {"ok": True, "invoice_no": no, "status": got,
                                   "status_label": STATUS_LABEL.get(got, got)})

        if path == "/apply-form":
            # 匿名表单已停用：不能核验订单归属与金额。申请只走控制台（登录 + 本人已到账订单）
            return self.redirect(CONSOLE_URL)

        if path == "/apply":
            require_root(bearer_token(self.headers))
            try:
                p = json.loads(raw or b"{}")
                if not isinstance(p, dict):
                    raise ValueError("body must be an object")
                no, key, created = apply_invoice(p)
            except ValidationError as e:
                return self.json(400, {"error": str(e)})
            except ValueError as e:
                return self.json(400, {"error": str(e)})
            row = invoice_row(no)
            return self.json(200, {"invoice_no": no, "created": created,
                                   "status": row["status"] if row else "issued",
                                   "url": "%s/i/%s?k=%s" % (PREFIX, urllib.parse.quote(no, safe=""),
                                                            urllib.parse.quote(key, safe="")),
                                   "mode": MODE})

        return self.json(404, {"error": "not found"})

def main():
    init_db()
    port = int(os.environ.get("INVOICE_PORT", "8091"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    srv.daemon_threads = True
    print("invoice service on :%d mode=%s prefix=%s" % (port, MODE, PREFIX or "(none)"), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
