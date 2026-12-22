#!/usr/bin/env python3
"""官方原始价（catalog 第 3 列 official）独立审计（2026-12-16）。

读取上游（灵鲸）/api/pricing 原始数据，独立重算每个模型/线路/档位的「官方原价」
（文本 = model_ratio×2×6.82；按 token/按秒视频/图片 = usd_official×6.82；ASR = asr_price×6.82；
TTS = tts_price×6.82×10000；手工接入的电信模型 = extra_models.json 的 official_*），
与公开目录 dist/catalog.json、代理目录 deploy/data/monitor/catalog-agent.json 逐行比对，
并检查两份目录 official 一致、无未知的 official=null、无跨线路 official 冲突。

用法（服务器根目录）：
  sudo bash -c 'set -a; . /etc/relay/tokease.env; set +a; python3 ops/audit_official_prices.py --upstream https://tokease.cn'
  python3 ops/audit_official_prices.py --pricing-file /tmp/tk_pricing.json --catalog ... --agent-catalog ... --extra ...
输出摘要到 stdout，明细 reports/official-price-audit.json；有不一致时退出码 1。
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONV = 6.82
TIER_EXPR_RES = {"480p": "480p", "720p": "720p", "1080p": "1080p", "2160p": "4k"}
SECOND_LABEL = {"1440p": "2k", "2160p": "4k"}
RES_KEYS = ["480p", "720p", "768p", "1080p", "1440p", "2160p"]
TOKEN_LANES = ("text_to_video_per_token", "image_to_video_per_token")
TOKEN_VIDEO_LANES = ("video_to_video_per_token",)
SECOND_LANES = ("text_to_video_per_second", "image_to_video_per_second")
SECOND_VIDEO_LANES = ("video_to_video_per_second",)
IMG_RANK = {"512P": 0, "1K": 1, "2K": 2, "4K": 3}


def res_key(wh):
    try:
        w, h = [int(x) for x in str(wh).lower().split("x")]
    except (TypeError, ValueError):
        return ""
    side = min(w, h)
    for limit, key in ((540, "480p"), (720, "720p"), (800, "768p"), (1080, "1080p"), (1440, "1440p")):
        if side <= limit:
            return key
    return "2160p"


def official_num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def snap_official(x):
    """与 sync_upstream.norm_official 同一规则的舍入容差（独立实现）：容忍官方价显示规范化。"""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return set()
    out = {round(x, 6)}
    for d in (0, 1, 2):
        r = round(x, d)
        if r > 0 and abs(r - x) <= x * 0.001:
            out.add(r)
    return out


def token_official(hint, lanes):
    out = {}
    for t in hint.get("tiers") or []:
        if t.get("lane") not in lanes:
            continue
        k = res_key(t.get("resolution"))
        o = official_num(t.get("usd_official"))
        if k and o:
            out[k] = max(out.get(k, 0.0), o)
    return out


def tier_official_fallback(hint, t):
    o = official_num(t.get("usd_official"))
    if o is not None:
        return o
    res, ha = t.get("resolution"), t.get("has_audio")
    for p in hint.get("tiers") or []:
        if p is t:
            continue
        if p.get("resolution") == res and p.get("has_audio") == ha:
            po = official_num(p.get("usd_official"))
            if po is not None:
                return po
    return 0.0


def second_official(hint, audio, lanes=None):
    out = {}
    for t in hint.get("tiers") or []:
        if t.get("has_audio") is not None and bool(t["has_audio"]) != audio:
            continue
        if lanes and t.get("lane") not in lanes:
            continue
        k = res_key(t.get("resolution"))
        o = tier_official_fallback(hint, t)
        if k and o:
            out[k] = max(out.get(k, 0.0), o)
    return out


def image_official(img, model):
    out = {}
    for t in img.get("tiers") or []:
        res = t.get("resolution")
        if not res:
            continue
        if "vidu" in model.lower() and IMG_RANK.get(res, 9) < 2:
            continue
        lane = "i2i" if t.get("lane") == "image_to_image" else "t2i"
        o = official_num(t.get("usd_official")) or 0.0
        if o > 0:
            out.setdefault(lane, {})[res] = max(out.get(lane, {}).get(res, 0.0), o)
    return out


def expected_for_route(model, r, e):
    """根据上游 entry 计算该路由的 {目录标签: 官方价(CNY)}。"""
    kind = model["kind"]
    out = {}
    eps = set(e.get("supported_endpoint_types") or [])
    hint = e.get("video_flat_clip_hint") or {}
    if kind in ("volc-seedance-video", "seedance-video") or (hint.get("billing_mode") == "per_token"):
        off_t = token_official(hint, TOKEN_LANES)
        off_v = token_official(hint, TOKEN_VIDEO_LANES)
        for res in RES_KEYS:
            lbl = TIER_EXPR_RES.get(res, res)
            if res in off_t:
                out[lbl] = off_t[res] * CONV
            if res in off_v:
                out[lbl + "·含视频输入"] = off_v[res] * CONV
        return out
    if kind == "plugin-video":
        if not hint.get("tiers"):
            return out
        ti = second_official(hint, False, SECOND_LANES)
        tia = second_official(hint, True, SECOND_LANES)
        vv = second_official(hint, False, SECOND_VIDEO_LANES)
        vva = second_official(hint, True, SECOND_VIDEO_LANES)
        lanes = {str(t.get("lane") or "") for t in hint.get("tiers") or []}
        has_video = any(x in lanes for x in SECOND_VIDEO_LANES)
        has_ti = any(x in lanes for x in SECOND_LANES)
        split = bool(has_video and has_ti and (ti != vv or tia != vva))

        def merge(a, b):
            m = dict(a)
            for k, v in b.items():
                m[k] = max(m.get(k, 0.0), v)
            return m
        plain = ti if split else merge(ti, vv)
        aud = tia if split else merge(tia, vva)
        both_audio = bool(aud) and aud != plain
        for res in RES_KEYS:
            lbl = SECOND_LABEL.get(res, res)
            if res in plain:
                out[lbl] = plain[res] * CONV
            if res in aud and (both_audio or abs(aud[res] - plain.get(res, 0.0)) > 1e-12):
                out[lbl + "·有声"] = aud[res] * CONV
            if split:
                if res in vv:
                    out[lbl + "·视频生视频"] = vv[res] * CONV
                if res in vva and (bool(vva) and vva != vv or abs(vva[res] - vv.get(res, 0.0)) > 1e-12):
                    out[lbl + "·视频生视频·有声"] = vva[res] * CONV
        mat = e.get("video_material_hint") or {}
        if mat:
            img = mat.get("image") or {}
            o = official_num(img.get("usd_official"))
            if o:
                free = int(img.get("free_count") or 0)
                out[("参考图（无免费，每张）" if free <= 0 else "参考图（超出%d张，每张）" % free)] = o * CONV
            byres = {}
            for v in mat.get("input_video") or []:
                k = res_key(v.get("resolution")) or ""
                o = official_num(v.get("usd_official"))
                if k and o:
                    byres[k] = max(byres.get(k, 0.0), o)
            if len(byres) > 1:
                for k, o in byres.items():
                    out["输入视频（每秒）·" + SECOND_LABEL.get(k, k)] = o * CONV
            elif len(byres) == 1:
                out["输入视频（每秒）"] = list(byres.values())[0] * CONV
        return out
    if kind == "image":
        img = e.get("image_per_image_hint") or {}
        if img.get("tiers"):
            ol = image_official(img, model["name"])
            if len(ol) >= 2 and ol.get("t2i") != ol.get("i2i"):
                for lane, sfx in (("t2i", ""), ("i2i", "·图生图")):
                    for res, o in (ol.get(lane) or {}).items():
                        out[res + sfx] = o * CONV
            else:
                merged = {}
                for lane in ol.values():
                    for res, o in lane.items():
                        merged[res] = max(merged.get(res, 0.0), o)
                for res, o in merged.items():
                    out[res] = o * CONV
            mat = img.get("input_material") or {}
            o = official_num(mat.get("usd_official"))
            if o:
                free = int(mat.get("free_count") or 0)
                out[("参考图（无免费，每张）" if free <= 0 else "参考图（超出%d张，每张）" % free)] = o * CONV
            return out
        g_mr = float(e.get("model_ratio") or 0)
        mp = float(e.get("model_price") or 0)
        if mp > 0 and g_mr == 0 and int(e.get("quota_type") or 0) == 1:
            out["单价"] = mp * CONV
            return out
        if g_mr > 0:
            out["输入"] = g_mr * 2 * CONV
            out["输出"] = g_mr * float(e.get("completion_ratio") or 1) * 2 * CONV
            if e.get("cache_ratio") is not None:
                out["缓存读取"] = g_mr * float(e["cache_ratio"]) * 2 * CONV
            if e.get("image_ratio") is not None:
                out["图片输入"] = g_mr * float(e["image_ratio"]) * 2 * CONV
        return out
    if kind == "asr":
        a = official_num(e.get("asr_price"))
        if a is not None:
            out["音频"] = a * CONV
        return out
    if kind == "tts":
        t = official_num(e.get("tts_price"))
        if t is not None:
            out["语音合成"] = t * CONV * 10000
        return out
    if kind == "openai":
        rt = e.get("request_tier_pricing")
        if rt and rt.get("tiers") and rt.get("dimension") == "input_tokens":
            tiers = sorted(rt["tiers"], key=lambda x: (x.get("up_to") or 0) or 10 ** 12)
            prev = 0
            for t in tiers:
                up_to = t.get("up_to") or 0
                tag = "（≤%dK）" % (up_to // 1000) if up_to else "（>%dK）" % (prev // 1000)
                if up_to:
                    prev = up_to
                pr = t.get("prices") or {}
                for key, label in (("input", "输入"), ("output", "输出"), ("cache_read", "缓存读取")):
                    v = official_num(pr.get(key))
                    if v:
                        out[label + tag] = v  # 已是人民币列表价
            return out
        g_mr = float(e.get("model_ratio") or 0)
        oc = float(e.get("completion_ratio") or 1)
        if g_mr:
            out["输入"] = g_mr * 2 * CONV
            out["输出"] = g_mr * oc * 2 * CONV
            if e.get("cache_ratio") is not None:
                out["缓存读取"] = g_mr * float(e["cache_ratio"]) * 2 * CONV
            if e.get("image_ratio") is not None:
                out["图片输入"] = g_mr * float(e["image_ratio"]) * 2 * CONV
        return out
    return out


KNOWN_MISSING_CACHE = {
    ("glm-5", "缓存读取"), ("qwen-flash-character", "缓存读取"), ("qwen3.6-27b", "缓存读取"),
    ("qwen3.6-35b-a3b", "缓存读取"), ("qwen3.6-flash", "缓存读取"), ("qwen3.6-flash-2026-04-16", "缓存读取"),
    ("qwen3.6-plus-2026-04-02", "缓存读取"), ("MiniMax-H3-Image", "缓存读取"), ("MiniMax-H3-Image-Highspeed", "缓存读取"),
}


def fetch_pricing(upstream, key, pricing_file, timeout=90):
    if pricing_file:
        with open(pricing_file, encoding="utf-8") as f:
            d = json.load(f)
        return d
    req = urllib.request.Request(upstream.rstrip("/") + "/api/pricing",
                                 headers={"Authorization": "Bearer " + key, "User-Agent": "relay-official-audit/1.0",
                                          "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
    return json.loads(raw)


def load_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", default=os.environ.get("UPSTREAM", "https://tokease.cn"))
    ap.add_argument("--key", default=os.environ.get("UPSTREAM_KEY", ""))
    ap.add_argument("--pricing-file", default="")
    ap.add_argument("--catalog", default=os.path.join(ROOT, "dist", "catalog.json"))
    ap.add_argument("--agent-catalog", default=os.path.join(ROOT, "deploy", "data", "monitor", "catalog-agent.json"))
    ap.add_argument("--extra", default=os.path.join(ROOT, "ops", "extra_models.json"))
    ap.add_argument("--out", default=os.path.join(ROOT, "reports", "official-price-audit.json"))
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    if not a.pricing_file and not a.key:
        print("缺少 UPSTREAM_KEY（或使用 --pricing-file）", file=sys.stderr)
        return 1
    up = fetch_pricing(a.upstream, a.key, a.pricing_file)
    cat = load_json(a.catalog)
    ag = load_json(a.agent_catalog)
    if isinstance(ag, dict) and isinstance(ag.get("data"), dict):
        ag = ag["data"]
    extra = load_json(a.extra)

    # 上游 entry: (model, slug) -> entry
    entries = {}
    for e in up.get("data") or []:
        for ch in e.get("channel_list") or []:
            slug = (ch.get("route_slug") or "").strip()
            if slug:
                entries[(e.get("model_name"), slug)] = e

    extra_by_name = {x.get("name"): x for x in extra.get("models") or [] if x.get("name")}

    def extra_expected(x):
        er = x.get("route") or {}
        exp = {}
        if er.get("per_m_tiers"):
            for res, o in (er.get("official_per_m_tiers") or {}).items():
                exp[TIER_EXPR_RES.get(res, res)] = o
            for res, o in (er.get("official_per_m_tiers_video") or {}).items():
                exp[TIER_EXPR_RES.get(res, res) + "·含视频输入"] = o
        elif er.get("official_per_wan") is not None:
            exp["语音合成"] = er["official_per_wan"]
        elif er.get("official_per_char") is not None:
            exp["字符"] = er["official_per_char"]
        return exp

    mismatches = []
    missing_unexpected = []
    known_missing = []
    conflicts = []

    def check_catalog(cat, label):
        models = {m["name"]: m for m in cat.get("models") or []}
        # 每个模型先汇总上游所有线路的官方价标签（线路间应一致；不同只记冲突）
        model_expected = {}
        for mname, m in models.items():
            exps = []
            if mname in extra_by_name:
                exps.append(extra_expected(extra_by_name[mname]))
            for r in m.get("routes") or []:
                e = entries.get((mname, r.get("slug")))
                if e is not None:
                    try:
                        exps.append(expected_for_route(m, r, e))
                    except Exception as ex:
                        mismatches.append({"catalog": label, "model": mname, "route": r.get("slug"),
                                           "error": "expected calc failed: %s" % ex})
            merged = {}
            for em in exps:
                for k, v in em.items():
                    if k in merged and abs(float(merged[k]) - float(v)) > max(1e-4, abs(float(v)) * 1e-5):
                        conflicts.append({"model": mname, "label": k, "a": merged[k], "b": v})
                    merged[k] = max(float(merged.get(k, 0.0)), float(v))
            model_expected[mname] = merged
        for mname, m in models.items():
            exp = model_expected.get(mname) or {}
            if not exp:
                mismatches.append({"catalog": label, "model": mname, "error": "no upstream/extra official price source"})
            for r in m.get("routes") or []:
                rows = list(r.get("prices") or []) + list(r.get("detail_prices") or [])
                for row in rows:
                    if len(row) < 3:
                        continue
                    lbl, _sale, off = row[0], row[1], row[2]
                    ev = exp.get(lbl)
                    if ev is None:
                        # 素材加价标签兼容：按该路由所有素材官方价之一比对
                        if lbl.startswith(("输入视频（每秒）", "参考图")) and off is not None:
                            candidates = [v for k, v in exp.items() if k.startswith(("输入视频（每秒）", "参考图"))]
                            if any(abs(float(off) - c) <= max(1e-5, c * 2e-6) for c in candidates):
                                continue
                        if off is None and (mname, lbl) in KNOWN_MISSING_CACHE:
                            known_missing.append((mname, r.get("slug"), lbl))
                            continue
                        missing_unexpected.append({"catalog": label, "model": mname, "route": r.get("slug"),
                                                   "label": lbl, "official": off, "why": "no expected official for label"})
                        continue
                    if off is None:
                        mismatches.append({"catalog": label, "model": mname, "route": r.get("slug"), "label": lbl,
                                           "actual": None, "expected": ev, "why": "official is null"})
                        continue
                    try:
                        actual = float(off)
                    except (TypeError, ValueError):
                        mismatches.append({"catalog": label, "model": mname, "route": r.get("slug"), "label": lbl,
                                           "actual": off, "expected": ev, "why": "non-numeric official"})
                        continue
                    allowed = snap_official(ev)
                    if not any(abs(actual - x) <= max(5e-5, abs(x) * 2e-6) for x in allowed):
                        mismatches.append({"catalog": label, "model": mname, "route": r.get("slug"), "label": lbl,
                                           "actual": off, "expected": round(float(ev), 6), "why": "official mismatch"})
        return models

    pub_models = check_catalog(cat, "public")
    ag_models = check_catalog(ag, "agent")
    # 公开 vs 代理 official 列逐行一致
    pair_diff = []
    for name in sorted(set(pub_models) & set(ag_models)):
        pr = {r.get("slug"): r for r in pub_models[name].get("routes") or []}
        ar = {r.get("slug"): r for r in ag_models[name].get("routes") or []}
        for slug in sorted(set(pr) & set(ar)):
            for tag in ("prices", "detail_prices"):
                x = pr[slug].get(tag) or []
                y = ar[slug].get(tag) or []
                if len(x) != len(y):
                    pair_diff.append({"model": name, "route": slug, "tag": tag, "why": "len %d vs %d" % (len(x), len(y))})
                    continue
                for p1, p2 in zip(x, y):
                    if p1[0] != p2[0] or (p1[2] if len(p1) > 2 else None) != (p2[2] if len(p2) > 2 else None):
                        pair_diff.append({"model": name, "route": slug, "tag": tag, "public": p1, "agent": p2})

    out = {"at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"), "models": len(pub_models),
           "mismatches": mismatches, "missing_unexpected": missing_unexpected,
           "known_missing_cache": sorted(set(known_missing)), "conflicts": conflicts,
           "public_agent_diff": pair_diff}
    try:
        os.makedirs(os.path.dirname(a.out), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
    except OSError:
        pass
    bad = len(mismatches) + len(missing_unexpected) + len(conflicts) + len(pair_diff)
    print("[%s] 官方原始价审计：%d 模型；不一致 %d、意外缺失 %d、冲突 %d、公开/代理差异 %d；已知无官方缓存价 %d 行" % (
        out["at"], len(pub_models), len(mismatches), len(missing_unexpected), len(conflicts),
        len(pair_diff), len({(x[0], x[2]) for x in known_missing})))
    if not a.quiet:
        for key, arr in (("MISMATCH", mismatches), ("MISSING", missing_unexpected),
                         ("CONFLICT", conflicts), ("PAIRDIFF", pair_diff)):
            for x in arr[:80]:
                print("  " + key + " " + json.dumps(x, ensure_ascii=False))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
