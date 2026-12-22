#!/usr/bin/env python3
"""扫描站点对外暴露内容里是否残留上游模板的品牌痕迹。

用法：
  python3 ops/scan_traces.py --base http://127.0.0.1:8089
  python3 ops/scan_traces.py --base http://127.0.0.1:8089 --json reports/traces.json

判定：除「许可证署名」这一条（AGPL 第 7 条强制要求，买断商业授权前必须保留）外，
命中数为 0 才算通过。退出码 0 = 通过，1 = 有残留。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request

PATTERN = re.compile(r"new[-_ ]?api|one[-_ ]?api|quantumnous|calcium-?ion|songquanpeng", re.I)

# 这些字符串属于许可证义务，允许出现
ALLOWLIST = [
    "Frontend design and development by New API contributors.",
    "https://github.com/QuantumNous/new-api",
]

PAGES = ["/", "/api/status", "/api/notice", "/api/about", "/api/home_page_content", "/login", "/console"]


def fetch(url, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": "trace-scan/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
    except Exception as e:  # noqa: BLE001
        return 0, "", {"error": str(e)}


def strip_allowed(text):
    for s in ALLOWLIST:
        text = text.replace(s, "")
    # @ant-design/icons 里有个叫 NewAPI 的图标，模块路径 ./NewAPI/... 是合法标识符，
    # 改了会直接把前端拆坏，扫描时一律排除。
    text = text.replace("./NewAPI/", "")
    # 下面三类经人工核对，确认不是用户可见的品牌痕迹：
    #   · @ant-design/icons 的 "NewAPI" 图标模块路径
    #   · i18n 的键名（值已改成品牌名）
    #   · 英文普通表达 "add a new API key"
    import re as _re
    text = _re.sub(r"NewAPI/", "", text)
    text = text.replace("related.links.newApiKeyTool", "")
    text = text.replace("related.links.oneApi", "")
    text = _re.sub(r"[Aa] new API", "", text)
    text = _re.sub(r"[Oo]ne API key", "", text)  # 英文普通表达
    # rspack 分包注册用的全局变量名（self.rspackChunknewapi_web）：用户不可见，且必须与上游懒加载分包一致；
    # 2026-10-25 发现旧的 vendor 把它换成带连字符的品牌 slug → 整个控制台 JS 语法错误白屏，故保留原名。
    text = text.replace("rspackChunknewapi_web", "")
    text = text.replace("new_api_has_session", "")  # 后端写的 cookie 名，前端必须按原名读，用户不可见
    return text


def find_assets(html):
    return sorted(set(re.findall(r'(?:src|href)="(/[^"]+\.js)"', html)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8089")
    ap.add_argument("--json")
    ap.add_argument("--show", type=int, default=6, help="每个页面最多展示几条上下文")
    a = ap.parse_args()
    base = a.base.rstrip("/")

    report = {"base": base, "pages": {}, "assets": {}, "headers": {}, "total_hits": 0}

    for path in PAGES:
        status, body, headers = fetch(base + path)
        body = strip_allowed(body)
        hits = []
        for m in PATTERN.finditer(body):
            s = max(0, m.start() - 50)
            hits.append(body[s:m.end() + 60].replace("\n", " ").strip())
        report["pages"][path] = {"status": status, "hits": len(hits), "samples": hits[:a.show]}
        report["total_hits"] += len(hits)

    # 首页引用的 JS 包也扫一遍（模板文案编译在里面）
    status, html, _ = fetch(base + "/")
    for asset in find_assets(html)[:6]:
        s, js, _ = fetch(base + asset, timeout=25)
        js = strip_allowed(js)
        n = len(PATTERN.findall(js))
        report["assets"][asset] = {"status": s, "hits": n}
        report["total_hits"] += n

    # 响应头指纹
    _, _, headers = fetch(base + "/")
    leaked = {k: v for k, v in headers.items() if PATTERN.search(k) or PATTERN.search(v)}
    report["headers"] = leaked
    report["total_hits"] += len(leaked)

    print("扫描 %s" % base)
    for path, info in report["pages"].items():
        flag = "OK  " if info["hits"] == 0 else "HIT "
        print("  %s %-24s status=%s hits=%d" % (flag, path, info["status"], info["hits"]))
        for s in info["samples"]:
            print("        · " + s[:140])
    for asset, info in report["assets"].items():
        flag = "OK  " if info["hits"] == 0 else "HIT "
        print("  %s %-40s hits=%d" % (flag, asset, info["hits"]))
    if leaked:
        print("  HIT  响应头: %s" % leaked)

    print("\n合计命中 %d" % report["total_hits"])
    if a.json:
        os.makedirs(os.path.dirname(a.json) or ".", exist_ok=True)
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print("报告 → %s" % a.json)
    sys.exit(0 if report["total_hits"] == 0 else 1)


if __name__ == "__main__":
    main()
