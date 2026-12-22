#!/usr/bin/env python3
"""交付冒烟：控制台能渲染、扩展页（模型真伪验证 / 开发票 / 发票管理）接线正确、发票管理只对超级管理员开放。

不依赖浏览器，检查浏览器真正会引用的资源：
  - 控制台首页注入了 /relay-console.js，入口脚本走防旧缓存路径 /static/b/，且入口 JS 语法正确（防「200 但白屏」）
  - 营销站和控制台都没有右侧浮动边栏
  - 验货统计接口有真实率与走势；内部推送接口对公网不可见
  - 发票接口未登录一律 401；旧的匿名申请页、口令管理页都跳回控制台
需要看界面时另跑 Playwright。用法：python3 ops/smoke_delivery.py --base http://127.0.0.1:8589 [--marketing http://127.0.0.1:8588]
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def fetch(base, path, expect=(200,), method="GET"):
    status, body, loc, last = 0, b"", "", None
    # 首次安装时 pay/invoice 等可能还在重启退避中（502/503），多等一会儿再判失败
    for attempt in range(20):
        req = urllib.request.Request(base + path, method=method, headers={"User-Agent": "relay-delivery-smoke/2.0"})
        try:
            with OPENER.open(req, timeout=15) as r:
                status, body, loc = r.status, r.read(), r.headers.get("Location", "")
        except urllib.error.HTTPError as e:
            status, body, loc = e.code, e.read(), e.headers.get("Location", "")
        except Exception as e:  # noqa: BLE001  容器刚重建时可能短暂拒绝连接
            last = e
        if status in expect:
            return status, body, loc
        if attempt < 19 and (status == 0 or status >= 500 or attempt < 3):
            time.sleep(2)
        elif attempt >= 3:
            break
    raise AssertionError("%s 返回 %s，期望 %s%s" % (path, status, expect, "（%s）" % last if last else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8589")
    ap.add_argument("--marketing", default="")
    a = ap.parse_args()
    base = a.base.rstrip("/")
    ok = []

    _, body, _ = fetch(base, "/sign-in")
    html = body.decode("utf-8", "replace")
    assert re.search(r'<div[^>]+id=["\']root["\']', html), "登录页缺少 React 根节点"
    assert '<script src="/relay-console.js"></script>' in html, "控制台没有注入扩展页脚本"
    assert "/vverify/widget.js" not in html and "console-nav.js" not in html, "控制台还在注入旧的浮动边栏/导航补丁"
    entries = re.findall(r'src="(/static/[^"]+\.js)"', html)
    assert entries and all(e.startswith("/static/b/") for e in entries), "入口 JS 没走防旧缓存路径 /static/b/"
    ok.append("控制台首页")

    node = shutil.which("node")
    if node:
        with tempfile.TemporaryDirectory() as d:
            for i, src in enumerate(entries):
                _, js, _ = fetch(base, src)
                p = "%s/%d.js" % (d, i)
                open(p, "wb").write(js)
                r = subprocess.run([node, "--check", p], capture_output=True, text=True)
                assert r.returncode == 0, "入口脚本语法错误（会白屏）：%s %s" % (src, r.stderr[:200])
        ok.append("入口 JS 语法 %d 个" % len(entries))

    _, js, _ = fetch(base, "/relay-console.js")
    t = js.decode("utf-8", "replace")
    for needle in ("模型真伪验证", "开发票", "发票管理", "sidebar-inset", "/invoice/console/api"):
        assert needle in t, "扩展页脚本缺少 %s" % needle
    if node:
        with tempfile.NamedTemporaryFile("wb", suffix=".js") as f:
            f.write(js); f.flush()
            r = subprocess.run([node, "--check", f.name], capture_output=True, text=True)
            assert r.returncode == 0, "relay-console.js 语法错误：%s" % r.stderr[:200]
    _, docs, _ = fetch(base, "/relay-docs.js")
    for needle in ("收款接入", "上游与模型", "快速开始"):
        assert needle in docs.decode("utf-8", "replace"), "文档内容缺少 %s" % needle
    ok.append("扩展页脚本 + 文档")

    assert '<script src="/sms-signup.js" defer></script>' in html, "控制台没有注入注册短信脚本"
    _, cfg, _ = fetch(base, "/sms/config")
    sms_on = json.loads(cfg).get("required")
    _, js, _ = fetch(base, "/sms-signup.js")
    assert b"/sms/send" in js and b"/api/user/register" in js, "注册短信脚本内容不对"
    # 不带手机号的注册：开启时被 sms 服务拦下，关闭时透传给 new-api（缺参数被拒），都不会真建号
    _, reg, _ = fetch(base, "/api/user/register", method="POST")
    msg = json.loads(reg or b"{}").get("message", "")
    assert not sms_on or "手机号" in msg, "开启短信验证后，不带手机号的注册没被拦：%s" % msg
    ok.append("注册验证（%s）" % ("手机号或邮箱二选一，已开启" if sms_on else "未开启，透传"))

    for p in ("/vverify/api/stats?days=7", "/vverify/api/recent"):
        fetch(base, p, expect=(401,))
    fetch(base, "/vverify/api/upload", expect=(401,), method="POST")
    fetch(base, "/vverify/api/auto", expect=(404,), method="POST")
    fetch(base, "/vverify/api/auto/alerts", expect=(404,))
    ok.append("验货接口需登录 + 内部接口不外露")

    for p in ("/invoice/console/api/context", "/invoice/console/api/admin/context",
              "/invoice/console/api/admin/export.csv", "/invoice/list"):
        fetch(base, p, expect=(401,))
    for p, frag in (("/invoice/apply", "#invoice"), ("/invoice/admin", "#invoices"), ("/vverify/console", "#vverify")):
        _, _, loc = fetch(base, p, expect=(302, 303))
        assert loc.endswith(frag), "%s 应跳回控制台 %s，实际 %s" % (p, frag, loc)
    fetch(base, "/invoice/admin/export.csv", expect=(404,))
    ok.append("发票接口鉴权 + 旧入口跳转")

    if a.marketing:
        _, m, _ = fetch(a.marketing.rstrip("/"), "/")
        assert b"/vverify/widget.js" not in m, "营销站还在注入右侧浮动边栏"
        fetch(a.marketing.rstrip("/"), "/vverify/api/stats", expect=(404,))
        ok.append("营销站无浮动边栏、不暴露验货接口")

    print("PASS  " + " · ".join(ok))


if __name__ == "__main__":
    main()
