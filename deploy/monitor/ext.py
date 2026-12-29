"""monitor 扩展接口（2026-11-14）：算力页、模型排行榜、供应商入驻、管理员统计/导出、配置快照、首页热门、分销报价。

挂在 monitor 的 /public/ 下（nginx 只转发这个前缀）。三类权限：
  · 公开：/public/compute、/public/compute/lead（POST，按 IP 限流）、/public/rankings2、/public/site-ext
  · 登录用户：/public/supplier/*、/public/user/statement、/public/quotes（身份取 new-api /api/user/self 的应答，不信请求头）
  · 管理员（role ≥ 10）：/public/admin/*
自有数据（咨询线索、入驻申请、快照、报价模板、后台设置）存 SQLite（$MONITOR_DATA/monitor.db）；
业务统计走 staff_ro 只读账号（app.psql）。SQL 里拼接的只有整数和白名单字符，所有字符串参数先过正则。
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sqlite3
import threading
import time

A = None   # app 模块（psql / notify / is_admin / current_user / _cached），init() 时注入
DATA = os.environ.get("MONITOR_DATA", "/data")
DIST = os.environ.get("DIST_DIR", "/srv/dist")
QPU = float(os.environ.get("QUOTA_PER_UNIT", "500000"))
TZ = 8 * 3600                      # 统计按北京时间分桶
_DB_OK = False
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL, updated_at INTEGER, updated_by TEXT);
CREATE TABLE IF NOT EXISTS leads (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at INTEGER, name TEXT, phone TEXT, company TEXT,
  kind TEXT, message TEXT, ip TEXT, status TEXT DEFAULT 'new', note TEXT DEFAULT '', handled_by TEXT DEFAULT '', handled_at INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS leads_ip ON leads(ip, created_at);
CREATE TABLE IF NOT EXISTS supplier_apps (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at INTEGER, user_id INTEGER, username TEXT,
  company TEXT, contact TEXT, phone TEXT, email TEXT, service_types TEXT, models TEXT, api_base TEXT, pricing_mode TEXT,
  capacity TEXT, note TEXT, status TEXT DEFAULT 'pending', review_note TEXT DEFAULT '', reviewed_by TEXT DEFAULT '', reviewed_at INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at INTEGER, created_by TEXT, note TEXT,
  size INTEGER, summary TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS dist_apps (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at INTEGER, user_id INTEGER, username TEXT, kind TEXT,
  name TEXT, credit_code TEXT, contact TEXT, phone TEXT, channels TEXT, note TEXT, license TEXT DEFAULT '', status TEXT DEFAULT 'pending',
  review_note TEXT DEFAULT '', reviewed_by TEXT DEFAULT '', reviewed_at INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS price_changes (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, model TEXT, vendor TEXT, item TEXT, unit TEXT, old REAL, new REAL);
CREATE INDEX IF NOT EXISTS price_changes_at ON price_changes(at);
CREATE TABLE IF NOT EXISTS quotes (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, discount REAL,
  overrides TEXT, note TEXT, created_at INTEGER, updated_at INTEGER);
"""


def init(app):
    global A, _DB_OK
    A = app
    try:
        os.makedirs(DATA, exist_ok=True)
        with _conn() as c:
            c.executescript(SCHEMA)
        _DB_OK = True
    except Exception as e:  # noqa: BLE001
        print("ext: 数据库不可用（%s），只读接口照常" % e, flush=True)
    if _DB_OK:
        threading.Thread(target=_watch, daemon=True).start()


def _watch():
    """后台：① 记录模型价格变动（数据看板「价格动态」）；② 算力报价超过 30 小时没同步成功就告警。"""
    time.sleep(20)
    while True:
        try:
            record_price_changes()
        except Exception as e:  # noqa: BLE001
            print("ext: 价格动态记录失败 %r" % e, flush=True)
        try:
            raw = json.load(open(os.path.join(DIST, "compute.json"), encoding="utf-8"))
            if time.time() - float(raw.get("synced_at") or 0) > 30 * 3600:
                A.notify("算力报价同步异常", "dist/compute.json 已超过 30 小时没有成功同步，请看服务器 /var/log/relay-compute-sync.log", key="compute-stale")
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1800)


def record_price_changes():
    """对比 catalog.json 里每个模型首条线路（自动路由价）的各价格项，变了就记一条。第一次只建基线。"""
    cur = {}
    for m in _catalog().get("models") or []:
        r = (m.get("routes") or [None])[0]
        if not r:
            continue
        for p in r.get("prices") or []:
            if len(p) >= 2 and isinstance(p[1], (int, float)):
                cur["%s\t%s" % (m.get("name"), p[0])] = [float(p[1]), m.get("vendor") or "", r.get("unit") or ""]
    if not cur:
        return
    last = kv_get("price_last")
    if last:
        now = int(time.time())
        for k, v in cur.items():
            o = last.get(k)
            if o is not None and abs(float(o[0]) - v[0]) > 1e-9:
                name, item = k.split("\t", 1)
                _exec("INSERT INTO price_changes (at, model, vendor, item, unit, old, new) VALUES (?,?,?,?,?,?,?)", (now, name, v[1], item, v[2], float(o[0]), v[0]))
    kv_set("price_last", cur, "watch")


def _conn():
    c = sqlite3.connect(os.path.join(DATA, "monitor.db"), timeout=10)
    c.row_factory = sqlite3.Row
    return c


def _rows(sql, args=()):
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def _exec(sql, args=()):
    with _lock, _conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


def kv_get(k, default=None):
    if not _DB_OK:
        return default
    r = _rows("SELECT v FROM kv WHERE k = ?", (k,))
    try:
        return json.loads(r[0]["v"]) if r else default
    except Exception:  # noqa: BLE001
        return default


def kv_set(k, v, by=""):
    _exec("INSERT INTO kv (k, v, updated_at, updated_by) VALUES (?, ?, ?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v, "
          "updated_at = excluded.updated_at, updated_by = excluded.updated_by", (k, json.dumps(v, ensure_ascii=False), int(time.time()), by))


def _s(v, n):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(v if v is not None else "")).strip()[:n]


def _num(v, lo, hi, default):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, x))


def _yuan(q):
    return round(float(q or 0) / QPU, 4)


def _catalog():
    def run():
        try:
            return json.load(open(os.path.join(DIST, "catalog.json"), encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None
    return A._cached("ext:catalog", 120, run) or {"models": []}


def _model_meta():
    out = {}
    for m in _catalog().get("models") or []:
        out[m.get("name")] = {"vendor": m.get("vendor") or "", "vendor_en": m.get("vendor_en") or "",
                              "vendor_icon": m.get("vendor_icon") or "", "category": m.get("category") or "text"}
    return out


# ------------------------------------------------------------------ 算力页
COMPUTE_DEFAULT = {"enabled": True, "markup": 1.0, "advisor": "", "phone": "", "wechat_qr": "", "wechat_caption": ""}


def _round_to(v, step):
    return int(max(step, round(v / step) * step))


def compute_public():
    try:
        raw = json.load(open(os.path.join(DIST, "compute.json"), encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    s = dict(COMPUTE_DEFAULT, **(kv_get("compute", {}) or {}))
    m = _num(s.get("markup"), 0.5, 5, 1.0)
    rental = [dict(r, price=_round_to(r["price"] * m, 100)) for r in raw.get("rental") or []]
    device = [dict(r, price=_round_to(r["price"] * m, 1000)) for r in raw.get("device") or []]
    contact = {k: s.get(k) for k in ("advisor", "phone", "wechat_qr", "wechat_caption") if s.get(k)}
    return {"date": raw.get("date"), "synced_at": raw.get("synced_at"), "rental": rental, "device": device,
            "contact": contact, "enabled": bool(s.get("enabled", True))}


def lead_create(body, ip):
    if not _DB_OK:
        return 503, {"success": False, "message": "暂时无法提交，请直接电话联系"}
    if body.get("website"):                          # 蜜罐字段：机器人填了就假装成功
        return 200, {"success": True}
    name, phone = _s(body.get("name"), 40), _s(body.get("phone"), 30)
    if not name or not re.fullmatch(r"[+\d][\d\s\-()]{5,24}", phone):
        return 400, {"success": False, "message": "请填写称呼和正确的联系电话"}
    now = int(time.time())
    n1 = _rows("SELECT count(*) n FROM leads WHERE ip = ? AND created_at > ?", (ip, now - 3600))[0]["n"]
    n24 = _rows("SELECT count(*) n FROM leads WHERE ip = ? AND created_at > ?", (ip, now - 86400))[0]["n"]
    nall = _rows("SELECT count(*) n FROM leads WHERE created_at > ?", (now - 86400,))[0]["n"]
    if n1 >= 5 or n24 >= 20 or nall >= 1000:
        return 429, {"success": False, "message": "提交太频繁，请稍后再试或直接电话联系"}
    kind = body.get("kind") if body.get("kind") in ("rental", "device", "plan") else "plan"
    lid = _exec("INSERT INTO leads (created_at, name, phone, company, kind, message, ip) VALUES (?,?,?,?,?,?,?)",
                (now, name, phone, _s(body.get("company"), 80), kind, _s(body.get("message"), 1000), _s(ip, 64)))
    try:
        A.notify("新的算力咨询 #%d" % lid, "%s %s %s\n%s" % (name, phone, _s(body.get("company"), 80), _s(body.get("message"), 200)), key="lead-%d" % lid)
    except Exception:  # noqa: BLE001
        pass
    return 200, {"success": True}


# ------------------------------------------------------------------ 模型排行榜（tokease 同款数据结构，按本站真实用量）
PERIODS = {"today": (86400, 3600), "week": (7 * 86400, 86400), "month": (30 * 86400, 86400), "year": (365 * 86400, 7 * 86400)}


def rankings2(period, category):
    period = period if period in PERIODS else "week"
    category = category if category in ("all", "text", "image", "video", "audio") else "all"

    def run():
        span, bucket = PERIODS[period]
        now = int(time.time())
        rows = A.psql("SELECT regexp_replace(split_part(model_name, '/', 1), '~agent$', ''), floor((created_at + %d)::numeric / %d)::bigint, "
                      "coalesce(sum(prompt_tokens + completion_tokens), 0), count(*) FROM logs "
                      "WHERE type = 2 AND created_at >= %d AND model_name <> '' GROUP BY 1, 2"
                      % (TZ, bucket, now - 2 * span), timeout=40)
        if rows is None:
            return None
        meta = _model_meta()
        cur, prev, hist = {}, {}, {}
        for name, b, tok, calls in rows:
            mm = meta.get(name)
            if not mm or (category != "all" and mm["category"] != category):
                continue
            tok = int(float(tok or 0)) or int(calls or 0)     # 按次计费的模型 tokens 为 0，用调用次数兜底，避免永远上不了榜
            ts = int(b) * bucket - TZ
            if ts + bucket > now - span:
                cur[name] = cur.get(name, 0) + tok
                hist.setdefault(ts, {})[name] = hist.get(ts, {}).get(name, 0) + tok
            else:
                prev[name] = prev.get(name, 0) + tok

        def ranked(d):
            return {n: i + 1 for i, (n, _) in enumerate(sorted(d.items(), key=lambda x: -x[1]))}
        rc, rp = ranked(cur), ranked(prev)
        total = float(sum(cur.values())) or 1.0

        def item(n):
            mm = meta[n]
            p = prev.get(n, 0)
            return {"model_name": n, "vendor": mm["vendor"], "vendor_name_en": mm["vendor_en"], "vendor_icon": mm["vendor_icon"],
                    "category": mm["category"], "total_tokens": cur.get(n, 0), "share": round(cur.get(n, 0) * 100 / total, 4),
                    "growth_pct": round((cur.get(n, 0) - p) * 100.0 / p, 2) if p else None}
        models = []
        for n, r in sorted(rc.items(), key=lambda x: x[1]):
            it = item(n)
            it.update(rank=r, previous_rank=rp.get(n))
            models.append(it)
        vend = {}
        for m in models:
            v = vend.setdefault(m["vendor"], {"vendor": m["vendor"], "vendor_name_en": m["vendor_name_en"], "vendor_icon": m["vendor_icon"],
                                              "total_tokens": 0, "models_count": 0, "top_model": m["model_name"], "top_model_category": m["category"], "prev": 0})
            v["total_tokens"] += m["total_tokens"]
            v["models_count"] += 1
        for n, p in prev.items():
            if meta[n]["vendor"] in vend:
                vend[meta[n]["vendor"]]["prev"] += p
        vendors = sorted(vend.values(), key=lambda v: -v["total_tokens"])
        for i, v in enumerate(vendors):
            p = v.pop("prev")
            v.update(rank=i + 1, share=round(v["total_tokens"] * 100 / total, 4), growth_pct=round((v["total_tokens"] - p) * 100.0 / p, 2) if p else None)
        moved = [dict(m, rank_delta=m["previous_rank"] - m["rank"], current_rank=m["rank"]) for m in models if m["previous_rank"]]
        movers = sorted([m for m in moved if m["rank_delta"] > 0], key=lambda m: (-m["rank_delta"], m["rank"]))[:6]
        droppers = sorted([m for m in moved if m["rank_delta"] < 0], key=lambda m: (m["rank_delta"], m["rank"]))[:6]
        # 趋势：前 10 个模型 + 其他；供应商份额：前 5 家 + 其他
        top_m = [m["model_name"] for m in models[:10]]
        top_v = [v["vendor"] for v in vendors[:5]]
        mh, vh = [], []
        for ts in sorted(hist):
            iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
            other_m, by_v = 0, {}
            for n, tok in hist[ts].items():
                if n in top_m:
                    mh.append({"ts": iso, "model": n, "vendor": meta[n]["vendor"], "tokens": tok})
                else:
                    other_m += tok
                vk = meta[n]["vendor"] if meta[n]["vendor"] in top_v else "Others"
                by_v[vk] = by_v.get(vk, 0) + tok
            if other_m:
                mh.append({"ts": iso, "model": "Others", "vendor": "", "tokens": other_m})
            tot = float(sum(by_v.values())) or 1.0
            for vk, tok in by_v.items():
                vh.append({"ts": iso, "vendor": vk, "tokens": tok, "share": round(tok * 100 / tot, 4)})
        return {"period": period, "category": category, "generated_at": now, "bucket_seconds": bucket,
                "models": models, "vendors": vendors, "top_movers": movers, "top_droppers": droppers,
                "models_history": {"points": mh, "models": [{"name": n} for n in top_m] + ([{"name": "Others"}] if any(p["model"] == "Others" for p in mh) else []), "buckets": len(hist)},
                "vendor_share_history": {"points": vh, "vendors": [{"name": v} for v in top_v] + ([{"name": "Others"}] if any(p["vendor"] == "Others" for p in vh) else []), "buckets": len(hist)}}
    with _rk_lock:                                   # 公开接口：缓存失效时并发请求只算一次
        return A._cached("rk2:%s:%s" % (period, category), 120, run)


_rk_lock = threading.Lock()


def site_ext():
    s = dict(COMPUTE_DEFAULT, **(kv_get("compute", {}) or {}))
    hot = kv_get("hot_models", {}) or {}
    return {"compute_enabled": bool(s.get("enabled", True)), "hot_models": hot.get("models") or [], "hot_mode": hot.get("mode") or "",
            "supplier_apply": bool((kv_get("supplier", {}) or {}).get("enabled", True))}


# ------------------------------------------------------------------ 供应商入驻（提供算力）
SERVICE_TYPES = {"llm": "大语言模型", "vision": "视觉模型", "multimodal": "多模态模型", "image": "图片", "video": "视频", "audio": "音频", "tool": "AI工具API", "gpu": "GPU 算力", "other": "其他"}
PRICING_MODES = {"token": "按Token计费", "times": "按次计费", "monthly": "包月", "custom": "定制化报价"}


def supplier_apply(me, body):
    if not _DB_OK:
        return 503, {"success": False, "message": "暂时无法提交"}
    if not body.get("agree"):
        return 400, {"success": False, "message": "请勾选信息真实性承诺"}
    company, contact, phone = _s(body.get("company"), 80), _s(body.get("contact"), 40), _s(body.get("phone"), 30)
    types = [t for t in (body.get("service_types") or []) if t in SERVICE_TYPES][:9]
    if not company or not contact or not re.fullmatch(r"[+\d][\d\s\-()]{5,24}", phone) or not types:
        return 400, {"success": False, "message": "请填写公司名称、联系人、正确的电话，并至少选择一项服务类型"}
    api_base = _s(body.get("api_base"), 200)
    if api_base and not re.fullmatch(r"https?://[^\s<>\"']{3,200}", api_base):
        return 400, {"success": False, "message": "API 地址需以 http:// 或 https:// 开头"}
    pending = _rows("SELECT count(*) n FROM supplier_apps WHERE user_id = ? AND status = 'pending'", (int(me["id"]),))[0]["n"]
    today = _rows("SELECT count(*) n FROM supplier_apps WHERE user_id = ? AND created_at > ?", (int(me["id"]), int(time.time()) - 86400))[0]["n"]
    if pending >= 3 or today >= 5:
        return 429, {"success": False, "message": "提交太频繁：最多 3 份在审核中、每天 5 份"}
    aid = _exec("INSERT INTO supplier_apps (created_at, user_id, username, company, contact, phone, email, service_types, models, api_base, "
                "pricing_mode, capacity, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (int(time.time()), int(me["id"]), _s(me.get("username"), 64), company, contact, phone, _s(body.get("email"), 80),
                 ",".join(types), _s(body.get("models"), 800), api_base, body.get("pricing_mode") if body.get("pricing_mode") in PRICING_MODES else "custom",
                 _s(body.get("capacity"), 300), _s(body.get("note"), 1000)))
    try:
        A.notify("新的供应商入驻申请 #%d" % aid, "%s / %s %s" % (company, contact, phone), key="sup-%d" % aid)
    except Exception:  # noqa: BLE001
        pass
    return 200, {"success": True, "data": {"id": aid}}


# ------------------------------------------------------------------ 代理申请（个人 / 企业，企业需营业执照图片）
def distributor_apply(me, body):
    if not _DB_OK:
        return 503, {"success": False, "message": "暂时无法提交"}
    kind = "company" if body.get("kind") == "company" else "personal"
    name, contact, phone = _s(body.get("name"), 80), _s(body.get("contact"), 40), _s(body.get("phone"), 30)
    code = _s(body.get("credit_code"), 18).upper()
    lic = body.get("license") or ""
    if not name or not contact or not re.fullmatch(r"[+\d][\d\s\-()]{5,24}", phone):
        return 400, {"success": False, "message": "请填写名称、联系人和正确的联系电话"}
    if kind == "company":
        if not re.fullmatch(r"[0-9A-HJ-NPQRTUWXY]{18}", code):
            return 400, {"success": False, "message": "统一社会信用代码应为 18 位"}
        if not re.fullmatch(r"data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]{100,3000000}", lic):
            return 400, {"success": False, "message": "请上传营业执照图片（PNG/JPG/WebP，2MB 以内）"}
    else:
        code, lic = "", ""
    if not body.get("agree"):
        return 400, {"success": False, "message": "请勾选信息真实性承诺"}
    uid = int(me["id"])
    if _rows("SELECT count(*) n FROM dist_apps WHERE user_id = ? AND status = 'pending'", (uid,))[0]["n"]:
        return 429, {"success": False, "message": "已有申请在审核中，请等待处理"}
    if _rows("SELECT count(*) n FROM dist_apps WHERE user_id = ? AND created_at > ?", (uid, int(time.time()) - 86400))[0]["n"] >= 3:
        return 429, {"success": False, "message": "今天提交次数太多，请明天再试"}
    aid = _exec("INSERT INTO dist_apps (created_at, user_id, username, kind, name, credit_code, contact, phone, channels, note, license) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (int(time.time()), uid, _s(me.get("username"), 64), kind, name, code, contact, phone, _s(body.get("channels"), 500), _s(body.get("note"), 1000), lic))
    try:
        A.notify("新的代理申请 #%d" % aid, "%s（%s）%s %s" % (name, "企业" if kind == "company" else "个人", contact, phone), key="dist-%d" % aid)
    except Exception:  # noqa: BLE001
        pass
    return 200, {"success": True, "data": {"id": aid}}


def aff_topups(me, month):
    """代理「收益明细」：本人邀请的客户在某月的每笔到账充值（只给本人看）。"""
    month, a, b = _month_range(month)
    rows = A.psql("SELECT t.trade_no, u.username, coalesce(t.money,0), coalesce(t.payment_method,''), coalesce(t.complete_time, t.create_time) FROM top_ups t "
                  "JOIN users u ON u.id = t.user_id WHERE u.inviter_id = %d AND t.status = 'success' AND coalesce(t.complete_time, t.create_time) >= %d "
                  "AND coalesce(t.complete_time, t.create_time) < %d ORDER BY 5 DESC LIMIT 2000" % (int(me["id"]), a, b), timeout=30)
    if rows is None:
        return None
    items = [{"trade_no": r[0], "customer": r[1], "money": round(_f(r[2]), 2), "method": r[3], "time": int(_f(r[4]))} for r in _ints(rows, 5)]
    return {"month": month, "items": items, "total": round(sum(i["money"] for i in items), 2),
            "aff_quota": _yuan(me.get("aff_quota")), "aff_history": _yuan(me.get("aff_history_quota") or me.get("aff_history")), "aff_count": me.get("aff_count")}


# ------------------------------------------------------------------ 统计（staff_ro 只读）
def _ints(rows, n):
    out = []
    for r in rows or []:
        if len(r) >= n:
            out.append(r)
    return out


def _f(x):
    try:
        return float(x or 0)
    except ValueError:
        return 0.0


CACHE_SQL = "CASE WHEN other ~ '\"cache_tokens\":\\s*[0-9]' THEN substring(other from '\"cache_tokens\":\\s*([0-9]+)')::bigint ELSE 0 END"


def token_usage(days, group):
    days = days if days in (1, 7, 30, 90) else 7
    group = group if group in ("model", "channel", "user") else "model"
    key = {"model": "regexp_replace(split_part(model_name, '/', 1), '~agent$', '')", "channel": "channel_id::text", "user": "user_id::text"}[group]

    def run():
        since = int(time.time()) - days * 86400
        rows = A.psql("SELECT %s, max(%s), count(*), coalesce(sum(prompt_tokens),0), coalesce(sum(completion_tokens),0), coalesce(sum(quota),0), "
                      "coalesce(sum(%s),0), coalesce(avg(use_time),0) FROM logs WHERE type = 2 AND created_at >= %d GROUP BY 1 ORDER BY 6 DESC LIMIT 300"
                      % (key, {"model": "''", "channel": "channel_name", "user": "username"}[group], CACHE_SQL, since), timeout=40)
        tot = A.psql("SELECT count(*) FILTER (WHERE type = 2), count(*) FILTER (WHERE type = 5), coalesce(sum(prompt_tokens) FILTER (WHERE type = 2),0), "
                     "coalesce(sum(completion_tokens) FILTER (WHERE type = 2),0), coalesce(sum(quota) FILTER (WHERE type = 2),0), "
                     "coalesce(sum(%s) FILTER (WHERE type = 2),0) FROM logs WHERE type IN (2,5) AND created_at >= %d" % (CACHE_SQL, since), timeout=40)
        peak = A.psql("SELECT coalesce(max(c),0), coalesce(max(t),0) FROM (SELECT created_at / 60, count(*) c, sum(prompt_tokens + completion_tokens) t "
                      "FROM logs WHERE type = 2 AND created_at >= %d GROUP BY 1) s" % since, timeout=40)
        daily = A.psql("SELECT (created_at + %d) / 86400, count(*), coalesce(sum(prompt_tokens + completion_tokens),0), coalesce(sum(quota),0), coalesce(sum(%s),0) "
                       "FROM logs WHERE type = 2 AND created_at >= %d GROUP BY 1 ORDER BY 1" % (TZ, CACHE_SQL, since), timeout=40)
        if rows is None or tot is None:
            return None
        items = []
        for r in _ints(rows, 8):
            pt, ct, cache = int(_f(r[3])), int(_f(r[4])), int(_f(r[6]))
            items.append({"key": r[0], "label": r[1] or r[0], "calls": int(_f(r[2])), "prompt_tokens": pt, "completion_tokens": ct,
                          "cache_tokens": cache, "cache_rate": round(cache * 100.0 / pt, 2) if pt else 0, "cost": _yuan(r[5]), "avg_seconds": round(_f(r[7]), 2)})
        t = tot[0] if tot else ["0"] * 6
        pt = int(_f(t[2]))
        return {"days": days, "group": group, "generated_at": int(time.time()), "items": items,
                "total": {"calls": int(_f(t[0])), "errors": int(_f(t[1])), "prompt_tokens": pt, "completion_tokens": int(_f(t[3])), "cost": _yuan(t[4]),
                          "cache_tokens": int(_f(t[5])), "cache_rate": round(_f(t[5]) * 100 / pt, 2) if pt else 0,
                          "peak_rpm": int(_f(peak[0][0])) if peak else 0, "peak_tpm": int(_f(peak[0][1])) if peak else 0},
                "daily": [{"day": time.strftime("%Y-%m-%d", time.gmtime(int(_f(r[0])) * 86400)), "calls": int(_f(r[1])), "tokens": int(_f(r[2])),
                           "cost": _yuan(r[3]), "cache_tokens": int(_f(r[4]))} for r in _ints(daily, 5)]}
    return A._cached("tu:%d:%s" % (days, group), 60, run)


def channel_quality(hours):
    hours = hours if hours in (6, 24, 72, 168) else 24

    def run():
        since = int(time.time()) - hours * 3600
        chans = A.psql("SELECT id, name, status, type, priority, coalesce(weight,0), models FROM channels ORDER BY id", timeout=20)
        stats = A.psql("SELECT channel_id, count(*) FILTER (WHERE type = 2), count(*) FILTER (WHERE type = 5), coalesce(avg(use_time) FILTER (WHERE type = 2),0), "
                       "coalesce(percentile_cont(0.95) WITHIN GROUP (ORDER BY use_time) FILTER (WHERE type = 2),0), max(created_at) "
                       "FROM logs WHERE type IN (2,5) AND created_at >= %d AND channel_id IS NOT NULL GROUP BY 1" % since, timeout=40)
        heat = A.psql("SELECT channel_id, (created_at + %d) / 3600, count(*) FILTER (WHERE type = 2), count(*) FILTER (WHERE type = 5) "
                      "FROM logs WHERE type IN (2,5) AND created_at >= %d AND channel_id IS NOT NULL GROUP BY 1, 2" % (TZ, since), timeout=40)
        bymodel = A.psql("SELECT regexp_replace(split_part(model_name, '/', 1), '~agent$', ''), channel_id, count(*) FILTER (WHERE type = 2), count(*) FILTER (WHERE type = 5), "
                         "coalesce(avg(use_time) FILTER (WHERE type = 2),0), coalesce(sum(quota) FILTER (WHERE type = 2),0) FROM logs "
                         "WHERE type IN (2,5) AND created_at >= %d AND channel_id IS NOT NULL AND model_name <> '' GROUP BY 1, 2" % since, timeout=40)
        if chans is None or stats is None:
            return None
        st = {r[0]: r for r in _ints(stats, 6)}
        out = []
        for r in _ints(chans, 7):
            s = st.get(r[0])
            ok, bad = (int(_f(s[1])), int(_f(s[2]))) if s else (0, 0)
            out.append({"id": int(r[0]), "name": r[1], "status": int(_f(r[2])), "type": int(_f(r[3])), "priority": int(_f(r[4])), "weight": int(_f(r[5])),
                        "models": len([m for m in (r[6] or "").split(",") if m]), "ok": ok, "fail": bad,
                        "success_rate": round(ok * 100.0 / (ok + bad), 2) if ok + bad else None,
                        "avg_seconds": round(_f(s[3]), 2) if s else 0, "p95_seconds": round(_f(s[4]), 2) if s else 0, "last_at": int(_f(s[5])) if s else 0})
        cells = [{"id": int(r[0]), "h": int(_f(r[1])) * 3600 - TZ, "ok": int(_f(r[2])), "fail": int(_f(r[3]))} for r in _ints(heat, 4) if r[0].isdigit()]
        bm = {}
        for r in _ints(bymodel, 6):
            if r[1].isdigit():
                bm.setdefault(r[0], []).append({"id": int(r[1]), "ok": int(_f(r[2])), "fail": int(_f(r[3])), "avg_seconds": round(_f(r[4]), 2), "cost": _yuan(r[5])})
        return {"hours": hours, "generated_at": int(time.time()), "channels": out, "heatmap": cells, "by_model": bm}
    return A._cached("cq:%d" % hours, 60, run)


def admin_tokens(q, page):
    q = re.sub(r"[^\w@.\-一-鿿]", "", q or "")[:40]
    page = max(1, min(int(page or 1), 500))
    where = "t.deleted_at IS NULL"
    if q:
        like = q.replace("\\", "").replace("%", "").replace("_", "\\_")
        where += " AND (u.username ILIKE '%%%s%%' OR t.name ILIKE '%%%s%%' OR t.user_id::text = '%s')" % (like, like, q if q.isdigit() else "-1")
    rows = A.psql("SELECT t.id, t.user_id, coalesce(u.username,''), t.name, left(t.key, 4) || '…' || right(t.key, 4), t.status, t.remain_quota, t.used_quota, "
                  "t.unlimited_quota, t.created_time, t.accessed_time, t.expired_time, coalesce(t.\"group\",''), t.model_limits_enabled, "
                  "count(*) OVER () FROM tokens t LEFT JOIN users u ON u.id = t.user_id WHERE %s ORDER BY t.id DESC LIMIT 50 OFFSET %d" % (where, (page - 1) * 50), timeout=30)
    if rows is None:
        return None
    items = [{"id": int(r[0]), "user_id": int(_f(r[1])), "username": r[2], "name": r[3], "key": "sk-" + r[4] if not r[4].startswith("sk") else r[4],
              "status": int(_f(r[5])), "remain": _yuan(r[6]), "used": _yuan(r[7]), "unlimited": r[8] == "t", "created_time": int(_f(r[9])),
              "accessed_time": int(_f(r[10])), "expired_time": int(_f(r[11])), "group": r[12], "model_limits": r[13] == "t"} for r in _ints(rows, 15)]
    return {"page": page, "total": int(_f(rows[0][14])) if rows else 0, "items": items}


def distributors():
    rows = A.psql("SELECT u.id, u.username, coalesce(u.display_name,''), coalesce(u.aff_code,''), coalesce(u.aff_count,0), coalesce(u.aff_quota,0), coalesce(u.aff_history,0), "
                  "(SELECT count(*) FROM users c WHERE c.inviter_id = u.id AND c.deleted_at IS NULL), "
                  "(SELECT coalesce(sum(t.money),0) FROM top_ups t JOIN users c ON c.id = t.user_id WHERE c.inviter_id = u.id AND t.status = 'success'), "
                  "(SELECT coalesce(sum(c.used_quota),0) FROM users c WHERE c.inviter_id = u.id), u.created_at, u.role, u.status "
                  "FROM users u WHERE u.deleted_at IS NULL AND (coalesce(u.aff_count,0) > 0 OR EXISTS (SELECT 1 FROM users c WHERE c.inviter_id = u.id)) "
                  "ORDER BY 9 DESC, 8 DESC LIMIT 500", timeout=30)
    if rows is None:
        return None
    return {"items": [{"id": int(r[0]), "username": r[1], "display_name": r[2], "aff_code": r[3], "aff_count": int(_f(r[4])), "aff_quota": _yuan(r[5]),
                       "aff_history": _yuan(r[6]), "customers": int(_f(r[7])), "customer_topup": round(_f(r[8]), 2), "customer_used": _yuan(r[9]),
                       "created_at": int(_f(r[10])), "role": int(_f(r[11])), "status": int(_f(r[12]))} for r in _ints(rows, 13)]}


def _month_range(month):
    m = re.fullmatch(r"(\d{4})-(\d{2})", month or "")
    if not m or not 1 <= int(m.group(2)) <= 12:
        t = time.gmtime(time.time() + TZ)
        y, mo = t.tm_year, t.tm_mon
    else:
        y, mo = int(m.group(1)), int(m.group(2))
    import calendar
    a = calendar.timegm((y, mo, 1, 0, 0, 0)) - TZ
    b = calendar.timegm((y + (mo == 12), mo % 12 + 1, 1, 0, 0, 0)) - TZ
    return "%04d-%02d" % (y, mo), a, b


def _manual_amount(other):
    """从 logs.other 解析管理员手动加余额的额度（单位与 quota 相同，500000 = 1 元）。
    只认 user.quota_add 的「加」（mode=add、额度 > 0）；不是有效加额记录返回 0。"""
    try:
        op = (json.loads(other or "{}") or {}).get("op") or {}
    except (TypeError, ValueError):
        return 0
    if not isinstance(op, dict) or op.get("action") != "user.quota_add":
        return 0
    p = op.get("params") if isinstance(op.get("params"), dict) else {}
    if str(p.get("mode") or "add") != "add":
        return 0
    try:
        q = int(p.get("quota") or 0)
    except (TypeError, ValueError):
        return 0
    return q if q > 0 else 0


def _manual_topups(uid, a=None, b=None):
    """管理员手动给用户加余额的记录（公户付款后人工加额；new-api 记为 logs：type=1、other.op.action=user.quota_add）。
    算作用户充值，带合成单号「人工充值-<日志 id>」；a/b 为 None 表示全部时间。"""
    cond = ""
    if a is not None and b is not None:
        cond = " AND created_at >= %d AND created_at < %d" % (int(a), int(b))
    rows = A.psql("SELECT id, created_at, other FROM logs WHERE user_id = %d AND type = 1 AND other LIKE '%%user.quota_add%%'%s "
                  "ORDER BY created_at, id" % (int(uid), cond), timeout=30)
    if rows is None:
        return None
    out = []
    for r in _ints(rows, 3):
        q = _manual_amount(r[2])
        if q:
            out.append({"trade_no": "人工充值-%s" % r[0], "money": round(q / QPU, 2), "method": "人工充值", "time": int(_f(r[1]))})
    return out


def settlement(month):
    month, a, b = _month_range(month)
    rows = A.psql("SELECT u.id, u.username, coalesce(u.display_name,''), coalesce(l.calls,0), coalesce(l.pt,0), coalesce(l.ct,0), coalesce(l.q,0), "
                  "coalesce(t.money,0), coalesce(t.n,0), u.quota FROM users u "
                  "LEFT JOIN (SELECT user_id, count(*) calls, sum(prompt_tokens) pt, sum(completion_tokens) ct, sum(quota) q FROM logs "
                  "  WHERE type = 2 AND created_at >= %d AND created_at < %d GROUP BY 1) l ON l.user_id = u.id "
                  "LEFT JOIN (SELECT user_id, sum(money) money, count(*) n FROM top_ups WHERE status = 'success' AND coalesce(complete_time, create_time) >= %d "
                  "  AND coalesce(complete_time, create_time) < %d GROUP BY 1) t ON t.user_id = u.id "
                  "WHERE u.deleted_at IS NULL AND (l.calls IS NOT NULL OR t.n IS NOT NULL OR EXISTS ("
                  "  SELECT 1 FROM logs lm WHERE lm.user_id = u.id AND lm.type = 1 AND lm.other LIKE '%%user.quota_add%%' "
                  "  AND lm.created_at >= %d AND lm.created_at < %d)) ORDER BY 7 DESC" % (a, b, a, b, a, b), timeout=40)
    manual_rows = A.psql("SELECT user_id, other FROM logs WHERE type = 1 AND other LIKE '%%user.quota_add%%' "
                         "AND created_at >= %d AND created_at < %d" % (a, b), timeout=40)
    if rows is None or manual_rows is None:
        return None
    manual = {}
    for r in _ints(manual_rows or [], 2):
        q = _manual_amount(r[1])
        if not q:
            continue
        try:
            uid = int(r[0])
        except (TypeError, ValueError):
            continue
        m = manual.setdefault(uid, [0.0, 0])
        m[0] += q / QPU
        m[1] += 1
    items = []
    for r in _ints(rows, 10):
        uid = int(r[0])
        topup, n = _f(r[7]), int(_f(r[8]))
        if uid in manual:
            topup += manual[uid][0]
            n += manual[uid][1]
        items.append({"user_id": uid, "username": r[1], "display_name": r[2], "calls": int(_f(r[3])), "prompt_tokens": int(_f(r[4])),
                      "completion_tokens": int(_f(r[5])), "cost": _yuan(r[6]), "topup": round(topup, 2), "topups": n, "balance": _yuan(r[9])})
    items.sort(key=lambda x: x["cost"], reverse=True)
    return {"month": month, "items": items, "total": {k: round(sum(i[k] for i in items), 4) for k in ("calls", "prompt_tokens", "completion_tokens", "cost", "topup", "topups")}}


def _statement_range(month):
    """账单导出时间范围：month=all 表示全部时间（a/b 为 None）；否则按北京时间自然月。"""
    if (month or "").strip().lower() == "all":
        return "all", None, None
    return _month_range(month)


def _log_discount_rows(uid, a, b):
    """账单导出用：本人时间范围内全部消费日志（type=2）逐条算折扣（复用 taskids 的官方价与折扣规则）。
    a/b 为 None 表示全部时间。返回 [{created_at, model_name, prompt_tokens, completion_tokens, quota, token_name, task_id, info}] 或 None。"""
    cond = "" if a is None else " AND created_at >= %d AND created_at < %d" % (int(a), int(b))
    sql = ("SELECT row_to_json(t)::text FROM (SELECT id, type, created_at, coalesce(model_name,'') AS model_name, "
           "coalesce(prompt_tokens,0) AS pt, coalesce(completion_tokens,0) AS ct, coalesce(quota,0) AS q, "
           "coalesce(token_name,'') AS tn, coalesce(other,'') AS ot FROM logs WHERE type IN (2, 6) AND user_id = %d%s "
           "ORDER BY created_at, id) t") % (int(uid), cond)
    rows = A.psql(sql, timeout=60)
    if rows is None:
        return None
    idx = None
    try:
        idx = A.taskids._catalog_index()
    except Exception as e:  # noqa: BLE001
        print("ext: 账单折扣目录读取失败 %r" % e, flush=True)
    out = []
    for r in rows:
        try:
            row = json.loads(r[0])
        except (TypeError, ValueError, IndexError):
            continue
        ot = row.get("ot") or ""
        try:
            o = json.loads(ot) if isinstance(ot, str) else (ot or {})
        except ValueError:
            o = {}
        if not isinstance(o, dict):
            o = {}
        info = None
        if idx:
            it = {"type": int(_f(row.get("type")) or 2), "model_name": row.get("model_name") or "",
                  "prompt_tokens": _f(row.get("pt")), "completion_tokens": _f(row.get("ct")), "quota": _f(row.get("q"))}
            try:
                info = A.taskids._discount_info(it, o, idx)
            except Exception:  # noqa: BLE001
                info = None
        out.append({"created_at": int(_f(row.get("created_at"))), "type": int(_f(row.get("type")) or 2),
                    "model_name": row.get("model_name") or "",
                    "prompt_tokens": int(_f(row.get("pt"))), "completion_tokens": int(_f(row.get("ct"))),
                    "quota": _f(row.get("q")), "token_name": row.get("tn") or "",
                    "task_id": str(o.get("task_id") or ""), "info": info})
    return out


def _agg_new():
    return {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "paid": 0.0, "orig": 0.0,
            "priced_paid": 0.0, "unpriced_calls": 0, "unpriced_cost": 0.0}


def _row_orig(r):
    info = r.get("info") or {}
    try:
        orig = float(info.get("orig_y"))
    except (TypeError, ValueError):
        return None
    return orig if orig else None


def _agg_add(b, r):
    is_ref = r.get("type") == 6           # type=6 是异步任务退款（退回金额）：冲减实付与原价，不算一次调用
    if not is_ref:
        b["calls"] += 1
        b["prompt_tokens"] += r["prompt_tokens"]
        b["completion_tokens"] += r["completion_tokens"]
    paid = r["quota"] / QPU
    if is_ref:
        paid = -paid
    b["paid"] += paid
    orig = _row_orig(r)
    if orig is not None:
        b["orig"] += orig
        b["priced_paid"] += paid
    elif paid > 0:                        # 没有官方价或历史记录缺参数：单列，不计入折扣/节省
        b["unpriced_calls"] += 1
        b["unpriced_cost"] += paid


def _agg_out(key, b, topup=None):
    rate = (b["priced_paid"] / b["orig"]) if b["orig"] > 0 else None
    label = "—"
    if rate is not None:
        try:
            label = A.taskids._disc_label(rate)
        except Exception:  # noqa: BLE001
            label = "—"
    orig_r = round(b["orig"], 4)
    has = orig_r > 0
    d = {"key": key, "calls": b["calls"], "prompt_tokens": b["prompt_tokens"], "completion_tokens": b["completion_tokens"],
         "cost": round(b["paid"], 4), "orig_cost": orig_r if has else 0,
         "priced_cost": round(b["priced_paid"], 4) if has else 0,
         "saved": round(b["orig"] - b["priced_paid"], 4) if has else 0,
         "discount_rate": round(rate, 6) if (has and rate is not None) else None, "discount_label": label if has else "—",
         "unpriced_calls": b["unpriced_calls"], "unpriced_cost": round(b["unpriced_cost"], 4)}
    if topup is not None:
        d["topup"] = round(topup, 2)
    return d


def statement(me, month):
    month, a, b = _statement_range(month)
    uid = int(me["id"])
    alltime = a is None
    logs = _log_discount_rows(uid, a, b)
    tcond = "" if alltime else " AND coalesce(complete_time, create_time) >= %d AND coalesce(complete_time, create_time) < %d" % (a, b)
    tops = A.psql("SELECT trade_no, coalesce(money,0), coalesce(payment_method,''), coalesce(complete_time, create_time) FROM top_ups WHERE user_id = %d "
                  "AND status = 'success'%s ORDER BY 4" % (uid, tcond), timeout=30)
    if logs is None or tops is None:
        return None
    topups = [{"trade_no": r[0], "money": round(_f(r[1]), 2), "method": r[2], "time": int(_f(r[3]))} for r in _ints(tops or [], 4)]
    manual = _manual_topups(uid, a, b)
    if manual is None:
        return None
    topups += manual
    topups.sort(key=lambda x: (x["time"], x["trade_no"]))

    # 整单失败的全额退款（type=6 且没有 actual_quota，折扣函数返回 None）：按 task_id 冲回对应预扣记录的原价
    pre_orig = {}
    for r in logs:
        if r.get("type") == 2 and r.get("task_id"):
            o = _row_orig(r)
            if o is not None:
                pre_orig[r["task_id"]] = pre_orig.get(r["task_id"], 0.0) + o
    for r in logs:
        if r.get("type") == 6 and _row_orig(r) is None and r.get("quota", 0) > 0:
            po = pre_orig.get(r.get("task_id") or "")
            if po:
                r["info"] = {"orig_y": -po, "label": "退款", "refund": True}

    day_b, week_b, month_b, model_b, token_b = {}, {}, {}, {}, {}
    total_b = _agg_new()
    task_info = {}
    unpriced_m = {}
    week_fmt = lambda ts: time.strftime("%Y-%m-%d", time.gmtime(ts + TZ))
    for r in logs:
        ts = r["created_at"]
        dt = datetime.datetime.utcfromtimestamp(ts + TZ)
        dkey = dt.strftime("%Y-%m-%d")
        iy, iw, _ = dt.isocalendar()
        monday = dt.date() - datetime.timedelta(days=dt.weekday())
        sunday = monday + datetime.timedelta(days=6)
        wkey = "%04d-W%02d（%s~%s）" % (iy, iw, monday.strftime("%m-%d"), sunday.strftime("%m-%d"))
        mkey = dt.strftime("%Y-%m")
        mbase = r["model_name"].split("/", 1)[0]
        if mbase.endswith("~agent"):
            mbase = mbase[:-len("~agent")]
        tkey = r["token_name"] or ""
        for mp, k in ((day_b, dkey), (week_b, wkey), (month_b, mkey), (model_b, mbase), (token_b, tkey)):
            bkt = mp.get(k)
            if bkt is None:
                bkt = mp[k] = _agg_new()
            _agg_add(bkt, r)
        _agg_add(total_b, r)
        if r.get("type") != 6 and _row_orig(r) is None and r["quota"] > 0:
            ub = unpriced_m.setdefault(mbase or "(未知)", {"key": mbase or "(未知)", "calls": 0, "cost": 0.0})
            ub["calls"] += 1
            ub["cost"] += r["quota"] / QPU
        tid = r["task_id"]
        info = r.get("info") or {}
        if tid and info:
            try:
                orig = float(info.get("orig_y"))
            except (TypeError, ValueError):
                orig = None
            if orig:
                ti = task_info.setdefault(tid, {"orig": 0.0, "priced_paid": 0.0})
                ti["orig"] += orig
                ti["priced_paid"] += (-1 if r.get("type") == 6 else 1) * r["quota"] / QPU

    d = [_agg_out(k, day_b[k]) for k in sorted(day_b)]
    by_week = [_agg_out(k, week_b[k]) for k in sorted(week_b)]
    by_model = [_agg_out(k, model_b[k]) for k in sorted(model_b, key=lambda k: -model_b[k]["paid"])]
    by_token = [_agg_out(k, token_b[k]) for k in sorted(token_b, key=lambda k: -token_b[k]["paid"])]
    tasks = []
    try:                                   # 视频任务明细：本站任务 ID ↔ 官方任务 ID（对账用）
        tasks = [dict(x, cost=round(x["quota"] / QPU, 4)) for x in (A.taskids.month_tasks(uid, a, b) or [])]
        for x in tasks:
            ti = task_info.get(str(x.get("task_id") or ""))
            if ti and ti["orig"] > 0:
                rate = ti["priced_paid"] / ti["orig"]
                x["orig_cost"] = round(ti["orig"], 4)
                x["saved"] = round(ti["orig"] - ti["priced_paid"], 4)
                x["discount_rate"] = round(rate, 6)
                x["discount_label"] = A.taskids._disc_label(rate)
            else:
                x["orig_cost"] = None
                x["saved"] = None
                x["discount_rate"] = None
                x["discount_label"] = "—"
    except Exception as e:  # noqa: BLE001
        print("ext: 视频任务明细失败 %r" % e, flush=True)

    tot = _agg_out("", total_b)
    tot["topup"] = round(sum(x["money"] for x in topups), 2)
    tot.pop("key", None)
    unpriced = sorted([{"key": x["key"], "calls": x["calls"], "cost": round(x["cost"], 4)} for x in unpriced_m.values()],
                      key=lambda x: -x["cost"])
    res = {"month": month, "by_day": d, "by_week": by_week, "by_model": by_model, "by_token": by_token, "tasks": tasks,
           "topups": topups, "total": tot, "unpriced": unpriced}
    if alltime:                            # 全部账单：附按月汇总与时间范围，方便一次导出全年/全部历史
        tp_m = {}
        for x in topups:
            mk = time.strftime("%Y-%m", time.gmtime(x["time"] + TZ))
            tp_m[mk] = tp_m.get(mk, 0.0) + x["money"]
        by_month = []
        for k in sorted(set(month_b) | set(tp_m)):
            by_month.append(_agg_out(k, month_b.get(k) or _agg_new(), tp_m.get(k, 0.0)))
        dates = [x["key"] for x in d if x["key"]] + [time.strftime("%Y-%m-%d", time.gmtime(x["time"] + TZ)) for x in topups]
        res["by_month"] = by_month
        res["range"] = [min(dates), max(dates)] if dates else []
    return res


# ------------------------------------------------------------------ 路由分发
def _who(me):
    return "%s#%s" % (_s(me.get("username"), 40), me.get("id")) if me else ""


def handle(method, path, query, body, headers, ip):
    """返回 (status, obj, cache)；不认识的路径返回 None。cache: 'public' | 'private'。"""
    q = {k: (v[0] if isinstance(v, list) else v) for k, v in (query or {}).items()}
    if method == "GET" and path == "/public/compute":
        d = compute_public()
        return (200 if d else 503), {"success": d is not None, "data": d}, "public"
    if method == "POST" and path == "/public/compute/lead":
        code, obj = lead_create(body or {}, ip)
        return code, obj, "private"
    if method == "GET" and path == "/public/rankings2":
        d = rankings2(q.get("period") or "week", q.get("category") or "all")
        return (200 if d else 503), {"success": d is not None, "data": d}, "public"
    if method == "GET" and path == "/public/site-ext":
        return 200, {"success": True, "data": site_ext()}, "public"
    if path == "/public/compliance/rules" and method == "GET":
        import compliance
        return 200, compliance.rules_public(), "public"
    if path == "/public/compliance/check" and method == "POST":
        import compliance
        code, obj = compliance.api_check(body or {}, ip)
        return code, obj, "private"
    if method == "GET" and path == "/public/price-changes":
        days = int(_num(q.get("days"), 1, 90, 30))
        rows = _rows("SELECT at, model, vendor, item, unit, old, new FROM price_changes WHERE at > ? ORDER BY at DESC, id DESC LIMIT 500",
                     (int(time.time()) - days * 86400,)) if _DB_OK else []
        base = kv_get("price_last") or {}
        return 200, {"success": True, "data": {"days": days, "items": rows, "tracking": len(base),
                                               "since": (_rows("SELECT updated_at FROM kv WHERE k = 'price_last'") or [{}])[0].get("updated_at") if _DB_OK else None}}, "public"

    if path.startswith("/public/admin/"):
        me = A.current_user(headers)
        if not me:
            return 401, {"success": False, "message": "请先登录"}, "private"
        if int(me.get("role") or 0) < 10:                      # 已登录但不是管理员：403（401 会让前端当成登录过期去刷新）
            return 403, {"success": False, "message": "需要管理员权限"}, "private"
        return _admin(method, path, q, body or {}, me)
    if path in ("/public/supplier/apply", "/public/supplier/my", "/public/user/statement", "/public/quotes",
                "/public/distributor/apply", "/public/distributor/my", "/public/aff/topups"):
        me = A.current_user(headers)
        if not me:
            return 401, {"success": False, "message": "请先登录"}, "private"
        if path == "/public/distributor/apply" and method == "POST":
            code, obj = distributor_apply(me, body or {})
            return code, obj, "private"
        if path == "/public/distributor/my" and method == "GET":
            rows = _rows("SELECT id, created_at, kind, name, credit_code, contact, phone, status, review_note, reviewed_at FROM dist_apps WHERE user_id = ? "
                         "ORDER BY id DESC LIMIT 20", (int(me["id"]),)) if _DB_OK else []
            return 200, {"success": True, "data": {"items": rows}}, "private"
        if path == "/public/aff/topups" and method == "GET":
            d = aff_topups(me, q.get("month"))
            return (200 if d is not None else 503), {"success": d is not None, "data": d}, "private"
        if path == "/public/supplier/apply" and method == "POST":
            code, obj = supplier_apply(me, body or {})
            return code, obj, "private"
        if path == "/public/supplier/my" and method == "GET":
            rows = _rows("SELECT id, created_at, company, contact, phone, service_types, pricing_mode, status, review_note, reviewed_at FROM supplier_apps "
                         "WHERE user_id = ? ORDER BY id DESC LIMIT 20", (int(me["id"]),)) if _DB_OK else []
            return 200, {"success": True, "data": {"items": rows, "types": SERVICE_TYPES, "modes": PRICING_MODES}}, "private"
        if path == "/public/user/statement" and method == "GET":
            d = statement(me, q.get("month"))
            return (200 if d else 503), {"success": d is not None, "data": d}, "private"
        if path == "/public/quotes":
            return _quotes(method, q, body or {}, me)
    return None


def _quotes(method, q, body, me):
    if not _DB_OK:
        return 503, {"success": False, "message": "暂不可用"}, "private"
    uid = int(me["id"])
    if method == "GET":
        rows = _rows("SELECT id, name, discount, overrides, note, created_at, updated_at FROM quotes WHERE user_id = ? ORDER BY id DESC", (uid,))
        for r in rows:
            r["overrides"] = json.loads(r["overrides"] or "{}")
        return 200, {"success": True, "data": {"items": rows}}, "private"
    act = body.get("action")
    if act == "delete":
        _exec("DELETE FROM quotes WHERE id = ? AND user_id = ?", (int(_num(body.get("id"), 0, 1e12, 0)), uid))
        return 200, {"success": True}, "private"
    name = _s(body.get("name"), 40)
    disc = _num(body.get("discount"), 0.1, 3, 1.0)
    ov = {}
    for k, v in (body.get("overrides") or {}).items():
        if isinstance(k, str) and re.fullmatch(r"[\w.\-:/ ]{1,80}", k):
            ov[k] = _num(v, 0.1, 3, disc)
        if len(ov) >= 300:
            break
    if not name:
        return 400, {"success": False, "message": "请填写模板名称"}, "private"
    now = int(time.time())
    if body.get("id"):
        _exec("UPDATE quotes SET name = ?, discount = ?, overrides = ?, note = ?, updated_at = ? WHERE id = ? AND user_id = ?",
              (name, disc, json.dumps(ov), _s(body.get("note"), 300), now, int(_num(body.get("id"), 0, 1e12, 0)), uid))
    else:
        if _rows("SELECT count(*) n FROM quotes WHERE user_id = ?", (uid,))[0]["n"] >= 30:
            return 429, {"success": False, "message": "最多 30 个报价模板"}, "private"
        _exec("INSERT INTO quotes (user_id, name, discount, overrides, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
              (uid, name, disc, json.dumps(ov), _s(body.get("note"), 300), now, now))
    return 200, {"success": True}, "private"


def _admin(method, path, q, body, me):
    def ok(d):
        return (200 if d is not None else 503), {"success": d is not None, "data": d}, "private"
    if path == "/public/admin/compute/leads" and method == "GET":
        if not _DB_OK:
            return ok(None)
        st = q.get("status") if q.get("status") in ("new", "contacted", "won", "invalid") else None
        rows = _rows("SELECT * FROM leads %s ORDER BY id DESC LIMIT 500" % ("WHERE status = ?" if st else ""), (st,) if st else ())
        cnt = {r["status"]: r["n"] for r in _rows("SELECT status, count(*) n FROM leads GROUP BY 1")}
        return ok({"items": rows, "counts": cnt})
    if path == "/public/admin/compute/lead" and method == "POST":
        st = body.get("status")
        if st not in ("new", "contacted", "won", "invalid"):
            return 400, {"success": False, "message": "状态不对"}, "private"
        _exec("UPDATE leads SET status = ?, note = ?, handled_by = ?, handled_at = ? WHERE id = ?",
              (st, _s(body.get("note"), 500), _who(me), int(time.time()), int(_num(body.get("id"), 0, 1e12, 0))))
        return ok({})
    if path == "/public/admin/compute/settings":
        if method == "POST":
            cur = dict(COMPUTE_DEFAULT, **(kv_get("compute", {}) or {}))
            cur.update(enabled=bool(body.get("enabled", cur["enabled"])), markup=_num(body.get("markup"), 0.5, 5, cur["markup"]),
                       advisor=_s(body.get("advisor"), 30), phone=_s(body.get("phone"), 30), wechat_caption=_s(body.get("wechat_caption"), 40))
            qr = _s(body.get("wechat_qr"), 300)
            cur["wechat_qr"] = qr if (not qr or re.fullmatch(r"(https://|/)[^\s<>\"']+", qr)) else cur.get("wechat_qr", "")
            kv_set("compute", cur, _who(me))
        try:
            raw = json.load(open(os.path.join(DIST, "compute.json"), encoding="utf-8"))
        except Exception:  # noqa: BLE001
            raw = None
        return ok({"settings": dict(COMPUTE_DEFAULT, **(kv_get("compute", {}) or {})), "public": compute_public(),
                   "sync": {k: raw.get(k) for k in ("synced_at", "date", "source_date", "price_changed_at", "changes")} if raw else None})
    if path == "/public/admin/supplier-apps" and method == "GET":
        rows = _rows("SELECT * FROM supplier_apps ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, id DESC LIMIT 500") if _DB_OK else None
        return ok({"items": rows, "types": SERVICE_TYPES, "modes": PRICING_MODES} if rows is not None else None)
    if path == "/public/admin/supplier-app" and method == "POST":
        st = body.get("status")
        if st not in ("approved", "rejected", "pending"):
            return 400, {"success": False, "message": "状态不对"}, "private"
        _exec("UPDATE supplier_apps SET status = ?, review_note = ?, reviewed_by = ?, reviewed_at = ? WHERE id = ?",
              (st, _s(body.get("review_note"), 500), _who(me), int(time.time()), int(_num(body.get("id"), 0, 1e12, 0))))
        return ok({})
    if path == "/public/admin/distributor-apps" and method == "GET":
        if q.get("license"):
            r = _rows("SELECT license FROM dist_apps WHERE id = ?", (int(_num(q.get("license"), 0, 1e12, 0)),)) if _DB_OK else []
            return ok({"license": r[0]["license"] if r else ""})
        rows = _rows("SELECT id, created_at, user_id, username, kind, name, credit_code, contact, phone, channels, note, length(license) AS license_size, status, "
                     "review_note, reviewed_by, reviewed_at FROM dist_apps ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, id DESC LIMIT 500") if _DB_OK else None
        return ok({"items": rows} if rows is not None else None)
    if path == "/public/admin/distributor-app" and method == "POST":
        st = body.get("status")
        if st not in ("approved", "rejected", "pending"):
            return 400, {"success": False, "message": "状态不对"}, "private"
        _exec("UPDATE dist_apps SET status = ?, review_note = ?, reviewed_by = ?, reviewed_at = ? WHERE id = ?",
              (st, _s(body.get("review_note"), 500), _who(me), int(time.time()), int(_num(body.get("id"), 0, 1e12, 0))))
        return ok({})
    if path == "/public/admin/token-usage":
        return ok(token_usage(int(_num(q.get("days"), 1, 90, 7)), q.get("group") or "model"))
    if path == "/public/admin/channel-quality":
        return ok(channel_quality(int(_num(q.get("hours"), 1, 168, 24))))
    if path == "/public/admin/tokens":
        return ok(admin_tokens(q.get("q"), q.get("page")))
    if path == "/public/admin/distributors":
        return ok(distributors())
    if path == "/public/admin/settlement":
        return ok(settlement(q.get("month")))
    if path == "/public/admin/hot-models":
        if method == "POST":
            models = [m for m in (body.get("models") or []) if isinstance(m, str) and re.fullmatch(r"[\w.\-:/ ]{1,80}", m)][:60]
            kv_set("hot_models", {"models": models, "mode": "replace" if body.get("mode") == "replace" else "add"}, _who(me))
        return ok(kv_get("hot_models", {"models": [], "mode": "add"}))
    if path == "/public/admin/snapshots":
        if not _DB_OK:
            return ok(None)
        if method == "POST":
            if body.get("action") == "delete":
                _exec("DELETE FROM snapshots WHERE id = ?", (int(_num(body.get("id"), 0, 1e12, 0)),))
                return ok({})
            data = body.get("data")
            if not isinstance(data, dict):
                return 400, {"success": False, "message": "快照内容为空"}, "private"
            raw = json.dumps(data, ensure_ascii=False)
            if len(raw) > 8_000_000:
                return 413, {"success": False, "message": "快照过大"}, "private"
            summary = {k: (len(v) if isinstance(v, (list, dict)) else 1) for k, v in data.items()}
            sid = _exec("INSERT INTO snapshots (created_at, created_by, note, size, summary, body) VALUES (?,?,?,?,?,?)",
                        (int(time.time()), _who(me), _s(body.get("note"), 200), len(raw), json.dumps(summary), raw))
            keep = _rows("SELECT id FROM snapshots ORDER BY id DESC LIMIT 1 OFFSET 49")
            if keep:
                _exec("DELETE FROM snapshots WHERE id < ?", (keep[0]["id"],))
            return ok({"id": sid})
        if q.get("id"):
            r = _rows("SELECT * FROM snapshots WHERE id = ?", (int(_num(q.get("id"), 0, 1e12, 0)),))
            if not r:
                return 404, {"success": False, "message": "快照不存在"}, "private"
            r[0]["body"] = json.loads(r[0]["body"])
            return ok(r[0])
        rows = _rows("SELECT id, created_at, created_by, note, size, summary FROM snapshots ORDER BY id DESC LIMIT 50")
        for r in rows:
            r["summary"] = json.loads(r["summary"] or "{}")
        return ok({"items": rows})
    return 404, {"success": False, "message": "not found"}, "private"
