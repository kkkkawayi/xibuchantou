"""语音合成透传：new-api 的 OpenAI TTS 渠道（/v1/audio/speech）指向本服务，
本服务把请求转成灵鲸上游的火山 Seed-TTS 2.0 接口（/api/v3/tts/unidirectional），返回音频字节。

计费由 new-api 按 seed-tts-2.0 的模型价格完成；上游 key 只在服务端，不对外。
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request

UPSTREAM = (os.environ.get("TTS_UPSTREAM_BASE") or "https://tokease.cn").rstrip("/")
KEY = os.environ.get("TTS_UPSTREAM_KEY") or ""
DEFAULT_SPEAKER = os.environ.get("TTS_DEFAULT_SPEAKER") or "saturn_zh_female_keainvsheng_tob"
MAX_CHARS = int(os.environ.get("TTS_MAX_CHARS") or "5000")

_MIME = {"mp3": "audio/mpeg", "wav": "audio/wav", "pcm": "audio/L16", "ogg_opus": "audio/ogg"}


def _json(code, obj):
    return code, {"Content-Type": "application/json; charset=utf-8"}, obj


def speech(body):
    """OpenAI /v1/audio/speech → (status, headers, bytes|dict)。"""
    if not KEY:
        return _json(503, {"error": {"message": "TTS upstream not configured", "type": "server_error"}})
    text = str(body.get("input") or "")
    if not text.strip():
        return _json(400, {"error": {"message": "input is required", "type": "invalid_request_error"}})
    if len(text) > MAX_CHARS:
        return _json(400, {"error": {"message": "input too long (max %d chars)" % MAX_CHARS, "type": "invalid_request_error"}})
    voice = str(body.get("voice") or DEFAULT_SPEAKER).strip() or DEFAULT_SPEAKER
    fmt = str(body.get("response_format") or "mp3").lower()
    if fmt not in _MIME:
        fmt = "mp3"
    payload = {
        "user": {"uid": "xishu-tts"},
        "req_params": {"text": text, "speaker": voice, "audio_params": {"format": fmt, "sample_rate": 24000}},
    }
    req = urllib.request.Request(
        UPSTREAM + "/api/v3/tts/unidirectional",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read()
        msg = ""
        try:
            err = json.loads(raw).get("error") or {}
            msg = err.get("message") or ""
        except Exception:  # noqa: BLE001
            msg = raw.decode("utf-8", "replace")[:300]
        print("tts upstream http %s %s" % (e.code, msg[:200]), flush=True)
        return _json(502, {"error": {"message": msg or "upstream error", "type": "upstream_error"}})
    except Exception as e:  # noqa: BLE001
        print("tts upstream error %r" % e, flush=True)
        return _json(502, {"error": {"message": "upstream unreachable", "type": "upstream_error"}})
    text_out = raw.decode("utf-8", "replace")
    # 火山流式 TTS 回的是多行 JSON（每行一个音频块，最后一行 code=20000000 + usage），
    # 也兼容整段单个 JSON。每行的 data 是独立的 base64 音频块，分别解码后拼接。
    objs, ok = [], True
    for line in text_out.splitlines():
        if not line.strip():
            continue
        try:
            objs.append(json.loads(line))
        except Exception:  # noqa: BLE001
            ok = False
            break
    if not ok:
        try:
            objs = [json.loads(text_out)]
        except Exception:  # noqa: BLE001
            return _json(502, {"error": {"message": "invalid upstream response", "type": "upstream_error"}})
    chunks, err, usage = [], None, None
    for obj in objs:
        if not isinstance(obj, dict):
            continue
        c = obj.get("code")
        if c not in (0, "0", None, 20000000, "20000000"):
            err = obj.get("message") or ("upstream code %s" % c)
            break
        d = obj.get("data")
        if d:
            try:
                chunks.append(base64.b64decode(d))
            except Exception:  # noqa: BLE001
                return _json(502, {"error": {"message": "invalid audio payload", "type": "upstream_error"}})
        if obj.get("usage"):
            usage = obj["usage"]
    if err:
        print("tts upstream code err %s" % str(err)[:200], flush=True)
        return _json(400, {"error": {"message": str(err)[:500], "type": "upstream_error"}})
    if not chunks:
        return _json(502, {"error": {"message": "no audio returned", "type": "upstream_error"}})
    audio = b"".join(chunks)
    print("tts ok chars=%s bytes=%d" % ((usage or {}).get("text_words"), len(audio)), flush=True)
    return 200, {"Content-Type": _MIME[fmt]}, audio
