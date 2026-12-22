#!/usr/bin/env python3
"""企业支付宝直连：生成密钥、开通、探活、关闭。在部署目录的上一级（仓库根）运行，Linux 上用 sudo。

  sudo python3 ops/alipay_setup.py keygen
      生成应用私钥（RSA2048，只留在 deploy/data/pay/alipay/，属主 65534、600），打印「应用公钥」——
      把这串贴到 支付宝开放平台 → 应用 → 开发设置 → 接口加签方式（密钥/公钥模式）。已存在就只打印，不覆盖。

  sudo python3 ops/alipay_setup.py enable --app-id 2021xxxx --alipay-public-key 'MIIBIjANBg...'
      [--sandbox] [--product precreate|page|wap|auto] [--seller-id 2088xxxx] [--public-base https://api.域名]
      写支付宝公钥、.env（PAY_MODE=alipay 等）、new-api 支付设置（收款地址、只留支付宝），重建 pay 容器，
      再用一次「查一笔不存在的订单」做零成本探活：能拿到带合法签名的 ACQ.TRADE_NOT_EXIST 就说明
      APPID、应用私钥、支付宝公钥三者都对。

  sudo python3 ops/alipay_setup.py probe      只做探活
  sudo python3 ops/alipay_setup.py status     看当前模式与密钥文件
  sudo python3 ops/alipay_setup.py disable    回到演示收款模式（不删任何文件）
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEPLOY = os.path.join(ROOT, "deploy")
ENV_FILE = os.path.join(DEPLOY, ".env")
KEY_DIR = os.path.join(DEPLOY, "data", "pay", "alipay")
APP_PRIV = os.path.join(KEY_DIR, "app_private_key.pem")
APP_PUB = os.path.join(KEY_DIR, "app_public_key.txt")
ALI_PUB = os.path.join(KEY_DIR, "alipay_public_key.pem")
SANDBOX = "https://openapi-sandbox.dl.alipaydev.com/gateway.do"
PROD = "https://openapi.alipay.com/gateway.do"
UID = 65534

sys.path.insert(0, os.path.join(ROOT, "ops"))


def env_read():
    out = {}
    with open(ENV_FILE, encoding="utf-8") as f:
        for line in f:
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.rstrip("\n").split("=", 1)
                out[k.strip()] = v
    return out


def env_put(kv):
    """原地改 .env：已有的行替换，没有的追加；保留注释、顺序和文件权限。"""
    lines = open(ENV_FILE, encoding="utf-8").read().splitlines()
    seen = set()
    for i, line in enumerate(lines):
        k = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if k in kv:
            lines[i] = "%s=%s" % (k, kv[k])  # 同一个键出现多次也全部替换，免得后面那行覆盖前面
            seen.add(k)
    lines += ["%s=%s" % (k, v) for k, v in kv.items() if k not in seen]
    mode = os.stat(ENV_FILE).st_mode & 0o777
    tmp = ENV_FILE + ".tmp"
    if os.path.exists(tmp):
        os.replace(tmp, tmp + ".stale")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # 先以 600 建，避免密钥短暂可读
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, mode)
    st = os.stat(ENV_FILE)
    try:
        os.chown(tmp, st.st_uid, st.st_gid)
    except PermissionError:
        pass
    os.replace(tmp, ENV_FILE)


def own(path, mode):
    os.chmod(path, mode)
    try:
        os.chown(path, UID, UID)
    except PermissionError:
        pass  # macOS 开发机上不需要


def pem_body(text):
    return re.sub(r"-----[^-]+-----|\s+", "", text)


def compose(*args, capture=False):
    return subprocess.run(["docker", "compose", *args], cwd=DEPLOY, check=not capture,
                          capture_output=capture, text=True)


def keygen(_args):
    os.makedirs(KEY_DIR, exist_ok=True)
    own(KEY_DIR, 0o700)
    if not os.path.exists(APP_PRIV):
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", APP_PRIV],
                       check=True, capture_output=True)
        own(APP_PRIV, 0o600)
        print("已生成应用私钥：%s（不会离开这台服务器）" % APP_PRIV)
    else:
        print("应用私钥已存在，沿用：%s" % APP_PRIV)
    pub = subprocess.run(["openssl", "pkey", "-in", APP_PRIV, "-pubout"], check=True, capture_output=True, text=True).stdout
    body = pem_body(pub)
    with open(APP_PUB, "w") as f:
        f.write(body + "\n")
    own(APP_PUB, 0o644)
    print("\n应用公钥（整串复制，贴到支付宝开放平台「接口加签方式 → 公钥」）：\n\n%s\n" % body)


def admin_api():
    import relayctl
    base = os.environ.get("NEWAPI_BASE") or "http://127.0.0.1:%s" % env_read().get("NEWAPI_PORT", "3000")
    return relayctl.ensure_admin(base)


def wait_pay():
    port = env_read().get("PAY_PORT", "3002")
    import urllib.request
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(40):
        try:
            if op.open("http://127.0.0.1:%s/pay/healthz" % port, timeout=3).status == 200:
                return True
        except Exception:
            time.sleep(1)
    return False


PROBE = r"""
import sys, json, time
sys.path.insert(0, "/app")
import app
app.ali_load()
c = app._ali["client"]
if not c:
    print(json.dumps({"ok": False, "why": app._ali["error"]}, ensure_ascii=False)); sys.exit(0)
try:
    r = c.call("alipay.trade.query", {"out_trade_no": "PROBE%d" % int(time.time())})
except Exception as e:
    print(json.dumps({"ok": False, "why": str(e)}, ensure_ascii=False)); sys.exit(0)
print(json.dumps({"ok": r.get("sub_code") == "ACQ.TRADE_NOT_EXIST" and r.get("_signed"), "signed": r.get("_signed"), "code": r.get("code"),
                  "sub_code": r.get("sub_code"), "sub_msg": r.get("sub_msg") or r.get("msg")}, ensure_ascii=False))
"""

HINTS = {
    "isv.invalid-app-id": "APPID 不对，或应用还没上线（沙箱 APPID 要配 --sandbox）",
    "isv.invalid-signature": "支付宝验不过我们的签名：开放平台里填的「应用公钥」不是 keygen 打印的那串",
    "isv.insufficient-isv-permissions": "应用还没签约/开通当面付或电脑网站支付产品",
    "isv.missing-signature-config": "开放平台里还没设置接口加签方式（公钥模式）",
    "isv.app-unbind-partner": "应用没绑定商户账号（开放平台 → 应用 → 绑定商家账号）",
}


def probe(_args=None):
    r = compose("exec", "-T", "pay", "python", "-c", PROBE, capture=True)
    try:
        res = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        print("探活脚本没跑起来：", (r.stdout + r.stderr)[-800:])
        return False
    if res.get("ok"):
        print("探活通过：支付宝返回带合法签名的 ACQ.TRADE_NOT_EXIST —— APPID、应用私钥、支付宝公钥都对。")
        return True
    sub = res.get("sub_code") or ""
    print("探活失败：%s" % json.dumps(res, ensure_ascii=False))
    if sub in HINTS:
        print("  → " + HINTS[sub])
    elif res.get("sub_code") == "ACQ.TRADE_NOT_EXIST" and not res.get("signed"):
        print("  → 支付宝的回复没带签名，无法确认支付宝公钥是否正确")
    elif "验签" in (res.get("why") or ""):
        print("  → 填的「支付宝公钥」不对：要复制开放平台里的『支付宝公钥』，不是自己的应用公钥")
    return False


def enable(args):
    if not os.path.exists(APP_PRIV):
        raise SystemExit("还没有应用私钥，先跑 keygen")
    if args.alipay_public_key_file:
        ali_pub = pem_body(open(args.alipay_public_key_file, encoding="utf-8").read())
    else:
        ali_pub = pem_body(args.alipay_public_key or "")
    try:
        der = base64.b64decode(ali_pub, validate=True)
    except Exception:
        raise SystemExit("支付宝公钥不是合法的 base64")
    if len(der) < 200 or ali_pub == pem_body(open(APP_PUB).read() if os.path.exists(APP_PUB) else ""):
        raise SystemExit("支付宝公钥看起来不对（太短，或者贴成了自己的应用公钥）")
    if not re.fullmatch(r"\d{16}", args.app_id):
        raise SystemExit("APPID 应该是 16 位数字")
    # 换收款账户（如个人 → 企业）时旧应用的待付款订单会查不到、只能超时关闭：有待付款的先提示，加 --force 才继续
    pending = pending_alipay_orders()
    if pending and not args.force:
        raise SystemExit("还有 %d 笔支付宝订单待付款（%s），切换后旧应用的这些订单查不到。等它们付完或过期再切，"
                         "或确认无所谓后加 --force" % (len(pending), "、".join(pending[:5])))
    # 先留底：.env 与旧的支付宝公钥都备份（复制，不删），回滚时拷回去再重建 pay
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for p in (ENV_FILE, ALI_PUB):
        if os.path.exists(p):
            import shutil
            shutil.copy2(p, "%s.bak-%s" % (p, stamp))
            print("已备份 %s.bak-%s" % (p, stamp))
    lines = [ali_pub[i:i + 64] for i in range(0, len(ali_pub), 64)]
    with open(ALI_PUB, "w") as f:
        f.write("-----BEGIN PUBLIC KEY-----\n%s\n-----END PUBLIC KEY-----\n" % "\n".join(lines))
    own(ALI_PUB, 0o600)

    api = admin_api()
    opts = api.options()
    public_base = (args.public_base or env_read().get("PAY_PUBLIC_BASE") or opts.get("ServerAddress", "")).rstrip("/")
    if not public_base.startswith("https://"):
        raise SystemExit("拿不到外网 HTTPS 地址（ServerAddress=%r），用 --public-base 指定" % public_base)
    env = env_read()
    kv = {"PAY_MODE": "alipay", "PAY_ALIPAY_APP_ID": args.app_id,
          "PAY_ALIPAY_GATEWAY": SANDBOX if args.sandbox else PROD,
          "PAY_ALIPAY_PRODUCT": args.product, "PAY_PUBLIC_BASE": public_base}
    # 每次都写：换账户时不传 --seller-id 就清空，免得旧账户的 PID 留着把新账户的回调全拒掉
    kv["PAY_ALIPAY_SELLER_ID"] = args.seller_id or ""
    env_put(kv)
    print(".env 已写：%s" % ", ".join("%s=%s" % i for i in kv.items()))

    api.apply({
        "PayAddress": public_base + "/pay",
        "EpayId": "1001",
        "EpayKey": env["PAY_EPAY_KEY"],
        "PayMethods": [{"icon": "SiAlipay", "name": "支付宝", "type": "alipay"}],
    })
    print("new-api 支付设置已写：收款地址 %s/pay，付款方式只留支付宝" % public_base)
    if opts.get("payment_setting.compliance_confirmed") != "true":
        print("⚠ 后台「设置 → 支付网关 → 确认合规」还没点，new-api 会拒收所有到账回调")

    compose("up", "-d", "--no-deps", "--force-recreate", "pay")
    if not wait_pay():
        raise SystemExit("pay 容器没起来：docker compose logs pay")
    probe()


def pending_alipay_orders():
    """pay 库里还在等付款的支付宝订单号（库读不到返回空）。"""
    import sqlite3
    db = os.path.join(DEPLOY, "data", "pay", "pay.sqlite")
    if not os.path.exists(db):
        return []
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=5)
        rows = c.execute("SELECT out_trade_no FROM orders WHERE status='pending' AND channel='alipay' ORDER BY id DESC").fetchall()
        c.close()
        return [r[0] for r in rows]
    except sqlite3.Error:
        return []


def disable(_args):
    env_put({"PAY_MODE": "demo"})
    compose("up", "-d", "--no-deps", "--force-recreate", "pay")
    print("已回到演示收款模式（密钥文件保留在 %s）" % KEY_DIR)


def status(_args):
    env = env_read()
    for k in ("PAY_MODE", "PAY_ALIPAY_APP_ID", "PAY_ALIPAY_GATEWAY", "PAY_ALIPAY_PRODUCT", "PAY_ALIPAY_SELLER_ID", "PAY_PUBLIC_BASE"):
        print("%-22s %s" % (k, env.get(k, "")))
    for p in (APP_PRIV, APP_PUB, ALI_PUB):
        print("%-22s %s" % (os.path.basename(p), "有" if os.path.exists(p) else "无"))
    r = compose("logs", "pay", capture=True)
    lines = [ln.split("|", 1)[-1].strip() for ln in r.stdout.splitlines() if "alipay:" in ln]
    print(lines[-1] if lines else "（日志里没有 alipay 启动行：当前不是 alipay 模式）")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("keygen")
    e = sub.add_parser("enable")
    e.add_argument("--app-id", required=True)
    g = e.add_mutually_exclusive_group(required=True)
    g.add_argument("--alipay-public-key")
    g.add_argument("--alipay-public-key-file")
    e.add_argument("--sandbox", action="store_true")
    e.add_argument("--product", default="precreate", choices=["precreate", "page", "wap", "auto"])
    e.add_argument("--seller-id", default="", help="收款账户 PID（2088 开头）：填了以后回调里收款方不是它的一律不入账")
    e.add_argument("--force", action="store_true", help="有待付款的支付宝订单也照样切换")
    e.add_argument("--public-base", default="")
    sub.add_parser("probe")
    sub.add_parser("status")
    sub.add_parser("disable")
    a = ap.parse_args()
    {"keygen": keygen, "enable": enable, "probe": probe, "status": status, "disable": disable}[a.cmd](a)


if __name__ == "__main__":
    main()
