#!/usr/bin/env python3
"""视频 API 验真服务（营销站 / 控制台侧边功能区的后端）。nginx 把 /vverify/ 剥前缀转到这里。

  GET  /api/recent           最近验证记录（只存 站点域名 + 模型名 + 三档结论 + 摘要，绝不存 Key）
  POST /api/jobs             {mode: probe|paid, base, key, model, claim, confirm} → {job_id}
  POST /api/upload           原始视频字节 + X-Claim 头 → {job_id}
  GET  /api/jobs/<id>        任务状态与结果
  GET  /health

安全：Key 只在任务线程内存里用、不落盘不进日志；base URL 与上游返回的视频地址都过 SSRF 检查
（只许 https、只许公网地址）；付费任务全局最多 VV_MAX_PAID 个、同 IP 同时 1 个；上传 ≤ VV_MAX_UPLOAD_MB。
"""
import ipaddress, json, os, re, socket, sys, threading, time, traceback, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, "/app")
from vfp import api, probe, verify, verdict3  # noqa: E402

DATA = Path(os.environ.get("VV_DATA", "/data"))
WORK = Path(os.environ.get("VV_WORK", "/tmp/vverify"))
RECENT = DATA / "recent.json"
SEED = Path("/app/seed/recent.json")
MAX_PAID = int(os.environ.get("VV_MAX_PAID", "2"))
MAX_UPLOAD = int(os.environ.get("VV_MAX_UPLOAD_MB", "150")) * 1024 * 1024
ALLOW_PRIVATE = os.environ.get("VV_ALLOW_PRIVATE") == "1"   # 只在本机联调时打开
# 本机开发机走 Clash fake-ip（198.18.0.0/15，Python 判为非公网）时用它放行；生产留空
ALLOW_CIDRS = [ipaddress.ip_network(c.strip()) for c in os.environ.get("VV_ALLOW_CIDRS", "").split(",") if c.strip()]

JOBS, LOCK = {}, threading.Lock()
PAID_SEM = threading.BoundedSemaphore(MAX_PAID)
ACTIVE_IP = {}
CLAIMS = ("seedance-2.5", "seedance-2.0", "seedance-2.0-fast", "seedance-2.0-mini")


class Refused(Exception):
    pass


def check_url(url, label="地址"):
    """SSRF 检查：https（联调可放开 http）+ 解析出的每个 IP 都必须是公网地址。"""
    u = urlparse(url or "")
    if u.scheme not in (("https", "http") if ALLOW_PRIVATE else ("https",)):
        raise Refused(f"{label}必须是 https://")
    if not u.hostname or u.port not in (None, 443, 80) and not ALLOW_PRIVATE:
        raise Refused(f"{label}不合法")
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise Refused(f"{label}域名解析失败")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if any(ip in n for n in ALLOW_CIDRS):
            continue
        if not ALLOW_PRIVATE and (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                                  or ip.is_reserved or ip.is_unspecified):
            raise Refused(f"{label}指向内网地址，已拒绝")
    return u


def load_recent():
    for p in (RECENT, SEED):
        if p.exists():
            try:
                return json.loads(p.read_text())
            except ValueError:
                pass
    return []


def add_recent(item):
    with LOCK:
        items = [item] + load_recent()
        DATA.mkdir(parents=True, exist_ok=True)
        tmp = RECENT.with_suffix(".tmp")
        tmp.write_text(json.dumps(items[:200], ensure_ascii=False, indent=1))
        os.replace(tmp, RECENT)


def details_of(r):
    f = r.get("features") or {}
    c2 = f.get("c2pa") or {}
    v = f.get("video") or {}
    a = f.get("audio") or {}
    box = f.get("container") or {}
    ranked = []
    for item in (r.get("identified") or [])[:6]:
        if not isinstance(item, dict):
            continue
        ranked.append({
            "model": str(item.get("model") or "")[:120],
            "score": item.get("score"),
            "basis": str(item.get("basis") or "")[:300],
            "hits": [str(x)[:160] for x in (item.get("hits") or [])[:12]],
            "conflicts": [str(x)[:160] for x in (item.get("conflicts") or [])[:12]],
        })
    return {"c2pa": {k: c2.get(k) for k in ("verdict", "model_name", "signer", "software_agent", "time", "log_id")},
            "video": {"dims": f"{v.get('width')}×{v.get('height')}", "codec": f"{v.get('codec')} {v.get('profile')}",
                      "fps": v.get("fps"), "frames": v.get("frames")},
            "identified": [(x["model"], x["score"]) for x in (r.get("identified") or [])[:3] if isinstance(x, dict)],
            # 模型指纹是 C2PA 之外的第二条独立证据链：封装结构、像素规格、编码器画像、帧率和音轨。
            "fingerprint": {
                "ranked": ranked,
                "features": {
                    "encoder_tag": box.get("encoder_tag"),
                    "structure_hash": box.get("structure_hash"),
                    "major_brand": box.get("major_brand"),
                    "codec": v.get("codec"),
                    "profile": v.get("profile"),
                    "pix_fmt": v.get("pix_fmt"),
                    "dims": f"{v.get('width')}×{v.get('height')}" if v.get("width") and v.get("height") else "",
                    "fps": v.get("fps"),
                    "frames": v.get("frames"),
                    "duration": v.get("duration"),
                    "bitrate": v.get("bitrate"),
                    "bpp": v.get("bpp"),
                    "audio": (f"{a.get('codec')}/{a.get('sample_rate')}Hz/{a.get('channels')}ch" if a else ""),
                },
            },
            "checks": [{"layer": c["layer"], "id": c["id"], "result": c["result"], "detail": c["detail"]}
                       for c in r.get("checks", [])]}


def run_probe(job, base, key, models):
    rep = probe.free_probe(base, key, models=models or None, log=lambda *a: None)
    rows = []
    for p in rep.get("error_probes", []):
        cls = p["error_class"]
        level = "suspect" if cls in ("non-ark-backend", "unknown") or p.get("accepted_invalid_image") else "pass"
        if cls in ("relay-quota", "relay-validator"):
            level = "suspect"
        note = p["error_note"] or cls
        if level == "pass":
            note = "初筛通过：" + note + "；要确认出片真假请用出片验证"
        rows.append({"model": p["model"], "level": level, "label": verdict3.LABEL[level],
                     "reason": note, "upstream": p.get("upstream_model_leak"),
                     "ark_request_id": p.get("ark_request_id"), "raw": (p.get("async_error") or p.get("create_body") or "")[:400]})
    job["result"] = {"kind": "probe", "platform": rep.get("platform"),
                     "video_models": [m["id"] for m in rep.get("video_models", [])], "rows": rows,
                     "note": "免费探测只能看出“是否直连火山方舟、上游真实型号”，要确认出片真假请用出片验证。"}


def run_paid(job, base, key, model, claim, res, dur):
    cli = api.ArkCompat(base, key)
    label = api.safe_label(f"{time.strftime('%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}")
    rec = api.run_job(cli, cli.body(model, prompt=api.nonce_prompt(), resolution=res, duration=dur),
                      WORK / job["id"], label, log=lambda *a: None, url_guard=lambda u: check_url(u, "视频地址"))
    if rec.get("result") != "ok":
        r = {"verdict": "NO_VIDEO", "reason": f"未拿到视频：{rec.get('result')}", "checks": []}
        s = verdict3.summarize(r)
        err = (rec.get("create") or {}).get("json") or (rec.get("last_poll") or {}).get("json")
        job["result"] = {"kind": "paid", **s, "details": {"upstream_error": json.dumps(err, ensure_ascii=False)[:600]}}
        return
    lp = (rec.get("last_poll") or {}).get("json") or {}
    meta = {"t_submit": rec["t_submit"], "t_done": rec.get("t_done"), "usage_tokens": (lp.get("usage") or {}).get("completion_tokens"),
            "resp_model": lp.get("model")}
    r = verify.verify(rec["file"], claim={"model": claim, "resolution": res, "ratio": "16:9", "duration": dur, "audio": True},
                      api_meta=meta)
    s = verdict3.summarize(r)
    d = details_of(r)
    d["api"] = {"resp_model": lp.get("model"), "latency_s": rec.get("latency_s"), "usage_tokens": meta["usage_tokens"]}
    job["result"] = {"kind": "paid", **s, "details": d}
    add_recent({"t": int(time.time()), "host": urlparse(base).hostname, "model": model, "claim": claim,
                "level": s["level"], "label": s["label"], "reason": s["reason"], "details": d})
    try:
        Path(rec["file"]).unlink()
    except OSError:
        pass


def run_upload(job, path, claim):
    r = verify.verify(path, claim=claim or None)
    s = verdict3.summarize(r)
    job["result"] = {"kind": "upload", **s, "details": details_of(r)}
    try:
        Path(path).unlink()
    except OSError:
        pass


# ---------------- 本站自动验货：每个完成的 Seedance 2.x 任务都下载出片判一次 ----------------
# monitor 每轮从库视图 vv_video_tasks 取新完成的视频任务（视图里没有 prompt、没有渠道密钥），
# POST 到内部接口 /api/auto；这里排队、下载、判定，结果追加到 /data/auto.jsonl，供 /api/stats 统计真货率。
AUTO_LOG = DATA / "auto.jsonl"
AUTO_Q = __import__("queue").Queue(maxsize=int(os.environ.get("VV_AUTO_QUEUE", "200")))
AUTO_SEEN, AUTO_LOCK = set(), threading.Lock()
AUTO_MAX_MB = int(os.environ.get("VV_AUTO_MAX_MB", "200"))
_CLAIM_RE = re.compile(r"seedance[-_ .]?2[-_ .]?(5|0)(?:[-_ .]?(fast|mini))?")


def claim_of(model):
    """站内模型名 → vfp 的宣称型号；不是 Seedance 2.x 返回 None（1.5 pro 等不计入真货率）。
    先按官方命名映射（doubao-/dreamina-seedance-2-5-260628），再兜底认中转站常见写法（seedance2.5、xx/seedance-2.0-fast）。"""
    from vfp import provenance
    # 站内名可能带线路后缀（seedance2.5/ql3）或前缀（xx/seedance-2.0-fast），逐段找型号
    segs = [x for x in (model or "").strip().lower().split("/") if x]
    # 超分版（seedance2.5-chaofen 等）是上游对成片二次放大重编码的产物，天然不带官方签名，不参与验货
    if any(k in (model or "").lower() for k in ("chaofen", "upscale", "超分")):
        return None
    for m in segs:
        c = provenance.normalize_model_name(m)
        if c in CLAIMS:
            return c
    m = next((x for x in segs if "seedance" in x), "")
    g = _CLAIM_RE.search(m)
    if not g:
        return None
    return "seedance-2.%s%s" % (g.group(1), "-" + g.group(2) if g.group(2) and g.group(1) == "0" else "")


def auto_records(since=0):
    out = []
    try:
        with open(AUTO_LOG, encoding="utf-8") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                # claim_of 规则收紧后（如超分版不再验货），历史里不再属于验货范围的记录不计入
                if r.get("t", 0) >= since and claim_of(r.get("model")):
                    out.append(r)
    except FileNotFoundError:
        pass
    # 同一任务重验过（判定规则更新后 recheck）以最后一条为准，不重复计数
    last = {}
    for i, r in enumerate(out):
        last[r.get("task_id") or ("#%d" % i)] = i
    return [r for i, r in enumerate(out) if last.get(r.get("task_id") or ("#%d" % i)) == i]


def auto_append(rec):
    with AUTO_LOCK:
        DATA.mkdir(parents=True, exist_ok=True)
        with open(AUTO_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def auto_check(item):
    """下载并判定一条；任何异常都记成 error（不计入真货率分母，但会显示出来）。"""
    rec = {"t": int(time.time()), "task_id": item["task_id"], "model": item["model"], "claim": item["claim"],
           "t_done": item.get("t_done")}
    dest = WORK / f"auto-{uuid.uuid4().hex}.mp4"
    try:
        check_url(item["url"], "视频地址")
        WORK.mkdir(parents=True, exist_ok=True)
        api.download(item["url"], dest, key=None, timeout=300)
        if dest.stat().st_size > AUTO_MAX_MB * 1048576:
            raise Refused("视频超过 %dMB，跳过" % AUTO_MAX_MB)
        claim = {"model": item["claim"]}
        for k in ("resolution", "ratio"):
            if item.get(k):
                claim[k] = item[k]
        if str(item.get("duration") or "").isdigit():
            claim["duration"] = int(item["duration"])
        if str(item.get("generate_audio") or "").lower() == "false":
            claim["audio"] = False          # 客户自己关了音轨，不能按「缺音轨」判可疑
        meta = {k: item[k] for k in ("t_submit", "t_done") if item.get(k)}
        if str(item.get("usage_tokens") or "").isdigit():
            meta["usage_tokens"] = int(item["usage_tokens"])
        r = verify.verify(str(dest), claim=claim, api_meta=meta, deep=False)
        s = verdict3.summarize(r)
        rec.update(level=s["level"], label=s["label"], verdict=s["verdict"], reason=s["reason"], details=details_of(r))
    except Refused as e:
        rec.update(level="error", label="未能验证", reason=str(e))
    except Exception as e:  # 下载过期（TOS 链接 24 小时失效）、网络错误等
        rec.update(level="error", label="未能验证", reason="下载或解析失败：%s" % type(e).__name__)
    finally:
        try:
            dest.unlink()
        except OSError:
            pass
    auto_append(rec)


def auto_worker():
    while True:
        item = AUTO_Q.get()
        try:
            auto_check(item)
        except Exception:
            traceback.print_exc()


def _bucket_start(ts, hourly):
    lt = time.localtime(ts)
    if hourly:
        return int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, lt.tm_hour, 0, 0, 0, 0, -1)))
    return int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)))


def auto_stats(days):
    """统计口径：按任务完成时间（没有就按核验时间）落桶；真实率 = 通过 /（通过 + 可疑 + 虚假），未能验证不进分母。"""
    now = time.time()
    hourly = days <= 1
    step = 3600 if hourly else 86400
    # 对齐到整点 / 当天 0 点：24 小时 = 含当前小时的 24 个小时桶；N 天 = 含今天的 N 个自然日
    first = _bucket_start(now, hourly) - (23 * 3600 if hourly else (days - 1) * 86400)
    first = _bucket_start(first + (0 if hourly else 7200), hourly)
    since = first
    recs = [r for r in auto_records(since - 86400) if (r.get("t_done") or r.get("t") or 0) >= since]
    cnt = {k: 0 for k in ("pass", "suspect", "fake", "error")}
    by_claim = {}
    buckets = {}
    b = first
    while b <= now:
        buckets[b] = {"t": b, "pass": 0, "suspect": 0, "fake": 0, "error": 0}
        b = _bucket_start(b + step + 7200, hourly) if not hourly else b + step   # 跨夏令时也落在当天 0 点
    for r in recs:
        lv = r.get("level", "error")
        cnt[lv] = cnt.get(lv, 0) + 1
        bc = by_claim.setdefault(r.get("claim") or "?", {"pass": 0, "suspect": 0, "fake": 0, "error": 0})
        bc[lv] = bc.get(lv, 0) + 1
        k = _bucket_start(r.get("t_done") or r.get("t") or now, hourly)
        if k in buckets:
            buckets[k][lv] = buckets[k].get(lv, 0) + 1
    series = []
    for k in sorted(buckets):
        x = buckets[k]
        lt = time.localtime(k)   # 标签按服务端时区（与分桶一致），前端不再自己换算
        x["label"] = time.strftime("%H:00", lt) if hourly else time.strftime("%m-%d", lt)
        x["full"] = time.strftime("%m-%d %H:00", lt) if hourly else time.strftime("%Y-%m-%d", lt)
        j = x["pass"] + x["suspect"] + x["fake"]
        x["judged"], x["rate"] = j, (round(100.0 * x["pass"] / j, 1) if j else None)
        series.append(x)
    judged = cnt["pass"] + cnt["suspect"] + cnt["fake"]
    rate = round(100.0 * cnt["pass"] / judged, 1) if judged else None
    models = []
    for claim, c in sorted(by_claim.items()):
        j = c["pass"] + c["suspect"] + c["fake"]
        models.append({"claim": claim, "judged": j, "pass": c["pass"], "suspect": c["suspect"], "fake": c["fake"],
                       "error": c["error"], "rate": round(100.0 * c["pass"] / j, 1) if j else None})
    latest = [{k: r.get(k) for k in ("t", "t_done", "model", "claim", "level", "label", "reason", "details")}
              for r in sorted(recs, key=lambda x: -(x.get("t_done") or x.get("t") or 0))[:100]]
    return {"days": days, "bucket": "hour" if hourly else "day", "judged": judged, "rate": rate, "counts": cnt,
            "by_claim": by_claim, "models": models, "series": series, "queue": AUTO_Q.qsize(), "latest": latest}


# ---------------- 登录校验：统计、上传核验只对控制台登录用户开放 ----------------
NEWAPI = os.environ.get("VV_NEWAPI_BASE", "http://new-api:3000").rstrip("/")
_AUTH_OK, _AUTH_LOCK = {}, threading.Lock()


def logged_in(headers):
    """用请求里的 Bearer 调 new-api /api/user/self；通过的 token 缓存 60 秒，避免每次都打 new-api。"""
    raw = (headers.get("Authorization") or "").strip()
    if not raw.lower().startswith("bearer ") or len(raw) > 4096 or "\n" in raw:
        return False
    now = time.time()
    with _AUTH_LOCK:
        if _AUTH_OK.get(raw, 0) > now:
            return True
    try:
        import urllib.request
        req = urllib.request.Request(NEWAPI + "/api/user/self", headers={"Authorization": raw, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=6) as r:
            ok = json.loads(r.read(1 << 20)).get("success") is True
    except Exception:
        ok = False
    if ok:
        with _AUTH_LOCK:
            if len(_AUTH_OK) > 2000:
                _AUTH_OK.clear()
            _AUTH_OK[raw] = now + 60
    return ok


def start(kind, ip, fn, *args):
    jid = uuid.uuid4().hex[:12]
    job = {"id": jid, "kind": kind, "status": "running", "t": time.time()}
    with LOCK:
        JOBS[jid] = job
        for k in [k for k, j in JOBS.items() if time.time() - j["t"] > 3600]:
            JOBS.pop(k, None)

    def wrap():
        try:
            fn(job, *args)
            job["status"] = "done"
        except Refused as e:
            job["status"], job["error"] = "error", str(e)
        except Exception as e:
            traceback.print_exc()
            job["status"], job["error"] = "error", f"内部错误：{type(e).__name__}"
        finally:
            if kind == "paid":
                PAID_SEM.release()
            with LOCK:
                ACTIVE_IP.pop((ip, kind), None)
    threading.Thread(target=wrap, daemon=True).start()
    return jid


class H(BaseHTTPRequestHandler):
    server_version = "vverify"

    def log_message(self, fmt, *a):  # 只记路径与状态码，不记请求体
        sys.stderr.write("[vverify] %s %s\n" % (self.command, self.path.split("?")[0]))

    def ip(self):
        return self.headers.get("X-Real-IP") or self.client_address[0]

    def forwarded(self):
        """经 nginx 进来的请求一定带 X-Real-IP（nginx 对 /vverify/ 总会设）；内部接口只收容器网络里直连的。"""
        return bool(self.headers.get("X-Real-IP") or self.headers.get("X-Forwarded-For"))

    def send(self, code, obj, ctype="application/json; charset=utf-8"):
        b = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.command == "POST" and code >= 400:
            # 出错时可能没读完请求体，连接不能复用（否则下个请求读到残留字节 → 501）
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/health":
            return self.send(200, {"ok": True, "jobs": len(JOBS)})
        if p in ("/console", "/console/"):
            # 页面在控制台里（/relay-console.js 渲染），这里只做旧链接跳转
            self.send_response(302)
            self.send_header("Location", "/dashboard/overview#vverify")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if p.startswith("/api/") and not p.startswith("/api/auto") and not logged_in(self.headers):
            return self.send(401, {"error": "请先登录控制台"})
        if p == "/api/recent":
            # 默认视图要简洁：同一站点+模型只留最新一条，附验证次数；任何一次判虚假/可疑就按最差的算
            rank = {"fake": 2, "suspect": 1, "pass": 0}
            grouped = {}
            for it in load_recent():
                g = grouped.get((it.get("host"), it.get("model")))
                if g is None:
                    grouped[(it.get("host"), it.get("model"))] = dict(it, runs=1)
                else:
                    g["runs"] += 1
                    if rank.get(it.get("level"), 1) > rank.get(g.get("level"), 1):
                        g.update({k: it[k] for k in ("level", "label", "reason", "details") if k in it})
            order = {"fake": 0, "suspect": 1, "pass": 2}
            items = sorted(grouped.values(), key=lambda x: (order.get(x.get("level"), 1), -x.get("t", 0)))[:40]
            cnt = {k: sum(1 for i in items if i.get("level") == k) for k in ("pass", "suspect", "fake")}
            return self.send(200, {"items": items, "counts": cnt})
        if p == "/api/stats":
            q = dict(x.split("=", 1) for x in self.path.partition("?")[2].split("&") if "=" in x)
            days = int(q["days"]) if q.get("days", "").isdigit() and 1 <= int(q["days"]) <= 90 else 7
            return self.send(200, auto_stats(days))
        if p == "/api/auto/alerts":
            if self.forwarded():
                return self.send(404, {"error": "not found"})
            q = dict(x.split("=", 1) for x in self.path.partition("?")[2].split("&") if "=" in x)
            since = int(q["after"]) if q.get("after", "").isdigit() else int(time.time()) - 3600
            return self.send(200, {"items": [{k: r.get(k) for k in ("t", "task_id", "model", "claim", "level", "reason")}
                                             for r in auto_records(since + 1) if r.get("level") == "fake"]})
        m = re.fullmatch(r"/api/jobs/([0-9a-f]{12})", p)
        if m:
            j = JOBS.get(m.group(1))
            return self.send(200 if j else 404, {k: v for k, v in (j or {"error": "任务不存在或已过期"}).items() if k != "t"})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            ip = self.ip()
            if self.path in ("/api/upload", "/api/jobs") and not logged_in(self.headers):
                return self.send(401, {"error": "请先登录控制台"})
            if self.path == "/api/upload":
                if n <= 0 or n > MAX_UPLOAD:
                    return self.send(413, {"error": f"视频为空或超过 {MAX_UPLOAD // 1048576}MB"})
                if (ip, "upload") in ACTIVE_IP:
                    return self.send(429, {"error": "上一个视频还在分析"})
                claim = json.loads(self.headers.get("X-Claim") or "{}")
                claim = {k: v for k, v in claim.items() if k in ("model", "resolution", "ratio", "duration") and v}
                if claim.get("model") and claim["model"] not in CLAIMS:
                    return self.send(400, {"error": "宣称型号不在支持范围"})
                if "duration" in claim:
                    claim["duration"] = int(claim["duration"])
                WORK.mkdir(parents=True, exist_ok=True)
                dest = WORK / f"up-{uuid.uuid4().hex}.mp4"
                with open(dest, "wb") as f:
                    left = n
                    while left > 0:
                        chunk = self.rfile.read(min(1 << 20, left))
                        if not chunk:
                            break
                        f.write(chunk); left -= len(chunk)
                ACTIVE_IP[(ip, "upload")] = 1
                return self.send(200, {"job_id": start("upload", ip, run_upload, dest, claim)})
            if self.path == "/api/auto":
                # 内部接口：monitor 推送新完成的视频任务。公网经 nginx 来的一律当不存在
                if self.forwarded() or not 0 < n < 20000:
                    return self.send(404, {"error": "not found"})
                b = json.loads(self.rfile.read(n))
                tid, url = str(b.get("task_id") or "")[:191], str(b.get("url") or "")
                claim = claim_of(b.get("model"))
                if not tid or not url:
                    return self.send(400, {"error": "缺 task_id 或 url"})
                if not claim:
                    return self.send(200, {"queued": False, "skip": "不是 Seedance 2.x"})
                with AUTO_LOCK:
                    if tid in AUTO_SEEN and not b.get("recheck"):
                        return self.send(200, {"queued": False, "skip": "已验过"})
                    AUTO_SEEN.add(tid)
                item = {k: b.get(k) for k in ("t_submit", "t_done", "resolution", "ratio", "duration", "usage_tokens", "generate_audio")}
                item.update(task_id=tid, url=url, model=str(b.get("model"))[:80], claim=claim)
                try:
                    AUTO_Q.put_nowait(item)
                except Exception:
                    with AUTO_LOCK:
                        AUTO_SEEN.discard(tid)
                    return self.send(503, {"error": "验货队列已满"})
                return self.send(200, {"queued": True, "claim": claim})
            if self.path != "/api/jobs":
                return self.send(404, {"error": "not found"})
            if not (self.headers.get("Content-Type") or "").startswith("application/json") or not 0 < n < 20000:
                return self.send(415, {"error": "需要 JSON"})
            b = json.loads(self.rfile.read(n))
            mode, base, key = b.get("mode"), (b.get("base") or "").strip().rstrip("/"), (b.get("key") or "").strip()
            model = (b.get("model") or "").strip()[:80]
            if not base or not key or len(key) > 300:
                return self.send(400, {"error": "请填写站点地址和 API Key"})
            check_url(base, "站点地址")
            if mode == "probe":
                if (ip, "probe") in ACTIVE_IP:
                    return self.send(429, {"error": "上一个探测还没结束"})
                ACTIVE_IP[(ip, "probe")] = 1
                models = [m.strip() for m in model.split(",") if m.strip()][:6]
                return self.send(200, {"job_id": start("probe", ip, run_probe, base, key, models)})
            if mode == "paid":
                if b.get("confirm") is not True:
                    return self.send(400, {"error": "出片验证会在你的账户扣费，请勾选确认"})
                claim = b.get("claim")
                if claim not in CLAIMS or not model:
                    return self.send(400, {"error": "请填写模型名并选择宣称型号"})
                res = b.get("resolution") if b.get("resolution") in ("480p", "720p") else "480p"
                if (ip, "paid") in ACTIVE_IP:
                    return self.send(429, {"error": "你已有一个出片验证在进行"})
                if not PAID_SEM.acquire(blocking=False):
                    return self.send(429, {"error": "验证服务繁忙，请稍后再试"})
                ACTIVE_IP[(ip, "paid")] = 1
                return self.send(200, {"job_id": start("paid", ip, run_paid, base, key, model, claim, res, 4)})
            self.send(400, {"error": "未知模式"})
        except Refused as e:
            self.send(400, {"error": str(e)})
        except Exception as e:
            traceback.print_exc()
            self.send(500, {"error": f"内部错误：{type(e).__name__}"})


if __name__ == "__main__":
    port = int(os.environ.get("VV_PORT", "8094"))
    # 判过的不再判；上次没验成（error）的允许 monitor 重推时再试一次
    AUTO_SEEN.update(r.get("task_id") for r in auto_records() if r.get("task_id") and r.get("level") != "error")
    for _ in range(int(os.environ.get("VV_AUTO_WORKERS", "1"))):
        threading.Thread(target=auto_worker, daemon=True).start()
    print(f"vverify on :{port}（自动验货已验 {len(AUTO_SEEN)} 条）", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
