"""型号规格库：官方文档规格（spec）+ 实测出片指纹（empirical，由 tools/learn_profiles.py 从 refs/ 学出来）。

官方来源：火山方舟《创建视频生成任务》像素表与参数表、Seedance 2.5 教程（2026-10 快照）、OpenRouter /videos/models。
"""
import json
from pathlib import Path

PROFILES_JSON = Path(__file__).with_name("profiles.json")

# Seedance 官方像素表（宽×高）。注意 480p 的 16:9 / 9:16：2.5 是 854×480，2.0 全系是 864×496。
_SD25 = {"480p": {"16:9": (854, 480), "4:3": (752, 560), "1:1": (640, 640), "3:4": (560, 752), "9:16": (480, 854), "21:9": (992, 432)},
         "720p": {"16:9": (1280, 720), "4:3": (1112, 834), "1:1": (960, 960), "3:4": (834, 1112), "9:16": (720, 1280), "21:9": (1470, 630)},
         "1080p": {"16:9": (1920, 1080), "4:3": (1664, 1248), "1:1": (1440, 1440), "3:4": (1248, 1664), "9:16": (1080, 1920), "21:9": (2206, 946)}}
_SD20 = {"480p": {"16:9": (864, 496), "4:3": (752, 560), "1:1": (640, 640), "3:4": (560, 752), "9:16": (496, 864), "21:9": (992, 432)},
         "720p": _SD25["720p"], "1080p": _SD25["1080p"],
         "4k": {"16:9": (3840, 2160), "4:3": (3326, 2494), "1:1": (2880, 2880), "3:4": (2494, 3326), "9:16": (2160, 3840), "21:9": (4398, 1886)}}

SPECS = {
    "seedance-2.5": {
        "vendor": "bytedance", "family": "seedance", "gen": "2.5", "tier": "standard",
        "official_ids": ["doubao-seedance-2-5-260628", "dreamina-seedance-2-5-260628"],
        "resolutions": {"480p": _SD25["480p"], "720p": _SD25["720p"], "1080p": _SD25["1080p"]},
        "bit_depth": {"480p": 8, "720p": 8, "1080p": 10},
        "durations": (4, 30), "fps": 24, "frames_rule": "24*d+1",
        "audio": True, "formats": ["mp4", "mov(yuv444p+pcm)"],
        "unique_caps": ["时长 16–30s", "output_format=mov（H.264 yuv444p + PCM）", "参考素材 >15 个（≤50）", "纯音频参考", "draft 样片模式"],
        "c2pa_expected": True,
    },
    "seedance-2.0": {
        "vendor": "bytedance", "family": "seedance", "gen": "2.0", "tier": "standard",
        "official_ids": ["doubao-seedance-2-0-260128", "dreamina-seedance-2-0-260128"],
        "resolutions": _SD20, "bit_depth": {"480p": 8, "720p": 8, "1080p": 8, "4k": 10},
        "durations": (4, 15), "fps": 24, "frames_rule": "24*d+1", "audio": True, "formats": ["mp4"],
        "unique_caps": ["4K（HEVC Main10）"], "c2pa_expected": True,
    },
    "seedance-2.0-fast": {
        "vendor": "bytedance", "family": "seedance", "gen": "2.0", "tier": "fast",
        "official_ids": ["doubao-seedance-2-0-fast-260128", "dreamina-seedance-2-0-fast-260128"],
        "resolutions": {k: _SD20[k] for k in ("480p", "720p")}, "bit_depth": {"480p": 8, "720p": 8},
        "durations": (4, 15), "fps": 24, "frames_rule": "24*d+1", "audio": True, "formats": ["mp4"],
        "unique_caps": [], "c2pa_expected": True,
    },
    "seedance-2.0-mini": {
        "vendor": "bytedance", "family": "seedance", "gen": "2.0", "tier": "mini",
        "official_ids": ["doubao-seedance-2-0-mini-260615", "dreamina-seedance-2-0-mini-260615"],
        "resolutions": {k: _SD20[k] for k in ("480p", "720p")}, "bit_depth": {"480p": 8, "720p": 8},
        "durations": (4, 15), "fps": 24, "frames_rule": "24*d+1", "audio": True, "formats": ["mp4"],
        "unique_caps": [], "c2pa_expected": True,
    },
    "seedance-1.5-pro": {
        "vendor": "bytedance", "family": "seedance", "gen": "1.5", "tier": "pro",
        "official_ids": ["seedance-1-5-pro"], "resolutions": {"480p": {"16:9": (864, 496)}},
        "durations": (4, 12), "fps": 24, "audio": True, "formats": ["mp4"], "c2pa_expected": False,
    },
    "kling-v3": {"vendor": "kuaishou", "family": "kling", "gen": "3.0", "doc": "720p(std)/1080p(pro)，3–15s"},
    "hailuo-3": {"vendor": "minimax", "family": "hailuo", "gen": "3", "doc": "Hailuo 3 Max 480p/768p 5–15s；MiniMax H3 1216×704/1366×768 24fps"},
    "wan-3.0": {"vendor": "alibaba", "family": "wan", "gen": "3.0", "doc": "480p/720p/1080p，2–30s"},
    "vidu-q2": {"vendor": "shengshu", "family": "vidu", "gen": "q2", "doc": "540p/720p/1080p，1–10s（参考生 16s）；本机暂无实测样本"},
    "grok-imagine-1.5": {"vendor": "xai", "family": "grok", "gen": "1.5", "doc": "480p/720p/1080p，1–15s"},
}


def load_profiles():
    if PROFILES_JSON.exists():
        return json.loads(PROFILES_JSON.read_text())
    return {}


def expected_dims(model, resolution, ratio):
    s = SPECS.get(model) or {}
    return ((s.get("resolutions") or {}).get(resolution.lower()) or {}).get(ratio)


def models_with_dims(w, h):
    """哪些 Seedance 型号在官方像素表里会出这个尺寸。"""
    hits = []
    for m, s in SPECS.items():
        for res, tab in (s.get("resolutions") or {}).items():
            for ratio, wh in tab.items():
                if tuple(wh) == (w, h):
                    hits.append((m, res, ratio))
    return hits
