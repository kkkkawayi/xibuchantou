#!/usr/bin/env python3
"""把上游前端产物里的模板品牌字符串，在边缘换成我方品牌（不改 Go 源码、不重新构建）。

做法：抓 new-api 首页引用的 /static/js/*.js 与 *css，对每个文件做**受保护的字符串替换**，
写到 dist/static/ 下；nginx 用 `location /static/ { alias /srv/dist/static/; }` 优先命中本地副本，
没抓到的文件再回落到上游。

受保护：AGPL-3.0 第 7 条强制要求保留的署名与项目链接，先替换成占位符，替换完再还原。
许可证义务见 docs/合规与许可证说明.md。

用法：
  python3 tools/vendor_frontend.py --base http://127.0.0.1:8089 --brand guoyun-zhishu
  python3 tools/vendor_frontend.py --base ... --brand ... --verify
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "dist")

# 许可证要求的字符串：先冻结，替换完再原样放回
PROTECT = [
    "Frontend design and development by New API contributors.",
    "https://github.com/QuantumNous/new-api",
]

# 顺序有意义：长的先替换
RULES = [
    ("github.com/QuantumNous/new-api/issues", "ISSUES_URL"),
    ("github.com/QuantumNous/new-api/releases", "RELEASES_URL"),
    ("docs.newapi.pro", "DOCS_URL"),
    ("docs.new-api.pro", "DOCS_URL"),
    ("github.com/QuantumNous/new-api", "GITHUB_URL"),
    ("github.com/Calcium-Ion/new-api", "GITHUB_URL"),
    ("QuantumNous", "BRAND_NAME"),
    ("Calcium-Ion", "BRAND_NAME"),
    ("newapi", "BRAND_SLUG"),
    ("new-api", "BRAND_SLUG"),
    ("new_api", "BRAND_SLUG"),
    ("New API", "BRAND_NAME"),
    ("One API", "BRAND_NAME"),
    ("one-api", "BRAND_SLUG"),
]


def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "vendor-frontend/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def precompress(out_root, entries=None):
    """给本地副本生成 .gz（nginx gzip_static 直接发，不用每次现压）；有 pigz 用 -11（zopfli，比 nginx 现压的 6 级小 7% 左右）。
    顺便写 entry.json（控制台首屏要的入口脚本清单），营销站空闲时据此预取，客户点「控制台」时就不用再等下载。"""
    import gzip
    import shutil as _sh
    import subprocess
    pigz = _sh.which("pigz")
    n = 0
    for d, _, files in os.walk(out_root):
        for fn in files:
            if not fn.endswith((".js", ".css")):
                continue
            src = os.path.join(d, fn)
            try:
                if pigz:
                    subprocess.run([pigz, "-11", "-k", "-f", "-n", src], check=True, capture_output=True, timeout=600)
                else:
                    with open(src, "rb") as fi, gzip.open(src + ".gz", "wb", compresslevel=9, mtime=0) as fo:
                        _sh.copyfileobj(fi, fo)
                n += 1
            except Exception as e:  # noqa: BLE001  压不了就让 nginx 现压，不影响可用
                print("  预压缩跳过 %s（%s）" % (src, e))
    if entries is not None:
        # 控制台 HTML 里入口脚本被 nginx 改写到 /static/b/（见 relay.conf.tmpl），预取也要用同一个地址才能命中缓存
        paths = ["/static/b/" + p[len("/static/"):] if p.startswith("/static/") else p for p in entries]
        with open(os.path.join(out_root, "entry.json"), "w", encoding="utf-8") as f:
            json.dump({"assets": paths}, f)
    print("预压缩 %d 个文件（%s）" % (n, "pigz -11" if pigz else "gzip -9"))


def assets_from_html(html):
    return sorted(set(re.findall(r'(?:src|href)="(/(?:static|assets)/[^"]+\.(?:js|css))"', html)))


def transform(text, brand):
    # 先把「许可证链接的派生路径」处理掉，否则会被下面的 protect 保护住前缀而匹配不到
    text = text.replace("github.com/QuantumNous/new-api/issues", brand.get("issues_url", ""))
    text = text.replace("github.com/QuantumNous/new-api/releases", brand.get("releases_url", ""))
    for i, s in enumerate(PROTECT):
        text = text.replace(s, "\x00PROTECT%d\x00" % i)
    text = text.replace("NewAPI/", "\x00ICON\x00/")  # @ant-design/icons 的 NewAPI 图标，别动
    text = text.replace("NewAPI", "BRAND_NAME")  # 渠道类型等展示文案（图标路径已被上面保护）
    for src, key in RULES:
        if key == "ISSUES_URL":
            dst = brand.get("issues_url", brand.get("source_url", ""))
        elif key == "RELEASES_URL":
            dst = brand.get("releases_url", brand.get("source_url", ""))
        elif key == "DOCS_URL":
            dst = brand.get("docs_url", "")
        elif key == "GITHUB_URL":
            dst = brand.get("source_url", "")
        elif key == "BRAND_NAME":
            dst = brand["name"]
        else:
            dst = brand["slug"].replace("_", "-")
            # 夹在标识符里的（如 rspack 的全局 self.rspackChunknewapi_web）一律不动：
            # 换成 slug 会变成 self.rspackChunkguoyun-zhishu_web —— JS 语法错误、控制台白屏（2026-10-25 实测）；
            # 换成合法标识符也不行，没被本地化的懒加载分包仍按原名注册，会对不上。用户看不到这些标识符。
            text = re.sub(r"(?<=[A-Za-z0-9_$])%s|%s(?=[A-Za-z0-9_$])" % (re.escape(src), re.escape(src)),
                          "\x00IDENT%d\x00" % RULES.index((src, key)), text)
        text = text.replace(src, dst)
        text = text.replace("\x00IDENT%d\x00" % RULES.index((src, key)), src)
    text = text.replace("\x00ICON\x00/", "NewAPI/")
    for i, s in enumerate(PROTECT):
        text = text.replace("\x00PROTECT%d\x00" % i, s)
    return text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8089")
    ap.add_argument("--brand", default="guoyun-zhishu")
    ap.add_argument("--brand-json", default=None)
    ap.add_argument("--precompress-only", action="store_true",
                    help="不重新抓取，只给现有 dist/static 补 .gz 和 entry.json（入口按 --base 首页解析）")
    a = ap.parse_args()
    if a.precompress_only:
        html = fetch(a.base.rstrip("/") + "/").decode("utf-8", "replace")
        precompress(os.path.join(OUT, "static"), assets_from_html(html))
        return

    if a.brand_json:
        brand = json.load(open(a.brand_json, encoding="utf-8"))
    else:
        brand = json.load(open(os.path.join(ROOT, "brands", a.brand, "brand.json"), encoding="utf-8"))
    base = a.base.rstrip("/")

    html = fetch(base + "/").decode("utf-8", "replace")
    assets = assets_from_html(html)
    if not assets:
        raise SystemExit("首页里没找到 /static 资源，检查 base 是否正确")

    out_root = os.path.join(OUT, "static")
    total = 0
    for path in assets:
        try:
            body = fetch(base + path)
        except Exception as e:  # noqa: BLE001
            print("  跳过 %s（%s）" % (path, e))
            continue
        text = body.decode("utf-8", "replace")
        before = len(re.findall(r"new[-_ ]?api|one[-_ ]?api|quantumnous|calcium-?ion", text, re.I))
        new = transform(text, brand)
        after = len(re.findall(r"new[-_ ]?api|one[-_ ]?api|quantumnous|calcium-?ion", new, re.I))
        rel = path.lstrip("/")
        dest = os.path.join(out_root, rel[len("static/"):] if rel.startswith("static/") else rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            f.write(new)
        total += before - after
        print("  %-52s %3d → %3d" % (path, before, after))

    print("\n共替换 %d 处；输出目录 %s" % (total, out_root))
    precompress(out_root, assets)


if __name__ == "__main__":
    main()
