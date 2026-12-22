#!/usr/bin/env python3
"""逐渠道验真 + 并发测试（new-api 魔改站，渠道用「模型名/路由后缀」钉死，Tokease 前端 channelRoute 里的写法）。

  python3 tools/relay_channels.py probe   # 免费：每个 Seedance 渠道发必失败请求，抓上游报错格式与真实模型 ID
  python3 tools/relay_channels.py paid "seedance2.5-kuanshen/sy2,Seedance 2.0/u15"   # 逐渠道出片 + 判定
  python3 tools/relay_channels.py concurrency seedance2.0-mini/ly3 6                   # N 路并发出片
  python3 tools/relay_channels.py summary                                              # 汇总表
必失败探针 = duration=3（Seedance 2.x/2.5 最短 4s）+ 首帧图片不可下载；即使中转站把时长夹到合法值又丢掉图片，
最坏也只是一条 4s 视频，不会像“4K 探针”那样出贵片。
"""
import json, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vfp import api, probe, verify  # noqa: E402

SITE, BASE = "tokease", "https://tokease.com"
OUT = ROOT / "reports" / SITE
CLAIM = {"seedance2.5": "seedance-2.5", "seedance2.5-huoshan": "seedance-2.5", "seedance2.5-kuanshen": "seedance-2.5",
         "seedance2.5-chaofen": "seedance-2.5", "seedance 2.0": "seedance-2.0", "seedance2.0-huoshan": "seedance-2.0",
         "seedance2.0-kuanshen": "seedance-2.0", "seedance2.0-4k": "seedance-2.0", "seedance2.0-fast": "seedance-2.0-fast",
         "seedance2.0-mini": "seedance-2.0-mini"}


def key():
    for line in (Path.home() / ".config/video-verify/keys.env").read_text().splitlines():
        if line.startswith("TOKEASE_API_KEY="):
            return line.split("=", 1)[1].strip()


def channels():
    r = api._http("GET", f"{BASE}/api/pricing", key())
    rows = []
    for m in (r.get("json") or {}).get("data", []):
        if "seedance" not in m.get("model_name", "").lower():
            continue
        for c in m.get("channel_list", []):
            rows.append({"model": m["model_name"], "slug": c.get("route_slug"), "channel_id": c["channel_id"],
                         "supplier_type": c.get("supplier_type"), "discount": c.get("price_discount_percent"),
                         "desc": m.get("description"), "test_ms": c.get("test_response_time_ms")})
    return rows


def do_probe():
    rows = channels()
    cli = api.ArkCompat(BASE, key())
    res = []
    for ch in rows:
        name = f"{ch['model']}/{ch['slug']}"
        body = cli.body(name, prompt="vfp probe", duration=3)
        body["content"].append({"type": "image_url", "image_url": {"url": probe.BAD_IMG}, "role": "first_frame"})
        r = cli.create(body)
        txt = json.dumps(r.get("json") or r.get("text"), ensure_ascii=False)
        rec = {**ch, "route": name, "status": r.get("status"), "elapsed": r.get("elapsed"), "create": txt[:700]}
        tid = cli.task_id(r)
        if tid:  # 被受理：先取消，再看异步结果
            rec["accepted"] = True
            rec["cancel"] = (api.cancel(cli, tid) or {}).get("status")
            for _ in range(10):
                time.sleep(5)
                g = (cli.get(tid).get("json") or {})
                if (g.get("status") or "").lower() in ("failed", "succeeded", "expired", "cancelled"):
                    rec["async_status"] = g.get("status")
                    rec["async"] = json.dumps(g.get("error") or g, ensure_ascii=False)[:700]
                    rec["resp_model"] = g.get("model")
                    txt = rec["async"]
                    break
        rec["error_class"], rec["error_note"] = probe.classify_error(txt)
        m = re.search(r"for model ([\w.-]+)", txt) or re.search(r'"model":\s*"([\w.-]+)"', txt)
        rec["upstream_model_leak"] = rec.get("resp_model") or (m.group(1) if m else None)
        m = probe.ARK_REQ_ID.search(txt)
        rec["ark_request_id"] = m.group(1) if m else None
        print(f"{name:<28} {rec['status']} {rec['error_class']:<16} leak={rec['upstream_model_leak']}  {rec['elapsed']}s")
        res.append(rec)
    (OUT / "channel-probe.json").write_text(json.dumps(res, indent=2, ensure_ascii=False))


def _verify(rec, claim_model):
    if rec.get("result") != "ok":
        return {"verdict": "NO_VIDEO", "reason": rec.get("result"),
                "create": (rec.get("create") or {}).get("json"), "last": (rec.get("last_poll") or {}).get("json")}
    lp = (rec.get("last_poll") or {}).get("json") or {}
    meta = {"t_submit": rec["t_submit"], "t_done": rec.get("t_done"), "usage_tokens": (lp.get("usage") or {}).get("completion_tokens"),
            "resp_model": lp.get("model"), "video_url": rec.get("video_url")}
    req = rec["request"]
    r = verify.verify(rec["file"], claim={"model": claim_model, "resolution": req["resolution"], "ratio": req["ratio"],
                                          "duration": req["duration"], "audio": True}, api_meta=meta)
    c2 = r["features"]["c2pa"]
    return {"verdict": r["verdict"], "c2pa_model": c2.get("model_name"), "signer": c2.get("signer"), "agent": c2.get("software_agent"),
            "log_id": c2.get("log_id"), "resp_model": lp.get("model"), "latency_s": rec.get("latency_s"),
            "video_host": (rec.get("video_url") or "")[:80], "usage": meta["usage_tokens"],
            "failed": [c["id"] for c in r["checks"] if c["result"] == "fail"]}


def do_paid(routes):
    cli = api.ArkCompat(BASE, key())
    outdir = ROOT / "refs" / "relay" / SITE
    jobs = []
    for route in routes:
        model = route.split("/")[0]
        res = "720p" if "chaofen" in model.lower() else "480p"
        jobs.append((route, res, CLAIM.get(model.lower())))
    stamp = time.strftime("%m%d%H%M")

    def one(j):
        route, res, claim = j
        rec = api.run_job(cli, cli.body(route, prompt=api.nonce_prompt(), resolution=res), outdir, f"{stamp}-ch-{route}-{res}")
        return {"route": route, "claim": claim, "resolution": res, **_verify(rec, claim)}

    with ThreadPoolExecutor(min(4, len(jobs))) as ex:
        out = list(ex.map(one, jobs))
    p = OUT / "channel-paid.json"
    old = json.loads(p.read_text()) if p.exists() else []
    p.write_text(json.dumps(old + out, indent=2, ensure_ascii=False, default=str))
    for o in out:
        print(o["route"], "→", o["verdict"], o.get("c2pa_model"), o.get("signer"), o.get("latency_s"))


def do_concurrency(route, n):
    cli = api.ArkCompat(BASE, key())
    outdir = ROOT / "refs" / "relay" / SITE / "concurrency"
    model = route.split("/")[0]
    stamp = time.strftime("%m%d%H%M")
    t0 = time.time()

    def one(i):
        rec = api.run_job(cli, cli.body(route, prompt=api.nonce_prompt()), outdir, f"{stamp}-c{i:02d}-{route}", poll_every=8)
        v = _verify(rec, CLAIM.get(model.lower()))
        return {"i": i, "create_status": (rec.get("create") or {}).get("status"), "create_s": (rec.get("create") or {}).get("elapsed"),
                "create_err": None if rec.get("task_id") else str((rec.get("create") or {}).get("json"))[:200], **v}

    with ThreadPoolExecutor(n) as ex:
        out = list(ex.map(one, range(n)))
    logs = [o.get("log_id") for o in out if o.get("log_id")]
    summary = {"route": route, "n": n, "wall_s": round(time.time() - t0, 1),
               "accepted": sum(1 for o in out if o["create_status"] == 200), "genuine": sum(1 for o in out if o["verdict"] == "GENUINE"),
               "distinct_log_ids": len(set(logs)), "latency": sorted(o.get("latency_s") or 0 for o in out), "runs": out}
    p = OUT / "concurrency.json"
    old = json.loads(p.read_text()) if p.exists() else []
    p.write_text(json.dumps(old + [summary], indent=2, ensure_ascii=False, default=str))
    print(json.dumps({k: v for k, v in summary.items() if k != "runs"}, ensure_ascii=False))


if __name__ == "__main__":
    cmd = sys.argv[1]
    OUT.mkdir(parents=True, exist_ok=True)
    if cmd == "probe":
        do_probe()
    elif cmd == "paid":
        do_paid([r.strip() for r in sys.argv[2].split(",") if r.strip()])
    elif cmd == "concurrency":
        do_concurrency(sys.argv[2], int(sys.argv[3]))
