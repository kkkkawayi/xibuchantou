#!/usr/bin/env python3
"""OpenRouter 串行出片（OpenRouter 对视频任务会按最高价预扣，余额小只能一条一条来）。"""
import os, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vfp import api  # noqa: E402

key = [l.split("=", 1)[1].strip() for l in open(Path.home() / ".config/video-verify/keys.env")
       if l.startswith("OPENROUTER_API_KEY=")][0]
cli = api.OpenRouter(key)

PLAN = [
    ("kwaivgi/kling-v3.0-std", "720p", 3, {"generate_audio": False, "seed": 42}),
    ("minimax/hailuo-3-max", "480p", 5, {"seed": 42}),
    ("alibaba/wan-3.0", "480p", 2, {"seed": 42}),
    ("x-ai/grok-imagine-video-1.5-lite", "480p", 2, {"seed": 42}),
    ("bytedance/seedance-2.0-mini", "480p", 4, {"seed": 7}),
]

for m, res, dur, ex in PLAN:
    out = ROOT / "refs" / m.replace("/", "__")
    for attempt in range(20):
        r = api.run_job(cli, cli.body(m, resolution=res, duration=dur, **ex), out,
                        f"seq-{m.split('/')[1]}-{res}", poll_every=15)
        if r.get("result") == "create_failed" and r["create"].get("status") == 402:
            print("402：等预扣释放", flush=True)
            time.sleep(60)
            continue
        break
