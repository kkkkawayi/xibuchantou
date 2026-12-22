#!/usr/bin/env python3
"""OpenRouter 视频任务：提交 / 轮询 / 下载，结果与元数据落到 refs/<model>/<job>.{mp4,json}。

用法：
  python3 tools/or_jobs.py submit --model bytedance/seedance-2.5 --resolution 480p --duration 4 --tag std
  python3 tools/or_jobs.py poll   [job_id ...]        # 不带参数 = 轮询 refs/_pending.json 里全部
密钥从 ~/.config/video-verify/keys.env 的 OPENROUTER_API_KEY 读取（不进仓库）。
"""
import argparse, json, os, sys, time, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REFS = ROOT / "refs"
PENDING = REFS / "_pending.json"
API = "https://openrouter.ai/api/v1"

STD_PROMPT = ("A red ceramic teapot on a wooden table by a window, steam rising from the spout, "
              "slow camera dolly-in, soft morning light, a cat walks past in the background")


def key():
    if os.environ.get("OPENROUTER_API_KEY"):
        return os.environ["OPENROUTER_API_KEY"]
    for line in (Path.home() / ".config/video-verify/keys.env").read_text().splitlines():
        if line.startswith("OPENROUTER_API_KEY="):
            return line.split("=", 1)[1].strip()
    sys.exit("缺 OPENROUTER_API_KEY")


def req(method, url, body=None, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {key()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            b = resp.read()
            return resp.status, dict(resp.headers), (b if raw else json.loads(b.decode().strip() or "{}"))
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode(errors="replace")


def load_pending():
    return json.loads(PENDING.read_text()) if PENDING.exists() else {}


def save_pending(p):
    REFS.mkdir(exist_ok=True)
    PENDING.write_text(json.dumps(p, indent=2, ensure_ascii=False))


def submit(a):
    body = {"model": a.model, "prompt": a.prompt or STD_PROMPT}
    for k in ("resolution", "duration", "aspect_ratio", "seed"):
        v = getattr(a, k)
        if v is not None:
            body[k] = v
    if a.no_audio:
        body["generate_audio"] = False
    t0 = time.time()
    st, hdr, resp = req("POST", f"{API}/videos", body)
    print(st, resp)
    if st != 202:
        sys.exit(1)
    p = load_pending()
    p[resp["id"]] = {"request": body, "tag": a.tag, "submitted_at": t0}
    save_pending(p)


def poll_one(job_id, meta):
    st, hdr, resp = req("GET", f"{API}/videos/{job_id}")
    if st != 200:
        print(job_id, "HTTP", st, str(resp)[:200]); return False
    status = resp.get("status")
    if status in ("pending", "in_progress"):
        print(job_id, status); return False
    model = (meta.get("request") or {}).get("model", "unknown")
    out = REFS / model.replace("/", "__")
    out.mkdir(parents=True, exist_ok=True)
    rec = {"job_id": job_id, **meta, "poll": resp, "finished_seen_at": time.time()}
    if status == "completed":
        st2, hdr2, blob = req("GET", f"{API}/videos/{job_id}/content?index=0", raw=True)
        if st2 == 200:
            (out / f"{job_id}.mp4").write_bytes(blob)
            rec["download_headers"] = {k: v for k, v in hdr2.items() if k.lower() in (
                "content-type", "content-length", "content-disposition", "etag", "last-modified", "server", "x-amz-meta-*")}
            print(job_id, "completed ->", out / f"{job_id}.mp4", len(blob), "bytes, cost", resp.get("usage"))
        else:
            print(job_id, "download HTTP", st2, str(blob)[:200]); return False
    else:
        print(job_id, status, resp.get("error"))
    (out / f"{job_id}.json").write_text(json.dumps(rec, indent=2, ensure_ascii=False))
    return True


def poll(a):
    p = load_pending()
    ids = a.ids or list(p)
    for j in ids:
        if poll_one(j, p.get(j, {})):
            p.pop(j, None)
    save_pending(p)
    print("pending:", len(p))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit")
    s.add_argument("--model", required=True)
    s.add_argument("--prompt")
    s.add_argument("--resolution")
    s.add_argument("--duration", type=int)
    s.add_argument("--aspect_ratio")
    s.add_argument("--seed", type=int)
    s.add_argument("--no-audio", action="store_true")
    s.add_argument("--tag", default="")
    q = sub.add_parser("poll")
    q.add_argument("ids", nargs="*")
    a = ap.parse_args()
    submit(a) if a.cmd == "submit" else poll(a)
