"""代理价（2026-11-20）：用户分组 agent 的客户按代理价计费，这里负责「看得到」的部分。

代理价写在「模型名~agent」上（ops/sync_upstream.py、ops/yys_channels.py 写价格和只在 agent 分组可用的孪生渠道），
闸门把代理的请求换成带后缀的名字（deploy/gate/agent.go）。这些名字不该出现在任何人眼前：
  · /api/pricing（控制台「模型广场」原生价格页）：nginx 转到这里，去掉带后缀的条目；登录的是代理时，
    把原名条目的价格换成代理价（代理在价格页看到的就是自己的价）
  · /api/user/models（令牌「模型限制」、操练场的模型下拉）：去掉带后缀的名字
  · /public/catalog-agent：首页模型广场的代理价目录（sync 写在 /data/catalog-agent.json，不放公开的 dist），
    只给 agent 分组的登录用户（管理员也能看，方便核对）
  · /public/admin/agents：代理价账号列表（控制台「代理管理」页开通 / 取消代理价用）
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

A = None
SUFFIX = "~agent"
GROUP = "agent"
CATALOG = os.environ.get("AGENT_CATALOG", "/data/catalog-agent.json")
NORMAL_CATALOG = os.environ.get("PUBLIC_CATALOG", os.path.join(os.environ.get("DIST_DIR", "/srv/dist"), "catalog.json"))
_PRICE_CACHE = {"key": None, "normal": {}, "agent": {}}
FWD = ("Authorization", "New-Api-User", "Cookie", "X-Auth-Session", "Accept", "Accept-Language", "User-Agent", "X-Real-IP", "X-Forwarded-For")
# 价格页条目里属于「模型本身」的字段（描述、厂商、标签、端点）保留原名条目的，其余（倍率、价格、计费表达式……）用代理价条目的
_KEEP = ("model_name", "description", "tags", "vendor_id", "supported_endpoint_types", "owner_by", "icon")


def init(app):
    global A
    A = app


def _forward(path, query_string, headers, limit=32 << 20):
    h = {k: headers.get(k) for k in FWD if headers.get(k)}
    req = urllib.request.Request(A.NEWAPI_BASE + path + ("?" + query_string if query_string else ""), headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read(limit)
    except urllib.error.HTTPError as e:
        return e.code, e.read(1 << 20)
    except Exception:  # noqa: BLE001
        return 502, None


def is_agent(headers):
    me = A.current_user(headers)
    return bool(me) and (me.get("group") or "") == GROUP


def _load_price_rows(path):
    """catalog → {模型名 或 模型名/线路: {"unit","pricing_rows","detail_pricing_rows"}}（只取 yys / 有 pricing_rows 的路由）。"""
    try:
        with open(path, encoding="utf-8") as f:
            cat = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for m in cat.get("models") or []:
        name = m.get("name")
        routes = m.get("routes") or []
        auto = next((r for r in routes if r.get("auto")), None) or (routes[0] if routes else None)
        for r in routes:
            rows = r.get("pricing_rows") or []
            if not rows:
                continue
            info = {"unit": r.get("unit") or "", "pricing_rows": rows}
            if r.get("detail_pricing_rows"):
                info["detail_pricing_rows"] = r["detail_pricing_rows"]
            if name and r is auto:
                out[name] = info
            if name and r.get("slug"):
                out[name + "/" + str(r.get("slug"))] = info
    return out


def _price_maps():
    """按 mtime 缓存普通价 / 代理价目录的 price rows（catalog 每次 sync 后更新，自动跟着换）。"""
    try:
        kn = os.path.getmtime(NORMAL_CATALOG)
        ka = os.path.getmtime(CATALOG)
    except OSError:
        kn = ka = None
    key = (kn, ka)
    if _PRICE_CACHE["key"] != key:
        _PRICE_CACHE["normal"] = _load_price_rows(NORMAL_CATALOG) if kn else {}
        _PRICE_CACHE["agent"] = _load_price_rows(CATALOG) if ka else {}
        _PRICE_CACHE["key"] = key
    return _PRICE_CACHE["normal"], _PRICE_CACHE["agent"]


def attach_pricing_rows(d, agent):
    """给 /api/pricing 的每条模型补 pricing_rows：原价 official_price / 折扣 discount + discount_label / 折扣后价 final_price。
    agent=True 时用代理价目录（final_price = 代理价，折扣 = 代理折扣）；普通目录不暴露代理价。"""
    items = d.get("data") if isinstance(d, dict) else None
    if not isinstance(items, list):
        return d
    normal, agent_rows = _price_maps()
    src = agent_rows if agent else normal
    if not src:
        return d
    for it in items:
        if not isinstance(it, dict):
            continue
        nm = it.get("model_name")
        info = src.get(nm) if isinstance(nm, str) else None
        if not info:
            # 兼容：带后缀但目录里没有的（例如已下架的旧线路）按基础模型找
            if isinstance(nm, str) and "/" in nm:
                info = src.get(nm.split("/", 1)[0])
            if not info:
                continue
        it["pricing_unit"] = info.get("unit") or ""
        it["pricing_rows"] = info.get("pricing_rows") or []
        if info.get("detail_pricing_rows"):
            it["detail_pricing_rows"] = info["detail_pricing_rows"]
    return d


def pricing_view(d, agent):
    """d 是 /api/pricing 应答（原地改）：去掉带后缀的条目；agent=True 时原名条目换成代理价。"""
    items = d.get("data") if isinstance(d, dict) else None
    if not isinstance(items, list):
        return d
    agent_items = {}
    for it in items:
        n = it.get("model_name") if isinstance(it, dict) else None
        if isinstance(n, str) and n.endswith(SUFFIX):
            agent_items[n[:-len(SUFFIX)]] = it
    out = []
    for it in items:
        n = it.get("model_name") if isinstance(it, dict) else None
        if isinstance(n, str) and n.endswith(SUFFIX):
            continue
        if agent and n in agent_items:
            ag = agent_items[n]
            merged = {k: v for k, v in ag.items() if k not in _KEEP and k != "enable_groups"}
            merged.update({k: it[k] for k in _KEEP if k in it})
            merged["enable_groups"] = sorted(set(it.get("enable_groups") or []) | set(ag.get("enable_groups") or []))
            merged["agent_price"] = True
            it = merged
        out.append(it)
    d["data"] = out
    if not agent:
        for k in ("group_ratio", "usable_group"):
            if isinstance(d.get(k), dict):
                d[k].pop(GROUP, None)
    try:
        attach_pricing_rows(d, agent)
    except Exception as e:  # noqa: BLE001  补价格字段失败不影响价格页
        print("agentprice: pricing_rows 注入失败 %r" % e, flush=True)
    return d


def proxy_pricing(query_string, headers):
    code, raw = _forward("/api/pricing", query_string, headers)
    if raw is None:
        return 502, {"success": False, "message": "价格服务暂时不可用"}
    try:
        d = json.loads(raw or b"{}")
    except ValueError:
        return 502, {"success": False, "message": "价格服务返回异常"}
    if code == 200:
        try:
            pricing_view(d, is_agent(headers))
        except Exception as e:  # noqa: BLE001  改不了就原样返回（不至于价格页打不开）
            print("agentprice: 价格页处理失败 %r" % e, flush=True)
    return code, d


def proxy_user_models(query_string, headers):
    code, raw = _forward("/api/user/models", query_string, headers, 4 << 20)
    if raw is None:
        return 502, {"success": False, "message": "服务暂时不可用"}
    try:
        d = json.loads(raw or b"{}")
    except ValueError:
        return 502, {"success": False, "message": "服务返回异常"}
    if code == 200 and isinstance(d.get("data"), list):
        d["data"] = [m for m in d["data"] if not (isinstance(m, str) and m.endswith(SUFFIX))]
    return code, d


def catalog_agent(headers):
    me = A.current_user(headers)
    if not me:
        return 401, {"success": False, "message": "请先登录"}
    if (me.get("group") or "") != GROUP and int(me.get("role") or 0) < 10:
        return 403, {"success": False, "message": "不是代理账号"}
    try:
        with open(CATALOG, encoding="utf-8") as f:
            return 200, {"success": True, "data": json.load(f)}
    except (OSError, ValueError):
        return 503, {"success": False, "message": "代理价目录还没生成"}


def admin_agents():
    # other_tokens：分组不是 '' / 'agent' 的令牌。2026-12-16 起数据库触发器会把账号为 agent 的令牌分组统一置空
    # （所有 Key 一律代理价、不看令牌分组），正常情况下这里恒为 0（仅作异常巡检）
    rows = A.psql("SELECT u.id, u.username, coalesce(u.display_name,''), coalesce(u.email,''), u.quota, coalesce(u.used_quota,0), coalesce(u.request_count,0), "
                  "coalesce(u.created_at,0), u.status, (SELECT count(*) FROM tokens t WHERE t.user_id = u.id AND t.deleted_at IS NULL "
                  "AND coalesce(t.\"group\", '') NOT IN ('', 'agent')) FROM users u WHERE u.\"group\" = 'agent' AND u.deleted_at IS NULL ORDER BY u.id LIMIT 500", timeout=20)
    if rows is None:
        return None
    qpu = 500000.0
    return {"items": [{"id": int(r[0]), "username": r[1], "display_name": r[2], "email": r[3], "quota": round(float(r[4] or 0) / qpu, 4),
                       "used": round(float(r[5] or 0) / qpu, 4), "requests": int(float(r[6] or 0)), "created_at": int(float(r[7] or 0)),
                       "status": int(float(r[8] or 0)), "other_tokens": int(float(r[9] or 0))} for r in rows if len(r) >= 10]}


# ------------------------------------------------------------------ 令牌「模型限制」（2026-11-20 审查 H1）
# 代理的令牌开了模型限制时，宿主按请求里的模型名（闸门换过的「名字~agent」）核对限制列表，列表里没有就回 403。
# nginx 把 /api/token/、/api/token/<id> 转到这里：代理保存令牌时自动给限制列表补上对应的代理价名；
# 读令牌时把补上的代理价名去掉，控制台里看到的还是原名。闸门在限制里找不到代理价名时不换名（按普通价，不报 403）。
_NAMES = {"mtime": None, "set": set()}


def agent_model_set():
    """有代理价的模型名（不带后缀）：代理价目录里的模型名与「模型/线路」写法。"""
    try:
        st = os.stat(CATALOG)
    except OSError:
        return _NAMES["set"]
    if _NAMES["mtime"] != st.st_mtime:
        try:
            with open(CATALOG, encoding="utf-8") as f:
                cat = json.load(f)
            names = set()
            for m in cat.get("models") or []:
                names.add(m["name"])
                for r in m.get("routes") or []:
                    if r.get("slug"):
                        names.add("%s/%s" % (m["name"], r["slug"]))
            _NAMES.update(mtime=st.st_mtime, set=names)
        except (OSError, ValueError, KeyError):
            pass
    return _NAMES["set"]


def _strip_limits(v):
    if not isinstance(v, str) or SUFFIX not in v:
        return v
    return ",".join(x for x in v.split(",") if x.strip() and not x.strip().endswith(SUFFIX))


def add_agent_limits(d):
    """d 是令牌保存请求体（原地改）：开了模型限制时补上代理价名。返回是否改了。"""
    if not isinstance(d, dict) or not d.get("model_limits_enabled") or not d.get("model_limits"):
        return False
    names = agent_model_set()
    lims = [x.strip() for x in str(d["model_limits"]).split(",") if x.strip()]
    extra = [x + SUFFIX for x in lims if x in names and x + SUFFIX not in lims]
    if extra:
        d["model_limits"] = ",".join(lims + extra)
    return bool(extra)


def proxy_token(method, sub, query_string, headers, raw):
    """转给 new-api 的 /api/token/<sub>。返回 (状态码, 应答字节, Content-Type)。"""
    body = raw or None
    if method in ("POST", "PUT") and raw:
        try:
            d = json.loads(raw)
        except ValueError:
            d = None
        if isinstance(d, dict) and is_agent(headers):
            # 代理账号的所有 Key 一律代理价（2026-12-16）：保存令牌时把分组强制成空串（跟随用户分组 = agent），
            # 免得 UI 显示的分组和实际不一致（数据库触发器也会兜底纠正）
            changed = False
            if d.get("group"):
                d["group"] = ""
                changed = True
            if d.get("model_limits_enabled") and add_agent_limits(d):
                changed = True
            if changed:
                body = json.dumps(d, ensure_ascii=False).encode()
    h = {k: headers.get(k) for k in FWD + ("Content-Type",) if headers.get(k)}
    req = urllib.request.Request(A.NEWAPI_BASE + "/api/token/" + sub + ("?" + query_string if query_string else ""),
                                 data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            code, out, ctype = r.status, r.read(16 << 20), r.headers.get("Content-Type") or "application/json"
    except urllib.error.HTTPError as e:
        code, out, ctype = e.code, e.read(1 << 20), e.headers.get("Content-Type") or "application/json"
    except Exception:  # noqa: BLE001
        return 502, json.dumps({"success": False, "message": "令牌服务暂时不可用"}).encode(), "application/json"
    if code == 200 and SUFFIX.encode() in out and "json" in ctype:
        try:
            d = json.loads(out)
            data = d.get("data")
            items = data.get("items") if isinstance(data, dict) and isinstance(data.get("items"), list) else \
                data if isinstance(data, list) else [data] if isinstance(data, dict) else []
            for it in items:
                if isinstance(it, dict) and "model_limits" in it:
                    it["model_limits"] = _strip_limits(it["model_limits"])
            out = json.dumps(d, ensure_ascii=False).encode()
        except (ValueError, AttributeError):
            pass
    return code, out, ctype
