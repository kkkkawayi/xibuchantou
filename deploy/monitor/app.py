#!/usr/bin/env python3
"""巡检与告警服务。

三件事：
  1. 探活：nginx / gate / new-api / invoice / postgres / redis
  2. 业务异常：渠道大面积失败、单客户爆量、余额被透支成负数
  3. 登录暴破封禁：扫 nginx 访问日志，10 分钟内同一 IP 登录失败/被限流 > N 次 → 拉黑 30 分钟

告警走企业微信群机器人 webhook（也支持任意兼容 {"text":...} 的 webhook）。
每类告警有冷却时间，不会刷屏。

全只用标准库；数据库查询走 psql 子进程（镜像里装了 postgresql-client）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ext  # noqa: E402  算力页 / 排行榜 / 入驻 / 管理员统计等扩展接口
import taskids  # noqa: E402  任务 ID 对账：使用日志补官方任务 ID、闸门查 task_ ↔ cgt-
import asset  # noqa: E402  素材库 + 火山原生视频任务路径（nginx 把 /v1/api/asset、/api/v3/contents/generations/tasks 转到这里）
import agentprice  # noqa: E402  代理价：价格页 / 模型列表去掉「~agent」名、代理看自己的价、代理价目录
import compliance  # noqa: E402  Prompt 合规预检与改写助手（/public/compliance/*、/internal/compliance/suggest）

WEBHOOK = os.environ.get("WECOM_WEBHOOK_URL", "").strip()
COOLDOWN = int(os.environ.get("ALERT_COOLDOWN_SECONDS", "900"))
INTERVAL = int(os.environ.get("CHECK_INTERVAL_SECONDS", "60"))

PGHOST = os.environ.get("PGHOST", "postgres")
PGUSER = os.environ.get("PGUSER", "staff_ro")
PGDB = os.environ.get("PGDB", "relay")
PGPASSWORD = os.environ.get("PGPASSWORD", "")

TARGETS = {
    "new-api": os.environ.get("HEALTH_NEWAPI", "http://new-api:3000/api/status"),
    "gate": os.environ.get("HEALTH_GATE", "http://gate:8080/gate/readyz"),
    "invoice": os.environ.get("HEALTH_INVOICE", "http://invoice:8091/health"),
    "main-site": os.environ.get("HEALTH_SITE", "http://nginx:8088/"),
}

# 阈值
CHANNEL_FAIL_RATIO = float(os.environ.get("CHANNEL_FAIL_RATIO", "0.3"))   # 单渠道 10 分钟失败率
CHANNEL_FAIL_MIN = int(os.environ.get("CHANNEL_FAIL_MIN", "20"))          # 且样本数 ≥20
USER_BURST_5MIN = int(os.environ.get("USER_BURST_5MIN", "2000"))          # 单客户 5 分钟调用数
NEGATIVE_QUOTA_ALERT = float(os.environ.get("NEGATIVE_QUOTA_ALERT", "3.65"))  # 透支超过多少元告警（原 0.5 美元 ≈ 3.65 元）

LOGIN_FAIL_WINDOW = int(os.environ.get("BAN_WINDOW_SECONDS", "600"))
LOGIN_FAIL_LIMIT = int(os.environ.get("BAN_FAIL_LIMIT", "20"))
BAN_SECONDS = int(os.environ.get("BAN_SECONDS", "1800"))
NGINX_LOG = os.environ.get("NGINX_ACCESS_LOG", "/logs/access.log")
BAN_FILE = os.environ.get("BAN_FILE", "")      # 与 nginx 共享的 map 文件
BAN_ENABLED = bool(BAN_FILE)

# 视频自动验货：把新完成的 Seedance 任务推给 vverify。出片链接（火山 TOS 签名）24 小时过期，只推这个窗口内的
VVERIFY_URL = os.environ.get("VVERIFY_URL", "http://vverify:8094").rstrip("/")
VIDEO_WINDOW = int(os.environ.get("VIDEO_VERIFY_WINDOW_SECONDS", "86400"))

# 永远不封这些网段：内网、回环、以及 Docker Desktop 的宿主网关。
# 生产上如果前面挂了 CDN/反代，真实客户端 IP 也可能是内网地址，所以这一步是必须的。
BAN_ALLOW_PREFIXES = tuple(
    x.strip() for x in os.environ.get(
        "BAN_ALLOW_PREFIXES",
        "10.,172.16.,172.17.,172.18.,172.19.,172.20.,172.21.,172.22.,172.23.,172.24.,172.25.,"
        "172.26.,172.27.,172.28.,172.29.,172.30.,172.31.,192.168.,127.,::1").split(",") if x.strip()
)


def ban_allowed(ip):
    return not ip.startswith(BAN_ALLOW_PREFIXES)


_last_sent: dict[str, float] = {}
_state = {"ok": True, "last": {}, "bans": {}, "checked_at": 0}
_lock = threading.Lock()


def psql(sql, timeout=15):
    """只读查询，返回行列表（每行是 list[str]）。"""
    cmd = ["psql", "-h", PGHOST, "-U", PGUSER, "-d", PGDB, "-At", "-F", "\t", "-v", "ON_ERROR_STOP=1",
           "--no-psqlrc", "-c", sql]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "PGPASSWORD": PGPASSWORD})
        if p.returncode != 0:
            return None
        return [ln.split("\t") for ln in p.stdout.strip().splitlines() if ln]
    except Exception:
        return None


def notify(title, body, key=None):
    key = key or title
    with _lock:
        if time.time() - _last_sent.get(key, 0) < COOLDOWN:
            return
        _last_sent[key] = time.time()
    text = "【%s】%s" % (os.environ.get("SITE_NAME", "中转站"), title)
    if body:
        text += "\n" + body
    print("[alert] %s" % text.replace("\n", " | "), flush=True)
    if not WEBHOOK:
        return
    payload = {"msgtype": "text", "text": {"content": text}}
    try:
        req = urllib.request.Request(WEBHOOK, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=8).read()
    except Exception as e:  # noqa: BLE001
        print("[alert] 推送失败：%s" % e, flush=True)


def probe(url, timeout=5):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            body = r.read(4096)
            return r.status < 500, "%s %s" % (r.status, body[:120])
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:120]


# ---------------- 巡检项 ----------------

def check_health():
    bad = []
    for name, url in TARGETS.items():
        ok, detail = probe(url)
        _state["last"][name] = {"ok": ok, "detail": detail}
        if not ok:
            bad.append("%s：%s" % (name, detail))
    _state["ok"] = not bad
    if bad:
        notify("服务不可用", "\n".join(bad), key="health")
    return not bad


def check_channels():
    """渠道失败率：lasт 10 分钟的消耗日志里，错误占比过高就告警。"""
    rows = psql("""
        SELECT channel_id,
               count(*) FILTER (WHERE type = 5) AS errs,
               count(*) AS total
        FROM logs
        WHERE created_at > extract(epoch from now())::bigint - 600
        GROUP BY channel_id
        HAVING count(*) >= %d
    """ % CHANNEL_FAIL_MIN)
    if rows is None:
        return
    for ch, errs, total in rows:
        e, t = int(errs), int(total)
        if t and e / t >= CHANNEL_FAIL_RATIO:
            notify("渠道失败率过高",
                   "渠道 #%s：10 分钟内 %d/%d 失败（%.0f%%）" % (ch, e, t, 100.0 * e / t),
                   key="channel-%s" % ch)


def check_burst():
    rows = psql("""
        SELECT username, count(*) AS n
        FROM logs
        WHERE created_at > extract(epoch from now())::bigint - 300
        GROUP BY username
        HAVING count(*) > %d
        ORDER BY n DESC LIMIT 5
    """ % USER_BURST_5MIN)
    for r in rows or []:
        notify("单客户请求量异常",
               "用户 %s 5 分钟内 %s 次调用，确认是否为正常业务或 Key 外泄" % (r[0], r[1]),
               key="burst-%s" % r[0])


def check_overdraft():
    rows = psql("SELECT id, username, quota FROM users WHERE quota < 0 ORDER BY quota LIMIT 10")
    if not rows:
        return
    qpu = float(os.environ.get("QUOTA_PER_UNIT", "500000") or 500000)
    lines = []
    for uid, name, q in rows:
        yuan = abs(int(q)) / qpu
        if yuan >= NEGATIVE_QUOTA_ALERT:
            lines.append("#%s %s 透支 %.2f 元" % (uid, name, yuan))
    if lines:
        notify("出现透支账户", "\n".join(lines[:5]), key="overdraft")


# ---------------- 登录暴破封禁 ----------------

_fail_win: dict[str, deque] = defaultdict(deque)
_banned: dict[str, float] = {}


def write_ban_file():
    if not BAN_ENABLED:
        return
    lines = ["# 由 monitor 自动生成，勿手改"]
    now = time.time()
    for ip, until in list(_banned.items()):
        if until > now:
            lines.append("%s 1;" % ip)
        else:
            _banned.pop(ip, None)
    try:
        with open(BAN_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError as e:
        print("[monitor] 写封禁名单失败：%s" % e, flush=True)
        return
    # nginx 与 monitor 共享 pid 命名空间时，直接给 master 发 HUP 让它重读配置
    try:
        os.kill(1, 1)  # SIGHUP
    except Exception:
        pass


def tail_logins():
    """扫描 nginx 访问日志里的登录失败。日志可能被 rotate，处理不了就跳过。"""
    if not os.path.exists(NGINX_LOG):
        return
    try:
        size = os.path.getsize(NGINX_LOG)
        with open(NGINX_LOG, "r", encoding="utf-8", errors="replace") as f:
            f.seek(max(0, size - 2_000_000))
            for line in f:
                m = re.match(r'^(\S+).*"(POST|GET) /api/user/login[^"]*" (401|403|429) ', line)
                if not m:
                    continue
                ip, code = m.group(1), m.group(3)
                dq = _fail_win[ip]
                now = time.time()
                dq.append(now)
                while dq and now - dq[0] > LOGIN_FAIL_WINDOW:
                    dq.popleft()
                if len(dq) >= LOGIN_FAIL_LIMIT and ip not in _banned and ban_allowed(ip):
                    _banned[ip] = now + BAN_SECONDS
                    _fail_win[ip].clear()
                    notify("封禁可疑 IP",
                           "%s 在 %d 分钟内登录失败 %d 次，已封禁 %d 分钟"
                           % (ip, LOGIN_FAIL_WINDOW // 60, LOGIN_FAIL_LIMIT, BAN_SECONDS // 60),
                           key="ban-%s" % ip)
    except Exception:
        return


_video = {"seen": 0, "alert_after": int(time.time()), "pushed": 0, "error": ""}
# 已推过的任务 {task_id: finish_time}。不能按 id 游标：id 按提交顺序分配，并发提交的视频完成顺序不定，
# 先提交后完成的任务 id 小于已推过的，会被游标永远跳过（2026-11-08 实测 Seedance 2.0 漏验）。
_video_seen = {}


def _post_json(url, obj, timeout=10):
    req = urllib.request.Request(url, data=json.dumps(obj).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def check_video():
    """每轮把新完成的 Seedance 视频任务推给 vverify 验货；有判「虚假」的就告警。
    读的是库视图 vv_video_tasks（没有 prompt、没有渠道密钥），视图不存在时安静跳过。"""
    if not VVERIFY_URL:
        return
    since = int(time.time()) - VIDEO_WINDOW
    # 每轮扫整个窗口、按 task_id 去重；取最近 500 条再按完成时间正序推，每轮最多推 50 条（没推的下轮再推）
    sql = ("SELECT * FROM (SELECT id, task_id, model, result_url, submit_time, finish_time, resolution, ratio, duration, "
           "usage_tokens, %s FROM vv_video_tasks WHERE finish_time >= %d AND result_url IS NOT NULL "
           "ORDER BY finish_time DESC, id DESC LIMIT 500) t ORDER BY finish_time, id")
    rows = psql(sql % ("generate_audio", since))
    if rows is None:   # 老版本视图没有 generate_audio 列（gate-db-init 重跑后就有）
        rows = psql(sql % ("NULL", since))
    if rows is None:
        _video["error"] = "视图 vv_video_tasks 不可读"
        return
    _video["error"] = ""
    for tid in [k for k, t_done in _video_seen.items() if t_done < since]:
        del _video_seen[tid]
    pushed = 0
    for r in rows:
        rid, tid, model, url, t_sub, t_done, res, ratio, dur, usage, audio = (r + [""] * 11)[:11]
        if tid in _video_seen:
            continue
        if pushed >= 50:
            break
        try:
            _post_json(VVERIFY_URL + "/api/auto", {
                "task_id": tid, "model": model, "url": url.replace("\\u0026", "&"),
                "t_submit": int(t_sub or 0) or None, "t_done": int(t_done or 0) or None,
                "resolution": res or None, "ratio": ratio or None, "duration": dur or None,
                "usage_tokens": usage or None, "generate_audio": audio or None})
            _video["pushed"] += 1
            pushed += 1
        except Exception as e:  # noqa: BLE001  vverify 暂时不在：这条下轮再推
            _video["error"] = "推送 vverify 失败：%s" % str(e)[:80]
            break
        _video_seen[tid] = int(t_done or 0) or int(time.time())
    _video["seen"] = len(_video_seen)
    try:
        with urllib.request.urlopen("%s/api/auto/alerts?after=%d" % (VVERIFY_URL, _video["alert_after"]),
                                    timeout=8) as resp:
            fakes = json.loads(resp.read()).get("items", [])
    except Exception:  # noqa: BLE001
        return
    for f in fakes:
        _video["alert_after"] = max(_video["alert_after"], int(f.get("t") or 0))
        notify("视频验货：发现虚假出片",
               "任务 %s 宣称 %s（站内模型 %s）：%s" % (f.get("task_id"), f.get("claim"), f.get("model"), f.get("reason")),
               key="vv-fake-%s" % f.get("task_id"))


def loop():
    while True:
        try:
            check_health()
            check_channels()
            check_burst()
            check_overdraft()
            tail_logins()
            write_ban_file()
            check_video()
        except Exception as e:  # noqa: BLE001
            print("[monitor] 巡检异常：%s" % e, flush=True)
        _state["checked_at"] = int(time.time())
        _state["bans"] = {k: int(v) for k, v in _banned.items()}
        time.sleep(INTERVAL)


# ---------------- 首页公开统计（只有聚合数，营销站 nginx 只转发 /public/ 前缀） ----------------

PERIODS = {"day": 86400, "week": 7 * 86400, "month": 30 * 86400, "year": 365 * 86400}
_pub_cache = {}


def _cached(key, ttl, fn):
    hit = _pub_cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    if val is not None:
        _pub_cache[key] = (time.time(), val)
    return val


def public_rankings(period):
    """按模型（去掉 /线路 后缀）统计调用 tokens 与次数：本期 + 上一期（算排名变化与增长率）。"""
    span = PERIODS.get(period, PERIODS["week"])
    now = int(time.time())

    def window(a, b):
        rows = psql("SELECT regexp_replace(split_part(model_name, '/', 1), '~agent$', ''), coalesce(sum(prompt_tokens + completion_tokens), 0), count(*) "
                    "FROM logs WHERE type = 2 AND created_at >= %d AND created_at < %d AND model_name <> '' "
                    "GROUP BY 1" % (a, b), timeout=30)
        if rows is None:
            return None
        return {r[0]: {"tokens": int(r[1] or 0), "calls": int(r[2] or 0)} for r in rows if len(r) >= 3}

    def run():
        cur, prev = window(now - span, now), window(now - 2 * span, now - span)
        if cur is None or prev is None:
            return None
        return {"period": period, "generated_at": now, "current": cur, "previous": prev}
    return _cached("rank:" + period, 300, run)


def public_perf():
    """近 24 小时每个模型的成功率与平均耗时（秒）。"""
    def run():
        rows = psql("SELECT regexp_replace(split_part(model_name, '/', 1), '~agent$', ''), "
                    "count(*) FILTER (WHERE type = 2), count(*) FILTER (WHERE type = 5), "
                    "coalesce(avg(use_time) FILTER (WHERE type = 2), 0) "
                    "FROM logs WHERE type IN (2, 5) AND created_at >= %d AND model_name <> '' GROUP BY 1"
                    % (int(time.time()) - 86400), timeout=30)
        if rows is None:
            return None
        out = {}
        for r in rows:
            if len(r) < 4:
                continue
            ok, bad = int(r[1] or 0), int(r[2] or 0)
            if ok + bad:
                out[r[0]] = {"calls": ok + bad, "success_rate": round(100.0 * ok / (ok + bad), 2),
                             "avg_seconds": round(float(r[3] or 0), 2)}
        return {"generated_at": int(time.time()), "models": out}
    return _cached("perf", 300, run)


NEWAPI_BASE = os.environ.get("NEWAPI_BASE", "http://new-api:3000")


# ---------------- 供应商管理（控制台管理员页）用的按渠道统计：只给 new-api 管理员（role ≥ 10） ----------------
_ADMIN_OK, _ADMIN_LOCK = {}, threading.Lock()


def is_admin(headers):
    """用请求里的 Bearer + New-Api-User 调 new-api /api/user/self，角色 ≥ 10 才放行；结果缓存 60 秒。"""
    auth = (headers.get("Authorization") or "").strip()
    uid = (headers.get("New-Api-User") or "").strip()
    if not auth.lower().startswith("bearer ") or len(auth) > 4096 or "\n" in auth or (uid and not uid.isdigit()):
        return False
    key = auth + "|" + uid
    now = time.time()
    with _ADMIN_LOCK:
        if _ADMIN_OK.get(key, 0) > now:
            return True
    try:
        import urllib.request
        h = {"Authorization": auth, "Accept": "application/json"}
        if uid:
            h["New-Api-User"] = uid
        with urllib.request.urlopen(urllib.request.Request(NEWAPI_BASE + "/api/user/self", headers=h), timeout=6) as r:
            d = json.loads(r.read(1 << 20))
        ok = d.get("success") is True and int((d.get("data") or {}).get("role") or 0) >= 10
    except Exception:
        ok = False
    if ok:
        with _ADMIN_LOCK:
            if len(_ADMIN_OK) > 500:
                _ADMIN_OK.clear()
            _ADMIN_OK[key] = now + 60
    return ok


_SELF_OK, _SELF_LOCK = {}, threading.Lock()


def current_user(headers):
    """用请求里的 Bearer + New-Api-User 调 new-api /api/user/self，返回当前登录用户（缓存 60 秒）；未登录返回 None。
    用户 id 只取 new-api 的应答，不信请求头。"""
    auth = (headers.get("Authorization") or "").strip()
    uid = (headers.get("New-Api-User") or "").strip()
    if not auth.lower().startswith("bearer ") or len(auth) > 4096 or "\n" in auth or (uid and not uid.isdigit()):
        return None
    key = auth + "|" + uid
    now = time.time()
    with _SELF_LOCK:
        hit = _SELF_OK.get(key)
        if hit and hit[0] > now:
            return hit[1]
    try:
        h = {"Authorization": auth, "Accept": "application/json"}
        if uid:
            h["New-Api-User"] = uid
        with urllib.request.urlopen(urllib.request.Request(NEWAPI_BASE + "/api/user/self", headers=h), timeout=6) as r:
            d = json.loads(r.read(1 << 20))
        me = d.get("data") if d.get("success") is True else None
    except Exception:
        me = None
    if not me or not str(me.get("id") or "").isdigit():
        return None
    with _SELF_LOCK:
        if len(_SELF_OK) > 500:
            _SELF_OK.clear()
        _SELF_OK[key] = (now + 60, me)
    return me


def aff_customers(uid):
    """分销「客户管理」：当前用户邀请来的用户（users.inviter_id = 本人），带累计充值、消耗、请求数、注册与最近登录时间。
    只返回经营所需字段，不返回邮箱、余额等。"""
    uid = int(uid)

    def run():
        rows = psql("SELECT u.id, u.username, coalesce(u.display_name, ''), coalesce(u.created_at, 0), coalesce(u.last_login_at, 0), "
                    "coalesce(u.used_quota, 0), coalesce(u.request_count, 0), "
                    "coalesce((SELECT sum(t.money) FROM top_ups t WHERE t.user_id = u.id AND t.status = 'success'), 0), "
                    "coalesce((SELECT count(*) FROM top_ups t WHERE t.user_id = u.id AND t.status = 'success'), 0) "
                    "FROM users u WHERE u.inviter_id = %d AND u.deleted_at IS NULL ORDER BY u.id DESC LIMIT 2000" % uid, timeout=20)
        if rows is None:
            return None
        out = []
        for r in rows:
            if len(r) < 9 or not r[0].isdigit():
                continue
            out.append({"id": int(r[0]), "username": r[1], "display_name": r[2], "created_at": int(float(r[3] or 0)),
                        "last_login_at": int(float(r[4] or 0)), "used_quota": int(float(r[5] or 0)),
                        "request_count": int(float(r[6] or 0)), "topup_money": round(float(r[7] or 0), 2),
                        "topup_count": int(float(r[8] or 0))})
        return {"generated_at": int(time.time()), "customers": out}
    return _cached("aff-%d" % uid, 30, run)


def channel_stats(days):
    """近 N 天每个渠道的成功/失败次数、消耗额度、平均耗时、最后调用时间（渠道→供应商的归类在浏览器里按 tag 做）。"""
    days = days if days in (1, 7, 30) else 1

    def run():
        rows = psql("SELECT channel_id, count(*) FILTER (WHERE type = 2), count(*) FILTER (WHERE type = 5), "
                    "coalesce(sum(quota) FILTER (WHERE type = 2), 0), coalesce(avg(use_time) FILTER (WHERE type = 2), 0), "
                    "max(created_at) FROM logs WHERE type IN (2, 5) AND created_at >= %d GROUP BY 1"
                    % (int(time.time()) - days * 86400), timeout=30)
        if rows is None:
            return None
        out = {}
        for r in rows:
            if len(r) < 6 or not r[0].isdigit():
                continue
            out[r[0]] = {"ok": int(r[1] or 0), "fail": int(r[2] or 0), "quota": int(float(r[3] or 0)),
                         "avg_seconds": round(float(r[4] or 0), 2), "last_at": int(r[5] or 0)}
        return {"generated_at": int(time.time()), "days": days, "channels": out}
    return _cached("chstats-%d" % days, 60, run)


def native_rankings(query):
    """代理 new-api 的 /api/rankings：去掉没有厂商归属的模型（测试用的 mock 等），「模型/线路」并回模型名，
    重算排名、份额与厂商榜。new-api 返回的其余字段原样保留。"""
    def run():
        with urllib.request.urlopen("%s/api/rankings?%s" % (NEWAPI_BASE, query), timeout=15) as r:
            body = json.loads(r.read())
        d = body.get("data") or {}
        merged, order = {}, []
        for m in d.get("models") or []:
            if (m.get("vendor") or "Unknown") == "Unknown":
                continue
            name = (m.get("model_name") or "").split("/")[0]
            name = name[:-len("~agent")] if name.endswith("~agent") else name   # 代理价名（见 agentprice.py）并回原模型
            cur = merged.get(name)
            if not cur:
                cur = dict(m, model_name=name, total_tokens=0)
                merged[name] = cur
                order.append(name)
            cur["total_tokens"] += int(m.get("total_tokens") or 0)
        models = sorted(merged.values(), key=lambda x: -x["total_tokens"])
        total = float(sum(x["total_tokens"] for x in models)) or 1.0
        for i, x in enumerate(models):
            x["rank"] = i + 1
            x["share"] = round(x["total_tokens"] / total, 4)
        d["models"] = models
        vend = {}
        for x in models:
            v = vend.setdefault(x["vendor"], {"vendor": x["vendor"], "vendor_icon": x.get("vendor_icon"), "total_tokens": 0,
                                               "models_count": 0, "top_model": x["model_name"], "growth_pct": x.get("growth_pct", 0)})
            v["total_tokens"] += x["total_tokens"]
            v["models_count"] += 1
        vendors = sorted(vend.values(), key=lambda v: -v["total_tokens"])
        for i, v in enumerate(vendors):
            v["rank"] = i + 1
            v["share"] = round(v["total_tokens"] / total, 4)
        d["vendors"] = vendors
        for key in ("top_movers", "top_droppers"):
            seen, keep = set(), []
            for m in d.get(key) or []:
                if (m.get("vendor") or "Unknown") == "Unknown":
                    continue
                n = (m.get("model_name") or "").split("/")[0]
                n = n[:-len("~agent")] if n.endswith("~agent") else n
                if n not in seen:
                    seen.add(n)
                    keep.append(dict(m, model_name=n))
            d[key] = keep
        for key, field in (("models_history", "model"), ("vendor_share_history", "vendor")):
            hist = d.get(key) or {}
            pts, idx = [], {}
            for p in hist.get("points") or []:
                if (p.get("vendor") or "Unknown") == "Unknown":
                    continue
                if field == "model":
                    p = dict(p, model=(p.get("model") or "").split("/")[0])
                k = (p.get("ts"), p.get(field))
                if k in idx:
                    pts[idx[k]]["tokens"] = pts[idx[k]].get("tokens", 0) + (p.get("tokens") or 0)
                else:
                    idx[k] = len(pts)
                    pts.append(p)
            if field == "vendor":
                by_ts = {}
                for p in pts:
                    by_ts[p.get("ts")] = by_ts.get(p.get("ts"), 0) + (p.get("tokens") or 0)
                for p in pts:
                    p["share"] = round((p.get("tokens") or 0) / (by_ts.get(p.get("ts")) or 1), 4)
            hist["points"] = pts
            d[key] = hist
        body["data"] = d
        return body
    try:
        return _cached("native:" + query, 60, run)
    except Exception:
        return None


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        return

    def _tokenx(self, method):
        """令牌接口（nginx 把 /api/token/、/api/token/<id> 转到 /public/tokenx/…）：代理的模型限制补代理价名（见 agentprice.py）"""
        from urllib.parse import urlparse
        u = urlparse(self.path)
        sub = u.path[len("/public/tokenx"):].lstrip("/")
        if sub and not sub.isdigit():
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if 0 < n <= (1 << 20) else b""
        code, out, ctype = agentprice.proxy_token(method, sub, u.query, self.headers, raw)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_PUT(self):
        if self.path.startswith("/public/tokenx"):
            return self._tokenx("PUT")
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path.startswith("/public/tokenx"):
            return self._tokenx("GET")
        if self.path.startswith("/health"):
            body = json.dumps({"ok": _state["ok"], "checked_at": _state["checked_at"],
                               "targets": _state["last"], "bans": _state["bans"], "video_verify": _video},
                              ensure_ascii=False).encode()
            self.send_response(200 if _state["ok"] else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/internal/task-upstream") or self.path.startswith("/internal/task-local"):
            # 内网接口（nginx 不转发 /internal/）：闸门查本站任务 ID 与官方任务 ID 的对应
            from urllib.parse import urlparse, parse_qs
            u = urlparse(self.path)
            body = json.dumps(taskids.internal(u.path, parse_qs(u.query)) or {}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith(("/public/pricingx", "/public/usermodelsx", "/public/catalog-agent", "/public/admin/agents")):
            # 代理价（见 agentprice.py）：nginx 把 /api/pricing、/api/user/models 转到 pricingx / usermodelsx
            from urllib.parse import urlparse
            u = urlparse(self.path)
            if u.path == "/public/pricingx":
                code, obj = agentprice.proxy_pricing(u.query, self.headers)
            elif u.path == "/public/usermodelsx":
                code, obj = agentprice.proxy_user_models(u.query, self.headers)
            elif u.path == "/public/catalog-agent":
                code, obj = agentprice.catalog_agent(self.headers)
            elif u.path == "/public/admin/agents":
                if not is_admin(self.headers):
                    code, obj = 401, {"success": False, "message": "需要管理员登录"}
                else:
                    data = agentprice.admin_agents()
                    code, obj = (200, {"success": True, "data": data}) if data is not None else (503, {"success": False, "message": "暂时查不到"})
            else:
                code, obj = 404, {"success": False}
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/public/logx/"):
            # 控制台使用日志（nginx 把 /api/log/self、/api/log/ 转到这里）：转给 new-api 后补任务 ID
            from urllib.parse import urlparse
            u = urlparse(self.path)
            kind = {"/public/logx/self": "self", "/public/logx/all": "all"}.get(u.path)
            code, obj = taskids.proxy_logs(kind, u.query, self.headers) if kind else (404, {"success": False})
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/internal/asset-owned"):
            # 内网接口（nginx 不转发 /internal/）：闸门查视频请求里的 asset:// 素材是不是本人的
            from urllib.parse import urlparse, parse_qs
            body = json.dumps(asset.internal_owned(parse_qs(urlparse(self.path).query))).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/internal/asset-urls"):
            # 内网接口（nginx 不转发 /internal/）：把本人 ACTIVE 素材换成上游签名 URL，
            # 供闸门把 asset://ID 改写成 URL（多上游 key 时素材归属按 key 隔离）
            from urllib.parse import urlparse, parse_qs
            body = json.dumps(asset.internal_urls(parse_qs(urlparse(self.path).query)), ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/internal/image-result"):
            # 内网接口（nginx 不转发 /internal/）：闸门取回 /v1/images/generations 的结果索引（见 asset.image_result_get）
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            code, obj = asset.image_result_get((q.get("rid") or [""])[0])
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/public/files/"):
            self._serve_file(head=False)
            return
        if self.path.startswith("/internal/account-exists"):
            # 内网接口（nginx 不转发 /internal/）：注册网关 sms 查这个手机号 / 邮箱是否已被老账号用作用户名或邮箱，
            # 防止新账号的用户名撞上老账号的邮箱（new-api 登录按「用户名或邮箱」匹配，撞了两边都登不上）
            from urllib.parse import urlparse, parse_qs
            name = ((parse_qs(urlparse(self.path).query).get("name") or [""])[0]).strip().lower()
            valid = re.fullmatch(r"[a-z0-9._%+@-]{1,100}", name) is not None
            rows = psql("SELECT count(*) FROM users WHERE lower(username) = '%s' OR lower(email) = '%s'" % (name, name)) if valid else None
            body = json.dumps({"exists": rows[0][0] != "0"} if rows else {"error": "invalid" if not valid else "unavailable"}).encode()
            self.send_response(200 if rows else (400 if not valid else 503))
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/public/"):
            from urllib.parse import urlparse, parse_qs
            u = urlparse(self.path)
            if u.path == "/public/rankings":
                data = public_rankings((parse_qs(u.query).get("period") or ["week"])[0])
            elif u.path == "/public/native-rankings":
                raw = native_rankings(u.query)
                body = json.dumps(raw if raw is not None else {"success": False, "message": "rankings unavailable"}, ensure_ascii=False).encode()
                self.send_response(200 if raw is not None else 503)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            elif u.path == "/public/perf":
                data = public_perf()
            elif u.path == "/public/aff/customers":
                me = current_user(self.headers)
                if not me:
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = aff_customers(me["id"])
                body = json.dumps({"success": data is not None, "data": data}, ensure_ascii=False).encode()
                self.send_response(200 if data is not None else 503)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            elif u.path == "/public/admin/channel-stats":
                if not is_admin(self.headers):
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                try:
                    days = int((parse_qs(u.query).get("days") or ["1"])[0])
                except ValueError:
                    days = 1
                data = channel_stats(days)
                body = json.dumps({"success": data is not None, "data": data}, ensure_ascii=False).encode()
                self.send_response(200 if data is not None else 503)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            else:
                r = self._ext("GET", u.path, parse_qs(u.query), None)
                if r:
                    return
                data = False
            if data is False:
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps({"success": data is not None, "data": data}, ensure_ascii=False).encode()
            self.send_response(200 if data is not None else 503)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "public, max-age=60")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/test-alert"):
            notify("告警通道自测", "如果你在群里看到这条，说明 webhook 配好了")
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        self.send_response(404)
        self.end_headers()

    def _ext(self, method, path, query, body):
        """交给 ext.py（算力页 / 排行榜 / 入驻 / 管理员统计等）；处理了返回 True。"""
        try:
            if path == "/public/asset" or path == "/public/vtask" or path.startswith("/public/vtask/"):
                asset.bind_request(self.headers)
                r = asset.handle(method, path, query, body, self.headers)
            else:
                r = ext.handle(method, path, query, body, self.headers, self._client_ip())
        except Exception as e:  # noqa: BLE001
            print("ext error %s %s: %r" % (method, path, e), flush=True)
            r = (500, {"success": False, "message": "服务器内部错误"}, "private")
        if r is None:
            return False
        code, obj, cache = r
        out = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "public, max-age=60" if cache == "public" and code == 200 else "private, no-store")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)
        return True

    def _client_ip(self):
        # nginx 是最外层，统一写 X-Real-IP = $remote_addr；直连（容器网络）时退回对端地址
        ip = (self.headers.get("X-Real-IP") or "").strip()
        return ip if re.fullmatch(r"[0-9a-fA-F:.]{3,45}", ip) else self.client_address[0]

    def _serve_file(self, head):
        """客户上传的素材文件（/files/<id> 由 nginx 转到 /public/files/<id>）：过期或不存在 404。"""
        from urllib.parse import urlparse
        fid = urlparse(self.path).path[len("/public/files/"):]
        info = asset.file_info(fid)
        if not info:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        path, ctype, size = info
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "private, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "sandbox")
        self.end_headers()
        if head:
            return
        with open(path, "rb") as f:
            while True:
                chunk = f.read(256 << 10)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def do_HEAD(self):
        if self.path.startswith("/public/files/"):
            self._serve_file(head=True)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_DELETE(self):
        if self.path.startswith("/public/tokenx"):
            return self._tokenx("DELETE")
        from urllib.parse import urlparse
        u = urlparse(self.path)
        if not u.path.startswith("/public/vtask/") or not self._ext("DELETE", u.path, {}, None):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def _upload(self, u):
        """素材文件上传：请求体是文件本身或 multipart，不走下面的 JSON 解析。"""
        from urllib.parse import parse_qs
        asset.bind_request(self.headers)
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > asset.UPLOAD_MAX + (1 << 20):
            code, obj = (413, None) if n > 0 else (400, None)
            r = asset._fail(code, "Upload", "FileTooLarge" if code == 413 else "MissingParameter.File",
                            asset.too_large_msg() if code == 413 else "请求体为空")
        else:
            raw = self.rfile.read(n)
            try:
                r = asset.upload(parse_qs(u.query), self.headers.get("Content-Type") or "", raw, self.headers)
            except Exception as e:  # noqa: BLE001
                print("upload error %r" % e, flush=True)
                r = asset._fail(500, "Upload", "InternalError", "服务器内部错误")
        code, obj, _ = r
        out = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def _plain_err(self, code, api, u, ecode, msg):
        """素材库 / 原生任务接口的请求格式错误也回结构化 JSON（带 RequestId）；其他路径照旧空 body。"""
        if not api:
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        asset.bind_request(self.headers)
        if u.path == "/public/asset":
            from urllib.parse import parse_qs
            action = (parse_qs(u.query).get("Action") or ["Unknown"])[0][:64]
            obj = asset._fail(code, action if re.fullmatch(r"[A-Za-z]{1,64}", action) else "Unknown", ecode, msg)[1]
        else:
            obj = asset._verr(ecode, msg)
        out = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):
        # 语音合成：new-api 的 OpenAI TTS 渠道指向本服务，这里转成灵鲸的火山 Seed-TTS 2.0 接口
        if self.path.split("?")[0] == "/v1/audio/speech":
            import tts
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n < 0 or n > 1_000_000:
                self.send_response(413)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            try:
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                if not isinstance(body, dict):
                    raise ValueError
            except Exception:  # noqa: BLE001
                body = {}
            code, headers, out = tts.speech(body)
            data = out if isinstance(out, (bytes, bytearray)) else json.dumps(out, ensure_ascii=False).encode()
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path.startswith("/public/tokenx"):
            return self._tokenx("POST")
        from urllib.parse import urlparse
        u = urlparse(self.path)
        if u.path == "/public/asset/upload":
            self._upload(u)
            return
        if u.path == "/internal/blob":
            # 内网接口（nginx 不转发 /internal/）：闸门的上游转接把超过运营商网关上限（约 1MB）的请求里的 base64 素材
            # 存成本站 72 小时有效的 /files/ 地址（见 gate/inline.go）
            n = int(self.headers.get("Content-Length") or 0)
            if 0 < n <= asset.UPLOAD_MAX:
                try:
                    code, obj = asset.internal_blob(self.rfile.read(n), self.headers)
                except Exception as e:  # noqa: BLE001
                    print("blob error %r" % e, flush=True)
                    code, obj = 500, {"error": "内部错误"}
            else:
                code, obj = (413 if n else 400), {"error": "素材大小不对（最大 %dMB）" % (asset.UPLOAD_MAX >> 20)}
            out = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        if u.path == "/internal/image-result":
            # 内网接口（nginx 不转发 /internal/）：闸门把 /v1/images/generations 成功响应的结果索引存进来（见 gate/imgres.go）
            n = int(self.headers.get("Content-Length") or 0)
            try:
                if 0 < n <= 64_000:
                    b = json.loads(self.rfile.read(n) or b"{}")
                    if not isinstance(b, dict):
                        raise ValueError
                    code, obj = asset.image_result_save(b)
                else:
                    code, obj = (413 if n else 400), {"error": "请求体过大或为空"}
            except Exception as e:  # noqa: BLE001
                print("image-result error %r" % e, flush=True)
                code, obj = 400, {"error": "请求体不是合法的 JSON"}
            out = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        if u.path == "/internal/compliance/suggest":
            # 内网接口（nginx 不转发 /internal/）：闸门在敏感词错误响应里追加 suggested_prompt（见 gate/compliance.go）
            n = int(self.headers.get("Content-Length") or 0)
            try:
                if 0 < n <= 64_000:
                    b = json.loads(self.rfile.read(n) or b"{}")
                    if not isinstance(b, dict):
                        raise ValueError
                    code, obj = 200, compliance.suggest_internal(b.get("prompt") or "")
                else:
                    code, obj = (413 if n else 400), {"success": False, "message": "请求体过大或为空"}
            except Exception:  # noqa: BLE001
                code, obj = 400, {"success": False, "message": "请求体不是合法的 JSON"}
            out = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        if not u.path.startswith("/public/"):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        n = int(self.headers.get("Content-Length") or 0)
        # 与 nginx 的 client_max_body_size 对齐（64m = 64 << 20、1m = 1 << 20），中间不再留一段回空 413 的区间。
        # 原生视频任务按火山官方 64MB（2026-11-25 起；之前 20MB），base64 素材在 asset.offload_inline 里换成地址
        limit = 9_000_000 if u.path == "/public/admin/snapshots" else 3_500_000 if u.path == "/public/distributor/apply" else \
            asset.VTASK_BODY_MAX if u.path == "/public/vtask" else (1 << 20) if u.path == "/public/asset" else 64_000
        api = u.path == "/public/asset" or u.path.startswith("/public/vtask")
        # 只收 JSON：其他网站的表单 / text/plain 跨站提交一律拒绝（跨站发 JSON 要先过 CORS 预检，这里不接预检）
        if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            return self._plain_err(415, api, u, "UnsupportedMediaType", "请求头要带 Content-Type: application/json")
        if n > limit:
            return self._plain_err(413, api, u, "RequestEntityTooLarge", "请求体超过 %dMB" % (limit >> 20))
        try:
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            if not isinstance(body, dict):
                raise ValueError
        except Exception:  # noqa: BLE001
            return self._plain_err(400, api, u, "InvalidParameter", "请求体不是合法的 JSON 对象")
        from urllib.parse import parse_qs
        if not self._ext("POST", u.path, parse_qs(u.query), body):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()


def main():
    ext.init(sys.modules[__name__])
    taskids.init(sys.modules[__name__])
    agentprice.init(sys.modules[__name__])
    compliance.init(sys.modules[__name__])
    try:
        asset.init(sys.modules[__name__], ext)
    except Exception as e:  # noqa: BLE001
        print("asset: 初始化失败 %r" % e, flush=True)
    threading.Thread(target=loop, daemon=True).start()
    port = int(os.environ.get("MONITOR_PORT", "8093"))
    print("monitor on :%d webhook=%s ban=%s" % (port, "yes" if WEBHOOK else "no", BAN_ENABLED), flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()


if __name__ == "__main__":
    main()
