#!/usr/bin/env python3
"""把平台记账单位从「内部美元 + 汇率 7.3 显示人民币」改成「人民币本位（1 单位 = 1 元）」。

改完之后用户看到的 ¥ 一分不变，但：
  · 充值金额就是元：预设 [1, 20, 50, 100, 500]，最低 1 元；
  · 充 1 元 = 500000 额度 = 1 元余额（原来是充 7.3 元给 500000 额度）；
  · 模型单价、余额、历史用量按 7.3 倍同步重标定，展示口径完全不变。

一次性迁移的四个面（缺一不可，顺序也是脚本里的顺序）：
  1. options：Price 7.3→1、USDExchangeRate 7.3→1、amount_options、MinTopUp
  2. 额度数据：users.quota / users.used_quota / logs.quota / quota_data.quota × 7.3
  3. 模型计价：ModelRatio / ModelPrice / billing_setting.plugin_billing_expr × 7.3
  4. 闸门预估：deploy/gate/estimates.json × 7.3

用法：
    sudo python3 ops/migrate_rmb.py --apply            # 执行（自动先备份）
    sudo python3 ops/migrate_rmb.py --apply --dry-run  # 只看计划，不写任何东西
    sudo python3 ops/migrate_rmb.py --verify           # 自检（同一次运行内有效）
    sudo python3 ops/migrate_rmb.py --verify --baseline <备份目录>   # 独立复核（推荐）
    sudo python3 ops/migrate_rmb.py --unscale <备份目录> [--dry-run]  # 回滚（推荐，不删数据）
    sudo python3 ops/migrate_rmb.py --rollback <备份目录> --allow-drop # 整表恢复（会 DROP，需授权）

回滚有两条路，优先用 --unscale：
  · --unscale：只做 UPDATE 与配置覆盖，不删表不删行，保留迁移后新增的日志/订单；
    代价是账本取整残差 ±1 额度（≈ ¥0.000002），不是逐行精确。
  · --rollback：重放 pg_dump 整表覆盖，能做到逐行精确，但会 DROP TABLE 丢弃迁移后新增的行，
    因此必须显式加 --allow-drop，属于删除操作，需要单独授权。
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relayctl  # noqa: E402

ROOT = relayctl.ROOT
PG = "relay-enterprise-postgres-1"
DB_USER = "relay"
DB_NAME = "relay"
BACKUP_ROOT = os.path.join(ROOT, "deploy", "data", "backup")
EST_FILE = os.path.join(ROOT, "deploy", "gate", "estimates.json")

TARGET_RATE = 1.0                      # 迁移后：1 个记账单位 = 1 元
TARGET_AMOUNTS = [1, 20, 50, 100, 500]  # 充值预设（元）
TABLES = ["users", "logs", "quota_data", "top_ups", "tokens", "channels", "tasks"]
# 需要按比例换算额度列的（表, 列）
# 后三组是纯统计列（tokens 全部 unlimited_quota=t，channels.used_quota 只做展示，
# tasks.quota 是任务计费记录），不换算也不会影响余额，但不换算就会和新口径差 7.3 倍。
QUOTA_COLUMNS = [("users", "quota"), ("users", "used_quota"), ("logs", "quota"), ("quota_data", "quota"),
                 ("tokens", "remain_quota"), ("tokens", "used_quota"),
                 ("channels", "used_quota"), ("tasks", "quota")]
OPTION_KEYS = ["Price", "USDExchangeRate", "MinTopUp", "payment_setting.amount_options",
               "ModelRatio", "ModelPrice", "billing_setting.plugin_billing_expr"]


# ---------------------------------------------------------------- 基础工具

def psql(sql, check=True):
    r = subprocess.run(["docker", "exec", PG, "psql", "-U", DB_USER, "-d", DB_NAME, "-t", "-A", "-F", "\t", "-c", sql],
                       capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit("psql 失败：%s" % (r.stderr.strip() or r.stdout.strip()))
    return r.stdout.strip()


def psql_file(sql):
    return psql(sql)


def api_base():
    env = relayctl.load_env(os.path.join(ROOT, "deploy", ".env"))
    return "http://127.0.0.1:%s" % env.get("NEWAPI_PORT", "3000")


def scale_num(v, k, nd=12):
    """按比例缩放一个数值，保留足够精度。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return v
    return round(float(v) * k, nd)


# 只匹配「独立的」数字字面量：前后不能紧挨字母/下划线/小数点/正负号/引号。
# 这样 `1e-6`（`1` 后是 e、`6` 前是 -）、`tier('p2')` 里的 2、`v1.2` 里的数字
# 都不会被误当成价格；而 `-0.5`、`0.097834` 这种独立数字仍会正常缩放。
_NUM = re.compile(r"(?<![\w.+-])-?\d+(?:\.\d+)?(?![\w.])")
# 引号段整体保护：双引号与单引号都要，"720p" / '720p' 都是标签不是价格。
_QUOTED = re.compile(r'''("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')''')


def scale_expr(expr, k):
    """把表达式里**引号外**的数字字面量乘以 k。

    引号里的 "720p"/"1080p"/"2K"/'p2' 是模型分辨率或档位标签，绝不能动；所以按引号切段处理。
    例：tier("base", u("video_seconds") * (u("r") == "720p" ? 0.097834 : 0.1))
        → ... "720p" 不变，0.097834 与 0.1 各乘 7.3
    """
    parts = _QUOTED.split(expr)
    out = []
    for i, p in enumerate(parts):
        if i % 2 == 1:          # 引号段，原样保留
            out.append(p)
        else:
            out.append(_NUM.sub(lambda m: ("%.6f" % (float(m.group(0)) * k)).rstrip("0").rstrip("."), p))
    return "".join(out)


def redis_del_quota_cache():
    """清掉用户额度的 Redis 缓存，避免 new-api 读到迁移前的旧余额。

    new-api 的余额缓存键是 `user:%d`（model/user_cache.go getUserCacheKey），
    不是 `*quota*`——审核实测 dbsize=11 时全是 rateLimit/auth/perf，一个都匹配不上。
    这里两个 pattern 都扫，以免不同版本换了键名。
    """
    try:
        env = relayctl.load_env(os.path.join(ROOT, "deploy", ".env"))
        pwd = env.get("REDIS_PASSWORD", "")
        if not pwd:
            return "跳过（没读到 REDIS_PASSWORD）"
        keys = []
        for pat in ("user:*", "*quota*"):
            out = subprocess.run(["docker", "exec", "-e", "REDISCLI_AUTH=" + pwd, "relay-enterprise-redis-1",
                                  "redis-cli", "--scan", "--pattern", pat],
                                 capture_output=True, text=True).stdout.split()
            keys.extend(out)
        keys = sorted(set(keys))
        for k in keys:
            subprocess.run(["docker", "exec", "-e", "REDISCLI_AUTH=" + pwd, "relay-enterprise-redis-1",
                            "redis-cli", "DEL", k], capture_output=True, text=True)
        return "已清 %d 个余额缓存键" % len(keys)
    except Exception as e:  # 清缓存失败不阻断迁移，重启 new-api 也能回源
        return "失败：%r" % (e,)


# ---------------------------------------------------------------- 备份 / 回滚

def snapshot(api):
    opts = api.options()
    snap = {k: opts.get(k) for k in OPTION_KEYS}
    snap["_all_options"] = opts
    snap["_users"] = psql("select id,username,quota,used_quota from users order by id")
    snap["_estimates"] = json.load(open(EST_FILE, encoding="utf-8")) if os.path.exists(EST_FILE) else None
    snap["_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    snap["_epoch"] = int(time.time())
    return snap


def backup(api):
    ts = time.strftime("%Y%m%d-%H%M%S")
    d = os.path.join(BACKUP_ROOT, "rmb-migrate-" + ts)
    os.makedirs(d, exist_ok=True)
    os.chmod(BACKUP_ROOT, 0o700)
    snap = snapshot(api)
    with open(os.path.join(d, "options.json"), "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=2)
    # --clean --if-exists：生成的 SQL 带 DROP TABLE IF EXISTS，重放时不会撞
    # “relation already exists”（第一版没加，导致 --rollback 实测失败）。
    targs = " ".join("-t " + t for t in TABLES)
    with open(os.path.join(d, "tables.sql"), "w", encoding="utf-8") as f:
        r = subprocess.run(["docker", "exec", PG, "pg_dump", "-U", DB_USER, "-d", DB_NAME,
                            "--clean", "--if-exists"] + targs.split(),
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit("pg_dump 失败：%s" % r.stderr.strip())
        f.write(r.stdout)
    return d, snap


# ---------------------------------------------------------------- 迁移

def plan(api):
    opts = api.options()
    old_price = float(opts.get("Price") or 0)
    old_rate = float(opts.get("USDExchangeRate") or 0)
    qpu = float(opts.get("QuotaPerUnit") or 0)
    if not (old_price > 0 and old_rate > 0 and qpu > 0):
        raise SystemExit("Price / USDExchangeRate / QuotaPerUnit 读不到或为 0，先人工看一眼再跑")
    k = old_rate / TARGET_RATE          # 额度与单价的放大倍数（7.3）
    return {
        "k": k,
        "old_price": old_price,
        "old_rate": old_rate,
        "qpu": qpu,
        "old_amounts": opts.get("payment_setting.amount_options"),
        "old_min_topup": opts.get("MinTopUp"),
        "ratios": json.loads(opts.get("ModelRatio") or "{}"),
        "prices": json.loads(opts.get("ModelPrice") or "{}"),
        "plugin": json.loads(opts.get("billing_setting.plugin_billing_expr") or "{}"),
        "already": abs(old_price - TARGET_RATE) < 1e-9 and abs(old_rate - TARGET_RATE) < 1e-9,
    }


def apply(api, p, dry=False):
    k = p["k"]
    if p["already"]:
        raise SystemExit("已经是人民币本位（Price=USDExchangeRate=%s），不重复迁移" % TARGET_RATE)

    print("换算倍数 k = %.6f（旧汇率 %.2f ÷ 目标 %.2f）" % (k, p["old_rate"], TARGET_RATE))

    # 1) 额度数据
    for table, col in QUOTA_COLUMNS:
        if dry:
            n = psql("select count(*) from %s where %s <> 0" % (table, col))
            print("  [dry] update %s.%s × %.6f（%s 行非零）" % (table, col, k, n))
        else:
            out = psql("update %s set %s = round(%s::numeric * %.10f)::bigint where %s <> 0"
                       % (table, col, col, k, col))
            print("  update %s.%s × %s → %s" % (table, col, k, out.replace("UPDATE", "").strip() or "ok"))

    # 2) 模型倍率与价格
    new_ratios = {m: scale_num(v, k) for m, v in p["ratios"].items()}
    new_prices = {m: scale_num(v, k) for m, v in p["prices"].items()}
    new_plugin = {m: scale_expr(e, k) for m, e in p["plugin"].items()}
    if dry:
        print("  [dry] ModelRatio %d 项 × %.6f" % (len(new_ratios), k))
        print("  [dry] ModelPrice %d 项 × %.6f" % (len(new_prices), k))
        print("  [dry] plugin_billing_expr %d 项 × %.6f" % (len(new_plugin), k))
        for m in list(new_plugin)[:2]:
            print("        样例 %s：%s" % (m, new_plugin[m][:150]))
    else:
        api.set_option("ModelRatio", new_ratios)
        api.set_option("ModelPrice", new_prices)
        api.set_option("billing_setting.plugin_billing_expr", new_plugin)
        print("  ModelRatio %d 项 / ModelPrice %d 项 / 插件计价 %d 项 已按 %.6f 放大"
              % (len(new_ratios), len(new_prices), len(new_plugin), k))

    # 3) 记账口径
    changes = [
        ("Price", TARGET_RATE),
        ("USDExchangeRate", TARGET_RATE),
        ("MinTopUp", 1),
        ("payment_setting.amount_options", TARGET_AMOUNTS),
    ]
    for key, val in changes:
        if dry:
            print("  [dry] %s = %s" % (key, val))
        else:
            api.set_option(key, val)
            print("  %s = %s" % (key, json.dumps(val) if isinstance(val, list) else val))

    # 4) 闸门预估表
    if os.path.exists(EST_FILE):
        est = json.load(open(EST_FILE, encoding="utf-8"))
        est["default"] = scale_num(est.get("default", 0), k)
        est["models"] = {m: scale_num(v, k) for m, v in (est.get("models") or {}).items()}
        if dry:
            print("  [dry] 闸门 estimates.json %d 项 × %.6f" % (len(est["models"]), k))
        else:
            # 原地写：compose 把 estimates.json 单文件挂进闸门容器，os.replace 会换 inode，
            # 容器里看到的还是旧文件（mtime 也不变），闸门按 mtime 热加载就永远不重载。
            # 迁移时踩过这个坑：改完表闸门还在用 default=0.2660 的旧值，只能重启容器。
            text = json.dumps(est, ensure_ascii=False, indent=2)
            with open(EST_FILE, "r+", encoding="utf-8") as f:
                f.seek(0)
                f.write(text)
                f.truncate()
            print("  闸门 estimates.json %d 项已放大，default=%.6f" % (len(est["models"]), est["default"]))

    if not dry:
        print("  Redis：%s" % redis_del_quota_cache())


# ---------------------------------------------------------------- 自检

def verify(api, p=None, baseline=None):
    """迁移后自检：口径、余额、单价三件事必须自洽。返回 (ok, 报告行)。

    注意：不带 --baseline 时，`p` 来自 plan(api)，读的是**当前**值，
    所以「单价不变」那条是自指的（before == after 恒成立），只在 --apply 同一次运行里有效。
    事后复核请用 `--verify --baseline <备份目录>`，基线取迁移前的 options.json。
    """
    opts = api.options()
    lines, ok = [], True

    if baseline:
        bs = json.load(open(os.path.join(baseline, "options.json"), encoding="utf-8"))
        p = {"ratios": json.loads(bs["ModelRatio"]),
             "qpu": float(bs.get("QuotaPerUnit") or 500000),
             "old_rate": float(bs["USDExchangeRate"])}
        lines.append("基线：%s（迁移前 Price=%s）" % (baseline, bs.get("Price")))

    def chk(name, cond, detail=""):
        nonlocal ok
        ok = ok and cond
        lines.append("%s %s%s" % ("PASS" if cond else "FAIL", name, ("：" + detail) if detail else ""))

    price = float(opts.get("Price") or 0)
    rate = float(opts.get("USDExchangeRate") or 0)
    qpu = float(opts.get("QuotaPerUnit") or 0)
    amounts = json.loads(opts.get("payment_setting.amount_options") or "[]")
    chk("Price=1", abs(price - 1) < 1e-9, str(price))
    chk("USDExchangeRate=1", abs(rate - 1) < 1e-9, str(rate))
    chk("QuotaPerUnit 不变", abs(qpu - 500000) < 1e-6, str(qpu))
    chk("充值预设 = %s" % TARGET_AMOUNTS, amounts == TARGET_AMOUNTS, str(amounts))
    chk("最低充值 = 1 元", int(float(opts.get("MinTopUp") or 0)) == 1, str(opts.get("MinTopUp")))

    # 单价自洽：ratio × 1e6 / qpu × rate 应等于迁移前的人民币单价
    ratios = json.loads(opts.get("ModelRatio") or "{}")
    sample = [m for m in ratios if "/" not in m][:5]
    if p and p.get("ratios"):
        worst = 0.0
        for m, old in p["ratios"].items():
            if m not in ratios:
                continue
            before = old * 1e6 / p["qpu"] * p["old_rate"]
            after = ratios[m] * 1e6 / qpu * rate
            rel = abs(after - before) / before if before else 0.0
            worst = max(worst, rel)
        chk("全部模型单价按人民币口径不变（最大相对误差 < 1e-9）", worst < 1e-9, "最大 %.3e" % worst)
    for m in sample:
        lines.append("      %s：¥%.6f / M tokens" % (m, ratios[m] * 1e6 / qpu * rate))

    # 余额自洽
    rows = psql("select id,username,quota from users order by id").splitlines()
    for r in rows:
        uid, name, q = r.split("\t")
        lines.append("      #%s %s 余额 ¥%.2f（额度 %s）" % (uid, name, int(q) / qpu * rate, q))

    return ok, lines


def unscale(api, backup_dir, dry=False):
    """反向还原（推荐的回滚路径）：账本按 1/k 除回去，其余用备份原值覆盖。

    与 rollback() 的区别：
      · rollback 重放 pg_dump 整表覆盖，需要 DROP 权限，且会丢掉迁移后新增的行；
      · unscale 只有 UPDATE / 配置覆盖，不删任何表或行，因此**不需要删除授权**，
        也能保留迁移之后新增的日志与订单。代价是账本取整残差 ±1 额度（≈ ¥0.000002）。

    options 与 estimates 能直接用备份原值覆盖（备份里存的是迁移前字面值），
    所以只有账本四列需要做除法。
    """
    snap = json.load(open(os.path.join(backup_dir, "options.json"), encoding="utf-8"))
    cur = api.options()
    old_price = float(snap.get("Price") or 0)
    cur_price = float(cur.get("Price") or 0)
    if not (old_price > 0 and cur_price > 0):
        raise SystemExit("读不到 Price，无法确定还原倍数")
    k = old_price / cur_price
    if abs(k - 1) < 1e-9:
        raise SystemExit("备份 Price(%s) 与当前(%s) 相同，这份备份不是迁移前的" % (old_price, cur_price))
    print("还原倍数 1/k = %.6f（备份 Price %.2f ÷ 当前 %.2f）" % (1 / k, old_price, cur_price))

    for table, col in QUOTA_COLUMNS:
        if dry:
            n = psql("select count(*) from %s where %s <> 0" % (table, col))
            print("  [dry] %s.%s ÷ %.6f（%s 行非零）" % (table, col, k, n))
        else:
            out = psql("update %s set %s = round(%s::numeric / %.10f)::bigint where %s <> 0"
                       % (table, col, col, k, col))
            print("  %s.%s ÷ %.6f → %s" % (table, col, k, out.replace("UPDATE", "").strip() or "ok"))

    for key in OPTION_KEYS:
        if key == "QuotaPerUnit":
            continue
        val = snap.get(key)
        if val is None:
            continue
        try:
            val = json.loads(val)
        except (TypeError, ValueError):
            pass
        if dry:
            print("  [dry] options 恢复 %s = %s" % (key, str(val)[:90]))
        else:
            api.set_option(key, val)
            print("  options 恢复 %s" % key)

    est = snap.get("_estimates")
    if est:
        text = json.dumps(est, ensure_ascii=False, indent=2)
        if dry:
            print("  [dry] estimates.json 恢复（%d 个模型，default=%.6f）" % (len(est.get("models") or {}), est.get("default", 0)))
        else:
            with open(EST_FILE, "r+", encoding="utf-8") as f:   # 原地写：单文件挂载，换 inode 闸门看不到
                f.seek(0)
                f.write(text)
                f.truncate()
            print("  estimates.json 已恢复（default=%.6f），闸门一分钟内自动热加载" % est.get("default", 0))

    if not dry:
        print("  Redis：%s" % redis_del_quota_cache())
    print("还原完成。核对：--verify --baseline %s（预期会报 Price≠1，属正常）" % backup_dir)


def rollback(api, backup_dir):
    snap = json.load(open(os.path.join(backup_dir, "options.json"), encoding="utf-8"))
    sql_path = os.path.join(backup_dir, "tables.sql")
    with open(sql_path, encoding="utf-8") as f:
        sql = f.read()
    if "DROP TABLE" in sql and "--allow-drop" not in sys.argv:
        raise SystemExit(
            "这份 tables.sql 含 DROP TABLE（整表重建，会丢弃迁移后新增的行），需要显式加 --allow-drop。\n"
            "不想删表请改用：python3 ops/migrate_rmb.py --unscale %s" % backup_dir)
    print("恢复表数据：%s" % sql_path)
    r = subprocess.run(["docker", "exec", "-i", PG, "psql", "-U", DB_USER, "-d", DB_NAME, "-v", "ON_ERROR_STOP=1"],
                       input=sql, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("恢复表数据失败：%s" % r.stderr.strip()[:500])
    print("  表数据已恢复")
    for k in OPTION_KEYS:
        if k in snap and snap[k] is not None:
            val = snap[k]
            try:
                val = json.loads(val)
            except Exception:
                pass
            api.set_option(k, val)
            print("  options 恢复 %s" % k)
    if snap.get("_estimates") and os.path.exists(EST_FILE):
        with open(EST_FILE, "w", encoding="utf-8") as f:
            json.dump(snap["_estimates"], f, ensure_ascii=False, indent=2)
        print("  闸门 estimates.json 已恢复")
    print("  Redis：%s" % redis_del_quota_cache())
    print("回滚完成，请再跑一次 --verify 人工确认（预期会报 Price≠1，属正常）。")


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--apply", action="store_true", help="执行迁移（自动先备份）")
    g.add_argument("--verify", action="store_true", help="迁移后自检；配 --baseline 做独立复核")
    g.add_argument("--rollback", metavar="BACKUP_DIR", help="重放备份整表覆盖（需 DROP，要 --allow-drop）")
    g.add_argument("--unscale", metavar="BACKUP_DIR", help="反向还原：只 UPDATE / 覆盖，不删任何表或行")
    ap.add_argument("--dry-run", action="store_true", help="与 --apply / --unscale 配合：只打印不写")
    ap.add_argument("--baseline", metavar="BACKUP_DIR", help="--verify 的基线备份目录（迁移前 options.json）")
    ap.add_argument("--allow-drop", action="store_true", help="--rollback 重放含 DROP TABLE 的 SQL 时必须显式给出")
    a = ap.parse_args()

    api = relayctl.ensure_admin(api_base())

    if a.unscale:
        unscale(api, a.unscale, dry=a.dry_run)
        return

    if a.verify:
        ok, lines = verify(api, plan(api), baseline=a.baseline)
        print("\n".join(lines))
        print("\n总体：%s" % ("PASS" if ok else "FAIL"))
        sys.exit(0 if ok else 1)

    if a.rollback:
        rollback(api, a.rollback)
        return

    p = plan(api)
    if a.dry_run:
        print("=== 迁移计划（不会写任何东西）===")
        apply(api, p, dry=True)
        print("=== 自检预览 ===")
        print("\n".join(verify(api, p)[1]))
        return

    d, snap = backup(api)
    print("已备份到 %s（options.json + tables.sql，含 DROP IF EXISTS）" % d)
    p = plan(api)
    apply(api, p)
    ok, lines = verify(api, p)
    print("\n=== 迁移后自检 ===")
    print("\n".join(lines))
    print("\n总体：%s" % ("PASS" if ok else "FAIL"))
    print("回滚（推荐，不删数据）：sudo python3 ops/migrate_rmb.py --unscale %s" % d)
    print("整表恢复（需删除授权）：sudo python3 ops/migrate_rmb.py --rollback %s --allow-drop" % d)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
