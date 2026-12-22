"""pay：给 new-api 用的"易支付协议"收款页（静态收款码版）。仅用标准库。

new-api 的充值流程本来是：用户点充值 → 跳到易支付平台的 /submit.php → 用户付款 → 平台回调 new-api → 到账。
这里用一个自己的小服务顶替"易支付平台"：

  1. 接 new-api 发来的下单请求（校验签名），生成一张订单；
  2. 给用户展示站长的支付宝收款码和**必须付的精确金额**；
  3. 确认收到钱之后，按易支付协议回调 new-api，new-api 给用户加余额。

"确认收到钱"有两条路：
  - 人工：站长打开 /pay/admin 页面，看到待确认订单，核对支付宝到账后点"确认到账"；
  - 自动：手机上的通知转发工具把支付宝的"收款 xx 元"通知 POST 到 /pay/hook/<密钥>，
    服务按金额匹配唯一的一张待付订单并自动确认。每张订单的应付金额都比原价少 1–9 分（随机立减），保证同一时间没有两张待付订单金额相同，
    也保证应付金额不是整数（有人没看提示直接付整数时，不会误入到别人的订单上）。

支付宝没有给个人经营码提供查询到账的官方接口，所以静态收款码只有上面两条路。

PAY_MODE=alipay 时改走**企业支付宝开放平台直连**（全自动，不要人工）：
  - 下单：当面付 alipay.trade.precreate 拿二维码（默认），或电脑网站 / 手机网站支付跳转（PAY_ALIPAY_PRODUCT）；
  - 到账：支付宝异步通知（验签）+ 本服务主动 alipay.trade.query 查单，两条路谁先到算谁，
    入账金额以本地订单为准、且必须与支付宝返回的金额一分不差；超时未付的单 alipay.trade.close 关掉。
  - 只用公钥模式；应用私钥、支付宝公钥都从文件读（默认 /data/alipay/ 下），不进环境变量和日志。

环境变量见文件末尾 main()。所有密钥都来自环境变量或密钥文件，不写进代码和日志。
"""
import contextlib
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PID = os.environ.get("PAY_EPAY_PID", "1001")
KEY = os.environ.get("PAY_EPAY_KEY", "")
ADMIN_TOKEN = os.environ.get("PAY_ADMIN_TOKEN", "")
HOOK_TOKEN = os.environ.get("PAY_HOOK_TOKEN", "")
NOTIFY_URL = os.environ.get("PAY_NOTIFY_URL", "http://new-api:3000/api/user/epay/notify")
SITE_NAME = os.environ.get("PAY_SITE_NAME", "HelloLLM")
QR_IMAGE = os.environ.get("PAY_QR_IMAGE", "/app/assets/alipay_qr.png")
DB_PATH = os.environ.get("PAY_DB", "/data/pay.sqlite")
ORDER_TTL = int(os.environ.get("PAY_ORDER_TTL", "900"))        # 订单多久不付算超时（秒）
MAX_MONEY = float(os.environ.get("PAY_MAX_MONEY", "5000"))     # 单笔上限，防止误操作
PREFIX = "/pay"

MODE = os.environ.get("PAY_MODE", "demo").strip().lower()      # demo（静态收款码）/ alipay（开放平台直连）
ALI_APP_ID = os.environ.get("PAY_ALIPAY_APP_ID", "").strip()
ALI_GATEWAY = os.environ.get("PAY_ALIPAY_GATEWAY", "").strip() or "https://openapi.alipay.com/gateway.do"
ALI_PRIVATE_KEY_FILE = os.environ.get("PAY_ALIPAY_PRIVATE_KEY_FILE", "/data/alipay/app_private_key.pem")
ALI_PUBLIC_KEY_FILE = os.environ.get("PAY_ALIPAY_PUBLIC_KEY_FILE", "/data/alipay/alipay_public_key.pem")
ALI_PRODUCT = os.environ.get("PAY_ALIPAY_PRODUCT", "precreate").strip().lower()  # precreate / page / wap / auto
ALI_SELLER_ID = os.environ.get("PAY_ALIPAY_SELLER_ID", "").strip()  # 可选：收款账号 PID（2088 开头），填了就校验
PUBLIC_BASE = os.environ.get("PAY_PUBLIC_BASE", "").rstrip("/")  # 外网地址，如 https://api.example.com（拼异步通知/同步返回地址）
ALI_GRACE = int(os.environ.get("PAY_ALIPAY_GRACE", "120"))  # 订单超时后再等多久做最后一次查单并关单（秒）

_db_lock = threading.Lock()
_ali = {"client": None, "error": "未启用"}


@contextlib.contextmanager
def db():
    """一次性连接：退出时提交并关闭（出错则回滚）。"""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with _db_lock, db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT UNIQUE NOT NULL,            -- 订单页地址里的随机串
            out_trade_no TEXT UNIQUE NOT NULL,     -- new-api 的订单号
            pay_type TEXT NOT NULL,
            name TEXT NOT NULL,
            money TEXT NOT NULL,                   -- new-api 要求的金额（回调时原样带回）
            pay_amount TEXT NOT NULL,              -- 实际让用户付的金额（可能比 money 少几分，用来区分同额订单）
            return_url TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',-- pending / paid / expired
            claimed INTEGER NOT NULL DEFAULT 0,    -- 用户点了"我已付款"
            confirmed_by TEXT,                     -- admin / hook
            notified INTEGER NOT NULL DEFAULT 0,   -- 回调 new-api 是否成功
            notify_tries INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            paid_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS hook_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            received_at INTEGER NOT NULL,
            amount TEXT,
            matched_order INTEGER,
            note TEXT,
            body TEXT
        );
        """)
        have = {r["name"] for r in c.execute("PRAGMA table_info(orders)")}
        for col, ddl in (("channel", "TEXT NOT NULL DEFAULT 'static'"),  # static（收款码）/ alipay（开放平台）
                         ("ali_qr", "TEXT"),                              # 当面付二维码串
                         ("ali_trade_no", "TEXT"),                        # 支付宝交易号
                         ("ali_status", "TEXT"),                          # 最近一次查到的交易状态
                         ("ali_buyer", "TEXT"),                           # 买家账号（脱敏，支付宝返回的就是脱敏的）
                         ("last_query", "INTEGER NOT NULL DEFAULT 0")):
            if col not in have:
                c.execute("ALTER TABLE orders ADD COLUMN %s %s" % (col, ddl))


def sign(params):
    """易支付 MD5 签名：非空参数（不含 sign、sign_type）按名字排序拼成 a=1&b=2，末尾接密钥。"""
    items = sorted((k, v) for k, v in params.items() if k not in ("sign", "sign_type") and v != "")
    raw = "&".join("%s=%s" % kv for kv in items) + KEY
    return hashlib.md5(raw.encode()).hexdigest()


def cents(text):
    """'10.00' → 1000（分）。不合法返回 None。"""
    if not re.fullmatch(r"\d{1,7}(\.\d{1,2})?", text or ""):
        return None
    yuan, _, frac = text.partition(".")
    return int(yuan) * 100 + int((frac + "00")[:2])


def fmt(c):
    return "%d.%02d" % (c // 100, c % 100)


def expire_old(c):
    # 支付宝直连的单不在这里超时：要先向支付宝查最后一次、关单之后才算超时（见 ali_sweep）。
    c.execute("UPDATE orders SET status='expired' WHERE status='pending' AND (channel!='alipay' OR ?) AND created_at < ?",
              (MODE != "alipay", int(time.time()) - ORDER_TTL))


def create_order(p):
    """按下单参数建单（同一个 out_trade_no 重复提交返回原订单）。返回订单行。"""
    now = int(time.time())
    with _db_lock, db() as c:
        expire_old(c)
        row = c.execute("SELECT * FROM orders WHERE out_trade_no=?", (p["out_trade_no"],)).fetchone()
        if row:
            return row
        want = cents(p["money"])
        if MODE == "alipay":
            # 支付宝直连按订单号对账，不需要靠金额区分订单，应付 = 原价。
            c.execute("INSERT INTO orders (token, out_trade_no, pay_type, name, money, pay_amount, return_url, created_at, channel) "
                      "VALUES (?,?,?,?,?,?,?,?, 'alipay')",
                      (secrets.token_urlsafe(18), p["out_trade_no"], p["type"], p["name"], fmt(want), fmt(want),
                       p.get("return_url", ""), now))
            return c.execute("SELECT * FROM orders WHERE out_trade_no=?", (p["out_trade_no"],)).fetchone()
        # 同一个用户最多保留 3 张待付订单：再下单就把他最早的那张作废，防止有人用大量空单占住金额。
        user = re.match(r"USR(\d+)NO", p["out_trade_no"])
        if user:
            mine = c.execute("SELECT id FROM orders WHERE status='pending' AND out_trade_no LIKE ? ORDER BY id",
                             ("USR%sNO%%" % user.group(1),)).fetchall()
            for old in mine[:max(0, len(mine) - 2)]:
                c.execute("UPDATE orders SET status='expired' WHERE id=?", (old["id"],))
        taken = {cents(r["pay_amount"]) for r in c.execute("SELECT pay_amount FROM orders WHERE status='pending' AND channel!='alipay'")}
        # 应付金额 = 原价减 1–9 分（随机），撞车就继续往下找空位，最多减到 40 分。
        # 故意不让任何订单的应付金额是整数：这样有人没看提示、直接付了整数金额时，不会被自动匹配到别人的订单上。
        amount = None
        if want > 100:
            start = secrets.randbelow(9) + 1
            for off in list(range(start, 41)) + list(range(1, start)):
                if want - off not in taken:
                    amount = want - off
                    break
        elif want not in taken:  # 1 元及以下不减（比例太大），同额只能排队
            amount = want
        if amount is None:
            raise ValueError("当前同金额的待付订单太多，请稍后再试或换一个金额")
        c.execute("INSERT INTO orders (token, out_trade_no, pay_type, name, money, pay_amount, return_url, created_at) "
                  "VALUES (?,?,?,?,?,?,?,?)",
                  (secrets.token_urlsafe(18), p["out_trade_no"], p["type"], p["name"], fmt(want), fmt(amount),
                   p.get("return_url", ""), now))
        return c.execute("SELECT * FROM orders WHERE out_trade_no=?", (p["out_trade_no"],)).fetchone()


_notifying = set()


def notify_new_api(order):
    """按易支付协议回调 new-api。成功返回 True。同一订单同时只有一个线程在回调（通知与查单可能同时到）。"""
    with _db_lock:
        if order["id"] in _notifying:
            return False
        _notifying.add(order["id"])
    try:
        return _notify_new_api(order)
    finally:
        with _db_lock:
            _notifying.discard(order["id"])


def _notify_new_api(order):
    params = {"pid": PID, "trade_no": "HP%08d" % order["id"], "out_trade_no": order["out_trade_no"],
              "type": order["pay_type"], "name": order["name"], "money": order["money"], "trade_status": "TRADE_SUCCESS"}
    params["sign"] = sign(params)
    params["sign_type"] = "MD5"
    url = NOTIFY_URL + "?" + urllib.parse.urlencode(params)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=15) as r:
            body = r.read(64).decode("utf-8", "replace").strip()
    except Exception as e:  # 网络错误留给后台线程重试
        body = "error: %s" % type(e).__name__
    ok = body == "success"
    with _db_lock, db() as c:
        c.execute("UPDATE orders SET notified=?, notify_tries=notify_tries+1 WHERE id=?", (1 if ok else 0, order["id"]))
    print("notify order=%s out_trade_no=%s result=%s" % (order["id"], order["out_trade_no"], body), flush=True)
    return ok


def mark_paid(order_id, by):
    """把订单标成已付并回调。已付的订单重复确认不会重复加钱（new-api 侧也按订单号去重）。"""
    with _db_lock, db() as c:
        row = c.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if row is None:
            return None, "订单不存在"
        if row["status"] != "paid":
            c.execute("UPDATE orders SET status='paid', confirmed_by=?, paid_at=? WHERE id=?", (by, int(time.time()), order_id))
        row = c.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row["notified"]:
        notify_new_api(row)  # 正在被别的线程回调时这里跳过；失败的由 retry_loop 重试
    with db() as c:
        return c.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone(), None


def retry_loop():
    """已确认但回调没成功的订单，每 30 秒重试一次，最多 20 次。"""
    while True:
        time.sleep(30)
        try:
            with db() as c:
                rows = c.execute("SELECT * FROM orders WHERE status='paid' AND notified=0 AND notify_tries<20").fetchall()
            for row in rows:
                notify_new_api(row)
            with _db_lock, db() as c:
                expire_old(c)
        except Exception as e:
            print("retry loop error: %r" % e, flush=True)


# ---------------------------------------------------------------- 支付宝开放平台直连（PAY_MODE=alipay）

def ali_load():
    """读密钥文件、建客户端。缺什么就把原因记在 _ali["error"]，下单时给用户看"通道未配置"，不让服务崩。"""
    if MODE != "alipay":
        return
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # alipay.py 与本文件同目录
        import alipay
        missing = [n for n, v in (("PAY_ALIPAY_APP_ID", ALI_APP_ID), ("PAY_PUBLIC_BASE", PUBLIC_BASE)) if not v]
        for path in (ALI_PRIVATE_KEY_FILE, ALI_PUBLIC_KEY_FILE):
            if not os.path.isfile(path):
                missing.append(path)
        if missing:
            raise ValueError("缺少配置：" + "、".join(missing))
        priv = open(ALI_PRIVATE_KEY_FILE, encoding="utf-8").read()
        pub = open(ALI_PUBLIC_KEY_FILE, encoding="utf-8").read()
        _ali["client"] = alipay.Client(ALI_APP_ID, priv, pub, gateway=ALI_GATEWAY)
        _ali["error"] = ""
    except Exception as e:
        _ali["client"] = None
        _ali["error"] = str(e) or type(e).__name__
    print("alipay: app_id=%s gateway=%s product=%s ready=%s %s" % (
        ALI_APP_ID or "-", ALI_GATEWAY, ALI_PRODUCT, bool(_ali["client"]), _ali["error"]), flush=True)


def ali_time_expire(o):
    """订单绝对过期时间（北京时间）。用绝对时间而不是 timeout_express：
    TTL 之后才打开收银台 / 才建码的交易也会在同一时刻失效，关单时支付宝说"交易不存在"就真的不会再有人付。"""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(o["created_at"] + ORDER_TTL + 8 * 3600))


def ali_expired(o):
    return int(time.time()) >= o["created_at"] + ORDER_TTL - 5


def ali_subject():
    return ("%s 账户充值" % SITE_NAME)[:128]


def ali_product(user_agent):
    if ALI_PRODUCT == "auto":
        return "wap" if re.search(r"Mobile|Android|iPhone|iPad|HarmonyOS", user_agent or "") else "page"
    return ALI_PRODUCT if ALI_PRODUCT in ("precreate", "page", "wap") else "precreate"


def ali_precreate(o):
    """当面付下单，拿二维码串存进订单。同一订单号重复调用，支付宝会返回同一笔交易的码。"""
    if o["ali_qr"]:
        return o["ali_qr"]
    if ali_expired(o):
        raise RuntimeError("订单已超时，请返回重新下单")
    biz = {"out_trade_no": o["out_trade_no"], "total_amount": o["money"], "subject": ali_subject(),
           "time_expire": ali_time_expire(o)}
    r = _ali["client"].call("alipay.trade.precreate", biz, notify_url=PUBLIC_BASE + PREFIX + "/alipay/notify")
    if r.get("code") != "10000" or not r.get("qr_code"):
        print("alipay precreate order=%s failed: %s %s" % (o["id"], r.get("sub_code") or r.get("code"), r.get("sub_msg") or r.get("msg")), flush=True)
        raise RuntimeError("支付宝下单失败，请稍后再试或联系客服")
    with _db_lock, db() as c:
        c.execute("UPDATE orders SET ali_qr=? WHERE id=?", (r["qr_code"], o["id"]))
    return r["qr_code"]


def ali_page_url(o, product):
    """电脑网站 / 手机网站支付的跳转地址（每次现签，时间戳新鲜）。"""
    back = PUBLIC_BASE + PREFIX + "/order/" + o["token"]
    biz = {"out_trade_no": o["out_trade_no"], "total_amount": o["money"], "subject": ali_subject(),
           "time_expire": ali_time_expire(o)}
    if product == "wap":
        biz.update(product_code="QUICK_WAP_WAY", quit_url=back)
        method = "alipay.trade.wap.pay"
    else:
        biz.update(product_code="FAST_INSTANT_TRADE_PAY")
        method = "alipay.trade.page.pay"
    return _ali["client"].page_url(method, biz, notify_url=PUBLIC_BASE + PREFIX + "/alipay/notify", return_url=back)


def ali_credit(o, total_amount, trade_no, buyer, by):
    """支付宝确认已付：金额必须与本地订单一分不差才入账，否则只记录、不加钱。返回是否入账。"""
    if cents(total_amount or "") != cents(o["money"]):
        print("alipay amount mismatch order=%s local=%s alipay=%s — 不入账" % (o["id"], o["money"], total_amount), flush=True)
        with _db_lock, db() as c:
            c.execute("UPDATE orders SET ali_status='AMOUNT_MISMATCH', ali_trade_no=? WHERE id=?", (trade_no, o["id"]))
        return False
    with _db_lock, db() as c:
        c.execute("UPDATE orders SET ali_trade_no=?, ali_buyer=?, ali_status='TRADE_SUCCESS' WHERE id=?",
                  (trade_no, (buyer or "")[:64], o["id"]))
    mark_paid(o["id"], by)
    return True


def ali_query(o, min_interval=3):
    """向支付宝查这一单。同一订单 min_interval 秒内只查一次（并发请求只有一个真正去查）。返回最新订单行。"""
    if not _ali["client"] or o["status"] == "paid":
        return o
    now = int(time.time())
    with _db_lock, db() as c:
        cur = c.execute("UPDATE orders SET last_query=? WHERE id=? AND last_query<=?", (now, o["id"], now - min_interval))
        if cur.rowcount != 1:
            return o
    try:
        r = _ali["client"].call("alipay.trade.query", {"out_trade_no": o["out_trade_no"]})
    except Exception as e:
        print("alipay query order=%s error: %s" % (o["id"], e), flush=True)
        return o
    status = r.get("trade_status") or r.get("sub_code") or r.get("code")
    if r.get("code") == "10000" and r.get("out_trade_no") == o["out_trade_no"] and \
            r.get("trade_status") in ("TRADE_SUCCESS", "TRADE_FINISHED"):
        ali_credit(o, r.get("total_amount"), r.get("trade_no"), r.get("buyer_logon_id"), "alipay-query")
    else:
        with _db_lock, db() as c:
            c.execute("UPDATE orders SET ali_status=? WHERE id=? AND status!='paid'", (str(status)[:40], o["id"]))
    with db() as c:
        return c.execute("SELECT * FROM orders WHERE id=?", (o["id"],)).fetchone()


def ali_sweep():
    """后台：待付的支付宝单每 10 秒查一次；超时 + 宽限期后最后查一次，仍没付就关单并标超时。"""
    now = int(time.time())
    with db() as c:
        rows = c.execute("SELECT * FROM orders WHERE channel='alipay' AND status='pending' AND last_query<=?",
                         (now - 10,)).fetchall()
        # 已标超时的单 24 小时内每分钟再查一次：兜住"异步通知没到、用户又恰好在最后几秒付了"的情况
        late = c.execute("SELECT * FROM orders WHERE channel='alipay' AND status='expired' AND created_at>? AND last_query<=?",
                         (now - 86400, now - 60)).fetchall()
    for o in late:
        ali_query(o, min_interval=60)
    for o in rows:
        o = ali_query(o, min_interval=10)
        if o["status"] == "pending" and now > o["created_at"] + ORDER_TTL + ALI_GRACE:
            try:
                r = _ali["client"].call("alipay.trade.close", {"out_trade_no": o["out_trade_no"]})
                closed = r.get("_signed") and (r.get("code") == "10000" or r.get("sub_code") == "ACQ.TRADE_NOT_EXIST")
            except Exception as e:
                print("alipay close order=%s error: %s" % (o["id"], e), flush=True)
                closed = False
            # 关单失败（比如支付宝说这单已经付了）就留着，下一轮查单会入账；超时太久（1 天）才放弃。
            if closed or now > o["created_at"] + 86400:
                with _db_lock, db() as c:
                    c.execute("UPDATE orders SET status='expired' WHERE id=? AND status='pending'", (o["id"],))


def ali_loop():
    while True:
        time.sleep(5)
        if not _ali["client"]:
            continue
        try:
            ali_sweep()
        except Exception as e:
            print("alipay loop error: %r" % e, flush=True)


def ali_notify(form):
    """支付宝异步通知。验签 + app_id（+ 可选收款账号）+ 金额都对上才入账。返回给支付宝的文本。"""
    import alipay
    if not _ali["client"] or not alipay.verify_notify(form, _ali["client"].public_key):
        return "fail"
    if form.get("app_id") != ALI_APP_ID or (ALI_SELLER_ID and form.get("seller_id") != ALI_SELLER_ID):
        print("alipay notify rejected: app_id/seller_id 不符", flush=True)
        return "fail"
    with db() as c:
        o = c.execute("SELECT * FROM orders WHERE out_trade_no=? AND channel='alipay'", (form.get("out_trade_no", ""),)).fetchone()
    if not o:
        return "fail"
    if form.get("trade_status") in ("TRADE_SUCCESS", "TRADE_FINISHED"):
        if o["status"] != "paid" and not ali_credit(o, form.get("total_amount"), form.get("trade_no"),
                                                    form.get("buyer_logon_id"), "alipay-notify"):
            return "fail"
    elif form.get("trade_status") == "TRADE_CLOSED" and o["status"] == "paid":
        print("⚠ alipay: 已入账订单 %s 被关闭（多半是在支付宝后台全额退款了），余额不会自动扣回，请人工在控制台处理"
              % o["out_trade_no"], flush=True)
    return "success"  # 其他状态（WAIT_BUYER_PAY / TRADE_CLOSED）照收，不然支付宝会一直重发


AMOUNT_RE = re.compile(r"(?:收款|到账|收钱|入账|付款)[^\d]{0,16}(\d{1,7}(?:\.\d{1,2})?)\s*元")


def handle_hook(body_text):
    """处理到账通知：从文本里找金额，匹配唯一的一张待付订单。返回 (HTTP 状态说明, 订单或 None)。"""
    m = AMOUNT_RE.search(body_text)
    amount = fmt(cents(m.group(1))) if m and cents(m.group(1)) is not None else None
    matched, note = None, ""
    with _db_lock, db() as c:
        expire_old(c)
        if amount is None:
            note = "通知里没找到金额"
        else:
            rows = c.execute("SELECT * FROM orders WHERE status='pending' AND channel!='alipay' AND pay_amount=?", (amount,)).fetchall()
            if len(rows) == 1:
                matched = rows[0]
                note = "已匹配订单"
            else:
                note = "没有金额相符的待付订单" if not rows else "有多张同额待付订单，需人工确认"
        c.execute("INSERT INTO hook_events (received_at, amount, matched_order, note, body) VALUES (?,?,?,?,?)",
                  (int(time.time()), amount, matched["id"] if matched else None, note, body_text[:500]))
    if matched:
        mark_paid(matched["id"], "hook")
    return note, matched


# ---------------------------------------------------------------- 页面

CSS = """
*{box-sizing:border-box}body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f3f5f9;color:#1c2333;line-height:1.6}
.wrap{max-width:440px;margin:0 auto;padding:20px 16px 40px}
.card{background:#fff;border-radius:16px;padding:22px 20px;box-shadow:0 2px 12px rgba(20,40,90,.07);margin-bottom:14px}
h1{font-size:17px;margin:0 0 4px;font-weight:600}.muted{color:#6b7385;font-size:13px}
.amount{font-size:40px;font-weight:700;color:#1677ff;letter-spacing:.5px;margin:6px 0 2px}
.amount small{font-size:20px;font-weight:600;margin-right:2px}
.warn{background:#fff7e6;border:1px solid #ffd591;color:#874d00;border-radius:10px;padding:10px 12px;font-size:13.5px;margin-top:10px}
.qr{width:100%;border-radius:12px;display:block}
ol{padding-left:20px;margin:8px 0 0;font-size:14px}li{margin:4px 0}
.btn{display:block;width:100%;border:0;border-radius:10px;padding:12px;font-size:15px;font-weight:600;background:#1677ff;color:#fff;cursor:pointer}
.btn.ghost{background:#eef3ff;color:#1677ff}.btn:disabled{opacity:.55}
.ok{color:#0a8f4e;font-weight:600}.bad{color:#c0392b}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:7px 6px;border-bottom:1px solid #eef0f4;text-align:left;vertical-align:top}
.tag{display:inline-block;border-radius:6px;padding:1px 7px;font-size:12px}.t-p{background:#fff7e6;color:#ad6800}
.t-ok{background:#e8f7ee;color:#0a8f4e}.t-x{background:#f1f2f5;color:#6b7385}.t-c{background:#ffe9e7;color:#c0392b}
.wide{max-width:980px}
"""


def page(title, body, wide=False):
    return ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'><meta name='robots' content='noindex'>"
            "<title>%s</title><style>%s</style></head><body><div class='wrap%s'>%s</div></body></html>"
            % (html.escape(title), CSS, " wide" if wide else "", body)).encode()


def order_page(o):
    e = html.escape
    remain = max(0, o["created_at"] + ORDER_TTL - int(time.time()))
    reduced = o["pay_amount"] != o["money"]
    if o["status"] == "paid":
        back = "<a class='btn' href='%s'>返回 %s</a>" % (e(o["return_url"] or "/"), e(SITE_NAME))
        return page("支付成功", "<div class='card'><h1 class='ok'>✓ 已到账</h1><p>充值 %s 元已确认，余额已增加。</p>%s</div>" % (e(o["money"]), back))
    if o["status"] == "expired":
        return page("订单已超时", "<div class='card'><h1 class='bad'>订单已超时</h1><p class='muted'>这张订单超过 %d 分钟没有完成。"
                    "如果你已经付了款，不用重复付：把订单号 <b>%s</b> 发给客服，核对后会给你补上。</p>"
                    "<a class='btn ghost' href='%s'>返回重新下单</a></div>" % (ORDER_TTL // 60, e(o["out_trade_no"]), e(o["return_url"] or "/")))
    body = """
<div class='card'>
  <h1>%(site)s 充值</h1><div class='muted'>订单号 %(no)s</div>
  <div class='amount'><small>¥</small>%(amount)s</div>
  <div class='muted'>%(reduced)s请在 <b id='left'>--:--</b> 内完成付款</div>
  <div class='warn'><b>金额必须一分不差。</b>付款时请手动输入 <b>¥%(amount)s</b>（不是整数），多付或少付将无法匹配，需联系客服处理。</div>
</div>
<div class='card'>
  <img class='qr' src='%(prefix)s/qr.png' alt='农行收款码'>
  <div class='muted' style='text-align:center;margin-top:8px'>收款方：西部产投（陕西）控股有限公司 · 农行扫码付</div>
  <ol><li>打开微信 / 支付宝 / 云闪付 / 农行掌银 扫一扫，扫上面的农行收款码（手机上可以长按图片保存后在相册里识别）。</li>
  <li>输入金额 <b>¥%(amount)s</b> 并付款。</li><li>付完回到这个页面，点下面的「我已付款」，核对到账后余额会自动增加。</li></ol>
</div>
<div class='card'>
  <button class='btn' id='claim'>我已付款</button>
  <p class='muted' id='state' style='margin:10px 0 0'>等待付款…到账后本页会自动跳转。</p>
</div>
<script>
var left=%(remain)d, token=%(token)s, prefix=%(jsprefix)s;
function tick(){var m=Math.floor(left/60),s=left%%60;document.getElementById('left').textContent=(m<10?'0':'')+m+':'+(s<10?'0':'')+s;if(left>0)left--;}
tick();setInterval(tick,1000);
function poll(){fetch(prefix+'/api/order/'+token).then(function(r){return r.json()}).then(function(d){
  if(d.status==='paid'||d.status==='expired'){location.reload();}
  else if(d.claimed){document.getElementById('state').textContent='已收到你的付款确认，正在核对到账，通常 1–5 分钟。可以先关掉本页，到账后余额会自动增加。';
    document.getElementById('claim').disabled=true;document.getElementById('claim').textContent='已提交，核对中';}
}).catch(function(){});}
setInterval(poll,3000);poll();
document.getElementById('claim').onclick=function(){fetch(prefix+'/api/order/'+token+'/claim',{method:'POST'}).then(poll);};
</script>""" % {
        "site": e(SITE_NAME), "no": e(o["out_trade_no"]), "amount": e(o["pay_amount"]), "prefix": PREFIX,
        "reduced": ("原价 ¥%s，已随机立减 ¥%s。" % (e(o["money"]), fmt(cents(o["money"]) - cents(o["pay_amount"])))) if reduced else "",
        "remain": remain, "token": json.dumps(o["token"]), "jsprefix": json.dumps(PREFIX)}
    return page("%s 充值 ¥%s" % (SITE_NAME, o["pay_amount"]), body)


def ali_order_page(o, product):
    """支付宝直连的订单页：当面付显示二维码（手机上直接点按钮拉起支付宝），网站支付显示跳转按钮。"""
    e = html.escape
    if o["status"] in ("paid", "expired"):
        return order_page(o)
    remain = max(0, o["created_at"] + ORDER_TTL - int(time.time()))
    if product == "precreate":
        pay_block = """
<div class='card' style='text-align:center'>
  <div id='qr' style='width:220px;height:220px;margin:6px auto 10px'></div>
  <div class='muted'>打开<b>支付宝</b>扫一扫付款</div>
  <a class='btn' style='margin-top:14px;text-decoration:none' href='%(qr)s'>在手机上？点这里打开支付宝付款</a>
</div>
<script src='%(prefix)s/static/qrcode.js'></script>
<script>(function(){try{var q=qrcode(0,'M');q.addData(%(qrjs)s);q.make();
document.getElementById('qr').innerHTML=q.createSvgTag({cellSize:5,margin:2,scalable:true});}catch(e){}})();</script>""" % {
            "qr": e(o["ali_qr"] or ""), "qrjs": json.dumps(o["ali_qr"] or ""), "prefix": PREFIX}
    else:
        pay_block = """
<div class='card'>
  <a class='btn' style='text-decoration:none;text-align:center' href='%s/order/%s/go'>去支付宝付款</a>
  <p class='muted' style='margin:10px 0 0'>付完会自动回到本页。如果支付宝页面被关掉了，再点一次上面的按钮即可。</p>
</div>""" % (PREFIX, e(o["token"]))
    body = """
<div class='card'>
  <h1>%(site)s 充值</h1><div class='muted'>订单号 %(no)s</div>
  <div class='amount'><small>¥</small>%(amount)s</div>
  <div class='muted'>请在 <b id='left'>--:--</b> 内完成付款，付款后余额自动到账</div>
</div>%(pay)s
<div class='card'><p class='muted' id='state' style='margin:0'>等待付款…到账后本页会自动跳转。</p></div>
<script>
var left=%(remain)d, token=%(token)s, prefix=%(jsprefix)s;
function tick(){var m=Math.floor(left/60),s=left%%60;document.getElementById('left').textContent=(m<10?'0':'')+m+':'+(s<10?'0':'')+s;if(left>0)left--;}
tick();setInterval(tick,1000);
function poll(){fetch(prefix+'/api/order/'+token).then(function(r){return r.json()}).then(function(d){
  if(d.status==='paid'||d.status==='expired'){location.reload();}
  else if(d.scanned){document.getElementById('state').textContent='已扫码，等待你在支付宝里确认付款…';}
}).catch(function(){});}
setInterval(poll,3000);poll();
</script>""" % {
        "site": e(SITE_NAME), "no": e(o["out_trade_no"]), "amount": e(o["money"]), "pay": pay_block,
        "remain": remain, "token": json.dumps(o["token"]), "jsprefix": json.dumps(PREFIX)}
    return page("%s 充值 ¥%s" % (SITE_NAME, o["money"]), body)


def admin_page(csrf):
    e = html.escape
    with _db_lock, db() as c:
        expire_old(c)
        orders = c.execute("SELECT * FROM orders ORDER BY (status='pending') DESC, claimed DESC, id DESC LIMIT 80").fetchall()
        events = c.execute("SELECT * FROM hook_events ORDER BY id DESC LIMIT 15").fetchall()

    def ts(t):
        return time.strftime("%m-%d %H:%M:%S", time.localtime(t)) if t else ""
    rows = []
    for o in orders:
        tag = {"pending": "<span class='tag t-p'>待付款</span>", "paid": "<span class='tag t-ok'>已到账</span>",
               "expired": "<span class='tag t-x'>已超时</span>"}[o["status"]]
        if o["status"] == "pending" and o["claimed"]:
            tag += " <span class='tag t-c'>用户称已付</span>"
        if o["status"] == "paid" and not o["notified"]:
            tag += " <span class='tag t-c'>回调未成功（自动重试中，已试 %d 次）</span>" % o["notify_tries"]
        action = ""
        if o["channel"] == "alipay":
            tag += " <span class='muted'>支付宝 %s%s</span>" % (e(o["ali_status"] or ""), ("<br>" + e(o["ali_trade_no"])) if o["ali_trade_no"] else "")
            if o["status"] != "paid":
                action = ("<form method='post' action='%s/admin/query'><input type='hidden' name='csrf' value='%s'>"
                          "<input type='hidden' name='id' value='%d'><button class='btn ghost' style='padding:6px 10px;font-size:13px'>"
                          "向支付宝查单</button></form>") % (PREFIX, csrf, o["id"])
        elif o["status"] != "paid":
            action = ("<form method='post' action='%s/admin/confirm' onsubmit=\"return confirm('确认农行已收到 ¥%s？确认后会立刻给用户加余额。')\">"
                      "<input type='hidden' name='csrf' value='%s'><input type='hidden' name='id' value='%d'>"
                      "<button class='btn' style='padding:6px 10px;font-size:13px'>确认到账</button></form>") % (PREFIX, e(o["pay_amount"]), csrf, o["id"])
        rows.append("<tr><td>%d</td><td>%s</td><td><b>¥%s</b>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            o["id"], ts(o["created_at"]), e(o["pay_amount"]),
            ("<br><span class='muted'>应付 ¥%s</span>" % e(o["money"])) if o["pay_amount"] != o["money"] else "",
            e(o["out_trade_no"]), tag, e(o["confirmed_by"] or ""), action))
    ev = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td class='muted'>%s</td></tr>" % (
        ts(x["received_at"]), e(x["amount"] or "-"), e(x["note"] or ""), e((x["body"] or "")[:120])) for x in events)
    if MODE == "alipay":
        status = ("<span class='ok'>已就绪</span>（APPID %s，%s，%s）" % (e(ALI_APP_ID), e(ALI_PRODUCT), e(ALI_GATEWAY))) if _ali["client"] \
            else "<span class='bad'>未就绪：%s</span>" % e(_ali["error"])
        head = ("<div class='card'><h1>支付宝直连</h1><p>%s</p><p class='muted'>付款后由支付宝通知 + 本服务每 10 秒主动查单自动入账，"
                "不需要人工确认。金额与订单不一致的付款不会入账（标记 AMOUNT_MISMATCH），需人工核对后在控制台给用户调余额。</p></div>") % status
    else:
        head = ""
    body = head + """<div class='card'><h1>%s 收款确认</h1>
<p class='muted'>核对方法：在农行商户服务平台 / 农行掌银 / 农行商户服务 App 的交易明细里，找到<b>金额完全相同</b>的一笔收款（收款方 西部产投（陕西）控股有限公司，农行扫码付），再点"确认到账"。订单 %d 分钟不付会超时；超时的订单如果确实收到了钱，仍然可以点确认。本页每 15 秒自动刷新。</p>
<table><tr><th>#</th><th>下单时间</th><th>应收</th><th>订单号（含用户 ID）</th><th>状态</th><th>确认方式</th><th></th></tr>%s</table></div>
<div class='card'><h1>最近的到账通知</h1><table><tr><th>时间</th><th>金额</th><th>处理结果</th><th>原文</th></tr>%s</table>
<p class='muted'>没有记录说明还没接通手机通知转发，或者还没有收款。</p></div>
<script>setTimeout(function(){location.reload()},15000)</script>""" % (
        e(SITE_NAME), ORDER_TTL // 60, "".join(rows) or "<tr><td colspan='7' class='muted'>还没有订单</td></tr>",
        ev or "<tr><td colspan='4' class='muted'>暂无</td></tr>")
    return page("收款确认", body, wide=True)


def csrf_token():
    return hmac.new(ADMIN_TOKEN.encode(), b"csrf", hashlib.sha256).hexdigest()[:32]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "pay"
    sys_version = ""

    def log_message(self, fmt_, *args):
        pass

    def send(self, status, body, ctype="text/html; charset=utf-8", headers=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self'")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status, obj):
        self.send(status, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def error_page(self, status, msg):
        self.send(status, page("出错了", "<div class='card'><h1 class='bad'>%s</h1><p class='muted'>请返回 %s 重新发起充值。</p></div>" % (
            html.escape(msg), html.escape(SITE_NAME))))

    def read_body(self):
        """每个 POST 都必须先把请求体读走，哪怕接下来要拒绝它：反代会复用连接，
        留在连接里没读的请求体会被当成下一个请求来解析（表现为下一个请求莫名其妙 400）。"""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length < 0 or length > (1 << 16):
            self.close_connection = True  # 不合理的大小：不读，直接断开这条连接
            self._body = ""
            return
        self._body = self.rfile.read(length).decode("utf-8", "replace") if length else ""

    def body_params(self):
        raw = getattr(self, "_body", "")
        return raw, {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

    def is_admin(self):
        cookie = self.headers.get("Cookie") or ""
        m = re.search(r"(?:^|;\s*)pay_admin=([A-Za-z0-9]+)", cookie)
        return bool(m and ADMIN_TOKEN and hmac.compare_digest(m.group(1), ADMIN_TOKEN))

    def route(self):
        self._body = ""
        if self.command == "POST":
            self.read_body()
        url = urllib.parse.urlsplit(self.path)
        path = url.path
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query, keep_blank_values=True).items()}
        if not path.startswith(PREFIX):
            return self.send(404, "not found", "text/plain")
        sub = path[len(PREFIX):] or "/"

        if sub == "/healthz":
            return self.send(200, "ok", "text/plain")

        if sub == "/qr.png" and self.command in ("GET", "HEAD"):
            try:
                data = open(QR_IMAGE, "rb").read()
            except OSError:
                return self.send(404, "收款码图片未配置", "text/plain; charset=utf-8")
            return self.send(200, data, "image/png", {"Cache-Control": "public, max-age=3600"})

        if sub == "/static/qrcode.js" and self.command in ("GET", "HEAD"):
            try:
                data = open(os.path.join(os.path.dirname(QR_IMAGE), "qrcode.js"), "rb").read()
            except OSError:
                return self.send(404, "not found", "text/plain")
            return self.send(200, data, "application/javascript; charset=utf-8", {"Cache-Control": "public, max-age=86400"})

        # ---- 支付宝异步通知 ----
        if sub == "/alipay/notify" and self.command == "POST":
            if MODE != "alipay":
                return self.send(404, "not found", "text/plain")
            _, form = self.body_params()
            result = ali_notify(form)
            print("alipay notify out_trade_no=%s status=%s → %s" % (
                form.get("out_trade_no", "")[:64], form.get("trade_status", "")[:20], result), flush=True)
            return self.send(200, result, "text/plain; charset=utf-8")

        # ---- new-api 下单入口（易支付协议）----
        if sub == "/submit.php":
            params = dict(query)
            if self.command == "POST":
                params.update(self.body_params()[1])
            need = ("pid", "type", "out_trade_no", "name", "money", "sign")
            if any(not params.get(k) for k in need):
                return self.error_page(400, "下单参数不完整")
            if not KEY or params["pid"] != PID or not hmac.compare_digest(sign(params), params["sign"].lower()):
                return self.error_page(403, "下单签名不正确")
            c = cents(params["money"])
            if c is None or c < 1 or c > MAX_MONEY * 100:
                return self.error_page(400, "金额不合法")
            if not re.fullmatch(r"[A-Za-z0-9_\-]{6,64}", params["out_trade_no"]):
                return self.error_page(400, "订单号不合法")
            ret = params.get("return_url", "")
            if ret and not re.match(r"^https?://", ret):
                params["return_url"] = ""
            if MODE == "alipay":
                if not _ali["client"]:
                    return self.error_page(503, "在线支付暂未开通")
                if not re.fullmatch(r"[A-Za-z0-9_]{6,64}", params["out_trade_no"]):
                    return self.error_page(400, "订单号不合法")
            try:
                o = create_order(params)
            except ValueError as e:
                return self.error_page(409, str(e))
            if MODE == "alipay" and ali_product(self.headers.get("User-Agent")) in ("page", "wap"):
                return self.send(302, "", headers={"Location": "%s/order/%s/go" % (PREFIX, o["token"])})
            return self.send(302, "", headers={"Location": "%s/order/%s" % (PREFIX, o["token"])})

        m = re.fullmatch(r"/order/([A-Za-z0-9_\-]{10,40})", sub)
        if m and self.command in ("GET", "HEAD"):
            with _db_lock, db() as c:
                expire_old(c)
                o = c.execute("SELECT * FROM orders WHERE token=?", (m.group(1),)).fetchone()
            if not o:
                return self.error_page(404, "订单不存在")
            if o["channel"] != "alipay":
                return self.send(200, order_page(o))
            product = ali_product(self.headers.get("User-Agent"))
            if o["status"] == "pending" and _ali["client"]:
                if product == "precreate" and not o["ali_qr"]:
                    try:
                        ali_precreate(o)
                    except Exception as e:
                        print("alipay precreate order=%s error: %s" % (o["id"], e), flush=True)
                        return self.error_page(502, str(e) if isinstance(e, RuntimeError) else "连接支付宝失败，请稍后再试")
                    # 建码可能刚好碰上超时；重新读一次
                    with db() as c:
                        o = c.execute("SELECT * FROM orders WHERE id=?", (o["id"],)).fetchone()
            return self.send(200, ali_order_page(o, product))

        m = re.fullmatch(r"/order/([A-Za-z0-9_\-]{10,40})/go", sub)
        if m and self.command in ("GET", "HEAD"):
            with db() as c:
                o = c.execute("SELECT * FROM orders WHERE token=? AND channel='alipay'", (m.group(1),)).fetchone()
            if not o:
                return self.error_page(404, "订单不存在")
            if o["status"] != "pending" or not _ali["client"]:
                return self.send(302, "", headers={"Location": "%s/order/%s" % (PREFIX, o["token"])})
            if ali_expired(o):
                return self.error_page(410, "订单已超时，请返回重新下单")
            product = ali_product(self.headers.get("User-Agent"))
            url = ali_page_url(o, "wap" if product == "wap" else "page")
            return self.send(302, "", headers={"Location": url})

        m = re.fullmatch(r"/api/order/([A-Za-z0-9_\-]{10,40})(/claim)?", sub)
        if m:
            with _db_lock, db() as c:
                expire_old(c)
                if m.group(2) and self.command == "POST":
                    c.execute("UPDATE orders SET claimed=1 WHERE token=? AND status='pending'", (m.group(1),))
                o = c.execute("SELECT * FROM orders WHERE token=?", (m.group(1),)).fetchone()
            if not o:
                return self.json(404, {"status": "not_found"})
            if o["channel"] == "alipay" and o["status"] == "pending":
                o = ali_query(o)
            return self.json(200, {"status": o["status"], "claimed": bool(o["claimed"]),
                                   "scanned": o["ali_status"] == "WAIT_BUYER_PAY"})

        # ---- 到账通知（手机通知转发工具调用）----
        m = re.fullmatch(r"/hook/([A-Za-z0-9]+)", sub)
        if m and self.command == "POST" and MODE != "alipay":
            if not HOOK_TOKEN or not hmac.compare_digest(m.group(1), HOOK_TOKEN):
                return self.json(403, {"ok": False})
            raw, _ = self.body_params()
            try:  # JSON 的话把所有字符串值拼起来再找金额
                obj = json.loads(raw)
                raw = " ".join(str(v) for v in (obj.values() if isinstance(obj, dict) else [obj]))
            except ValueError:
                raw = urllib.parse.unquote_plus(raw)
            note, matched = handle_hook(raw)
            return self.json(200, {"ok": True, "result": note, "order": matched["out_trade_no"] if matched else None})

        # ---- 站长确认页 ----
        if sub == "/admin":
            if query.get("token"):
                if ADMIN_TOKEN and hmac.compare_digest(query["token"], ADMIN_TOKEN):
                    return self.send(302, "", headers={
                        "Location": PREFIX + "/admin",
                        "Set-Cookie": "pay_admin=%s; Path=%s; HttpOnly; SameSite=Strict; Max-Age=2592000%s" % (
                            ADMIN_TOKEN, PREFIX, "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else "")})
                return self.send(403, "口令不对", "text/plain; charset=utf-8")
            if not self.is_admin():
                return self.send(403, "需要先用带口令的地址打开一次本页", "text/plain; charset=utf-8")
            return self.send(200, admin_page(csrf_token()))

        if sub == "/admin/confirm" and self.command == "POST":
            _, form = self.body_params()
            if not self.is_admin() or not hmac.compare_digest(form.get("csrf", ""), csrf_token()):
                return self.send(403, "没有权限", "text/plain; charset=utf-8")
            if not form.get("id", "").isdigit():
                return self.send(400, "参数不对", "text/plain; charset=utf-8")
            with db() as c:
                o = c.execute("SELECT channel FROM orders WHERE id=?", (int(form["id"]),)).fetchone()
            if o and o["channel"] == "alipay":
                return self.send(409, "支付宝直连订单只能以支付宝查单结果为准，请用「向支付宝查单」", "text/plain; charset=utf-8")
            mark_paid(int(form["id"]), "admin")
            return self.send(303, "", headers={"Location": PREFIX + "/admin"})

        if sub == "/admin/query" and self.command == "POST":
            _, form = self.body_params()
            if not self.is_admin() or not hmac.compare_digest(form.get("csrf", ""), csrf_token()):
                return self.send(403, "没有权限", "text/plain; charset=utf-8")
            if not form.get("id", "").isdigit():
                return self.send(400, "参数不对", "text/plain; charset=utf-8")
            with db() as c:
                o = c.execute("SELECT * FROM orders WHERE id=? AND channel='alipay'", (int(form["id"]),)).fetchone()
            if o:
                ali_query(o, min_interval=0)  # 超时的单也查：可能用户超时后才付
            return self.send(303, "", headers={"Location": PREFIX + "/admin"})

        return self.send(404, "not found", "text/plain")

    def do_GET(self):
        self.route()

    do_POST = do_GET
    do_HEAD = do_GET


def main():
    for name, val in (("PAY_EPAY_KEY", KEY), ("PAY_ADMIN_TOKEN", ADMIN_TOKEN), ("PAY_HOOK_TOKEN", HOOK_TOKEN)):
        if len(val) < 24:
            raise SystemExit("%s 未设置或太短（至少 24 位）" % name)
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    init_db()
    ali_load()
    threading.Thread(target=retry_loop, daemon=True).start()
    if MODE == "alipay":
        threading.Thread(target=ali_loop, daemon=True).start()
    port = int(os.environ.get("PAY_LISTEN_PORT", "8090"))
    print("pay listening on :%d, notify → %s" % (port, NOTIFY_URL), flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
