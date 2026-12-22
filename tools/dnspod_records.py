#!/usr/bin/env python3
"""用腾讯云 API 密钥（DNSPod 新版 API v3）查看 / 添加 A 记录。只用标准库。

  TENCENTCLOUD_SECRET_ID=… TENCENTCLOUD_SECRET_KEY=… python3 tools/dnspod_records.py list 你的域名
  … python3 tools/dnspod_records.py ensure 你的域名 1.2.3.4 @ www api staff

ensure：每个子域名确保有且只有一条指向该 IP 的 A 记录（已有同值则跳过，不同值则改成该值）。
建议给一个只挂 QcloudDNSPodFullAccess 的子账号生成密钥，部署完可禁用。
"""
import datetime, hashlib, hmac, json, os, sys, time, urllib.request

HOST, SERVICE, VERSION = "dnspod.tencentcloudapi.com", "dnspod", "2021-03-23"


def call(action, payload):
    sid, skey = os.environ["TENCENTCLOUD_SECRET_ID"], os.environ["TENCENTCLOUD_SECRET_KEY"]
    ts = int(time.time())
    date = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d")
    body = json.dumps(payload)
    canonical = "POST\n/\n\ncontent-type:application/json; charset=utf-8\nhost:%s\nx-tc-action:%s\n\ncontent-type;host;x-tc-action\n%s" % (
        HOST, action.lower(), hashlib.sha256(body.encode()).hexdigest())
    scope = "%s/%s/tc3_request" % (date, SERVICE)
    to_sign = "TC3-HMAC-SHA256\n%d\n%s\n%s" % (ts, scope, hashlib.sha256(canonical.encode()).hexdigest())
    k = lambda key, msg: hmac.new(key, msg.encode(), hashlib.sha256).digest()
    sig = hmac.new(k(k(k(("TC3" + skey).encode(), date), SERVICE), "tc3_request"), to_sign.encode(), hashlib.sha256).hexdigest()
    req = urllib.request.Request("https://" + HOST, data=body.encode(), method="POST", headers={
        "Authorization": "TC3-HMAC-SHA256 Credential=%s/%s, SignedHeaders=content-type;host;x-tc-action, Signature=%s" % (sid, scope, sig),
        "Content-Type": "application/json; charset=utf-8", "Host": HOST, "X-TC-Action": action,
        "X-TC-Timestamp": str(ts), "X-TC-Version": VERSION})
    r = json.loads(urllib.request.urlopen(req, timeout=20).read())["Response"]
    if "Error" in r and r["Error"].get("Code") != "ResourceNotFound.NoDataOfRecord":
        raise SystemExit("%s 失败：%s %s" % (action, r["Error"]["Code"], r["Error"]["Message"]))
    return r


def records(domain):
    return call("DescribeRecordList", {"Domain": domain, "Limit": 3000}).get("RecordList") or []


def main():
    cmd, domain = sys.argv[1], sys.argv[2]
    if cmd == "list":
        for x in records(domain):
            print("%-8s %-6s %-4s %s" % (x["Name"], x["Type"], x["Line"], x["Value"]))
        return
    ip, subs = sys.argv[3], sys.argv[4:]
    have = records(domain)
    for sub in subs:
        mine = [x for x in have if x["Name"] == sub and x["Type"] == "A"]
        if any(x["Value"] == ip for x in mine):
            print("%s 已是 %s" % (sub, ip)); continue
        if mine:
            x = mine[0]
            call("ModifyRecord", {"Domain": domain, "RecordId": x["RecordId"], "SubDomain": sub, "RecordType": "A",
                                  "RecordLine": "默认", "Value": ip})
            print("%s %s → %s" % (sub, x["Value"], ip))
        else:
            call("CreateRecord", {"Domain": domain, "SubDomain": sub, "RecordType": "A", "RecordLine": "默认", "Value": ip, "TTL": 600})
            print("%s 新建 → %s" % (sub, ip))


if __name__ == "__main__":
    main()
