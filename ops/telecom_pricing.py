#!/usr/bin/env python3
"""电信（yys / 智云 TokenHub）价目：官方原价抓取 + 结算折扣 + 折扣价（成本）快照。

背景（2026-12-16 用户要求）：
  · 电信网关/门户没有公开的定价 API（token.telecomjs.com 被瑞数 WAF 412 拦，价目要登录），
    但 Seedance 的「官方原价」在火山方舟公开的模型价格 Markdown 里（服务器可直连）：
      https://ark.volcengine.com/region:cn-beijing/docs/model-pricing.md
  · 电信给我们的结算折扣（t 组 6.2 折 / p 组 6 折）维护在 ops/price_guard.json 的 telecom_settlement；
  · 本模块负责：抓官方原价 → 解析 Seedance 2.0 / 2.5 的分档单价（不含 / 含视频输入）→
    给 ops/extra_models.json 的 official_per_m_tiers* 更新 → 写 ops/telecom_pricing.json 快照
    （原价、折扣、折扣价 = 原价 × 结算折扣，两组各一份）。

谁调用：
  · ops/sync_telecom_prices.py（每日 cron / 每 2 分钟 watcher）
  · ops/sync_price_assets.py（按快照生成手册/接口的展示价）
  · ops/price_interface.py（对外价格接口的折后价与折扣）
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EXTRA_MODELS = os.path.join(HERE, "extra_models.json")
GUARD = os.path.join(HERE, "price_guard.json")
SNAPSHOT = os.path.join(HERE, "telecom_pricing.json")

OFFICIAL_URL = "https://ark.volcengine.com/region:cn-beijing/docs/model-pricing.md"

# 火山方舟价格页里的模型名 → 本站 extra_models.json 里的模型名
OFFICIAL_MODEL_MAP = {
    "Doubao-Seedance-2.0": "doubao-seedance-2-0-260128",
    "Doubao-Seedance-2.0-fast": "doubao-seedance-2-0-fast-260128",
    "Doubao-Seedance-2.0-mini": "doubao-seedance-2-0-mini-260615",
    "Doubao-Seedance-2.5": "doubao-seedance-2-5-260628",
    "Doubao-Seedance-2.5-flash": "doubao-seedance-2-5-flash-261115",
    "Doubao-Seedance-2.6": "doubao-seedance-2-6-261215",
}

# 我们关心的分辨率档（火山页里 480p、720p 同一行）
RES_ORDER = ("480p", "720p", "1080p", "4k")
RES_ALIASES = {
    "480p": "480p", "720p": "720p", "1080p": "1080p", "1080P": "1080p",
    "4k": "4k", "4K": "4k", "2160p": "4k",
}


class OfficialFetchError(RuntimeError):
    pass


def _cst_now():
    import datetime as _dt
    return _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8))).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def fetch_official(url=OFFICIAL_URL, timeout=25):
    """拉火山方舟官方模型价格 Markdown，返回 (text, sha256, fetched_at)。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; xishu-telecom-pricing/1.0)",
        "Accept": "text/markdown,text/plain,*/*",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                import gzip
                raw = gzip.decompress(raw)
        text = raw.decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        raise OfficialFetchError("拉取火山方舟官方价格页失败：%r" % (e,))
    if "Doubao-Seedance-2.0" not in text or "计费单价" not in text:
        raise OfficialFetchError("火山方舟官方价格页内容不像预期（缺 Seedance/计费单价），拒绝使用")
    return text, hashlib.sha256(raw).hexdigest(), _cst_now()


def _split_row(line):
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    return cells


def parse_official_prices(text):
    """解析「按 token 单价 / 计费单价」那张 Markdown 表。

    返回 {模型展示名: {"480p": {"no_video": 46.0, "with_video": 28.0}, ...}}。
    表里 `^^` 表示沿用上一行的模型名；`480p、720p` 表示两档同价。
    """
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if ln.strip().startswith("####") and "计费单价" in ln:
            start = i
            break
    if start is None:
        raise ValueError("官方价格页里找不到「计费单价」小节")
    out = {}
    cur_model = None
    in_table = False
    for ln in lines[start + 1:]:
        s = ln.strip()
        if not s.startswith("|"):
            if in_table:
                break
            continue
        cells = _split_row(s)
        if not in_table:
            if len(cells) >= 4 and "模型" in cells[0] and "分辨率" in cells[1]:
                in_table = True
            continue
        if not cells or not cells[0] or set(cells[0]) <= set(":- "):
            continue
        if len(cells) < 4:
            continue
        model_cell = cells[0]
        if model_cell and model_cell != "^^":
            cur_model = model_cell
        if not cur_model:
            continue
        try:
            no_video = float(cells[2])
            with_video = float(cells[3])
        except ValueError:
            continue
        res_cell = cells[1].replace("，", "、").replace(",", "、")
        for part in res_cell.split("、"):
            part = part.strip()
            if not part:
                continue
            res = RES_ALIASES.get(part) or RES_ALIASES.get(part.lower())
            if not res:
                continue
            out.setdefault(cur_model, {})[res] = {"no_video": no_video, "with_video": with_video}
    if not out:
        raise ValueError("官方价格表解析结果为空")
    return out


def tiers_from_parsed(parsed_entry):
    """{'480p': {'no_video': x, 'with_video': y}, ...} → (不含视频档 {res: 价}, 含视频档 {res: 价})。"""
    no_video, with_video = {}, {}
    for res in RES_ORDER:
        e = (parsed_entry or {}).get(res)
        if not e:
            continue
        no_video[res] = float(e["no_video"])
        with_video[res] = float(e["with_video"])
    return no_video, with_video


def _fmt_num(v):
    try:
        return float(("%.6f" % float(v)).rstrip("0").rstrip("."))
    except (TypeError, ValueError):
        return v


def apply_official_to_models(models, parsed):
    """按解析出的官方价更新 extra_models 的 official_per_m_tiers / official_per_m_tiers_video / official_per_m。

    原地修改并返回 (changes, unmatched)。changes 是 [(model, field, old, new)]。
    """
    changes = []
    unmatched = []
    by_our = {v: k for k, v in OFFICIAL_MODEL_MAP.items()}
    for m in models or []:
        name = m.get("name")
        disp = by_our.get(name)
        if not disp:
            continue
        entry = parsed.get(disp)
        if not entry:
            unmatched.append(name)
            continue
        nv, wv = tiers_from_parsed(entry)
        r = m.setdefault("route", {})
        for field, new in (("official_per_m_tiers", nv), ("official_per_m_tiers_video", wv)):
            old = r.get(field)
            if not isinstance(old, dict) or {k: _fmt_num(v) for k, v in old.items()} != {k: _fmt_num(v) for k, v in new.items()}:
                changes.append((name, field, old, dict(new)))
                r[field] = dict(new)
        base = nv.get("480p") or nv.get("720p") or next(iter(nv.values()), None)
        if base is not None and _fmt_num(r.get("official_per_m")) != _fmt_num(base):
            changes.append((name, "official_per_m", r.get("official_per_m"), base))
            r["official_per_m"] = float(base)
    return changes, unmatched


def rate_label(rate):
    """0.62 → '6.2折'；0.6 → '6折'。"""
    try:
        z = round(float(rate) * 10.0, 4)
    except (TypeError, ValueError):
        return ""
    s = ("%g" % z)
    return s + "折"


def load_guard():
    try:
        with open(GUARD, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def discount_groups(guard=None):
    """返回 (groups, fourk_group)：
    groups = {"t": {"discount": 0.62, "discount_label": "6.2折", "supports_4k": True}, ...}"""
    g = guard if isinstance(guard, dict) else load_guard()
    settle = g.get("telecom_settlement") or {}
    g4 = str(g.get("telecom_4k_group") or "t")
    out = {}
    for name, rate in settle.items():
        try:
            rate_f = float(rate)
        except (TypeError, ValueError):
            continue
        out[str(name)] = {"discount": rate_f, "discount_label": rate_label(rate_f), "supports_4k": str(name) == g4}
    return out, g4


def _discounted(tiers, rate, supports_4k):
    out = {}
    for res in RES_ORDER:
        if res not in (tiers or {}):
            continue
        if res == "4k" and not supports_4k:
            continue
        out[res] = round(float(tiers[res]) * float(rate), 6)
    return out


def build_snapshot(models, parsed, official_meta=None, guard=None):
    """生成 ops/telecom_pricing.json 的内容（原价 / 结算折扣 / 折扣价，以及本站普通+代理售价）。"""
    groups, g4 = discount_groups(guard)
    by_name = {m.get("name"): m for m in (models or []) if isinstance(m, dict)}
    out_models = {}
    for disp, name in OFFICIAL_MODEL_MAP.items():
        entry = (parsed or {}).get(disp)
        if not entry:
            continue
        m = by_name.get(name) or {}
        r = m.get("route") or {}
        nv, wv = tiers_from_parsed(entry)
        # 以 extra_models 更新后的 official_* 为准（和站点展示的官方价一致）
        onv = r.get("official_per_m_tiers") if isinstance(r.get("official_per_m_tiers"), dict) and r.get("official_per_m_tiers") else nv
        owv = r.get("official_per_m_tiers_video") if isinstance(r.get("official_per_m_tiers_video"), dict) and r.get("official_per_m_tiers_video") else wv
        discounted = {}
        for gname, g in groups.items():
            discounted[gname] = {
                "no_video": _discounted(onv, g["discount"], g["supports_4k"]),
                "with_video": _discounted(owv, g["discount"], g["supports_4k"]),
            }
        our = {
            "normal": {
                "no_video": dict(r.get("per_m_tiers") or {}),
                "with_video": dict(r.get("per_m_tiers_video") or {}),
            },
            "agent": {
                "no_video": dict(r.get("agent_per_m_tiers") or {}),
                "with_video": dict(r.get("agent_per_m_tiers_video") or {}),
            },
        }
        out_models[name] = {
            "official_name": disp,
            "unit": "元/百万 token",
            "original": {"no_video": {k: _fmt_num(v) for k, v in onv.items()},
                         "with_video": {k: _fmt_num(v) for k, v in owv.items()}},
            "discounted": discounted,
            "our_prices": our,
        }
    snap = {
        "schema": 1,
        "updated_at": _cst_now(),
        "unit": "元/百万 token（输出视频 token 单价）",
        "note": "original=火山方舟官方原价；groups.x.discount=电信结算折扣；discounted=原价×结算折扣（进货成本）；"
                "our_prices=本站当前对外售价（普通/代理），折扣 = our_prices / original",
        "official_source": official_meta or {},
        "groups": groups,
        "telecom_4k_group": g4,
        "models": out_models,
    }
    return snap


def _catalog_route_tiers(route):
    """从 catalog 路由的 prices / detail_prices 行 [标签, 售价, 官方价] 取不含/含视频输入的 {档: 价}。"""
    rows = (route or {}).get("detail_prices") or (route or {}).get("prices") or []
    nv, wv = {}, {}
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        lbl = str(row[0])
        price = row[1]
        if not isinstance(price, (int, float)):
            continue
        if lbl.endswith("·含视频输入"):
            base = lbl[:-len("·含视频输入")]
            if base in RES_ORDER:
                wv[base] = price
        elif lbl in RES_ORDER:
            nv[lbl] = price
    return nv, wv


def refresh_snapshot_our_prices(snap, normal_catalog_path, agent_catalog_path):
    """同步后从 catalog / catalog-agent 回填 our_prices（以站点实际展示价为准）。"""
    def load(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None
    nc = load(normal_catalog_path) or {}
    ac = load(agent_catalog_path) or {}
    def find(cat, name):
        for m in cat.get("models") or []:
            if m.get("name") == name:
                for r in m.get("routes") or []:
                    if r.get("slug") == "yys":
                        return r
        return None
    for name, mo in (snap.get("models") or {}).items():
        rn = find(nc, name)
        ra = find(ac, name)
        if rn:
            nv, wv = _catalog_route_tiers(rn)
            if nv or wv:
                mo.setdefault("our_prices", {})["normal"] = {"no_video": nv, "with_video": wv}
        if ra:
            nv, wv = _catalog_route_tiers(ra)
            if nv or wv:
                mo.setdefault("our_prices", {})["agent"] = {"no_video": nv, "with_video": wv}
    return snap


def write_json_atomic(path, obj, indent=1):
    text = json.dumps(obj, ensure_ascii=False, indent=indent) + "\n"
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


if __name__ == "__main__":
    # 调试：只打印解析结果
    text, sha, at = fetch_official()
    p = parse_official_prices(text)
    for m in OFFICIAL_MODEL_MAP:
        print(m, json.dumps(p.get(m), ensure_ascii=False))
    print("sha256", sha, "fetched_at", at)
