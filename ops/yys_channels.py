#!/usr/bin/env python3
"""yys_channels.py —— 按 ops/extra_models.json 的 channel 字段，维护运营商线路（yys）的渠道：普通渠道 + 代理孪生渠道。

运营商线路没有定价接口，渠道不归 sync_upstream.py 管（它只管灵鲸 tag 的渠道），由本脚本幂等地建 / 改：
  · 普通渠道（default 分组，按渠道名找，已有就只改 models / model_mapping）：
      对外名（官方 model-id）+ 别名（模型/线路写法），全部映射到电信接入点的真实名字（upstream）
  · 代理孪生渠道（渠道名 + 「·代理」，agent 分组）：上面这些名字 + 各自的「名字~agent」（按代理价计），同样映射到 upstream。
    普通客户的令牌在 default 分组，看不到也用不了孪生渠道；代理的令牌在 agent 分组，闸门把模型名换成「~agent」那个
  · --keep-legacy：改名切换过渡期，普通渠道里继续挂改名前的旧名（闸门换名上线后再不带它跑一次，旧名就从渠道里去掉）

用法（服务器实例根目录，key 文件只有 root 能读）：
  sudo python3 ops/yys_channels.py --dry-run
  sudo python3 ops/yys_channels.py [--keep-legacy]
key 只从 channel.key_file 读，不打印；已有渠道更新时不发 key（只发 id + 改动的字段，其余字段原样）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relayctl  # noqa: E402

EXTRA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "extra_models.json")
AGENT_GROUP = "agent"
AGENT_SUFFIX = "~agent"   # 与 sync_upstream.py / 闸门 agent.go 一致


def all_channels(api):
    out, page = {}, 1
    while True:
        d = api.call("GET", "/api/channel/?p=%d&page_size=100" % page) or {}
        items = d.get("items") or []
        for c in items:
            out[c["name"]] = c
        if len(items) < 100:
            return out
        page += 1


def mapping_of(c):
    try:
        return json.loads(c.get("model_mapping") or "{}") or {}
    except ValueError:
        return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--admin-base", default="")
    ap.add_argument("--keep-legacy", action="store_true", help="普通渠道里继续挂旧名（闸门换名上线前用）")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    env = relayctl.load_env(os.path.join(relayctl.ROOT, "deploy", ".env"))
    api = relayctl.ensure_admin(a.admin_base or "http://127.0.0.1:%s" % env.get("NEWAPI_PORT", "3000"))
    models = json.load(open(EXTRA, encoding="utf-8")).get("models") or []
    have = all_channels(api)
    for x in models:
        spec = x.get("channel")
        if not spec or not x.get("upstream"):
            continue
        up = x["upstream"]
        names = [x["name"]] + [n for n in x.get("aliases") or [] if n]
        # extra_models：只挂进渠道、不进目录和价格的名字（2026-12-06 起给 2.5 挂灵鲸模型名 seedance2.5，
        # 让原来只走灵鲸的请求自动落到运营商渠道；计费仍用 seedance2.5 / seedance2.5~agent 原有表达式）
        extra = [n for n in (spec.get("extra_models") or []) if n and n not in names]
        allnames = names + extra
        legacy = [n for n in x.get("legacy") or [] if n] if a.keep_legacy else []
        targets = [
            (spec["name"], "default", allnames + legacy),
            (spec["name"] + "·代理", AGENT_GROUP, allnames + [n + AGENT_SUFFIX for n in allnames]),
        ]
        for cname, group, mlist in targets:
            want_models = ",".join(mlist)
            want_map = {n: up for n in mlist if n != up}
            cur = have.get(cname)
            if cur:
                patch = {"id": cur["id"]}
                if (cur.get("models") or "") != want_models:
                    patch["models"] = want_models
                if mapping_of(cur) != want_map:
                    patch["model_mapping"] = json.dumps(want_map, ensure_ascii=False)
                if (cur.get("group") or "default") != group:
                    patch["group"] = group
                print("%s 渠道 %s（id=%s）：%s" % ("[dry-run]" if a.dry_run else "", cname, cur["id"],
                                                 "无变化" if len(patch) == 1 else "改 " + ", ".join(k for k in patch if k != "id")))
                if len(patch) > 1:
                    print("    models: %s → %s" % (cur.get("models"), want_models))
                    if not a.dry_run:
                        api.call("PUT", "/api/channel/", patch)
                continue
            # 新建（只有孪生渠道会走到这里）：照抄普通渠道的类型、地址、标签、优先级、设置，key 从文件读
            base = have.get(spec["name"]) or {}
            body = {"name": cname, "type": int(spec.get("type") or base.get("type") or 45),
                    "base_url": spec.get("base_url") or base.get("base_url") or "",
                    "models": want_models, "model_mapping": json.dumps(want_map, ensure_ascii=False), "group": group,
                    "tag": spec.get("tag") or base.get("tag") or "", "priority": int(spec.get("priority") or base.get("priority") or 0),
                    "weight": 1, "remark": ((base.get("remark") or "") + " 代理价孪生渠道").strip()}
            if base.get("setting"):
                body["setting"] = base["setting"]
            print("%s 新建渠道 %s：group=%s models=%s base_url=%s" % ("[dry-run]" if a.dry_run else "", cname, group, want_models, body["base_url"]))
            if a.dry_run:
                continue
            with open(spec["key_file"], encoding="utf-8") as f:
                body["key"] = f.read().strip()
            api.call("POST", "/api/channel/", {"mode": "single", "channel": dict(body, status=1)})
    if a.dry_run:
        return
    # 回读
    have = all_channels(api)
    for x in models:
        spec = x.get("channel")
        if not spec:
            continue
        for cname in (spec["name"], spec["name"] + "·代理"):
            c = have.get(cname) or {}
            print("回读 %s：id=%s status=%s group=%s base_url=%s models=%s mapping=%s" % (
                cname, c.get("id"), c.get("status"), c.get("group"), c.get("base_url"), c.get("models"), c.get("model_mapping")))


if __name__ == "__main__":
    main()
