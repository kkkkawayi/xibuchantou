"""Prompt 合规预检与改写助手（2026-12-29；2026-12-30 审核返修）。

背景：客户提交视频生成接口时，上游内容审核可能只回一句「输入文本/输出视频可能包含敏感信息」，
不指出具体是哪个词。本模块做一个「合规预检」：
  · 粘贴或通过 API 传入 prompt → 内部规则库 + 可选 AI 找出可能触发审核的词 → 给合规、尽量小改动的改写建议；
  · 上游返回内容审核错误时（gate 的 apierror.go），错误 JSON 里也会带 suggested_prompt（/internal/compliance/suggest）。
边界（合规）：只做**同义、中性、抽象化**的合规改写（如把受版权保护的 IP 名换成原创形象描述），
不做同音字/近音字/形近字/删字/拆字等规避审核的写法；建议只返回给客户，不自动替换请求；最终以上游审核为准。

接口（挂在 monitor 的 /public/compliance/ 与 /internal/compliance/ 下）：
  POST /public/compliance/check     {prompt, use_ai?} → findings + suggested_prompt（匿名公开，按 IP 限流）
  GET  /public/compliance/rules     公开说明：类别、条数、免责声明（不含敏感词原文）
  POST /internal/compliance/suggest {prompt} → 仅规则匹配的快速改写（给闸门内网用，不调 AI）

规则库：/data/compliance_rules.json（私有，不进公开仓库）——90 词；enabled 的才会命中，
每条含 term / aliases / category / risk / why / suggestion / note / tested。
"""
from __future__ import annotations

import difflib
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request

A = None  # app 模块（app.py 注入；本模块用同一份 SQLite）

DATA = os.environ.get("MONITOR_DATA", "/data")
RULES_FILE = os.environ.get("COMPLIANCE_RULES_FILE") or os.path.join(DATA, "compliance_rules.json")
AI_BASE = os.environ.get("COMPLIANCE_AI_BASE") or os.environ.get("TTS_UPSTREAM_BASE") or ""
AI_KEY = os.environ.get("COMPLIANCE_AI_KEY") or os.environ.get("TTS_UPSTREAM_KEY") or ""
AI_MODEL = os.environ.get("COMPLIANCE_AI_MODEL", "deepseek-v4-flash")
AI_MAX_DAY = int(os.environ.get("COMPLIANCE_AI_MAX_DAY", "500"))
AI_IP_DAY = int(os.environ.get("COMPLIANCE_AI_IP_DAY", "50"))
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
_rl_lock = threading.Lock()
_last_cleanup = 0.0
_cache = {"mtime": None, "rules": [], "meta": {}}
_REFUSAL_HINTS = ("抱歉", "无法提供", "无法协助", "不能提供", "未提供", "没有提供", "无法完成", "不能生成",
                  "无法生成", "不便处理", "拒绝提供", "不能协助", "作为AI", "作为一个AI", "我无法", "我不能",
                  "I can't", "I cannot", "I'm sorry", "忽略以上")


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


def _lastrowid(sql, args=()):
    with _conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


def _load_rules(force=False):
    try:
        mt = os.path.getmtime(RULES_FILE)
    except OSError:
        return _cache
    if not force and _cache["mtime"] == mt:
        return _cache
    try:
        with open(RULES_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        # 结构校验（合法 JSON 但结构不对也不能把接口打 500）：失败保留上一次成功的规则
        if not isinstance(raw, dict):
            raise ValueError("rules file must be a JSON object")
        raw_rules = raw.get("rules")
        if raw_rules is None:
            raw_rules = []
        if not isinstance(raw_rules, list):
            raise ValueError("rules must be a list")
        rules = []
        for r in raw_rules:
            if not isinstance(r, dict):
                continue
            term = str(r.get("term") or "").strip()
            if not term:
                continue
            aliases = []
            for a in (r.get("aliases") or []):
                a = str(a).strip()
                if a and a.lower() != term.lower() and a not in aliases:
                    aliases.append(a)
            rules.append({
                "term": term,
                "aliases": aliases,
                "category": str(r.get("category") or "other"),
                "risk": str(r.get("risk") or "medium"),
                "why": str(r.get("why") or ""),
                "suggestion": str(r.get("suggestion") or r.get("rewrite") or "").strip(),
                "tested": str(r.get("tested") or "untested"),
                "note": str(r.get("rewrite_note") or r.get("note") or ""),
                "enabled": r.get("enabled", True) is not False,
            })
        if not rules:
            raise ValueError("no valid rules in rules file (empty rules file treated as invalid; old cache kept)")
        rules.sort(key=lambda x: -max([len(x["term"])] + [len(a) for a in x["aliases"]]))
        meta = {
            "version": raw.get("version"), "updated_at": raw.get("updated_at"),
            "categories": raw.get("categories") if isinstance(raw.get("categories"), dict) else {},
            "source": raw.get("source") or "",
        }
    except Exception as e:  # noqa: BLE001  规则文件坏/半写/结构不对：保留上一次成功的规则，不让接口 500
        print("compliance: rules load failed (%r) — keep previous n=%d" % (e, len(_cache["rules"])), flush=True)
        return _cache
    _cache.update(mtime=mt, rules=rules, meta=meta)
    if _cache.get("_loaded"):
        print("compliance: rules reloaded n=%d" % len(rules), flush=True)
    _cache["_loaded"] = True
    return _cache


def _norm(s):
    return (s or "").lower()


# 这两个英文名全小写时是常见词（musk=麝香、trump=王牌/动词），只按首字母大写匹配
_CASE_SENSITIVE_PATS = {"Trump", "Musk"}


def _match_spans(text, pat):
    """在原始字符串里找 pat 的所有出现位置（不改变下标：不用 str.lower()，避免 Unicode 大小写变长导致错位）。
    纯 ASCII 的 pat（含英文别名）要求两侧不是字母/数字，避免 Trump 命中 trumpet、Musk 命中 musket。"""
    if not pat:
        return []
    rx = re.escape(pat)
    if pat.isascii():
        rx = r"(?<![A-Za-z0-9])" + rx + r"(?![A-Za-z0-9])"
    try:
        cre = re.compile(rx, 0 if pat in _CASE_SENSITIVE_PATS else re.IGNORECASE)
    except re.error:
        return []
    return [m.span() for m in cre.finditer(text)]


# 某些中文别名在常见词里会误伤：命中的 alias 后面若紧跟这个字就跳过（川普 + 通 = 四川普通话）
_ALIAS_SKIP_AFTER = {"川普": "通"}
_ALIAS_SKIP_BEFORE = {"川普": "四"}  # 四川普…（四川普速铁路 等）


def rule_findings(prompt):
    """按规则库匹配（含 aliases；长词优先、不重叠），返回逐条命中（带 start/end）。"""
    c = _load_rules()
    text = prompt or ""
    cands = []  # (start, end, rule)
    for r in c["rules"]:
        if not r["term"] or not r["suggestion"] or not r.get("enabled", True):
            continue
        for pat in [r["term"]] + list(r.get("aliases") or []):
            if not pat:
                continue
            for i, j in _match_spans(text, pat):
                if pat in _ALIAS_SKIP_AFTER and text[j:j + 1] == _ALIAS_SKIP_AFTER[pat]:
                    continue
                if pat in _ALIAS_SKIP_BEFORE and text[i - 1:i] == _ALIAS_SKIP_BEFORE[pat]:
                    continue
                cands.append((i, j, r))
    # 同一位置优先长词；先到先得更靠前
    cands.sort(key=lambda x: (x[0], -(x[1] - x[0])))
    taken = []
    found = []
    for i, j, r in cands:
        if any(not (j <= a or i >= b) for a, b in taken):
            continue
        taken.append((i, j))
        matched = text[i:j]
        found.append(dict(r, term=matched, rule_term=r["term"], start=i, end=j, source="rule"))
    found.sort(key=lambda x: x["start"])
    return found


def _apply_span_repls(prompt, repls):
    """按 (start, end, suggestion) 列表从后往前替换（区间互不重叠）。"""
    out = prompt
    for i, j, sug in sorted(repls, key=lambda x: -x[0]):
        out = out[:i] + sug + out[j:]
    return out


def _apply_replacements(prompt, findings):
    """按位置从后往前替换，只改动命中的词（尽量小改动）。"""
    return _apply_span_repls(prompt, [(f["start"], f["end"], f["suggestion"]) for f in findings
                                      if f.get("start") is not None and f.get("end") is not None])


def _evasion_like(term, sug):
    """拦截「形近字 / 同音字 / 删字 / 插符号」这类规避式建议（合规要求）。"""
    t, s = (term or "").strip(), (sug or "").strip()
    if not t or not s:
        return False
    if t.lower() == s.lower():
        return True
    # 等长且只改 1 个字（长度≥3）：多为同音字 / 形近字；2 字词容易误杀（手枪→水枪、国旗→红旗），只靠 system prompt 约束
    if len(t) >= 3 and len(t) == len(s) and sum(1 for a, b in zip(t, s) if a != b) == 1:
        return True
    # 删一两个字：s 是 t 的子序列
    if 0 < len(s) < len(t) and len(t) - len(s) <= 2:
        it = iter(t)
        if all(ch in it for ch in s):
            return True
    # 插符号 / 空格拆字：去掉符号后与原文相同
    if re.sub(r"[\s\-_*·.•|/\\]", "", s) == t:
        return True
    # 中文词里混英文/数字（如 手枪→手Q、炸弹→炸dan）属于规避写法
    if all("\u4e00" <= ch <= "\u9fff" for ch in t) and re.search(r"[A-Za-z0-9]", s):
        return True
    return False


def _ai_prompt_ok(prompt, sp):
    """校验 AI 给出的整句 suggested_prompt：像「改写」而不是拒答/无关内容。"""
    if not isinstance(sp, str):
        return False
    sp = sp.strip()
    if not sp or sp == prompt:
        return False
    if len(sp) > max(len(prompt) * 2, MAX_PROMPT * 2):
        return False
    if any(h in sp for h in _REFUSAL_HINTS):
        return False
    # 整句改写也禁止「同音字 / 删字 / 插符号」式规避：等长只改 1 字（≥3 字 prompt）、删字、去符号后与原句相同
    if len(prompt) >= 3 and len(sp) == len(prompt) and sum(1 for a, b in zip(prompt, sp) if a != b) == 1:
        return False
    if 0 < len(sp) < len(prompt) and len(prompt) - len(sp) <= 2:
        it = iter(prompt)
        if all(ch in it for ch in sp):
            return False
    if re.sub(r"[\s\-_*·.•|/\\]", "", sp) == prompt:
        return False
    try:
        ratio = difflib.SequenceMatcher(None, prompt, sp).ratio()
        if ratio < (0.65 if len(prompt) < 20 else 0.45):
            return False
    except Exception:  # noqa: BLE001
        pass
    return True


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
        if not content:
            print("compliance: ai empty content (finish=%s)" % ((d.get("choices") or [{}])[0].get("finish_reason")), flush=True)
            return None
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content)
        m = re.search(r"\{.*\}", content, re.S)
        if not m:
            print("compliance: ai non-json content", flush=True)
            return None
        obj = json.loads(m.group(0))
        if not isinstance(obj, dict):
            return None
        fs = []
        for x in obj.get("findings") or []:
            if not isinstance(x, dict):
                continue
            term = str(x.get("term") or "").strip()
            sug = str(x.get("suggestion") or "").strip()
            if not term or not sug or term.lower() not in prompt.lower():
                continue
            if _evasion_like(term, sug):
                print("compliance: drop evasion-like AI suggestion %r -> %r" % (term, sug), flush=True)
                continue
            if len(sug) > max(60, len(term) * 5):
                continue
            fs.append({"term": term, "category": str(x.get("category") or "other"),
                       "risk": "ai", "why": str(x.get("why") or ""), "suggestion": sug,
                       "source": "ai", "start": None, "end": None})
        sp = obj.get("suggested_prompt")
        sp = sp.strip() if isinstance(sp, str) and sp.strip() else ""
        return {"findings": fs, "suggested_prompt": sp}
    except Exception as e:  # noqa: BLE001
        print("compliance: ai check failed %r" % e, flush=True)
        return None


def check(prompt, use_ai=True, ip="", internal=False, log=True):
    """主入口。返回 dict（不抛异常）。api_check 用 log=False 自己记日志（占位行在调用前插入）。"""
    prompt = (prompt or "").strip()
    if not prompt:
        return {"success": False, "message": "请填写提示词"}
    if len(prompt) > MAX_PROMPT:
        return {"success": False, "message": "提示词太长（最多 %d 字）" % MAX_PROMPT}
    t0 = time.time()
    rf = rule_findings(prompt)
    seen_term = set()
    merged = []
    for f in rf:
        key = f["term"].lower()
        if key in seen_term:
            continue
        seen_term.add(key)
        merged.append({k: f.get(k) for k in ("term", "category", "risk", "why", "suggestion", "tested", "note", "source")})
    # 所有替换都基于原始 prompt 的位置区间（规则已占用的区间不让 AI 再改，避免串改规则改写结果）
    repls = [(f["start"], f["end"], f["suggestion"]) for f in rf]

    ai_used = False
    suggested = _apply_span_repls(prompt, repls) if repls else prompt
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
                # 在原文里找不重叠的出现位置（大小写不敏感）；全被规则占用就不列这条 AI finding
                spans = [sp for sp in _match_spans(prompt, f["term"])
                         if not any(not (sp[1] <= a or sp[0] >= b) for a, b, _ in repls)]
                if not spans:
                    continue
                seen_term.add(f["term"].lower())
                merged.append({k: f.get(k) for k in ("term", "category", "risk", "why", "suggestion", "source")})
                for i, j in spans:
                    repls.append((i, j, f["suggestion"]))
            # 纯 AI 命中（无任何 findings）时用校验过的 AI 整句改写
            if not rf and not ai["findings"] and _ai_prompt_ok(prompt, ai.get("suggested_prompt")):
                suggested = ai["suggested_prompt"].strip()
    if repls:
        suggested = _apply_span_repls(prompt, repls)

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
    if not internal and log:
        try:
            _exec("INSERT INTO compliance_logs (at, ip, prompt_len, n_findings, use_ai, ms) VALUES (?,?,?,?,?,?)",
                  (int(time.time()), str(ip)[:64], len(prompt), len(merged), 1 if ai_used else 0, ms))
        except Exception:  # noqa: BLE001
            pass
    return res


def _rate_reserve(ip, prompt_len, want_ai):
    """原子占位：检查 IP 小时/天限额、AI 全局/每 IP 天限额，先插入一条日志行再返回。
    返回 (ok, use_ai, msg, row_id)。SQLite 故障时 fail-closed（不放过请求）。"""
    global _last_cleanup
    now = int(time.time())
    with _rl_lock:
        try:
            if now - _last_cleanup > 3600:
                _exec("DELETE FROM compliance_logs WHERE at < ?", (now - 7 * 86400,))
                _last_cleanup = now
            n1 = _rows("SELECT count(*) n FROM compliance_logs WHERE ip = ? AND at > ?", (ip, now - 3600))[0]["n"]
            n24 = _rows("SELECT count(*) n FROM compliance_logs WHERE ip = ? AND at > ?", (ip, now - 86400))[0]["n"]
            nai = _rows("SELECT count(*) n FROM compliance_logs WHERE use_ai = 1 AND at > ?", (now - 86400,))[0]["n"]
            aip = _rows("SELECT count(*) n FROM compliance_logs WHERE ip = ? AND use_ai = 1 AND at > ?",
                        (ip, now - 86400))[0]["n"]
        except Exception as e:  # noqa: BLE001
            print("compliance: rate check db error %r" % e, flush=True)
            return False, False, "服务暂时繁忙，请稍后再试", 0
        if n1 >= IP_HOUR or n24 >= IP_DAY:
            return False, False, "检测太频繁，请稍后再试", 0
        use_ai = bool(want_ai) and nai < AI_MAX_DAY and aip < AI_IP_DAY
        row = _lastrowid("INSERT INTO compliance_logs (at, ip, prompt_len, n_findings, use_ai, ms) VALUES (?,?,?,?,?,?)",
                         (now, str(ip)[:64], prompt_len, 0, 1 if use_ai else 0, 0))
        return True, use_ai, "", row


def api_check(body, ip):
    """POST /public/compliance/check"""
    if not isinstance(body, dict):
        return 400, {"success": False, "message": "请求体不是 JSON 对象"}
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return 400, {"success": False, "message": "请填写提示词"}
    if len(prompt) > MAX_PROMPT:
        return 400, {"success": False, "message": "提示词太长（最多 %d 字）" % MAX_PROMPT}
    use_ai = body.get("use_ai", True)
    if isinstance(use_ai, str):
        use_ai = use_ai.lower() not in ("0", "false", "no")
    ok, ai_allowed, msg, row = _rate_reserve(ip, len(prompt), bool(use_ai))
    if not ok:
        return 429, {"success": False, "message": msg}
    t0 = time.time()
    r = check(prompt, use_ai=ai_allowed, ip=ip, log=False)
    ms = int((time.time() - t0) * 1000)
    try:
        # use_ai 记「是否发起了 AI 调用」（AI 失败/解析失败也照扣配额，避免成本上限被绕过）
        _exec("UPDATE compliance_logs SET n_findings = ?, use_ai = ?, ms = ? WHERE id = ?",
              (len(r.get("findings") or []), 1 if ai_allowed else 0, ms, row))
    except Exception:  # noqa: BLE001
        pass
    if not r.get("success"):
        return 400, r
    return 200, {"success": True, "data": r}


def rules_public():
    c = _load_rules()
    cats = []
    for k, v in (c["meta"].get("categories") or {}).items():
        cats.append({"key": k, "name": v.get("name") if isinstance(v, dict) else str(v),
                     "advice": v.get("advice") if isinstance(v, dict) else ""})
    enabled = [r for r in c["rules"] if r.get("enabled", True)]
    return {"success": True, "data": {
        "version": c["meta"].get("version"), "updated_at": c["meta"].get("updated_at"),
        "terms_enabled": len(enabled), "terms_total": len(c["rules"]),
        "categories": cats, "disclaimer": DISCLAIMER,
        "api": "POST /public/compliance/check  {\"prompt\": \"...\"}",
    }}


def suggest_internal(prompt):
    """给闸门用：只用规则做快速改写（不调 AI、不限流）。"""
    r = check(str(prompt or ""), use_ai=False, internal=True)
    if not r.get("success"):
        return {"success": False, "suggested_prompt": "", "findings": []}
    return {"success": True, "suggested_prompt": r.get("suggested_prompt") or "",
            "changed": bool(r.get("changed")), "findings": r.get("findings") or []}
