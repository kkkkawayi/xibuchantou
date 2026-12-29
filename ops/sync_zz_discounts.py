#!/usr/bin/env python3
"""从智云 TokenHub 门户「模型广场」自动抓取模型限时折扣，更新 price_guard.json 并触发同步（2026-12-29）。

背景：智云门户（token.telecomjs.com）的「模型广场」展示每个模型的「限时折扣」= 我们的结算成本折扣
（2026-12-29：ND 非 2.6 = 5.8 折、ND 2.6 = 6.5 折、旧 t 组 = 5.9 折）。门户有瑞数 WAF，直接 HTTP 会 412；
本脚本用服务器上的无头 Chromium（Playwright）加上从主 Chrome 保存的登录态（/etc/relay/zz_session.json，
含 cookie + localStorage token）打开门户首页，在页面上下文里用 XHR 调
`/api/heimdall-product/product/customer/model-group-list`（瑞数的请求保护与解密由页面 JS 自动处理）。

抓取结果：
  · 写快照 `ops/telecom_portal_discounts.json`（所有 seedance 模型的折扣 + 推导出的 t / p / 模型覆盖）；
  · 若与 `ops/price_guard.json` 的 `telecom_settlement` / `telecom_model_settlement` 不同：备份、改写、
    跑 `ops/sync_telecom_prices.py --apply --no-fetch --force-sync`（重算售价/目录/计费/docs）；
  · 把浏览器里刷新后的 cookie / token 写回 `/etc/relay/zz_session.json`（保持登录态）。

运行（服务器，root，cron 每小时 :50）：
  sudo env HOME=/home/ubuntu PYTHONPATH=/home/ubuntu/.local/lib/python3.10/site-packages \
       PLAYWRIGHT_BROWSERS_PATH=/home/ubuntu/.cache/ms-playwright python3 ops/sync_zz_discounts.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SESSION = os.environ.get("ZZ_SESSION_FILE", "/etc/relay/zz_session.json")
EXTRA = os.path.join(HERE, "extra_models.json")
GUARD = os.path.join(HERE, "price_guard.json")
SNAP = os.path.join(HERE, "telecom_portal_discounts.json")
LOG = os.environ.get("ZZ_SYNC_LOG", "/var/log/relay-zz-sync.log")
API_PATH = "/api/heimdall-product/product/customer/model-group-list"


def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _cst_now():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def fetch_models(session):
    """用无头 Chromium + 保存的会话调门户 model-group-list，返回 (models_result_list, refreshed_session)。"""
    from playwright.sync_api import sync_playwright

    tok = session.get("token") or ""
    cookies = []
    for c in session.get("cookies") or []:
        if "telecomjs" not in str(c.get("domain") or ""):
            continue
        ck = {"name": c["name"], "value": c["value"], "domain": c["domain"],
              "path": c.get("path", "/"), "secure": bool(c.get("secure")), "httpOnly": bool(c.get("httpOnly"))}
        exp = c.get("expires", -1)
        ck["expires"] = float(exp) if isinstance(exp, (int, float)) and exp > 0 else -1
        cookies.append(ck)

    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, ignore_default_args=["--enable-automation"],
                              args=["--disable-blink-features=AutomationControlled", "--no-sandbox",
                                    "--disable-dev-shm-usage"])
        ctx = b.new_context(locale="zh-CN",
                            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                                       "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")
        ctx.add_cookies(cookies)
        ctx.add_init_script("try{localStorage.setItem('token', %s)}catch(e){}" % json.dumps(tok))
        page = ctx.new_page()
        try:
            page.goto("https://token.telecomjs.com/home", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3500)
            if "/login" in page.url:
                raise RuntimeError("智云登录态已失效（被重定向到登录页）")
            res = page.evaluate("""(async()=>{return await new Promise((resolve)=>{
              const x=new XMLHttpRequest();
              x.open('POST', '%s', true);
              x.setRequestHeader('Content-Type', 'application/json');
              x.setRequestHeader('Satoken', localStorage.getItem('token') || '');
              x.setRequestHeader('grayFlag', '0');
              x.onreadystatechange=()=>{ if(x.readyState===4){
                try { const j=JSON.parse(x.responseText); resolve({status:x.status, code:j.returncode, result:j.result||[]}); }
                catch(e) { resolve({status:x.status, err:String(x.responseText).slice(0,200)}); }
              }};
              x.onerror=()=>resolve({status:0, err:'xhr error'});
              x.send(JSON.stringify({modelName: ''}));
            });})()""" % API_PATH)
            if not isinstance(res, dict) or res.get("status") != 200 or not isinstance(res.get("result"), list):
                raise RuntimeError("门户接口返回异常: %s" % str(res)[:300])
            new_tok = page.evaluate("localStorage.getItem('token') || ''") or tok
            new_cookies = ctx.cookies()
            refreshed = {"token": new_tok, "cookies": [
                {k: c.get(k) for k in ("name", "value", "domain", "path", "expires", "httpOnly", "secure")}
                for c in new_cookies if "telecomjs" in str(c.get("domain") or "")]
                , "saved_at": _cst_now()}
            return res["result"], refreshed
        finally:
            b.close()


def derive(portal_models):
    """从门户模型列表推导 t/p 组折扣与按模型覆盖。返回 (snapshot_dict, t_rate, p_rate, overrides)。"""
    seed = {}
    for m in portal_models:
        name = str(m.get("modelName") or "")
        dc = m.get("discountCoefficient")
        if name.lower().startswith("doubao-seedance-") and dc not in (None, ""):
            try:
                seed[name] = round(float(dc), 4)
            except (TypeError, ValueError):
                pass
    tvals = {n: v for n, v in seed.items() if n.endswith("-ndyjy4")}
    ndvals = {n: v for n, v in seed.items() if n.endswith("-nd")}

    def _mode(vals):
        if not vals:
            return None
        c = Counter(round(v, 4) for v in vals.values())
        val, cnt = c.most_common(1)[0]
        return val

    t_rate = _mode(tvals)
    p_rate = _mode(ndvals)
    # 按 extra_models 的 upstream → 本站模型名，挑出和 ND 组主折扣不同的模型（如 2.6 = 6.5 折）
    try:
        extra = json.load(open(EXTRA, encoding="utf-8"))
    except (OSError, ValueError):
        extra = {}
    up2our = {}
    for m in extra.get("models") or []:
        if m.get("upstream") and isinstance(m.get("channel"), dict):
            up2our[m["upstream"]] = m["name"]
    overrides = {}
    if p_rate is not None:
        for pname, disc in ndvals.items():
            our = up2our.get(pname)
            if our and abs(disc - p_rate) > 1e-6:
                overrides[our] = disc
    snap = {
        "schema": 1,
        "updated_at": _cst_now(),
        "source": "token.telecomjs.com model-group-list (discountCoefficient)",
        "telecom_settlement": {"t": t_rate, "p": p_rate},
        "telecom_model_settlement": overrides,
        "seedance_discounts": dict(sorted(seed.items())),
        "warnings": [],
    }
    if tvals and len(set(tvals.values())) > 1:
        snap["warnings"].append("t 组折扣不一致: %s" % tvals)
    unexplained = [n for n, d in ndvals.items() if p_rate is not None and abs(d - p_rate) > 1e-6 and n not in up2our]
    if unexplained:
        snap["warnings"].append("ND 组有未登记到 extra_models 的不同折扣: %s" % {n: ndvals[n] for n in unexplained})
    if not tvals:
        snap["warnings"].append("门户未找到 *-ndyjy4 折扣")
    if not ndvals:
        snap["warnings"].append("门户未找到 *-nd 折扣")
    return snap, t_rate, p_rate, overrides


def main():
    session = json.load(open(SESSION, encoding="utf-8"))
    models, refreshed = fetch_models(session)
    snap, t_rate, p_rate, overrides = derive(models)
    log("抓取成功：%d 个模型；t=%s p=%s overrides=%s%s" % (
        len(models), t_rate, p_rate, overrides,
        ("；警告：" + "；".join(snap["warnings"])) if snap["warnings"] else ""))

    # 保存刷新后的会话
    try:
        tmp = SESSION + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(refreshed, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, SESSION)
    except OSError as e:
        log("! 回写会话失败（不致命）：%s" % e)

    # 写快照（每次都写，保留最新抓取值）
    prev_snap = None
    try:
        prev_snap = open(SNAP, encoding="utf-8").read()
    except OSError:
        pass
    new_snap_txt = json.dumps(snap, ensure_ascii=False, indent=1) + "\n"
    if prev_snap != new_snap_txt:
        tmp = SNAP + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new_snap_txt)
        os.replace(tmp, SNAP)

    # 对比 price_guard.json
    cfg = json.load(open(GUARD, encoding="utf-8"))
    settle = cfg.get("telecom_settlement") or {}
    cur_t, cur_p = settle.get("t"), settle.get("p")
    cur_over = cfg.get("telecom_model_settlement") or {}
    changed = False
    if t_rate is not None and float(cur_t or 0) != float(t_rate):
        changed = True
    if p_rate is not None and float(cur_p or 0) != float(p_rate):
        changed = True
    if {k: round(float(v), 4) for k, v in cur_over.items()} != {k: round(float(v), 4) for k, v in overrides.items()}:
        changed = True
    if not changed:
        log("price_guard.json 折扣未变化（t=%s p=%s overrides=%s），无需同步" % (cur_t, cur_p, cur_over))
        return 0

    # 备份并写 price_guard.json
    bak = GUARD + ".bak-zz-" + time.strftime("%Y%m%d-%H%M%S")
    shutil.copy2(GUARD, bak)
    if t_rate is not None:
        settle["t"] = float(t_rate)
    if p_rate is not None:
        settle["p"] = float(p_rate)
    cfg["telecom_settlement"] = settle
    cfg["telecom_model_settlement"] = {k: float(v) for k, v in overrides.items()}
    cfg["_zz_portal_updated_at"] = _cst_now()
    tmp = GUARD + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, GUARD)
    log("price_guard.json 已更新（备份 %s）：t %s→%s，p %s→%s，overrides %s→%s" % (
        os.path.basename(bak), cur_t, t_rate, cur_p, p_rate, cur_over, overrides))

    # 触发同步（注意不要在外部再持 /tmp/relay-price-sync.lock，否则内部 hourly_sync 的 flock -xn 会失败）
    cmd = [sys.executable, os.path.join(HERE, "sync_telecom_prices.py"), "--apply", "--no-fetch", "--force-sync"]
    try:
        r = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1200)
        out = r.stdout.decode("utf-8", "replace")
        tail = " | ".join([x for x in out.splitlines() if x.strip()][-4:])[:500]
        if r.returncode != 0:
            log("! 触发同步失败 rc=%s：%s" % (r.returncode, out[-600:]))
            return 3
        log("已触发同步并成功：%s" % tail)
    except Exception as e:  # noqa: BLE001
        log("! 触发同步异常：%r" % (e,))
        return 3
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        log("! 同步失败：%r" % (e,))
        sys.exit(2)
