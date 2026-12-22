#!/usr/bin/env python3
"""确定性假上游：OpenAI 兼容 /v1/chat/completions + /v1/embeddings + /v1/models。

用途：计费对账与压测时不想花真钱、也不想受上游抖动影响。每次调用的 usage 固定，
所以"余额变化 == 笔数 × 单笔费用"可以一分不差地断言。

用法：
  python3 ops/mock_upstream.py --port 18181
  python3 ops/mock_upstream.py --port 18181 --prompt-tokens 1000 --completion-tokens 500
"""
from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


CFG = {"prompt": 1000, "completion": 500, "delay": 0.0, "stream_delay": 0.0}


class Server(ThreadingHTTPServer):
    # 默认 listen backlog 只有 5，高并发下新连接会被拒/排队，表现成上游 30s 超时。
    request_queue_size = 1024
    daemon_threads = True
    allow_reuse_address = True


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "mock-upstream"

    def log_message(self, fmt, *args):
        return

    def _json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/v1/models"):
            return self._json({"object": "list", "data": [
                {"id": "mock-chat", "object": "model", "owned_by": "mock"},
            ]})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._json({"error": {"message": "bad json"}}, 400)

        if CFG["delay"]:
            time.sleep(CFG["delay"])

        pt = CFG["prompt"]
        ct = CFG["completion"]
        model = body.get("model", "mock-chat")

        if self.path.startswith("/v1/embeddings"):
            return self._json({
                "object": "list",
                "data": [{"object": "embedding", "index": 0, "embedding": [0.001] * 8}],
                "model": model,
                "usage": {"prompt_tokens": pt, "total_tokens": pt},
            })

        if not self.path.startswith("/v1/chat/completions"):
            return self._json({"error": {"message": "not found"}}, 404)

        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()

            def chunk(payload):
                raw = ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode()
                self.wfile.write(b"%x\r\n%s\r\n" % (len(raw), raw))
                self.wfile.flush()

            for i in range(3):
                chunk({"id": "mock-1", "object": "chat.completion.chunk", "created": int(time.time()),
                       "model": model,
                       "choices": [{"index": 0, "delta": {"content": "片段%d" % i}, "finish_reason": None}]})
                if CFG["stream_delay"]:
                    time.sleep(CFG["stream_delay"])
            chunk({"id": "mock-1", "object": "chat.completion.chunk", "created": int(time.time()),
                   "model": model, "choices": [],
                   "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}})
            raw = b"data: [DONE]\n\n"
            self.wfile.write(b"%x\r\n%s\r\n" % (len(raw), raw))
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            return

        return self._json({
            "id": "mock-1",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "这是一个确定性回复。"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
        })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18181)
    ap.add_argument("--prompt-tokens", type=int, default=1000)
    ap.add_argument("--completion-tokens", type=int, default=500)
    ap.add_argument("--delay", type=float, default=0.0)
    ap.add_argument("--stream-delay", type=float, default=0.0)
    a = ap.parse_args()
    CFG.update(prompt=a.prompt_tokens, completion=a.completion_tokens,
               delay=a.delay, stream_delay=a.stream_delay)
    srv = Server(("0.0.0.0", a.port), H)
    print("mock upstream on :%d  prompt=%d completion=%d" % (a.port, a.prompt_tokens, a.completion_tokens),
          flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
