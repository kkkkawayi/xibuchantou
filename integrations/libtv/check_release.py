#!/usr/bin/env python3
"""检查 LibTV 接入文件的发布链是否一致。

比较三处：
  1. 本地源：integrations/libtv/
  2. 站点副本：site/market/docs/libtv/（以及 docs/ 根的 libtv.html、libtv-setup.html）
  3. 线上（可选 --online）：https://api.xibuchantou.com/market/docs/...

用法：
  python3 integrations/libtv/check_release.py
  python3 integrations/libtv/check_release.py --online
  python3 integrations/libtv/check_release.py --base-url https://经销商站点/market/docs --online

任何一处 sha256 不一致、文件缺失/多出、版本号不一致，都会逐条打印 FAIL 并以退出码 1 结束。
只读，不修改任何文件；不部署、不上传。
"""

import argparse
import hashlib
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]
LOCAL_DIR = ROOT / "integrations" / "libtv"
SITE_DIR = ROOT / "site" / "market" / "docs" / "libtv"
DOCS_DIR = ROOT / "site" / "market" / "docs"
DEFAULT_BASE = "https://api.xibuchantou.com/market/docs"
EXCLUDE = {"check_release.py"}
UA = "libtv-check-release/1.0"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(262144), b""):
            h.update(chunk)
    return h.hexdigest()


def list_files(directory):
    out = {}
    if not directory.is_dir():
        return out
    for p in sorted(directory.iterdir()):
        if p.is_file() and p.name not in EXCLUDE and not p.name.startswith(".") and not p.name.endswith(".pyc"):
            out[p.name] = p
    return out


def version_of(path):
    try:
        text = path.read_text("utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else ""


def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def main(argv=None):
    ap = argparse.ArgumentParser(description="检查 LibTV 发布链（本地 / 站点副本 / 线上）是否一致")
    ap.add_argument("--online", action="store_true", help="同时下载线上文件比较")
    ap.add_argument("--base-url", default=DEFAULT_BASE, help=f"线上文档目录（默认 {DEFAULT_BASE}）")
    args = ap.parse_args(argv)

    failures = []
    local = list_files(LOCAL_DIR)
    site = list_files(SITE_DIR)
    if not local:
        failures.append(f"本地目录不存在或为空：{LOCAL_DIR}")

    print(f"本地：{LOCAL_DIR}")
    print(f"站点：{SITE_DIR}")
    print("")
    print(f"{'文件':32} {'本地':12} {'站点':12} 结果")
    print("-" * 72)
    for name in sorted(set(local) | set(site)):
        lp, sp = local.get(name), site.get(name)
        if lp is None:
            failures.append(f"站点副本多出文件：{name}（本地没有）")
            print(f"{name:32} {'-':12} {'有':12} FAIL 站点多出")
            continue
        if sp is None:
            failures.append(f"站点副本缺少文件：{name}")
            print(f"{name:32} {'有':12} {'-':12} FAIL 站点缺失")
            continue
        lh, sh = sha256(lp), sha256(sp)
        ok = lh == sh
        if not ok:
            failures.append(f"本地与站点副本不一致：{name}（本地 {lh[:12]} / 站点 {sh[:12]}）")
        print(f"{name:32} {lh[:12]:12} {sh[:12]:12} {'OK' if ok else 'FAIL'}")

    for name in ("libtv_xishu.py", "libtv_xishu_setup.py"):
        lv, sv = version_of(local.get(name, Path("/nonexistent"))), version_of(site.get(name, Path("/nonexistent")))
        if lv or sv:
            print(f"版本 {name}: 本地 {lv or '?'} / 站点 {sv or '?'}")
            if lv != sv:
                failures.append(f"版本号不一致：{name}（本地 {lv or '?'} / 站点 {sv or '?'}）")

    # docs 根的两个页面只有站点版本；本地无对应源文件，--online 时校验站点 vs 线上
    online_targets = [(name, DOCS_DIR / name) for name in ("libtv.html", "libtv-setup.html")]
    if not args.online:
        print("")
        print("docs 根页面（libtv.html / libtv-setup.html）：需要 --online 才能和线上比较")

    if args.online:
        base = args.base_url.rstrip("/")
        print("")
        print(f"线上：{base}/")
        print(f"{'文件':32} {'站点':12} {'线上':12} 结果")
        print("-" * 72)
        targets = [(name, SITE_DIR / name) for name in sorted(local)] + online_targets
        for name, sp in targets:
            if not sp.exists():
                failures.append(f"站点文件缺失，无法与线上比较：{sp}")
                print(f"{name:32} {'-':12} {'?':12} FAIL 站点缺失")
                continue
            url = base + "/" + (name if name in ("libtv.html", "libtv-setup.html") else "libtv/" + name)
            try:
                data = fetch(url)
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                failures.append(f"线上下载失败：{url}（{e}）")
                print(f"{name:32} {sha256(sp)[:12]:12} {'-':12} FAIL 下载失败")
                continue
            sh = sha256(sp)
            oh = hashlib.sha256(data).hexdigest()
            ok = sh == oh
            if not ok:
                failures.append(f"站点副本与线上不一致：{name}（站点 {sh[:12]} / 线上 {oh[:12]}）")
            print(f"{name:32} {sh[:12]:12} {oh[:12]:12} {'OK' if ok else 'FAIL'}")

    print("")
    if failures:
        print(f"FAIL：{len(failures)} 个问题")
        for item in failures:
            print(f"  - {item}")
        print("")
        print("修复：改 integrations/libtv/ 后同步到 site/market/docs/libtv/，再按发布流程更新线上。")
        return 1
    print("PASS：本地 / 站点副本" + (" / 线上" if args.online else "") + " 全部一致。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
