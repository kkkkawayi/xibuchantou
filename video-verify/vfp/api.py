"""视频 API 适配层：火山方舟/BytePlus 兼容格式（多数中转站也用这个）、OpenRouter、new-api 统一视频接口。

只做“提交 / 查询 / 下载 + 把原始响应全部留证”，判定逻辑在 verify.py。
"""
import json, re, time, urllib.parse, urllib.request, urllib.error
from pathlib import Path

STD_PROMPT = ("A red ceramic teapot on a wooden table by a window, steam rising from the spout, "
              "slow camera dolly-in, soft morning light, a cat walks past in the background")


def _http(method, url, key, body=None, raw=False, timeout=120, retries=2):
    """只对 GET 的网络层失败（status=0）重试。POST 一律不重试：请求可能已到服务端并建好付费任务，
    重试 = 重复扣费（RemoteDisconnected / IncompleteRead 都可能发生在服务端受理之后）。"""
    for i in range(retries + 1 if method == "GET" else 1):
        r = _http_once(method, url, key, body, raw, timeout)
        if r.get("status") != 0:
            return r
        time.sleep(2 * (i + 1))
    return r


def _http_once(method, url, key, body=None, raw=False, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
        "User-Agent": "vfp/0.1"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            b = r.read()
            hdr = {k.lower(): v for k, v in r.headers.items()}
            st = r.status
    except urllib.error.HTTPError as e:
        b, hdr, st = e.read(), {k.lower(): v for k, v in e.headers.items()}, e.code
    except Exception as e:  # 网络错误也留证
        return {"status": 0, "error": repr(e), "elapsed": round(time.time() - t0, 3)}
    out = {"status": st, "headers": hdr, "elapsed": round(time.time() - t0, 3)}
    if raw and st == 200:
        out["bytes"] = b
    else:
        txt = b.decode("utf-8", "replace")
        try:
            out["json"] = json.loads(txt)
        except Exception:
            out["text"] = txt[:4000]
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def download(url, dest, key=None, timeout=300):
    """带 key 的下载不自动跟随重定向（urllib 会把 Authorization 带去 CDN/存储主机）；
    拿到 Location 后不带 key 再取一次。"""
    hdrs = {"User-Agent": "vfp/0.1"}
    if key:
        hdrs["Authorization"] = f"Bearer {key}"
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            r = opener.open(urllib.request.Request(url, headers=hdrs), timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                return download(urllib.parse.urljoin(url, e.headers["Location"]), dest, key=None, timeout=timeout)
            raise
    else:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=timeout)
    with r:
        Path(dest).write_bytes(r.read())
        return {k.lower(): v for k, v in r.headers.items()}


class ArkCompat:
    """POST {base}/api/v3/contents/generations/tasks（火山方舟官方格式，Tokease 等中转也兼容）。"""
    kind = "ark"

    def __init__(self, base, key):
        self.base, self.key = base.rstrip("/"), key

    def body(self, model, prompt=STD_PROMPT, resolution="480p", ratio="16:9", duration=4, **extra):
        # 同时带 content（方舟原生）与 prompt（中转站“openai 接口方式”渠道要求）—— Tokease 部分渠道缺 prompt 会报错
        b = {"model": model, "content": [{"type": "text", "text": prompt}], "prompt": prompt,
             "resolution": resolution, "ratio": ratio, "duration": duration}
        b.update(extra)
        return b

    def create(self, body):
        return _http("POST", f"{self.base}/api/v3/contents/generations/tasks", self.key, body)

    @staticmethod
    def task_id(resp):
        j = resp.get("json") or {}
        return j.get("id") or j.get("task_id")

    def get(self, tid):
        return _http("GET", f"{self.base}/api/v3/contents/generations/tasks/{tid}", self.key)

    @staticmethod
    def state(resp):
        j = resp.get("json") or {}
        s = (j.get("status") or "").lower()
        if s in ("succeeded", "success", "completed"):
            return "done", (j.get("content") or {}).get("video_url")
        if s in ("failed", "expired", "cancelled", "canceled"):
            return "failed", None
        return "running", None


class OpenRouter:
    kind = "openrouter"

    def __init__(self, key, base="https://openrouter.ai/api/v1"):
        self.base, self.key = base, key

    def body(self, model, prompt=STD_PROMPT, resolution="480p", ratio="16:9", duration=4, **extra):
        b = {"model": model, "prompt": prompt, "resolution": resolution, "aspect_ratio": ratio, "duration": duration}
        b.update(extra)
        return b

    def create(self, body):
        return _http("POST", f"{self.base}/videos", self.key, body)

    @staticmethod
    def task_id(resp):
        return (resp.get("json") or {}).get("id")

    def get(self, tid):
        return _http("GET", f"{self.base}/videos/{tid}", self.key)

    def state(self, resp):
        j = resp.get("json") or {}
        s = j.get("status")
        if s == "completed":
            return "done", f"{self.base}/videos/{j['id']}/content?index=0"
        if s in ("failed", "cancelled", "expired"):
            return "failed", None
        return "running", None


class NewApiUnified:
    """new-api 的统一视频接口 POST /v1/video/generations（OpenAI 风格）。"""
    kind = "newapi"

    def __init__(self, base, key):
        self.base, self.key = base.rstrip("/"), key

    def body(self, model, prompt=STD_PROMPT, resolution="480p", ratio="16:9", duration=4, **extra):
        b = {"model": model, "prompt": prompt, "duration": duration,
             "metadata": {"resolution": resolution, "ratio": ratio}}
        b.update(extra)
        return b

    def create(self, body):
        return _http("POST", f"{self.base}/v1/video/generations", self.key, body)

    @staticmethod
    def task_id(resp):
        j = resp.get("json") or {}
        return j.get("task_id") or j.get("id")

    def get(self, tid):
        return _http("GET", f"{self.base}/v1/video/generations/{tid}", self.key)

    @staticmethod
    def state(resp):
        j = resp.get("json") or {}
        d = j.get("data") if isinstance(j.get("data"), dict) else j
        s = (d.get("status") or "").lower()
        url = d.get("url") or d.get("video_url") or (d.get("content") or {}).get("video_url")
        if s in ("succeeded", "success", "completed"):
            return "done", url
        if s in ("failed", "failure"):
            return "failed", None
        return "running", None


def safe_label(s):
    return re.sub(r"[^\w.-]", "_", str(s))[:120]


def nonce_prompt(prompt=STD_PROMPT):
    """验证请求加随机细节，免得中转站认出固定提示词、只把验证请求转给正品上游。"""
    import random
    extra = random.choice(["a blue mug", "a folded newspaper", "two lemons", "a brass key", "a paper crane", "a green apple"])
    return f"{prompt}, {extra} on the table"


def cancel(client, tid):
    """尽力取消（方舟兼容接口支持 DELETE 排队中的任务）。"""
    if client.kind == "ark":
        return _http("DELETE", f"{client.base}/api/v3/contents/generations/tasks/{tid}", client.key)
    return None


def run_job(client, body, outdir, label, poll_every=10, max_wait=1200, log=print, url_guard=None):
    """url_guard(url)：下载上游返回的视频地址前调用（对外服务用它挡 SSRF），抛异常即放弃下载。"""
    """提交→轮询→下载，返回留证记录（含每次 HTTP 响应、时间线）。"""
    outdir = Path(outdir); outdir.mkdir(parents=True, exist_ok=True)
    label = safe_label(label)
    rec = {"label": label, "client": client.kind, "request": body, "t_submit": time.time()}
    r = client.create(body)
    rec["create"] = {k: v for k, v in r.items() if k != "bytes"}
    tid = client.task_id(r)
    rec["task_id"] = tid
    if not tid:
        rec["result"] = "create_failed"
        log(label, "create failed", r.get("status"), str(r.get("json") or r.get("text"))[:300])
        return rec
    log(label, "submitted", tid, f"{r['elapsed']}s")
    polls = []
    while time.time() - rec["t_submit"] < max_wait:
        time.sleep(poll_every)
        g = client.get(tid)
        st, url = client.state(g)
        polls.append({"t": round(time.time() - rec["t_submit"], 1), "status": g.get("status"),
                      "state": st})
        rec["last_poll"] = {k: v for k, v in g.items() if k != "bytes"}
        if st == "done":
            rec["t_done"] = time.time()
            dest = outdir / f"{label}.mp4"
            try:
                if url_guard:
                    url_guard(url)
                rec["download_headers"] = download(url, dest, key=client.key if client.kind == "openrouter" else None)
                rec["video_url"] = url if client.kind != "openrouter" else "(openrouter content endpoint)"
                rec["file"] = str(dest)
                rec["result"] = "ok"
            except Exception as e:
                rec["result"] = f"download_failed: {e!r}"
            break
        if st == "failed":
            rec["result"] = "failed"
            break
    else:
        rec["result"] = "timeout"
    rec["polls"] = polls
    rec["latency_s"] = round(rec.get("t_done", time.time()) - rec["t_submit"], 1)
    try:
        (outdir / f"{label}.json").write_text(json.dumps(rec, indent=2, ensure_ascii=False, default=str))
    except Exception as e:
        rec["save_error"] = repr(e)
    log(label, rec["result"], f"{rec['latency_s']}s")
    return rec
