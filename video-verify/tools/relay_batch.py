#!/usr/bin/env python3
"""对一个中转站的若干视频模型并发出片，全部原始响应留证到 refs/relay/<站点>/。

  python3 tools/relay_batch.py --site tokease --base https://tokease.com --key-env TOKEASE_API_KEY \
      --models "seedance2.5,seedance2.5,seedance2.0-mini" --resolution 480p --duration 4
"""
import argparse, os, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vfp import api  # noqa: E402


def load_key(name):
    if os.environ.get(name):
        return os.environ[name]
    for line in (Path.home() / ".config/video-verify/keys.env").read_text().splitlines():
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip()
    sys.exit(f"缺 {name}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--key-env", required=True)
    ap.add_argument("--models", required=True, help="逗号分隔；同一模型写多次=多次采样")
    ap.add_argument("--resolution", default="480p")
    ap.add_argument("--duration", type=int, default=4)
    ap.add_argument("--ratio", default="16:9")
    ap.add_argument("--format", default="ark", choices=["ark", "newapi"])
    a = ap.parse_args()
    key = load_key(a.key_env)
    cli = api.ArkCompat(a.base, key) if a.format == "ark" else api.NewApiUnified(a.base, key)
    out = ROOT / "refs" / "relay" / a.site
    models = [m.strip() for m in a.models.split(",") if m.strip()]
    stamp = time.strftime("%m%d%H%M%S")
    jobs = []
    for i, m in enumerate(models):
        res = a.resolution
        if m.endswith(":720p"):
            m, res = m[:-5], "720p"
        label = f"{stamp}-{i:02d}-{m.replace(' ', '_').replace('/', '_')}-{res}"
        jobs.append((m, res, label))
    with ThreadPoolExecutor(len(jobs)) as ex:
        futs = [ex.submit(api.run_job, cli, cli.body(m, resolution=res, ratio=a.ratio, duration=a.duration),
                          out, label) for m, res, label in jobs]
        for f in futs:
            f.result()


if __name__ == "__main__":
    main()
