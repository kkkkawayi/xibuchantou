#!/usr/bin/env python3
"""attach_manual_upstream.py —— 手工接入一个「没有定价发现接口」的上游货源。

灵鲸那种 new-api 上游可以直接 `sync_upstream.py` 拉 /api/pricing 自动生成渠道；
不是每家的上游都暴露定价（例如运营商专线只给 key + 两个模型 ID），这时用本脚本：
按命令行给定的模型与倍率，幂等地建/改渠道 + 合并写 ModelRatio。

用法（在实例所在机器上跑，管理员凭据来自 deploy/admin.local.env）：
  python3 ops/attach_manual_upstream.py --dry-run \
      --name "运营商.yys·Seedance 2.0" --type 45 --base-url https://aigw.telecomjs.com \
      --key-file /tmp/dx.key --models doubao-seedance-2-0-s1-nd \
      --ratio doubao-seedance-2-0-s1-nd=18.615 --tag yys --priority 10 \
      --remark "西部产投 api 中转站"

要点：
- key 只从文件或环境变量读，不打进命令行、不打印；
- ModelRatio 是「合并写」：只改 --ratio 里点名的模型，其余保持原样；
- 渠道按 name 幂等：存在就 PUT，不存在才 POST。
- **按分辨率分档定价不走这里**：把分档价写进 ops/extra_models.json 的 `route.per_m_tiers`
  （人民币/百万 token），每天 04:20 的 sync_upstream.py 会据此写模型级 tiered_expr，
  并把该模型并进影子插件 seedance-tier 的声明清单；本脚本写的 ModelRatio 只当它没生效时的兜底单价。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relayctl  # noqa: E402


def parse_ratio(items):
    out = {}
    for it in items or []:
        if "=" not in it:
            raise SystemExit("--ratio 需要 模型=倍率 形式：%s" % it)
        name, val = it.rsplit("=", 1)
        out[name.strip()] = float(val)
    return out


def read_key(path, env_name):
    if env_name:
        key = os.environ.get(env_name, "")
        if key:
            return key.strip()
    if path:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    raise SystemExit("缺 --key-file 或 KEY 环境变量")


def find_channel(api, name):
    page = 1
    while True:
        d = api.call("GET", "/api/channel/?p=%d&page_size=100" % page)
        items = d.get("items") or []
        for c in items:
            if c.get("name") == name:
                return c
        if len(items) < 100:
            return None
        page += 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("RELAY_BASE", ""))
    ap.add_argument("--name", required=True, help="渠道名（幂等键）")
    ap.add_argument("--type", type=int, default=45, help="渠道类型：45=火山格式视频，61=任务插件，1=OpenAI 兼容")
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--key-file", default="")
    ap.add_argument("--models", required=True, help="逗号分隔的站内模型名")
    ap.add_argument("--model-mapping", default="", help='JSON，如 {"站内名":"上游名"}')
    ap.add_argument("--group", default="default")
    ap.add_argument("--tag", default="")
    ap.add_argument("--priority", type=int, default=10)
    ap.add_argument("--weight", type=int, default=1)
    ap.add_argument("--remark", default="")
    ap.add_argument("--setting", default="", help="渠道 setting（JSON），任务插件渠道要写 task_plugin_key")
    ap.add_argument("--ratio", action="append", default=[], help="模型=倍率，可重复")
    ap.add_argument("--completion", action="append", default=[], help="模型=补全倍率，可重复")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    env = relayctl.load_env(relayctl.ADMIN_ENV)
    base = a.base or env.get("BASE") or "http://127.0.0.1:3000"
    if base.endswith(":3100"):
        base = base[:-4] + "3000"  # 本地开发栈的 new-api 在 3000
    api = relayctl.Relay(base, env["ADMIN_USER"], env["ADMIN_PASS"])
    print("实例 %s，管理员 %s" % (base, api.user["username"]))

    key = read_key(a.key_file, "UPSTREAM_API_KEY")
    models = [m.strip() for m in a.models.split(",") if m.strip()]
    body = {
        "name": a.name, "type": a.type, "key": key, "base_url": a.base_url.rstrip("/"),
        "models": ",".join(models), "group": a.group, "priority": a.priority, "weight": a.weight,
    }
    if a.model_mapping:
        json.loads(a.model_mapping)  # 校验
        body["model_mapping"] = a.model_mapping
    if a.tag:
        body["tag"] = a.tag
    if a.remark:
        body["remark"] = a.remark
    if a.setting:
        json.loads(a.setting)
        body["setting"] = a.setting

    ratios = parse_ratio(a.ratio)
    completes = parse_ratio(a.completion)

    cur = find_channel(api, a.name)
    print(("渠道已存在 id=%s，将更新" % cur["id"]) if cur else "渠道不存在，将新建")

    opts = api.options()
    old_mr = json.loads(opts.get("ModelRatio") or "{}")
    old_cr = json.loads(opts.get("CompletionRatio") or "{}")
    new_mr = dict(old_mr)
    new_cr = dict(old_cr)
    for m, v in ratios.items():
        print("  倍率 %-40s %s -> %s" % (m, old_mr.get(m, "（无）"), v))
        new_mr[m] = v
    for m, v in completes.items():
        print("  补全倍率 %-36s %s -> %s" % (m, old_cr.get(m, "（无）"), v))
        new_cr[m] = v

    if a.dry_run:
        print("[dry-run] 渠道体：%s" % json.dumps({k: ("***" if k == "key" else v) for k, v in body.items()},
                                                 ensure_ascii=False))
        return

    if cur:
        body2 = dict(body, id=cur["id"])
        body2.pop("status", None)  # rc.46 的 PUT 不接受 status
        api.call("PUT", "/api/channel/", body2)
        print("已更新渠道：%s（id=%s）" % (a.name, cur["id"]))
    else:
        api.call("POST", "/api/channel/", {"mode": "single", "channel": dict(body, status=1)})
        print("已创建渠道：%s" % a.name)

    if ratios or completes:
        api.apply({"ModelRatio": new_mr, "CompletionRatio": new_cr})
        print("ModelRatio 已合并写入（%d 个模型）" % len(new_mr))

    cid = (find_channel(api, a.name) or {}).get("id")
    if cid:
        s, r = relayctl.http("GET", "%s/api/channel/%d" % (base, cid), headers=api.headers, timeout=60)
        info = r.get("data") or {} if isinstance(r, dict) else {}
        print("回读：id=%s type=%s base_url=%s models=%s status=%s tag=%s" % (
            info.get("id"), info.get("type"), info.get("base_url"), info.get("models"),
            info.get("status"), info.get("tag")))


if __name__ == "__main__":
    main()
