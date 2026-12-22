#!/usr/bin/env python3
"""汇总 results.jsonl + 测试用户本站扣费日志 → ~/.cache/xishu-model-test/report.md / report.json（会登录一次测试账号）"""
import json, os, urllib.request, collections

BASE = "https://api.xibuchantou.com"
ENV = dict(l.strip().split("=", 1) for l in open(os.path.expanduser("~/.config/xishu/model-test-user.env")) if "=" in l and not l.startswith("#"))
HERE = os.path.expanduser("~/.cache/xishu-model-test")
_login = json.loads(urllib.request.urlopen(urllib.request.Request(BASE + "/api/user/login", method="POST",
    data=json.dumps({"username": ENV["U"], "password": ENV["P"]}).encode(), headers={"Content-Type": "application/json"}), timeout=60).read())
H = {"Authorization": "Bearer " + _login["data"]["access_token"], "New-Api-User": ENV["USER_ID"]}


def get(path):
    return json.loads(urllib.request.urlopen(urllib.request.Request(BASE + path, headers=H), timeout=60).read())


rows = [json.loads(l) for l in open(os.path.join(HERE, "results.jsonl"), encoding="utf-8")]
last = collections.OrderedDict()
for r in rows:                      # 同模型同类重跑以最后一次为准
    last[(r["kind"], r["model"])] = r

logs = []
for p in range(1, 10):
    d = get("/api/log/self?p=%d&page_size=100" % p)["data"]
    items = d.get("items") if isinstance(d, dict) else d
    if not items:
        break
    logs += items
cost = collections.defaultdict(float)
for x in logs:
    if x.get("type") in (2, 5, 6):   # 2 消费 / 5? / 6 退款（负值）按模型累计
        q = x.get("quota") or 0
        cost[x.get("model_name") or ""] += (q if x.get("type") != 6 else -q) / 500000

self_ = get("/api/user/self")["data"]
out = {"results": list(last.values()), "cost_by_model": cost, "balance": self_["quota"] / 500000, "used": self_["used_quota"] / 500000,
       "log_types": collections.Counter(x.get("type") for x in logs)}
json.dump(out, open(os.path.join(HERE, "report.json"), "w"), ensure_ascii=False, indent=1)

kinds = collections.OrderedDict([("chat", "对话"), ("stream", "流式"), ("image", "图片"), ("asr", "语音识别"), ("video", "视频")])
lines = ["| 类别 | 模型 | 结果 | 耗时 s | 本站扣费 ¥ | 说明 |", "|---|---|---|---|---|---|"]
for k, label in kinds.items():
    for r in [r for r in last.values() if r["kind"] == k]:
        c = cost.get(r["model"]) if k != "stream" else None
        lines.append("| %s | %s | %s | %s | %s | %s |" % (label, r["model"], "✅" if r["ok"] else "❌", r.get("sec", ""),
                                                       "%.4f" % c if c else "", r["note"].replace("|", "/")[:120]))
open(os.path.join(HERE, "report.md"), "w").write("\n".join(lines) + "\n")
ok = sum(1 for r in last.values() if r["ok"])
print("通过 %d / %d；余额 ¥%.4f 已用 ¥%.4f；日志类型 %s" % (ok, len(last), out["balance"], out["used"], dict(out["log_types"])))
for k in kinds:
    sub = [r for r in last.values() if r["kind"] == k]
    print("  %s %d/%d" % (k, sum(r["ok"] for r in sub), len(sub)), [r["model"] for r in sub if not r["ok"]])
