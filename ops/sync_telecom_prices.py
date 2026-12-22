#!/usr/bin/env python3
"""电信（yys）价格每日同步：官方原价（火山方舟）→ 结算折扣 → 折扣价（成本）→ 本站售价 → 全站同步。

做四件事（2026-12-16 用户要求）：
  1. 从火山方舟官方模型价格页（Markdown）抓 Seedance 2.0 / 2.5 的官方原价（各分辨率、含视频输入），
     有变化就更新 ops/extra_models.json 的 official_per_m_tiers / official_per_m_tiers_video / official_per_m；
  2. 用 ops/price_guard.json 的 telecom_settlement（t 组 / p 组结算折扣）算折扣价（原价 × 折扣 = 进货成本），
     写入 ops/telecom_pricing.json 快照（原价、折扣、折扣价 + 本站普通/代理售价）；
  3. 有变化（或 --force-sync）时跑 ops/hourly_sync.sh：price_guard 按当前启用渠道所在组重算本站售价，
     写 new-api 计费、catalog.json、catalog-agent.json、estimates.json；
  4. 再跑 ops/price_interface.py（价格接口补充原价/折扣/折扣后价字段）与 ops/sync_price_assets.py
     （网站手册 HTML / 集成工具价格表等同步），最后更新 stamp 文件（供 ops/telecom_price_watch.sh 比对）。

用法：
  python3 ops/sync_telecom_prices.py                 # 只检查 + 打印（不写文件、不跑同步）
  python3 ops/sync_telecom_prices.py --apply         # 抓取 + 写入 + 必要时全站同步（每日 cron）
  python3 ops/sync_telecom_prices.py --apply --no-fetch   # 不抓官方页，按现有 extra_models + price_guard 重算（watcher）
  python3 ops/sync_telecom_prices.py --print-stamp   # 只打印当前配置/原价 stamp（watcher 用）
  python3 ops/sync_telecom_prices.py --official-file f --apply   # 离线用本地 Markdown 文件（测试）
退出码：0 成功（含无变化）；2 官方页抓取/解析失败；3 写入或同步失败。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import price_guard  # noqa: E402
import telecom_pricing as tp  # noqa: E402

EXTRA = tp.EXTRA_MODELS
SNAPSHOT = tp.SNAPSHOT
STAMP_FILE = os.path.join(ROOT, "deploy", "data", "telecom_sync_stamp.txt")
CATALOG = os.path.join(ROOT, "dist", "catalog.json")
AGENT_CATALOG = os.path.join(ROOT, "deploy", "data", "monitor", "catalog-agent.json")
BACKUP_DIR = os.path.join(ROOT, "deploy", "data", "backup", "telecom-pricing")


def _now_tag():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y%m%d-%H%M%S")


def log(msg):
    print("[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def load_extra():
    with open(EXTRA, encoding="utf-8") as f:
        return json.load(f)


def save_extra(d):
    text = json.dumps(d, ensure_ascii=False, indent=1) + "\n"
    tmp = EXTRA + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, EXTRA)


def parsed_from_models(models):
    """用 extra_models 里现有 official_* 档位反构 parsed 结构（--no-fetch 时用）。"""
    by_name = {m.get("name"): m for m in models or [] if isinstance(m, dict)}
    out = {}
    for disp, name in tp.OFFICIAL_MODEL_MAP.items():
        r = (by_name.get(name) or {}).get("route") or {}
        nv = r.get("official_per_m_tiers") or {}
        wv = r.get("official_per_m_tiers_video") or {}
        entry = {}
        for res in tp.RES_ORDER:
            if res in nv and res in wv:
                entry[res] = {"no_video": float(nv[res]), "with_video": float(wv[res])}
        if entry:
            out[disp] = entry
    return out


def guard_stamp_for(models):
    """会改变电信售价的配置 + 官方原价的摘要；配置/原价一变 watcher 就触发同步。"""
    cfg = price_guard.load_config()
    keys = ("telecom_settlement", "telecom_4k_group", "telecom_points", "telecom_promo", "min_margin_rate")
    guard_part = {k: cfg.get(k) for k in keys}
    off = {}
    for m in models or []:
        if m.get("name") in tp.OFFICIAL_MODEL_MAP.values():
            r = m.get("route") or {}
            off[m.get("name")] = {
                "tiers": r.get("official_per_m_tiers"),
                "video": r.get("official_per_m_tiers_video"),
            }
    blob = json.dumps({"guard": guard_part, "official": off}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def sync_extra_models_from_snapshot(data, snap):
    """把 catalog 回填后的本站售价写回 ops/extra_models.json 的 per_m_tiers* / agent_*（保持磁盘值 = 线上价）。"""
    changed = False
    by_name = {m.get("name"): m for m in (data.get("models") or []) if isinstance(m, dict)}
    for name, mo in (snap.get("models") or {}).items():
        m = by_name.get(name)
        if not m:
            continue
        r = m.setdefault("route", {})
        op = mo.get("our_prices") or {}
        mapping = (("normal", "no_video", "per_m_tiers"), ("normal", "with_video", "per_m_tiers_video"),
                   ("agent", "no_video", "agent_per_m_tiers"), ("agent", "with_video", "agent_per_m_tiers_video"))
        for role, kind, field in mapping:
            vals = ((op.get(role) or {}).get(kind)) or {}
            if vals and r.get(field) != vals:
                r[field] = vals
                changed = True
        nv = (op.get("normal") or {}).get("no_video") or {}
        if nv:
            pm = nv.get("480p") or nv.get("720p") or min(float(v) for v in nv.values())
            if r.get("price_per_m") != pm:
                r["price_per_m"] = pm
                changed = True
    return changed


def read_stamp():
    try:
        return open(STAMP_FILE, encoding="ascii").read().strip()
    except OSError:
        return ""


def write_stamp(stamp):
    os.makedirs(os.path.dirname(STAMP_FILE), exist_ok=True)
    tmp = STAMP_FILE + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="ascii") as f:
        f.write(stamp + "\n")
    os.replace(tmp, STAMP_FILE)


def run_step(argv, env=None, timeout=600):
    try:
        r = subprocess.run(argv, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        out = r.stdout.decode("utf-8", "replace")
        return r.returncode, out
    except Exception as e:  # noqa: BLE001
        return 127, "%r" % (e,)


def run_hourly_sync():
    rc, out = run_step(["flock", "-xn", "/tmp/relay-price-sync.lock", os.path.join(ROOT, "ops", "hourly_sync.sh")], timeout=900)
    tail = "\n".join([ln for ln in out.splitlines() if ln.strip()][-6:])
    return rc, tail


def main():
    ap = argparse.ArgumentParser(description="电信 yys 价格每日同步（原价 / 折扣 / 折扣价 / 本站售价）")
    ap.add_argument("--apply", action="store_true", help="写入文件并触发全站同步（默认只检查）")
    ap.add_argument("--no-fetch", action="store_true", help="不抓火山官方页，用现有 extra_models 的 official_* 重算快照")
    ap.add_argument("--official-file", metavar="PATH", help="从本地 Markdown 文件读官方价格（离线/测试）")
    ap.add_argument("--force-sync", action="store_true", help="即使无变化也跑一次全站同步")
    ap.add_argument("--print-stamp", action="store_true", help="只打印当前 stamp")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    data = load_extra()
    models = data.get("models") or []

    if a.print_stamp:
        print(guard_stamp_for(models))
        return 0

    old_stamp = guard_stamp_for(models)

    # ---- 1. 官方原价 ----
    official_meta = {}
    parsed = None
    if not a.no_fetch:
        try:
            if a.official_file:
                raw = open(a.official_file, "rb").read()
                text = raw.decode("utf-8", "replace")
                sha = hashlib.sha256(raw).hexdigest()
                fetched_at = tp._cst_now()
            else:
                text, sha, fetched_at = tp.fetch_official()
            parsed = tp.parse_official_prices(text)
            official_meta = {"url": tp.OFFICIAL_URL, "fetched_at": fetched_at, "sha256": sha}
        except Exception as e:  # noqa: BLE001
            log("! 官方原价抓取/解析失败：%s" % e)
            return 2
    else:
        parsed = parsed_from_models(models)
        try:
            old_snap = json.load(open(SNAPSHOT, encoding="utf-8"))
            official_meta = old_snap.get("official_source") or {}
        except (OSError, ValueError):
            official_meta = {}

    # ---- 2. 用官方原价更新 extra_models（原地） ----
    changes = []
    if parsed:
        changes, unmatched = tp.apply_official_to_models(models, parsed)
        for u in unmatched:
            log("! 官方价格页未找到模型 %s 的对应行（保留原值）" % u)

    if changes:
        log("官方原价变化 %d 处：" % len(changes))
        for name, field, old, new in changes:
            if not a.quiet:
                log("  %s %s: %s → %s" % (name, field, json.dumps(old, ensure_ascii=False), json.dumps(new, ensure_ascii=False)))
    else:
        log("官方原价与 extra_models.json 一致（无变化）")

    # ---- 3. 快照（原价 / 折扣 / 折扣价） ----
    snap = tp.build_snapshot(models, parsed, official_meta=official_meta)

    if not a.apply:
        # 只检查：打印摘要
        for name, mo in (snap.get("models") or {}).items():
            o = mo.get("original") or {}
            log("%s 原价 no_video=%s with_video=%s" % (name, json.dumps(o.get("no_video"), ensure_ascii=False), json.dumps(o.get("with_video"), ensure_ascii=False)))
            for g, gd in (snap.get("groups") or {}).items():
                dd = (mo.get("discounted") or {}).get(g) or {}
                log("  %s 组 %s：折扣价 no_video=%s with_video=%s" % (g, gd.get("discount_label"), json.dumps(dd.get("no_video"), ensure_ascii=False), json.dumps(dd.get("with_video"), ensure_ascii=False)))
        log("（dry-run，未写文件；加 --apply 执行）")
        return 0

    # 写 extra_models（有变化时先备份）
    if changes:
        try:
            bk = os.path.join(BACKUP_DIR, _now_tag())
            os.makedirs(bk, exist_ok=True)
            shutil.copy2(EXTRA, os.path.join(bk, "extra_models.json"))
            shutil.copy2(SNAPSHOT, os.path.join(bk, "telecom_pricing.before.json")) if os.path.exists(SNAPSHOT) else None
        except OSError as e:
            log("! 备份旧 extra_models 失败（继续）：%s" % e)
        save_extra(data)
        log("已更新 ops/extra_models.json 官方原价")
    # 本站售价以现有 catalog 的实际值为准（extra_models 磁盘上的售价可能在上次改折扣后尚未重写）
    tp.refresh_snapshot_our_prices(snap, CATALOG, AGENT_CATALOG)
    tp.write_json_atomic(SNAPSHOT, snap)
    log("已写快照 ops/telecom_pricing.json（原价/折扣/折扣价）")

    # ---- 4. 需要时跑全站同步 ----
    need_sync = bool(changes) or a.force_sync
    if need_sync:
        log("触发全站价格同步（ops/hourly_sync.sh）…")
        rc, tail = run_hourly_sync()
        if rc != 0:
            log("! 全站同步失败 rc=%s：%s" % (rc, tail[:500]))
            return 3
        log("全站同步完成：%s" % tail.replace("\n", " | ")[:400])
        # 从最新 catalog 回填本站售价，再写一次快照
        tp.refresh_snapshot_our_prices(snap, CATALOG, AGENT_CATALOG)
        snap["updated_at"] = tp._cst_now()
        tp.write_json_atomic(SNAPSHOT, snap)
    # 磁盘上的 extra_models 售价同步为线上实际值（官方原价/折扣变动后保持一致）
    data2 = load_extra()
    if sync_extra_models_from_snapshot(data2, snap):
        save_extra(data2)
        log("已把最新本站售价写回 ops/extra_models.json")

    # ---- 5. 价格接口字段 + 手册/站点资源 ----
    for script in ("price_interface.py", "sync_price_assets.py"):
        p = os.path.join(HERE, script)
        if not os.path.exists(p):
            continue
        rc, out = run_step([sys.executable, p, "--apply"], timeout=600)
        if rc != 0:
            log("! %s 失败 rc=%s：%s" % (script, rc, out.strip()[-300:]))
            return 3
        log("%s 完成%s" % (script, ("：" + out.strip().splitlines()[-1][:200]) if out.strip() else ""))

    # ---- 6. stamp ----
    new_stamp = guard_stamp_for(load_extra().get("models") or [])
    write_stamp(new_stamp)
    if new_stamp != old_stamp:
        log("stamp 更新 %s → %s" % (old_stamp[:10], new_stamp[:10]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
