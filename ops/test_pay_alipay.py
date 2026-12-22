#!/usr/bin/env python3
"""pay 服务「支付宝直连」模式端到端自测：本机起一个假支付宝网关 + 假 new-api 回调口，真跑 deploy/pay/app.py。

不联网、不花钱、不需要真实 APPID。覆盖：
  - 请求签名（含 sign_type）能被「支付宝」用应用公钥验过；同步响应验签；异步通知验签
  - 当面付：下单 → 二维码 → 未扫码/已扫码/已付 三种查单状态 → 自动回调 new-api 加余额（只回调一次）
  - 异步通知入账；伪造签名、改金额、错 app_id 的通知一律不入账
  - 支付宝响应签名不对（公钥填错）时不采信
  - 电脑网站支付：跳转地址签名正确
  - 超时：宽限期后关单并标超时；关单前已付的仍能入账

用法：python3 ops/test_pay_alipay.py
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAY_DIR = os.path.join(ROOT, "deploy", "pay")
sys.path.insert(0, PAY_DIR)
import alipay  # noqa: E402

APP_ID = "2021009999999999"
EPAY_KEY = "k" * 32
OK = []


def check(name, cond, detail=""):
    OK.append(bool(cond))
    print("  %s %-46s %s" % ("PASS" if cond else "FAIL", name, detail))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def keypair(tmp, name):
    priv, pub = os.path.join(tmp, name + ".pem"), os.path.join(tmp, name + ".pub.pem")
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", priv],
                   check=True, capture_output=True)
    subprocess.run(["openssl", "rsa", "-in", priv, "-pubout", "-out", pub], check=True, capture_output=True)
    return priv, pub, open(priv).read(), open(pub).read()


class FakeAlipay:
    """trades[out_trade_no] = {"status": NOT_EXIST/WAIT_BUYER_PAY/TRADE_SUCCESS/TRADE_CLOSED, "amount": "x.xx"}"""

    def __init__(self, app_pub, ali_priv):
        self.app_pub, self.ali_priv = app_pub, ali_priv
        self.trades, self.calls, self.bad_sig_requests = {}, [], 0
        self.wrong_response_key = None  # 设成别的私钥 = 模拟「支付宝公钥填错」

    def respond(self, method, data):
        key = method.replace(".", "_") + "_response"
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        sig = alipay.sign(raw, self.wrong_response_key or self.ali_priv)
        return '{"%s":%s,"sign":"%s"}' % (key, raw, sig)

    def handle(self, form):
        sig = form.get("sign", "")
        if not alipay.verify(alipay.build_query(form, exclude=("sign",)), sig, self.app_pub) or form.get("app_id") != APP_ID:
            self.bad_sig_requests += 1
            return self.respond(form.get("method", "x"), {"code": "40002", "msg": "Invalid Arguments", "sub_code": "isv.invalid-signature"})
        method = form["method"]
        biz = json.loads(form["biz_content"])
        self.calls.append((method, biz))
        no = biz.get("out_trade_no")
        t = self.trades.get(no)
        if method == "alipay.trade.precreate":
            self.trades.setdefault(no, {"status": "NOT_EXIST", "amount": biz["total_amount"]})
            return self.respond(method, {"code": "10000", "msg": "Success", "out_trade_no": no,
                                         "qr_code": "https://qr.alipay.com/bax0" + hashlib.md5(no.encode()).hexdigest()[:16]})
        if method == "alipay.trade.query":
            if not t or t["status"] == "NOT_EXIST":
                return self.respond(method, {"code": "40004", "msg": "Business Failed", "sub_code": "ACQ.TRADE_NOT_EXIST",
                                             "sub_msg": "交易不存在"})
            return self.respond(method, {"code": "10000", "msg": "Success", "out_trade_no": no, "trade_no": "2026" + no[-8:],
                                         "trade_status": t["status"], "total_amount": t["amount"], "buyer_logon_id": "abc***@qq.com"})
        if method == "alipay.trade.close":
            if not t or t["status"] == "NOT_EXIST":
                return self.respond(method, {"code": "40004", "msg": "Business Failed", "sub_code": "ACQ.TRADE_NOT_EXIST"})
            if t["status"] == "TRADE_SUCCESS":
                return self.respond(method, {"code": "40004", "msg": "Business Failed", "sub_code": "ACQ.TRADE_STATUS_ERROR"})
            t["status"] = "TRADE_CLOSED"
            return self.respond(method, {"code": "10000", "msg": "Success", "out_trade_no": no})
        return self.respond(method, {"code": "40004", "sub_code": "unknown"})


def serve(handler_fn, port):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.do_POST()

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n).decode() if n else ""
            q = urllib.parse.urlsplit(self.path).query
            form = {k: v[0] for k, v in urllib.parse.parse_qs(body or q, keep_blank_values=True).items()}
            out = handler_fn(self.path, form).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def epay_sign(params):
    items = sorted((k, v) for k, v in params.items() if k not in ("sign", "sign_type") and v != "")
    return hashlib.md5(("&".join("%s=%s" % kv for kv in items) + EPAY_KEY).encode()).hexdigest()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def http(url, data=None, ua="Mozilla/5.0 (Macintosh)"):
    req = urllib.request.Request(url, data=data.encode() if isinstance(data, str) else data, headers={"User-Agent": ua})
    try:
        with OPENER.open(req, timeout=20) as r:
            return r.status, r.headers, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8", "replace")


def main():
    if not shutil.which("openssl"):
        raise SystemExit("需要 openssl 生成测试密钥")
    tmp = tempfile.mkdtemp(prefix="pay-alipay-test-")
    proc = None
    try:
        app_priv_f, _, _, app_pub = keypair(tmp, "app")
        _, ali_pub_f, ali_priv, _ = keypair(tmp, "ali")
        _, _, other_priv, _ = keypair(tmp, "other")
        fake = FakeAlipay(app_pub, ali_priv)
        notified = []

        def newapi(path, form):
            ok = form.get("sign") == epay_sign(form) and form.get("trade_status") == "TRADE_SUCCESS"
            notified.append((form.get("out_trade_no"), form.get("money"), ok))
            return "success" if ok else "fail"

        gw_port, na_port, pay_port = free_port(), free_port(), free_port()
        serve(lambda p, f: fake.handle(f), gw_port)
        serve(newapi, na_port)
        base = "http://127.0.0.1:%d/pay" % pay_port

        def start(product="precreate", ttl="900", grace="120"):
            env = dict(os.environ, PAY_MODE="alipay", PAY_EPAY_KEY=EPAY_KEY, PAY_ADMIN_TOKEN="a" * 24, PAY_HOOK_TOKEN="h" * 24,
                       PAY_NOTIFY_URL="http://127.0.0.1:%d/api/user/epay/notify" % na_port, PAY_SITE_NAME="测试站",
                       PAY_DB=os.path.join(tmp, "pay-%s.sqlite" % product), PAY_LISTEN_PORT=str(pay_port),
                       PAY_QR_IMAGE=os.path.join(PAY_DIR, "assets", "alipay_qr.png"), PAY_ORDER_TTL=ttl, PAY_ALIPAY_GRACE=grace,
                       PAY_ALIPAY_APP_ID=APP_ID, PAY_ALIPAY_GATEWAY="http://127.0.0.1:%d/gateway.do" % gw_port,
                       PAY_ALIPAY_PRIVATE_KEY_FILE=app_priv_f, PAY_ALIPAY_PUBLIC_KEY_FILE=ali_pub_f,
                       PAY_ALIPAY_PRODUCT=product, PAY_PUBLIC_BASE="https://api.example.com")
            p = subprocess.Popen([sys.executable, "-I", os.path.join(PAY_DIR, "app.py")], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for _ in range(50):
                try:
                    if http(base + "/healthz")[0] == 200:
                        return p
                except Exception:
                    time.sleep(0.1)
            raise SystemExit("pay 没起来：" + p.stdout.read())

        def submit(no, money="7.30", ua="Mozilla/5.0 (Macintosh)"):
            params = {"pid": "1001", "type": "alipay", "out_trade_no": no, "name": "TUC1", "money": money,
                      "notify_url": "https://evil.example/notify", "return_url": "https://api.example.com/console/topup"}
            params["sign"] = epay_sign(params)
            params["sign_type"] = "MD5"
            return http(base + "/submit.php", urllib.parse.urlencode(params), ua=ua)

        def order_status(token):
            return json.loads(http(base + "/api/order/" + token)[2])

        def signed_notify(no, amount, status="TRADE_SUCCESS", key=ali_priv, app_id=APP_ID):
            f = {"app_id": app_id, "out_trade_no": no, "trade_no": "2026N" + no[-6:], "trade_status": status,
                 "total_amount": amount, "notify_id": "n1", "charset": "utf-8", "version": "1.0",
                 "subject": "测试站 账户充值", "gmt_payment": "2026-10-27 10:00:00", "buyer_logon_id": "abc***@qq.com"}
            f["sign"] = alipay.sign(alipay.build_query(f), key)
            f["sign_type"] = "RSA2"
            return http(base + "/alipay/notify", urllib.parse.urlencode(f))[2]

        print("支付宝直连 · 当面付")
        proc = start()
        code, hdr, _ = submit("USR1NOaaaa0001")
        loc = hdr.get("Location", "")
        check("易支付下单 → 302 到订单页", code == 302 and "/pay/order/" in loc, loc)
        token = loc.rsplit("/", 1)[-1]
        code, _, page = http(base + "/order/" + token)
        check("订单页含二维码串与金额", code == 200 and "qr.alipay.com/bax0" in page and "7.30" in page)
        check("请求签名（含 sign_type）被支付宝验过", fake.bad_sig_requests == 0 and any(m == "alipay.trade.precreate" for m, _ in fake.calls))
        pre = [b for m, b in fake.calls if m == "alipay.trade.precreate"][0]
        check("下单金额 = 订单原价，带超时", pre["total_amount"] == "7.30" and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", pre.get("time_expire", "")))
        code, _, js = http(base + "/static/qrcode.js")
        check("二维码脚本可加载", code == 200 and "qrcode" in js)
        time.sleep(3.1)
        st = order_status(token)
        check("未扫码：待付款", st["status"] == "pending" and not st["scanned"], str(st))
        fake.trades["USR1NOaaaa0001"]["status"] = "WAIT_BUYER_PAY"
        time.sleep(3.1)
        st = order_status(token)
        check("已扫码未付：显示已扫码", st["status"] == "pending" and st["scanned"], str(st))
        fake.trades["USR1NOaaaa0001"]["status"] = "TRADE_SUCCESS"
        time.sleep(3.1)
        st = order_status(token)
        check("付款后主动查单 → 已到账", st["status"] == "paid", str(st))
        check("回调 new-api 一次，金额对、签名对", notified == [("USR1NOaaaa0001", "7.30", True)], str(notified))
        check("重复通知不重复加钱", signed_notify("USR1NOaaaa0001", "7.30") == "success" and len(notified) == 1)

        # 异步通知路径
        code, hdr, _ = submit("USR2NObbbb0002", "73.00")
        token2 = hdr["Location"].rsplit("/", 1)[-1]
        http(base + "/order/" + token2)
        check("伪造签名的通知 → fail", signed_notify("USR2NObbbb0002", "73.00", key=other_priv) == "fail")
        check("改金额的通知 → fail", signed_notify("USR2NObbbb0002", "0.01") == "fail")
        check("错 app_id 的通知 → fail", signed_notify("USR2NObbbb0002", "73.00", app_id="2021000000000001") == "fail")
        check("以上都没入账", order_status(token2)["status"] == "pending" and len(notified) == 1)
        check("正确通知 → success 且到账", signed_notify("USR2NObbbb0002", "73.00") == "success"
              and order_status(token2)["status"] == "paid" and notified[-1] == ("USR2NObbbb0002", "73.00", True))

        # 支付宝公钥填错 → 响应验签失败，不采信
        code, hdr, _ = submit("USR3NOcccc0003", "10.00")
        token3 = hdr["Location"].rsplit("/", 1)[-1]
        http(base + "/order/" + token3)
        fake.trades["USR3NOcccc0003"]["status"] = "TRADE_SUCCESS"
        fake.wrong_response_key = other_priv
        time.sleep(3.1)
        check("响应签名不对 → 不入账", order_status(token3)["status"] == "pending")
        fake.wrong_response_key = None
        time.sleep(3.1)
        check("签名恢复后 → 到账", order_status(token3)["status"] == "paid")
        check("非法订单号（带 -）被拒", submit("USR4NO-bad-0004")[0] == 400)
        code, hdr, _ = submit("USR7NOgggg0007", "10.00")  # 留一张待付的支付宝单，下面切回演示模式用
        http("http://127.0.0.1:%d%s" % (pay_port, hdr["Location"]))
        proc.terminate()
        proc.wait(5)

        print("切回演示模式（静态收款码）")
        env_db = os.path.join(tmp, "pay-precreate.sqlite")
        demo = subprocess.Popen([sys.executable, "-I", os.path.join(PAY_DIR, "app.py")], env=dict(
            os.environ, PAY_EPAY_KEY=EPAY_KEY, PAY_ADMIN_TOKEN="a" * 24, PAY_HOOK_TOKEN="h" * 24, PAY_DB=env_db,
            PAY_LISTEN_PORT=str(pay_port), PAY_NOTIFY_URL="http://127.0.0.1:%d/api/user/epay/notify" % na_port),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            for _ in range(50):
                try:
                    if http(base + "/healthz")[0] == 200:
                        break
                except Exception:
                    time.sleep(0.1)
            n0 = len(notified)
            r = json.loads(http(base + "/hook/" + "h" * 24, "支付宝到账 10.00 元")[2])
            check("收款码到账通知不会串到遗留的支付宝单", r.get("order") is None and len(notified) == n0, str(r))
        finally:
            demo.terminate()
            demo.wait(5)

        print("支付宝直连 · 电脑网站支付 + 超时关单")
        proc = start(product="auto", ttl="10", grace="1")
        code, hdr, _ = submit("USR5NOdddd0005", "20.00")
        check("PC 下单 → 302 到 /go", code == 302 and hdr["Location"].endswith("/go"), hdr.get("Location", ""))
        token5 = hdr["Location"].split("/")[-2]
        code, hdr, _ = http("http://127.0.0.1:%d%s" % (pay_port, hdr["Location"]))
        url = hdr.get("Location", "")
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
        check("跳转支付宝 page.pay，签名可验", url.startswith("http://127.0.0.1:%d/gateway.do?" % gw_port)
              and q.get("method") == "alipay.trade.page.pay"
              and alipay.verify(alipay.build_query(q, exclude=("sign",)), q.get("sign", ""), app_pub))
        biz = json.loads(q.get("biz_content", "{}"))
        check("page.pay 参数：金额/产品码/返回地址", biz.get("total_amount") == "20.00"
              and biz.get("product_code") == "FAST_INSTANT_TRADE_PAY" and "/pay/order/" in q.get("return_url", ""))
        code, hdr, _ = submit("USR6NOeeee0006", "5.00", ua="Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Mobile/15E148")
        code, hdr, _ = http("http://127.0.0.1:%d%s" % (pay_port, hdr["Location"]), ua="Mozilla/5.0 (iPhone) Mobile")
        q6 = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(hdr.get("Location", "")).query).items()}
        check("手机 → wap.pay", q6.get("method") == "alipay.trade.wap.pay"
              and json.loads(q6["biz_content"]).get("product_code") == "QUICK_WAP_WAY")
        # 5 号单：用户已付（支付宝侧有交易），超时后不会被关，而是入账；6 号单：没打开支付宝 → 关单超时
        fake.trades["USR5NOdddd0005"] = {"status": "TRADE_SUCCESS", "amount": "20.00"}
        deadline = time.time() + 30
        while time.time() < deadline:
            import sqlite3
            c = sqlite3.connect(os.path.join(tmp, "pay-auto.sqlite"))
            rows = dict(c.execute("SELECT out_trade_no, status FROM orders").fetchall())
            c.close()
            if rows.get("USR5NOdddd0005") == "paid" and rows.get("USR6NOeeee0006") == "expired":
                break
            time.sleep(1)
        check("超时前已付 → 后台查单入账", rows.get("USR5NOdddd0005") == "paid", str(rows))
        check("超时未付 → 关单 + 标超时", rows.get("USR6NOeeee0006") == "expired", str(rows))
        fake.trades.setdefault("USR6NOeeee0006", {"status": "TRADE_SUCCESS", "amount": "5.00"})
        fake.trades["USR6NOeeee0006"]["status"] = "TRADE_SUCCESS"
        deadline = time.time() + 75
        while time.time() < deadline:
            c = sqlite3.connect(os.path.join(tmp, "pay-auto.sqlite"))
            st6 = c.execute("SELECT status FROM orders WHERE out_trade_no='USR6NOeeee0006'").fetchone()[0]
            c.close()
            if st6 == "paid":
                break
            time.sleep(2)
        check("已超时的单通知丢了、事后查到已付 → 补入账", st6 == "paid", st6)
        code, _, _ = http("http://127.0.0.1:%d%s" % (pay_port, "/pay/order/%s/go" % token5))
        check("超时后再点去支付 → 拒绝", code in (302, 410), str(code))
        check("全程请求签名无一失败", fake.bad_sig_requests == 0, str(fake.bad_sig_requests))
        proc.terminate()
        out = proc.communicate(timeout=5)[0]
        check("日志不含私钥/密钥", "PRIVATE KEY" not in out and EPAY_KEY not in out)
        proc = None
    finally:
        if proc:
            proc.terminate()
            print(proc.communicate(timeout=5)[0][-3000:])
        shutil.rmtree(tmp, ignore_errors=True)

    ok = sum(OK)
    print("\n结果：%d/%d 通过" % (ok, len(OK)))
    sys.exit(0 if ok == len(OK) else 1)


if __name__ == "__main__":
    main()
