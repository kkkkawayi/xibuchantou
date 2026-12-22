#!/usr/bin/env python3
"""注册邮箱验证码：发信通道 + new-api 原生「注册需邮箱验证」。只用标准库。new-api 原生只认 SMTP。

两条发信通道共用发信地址 noreply@mail.xibuchantou.com，DNS 记录互不冲突（Resend 用 send.mail / resend._domainkey.mail，
SES 用 mail / qcloudgz2048._domainkey.mail），换通道只要换 SMTP 凭据再 apply：

A. Resend（现用，与 hellollmapi 同一账号；免费版每月 3000 封、每天 100 封、最多 3 个域名，额度两站共用）：
  python3 ops/mail_setup.py resend-domain           # 建域名 → DNSPod 写记录 → 触发验证
  python3 ops/mail_setup.py resend-status
  python3 ops/mail_setup.py resend-key              # 建只能从本域名发信的 sending_access Key，写 ~/.config/xishu/resend_smtp.env（600）

B. 腾讯云邮件推送 SES（SMTP 无需模板、无需审核；个人实名且 2026-03-02 后开通 SES 的账号不能用 SMTP，企业认证不受限）。
本机（需腾讯云密钥：DNSPod + SES 权限，默认读 ~/.config/xishu/dnspod.env）：
  python3 ops/mail_setup.py domain                  # 建发信域名 → DNSPod 写 MX/SPF/DKIM/DMARC → 触发验证（5 分钟～2 小时）
  python3 ops/mail_setup.py status                  # 看域名验证状态与每条记录
  python3 ops/mail_setup.py sender                  # 建发信地址 + 设 SMTP 密码，写 ~/.config/xishu/ses_smtp.env（600）
服务器（root，读 deploy/admin.local.env 登管理员）：
  sudo python3 ops/mail_setup.py test-send --env /etc/relay/ses_smtp.env --to 某邮箱   # 先真发一封
  sudo python3 ops/mail_setup.py apply --env /etc/relay/ses_smtp.env                   # 写 SMTP 选项并开「注册需邮箱验证」
  sudo python3 ops/mail_setup.py disable                                               # 回退：关掉邮箱验证（SMTP 选项保留）
"""
import argparse, datetime, hashlib, hmac, json, os, secrets, smtplib, ssl, string, sys, time, urllib.error, urllib.request
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr, make_msgid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZONE = "xibuchantou.com"
MAIL_DOMAIN = "mail." + ZONE           # 发信用子域名，根域名留给将来的企业邮箱（SES 不能和企业邮箱共用域名）
SENDER = "noreply@" + MAIL_DOMAIN
SENDER_NAME = "西枢词元"
REGION = "ap-guangzhou"                # 中国大陆唯一 SMTP 地域
SMTP_HOST = {"ap-guangzhou": "gz-smtp.qcloudmail.com", "ap-hongkong": "smtp.qcloudmail.com"}
SMTP_PORT = 465                        # 隐式 TLS；腾讯云 CVM 默认封出站 25
KEY_ENV = os.path.expanduser("~/.config/xishu/dnspod.env")
OUT_ENV = os.path.expanduser("~/.config/xishu/ses_smtp.env")
RESEND_KEY_FILE = os.path.expanduser("~/Desktop/api-hub/secrets/upstream.env")   # hellollmapi 那把全权限 Key（只读取，不改该文件）
RESEND_REGION = "ap-northeast-1"       # 东京，离境内收件服务器近（与 hellollmapi 同区）
RESEND_OUT_ENV = os.path.expanduser("~/.config/xishu/resend_smtp.env")


# ---------------------------------------------------------------- 腾讯云 API v3（TC3 签名）

def load_env(path):
    kv = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                kv[k.strip()] = v.strip().strip('"').strip("'")
    return kv


def tc3(host, service, version, action, payload, region=None):
    env = load_env(KEY_ENV)
    sid, skey = env["TENCENTCLOUD_SECRET_ID"], env["TENCENTCLOUD_SECRET_KEY"]
    ts = int(time.time())
    date = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d")
    body = json.dumps(payload)
    canonical = "POST\n/\n\ncontent-type:application/json; charset=utf-8\nhost:%s\nx-tc-action:%s\n\ncontent-type;host;x-tc-action\n%s" % (
        host, action.lower(), hashlib.sha256(body.encode()).hexdigest())
    scope = "%s/%s/tc3_request" % (date, service)
    to_sign = "TC3-HMAC-SHA256\n%d\n%s\n%s" % (ts, scope, hashlib.sha256(canonical.encode()).hexdigest())
    k = lambda key, msg: hmac.new(key, msg.encode(), hashlib.sha256).digest()
    sig = hmac.new(k(k(k(("TC3" + skey).encode(), date), service), "tc3_request"), to_sign.encode(), hashlib.sha256).hexdigest()
    headers = {"Authorization": "TC3-HMAC-SHA256 Credential=%s/%s, SignedHeaders=content-type;host;x-tc-action, Signature=%s" % (sid, scope, sig),
               "Content-Type": "application/json; charset=utf-8", "Host": host, "X-TC-Action": action,
               "X-TC-Timestamp": str(ts), "X-TC-Version": version}
    if region:
        headers["X-TC-Region"] = region
    r = json.loads(urllib.request.urlopen(urllib.request.Request("https://" + host, data=body.encode(), method="POST", headers=headers), timeout=20).read())["Response"]
    return r


def ses(action, payload, ok_codes=()):
    r = tc3("ses.tencentcloudapi.com", "ses", "2020-10-02", action, payload, REGION)
    err = r.get("Error")
    if err and err.get("Code") not in ok_codes:
        hint = ""
        if err.get("Code", "").startswith(("UnauthorizedOperation", "AuthFailure")):
            hint = "\n  → 子账号还没有 SES 权限：CAM 控制台给该子账号关联预设策略 QcloudSESFullAccess。"
        elif "NotOpen" in err.get("Code", "") or "ServiceNotOpen" in err.get("Message", ""):
            hint = "\n  → 主账号还没开通邮件推送：控制台 https://console.cloud.tencent.com/ses 点「开通」。"
        raise SystemExit("SES %s 失败：%s %s%s" % (action, err.get("Code"), err.get("Message"), hint))
    return r


def dnspod(action, payload):
    r = tc3("dnspod.tencentcloudapi.com", "dnspod", "2021-03-23", action, payload)
    err = r.get("Error")
    if err and err.get("Code") != "ResourceNotFound.NoDataOfRecord":
        raise SystemExit("DNSPod %s 失败：%s %s" % (action, err.get("Code"), err.get("Message")))
    return r


# ---------------------------------------------------------------- 发信域名

def rel(host):
    """SES 给的主机记录可能是全名或相对名，统一成 DNSPod 要的相对子域名。"""
    h = host.strip().rstrip(".")
    if h == ZONE:
        return "@"
    if h.endswith("." + ZONE):
        return h[: -len(ZONE) - 1]
    return h


def attributes(r):
    return r.get("Attributes") or r.get("DnsAttributes") or []


def ensure_record(sub, rtype, value):
    have = dnspod("DescribeRecordList", {"Domain": ZONE, "Subdomain": sub, "Limit": 100}).get("RecordList") or []
    same_type = [x for x in have if x["Type"] == rtype]
    norm = lambda v: v.strip().strip('"').rstrip(".").lower()
    if any(norm(x["Value"]) == norm(value) for x in same_type):
        print("  %-36s %-4s 已存在" % (sub, rtype)); return
    # TXT 只替换同类（SPF 换 SPF、DMARC 换 DMARC），别动别的 TXT
    clash = [x for x in same_type if rtype != "TXT" or norm(x["Value"]).split(" ")[0] == norm(value).split(" ")[0]
             or (sub.startswith("_dmarc") or "_domainkey" in sub)]
    rec = {"Domain": ZONE, "SubDomain": sub, "RecordType": rtype, "RecordLine": "默认", "Value": value, "TTL": 600}
    if rtype == "MX":
        rec["MX"] = 10
    if clash:
        x = clash[0]
        dnspod("ModifyRecord", dict(rec, RecordId=x["RecordId"]))
        print("  %-36s %-4s 改为 %s（原 %s）" % (sub, rtype, value[:60], x["Value"][:40]))
    else:
        dnspod("CreateRecord", rec)
        print("  %-36s %-4s 新建 %s" % (sub, rtype, value[:60]))


def show(r):
    print("域名 %s：可发信=%s" % (MAIL_DOMAIN, r.get("VerifiedForSendingStatus")))
    for a in attributes(r):
        print("  %-5s %-40s 状态=%s  期望=%s" % (a.get("Type"), a.get("SendDomain") or a.get("SendField"), a.get("Status"), (a.get("ExpectedValue") or "")[:50]))


def cmd_domain(a):
    # DKIMOption 1 = 2048 位密钥；已建过（RepeatCreation）就接着配 DNS，被别的账号建过（CreatedByOther）直接报错
    ses("CreateEmailIdentity", {"EmailIdentity": MAIL_DOMAIN, "DKIMOption": 1}, ok_codes=("InvalidParameterValue.RepeatCreation",))
    r = ses("GetEmailIdentity", {"EmailIdentity": MAIL_DOMAIN})
    print("写 DNS 记录（DNSPod，%s）：" % ZONE)
    want = [(rel(at.get("SendDomain") or at.get("SendField")), at["Type"], at["ExpectedValue"]) for at in attributes(r)]
    # API 只回 SPF/DKIM；控制台文档另要求 MX（退信）与 DMARC（QQ/163 收件箱判定看它），没回就按文档默认值补
    sub = rel(MAIL_DOMAIN)
    if not any(t == "MX" for _, t, _ in want):
        want.append((sub, "MX", "mxbiz1.qq.com."))
    if not any(s == "_dmarc." + sub for s, _, _ in want):
        want.append(("_dmarc." + sub, "TXT", "v=DMARC1; p=none"))
    for s, t, v in want:
        ensure_record(s, t, v)
    print("触发验证（DNS 同步 5 分钟～2 小时，可反复跑 status）")
    show(ses("UpdateEmailIdentity", {"EmailIdentity": MAIL_DOMAIN}))


def cmd_status(a):
    show(ses("UpdateEmailIdentity", {"EmailIdentity": MAIL_DOMAIN}))


def gen_password():
    # SES SMTP 密码（错误码 InvalidSmtpPassWord 原文）：10~20 位，且数字、小写、大写各至少 2 个不重复
    while True:
        p = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(18))
        if all(len({c for c in p if f(c)}) >= 2 for f in (str.islower, str.isupper, str.isdigit)):
            return p


def cmd_sender(a):
    r = ses("GetEmailIdentity", {"EmailIdentity": MAIL_DOMAIN})
    if not r.get("VerifiedForSendingStatus"):
        show(r)
        raise SystemExit("域名还没验证通过，先等 status 显示可发信=True")
    ses("CreateEmailAddress", {"EmailAddress": SENDER, "EmailSenderName": SENDER_NAME},
        ok_codes=("InvalidParameterValue.RepeatEmailAddress",))
    pwd = gen_password()
    ses("UpdateEmailSmtpPassWord", {"EmailAddress": SENDER, "Password": pwd})
    fd = os.open(OUT_ENV, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("SMTP_SERVER=%s\nSMTP_PORT=%d\nSMTP_ACCOUNT=%s\nSMTP_FROM=%s\nSMTP_TOKEN=%s\n" % (SMTP_HOST[REGION], SMTP_PORT, SENDER, SENDER, pwd))
    print("发信地址 %s（%s）已就绪，SMTP 凭据写入 %s（600）" % (SENDER, SENDER_NAME, OUT_ENV))


# ---------------------------------------------------------------- Resend

def resend(method, path, body=None):
    key = load_env(RESEND_KEY_FILE)["RESEND_API_KEY"]
    req = urllib.request.Request("https://api.resend.com" + path, data=json.dumps(body).encode() if body is not None else None,
                                 method=method, headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                                                         "User-Agent": "xishu-ops/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise SystemExit("Resend %s %s 失败：%s %s" % (method, path, e.code, e.read()[:300].decode("utf-8", "replace")))


def resend_domain():
    d = next((x for x in resend("GET", "/domains").get("data", []) if x["name"] == MAIL_DOMAIN), None)
    return resend("GET", "/domains/" + d["id"]) if d else None


def resend_host(name):
    """Resend 给的记录名可能是全名、相对主域名（send.mail）或相对发信域名（send），统一成 DNSPod 的相对子域名。"""
    sub = rel(MAIL_DOMAIN)
    h = name.strip().rstrip(".")
    if h == ZONE or h.endswith("." + ZONE):
        return rel(h)
    if h == sub or h.endswith("." + sub):
        return h
    return h + "." + sub


def show_resend(d):
    print("Resend 域名 %s（%s）：状态=%s" % (d["name"], d.get("region"), d.get("status")))
    for r in d.get("records") or []:
        print("  %-5s %-4s %-36s 状态=%s" % (r.get("record"), r.get("type"), resend_host(r.get("name", "")), r.get("status")))


def cmd_resend_domain(a):
    d = resend_domain()
    if d is None:
        resend("POST", "/domains", {"name": MAIL_DOMAIN, "region": RESEND_REGION})
        d = resend_domain()
    print("写 DNS 记录（DNSPod，%s）：" % ZONE)
    want = [(resend_host(r["name"]), r["type"], r["value"]) for r in d.get("records") or []]
    if not any(s.startswith("_dmarc.") for s, _, _ in want):
        want.append(("_dmarc." + rel(MAIL_DOMAIN), "TXT", "v=DMARC1; p=none"))
    for s, t, v in want:
        ensure_record(s, t, v)
    resend("POST", "/domains/%s/verify" % d["id"], {})
    show_resend(resend_domain())


def cmd_resend_status(a):
    d = resend_domain()
    if d is None:
        raise SystemExit("Resend 里还没有 %s，先跑 resend-domain" % MAIL_DOMAIN)
    if d.get("status") != "verified":
        resend("POST", "/domains/%s/verify" % d["id"], {})
        d = resend_domain()
    show_resend(d)


def cmd_resend_key(a):
    d = resend_domain()
    if not d or d.get("status") != "verified":
        raise SystemExit("域名还没验证通过（resend-status 看状态）")
    r = resend("POST", "/api-keys", {"name": "xishu-smtp-" + time.strftime("%Y%m%d"), "permission": "sending_access", "domain_id": d["id"]})
    fd = os.open(RESEND_OUT_ENV, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("SMTP_SERVER=smtp.resend.com\nSMTP_PORT=465\nSMTP_ACCOUNT=resend\nSMTP_FROM=%s\nSMTP_TOKEN=%s\n" % (SENDER, r["token"]))
    print("已建只能从 %s 发信的 Key（id %s），SMTP 凭据写入 %s（600）" % (MAIL_DOMAIN, r.get("id"), RESEND_OUT_ENV))


# ---------------------------------------------------------------- 服务器侧

def smtp_env(path):
    e = load_env(path)
    for k in ("SMTP_SERVER", "SMTP_PORT", "SMTP_ACCOUNT", "SMTP_FROM", "SMTP_TOKEN"):
        if not e.get(k):
            raise SystemExit("%s 缺 %s" % (path, k))
    return e


def cmd_test_send(a):
    e = smtp_env(a.env)
    code = "%06d" % secrets.randbelow(10 ** 6)
    msg = MIMEText("<p>您好，这是西枢词元发信测试。</p><p>测试码：<strong>%s</strong></p>" % code, "html", "utf-8")
    msg["Subject"] = Header("西枢词元发信测试", "utf-8")
    msg["From"] = formataddr((str(Header(SENDER_NAME, "utf-8")), e["SMTP_FROM"]))
    msg["To"] = a.to
    msg["Message-ID"] = make_msgid(domain=MAIL_DOMAIN)
    t0 = time.time()
    with smtplib.SMTP_SSL(e["SMTP_SERVER"], int(e["SMTP_PORT"]), context=ssl.create_default_context(), timeout=30) as s:
        s.login(e["SMTP_ACCOUNT"], e["SMTP_TOKEN"])
        s.sendmail(e["SMTP_FROM"], [a.to], msg.as_string())
    print("已发出（%.1fs），测试码 %s，请到 %s 收件箱/垃圾箱核对" % (time.time() - t0, code, a.to))


def admin():
    sys.path.insert(0, os.path.join(ROOT, "ops"))
    import relayctl
    return relayctl.ensure_admin(os.environ.get("NEWAPI_BASE", "http://127.0.0.1:3000"))


def cmd_apply(a):
    e = smtp_env(a.env)
    api = admin()
    wanted = {"SMTPServer": e["SMTP_SERVER"], "SMTPPort": e["SMTP_PORT"], "SMTPAccount": e["SMTP_ACCOUNT"],
              "SMTPFrom": e["SMTP_FROM"], "SMTPToken": e["SMTP_TOKEN"], "SMTPSSLEnabled": True,
              "SMTPStartTLSEnabled": False, "SMTPInsecureSkipVerify": False}
    for k, v in wanted.items():
        api.set_option(k, v)
        print("  %s = %s" % (k, "<已设置>" if k == "SMTPToken" else v))
    # 必须先有 SMTP 才能开
    api.set_option("EmailVerificationEnabled", True)
    print("  EmailVerificationEnabled = true（注册需邮箱验证码）")


def cmd_disable(a):
    admin().set_option("EmailVerificationEnabled", False)
    print("已关闭注册邮箱验证（SMTP 选项保留）")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("domain", "status", "sender", "disable", "resend-domain", "resend-status", "resend-key"):
        sub.add_parser(name)
    p = sub.add_parser("test-send"); p.add_argument("--env", required=True); p.add_argument("--to", required=True)
    p = sub.add_parser("apply"); p.add_argument("--env", required=True)
    a = ap.parse_args()
    {"domain": cmd_domain, "status": cmd_status, "sender": cmd_sender, "test-send": cmd_test_send,
     "apply": cmd_apply, "disable": cmd_disable, "resend-domain": cmd_resend_domain,
     "resend-status": cmd_resend_status, "resend-key": cmd_resend_key}[a.cmd](a)


if __name__ == "__main__":
    main()
