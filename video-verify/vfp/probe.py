"""按 API Key 做来源探测。

免费阶段（不会出片、不扣费）：
  1. 站点识别：/api/status（new-api 系）、响应头 x-new-api-version、/v1/models 里的视频模型与端点类型
  2. 上游报错探针：给每个视频模型发一个“duration=3（全型号非法）+ 首帧图片地址不可下载”的请求。
     - 真火山方舟会在创建时同步拒绝，报错带 Ark 请求 ID（021 + 毫秒时间戳 + 机器码）
     - 其它后端（逆向/二次封装）要么照单全收、异步失败，要么报错格式完全不同
     - 若被异步受理，轮询结果里常会泄露“真实上游模型 ID”
  ⚠ 绝不使用“对某些型号合法、对另一些非法”的参数做探针 —— 2026-10-24 实测踩过：
    OpenRouter 上 seedance-2.0 接受 4K，一个“报错探针”变成了一条 $3.6 的 4K 视频。
付费阶段（需显式确认）：出一条最便宜的 480p/4s → 下载 → verify.verify() 全套判定。
"""
import json, re, time
from . import api

ARK_REQ_ID = re.compile(r"Request id: (0\d{12}[0-9a-f]{20,})", re.I)
TOS_STYLE = re.compile(r"tos: request error|Reference material .* could not be prepared", re.I)
BAD_IMG = "https://example.invalid/vfp-probe-none.png"

VIDEO_HINTS = ("video", "seedance", "kling", "hailuo", "minimax-h", "vidu", "wan", "veo", "sora", "happyhorse", "jimeng")


def discover(base, key):
    out = {"base": base}
    st = api._http("GET", f"{base.rstrip('/')}/api/status", key)
    j = st.get("json") or {}
    d = j.get("data") if isinstance(j.get("data"), dict) else {}
    out["platform"] = {"new_api_version": (st.get("headers") or {}).get("x-new-api-version") or d.get("version"),
                       "system_name": d.get("system_name"), "server_address": d.get("server_address"),
                       "is_new_api_family": bool(d) or "x-new-api-version" in (st.get("headers") or {})}
    m = api._http("GET", f"{base.rstrip('/')}/v1/models", key)
    models = ((m.get("json") or {}).get("data")) or []
    vids = [x for x in models if any(h in (x.get("id", "") + json.dumps(x.get("supported_endpoint_types", []))).lower()
                                     for h in VIDEO_HINTS) and "image" not in json.dumps(x.get("supported_endpoint_types", []))]
    out["video_models"] = [{"id": x["id"], "endpoints": x.get("supported_endpoint_types"), "owned_by": x.get("owned_by")} for x in vids]
    out["n_models"] = len(models)
    return out


def classify_error(text):
    t = text or ""
    if "insufficient_user_quota" in t or "预扣费额度失败" in t:
        return "relay-quota", "余额不足，请求在中转站计费层就被拦下，没到上游（充值后重测）"
    if ARK_REQ_ID.search(t):
        return "volc-ark-sync", "火山方舟/BytePlus 原生报错格式（Ark 请求 ID），像是直连官方 API"
    if TOS_STYLE.search(t):
        return "non-ark-backend", "非 Ark 报错格式（素材经二次封装服务转存 TOS），不是直连方舟"
    if "Request id" not in t and ("model_price_error" in t or "不支持" in t):
        return "relay-validator", "中转站自身参数校验"
    return "unknown", ""


def ark_error_probe(base, key, model, wait_async=True):
    cli = api.ArkCompat(base, key)
    body = cli.body(model, prompt="vfp probe: a cat walking", duration=3)  # 3s 对 Seedance 2.x/2.5 全部非法
    body["content"].append({"type": "image_url", "image_url": {"url": BAD_IMG}, "role": "first_frame"})
    r = cli.create(body)
    rec = {"model": model, "create_status": r.get("status"), "create_elapsed": r.get("elapsed")}
    txt = json.dumps(r.get("json") or r.get("text"), ensure_ascii=False)
    rec["create_body"] = txt[:800]
    tid = cli.task_id(r)
    if tid:
        # 被受理 = 这条渠道没有同步校验素材；立刻尝试取消，防止某些渠道丢图后照常文生视频扣费
        rec["accepted_invalid_image"] = True
        c = api.cancel(cli, tid)
        rec["cancel_status"] = c.get("status") if c else None
    if tid and wait_async:
        for _ in range(12):
            time.sleep(5)
            g = cli.get(tid)
            j = g.get("json") or {}
            if (j.get("status") or "").lower() in ("failed", "succeeded", "expired"):
                rec["async_status"] = j.get("status")
                rec["upstream_model_leak"] = j.get("model")
                txt = json.dumps(j.get("error") or j, ensure_ascii=False)
                rec["async_error"] = txt[:800]
                break
    else:
        rec["accepted_invalid_image"] = False
    rec["error_class"], rec["error_note"] = classify_error(txt)
    if not rec.get("upstream_model_leak"):
        m = re.search(r"for model ([\w.-]+)", txt)
        rec["upstream_model_leak"] = m.group(1) if m else None
    m = ARK_REQ_ID.search(txt)
    if m:
        rec["ark_request_id"] = m.group(1)
        try:
            # 形如 02 + 13 位毫秒时间戳 + 机器/序列号
            rec["ark_request_time_utc"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(int(m.group(1)[2:15]) / 1000))
        except Exception:
            pass
    return rec


def free_probe(base, key, models=None, log=print):
    rep = discover(base, key)
    targets = models or [m["id"] for m in rep["video_models"] if "seedance" in m["id"].lower()]
    rep["error_probes"] = []
    for m in targets:
        r = ark_error_probe(base, key, m)
        log(m, r["error_class"], r.get("upstream_model_leak") or "", r["error_note"])
        rep["error_probes"].append(r)
    return rep
