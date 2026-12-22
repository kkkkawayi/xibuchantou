#!/usr/bin/env python3
"""更新电信（yys）结算折扣 / 临时承诺价 → 立即全站同步（网站、手册、价格接口）。

典型场景：电信通知调整 t 组 / p 组价格（结算折扣）后，执行一次即可：
  python3 ops/set_telecom_discount.py --t 0.60 --p 0.58 --apply
  python3 ops/set_telecom_discount.py --clear-promo --apply      # 结束临时承诺价（按标准加点）
  python3 ops/set_telecom_discount.py --set-promo 0.65 0.61 --until 2026-12-17T18:00:00+08:00 --apply
默认只预览（打印改前/改后），加 --apply 才写 ops/price_guard.json 并触发同步。
写入后调用 ops/sync_telecom_prices.py --apply --no-fetch --force-sync：
  → price_guard 按启用渠道所在组重算 extra_models/catalog/billing → price_interface → sync_price_assets（网站/手册/PDF/集成工具）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GUARD = os.path.join(HERE, "price_guard.json")
BACKUP_DIR = os.path.join(ROOT, "deploy", "data", "backup", "telecom-pricing")


def _num(s):
    v = float(s)
    if not (0 < v < 5):
        raise argparse.ArgumentTypeError("折扣系数应在 0~5 之间（如 0.62 表示 6.2 折）")
    return v


def main():
    ap = argparse.ArgumentParser(description="更新电信 t/p 组结算折扣或临时承诺价并触发全站同步")
    ap.add_argument("--t", type=_num, help="t 组（ndyjy4）结算折扣系数，如 0.62")
    ap.add_argument("--p", type=_num, help="p 组（s1-nd）结算折扣系数，如 0.60")
    ap.add_argument("--points-normal", type=_num, help="普通客户加点（系数，如 0.05）")
    ap.add_argument("--points-agent", type=_num, help="代理为客户加点（系数，如 0.01）")
    ap.add_argument("--set-promo", nargs=2, metavar=("NORMAL", "AGENT"), type=_num,
                    help="设置临时承诺价普通/代理折扣系数（如 0.65 0.61）")
    ap.add_argument("--until", help="临时承诺价截止时间（ISO，如 2026-12-17T18:00:00+08:00）")
    ap.add_argument("--clear-promo", action="store_true", help="删除临时承诺价（恢复标准加点）")
    ap.add_argument("--allow-below-cost", action="store_true", help="临时期允许低于成本（默认沿用现有值）")
    ap.add_argument("--apply", action="store_true", help="写 price_guard.json 并立即全站同步（默认只打印预览）")
    a = ap.parse_args()

    if not any([a.t, a.p, a.points_normal, a.points_agent, a.set_promo, a.clear_promo]):
        ap.error("至少指定 --t / --p / --set-promo ... --until / --clear-promo 之一")

    cfg = json.load(open(GUARD, encoding="utf-8"))
    before = json.dumps({k: v for k, v in cfg.items() if not k.startswith("_")}, ensure_ascii=False, sort_keys=True)
    settle = cfg.setdefault("telecom_settlement", {"t": 0.62, "p": 0.60})
    if a.t is not None:
        settle["t"] = a.t
    if a.p is not None:
        settle["p"] = a.p
    if a.points_normal is not None or a.points_agent is not None:
        pts = cfg.setdefault("telecom_points", {"normal": 0.05, "agent": 0.01})
        if a.points_normal is not None:
            pts["normal"] = a.points_normal
        if a.points_agent is not None:
            pts["agent"] = a.points_agent
    if a.clear_promo:
        cfg["telecom_promo"] = None
    if a.set_promo:
        if not a.until:
            ap.error("--set-promo 必须同时给 --until")
        old = cfg.get("telecom_promo") if isinstance(cfg.get("telecom_promo"), dict) else {}
        cfg["telecom_promo"] = {
            "until": a.until,
            "rates": {"normal": a.set_promo[0], "agent": a.set_promo[1]},
            "allow_below_cost": bool(a.allow_below_cost or old.get("allow_below_cost", False)),
        }
    if a.until and a.set_promo is None and isinstance(cfg.get("telecom_promo"), dict):
        cfg["telecom_promo"]["until"] = a.until

    after = json.dumps({k: v for k, v in cfg.items() if not k.startswith("_")}, ensure_ascii=False, sort_keys=True)
    print("改前：", before)
    print("改后：", after)
    if before == after:
        print("没有变化")
        return 0
    if not a.apply:
        print("（预览，未写入；加 --apply 执行并立即同步）")
        return 0

    try:
        bk = os.path.join(BACKUP_DIR, time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(bk, exist_ok=True)
        shutil.copy2(GUARD, os.path.join(bk, "price_guard.json"))
    except OSError as e:
        print("! 备份 price_guard.json 失败（继续）：%s" % e)
    tmp = GUARD + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, GUARD)
    print("已写 ops/price_guard.json，触发同步…")
    env = dict(os.environ, PYTHONPATH=HERE + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""))
    r = subprocess.run([sys.executable, os.path.join(HERE, "sync_telecom_prices.py"), "--apply", "--no-fetch", "--force-sync"],
                       cwd=ROOT, env=env)
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
