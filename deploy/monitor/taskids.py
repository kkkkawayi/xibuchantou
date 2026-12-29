"""任务 ID 对账（2026-11-18）：让客户能把「本站任务 ID task_…」和「官方任务 ID cgt-…」（火山方舟 / 运营商原样透传）对上。

三块：
  · 使用日志：控制台查 /api/log/self（本人）、/api/log/（管理员）时 nginx 先转到这里，转给 new-api 后在每条
    视频任务的扣费 / 结算记录里补上「任务 ID …；官方任务 ID …」（控制台按 other.content_parts 显示详情）。
  · 闸门内网查询：/internal/task-upstream?ids=task_a,task_b → {task_id: cgt}；
    /internal/task-local?uid=14&id=cgt-… → 本人名下对应的 task_…（闸门把 /v1/video/generations/cgt-… 改写成 task_… 再查）。
  · 账单导出的「视频任务」明细（ext.statement 调 month_tasks）。
官方 ID 只透出 cgt- 开头的（火山官方格式），其他上游的内部任务号不对外。
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

A = None
TID_RE = re.compile(r"^task_[A-Za-z0-9]{1,64}$")
CGT_RE = re.compile(r"^cgt-[A-Za-z0-9\-]{1,64}$")
FWD = ("Authorization", "New-Api-User", "Cookie", "X-Auth-Session", "Accept", "Accept-Language", "User-Agent", "X-Real-IP", "X-Forwarded-For")


def init(app):
    global A
    A = app


def upstream_ids(task_ids):
    """task_… 列表 → {task_…: cgt-…}（只返回有官方 ID 的）。"""
    ids = sorted({t for t in task_ids if TID_RE.match(t or "")})[:500]
    if not ids:
        return {}
    rows = A.psql("SELECT task_id, upstream_task_id FROM vt_user_tasks WHERE task_id IN (%s) AND upstream_task_id LIKE 'cgt-%%'"
                  % ",".join("'%s'" % t for t in ids), timeout=15) or []
    return {r[0]: r[1] for r in rows if len(r) >= 2 and CGT_RE.match(r[1] or "")}


def kling_task_info(task_id):
    """查灵鲸上游 /tasks?task_ids=：返回可灵输出 ID / 时长 / 状态（样片成片要用真实 outputs[].id，2026-12-24）。"""
    tid = (task_id or "").strip()
    if not re.match(r"^[A-Za-z0-9._:\-]{1,128}$", tid):
        return {}
    base = (os.environ.get("TTS_UPSTREAM_BASE") or "https://tokease.cn").rstrip("/")
    key = os.environ.get("TTS_UPSTREAM_KEY") or os.environ.get("ASSET_UPSTREAM_KEY") or ""
    if not key:
        return {}
    try:
        req = urllib.request.Request(base + "/tasks?task_ids=" + urllib.parse.quote(tid),
                                     headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read().decode("utf-8", "replace") or "{}")
    except Exception:  # noqa: BLE001
        return {}
    data = d.get("data") if isinstance(d, dict) else None
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data:
        return {}
    it = data[0] if isinstance(data[0], dict) else {}
    outs = it.get("outputs") if isinstance(it.get("outputs"), list) else []
    out_id = ""
    for o in outs:
        if isinstance(o, dict) and (o.get("type") in (None, "", "video")) and (o.get("url") or o.get("id")):
            out_id = str(o.get("id") or "")
            if out_id:
                break
    usage = it.get("usage") if isinstance(it.get("usage"), dict) else {}
    dur = it.get("duration") or usage.get("output_duration") or usage.get("duration")
    return {"output_id": out_id, "duration": dur if dur is not None else "", "status": it.get("status") or ""}


def upstream_any(uid, task_ids):
    """本人名下 task_… → 任意上游任务号（可灵 4.x 样片成片要用上游输出 ID，2026-12-24）。"""
    ids = sorted({t for t in task_ids if TID_RE.match(t or "")})[:500]
    if not ids or int(uid) <= 0:
        return {}
    rows = A.psql("SELECT task_id, upstream_task_id FROM vt_user_tasks WHERE user_id = %d AND task_id IN (%s) AND coalesce(upstream_task_id, '') <> ''"
                  % (int(uid), ",".join("'%s'" % t for t in ids)), timeout=15) or []
    return {r[0]: r[1] for r in rows if len(r) >= 2 and r[1]}


def local_id(uid, cgt):
    """本人名下官方 ID → 本站 task_…；查不到返回 None。"""
    if not CGT_RE.match(cgt or ""):
        return None
    rows = A.psql("SELECT task_id FROM vt_user_tasks WHERE user_id = %d AND upstream_task_id = '%s' ORDER BY id DESC LIMIT 1" % (int(uid), cgt), timeout=15) or []
    return rows[0][0] if rows and TID_RE.match(rows[0][0] or "") else None


def internal(path, query):
    q = {k: (v[0] if isinstance(v, list) else v) for k, v in (query or {}).items()}
    if path == "/internal/task-upstream":
        return {"map": upstream_ids((q.get("ids") or "").split(","))}
    if path == "/internal/task-upstream-kling":
        return kling_task_info(q.get("task_id") or "")
    if path == "/internal/task-upstream-any":
        try:
            uid = int(q.get("uid") or "")
        except ValueError:
            return {"map": {}}
        return {"map": upstream_any(uid, (q.get("ids") or "").split(","))}
    if path == "/internal/task-local":
        try:
            uid = int(q.get("uid") or "")
        except ValueError:
            return {"task_id": None}
        return {"task_id": local_id(uid, q.get("id") or "")}
    return None


def _label(tid, cgt):
    return "任务 ID " + tid + ("；官方任务 ID " + cgt if cgt else "")


def enrich_logs(d):
    """给 new-api 日志列表应答补任务 ID。d 是解析后的 JSON；原地修改。"""
    items = ((d or {}).get("data") or {}).get("items") if isinstance((d or {}).get("data"), dict) else None
    if not isinstance(items, list):
        return d
    found = {}
    for it in items:
        try:
            o = json.loads(it.get("other") or "{}") if isinstance(it.get("other"), str) else (it.get("other") or {})
        except ValueError:
            continue
        tid = o.get("task_id") if isinstance(o, dict) else None
        if isinstance(tid, str) and TID_RE.match(tid):
            found[id(it)] = (it, o, tid)
    if not found:
        return d
    up = upstream_ids([v[2] for v in found.values()])
    for it, o, tid in found.values():
        cgt = up.get(tid)
        label = _label(tid, cgt)
        if cgt:
            o["upstream_task_id"] = cgt
        parts = o.get("content_parts")
        if isinstance(parts, list) and parts:          # 控制台优先按 content_parts 显示（每段是一个翻译键，没翻译就原样显示）
            parts.append({"key": label})
        it["content"] = ((it.get("content") or "") + "（" + label + "）").strip()
        it["other"] = json.dumps(o, ensure_ascii=False) if isinstance(it.get("other"), str) else o
    return d


def proxy_logs(kind, query_string, headers):
    """转给 new-api 的 /api/log/self 或 /api/log/，再补任务 ID。返回 (状态码, 对象)。"""
    path = "/api/log/self" if kind == "self" else "/api/log/"
    h = {k: headers.get(k) for k in FWD if headers.get(k)}
    req = urllib.request.Request(A.NEWAPI_BASE + path + ("?" + query_string if query_string else ""), headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            code, raw = r.status, r.read(32 << 20)
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read(1 << 20)
    except Exception:  # noqa: BLE001
        return 502, {"success": False, "message": "日志服务暂时不可用"}
    try:
        d = json.loads(raw or b"{}")
    except ValueError:
        return 502, {"success": False, "message": "日志服务返回异常"}
    if code == 200:
        try:
            enrich_logs(d)
        except Exception as e:  # noqa: BLE001  补充失败就原样返回
            print("taskids: 日志补任务 ID 失败 %r" % e, flush=True)
        try:
            enrich_discounts(d)
        except Exception as e:  # noqa: BLE001  折扣列算不出来不影响日志列表
            print("taskids: 日志补折扣失败 %r" % e, flush=True)
        if kind == "self":
            hide_agent_suffix(d)
    return code, d


def hide_agent_suffix(d):
    """代理自己看使用日志：模型名去掉代理价后缀「~agent」（闸门换的名，见 gate/agent.go；管理员看全站日志时保留，便于区分）"""
    items = ((d or {}).get("data") or {}).get("items") if isinstance((d or {}).get("data"), dict) else None
    for it in items if isinstance(items, list) else []:
        n = it.get("model_name") if isinstance(it, dict) else None
        if isinstance(n, str) and n.endswith("~agent"):
            it["model_name"] = n[:-len("~agent")]
    return d


def month_tasks(uid, a=None, b=None):
    """账单导出用：本人某月（a/b 为 None 时全部时间）提交的视频任务（本站 ID、官方 ID、模型、状态、提交 / 完成时间、实扣额度）。"""
    where = "user_id = %d" % int(uid)
    limit = 20000 if a is None or b is None else 5000
    if a is not None and b is not None:
        where += " AND submit_time >= %d AND submit_time < %d" % (int(a), int(b))
    rows = A.psql("SELECT task_id, coalesce(upstream_task_id, ''), model, status, coalesce(submit_time, 0), coalesce(finish_time, 0), coalesce(quota, 0) "
                  "FROM vt_user_tasks WHERE %s ORDER BY id DESC LIMIT %d" % (where, limit), timeout=30)
    if rows is None:
        return None
    out = []
    for r in rows:
        if len(r) < 7:
            continue
        model = r[2][:-len("~agent")] if (r[2] or "").endswith("~agent") else r[2]   # 代理价名去后缀
        out.append({"task_id": r[0], "upstream_task_id": r[1] if CGT_RE.match(r[1] or "") else "", "model": model, "status": r[3],
                    "submit_time": int(float(r[4] or 0)), "finish_time": int(float(r[5] or 0)), "quota": int(float(r[6] or 0))})
    return out


# ---------------------------------------------------------------- 折扣列（2026-12-16）
# 使用日志每条消费记录补 `_discount`：官方原价 / 折扣（实付 ÷ 官方原价）/ 实付。
# 官方价取 sync 写入的 catalog.json / catalog-agent.json 的官方价列（元/单位）；实付 = quota / QUOTA_PER_UNIT（默认 500000 = ¥1）。
# 前端 relay-ext.js 会把 _discount 渲染成「折扣」列；普通用户与代理看到的是各自的实付与对应折扣。
_QPU = float(os.environ.get("QUOTA_PER_UNIT") or 500000)
_CAT = {"key": None, "idx": {}}
_CATALOG_TTL = 60.0
_CAT_CHECK = {"at": 0.0}


def _catalog_index():
    paths = [os.path.join(os.environ.get("DIST_DIR", "/srv/dist"), "catalog.json"),
             os.environ.get("AGENT_CATALOG", "/data/catalog-agent.json")]
    key = []
    for p in paths:
        try:
            st = os.stat(p)
            key.append((p, st.st_mtime_ns, st.st_size))
        except OSError:
            key.append((p, None, None))
    key = tuple(key)
    if _CAT["key"] == key and _CAT["idx"]:
        return _CAT["idx"]
    idx = {}
    for p in paths:
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        for m in d.get("models") or []:
            nm = m.get("name")
            if nm and nm not in idx:
                idx[nm] = m
    _CAT.update(key=key, idx=idx)
    return idx


def _price_rows(m):
    out = []
    for r in m.get("routes") or []:
        for p in (r.get("detail_prices") or r.get("prices") or []):
            if isinstance(p, (list, tuple)) and len(p) >= 2 and isinstance(p[1], (int, float)):
                off = p[2] if len(p) > 2 and isinstance(p[2], (int, float)) else None
                out.append({"label": str(p[0]), "price": float(p[1]), "official": off})
    return out


def _model_entry(name, idx):
    n = name or ""
    if n.endswith("~agent"):
        n = n[:-len("~agent")]
    if "/" in n:
        n = n.split("/", 1)[0]
    m = idx.get(n)
    if m is None:
        low = n.lower()
        for k, v in idx.items():
            if k.lower() == low:
                m = v
                break
    return m


def _norm_res(s):
    t = str(s or "").strip().lower()
    return {"2160p": "4k", "1440p": "2k"}.get(t, t)


def _fmt_y(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    a = abs(v)
    if a >= 100:
        s = "%.2f" % v
    elif a >= 1:
        s = "%.4f" % v
    elif a >= 0.01:
        s = "%.6f" % v
    elif a >= 1e-8:
        s = "%.8f" % v
    else:
        s = "%.4g" % v
    s = s.rstrip("0").rstrip(".")
    return "¥" + (s if s not in ("", "-") else "0")


def _fmt_p(v):
    """单价（元/单位）：>=1 保留两位并去尾零（22.999768→23），<1 保留 6 位有效。"""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    if abs(v) >= 1:
        return ("%.2f" % v).rstrip("0").rstrip(".")
    return ("%.6g" % v)


def _disc_label(rate):
    if rate <= 0.995:
        z = ("%.1f" % (rate * 10)).rstrip("0").rstrip(".")
        return z + "折"
    if rate <= 1.005:
        return "原价"
    return "无折扣"


def _discount_info(it, o, idx):
    """一条消费/退款日志（type=2 消费，type=6 异步任务退款）→ 折扣 dict；算不出（缺官方价 / 未识别）返回 None。
    type=6 的 quota 是退回金额（正数）：返回负的实付/原价调整量供账单汇总，同时带 refund=True 供前端标注「退款」。"""
    if not isinstance(it, dict) or it.get("type") not in (2, 6):
        return None
    is_refund = it.get("type") == 6
    m = _model_entry(it.get("model_name") or "", idx)
    if not m:
        return None
    rows = _price_rows(m)
    if not rows:
        return None
    quota = float(it.get("quota") or 0)
    paid_y = quota / _QPU
    facts = o.get("usage_facts") or {}
    mode = o.get("billing_mode")
    actual_q = o.get("actual_quota")
    if is_refund and not actual_q:          # 整单失败全额退款：没有实际用量/最终价，折扣列显示 —，账单里按 task 冲回预扣原价
        return None
    actual_total_y = (float(actual_q) if actual_q else quota) / _QPU
    settlement = bool(actual_q and float(actual_q) != quota)
    usage_text = ""
    formula = ""
    rate = None
    extra_note = ""

    if facts.get("tokens") and facts.get("resolution") is not None:
        # Seedance 按 token
        res = _norm_res(facts.get("resolution"))
        vin = "video" if facts.get("video_input") == "video" else "none"
        labels = [res] if vin == "none" else [res + "·含视频输入"]
        row = None
        for lab in labels:
            for r in rows:
                if r["official"] and r["label"].lower() == lab.lower():
                    row = r
                    break
            if row:
                break
        if not row:
            cand = [r for r in rows if r["official"] and r["label"].lower().startswith(res)
                    and (("含视频输入" in r["label"]) == (vin == "video"))]
            row = cand[0] if cand else None
        if not row:
            return None
        tokens = float(facts.get("tokens") or 0)
        off = row["official"]
        official_total = tokens / 1e6 * off
        if official_total <= 0:
            return None
        rate = actual_total_y / official_total
        usage_text = "{:,} tokens · {}{}".format(int(tokens), facts.get("resolution"), " · 含视频输入" if vin == "video" else "")
        formula = "官方价 ¥%s/M tokens × %s tokens = %s；实付 %s" % (
            _fmt_p(off), "{:,}".format(int(tokens)), _fmt_y(official_total), _fmt_y(actual_total_y))

    elif facts.get("video_seconds") is not None:
        # 按秒视频（任务插件）
        sec = float(facts.get("video_seconds") or 0)
        res = _norm_res(facts.get("video_resolution"))
        audio = facts.get("video_audio")
        src = facts.get("video_src")
        cand = [r for r in rows if r["label"].split("·")[0].strip().lower() == res
                and not r["label"].startswith(("输入视频", "参考图"))]
        if not cand:
            return None
        has_audio = any("有声" in r["label"] for r in cand)
        has_v2v = any("视频生视频" in r["label"] for r in cand)
        best, best_score = None, -999
        for r in cand:
            if not r["official"]:
                continue
            score = 0
            if has_audio:
                score += 2 if (("有声" in r["label"]) == (audio == "on")) else -2
            if has_v2v:
                score += 2 if (("视频生视频" in r["label"]) == (src == "video")) else -2
            if score > best_score:
                best, best_score = r, score
        if not best:
            return None
        off = best["official"]
        official_total = sec * off
        if official_total <= 0:
            return None
        rate = actual_total_y / official_total
        flags = []
        if audio == "on" and has_audio:
            flags.append("有声")
        if src == "video" and has_v2v:
            flags.append("视频生视频")
        usage_text = "%g 秒 · %s%s" % (sec, facts.get("video_resolution"), (" · " + " · ".join(flags)) if flags else "")
        formula = "官方价 ¥%s/秒 × %g 秒 = %s；实付 %s" % (_fmt_p(off), sec, _fmt_y(official_total), _fmt_y(actual_total_y))
        if (facts.get("video_in_seconds") or 0) > 0:
            extra_note = "（含输入视频等附加费用，折扣按主档官方价估算）"

    elif mode == "tiered_expr" and not o.get("is_task") and "chat" in (o.get("request_path") or ""):
        # 分档对话（如 MiniMax-M3 ≤512K/>512K）
        mt = str(o.get("matched_tier") or "")
        bound = None
        mm = re.search(r"(\d+)", mt)
        if mm and int(mm.group(1)) >= 1000:
            bound = "≤%dK" % (int(mm.group(1)) // 1000)

        def pick(pref):
            cs = [r for r in rows if r["official"] and r["label"].startswith(pref)]
            if bound:
                for r in cs:
                    if bound in r["label"]:
                        return r
            for r in cs:
                if "（" not in r["label"]:
                    return r
            return cs[0] if cs else None

        ri, ro, rc = pick("输入"), pick("输出"), pick("缓存读取")
        if not ri or not ro:
            return None
        pt = float(it.get("prompt_tokens") or 0)
        ct = float(it.get("completion_tokens") or 0)
        cache = float(o.get("cache_tokens") or 0)
        noncache = max(0.0, pt - cache)
        if cache > 0 and not (rc and rc["official"]):
            return None   # 官方缓存价未登记，不用输入官方价冒充
        ocv = rc["official"] if (rc and rc["official"]) else 0.0
        official_total = (noncache * ri["official"] + cache * ocv + ct * ro["official"]) / 1e6
        if official_total <= 0:
            return None
        rate = actual_total_y / official_total
        usage_text = "输入 {:,} / 输出 {:,}".format(int(pt), int(ct)) + ("（缓存 {:,}）".format(int(cache)) if cache else "")
        formula = "官方价 输入 ¥%s / 输出 ¥%s / M tokens；输入 %s / 输出 %s tokens → 原价 %s；实付 %s" % (
            _fmt_p(ri["official"]), _fmt_p(ro["official"]), "{:,}".format(int(noncache)), "{:,}".format(int(ct)), _fmt_y(official_total), _fmt_y(actual_total_y))

    elif mode == "tiered_expr" and not o.get("is_task") and ("/images" in (o.get("request_path") or "")):
        # 图片按张分档
        cnt = int(o.get("image_count") or 1)
        mt = str(o.get("matched_tier") or "")
        base, suffix, refs = mt, False, 0
        mref = re.match(r"^(.*?)_r(\d+)$", mt)
        if mref:
            base, refs = mref.group(1), max(0, int(mref.group(2)) - 1)
        elif "_" in mt:
            pfx, rest = mt.split("_", 1)
            if pfx in ("t2i", "i2i", "i2t", "edit"):
                base = rest
                suffix = pfx in ("t2i", "i2i")
        cands = [r for r in rows if r["official"]]
        row = None
        want = (base + ("·图生图" if suffix else "")).lower()
        for r in cands:
            if r["label"].lower() == want:
                row = r
                break
        if not row:
            for r in cands:
                if r["label"].split("·")[0].strip().lower() == base.lower() and (("图生图" in r["label"]) == suffix):
                    row = r
                    break
        if not row:
            for r in cands:
                if base.lower() in r["label"].lower():
                    row = r
                    break
        if not row:
            return None
        off = row["official"]
        # 参考图超出 1 张的加价档（matched_tier 形如 1K_r2：0.153 + 0.0102）
        ref_off = 0.0
        for r in rows:
            if r["official"] and "参考图" in r["label"]:
                ref_off = r["official"]
                break
        official_total = (off + refs * ref_off) * cnt
        if official_total <= 0:
            return None
        rate = actual_total_y / official_total
        usage_text = "%d 张 · %s%s" % (cnt, mt, ("（含 %d 张参考图）" % refs) if refs else "")
        formula = "官方价 ¥%s/张%s × %d 张 = %s；实付 %s" % (
            _fmt_p(off), (" + 参考图 ¥%s × %d" % (_fmt_p(ref_off), refs)) if refs else "", cnt, _fmt_y(official_total), _fmt_y(actual_total_y))

    elif not o.get("is_task") and o.get("model_ratio") and o.get("model_price") == -1:
        # 按 token 倍率计费（对话 / 部分图片语音）
        def pick(pref):
            cs = [r for r in rows if r["official"] and r["label"].startswith(pref)]
            base = [r for r in cs if "（" not in r["label"]]
            return (base or cs or [None])[0]

        ri, ro, rc = pick("输入"), pick("输出"), pick("缓存读取")
        if ri and ro:
            pt = float(it.get("prompt_tokens") or 0)
            ct = float(it.get("completion_tokens") or 0)
            cache = float(o.get("cache_tokens") or 0)
            noncache = max(0.0, pt - cache)
            if cache > 0 and not (rc and rc["official"]):
                return None   # 官方缓存价未登记，不用输入官方价冒充
            ocv = rc["official"] if (rc and rc["official"]) else 0.0
            official_total = (noncache * ri["official"] + cache * ocv + ct * ro["official"]) / 1e6
            if official_total <= 0:
                return None
            rate = actual_total_y / official_total
            usage_text = "输入 {:,} / 输出 {:,}".format(int(pt), int(ct)) + ("（缓存 {:,}）".format(int(cache)) if cache else "")
            formula = "官方价 输入 ¥%s / 输出 ¥%s / M tokens；输入 %s / 输出 %s tokens → 原价 %s；实付 %s" % (
                _fmt_p(ri["official"]), _fmt_p(ro["official"]), "{:,}".format(int(noncache)), "{:,}".format(int(ct)), _fmt_y(official_total), _fmt_y(actual_total_y))
        else:
            # 单价行模型（语音合成 / 语音识别等）：直接取 平台价 ÷ 官方价
            cands = [r for r in rows if r["official"]]
            if not cands:
                return None
            r = cands[0]
            if not r["price"] or not r["official"]:
                return None
            rate = r["price"] / r["official"]
            usage_text = ""
            formula = "官方价 ¥%s / 平台价 ¥%s（%s）" % (_fmt_p(r["official"]), _fmt_p(r["price"]), r["label"])
            # 对于单价行（无 tokens 拆分）实付按实际扣费即可

    elif not o.get("is_task") and o.get("model_price") and o.get("model_price") > 0:
        mp = float(o["model_price"])
        cnt = int(o.get("image_count") or 1)
        row = None
        for x in rows:
            if x["official"] and abs(x["price"] - mp) <= max(abs(mp) * 0.03, 1e-12):
                row = x
                break
        if not row:
            for x in rows:
                if x["official"]:
                    row = x
                    break
        if not row:
            return None
        off = row["official"]
        official_total = off * cnt
        if official_total <= 0:
            return None
        rate = actual_total_y / official_total
        usage_text = ("%d 张" % cnt) if cnt != 1 else ""
        formula = "官方价 ¥%s × %d = %s；实付 %s" % (_fmt_p(off), cnt, _fmt_y(official_total), _fmt_y(actual_total_y))

    if rate is None or rate <= 0:
        return None
    label = _disc_label(rate)
    if rate > 1.005:
        formula += "；实付高于官方价 %.1f%%" % ((rate - 1) * 100)
    if is_refund:
        signed_paid = -quota / _QPU
        orig_y = signed_paid / rate
        refund_abs = quota / _QPU
        formula = "该任务合计实付 %s（官方原价 %s，%s）；本条为结算退款 -%s（对应原价 %s）｜%s" % (
            _fmt_y(actual_total_y), _fmt_y(actual_total_y / rate), label, _fmt_y(refund_abs), _fmt_y(-orig_y), formula)
        if extra_note:
            formula += extra_note
        return {"rate": round(rate, 6), "label": label, "orig_y": orig_y, "paid_y": signed_paid,
                "orig_text": _fmt_y(-orig_y), "paid_text": _fmt_y(-signed_paid),
                "refund": True, "refund_text": _fmt_y(refund_abs),
                "usage_text": ("退款 · " + usage_text) if usage_text else "退款",
                "formula": formula}
    orig_y = paid_y / rate if rate > 0 else None
    if settlement:
        formula = "该任务合计实付 %s；本条为结算补扣/退差，实付 %s（原价 %s）｜%s" % (
            _fmt_y(actual_total_y), _fmt_y(paid_y), _fmt_y(orig_y), formula)
    if extra_note:
        formula += extra_note
    out = {"rate": round(rate, 6), "label": label, "orig_y": orig_y, "paid_y": paid_y,
           "orig_text": _fmt_y(orig_y), "paid_text": _fmt_y(paid_y),
           "usage_text": usage_text, "formula": formula}
    if settlement:
        out["settlement"] = True
    return out


def enrich_discounts(d):
    """给日志列表每条消费记录挂 _discount（折扣 / 官方原价 / 实付）。原地修改。"""
    data = (d or {}).get("data") if isinstance(d, dict) else None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        return d
    idx = _catalog_index()
    if not idx:
        return d
    for it in items:
        if not isinstance(it, dict) or it.get("type") not in (2, 6):
            continue
        try:
            other = json.loads(it.get("other") or "{}") if isinstance(it.get("other"), str) else (it.get("other") or {})
        except ValueError:
            continue
        if not isinstance(other, dict):
            continue
        try:
            info = _discount_info(it, other, idx)
        except Exception:  # noqa: BLE001  单条失败不影响其他
            info = None
        if not info and it.get("type") == 6:
            try:
                q = float(it.get("quota") or 0) / _QPU
                if q > 0:
                    info = {"rate": 0, "label": "退款", "orig_y": 0, "paid_y": -q, "orig_text": "",
                            "paid_text": _fmt_y(-q), "refund": True, "refund_text": _fmt_y(q),
                            "usage_text": "", "formula": "整单失败全额退款：退回 %s，无实际消费" % _fmt_y(q)}
            except (TypeError, ValueError):
                info = None
        if info:
            it["_discount"] = info
    return d
