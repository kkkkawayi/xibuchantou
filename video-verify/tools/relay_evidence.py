#!/usr/bin/env python3
"""汇总某中转站实测出片的证据链 → reports/<site>/evidence.json（网页功能区“实测”页读它）。

  python3 tools/relay_evidence.py tokease
"""
import json, re, sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vfp import verify, catalog  # noqa: E402

CLAIM_MAP = {"seedance2.5": "seedance-2.5", "seedance2.5-huoshan": "seedance-2.5", "seedance2.5-kuanshen": "seedance-2.5",
             "seedance 2.0": "seedance-2.0", "seedance2.0-huoshan": "seedance-2.0", "seedance2.0-kuanshen": "seedance-2.0",
             "seedance2.0-fast": "seedance-2.0-fast", "seedance2.0-mini": "seedance-2.0-mini"}


def main(site):
    d = ROOT / "refs" / "relay" / site
    rows = []
    for js in sorted(d.glob("*.json")):
        rec = json.loads(js.read_text())
        if rec.get("result") != "ok":
            continue
        lp = (rec.get("last_poll") or {}).get("json") or {}
        url = (lp.get("content") or {}).get("video_url") or ""
        u = urlparse(url)
        bill = (rec.get("create") or {}).get("headers", {}).get("x-new-api-task-billing")
        disc = json.loads(bill).get("ChannelPriceDiscount") if bill else None
        claimed_name = rec["request"]["model"]
        claim_model = CLAIM_MAP.get(claimed_name.lower())
        meta = {"t_submit": rec["t_submit"], "t_done": rec.get("t_done"),
                "usage_tokens": (lp.get("usage") or {}).get("completion_tokens"), "resp_model": lp.get("model"),
                "video_url": url}
        r = verify.verify(rec["file"], claim={"model": claim_model, "resolution": rec["request"]["resolution"],
                                              "ratio": rec["request"]["ratio"], "duration": rec["request"]["duration"],
                                              "audio": True}, api_meta=meta)
        f = r["features"]
        up_tid = re.search(r"(cgt-\d{14}-[a-z0-9]+)\.mp4", url)
        rows.append({
            "relay_model": claimed_name, "claim": claim_model, "verdict": r["verdict"],
            "c2pa_model": f["c2pa"].get("model_name"), "c2pa_signer": f["c2pa"].get("signer"),
            "c2pa_agent": f["c2pa"].get("software_agent"), "c2pa_time": f["c2pa"].get("time"),
            "resp_model_field": lp.get("model"), "relay_task_id": rec.get("task_id"),
            "upstream_task_id_in_url": up_tid.group(1) if up_tid else None,
            "video_host": u.netloc, "video_path_prefix": "/".join(u.path.split("/")[:3]),
            "channel_discount_pct": disc, "latency_s": rec.get("latency_s"),
            "usage_tokens": meta["usage_tokens"],
            "usage_calc": f["video"]["width"] * f["video"]["height"] * f["video"]["frames"] / 1024,
            "dims": f"{f['video']['width']}x{f['video']['height']}", "frames": f["video"]["frames"],
            "x264_crf": (f["video"].get("encoder_sei") or {}).get("crf"),
            "failed_checks": [c["id"] for c in r["checks"] if c["result"] == "fail"],
        })
    probes = []
    for name in ("probe_badimg.txt", "probe_999p.txt"):
        p = ROOT / "reports" / site / name
        if p.exists():
            probes.append({"file": name, "text": p.read_text()[:6000]})
    out = {"site": site, "samples": rows, "probes": probes}
    (ROOT / "reports" / site / "evidence.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
    for r in rows:
        print(f"{r['relay_model']:<20} → {r['verdict']:<9} C2PA={r['c2pa_model']} by {r['c2pa_signer']} | resp={r['resp_model_field']} | "
              f"任务ID {r['relay_task_id']} vs URL里 {r['upstream_task_id_in_url']} | 渠道折扣 {r['channel_discount_pct']} | "
              f"{r['latency_s']}s | tokens {r['usage_tokens']} / 计算 {r['usage_calc']:.0f}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "tokease")
