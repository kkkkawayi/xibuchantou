"""staff · 员工运营台（财务 / 客服分权）。

设计要点
--------
1. **不碰主库写权限**。所有业务数据经 `staff_ro` 只读账号取，用 `psql` 子进程查询：
   容器是 python:3.12-alpine、不许 pip，标准库里没有 PG 驱动。SQL 一律走 psql 的
   `-v name=value` + `:'name'` 变量替换（由 libpq 负责加引号转义），**从不拼接字符串**；
   SQL 从 stdin (`-f -`) 喂进去，变量替换才生效（`-c` 模式下 psql 不替换变量）。
   结果统一用 `json_agg` 取回，避免分隔符歧义与 NULL/空串混淆。

2. **自己的状态放 SQLite**：员工账号、会话、登录失败计数、工单、审计。
   写操作永远只写这个库，主库连写权限都没有（`default_transaction_read_only=on`）。

3. **越权靠角色白名单**，不靠页面隐藏：每个 handler 显式声明允许的角色，
   role=admin 必须显式列出；财务/客服互不可见对方的页与数据。

4. 安全头、HTML 转义、CSRF、登录锁定、强密码策略见各函数。
"""
from __future__ import annotations

import contextlib
import copy
import csv
import getpass
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import templates as T

# ---------------------------------------------------------------- 配置

SITE_NAME = os.environ.get("SITE_NAME", "聚合中转站")
DSN = os.environ.get("STAFF_DB_DSN", "")
DB_PATH = os.environ.get("STAFF_DB_PATH", "/data/staff.db")
ADMIN_TOKEN = os.environ.get("STAFF_ADMIN_TOKEN", "")
PORT = int(os.environ.get("STAFF_PORT", "8092"))
SESSION_TTL = 30 * 60          # 30 分钟不活动过期
LOCK_SECONDS = 15 * 60         # 锁定 15 分钟
LOCK_USER_FAILS = 5            # 同一账号连续失败阈值
LOCK_IP_FAILS = 10             # 同一 IP 连续失败阈值
PG_TIMEOUT = 10                # psql 子进程超时（秒）

try:
    QUOTA_PER_UNIT = float(os.environ.get("QUOTA_PER_UNIT") or 500000)
except ValueError:
    QUOTA_PER_UNIT = 500000.0
if QUOTA_PER_UNIT <= 0:
    QUOTA_PER_UNIT = 500000.0

# 品牌配置：容器 read_only，仓库里的 brands/ 不可写；覆盖文件只能落在 /data 卷。
# 目录与 STAFF_DB_PATH 同卷（默认 /data/staff.db → /data/brand/<slug>.json），
# nginx 优先返回这份覆盖（接线在 nginx，不在本程序里）。
DB_DIR = os.path.dirname(DB_PATH) or "/data"
BRAND_DIR = os.path.join(DB_DIR, "brand")
# BRAND_SEED_JSON：出厂品牌元数据。可以是 JSON 文本，也可以是一个文件路径
# （部署时把仓库里的 brands/<slug>/brand.json 只读挂进容器再指过来）。读不到就用内置默认。
BRAND_SEED_JSON = (os.environ.get("BRAND_SEED_JSON") or "").strip()
BRAND_SLUG_ENV = (os.environ.get("BRAND_SLUG") or "").strip()
# 营销站地址，用于「预览」链接：<MARKETING_URL>/brands/<slug>/
MARKETING_URL = (os.environ.get("MARKETING_URL") or "http://127.0.0.1:8088").rstrip("/")

BRAND_SLIDES_MIN, BRAND_SLIDES_MAX = 3, 6
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

# 佣金提现台账
WD_STATUS = {"pending": "待处理", "approved": "已通过", "paid": "已打款", "rejected": "已拒绝"}
WD_METHOD = {"bank": "银行卡", "alipay": "支付宝", "wechat": "微信"}
WD_TERMINAL = {"paid", "rejected"}
# 只允许这三条边；其余（含回退、终态再改）一律拒绝
WD_ALLOWED = {("pending", "approved"), ("pending", "rejected"), ("approved", "paid")}
WD_MAX_CENTS = 100_000_000     # 单笔上限 100 万元，防手抖多打几个 0

CN = timezone(timedelta(hours=8))   # 中国无夏令时，固定 +08:00，不依赖 tzdata
ROLE_LABEL = T.ROLE_LABEL
TICKET_STATUS = {"open": "待处理", "answered": "已回复", "closed": "已关闭"}
USER_STATUS = {1: "启用", 2: "禁用", 3: "已删除"}


def log(msg, *a):
    print("[staff] " + (msg % a if a else msg), flush=True)


# ---------------------------------------------------------------- SQLite（自有数据）

SCHEMA = """
CREATE TABLE IF NOT EXISTS staff(
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  username   TEXT UNIQUE NOT NULL,
  pass_hash  TEXT NOT NULL,
  role       TEXT NOT NULL CHECK(role IN ('finance','support','admin')),
  created_at INTEGER NOT NULL,
  last_login INTEGER,
  enabled    INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS session(
  sid       TEXT PRIMARY KEY,
  staff_id  INTEGER NOT NULL,
  csrf      TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  last_seen INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS login_fail(
  k            TEXT PRIMARY KEY,
  n            INTEGER NOT NULL DEFAULT 0,
  first_at     INTEGER NOT NULL,
  locked_until INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ticket(
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  ticket_no  TEXT UNIQUE NOT NULL,
  code_hash  TEXT NOT NULL,
  username   TEXT NOT NULL,
  contact    TEXT NOT NULL,
  subject    TEXT NOT NULL DEFAULT '',
  status     TEXT NOT NULL DEFAULT 'open',
  ip         TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ticket_msg(
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  ticket_id INTEGER NOT NULL,
  author    TEXT NOT NULL,
  name      TEXT NOT NULL DEFAULT '',
  body      TEXT NOT NULL,
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS audit(
  id     INTEGER PRIMARY KEY AUTOINCREMENT,
  ts     INTEGER NOT NULL,
  staff  TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  ip     TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS withdrawal(
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id      INTEGER NOT NULL,
  username     TEXT NOT NULL DEFAULT '',
  amount_cents INTEGER NOT NULL,
  method       TEXT NOT NULL CHECK(method IN ('bank','alipay','wechat')),
  account      TEXT NOT NULL DEFAULT '',
  real_name    TEXT NOT NULL DEFAULT '',
  status       TEXT NOT NULL DEFAULT 'pending'
               CHECK(status IN ('pending','approved','paid','rejected')),
  note         TEXT NOT NULL DEFAULT '',
  created_at   INTEGER NOT NULL,
  handled_at   INTEGER,
  handler      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_msg_ticket ON ticket_msg(ticket_id);
CREATE INDEX IF NOT EXISTS idx_ticket_upd ON ticket(updated_at);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit(ts);
CREATE INDEX IF NOT EXISTS idx_wd_status ON withdrawal(status, id);
CREATE INDEX IF NOT EXISTS idx_wd_user ON withdrawal(user_id);
"""


@contextlib.contextmanager
def sdb():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA busy_timeout=8000")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_own_db():
    d = os.path.dirname(DB_PATH)
    if d:
        os.makedirs(d, exist_ok=True)
    with sdb() as c:
        c.executescript(SCHEMA)


def audit(action, staff="", detail="", ip=""):
    """运营台自身的操作审计。只记动作与对象 id，不记任何口令/令牌/用户明细。"""
    try:
        with sdb() as c:
            c.execute(
                "INSERT INTO audit(ts,staff,action,detail,ip) VALUES(?,?,?,?,?)",
                (int(time.time()), staff[:64], action[:48], detail[:200], ip[:45]),
            )
    except sqlite3.Error:
        log("audit write failed")


# ---------------------------------------------------------------- PostgreSQL（只读）

class PGError(Exception):
    pass


def _parse_dsn(dsn):
    u = urllib.parse.urlsplit(dsn)
    if u.scheme not in ("postgres", "postgresql"):
        raise PGError("STAFF_DB_DSN 无效")
    q = urllib.parse.parse_qs(u.query)
    env = {
        "PGHOST": u.hostname or "127.0.0.1",
        "PGPORT": str(u.port or 5432),
        "PGDATABASE": (u.path or "/relay").lstrip("/") or "relay",
        "PGSSLMODE": (q.get("sslmode") or ["disable"])[0],
        # 语句级超时兜底：即使 psql 进程没被杀，服务端也会自己放弃
        "PGOPTIONS": "-c statement_timeout=%d" % (PG_TIMEOUT * 1000),
        "PGCONNECT_TIMEOUT": "5",
        "PGAPPNAME": "staff-console",
        # 只读账号本身已是 read_only 事务；这里再加一层，防止配置漂移
        "PGTZ": "Asia/Shanghai",
    }
    if u.username:
        env["PGUSER"] = urllib.parse.unquote(u.username)
    if u.password:
        env["PGPASSWORD"] = urllib.parse.unquote(u.password)
    return env


# 只给 psql 最小环境：PATH 找二进制、HOME 放临时文件，其余全来自 DSN。
# 不继承进程环境，避免把无关密钥（或宿主残留的 PG* 变量）带进子进程。
PG_BASE = {
    "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/local/sbin:/usr/bin:/bin"),
    "HOME": "/tmp",
}
if DSN:
    try:
        PG_BASE.update(_parse_dsn(DSN))
    except PGError as e:
        log("配置错误：%s", e)

_PG_SEM = threading.BoundedSemaphore(8)   # 最多 8 个并发 psql，护住主库连接数


def _psql(sql, params):
    """执行查询，返回 json_agg 解出的 list[dict]。参数全部走 psql 变量，不拼串。"""
    args = ["psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-f", "-"]
    for k, v in params.items():
        args += ["-v", "%s=%s" % (k, v)]
    with _PG_SEM:
        try:
            p = subprocess.run(
                args, input=sql, capture_output=True, text=True,
                env=PG_BASE, timeout=PG_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            raise PGError("查询超时")
        except FileNotFoundError:
            raise PGError("容器内缺少 psql（postgresql-client）")
    if p.returncode != 0:
        # 只回传首行错误，避免把 SQL 片段或数据打进日志
        first = (p.stderr.strip().splitlines() or ["psql 失败"])[0][:200]
        raise PGError(first)
    out = p.stdout.strip()
    if not out:
        return []
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        raise PGError("结果解析失败")


def pg(sql, **params):
    """把任意 SELECT 包成单行 JSON 返回，彻底避开分隔符 / NULL / 换行问题。"""
    wrapped = "SELECT coalesce(json_agg(t),'[]'::json)::text FROM (\n%s\n) t" % sql
    return _psql(wrapped, params)


def pg_one(sql, **params):
    rows = pg(sql, **params)
    return rows[0] if rows else {}


# ---------------------------------------------------------------- 时间与金额

def _ts(dt):
    return int(dt.timestamp())


def day_start(epoch=None):
    d = datetime.fromtimestamp(time.time() if epoch is None else epoch, CN)
    return _ts(d.replace(hour=0, minute=0, second=0, microsecond=0))


def month_start(epoch=None):
    d = datetime.fromtimestamp(time.time() if epoch is None else epoch, CN)
    return _ts(d.replace(day=1, hour=0, minute=0, second=0, microsecond=0))


def month_bounds(ym):
    """'YYYY-MM' -> (起始 epoch, 下月起始 epoch, 该月天数)。"""
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", ym or ""):
        return None
    y, m = int(ym[:4]), int(ym[5:7])
    start = datetime(y, m, 1, tzinfo=CN)
    end = datetime(y + (1 if m == 12 else 0), 1 if m == 12 else m + 1, 1, tzinfo=CN)
    return _ts(start), _ts(end), (end - start).days


def this_month():
    return datetime.now(CN).strftime("%Y-%m")


def to_yuan(quota):
    try:
        return float(quota or 0) / QUOTA_PER_UNIT
    except (TypeError, ValueError):
        return 0.0


def y2(x):
    return "%.2f" % (x or 0)


def fmt_ts(epoch):
    if not epoch:
        return "—"
    try:
        return datetime.fromtimestamp(int(epoch), CN).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return "—"


def fmt_day(epoch):
    if not epoch:
        return "—"
    try:
        return datetime.fromtimestamp(int(epoch), CN).strftime("%Y-%m-%d")
    except (ValueError, OSError, OverflowError):
        return "—"


# ---------------------------------------------------------------- 密码 / 会话

PBKDF2_ROUNDS = 200_000


def hash_password(pw, salt=None):
    salt = salt or secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return "pbkdf2_sha256$%d$%s$%s" % (PBKDF2_ROUNDS, salt.hex(), h.hex())


def verify_password(pw, stored):
    try:
        algo, rounds, salt_hex, hash_hex = (stored or "").split("$")
        if algo != "pbkdf2_sha256":
            return False
        h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt_hex), int(rounds))
        return hmac.compare_digest(h.hex(), hash_hex)
    except (ValueError, AttributeError):
        return False


# 用户不存在时也走一次 PBKDF2，避免用响应时间探测账号是否存在
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def password_problem(pw, username):
    if len(pw) < 12:
        return "密码至少 12 位。"
    if len(pw) > 200:
        return "密码过长（上限 200 位）。"
    if not re.search(r"[a-z]", pw):
        return "密码必须包含小写字母。"
    if not re.search(r"[A-Z]", pw):
        return "密码必须包含大写字母。"
    if not re.search(r"[0-9]", pw):
        return "密码必须包含数字。"
    if not re.search(r"[^A-Za-z0-9]", pw):
        return "密码必须包含符号（如 ! # % - _ 等）。"
    if username and username.lower() in pw.lower():
        return "密码不能包含用户名。"
    return None


USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,32}$")


def new_sid():
    return secrets.token_urlsafe(32)


def locked_for(key):
    """返回还剩多少秒解封（0 = 未锁定）。"""
    now = int(time.time())
    with sdb() as c:
        row = c.execute("SELECT locked_until FROM login_fail WHERE k=?", (key,)).fetchone()
    if not row:
        return 0
    return max(0, int(row["locked_until"]) - now)


def note_failure(key, limit):
    now = int(time.time())
    with sdb() as c:
        row = c.execute("SELECT n FROM login_fail WHERE k=?", (key,)).fetchone()
        if row is None:
            c.execute("INSERT INTO login_fail(k,n,first_at,locked_until) VALUES(?,?,?,0)", (key, 1, now))
        elif int(row["n"]) + 1 >= limit:
            c.execute("UPDATE login_fail SET n=0, locked_until=? WHERE k=?", (now + LOCK_SECONDS, key))
        else:
            c.execute("UPDATE login_fail SET n=n+1 WHERE k=?", (key,))


def clear_failure(key):
    with sdb() as c:
        c.execute("DELETE FROM login_fail WHERE k=?", (key,))


def gc_sessions():
    with sdb() as c:
        c.execute("DELETE FROM session WHERE last_seen < ?", (int(time.time()) - SESSION_TTL,))
        c.execute("DELETE FROM login_fail WHERE locked_until > 0 AND locked_until < ? AND n=0",
                  (int(time.time()) - LOCK_SECONDS,))


# ---------------------------------------------------------------- 业务查询

def finance_summary():
    """今日/本月 收入与消费。一次往返拿全，避免四五个 psql 子进程。"""
    d, m = day_start(), month_start()
    rev = pg_one(
        """
        SELECT coalesce(sum(amount) FILTER (WHERE ts >= :'d'::bigint), 0) AS amount_today,
               coalesce(sum(money)  FILTER (WHERE ts >= :'d'::bigint), 0) AS money_today,
               coalesce(sum(amount), 0) AS amount_month,
               coalesce(sum(money), 0)  AS money_month,
               count(*) FILTER (WHERE ts >= :'d'::bigint) AS n_today,
               count(*) AS n_month
        FROM (
          SELECT amount, money, coalesce(nullif(complete_time, 0), create_time) AS ts
          FROM top_ups
          WHERE coalesce(status, '') IN ('success', '')
            AND coalesce(nullif(complete_time, 0), create_time) >= :'m'::bigint
        ) s
        """,
        d=d, m=m,
    )
    cost = pg_one(
        """
        SELECT coalesce(sum(quota) FILTER (WHERE created_at >= :'d'::bigint), 0) AS cost_today,
               coalesce(sum(quota), 0) AS cost_month,
               count(*) FILTER (WHERE created_at >= :'d'::bigint) AS call_today,
               count(*) AS call_month
        FROM logs
        WHERE type = 2 AND created_at >= :'m'::bigint
        """,
        d=d, m=m,
    )
    return rev, cost


def revenue_by_day(start, end):
    return pg(
        """
        SELECT to_char(to_timestamp(coalesce(nullif(complete_time, 0), create_time))
                       AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD') AS d,
               coalesce(sum(amount), 0) AS quota,
               coalesce(sum(money), 0) AS money,
               count(*) AS n
        FROM top_ups
        WHERE coalesce(status, '') IN ('success', '')
          AND coalesce(nullif(complete_time, 0), create_time) >= :'start'::bigint
          AND coalesce(nullif(complete_time, 0), create_time) <  :'end'::bigint
        GROUP BY 1 ORDER BY 1
        """,
        start=start, end=end,
    )


def cost_by_day(start, end):
    return pg(
        """
        SELECT to_char(to_timestamp(created_at) AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD') AS d,
               coalesce(sum(quota), 0) AS quota,
               count(*) AS n
        FROM logs
        WHERE type = 2 AND created_at >= :'start'::bigint AND created_at < :'end'::bigint
        GROUP BY 1 ORDER BY 1
        """,
        start=start, end=end,
    )


def cost_by_channel(start, end):
    return pg(
        """
        SELECT coalesce(channel_id, 0) AS cid,
               coalesce(sum(quota), 0) AS quota,
               count(*) AS n
        FROM logs
        WHERE type = 2 AND created_at >= :'start'::bigint AND created_at < :'end'::bigint
        GROUP BY 1 ORDER BY 2 DESC
        """,
        start=start, end=end,
    )


def channel_names():
    """只取非密钥列；channels.key 对 staff_ro 是 permission denied。"""
    rows = pg("SELECT id, coalesce(name, '') AS name, coalesce(status, 0) AS status FROM channels")
    return {int(r["id"]): r for r in rows}


def search_users(kw):
    like = "%" + kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return pg(
        """
        SELECT id, username, coalesce(display_name, '') AS display_name,
               coalesce(quota, 0) AS quota, coalesce("group", 'default') AS grp,
               coalesce(created_at, 0) AS created_at, coalesce(status, 1) AS status,
               coalesce(last_login_at, 0) AS last_login_at
        FROM users
        WHERE deleted_at IS NULL
          AND (username ILIKE :'kw' ESCAPE '\\'
               OR email ILIKE :'kw' ESCAPE '\\'
               OR display_name ILIKE :'kw' ESCAPE '\\')
        ORDER BY id DESC
        LIMIT 50
        """,
        kw=like,
    )


def user_detail(uid):
    kwargs = {"id": int(uid)}
    return pg_one(
        """
        SELECT id, username, coalesce(display_name, '') AS display_name,
               coalesce(quota, 0) AS quota, coalesce("group", 'default') AS grp,
               coalesce(created_at, 0) AS created_at, coalesce(status, 1) AS status,
               coalesce(last_login_at, 0) AS last_login_at, coalesce(request_count, 0) AS request_count
        FROM users
        WHERE id = :'id'::bigint AND deleted_at IS NULL
        """,
        **kwargs,
    )


def user_recent_logs(uid, limit=20):
    """客服只能看到模型/Token/额度/时间，渠道列一律不查。"""
    return pg(
        """
        SELECT coalesce(model_name, '') AS model_name,
               coalesce(prompt_tokens, 0) AS prompt_tokens,
               coalesce(completion_tokens, 0) AS completion_tokens,
               coalesce(quota, 0) AS quota,
               coalesce(created_at, 0) AS created_at,
               coalesce(use_time, 0) AS use_time
        FROM logs
        WHERE type = 2 AND user_id = :'id'::bigint
        ORDER BY id DESC
        LIMIT :'lim'::int
        """,
        id=int(uid), lim=int(limit),
    )


# ---------------------------------------------------------------- CSV

def _csv_cell(v):
    """防 Excel 公式注入：以 = + - @ 或制表/回车开头的字符串前置单引号。

    只对文本单元格生效：纯数字（含负号）原样输出，否则报表里的负数毛利
    会被改成文本、Excel 里失去数值含义。
    """
    s = "" if v is None else str(v)
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        return s
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def csv_body(rows, sanitize=False):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    for r in rows:
        w.writerow([_csv_cell(c) for c in r] if sanitize else r)
    # BOM：让 Excel 正确识别 UTF-8 中文
    return ("﻿" + buf.getvalue()).encode("utf-8")


# ---------------------------------------------------------------- 品牌配置（/data/brand/<slug>.json）

# 内置兜底种子：容器里读不到 BRAND_SEED_JSON 时用它，保证表单永远能打开。
BRAND_DEFAULT = {
    "slug": "default",
    "name": "聚合中转站",
    "tagline": "企业的模型出口",
    "colors": {"ink": "#0C1B2A", "paper": "#FCFCFA", "accent": "#8C6A2F"},
    "marketing_url": "",
    "logo_data_uri": "",
    "footer_html": "",
    "notice": "",
    "about": "",
    "docs_url": "",
    "attribution": True,
    "demo_watermark": False,
    "legal_user_agreement": "",
    "legal_privacy_policy": "",
    "theme": {"accent": "#8C6A2F"},
    "carousel": [],
    "wechat": "",
}


_SEED_CACHE = {"key": None, "val": None}


def _read_brand_seed_raw():
    """BRAND_SEED_JSON 既接受 JSON 文本，也接受文件路径。读不到返回 None。

    按（环境变量值 + 文件 mtime）做缓存：页面一次渲染会多次取种子，
    但运维改完投进去的 brand.json 仍能立刻生效。
    """
    raw = BRAND_SEED_JSON
    if not raw:
        return None
    key = (raw, 0)
    if not raw.lstrip().startswith("{"):
        try:
            key = (raw, os.stat(raw).st_mtime_ns)
        except OSError:
            key = (raw, -1)
    if _SEED_CACHE["key"] == key:
        return _SEED_CACHE["val"]
    val = None
    if raw.lstrip().startswith("{"):
        try:
            val = json.loads(raw)
        except json.JSONDecodeError:
            log("BRAND_SEED_JSON 不是合法 JSON，改用内置默认品牌")
    else:
        try:
            with open(raw, "r", encoding="utf-8") as f:
                val = json.load(f)
        except OSError:
            log("BRAND_SEED_JSON 指向的文件读不到，改用内置默认品牌")
        except json.JSONDecodeError:
            log("BRAND_SEED_JSON 文件不是合法 JSON，改用内置默认品牌")
    _SEED_CACHE["key"], _SEED_CACHE["val"] = key, val
    return val


def brand_seed():
    d = _read_brand_seed_raw()
    if not isinstance(d, dict):
        d = copy.deepcopy(BRAND_DEFAULT)
    return copy.deepcopy(d)


def brand_slug():
    """当前实例的品牌 slug：BRAND_SLUG > 种子里的 slug > default。

    白标是一品牌一实例，所以这里只认一个 slug；非法字符一律不接受，
    避免拼出 `../` 这类路径把覆盖文件写出 /data/brand 之外。
    """
    for cand in (BRAND_SLUG_ENV, str(brand_seed().get("slug") or ""), "default"):
        if SLUG_RE.fullmatch(cand or ""):
            return cand
    return "default"


def brand_file(slug=None):
    return os.path.join(BRAND_DIR, (slug or brand_slug()) + ".json")


def load_brand_override():
    """读 /data/brand/<slug>.json；不存在返回 None，损坏也返回 None（页面上提示）。"""
    try:
        with open(brand_file(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        log("品牌覆盖文件损坏或不可读")
        return None


def brand_current():
    """返回 (生效配置, 是否来自后台覆盖, 覆盖文件是否存在但读不出来)。"""
    ov = load_brand_override()
    if ov is not None:
        return ov, True, False
    return brand_seed(), False, os.path.exists(brand_file())


def brand_mtime():
    try:
        return int(os.stat(brand_file()).st_mtime)
    except OSError:
        return 0


def valid_image_url(u):
    """轮播图地址白名单：http(s):// 或站内绝对路径（单个 / 开头）。

    走白名单而不是黑名单，`javascript:`、`data:`、`vbscript:` 自然进不来。
    """
    if not u:
        return True
    if len(u) > 500:
        return False
    if any(c in u for c in (" ", "\t", "\n", "\r", "\\", '"', "'", "<", ">")):
        return False
    if re.match(r"(?i)^https?://", u):
        try:
            p = urllib.parse.urlsplit(u)
        except ValueError:
            return False
        return bool(p.netloc) and "." in p.netloc or bool(p.netloc)
    return u.startswith("/") and not u.startswith("//")


def _one_line(v, maxlen=400):
    """单行字段归一化：去 NUL、折叠空白、限长（超长由调用方报错）。"""
    s = (v or "").replace("\x00", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s[:maxlen]


def _norm_hex(color):
    return "#" + color[1:].upper()


def parse_brand_form(f, seed):
    """校验表单并合成完整 brand.json。

    返回 (payload|None, values, errors)。values 供校验失败时回填表单。
    只覆盖 name/tagline/carousel/wechat/theme.accent/footer_html/legal_icp，
    其余字段原样从种子（或已有覆盖文件）带过来。
    """
    errs = []

    def line(key, label, maxlen, required=False):
        raw = _one_line(f.get(key) or "", maxlen + 200)
        if len(raw) > maxlen:
            errs.append("%s最多 %d 个字（当前 %d 个）。" % (label, maxlen, len(raw)))
        if required and not raw:
            errs.append("%s不能为空。" % label)
        return raw[:maxlen]

    name = line("name", "站点名称", 32, True)
    tagline = line("tagline", "一句话介绍", 80)
    wechat = line("wechat", "客服微信", 40)
    footer = line("footer", "页脚文案", 120)
    icp = line("legal_icp", "ICP 备案号", 40)

    color_txt = (f.get("theme_color_text") or "").strip()
    color_pick = (f.get("theme_color") or "").strip()
    # 文本框优先：颜色选择器总会提交一个值（默认 #000000），
    # 没有脚本做联动，所以「文本框留空 = 用选择器里的颜色」。
    color = color_txt or color_pick
    if not HEX_RE.fullmatch(color or ""):
        errs.append("主题色只能填 #RRGGBB，例如 #1F3A5F。")

    slides = []
    for i in range(1, BRAND_SLIDES_MAX + 8):   # 多扫几行，防止有人手工构造表单灌 20 条
        t = _one_line(f.get("slide_title_%d" % i) or "", 200)
        x = _one_line(f.get("slide_text_%d" % i) or "", 300)
        u = (f.get("slide_image_%d" % i) or "").strip()[:600]
        if not (t or x or u):
            continue
        if len(t) > 20:
            errs.append("第 %d 条轮播的标题最多 20 个字（当前 %d 个）。" % (i, len(t)))
        if len(x) > 80:
            errs.append("第 %d 条轮播的文案最多 80 个字（当前 %d 个）。" % (i, len(x)))
        if not t:
            errs.append("第 %d 条轮播缺标题（填了文案或图片就必须有标题）。" % i)
        if u and not valid_image_url(u):
            errs.append("第 %d 条轮播的图片地址不合法：只允许 http(s)://… 或站内路径 /…。" % i)
        if len(slides) >= BRAND_SLIDES_MAX:
            errs.append("轮播图最多 %d 条。" % BRAND_SLIDES_MAX)
            break
        slides.append({"title": t[:20], "text": x[:80], **({"image": u} if u else {})})
    if len(slides) < BRAND_SLIDES_MIN:
        errs.append("轮播图至少 %d 条（当前 %d 条）。" % (BRAND_SLIDES_MIN, len(slides)))

    values = {"name": name, "tagline": tagline, "wechat": wechat, "footer": footer,
              "legal_icp": icp, "color": color, "slides": slides}
    if errs:
        return None, values, errs

    payload = copy.deepcopy(seed)
    payload["slug"] = brand_slug()
    payload["name"] = name
    payload["tagline"] = tagline
    payload["wechat"] = wechat
    payload["footer_html"] = footer
    payload["legal_icp"] = icp
    theme = payload.get("theme")
    if not isinstance(theme, dict):
        theme = {}
    theme["accent"] = _norm_hex(color)
    payload["theme"] = theme
    if isinstance(payload.get("colors"), dict):
        payload["colors"]["accent"] = _norm_hex(color)
    payload["carousel"] = slides
    return payload, values, []


def save_brand_override(payload):
    """原子写 /data/brand/<slug>.json：同目录临时文件 + fsync + os.replace。"""
    os.makedirs(BRAND_DIR, mode=0o755, exist_ok=True)
    path = brand_file()
    fd, tmp = tempfile.mkstemp(prefix=".brand-", suffix=".tmp", dir=BRAND_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
            fp.flush()
            os.fsync(fp.fileno())
        # nginx worker 不是 root，必须让同组/其他用户可读
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return path


def reset_brand_override():
    """删除覆盖文件。**只允许删 /data/brand/<slug>.json 这一个路径**。"""
    path = brand_file()
    real = os.path.realpath(path)
    if os.path.dirname(real) != os.path.realpath(BRAND_DIR):
        raise ValueError("拒绝删除品牌目录之外的文件")
    try:
        os.remove(real)
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------- 佣金提现台账

def quota_for_cents(cents):
    """金额（分）→ 需要的额度。向上取整，宁可多留一点余量也不许透支。"""
    try:
        q = Decimal(int(cents)) * Decimal(str(QUOTA_PER_UNIT)) / Decimal(100)
    except (InvalidOperation, ValueError):
        return 0
    return int(q.to_integral_value(rounding=ROUND_CEILING))


def cents_from_quota(quota):
    """额度 → 可申请金额（分），向下取整。"""
    try:
        q = Decimal(int(quota)) * Decimal(100) / Decimal(str(QUOTA_PER_UNIT))
    except (InvalidOperation, ValueError):
        return 0
    return max(0, int(q.to_integral_value(rounding=ROUND_FLOOR)))


def parse_amount_cents(raw):
    s = (raw or "").strip().replace(",", "").replace("，", "")
    if not re.fullmatch(r"\d{1,9}(\.\d{1,2})?", s):
        return None
    try:
        cents = int((Decimal(s) * 100).to_integral_value(rounding=ROUND_HALF_UP))
    except InvalidOperation:
        return None
    if cents <= 0 or cents > WD_MAX_CENTS:
        return None
    return cents


def aff_balances(uids):
    """批量取用户的推广返利余额（只读 PG）。返回 {user_id: {...}}。

    new-api 里 aff_quota = 当前可提现返利（可转余额），aff_history = 累计返利。
    用 string_to_array + ANY 做批量查询，避免每行一次 psql 子进程。
    """
    ids = sorted({int(u) for u in uids if str(u).isdigit()})
    if not ids:
        return {}
    rows = pg(
        """
        SELECT id,
               coalesce(username, '') AS username,
               coalesce(aff_quota, 0) AS aff_quota,
               coalesce(aff_history, 0) AS aff_history,
               coalesce(status, 1) AS status
        FROM users
        WHERE id = ANY(string_to_array(:'ids', ',')::bigint[])
        """,
        ids=",".join(str(i) for i in ids),
    )
    return {int(r["id"]): r for r in rows}


def search_aff_users(kw):
    """提现页的用户下拉搜索：只查返利相关列。"""
    like = "%" + kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return pg(
        """
        SELECT id, coalesce(username, '') AS username,
               coalesce(display_name, '') AS display_name,
               coalesce(aff_quota, 0) AS aff_quota,
               coalesce(aff_history, 0) AS aff_history
        FROM users
        WHERE deleted_at IS NULL
          AND (username ILIKE :'kw' ESCAPE '\\'
               OR display_name ILIKE :'kw' ESCAPE '\\'
               OR email ILIKE :'kw' ESCAPE '\\')
        ORDER BY coalesce(aff_quota, 0) DESC, id DESC
        LIMIT 30
        """,
        kw=like,
    )


def inflight_cents():
    """台账里在途（待处理 + 已通过）的金额，按用户汇总，单位分。"""
    with sdb() as c:
        rows = c.execute(
            "SELECT user_id, coalesce(sum(amount_cents), 0) AS s FROM withdrawal"
            " WHERE status IN ('pending','approved') GROUP BY user_id"
        ).fetchall()
    return {int(r["user_id"]): int(r["s"] or 0) for r in rows}


def available_cents(uid, aff_quota, inflight=None):
    """可申请金额 = PG 返利余额 − 台账在途占用，再折成分。"""
    held = quota_for_cents((inflight if inflight is not None else {}).get(int(uid), 0))
    return cents_from_quota(max(0, int(aff_quota or 0) - held))


def wd_rows(status):
    sql = "SELECT * FROM withdrawal"
    args = ()
    if status != "all":
        sql += " WHERE status=?"
        args = (status,)
    sql += " ORDER BY id DESC LIMIT 200"
    with sdb() as c:
        return c.execute(sql, args).fetchall()


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "staff"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # 不记录请求行：路径里可能带工单号，查询串里可能带校验码
    def log_message(self, fmt, *args):
        return

    # ---------- 基础工具 ----------

    def _ip(self):
        ip = (self.headers.get("X-Real-IP") or "").strip()
        if not re.fullmatch(r"[0-9A-Fa-f:.]{3,45}", ip):
            ip = self.client_address[0] if self.client_address else ""
        return ip

    def _cookies(self):
        out = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                out[k.strip()] = v.strip()
        return out

    def _body(self, limit=64 * 1024):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n < 0 or n > limit:
            raise ValueError("请求体过大")
        return self.rfile.read(n) if n else b""

    def form(self):
        if getattr(self, "_form", None) is None:
            raw = self._body().decode("utf-8", "replace")
            self._form = {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}
        return self._form

    # ---------- 响应 ----------

    def _security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")

    def send_html(self, status, body, extra=None):
        data = (body or "").encode("utf-8")
        self.send_response(status)
        self._status = status
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self._security_headers()
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def send_json(self, status, obj, extra=None):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._status = status
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self._security_headers()
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def send_csv(self, filename, rows, sanitize=False):
        data = csv_body(rows, sanitize=sanitize)
        self.send_response(200)
        self._status = 200
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
        self._security_headers()
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def redirect(self, url, status=303):
        self.send_response(status)
        self._status = status
        self.send_header("Location", url)
        self.send_header("Content-Length", "0")
        self._security_headers()
        self.end_headers()

    def set_sid(self, sid=None, clear=False):
        if clear:
            val = "sid=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
        else:
            secure = "; Secure" if (self.headers.get("X-Forwarded-Proto") or "").lower() == "https" else ""
            val = "sid=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d%s" % (sid, SESSION_TTL, secure)
        self.send_header("Set-Cookie", val)

    # ---------- 会话 ----------

    def session(self):
        sid = self._cookies().get("sid", "")
        if not sid or len(sid) > 128:
            return None
        now = int(time.time())
        try:
            with sdb() as c:
                row = c.execute("SELECT * FROM session WHERE sid=?", (sid,)).fetchone()
                if row is None:
                    return None
                if now - int(row["last_seen"]) > SESSION_TTL:
                    c.execute("DELETE FROM session WHERE sid=?", (sid,))
                    return None
                st = c.execute(
                    "SELECT id, username, role, enabled FROM staff WHERE id=?", (row["staff_id"],)
                ).fetchone()
                if st is None or not st["enabled"]:
                    c.execute("DELETE FROM session WHERE sid=?", (sid,))
                    return None
                c.execute("UPDATE session SET last_seen=? WHERE sid=?", (now, sid))
                return {"sid": sid, "csrf": row["csrf"], "id": st["id"],
                        "username": st["username"], "role": st["role"]}
        except sqlite3.Error:
            log("session 读取失败")
            return None

    def need(self, *roles):
        s = self.session()
        if s is None:
            self.redirect("/login")
            return None
        if roles and s["role"] not in roles:
            audit("deny", s["username"], self._route, self._ip())
            self.send_html(403, T.error_page(403, "当前账号无权访问该功能。", staff=s, csrf=s["csrf"]))
            return None
        return s

    def check_csrf(self, s):
        if hmac.compare_digest(self.form().get("csrf", ""), s["csrf"]):
            return True
        audit("csrf_fail", s["username"], self._route, self._ip())
        self.send_html(403, T.error_page(403, "会话校验失败，请重新登录后再试。", staff=s, csrf=s["csrf"]))
        return False

    # ---------- 分发 ----------

    def do_GET(self):
        self._route = "?"
        self._status = 500
        started = time.time()
        try:
            self.route_get()
        except (BrokenPipeError, ConnectionResetError):
            return
        except PGError as e:
            log("pg error route=%s", self._route)
            self.send_html(503, T.error_page(503, "数据查询失败：%s" % str(e)))
        except Exception:
            log("unhandled error route=%s", self._route)
            try:
                self.send_html(500, T.error_page(500, "服务器内部错误，请稍后重试。"))
            except Exception:
                pass
        finally:
            log("access %s %s %d %dms", self.command, self._route, self._status,
                int((time.time() - started) * 1000))

    def do_POST(self):
        self._route = "?"
        self._status = 500
        started = time.time()
        try:
            self.route_post()
        except ValueError as e:
            self.send_html(400, T.error_page(400, str(e)))
        except (BrokenPipeError, ConnectionResetError):
            return
        except PGError as e:
            log("pg error route=%s", self._route)
            self.send_html(503, T.error_page(503, "数据查询失败：%s" % str(e)))
        except Exception:
            log("unhandled error route=%s", self._route)
            try:
                self.send_html(500, T.error_page(500, "服务器内部错误，请稍后重试。"))
            except Exception:
                pass
        finally:
            log("access %s %s %d %dms", self.command, self._route, self._status,
                int((time.time() - started) * 1000))

    def route_get(self):
        path = urllib.parse.urlsplit(self.path).path
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)

        if path == "/health":
            self._route = "health"
            return self.send_json(200, {"ok": True, "service": "staff"})

        if path == "/":
            self._route = "root"
            s = self.need()
            if not s:
                return
            return self.redirect({"/finance": "/finance", "/support": "/support"}.get(
                "/" + s["role"], "/finance"))

        if path == "/login":
            self._route = "login"
            if self.session():
                return self.redirect("/")
            return self.page_login()

        if path == "/setup":
            self._route = "setup"
            return self.page_setup()

        if path == "/logout":
            self._route = "logout"
            return self.send_html(405, T.error_page(405, "请用页面上的「退出」按钮。"))

        if path == "/finance":
            self._route = "finance"
            s = self.need("finance", "admin")
            return s and self.page_finance(s)

        if path == "/finance/daily":
            self._route = "finance_daily"
            s = self.need("finance", "admin")
            return s and self.page_daily(s, qs)

        if path == "/finance/daily.csv":
            self._route = "finance_daily_csv"
            s = self.need("finance", "admin")
            return s and self.export_daily(s, qs)

        if path == "/finance/withdrawals":
            self._route = "withdrawals"
            s = self.need("finance", "admin")
            return s and self.page_withdrawals(s, qs)

        if path == "/finance/withdrawals/new":
            self._route = "withdrawal_new"
            s = self.need("finance", "admin")
            return s and self.page_withdrawal_new(s, qs)

        if path == "/finance/withdrawals.csv":
            self._route = "withdrawals_csv"
            s = self.need("finance", "admin")
            return s and self.export_withdrawals(s, qs)

        if path == "/report":
            self._route = "report"
            s = self.need("finance", "admin")
            return s and self.page_report(s, qs)

        if path == "/report.csv":
            self._route = "report_csv"
            s = self.need("finance", "admin")
            return s and self.export_report(s, qs)

        if path == "/support":
            self._route = "support"
            s = self.need("support", "admin")
            return s and self.page_support(s, qs)

        if path.startswith("/support/user/"):
            self._route = "support_user"
            s = self.need("support", "admin")
            return s and self.page_user(s, path[len("/support/user/"):])

        if path == "/tickets":
            self._route = "tickets"
            s = self.need("support", "admin")
            return s and self.page_tickets(s, qs)

        if path.startswith("/tickets/"):
            self._route = "ticket_detail"
            s = self.need("support", "admin")
            return s and self.page_ticket(s, path[len("/tickets/"):])

        if path == "/ticket/new":
            self._route = "ticket_new"
            return self.page_ticket_new(qs)

        if path.startswith("/ticket/"):
            self._route = "ticket_view"
            return self.page_ticket_view(path[len("/ticket/"):], qs)

        if path == "/admin":
            self._route = "admin"
            s = self.need("admin")
            return s and self.page_admin(s, qs)

        if path == "/admin/audit":
            self._route = "audit"
            s = self.need("admin")
            return s and self.page_audit(s)

        if path == "/brand-settings":
            self._route = "brand_settings"
            s = self.need("admin")
            return s and self.page_brand_settings(s, qs)

        if path == "/brand-settings/reset":
            self._route = "brand_reset_confirm"
            s = self.need("admin")
            return s and self.page_brand_reset(s)

        if path == "/me/password":
            self._route = "me_password"
            s = self.need()
            return s and self.page_me_password(s)

        self._route = "404"
        return self.send_html(404, T.error_page(404, "页面不存在。"))

    def route_post(self):
        path = urllib.parse.urlsplit(self.path).path

        if path == "/login":
            self._route = "login"
            return self.post_login()

        if path == "/setup":
            self._route = "setup"
            return self.post_setup()

        if path == "/logout":
            self._route = "logout"
            s = self.need()
            if not s:
                return
            with sdb() as c:
                c.execute("DELETE FROM session WHERE sid=?", (s["sid"],))
            audit("logout", s["username"], "", self._ip())
            self.send_response(303)
            self._status = 303
            self.send_header("Location", "/login")
            self.send_header("Content-Length", "0")
            self._security_headers()
            self.set_sid(clear=True)
            self.end_headers()
            return

        if path == "/me/password":
            self._route = "me_password"
            s = self.need()
            return s and self.post_me_password(s)

        if path == "/ticket/new":
            self._route = "ticket_new"
            return self.post_ticket_new()

        if path.startswith("/ticket/") and path.endswith("/reply"):
            self._route = "ticket_reply_public"
            return self.post_ticket_reply_public(path[len("/ticket/"):-len("/reply")])

        if path == "/admin/new":
            self._route = "admin_new"
            s = self.need("admin")
            return s and self.post_admin_new(s)

        if path == "/brand-settings":
            self._route = "brand_settings"
            s = self.need("admin")
            return s and self.post_brand_settings(s)

        if path == "/brand-settings/reset":
            self._route = "brand_reset"
            s = self.need("admin")
            return s and self.post_brand_reset(s)

        if path == "/finance/withdrawals/new":
            self._route = "withdrawal_new"
            s = self.need("finance", "admin")
            return s and self.post_withdrawal_new(s)

        m = re.fullmatch(r"/finance/withdrawals/(\d{1,19})/(approve|reject|paid)", path)
        if m:
            self._route = "withdrawal_" + m.group(2)
            s = self.need("finance", "admin")
            return s and self.post_withdrawal_action(s, int(m.group(1)), m.group(2))

        m = re.fullmatch(r"/admin/(\d+)/(toggle|reset)", path)
        if m:
            self._route = "admin_" + m.group(2)
            s = self.need("admin")
            return s and self.post_admin_action(s, int(m.group(1)), m.group(2))

        m = re.fullmatch(r"/tickets/(\d+)/(reply|close)", path)
        if m:
            self._route = "ticket_" + m.group(2)
            s = self.need("support", "admin")
            return s and self.post_ticket_staff(s, int(m.group(1)), m.group(2))

        self._route = "404"
        return self.send_html(404, T.error_page(404, "接口不存在。"))

    # ================================================================ 登录 / 引导

    def page_login(self, err=None, username=""):
        body = (
            '<div class="authbox">'
            "<h1>员工登录</h1>"
            '<p class="sub">财务、客服、管理员使用各自的账号登录，权限互不相通。</p>'
            + ('<div class="notice err">%s</div>' % T.esc(err) if err else "")
            + '<form method="post" action="/login">'
            + T.field("用户名", "username", value=username, required=True, autocomplete="username")
            + T.field("密码", "password", type="password", required=True, autocomplete="current-password")
            + "<button type=\"submit\">登录</button></form>"
            '<p class="sub" style="margin:16px 0 0">不是员工？<a href="/ticket/new">提交工单</a></p>'
            "</div>"
        )
        return self.send_html(200, T.page("员工登录", body, subtitle=None))

    def post_login(self):
        f = self.form()
        username = (f.get("username") or "").strip()[:64]
        password = f.get("password") or ""
        ip = self._ip()
        k_user = "u:" + username.lower()
        k_ip = "ip:" + ip

        wait = max(locked_for(k_user), locked_for(k_ip))
        if wait > 0:
            log("login blocked ip=%s wait=%ds", ip, wait)
            return self.page_login(err="尝试次数过多，请 %d 分钟后再试。" % ((wait + 59) // 60),
                                   username=username)

        row = None
        if username:
            with sdb() as c:
                row = c.execute(
                    "SELECT id, username, pass_hash, role, enabled FROM staff WHERE username=?",
                    (username,),
                ).fetchone()

        ok = verify_password(password, row["pass_hash"] if row else _DUMMY_HASH)
        if not row or not ok or not row["enabled"]:
            note_failure(k_user, LOCK_USER_FAILS)
            note_failure(k_ip, LOCK_IP_FAILS)
            log("login fail ip=%s", ip)
            msg = "用户名或密码错误。"
            if locked_for(k_user) or locked_for(k_ip):
                msg = "尝试次数过多，账号已锁定 15 分钟。"
            return self.page_login(err=msg, username=username)

        clear_failure(k_user)
        gc_sessions()
        sid = new_sid()
        csrf = secrets.token_urlsafe(24)
        now = int(time.time())
        with sdb() as c:
            c.execute("INSERT INTO session(sid,staff_id,csrf,created_at,last_seen) VALUES(?,?,?,?,?)",
                      (sid, row["id"], csrf, now, now))
            c.execute("UPDATE staff SET last_login=? WHERE id=?", (now, row["id"]))
        audit("login", row["username"], "", ip)
        log("login ok role=%s ip=%s", row["role"], ip)
        self.send_response(303)
        self._status = 303
        self.send_header("Location", "/")
        self.send_header("Content-Length", "0")
        self._security_headers()
        self.set_sid(sid)
        self.end_headers()

    def _staff_count(self):
        with sdb() as c:
            return c.execute("SELECT count(*) AS n FROM staff").fetchone()["n"]

    def page_setup(self, err=None):
        if self._staff_count() > 0:
            return self.redirect("/login")
        if not ADMIN_TOKEN:
            return self.send_html(403, T.error_page(
                403, "未配置 STAFF_ADMIN_TOKEN，无法引导创建管理员。请先在部署环境里注入该变量。"))
        body = (
            '<div class="authbox">'
            "<h1>初始化管理员</h1>"
            '<p class="sub">首次启动需要用一个一次性引导口令创建第一个管理员账号。'
            "该口令来自部署环境变量 STAFF_ADMIN_TOKEN，创建完成后请从环境中移除。</p>"
            + ('<div class="notice err">%s</div>' % T.esc(err) if err else "")
            + '<form method="post" action="/setup">'
            + T.field("引导口令", "token", type="password", required=True)
            + T.field("管理员用户名", "username", required=True, placeholder="3–32 位，字母数字 . _ -")
            + T.field("密码", "password", type="password", required=True,
                      placeholder="≥12 位，含大小写字母、数字、符号")
            + T.field("确认密码", "password2", type="password", required=True)
            + "<button type=\"submit\">创建管理员</button></form>"
            "</div>"
        )
        return self.send_html(200, T.page("初始化", body))

    def post_setup(self):
        if self._staff_count() > 0:
            return self.redirect("/login")
        if not ADMIN_TOKEN:
            return self.send_html(403, T.error_page(403, "未配置 STAFF_ADMIN_TOKEN。"))
        f = self.form()
        if not hmac.compare_digest(f.get("token", ""), ADMIN_TOKEN):
            log("setup token mismatch ip=%s", self._ip())
            return self.page_setup(err="引导口令不正确。")
        username = (f.get("username") or "").strip()
        pw = f.get("password") or ""
        if not USERNAME_RE.fullmatch(username):
            return self.page_setup(err="用户名只能是 3–32 位字母、数字、点、下划线或连字符。")
        if pw != (f.get("password2") or ""):
            return self.page_setup(err="两次输入的密码不一致。")
        bad = password_problem(pw, username)
        if bad:
            return self.page_setup(err=bad)
        with sdb() as c:
            c.execute(
                "INSERT INTO staff(username,pass_hash,role,created_at,enabled) VALUES(?,?,?,?,1)",
                (username, hash_password(pw), "admin", int(time.time())),
            )
        audit("setup_admin", username, "", self._ip())
        log("bootstrap admin created")
        return self.redirect("/login")

    # ================================================================ 财务

    def page_finance(self, s, flash=None):
        rev, cost = finance_summary()
        a_t, a_m = to_yuan(rev.get("amount_today")), to_yuan(rev.get("amount_month"))
        m_t, m_m = float(rev.get("money_today") or 0), float(rev.get("money_month") or 0)
        c_t, c_m = to_yuan(cost.get("cost_today")), to_yuan(cost.get("cost_month"))
        profit = a_m - c_m
        body = [
            T.cards([
                ("今日收入（元）", y2(a_t), "实收 %s · %d 笔" % (y2(m_t), int(rev.get("n_today") or 0))),
                ("本月收入（元）", y2(a_m), "实收 %s · %d 笔" % (y2(m_m), int(rev.get("n_month") or 0))),
                ("本月消费（元）", y2(c_m), "上游成本近似 · %d 次调用" % int(cost.get("call_month") or 0)),
                ("本月毛利（粗算）", y2(profit), "收入 − 渠道成本，未计固定成本与人力"),
            ]),
            '<h2>今日快照</h2>',
            T.table(
                ["项目", "数值"],
                [
                    ["今日消费（元）", y2(c_t)],
                    ["今日调用次数", int(cost.get("call_today") or 0)],
                    ["本月调用次数", int(cost.get("call_month") or 0)],
                    ["本月毛利率", ("%.1f%%" % (profit / a_m * 100)) if a_m > 0 else "—"],
                ],
                num_cols=(1,),
            ),
            '<h2>下一步</h2>',
            '<p class="sub">明细请到 <a href="/finance/daily">按天明细</a>；'
            '按渠道与按天两个维度核对请到 <a href="/report">月度对账</a>。'
            '发票归集、状态处理与导出仅由 new-api 超级管理员在控制台完成。</p>',
            T.footnote(
                "<b>换算口径</b>：new-api 的额度（quota）与货币的换算是 1 单位货币 = %s 额度，"
                "可通过环境变量 QUOTA_PER_UNIT 调整。本页金额 = 额度 ÷ %s。" % (
                    "{:,}".format(int(QUOTA_PER_UNIT)), "{:,}".format(int(QUOTA_PER_UNIT))),
                "<b>收入</b>取 top_ups 中状态为成功的充值额度折算；<b>实收</b>是订单表里的 money 字段，"
                "两者在有折扣或赠送时会有差异，报税以实收为准。",
                "<b>渠道成本</b>是「上游成本口径的近似」：把当日消费额度按同一汇率折算，"
                "不含上游赠送额度、失败重试与阶梯折扣。",
                "<b>毛利</b> = 收入 − 渠道成本，为经营粗算，不含带宽、存储、人力与税费。",
            ),
        ]
        return self.send_html(200, T.page("财务概览", "".join(body), staff=s, active="finance",
                                          csrf=s["csrf"], flash=flash))

    def _month_arg(self, qs):
        ym = (qs.get("month") or [this_month()])[0]
        return ym if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", ym) else this_month()

    def _daily_rows(self, ym):
        """返回 (行列表, 合计)。每行: 日期, 收入元, 成本元, 毛利元, 调用次数"""
        b = month_bounds(ym)
        if not b:
            b = month_bounds(this_month())
        start, end, _ = b
        rev = {r["d"]: r for r in revenue_by_day(start, end)}
        cost = {r["d"]: r for r in cost_by_day(start, end)}
        rows, t_r, t_c, t_n = [], 0.0, 0.0, 0
        d = datetime.fromtimestamp(start, CN)
        stop = min(end, day_start() + 86400)   # 只画到今天，不出现未来日期
        while _ts(d) < stop:
            key = d.strftime("%Y-%m-%d")
            rq = float((rev.get(key) or {}).get("quota") or 0)
            cq = float((cost.get(key) or {}).get("quota") or 0)
            n = int((cost.get(key) or {}).get("n") or 0)
            income = to_yuan(rq)
            spend = to_yuan(cq)
            rows.append([key, income, spend, income - spend, n])
            t_r += income
            t_c += spend
            t_n += n
            d += timedelta(days=1)
        total = ["合计", t_r, t_c, t_r - t_c, t_n]
        return rows, total

    def page_daily(self, s, qs):
        ym = self._month_arg(qs)
        rows, total = self._daily_rows(ym)
        body = [
            '<div class="toolbar">'
            '<form method="get" action="/finance/daily">'
            '<div><label for="month">月份</label>'
            '<input id="month" type="text" name="month" value="%s" placeholder="2026-10" size="10"></div>'
            '<button type="submit">查询</button></form>'
            '<a class="spacer" href="/finance/daily.csv?month=%s">导出 CSV</a>'
            "</div>" % (T.esc(ym), T.esc(urllib.parse.quote(ym))),
            T.table(
                ["日期", "收入（元）", "消费（元）", "毛利（元）", "调用次数"],
                [[r[0], y2(r[1]), y2(r[2]), y2(r[3]), r[4]] for r in rows]
                + [["合计", y2(total[1]), y2(total[2]), y2(total[3]), total[4]]],
                num_cols=(1, 2, 3, 4),
            ),
            T.footnote(
                "<b>收入</b>口径：top_ups 成功充值的额度 ÷ %s；<b>消费</b>口径：logs type=2 的额度 ÷ 同值。"
                % "{:,}".format(int(QUOTA_PER_UNIT)),
                "按天归属使用北京时间（UTC+8）的自然日，跨零点按调用完成时刻切分。",
            ),
        ]
        return self.send_html(200, T.page("按天明细 · %s" % ym, "".join(body), staff=s,
                                          active="daily", csrf=s["csrf"]))

    def export_daily(self, s, qs):
        ym = self._month_arg(qs)
        rows, total = self._daily_rows(ym)
        audit("export_daily", s["username"], ym, self._ip())
        out = [["日期", "收入（元）", "消费（元）", "毛利（元）", "调用次数"]]
        out += [[r[0], y2(r[1]), y2(r[2]), y2(r[3]), r[4]] for r in rows]
        out.append(["合计", y2(total[1]), y2(total[2]), y2(total[3]), total[4]])
        return self.send_csv("finance-daily-%s.csv" % ym, out)

    # ================================================================ 佣金提现台账
    #
    # 上游 new-api 只支持「返利转余额」，没有打款接口，所以这里做的是
    # 「申请 → 审核 → 线下打款 → 销账」的台账：真正的钱走银行/支付宝，
    # 本页只负责留痕、卡住越界金额、以及让每一步可追溯。

    WD_OK_MSG = {
        "new": "提现申请已登记，等待审核。",
        "approved": "已通过该申请，可继续标记打款。",
        "rejected": "已拒绝该申请。",
        "paid": "已标记为打款完成。",
        "dup": "该申请已经是目标状态，未做改动。",
    }

    def _wd_status_arg(self, qs, default="pending"):
        st = (qs.get("status") or [default])[0]
        return st if st in ("pending", "approved", "paid", "rejected", "all") else default

    def page_withdrawals(self, s, qs, err=None):
        status = self._wd_status_arg(qs)
        rows = wd_rows(status)
        bals, inflight = {}, {}
        try:
            bals = aff_balances([r["user_id"] for r in rows])
            inflight = inflight_cents()
        except PGError as e:
            err = err or ("余额查询失败，可提现余额暂不可用：%s" % e)
        pg_ok = bool(bals) or not rows

        table_rows = []
        for r in rows:
            wid = int(r["id"])
            uid = int(r["user_id"])
            aff = int((bals.get(uid) or {}).get("aff_quota") or 0)
            avail = y2(available_cents(uid, aff, inflight) / 100.0) if pg_ok else "—"
            st = r["status"]
            handled = "%s / %s" % (fmt_ts(r["handled_at"]), r["handler"] or "—") if r["handled_at"] else "—"
            info = ('<div>%s</div><div class="mono">%s</div>'
                    % (T.esc(r["real_name"] or "—"), T.esc(r["account"] or "—")))
            if st == "pending":
                ops = (
                    '<form method="post" action="/finance/withdrawals/%d/approve">%s'
                    '<button class="small" type="submit">通过</button></form>'
                    '<form method="post" action="/finance/withdrawals/%d/reject">%s'
                    '<input type="text" name="note" maxlength="200" placeholder="拒绝原因" required>'
                    '<button class="small ghost" type="submit">拒绝</button></form>'
                    % (wid, T.csrf_input(s["csrf"]), wid, T.csrf_input(s["csrf"]))
                )
            elif st == "approved":
                ops = (
                    '<form method="post" action="/finance/withdrawals/%d/paid">%s'
                    '<input type="text" name="note" maxlength="120" placeholder="打款流水号" required>'
                    '<button class="small" type="submit">标记已打款</button></form>'
                    % (wid, T.csrf_input(s["csrf"]))
                )
            else:
                ops = "—"
            table_rows.append([
                wid, r["username"] or "—",
                y2(int(r["amount_cents"]) / 100.0), avail,
                WD_METHOD.get(r["method"], r["method"]),
                info,
                T.badge(WD_STATUS.get(st, st), on=(st == "pending"), off_style=(st in WD_TERMINAL)),
                r["note"] or "—", fmt_ts(r["created_at"]), handled, ops,
            ])

        tabs = "".join(
            '<a href="/finance/withdrawals?status=%s"%s>%s</a> ' % (
                k, ' style="font-weight:600"' if k == status else "", label)
            for k, label in (("pending", "待处理"), ("approved", "已通过"),
                             ("paid", "已打款"), ("rejected", "已拒绝"), ("all", "全部"))
        )
        with sdb() as c:
            au = c.execute("SELECT * FROM audit WHERE action LIKE 'wd%'"
                           " ORDER BY id DESC LIMIT 50").fetchall()
        au_rows = [[fmt_ts(a["ts"]), a["staff"] or "—", a["action"], a["detail"] or "—"] for a in au]

        flash = self.WD_OK_MSG.get((qs.get("ok") or [""])[0])
        body = [
            ('<div class="notice err">%s</div>' % T.esc(err) if err else ""),
            '<div class="notice">上游 new-api 只支持「返利转余额」，没有打款接口。'
            '本页是<b>线下打款的台账</b>：审核通过后由财务用银行/支付宝实际转账，'
            '再回来标记「已打款」并填流水号。打款后请在上游把该笔返利转出或清零，'
            '否则 aff_quota 不会自动减少。</div>',
            '<div class="toolbar"><span>%s</span>'
            '<a class="spacer" href="/finance/withdrawals/new">＋ 新建提现申请</a>'
            '<a href="/finance/withdrawals.csv?status=%s">导出 CSV</a></div>'
            % (tabs, T.esc(urllib.parse.quote(status))),
            T.table(["编号", "用户", "申请金额（元）", "可提现余额（元）", "方式", "收款信息",
                     "状态", "备注", "申请时间", "处理", "操作"],
                    table_rows, num_cols=(2, 3), raw_cols=(5, 6, 10),
                    empty="该状态下没有提现申请"),
            "<h2>最近 50 条提现操作记录</h2>",
            T.table(["时间", "操作人", "动作", "对象"], au_rows, empty="暂无记录"),
            T.footnote(
                "<b>可提现余额</b> = 主库 users.aff_quota（推广返利，实时读取）− 台账中「待处理 + 已通过」的在途金额，"
                "按 1 元 = %s 额度换算。" % "{:,}".format(int(QUOTA_PER_UNIT)),
                "<b>状态机</b>：待处理 → 已通过 → 已打款；待处理 → 已拒绝。"
                "已打款与已拒绝是终态，不能回退，也不能把已通过的申请改成拒绝。",
                "金额校验在提交时用主库实时余额做，但<b>申请之后</b>用户仍可能在上游把返利转走；"
                "打款前请再核对一次主库余额。",
                "全流程写入运营台审计（who / when / what / target），管理员可在「审计日志」里查到。",
            ),
        ]
        return self.send_html(200, T.page("佣金提现", "".join(body), staff=s, active="withdrawals",
                                          csrf=s["csrf"], flash=flash))

    def page_withdrawal_new(self, s, qs, err=None, values=None, code=200):
        values = values or {}
        raw_uid = ((qs.get("user") or [""])[0] or "").strip()
        kw = ((qs.get("q") or [""])[0] or "").strip()[:64]
        head = '<p class="sub"><a href="/finance/withdrawals">← 返回台账</a></p>'
        err_html = ('<div class="notice err">%s</div>' % T.esc(err) if err else "")

        if not re.fullmatch(r"\d{1,19}", raw_uid):
            # 第一步：选用户。没有 JavaScript，所以用「搜索 → 点一行」两步走。
            users, inflight = [], {}
            try:
                users = search_aff_users(kw)
                inflight = inflight_cents()
            except PGError as e:
                err_html = '<div class="notice err">用户查询失败：%s</div>' % T.esc(str(e))
            rows = []
            for u in users:
                uid = int(u["id"])
                aff = int(u.get("aff_quota") or 0)
                rows.append([
                    uid, u.get("username") or "—", u.get("display_name") or "—",
                    y2(to_yuan(aff)),
                    y2(available_cents(uid, aff, inflight) / 100.0),
                    '<a href="/finance/withdrawals/new?user=%d">申请提现</a>' % uid,
                ])
            body = [
                head, err_html,
                '<div class="notice">先在主库里找到要提现的推广用户。'
                '「可申请余额」已扣掉台账里在途的申请金额。</div>',
                '<div class="toolbar"><form method="get" action="/finance/withdrawals/new">'
                '<div><label for="q">用户名 / 邮箱 / 显示名</label>'
                '<input id="q" type="search" name="q" value="%s" placeholder="输入关键词" size="30"></div>'
                '<button type="submit">搜索用户</button></form></div>' % T.esc(kw),
                T.table(["用户 ID", "用户名", "显示名", "返利余额（元）", "可申请余额（元）", "操作"],
                        rows, num_cols=(0, 3, 4), raw_cols=(5,), empty="没有匹配的用户"),
                T.footnote("返利余额取主库 users.aff_quota（new-api 的推广返利，可转余额）。"
                           "aff_history 是累计返利，仅供参考。"),
            ]
            return self.send_html(code, T.page("新建提现申请", "".join(body), staff=s,
                                               active="withdrawals", csrf=s["csrf"]))

        uid = int(raw_uid)
        try:
            b = aff_balances([uid]).get(uid)
            inflight = inflight_cents()
        except PGError as e:
            return self.page_withdrawals(s, {"status": ["all"]}, err="余额查询失败：%s" % e)
        if not b:
            return self.send_html(404, T.error_page(404, "用户不存在。", staff=s, csrf=s["csrf"]))
        aff = int(b.get("aff_quota") or 0)
        held = (inflight or {}).get(uid, 0)
        avail_cents = available_cents(uid, aff, inflight)
        method = values.get("method") or "bank"
        if method not in WD_METHOD:
            method = "bank"
        method_opts = "".join(
            '<option value="%s"%s>%s</option>' % (k, " selected" if k == method else "", v)
            for k, v in WD_METHOD.items()
        )
        body = [
            head, err_html,
            '<div class="panel"><h3>提现对象</h3><dl class="kv" style="margin-bottom:0">'
            "<dt>用户名</dt><dd>%s（ID %d）</dd>"
            "<dt>返利余额</dt><dd>%s 元（%s 额度）</dd>"
            "<dt>台账在途</dt><dd>%s 元</dd>"
            "<dt>可申请余额</dt><dd><b>%s 元</b></dd>"
            "</dl></div>" % (
                T.esc(b.get("username") or "—"), uid,
                y2(to_yuan(aff)), "{:,}".format(aff),
                y2(held / 100.0),
                y2(avail_cents / 100.0),
            ),
            '<div class="panel"><h3>申请信息</h3>'
            '<form method="post" action="/finance/withdrawals/new">%s'
            '<input type="hidden" name="user_id" value="%d">'
            '%s'
            '<div class="field"><label for="method">提现方式</label>'
            '<select id="method" name="method">%s</select></div>'
            '%s%s'
            '<div class="field"><label for="note">备注（可选）</label>'
            '<input id="note" type="text" name="note" maxlength="200" value="%s"></div>'
            '<div class="actions"><button type="submit">提交申请</button></div>'
            "</form></div>" % (
                T.csrf_input(s["csrf"]), uid,
                T.field("申请金额（元）", "amount", value=values.get("amount") or "",
                        required=True, placeholder="最多两位小数"),
                method_opts,
                T.field("收款账号", "account", value=values.get("account") or "",
                        required=True, placeholder="银行卡号 / 支付宝 / 微信号"),
                T.field("真实姓名", "real_name", value=values.get("real_name") or "",
                        required=True, placeholder="与收款账户一致"),
                T.esc(values.get("note") or ""),
            ),
            T.footnote("金额不得超过上面的可申请余额，提交时以主库实时余额为准复核。",
                       "本页只登记台账，不会自动打款，也不会改动主库数据。"),
        ]
        return self.send_html(code, T.page("新建提现申请", "".join(body), staff=s,
                                           active="withdrawals", csrf=s["csrf"]))

    def post_withdrawal_new(self, s):
        if not self.check_csrf(s):
            return
        f = self.form()
        raw_uid = (f.get("user_id") or "").strip()
        values = {k: (f.get(k) or "") for k in ("amount", "method", "account", "real_name", "note")}
        qs = {"user": [raw_uid]}
        if not re.fullmatch(r"\d{1,19}", raw_uid):
            return self.send_html(400, T.error_page(400, "请先选择要提现的用户。", staff=s,
                                                    csrf=s["csrf"]))
        uid = int(raw_uid)
        cents = parse_amount_cents(f.get("amount"))
        method = (f.get("method") or "").strip()
        account = _one_line(f.get("account") or "", 200)
        real_name = _one_line(f.get("real_name") or "", 100)
        note = _one_line(f.get("note") or "", 400)
        errs = []
        if cents is None:
            errs.append("金额请填 0.01 – 1,000,000 元之间的数字，最多两位小数。")
        if method not in WD_METHOD:
            errs.append("提现方式不合法。")
        if not account:
            errs.append("收款账号不能为空。")
        elif len(account) > 120:
            errs.append("收款账号最多 120 个字符。")
        if not real_name:
            errs.append("真实姓名不能为空。")
        elif len(real_name) > 40:
            errs.append("真实姓名最多 40 个字。")
        if len(note) > 200:
            errs.append("备注最多 200 个字。")

        try:
            b = aff_balances([uid]).get(uid)
            pg_failed = False
        except PGError as e:
            errs.append("余额查询失败：%s" % e)
            b, pg_failed = None, True
        if not pg_failed and b is None:
            return self.send_html(400, T.error_page(400, "用户不存在或已删除。", staff=s,
                                                    csrf=s["csrf"]))
        if b is not None and cents is not None:
            avail = available_cents(uid, b.get("aff_quota"), inflight_cents())
            if cents > avail:
                errs.append("申请金额 %s 元超过可提现余额 %s 元（返利余额 %s 元，在途已占用）。"
                            % (y2(cents / 100.0), y2(avail / 100.0),
                               y2(to_yuan(b.get("aff_quota")))))

        if errs:
            return self.page_withdrawal_new(s, qs, err="；".join(errs[:4]), values=values, code=400)

        now = int(time.time())
        with sdb() as c:
            cur = c.execute(
                "INSERT INTO withdrawal(user_id,username,amount_cents,method,account,real_name,"
                "status,note,created_at,handler) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (uid, (b.get("username") or ""), cents, method, account, real_name,
                 "pending", note, now, ""),
            )
            wid = int(cur.lastrowid)
        audit("wd_create", s["username"],
              "id=%d user=%d amount=%d method=%s" % (wid, uid, cents, method), self._ip())
        log("withdrawal created id=%d method=%s", wid, method)
        return self.redirect("/finance/withdrawals?ok=new")

    def post_withdrawal_action(self, s, wid, action):
        if not self.check_csrf(s):
            return
        target = {"approve": "approved", "reject": "rejected", "paid": "paid"}[action]
        note = _one_line(self.form().get("note") or "", 400)
        now = int(time.time())
        problem = None
        done = False
        with sdb() as c:
            r = c.execute("SELECT * FROM withdrawal WHERE id=?", (wid,)).fetchone()
        if r is None:
            return self.send_html(404, T.error_page(404, "提现申请不存在。", staff=s, csrf=s["csrf"]))
        cur = r["status"]
        if cur == target:
            # 已打款 / 已拒绝是终态：再来任何动作（哪怕是同一个）都算违规，
            # 免得「重复提交」被误读成一次新的处理，也避免悄悄改掉终态备注。
            if cur in WD_TERMINAL:
                audit("wd_deny", s["username"], "id=%d terminal=%s" % (wid, cur), self._ip())
                return self.send_html(409, T.error_page(
                    409, "该申请已是「%s」（终态），不能再做任何处理。" % WD_STATUS.get(cur, cur),
                    staff=s, csrf=s["csrf"]))
            return self.redirect("/finance/withdrawals?ok=dup&status=all")
        if (cur, target) not in WD_ALLOWED:
            problem = ("%s 状态不能变成「%s」。" % (
                WD_STATUS.get(cur, cur), WD_STATUS.get(target, target)) +
                ("已打款 / 已拒绝是终态，不能回退。" if cur in WD_TERMINAL else
                 "状态只能沿 待处理 → 已通过 → 已打款 前进。"))
        elif target == "rejected" and not note:
            problem = "拒绝必须填写原因。"
        elif target == "paid" and not note:
            problem = "标记已打款时必须填写打款流水号。"
        elif len(note) > 200:
            problem = "备注最多 200 个字。"

        if problem:
            audit("wd_deny", s["username"], "id=%d %s->%s" % (wid, cur, target), self._ip())
            return self.send_html(409, T.error_page(
                409, "%s（当前状态：%s）" % (problem, WD_STATUS.get(cur, cur)),
                staff=s, csrf=s["csrf"]))

        new_note = r["note"] or ""
        if target == "rejected":
            new_note = note
        elif target == "paid":
            new_note = ("流水号：%s" % note) + (" · " + new_note if new_note else "")
        new_note = new_note[:200]
        with sdb() as c:
            cur2 = c.execute(
                "UPDATE withdrawal SET status=?, note=?, handled_at=?, handler=?"
                " WHERE id=? AND status=?",
                (target, new_note, now, s["username"][:64], wid, cur),
            ).rowcount
            done = cur2 == 1
        if not done:
            return self.send_html(409, T.error_page(
                409, "该申请刚刚被其他人处理过，请刷新后再看。", staff=s, csrf=s["csrf"]))
        audit("wd_%s" % ("approve" if target == "approved" else
                         "reject" if target == "rejected" else "paid"),
              s["username"], "id=%d amount=%d" % (wid, int(r["amount_cents"])), self._ip())
        return self.redirect("/finance/withdrawals?ok=%s&status=%s" % (
            "approved" if target == "approved" else
            "rejected" if target == "rejected" else "paid", "all"))

    def export_withdrawals(self, s, qs):
        status = self._wd_status_arg(qs, "all")
        rows = wd_rows(status)
        audit("wd_export", s["username"], "status=%s n=%d" % (status, len(rows)), self._ip())
        out = [["编号", "用户 ID", "用户名", "申请金额（元）", "方式", "收款账号", "真实姓名",
                "状态", "备注", "申请时间", "处理时间", "处理人"]]
        for r in rows:
            out.append([
                int(r["id"]), int(r["user_id"]), r["username"] or "",
                y2(int(r["amount_cents"]) / 100.0), WD_METHOD.get(r["method"], r["method"]),
                r["account"] or "", r["real_name"] or "",
                WD_STATUS.get(r["status"], r["status"]), r["note"] or "",
                fmt_ts(r["created_at"]), fmt_ts(r["handled_at"]), r["handler"] or "",
            ])
        return self.send_csv("withdrawals-%s.csv" % status, out, sanitize=True)


    # ================================================================ 月度对账

    def _report_data(self, ym):
        b = month_bounds(ym) or month_bounds(this_month())
        start, end, _ = b
        rev = pg_one(
            """
            SELECT coalesce(sum(amount), 0) AS quota,
                   coalesce(sum(money), 0)  AS money,
                   count(*) AS n
            FROM top_ups
            WHERE coalesce(status, '') IN ('success', '')
              AND coalesce(nullif(complete_time, 0), create_time) >= :'start'::bigint
              AND coalesce(nullif(complete_time, 0), create_time) <  :'end'::bigint
            """,
            start=start, end=end,
        )
        cost = pg_one(
            """
            SELECT coalesce(sum(quota), 0) AS quota, count(*) AS n
            FROM logs
            WHERE type = 2 AND created_at >= :'start'::bigint AND created_at < :'end'::bigint
            """,
            start=start, end=end,
        )
        by_ch = cost_by_channel(start, end)
        try:
            names = channel_names()
        except PGError:
            names = {}
        rev_days = {r["d"]: r for r in revenue_by_day(start, end)}
        cost_days = {r["d"]: r for r in cost_by_day(start, end)}
        return {
            "ym": ym, "start": start, "end": end,
            "rev": rev, "cost": cost, "by_channel": by_ch, "names": names,
            "rev_days": rev_days, "cost_days": cost_days,
        }

    @staticmethod
    def _channels_table(data):
        names, total_cost = data["names"], float(data["cost"].get("quota") or 0)
        rows = []
        for r in data["by_channel"]:
            cid = int(r["cid"] or 0)
            ch = names.get(cid) or {}
            name = ch.get("name") or ("未归属" if cid == 0 else "渠道 #%d" % cid)
            q = float(r["quota"] or 0)
            share = ("%.1f%%" % (q / total_cost * 100)) if total_cost > 0 else "—"
            rows.append([name, cid, int(r["n"] or 0), int(q), y2(to_yuan(q)), share])
        return rows

    def page_report(self, s, qs):
        ym = self._month_arg(qs)
        d = self._report_data(ym)
        income = to_yuan(d["rev"].get("quota"))
        cash = float(d["rev"].get("money") or 0)
        cost = to_yuan(d["cost"].get("quota"))
        profit = income - cost
        margin = ("%.1f%%" % (profit / income * 100)) if income > 0 else "—"

        ch_rows = self._channels_table(d)
        day_rows = []
        cur = datetime.fromtimestamp(d["start"], CN)
        stop = min(d["end"], day_start() + 86400)   # 只画到今天，不出现未来日期
        while _ts(cur) < stop:
            key = cur.strftime("%Y-%m-%d")
            rq = float((d["rev_days"].get(key) or {}).get("quota") or 0)
            cq = float((d["cost_days"].get(key) or {}).get("quota") or 0)
            day_rows.append([key, y2(to_yuan(rq)), y2(to_yuan(cq)), y2(to_yuan(rq - cq)),
                             int((d["cost_days"].get(key) or {}).get("n") or 0)])
            cur += timedelta(days=1)

        body = [
            '<div class="toolbar">'
            '<form method="get" action="/report">'
            '<div><label for="month">月份</label>'
            '<input id="month" type="text" name="month" value="%s" placeholder="2026-10" size="10"></div>'
            '<button type="submit">生成报表</button></form>'
            '<a class="spacer" href="/report.csv?month=%s">导出 CSV</a>'
            "</div>" % (T.esc(ym), T.esc(urllib.parse.quote(ym))),
            T.cards([
                ("收入（元）", y2(income), "订单实收 %s · %d 笔" % (y2(cash), int(d["rev"].get("n") or 0))),
                ("渠道成本（元）", y2(cost), "%d 次调用 · 上游成本近似" % int(d["cost"].get("n") or 0)),
                ("毛利（元）", y2(profit), "收入 − 渠道成本"),
                ("毛利率", margin, "未计固定成本与人力"),
            ]),
            "<h2>按渠道</h2>",
            T.table(["渠道", "渠道 ID", "调用次数", "额度", "成本（元）", "占比"],
                    [[r[0], r[1], r[2], "{:,}".format(r[3]), r[4], r[5]] for r in ch_rows],
                    num_cols=(1, 2, 3, 4, 5), empty="该月无调用"),
            "<h2>按天</h2>",
            T.table(["日期", "收入（元）", "成本（元）", "毛利（元）", "调用次数"], day_rows,
                    num_cols=(1, 2, 3, 4)),
            T.footnote(
                "<b>换算口径</b>：1 单位货币 = %s 额度（QUOTA_PER_UNIT，可经环境变量覆盖）。"
                % "{:,}".format(int(QUOTA_PER_UNIT)),
                "<b>收入</b> = 该月 top_ups 成功充值的 amount 合计 ÷ %s；"
                "同时列出订单表里的实收金额 money 供核对。" % "{:,}".format(int(QUOTA_PER_UNIT)),
                "<b>渠道成本</b> = 该月 logs（type=2）按 channel_id 聚合的 quota 合计 ÷ %s，"
                "是「上游成本口径」的近似：不含上游赠送额度、失败重试与阶梯返点。" % "{:,}".format(int(QUOTA_PER_UNIT)),
                "<b>毛利</b> = 收入 − 渠道成本，为经营粗算口径，不可直接作为纳税申报数据。",
            ),
        ]
        return self.send_html(200, T.page("月度对账 · %s" % ym, "".join(body), staff=s,
                                          active="report", csrf=s["csrf"]))

    def export_report(self, s, qs):
        ym = self._month_arg(qs)
        d = self._report_data(ym)
        audit("export_report", s["username"], ym, self._ip())
        income = to_yuan(d["rev"].get("quota"))
        cash = float(d["rev"].get("money") or 0)
        cost = to_yuan(d["cost"].get("quota"))
        out = [["维度", "项目", "额度", "金额（元）", "笔数"]]
        out.append(["汇总", "收入（额度折算）", int(d["rev"].get("quota") or 0), y2(income),
                    int(d["rev"].get("n") or 0)])
        out.append(["汇总", "订单实收", "", y2(cash), int(d["rev"].get("n") or 0)])
        out.append(["汇总", "渠道成本", int(d["cost"].get("quota") or 0), y2(cost),
                    int(d["cost"].get("n") or 0)])
        out.append(["汇总", "毛利", "", y2(income - cost), ""])
        out.append(["汇总", "换算口径", "1 元 = %d 额度" % int(QUOTA_PER_UNIT), "", ""])
        for r in self._channels_table(d):
            out.append(["渠道", r[0], r[3], r[4], r[2]])
        cur = datetime.fromtimestamp(d["start"], CN)
        stop = min(d["end"], day_start() + 86400)   # 只画到今天，不出现未来日期
        while _ts(cur) < stop:
            key = cur.strftime("%Y-%m-%d")
            rq = float((d["rev_days"].get(key) or {}).get("quota") or 0)
            cq = float((d["cost_days"].get(key) or {}).get("quota") or 0)
            out.append(["按天", key, int(rq - cq), y2(to_yuan(rq - cq)),
                        int((d["cost_days"].get(key) or {}).get("n") or 0)])
            cur += timedelta(days=1)
        return self.send_csv("report-%s.csv" % ym, out)

    # ================================================================ 客服

    def page_support(self, s, qs, err=None):
        kw = ((qs.get("q") or [""])[0] or "").strip()[:64]
        rows = []
        if kw:
            try:
                rows = search_users(kw)
            except PGError as e:
                err = str(e)
        table_rows = []
        for u in rows:
            st = int(u.get("status") or 1)
            table_rows.append([
                u["id"],
                '<a href="/support/user/%d">%s</a>' % (int(u["id"]), T.esc(u["username"])),
                u.get("display_name") or "—",
                y2(to_yuan(u.get("quota"))),
                u.get("grp") or "default",
                fmt_ts(u.get("created_at")),
                T.badge(USER_STATUS.get(st, str(st)), on=(st == 1), off_style=(st != 1)),
            ])
        body = [
            ('<div class="notice err">查询失败：%s</div>' % T.esc(err) if err else ""),
            '<div class="toolbar"><form method="get" action="/support">'
            '<div><label for="q">用户名 / 邮箱 / 显示名</label>'
            '<input id="q" type="search" name="q" value="%s" placeholder="输入关键词" size="30"></div>'
            '<button type="submit">搜索</button></form></div>' % T.esc(kw),
            T.table(["ID", "用户名", "显示名", "余额（元）", "分组", "注册时间", "状态"],
                    table_rows, num_cols=(0, 3), raw_cols=(1, 6),
                    empty="没有匹配的用户" if kw else "输入关键词后搜索"),
            T.footnote("本页只展示账号基础信息与余额，不展示邮箱、密码、令牌、渠道与成本数据。",
                       "余额按 1 元 = %s 额度换算。" % "{:,}".format(int(QUOTA_PER_UNIT))),
        ]
        return self.send_html(200, T.page("用户查询", "".join(body), staff=s, active="support",
                                          csrf=s["csrf"]))

    def page_user(self, s, raw_id, err=None):
        if not re.fullmatch(r"\d{1,19}", raw_id or ""):
            return self.send_html(404, T.error_page(404, "用户不存在。", staff=s, csrf=s["csrf"]))
        try:
            u = user_detail(raw_id)
            logs = user_recent_logs(raw_id, 20) if u else []
        except PGError as e:
            return self.send_html(200, T.page("用户详情", '<div class="notice err">查询失败：%s</div>'
                                              % T.esc(str(e)), staff=s, active="support", csrf=s["csrf"]))
        if not u:
            return self.send_html(404, T.error_page(404, "用户不存在。", staff=s, csrf=s["csrf"]))
        audit("view_user", s["username"], "id=%s" % raw_id, self._ip())
        st = int(u.get("status") or 1)
        log_rows = []
        for r in logs:
            log_rows.append([
                fmt_ts(r.get("created_at")),
                r.get("model_name") or "—",
                int(r.get("prompt_tokens") or 0),
                int(r.get("completion_tokens") or 0),
                int(r.get("quota") or 0),
                "%.1fs" % (float(r.get("use_time") or 0) / 1000.0),
            ])
        body = [
            '<p class="sub"><a href="/support">← 返回搜索</a></p>',
            '<div class="panel"><h3>账号信息</h3><dl class="kv">'
            "<dt>用户 ID</dt><dd class=\"mono\">%d</dd>"
            "<dt>用户名</dt><dd>%s</dd>"
            "<dt>显示名</dt><dd>%s</dd>"
            "<dt>余额</dt><dd>%s 元（%s 额度）</dd>"
            "<dt>分组</dt><dd>%s</dd>"
            "<dt>状态</dt><dd>%s</dd>"
            "<dt>注册时间</dt><dd>%s</dd>"
            "<dt>最近登录</dt><dd>%s</dd>"
            "</dl></div>" % (
                int(u["id"]), T.esc(u["username"]), T.esc(u.get("display_name") or "—"),
                y2(to_yuan(u.get("quota"))), "{:,}".format(int(u.get("quota") or 0)),
                T.esc(u.get("grp") or "default"),
                T.badge(USER_STATUS.get(st, str(st)), on=(st == 1), off_style=(st != 1)),
                fmt_ts(u.get("created_at")), fmt_ts(u.get("last_login_at")),
            ),
            "<h2>最近 20 条调用</h2>",
            T.table(["时间", "模型", "输入 Token", "输出 Token", "额度", "耗时"], log_rows,
                    num_cols=(2, 3, 4, 5), empty="该用户还没有调用记录"),
            T.footnote("按调用时间倒序；不展示渠道、成本与任何金额汇总。"),
        ]
        return self.send_html(200, T.page("用户 · %s" % u["username"], "".join(body), staff=s,
                                          active="support", csrf=s["csrf"]))

    # ================================================================ 工单（内部）

    def page_tickets(self, s, qs):
        status = (qs.get("status") or ["open"])[0]
        if status not in ("open", "answered", "closed", "all"):
            status = "open"
        sql = ("SELECT t.id, t.ticket_no, t.username, t.subject, t.status, t.created_at, t.updated_at,"
               " (SELECT count(*) FROM ticket_msg m WHERE m.ticket_id=t.id) AS nmsg"
               " FROM ticket t")
        args = ()
        if status != "all":
            sql += " WHERE t.status=?"
            args = (status,)
        sql += " ORDER BY t.updated_at DESC LIMIT 100"
        with sdb() as c:
            rows = c.execute(sql, args).fetchall()
        table_rows = [
            ['<a href="/tickets/%d">%s</a>' % (int(r["id"]), T.esc(r["ticket_no"])),
             r["username"], r["subject"] or "—",
             T.badge(TICKET_STATUS.get(r["status"], r["status"]),
                     on=(r["status"] == "open"), off_style=(r["status"] == "closed")),
             int(r["nmsg"]), fmt_ts(r["created_at"]), fmt_ts(r["updated_at"])]
            for r in rows
        ]
        tabs = "".join(
            '<a href="/tickets?status=%s"%s>%s</a> ' % (
                k, ' style="font-weight:600"' if k == status else "", label)
            for k, label in (("open", "待处理"), ("answered", "已回复"), ("closed", "已关闭"), ("all", "全部"))
        )
        body = [
            '<div class="toolbar"><span>%s</span></div>' % tabs,
            T.table(["工单号", "提交账号", "标题", "状态", "消息", "创建时间", "最后更新"],
                    table_rows, num_cols=(4,), raw_cols=(0, 3), empty="没有工单"),
        ]
        return self.send_html(200, T.page("工单", "".join(body), staff=s, active="tickets",
                                          csrf=s["csrf"]))

    def page_ticket(self, s, raw_id, err=None):
        if not re.fullmatch(r"\d{1,19}", raw_id or ""):
            return self.send_html(404, T.error_page(404, "工单不存在。", staff=s, csrf=s["csrf"]))
        with sdb() as c:
            t = c.execute("SELECT * FROM ticket WHERE id=?", (int(raw_id),)).fetchone()
            msgs = c.execute("SELECT * FROM ticket_msg WHERE ticket_id=? ORDER BY id",
                             (int(raw_id),)).fetchall() if t else []
        if not t:
            return self.send_html(404, T.error_page(404, "工单不存在。", staff=s, csrf=s["csrf"]))
        audit("view_ticket", s["username"], "id=%s" % raw_id, self._ip())
        msgs_html = "".join(
            '<div class="msg%s"><div class="meta">%s · %s</div><div class="wrap">%s</div></div>'
            % (" staff" if m["author"] == "staff" else "",
               "客服" if m["author"] == "staff" else "用户", fmt_ts(m["created_at"]),
               T.esc(m["body"]))
            for m in msgs
        ) or '<div class="empty">还没有消息</div>'
        closed = t["status"] == "closed"
        body = [
            '<p class="sub"><a href="/tickets">← 返回列表</a></p>',
            '<div class="panel"><dl class="kv">'
            "<dt>工单号</dt><dd class=\"mono\">%s</dd>"
            "<dt>提交账号</dt><dd>%s</dd>"
            "<dt>联系方式</dt><dd>%s</dd>"
            "<dt>标题</dt><dd>%s</dd>"
            "<dt>状态</dt><dd>%s</dd>"
            "<dt>创建时间</dt><dd>%s</dd>"
            "</dl></div>" % (
                T.esc(t["ticket_no"]), T.esc(t["username"]), T.esc(t["contact"]),
                T.esc(t["subject"] or "—"),
                T.badge(TICKET_STATUS.get(t["status"], t["status"]),
                        on=(t["status"] == "open"), off_style=closed),
                fmt_ts(t["created_at"]),
            ),
            "<h2>对话</h2>", msgs_html,
            ('<div class="notice">该工单已关闭，如需继续沟通请让用户新开工单。</div>' if closed else
             '<div class="panel"><h3>回复</h3>'
             '<form method="post" action="/tickets/%d/reply">%s'
             '<div class="field"><label for="body">回复内容</label>'
             '<textarea id="body" name="body" maxlength="4000" required></textarea></div>'
             '<div class="actions"><button type="submit">发送回复</button></div>'
             "</form></div>"
             '<form method="post" action="/tickets/%d/close">%s'
             '<button class="ghost" type="submit">关闭工单</button></form>'
             % (int(t["id"]), T.csrf_input(s["csrf"]), int(t["id"]), T.csrf_input(s["csrf"]))),
        ]
        return self.send_html(200, T.page("工单 %s" % t["ticket_no"], "".join(body), staff=s,
                                          active="tickets", csrf=s["csrf"]))

    def post_ticket_staff(self, s, tid, action):
        if not self.check_csrf(s):
            return
        now = int(time.time())
        missing, done = False, False
        with sdb() as c:
            t = c.execute("SELECT id, status FROM ticket WHERE id=?", (tid,)).fetchone()
            if t is None:
                missing = True
            elif action == "reply":
                body_text = (self.form().get("body") or "").strip()
                if body_text:
                    c.execute("INSERT INTO ticket_msg(ticket_id,author,name,body,created_at)"
                              " VALUES(?,?,?,?,?)",
                              (tid, "staff", s["username"], body_text[:4000], now))
                    if t["status"] != "closed":
                        c.execute("UPDATE ticket SET status='answered', updated_at=? WHERE id=?",
                                  (now, tid))
                    else:
                        c.execute("UPDATE ticket SET updated_at=? WHERE id=?", (now, tid))
                    done = True
            else:
                c.execute("UPDATE ticket SET status='closed', updated_at=? WHERE id=?", (now, tid))
                done = True
        if missing:
            return self.send_html(404, T.error_page(404, "工单不存在。", staff=s, csrf=s["csrf"]))
        if done:
            audit("ticket_%s" % action, s["username"], "id=%d" % tid, self._ip())
        return self.redirect("/tickets/%d" % tid)

    # ================================================================ 工单（公开）

    def page_ticket_new(self, qs, err=None):
        body = (
            '<div class="authbox" style="max-width:520px">'
            "<h1>提交工单</h1>"
            '<p class="sub">提交后会生成工单号与校验码，请截图保存；凭这两项可查询进度，无需登录。</p>'
            + ('<div class="notice err">%s</div>' % T.esc(err) if err else "")
            + '<form method="post" action="/ticket/new">'
            + T.field("账号名", "username", required=True, placeholder="你在本站使用的用户名")
            + T.field("联系方式", "contact", required=True, placeholder="邮箱或手机号，便于我们回访")
            + T.field("标题", "subject", placeholder="一句话概括问题（可不填）")
            + '<div class="field"><label for="body">问题描述</label>'
            '<textarea id="body" name="body" maxlength="4000" required '
            'placeholder="遇到什么现象、什么时候开始、错误提示原文"></textarea></div>'
            "<button type=\"submit\">提交工单</button></form>"
            '<p class="sub" style="margin:14px 0 0">已有工单？'
            '<a href="/ticket/query">按工单号查询</a></p>'
            "</div>"
        )
        return self.send_html(200, T.page("提交工单", body))

    def post_ticket_new(self):
        f = self.form()
        username = (f.get("username") or "").strip()[:64]
        contact = (f.get("contact") or "").strip()[:120]
        subject = (f.get("subject") or "").strip()[:120]
        text = (f.get("body") or "").strip()[:4000]
        ip = self._ip()
        if not username or not contact or not text:
            return self.page_ticket_new(None, err="账号名、联系方式和问题描述都必须填写。")
        now = int(time.time())
        with sdb() as c:
            n = c.execute("SELECT count(*) AS n FROM ticket WHERE ip=? AND created_at>?",
                          (ip, now - 3600)).fetchone()["n"]
            if n >= 5:
                return self.page_ticket_new(None, err="同一来源一小时内最多提交 5 张工单。")
        alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
        code = "".join(secrets.choice(alphabet) for _ in range(8))
        code_hash = hashlib.sha256(code.encode()).hexdigest()
        no, tid = None, None
        for _ in range(5):
            cand = "T" + "".join(secrets.choice(alphabet) for _ in range(10))
            try:
                with sdb() as c:
                    cur = c.execute(
                        "INSERT INTO ticket(ticket_no,code_hash,username,contact,subject,status,ip,"
                        "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (cand, code_hash, username, contact, subject, "open", ip, now, now),
                    )
                    tid = cur.lastrowid
                    c.execute("INSERT INTO ticket_msg(ticket_id,author,name,body,created_at)"
                              " VALUES(?,?,?,?,?)", (tid, "user", username, text, now))
                no = cand
                break
            except sqlite3.IntegrityError:
                continue
        if not no:
            return self.page_ticket_new(None, err="工单创建失败，请稍后重试。")
        log("ticket created")
        body = (
            '<div class="panel">'
            "<h3>工单已提交</h3>"
            '<dl class="kv" style="margin-bottom:0">'
            "<dt>工单号</dt><dd class=\"mono\">%s</dd>"
            "<dt>校验码</dt><dd class=\"mono\">%s</dd>"
            "</dl></div>"
            '<div class="notice">请立即保存工单号与校验码——校验码只在此页显示一次，'
            "丢失后需要重新提交工单。</div>"
            '<p><a href="/ticket/%s?c=%s">查看工单进度</a></p>'
            % (T.esc(no), T.esc(code), T.esc(urllib.parse.quote(no)), T.esc(urllib.parse.quote(code)))
        )
        return self.send_html(200, T.page("工单已提交", body))

    def page_ticket_view(self, no, qs):
        if no == "query":
            n = (qs.get("no") or [""])[0].strip()
            c = (qs.get("c") or [""])[0].strip()
            if n and c:
                return self.redirect("/ticket/%s?c=%s"
                                     % (urllib.parse.quote(n), urllib.parse.quote(c)))
            return self.page_ticket_query()
        code = (qs.get("c") or [""])[0]
        if not re.fullmatch(r"T[0-9A-Z]{10}", no or "") or not code:
            return self.send_html(404, T.error_page(404, "工单不存在或校验码不正确。"))
        with sdb() as c:
            t = c.execute("SELECT * FROM ticket WHERE ticket_no=?", (no,)).fetchone()
            if not t or not hmac.compare_digest(hashlib.sha256(code.encode()).hexdigest(),
                                                t["code_hash"]):
                return self.send_html(404, T.error_page(404, "工单不存在或校验码不正确。"))
            msgs = c.execute("SELECT * FROM ticket_msg WHERE ticket_id=? ORDER BY id",
                             (int(t["id"]),)).fetchall()
        msgs_html = "".join(
            '<div class="msg%s"><div class="meta">%s · %s</div><div class="wrap">%s</div></div>'
            % (" staff" if m["author"] == "staff" else "",
               "客服" if m["author"] == "staff" else "我", fmt_ts(m["created_at"]),
               T.esc(m["body"]))
            for m in msgs
        ) or '<div class="empty">还没有消息</div>'
        closed = t["status"] == "closed"
        reply = "" if closed else (
            '<div class="panel" style="margin-top:20px"><h3>补充说明</h3>'
            '<form method="post" action="/ticket/%s/reply">'
            '<input type="hidden" name="c" value="%s">'
            '<div class="field"><label for="body">追加内容</label>'
            '<textarea id="body" name="body" maxlength="4000" required></textarea></div>'
            '<button type="submit">提交</button></form></div>'
            % (T.esc(no), T.esc(code))
        )
        body = (
            '<div class="panel"><dl class="kv" style="margin-bottom:0">'
            "<dt>工单号</dt><dd class=\"mono\">%s</dd>"
            "<dt>标题</dt><dd>%s</dd>"
            "<dt>状态</dt><dd>%s</dd>"
            "<dt>提交时间</dt><dd>%s</dd>"
            "</dl></div>" % (
                T.esc(t["ticket_no"]), T.esc(t["subject"] or "—"),
                T.badge(TICKET_STATUS.get(t["status"], t["status"]),
                        on=(t["status"] == "open"), off_style=closed),
                fmt_ts(t["created_at"]),
            ) + msgs_html + reply
        )
        return self.send_html(200, T.page("工单 %s" % no, body))

    def page_ticket_query(self, err=None):
        body = (
            '<div class="authbox" style="max-width:420px">'
            "<h1>查询工单</h1>"
            '<p class="sub">输入工单号与提交时拿到的校验码。</p>'
            + ('<div class="notice err">%s</div>' % T.esc(err) if err else "")
            + '<form method="get" action="/ticket/query">'
            '<div class="field"><label for="no">工单号</label>'
            '<input id="no" type="text" name="no" required placeholder="T 开头的 11 位"></div>'
            '<div class="field"><label for="c">校验码</label>'
            '<input id="c" type="text" name="c" required placeholder="8 位"></div>'
            '<button type="submit">查询</button></form></div>'
        )
        return self.send_html(200, T.page("查询工单", body))

    def post_ticket_reply_public(self, no):
        f = self.form()
        code = (f.get("c") or "").strip()
        text = (f.get("body") or "").strip()[:4000]
        if not re.fullmatch(r"T[0-9A-Z]{10}", no or "") or not code or not text:
            return self.send_html(404, T.error_page(404, "工单不存在或校验码不正确。"))
        with sdb() as c:
            t = c.execute("SELECT * FROM ticket WHERE ticket_no=?", (no,)).fetchone()
            if not t or not hmac.compare_digest(hashlib.sha256(code.encode()).hexdigest(),
                                                t["code_hash"]):
                return self.send_html(404, T.error_page(404, "工单不存在或校验码不正确。"))
            if t["status"] == "closed":
                return self.redirect("/ticket/%s?c=%s" % (no, urllib.parse.quote(code)))
            now = int(time.time())
            c.execute("INSERT INTO ticket_msg(ticket_id,author,name,body,created_at) VALUES(?,?,?,?,?)",
                      (int(t["id"]), "user", t["username"], text, now))
            c.execute("UPDATE ticket SET updated_at=?, status=? WHERE id=?",
                      (now, "open" if t["status"] == "answered" else t["status"], int(t["id"])))
        return self.redirect("/ticket/%s?c=%s" % (no, urllib.parse.quote(code)))

    # ================================================================ 管理员

    def page_admin(self, s, qs, msg=None, err=None):
        with sdb() as c:
            rows = c.execute("SELECT * FROM staff ORDER BY id").fetchall()
        table_rows = []
        for r in rows:
            is_self = int(r["id"]) == s["id"]
            actions = []
            if not is_self:
                actions.append(
                    '<form method="post" action="/admin/%d/toggle">%s'
                    '<button class="small ghost" type="submit">%s</button></form>'
                    % (int(r["id"]), T.csrf_input(s["csrf"]),
                       "停用" if r["enabled"] else "启用")
                )
            actions.append(
                '<form method="post" action="/admin/%d/reset">%s'
                '<input type="password" name="password" placeholder="新密码" '
                'style="width:150px;display:inline-block;margin-right:6px;font-size:12px;padding:3px 7px">'
                '<button class="small ghost" type="submit">重置</button></form>' % (int(r["id"]), T.csrf_input(s["csrf"]))
            )
            table_rows.append([
                int(r["id"]), r["username"],
                T.badge(ROLE_LABEL.get(r["role"], r["role"]), on=True),
                T.badge("启用" if r["enabled"] else "已停用", on=bool(r["enabled"]),
                        off_style=not bool(r["enabled"])),
                fmt_ts(r["created_at"]), fmt_ts(r["last_login"]),
                '<div class="actions">%s</div>' % "".join(actions),
            ])
        body = [
            '<div class="notice">员工账号与主库完全隔离：运营台只持有主库的只读账号，'
            "任何操作都不会改动计费、用户或渠道数据。</div>",
            T.table(["ID", "用户名", "角色", "状态", "创建时间", "最近登录", "操作"],
                    table_rows, raw_cols=(2, 3, 6)),
            "<h2>新建员工</h2>",
            '<div class="panel"><form method="post" action="/admin/new">%s'
            '<div class="row">'
            '<div class="field grow" style="flex:1 1 180px;margin:0"><label for="u">用户名</label>'
            '<input id="u" type="text" name="username" required placeholder="3–32 位"></div>'
            '<div class="field grow" style="flex:0 0 150px;margin:0"><label for="r">角色</label>'
            '<select id="r" name="role"><option value="finance">财务</option>'
            '<option value="support">客服</option><option value="admin">管理员</option></select></div>'
            '<div class="field grow" style="flex:1 1 220px;margin:0"><label for="p">初始密码</label>'
            '<input id="p" type="password" name="password" required '
            'placeholder="≥12 位，含大小写/数字/符号"></div>'
            '<button type="submit">创建</button></div></form></div>' % T.csrf_input(s["csrf"]),
            T.footnote(
                "<b>财务</b>只能看账（收入、消费、发票、对账）；"
                "<b>客服</b>只能看用户与工单，看不到任何金额汇总、渠道与成本；"
                "<b>管理员</b>可建、停用员工并重置密码。",
                "运营台自身也做了审计：登录、越权尝试、导出、查看用户与工单都会留痕，见「审计日志」。",
                "初始密码请通过安全渠道转交，并请员工首次登录后立即到「改密码」修改。",
            ),
        ]
        return self.send_html(200, T.page("员工管理", "".join(body), staff=s, active="admin",
                                          csrf=s["csrf"], flash=msg or err,
                                          flash_err=bool(err)))

    def post_admin_new(self, s):
        if not self.check_csrf(s):
            return
        f = self.form()
        username = (f.get("username") or "").strip()
        role = f.get("role") or ""
        pw = f.get("password") or ""
        if not USERNAME_RE.fullmatch(username):
            return self.page_admin(s, None, err="用户名格式不合法。")
        if role not in ("finance", "support", "admin"):
            return self.page_admin(s, None, err="角色不合法。")
        bad = password_problem(pw, username)
        if bad:
            return self.page_admin(s, None, err=bad)
        created, dup = False, False
        try:
            with sdb() as c:
                c.execute("INSERT INTO staff(username,pass_hash,role,created_at,enabled)"
                          " VALUES(?,?,?,?,1)", (username, hash_password(pw), role, int(time.time())))
            created = True
        except sqlite3.IntegrityError:
            dup = True
        if dup:
            return self.page_admin(s, None, err="该用户名已存在。")
        audit("staff_create", s["username"], "role=%s" % role, self._ip())
        log("staff created role=%s", role)
        return self.page_admin(s, None, msg="员工 %s 已创建。" % username)

    def post_admin_action(self, s, tid, action):
        if not self.check_csrf(s):
            return
        # 先在事务里算完结果，再退出事务渲染页面：SQLite 的连接看不到未提交的写入
        msg = err = None
        todo = None   # 审计在事务外写，避免两条连接互相等锁
        with sdb() as c:
            r = c.execute("SELECT * FROM staff WHERE id=?", (tid,)).fetchone()
            if r is None:
                err = "员工不存在。"
            elif action == "toggle":
                if tid == s["id"]:
                    err = "不能停用自己的账号。"
                else:
                    new = 0 if r["enabled"] else 1
                    if new == 0 and r["role"] == "admin":
                        n = c.execute("SELECT count(*) AS n FROM staff WHERE role='admin' AND enabled=1"
                                      ).fetchone()["n"]
                        if n <= 1:
                            err = "至少要保留一个启用状态的管理员。"
                    if err is None:
                        c.execute("UPDATE staff SET enabled=? WHERE id=?", (new, tid))
                        c.execute("DELETE FROM session WHERE staff_id=?", (tid,))
                        todo = ("staff_toggle", "id=%d enabled=%d" % (tid, new))
                        msg = "已%s该账号。" % ("启用" if new else "停用")
            else:
                pw = self.form().get("password") or ""
                bad = password_problem(pw, r["username"])
                if bad:
                    err = bad
                else:
                    c.execute("UPDATE staff SET pass_hash=? WHERE id=?", (hash_password(pw), tid))
                    c.execute("DELETE FROM session WHERE staff_id=?", (tid,))
                    todo = ("staff_reset", "id=%d" % tid)
                    msg = "已重置 %s 的密码，其现有会话已失效。" % r["username"]
        if todo:
            audit(todo[0], s["username"], todo[1], self._ip())
        return self.page_admin(s, None, msg=msg, err=err)

    def page_audit(self, s):
        with sdb() as c:
            rows = c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 300").fetchall()
        table_rows = [[fmt_ts(r["ts"]), r["staff"] or "—", r["action"], r["detail"] or "—", r["ip"]]
                      for r in rows]
        body = [
            T.table(["时间", "操作人", "动作", "对象", "来源 IP"], table_rows,
                    empty="暂无审计记录"),
            T.footnote("审计只记录动作与对象 ID，不记录口令、令牌或用户明细正文。",
                       "越权尝试（deny）与 CSRF 校验失败都会记入，便于排查账号异常。"),
        ]
        return self.send_html(200, T.page("审计日志", "".join(body), staff=s, active="audit",
                                          csrf=s["csrf"]))

    # ================================================================ 品牌设置（营销站）

    def _brand_values(self, cfg):
        theme = cfg.get("theme") if isinstance(cfg.get("theme"), dict) else {}
        colors = cfg.get("colors") if isinstance(cfg.get("colors"), dict) else {}
        color = (theme.get("accent") or colors.get("accent") or "#8C6A2F")
        if not HEX_RE.fullmatch(color):
            color = "#8C6A2F"
        slides = cfg.get("carousel") if isinstance(cfg.get("carousel"), list) else []
        return {
            "name": cfg.get("name") or "",
            "tagline": cfg.get("tagline") or "",
            "wechat": cfg.get("wechat") or "",
            "footer": cfg.get("footer_html") or "",
            "legal_icp": cfg.get("legal_icp") or "",
            "color": color,
            "slides": [s for s in slides if isinstance(s, dict)][:BRAND_SLIDES_MAX],
        }

    def page_brand_settings(self, s, qs, errs=None, values=None, code=200):
        cfg, is_override, corrupt = brand_current()
        slug = brand_slug()
        path = brand_file()
        if values is None:
            values = self._brand_values(cfg)
        color = values.get("color") if HEX_RE.fullmatch(values.get("color") or "") else "#8C6A2F"
        slides = values.get("slides") or []
        preview = "%s/brands/%s/" % (MARKETING_URL, slug)

        slide_rows = []
        for i in range(1, BRAND_SLIDES_MAX + 1):
            sl = slides[i - 1] if i - 1 < len(slides) else {}
            slide_rows.append(
                '<tr class="cbrow"><td class="mono">%d</td>'
                '<td><input type="text" name="slide_title_%d" maxlength="20" value="%s" '
                'placeholder="标题（≤20）"></td>'
                '<td><input type="text" name="slide_text_%d" maxlength="80" value="%s" '
                'placeholder="文案（≤80）"></td>'
                '<td><input type="text" name="slide_image_%d" maxlength="500" value="%s" '
                'placeholder="图片 URL，可留空"></td></tr>'
                % (i, i, T.esc(sl.get("title") or ""), i, T.esc(sl.get("text") or ""),
                   i, T.esc(sl.get("image") or ""))
            )

        src = ("后台覆盖（%s）" % path) if is_override else "出厂默认（brand.json / 内置默认）"
        if corrupt:
            src += "，但覆盖文件损坏，已忽略"
        flash = {"saved": "已保存，刷新营销站即可看到。",
                 "reset": "已恢复默认，营销站将回到出厂配置。"}.get((qs.get("ok") or [""])[0])

        body = [
            '<div class="notice">站名 / Logo / 关于页 在控制台『系统设置 → 站点』里改；'
            "这里管的是营销站的轮播、客服微信和主题色。</div>",
            ('<div class="notice err">%s</div>' % "".join(
                "<div>%s</div>" % T.esc(e) for e in errs) if errs else ""),
            '<div class="panel"><h3>当前品牌</h3><dl class="kv" style="margin-bottom:0">'
            "<dt>品牌 slug</dt><dd class=\"mono\">%s</dd>"
            "<dt>配置文件</dt><dd class=\"mono\">%s</dd>"
            "<dt>配置来源</dt><dd>%s</dd>"
            "<dt>最后修改</dt><dd>%s</dd>"
            "<dt>预览</dt><dd><a href=\"%s\" target=\"_blank\" rel=\"noopener noreferrer\">%s</a>"
            "（走 MARKETING_URL，需营销站已就绪）</dd>"
            "</dl></div>" % (
                T.esc(slug), T.esc(path), T.esc(src),
                fmt_ts(brand_mtime()) if os.path.exists(path) else "—",
                T.esc(preview), T.esc(preview),
            ),
            '<div class="panel"><h3>品牌内容</h3>'
            '<form method="post" action="/brand-settings">%s'
            '<div class="split">'
            '<div>%s%s</div>'
            '<div>%s%s</div>'
            "</div>"
            '<div class="field"><label for="theme_color_text">主题色</label>'
            '<div class="row" style="align-items:center;gap:10px">'
            '<input id="theme_color" type="color" name="theme_color" value="%s">'
            '<input id="theme_color_text" type="text" name="theme_color_text" maxlength="7" '
            'value="%s" placeholder="留空则用左侧选择的颜色" style="max-width:200px">'
            "</div></div>"
            '<p class="hint">只接受 #RRGGBB。颜色选择器和文本框都填了时，以文本框为准。</p>'
            "<h3>轮播图（%d–%d 条，至少填 %d 条）</h3>"
            '<table><thead><tr><th>#</th><th>标题</th><th>文案</th><th>图片 URL</th></tr></thead>'
            "<tbody>%s</tbody></table>"
            '<p class="hint">全空的行会被忽略；图片地址只允许 http(s)://… 或站内路径 /…；'
            "每张图建议 1600×700。</p>"
            "%s"
            '<div class="actions"><button type="submit">保存</button>'
            '<a href="/brand-settings/reset">恢复默认</a></div>'
            "</form></div>" % (
                T.csrf_input(s["csrf"]),
                T.field("站点名称", "name", value=values.get("name") or "", required=True,
                        placeholder="1–32 字"),
                T.field("一句话介绍", "tagline", value=values.get("tagline") or "",
                        placeholder="≤80 字"),
                T.field("客服微信", "wechat", value=values.get("wechat") or "",
                        placeholder="≤40 字"),
                T.field("页脚文案", "footer", value=values.get("footer") or "",
                        placeholder="≤120 字"),
                T.esc(color), T.esc(values.get("color") or ""),
                BRAND_SLIDES_MIN, BRAND_SLIDES_MAX, BRAND_SLIDES_MIN,
                "".join(slide_rows),
                T.field("ICP 备案号", "legal_icp", value=values.get("legal_icp") or "",
                        placeholder="如 京 ICP 备 00000000 号，≤40 字"),
            ),
            T.footnote(
                "<b>保存到哪</b>：运营台容器是只读根文件系统，仓库里的 <span class=\"mono\">brands/</span> 改不了；"
                "覆盖配置写在可写卷 <span class=\"mono\">%s</span>，由 nginx 优先返回给营销站。"
                % T.esc(path),
                "<b>文件格式</b>与 <span class=\"mono\">brands/&lt;slug&gt;/brand.json</span> 完全一致："
                "只覆盖 name / tagline / carousel / wechat / theme.accent / footer_html / legal_icp，"
                "其余字段（logo、attribution、demo_watermark、法律链接等）原样带过来。",
                "<b>恢复默认</b>只删除上面这一个覆盖文件，不动仓库里的任何东西。",
                "配置文件写入用的是「临时文件 + 原子替换」，营销站不会读到写了一半的 JSON。",
            ),
        ]
        return self.send_html(code, T.page("品牌设置", "".join(body), staff=s, active="brand",
                                          csrf=s["csrf"], flash=flash))

    def post_brand_settings(self, s):
        if not self.check_csrf(s):
            return
        base, _, _ = brand_current()   # 以当前生效配置为基底，保留表单一向不覆盖的字段
        payload, values, errs = parse_brand_form(self.form(), base)
        if errs:
            audit("brand_save_deny", s["username"], "slug=%s" % brand_slug(), self._ip())
            return self.page_brand_settings(s, {}, errs=errs, values=values, code=400)
        try:
            save_brand_override(payload)
        except (OSError, ValueError) as e:
            log("brand save failed: %s", type(e).__name__)
            return self.page_brand_settings(
                s, {}, errs=["写入覆盖配置失败（%s），请检查 /data 卷权限。" % type(e).__name__],
                values=values, code=500)
        audit("brand_save", s["username"], "slug=%s" % brand_slug(), self._ip())
        log("brand override saved slug=%s", brand_slug())
        return self.redirect("/brand-settings?ok=saved")

    def page_brand_reset(self, s):
        path = brand_file()
        exists = os.path.exists(path)
        body = [
            '<p class="sub"><a href="/brand-settings">← 返回品牌设置</a></p>',
            '<div class="notice err">恢复默认会<b>删除</b> %s，营销站立刻回到出厂 brand.json 的内容。'
            "仓库里的 brands/ 不会被改动，但删除后无法撤销，只能重新填一遍。</div>" % T.esc(path),
            '<div class="panel"><h3>确认</h3>'
            + ('<form method="post" action="/brand-settings/reset">%s'
               '<input type="hidden" name="confirm" value="yes">'
               '<div class="actions"><button type="submit">确认恢复默认</button>'
               '<a href="/brand-settings">取消</a></div></form>' % T.csrf_input(s["csrf"])
               if exists else '<p class="sub">当前没有覆盖配置，已经是出厂默认，无需恢复。</p>'
               '<p><a href="/brand-settings">返回品牌设置</a></p>'),
            "</div>",
        ]
        return self.send_html(200, T.page("恢复默认品牌配置", "".join(body), staff=s,
                                          active="brand", csrf=s["csrf"]))

    def post_brand_reset(self, s):
        if not self.check_csrf(s):
            return
        if (self.form().get("confirm") or "") != "yes":
            return self.send_html(400, T.error_page(400, "请在确认页点「确认恢复默认」。", staff=s,
                                                    csrf=s["csrf"]))
        try:
            removed = reset_brand_override()
        except (OSError, ValueError) as e:
            log("brand reset failed: %s", type(e).__name__)
            return self.send_html(500, T.error_page(500, "删除覆盖配置失败。", staff=s,
                                                    csrf=s["csrf"]))
        audit("brand_reset", s["username"], "slug=%s removed=%d" % (brand_slug(), int(removed)),
              self._ip())
        log("brand override reset slug=%s removed=%d", brand_slug(), int(removed))
        return self.redirect("/brand-settings?ok=reset")

    # ================================================================ 自助改密

    def page_me_password(self, s, err=None, msg=None):
        body = [
            '<div class="panel" style="max-width:460px">'
            '<form method="post" action="/me/password">%s'
            '<div class="field"><label for="old">当前密码</label>'
            '<input id="old" type="password" name="old" required autocomplete="current-password"></div>'
            '<div class="field"><label for="new">新密码</label>'
            '<input id="new" type="password" name="new" required autocomplete="new-password" '
            'placeholder="≥12 位，含大小写字母、数字、符号"></div>'
            '<div class="field"><label for="new2">确认新密码</label>'
            '<input id="new2" type="password" name="new2" required autocomplete="new-password"></div>'
            '<button type="submit">保存</button></form></div>' % T.csrf_input(s["csrf"]),
            T.footnote("修改成功后，其他设备上的会话会全部失效。"),
        ]
        return self.send_html(200, T.page("修改密码", "".join(body), staff=s, csrf=s["csrf"],
                                          flash=msg or err, flash_err=bool(err)))

    def post_me_password(self, s):
        if not self.check_csrf(s):
            return
        f = self.form()
        old, new, new2 = f.get("old") or "", f.get("new") or "", f.get("new2") or ""
        if new != new2:
            return self.page_me_password(s, err="两次输入的新密码不一致。")
        with sdb() as c:
            r = c.execute("SELECT pass_hash FROM staff WHERE id=?", (s["id"],)).fetchone()
        if not r or not verify_password(old, r["pass_hash"]):
            return self.page_me_password(s, err="当前密码不正确。")
        bad = password_problem(new, s["username"])
        if bad:
            return self.page_me_password(s, err=bad)
        with sdb() as c:
            c.execute("UPDATE staff SET pass_hash=? WHERE id=?", (hash_password(new), s["id"]))
            c.execute("DELETE FROM session WHERE staff_id=? AND sid<>?", (s["id"], s["sid"]))
        audit("password_change", s["username"], "", self._ip())
        return self.page_me_password(s, msg="密码已更新。")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ---------------------------------------------------------------- CLI

def cli(argv):
    """命令行辅助：python app.py --create-admin <名字> / --reset-password <名字> / --list-staff"""
    if not argv:
        return None
    cmd = argv[0]
    if cmd == "--list-staff":
        with sdb() as c:
            for r in c.execute("SELECT id, username, role, enabled, last_login FROM staff ORDER BY id"):
                print("%d\t%s\t%s\t%s" % (r["id"], r["username"], r["role"],
                                          "启用" if r["enabled"] else "停用"))
        return 0
    if cmd in ("--create-admin", "--create-staff") and len(argv) >= 2:
        username = argv[1]
        role = "admin"
        if cmd == "--create-staff" and len(argv) >= 3:
            role = argv[2]
        pw = os.environ.get("STAFF_NEW_PASSWORD") or getpass.getpass("新密码：")
        if not USERNAME_RE.fullmatch(username):
            print("用户名只能 3–32 位字母、数字、点、下划线或连字符。")
            return 2
        bad = password_problem(pw, username)
        if bad:
            print(bad)
            return 2
        with sdb() as c:
            try:
                c.execute("INSERT INTO staff(username,pass_hash,role,created_at,enabled)"
                          " VALUES(?,?,?,?,1)", (username, hash_password(pw), role, int(time.time())))
            except sqlite3.IntegrityError:
                print("该用户名已存在。")
                return 3
        audit("cli_create", "cli", "role=%s" % role, "local")
        print("已创建 %s（%s）。" % (username, ROLE_LABEL.get(role, role)))
        return 0
    if cmd == "--reset-password" and len(argv) >= 2:
        username = argv[1]
        pw = os.environ.get("STAFF_NEW_PASSWORD") or getpass.getpass("新密码：")
        bad = password_problem(pw, username)
        if bad:
            print(bad)
            return 2
        with sdb() as c:
            r = c.execute("SELECT id FROM staff WHERE username=?", (username,)).fetchone()
            if not r:
                print("没有这个账号。")
                return 3
            c.execute("UPDATE staff SET pass_hash=? WHERE id=?", (hash_password(pw), r["id"]))
            c.execute("DELETE FROM session WHERE staff_id=?", (r["id"],))
        print("已重置。")
        return 0
    print("未知参数。支持：--create-admin <名字> / --create-staff <名字> <角色> /"
          " --reset-password <名字> / --list-staff")
    return 2


def main():
    T.SITE = SITE_NAME or T.SITE
    init_own_db()

    rc = cli(sys.argv[1:])
    if rc is not None:
        return rc

    if shutil.which("psql") is None:
        log("警告：容器内没有 psql，账务与用户页面将不可用（需 postgresql-client）")
    if not DSN:
        log("警告：未设置 STAFF_DB_DSN，账务与用户页面将不可用")
    if not ADMIN_TOKEN:
        log("提示：未设置 STAFF_ADMIN_TOKEN，首次部署请用命令行创建管理员")

    srv = Server(("0.0.0.0", PORT), Handler)
    log("员工运营台已启动 :%d 站点=%s 额度换算=%d/元", PORT, SITE_NAME, int(QUOTA_PER_UNIT))
    log("品牌覆盖目录=%s 品牌=%s 种子=%s 营销站=%s", BRAND_DIR, brand_slug(),
        "已注入" if _read_brand_seed_raw() else "内置默认", MARKETING_URL)
    if not os.access(BRAND_DIR, os.W_OK) and not os.access(DB_DIR, os.W_OK):
        log("警告：%s 不可写，品牌设置页保存会失败（检查 /data 卷权限）", BRAND_DIR)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
