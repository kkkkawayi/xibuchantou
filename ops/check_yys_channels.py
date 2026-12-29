#!/usr/bin/env python3
"""运营商（yys / 电信智云）渠道体检：找出控制台手工复制 / 改映射留下的配置错误，可安全自动修正。

背景（2026-12-29）：管理员在控制台复制渠道新增运营商 Seedance 模型时，常见两类错误：
  1. model_mapping 写成上游不存在的模型名（例如把 *-ndyjy4 写成裸 *-nd，把 ND 线路 p 组的 *-s1-nd 也写成 *-nd）；
  2. 映射与 ops/extra_models.json 登记的上游名不一致、漏映射、models 里挂了没登记的模型。

检查规则（只读上游 /v1/models 取当前真实模型名，不打印任何密钥）：
  · 渠道映射的目标模型必须在上游 /v1/models 里（t 组 key 与 p 组 key 的并集）；
  · 已登记在 extra_models.json 的模型（含 /yys、~agent 变体）→ 映射应等于登记的 upstream；
  · models 里每个公开名都要有映射（等于上游真实名的除外）；
  · base_url 应为 http://gate:8081（4K 分流 / 错误改写 / 素材 URL 改写 / 渠道测试都靠闸门转接）。
--fix 只修「映射到上游不存在、且 extra_models 有正确 upstream」的情况（写回 model_mapping），其它只告警。
--fix 也会补上「已登记模型漏映射」的键（不动 models / key / 分组）。

用法（服务器，root）：
  sudo python3 ops/check_yys_channels.py            # 只检查
  sudo python3 ops/check_yys_channels.py --fix      # 检查并安全修正
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relayctl  # noqa: E402

EXTRA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "extra_models.json")
TELECOM_MODELS_URL = "https://aigw.telecomjs.com/v1/models"
KEY_FILES = ("/etc/relay/nd.env", "/etc/relay/t4k.env", "/etc/relay/dx2.env")


def read_key(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip().splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def fetch_models(key, timeout=20):
    req = urllib.request.Request(TELECOM_MODELS_URL, headers={
        "Authorization": "Bearer " + key, "User-Agent": "relay-yys-check/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        return {m.get("id") for m in data.get("data") or [] if m.get("id")}
    except Exception:  # noqa: BLE001
        return set()


def load_extra():
    try:
        d = json.load(open(EXTRA, encoding="utf-8"))
    except (OSError, ValueError):
        return {}, set(), []
    by_name, registered, specs = {}, set(), []
    for m in d.get("models") or []:
        up = m.get("upstream")
        names = [m.get("name")] + list(m.get("aliases") or [])
        names = [n for n in names if n]
        for n in names:
            registered.add(n)
            if m.get("channel") and up:
                by_name[n] = up
        for n in names + list(m.get("legacy") or []):
            if n:
                registered.add(n)
        ch = m.get("channel")
        if isinstance(ch, dict) and ch.get("name") and up and names:
            specs.append({"model": m.get("name"), "names": names, "upstream": up, "channel": ch})
    # ~agent 变体与 /yys 写法
    expanded = {}
    for n, up in by_name.items():
        expanded[n] = up
        expanded[n + "~agent"] = up
    return expanded, registered, specs


def all_channels(api):
    out, page = [], 1
    while True:
        d = api.call("GET", "/api/channel/?p=%d&page_size=100" % page) or {}
        items = d.get("items") or []
        out.extend(items)
        if len(items) < 100:
            return out
        page += 1


def is_yys(c):
    tag = str(c.get("tag") or "")
    name = str(c.get("name") or "")
    return tag == "yys" or "yys" in name or "运营商" in name


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fix", action="store_true", help="自动修正明确错误（映射到不存在的上游模型 / 已登记模型漏映射）")
    ap.add_argument("--admin-base", default="")
    a = ap.parse_args()

    env = relayctl.load_env(os.path.join(relayctl.ROOT, "deploy", ".env"))
    api = relayctl.ensure_admin(a.admin_base or "http://127.0.0.1:%s" % env.get("NEWAPI_PORT", "3000"))
    channels = all_channels(api)
    extra_map, registered, specs = load_extra()

    nd_models, t_models, p_models, key_ok = set(), set(), set(), []
    for kf in KEY_FILES:
        k = read_key(kf)
        if not k:
            continue
        ms = fetch_models(k)
        if ms:
            key_ok.append(os.path.basename(kf))
            base = os.path.basename(kf)
            if base.startswith("nd"):
                nd_models |= ms
            elif "t4k" in base:
                t_models |= ms
            else:
                p_models |= ms
    upstream = nd_models | t_models | p_models
    core_ok = bool(nd_models) and bool(t_models)
    if not upstream:
        print("! 无法读取上游 /v1/models（key 文件缺失或接口不可达），仅做本地一致性检查")

    def target_state(tgt):
        """ok=上游存在；bad=确认不存在（只有拿到对应组/多组名单才敢下结论）；unknown=名单不完整。"""
        if tgt in upstream:
            return "ok"
        if tgt.endswith("-ndyjy4") and t_models:
            return "bad"
        if tgt.endswith("-nd") and nd_models:
            return "bad"
        if tgt.endswith("-s1-nd") and p_models:
            return "bad"
        if core_ok:
            return "bad"
        return "unknown"

    issues_total = 0
    fixed = 0
    for c in channels:
        if not is_yys(c):
            continue
        cid = c.get("id")
        cname = str(c.get("name") or "")
        status = c.get("status")
        models = [m.strip() for m in str(c.get("models") or "").split(",") if m.strip()]
        try:
            mm = json.loads(c.get("model_mapping") or "{}")
            if not isinstance(mm, dict):
                mm = {}
        except ValueError:
            mm = {}
        issues, patches = [], {}
        if (c.get("base_url") or "").rstrip("/") != "http://gate:8081" and (c.get("base_url") or "").rstrip("/") != "https://aigw.telecomjs.com":
            issues.append("base_url=%s（运营商渠道应为 http://gate:8081）" % c.get("base_url"))
        for m in models:
            tgt = mm.get(m)
            exp = extra_map.get(m)
            if not tgt:
                if m in upstream:
                    continue
                if exp:
                    issues.append("%s 缺少 model_mapping（应为 %s）" % (m, exp))
                    patches[m] = exp
                else:
                    issues.append("%s 缺少 model_mapping 且未在 extra_models 登记" % m)
                continue
            st = target_state(tgt)
            if st == "bad":
                if exp:
                    issues.append("%s 映射到上游不存在的 %s（应为 %s）" % (m, tgt, exp))
                    patches[m] = exp
                else:
                    issues.append("%s 映射到上游不存在的 %s（且未在 extra_models 登记，无法自动修）" % (m, tgt))
            elif st == "unknown":
                if not (exp and tgt == exp):
                    issues.append("%s 映射 %s：上游名单不完整，无法确认是否存在" % (m, tgt))
            elif exp and tgt != exp:
                issues.append("%s 映射 %s 与 extra_models 登记的 %s 不一致" % (m, tgt, exp))
                # 只在上游确实存在 target 时不自动改（可能是管理员想切 p 组等）
            elif not exp and m not in registered:
                issues.append("%s 未在 extra_models 登记（无价格/自动同步；请走 ops/extra_models.json）" % m)
        for k in mm:
            if k not in models:
                issues.append("model_mapping 多出键 %s（不在 models 里）" % k)
        tag = "停用" if status != 1 else "启用"
        if not issues:
            continue
        issues_total += len(issues)
        print("渠道 #%s %s [%s]：" % (cid, cname, tag))
        for it in issues:
            print("   - " + it)
        if a.fix and patches:
            nm = dict(mm)
            nm.update(patches)
            try:
                api.call("PUT", "/api/channel/", {"id": cid, "model_mapping": json.dumps(nm, ensure_ascii=False)})
                fixed += 1
                print("   => 已修正 model_mapping：%s" % ", ".join("%s→%s" % (k, v) for k, v in patches.items()))
            except relayctl.ApiError as e:
                print("   ! 修正失败：%s" % e)

    # 2) extra_models 登记的托管运营商渠道（普通 + ·代理）：是否存在、启用、分组、模型清单齐全
    by_name = {c.get("name"): c for c in channels}
    for sp in specs:
        ch = sp["channel"]
        base = sp["names"]
        want = [(ch["name"], "default", base),
                (ch["name"] + "·代理", "agent", base + [n + "~agent" for n in base])]
        for cname, want_group, want_models in want:
            c = by_name.get(cname)
            if not c:
                issues_total += 1
                print("托管渠道缺失：%s（extra_models 模型 %s 需要）" % (cname, sp["model"]))
                continue
            probs = []
            if int(c.get("status") or 0) != 1:
                probs.append("status=%s（应为 1 启用）" % c.get("status"))
            groups = {g.strip().lower() for g in str(c.get("group") or "default").split(",") if g.strip()}
            if want_group == "agent" and "agent" not in groups:
                probs.append("group=%s（代理孪生渠道应为 agent）" % c.get("group"))
            if want_group == "default" and "agent" in groups:
                probs.append("group=%s（普通渠道不应在 agent 分组）" % c.get("group"))
            cur_models = {m.strip() for m in str(c.get("models") or "").split(",") if m.strip()}
            missing = [m for m in want_models if m not in cur_models]
            if missing:
                probs.append("models 缺 %s" % ", ".join(missing))
            if str(c.get("tag") or "") != "yys":
                probs.append("tag=%r（应为 yys）" % c.get("tag"))
            if str(c.get("base_url") or "").rstrip("/") != "http://gate:8081":
                probs.append("base_url=%s（应为 http://gate:8081）" % c.get("base_url"))
            if probs:
                issues_total += len(probs)
                print("托管渠道 #%s %s：" % (c.get("id"), cname))
                for p in probs:
                    print("   - " + p)
    print("yys 渠道体检完成：%d 条问题%s%s" % (
        issues_total, "，已修正 %d 条渠道" % fixed if fixed else "",
        "（上游模型来自 %s）" % "+".join(key_ok) if key_ok else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
