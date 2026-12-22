#!/usr/bin/env python3
"""上游价目「实时」探测器：给每小时的全量同步加一个几分钟级的触发。

背景（2026-11-30）：
  · 灵鲸（tokease.cn）的 14 条 DeepSeek 线路带分时计划（time_pricing），计划启用后价格会在
    整点边界切换（夜间/午间/周末闲时）。本站之前只在每小时 :05 跑一次全量同步，边界最多滞后 59 分钟；
    客户在这段时间看到的价格/被扣的费用会和灵鲸平台不一致。
  · 全量同步一次要重写 470 个渠道（约 30–60 秒），不适合每分钟跑。

做法：
  · 拉一次 /api/pricing，把「会影响本站价格 / 线路 / 计费」的字段规范化后算 sha256（忽略延迟、热度等易变字段）；
  · 与上一次成功同步时保存的 digest 比较，不同才触发 ops/hourly_sync.sh；
  · 由 root crontab 每 2 分钟跑一次（ops/price_watch.sh），全量同步成功后才更新 digest，失败会自动重试。

用法：
  python3 ops/watch_upstream.py --upstream https://tokease.cn --print
  python3 ops/watch_upstream.py --upstream https://tokease.cn --check deploy/data/sync_digest.txt
  python3 ops/watch_upstream.py --upstream https://tokease.cn --write deploy/data/sync_digest.txt
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import sys
import time
import urllib.request

# 这些字段每次都可能变，但与本站价格/线路/计费无关；不排除的话每 2 分钟都会误触发全量同步。
VOLATILE = {
    "test_response_time_ms",
    "auto_req_count",
    "final_req_count",
    "channel_heat_score",
    "manual_base_req_count",
    "sort_weight",
    "pricing_version",
    "hot_override",
}


def fetch(url: str, key: str, timeout: int = 60) -> dict:
    req = urllib.request.Request(
        url.rstrip("/") + "/api/pricing",
        headers={
            "Authorization": "Bearer " + key,
            "User-Agent": "relay-price-watch/1.0",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
    return json.loads(raw)


def clean(value):
    """递归去掉易变字段；dict 按 key 排序，list 保持原顺序（调用方会先按业务键排序）。"""
    if isinstance(value, dict):
        out = {}
        for k, v in sorted(value.items()):
            if k in VOLATILE:
                continue
            if k == "card_display" and isinstance(v, dict):
                # 保留 labels（如「暂无2k」「无4k」），上游增删能力限制标签时触发同步；忽略其余展示字段
                if v.get("labels"):
                    out[k] = {"labels": clean(v["labels"])}
                continue
            out[k] = clean(v)
        return out
    if isinstance(value, list):
        return [clean(v) for v in value]
    return value


def route_slug(entry: dict) -> str:
    chans = entry.get("channel_list") or []
    return (chans[0].get("route_slug") or "") if chans else ""


def canonical(pricing: dict) -> dict:
    data = []
    for entry in pricing.get("data") or []:
        e = clean(entry)
        chans = e.get("channel_list") or []
        e["channel_list"] = sorted(chans, key=lambda c: (c.get("route_slug") or "", c.get("channel_id") or 0))
        data.append(e)
    data.sort(key=lambda e: (e.get("model_name") or "", route_slug(e)))
    out = {
        "data": data,
        # MiniMax-M3 这类按输入长度分档的模型，价目表在顶层还有一份配置
        "model_request_tier_pricing": clean(pricing.get("model_request_tier_pricing") or {}),
        # 厂商名 / 图标：sync 用它更新模型元数据与首页目录
        "vendors": sorted(clean(pricing.get("vendors") or []), key=lambda v: v.get("id") or 0),
    }
    return out


def digest(pricing: dict) -> str:
    # 价格保底配置（price_guard.json 的全部生效字段 + 承诺价 active 状态）与手工模型配置 extra_models.json
    # 也纳入摘要：到期自动失效、改 price_guard/extra_models 时，即使上游价目没变，
    # price_watch 也会在 2 分钟内触发一次同步。
    try:
        import price_guard
        guard = price_guard.config_stamp()
    except Exception:
        guard = ""
    try:
        ep = os.path.join(os.path.dirname(os.path.abspath(__file__)), "extra_models.json")
        with open(ep, "rb") as f:
            extra = hashlib.sha256(f.read()).hexdigest()
    except Exception:
        extra = ""
    blob = json.dumps({"pricing": canonical(pricing), "guard": guard, "extra": extra},
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", default=os.environ.get("UPSTREAM", "https://tokease.cn"))
    ap.add_argument("--key", default=os.environ.get("UPSTREAM_KEY", ""))
    ap.add_argument("--print", action="store_true", help="打印 digest")
    ap.add_argument("--write", metavar="FILE", help="把 digest 写入文件（原子替换）")
    ap.add_argument("--check", metavar="FILE", help="与文件里的 digest 比较；不同返回 2，相同返回 0")
    ap.add_argument("--timeout", type=int, default=60)
    a = ap.parse_args()
    if not a.key:
        print("缺少 UPSTREAM_KEY", file=sys.stderr)
        return 1

    last = None
    for attempt in (1, 2):
        try:
            d = digest(fetch(a.upstream, a.key, a.timeout))
            break
        except Exception as exc:  # 网络抖动重试一次
            if attempt == 2:
                print("fetch/decode failed: %s" % exc, file=sys.stderr)
                return 1
            time.sleep(3)

    if a.print:
        print(d)
    if a.write:
        tmp = a.write + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="ascii") as f:
            f.write(d + "\n")
        os.replace(tmp, a.write)
    if a.check:
        try:
            with open(a.check, encoding="ascii") as f:
                last = f.read().strip()
        except OSError:
            last = None
        if last != d:
            print("changed %s -> %s" % (last or "(none)", d))
            return 2
        print("unchanged %s" % d)
    return 0


if __name__ == "__main__":
    sys.exit(main())
