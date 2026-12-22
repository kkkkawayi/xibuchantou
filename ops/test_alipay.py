#!/usr/bin/env python3
"""支付宝 RSA2 签名库自测：本地生成一对密钥，验证签名/验签互通、篡改必失败。

不联网、不花钱、不需要真实 APPID。真实联调要等甲方给应用私钥。

用法：python3 ops/test_alipay.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "deploy", "pay"))
import alipay  # noqa: E402

OK = []


def check(name, cond, detail=""):
    OK.append(bool(cond))
    print("  %s %-42s %s" % ("PASS" if cond else "FAIL", name, detail))


def gen_keypair(tmp):
    """用 openssl 生成 RSA2048 私钥（PKCS#8）并导出公钥。"""
    priv = os.path.join(tmp, "k.pem")
    pub = os.path.join(tmp, "pub.pem")
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt",
                    "rsa_keygen_bits:2048", "-out", priv], check=True, capture_output=True)
    subprocess.run(["openssl", "rsa", "-in", priv, "-pubout", "-out", pub],
                   check=True, capture_output=True)
    return open(priv, encoding="utf-8").read(), open(pub, encoding="utf-8").read()


def main():
    if not shutil.which("openssl"):
        raise SystemExit("需要 openssl 生成测试密钥")
    tmp = tempfile.mkdtemp(prefix="alipay-test-")
    try:
        priv, pub = gen_keypair(tmp)
        print("RSA2 签名库自测")

        params = {
            "app_id": "2021000000000000",
            "method": "alipay.trade.precreate",
            "charset": "utf-8",
            "sign_type": "RSA2",
            "timestamp": "2026-10-22 10:00:00",
            "version": "1.0",
            "biz_content": '{"out_trade_no":"T20261022001","total_amount":"0.01","subject":"测试"}',
        }
        content = alipay.build_query(params)
        check("待签名串排除 sign/sign_type", "sign_type" not in content and "sign=" not in content,
              content[:60] + "…")

        sig = alipay.sign(content, priv)
        check("签名产出非空 base64", len(sig) > 100, "%d 字节" % len(sig))
        check("验签通过", alipay.verify(content, sig, pub))
        check("篡改内容后验签失败", not alipay.verify(content + "x", sig, pub))
        tampered = sig[:-4] + ("AAAA" if not sig.endswith("AAAA") else "BBBB")
        check("篡改签名后验签失败", not alipay.verify(content, tampered, pub))

        # 异步通知验签
        notify = {
            "app_id": "2021000000000000", "out_trade_no": "T20261022001",
            "trade_no": "2026102222001400000123456789", "trade_status": "TRADE_SUCCESS",
            "total_amount": "0.01", "gmt_payment": "2026-10-22 10:00:05",
        }
        ncontent = alipay.build_query(notify)
        notify["sign"] = alipay.sign(ncontent, priv)
        notify["sign_type"] = "RSA2"
        check("异步通知验签通过（排除 sign_type）", alipay.verify_notify(notify, pub))
        notify["total_amount"] = "999.00"
        check("通知被改金额后验签失败", not alipay.verify_notify(notify, pub))

        # PKCS#1 格式私钥也要能解析（很多工具导出的是这种）
        p1 = subprocess.run(["openssl", "rsa", "-in", os.path.join(tmp, "k.pem"),
                             "-traditional", "-outform", "PEM"],
                            check=True, capture_output=True, text=True).stdout
        if "BEGIN RSA PRIVATE KEY" in p1:
            sig2 = alipay.sign(content, p1)
            check("PKCS#1 私钥也能签且验签通过", alipay.verify(content, sig2, pub))
        else:
            check("PKCS#1 私钥也能签且验签通过", True, "跳过（openssl 未输出 PKCS#1）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    ok = sum(OK)
    print("\n结果：%d/%d 通过" % (ok, len(OK)))
    sys.exit(0 if ok == len(OK) else 1)


if __name__ == "__main__":
    main()
