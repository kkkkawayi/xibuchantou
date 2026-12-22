#!/usr/bin/env python3
"""以普通用户 API Key 经 https://api.xibuchantou.com 逐类调用模型（上游灵鲸）。

python3 -I ops/model_test/model_test.py chat|stream|image|asr|video [模型名…]
Key 读 ~/.config/xishu/model-test-user.env 的 API_KEY；结果追加到 ~/.cache/xishu-model-test/results.jsonl（成片与 asr.wav 也放那里）。
视频按「时长×分辨率」预扣：Seedance 2.5 本站固定预扣约 ¥15.4、超分闸门要求余额 ≥¥16.5，余额不够要串行跑。
"""
import json, os, sys, time, uuid, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

BASE = "https://api.xibuchantou.com"
ENV = dict(l.strip().split("=", 1) for l in open(os.path.expanduser("~/.config/xishu/model-test-user.env")) if "=" in l and not l.startswith("#"))
KEY = ENV["API_KEY"]
HERE = os.path.expanduser("~/.cache/xishu-model-test")
os.makedirs(HERE, exist_ok=True)
CATALOG = json.loads(urllib.request.urlopen(BASE + "/catalog.json", timeout=60).read())["models"]
OUT = os.path.join(HERE, "results.jsonl")


def req(method, path, body=None, timeout=180, raw=None, ctype="application/json"):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    h = {"Authorization": "Bearer " + KEY, "User-Agent": "xishu-model-test/1.0"}
    if data is not None:
        h["Content-Type"] = ctype
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + path, data=data, headers=h, method=method), timeout=timeout) as r:
            txt = r.read().decode("utf-8", "replace")
            st = r.status
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace"); st = e.code
    except Exception as e:
        txt = "%s: %s" % (type(e).__name__, e); st = 0
    try:
        js = json.loads(txt)
    except ValueError:
        js = None
    return st, js, txt, round(time.time() - t0, 2)


def errmsg(js, txt):
    if isinstance(js, dict):
        e = js.get("error")
        if isinstance(e, dict):
            return (e.get("message") or e.get("code") or "")[:300]
        if e:
            return str(e)[:300]
        if js.get("message"):
            return str(js["message"])[:300]
    return txt[:300]


def record(row):
    row["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(OUT, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    flag = "OK " if row["ok"] else "FAIL"
    print("%s %-6s %-36s %5ss  %s" % (flag, row["kind"], row["model"], row.get("sec", ""), row.get("note", ""))[:260], flush=True)


def models(cat=None, kind=None):
    return [m["name"] for m in CATALOG if (cat is None or m["category"] == cat) and (kind is None or m["kind"] == kind)]


# ---------------------------------------------------------------- 对话

def one_chat(model, prompt="只回复两个字：收到", max_tokens=256):
    st, js, txt, sec = req("POST", "/v1/chat/completions", {
        "model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens})
    ok = st == 200 and isinstance(js, dict) and bool(js.get("choices"))
    note = ""
    if ok:
        msg = js["choices"][0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):
            content = json.dumps(content, ensure_ascii=False)
        rc = msg.get("reasoning_content") or msg.get("reasoning") or ""
        u = js.get("usage") or {}
        note = "回复=%r 推理=%d字 usage=%s/%s 实际型号=%s" % ((content or "")[:60], len(rc), u.get("prompt_tokens"), u.get("completion_tokens"), js.get("model"))
    else:
        note = "HTTP %s %s" % (st, errmsg(js, txt))
    record({"kind": "chat", "model": model, "ok": ok, "status": st, "sec": sec, "note": note})
    return ok


def phase_chat(names):
    names = names or models("text") + models("image", "openai")
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(lambda m: one_chat(m, "生成一张图片：一只橘猫坐在窗台上，水彩风格" if "seedream" in m else "只回复两个字：收到"), names))


def phase_stream(names):
    for model in names or ["deepseek-v4-flash"]:
        data = json.dumps({"model": model, "stream": True, "stream_options": {"include_usage": True}, "max_tokens": 64,
                           "messages": [{"role": "user", "content": "从1数到5，用逗号分隔"}]}).encode()
        h = {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"}
        t0 = time.time(); chunks = 0; text = ""; done = False; first = None; st = 0; err = ""
        try:
            with urllib.request.urlopen(urllib.request.Request(BASE + "/v1/chat/completions", data=data, headers=h), timeout=120) as r:
                st = r.status
                for line in r:
                    line = line.decode().strip()
                    if not line.startswith("data:"):
                        continue
                    p = line[5:].strip()
                    if p == "[DONE]":
                        done = True; break
                    chunks += 1
                    first = first or round(time.time() - t0, 2)
                    j = json.loads(p)
                    for c in j.get("choices") or []:
                        text += (c.get("delta") or {}).get("content") or ""
        except urllib.error.HTTPError as e:
            st = e.code; err = e.read().decode()[:200]
        except Exception as e:
            err = str(e)
        ok = st == 200 and done and chunks > 1
        record({"kind": "stream", "model": model, "ok": ok, "status": st, "sec": round(time.time() - t0, 2),
                "note": "首包%ss 分片%d [DONE]=%s 文本=%r %s" % (first, chunks, done, text[:40], err)})


# ---------------------------------------------------------------- 图片

def phase_image(names):
    for model in names or models("image", "image") + models("image", "openai"):
        st, js, txt, sec = req("POST", "/v1/images/generations", {
            "model": model, "prompt": "一只橘猫坐在窗台上，水彩风格", "size": ("2K" if "seedream" in model else "1024x1024"), "n": 1}, timeout=300)
        data = (js or {}).get("data") if isinstance(js, dict) else None
        ok = st == 200 and bool(data) and bool(data[0].get("url") or data[0].get("b64_json"))
        note = ("url=%s" % (data[0].get("url") or "b64")[:90]) if ok else "HTTP %s %s" % (st, errmsg(js, txt))
        record({"kind": "image", "model": model, "ok": ok, "status": st, "sec": sec, "note": note,
                "url": data[0].get("url") if ok else None})


# ---------------------------------------------------------------- 语音识别

def multipart(fields, fname, fpath, ctype):
    b = "----xishu" + uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (b, k, v)).encode())
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n" % (b, fname, ctype)).encode())
    parts.append(open(fpath, "rb").read())
    parts.append(("\r\n--%s--\r\n" % b).encode())
    return b"".join(parts), "multipart/form-data; boundary=" + b


def phase_asr(names):
    for model in names or models("audio"):
        raw, ct = multipart({"model": model}, "asr.wav", os.path.join(HERE, "asr.wav"), "audio/wav")
        st, js, txt, sec = req("POST", "/v1/audio/transcriptions", raw=raw, ctype=ct, timeout=300)
        text = (js or {}).get("text") if isinstance(js, dict) else None
        ok = st == 200 and bool(text)
        record({"kind": "asr", "model": model, "ok": ok, "status": st, "sec": sec,
                "note": ("转写=%r" % text[:80]) if ok else "HTTP %s %s" % (st, errmsg(js, txt))})


# ---------------------------------------------------------------- 视频

VIDEO_CASES = {
    # 按 token 计费的 Seedance（/v1/video/generations，参数放 metadata）
    "seedance2.0-mini": ("gen", {"metadata": {"resolution": "480p", "ratio": "16:9", "duration": 4, "generate_audio": False}}),
    "Seedance 2.0": ("gen", {"metadata": {"resolution": "480p", "ratio": "16:9", "duration": 4, "generate_audio": False}}),
    "seedance2.5": ("gen", {"metadata": {"resolution": "480p", "ratio": "16:9", "duration": 4, "generate_audio": False}}),
    # 按秒计费（/v1/videos，请求体照上游文档）
    "wan3.0-video": ("videos", {"duration": 2, "resolution": "480P", "ratio": "16:9", "metadata": {"generate_audio": False}}),
    "MiniMax-H3-Lite": ("videos", {"duration": 4, "resolution": "480P", "ratio": "16:9"}),
    "happyhorse-1.1-t2v": ("videos", {"duration": 3, "resolution": "480P", "ratio": "16:9", "metadata": {"generate_audio": False}}),
    "Kling-3.0": ("videos", {"seconds": "3", "size": "1280x720", "metadata": {"sound": "off"}}),
    "Seedance 2.0-chaofen": ("videos", {"duration": 4, "resolution": "720p", "ratio": "16:9", "metadata": {"generate_audio": False}}),
}
PROMPT = "清晨的湖面，薄雾缓缓飘动，一只白鹭掠过水面，镜头缓慢推进"


def poll(kind, tid, limit=900):
    path = ("/v1/video/generations/" if kind == "gen" else "/v1/videos/") + urllib.request.quote(tid, safe="")
    t0 = time.time(); last = None
    while time.time() - t0 < limit:
        st, js, txt, _ = req("GET", path, timeout=60)
        if isinstance(js, dict):
            view = js.get("data") if isinstance(js.get("data"), dict) and ("status" in js["data"]) else js
            status = str(view.get("status") or "").lower()
            last = (st, view)
            if status in ("completed", "succeeded", "success"):
                return True, view, round(time.time() - t0)
            if status in ("failed", "failure", "cancelled", "expired"):
                return False, view, round(time.time() - t0)
        time.sleep(15)
    return None, last and last[1], round(time.time() - t0)


def video_url(view):
    if not isinstance(view, dict):
        return ""
    for v in [(view.get("output") or {}).get("video_url") if isinstance(view.get("output"), dict) else None,
              (view.get("content") or {}).get("video_url") if isinstance(view.get("content"), dict) else None,
              view.get("video_url"), view.get("result_url"), view.get("url")]:
        if isinstance(v, str) and v.startswith("http"):
            return v
    md = view.get("metadata") if isinstance(view.get("metadata"), dict) else {}
    return md.get("url") or ""


def one_video(model):
    kind, extra = VIDEO_CASES[model]
    body = dict({"model": model, "prompt": PROMPT}, **extra)
    path = "/v1/video/generations" if kind == "gen" else "/v1/videos"
    st, js, txt, sec = req("POST", path, body, timeout=120)
    tid = ""
    if isinstance(js, dict):
        d = js.get("data") if isinstance(js.get("data"), dict) else {}
        tid = js.get("task_id") or js.get("id") or d.get("task_id") or d.get("id") or ""
    if st != 200 or not tid:
        record({"kind": "video", "model": model, "ok": False, "status": st, "sec": sec, "note": "提交失败 HTTP %s %s" % (st, errmsg(js, txt))})
        return
    print("     提交 %s → %s" % (model, tid), flush=True)
    ok, view, waited = poll(kind, tid)
    url = video_url(view)
    size = 0
    if ok and url:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=120) as r:
                blob = r.read(); size = len(blob)
            with open(os.path.join(HERE, "video-%s.mp4" % model.replace(" ", "_")), "wb") as f:
                f.write(blob)
        except Exception as e:
            url += " (下载失败 %s)" % e
    note = "任务 %s 等待%ss %s" % (tid, waited, ("成片 %dKB %s" % (size // 1024, url[:80])) if ok else ("失败/超时 %s" % json.dumps(view, ensure_ascii=False)[:250]))
    record({"kind": "video", "model": model, "ok": bool(ok and size > 10000), "status": st, "sec": waited, "note": note, "task_id": tid, "url": url})


def phase_video(names):
    names = names or list(VIDEO_CASES)
    with ThreadPoolExecutor(3) as ex:
        list(ex.map(one_video, names))


if __name__ == "__main__":
    {"chat": phase_chat, "stream": phase_stream, "image": phase_image, "asr": phase_asr, "video": phase_video}[sys.argv[1]](sys.argv[2:])
