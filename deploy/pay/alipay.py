"""支付宝开放平台 RSA2 签名/验签（纯标准库，无第三方依赖）。

为什么要自己写：容器里只有一个 `python:3.12-alpine`，装不了 cryptography。
而 RSA2(PKCS#1 v1.5 + SHA-256) 的签名本身只有几十行——只要能把 PEM 里的
模数 n 和私钥指数 d 解析出来就行。

用法：
    from alipay import sign, verify, build_query

    params = {"app_id": "...", "method": "alipay.trade.query", "out_trade_no": "..."}
    qs = build_query(params)                 # 按 key 排序、URL 编码
    params["sign"] = sign(qs, private_key)   # 用应用私钥签
    # 收到异步通知时用支付宝公钥验：
    ok = verify(build_query(notify_params_without_sign), notify["sign"], alipay_public_key)
"""
from __future__ import annotations

import base64
import hashlib
import re
import urllib.parse

# SHA-256 的 DigestInfo 前缀（RFC 8017 里 PKCS#1 v1.5 要求）
_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


# ---------------------------------------------------------------- ASN.1

def _der_read(buf: bytes, pos: int):
    """读一个 TLV，返回 (tag, value, 下一个位置)。"""
    tag = buf[pos]
    pos += 1
    length = buf[pos]
    pos += 1
    if length & 0x80:
        n = length & 0x7F
        length = int.from_bytes(buf[pos:pos + n], "big")
        pos += n
    return tag, buf[pos:pos + length], pos + length


def _der_seq(buf: bytes):
    tag, val, _ = _der_read(buf, 0)
    if tag != 0x30:
        raise ValueError("不是 SEQUENCE")
    out, pos = [], 0
    while pos < len(val):
        t, v, pos = _der_read(val, pos)
        out.append((t, v))
    return out


def _pem_to_der(pem: str) -> bytes:
    body = re.sub(r"-----[^-]+-----", "", pem)
    body = re.sub(r"\s+", "", body)
    return base64.b64decode(body)


def _parse_private_key(pem: str):
    """支持 PKCS#8（BEGIN PRIVATE KEY）、PKCS#1（BEGIN RSA PRIVATE KEY），
    以及支付宝密钥工具导出的不带头尾的纯 base64（两种格式都可能），按 DER 结构自动识别。"""
    items = _der_seq(_pem_to_der(pem))
    if len(items) >= 3 and items[1][0] == 0x30 and items[2][0] == 0x04:
        # PKCS#8：SEQUENCE { version, AlgorithmIdentifier, OCTET STRING(内层 PKCS#1) }
        items = _der_seq(items[2][1])
    ints = [v for t, v in items if t == 0x02]
    n, d = ints[1], ints[3]
    return int.from_bytes(n, "big"), int.from_bytes(d, "big")


def _parse_public_key(pem: str):
    """支持 SPKI（BEGIN PUBLIC KEY，支付宝后台复制出来的就是这种的纯 base64）与 PKCS#1。"""
    items = _der_seq(_pem_to_der(pem))
    if items and items[0][0] == 0x30:
        # SPKI: SEQUENCE { AlgorithmIdentifier, BIT STRING(RSA PUBLIC KEY) }
        bits = next(v for t, v in items if t == 0x03)
        items = _der_seq(bits[1:])  # 去掉 unused-bits 字节
    ints = [v for t, v in items if t == 0x02]
    return int.from_bytes(ints[0], "big"), int.from_bytes(ints[1], "big")


# ---------------------------------------------------------------- RSA

def _pkcs1_pad(msg: bytes, k: int) -> bytes:
    if len(msg) > k - 11:
        raise ValueError("消息太长")
    ps = b"\xff" * (k - len(msg) - 3)
    return b"\x00\x01" + ps + b"\x00" + msg


def _rsa_sign_raw(data: bytes, n: int, d: int) -> bytes:
    k = (n.bit_length() + 7) // 8
    m = int.from_bytes(_pkcs1_pad(data, k), "big")
    s = pow(m, d, n)
    return s.to_bytes(k, "big")


def _rsa_verify_raw(sig: bytes, data: bytes, n: int, e: int) -> bool:
    k = (n.bit_length() + 7) // 8
    if len(sig) != k:
        return False
    m = pow(int.from_bytes(sig, "big"), e, n)
    em = m.to_bytes(k, "big")
    expect = _pkcs1_pad(data, k)
    return em == expect


def sign(content: str, private_key_pem: str) -> str:
    """对 content 做 RSA2(SHA-256) 签名，返回 base64。"""
    n, d = _parse_private_key(private_key_pem)
    digest = _SHA256_PREFIX + hashlib.sha256(content.encode("utf-8")).digest()
    return base64.b64encode(_rsa_sign_raw(digest, n, d)).decode()


def verify(content: str, signature_b64: str, public_key_pem: str) -> bool:
    n, e = _parse_public_key(public_key_pem)
    digest = _SHA256_PREFIX + hashlib.sha256(content.encode("utf-8")).digest()
    try:
        return _rsa_verify_raw(base64.b64decode(signature_b64), digest, n, e)
    except Exception:
        return False


# ---------------------------------------------------------------- 报文

def build_query(params: dict, exclude=("sign", "sign_type")) -> str:
    """支付宝的待签名串：去掉 sign/sign_type 与空值，按 key 升序，用 & 连接原始值。"""
    items = sorted((k, v) for k, v in params.items()
                   if k not in exclude and v not in (None, ""))
    return "&".join("%s=%s" % (k, v) for k, v in items)


def to_form(params: dict) -> str:
    """发给支付宝的请求体（URL 编码 + sign_type=RSA2）。"""
    p = dict(params)
    p.setdefault("sign_type", "RSA2")
    return urllib.parse.urlencode(p)


def verify_notify(form: dict, alipay_public_key_pem: str) -> bool:
    """校验异步通知。注意：验签用的串要排除 sign 与 sign_type。"""
    sig = form.get("sign", "")
    if not sig:
        return False
    return verify(build_query(form), sig, alipay_public_key_pem)


# ---------------------------------------------------------------- 开放平台客户端（v2 gateway.do）

GATEWAY_PROD = "https://openapi.alipay.com/gateway.do"
GATEWAY_SANDBOX = "https://openapi-sandbox.dl.alipaydev.com/gateway.do"


class AlipayError(Exception):
    pass


def _raw_object(text: str, key: str) -> str:
    """从响应原文里截出 "key": 后面那个 JSON 对象的原始文本（支付宝对这段原文签名，不能 json 再序列化）。"""
    at = text.find('"%s"' % key)
    if at < 0:
        raise AlipayError("响应里没有 %s" % key)
    start = text.index("{", text.index(":", at))
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    raise AlipayError("响应 JSON 不完整")


class Client:
    """只用公钥模式（不是公钥证书模式）。签名规则：
    - 请求：除 sign 外的所有非空参数（含 sign_type）按 key 排序拼接后 RSA2 签名；
    - 同步响应：对 xxx_response 对象的原文验签；
    - 异步通知：剔除 sign、sign_type 后验签（verify_notify）。"""

    def __init__(self, app_id, private_key_pem, alipay_public_key_pem, gateway=GATEWAY_PROD, timeout=8):
        self.app_id = app_id
        self.private_key = private_key_pem
        self.public_key = alipay_public_key_pem
        self.gateway = gateway
        self.timeout = timeout
        _parse_private_key(private_key_pem)    # 格式不对尽早报错
        _parse_public_key(alipay_public_key_pem)

    def _params(self, method, biz, extra):
        import json
        import time
        p = {"app_id": self.app_id, "method": method, "format": "JSON", "charset": "utf-8",
             "sign_type": "RSA2", "version": "1.0",
             "timestamp": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 8 * 3600)),
             "biz_content": json.dumps(biz, ensure_ascii=False, separators=(",", ":"))}
        p.update({k: v for k, v in (extra or {}).items() if v})
        p["sign"] = sign(build_query(p, exclude=("sign",)), self.private_key)
        return p

    def page_url(self, method, biz, **extra) -> str:
        """电脑网站 / 手机网站支付：返回让浏览器跳过去的支付宝地址（GET）。"""
        return self.gateway + "?" + urllib.parse.urlencode(self._params(method, biz, extra))

    def call(self, method, biz, **extra) -> dict:
        """调用接口并验签，返回 xxx_response 里的对象（含 code / sub_code / sub_msg）。网络错误抛 AlipayError。"""
        import json
        import urllib.request
        body = urllib.parse.urlencode(self._params(method, biz, extra)).encode()
        req = urllib.request.Request(self.gateway, data=body, headers={
            "Content-Type": "application/x-www-form-urlencoded;charset=utf-8"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=self.timeout) as r:
                text = r.read(1 << 20).decode("utf-8")
        except Exception as e:
            raise AlipayError("连接支付宝失败：%s" % type(e).__name__)
        return self.parse_response(method, text)

    def parse_response(self, method, text) -> dict:
        import json
        try:
            obj = json.loads(text)
        except ValueError:
            raise AlipayError("支付宝返回的不是 JSON")
        key = method.replace(".", "_") + "_response"
        if key not in obj and "error_response" in obj:
            key = "error_response"
        data = obj.get(key)
        if not isinstance(data, dict):
            raise AlipayError("响应里没有 %s" % key)
        sig = obj.get("sign")
        if sig:
            raw = _raw_object(text, key)
            # 与官方 SDK 一致：原文验不过时把转义斜杠 \/ 还原成 / 再验一次
            if not verify(raw, sig, self.public_key) and not verify(raw.replace("\\/", "/"), sig, self.public_key):
                raise AlipayError("响应验签失败（支付宝公钥填错了，或者填成了应用公钥）")
        elif data.get("code") == "10000":
            raise AlipayError("成功响应却没有签名，拒绝采信")
        data = dict(data)
        data["_signed"] = bool(sig)  # 调用方据此决定能不能采信失败类结论（比如"交易不存在"）
        return data
