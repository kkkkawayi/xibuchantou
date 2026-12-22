#!/usr/bin/env python3
"""把某中转站的逐渠道实测结果导出成侧边栏“最近验证”的种子数据 + 汇总表。

  python3 tools/export_recent.py tokease
输出：deploy/vverify/seed/recent.json（侧边栏默认列表，不含任何 Key）
      reports/<site>/channel-summary.md（每个渠道/模型真假 + 上游渠道）
"""
import json, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))
from vfp import verify, verdict3  # noqa: E402

CLAIM = {"seedance2.5": "seedance-2.5", "seedance2.5-huoshan": "seedance-2.5", "seedance2.5-kuanshen": "seedance-2.5",
         "seedance2.5-chaofen": "seedance-2.5", "seedance 2.0": "seedance-2.0", "seedance2.0-huoshan": "seedance-2.0",
         "seedance2.0-kuanshen": "seedance-2.0", "seedance2.0-4k": "seedance-2.0", "seedance2.0-fast": "seedance-2.0-fast",
         "seedance2.0-mini": "seedance-2.0-mini"}
UPSTREAM_NAME = {"Volcengine_Ark_CN": "火山方舟（国内官方）", "BytePlus_ModelArk": "BytePlus ModelArk（海外官方）"}


def route_of(rec):
    """把出片记录映射到渠道路由（模型名/后缀）。昨天的未钉渠道记录按计费头里的折扣反查。"""
    m = rec["request"]["model"]
    if "/" in m:
        return m
    bill = (rec.get("create") or {}).get("headers", {}).get("x-new-api-task-billing")
    disc = json.loads(bill).get("ChannelPriceDiscount") if bill else None
    return f"{m}/?折扣{disc}%"


def main(site):
    d = ROOT / "refs" / "relay" / site
    probes = {p["route"]: p for p in json.loads((ROOT / "reports" / site / "channel-probe.json").read_text())}
    disc_slug = {}
    for p in probes.values():
        disc_slug.setdefault((p["model"], p["discount"]), p["route"])
    items, rows = [], {}
    for js in sorted(list(d.glob("*.json")) + list((d / "concurrency").glob("*.json"))):
        rec = json.loads(js.read_text())
        if rec.get("result") != "ok":
            continue
        route = route_of(rec)
        if "?折扣" in route:
            m, disc = rec["request"]["model"], int(route.split("折扣")[1].rstrip("%"))
            route = disc_slug.get((m, disc), route)
        model = route.split("/")[0]
        lp = (rec.get("last_poll") or {}).get("json") or {}
        req = rec["request"]
        r = verify.verify(rec["file"], claim={"model": CLAIM.get(model.lower()), "resolution": req["resolution"],
                                              "ratio": req["ratio"], "duration": req["duration"], "audio": True},
                          api_meta={"t_submit": rec["t_submit"], "t_done": rec.get("t_done"),
                                    "usage_tokens": (lp.get("usage") or {}).get("completion_tokens")}, deep=False)
        s = verdict3.summarize(r)
        c2 = r["features"]["c2pa"]
        det = {"c2pa": {k: c2.get(k) for k in ("verdict", "model_name", "signer", "software_agent", "time")},
               "api": {"resp_model": lp.get("model"), "latency_s": rec.get("latency_s")},
               "upstream": UPSTREAM_NAME.get(c2.get("software_agent"), c2.get("software_agent"))}
        items.append({"t": int(rec["t_submit"]), "host": "tokease.com", "model": route, "claim": CLAIM.get(model.lower()),
                      "level": s["level"], "label": s["label"], "reason": s["reason"], "details": det})
        row = rows.setdefault(route, {"route": route, "n": 0, "levels": set(), "c2pa": set(), "upstream": set(), "lat": []})
        row["n"] += 1; row["levels"].add(s["label"]); row["c2pa"].add(c2.get("model_name") or "无")
        row["upstream"].add(det["upstream"] or "?"); row["lat"].append(rec.get("latency_s") or 0)
    items.sort(key=lambda x: -x["t"])
    out = REPO / "deploy" / "vverify" / "seed" / "recent.json"
    out.write_text(json.dumps(items, ensure_ascii=False, indent=1))

    lines = [f"# {site} Seedance 逐渠道验真（{time.strftime('%Y-%m-%d %H:%M')}）", "",
             "| 渠道（模型/路由后缀） | 供应商类型 | 折扣 | 结论 | 签名里的真实型号 | 上游 | 免费探针：报错格式 / 泄露的上游 ID | 出片数 | 平均耗时 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for route, p in sorted(probes.items()):
        r = rows.get(route)
        concl = "、".join(sorted(r["levels"])) if r else "未出片"
        lines.append(f"| {route} | {p['supplier_type']} | {p['discount']}% | {concl} | {'、'.join(sorted(r['c2pa'])) if r else '—'} | "
                     f"{'、'.join(sorted(r['upstream'])) if r else '—'} | {p['error_class']} / {p.get('upstream_model_leak') or '—'} | "
                     f"{r['n'] if r else 0} | {round(sum(r['lat']) / len(r['lat'])) if r else '—'}s |")
    (ROOT / "reports" / site / "channel-summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\n侧边栏种子 {len(items)} 条 → {out.relative_to(REPO)}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "tokease")
