#!/usr/bin/env python3
"""查询灵鲸（tokease.cn，上游 tag=tokease）账户的实时余额。

为什么单独写这个脚本：
  · 灵鲸的 API Key 拿不到账户余额——`/v1/dashboard/billing/subscription` 对无限额度令牌恒返回 1e8 占位；
    `/api/usage/token/` 把 unlimited 令牌的 total_available 算成 `-total_used`（恒为负，不是余额）；
    `/api/user/self` 只认网页登录态（API Key 会报 access token 无效）。
  · 所以这里复用本机 Chrome 里已登录 tokease.cn 的 session cookie（解密 Chrome Cookies SQLite，
    即 Chrome Safe Storage 密钥），带 `New-Api-User` 调 `/api/user/self` 读 data.quota。
  · 余额(元) = quota / quota_per_unit × usd_exchange_rate（两个系数取自 `/api/status`，2026-12 为
    500000 与 6.82，即 1 元 = 73313.78 quota）。

前提：本机 Chrome 里登录着 tokease.cn（账号 18166661076，用户 id 2916）。脚本每次现读 Chrome 的
cookie，不保存凭据；cookie 过期或退出登录后在 Chrome 重新登录一次即可（2026-12-16 登录的 cookie
到期时间是 2027-01-15 10:46 北京）。

用法：
  python3 ops/tokease_balance.py          # 一行中文结果
  python3 ops/tokease_balance.py --json   # 机器可读（含 quota / used_quota / 汇率 / cookie 到期）
退出码：0 成功；2 找不到可用的 Chrome 登录态/解密失败；3 灵鲸接口返回异常。
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://tokease.cn"
USER_ID = os.environ.get("TOKEASE_USER_ID", "2916")   # Chrome localStorage user.id（18166661076）
CHROME_DIR = os.path.expanduser("~/Library/Application Support/Google/Chrome")
HOSTS = ("tokease.cn", ".tokease.cn", "www.tokease.cn")
TZ_CN = dt.timezone(dt.timedelta(hours=8))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36")


class CookieError(RuntimeError):
    pass


def _connect(path, immutable=False):
    q = urllib.parse.quote(path)
    mode = "?immutable=1" if immutable else "?mode=ro"
    return sqlite3.connect("file:%s%s" % (q, mode), uri=True, timeout=2)


def find_cookie():
    """在所有 Chrome profile 的 Cookies 库里找 tokease.cn 的 session cookie（取到期最晚的一条）。"""
    paths = glob.glob(os.path.join(CHROME_DIR, "*", "Cookies"))
    paths.sort(key=lambda p: (0 if os.sep + "Default" + os.sep in p else 1, -os.path.getmtime(p)))
    for path in paths:
        row = None
        for immutable in (False, True):
            try:
                con = _connect(path, immutable=immutable)
                row = con.execute(
                    "SELECT host_key, name, encrypted_value, expires_utc FROM cookies "
                    "WHERE host_key IN (%s) AND name='session' "
                    "ORDER BY expires_utc DESC LIMIT 1" % ",".join("?" * len(HOSTS)),
                    HOSTS,
                ).fetchone()
                con.close()
                if row:
                    break
            except sqlite3.Error:
                continue
        if row:
            return path, row
    raise CookieError("Chrome 里没找到 tokease.cn 的 session cookie（请在本机 Chrome 登录 tokease.cn）")


def decrypt_cookie(host, enc):
    """解 Chrome macOS 的 v10/v11 cookie：AES-128-CBC，key=PBKDF2(Chrome Safe Storage, saltysalt, 1003, 16)。"""
    if enc[:3] not in (b"v10", b"v11"):
        return enc.decode("utf-8", "replace")
    try:
        pw = subprocess.check_output(
            ["security", "find-generic-password", "-w", "-s", "Chrome Safe Storage", "-a", "Chrome"]
        ).decode().rstrip("\n")
    except subprocess.CalledProcessError as e:
        raise CookieError("读不到钥匙串里的 Chrome Safe Storage：%s" % e)
    key = hashlib.pbkdf2_hmac("sha1", pw.encode(), b"saltysalt", 1003, 16)
    iv = b" " * 16
    ct = enc[3:]
    pt = None
    try:
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import unpad
        pt = unpad(AES.new(key, AES.MODE_CBC, iv).decrypt(ct), 16)
    except ImportError:
        # 没有 pycryptodome 时退回系统 openssl；密钥只通过进程参数传，不落盘
        p = subprocess.run(
            ["openssl", "enc", "-d", "-aes-128-cbc", "-K", key.hex(), "-iv", iv.hex()],
            input=ct, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if p.returncode != 0:
            raise CookieError("openssl 解 cookie 失败：%s" % p.stderr.decode("utf-8", "replace").strip()[:120])
        # openssl 解密时默认会校验并去掉 PKCS7 padding
        pt = p.stdout
    hh = hashlib.sha256(host.encode()).digest()
    if pt[:32] == hh:       # Chrome 130+ 在明文前加了 32 字节 host hash
        pt = pt[32:]
    return pt.decode("utf-8")


def get_json(path, cookie=None, timeout=20):
    headers = {"Accept": "application/json", "User-Agent": UA}
    if cookie:
        headers["Cookie"] = cookie
        headers["New-Api-User"] = USER_ID
    req = urllib.request.Request(BASE + path, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _fmt_ts(ts):
    return dt.datetime.fromtimestamp(ts, TZ_CN).strftime("%Y-%m-%d %H:%M:%S")


def fetch_balance():
    path, (host, name, enc, expires_utc) = find_cookie()
    cookie = "%s=%s" % (name, decrypt_cookie(host, enc))
    try:
        me = get_json("/api/user/self", cookie=cookie)
    except urllib.error.HTTPError as e:
        raise CookieError("灵鲸 /api/user/self 返回 HTTP %s（Chrome 登录态可能已过期：重新登录 tokease.cn）" % e.code)
    if not (isinstance(me, dict) and me.get("success") and isinstance(me.get("data"), dict)):
        msg = (me or {}).get("message", "") if isinstance(me, dict) else ""
        raise CookieError("灵鲸 /api/user/self 失败：%s（Chrome 登录态可能已过期：重新登录 tokease.cn）" % (msg or "unknown"))
    u = me["data"]
    try:
        st = (get_json("/api/status") or {}).get("data") or {}
    except Exception:
        st = {}
    qpu = float(st.get("quota_per_unit") or 500000)
    rate = float(st.get("usd_exchange_rate") or st.get("price") or 6.82)
    quota = int(u.get("quota") or 0)
    used = int(u.get("used_quota") or 0)
    exp = expires_utc / 1e6 - 11644473600 if expires_utc else 0
    return {
        "ok": True,
        "queried_at": dt.datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S +0800"),
        "balance_cny": round(quota / qpu * rate, 2),
        "quota": quota,
        "used_quota": used,
        "used_cny": round(used / qpu * rate, 2),
        "request_count": u.get("request_count"),
        "account": {"id": u.get("id"), "username": u.get("username"), "display_name": u.get("display_name"),
                    "group": u.get("group")},
        "quota_per_unit": qpu,
        "usd_exchange_rate": rate,
        "cookie_profile": path,
        "cookie_expires_at": _fmt_ts(exp) if exp > 0 else None,
    }


def main():
    ap = argparse.ArgumentParser(description="查询灵鲸（tokease.cn）账户实时余额")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()
    try:
        r = fetch_balance()
    except CookieError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 2
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        print("ERROR: 调灵鲸接口失败：%s" % e, file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(r, ensure_ascii=False))
    else:
        print("灵鲸余额 ¥%.2f（quota %s；已用 ¥%.2f；查询于 %s 北京；Chrome 登录态到 %s）"
              % (r["balance_cny"], f"{r['quota']:,}", r["used_cny"], r["queried_at"],
                 r["cookie_expires_at"] or "?"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
