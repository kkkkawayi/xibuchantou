#!/usr/bin/env python3
"""视频 API 指纹验证 · 命令行入口

  # 1) 鉴定一个视频文件（可带声明参数）
  python3 verify_video.py analyze some.mp4 --model seedance-2.5 --resolution 480p --ratio 16:9 --duration 4

  # 2) 按 Key 免费探测一个中转站（不出片、不扣费）
  python3 verify_video.py probe --base https://tokease.com --key-env TOKEASE_API_KEY

  # 3) 按 Key 付费实测：出一条最便宜的视频并做全套判定（需 --yes 确认花钱）
  python3 verify_video.py verify-key --base https://tokease.com --key-env TOKEASE_API_KEY --model seedance2.5 \
        --claim seedance-2.5 --yes

  # 4) 网页功能区
  python3 verify_video.py serve      # http://127.0.0.1:8767
"""
import argparse, json, os, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from vfp import verify, probe, api  # noqa: E402

KEYS = Path.home() / ".config/video-verify/keys.env"


def load_key(a):
    if getattr(a, "key", None):
        return a.key
    name = a.key_env
    if os.environ.get(name):
        return os.environ[name]
    if KEYS.exists():
        for line in KEYS.read_text().splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip()
    sys.exit(f"找不到密钥 {name}（环境变量或 {KEYS}）")


def summarize(r):
    lines = [f"结论：{r['verdict']}"]
    if r["identified"]:
        top = r["identified"][0]
        lines.append(f"识别为：{top['model']}（{top['basis']}，score={top['score']}）")
    for c in r["checks"]:
        mark = {"pass": "✓", "fail": "✗", "info": "·"}[c["result"]]
        lines.append(f"  {mark} [{c['layer']}] {c['id']}: {c['detail']}")
    return "\n".join(lines)


def cmd_analyze(a):
    claim = {k: getattr(a, k) for k in ("model", "resolution", "ratio", "duration") if getattr(a, k)}
    if a.output_format:
        claim["output_format"] = a.output_format
    r = verify.verify(a.file, claim=claim or None)
    print(json.dumps(r, ensure_ascii=False, indent=1, default=str) if a.json else summarize(r))


def cmd_probe(a):
    rep = probe.free_probe(a.base, load_key(a), models=a.models.split(",") if a.models else None)
    out = ROOT / "reports" / f"probe-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    print("报告：", out)


def cmd_verify_key(a):
    if not a.yes:
        sys.exit("这一步会真实出片并扣费（480p/4s，Seedance 2.5 约 ¥3）。确认请加 --yes")
    key = load_key(a)
    cli = api.ArkCompat(a.base, key) if a.format == "ark" else api.NewApiUnified(a.base, key)
    label = api.safe_label(f"{time.strftime('%m%d%H%M%S')}-{a.model}")
    rec = api.run_job(cli, cli.body(a.model, prompt=api.nonce_prompt(), resolution=a.resolution, duration=a.duration, ratio=a.ratio),
                      ROOT / "refs" / "relay" / a.site, label)
    if rec.get("result") != "ok":
        sys.exit(f"出片失败：{rec.get('result')}")
    lp = (rec.get("last_poll") or {}).get("json") or {}
    meta = {"t_submit": rec["t_submit"], "t_done": rec.get("t_done"), "task_id": rec.get("task_id"),
            "usage_tokens": (lp.get("usage") or {}).get("completion_tokens"), "resp_model": lp.get("model"),
            "video_url": rec.get("video_url")}
    claim = {"model": a.claim, "resolution": a.resolution, "ratio": a.ratio, "duration": a.duration, "audio": True}
    r = verify.verify(rec["file"], claim=claim, api_meta=meta)
    (ROOT / "reports" / f"verify-{label}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str))
    print(summarize(r))


def main():
    ap = argparse.ArgumentParser(description="视频 API 指纹验证")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("analyze"); s.add_argument("file")
    for k in ("model", "resolution", "ratio", "output_format"):
        s.add_argument(f"--{k}")
    s.add_argument("--duration", type=int); s.add_argument("--json", action="store_true")
    for name in ("probe", "verify-key"):
        p = sub.add_parser(name)
        p.add_argument("--base", required=True); p.add_argument("--key"); p.add_argument("--key-env", default="VIDEO_API_KEY")
        p.add_argument("--site", default="custom"); p.add_argument("--format", default="ark", choices=["ark", "newapi"])
        if name == "probe":
            p.add_argument("--models")
        else:
            p.add_argument("--model", required=True); p.add_argument("--claim", required=True)
            p.add_argument("--resolution", default="480p"); p.add_argument("--ratio", default="16:9")
            p.add_argument("--duration", type=int, default=4); p.add_argument("--yes", action="store_true")
    sv = sub.add_parser("serve"); sv.add_argument("--port", type=int, default=8767)
    a = ap.parse_args()
    if a.cmd == "serve":
        from tools import server
        server.serve(a.port)
    else:
        {"analyze": cmd_analyze, "probe": cmd_probe, "verify-key": cmd_verify_key}[a.cmd](a)


if __name__ == "__main__":
    main()
