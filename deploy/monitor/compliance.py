"""Prompt 合规预检与改写助手（2026-12-29）。

背景：客户提交视频生成接口时，上游内容审核可能只回一句「输入文本/输出视频可能包含敏感信息」，
不指出具体是哪个词；把整段提示词交给我们也不合适。本模块做一个「合规预检」：
  · 粘贴或通过 API 传入 prompt → 按内部规则库 + 可选 AI 找出可能触发审核的词 → 给出合规的、最小改动的改写建议；
  · 上游返回内容审核错误时（gate 的 apierror.go），错误 JSON 里也会带 suggested_prompt（本模块 /internal/compliance/suggest）。
边界（合规）：只做**同义、中性、抽象化**的合规改写（如把受版权保护的 IP 名换成原创形象描述），
不做同音字/近音字/形近字/删字/拆字等规避审核的写法；最终是否通过以上游审核为准。

接口（挂在 monitor 的 /public/compliance/ 与 /internal/compliance/ 下）：
  POST /public/compliance/check     {prompt, use_ai?} → findings + suggested_prompt（匿名公开，按 IP 限流）
  GET  /public/compliance/rules     公开说明：类别、条数、免责声明（不含敏感词原文）
  POST /internal/compliance/suggest {prompt} → 仅规则匹配的快速改写（给闸门内网用，不做限流/不调 AI）

规则库：/data/compliance_rules.json（私有，不进公开仓库）——词条来自实测 + 生产报错分类，
字段：term / category / risk / why / suggestion / tested。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request

A = None  # app 模块（ext / app 注入，用它的 _rows/_exec 等）

DATA = os.environ.get("MONITOR_DATA", "/data")
RULES_FILE = os.environ.get("COMPLIANCE_RULES_FILE") or os.path.join(DATA, "compliance_rules.json")
AI_BASE = os.environ.get("COMPLIANCE_AI_BASE") or os.environ.get("TTS_UPSTREAM_BASE") or ""
AI_KEY = os.environ.get("COMPLIANCE_AI_KEY") or os.environ.get("TTS_UPSTREAM_KEY") or ""
AI_MODEL = os.environ.get("COMPLIANCE_AI_MODEL", "deepseek-v4-flash")
AI_MAX_DAY = int(os.environ.get("COMPLIANCE_AI_MAX_DAY", "500"))
IP_HOUR = int(os.environ.get("COMPLIANCE_IP_HOUR", "30"))
IP_DAY = int(os.environ.get("COMPLIANCE_IP_DAY", "200"))
MAX_PROMPT = int(os.environ.get("COMPLIANCE_MAX_PROMPT", "4000"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS compliance_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, ip TEXT, prompt_len INTEGER,
  n_findings INTEGER DEFAULT 0, use_ai INTEGER DEFAULT 0, ms INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS compliance_logs_at ON compliance_logs(at);
CREATE INDEX IF NOT EXISTS compliance_logs_ip ON compliance_logs(ip, at);
"""

DISCLAIMER = ("本工具只提供合规、中性的同义改写建议（不使用谐音字、近音字、形近字、拆字、删字等规避审核的写法）；"
              "最终是否通过以模型上游内容审核为准。")
AI_SYSTEM = """你是视频平台的内容合规助手。用户会给你一段中文视频提示词，请找出其中可能触发平台内容安全审核（涉政、暴力、色情低俗、版权/IP、公众人物、品牌商标、违禁品、赌博、歧视、迷信等）的表达，并给出**合规、中性、尽量小改动**的同义改写。

硬性要求：
1. 不得建议谐音字、近音字、形近字、拼音缩写、拆字、加符号、删字等规避审核的写法；
2. 改写必须保留原意与画面主体，只把违规/高风险的表达换成合规说法（例如把受版权保护的角色名换成原创形象描述）；
3. 没有风险就如实返回空 findings，不要制造问题；
4. 只输出一个 JSON 对象，不要 markdown 代码块，不要其他文字。

JSON 格式：
{"findings":[{"term":"原文里的词或短语","category":"copyright_ip|public_figure|violence|sexual|drugs|gambling|politics|medical|finance|brand|superstition_horror|minor|hate_discrimination|other","why":"一句话原因","suggestion":"合规的替换词或短语"}],"suggested_prompt":"把对应词替换后的完整提示词"}"""

_lock = threading.Lock()
_cache = {"mtime": None, "rules": [], "meta": {}}


def _conn():
    c = sqlite3.connect(os.path.join(DATA, "monitor.db"), timeout=10)
    c.row_factory = sqlite3.Row
    return c


def _rows(sql, args=()):
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def _exec(sql, args=()):
    with _conn() as c:
        c.execute(sql, args)
        return c.total_changes


def init(app=None):
    global A
    A = app
    try:
        with _conn() as c:
            c.executescript(SCHEMA)
    except Exception as e:  # noqa: BLE001
        print("compliance: init schema failed %r" % e, flush=True)
    try:
        _load_rules(force=True)
        print("compliance: rules loaded n=%d" % len(_cache["rules"]), flush=True)
    except Exception as e:  # noqa: BLE001
        print("compliance: rules missing (%r) — check disabled" % e, flush=True)


def _load_rules(force=False):
    try:
        mt = os.path.getmtime(RULES_FILE)
    except OSError:
        return _cache
    if not force and _cache["mtime"] == mt:
        return _cache
    with open(RULES_FILE, encoding="utf-8") as f:
        raw = json.load(f)
    rules = []
    for r in raw.get("rules") or []:
        term = str(r.get("term") or "").strip()
        if not term:
            continue
        rules.append({
            "term": term,
            "category": str(r.get("category") or "other"),
            "risk": str(r.get("risk") or "medium"),
            "why": str(r.get("why") or ""),
            "suggestion": str(r.get("suggestion") or r.get("rewrite") or "").strip(),
            "tested": str(r.get("tested") or "untested"),
            "note": str(r.get("rewrite_note") or r.get("note") or ""),
            "enabled": r.get("enabled", True) is not False,
        })
    rules.sort(key=lambda x: -len(x["term"]))
    _cache.update(mtime=mt, rules=rules, meta={
        "version": raw.get("version"), "updated_at": raw.get("updated_at"),
        "categories": raw.get("categories") or {}, "source": raw.get("source") or "",
    })
    return _cache


def _norm(s):
    return (s or "").lower()


def rule_findings(prompt):
    """按规则库子串匹配（长词优先、不重叠），返回 findings 与改写后的文本。"""
    c = _load_rules()
    text = prompt or ""
    low = text.lower()
    taken = []  # [(start, end)]
    found = []
    for r in c["rules"]:
        term = r["term"]
        if not term or not r["suggestion"] or not r.get("enabled", True):
            continue
        t = term.lower()
        start = 0
        while True:
            i = low.find(t, start)
            if i < 0:
                break
            j = i + len(term)
            if not any(not (j <= a or i >= b) for a, b in taken):  # 不与已匹配区间重叠
                taken.append((i, j))
                found.append(dict(r, start=i, end=j, source="rule"))
            start = i + max(1, len(term))
    found.sort(key=lambda x: x["start"])
    return found


def _apply_replacements(prompt, findings):
    """按位置从后往前替换，只改动命中的词（最小改动）。"""
    out = prompt
    for f in sorted(findings, key=lambda x: -x["start"]):
        if f.get("start") is None or f.get("end") is None:
            continue
        out = out[:f["start"]] + f["suggestion"] + out[f["end"]:]
    return out


def _ai_check(prompt, timeout=25):
    """调廉价对话模型做一次合规检测/改写；未配置或失败返回 None。"""
    if not (AI_BASE and AI_KEY):
        return None
    body = {
        "model": AI_MODEL,
        "messages": [{"role": "system", "content": AI_SYSTEM}, {"role": "user", "content": prompt}],
        "max_tokens": 1200, "temperature": 0.1, "stream": False,
    }
    req = urllib.request.Request(AI_BASE.rstrip("/") + "/v1/chat/completions",
                                 data=json.dumps(body, ensure_ascii=False).encode(),
                                 headers={"Authorization": "Bearer " + AI_KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read(2 << 20))
        content = (((d.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content)
        m = re.search(r"\{.*\}", content, re.S)
        if not m:
            return None
        obj = json.loads(m.group(0))
        fs = []
        for x in obj.get("findings") or []:
            if not isinstance(x, dict):
                continue
            term = str(x.get("term") or "").strip()
            sug = str(x.get("suggestion") or "").strip()
            if not term or not sug or term.lower() not in prompt.lower():
                continue
            fs.append({"term": term, "category": str(x.get("category") or "other"),
                       "risk": "ai", "why": str(x.get("why") or ""), "suggestion": sug,
                       "source": "ai", "start": None, "end": None})
        sp = obj.get("suggested_prompt")
        sp = sp if isinstance(sp, str) and sp.strip() else ""
        return {"findings": fs, "suggested_prompt": sp.strip()}
    except Exception as e:  # noqa: BLE001
        print("compliance: ai check failed %r" % e, flush=True)
        return None


def check(prompt, use_ai=True, ip="", internal=False):
    """主入口。返回 dict（不抛异常）。"""
    prompt = (prompt or "").strip()
    if not prompt:
        return {"success": False, "message": "请填写提示词"}
    if len(prompt) > MAX_PROMPT:
        return {"success": False, "message": "提示词太长（最多 %d 字）" % MAX_PROMPT}
    t0 = time.time()
    rf = rule_findings(prompt)
    rule_rewrite = _apply_replacements(prompt, rf) if rf else prompt
    # 规则命中只做最小替换；如果同一词出现多次，rule_findings 已逐次列出（按 start）。
    seen_term = set()
    merged = []
    for f in rf:
        key = f["term"].lower()
        if key in seen_term:
            continue
        seen_term.add(key)
        merged.append({k: f.get(k) for k in ("term", "category", "risk", "why", "suggestion", "tested", "note", "source")})

    ai_used = False
    suggested = rule_rewrite
    if use_ai and not internal:
        ai = None
        try:
            ai = _ai_check(prompt)
        except Exception:  # noqa: BLE001
            ai = None
        if ai is not None:
            ai_used = True
            for f in ai["findings"]:
                if f["term"].lower() in seen_term:
                    continue
                seen_term.add(f["term"].lower())
                merged.append({k: f.get(k) for k in ("term", "category", "risk", "why", "suggestion", "source")})
            if not rf and ai.get("suggested_prompt") and ai["suggested_prompt"] != prompt and len(ai["suggested_prompt"]) <= MAX_PROMPT * 2:
                suggested = ai["suggested_prompt"]

    ms = int((time.time() - t0) * 1000)
    res = {
        "success": True,
        "prompt": prompt,
        "suggested_prompt": suggested,
        "changed": suggested != prompt,
        "findings": merged,
        "engine": "rules+ai" if ai_used else "rules",
        "ai_used": ai_used,
        "disclaimer": DISCLAIMER,
    }
    if not internal:
        try:
            _exec("INSERT INTO compliance_logs (at, ip, prompt_len, n_findings, use_ai, ms) VALUES (?,?,?,?,?,?)",
                  (int(time.time()), str(ip)[:64], len(prompt), len(merged), 1 if ai_used else 0, ms))
        except Exception:  # noqa: BLE001
            pass
    return res


def _rate_ok(ip):
    """同一 IP 每小时/每天限额；AI 每天全局限额。返回 (ok, use_ai_allowed, msg)。"""
    now = int(time.time())
    try:
        n1 = _rows("SELECT count(*) n FROM compliance_logs WHERE ip = ? AND at > ?", (ip, now - 3600))[0]["n"]
        n24 = _rows("SELECT count(*) n FROM compliance_logs WHERE ip = ? AND at > ?", (ip, now - 86400))[0]["n"]
        nai = _rows("SELECT count(*) n FROM compliance_logs WHERE use_ai = 1 AND at > ?", (now - 86400,))[0]["n"]
    except Exception:  # noqa: BLE001
        return True, True, ""
    if n1 >= IP_HOUR or n24 >= IP_DAY:
        return False, False, "检测太频繁，请稍后再试"
    return True, nai < AI_MAX_DAY, ""


def api_check(body, ip):
    """POST /public/compliance/check"""
    if not isinstance(body, dict):
        return 400, {"success": False, "message": "请求体不是 JSON 对象"}
    ok, ai_allowed, msg = _rate_ok(ip)
    if not ok:
        return 429, {"success": False, "message": msg}
    use_ai = body.get("use_ai", True)
    if isinstance(use_ai, str):
        use_ai = use_ai.lower() not in ("0", "false", "no")
    r = check(str(body.get("prompt") or ""), use_ai=bool(use_ai) and ai_allowed, ip=ip)
    if not r.get("success"):
        return 400, r
    return 200, {"success": True, "data": r}


def rules_public():
    c = _load_rules()
    cats = []
    for k, v in (c["meta"].get("categories") or {}).items():
        cats.append({"key": k, "name": v.get("name") if isinstance(v, dict) else str(v),
                     "advice": v.get("advice") if isinstance(v, dict) else ""})
    return {"success": True, "data": {
        "version": c["meta"].get("version"), "updated_at": c["meta"].get("updated_at"),
        "terms_count": len(c["rules"]), "categories": cats, "disclaimer": DISCLAIMER,
        "api": "POST /public/compliance/check  {\"prompt\": \"...\"}",
    }}


def suggest_internal(prompt):
    """给闸门用：只用规则做快速改写（不调 AI、不限流）。"""
    r = check(str(prompt or ""), use_ai=False, internal=True)
    if not r.get("success"):
        return {"success": False, "suggested_prompt": "", "findings": []}
    return {"success": True, "suggested_prompt": r.get("suggested_prompt") or "",
            "changed": bool(r.get("changed")), "findings": r.get("findings") or []}
