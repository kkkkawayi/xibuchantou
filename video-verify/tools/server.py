#!/usr/bin/env python3
"""视频 API 指纹验证 · 本机网页功能区（只监听 127.0.0.1，密钥只在内存里用，不落盘）。

  python3 verify_video.py serve        # → http://127.0.0.1:8767
"""
import json, re, sys, time, traceback, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vfp import verify, probe, api  # noqa: E402

UPLOADS = ROOT / "reports" / "uploads"
PAGE = Path(__file__).with_name("ui.html")


def _json(h, code, obj):
    b = json.dumps(obj, ensure_ascii=False, default=str).encode()
    h.send_response(code)
    h.send_header("Content-Type", "application/json; charset=utf-8")
    h.send_header("Content-Length", str(len(b)))
    h.end_headers()
    h.wfile.write(b)


def _slim(r):
    """前端只要结论、识别、检查项和关键特征。"""
    f = r["features"]
    return {"verdict": r["verdict"], "claim": r["claim"], "identified": r["identified"], "checks": r["checks"],
            "key": {"dims": f"{f['video']['width']}×{f['video']['height']}", "codec": f"{f['video']['codec']} {f['video']['profile']}",
                    "pix_fmt": f["video"]["pix_fmt"], "fps": f["video"]["fps"], "frames": f["video"]["frames"],
                    "bitrate": f["video"]["bitrate"], "encoder": f["container"]["encoder_tag"],
                    "x264": f["video"].get("encoder_sei"),
                    "audio": f["audio"], "c2pa": {k: f["c2pa"].get(k) for k in (
                        "verdict", "model_name", "signer", "software_agent", "time", "log_id", "failures", "note")}}}


class H(BaseHTTPRequestHandler):
    server_version = "vfp/0.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[vfp] " + (fmt % args) + "\n")

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            b = PAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif self.path == "/api/matrix":
            p = ROOT / "reports" / "fraud-matrix.json"
            _json(self, 200, json.loads(p.read_text()) if p.exists() else [])
        elif self.path == "/api/evidence":
            p = ROOT / "reports" / "tokease" / "evidence.json"
            _json(self, 200, json.loads(p.read_text()) if p.exists() else {})
        else:
            _json(self, 404, {"error": "not found"})

    def _local_only(self):
        """防 CSRF / DNS rebinding：Host 必须是本机地址，跨站来源一律拒绝。"""
        host = (self.headers.get("Host") or "").split(":")[0]
        origin = self.headers.get("Origin") or ""
        if host not in ("127.0.0.1", "localhost"):
            return False
        return not origin or re.match(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$", origin) is not None

    def do_POST(self):
        try:
            if not self._local_only():
                return _json(self, 403, {"error": "只接受本机页面请求"})
            n = int(self.headers.get("Content-Length") or 0)
            if self.path == "/api/analyze":
                if n <= 0 or n > 300 * 1024 * 1024:
                    return _json(self, 413, {"error": "文件为空或太大（>300MB）"})
                UPLOADS.mkdir(parents=True, exist_ok=True)
                dest = UPLOADS / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.mp4"
                dest.write_bytes(self.rfile.read(n))
                claim = json.loads(self.headers.get("X-Claim") or "{}")
                claim = {k: v for k, v in claim.items() if v not in (None, "", 0)}
                if "duration" in claim:
                    claim["duration"] = int(claim["duration"])
                return _json(self, 200, _slim(verify.verify(dest, claim=claim or None)))
            if not (self.headers.get("Content-Type") or "").startswith("application/json") or n <= 0 or n > 1_000_000:
                return _json(self, 415, {"error": "需要 application/json"})
            body = json.loads(self.rfile.read(n) or b"{}")
            base, key = (body.get("base") or "").strip(), (body.get("key") or "").strip()
            if self.path == "/api/probe":
                if not base or not key:
                    return _json(self, 400, {"error": "需要 base 与 key"})
                models = [m.strip() for m in (body.get("models") or "").split(",") if m.strip()] or None
                return _json(self, 200, probe.free_probe(base, key, models=models, log=lambda *a: None))
            if self.path == "/api/verify-key":
                if body.get("confirm") is not True:
                    return _json(self, 400, {"error": "付费实测需要勾选确认"})
                cli = api.ArkCompat(base, key)
                label = api.safe_label(f"{time.strftime('%m%d%H%M%S')}-{body['model']}")
                res, ratio, dur = body.get("resolution", "480p"), body.get("ratio", "16:9"), int(body.get("duration", 4))
                rec = api.run_job(cli, cli.body(body["model"], prompt=api.nonce_prompt(), resolution=res, ratio=ratio, duration=dur),
                                  ROOT / "refs" / "relay" / "web", label, log=lambda *a: None)
                if rec.get("result") != "ok":
                    return _json(self, 200, {"error": f"出片失败：{rec.get('result')}",
                                             "create": rec.get("create", {}).get("json"),
                                             "last": (rec.get("last_poll") or {}).get("json")})
                lp = (rec.get("last_poll") or {}).get("json") or {}
                meta = {"t_submit": rec["t_submit"], "t_done": rec.get("t_done"), "task_id": rec.get("task_id"),
                        "usage_tokens": (lp.get("usage") or {}).get("completion_tokens"),
                        "resp_model": lp.get("model"), "video_url": rec.get("video_url")}
                claim = {"model": body.get("claim"), "resolution": res, "ratio": ratio, "duration": dur, "audio": True}
                r = _slim(verify.verify(rec["file"], claim=claim, api_meta=meta))
                r["api"] = {"latency_s": rec.get("latency_s"), "task_id": rec.get("task_id"),
                            "resp_model": lp.get("model"), "usage": lp.get("usage")}
                return _json(self, 200, r)
            _json(self, 404, {"error": "not found"})
        except Exception as e:
            traceback.print_exc()
            _json(self, 500, {"error": repr(e)})


def serve(port=8767):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
    print(f"视频 API 指纹验证：http://127.0.0.1:{port}")
    httpd.serve_forever()


if __name__ == "__main__":
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else 8767)
