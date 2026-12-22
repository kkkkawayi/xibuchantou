#!/usr/bin/env python3
"""算力页「最新报价」每日同步：抓上游（灵鲸 tokease.cn 的算力页内容）里的两张报价表，生成 dist/compute.json。

上游算力页是一段静态 HTML（/api/compute-page/content），两张表：
  · 算力租赁报价（rental-panel）：型号 / 显存 / 规格 / 价格（元/月，写成「6,800 / 月」「1.3 万 / 月」）
  · 设备采购报价（device-panel）：型号 / 显存 / 规格 / 价格（元，写成「30 万」）
本脚本只取表格数字，不取对方的联系方式、表单、文案；页面上的顾问电话 / 微信由本站品牌配置提供。

价格按 --markup 倍率加价（默认 1.0 = 与上游一致），租赁取整到百元、采购取整到千元。
抓取或解析失败、行数异常时保留上一份 compute.json 不动，退出码 1（cron 日志里能看到）。

用法（服务器 root crontab，与模型价格同步同一时段）：
  python3 ops/sync_compute.py [--source URL] [--markup 1.0] [--dry-run]
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "dist", "compute.json")
HISTORY = os.path.join(ROOT, "dist", "compute-history.jsonl")
SOURCE = "https://tokease.cn/api/compute-page/content"
ROW = re.compile(r'<td data-label="型号">(.*?)</td>\s*<td data-label="显存">(.*?)</td>\s*'
                 r'<td data-label="规格">(.*?)</td>\s*<td data-label="价格">(.*?)</td>', re.S)


def text(frag):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", frag))).strip()


def parse_price(s):
    """「6,800 / 月」→ 6800；「1.3 万 / 月」→ 13000；「30 万」→ 300000。解析不了返回 None。"""
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*(万)?", s)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    return int(round(v * 10000)) if m.group(2) else int(round(v))


def parse_table(page, panel_id):
    i = page.find('id="%s"' % panel_id)
    if i < 0:
        return None
    j = page.find("</table>", i)
    rows = []
    for name, mem, spec, price in ROW.findall(page[i:j if j > 0 else None]):
        recommended = "recommended" in name
        name = text(re.sub(r'<span class="recommended">.*?</span>', "", name, flags=re.S))
        value = parse_price(text(price))
        if not name or value is None or value <= 0:
            continue
        rows.append({"model": name, "memory": text(mem), "spec": text(spec), "price": value, "recommended": recommended})
    return rows


def round_to(v, step):
    return int(max(step, round(v / step) * step))


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (relay compute sync)", "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read(2 << 20).decode("utf-8", "replace")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=os.environ.get("COMPUTE_SOURCE", SOURCE))
    ap.add_argument("--markup", type=float, default=float(os.environ.get("COMPUTE_MARKUP", "1.0")))
    ap.add_argument("--file", help="从本地 HTML 文件解析（测试用）")
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not 0.5 <= a.markup <= 5:
        sys.exit("markup 超出范围（0.5–5）")
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        page = open(a.file, encoding="utf-8").read() if a.file else fetch(a.source)
    except Exception as e:  # noqa: BLE001
        print("[%s] 算力报价同步失败：抓取出错 %s，保留上一份" % (stamp, e))
        return 1
    rental, device = parse_table(page, "rental-panel"), parse_table(page, "device-panel")
    if not rental or not device or len(rental) < 3 or len(device) < 3:
        print("[%s] 算力报价同步失败：解析到租赁 %s 行、采购 %s 行（页面结构可能变了），保留上一份"
              % (stamp, len(rental or []), len(device or [])))
        return 1
    for r in rental:
        r["price"] = round_to(r["price"] * a.markup, 100)
    for r in device:
        r["price"] = round_to(r["price"] * a.markup, 1000)
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日更新", text(page))
    prev = {}
    try:
        prev = json.load(open(a.out, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    old = {(k, r["model"], r["memory"], r["spec"]): r["price"] for k in ("rental", "device") for r in prev.get(k) or []}
    changes = []
    for k, rows in (("rental", rental), ("device", device)):
        for r in rows:
            o = old.get((k, r["model"], r["memory"], r["spec"]))
            if o is not None and o != r["price"]:
                changes.append({"table": k, "model": r["model"], "memory": r["memory"], "from": o, "to": r["price"]})
    today = time.strftime("%Y-%m-%d")
    data = {
        "synced_at": int(time.time()),
        "date": today,                                 # 本站核对（同步）日期，页面显示用
        "source_date": "%s-%02d-%02d" % (m.group(1), int(m.group(2)), int(m.group(3))) if m else "",
        "price_changed_at": today if changes or not prev else prev.get("price_changed_at", today),
        "markup": a.markup,
        "rental": rental,
        "device": device,
        "changes": changes,
    }
    if a.dry_run:
        print(json.dumps(data, ensure_ascii=False, indent=1))
        return 0
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.chmod(a.out + ".tmp", 0o644)
    os.replace(a.out + ".tmp", a.out)                  # dist 是整目录挂载，换 inode 没问题
    if changes or not prev:
        with open(HISTORY if a.out == OUT else a.out + ".history.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": data["synced_at"], "changes": changes, "rows": len(rental) + len(device)}, ensure_ascii=False) + "\n")
    print("[%s] 算力报价同步完成：租赁 %d 款、采购 %d 款，变动 %d 项，上游标注日期 %s"
          % (stamp, len(rental), len(device), len(changes), data["source_date"] or "无"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
