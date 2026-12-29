#!/usr/bin/env python3
"""价格保底 + 电信（yys）动态定价（2026-12-16 起；2026-12-29 切 ND 线路更新）。

电信/智云TokenHub 的结算折扣按接入点组/模型不同（门户「模型广场」标注的限时折扣）：
  · 2026-12-29 起 yys 渠道全部走 ND 线路（p 组 / seedance | p）：除 2.6 外 5.8 折 → 0.58；2.6 6.5 折 → 0.65；
  · t 组（ndyjy4 接入点，旧线路）：5.9 折 → 0.59（仅作旧/兜底，正常流量不再走）；
  · ND 线路（p 组）实测支持 4K（2.0 / 2.5 / 2.6），4K 与其它分辨率同成本，不再固定走 t 组。
对外售价规则（2026-12-29 起）：普通 = 官方价 × (成本折扣 + 7%)；代理（分组 agent）= 官方价 × (成本折扣 + 3%)；
  所有分辨率（含 4K / 含视频输入）统一。→ 非 2.6 的 ND 模型成本 0.58 → 普通 6.5 折 / 代理 6.1 折；
  2.6 成本 0.65 → 普通 7.2 折 / 代理 6.8 折（2026-12-29 新给的折扣）。
  且不得低于成本（min_margin_rate 保底）。
临时承诺价（telecom_promo）机制保留，当前为 null。
启用的 yys 渠道 model_mapping 指向 ndyjy4 → t 组；指向 *-nd（p 组 ND 线路，含 s1-nd / mini-nd / fast-nd / 2-5-flash-nd / 2-6-nd）→ p 组；
  `telecom_model_settlement` 可按模型覆盖结算折扣（如 doubao-seedance-2-6-261215 → 0.65）。
配置在 ops/price_guard.json，sync_upstream.py 每次同步按当前渠道自动重算 extra_models 的价格；
本模块也保留通用成本保底 clamp，售价低于成本时抬到成本 + min_margin_rate。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re

CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "price_guard.json")
DEFAULT = {
    "telecom_settlement": {"t": 0.59, "p": 0.58},
    "telecom_model_settlement": {},
    "telecom_default_rate": 0.58,
    "telecom_4k_group": "p",
    "telecom_points": {"normal": 0.07, "agent": 0.03},
    "telecom_promo": None,
    "min_margin_rate": 0.0,
}


def load_config():
    cfg = dict(DEFAULT)
    try:
        with open(CONFIG, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            cfg.update({k: v for k, v in d.items() if not k.startswith("_")})
    except (OSError, ValueError):
        pass
    if not isinstance(cfg.get("telecom_settlement"), dict) or not cfg["telecom_settlement"]:
        cfg["telecom_settlement"] = dict(DEFAULT["telecom_settlement"])
    if not isinstance(cfg.get("telecom_model_settlement"), dict):
        cfg["telecom_model_settlement"] = {}
    if not isinstance(cfg.get("telecom_points"), dict):
        cfg["telecom_points"] = dict(DEFAULT["telecom_points"])
    if not isinstance(cfg.get("telecom_promo"), dict):
        cfg["telecom_promo"] = None
    return cfg


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def telecom_points():
    p = load_config().get("telecom_points") or {}
    return {"normal": _num(p.get("normal", DEFAULT["telecom_points"]["normal"]), DEFAULT["telecom_points"]["normal"]),
            "agent": _num(p.get("agent", DEFAULT["telecom_points"]["agent"]), DEFAULT["telecom_points"]["agent"])}


def min_margin(cfg=None):
    c = cfg if isinstance(cfg, dict) else load_config()
    try:
        return max(float(c.get("min_margin_rate") or 0.0), 0.0)
    except (TypeError, ValueError):
        return 0.0


def _parse_iso_ts(s):
    txt = str(s or "").strip()
    if not txt:
        return None
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        dt = _dt.datetime.fromisoformat(txt)
    except ValueError:
        return None
    if dt.tzinfo is None:
        # 未写时区时按北京时间（服务器/业务都按 +08:00）
        dt = dt.replace(tzinfo=_dt.timezone(_dt.timedelta(hours=8)))
    return dt


def promo_info(now=None, cfg=None):
    """临时期承诺价状态。返回 {configured, active, until, rates:{normal,agent}, allow_below_cost}。"""
    c = cfg if isinstance(cfg, dict) else load_config()
    raw = c.get("telecom_promo")
    out = {"configured": False, "active": False, "until": "", "rates": {},
           "allow_below_cost": False, "until_dt": None}
    if not isinstance(raw, dict) or not raw:
        return out
    out["configured"] = True
    out["until"] = str(raw.get("until") or "")
    rates = raw.get("rates") if isinstance(raw.get("rates"), dict) else raw.get("non4k_rates")
    if not isinstance(rates, dict):
        rates = {}
    for role in ("normal", "agent"):
        if role in rates:
            v = _num(rates.get(role), -1.0)
            if v > 0:
                out["rates"][role] = v
    out["allow_below_cost"] = bool(raw.get("allow_below_cost"))
    until_dt = _parse_iso_ts(out["until"])
    out["until_dt"] = until_dt
    cur = now or _dt.datetime.now(_dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=_dt.timezone.utc)
    out["active"] = bool(until_dt is not None and cur < until_dt and out["rates"])
    return out


def config_stamp(now=None):
    """用于 watch_upstream digest：price_guard.json 任意生效字段变更或承诺价到期翻转时触发一次同步。
    旧名 promo_stamp 保留兼容。"""
    cfg = load_config()
    p = promo_info(now=now, cfg=cfg)
    payload = {"cfg": cfg, "promo_active": bool(p["active"]), "until": p["until"]}
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def promo_stamp(now=None):
    return config_stamp(now=now)


def expected_rate(role, res, cost_rate, cfg=None, now=None):
    """按当前规则返回该角色/档位的售价折扣（官方价的比例）及是否属于临时承诺价。
    - 临时承诺价生效：用 telecom_promo.rates（所有分辨率统一；可低于成本，allow_below_cost=true 时不再强制保底）
    - 否则：用 telecom_points + min_margin（所有分辨率统一）
    """
    c = cfg if isinstance(cfg, dict) else load_config()
    p = promo_info(now=now, cfg=c)
    if p["active"] and role in p["rates"]:
        rate = float(p["rates"][role])
        return {"rate": rate, "cost_rate": float(cost_rate), "margin": rate - float(cost_rate),
                "promo": True, "allow_below_cost": bool(p["allow_below_cost"])}
    pts = telecom_points()
    margin = max(float(pts.get(role, 0.0)), min_margin(c))
    return {"rate": float(cost_rate) + margin, "cost_rate": float(cost_rate), "margin": margin,
            "promo": False, "allow_below_cost": False}


def _channel_model_keys(c):
    return {m.strip() for m in str(c.get("models") or "").split(",") if m.strip()}


def _channel_group_has_agent(c):
    groups = {g.strip().lower() for g in str(c.get("group") or "").split(",") if g.strip()}
    return "agent" in groups


def _canon_model(x):
    return str(x or "").replace("/yys", "")


def _keys_match_model(keys, model):
    """渠道 models 里是否有这个模型名（兼容 /yys 别名写法）。"""
    if not model:
        return True
    want = _canon_model(model)
    return any(_canon_model(k) == want for k in keys)


def telecom_groups_from_channels(channels, model=None, role=None):
    """当前启用的电信渠道实际指向哪个组：model_mapping 的值含 ndyjy4 → t；含 *-nd（s1-nd / mini-nd / fast-nd /
    2-5-flash-nd / 2-6-nd）→ p（ND 线路）。
    model 给了就只看 models 列里挂了这个模型名（含 /yys 别名）的渠道；role 为 "normal"/"agent" 时优先按
    渠道分组过滤（普通看非 agent 渠道、代理看 agent 分组渠道）；该角色没有渠道时回退到同一模型的其它渠道，
    绝不借用其它模型的分组。"""
    groups = set()
    active_yys = []
    for c in channels or []:
        if not isinstance(c, dict) or int(c.get("status") or 0) != 1:
            continue
        tag = str(c.get("tag") or "")
        name = str(c.get("name") or "")
        if tag != "yys" and "yys" not in name and "运营商" not in name:
            continue
        active_yys.append(c)
    candidates = [c for c in active_yys if not model or _keys_match_model(_channel_model_keys(c), model)]
    # 代理名（xxx~agent）没有挂到任何渠道时，看同一个基础模型的渠道属于哪个组（不跨模型回退）
    if not candidates and model and str(model).endswith("~agent"):
        base_model = str(model)[:-len("~agent")]
        candidates = [c for c in active_yys if _keys_match_model(_channel_model_keys(c), base_model)]
    if not candidates:
        return set()
    if role == "agent":
        filtered = [c for c in candidates if _channel_group_has_agent(c)]
    elif role == "normal":
        filtered = [c for c in candidates if not _channel_group_has_agent(c)]
    else:
        filtered = candidates
    if not filtered:
        # 该模型在这个角色下没有挂渠道（例如缺代理孪生渠道）：沿用同一模型已有渠道的组；不跨模型回退
        filtered = candidates
    for c in filtered:
        mm = c.get("model_mapping") or ""
        if isinstance(mm, (dict, list)):
            mm = json.dumps(mm, ensure_ascii=False)
        low = str(mm).lower()
        if "ndyjy4" in low:
            groups.add("t")
        # *-nd 结尾的 ND 线路模型（s1-nd、mini-nd、fast-nd、2-5-flash-nd、2-6-nd）；-ndyjy4 不算
        if "s1-nd" in low or re.search(r"-nd(?![a-z0-9])", low):
            groups.add("p")
    return groups


def _model_settlement(cfg, model):
    """按 ops/price_guard.json 的 telecom_model_settlement 查模型级结算折扣（支持精确名或前缀*）。"""
    ms = cfg.get("telecom_model_settlement") or {}
    if not model or not isinstance(ms, dict) or not ms:
        return None
    m = str(model).strip()
    if m.endswith("~agent"):
        m = m[:-len("~agent")]
    if m.endswith("/yys"):
        m = m[:-len("/yys")]
    if m in ms:
        try:
            return float(ms[m])
        except (TypeError, ValueError):
            return None
    for k, v in ms.items():
        if str(k).endswith("*") and m.startswith(str(k)[:-1]):
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    return None


def telecom_rates(channels=None, model=None, role=None):
    """返回成本折扣：{"non4k": ..., "fourk": ..., "groups": [...], "fallback": bool, "model_override": bool}。
    channels 给了就按启用渠道的 model_mapping 判断（可加 model/role 精确到该模型在该角色渠道的组）；
    找不到该模型的渠道时回退配置默认（telecom_default_rate）并标记 fallback，不借用其它模型的组。
    混合 t/p 时 non4k 取较高成本；4k 走 telecom_4k_group（2026-12-29 起 ND 线路 p 组支持 4K，默认 p）。
    telecom_model_settlement 命中的模型（如 2.6 → 0.65）会覆盖 non4k / fourk 为模型自己的折扣。"""
    cfg = load_config()
    settle = cfg["telecom_settlement"]
    groups = telecom_groups_from_channels(channels, model=model, role=role) if channels is not None else set()
    if groups:
        non4k = max(float(settle.get(g, 0.0)) for g in groups if g in settle) if any(g in settle for g in groups) else float(cfg.get("telecom_default_rate") or 0.58)
    else:
        non4k = float(cfg.get("telecom_default_rate") or 0.58)
    g4 = str(cfg.get("telecom_4k_group") or "p")
    fourk = float(settle.get(g4, non4k))
    override = _model_settlement(cfg, model)
    if override is not None and override > 0:
        non4k = fourk = override
        return {"non4k": non4k, "fourk": fourk, "groups": sorted(groups), "fallback": False, "model_override": True}
    return {"non4k": non4k, "fourk": fourk, "groups": sorted(groups),
            "fallback": bool(model is not None and channels is not None and not groups), "model_override": False}


# 兼容旧调用：返回整体（非 4k）结算折扣
def active_telecom_rate(channels=None):
    r = telecom_rates(channels)
    return r["non4k"], set(r["groups"])


def apply_extra_pricing(models, channels=None, rates=None, now=None):
    """按电信最新规则重写 extra_models 里 yys 的普通/代理/含视频输入全部分档价，并更新 price_per_m / est。
    - per_m_tiers / per_m_tiers_video：普通价（按普通渠道检测到的组）
    - agent_per_m_tiers / agent_per_m_tiers_video：代理价（按 agent 分组渠道检测到的组）
    成本 = official_* × 结算折扣（4k 固定走 4k 组；其余按该模型实际所在组的折扣）；
    常规售价 = official × (折扣 + 加点)（普通 5 / 代理 1，所有分辨率统一），不低于成本 + min_margin；
    临时承诺价生效时所有分辨率用 telecom_promo.rates（允许低于成本）。
    异常处理：official 档位缺失/为 0 或 None 时拒绝改价（抛 ValueError）而不写出 0 价；
    official 中已删除的分辨率会从 tiers 清掉；缺 agent_* 字段时按同一公式自动补全。"""
    cfg = load_config()
    mm = min_margin(cfg)
    changes = []
    pairs = (
        ("per_m_tiers", "official_per_m_tiers", "normal", "normal"),
        ("per_m_tiers_video", "official_per_m_tiers_video", "normal", "normal"),
        ("agent_per_m_tiers", "official_per_m_tiers", "agent", "agent"),
        ("agent_per_m_tiers_video", "official_per_m_tiers_video", "agent", "agent"),
    )
    for x in models or []:
        r = x.get("route") if isinstance(x, dict) else None
        if not isinstance(r, dict):
            continue
        xname = x.get("name") or ""
        for key, off_key, role, role_group in pairs:
            offs = r.get(off_key)
            tiers = r.get(key)
            if offs is None and tiers is None:
                continue
            if not isinstance(offs, dict) or not offs:
                raise ValueError("extra_models %s 缺 %s，拒绝改价" % (xname, off_key))
            if tiers is None:
                tiers = {}
                r[key] = tiers
            if not isinstance(tiers, dict):
                raise ValueError("extra_models %s 的 %s 不是对象，拒绝改价" % (xname, key))
            if rates is not None:
                role_rates = rates
            else:
                # 代理价查 `模型名~agent` 渠道；普通价查模型名（非 agent 渠道）
                lookup = (xname + "~agent") if role == "agent" else xname
                role_rates = telecom_rates(channels, model=lookup, role=role_group)
            # official 中已不存在的分辨率：删掉旧价，避免残留过期档位
            for res in list(tiers.keys()):
                if res not in offs:
                    old = tiers.pop(res)
                    changes.append((xname or "?", key, res, old, None, None))
            for res, off in offs.items():
                try:
                    off_f = float(off)
                except (TypeError, ValueError):
                    raise ValueError("extra_models %s 的 %s.%s 不是数字：%r" % (xname, off_key, res, off))
                if not (off_f > 0):
                    raise ValueError("extra_models %s 的 %s.%s 必须 > 0：%r" % (xname, off_key, res, off))
                cost_rate = role_rates["fourk"] if str(res).lower() == "4k" else role_rates["non4k"]
                exp = expected_rate(role, res, cost_rate, cfg=cfg, now=now)
                want = round(off_f * exp["rate"], 6)
                old = tiers.get(res)
                floor = round(off_f * (cost_rate + mm), 6)
                if old is None or abs(float(old) - want) > 1e-9:
                    tiers[res] = want
                    changes.append((xname or "?", key, res, old, want, floor))
        # 兼容旧结构 price_per_m：用 480p 普通价（没有就取最低档普通价）
        if isinstance(r.get("per_m_tiers"), dict) and r["per_m_tiers"]:
            vals = [float(v) for v in r["per_m_tiers"].values() if isinstance(v, (int, float)) and v > 0]
            if vals:
                pm = r["per_m_tiers"].get("480p") or r["per_m_tiers"].get("720p") or min(vals)
                r["price_per_m"] = pm
        # 闸门并发预估 est：10.89 万 token（1080p 5s，含 +1 帧）× 最贵普通档（同 sync 的 put_est 口径）
        if isinstance(r.get("per_m_tiers"), dict) and r["per_m_tiers"]:
            vals = [float(v) for v in r["per_m_tiers"].values() if isinstance(v, (int, float)) and v > 0]
            if vals:
                x["est"] = round(max(vals) * 108900 / 1e6, 6)
    return models, changes


# 兼容旧名称
def apply_extra_floor(models, rate=None, channels=None):
    if rate is not None:
        r0 = {"non4k": float(rate), "fourk": float(rate), "groups": []}
        return apply_extra_pricing(models, rates=r0)
    return apply_extra_pricing(models, channels=channels)
