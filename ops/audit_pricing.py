#!/usr/bin/env python3
"""价格核对：本站计价配置是否等于规定的售价（2026-11-19；2026-11-20 改为「灵鲸网站价 − 0.1 折、不低于成本」，并核对代理价；
2026-11-24 改为「灵鲸代理价（成本）+ 2 个点、代理 + 1 个点」；2026-11-25 加「不超过灵鲸网站价」；
2026-12-16 改为「灵鲸底价 + 3 个点（普通）、+ 1 个点（代理），不再封顶灵鲸网站价」）。

不复用 sync_upstream.py 的换算代码，按上游 /api/pricing 原始数据独立再算一遍，逐个「模型/线路」核对：
  · 对话：ModelRatio = 上游倍率 × 线路折扣 × 折算；CompletionRatio / CacheRatio / CreateCacheRatio 与上游相同
  · 按 token 的 Seedance：分档表达式里每一档（分辨率 × 文生图生 / 含视频输入）的单价都在
  · 按秒视频：插件表达式里每一档（分辨率 × 通道 × 有无音轨）的单价都在
  · 按张生图：表达式里每一档（1K / 2K / 4K × 文生图 / 图生图）的单价都在
  · 按 token 生图：ModelRatio / CompletionRatio / ImageRatio
  · 按次（固定价）、语音识别（按 5 分钟封顶，非 1:1，会标出来）
  · 渠道：每条线路都有启用中的渠道
上游实扣 = 线路原价（usd_channel_raw / 倍率）× 线路折扣（price_discount_percent），2026-11-18 用灵鲸实扣日志核对过。
售价 = 实扣 + 官方价（usd_official / 模型级倍率）× 3%（2026-12-16 起，不封顶灵鲸网站价）；代理价（「模型名~agent」）= 实扣 + 官方价 × 1%。
运营商线路（yys）：按启用渠道所在结算组（6 折 / 6.2 折）成本 + 官方价 × 5%（普通）/ 1%（代理），所有分辨率（含 4K）统一加点，且不低于成本；
临时承诺价（ops/price_guard.json 的 telecom_promo，截止 2026-12-17 18:00 北京时间）期间所有分辨率普通 6.5 折 / 代理 6.1 折，允许代理低于成本。
没接进来的上游模型、手工接入的运营商线路（与电信价目对比）也一并列出。

用法（服务器实例根目录）：
  sudo bash -c 'set -a; . /etc/relay/tokease.env; set +a; python3 ops/audit_pricing.py --upstream https://tokease.cn'
输出摘要到 stdout，明细写 reports/price-audit-latest.json；有不一致时退出码 1。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relayctl  # noqa: E402
import price_guard  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NUM = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?:e-?\d+)?")
TOKEN_LANES = {"text_to_video_per_token", "image_to_video_per_token"}
SECOND_LANES = {"text_to_video_per_second", "image_to_video_per_second"}
# 电信「智云TokenHub」官方价（元 / 百万 token）：唯一来源是 ops/extra_models.json 的 official_per_m_tiers /
# official_per_m_tiers_video（sync_upstream 与目录展示都用它）；此处不再重复硬编码，避免两处漂移
# （2026-12-16 4K 官方价曾因两处都按 39.25 推算而同时出错；现 2.5 4K 为 31/19，火山方舟价格页核对）。
def _load_telecom_cost():
    p = os.path.join(ROOT, "ops", "extra_models.json")
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for m in d.get("models") or []:
        r = m.get("route") or {}
        if r.get("official_per_m_tiers"):
            out[m["name"]] = {"main": {k: float(v) for k, v in r["official_per_m_tiers"].items()},
                              "video": {k: float(v) for k, v in (r.get("official_per_m_tiers_video") or {}).items()}}
    return out


TELECOM_COST = _load_telecom_cost()
# 运营商线路售价（2026-12-16 用户定）：成本 = 电信官方价 × 实际结算折扣（按启用中 yys 渠道所指组：
# t 组 ndyjy4 6.2 折 / p 组 s1-nd 6 折；4K 固定走 6.2 折组），普通 = 成本 + 官方价 × 5%，代理 = 成本 + 官方价 × 1%，
# 且不得低于成本（+ min_margin_rate）。折扣与加点均从 price_guard / ops/price_guard.json 动态读取。
AGENT_SUFFIX = "~agent"
POINTS = (("", 3.0), (AGENT_SUFFIX, 1.0))   # 普通价 = 成本 + 官方价 3 个点，代理价 = 成本 + 1 个点（2026-12-16 起，不封顶灵鲸网站价）


def fetch(url, key):
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + key, "User-Agent": "relay-audit/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def res_of(wh):
    try:
        w, h = [int(x) for x in str(wh).lower().split("x")]
    except ValueError:
        return str(wh)
    side = min(w, h)
    for limit, k in ((540, "480p"), (720, "720p"), (800, "768p"), (1080, "1080p"), (1440, "1440p")):
        if side <= limit:
            return k
    return "2160p"


TIER_RE = re.compile(r'tier\("([^"]+)", (?:u\("tokens"\) \* ([0-9.e-]+)|fixed\(([0-9.e-]+)\))\)')
RES_LABEL = {"480p": "480p", "720p": "720p", "1080p": "1080p", "2160p": "4k"}
NO_RES_RE = re.compile(r"(?:暂无|无|不支持)\s*(480p|720p|768p|1080p|1440p|2160p|2k|4k)\b", re.I)
LABEL_TO_RES = {"2k": "1440p", "4k": "2160p"}


def card_bad_caps(ch):
    out = set()
    for lb in ((ch.get("card_display") or {}).get("labels") or []):
        txt = str(lb.get("text") or "").strip() if isinstance(lb, dict) else str(lb or "").strip()
        m = NO_RES_RE.search(txt)
        if m:
            k = m.group(1).lower()
            out.add(LABEL_TO_RES.get(k, k))
    return out


def tiers_of(expr):
    """分档表达式里每一档的单价：{档名: 值}（Seedance 是元 / token，生图是元 / 张）。按档名对，不只看数字出没出现。"""
    return {m.group(1): float(m.group(2) or m.group(3)) for m in TIER_RE.finditer(expr or "")}


def nums(expr):
    return [float(x) for x in NUM.findall(expr or "")]


def has_num(expr, v, rel=2e-5):
    return any(abs(x - v) <= max(abs(v) * rel, 1e-9) for x in nums(expr))


_EXPR_TOK = re.compile(r'\s*(?:(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|"((?:[^"\\]|\\.)*)"|([A-Za-z_]\w*)|(==|!=|>=|<=|[+\-*/?:(),<>]))')


def _expr_tokens(expr):
    out, pos, n = [], 0, len(expr or "")
    while pos < n:
        m = _EXPR_TOK.match(expr, pos)
        if not m:
            raise ValueError("bad token at %d: %r" % (pos, expr[pos:pos + 20]))
        pos = m.end()
        if m.group(1) is not None:
            out.append(("num", float(m.group(1))))
        elif m.group(2) is not None:
            out.append(("str", m.group(2).replace('\\"', '"').replace("\\\\", "\\")))
        elif m.group(3) is not None:
            out.append(("id", m.group(3)))
        else:
            out.append(("op", m.group(4)))
    return out


def eval_video_expr(expr, facts):
    """独立求值 upstream-video 插件表达式（只含 u("x")、tier("base", …)、==/>/三元/四则）。
    用于按具体 (分辨率, 音频, lane, 素材数量) 核对表达式实际取值，而不只是检查数字是否出现。"""
    toks = _expr_tokens(expr)
    pos = [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else (None, None)

    def take():
        t = peek(); pos[0] += 1; return t

    def expect(op):
        t = take()
        if t != ("op", op):
            raise ValueError("expected %r got %r" % (op, t))

    def primary():
        t = take()
        if t[0] == "num":
            return ("const", t[1])
        if t[0] == "str":
            return ("const", t[1])
        if t == ("op", "("):
            v = cond(); expect(")"); return v
        if t[0] == "id":
            name = t[1]
            if peek() != ("op", "("):
                return ("var", name)
            expect("(")
            if name == "u":
                a = take()
                if a[0] != "str":
                    raise ValueError("u() needs string")
                expect(")")
                return ("var", a[1])
            if name == "tier":
                a = take()
                if a[0] != "str":
                    raise ValueError("tier() name")
                expect(",")
                v = cond()
                expect(")")
                return v
            raise ValueError("unsupported function %s" % name)
        raise ValueError("bad primary %r" % (t,))

    def unary():
        if peek() == ("op", "-"):
            take(); return ("neg", unary())
        if peek() == ("op", "+"):
            take(); return unary()
        return primary()

    def mul():
        v = unary()
        while peek() in (("op", "*"), ("op", "/")):
            op = take()[1]
            v = ("bin", op, v, unary())
        return v

    def add():
        v = mul()
        while peek() in (("op", "+"), ("op", "-")):
            op = take()[1]
            v = ("bin", op, v, mul())
        return v

    def cmp():
        v = add()
        if peek()[0] == "op" and peek()[1] in ("==", "!=", ">", "<", ">=", "<="):
            op = take()[1]
            v = ("cmp", op, v, add())
        return v

    def cond():
        c = cmp()
        if peek() == ("op", "?"):
            take()
            t = cond()
            expect(":")
            f = cond()
            return ("tern", c, t, f)
        return c

    tree = cond()
    if pos[0] != len(toks):
        raise ValueError("trailing tokens: %r" % (toks[pos[0]:pos[0] + 5],))

    def ev(n):
        k = n[0]
        if k == "const":
            return n[1]
        if k == "var":
            return facts.get(n[1], 0)
        if k == "neg":
            return -ev(n[1])
        if k == "bin":
            a, b = ev(n[2]), ev(n[3])
            if n[1] == "+": return a + b
            if n[1] == "-": return a - b
            if n[1] == "*": return a * b
            if n[1] == "/": return a / b
        if k == "cmp":
            a, b = ev(n[2]), ev(n[3])
            op = n[1]
            if op == "==": return a == b
            if op == "!=": return a != b
            if op == ">": return a > b
            if op == "<": return a < b
            if op == ">=": return a >= b
            if op == "<=": return a <= b
        if k == "tern":
            return ev(n[2]) if ev(n[1]) else ev(n[3])
        raise ValueError("bad node %r" % (n,))

    return ev(tree)


def close(a, b, rel=2e-5):
    if a is None or b is None:
        return a == b
    return abs(float(a) - float(b)) <= max(abs(float(b)) * rel, 2e-6)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", default="https://tokease.cn")
    ap.add_argument("--admin-base", default="")
    ap.add_argument("--quiet", action="store_true", help="只打摘要")
    ap.add_argument("--price-mode", choices=("current", "regular"), default="current",
                    help="分时线路按哪个价核对：current=当前时段价（与 sync 默认一致），regular=固定平时价（旧策略）")
    a = ap.parse_args()
    key = os.environ.get("UPSTREAM_KEY", "").strip()
    if not key:
        raise SystemExit("缺环境变量 UPSTREAM_KEY")
    up = a.upstream.rstrip("/")
    status = fetch(up + "/api/status", key)["data"]
    pricing = fetch(up + "/api/pricing", key)
    # 上游每个 (模型,线路) 是独立一条 data 记录（channel_list 只有自己），回退线路查找要跨记录
    all_route_ch = {}
    all_route_e = {}
    for _e0 in pricing.get("data") or []:
        for _ch0 in _e0.get("channel_list") or []:
            _s0 = (_ch0.get("route_slug") or "").strip()
            if _s0:
                all_route_ch[(_e0.get("model_name"), _s0)] = _ch0
                all_route_e[(_e0.get("model_name"), _s0)] = _e0
    env = relayctl.load_env(os.path.join(relayctl.ROOT, "deploy", ".env"))
    api = relayctl.ensure_admin(a.admin_base or "http://127.0.0.1:%s" % env.get("NEWAPI_PORT", "3000"))
    o = api.options()
    J = lambda k: json.loads(o.get(k) or "{}")
    ratio, comp, cache, ccache, price, img_r = (J("ModelRatio"), J("CompletionRatio"), J("CacheRatio"),
                                               J("CreateCacheRatio"), J("ModelPrice"), J("ImageRatio"))
    audio_comp = J("AudioCompletionRatio")
    bexpr, bmode, pexpr = J("billing_setting.billing_expr"), J("billing_setting.billing_mode"), J("billing_setting.plugin_billing_expr")
    conv = float(status.get("price") or 0) / float(o.get("Price") or 1)
    chans = {}
    page = 1
    isolation = []   # 代理价隔离：带「~agent」名的渠道只能在 agent 分组，否则普通客户自己写 X~agent 就能按代理价买
    while True:
        d = api.call("GET", "/api/channel/?p=%d&page_size=100" % page) or {}
        for c in d.get("items") or []:
            groups = {g.strip() for g in (c.get("group") or "").split(",") if g.strip()}
            if any(m.strip().endswith(AGENT_SUFFIX) for m in (c.get("models") or "").split(",")) and groups != {"agent"}:
                isolation.append("渠道 #%s %s 带代理价模型名，但分组是 %s（只能是 agent）" % (c.get("id"), c.get("name"), ",".join(sorted(groups))))
            for m in (c.get("models") or "").split(","):
                chans.setdefault(m.strip(), []).append(c)
        if len(d.get("items") or []) < 100:
            break
        page += 1
    all_chans = [c for cs in chans.values() for c in cs]
    telecom_rates = price_guard.telecom_rates(all_chans)
    telecom_groups = set(telecom_rates["groups"])
    telecom_pts = price_guard.telecom_points()
    telecom_margin = price_guard.min_margin()
    telecom_promo = price_guard.promo_info()
    try:
        caps_cfg = json.load(open(os.path.join(ROOT, "ops", "route_caps.json"), encoding="utf-8"))
        caps = caps_cfg.get("unsupported_resolutions") or {}
        fb_cfg = caps_cfg.get("fallback_route") or {}
    except (OSError, ValueError):
        caps, fb_cfg = {}, {}

    rows, bad, notes = [], [], []
    margins = {}   # 逐模型最低售价/成本比（key = 模型名 [+ "~agent"]），供逐模型汇报用

    def note_margin(key, sale, cost):
        try:
            sale, cost = float(sale), float(cost)
        except (TypeError, ValueError):
            return
        if cost > 0 and sale is not None:
            margins.setdefault(key, []).append(sale / cost)

    def check(name, kind, ok, detail):
        rows.append({"route": name, "kind": kind, "ok": ok, "detail": detail})
        if not ok:
            bad.append("%s [%s] %s" % (name, kind, detail))
    check("代理价隔离", "agent-isolation", not isolation, "；".join(isolation) if isolation else "带 ~agent 名的渠道都只在 agent 分组")
    # yys 渠道只允许挂 yys 官方模型名（及 /yys、~agent 别名）；挂灵鲸同名模型会让灵鲸表达式给电信上游计价，可能倒挂
    allowed_yys = set()
    for n0 in TELECOM_COST:
        for al in ("", "/yys"):
            for sfx in ("", AGENT_SUFFIX):
                allowed_yys.add(n0 + al + sfx)
    bad_yys_names, active_by_model = [], {}
    seen_yys_ch = set()
    for c in all_chans:
        if int(c.get("status") or 0) != 1:
            continue
        tag = str(c.get("tag") or "")
        name = str(c.get("name") or "")
        is_yys = tag == "yys" or "yys" in name or "运营商" in name
        cid = c.get("id")
        for mm in (c.get("models") or "").split(","):
            mm = mm.strip()
            if not mm:
                continue
            active_by_model.setdefault(mm, set()).add("yys" if is_yys else (tag or "other"))
            if is_yys and mm not in allowed_yys and cid not in seen_yys_ch:
                bad_yys_names.append("#%s %s 挂了 %s" % (cid, name, mm))
        if is_yys:
            seen_yys_ch.add(cid)
    conflict_names = sorted(mm for mm in allowed_yys if "yys" in active_by_model.get(mm, set()) and
                            any(t != "yys" for t in active_by_model.get(mm, set())))
    check("yys模型名", "yys-model", not bad_yys_names and not conflict_names,
          ("非 yys 定价模型名挂在 yys 渠道：" + "；".join(bad_yys_names[:8]) if bad_yys_names else "") +
          ("；yys 与其它上游同时启用同名模型（价格口径会冲突）：" + "、".join(conflict_names[:8]) if conflict_names else ""))

    covered = set()
    for sfx, points in POINTS:
        for e in pricing.get("data") or []:
            m = e["model_name"]
            eps = set(e.get("supported_endpoint_types") or [])
            hint = e.get("video_flat_clip_hint") or {}
            ih = e.get("image_per_image_hint") or {}
            for ch in e.get("channel_list") or []:
                slug = (ch.get("route_slug") or "").strip()
                if not slug:
                    continue
                n = "%s/%s%s" % (m, slug, sfx)
                disc = max(float(ch.get("price_discount_percent") or 100) / 100.0, 0.05)
                markup = float(ch.get("markup_discount_rate") or 0)
                tp = ch.get("time_pricing") or {}
                if tp.get("has_schedules") and a.price_mode == "regular":
                    # 旧策略：分时计价固定按「平时价」核对（/api/pricing 的当前价在闲时会变低）
                    rr, rp = tp.get("regular_rates") or {}, tp.get("regular_pricing") or {}
                    if rr.get("effective_cost_percent"):
                        disc = max(float(rr["effective_cost_percent"]) / 100.0, 0.05)
                    if rr.get("markup_discount_rate") is not None:
                        markup = float(rr["markup_discount_rate"] or 0)
                    ch = dict(ch, **{k: rp[k] for k in ("model_ratio", "completion_ratio", "cache_ratio", "model_price",
                                                         "quota_type", "create_cache_ratio") if k in rp})
                mk = max(float(points), 0.0) / 100.0
                g = lambda k, d=0, ch=ch: ch.get(k, e.get(k, d))
                # 按「线路原价 × 折扣 + 官方价 × 加点」算单价；t 是带 usd_channel_raw / usd_official 的档
                def _rawoff(tt):
                    rw = tt.get("usd_channel_raw")
                    rw = float(rw) if rw is not None else float(tt.get("usd_official") or 0)
                    of = tt.get("usd_official")
                    of = float(of) if of is not None else 0.0
                    return rw, of
                tu = lambda t: max((lambda rw, of: rw * disc + of * mk)(*_rawoff(t)), _rawoff(t)[0] * disc)
                live = [c for c in chans.get(n, []) if c.get("status") == 1]
                if eps & {"kling-4-text-to-video", "volc-tts"} and not chans.get(n):
                    continue          # 没接入的模型单独列（见下）
                covered.add(m)
                if not live:
                    check(n, "channel", False, "没有启用中的渠道")
                if hint.get("billing_mode") == "per_token":
                    expr = bexpr.get(n, "")
                    bad_caps = set((caps.get(m) or {}).get(slug, [])) | card_bad_caps(ch)
                    want = {}
                    for t in hint.get("tiers") or []:
                        lane = "video" if t.get("lane") == "video_to_video_per_token" else "main" if t.get("lane") in TOKEN_LANES else None
                        if not lane:
                            continue
                        v = tu(t) * conv / 1e6
                        raw0 = float(t.get("usd_channel_raw") if t.get("usd_channel_raw") is not None else t.get("usd_official") or 0)
                        note_margin(m + sfx, v, raw0 * disc * conv / 1e6)
                        k = (lane, res_of(t.get("resolution")))
                        want[k] = max(want.get(k, 0), v)
                    got = tiers_of(expr)
                    miss = []
                    for (lane, res), v in want.items():
                        if res in bad_caps:
                            continue
                        name = ("video_" if lane == "video" else "") + RES_LABEL.get(res, res)
                        # 表达式里最贵的那一档是兜底分支（没写分辨率时用），同价的档会被合并掉，按值找
                        hit = got.get(name)
                        if hit is None and not any(close(x, v) for x in got.values()):
                            miss.append("%s %s 缺这一档" % (res, lane))
                        elif hit is not None and not close(hit, v):
                            miss.append("%s %s 本站 %.4f / 应为 %.4f 元/M" % (res, lane, hit * 1e6, v * 1e6))
                    check(n, "seedance-token", bmode.get(n) == "tiered_expr" and not miss,
                          "缺档 " + "、".join(miss) if miss else "%d 档一致" % len(want))
                elif hint.get("billing_mode") == "per_second":
                    expr = pexpr.get("upstream-video::" + n, "")
                    bad_caps = set((caps.get(m) or {}).get(slug, [])) | card_bad_caps(ch)
                    def _off_of(tt):
                        off = tt.get("usd_official")
                        if off is not None:
                            try:
                                return float(off)
                            except (TypeError, ValueError):
                                return None
                        for pp in hint.get("tiers") or []:
                            if pp is tt:
                                continue
                            if pp.get("resolution") == tt.get("resolution") and pp.get("has_audio") == tt.get("has_audio"):
                                po = pp.get("usd_official")
                                if po is not None:
                                    try:
                                        return float(po)
                                    except (TypeError, ValueError):
                                        pass
                        return None
                    def _ch_bad(chx):
                        sx = (chx.get("route_slug") or "").strip()
                        return set((caps.get(m) or {}).get(sx, [])) | card_bad_caps(chx)
                    def _tu_on(chx, tt):
                        dx = max(float(chx.get("price_discount_percent") or 100) / 100.0, 0.05)
                        rw = tt.get("usd_channel_raw")
                        rw = float(rw) if rw is not None else float(tt.get("usd_official") or 0)
                        of = tt.get("usd_official")
                        of = float(of) if of is not None else 0.0
                        return max(rw * dx + of * mk, rw * dx)
                    def _pick_fb(rk):
                        want_slug = (fb_cfg.get(m) or {}).get(rk)
                        if want_slug:
                            hit = all_route_ch.get((m, want_slug))
                            if hit is not None:
                                return hit, (all_route_e.get((m, want_slug)) or e)
                        for x in e.get("channel_list") or []:
                            if rk not in _ch_bad(x):
                                return x, e
                        # 本记录只有一条线路；到同模型其它线路记录里找（优先未标不支持的）
                        for (mm, _s), x in sorted(all_route_ch.items()):
                            if mm == m and rk not in _ch_bad(x):
                                return x, (all_route_e.get((mm, _s)) or e)
                        return None
                    want = {}
                    for t in hint.get("tiers") or []:
                        lane = "video" if t.get("lane") == "video_to_video_per_second" else "main" if t.get("lane") in SECOND_LANES else None
                        if not lane:
                            continue
                        rk = res_of(t.get("resolution"))
                        tt_eff = t
                        if t.get("usd_official") is None:
                            po = _off_of(t)
                            if po is not None:
                                tt_eff = dict(t, usd_official=po)
                        if rk in bad_caps:
                            # 线路不支持该档时会静默换到回退线路，计费必须按回退线路该档价（防换线亏损）
                            fp = _pick_fb(rk)
                            if fp is None:
                                continue
                            fb, _fbe = fp
                            v = round(_tu_on(fb, tt_eff) * conv, 6)
                            raw0 = float(tt_eff.get("usd_channel_raw") if tt_eff.get("usd_channel_raw") is not None else tt_eff.get("usd_official") or 0)
                            note_margin(m + sfx, v, raw0 * max(float(fb.get("price_discount_percent") or 100) / 100.0, 0.05) * conv)
                        else:
                            v = round(tu(tt_eff) * conv, 6)
                            raw0 = float(tt_eff.get("usd_channel_raw") if tt_eff.get("usd_channel_raw") is not None else tt_eff.get("usd_official") or 0)
                            note_margin(m + sfx, v, raw0 * disc * conv)
                        audios = ("on", "off") if t.get("has_audio") is None else ("on" if t["has_audio"] else "off",)
                        for au in audios:
                            k = (lane, rk, au)
                            want[k] = max(want.get(k, 0), v)
                    miss = []
                    for (lane, rk, au), v in want.items():
                        if not has_num(expr, v):
                            miss.append("%s %s %s %.6f元/秒 表达式缺该数值" % (rk, lane, au, v))
                            continue
                        facts = {"video_seconds": 1, "video_resolution": rk, "video_audio": "on" if au == "on" else "off",
                                 "video_src": "none" if lane == "main" else "video",
                                 "video_in_images": 0, "video_in_seconds": 0}
                        try:
                            gotv = eval_video_expr(expr, facts)
                        except Exception as ex:
                            miss.append("%s %s %s 表达式求值失败：%s" % (rk, lane, au, ex))
                            continue
                        if not close(gotv, v, 1e-4):
                            miss.append("%s %s %s 实际求值 %.6f / 应为 %.6f 元/秒（档位错配）" % (rk, lane, au, gotv, v))
                    # 参考素材（参考图超张数、输入视频按秒）也按输出分辨率分档，且回退分辨率按回退线路价核对
                    mh = e.get("video_material_hint") or {}
                    if mh:
                        img_h = mh.get("image") or {}
                        vin_tiers = {}
                        for vt in mh.get("input_video") or []:
                            rk = res_of(vt.get("resolution"))
                            vin_tiers.setdefault(rk, []).append(vt)
                        mat_res = set(vin_tiers.keys()) | {res_of(t.get("resolution")) for t in (hint.get("tiers") or []) if t.get("resolution")}
                        checked = set()
                        for rk in sorted(mat_res):
                            tgt, te = ch, e
                            if rk in bad_caps:
                                fp = _pick_fb(rk)
                                if fp:
                                    tgt, te = fp
                            tmh = te.get("video_material_hint") or {}
                            timg = tmh.get("image") or {}
                            exp_img, exp_vin, tfree = 0.0, 0.0, 0
                            if timg:
                                iv = round(_tu_on(tgt, timg) * conv, 6)
                                exp_img = iv
                                tfree = int(timg.get("free_count") or 0)
                                if iv and (rk, "img", iv) not in checked:
                                    checked.add((rk, "img", iv))
                                    if not has_num(expr, iv):
                                        miss.append("参考图 %s %.6f元/张 缺这一档（%s）" % (rk, iv, tgt.get("route_slug")))
                                if iv and "video_in_images" not in expr:
                                    miss.append("缺 video_in_images 用量项")
                            vts = []
                            for vt in tmh.get("input_video") or []:
                                if res_of(vt.get("resolution")) == rk:
                                    vts.append(vt)
                            for vt in vts:
                                vv = round(_tu_on(tgt, vt) * conv, 6)
                                if vv > exp_vin:
                                    exp_vin = vv
                                if vv and (rk, "vin", vv) not in checked:
                                    checked.add((rk, "vin", vv))
                                    if not has_num(expr, vv):
                                        miss.append("输入视频 %s %.6f元/秒 缺这一档（%s）" % (rk, vv, tgt.get("route_slug")))
                                if vv and "video_in_seconds" not in expr:
                                    miss.append("缺 video_in_seconds 用量项")
                            # 分别求值核对参考图与输入视频（防止两项单价互换；合并求值会被总和掩盖）
                            if expr and exp_img:
                                facts = {"video_seconds": 0, "video_resolution": rk, "video_audio": "off",
                                         "video_src": "none", "video_in_images": tfree + 1, "video_in_seconds": 0}
                                try:
                                    goti = eval_video_expr(expr, facts)
                                    if not close(goti, exp_img, 1e-4):
                                        miss.append("参考图 %s 实际求值 %.6f / 应为 %.6f 元（档位错配）" % (rk, goti, exp_img))
                                except Exception as ex:
                                    miss.append("参考图 %s 表达式求值失败：%s" % (rk, ex))
                            if expr and exp_vin:
                                facts = {"video_seconds": 0, "video_resolution": rk, "video_audio": "off",
                                         "video_src": "none", "video_in_images": 0, "video_in_seconds": 1}
                                try:
                                    gotv = eval_video_expr(expr, facts)
                                    if not close(gotv, exp_vin, 1e-4):
                                        miss.append("输入视频 %s 实际求值 %.6f / 应为 %.6f 元（档位错配）" % (rk, gotv, exp_vin))
                                except Exception as ex:
                                    miss.append("输入视频 %s 表达式求值失败：%s" % (rk, ex))
                    check(n, "video-second", bool(expr) and not miss, "缺档 " + "、".join(miss) if miss else "%d 档一致%s" % (
                        len(want), "（含参考素材分档）" if mh else ""))
                elif ih.get("tiers"):
                    expr = bexpr.get(n, "")
                    miss = []
                    sale_by_res = {}
                    for t in ih["tiers"]:
                        if re.search(r"vidu", m, re.I) and t.get("resolution") in ("512P", "1K"):
                            continue          # Vidu 请求 1024 实出 1440、上游按 2K 扣，本站没有 1K 档（设计如此）
                        v = round(tu(t) * conv, 6)
                        raw0 = float(t.get("usd_channel_raw") if t.get("usd_channel_raw") is not None else t.get("usd_official") or 0)
                        note_margin(m + sfx, v, raw0 * disc * conv)
                        sale_by_res[str(t.get("resolution"))] = v
                        got = tiers_of(expr)
                        keys = [k for k in got if k.endswith(str(t.get("resolution")))]
                        if v and not keys and not has_num(expr, v):
                            miss.append("%s %s %.6f元/张 缺这一档" % (t.get("resolution"), t.get("lane") or "", v))
                        elif v and keys and not any(close(got[k], v) for k in keys):
                            miss.append("%s %s 本站 %s / 应为 %.6f 元/张" % (t.get("resolution"), t.get("lane") or "", [got[k] for k in keys], v))
                    im = ih.get("input_material") or {}
                    if im:
                        extra = tg_conv = tu(im) * conv
                        raw_i = float(im.get("usd_channel_raw") if im.get("usd_channel_raw") is not None else im.get("usd_official") or 0)
                        note_margin(m + sfx, extra, raw_i * disc * conv)
                        free = int(im.get("free_count") or 0)
                        if "image_count" in expr:
                            miss.append("参考图加价表达式不能引用 image_count（宿主会过滤请求体，param(\"image.#\") 拿不到参考图张数）")
                        if 'param("image.#")' not in expr:
                            miss.append("参考图加价缺 param(\"image.#\") 条件")
                        for res, base in sale_by_res.items():
                            for k in range(0, 11):
                                want_v = round(base + max(k - free, 0) * round(extra, 6), 6)
                                if not has_num(expr, want_v):
                                    miss.append("参考图加价 %s × %d 张 应为 %.6f 元/张 缺这一档" % (res, k, want_v))
                    check(n, "image-per-image", bmode.get(n) == "tiered_expr" and not miss,
                          "缺档/缺项 " + "、".join(miss[:6]) if miss else "%d 档一致%s" % (len(ih["tiers"]), "（含参考图加价）" if im else ""))
                elif "ali-asr-sync" in eps and not eps & {"openai"}:
                    asr = float(e.get("asr_price") or 0)
                    ch_asr = float(ch.get("asr_price") or asr)
                    per_sec = max(ch_asr * disc + asr * mk, ch_asr * disc) * conv
                    want_ratio = round(per_sec * 30000, 9)
                    cost_sec = ch_asr * disc * conv
                    note_margin(m + sfx, per_sec, cost_sec)
                    ok = close(ratio.get(n), want_ratio) and not price.get(n) and per_sec + 1e-15 >= cost_sec
                    check(n, "asr", ok, "按秒 ModelRatio %s / 应为 %.9f（%.9f 元/秒；成本 %.9f 元/秒）" % (
                        ratio.get(n), want_ratio, per_sec, cost_sec))
                elif int(g("quota_type", 0) or 0) == 1 or float(g("model_price", 0) or 0) > 0:
                    gmp = float(g("model_price", 0) or 0)
                    v = (gmp * disc + float(e.get("model_price", 0) or 0) * mk) * conv
                    note_margin(m + sfx, v, gmp * disc * conv)
                    check(n, "per-call", close(price.get(n), round(v, 6)), "本站 %s / 应为 %.6f" % (price.get(n), v))
                else:
                    rt = ch.get("request_tier_pricing") or e.get("request_tier_pricing") or (pricing.get("model_request_tier_pricing") or {}).get(m)
                    if rt and rt.get("tiers") and rt.get("dimension") == "input_tokens":
                        expr = bexpr.get(n, "")
                        grt = e.get("request_tier_pricing") or (pricing.get("model_request_tier_pricing") or {}).get(m) or rt
                        gmap = {int(t.get("up_to") or 0): t.get("prices") or {} for t in grt.get("tiers") or []}
                        k = 1.0 if rt.get("currency") == "CNY" else conv
                        # 对话表达式的系数是「元 / 百万 token」（宿主算完再 ÷ 1e6）：p * 输入价 + c * 输出价 + cr * 缓存价
                        want = []
                        tier_expects = []
                        for t in rt["tiers"]:
                            up_to = t.get("up_to")
                            gp = gmap.get(int(up_to or 0), t["prices"])
                            lens = int(up_to) if up_to else 10 ** 12
                            fields = {}
                            for f, var in (("input", "p"), ("output", "c"), ("cache_read", "cr"), ("cache_write", "cc")):
                                raw_f = float(t["prices"].get(f) or 0)
                                v = (raw_f * disc + float(gp.get(f) or 0) * mk) * k
                                if v:
                                    note_margin(m + sfx, v, raw_f * disc * k)
                                    want.append(v)
                                    fields[var] = v
                            tier_expects.append((lens, fields))
                        miss = ["%.6f元/M" % v for v in want if not has_num(expr, v)]
                        # 按档位/字段实际求值（防止输入/输出/缓存价格互换）
                        for lens, fields in tier_expects:
                            for var, v in fields.items():
                                facts = {"len": lens, "p": 0, "c": 0, "cr": 0, "cc": 0}
                                facts[var] = 1
                                try:
                                    got = eval_video_expr(expr, facts)
                                except Exception as ex:
                                    miss.append("表达式求值失败：%s" % ex)
                                    break
                                if not close(got, v, 1e-4):
                                    miss.append("len<=%s %s 实际求值 %.6f / 应为 %.6f（字段档位错配）" % (lens, var, got, v))
                        check(n, "request-tier", not miss, "缺档 " + "、".join(miss) if miss else "%d 项一致" % len(want))
                        continue
                    ch_mr, g_mr = float(g("model_ratio", 0) or 0), float(e.get("model_ratio", 0) or 0)
                    inp = ch_mr * disc + g_mr * mk
                    rel = lambda cx, gx: (ch_mr * float(cx) * disc + g_mr * float(gx) * mk) / inp if inp > 0 else float(cx)
                    v = inp * conv
                    note_margin(m + sfx, v, ch_mr * disc * conv)
                    want_c = rel(g("completion_ratio", 1) or 1, e.get("completion_ratio", 1) or 1)
                    ch_c_f = float(g("completion_ratio", 1) or 1)
                    note_margin(m + sfx, v * want_c, ch_mr * disc * conv * ch_c_f)
                    ok = close(ratio.get(n), round(v, 6)) and close(comp.get(n, 1), round(want_c, 6))
                    det = "倍率 %s / 应为 %.6f，输出倍率 %s / 应为 %.6f" % (ratio.get(n), v, comp.get(n), want_c)
                    cr = g("cache_ratio", None)
                    if cr is not None and n in ratio:
                        want_cr = rel(cr, e.get("cache_ratio") if e.get("cache_ratio") is not None else 0)
                        ok = ok and close(cache.get(n), round(want_cr, 6))
                        det += "，缓存 %s / %.6f" % (cache.get(n), want_cr)
                    ccr = ch.get("create_cache_ratio", e.get("create_cache_ratio"))
                    if ccr is not None and "openai" in eps:
                        ok = ok and close(ccache.get(n), round(rel(ccr, e.get("create_cache_ratio") or 0), 9))
                    ir = e.get("image_ratio")
                    if ir is not None and "image-generation" in eps:
                        want_ir = rel(ch.get("image_ratio", ir) or 1, ir or 1)
                        ok = ok and close(img_r.get(n), round(want_ir, 9))
                        det += "，图片输入 %s / %.6f" % (img_r.get(n), want_ir)
                    if tp.get("has_schedules"):
                        enabled = any(bool(s.get("active")) for s in tp.get("schedules") or [])
                        if a.price_mode == "regular":
                            notes.append("%s 分时计价：按平时价收（上游闲时更便宜，闲时本站比上游贵、不亏）" % n)
                        elif enabled and tp.get("active"):
                            notes.append("%s 分时计价：分时计划已启用且命中当前时段，按上游当前时段价核对" % n)
                        elif enabled:
                            notes.append("%s 分时计价：分时计划已启用，当前不在优惠时段，按平时价" % n)
                        else:
                            notes.append("%s 分时计价：分时计划未启用，当前价等于平时价" % n)
                    check(n, "token", ok, det)

    # 自动路由用的裸模型名：计价必须和它的某一条线路完全一样（sync 按「最便宜的那条」计），且那条线路在自动路由里
    for sfx, _ in POINTS:
        for m in sorted(covered):
            pins = [r["route"] for r in rows if r["route"].startswith(m + "/") and r["route"].endswith(sfx) and
                    r["route"][:len(r["route"]) - len(sfx)].count("/") == m.count("/") + 1 and r["kind"] != "channel" and
                    (sfx or not r["route"].endswith(AGENT_SUFFIX))]
            if not pins:
                continue
            sig = lambda n: (bexpr.get(n), pexpr.get("upstream-video::" + n), ratio.get(n), price.get(n), comp.get(n) if n in ratio else None)
            same = [p for p in pins if sig(p) == sig(m + sfx)]
            check(m + sfx, "auto-route", bool(same), "与线路 %s 同价" % same[0].split("/", 1)[1] if same else "自动路由计价与任何一条线路都不一致")

    # 语音合成（seed-tts-2.0）：上游 tts_price（USD/字符）× 折算 = 成本；按字符 ModelRatio/500000 核对
    for e in pricing.get("data") or []:
        try:
            tp = float(e.get("tts_price") or 0)
        except (TypeError, ValueError):
            tp = 0.0
        if tp <= 0 or not e.get("model_name"):
            continue
        m = e["model_name"]
        if m not in ratio and (m + AGENT_SUFFIX) not in ratio:
            continue
        cost = tp * conv
        for sfx, points in POINTS:
            n = m + sfx
            rv = ratio.get(n)
            sale = (float(rv) / 500000.0) if rv is not None else None
            want = max(cost + cost * float(points) / 100.0, cost)
            note_margin(n, sale, cost)
            ok = (sale is not None and close(sale, want) and not price.get(n) and
                  comp.get(n, 1) == 0 and audio_comp.get(n, 1) == 0 and sale + 1e-12 >= cost)
            check(n, "tts", ok, "按字符 ModelRatio %s → %s 元/字符 / 应为 %.9f（成本 %.9f = 上游 tts_price × %.2f，+%.1f%%）；AudioCompletionRatio=%s 应为 0" % (
                rv, ("%.9f" % sale) if sale is not None else "—", want, cost, conv, points, audio_comp.get(n)))
        covered.add(m)

    # 没接进来的上游模型
    skipped = sorted({e["model_name"] for e in pricing.get("data") or []} - covered)
    # 手工接入的运营商线路（yys）：售价 vs 电信官方价；并强制价格保底（售价 ≥ 电信官方价 × 当前结算折扣，禁止倒挂）
    dx = []
    yys_ch_checked = set()
    for m0, cost in [(n + al, c) for n, c in TELECOM_COST.items() for al in ("", "/yys")]:
        for sfx in ("", AGENT_SUFFIX):
            m = m0 + sfx
            expr = bexpr.get(m, "")
            role = "agent" if sfx.endswith(AGENT_SUFFIX) else "normal"
            if (m, role) not in yys_ch_checked:
                yys_ch_checked.add((m, role))
                check(m, "yys-mode", bmode.get(m) == "tiered_expr",
                      "billing_mode=%r（应为 tiered_expr）" % bmode.get(m))
                found = 0
                for c0 in all_chans:
                    if int(c0.get("status") or 0) != 1:
                        continue
                    tag0, name0 = str(c0.get("tag") or ""), str(c0.get("name") or "")
                    if tag0 != "yys" and "yys" not in name0 and "运营商" not in name0:
                        continue
                    if m not in price_guard._channel_model_keys(c0):
                        continue
                    if role == "agent" and not price_guard._channel_group_has_agent(c0):
                        continue
                    if role == "normal" and price_guard._channel_group_has_agent(c0):
                        continue
                    found += 1
                check(m, "yys-channel", found > 0,
                      "有 %d 条启用中的 yys 渠道" % found if found else "没有启用中的 yys 渠道（该模型/角色无法调用或价格来源不可靠）")
            # 按这个模型名实际挂的启用 yys 渠道检测所在组（普通看非 agent 渠道，代理看 agent 分组渠道）
            m_rates = price_guard.telecom_rates(all_chans, model=m, role=role)
            if m_rates.get("fallback"):
                check(m, "yys-group", False, "该模型/角色渠道缺 model_mapping 组（ndyjy4/s1-nd），回退默认 %.4f 折，无法确认成本" % (m_rates["non4k"] * 10))
            for lane, tiers in cost.items():
                for res, c in tiers.items():
                    cost_rate = m_rates["fourk"] if res == "4k" else m_rates["non4k"]
                    exp = price_guard.expected_rate(role, res, cost_rate)
                    rate = exp["rate"]      # 临时承诺价期间非 4K 用承诺折扣；否则成本折扣 + 加点（4K 单独加点）
                    margin = exp["margin"]
                    pat = r'tier\("%s%s", u\("tokens"\) \* ([0-9.e-]+)\)' % ("video_" if lane == "video" else "", res)
                    mm = re.search(pat, expr)
                    sell = float(mm.group(1)) * 1e6 if mm else None
                    floor_rate = cost_rate + telecom_margin
                    floor = c * floor_rate
                    allow_below = bool(exp.get("promo") and exp.get("allow_below_cost"))
                    ok = (sell is not None and close(sell, c * rate) and (allow_below or sell + 1e-9 >= floor))
                    if sell:
                        note_margin(m, sell, c * cost_rate)
                    dx.append({"model": m, "tier": res + ("·含视频输入" if lane == "video" else ""), "sell": sell, "cost": c,
                               "floor": round(floor, 4), "floor_rate": floor_rate, "cost_rate": cost_rate,
                               "groups": m_rates["groups"], "promo": bool(exp.get("promo")),
                               "allow_below_cost": allow_below,
                               "ratio": round(sell / c, 4) if sell else None, "want_ratio": rate})
                    check(m, "yys", ok, "%s%s 售价 %s / 应为 %.4f 元/M（电信官方 %s × %.4f：成本折扣 %.4f（%s 组）%s；成本保底价 %.4f%s）" % (
                        res, "·含视频输入" if lane == "video" else "", sell, c * rate, c, rate, cost_rate,
                        "+".join(m_rates["groups"]) or "默认",
                        (" + 临时承诺价" if exp.get("promo") else " + %.2f 个点" % (margin * 100)),
                        floor, "（临时承诺价允许低于成本）" if allow_below else ""))

    # 逐模型汇总：售价/成本最低比值（普通/代理），并生成 markdown 汇报
    model_floor = {}
    for key, vals in margins.items():
        model_floor[key] = min(vals) if vals else None
    floor_bad = [k for k, v in model_floor.items() if v is not None and v < 1 - 1e-9]
    md_lines = []
    md_lines.append("# 价格倒挂逐模型核对报告")
    md_lines.append("")
    md_lines.append("- 时间：%s；上游：%s" % (time.strftime("%Y-%m-%d %H:%M:%S"), up))
    md_lines.append("- 口径：售价 ≥ 成本（上游线路原价 × 当前线路折扣，按分组/线路/档位逐项比较）；比值 = 售价 ÷ 成本，1.00 表示按成本价卖（0 毛利，不亏）")
    if telecom_promo.get("active"):
        md_lines.append("- **电信临时承诺价进行中**：全部档位 普通 %.2f 折 / 代理 %.2f 折（按承诺 6 折进货价；当前成本 %.2f 折）；截止 %s，到期若仍为 t 组（6.2 折）自动恢复标准价 普通 6.7 / 代理 6.3 折" % (
            telecom_promo["rates"].get("normal", 0) * 10, telecom_promo["rates"].get("agent", 0) * 10,
            telecom_rates["non4k"] * 10, telecom_promo.get("until")))
    md_lines.append("- 核对项：%d；不一致：%d；倒挂（最低比值 < 1）：%d" % (len(rows), len(bad), len(floor_bad)))
    md_lines.append("")
    md_lines.append("| 模型 | 普通最低售/成比 | 代理最低售/成比 | 状态 |")
    md_lines.append("|---|---:|---:|---|")
    base_models = sorted({k[:-len(AGENT_SUFFIX)] if k.endswith(AGENT_SUFFIX) else k for k in model_floor})
    for mm in base_models:
        v0 = model_floor.get(mm)
        v1 = model_floor.get(mm + AGENT_SUFFIX)
        st = "OK" if all(x is None or x >= 1 - 1e-9 for x in (v0, v1)) else "倒挂!"
        md_lines.append("| %s | %s | %s | %s |" % (mm, ("%.4f" % v0) if v0 is not None else "—", ("%.4f" % v1) if v1 is not None else "—", st))
    md_lines.append("")
    md_lines.append("## 运营商线路（yys）")
    md_lines.append("")
    md_lines.append("| 模型 | 档位 | 售价 元/M | 成本 元/M | 售/成比 | 结果 |")
    md_lines.append("|---|---|---:|---:|---:|---|")
    for d0 in dx:
        floor0 = d0.get("floor")
        if floor0 is None:
            floor0 = d0["cost"] * d0.get("floor_rate", d0.get("cost_rate", telecom_rates["non4k"]) + telecom_margin)
        ratio0 = (d0["sell"] / floor0) if d0.get("sell") else None
        ok0 = ratio0 is not None and ratio0 >= 1 - 1e-9
        if ok0:
            res0 = "OK"
        elif ratio0 is not None and d0.get("allow_below_cost"):
            res0 = "OK（临时承诺价，低于成本）"
        else:
            res0 = "倒挂/缺失"
        md_lines.append("| %s | %s | %s | %.4f | %s | %s |" % (d0["model"], d0["tier"], ("%.4f" % d0["sell"]) if d0.get("sell") is not None else "—", floor0, ("%.4f" % ratio0) if ratio0 is not None else "—", res0))
    out = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "upstream": up, "conv": conv, "routes": len(rows),
           "mismatch": bad, "skipped_upstream_models": skipped, "telecom_dx": dx, "notes": sorted(set(notes)), "rows": rows,
           "model_floor": model_floor, "floor_bad": floor_bad}
    try:
        md_path = os.path.join(ROOT, "reports", "price-floor-report.md")
        open(md_path, "w", encoding="utf-8").write("\n".join(md_lines) + "\n")
    except OSError:
        pass
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "reports", "price-audit-latest.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    kinds = {}
    for r in rows:
        kinds.setdefault(r["kind"], [0, 0])[0 if r["ok"] else 1] += 1
    print("[%s] 价格核对：上游 %d 个模型条目、本站核对 %d 项（%s），不一致 %d 项；没接入的上游模型 %d 个" % (
        out["at"], len(pricing.get("data") or []), len(rows),
        "、".join("%s %d 对 %d 错" % (k, v[0], v[1]) for k, v in sorted(kinds.items())), len(bad), len(skipped)))
    for b in bad[: (20 if a.quiet else 400)]:
        print("  ✗ " + b)
    for s in skipped:
        print("  · 没接入：" + s)
    below = [d for d in dx if d.get("sell") is not None and d.get("floor") and d["sell"] < d["floor"] - 1e-9]
    below_allowed = [d for d in below if d.get("allow_below_cost")]
    below_bad = [d for d in below if not d.get("allow_below_cost")]
    if dx:
        rates = sorted({round(d["want_ratio"], 4) for d in dx})
        tail = "全部售价 ≥ 成本保底" if not below else (
            "%d 档低于成本（均为临时承诺价允许倒挂）" % len(below_allowed) if not below_bad
            else "⚠ %d 档低于成本且不在临时承诺价允许范围" % len(below_bad))
        promo_txt = ""
        if telecom_promo.get("active"):
            promo_txt = "；临时承诺价生效中：全部档位 普通 %.2f 折 / 代理 %.2f 折（截止 %s，允许低于成本）" % (
                telecom_promo["rates"].get("normal", 0) * 10, telecom_promo["rates"].get("agent", 0) * 10,
                telecom_promo.get("until"))
        print("  · 运营商线路（yys）%d 档：全局检测组 %s（非 4K 成本 %.4f 折 / 4K %.4f 折）；标准加点 普通 +%.0f%%、代理 +%.0f%% 官方价（所有分辨率统一；另有保底 +%.2f 个点）%s；实际售价折扣 %s；%s" % (
            len(dx), "+".join(sorted(telecom_groups)) if telecom_groups else "默认",
            telecom_rates["non4k"] * 10, telecom_rates["fourk"] * 10,
            telecom_pts["normal"] * 100, telecom_pts["agent"] * 100,
            telecom_margin * 100, promo_txt, "、".join("%.2f 折" % (r * 10) for r in rates), tail))
        # 逐模型组信息（如 2.0 走 t 组、2.5 走 p 组时会分别列出）
        try:
            by_model = {}
            for d0 in dx:
                by_model.setdefault(d0["model"], set()).update(d0.get("groups") or [])
            print("  · 分模型检测组：" + "；".join("%s=%s" % (k, "+".join(sorted(v)) or "默认") for k, v in sorted(by_model.items())))
        except Exception:
            pass
    if not a.quiet:
        for nn in sorted(set(notes)):
            print("  · " + nn)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
