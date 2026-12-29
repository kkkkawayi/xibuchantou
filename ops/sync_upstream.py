#!/usr/bin/env python3
"""把「带路由后缀的 new-api 系上游」（如灵鲸 tokease.cn）的全部模型 × 全部供应商线路同步进本站：渠道、价格、自动路由。

上游的 /api/pricing 里，同一个模型有多条线路（每条一个 route_slug，价格各不相同）；调用时用「模型名/线路」钉死线路，
例如 seedance2.5/ql3。本脚本在本站生成：

  · 指定线路模型  M/slug   —— 客户自己选供应商；价格 = 该线路上游价 × 加价倍率
  · 自动路由模型  M        —— 按价格从低到高排优先级，最便宜的先用，失败自动换下一条；
                               价格按最便宜那条计，只把「不超过最便宜价 × 加价倍率」的线路放进自动路由，保证不亏

每条（模型, 线路）一个渠道（优先级是渠道级的，只有这样才能逐模型按价排序），渠道带 tag，重跑时原地更新，
上游下架的线路置为禁用（不删）。价格写进 ModelRatio / CompletionRatio / CacheRatio / ModelPrice。

用法（在实例根目录、服务器上跑；管理员凭据取 deploy/admin.local.env）：
  UPSTREAM_KEY=sk-… python3 ops/sync_upstream.py --upstream https://tokease.cn --tag tokease --markup 1.2 [--dry-run]
  --types openai 只同步对话类（默认）；--types all 再加上 Seedance 视频（火山方舟格式的线路）。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relayctl  # noqa: E402
import price_guard  # noqa: E402

# 上游端点类型 → 本站渠道类型。对话类走 OpenAI 兼容（type=1）；
# Seedance 视频走火山方舟格式（type=45：本站把 /v1/video/generations 转成 POST /api/v3/contents/generations/tasks，
# 上游支持 volc-seedance-video 的线路才能这样接；只支持自家 /v1/video/generations 的线路暂不接）。
CHANNEL_TYPE = {"openai": 1, "volc-seedance-video": 45, "seedance-video": 45, "plugin-video": 61, "image": 1, "asr": 1}
KIND_ORDER = ["openai", "volc-seedance-video", "seedance-video"]
# 其余端点家族：按秒计费的视频（万相 / HappyHorse / MiniMax-H3 / 可灵 / Seedance 超分）走本站任务插件 upstream-video
# （渠道 type=61，请求体按上游文档格式原样转发）；图片走 OpenAI 兼容 /v1/images/generations（按张计价）；
# 语音识别走 /v1/audio/transcriptions 同步接口（按次计价，按 5 分钟封顶时长算）。
PLUGIN_KEY = "upstream-video"
# Seedance 按 token 的视频（渠道 type45，内置豆包插件）按倍率计价，宿主固定预扣「倍率 ÷ 2 个单位」（= 25 万 token，
# seedance2.5 一条先冻结 ¥15.4，完成后按实际 token 退差）。改成按时长 × 分辨率预扣只能走 tiered_expr，但 2026-11-08 实测保存被拒：
# 插件级表达式要求内置豆包插件声明该模型（只认 doubao-seedance-2-5-260628 这类官方名），模型级表达式要求模型有插件用量定义。
# 实测会替换型号的线路：仍可用「模型/线路」指定调用，但不进自动路由（自动路由与按模型名计价都避开它们）
ROUTE_BLOCKLIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "route_blocklist.json")
ROUTE_CAPS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "route_caps.json")
# 上游模型的自定义文档 / 描述（首页模型详情「API 文档 → 查看」：有 docs_url 时直接打开整份文档）
MODEL_DOCS = {
    "magi-2": {
        "docs_url": "/market/docs/magi-2.html",
        "desc": "Sand AI MAGI-2 音视频生成模型：文生视频、图生视频（images 参考图），4–30 秒、1080p、原生音频，按秒计费。",
        "desc_en": "Sand AI MAGI-2 audio-video generation: text-to-video and image-to-video (reference images), 4-30 s, 1080p, native audio, billed per second.",
    },
}
PLUGIN_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "deploy", "plugins", "upstream-video.js")
# 只声明用量、不接管请求的「影子插件」：让按 token 计价的 Seedance 模型能配模型级 tiered_expr（按分辨率分档）
TIER_PLUGIN_KEY = "seedance-tier"
TIER_PLUGIN_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "deploy", "plugins", "seedance-tier-decl.js")
# tiered_expr 里能匹配的分辨率档（= 内置豆包任务插件 usageSchema 的 resolution 枚举）；2160p 在插件里写作 4k
TIER_EXPR_RES = {"480p": "480p", "720p": "720p", "1080p": "1080p", "2160p": "4k"}
PLUGIN_VIDEO_EPS = {"ali-video", "minimax-h3-video", "tencentcloud-vod-video", "seedance-video", "volc-seedance-video",
                    "kling-4-text-to-video", "kling-4-image-to-video", "kling-4-omni-video"}
IMAGE_EPS = {"image-generation", "tencentcloud-vod-image"}
ASR_CAP_SECONDS = 300
RES_KEYS = ["480p", "720p", "768p", "1080p", "1440p", "2160p"]
# 按秒视频首页价格行的标签：1440p / 2160p 各家都叫 2K / 4K（请求里写 2k、4k、1440p、2160p 插件都认），显示成客户熟悉的写法
SECOND_LABEL = {"1440p": "2k", "2160p": "4k"}
# 上游线路标签里显式声明的不支持分辨率（如 MiniMax-H3/qy2、qy 的「暂无2k」，Seedance 2.0/fp2、bc1 的「无4k」）
_NO_RES_RE = re.compile(r"(?:暂无|无|不支持)\s*(480p|720p|768p|1080p|1440p|2160p|2k|4k)\b", re.I)
_LABEL_TO_RES = {"2k": "1440p", "4k": "2160p"}
# 上游有、但本站接不进来的端点家族（本站底座没有对应的转发 / 计费适配），每天同步时列出来，免得「看起来全同步了」
UNSUPPORTED_EPS = {
    "ali-asr-async": "异步语音识别（本站只接同步识别）",
}
# 上游按「是否输入了视频」分两套单价：文生 / 图生视频一套，视频生视频（带参考视频编辑、延长、超分）另一套
TOKEN_LANES = ("text_to_video_per_token", "image_to_video_per_token")
TOKEN_VIDEO_LANES = ("video_to_video_per_token",)
SECOND_LANES = ("text_to_video_per_second", "image_to_video_per_second")
SECOND_VIDEO_LANES = ("video_to_video_per_second",)
# Seedream 生图：灵鲸按「张 × 分辨率档（1K / 2K）」扣费（日志 billing_mode=image_per_image），本站同样按张分档
SEEDREAM = re.compile(r"seedream", re.I)
IMAGE_RES_RANK = {"512P": 0, "1K": 1, "2K": 2, "4K": 3}
IMAGE_NO_1K = re.compile(r"vidu", re.I)
# 图片请求落哪一档（按 size 参数）：写 "1K" / "2K" / "4K"，或写 宽x高 时按「高」判：高 ≤ 1024 → 1K，1025–2048 → 2K，更大 → 4K；
# 没写 size 或写法认不出按 2K 档（各家默认出图都在 2K 档：Seedream 默认 2K、Vidu 1024 请求实出 1440、通义 1328）。依据是灵鲸实扣日志：1K→1K、4096x640 / 3840x640→1K、1024x1024→1K，
# 1440x1440 / 1600x1600 / 1680x1680 / 2048x2048 / 2560x1440→2K。灵鲸按高还是按短边判没测出来，按高判对竖图只会多收不会少收
_SIZE = 'string(param("size"))'
_H1K = "([1-9][0-9]{0,2}|10[01][0-9]|102[0-4])"
_H2K = "(102[5-9]|10[3-9][0-9]|1[1-9][0-9]{2}|20[0-3][0-9]|204[0-8])"
IMAGE_SIZE_COND = {
    "1K": '(%s == "1K" || %s matches "^[1-9][0-9]*[xX*×]%s$")' % (_SIZE, _SIZE, _H1K),
    "2K": '(%s == "2K" || %s matches "^[1-9][0-9]*[xX*×]%s$")' % (_SIZE, _SIZE, _H2K),
    "4K": '(%s == "4K" || %s matches "^[1-9][0-9]*[xX*×](2049|20[5-9][0-9]|2[1-9][0-9]{2}|[3-9][0-9]{3}|[1-9][0-9]{4,})$")' % (_SIZE, _SIZE),
}
# 图生图（请求带参考图）：只有文生图 / 图生图不同价的模型（Vidu）才用，这时表达式不能用 image_count（用了宿主只留 size 等标量），
# 张数改用 n 的请求倍率（上游最多 4 张）
IMAGE_I2I_COND = '(param("image") != nil || param("images") != nil || param("image_urls") != nil || param("reference_images") != nil)'
IMAGE_N_MUL = " * ".join('(param("n") == %d ? %d : 1)' % (k, k) for k in (2, 3, 4))
# 手工接入的、不在上游定价清单里的模型（运营商专线只给 key + 模型 ID，没有 /api/pricing）。
# 并入首页模型目录与闸门预估表，避免每天 04:20 的自动同步把它们从 catalog / estimates 里冲掉。
# 渠道与倍率不在这里管：渠道用 ops/yys_channels.py 建，倍率写 options.ModelRatio（sync 只合并、不删）。
EXTRA_MODELS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "extra_models.json")
# 售价规则（2026-12-16 用户最新定）：灵鲸线路 = 本站在灵鲸的底价（成本 = 线路原价 × 线路折扣）再加点——
# 普通客户 + 3 个点、代理（用户分组 agent）+ 1 个点。一个点 = 官方价的 1%（与灵鲸代理后台「代理加价」同一口径）。
# 即使某线路底价和灵鲸展示价一样（灵鲸自己加 0 点），也在底价上加这 3 / 1 个点（本站比灵鲸卖得贵）；不再做「不超过灵鲸网站价」封顶。
# （2026-11-25～2026-12-15 的旧规则：普通 min(2, 灵鲸加点) 个点、代理 min(1, 灵鲸加点) 个点，封顶到灵鲸网站价。）
PRICE_POINTS = {"regular": 3.0, "agent": 1.0}
PRICE_MISSING_MODELS = set()   # 本次上游返回了模型但所有线路都缺价格/无法计价：不禁用既有渠道
# 代理价：同一线路给代理一份「模型名~agent」的价格，渠道另建一份只在 agent 分组可用的孪生渠道；
# 闸门对 agent 分组用户的请求把模型名换成带后缀的（见 deploy/gate/agent.go），代理照常写原模型名
AGENT_GROUP = "agent"
AGENT_SUFFIX = "~agent"
AGENT_CATALOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "deploy", "data", "monitor", "catalog-agent.json")


def agent_name(name):
    return name + AGENT_SUFFIX


_EXTRA_CHANNELS = None       # main() 读入的现有渠道；price_guard 按启用中 yys 渠道的 model_mapping 自动判断 t/p 组（2026-12-16）
_TTS_RATES = {}              # main() 按上游 /api/pricing 的 tts_price × 汇率算出的 TTS 每字符售价（普通 +3 点 / 代理 +1 点）


def _load_extra_models_raw():
    try:
        with open(EXTRA_MODELS, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    return [m for m in (d.get("models") or []) if m.get("name")]


def load_extra_models():
    models = _load_extra_models_raw()
    # 电信（yys）售价按渠道组动态重算（2026-12-16 规则）：成本 = 官方价 × 结算折扣（t 0.62 / p 0.60，4K 固定 t 0.62）；
    # 普通 = 成本 + 官方价 × 5%，代理 = 成本 + 官方价 × 1%，且不低于成本 + min_margin（价格保底，禁止倒挂）。
    models, _ = price_guard.apply_extra_pricing(models, channels=_EXTRA_CHANNELS)
    # 语音合成（seed-tts-2.0，手工接入）：按上游 tts_price 动态算普通/代理字符价（与灵鲸 +3 / +1 点规则一致）
    for x in models:
        if x.get("kind") == "tts":
            info = _TTS_RATES.get(x.get("name"))
            if info:
                r = x.setdefault("route", {})
                r["price_per_char"] = round(info["normal"], 12)
                r["price_per_wan"] = round(info["normal"] * 10000, 6)
                r["agent_price_per_char"] = round(info["agent"], 12)
                r["agent_price_per_wan"] = round(info["agent"] * 10000, 6)
                r["official_per_char"] = round(info["official"], 12)
                r["official_per_wan"] = round(info["official"] * 10000, 6)
    return models


def parse_card_caps(ch):
    """从上游 card_display.labels 解析不支持的分辨率集合，以及对应的展示标签（如 ['暂无2k']）。"""
    cd = ch.get("card_display") or {}
    bad, labels = set(), []
    for lb in cd.get("labels") or []:
        txt = str(lb.get("text") or "").strip() if isinstance(lb, dict) else str(lb or "").strip()
        if not txt:
            continue
        m = _NO_RES_RE.search(txt)
        if m:
            key = m.group(1).lower()
            bad.add(_LABEL_TO_RES.get(key, key))
            if txt not in labels:
                labels.append(txt)
    return bad, labels


def res_key(wh):
    """'1280x720' → '720p'（与插件里的分辨率归一规则一致：按短边）。"""
    try:
        w, h = [int(x) for x in str(wh).lower().split("x")]
    except ValueError:
        return ""
    side = min(w, h)
    for limit, key in ((540, "480p"), (720, "720p"), (800, "768p"), (1080, "1080p"), (1440, "1440p")):
        if side <= limit:
            return key
    return "2160p"


def norm_official(v):
    """官方价展示规范化：上游 usd_official 常是 USD 截断值 × 6.82（如 46.0009、36.9985、0.199826），
    与官方人民币标价存在 <0.1% 的换算噪声时贴近到 0/1/2 位小数；否则保留原始 6 位小数。
    只用于目录展示，不参与售价/计费计算。"""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x <= 0:
        return None
    for d in (0, 1, 2):
        r = round(x, d)
        if r > 0 and abs(r - x) <= x * 0.001:
            return r
    return round(x, 6)


def hint_usd(t, rate):
    """本站单价（美元）= 线路原价 usd_channel_raw × 线路折扣 + 官方价 usd_official × 加点。
    rate = (线路折扣, 加点)，加点是官方价的比例（见 PRICE_POINTS）。
    上游实扣 = 原价 × 线路折扣（2026-11-18 用灵鲸实扣日志逐条核对：Seedance / 超分 / Seedream / Vidu / 万相 / 可灵 / MiniMax 都是这个式子）；
    价目表里的 usd_after_channel_discount 是它网站上的价，再加了 官方价 × markup_discount_rate。"""
    disc, mk = rate
    raw = t.get("usd_channel_raw")
    off = t.get("usd_official")
    if raw is None:
        raw = off
    if off is None:
        off = 0.0   # 官方价缺失时不拿 raw 冒充官方价，只按成本价保底（不亏）
    cost = float(raw or 0) * disc
    sale = cost + float(off or 0) * mk
    # 价格保底（2026-12-16）：售价不得低于上游实扣成本（线路原价 × 线路折扣）
    return max(sale, cost)


def official_of_tier(hint, t):
    """取档位的上游官方价；个别 lane（如 MiniMax-H3-Max-Turbo 的视频生视频档）缺 usd_official 时，
    用同 hint 中同分辨率、同音轨标识的其它 lane 官方价兜底（仍缺返回 None，按 0 保底成本不亏）。"""
    off = t.get("usd_official")
    if off is not None:
        try:
            return float(off)
        except (TypeError, ValueError):
            return None
    res, ha = t.get("resolution"), t.get("has_audio")
    for p in hint.get("tiers") or []:
        if p is t:
            continue
        if p.get("resolution") == res and p.get("has_audio") == ha:
            po = p.get("usd_official")
            if po is not None:
                try:
                    return float(po)
                except (TypeError, ValueError):
                    pass
    return None


def second_tiers(hint, rate, audio, lanes=None, official=False):
    """按秒计费视频：{分辨率: 美元/秒}，同分辨率各通道（文生/图生/视频生）取最贵。
    audio=False 取无音轨档，True 取有音轨档；没区分音轨的档两边都算。lanes 给了就只看这些通道。
    official=True 取上游列表价（只用于首页展示）。"""
    tiers = {}
    for t in hint.get("tiers") or []:
        if t.get("has_audio") is not None and bool(t["has_audio"]) != audio:
            continue
        if lanes and t.get("lane") not in lanes:
            continue
        k = res_key(t.get("resolution"))
        if official:
            usd = float(official_of_tier(hint, t) or 0)
        else:
            tt = t
            if t.get("usd_official") is None:
                po = official_of_tier(hint, t)
                if po is not None:
                    tt = dict(t, usd_official=po)
            usd = hint_usd(tt, rate)
        if k and usd:
            tiers[k] = max(tiers.get(k, 0.0), usd)
    return tiers


def token_tiers(hint, rate, lanes=TOKEN_LANES):
    """按 token 计费的视频：{分辨率: 美元/百万 token}，文生 / 图生视频同档取最贵（lanes 换成视频生视频就取那一档）。
    第二个返回值是同样结构的「上游列表价」（不打渠道折扣），只用于首页展示官方价。"""
    tiers, official = {}, {}
    for t in hint.get("tiers") or []:
        if t.get("lane") not in lanes:
            continue
        k = res_key(t.get("resolution"))
        tt = t
        po = official_of_tier(hint, t)
        if t.get("usd_official") is None and po is not None:
            tt = dict(t, usd_official=po)
        usd = hint_usd(tt, rate)
        off = po
        if k and usd:
            tiers[k] = max(tiers.get(k, 0.0), usd)
        if k and off:
            official[k] = max(official.get(k, 0.0), float(off))
    return tiers, official


def image_lane_tiers(img, rate, official=False, model=""):
    """按张计费的图片：{"t2i": {档: 美元/张}, "i2i": {...}}。档是上游的 512P / 1K / 2K / 4K。
    Vidu 出图最小 1440（请求 1024x1024 实际出 1440x1440，上游按 2K 扣），没有能落到 1K 的请求，去掉 1K 档。"""
    out = {}
    for t in img.get("tiers") or []:
        res = t.get("resolution")
        if not res or (IMAGE_NO_1K.search(model) and IMAGE_RES_RANK.get(res, 9) < 2):
            continue
        lane = "i2i" if t.get("lane") == "image_to_image" else "t2i"
        usd = float(t.get("usd_official") or 0) if official else hint_usd(t, rate)
        if usd > 0:
            out.setdefault(lane, {})[res] = max(out.get(lane, {}).get(res, 0.0), usd)
    return out
# 灵鲸的 Seedance 线路都接受火山方舟官方 Contents API（/api/v3/contents/generations/tasks），只标了 seedance-video 的也一样（实测 seedance2.0-mini/ly2）


def fetch(url, key, timeout=60):
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + key, "User-Agent": "relay-sync/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def channel_same(cur, body):
    """渠道配置（不含密钥与 remark）是否与上次写入的一致。
    2026-11-30：价格每 2 分钟探测一次，若每次仍把 468 条渠道全 PUT 一遍会撞 new-api 的写接口限流（实测 429）；
    这里跳过未变化的渠道。key 不比较：管理接口回包里的 key 是空串，且换上游 key 现在走 SQL/单独脚本。
    remark 里带延迟数字，属后台展示，变化不触发更新。"""
    for k in ("type", "base_url", "weight", "tag", "group", "priority"):
        if cur.get(k) != body.get(k):
            return False
    def models(v):
        return sorted(x.strip() for x in (v or "").split(",") if x.strip())
    def js(v):
        if v in (None, ""):
            return {}
        if isinstance(v, str):
            try:
                return json.loads(v)
            except ValueError:
                return v
        return v
    return (models(cur.get("models")) == models(body.get("models"))
            and js(cur.get("model_mapping")) == js(body.get("model_mapping"))
            and js(cur.get("setting")) == js(body.get("setting")))


def cost_of(route):
    """排序与比价用的单价。
    对话 / 图片 token 按「输入价」排：灵鲸的自动路由是 default_price_lb（2026-11-30 用 /api/log/token 的
    route_selection 实测 deepseek-v4-flash bare 名落到 xy2，输入价最低；v4-pro 落 al10），本站跟上游一致，
    这样首页卡片展示的线路/价格不会和灵鲸模型广场选到不同的线路。
    按秒视频按最低档 5 秒、按次计费按单次价；按 token 的视频保持「输入+输出 1:1」的旧口径（各档倍率一致，排序不变）。"""
    if route.get("tiers"):
        return min(route["tiers"].values()) * 5          # 按秒计费的视频：最低档 5 秒
    if route.get("asr_sec") is not None:
        return route["asr_sec"]                          # 语音识别：每秒单价
    if route["quota_type"] == 1:
        return route["model_price"]
    if route.get("kind") in ("openai", "image"):
        return route["ratio"]
    return route["ratio"] * (1 + route["completion"])


def collect(pricing, types, points=PRICE_POINTS["regular"], price_mode="current"):
    """→ {model: [route, …]}，route 已按价从低到高排好。
    单价 = 上游实扣（线路原价 × 线路折扣）+ 官方价 × points%：points=3 是普通客户价，points=1 是代理价；
    不再封顶灵鲸网站价（灵鲸加点 0 的线路本站也比它贵 points 个点）。"""
    global PRICE_MISSING_MODELS
    out = {}
    req_tier_global = pricing.get("model_request_tier_pricing") or {}
    for e in pricing.get("data") or []:
        eps = e.get("supported_endpoint_types") or []
        kind = next((t for t in KIND_ORDER if t in eps), None)
        hint = e.get("video_flat_clip_hint") or {}
        if kind != "openai" and PLUGIN_VIDEO_EPS & set(eps) and (hint.get("billing_mode") == "per_second" or "kling-4-text-to-video" in eps):
            kind = "plugin-video"
        elif kind is None and IMAGE_EPS & set(eps):
            kind = "image"
        elif kind is None and "ali-asr-sync" in eps:
            kind = "asr"
        # Seedream 上游同时标了 openai 与 image-generation，但实际按张扣（不是按 token），本站也按张分档计
        if (kind == "openai" and IMAGE_EPS & set(eps) and SEEDREAM.search(e.get("model_name") or "")
                and (e.get("image_per_image_hint") or {}).get("tiers")):
            kind = "image"
        if kind is None or (types == "openai" and kind != "openai"):
            continue
        if kind in ("volc-seedance-video", "seedance-video") and hint.get("billing_mode") != "per_token":
            continue
        for ch in e.get("channel_list") or []:
            slug = (ch.get("route_slug") or "").strip()
            if not slug:
                continue                      # 没有线路名的没法钉死，跳过
            # 上游实收 = 线路原价 × 线路折扣（price_discount_percent，日志里的 sales_discount_percent），可以超过 100%。
            # 分时计价的线路：/api/pricing 顶层的 price_discount_percent / markup_discount_rate 是「当前时段」的价，
            # 灵鲸网站显示的折扣就是它（2026-11-22 实测 xy2 周末闲时 12+4、平时 23+4）。
            # 价格由每小时 cron 重跑跟上，所以默认直接用当前价（--price-mode current），成本与灵鲸当前时段一致。
            # 旧策略 --price-mode regular 仍保留：一律按「平时价」计，闲时本站会比上游贵、不亏。
            # 缺失/空按 100%；数值 0 与字符串 "0" 都是 0 折（会被 5% 成本保护下限兜住），不能因 `or 100` 当成 100%
            _raw_disc = ch.get("price_discount_percent")
            if _raw_disc is None or _raw_disc == "":
                _raw_disc = 100
            try:
                disc = max(float(_raw_disc) / 100.0, 0.05)
            except (TypeError, ValueError):
                raise ValueError("上游线路 %s/%s price_discount_percent 非数字：%r" % (e.get("model_name"), slug, _raw_disc))
            _raw_markup = ch.get("markup_discount_rate")
            try:
                markup = float(_raw_markup or 0)
            except (TypeError, ValueError):
                raise ValueError("上游线路 %s/%s markup_discount_rate 非数字：%r" % (e.get("model_name"), slug, _raw_markup))
            tp = ch.get("time_pricing") or {}
            timed = bool(tp.get("has_schedules"))
            if timed and price_mode == "regular":
                # 2026-11-19 的老逻辑：04:20 同步赶上夜间闲时，抓到的价全天收会亏，因此固定按平时价
                rr, rp = tp.get("regular_rates") or {}, tp.get("regular_pricing") or {}
                if rr.get("effective_cost_percent"):
                    disc = max(float(rr["effective_cost_percent"]) / 100.0, 0.05)
                if rr.get("markup_discount_rate") is not None:
                    markup = float(rr["markup_discount_rate"] or 0)
                if rp:
                    ch = dict(ch, **{k: rp[k] for k in ("model_ratio", "completion_ratio", "cache_ratio", "model_price",
                                                         "quota_type", "create_cache_ratio") if k in rp})
            # 加点：官方价的百分之几，本站统一加 points 个点（普通 3 / 代理 1，2026-12-16 起），不封顶灵鲸网站价
            mk = max(float(points), 0.0) / 100.0
            rate = (disc, mk)
            # 官方价（灵鲸网站算「几折」用的那套）：模型级倍率 / 价格；线路自己的倍率是原价
            g_mr = float(e.get("model_ratio", 0) or 0)
            ch_mr = float(ch.get("model_ratio", e.get("model_ratio", 0)) or 0)

            def mix_rel(ch_x, g_x, base):
                """补全 / 缓存 / 图片等「相对输入的倍率」：按 线路原价 × 折扣 + 官方价 × 加点 重新算出相对新输入价的倍率"""
                if base <= 0:
                    return float(ch_x)
                rel = (ch_mr * float(ch_x) * disc + g_mr * float(g_x) * mk) / base
                return max(rel, (ch_mr * float(ch_x) * disc) / base)   # 保底：不得低于成本倍率
            tiers = tiers_audio = per_call = tiers_lane = img_tiers = img_lanes = material = req_tier = image_ratio = None
            per_m_tiers = per_m_video = video_ratio = None
            asr_sec = img_material = None
            if kind in ("volc-seedance-video", "seedance-video"):
                # 视频按 token 计费：上游按分辨率分档给「美元 / 百万 token」，文生 / 图生同档取贵的；
                # 带参考视频（视频生视频）另有一套单价，单独记
                per_m_tiers, _off = token_tiers(hint, rate)
                per_m_video, _off_v = token_tiers(hint, rate, TOKEN_VIDEO_LANES)
                if not per_m_tiers:
                    continue
                # 单倍率兜底（模型级 tiered_expr 没生效时用）：取最贵档，倍率 1 = $2/M
                video_ratio = max(per_m_tiers.values()) / 2.0
            elif kind == "plugin-video":
                tiers = second_tiers(hint, rate, False)
                tiers_audio = second_tiers(hint, rate, True)
                if not tiers:
                    continue
                tiers_audio = tiers_audio if tiers_audio != tiers else None

                def lane_set(lanes):
                    off = second_tiers(hint, rate, False, lanes)
                    on = second_tiers(hint, rate, True, lanes)
                    return {"off": off, "on": on if on and on != off else None}
                # 文生 / 图生一套单价，视频生视频（输入了视频）另一套；两套一样就不拆
                ti, vv = lane_set(SECOND_LANES), lane_set(SECOND_VIDEO_LANES)
                if ti["off"] and vv["off"] and ti != vv:
                    tiers_lane = {"none": ti, "video": vv}
                # 参考素材另计（MiniMax-H3 系列）：参考图超过免费张数按张、输入视频按秒
                mh = e.get("video_material_hint") or {}
                if mh:
                    img = mh.get("image") or {}
                    vin_by_res = {}
                    vin_off_by_res = {}
                    for v in mh.get("input_video") or []:
                        u = hint_usd(v, rate)
                        rk = res_key(v.get("resolution")) or ""
                        if u > 0:
                            vin_by_res[rk] = max(vin_by_res.get(rk, 0.0), u)
                        vo = v.get("usd_official")
                        if vo is not None:
                            try:
                                vo_f = float(vo)
                            except (TypeError, ValueError):
                                vo_f = 0.0
                            if vo_f > 0:
                                vin_off_by_res[rk] = max(vin_off_by_res.get(rk, 0.0), vo_f)
                    img_usd = hint_usd(img, rate) if img else 0.0
                    try:
                        img_official_usd = float(img.get("usd_official") or 0) if img else 0.0
                    except (TypeError, ValueError):
                        img_official_usd = 0.0
                    free_n = int(img.get("free_count") or 0)
                    # 参考素材按输出分辨率分档（上游 input_video 价目就是 480p/720p/1080p 等）：
                    # 保留 by_res 映射，video_expr 按 u("video_resolution") 取对应单价；显示层也按档展示。
                    mat_res = sorted(set(tiers.keys()) | set(vin_by_res.keys()))
                    material = {"img": img_usd, "free": free_n,
                                "img_by_res": {rk: img_usd for rk in mat_res} if img_usd else {},
                                "img_official_usd": img_official_usd,
                                "free_by_res": {rk: free_n for rk in mat_res},
                                "vin": max(vin_by_res.values() or [0.0]), "vin_by_res": vin_by_res,
                                "vin_official_by_res": vin_off_by_res}
                    if not (material["img"] or material["vin"]):
                        material = None
            elif kind == "image":
                img = e.get("image_per_image_hint") or {}
                img_lanes = image_lane_tiers(img, rate, model=e["model_name"]) or None
                # 参考图加价（Seedream 5.0-pro / 5.5）：image_per_image_hint.input_material，超出免费张数每张另收
                mat = img.get("input_material") or {}
                if mat:
                    mat_usd = hint_usd(mat, rate)
                    if mat_usd > 0:
                        try:
                            _mat_off = float(mat.get("usd_official") or 0)
                        except (TypeError, ValueError):
                            _mat_off = 0.0
                        img_material = {"usd": mat_usd, "free": int(mat.get("free_count") or 0),
                                        "official_usd": _mat_off}
                mp = float(ch.get("model_price", e.get("model_price", 0)) or 0)
                if (not img_lanes and not mp and int(ch.get("quota_type", e.get("quota_type", 0)) or 0) == 0
                        and float(ch.get("model_ratio", e.get("model_ratio", 0)) or 0) > 0):
                    # 按 token 计费的生图（MiniMax-H3-Image）：上游回包带 usage（输入 / 输出 token），本站按同样的倍率计，
                    # 宿主图片接口会把 input/output_tokens 当输入 / 输出结算（2026-11-19 实测 1024x1024 输入 1432、输出 4096）
                    image_ratio = mix_rel(ch.get("image_ratio", e.get("image_ratio", 1)) or 1, e.get("image_ratio", 1) or 1,
                                          ch_mr * disc + g_mr * mk)
                elif img_lanes:
                    allp = [v for lane in img_lanes.values() for v in lane.values()]
                    per_call = max(allp)
                    merged = {}
                    for lane in img_lanes.values():
                        for res, v in lane.items():
                            merged[res] = max(merged.get(res, 0.0), v)
                    img_tiers = merged
                    # 文生图 / 图生图同价就不拆通道
                    if len(img_lanes) < 2 or img_lanes.get("t2i") == img_lanes.get("i2i"):
                        img_lanes = None
                else:
                    per_call = max(mp * disc + float(e.get("model_price", 0) or 0) * mk, mp * disc)
            elif kind == "asr":
                # 语音识别按音频秒数计费（与灵鲸一致）：售价 = 成本 + 官方价×加点，单位 USD/秒；
                # new-api 音频转写按「时长秒数向上取整 ÷ 60 × 1000」个 prompt token 计费，put_price 换算成 ModelRatio
                asr = float(e.get("asr_price") or 0)
                ch_asr = float(ch.get("asr_price") or asr)
                asr_sec = max(ch_asr * disc + asr * mk, ch_asr * disc)
                if asr_sec <= 0:
                    continue
            if per_call is not None and per_call <= 0:
                continue
            if kind == "openai":
                rt = ch.get("request_tier_pricing") or e.get("request_tier_pricing") or {}
                if rt.get("tiers") and rt.get("dimension") == "input_tokens":
                    # 按输入长度分档（如 MiniMax-M3：≤512K 一档、更长一档），上游价是人民币列表价：
                    # 线路档价 × 线路折扣 + 官方档价 × 加点（prices 是算好的单价，list 是官方档价，首页展示用）
                    gt = {int(t.get("up_to") or 0): t.get("prices") or {}
                          for t in ((e.get("request_tier_pricing") or req_tier_global.get(e["model_name"]) or rt).get("tiers") or [])}
                    tiers_rt = []
                    for t in rt["tiers"]:
                        up_to, pr = int(t.get("up_to") or 0), t.get("prices") or {}
                        gp = gt.get(up_to, pr)
                        tiers_rt.append({"up_to": up_to, "list": gp,
                                         "prices": {k: max(float(pr.get(k) or 0) * disc + float(gp.get(k) or 0) * mk,
                                                           float(pr.get(k) or 0) * disc) for k in set(pr) | set(gp)}})
                    req_tier = {"currency": rt.get("currency") or "CNY", "mode": rt.get("mode"), "disc": 1.0, "tiers": tiers_rt}
            # 官方价（上游列表价，未打渠道折扣），只用于首页「官方价 / 折扣」展示
            if kind == "plugin-video":
                official = {"tiers": second_tiers(hint, 1, False, official=True),
                            # 有声档的官方价：write_catalog 的「tiers / tiers_audio」两组会分别取，缺了会让「·有声」行
                            # 的官方价与折扣显示为空（2026-11-22 独立审核：Kling-3.0 8 行）
                            "tiers_audio": second_tiers(hint, 1, True, official=True)}
                if tiers_lane:
                    official["tiers_lane"] = {
                        "none": {"off": second_tiers(hint, 1, False, SECOND_LANES, True), "on": second_tiers(hint, 1, True, SECOND_LANES, True)},
                        "video": {"off": second_tiers(hint, 1, False, SECOND_VIDEO_LANES, True), "on": second_tiers(hint, 1, True, SECOND_VIDEO_LANES, True)}}
            elif video_ratio is not None:
                official = {"per_m": max(_off.values()) if _off else None,
                            "per_m_tiers": _off or None, "per_m_tiers_video": _off_v or None}
            elif kind == "image" and image_ratio is not None:
                official = {"ratio": g_mr, "completion": float(e.get("completion_ratio", 1) or 1), "model_price": 0}
            elif kind == "image":
                img = e.get("image_per_image_hint") or {}
                ol = image_lane_tiers(img, 1, official=True, model=e["model_name"])
                offs = [v for lane in ol.values() for v in lane.values()]
                official = {"per_call": max(offs) if offs else float(ch.get("model_price", e.get("model_price", 0)) or 0),
                            "img_lanes": ol or None}
            elif kind == "asr":
                official = {"asr_sec": float(e.get("asr_price") or 0)}
            else:
                # 对话：官方价按模型级倍率（灵鲸网站算「几折」就是拿它比），线路自己的倍率是原价
                official = {"ratio": g_mr, "completion": float(e.get("completion_ratio", 1) or 1),
                            "cache": e.get("cache_ratio"),
                            "model_price": float(e.get("model_price", 0) or 0)}
            # 对话类单价：输入 = 线路倍率 × 折扣 + 官方倍率 × 加点；输出 / 缓存读 / 缓存写是相对输入的倍率，按同一式子重算
            inp = max(ch_mr * disc + g_mr * mk, ch_mr * disc)   # 价格保底：不得低于成本
            if (kind == "openai" and inp <= 0
                    and int(ch.get("quota_type", e.get("quota_type", 0)) or 0) == 0
                    and float(ch.get("model_price", e.get("model_price", 0)) or 0) <= 0):
                raise ValueError("上游模型 %s/%s 输入倍率缺失或为 0，拒绝按免费同步" % (e.get("model_name"), slug))
            ch_c = ch.get("completion_ratio", e.get("completion_ratio", 1)) or 1
            ch_cache = ch.get("cache_ratio", e.get("cache_ratio"))
            ccr = ch.get("create_cache_ratio", e.get("create_cache_ratio"))
            card_bad, cap_labels = parse_card_caps(ch)
            # 灵鲸线路卡片上的「质量 A/B」「90 RPM」也来自 card_display；首页详情按它展示（与灵鲸一致）
            card_display = ch.get("card_display") or {}
            card_labels = []
            for _lb in card_display.get("labels") or []:
                _txt = str(_lb.get("text") or "").strip() if isinstance(_lb, dict) else str(_lb or "").strip()
                if _txt == "运营商":
                    _txt = "聚合平台"   # 2026-12-10 用户要求对外页面不出现「运营商」字样
                if _txt and _txt not in card_labels:
                    card_labels.append(_txt)
            quality = str(card_display.get("quality") or "").strip()
            try:
                rpm = int(card_display.get("rpm") or 0)
            except (TypeError, ValueError):
                rpm = 0
            out.setdefault(e["model_name"], []).append({
                "official": official, "timed": timed, "markup": markup,
                "card_unsupported": sorted(card_bad), "cap_labels": cap_labels, "card_labels": card_labels,
                "quality": quality, "rpm": rpm,
                "video_lanes": sorted({str(t.get("lane") or "") for t in (hint.get("tiers") or []) if t.get("lane")}),
                "model": e["model_name"], "slug": slug, "kind": kind or (eps[0] if eps else "?"),
                "quota_type": 1 if per_call is not None else int(ch.get("quota_type", e.get("quota_type", 0)) or 0),
                "tiers": tiers, "tiers_audio": tiers_audio, "per_m_tiers": per_m_tiers,
                "per_m_tiers_video": per_m_video or None, "tiers_lane": tiers_lane, "img_tiers": img_tiers,
                "img_lanes": img_lanes, "img_material": img_material, "asr_sec": asr_sec,
                "material": material, "req_tier": req_tier,
                "create_cache": (mix_rel(ccr, e.get("create_cache_ratio") or 0, inp)
                                 if ccr is not None and kind == "openai" else None),
                "image_ratio": image_ratio,
                "ratio": video_ratio if video_ratio is not None else inp,
                "completion": 1.0 if video_ratio is not None else mix_rel(ch_c, e.get("completion_ratio", 1) or 1, inp),
                "cache": (None if ch_cache is None or video_ratio is not None
                          else mix_rel(ch_cache, e.get("cache_ratio") if e.get("cache_ratio") is not None else 0, inp)),
                "model_price": per_call if per_call is not None else
                float(ch.get("model_price", e.get("model_price", 0)) or 0) * disc + float(e.get("model_price", 0) or 0) * mk,
                "supplier": ch.get("supplier_type") or "",
                "latency_ms": ch.get("test_response_time_ms"),
            })
    # 上游有模型条目、有线路，但所有线路都因缺价格/无法计价被跳过：记录并告警，主流程不把既有渠道当「下架」禁用
    for e in pricing.get("data") or []:
        mn = e.get("model_name")
        if not mn or mn in out or not (e.get("channel_list") or []):
            continue
        eps = set(e.get("supported_endpoint_types") or [])
        hint = e.get("video_flat_clip_hint") or {}
        known = (eps & set(KIND_ORDER)) or (eps & IMAGE_EPS) or ("ali-asr-sync" in eps) or bool(hint)
        if not known:
            continue
        if types == "openai" and not (eps & set(KIND_ORDER)):
            continue
        PRICE_MISSING_MODELS.add(mn)
        print("! 上游模型 %s 的所有线路都缺价格/无法计价，本次跳过（不禁用既有渠道）" % mn)
    for m in out:
        out[m].sort(key=lambda r: (cost_of(r), r["latency_ms"] or 10 ** 9))
    apply_route_caps(out)
    return out


def apply_route_caps(out):
    """线路不支持某分辨率（route_caps.json 登记的实测结果、上游 card_display.labels 标的「暂无2k / 无4k」，或这条线路价目表里就没有这一档）时，
    灵鲸会按价格顺序换到下一条支持的线路出片、按那条线路的价扣费：
      · 按 token 视频（Seedance）：该线路该档直接按支持该档的最便宜线路单价计；
      · 按秒视频（MiniMax-H3 等）：
          1) 显示层（tiers / official / material.vin）移除该不支持的分辨率，并附带 cap_labels（如「暂无2k」），避免首页/详情误展示；
          2) 计费层（billing_tiers）填入灵鲸实际回退线路（fallback_route 指定，否则支持该档的最便宜线路）单价，防止客户仍发该分辨率请求时亏损。"""
    try:
        cfg = json.load(open(ROUTE_CAPS, encoding="utf-8"))
        caps = cfg.get("unsupported_resolutions") or {}
        fb_cfg = cfg.get("fallback_route") or {}
    except (OSError, ValueError):
        caps, fb_cfg = {}, {}

    def bad_of(m, r):
        return set((caps.get(m) or {}).get(r["slug"], [])) | set(r.get("card_unsupported") or [])

    def pick_fallback(m, res, ok):
        want = (fb_cfg.get(m) or {}).get(res)
        if want:
            hit = next((x for x in ok if x["slug"] == want), None)
            if hit is not None:
                return hit
        return ok[0]

    def mat_for_res(mat, res):
        """某条线路在输出分辨率 res 下的参考素材单价 (img_usd, free_n, vin_usd)。"""
        if not mat:
            return (0.0, 0, 0.0)
        vin_map = mat.get("vin_by_res") or {}
        vin = vin_map.get(res)
        if vin is None:
            vin = mat.get("vin", 0.0)
        img_map = mat.get("img_by_res") or {}
        img = img_map.get(res, mat.get("img", 0.0))
        free_map = mat.get("free_by_res") or {}
        free = int(free_map.get(res, mat.get("free", 0)) or 0)
        return (float(img or 0.0), free, float(vin or 0.0))

    for m, rs in out.items():
        # 供首页「公共最高档」计算（video_display_res）：某线路明确标了「无4k / 暂无2k」，
        # 即使价目表里残留该档价格（灵鲸会静默换线），也不算它支持该档。
        for r in rs:
            r["unsupported_resolutions"] = sorted(bad_of(m, r))
        if any(r.get("per_m_tiers") for r in rs):
            for res in RES_KEYS:
                ok = [r for r in rs if res in (r.get("per_m_tiers") or {}) and res not in bad_of(m, r)]
                if not ok or not any(res in (r.get("per_m_tiers") or {}) for r in rs):
                    continue
                nxt = pick_fallback(m, res, ok)
                for r in rs:
                    if r in ok or not r.get("per_m_tiers"):
                        continue
                    for key in ("per_m_tiers", "per_m_tiers_video"):
                        if r.get(key) is not None and (nxt.get(key) or {}).get(res):
                            r[key][res] = nxt[key][res]
                    r.setdefault("served_by", {})[res] = nxt["slug"]
        elif any(r.get("tiers") for r in rs):
            for res in RES_KEYS:
                ok = [r for r in rs if res in (r.get("tiers") or {}) and res not in bad_of(m, r)]
                any_bad = any(res in bad_of(m, r) for r in rs)
                if not ok and not any_bad:
                    continue
                nxt = pick_fallback(m, res, ok) if ok else None
                for r in rs:
                    if r in ok or not r.get("tiers"):
                        continue
                    if not ok and res not in bad_of(m, r):
                        continue
                    # 初始化独立计费层（与显示层解耦）
                    if "billing_tiers" not in r:
                        r["billing_tiers"] = dict(r["tiers"])
                        if r.get("tiers_audio") is not None:
                            r["billing_tiers_audio"] = dict(r["tiers_audio"])
                        if r.get("tiers_lane") is not None:
                            r["billing_tiers_lane"] = {
                                ln: {"off": dict(v["off"]), "on": dict(v["on"]) if v.get("on") else None}
                                for ln, v in r["tiers_lane"].items()
                            }
                    if r.get("material") is not None and "billing_material" not in r:
                        r["billing_material"] = copy.deepcopy(r["material"])
                    # 参考素材也按分辨率同步回退线路价（如 MiniMax-H3 qy2 2K 被灵鲸换到 hx5）
                    if r.get("billing_material") is not None:
                        bm = r["billing_material"]
                        if nxt is not None:
                            src_mat = nxt.get("billing_material") or nxt.get("material")
                            img, free, vin = mat_for_res(src_mat, res) if src_mat is not None else (0.0, 0, 0.0)
                        else:
                            img, free, vin = (0.0, 0, 0.0)
                        bm.setdefault("img_by_res", {})[res] = img
                        bm.setdefault("free_by_res", {})[res] = free
                        bm.setdefault("vin_by_res", {})[res] = vin
                        bm["vin"] = max(bm["vin_by_res"].values() or [0.0])
                        if bm.get("img_by_res"):
                            bm["img"] = max(bm["img_by_res"].values() or [0.0])
                    # 1) 显示层移除不支持的分辨率，防止首页卡片和详情误显示假 2k 等档位
                    r["tiers"].pop(res, None)
                    if r.get("tiers_audio") is not None:
                        r["tiers_audio"].pop(res, None)
                        if not r["tiers_audio"] or r["tiers_audio"] == r["tiers"]:
                            r["tiers_audio"] = None
                    if r.get("tiers_lane") is not None:
                        for v in r["tiers_lane"].values():
                            v["off"].pop(res, None)
                            if v.get("on"):
                                v["on"].pop(res, None)
                    off = r.get("official") or {}
                    for ok_key in ("tiers", "tiers_audio"):
                        if isinstance(off.get(ok_key), dict):
                            off[ok_key].pop(res, None)
                    if isinstance(off.get("tiers_lane"), dict):
                        for v in off["tiers_lane"].values():
                            for akey in ("off", "on"):
                                if isinstance(v.get(akey), dict):
                                    v[akey].pop(res, None)
                    mat = r.get("material")
                    if mat:
                        for mk in ("vin_by_res", "img_by_res", "free_by_res"):
                            if isinstance(mat.get(mk), dict):
                                mat[mk].pop(res, None)
                        if mat.get("vin_by_res"):
                            mat["vin"] = max(mat["vin_by_res"].values())
                        if mat.get("img_by_res"):
                            mat["img"] = max(mat["img_by_res"].values())
                    # 2) 计费层填入回退线路该分辨率单价，防静默换线亏损
                    if nxt is not None:
                        if res in (nxt.get("tiers") or {}):
                            r["billing_tiers"][res] = nxt["tiers"][res]
                        if r.get("billing_tiers_audio") is not None:
                            src_a = nxt.get("tiers_audio") or nxt.get("tiers") or {}
                            if res in src_a:
                                r["billing_tiers_audio"][res] = src_a[res]
                        if r.get("billing_tiers_lane") is not None:
                            n_lane = nxt.get("tiers_lane")
                            for ln, v in r["billing_tiers_lane"].items():
                                n_off = (n_lane[ln]["off"] if n_lane else nxt.get("tiers")) or {}
                                if res in n_off:
                                    v["off"][res] = n_off[res]
                                if v.get("on") is not None:
                                    n_on = (n_lane[ln].get("on") if n_lane else nxt.get("tiers_audio")) or n_off
                                    if res in n_on:
                                        v["on"][res] = n_on[res]
                        r.setdefault("served_by", {})[res] = nxt["slug"]
                    else:
                        r["billing_tiers"].pop(res, None)
                    lbls = r.setdefault("display_cap_labels", list(r.get("cap_labels") or []))
                    want_lbl = "暂无" + SECOND_LABEL.get(res, res)
                    if not any(_NO_RES_RE.search(x) and _LABEL_TO_RES.get(_NO_RES_RE.search(x).group(1).lower(), _NO_RES_RE.search(x).group(1).lower()) == res for x in lbls):
                        lbls.append(want_lbl)


def ensure_plugin(api, models, key=None, src_path=None):
    """装 / 升级任务插件：模型清单（含 M/线路 名）写进 meta.models；源码或清单变了才传新版本。"""
    import hashlib
    key = key or PLUGIN_KEY
    src_path = src_path or PLUGIN_SRC
    src = open(src_path, encoding="utf-8").read()
    src = src.replace('"__MODELS__"', json.dumps(models, ensure_ascii=False)[1:-1])
    try:
        cur = api.call("GET", "/api/plugin/task/" + key)
    except relayctl.ApiError:
        cur = None
    cur = cur if isinstance(cur, dict) else None
    old_src = (cur or {}).get("source") or ""
    import re
    unver = lambda t: re.sub(r'\n  version: "[^"]*",', "", t)
    if cur and unver(old_src) == unver(src):
        return
    ver = (cur or {}).get("meta", {}).get("version") or "1.0.0"
    major, minor, patch = (ver.split(".") + ["0", "0"])[:3]
    new_ver = "%s.%s.%d" % (major, minor, int(patch) + 1) if cur else "1.0.0"
    src = src.replace('version: "1.0.0"', 'version: "%s"' % new_ver)
    api.call("POST", "/api/plugin/task", {"source": src, "sourceSha256": hashlib.sha256(src.encode()).hexdigest(),
                                         "enabled": True, "remark": "sync_upstream"})
    try:
        api.call("POST", "/api/plugin/task/%s/activate" % key, {"version": new_ver})
    except relayctl.ApiError as e:
        print("! 任务插件 %s 激活 %s 失败：%s" % (key, new_ver, e))
    print("任务插件 %s → %s（%d 个模型）" % (key, new_ver, len(models)))


# 上游自带的描述里有上游平台自己的名字 / 免责声明，这些句子不能出现在本站首页
_SCRUB = ("词易", "tokease", "tokenhub", "token hub", "灵鲸", "lingjing", "复易")
KIND_ENDPOINT = {
    "openai": ("POST", "/v1/chat/completions"),
    "volc-seedance-video": ("POST", "/v1/video/generations"),
    "seedance-video": ("POST", "/v1/video/generations"),
    "plugin-video": ("POST", "/v1/videos"),
    "image": ("POST", "/v1/images/generations"),
    "asr": ("POST", "/v1/audio/transcriptions"),
}
CATALOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dist", "catalog.json")


def scrub(text):
    import re
    if not text:
        return ""
    parts = re.split(r"(?<=[。！？!?；;\n])|(?<=\.)\s+", str(text))
    # 上游写给自己客户的线路运维说明（某后缀线路没有某接口、返回 404 之类）也不展示
    keep = [p for p in parts if p and not any(w in p.lower() for w in _SCRUB)
            and not re.search(r"后缀|`|\b404\b|线路", p)]
    out = "".join(keep).strip()
    # 上游说明里的「接口方式 / 转换模式」是它自己的接入细节，本站接口见详情页
    out = re.sub(r"[，,]?\s*(openai|OpenAI)\s*接口方式|[，,]?\s*Interface:\s*Conversion Mode", "", out)
    return out.strip(" ，,")[:600]


def video_display_res(rs):
    """灵鲸模型广场的展示规则（2026-12-09 用 tokease.cn 页面实测）：
    视频模型的卡片和详情页每条线路都只展示「该模型所有线路共同支持的最高分辨率档」。
      · MiniMax-H3：qy2/qy 只支持 768p，即使 hx5/wa 支持 2k，灵鲸也只在卡片和详情显示 768p；
      · Kling-3.0：所有线路都支持到 4K，显示 4K；Seedance 2.0：部分线路无 4k，显示 1080p；
      · H3-Lite/Max/Max-Turbo：唯一线路支持 480p/768p，显示 768p。
    本站首页/详情也按这个规则只展示公共最高档，避免出现灵鲸没有的档位（如 H3 的 2k）。
    返回 (res 键, 展示标签) 或 (None, None)。按 token 计费的视频用 per_m_tiers 判断，按秒用 tiers。
    """
    video_rs = [r for r in rs if r.get("per_m_tiers") or r.get("tiers")]
    token = any(r.get("per_m_tiers") for r in video_rs)
    key = "per_m_tiers" if token else "tiers"
    sets = []
    for r in video_rs:
        keys = set((r.get(key) or {}).keys()) - set(r.get("unsupported_resolutions") or [])
        if keys:
            sets.append(keys)
    if not sets:
        return None, None
    common = set.intersection(*sets)
    for res in reversed(RES_KEYS):
        if res in common:
            label = TIER_EXPR_RES.get(res, res) if token else SECOND_LABEL.get(res, res)
            return res, label
    return None, None


def write_catalog(routes, pricing, up_price, markup, retry, out_path=CATALOG, agent=False):
    """首页「模型广场」的数据：每个模型的厂商、标签、描述、各线路本站价与官方价（人民币）。
    本站价 = routes 里算好的单价 × 加价（人民币口径与控制台一致）；官方价 = 上游列表价。
    agent=True 写代理价那份（不公开，monitor 只给 agent 分组的登录用户），手工接入的模型用 agent_per_m_tiers。"""
    vendors = {v.get("id"): v for v in pricing.get("vendors") or []}
    meta = {e["model_name"]: e for e in pricing.get("data") or []}
    # 与灵鲸模型广场一致：「热门」集合 = 任一线路带 hot_override=force_hot 的模型（15 个），不直接用上游 tags 的「热门」
    hot_models = set()
    for _e0 in pricing.get("data") or []:
        for _ch0 in _e0.get("channel_list") or []:
            if str(_ch0.get("hot_override") or "").lower() == "force_hot":
                hot_models.add(_e0.get("model_name"))
    k = up_price * markup
    models = []
    for m, rs in sorted(routes.items()):
        e = meta.get(m, {})
        v = vendors.get(e.get("vendor_id")) or {}
        tags = [t.strip() for t in (e.get("tags") or "").split(",") if t.strip() and t.strip() != "热门"]
        if m in hot_models:
            tags.append("热门")
        kind = rs[0]["kind"]
        cat = ("video" if kind in ("plugin-video", "volc-seedance-video", "seedance-video") else
               "image" if kind == "image" or "图片" in tags else "audio" if kind == "asr" else "text")
        out_routes = []
        show_res, show_label = video_display_res(rs)
        # 视频规格行的前缀：只有图生/视频生 lane、没有文生 lane 的模型分别显示「图生视频 / 视频生视频」
        lanes = set()
        for r in rs:
            lanes.update(r.get("video_lanes") or [])
        video_kind = "t2v"
        if lanes and not any(x.startswith("text_to_video") for x in lanes):
            if any(x.startswith("image_to_video") for x in lanes):
                video_kind = "i2v"
            elif any(x.startswith("video_to_video") for x in lanes):
                video_kind = "v2v"
        for r in rs:
            off = r.get("official") or {}
            lines = []
            detail = None
            if r.get("tiers"):
                unit = "秒"
                # 详情「价格信息」表与灵鲸一致：列出该线路支持的每个分辨率，及视频生视频 / 有声 / 参考素材加价
                # （2026-12-16 修复：12-09 改成卡片只展示公共最高档时把这里也折叠成一行，灵鲸点开详情是多档）。
                full = []
                if r.get("tiers_lane"):
                    groups = [(r["tiers_lane"][ln], (off.get("tiers_lane") or {}).get(ln) or {}, sfx)
                              for ln, sfx in (("none", ""), ("video", "·视频生视频"))]
                else:
                    groups = [({"off": r["tiers"], "on": r.get("tiers_audio")},
                               {"off": off.get("tiers") or {}, "on": off.get("tiers_audio") or {}}, "")]
                for gcur, goffs, sfx in groups:
                    for audio, asfx in (("off", ""), ("on", "·有声")):
                        for res in RES_KEYS:
                            if res in (gcur.get(audio) or {}):
                                o = (goffs.get(audio) or {}).get(res)
                                full.append([SECOND_LABEL.get(res, res) + sfx + asfx, round(gcur[audio][res] * k, 6),
                                             round(o * up_price, 6) if o else None])
                mat = r.get("material")
                if mat and mat["img"]:
                    mio = mat.get("img_official_usd")
                    full.append(["参考图（超出%d张，每张）" % mat["free"], round(mat["img"] * k, 6),
                                 round(float(mio) * up_price, 6) if mio else None])
                if mat and mat.get("vin_by_res"):
                    vrows = [(res, mat["vin_by_res"][res]) for res in RES_KEYS
                             if res in mat["vin_by_res"] and mat["vin_by_res"][res]]
                    voffs = mat.get("vin_official_by_res") or {}
                    if len(vrows) > 1:
                        for res, vr in vrows:
                            vo = voffs.get(res)
                            full.append(["输入视频（每秒）·%s" % SECOND_LABEL.get(res, res), round(vr * k, 6),
                                         round(float(vo) * up_price, 6) if vo else None])
                    elif len(vrows) == 1:
                        vo = voffs.get(vrows[0][0])
                        full.append(["输入视频（每秒）", round(vrows[0][1] * k, 6),
                                     round(float(vo) * up_price, 6) if vo else None])
                elif mat and mat["vin"]:
                    full.append(["输入视频（每秒）", round(mat["vin"] * k, 6), None])
                cur = r.get("tiers")
                offs = off.get("tiers") or {}
                if r.get("tiers_lane") and (r["tiers_lane"].get("none") or {}).get("off"):
                    # 卡片/线路卡展示的是「文生视频」价（none lane、无音轨），不是视频生视频的贵价
                    cur = r["tiers_lane"]["none"]["off"]
                    offs = ((off.get("tiers_lane") or {}).get("none") or {}).get("off") or {}
                if show_res and show_res in cur:
                    # 与灵鲸模型广场一致：卡片/线路卡只展示模型所有线路共同支持的最高档（见 video_display_res）
                    o = offs.get(show_res)
                    lines.append([SECOND_LABEL.get(show_res, show_res), round(cur[show_res] * k, 6),
                                  round(o * up_price, 6) if o else None])
                    if full and full != lines:
                        detail = full
                else:
                    # 兜底：各线路没有公共档（数据异常）时保持多档展示
                    lines = full
            elif kind in ("volc-seedance-video", "seedance-video"):
                unit = "M tokens"
                if r.get("per_m_tiers"):
                    # 上游按输出分辨率分档，本站也按档计费（模型级 tiered_expr）。
                    # 标签用请求参数里真正能写的值（2160p 在豆包插件里叫 4k），免得上首页抄了写不进去
                    full = []
                    for key, suffix in (("per_m_tiers", ""), ("per_m_tiers_video", "·含视频输入")):
                        oft = off.get(key) or {}
                        for res in RES_KEYS:
                            if res in (r.get(key) or {}):
                                o = oft.get(res)
                                full.append([TIER_EXPR_RES.get(res, res) + suffix, round(r[key][res] * k, 6),
                                             round(o * up_price, 6) if o else None])
                    if show_res and show_res in r["per_m_tiers"]:
                        # 卡片/线路卡只展示公共最高档；详情价格表用 detail_prices 列出全部档位与含视频输入价
                        o = (off.get("per_m_tiers") or {}).get(show_res)
                        lines.append([TIER_EXPR_RES.get(show_res, show_res), round(r["per_m_tiers"][show_res] * k, 6),
                                      round(o * up_price, 6) if o else None])
                        if full and full != lines:
                            detail = full
                    else:
                        lines = full
                else:
                    lines.append(["视频 tokens", round(r["ratio"] * 2 * k, 6),
                                  round(off["per_m"] * up_price, 6) if off.get("per_m") else None])
            elif r.get("img_tiers"):
                unit = "张"
                ol = off.get("img_lanes") or {}
                if r.get("img_lanes"):
                    groups = [(r["img_lanes"]["t2i"], ol.get("t2i") or {}, ""), (r["img_lanes"]["i2i"], ol.get("i2i") or {}, "·图生图")]
                else:
                    merged = {}
                    for t in ol.values():
                        for res, ov in t.items():
                            merged[res] = max(merged.get(res, 0.0), ov)
                    groups = [(r["img_tiers"], merged, "")]
                for cur, offs, sfx in groups:
                    for res in sorted(cur, key=lambda x: IMAGE_RES_RANK.get(x, 9)):
                        o = offs.get(res)
                        lines.append([res + sfx, round(cur[res] * k, 6), round(o * up_price, 6) if o else None])
                mat = r.get("img_material")
                if mat and mat.get("usd"):
                    lbl = "参考图（无免费，每张）" if mat.get("free", 0) <= 0 else "参考图（超出%d张，每张）" % mat["free"]
                    detail = list(lines) + [[lbl, round(mat["usd"] * k, 6),
                                             round(mat["official_usd"] * up_price, 6) if mat.get("official_usd") else None]]
            elif r.get("asr_sec") is not None:
                # 语音识别按秒计价（与灵鲸一致：平台价/秒、官方价/秒）
                unit = "秒"
                o = off.get("asr_sec")
                lines.append(["音频", round(r["asr_sec"] * k, 6), round(o * up_price, 6) if o else None])
            elif r["quota_type"] == 1:
                unit = {"image": "张", "asr": "次"}.get(kind, "次")
                o = off.get("per_call") or off.get("model_price")
                lines.append(["单价", round(r["model_price"] * k, 6), round(o * up_price, 6) if o else None])
            elif r.get("req_tier"):
                # 按输入长度分档：每档一组「输入 / 输出 / 缓存读取」，上游是人民币列表价
                unit = "M tokens"
                rt = r["req_tier"]
                kk = rt["disc"] * markup * (1.0 if rt.get("currency") == "CNY" else up_price)
                ko = 1.0 if rt.get("currency") == "CNY" else up_price
                prev = 0
                for t in sorted(rt["tiers"], key=lambda t: t["up_to"] or 10 ** 12):
                    tag = "（≤%dK）" % (t["up_to"] // 1000) if t["up_to"] else "（>%dK）" % (prev // 1000)
                    prev = t["up_to"] or prev
                    for key, label in (("input", "输入"), ("output", "输出"), ("cache_read", "缓存读取")):
                        pv = float(t["prices"].get(key) or 0)
                        lv = float((t.get("list") or t["prices"]).get(key) or 0)
                        if pv:
                            lines.append([label + tag, round(pv * kk, 6), round(lv * ko, 6) if lv else None])
            else:
                unit = "M tokens"
                lr = off.get("ratio") or 0
                oc = float(off.get("completion") or r["completion"])
                lines.append(["输入", round(r["ratio"] * 2 * k, 6), round(lr * 2 * up_price, 6) if lr else None])
                lines.append(["输出", round(r["ratio"] * r["completion"] * 2 * k, 6),
                              round(lr * oc * 2 * up_price, 6) if lr else None])
                if r.get("cache") is not None:
                    c = float(r["cache"])
                    oca = off.get("cache")
                    lines.append(["缓存读取", round(r["ratio"] * c * 2 * k, 6),
                                  round(lr * float(oca) * 2 * up_price, 6) if lr and oca is not None else None])
                if r.get("image_ratio") not in (None, 1, 1.0):
                    ir = float(r["image_ratio"])
                    lines.append(["图片输入", round(r["ratio"] * ir * 2 * k, 6), round(lr * ir * 2 * up_price, 6) if lr else None])
            route_obj = {"slug": r["slug"], "supplier": r["supplier"], "latency_ms": r["latency_ms"],
                         "auto": bool(r.get("in_auto")), "timed": bool(r.get("timed")),
                         "quality": r.get("quality") or "", "rpm": r.get("rpm") or 0,
                         "unit": unit, "prices": lines}
            if detail:
                route_obj["detail_prices"] = detail
            if kind == "image" and r.get("img_material") and r["img_material"].get("usd"):
                m0 = r["img_material"]
                route_obj["img_ref"] = {"free": int(m0.get("free") or 0), "price": round(m0["usd"] * k, 6),
                                        "official": round(m0["official_usd"] * up_price, 6) if m0.get("official_usd") else None}
            if r.get("display_cap_labels"):
                route_obj["cap_labels"] = r["display_cap_labels"]
            if r.get("card_labels"):
                route_obj["labels"] = r["card_labels"]
            out_routes.append(route_obj)
        # 官方价按模型统一：上游各线路填的「官方价」口径不一（同一模型有 ¥1/¥2 也有 ¥3/¥9）。
        # 取「首项官方价最低」的那条线路的整组官方价（同一口径，各项之间不混搭），所有线路共用；
        # 2026-12-16 起官方原始价一律保留展示（即使官方价低于本站价，前端只展示、不算折扣；不再清成 None）
        def price_rows(orr):
            yield orr["prices"]
            if orr.get("detail_prices"):
                yield orr["detail_prices"]

        def first_off(orr):
            return next((ln[2] for ln in orr["prices"] if ln[2]), None)
        refs = [orr for orr in out_routes if first_off(orr)]
        if refs:
            ref = min(refs, key=first_off)
            offi = {}
            for plist in price_rows(ref):
                for ln in plist:
                    if ln[2] and ln[0] not in offi:
                        offi[ln[0]] = ln[2]
            for orr in out_routes:
                for plist in price_rows(orr):
                    for line in plist:
                        if line[0] in offi:
                            line[2] = offi[line[0]]
        # 官方价展示规范化（去掉 USD×6.82 的舍入噪声，如 46.0009→46、36.9985→37）
        for orr in out_routes:
            for plist in price_rows(orr):
                for line in plist:
                    if len(line) >= 3 and line[2] is not None:
                        line[2] = norm_official(line[2])
            if isinstance(orr.get("img_ref"), dict) and orr["img_ref"].get("official") is not None:
                orr["img_ref"]["official"] = norm_official(orr["img_ref"]["official"])
        # Seedream 这类上游同时标了 openai 与 image-generation：渠道照旧按 token 计费，但只能走图片接口，首页按图片展示
        show_kind = "image" if kind == "openai" and IMAGE_EPS & set(e.get("supported_endpoint_types") or []) else kind
        method, path = KIND_ENDPOINT.get(show_kind, ("POST", "/v1/chat/completions"))
        _md = MODEL_DOCS.get(m) or {}
        models.append({
            "name": m, "kind": show_kind, "category": cat, "tags": tags,
            "vendor": v.get("name") or "其他", "vendor_en": v.get("name_en") or v.get("name") or "Other",
            "vendor_icon": v.get("icon") or "",
            "desc": _md.get("desc") or scrub((e.get("description") or "").replace("运营商", "专线")),
            "desc_en": _md.get("desc_en") or scrub(e.get("description_en")),
            "endpoint": [method, path], "routes": out_routes,
            "video_kind": video_kind,
            "docs_url": _md.get("docs_url") or "",
            "resolutions": ([show_label] if show_res and show_label else
                            [(TIER_EXPR_RES.get(x, x) if any(r.get("per_m_tiers") for r in rs) else SECOND_LABEL.get(x, x))
                             for x in RES_KEYS
                             if any(x in (r.get("tiers") or {}) or x in (r.get("per_m_tiers") or {}) for r in rs)]),
        })
    # 手工接入的模型（运营商专线等不在上游定价清单里）：按同一套字段补进目录，供首页模型广场展示
    have = {m["name"] for m in models}
    for x in load_extra_models():
        if x["name"] in have:
            continue
        r = x.get("route") or {}
        prices = []
        oft = r.get("official_per_m_tiers") or {}
        if r.get("per_m_tiers"):
            # 手工接入的模型直接登记「人民币 / 百万 token」的分档价（上游没有定价接口，数字由人工维护）
            oftv = r.get("official_per_m_tiers_video") or {}
            pre = "agent_" if agent and r.get("agent_per_m_tiers") else ""
            for key, offs, suffix in (("per_m_tiers", oft, ""), ("per_m_tiers_video", oftv, "·含视频输入")):
                src = r.get(pre + key) or r.get(key) or {}
                for res in RES_KEYS + ["4k"]:   # extra_models.json 用 4k 写法，上游价目用 2160p
                    if res in src:
                        prices.append([TIER_EXPR_RES.get(res, res) + suffix, src[res], offs.get(res)])
        elif r.get("price_per_m") is not None:
            prices.append(["视频 tokens", r["price_per_m"], r.get("official_per_m")])
        elif r.get("price_per_wan") is not None:
            # 与灵鲸一致：语音合成按「万字符」展示；代理目录取 agent_* 价
            pre = "agent_" if agent and r.get("agent_price_per_wan") is not None else ""
            prices.append(["语音合成", r.get(pre + "price_per_wan"), r.get("official_per_wan")])
        elif r.get("price_per_char") is not None:
            # 兼容旧结构：按字符计价（灵鲸 tts_price × 汇率）
            pre = "agent_" if agent and r.get("agent_price_per_char") is not None else ""
            prices.append(["字符", r.get(pre + "price_per_char"), r.get("official_per_char")])
        models.append({
            "name": x["name"], "kind": x.get("kind") or "volc-seedance-video",
            "category": x.get("category") or "video", "tags": x.get("tags") or [],
            "vendor": x.get("vendor") or "其他", "vendor_en": x.get("vendor_en") or x.get("vendor") or "Other",
            "vendor_icon": x.get("vendor_icon") or "", "desc": x.get("desc") or "", "desc_en": x.get("desc_en") or "",
            "endpoint": x.get("endpoint") or ["POST", "/v1/video/generations"],
            "routes": [{"slug": r.get("slug") or "manual", "supplier": r.get("supplier") or "手工",
                        "latency_ms": r.get("latency_ms") or 0, "auto": bool(r.get("auto", True)),
                        "timed": bool(r.get("timed", False)), "unit": r.get("unit") or "M tokens",
                        "prices": prices}],
            "resolutions": [TIER_EXPR_RES.get(res, res) for res in (x.get("resolutions") or [])],
            # 有单独的完整接口文档（素材库、原生写法等）时，首页详情「API 文档 → 查看」直接打开它
            "docs_url": x.get("docs_url") or "",
        })
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    body = json.dumps({"updated_at": int(time.time()), "currency": "CNY", "retry": retry, "agent": bool(agent), "models": models},
                      ensure_ascii=False, separators=(",", ":"))
    with open(out_path + ".tmp", "w", encoding="utf-8") as f:
        f.write(body)
    os.chmod(out_path + ".tmp", 0o644)          # monitor 容器以 65534 运行，要能读
    os.replace(out_path + ".tmp", out_path)     # dist / data/monitor 都是整目录挂载，换 inode 没问题
    print("%s模型目录：%d 个模型 → %s" % ("代理价" if agent else "首页", len(models), out_path))


def sync_model_meta(api, routes, pricing):
    """把厂商、描述、标签写进 new-api 的「模型元数据」：控制台原生的排行榜 / 模型选择里显示厂商图标和名称，
    不再是 unknown。基础名精确匹配一条，「模型/线路」用前缀规则（name_rule=1）再挂一条。已有的原地更新。"""
    vendors = {v.get("id"): v for v in pricing.get("vendors") or []}
    meta = {e["model_name"]: e for e in pricing.get("data") or []}
    have_v = {}
    page = 1
    while True:
        d = api.call("GET", "/api/vendors/?p=%d&page_size=100" % page) or {}
        for v in d.get("items") or []:
            have_v[v["name"]] = v
        if len(d.get("items") or []) < 100:
            break
        page += 1
    have_m = {}
    page = 1
    while True:
        d = api.call("GET", "/api/models/?p=%d&page_size=100" % page) or {}
        for m in d.get("items") or []:
            have_m[(m["model_name"], int(m.get("name_rule") or 0))] = m
        if len(d.get("items") or []) < 100:
            break
        page += 1
    made = changed = 0
    for name in sorted(routes):
        e = meta.get(name, {})
        uv = vendors.get(e.get("vendor_id")) or {}
        vid = 0
        if uv.get("name"):
            v = have_v.get(uv["name"])
            if not v:
                v = api.call("POST", "/api/vendors/", {"name": uv["name"], "description": "", "icon": uv.get("icon") or "", "status": 1})
                have_v[uv["name"]] = v
            vid = v.get("id") or 0
        tags = ",".join(t.strip() for t in (e.get("tags") or "").split(",") if t.strip() and t.strip() != "热门")
        for model_name, rule in ((name, 0), (name + "/", 1)):
            body = {"model_name": model_name, "description": scrub(e.get("description")), "icon": "", "tags": tags,
                    "vendor_id": vid, "status": 1, "name_rule": rule}
            cur = have_m.get((model_name, rule))
            if not cur:
                api.call("POST", "/api/models/", body)
                made += 1
            elif any(cur.get(k) != body[k] for k in ("description", "tags", "vendor_id")):
                api.call("PUT", "/api/models/", dict(body, id=cur["id"]))
                changed += 1
    print("模型元数据：新建 %d、更新 %d（厂商 %d 家）" % (made, changed, len(have_v)))


def release_claims(api, models):
    """内置任务插件（如阿里百炼）会按模型名认领 qwen-image / z-image 等，认领后这些模型只能走该插件的原生渠道，
    本站 OpenAI 兼容渠道就「无可用渠道」。本站没有该插件的原生渠道时停用它；有就保留并提示。"""
    if not models:
        return
    try:
        plugins = api.call("GET", "/api/plugin/task") or []
        chans = api.call("GET", "/api/channel/?p=1&page_size=1000").get("items") or []
    except relayctl.ApiError:
        return
    types_in_use = {c.get("type") for c in chans}
    for p in plugins:
        m = p.get("meta") or {}
        hit = models & set(m.get("models") or [])
        if not hit or m.get("key") == PLUGIN_KEY or p.get("enabled") is False:
            continue
        if types_in_use & set(m.get("channelTypes") or []):
            print("! 插件 %s 认领了 %s，但本站有它的原生渠道，未停用" % (m.get("key"), ", ".join(sorted(hit))))
            continue
        api.call("POST", "/api/plugin/task/%s/status" % m["key"], {"enabled": False})
        print("已停用内置插件 %s（认领了 %s，本站走 OpenAI 兼容渠道）" % (m.get("key"), ", ".join(sorted(hit)[:4])))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", required=True, help="上游站点地址，如 https://tokease.cn")
    ap.add_argument("--tag", default="upstream", help="渠道 tag，同一上游固定用一个")
    ap.add_argument("--label", default="", help="渠道名前缀（默认用 tag）")
    ap.add_argument("--markup", type=float, default=1.2, help="加价倍率，1.2 = 上游价 × 1.2")
    ap.add_argument("--types", default="openai", help="openai（默认）或 all")
    ap.add_argument("--admin-base", default="")
    ap.add_argument("--retry", type=int, default=3, help="自动路由失败时最多换几条线路")
    ap.add_argument("--price-mode", choices=("current", "regular"), default="current",
                    help="分时计价线路取价：current=灵鲸当前时段价（与网站显示一致，每小时同步跟上）；"
                         "regular=固定按平时价（2026-11-19 的老策略，闲时比上游贵但不亏）")
    ap.add_argument("--min-route-retention", type=float, default=0.6,
                    help="上游返回的线路数低于本站现有启用线路数的这个比例时，跳过「下架禁用」"
                         "（防上游接口改版/限流导致大批渠道被误禁）；确实整体下架时用 --allow-mass-disable")
    ap.add_argument("--allow-mass-disable", action="store_true", help="线路数骤降时仍按上游结果禁用渠道")
    ap.add_argument("--force-channel-updates", action="store_true",
                    help="忽略「渠道未变化就跳过」，全部渠道都 PUT。换上游 key / 手工改过渠道后强制回写时用")
    ap.add_argument("--video-shim-base", default=os.environ.get("VIDEO_SHIM_BASE", "http://gate:8082"),
                    help="灵鲸 type45（Seedance 按 token 视频）渠道的 base_url 改指这个闸门转接地址"
                         "（默认 http://gate:8082，见 deploy/gate/tokease_shim.go：只拦渠道测试的对话请求，其余原样转发上游）；"
                         "传空字符串则用 --upstream 直连")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    key = os.environ.get("UPSTREAM_KEY", "").strip()
    if not key:
        raise SystemExit("缺环境变量 UPSTREAM_KEY")
    if a.markup < 1.0:
        # 价格保底（禁止倒挂）：最终售价 = 成本口径 × --markup，小于 1.0 会低于成本，直接按 1.0 处理
        print("! --markup %.2f < 1.0 会低于成本，价格保底已按 1.0 处理" % a.markup)
        a.markup = 1.0
    up = a.upstream.rstrip("/")
    label = a.label or a.tag
    # 上游 key 轮换检测：渠道配置里不比较 key（管理接口回包 key 为空），所以换 key 后要强制回写一次。
    # 用 key 的 sha256 指纹判断，指纹文件只在同步成功后更新；失败则下一轮仍会强制回写。
    key_fp_path = os.path.join(relayctl.ROOT, "deploy", "data", "upstream_key_%s.sha256" % a.tag)
    key_fp = hashlib.sha256(key.encode("utf-8")).hexdigest()
    try:
        old_key_fp = open(key_fp_path, encoding="ascii").read().strip()
    except OSError:
        old_key_fp = ""
    key_fp_missing = not old_key_fp
    key_changed = bool(old_key_fp) and old_key_fp != key_fp
    if key_changed:
        print("! 上游 key 与上次同步不同（指纹 %s…），本次强制回写全部渠道" % key_fp[:8])

    status = fetch(up + "/api/status", key)["data"]
    pricing = fetch(up + "/api/pricing", key)
    PRICE_MISSING_MODELS.clear()
    routes = collect(pricing, a.types, PRICE_POINTS["regular"], a.price_mode)
    aroutes = collect(pricing, a.types, PRICE_POINTS["agent"], a.price_mode)     # 代理价（同一批线路，成本 + 1 个点）

    # 2026-12-11：上游偶尔同时上架仅大小写不同的同名模型（实测 kling-3.0 / Kling-3.0，端点不同）。
    # new-api 插件模型清单要求大小写唯一，重复会让 /api/plugin/task 拒收、整个同步失败。
    # 这里按大小写去重：保留现有目录里已有的名字（都没有就保留第一个），其余跳过并打印。
    try:
        _cur_names = {m.get("name") for m in (json.load(open(CATALOG, encoding="utf-8")).get("models") or [])}
    except Exception:  # noqa: BLE001
        _cur_names = set()

    def _drop_case_conflicts(d):
        seen, out = {}, {}
        for m in list(d):
            low = m.lower()
            if low in seen:
                w = seen[low]
                keep, drop = (w, m) if (w in _cur_names or m not in _cur_names) else (m, w)
                print("! 模型名仅大小写不同：%s / %s，本次跳过 %s（上游数据冲突，保留 %s）" % (w, m, drop, keep))
                if drop == w:
                    out.pop(w, None)
                if drop == m:
                    continue
                seen[low] = keep
                out[keep] = d[keep]
                continue
            seen[low] = m
            out[m] = d[m]
        return out

    routes = _drop_case_conflicts(routes)
    aroutes = _drop_case_conflicts(aroutes)
    skipped = {}
    extra_names = {x["name"] for x in load_extra_models()}
    for e in pricing.get("data") or []:
        if e["model_name"] in routes or e["model_name"] in extra_names:
            continue
        eps = e.get("supported_endpoint_types") or []
        why = next((UNSUPPORTED_EPS[t] for t in eps if t in UNSUPPORTED_EPS), None) or "端点 %s 没有对应的接入方式" % ",".join(eps)
        skipped[e["model_name"]] = why
    for m, why in sorted(skipped.items()):
        print("! 上游模型 %s 没接入：%s" % (m, why))
    up_price = float(status.get("price") or status.get("usd_exchange_rate") or 0)

    env = relayctl.load_env(os.path.join(relayctl.ROOT, "deploy", ".env"))
    base = a.admin_base or "http://127.0.0.1:%s" % env.get("NEWAPI_PORT", "3000")
    api = relayctl.ensure_admin(base)
    # 现有渠道（翻页取全）提前取：电信售价按启用中的 yys 渠道实际指向的组（t 6.2 折 / p 6 折，4K 固定 t 组）动态计算
    existing, page = {}, 1
    while True:
        d = api.call("GET", "/api/channel/?p=%d&page_size=100" % page)
        items = d.get("items") or []
        for c in items:
            existing[c["name"]] = c
        if len(items) < 100:
            break
        page += 1
    global _EXTRA_CHANNELS
    _EXTRA_CHANNELS = list(existing.values())
    _rates = price_guard.telecom_rates(_EXTRA_CHANNELS)
    _pts = price_guard.telecom_points()
    _promo = price_guard.promo_info()
    _tg = set(_rates["groups"])
    _pre_changes = price_guard.apply_extra_pricing(_load_extra_models_raw(), channels=_EXTRA_CHANNELS)[1]
    for _x in _load_extra_models_raw():
        _rt = _x.get("route") or {}
        if not _rt.get("per_m_tiers"):
            continue
        for _role, _nm in (("normal", _x.get("name") or ""), ("agent", (_x.get("name") or "") + "~agent")):
            _rr = price_guard.telecom_rates(_EXTRA_CHANNELS, model=_nm, role=_role)
            if _rr.get("fallback"):
                print("! 电信定价：模型 %s（%s）没有启用中的 yys 渠道/分组映射，按默认折扣 非4K %.4f / 4K %.4f 计算" % (
                    _nm, _role, _rr["non4k"], _rr["fourk"]))
    if _tg:
        print("电信定价：启用渠道检测到 %s 组 → 成本折扣 非4K %.4f / 4K %.4f；普通 +%.0f%%、代理 +%.0f%% 官方价（所有分辨率统一；保底另加 %.2f 个点）" % (
            "+".join(sorted(_tg)), _rates["non4k"], _rates["fourk"],
            _pts["normal"] * 100, _pts["agent"] * 100, price_guard.min_margin() * 100))
    else:
        print("! 电信定价：未从启用渠道检测到 t/p 组映射，按配置默认 非4K %.4f / 4K %.4f" % (_rates["non4k"], _rates["fourk"]))
    if _promo.get("active"):
        print("电信临时承诺价：全部分辨率 普通 %.4f 折 / 代理 %.4f 折（低于成本允许=%s；截止 %s，到期自动恢复标准价）" % (
            _promo["rates"].get("normal", 0.0) * 10, _promo["rates"].get("agent", 0.0) * 10,
            _promo.get("allow_below_cost"), _promo.get("until")))
    elif _promo.get("configured"):
        print("电信临时承诺价：未生效/已到期（until=%s），按标准价计算" % _promo.get("until"))
    for _c in _pre_changes[:10]:
        _fmt = lambda _v: ("%.4f" % _v) if isinstance(_v, (int, float)) else "—"
        print("  电信价格同步 %s %s %s: %s → %s（成本保底 %s）" % (
            _c[0], _c[1], _c[2], _fmt(_c[3]), _fmt(_c[4]), _fmt(_c[5])))
    if len(_pre_changes) > 10:
        print("  … 共 %d 项电信价格同步" % len(_pre_changes))
    opts = api.options()
    our_price = float(opts.get("Price") or 0)
    # 上游与本站「每个记账单位卖多少人民币」不同时折算：本站改人民币本位后 Price=1，conv 就是上游单价，
    # 于是 ratio × conv 直接得到人民币口径（本函数写入的倍率、价格、插件单价与闸门预估都是这个口径）
    conv = (up_price / our_price) if (up_price and our_price) else 1.0
    # 上游 tts_price（USD/字符）× 折算 = 成本人民币/字符；灵鲸规则：普通 = 成本 + 官方价×3%，代理 = 成本 + 官方价×1%
    global _TTS_RATES
    _TTS_RATES = {}
    for _e in pricing.get("data") or []:
        try:
            _tp = float(_e.get("tts_price") or 0)
        except (TypeError, ValueError):
            _tp = 0.0
        if _tp > 0 and _e.get("model_name"):
            _official = _tp * conv                # 官方原价（元/字符），不受 markup 影响
            _cost = _official * a.markup          # 本站成本（markup=1.0 时等于官方价）
            _TTS_RATES[_e["model_name"]] = {
                "cost": _cost, "official": _official,
                "normal": max(_cost + _official * PRICE_POINTS["regular"] / 100.0, _cost),
                "agent": max(_cost + _official * PRICE_POINTS["agent"] / 100.0, _cost),
            }
    print("上游 %s：%d 个模型、%d 条线路；上游 %.2f 元/单位，本站 %.2f 元/单位，折算 %.4f，加价 ×%.2f" % (
        status.get("system_name"), len(routes), sum(len(v) for v in routes.values()), up_price, our_price, conv, a.markup))

    model_ratio = json.loads(opts.get("ModelRatio") or "{}")
    completion = json.loads(opts.get("CompletionRatio") or "{}")
    audio_completion = json.loads(opts.get("AudioCompletionRatio") or "{}")
    cache = json.loads(opts.get("CacheRatio") or "{}")
    model_price = json.loads(opts.get("ModelPrice") or "{}")
    create_cache = json.loads(opts.get("CreateCacheRatio") or "{}")   # 缓存写入倍率（如 kimi 上游是 1，宿主默认 1.25）
    image_ratio = json.loads(opts.get("ImageRatio") or "{}")         # 输入图片 token 倍率（按 token 计费的生图，如 MiniMax-H3-Image）
    plugin_expr = json.loads(opts.get("billing_setting.plugin_billing_expr") or "{}")
    billing_mode = json.loads(opts.get("billing_setting.billing_mode") or "{}")
    orig_mode = dict(billing_mode)
    billing_expr = json.loads(opts.get("billing_setting.billing_expr") or "{}")
    try:
        blocklist = {m: set(v) for m, v in json.load(open(ROUTE_BLOCKLIST, encoding="utf-8")).items() if not m.startswith("_")}
    except (OSError, ValueError):
        blocklist = {}
    plugin_models = []
    tiered_models = []   # 走模型级 tiered_expr（按分辨率分档）的模型，要并进影子插件的模型清单
    image_tiered = []    # 按张分档的生图模型（也是模型级 tiered_expr，但不是任务模型，不进影子插件）

    estimates = {}   # 闸门按「单次请求预估花费（元）」和余额算能并发几个；没登记的按默认值（偏贵），小额余额会被误拦

    def put_est(name, r):
        if r.get("per_m_tiers"):
            # 分档 token 计费：宿主按「请求的秒数 × 分辨率」算 token 预扣（720p·5 秒 16:9 = 108,900 token，含 +1 帧），
            # 闸门按同一口径用最贵档估一次典型长请求，既不虚高拦小额，也不至于闸门放行后宿主报余额不足
            usd = 108900 * max(r["per_m_tiers"].values()) * conv * a.markup / 1e6
        elif r.get("tiers"):
            # 最低档 5 秒：闸门只按它判断「余额够不够再开一个并发」，单条到底扣多少由宿主按请求的时长 × 分辨率预扣；
            # 原来按最高档，可灵要余额 ≥¥9.7、超分 ≥¥16.5 才能提交，哪怕一条只要一两块
            usd = min(r["tiers"].values()) * 5 * conv * a.markup
        elif r.get("asr_sec") is not None:
            # 语音识别按秒：闸门并发预估按 5 分钟音频估一次
            usd = r["asr_sec"] * ASR_CAP_SECONDS * conv * a.markup
        elif r["quota_type"] == 1:
            usd = r["model_price"] * conv * a.markup
        elif r["kind"] in ("volc-seedance-video", "seedance-video"):
            usd = r["ratio"] * conv * a.markup * 108900 / 500000          # 720p·5 秒 16:9 = 108,900 token（含 +1 帧）
        elif r.get("image_ratio") is not None:
            # 按 token 计费的生图：一张 1024x1024 约输入 1.5k、输出 4096 token（2026-11-19 MiniMax-H3-Image 实测）
            usd = r["ratio"] * conv * a.markup * (1500 + 4096 * r["completion"]) / 500000
        else:
            usd = r["ratio"] * conv * a.markup * (2000 + 1000 * r["completion"]) / 500000   # 典型 2k 入 / 1k 出
        estimates[name] = round(max(usd, 0.0005), 6)

    def token_expr(yuan_per_m, video=None):
        """按输出分辨率分档的 token 计价表达式：yuan_per_m = {分辨率: 元/百万 token}。
        没写分辨率、或写了没登记的档，按最贵档计（宁多扣，完成后宿主按实际 tokens 结算）。
        u("tokens") 是上游回报的 completion_tokens，宿主用它做预扣与结算。
        video 给了（同样结构，「含视频输入」那套单价）：请求带参考视频时（内置豆包插件报 video_input=video）按它计，
        其余情况（含没报这个字段）按 yuan_per_m 计。"""
        fmt = lambda v: ("%.12f" % v).rstrip("0").rstrip(".")

        def chain(src, prefix):
            # 键兼容两种写法：灵鲸用 2160p，手工接入（extra_models.json）用 4k
            yuan = {TIER_EXPR_RES.get(k, k): v / 1e6 for k, v in src.items()
                    if v and TIER_EXPR_RES.get(k, k) in ("480p", "720p", "1080p", "4k")}
            if not yuan:
                return ""
            default = max(yuan, key=lambda x: yuan[x])
            expr = 'tier("%s%s", u("tokens") * %s)' % (prefix, default, fmt(yuan[default]))
            for res in reversed(["4k", "1080p", "720p", "480p"]):
                if res in yuan and res != default:
                    expr = 'u("resolution") == "%s" ? tier("%s%s", u("tokens") * %s) : (%s)' % (
                        res, prefix, res, fmt(yuan[res]), expr)
            return expr
        expr = chain(yuan_per_m, "")
        vexpr = chain(video or {}, "video_")
        if expr and vexpr:
            expr = 'u("video_input") == "video" ? (%s) : (%s)' % (vexpr, expr)
        if expr:
            # 2026-12-28：new-api 的「测试渠道」一律发一次极小的 /v1/chat/completions 并先跑计费表达式，
            # 此时没有视频用量事实 u("tokens") 是 nil，直接乘会报 model_price_error（所有 Seedance 视频渠道
            # 点测试都失败）。最外层加 nil 守卫：测试请求返回 0.0（预扣 0，不拦截后续流程）；
            # 真实视频请求一定带 tokens，结果与原来完全一致。内层 tier(...) 文本不变，audit_pricing 的正则照常匹配。
            expr = 'u("tokens") == nil ? 0.0 : (%s)' % expr
        return expr

    def image_expr(yuan_per_image, lanes=None, material=None):
        """按张分档的生图表达式：yuan_per_image = {档: 元/张}（档是 512P / 1K / 2K / 4K）。
        size 判为 1K / 2K 的，按「不低于该档的最低一档」计；其余（4K、没写、认不出）按最贵一档计。
        lanes = {"t2i": {...}, "i2i": {...}} 时再按有没有参考图分两套单价。fixed() 是按次固定价。
        material = {"extra": 参考图加价元/张, "free": 免费张数} 时，表达式不能用 image_count（用了宿主会把请求体
        过滤成只剩标量、param("image.#") 就拿不到参考图张数），改用 param("image.#") 计数（gjson 数组长度）
        并把「基础价 + 超出免费张数 × 加价」展开成固定价分支（fixed 定价只允许条件树 + 字面量）。"""
        fmt = lambda v: ("%.6f" % v).rstrip("0").rstrip(".")

        def tree(yuan, prefix):
            yuan = {k: round(v, 6) for k, v in yuan.items() if v}
            if not yuan:
                return ""
            top = max(yuan, key=lambda x: (yuan[x], IMAGE_RES_RANK.get(x, 9)))

            def at_least(cls):
                ok = [x for x in yuan if IMAGE_RES_RANK.get(x, 9) >= IMAGE_RES_RANK[cls]]
                return min(ok, key=lambda x: IMAGE_RES_RANK.get(x, 9)) if ok else top
            if material and not lanes:
                extra = float(material.get("extra") or 0)
                free = max(int(material.get("free") or 0), 0)
                max_refs = 10      # 灵鲸/Seedream 文档：image 1–10 张；超过按 10 张价兜底

                def leaf(res):
                    base_val = yuan[res]

                    def one(k):
                        val = round(base_val + max(k - free, 0) * extra, 6)
                        nm = "%s%s" % (prefix, res) + ("" if k == 0 else "_r%d" % k)
                        return 'tier("%s", fixed(%s))' % (nm, fmt(val))
                    expr_c = one(max_refs)
                    for k in range(max_refs - 1, free, -1):
                        expr_c = 'param("image.#") == %d ? %s : (%s)' % (k, one(k), expr_c)
                    base_leaf = one(0)
                    # gjson 的 image.# 在 image 是单个字符串（不是数组）时返回 nil，但上游同样按 1 张参考图收加价
                    # （seedream-5-5 无免费张数，单张字符串也必须收）；数组则按 param("image.#") 的张数走下面的分支
                    str_leaf = one(1) if free < 1 else base_leaf
                    return ('param("image") == nil ? %s : (param("image.#") == nil ? %s : '
                            '(param("image.#") <= %d ? %s : (%s)))') % (base_leaf, str_leaf, free, base_leaf, expr_c)
            else:
                leaf = lambda res: 'tier("%s%s", fixed(%s))' % (prefix, res, fmt(yuan[res]))
            # 兜底（没写 size、写 2K 或认不出）按 2K 档；明确要 4K（或高 > 2048）才按 4K；1K 档单列。三个条件互斥，同价的分支省掉
            base = at_least("2K")
            expr = leaf(base)
            for cls in ("4K", "1K"):
                res = at_least(cls)
                if yuan[res] != yuan[base]:
                    expr = "%s ? %s : (%s)" % (IMAGE_SIZE_COND[cls], leaf(res), expr)
            return expr
        if lanes and lanes.get("t2i") and lanes.get("i2i"):
            return "(%s ? (%s) : (%s)) * %s" % (IMAGE_I2I_COND, tree(lanes["i2i"], "i2i_"), tree(lanes["t2i"], "t2i_"), IMAGE_N_MUL)
        t = tree(yuan_per_image, "")
        if material and not lanes:
            return t if t else ""
        return "(%s) * image_count" % t if t else ""

    def req_tier_expr(r):
        """按输入长度分档的对话表达式（MiniMax-M3：≤512K 一档、更长一档）。上游价是人民币列表价 / 百万 token，乘线路折扣。
        上游写的 mode=progressive 是「整单落哪档就按哪档」还是累进没测出来，这里按整单计（长请求只会多收不会少收）。"""
        rt = r["req_tier"]
        k = rt["disc"] * a.markup * (1.0 if rt.get("currency") == "CNY" else conv)
        fmt = lambda v: ("%.9f" % v).rstrip("0").rstrip(".")
        tiers = sorted(rt["tiers"], key=lambda t: t["up_to"] or 10 ** 12)

        def leaf(t, name):
            pr = t["prices"]
            parts = ["p * %s" % fmt(float(pr.get("input") or 0) * k), "c * %s" % fmt(float(pr.get("output") or 0) * k)]
            if pr.get("cache_read"):
                parts.append("cr * %s" % fmt(float(pr["cache_read"]) * k))
            if pr.get("cache_write"):
                parts.append("cc * %s" % fmt(float(pr["cache_write"]) * k))
            return 'tier("%s", %s)' % (name, " + ".join(parts))
        expr = leaf(tiers[-1], "gt_%d" % (tiers[-2]["up_to"] if len(tiers) > 1 else 0))
        for t in reversed(tiers[:-1]):
            expr = "len <= %d ? %s : (%s)" % (t["up_to"], leaf(t, "le_%d" % t["up_to"]), expr)
        return expr

    def video_expr(r):
        """按秒计价表达式：u("video_seconds") × 分辨率单价；没登记的分辨率按最高档计（宁多扣，完成后按实际结算）。
        拆了「文生/图生」与「视频生视频」的（tiers_lane），插件报 video_src=none 才按文生/图生价，没报按视频生视频价。
        有参考素材价的（material）再加：超出免费张数的参考图 × 单价 + 输入视频秒数 × 单价（插件从上游回报的 usage 里取）。"""
        k = conv * a.markup

        def table(src):
            tiers = {res: round(usd * k, 6) for res, usd in src.items()}
            expr = "%s" % round(max(tiers.values()), 6)       # 没登记 / 没写的分辨率按最高档
            for res in reversed(RES_KEYS):
                if res in tiers:
                    expr = 'u("video_resolution") == "%s" ? %s : (%s)' % (res, tiers[res], expr)
            return expr

        def audio_sw(st):
            expr = table(st["off"])
            if st.get("on"):
                expr = 'u("video_audio") == "on" ? (%s) : (%s)' % (table(st["on"]), expr)
            return expr
        b_lane = r.get("billing_tiers_lane") if r.get("billing_tiers_lane") is not None else r.get("tiers_lane")
        b_tiers = r.get("billing_tiers") if r.get("billing_tiers") is not None else r["tiers"]
        b_audio = r.get("billing_tiers_audio") if r.get("billing_tiers_audio") is not None else r.get("tiers_audio")
        if b_lane:
            per_sec = 'u("video_src") == "none" ? (%s) : (%s)' % (audio_sw(b_lane["none"]), audio_sw(b_lane["video"]))
        else:
            per_sec = audio_sw({"off": b_tiers, "on": b_audio})
        body = 'u("video_seconds") * (%s)' % per_sec
        m = r.get("billing_material") or r.get("material")
        if m:
            # 参考图加价：有 free_by_res / img_by_res 时按输出分辨率分支（回退线路价格不同，如 MiniMax-H3 qy2 2K -> hx5）
            img_map = m.get("img_by_res") or {}
            free_map = m.get("free_by_res") or {}
            if not img_map and m.get("img"):
                img_map = {res: m["img"] for res in (b_tiers or {})}
            img_pairs = {}
            for res, v in (img_map or {}).items():
                try:
                    rate = round(float(v or 0) * k, 6)
                except (TypeError, ValueError):
                    rate = 0.0
                try:
                    free_n = int(free_map.get(res, m.get("free", 0)) or 0)
                except (TypeError, ValueError):
                    free_n = 0
                img_pairs[res] = (free_n, rate)
            if img_pairs:
                def img_term(pair):
                    free_n, rate = pair
                    return '(u("video_in_images") > %d ? u("video_in_images") - %d : 0) * %s' % (free_n, free_n, rate)
                uniq = set(img_pairs.values())
                if len(uniq) == 1:
                    f0, r0 = next(iter(uniq))
                    if r0:
                        body += ' + ' + img_term((f0, r0))
                elif any(r for _, r in uniq):
                    default_pair = max(img_pairs.values(), key=lambda t: (t[1], -t[0]))
                    expr = img_term(default_pair)
                    for res in reversed(RES_KEYS):
                        if res in img_pairs:
                            expr = 'u("video_resolution") == "%s" ? (%s) : (%s)' % (res, img_term(img_pairs[res]), expr)
                    body += ' + (%s)' % expr
            # 输入视频秒数：按 output 分辨率分档（upstream 的 input_video 价目是按 resolution 分的）
            vin_map = m.get("vin_by_res") or {}
            if vin_map:
                vin_pairs = {}
                for res, v in vin_map.items():
                    try:
                        vin_pairs[res] = round(float(v or 0) * k, 6)
                    except (TypeError, ValueError):
                        vin_pairs[res] = 0.0
                if any(vin_pairs.values()):
                    vals = set(vin_pairs.values())
                    if len(vals) == 1:
                        body += ' + u("video_in_seconds") * %s' % next(iter(vals))
                    else:
                        expr = str(max(vin_pairs.values()))
                        for res in reversed(RES_KEYS):
                            if res in vin_pairs:
                                expr = 'u("video_resolution") == "%s" ? %s : (%s)' % (res, vin_pairs[res], expr)
                        body += ' + u("video_in_seconds") * (%s)' % expr
            elif m.get("vin"):
                body += ' + u("video_in_seconds") * %s' % round(float(m["vin"]) * k, 6)
        return 'tier("base", %s)' % body

    def put_price(name, r):
        if r.get("img_tiers"):
            # 生图：按张 × 分辨率档（Vidu 再分文生图 / 图生图）计价（模型级 tiered_expr，fixed 按次价），
            # 不进影子插件（它只给任务模型声明用量）
            kk = conv * a.markup
            lanes = {ln: {res: usd * kk for res, usd in t.items()} for ln, t in (r.get("img_lanes") or {}).items()} or None
            im = r.get("img_material")
            mat_arg = {"extra": float(im["usd"]) * kk, "free": int(im.get("free") or 0)} if im and im.get("usd") else None
            expr = image_expr({res: usd * kk for res, usd in r["img_tiers"].items()}, lanes, material=mat_arg)
            if expr:
                billing_expr[name] = expr
                billing_mode[name] = "tiered_expr"
                image_tiered.append(name)
                model_ratio.pop(name, None)
                model_price.pop(name, None)
                return
        if r.get("per_m_tiers"):
            # 按输出分辨率分档计价（模型级 tiered_expr）：上游 Seedance 按分辨率给不同 token 单价，
            # 单倍率只能取一档，1080p 那档就亏、480p 那档又多收。表达式返回「元」= 元/M ÷ 1e6 × tokens
            expr = token_expr({res: usd * conv * a.markup for res, usd in r["per_m_tiers"].items()},
                              {res: usd * conv * a.markup for res, usd in (r.get("per_m_tiers_video") or {}).items()})
            if expr:
                billing_expr[name] = expr
                billing_mode[name] = "tiered_expr"
                tiered_models.append(name)
                model_ratio.pop(name, None)
                model_price.pop(name, None)
                return
        if r.get("tiers"):
            plugin_expr["%s::%s" % (PLUGIN_KEY, name)] = video_expr(r)
            plugin_models.append(name)
            model_ratio.pop(name, None)
            model_price.pop(name, None)
            # /v1/models 只列有倍率、价格或 tiered_expr 的模型，插件表达式不算，所以按秒视频不在列表里（调用不受影响）。
            # 想靠模型级 tiered_expr 让它列出来行不通：保存时宿主按「声明该模型的内置插件」校验用量键，
            # MiniMax-H3 被内置海螺插件声明、没有 video_seconds，整项选项被拒（2026-11-08 实测）
            return
        if r.get("req_tier"):
            # 按输入长度分档的对话模型（模型级 tiered_expr）
            billing_expr[name] = req_tier_expr(r)
            billing_mode[name] = "tiered_expr"
            image_tiered.append(name)
            model_ratio.pop(name, None)
            model_price.pop(name, None)
            return
        if r.get("asr_sec") is not None:
            # 语音识别按秒：new-api 音频转写按 prompt_tokens = ceil(秒)/60×1000 计费（上游无 usage 时用上传文件时长估算），
            # 1 个 token 单价 = model_ratio/500000 元 → 每秒价 = model_ratio/30000 元；据此反推 model_ratio。
            model_ratio[name] = round(float(r["asr_sec"]) * conv * a.markup * 30000, 9)
            completion[name] = 0
            model_price.pop(name, None)
            if name in billing_mode or name in billing_expr:
                billing_mode.pop(name, None)
                billing_expr.pop(name, None)
            return
        if r.get("create_cache") is not None:
            create_cache[name] = round(float(r["create_cache"]), 9)
        if r.get("image_ratio") is not None:
            image_ratio[name] = round(float(r["image_ratio"]), 9)
        if name in billing_mode or name in billing_expr:   # 以前分档、现在回到单价的模型，清掉分档配置
            billing_mode.pop(name, None)
            billing_expr.pop(name, None)
        if r["quota_type"] == 1:
            model_price[name] = round(r["model_price"] * conv * a.markup, 6)
            model_ratio.pop(name, None)
        else:
            model_ratio[name] = round(r["ratio"] * conv * a.markup, 6)
            completion[name] = round(r["completion"], 6)
            if r["cache"] is not None:
                cache[name] = round(float(r["cache"]), 6)
            model_price.pop(name, None)

    agent_models = set()   # 有代理价的模型名（不带后缀）：闸门对 agent 分组用户把这些名字换成「名字~agent」
    # 手工接入的模型：闸门预估（余额够不够再开一个并发）按 extra_models.json 登记的数写；
    # 登记了 per_m_tiers（人民币/百万 token）的还写分档计费表达式（上游没有定价接口，数字人工维护）
    for x in load_extra_models():
        rt0 = x.get("route") or {}
        t = rt0.get("per_m_tiers") or {}
        tv = rt0.get("per_m_tiers_video") or {}
        at, atv = rt0.get("agent_per_m_tiers") or t, rt0.get("agent_per_m_tiers_video") or tv
        # aliases：同一个模型的别名（如首页详情里显示的「模型/线路」写法 doubao-seedance-2-0-260128/yys），
        # 计价、闸门预估、影子插件声明都和本名一样；渠道那边要同时列出别名并把别名映射回上游名（见 ops/yys_channels.py）
        names = [x["name"]] + [n for n in x.get("aliases") or [] if n]
        if x.get("kind") == "tts":
            info = _TTS_RATES.get(x.get("name"))
            if info:
                # new-api /v1/audio/speech 按 prompt 字符数 × ModelRatio/500000 计费（1 字符 1 token）：
                # 0.0003 元/字符 = ModelRatio 150；普通 +3 点 = 0.000309 → 154.5，代理 +1 点 → 151.5
                for nm, val in ((x["name"], info["normal"]), (agent_name(x["name"]), info["agent"])):
                    model_ratio[nm] = round(float(val) * 500000, 6)
                    completion[nm] = 0
                    audio_completion[nm] = 0
                    model_price.pop(nm, None)
                    billing_mode.pop(nm, None)
                    billing_expr.pop(nm, None)
                agent_models.add(x["name"])
        if t:
            expr = token_expr({k: float(v) for k, v in t.items()}, {k: float(v) for k, v in tv.items()})
            aexpr = token_expr({k: float(v) for k, v in at.items()}, {k: float(v) for k, v in atv.items()})
            for n, ex in [(n, expr) for n in names] + [(agent_name(n), aexpr) for n in names]:
                if not ex:
                    continue
                billing_expr[n] = ex
                billing_mode[n] = "tiered_expr"
                tiered_models.append(n)
                model_ratio.pop(n, None)
                model_price.pop(n, None)
            if aexpr:
                agent_models.update(names)
        for n in names:
            if x.get("est") is not None and n not in estimates:
                estimates[n] = round(float(x["est"]), 6)
        # 改名前的旧名（闸门把它们换成新名再转发）：渠道和定价里都不再有，清掉残留的计价配置。
        # 切换过渡期（SYNC_KEEP_LEGACY=1：渠道里还挂着旧名、闸门还没上线换名）保留旧名的计价和影子插件声明
        for n in x.get("legacy") or []:
            if os.environ.get("SYNC_KEEP_LEGACY"):
                # 旧名按新价计（过渡期旧闸门还把旧名原样转给宿主，旧表达式是改价前的，2026-11-20 审查 M3）
                if t and expr:
                    billing_expr[n] = expr
                    billing_mode[n] = "tiered_expr"
                    tiered_models.append(n)
                continue
            for dct in (billing_expr, billing_mode, model_ratio, model_price, completion, cache):
                dct.pop(n, None)
                dct.pop(agent_name(n), None)

    # 闸门的视频参数规则（estimates.json 的 video_params）：按 token 计费的 Seedance 每个模型 / 线路能写哪些分辨率。
    # 线路名也按整个模型的并集登记（灵鲸会把某线路不支持的档换到支持的线路出片，按线路单独拦会误拒）。
    # 灵鲸线路只挪参数、不补默认值（fill=false，默认值没实测）；手工接入的运营商线路按 extra_models.json 的 gate 字段
    order = [TIER_EXPR_RES[k] for k in RES_KEYS if k in TIER_EXPR_RES]
    video_params = {}
    for m, rs in routes.items():
        if rs[0]["kind"] not in ("volc-seedance-video", "seedance-video"):
            continue
        res = {TIER_EXPR_RES[k] for r in rs for k in (r.get("per_m_tiers") or {}) if k in TIER_EXPR_RES}
        if res:
            entry = {"res": [x for x in order if x in res], "fill": False}
            video_params[m] = entry
            for r in rs:
                video_params["%s/%s" % (m, r["slug"])] = entry
    for x in load_extra_models():
        t = (x.get("route") or {}).get("per_m_tiers") or {}
        if not t:
            continue
        g = x.get("gate") or {}
        entry = {"res": [x2 for x2 in order if x2 in {TIER_EXPR_RES.get(k, k) for k in t}], "fill": bool(g.get("fill")),
                 "dur": int(g.get("default_duration") or 0), "note": g.get("note") or ""}
        if "draft" in g:   # 样片模式（draft）是否支持；不写 = 闸门沿用内置表
            entry["draft"] = bool(g["draft"])
        if g.get("output_format"):   # 顶层 output_format 挪进 metadata（支持 mov、不支持样片的模型，如 2.5-flash）
            entry["output_format"] = True
        for n in [x["name"]] + [a2 for a2 in x.get("aliases") or [] if a2]:
            video_params[n] = entry

    def plan(rs, m):
        """一个模型的各线路：自动路由按最便宜那条计价，返回 (最便宜线路, {slug: (排名, 是否进自动路由)})。
        不超过「最便宜价 × 加价」的线路才进自动路由（否则按最便宜计价会亏）。"""
        blocked = blocklist.get(m, set())
        pool = [r for r in rs if r["slug"] not in blocked] or rs   # 全被拉黑就不拉黑（总得有线路）
        cheapest = pool[0]
        limit_in = cheapest["ratio"] * a.markup
        limit_all = cost_of(cheapest) * a.markup
        out = {}
        for rank, r in enumerate(rs):
            if r.get("tiers"):
                # 按秒视频：最便宜线路有的每一档，这条线路都不能超过「该档最低价 × 加价」，且不能多出最便宜线路没有的档
                in_auto = all(
                    set(rt) <= set(ct) and all(rt[k] <= ct[k] * a.markup + 1e-12 for k in rt)
                    for rt, ct in ((r["tiers"], cheapest["tiers"]),
                                   (r.get("tiers_audio") or r["tiers"], cheapest.get("tiers_audio") or cheapest["tiers"])))
            else:
                in_auto = cost_of(r) <= limit_all + 1e-12 and (r["quota_type"] == 1 or r["ratio"] <= limit_in + 1e-12)
            if pool is not rs and r["slug"] in blocked:
                in_auto = False
            r["in_auto"] = in_auto
            out[r["slug"]] = (rank, in_auto)
        return cheapest, out

    wanted = {}   # 渠道名 → 渠道
    summary = []
    for m, rs in sorted(routes.items()):
        cheapest, reg = plan(rs, m)
        put_price(m, cheapest)                                  # 自动路由按最便宜那条计价
        put_est(m, cheapest)
        # 代理价：同一批线路按代理单价重新排序、选自动路由（代理价比普通价低，能进自动路由的线路可能更少）
        ars = aroutes.get(m) or []
        acheapest, agt = plan(ars, m) if ars else (None, {})
        if acheapest is not None:
            put_price(agent_name(m), acheapest)
            agent_models.add(m)
            for r in ars:
                put_price(agent_name("%s/%s" % (m, r["slug"])), r)
                agent_models.add("%s/%s" % (m, r["slug"]))
        n = len(rs)
        auto = 0
        for r in rs:
            rank, in_auto = reg[r["slug"]]
            pinned = "%s/%s" % (m, r["slug"])
            put_price(pinned, r)
            put_est(pinned, r)
            models = [pinned] + ([m] if in_auto else [])
            auto += in_auto
            name = "%s·%s·%s" % (label, m, r["slug"])
            # 灵鲸 type45（Seedance 按 token 视频）渠道走闸门转接（gate:8082）：只拦渠道测试的 /api/v3/chat/completions，
            # 用上游 /v1/models 零成本校验后回测试成功；其余请求原样转发到 tokease.cn（2026-12-28）。其它渠道仍直连 up。
            ctype = CHANNEL_TYPE.get(r["kind"], 1)
            ch_base = a.video_shim_base if (a.tag == "tokease" and ctype == 45 and a.video_shim_base) else up
            base = {
                "type": ctype, "key": key, "base_url": ch_base, "weight": 1, "tag": a.tag,
                "remark": "%s %s %s" % (r["supplier"], r["slug"], ("%sms" % r["latency_ms"]) if r["latency_ms"] else ""),
            }
            if r["kind"] == "plugin-video":
                base["setting"] = json.dumps({"task_plugin_key": PLUGIN_KEY})
            wanted[name] = dict(base, name=name, models=",".join(models), group="default", priority=n - rank,
                                model_mapping=json.dumps({m: pinned}, ensure_ascii=False) if in_auto else "")
            # 孪生渠道：只在 agent 分组可用（普通客户的令牌看不到），同一把上游 key。
            # 带后缀的名字按代理价计；同时保留原名（按普通价），闸门没换名的写法（如 Gemini 路径）代理照样能用
            if r["slug"] in agt:
                arank, ain_auto = agt[r["slug"]]
                amodels = models + [agent_name(pinned)] + ([agent_name(m)] if ain_auto else [])
                amap = {agent_name(pinned): pinned}
                if in_auto:
                    amap[m] = pinned
                if ain_auto:
                    amap[agent_name(m)] = pinned
                wanted[name + "·代理"] = dict(base, name=name + "·代理", models=",".join(amodels), group=AGENT_GROUP,
                                             priority=n - arank, model_mapping=json.dumps(amap, ensure_ascii=False))
        summary.append((m, n, auto, cheapest["slug"]))

    if key_fp_missing and any(c.get("tag") == a.tag for c in existing.values()):
        # 指纹文件被删/恢复演练后：不能假定 key 没变，按换 key 处理强制回写一次
        key_changed = True
        print("! 没有 key 指纹文件但有现存渠道，本次按换 key 处理强制回写")

    # 2026-12-29：控制台里复制渠道手工新增的运营商（yys）Seedance 模型，可能还没写进 extra_models.json。
    # 这些模型的渠道、映射已经建好，但没进 seedance-tier 影子插件的用量声明时，管理员在「模型定价」保存
    # tiered_expr 会被 new-api 拒绝（expression references usage keys ... but the model has no task plugin
    # usage schema）。这里把 yys 渠道（含 /yys、~agent 变体，看 models 与 model_mapping 的键）里所有
    # Seedance 模型名并进声明清单；旧名（extra_models.legacy）和内置插件已声明的名字下面照常排除/忽略。
    _legacy_names = {n for x in load_extra_models() for n in (x.get("legacy") or [])}
    _auto_tiered = {}
    for _c in existing.values():
        _cname = str(_c.get("name") or "")
        _ctag = str(_c.get("tag") or "")
        if _ctag != "yys" and "yys" not in _cname and "运营商" not in _cname:
            continue
        _names = {m.strip() for m in str(_c.get("models") or "").split(",") if m.strip()}
        try:
            _mm = json.loads(_c.get("model_mapping") or "{}")
            if isinstance(_mm, dict):
                _names.update(str(k).strip() for k in _mm if str(k).strip())
        except ValueError:
            pass
        for _m in _names:
            if not _m.lower().startswith("doubao-seedance-"):
                continue
            _variants = [_m] if _m.endswith(AGENT_SUFFIX) else [_m, _m + AGENT_SUFFIX]
            for _v in _variants:
                _base = _v[:-len(AGENT_SUFFIX)] if _v.endswith(AGENT_SUFFIX) else _v
                if _v not in _legacy_names and _base not in _legacy_names:
                    _auto_tiered.setdefault(_v.lower(), _v)   # 按小写去重（插件模型清单大小写唯一）
    if _auto_tiered:
        _add = sorted(_auto_tiered.values())
        _new_d = sorted(set(_add) - set(tiered_models))
        if _new_d:
            print("运营商渠道里的 Seedance 模型并入用量声明：%s" % ", ".join(_new_d))
        tiered_models.extend(_add)

    if plugin_models and not a.dry_run:
        ensure_plugin(api, sorted(set(plugin_models)))
    if tiered_models and not a.dry_run:
        # 影子插件只声明用量字段，让模型级 tiered_expr 通过保存校验；必须在写 billing_expr 之前装好。
        # 内置插件已经声明了的官方型号名（如运营商线路改用的 doubao-seedance-2-0-260128，内置豆包插件认它）不再重复声明
        try:
            declared = {mm for p in api.call("GET", "/api/plugin/task") or []
                        if (p.get("meta") or {}).get("key") != TIER_PLUGIN_KEY and p.get("enabled") is not False
                        for mm in (p.get("meta") or {}).get("models") or []}
        except relayctl.ApiError as e:
            declared = None   # 取不到插件列表就不动影子插件（按空集合会把内置插件已声明的官方名重复声明）
            print("! 插件列表取不到，影子插件这次不更新：%s" % e)
        if declared is not None:
            ensure_plugin(api, sorted(set(tiered_models) - declared), key=TIER_PLUGIN_KEY, src_path=TIER_PLUGIN_SRC)
    if not a.dry_run:
        release_claims(api, {m for m, rs in routes.items() if rs[0]["kind"] in ("image", "asr")})

    created = updated = disabled = enabled = unchanged = 0
    # 安全阀：上游定价接口偶尔会一次少返回大量线路（改版 / 灰度 / 限流），按「上游下架」去禁用会把
    # 自动路由和模型广场大面积打掉。线路数低于现有启用数的 --min-route-retention 时只更新、不禁用。
    tag_live = [c for c in existing.values() if c.get("tag") == a.tag and c.get("status") == 1]
    skip_disable = (not a.allow_mass_disable and bool(tag_live)
                    and len(wanted) < len(tag_live) * a.min_route_retention)
    if skip_disable:
        print("! 上游返回线路数骤降：本次 %d 条、本站现有 %d 条（低于 %.0f%%），跳过「下架禁用」；"
              "确认上游确实下架了大批线路后，用 --allow-mass-disable 重跑" %
              (len(wanted), len(tag_live), a.min_route_retention * 100))
    # 本脚本因「上游下架」停用的渠道 ID（上游重新上架时只恢复这些）
    sd_path = os.path.join(relayctl.ROOT, "reports", "sync-disabled-%s.json" % a.tag)
    try:
        sync_disabled = set(json.load(open(sd_path, encoding="utf-8")))
    except (OSError, ValueError):
        sync_disabled = set()
    for name, body in wanted.items():
        cur = existing.get(name)
        if a.dry_run:
            continue
        if cur:
            if not (a.force_channel_updates or key_changed) and channel_same(cur, body):
                unchanged += 1
            else:
                body2 = dict(body, id=cur["id"])
                api.call("PUT", "/api/channel/", body2)
                updated += 1
            if cur.get("status") == 2 and cur["id"] in sync_disabled:
                # 以前上游下架时本脚本把它禁用了，现在上游又列出来：重新启用，不然这条线路一直调不通
                # （2026-11-19 发现 kimi-k3.1-pro/wcy、qwen4-max/al25 上游重新上架后一直是禁用）。PUT 不收 status，单独改。
                # 只恢复本脚本禁用的（记在 SYNC_DISABLED 文件里）：管理员手动停的渠道 status 也是 2、原因同样是 manual operation，分不出来
                try:
                    api.call("POST", "/api/channel/%d/status" % cur["id"], {"status": 1})
                    enabled += 1
                    sync_disabled.discard(cur["id"])
                    print("重新启用渠道 %s（上游重新上架）" % name)
                except relayctl.ApiError as e:
                    print("! 渠道 %s 没重新启用：%s" % (name, e))
            elif cur.get("status") != 1:
                print("! 渠道 %s 上游有这条线路，但本站渠道是停用状态（status=%s，不是本脚本停的，不自动启用）" % (name, cur.get("status")))
        else:
            api.call("POST", "/api/channel/", {"mode": "single", "channel": dict(body, status=1)})
            created += 1
    for name, c in existing.items():
        if c.get("tag") == a.tag and name not in wanted and c.get("status") == 1 and not a.dry_run and not skip_disable:
            cm = {m.strip() for m in (c.get("models") or "").split(",") if m.strip()}
            cm_base = {m.split("/")[0].replace("~agent", "") for m in cm if m}
            if cm_base & PRICE_MISSING_MODELS:
                print("! 渠道 %s 对应模型本次缺价格，保留启用状态（不当作上游下架）" % name)
                continue
            # 上游下架的线路：禁用，不删（保留历史日志关联）。rc.46 没有 batch/disable，单条改状态
            try:
                api.call("POST", "/api/channel/%d/status" % c["id"], {"status": 2})
                disabled += 1
                sync_disabled.add(c["id"])
            except relayctl.ApiError as e:
                print("! 渠道 %s 没禁用：%s" % (name, e))

    new_opts = {
        # 分档配置先写：apply 是逐项 PUT，万一某个表达式被拒，ModelRatio 还是旧的单价，不至于模型没价可计。
        # billing_expr 必须排在 billing_mode 前：先写 mode 会因「缺表达式」被整项拒绝
        "billing_setting.plugin_billing_expr": plugin_expr,
        "billing_setting.billing_expr": billing_expr,
        "billing_setting.billing_mode": billing_mode,
        "ModelRatio": model_ratio, "CompletionRatio": completion, "CacheRatio": cache, "CreateCacheRatio": create_cache,
        "ImageRatio": image_ratio, "AudioCompletionRatio": audio_completion,
        "ModelPrice": model_price, "RetryTimes": a.retry}
    # 代理分组：倍率 1（代理价已经写在「模型名~agent」的单价里，分组不再打折）
    try:
        group_ratio = json.loads(opts.get("GroupRatio") or "{}") or {"default": 1, "vip": 1}
    except ValueError:
        group_ratio = {"default": 1, "vip": 1}
    if group_ratio.get(AGENT_GROUP) != 1:
        group_ratio[AGENT_GROUP] = 1
        new_opts["GroupRatio"] = group_ratio
    if a.dry_run:
        for m, n, auto, slug in summary[:40]:
            print("  %-34s 线路 %2d 条，进自动路由 %2d 条，最便宜 %s" % (m, n, auto, slug))
        print("  分档计费 %d 个模型（tiered_expr），按张分档生图 %d 个，按秒插件 %d 个；代理价 %d 个模型名，孪生渠道 %d 个" % (
            len(set(tiered_models)), len(set(image_tiered)), len(set(plugin_models)), len(agent_models),
            sum(1 for w in wanted.values() if w.get("group") == AGENT_GROUP)))
        show = [m for m in ("Seedance 2.0", "doubao-seedance-2-0-260128", "doubao-seedance-2-5-260628") if m in billing_expr]
        show += [agent_name(m) for m in show if agent_name(m) in billing_expr]
        for m in show + sorted(set(image_tiered)):
            print("  expr[%s] = %s" % (m, billing_expr.get(m)))
            print("  est [%s] = %s" % (m, estimates.get(m)))
        for m in sorted(set(plugin_models)):
            if "chaofen" in m:
                print("  plugin_expr[%s] = %s" % (m, plugin_expr.get("%s::%s" % (PLUGIN_KEY, m))))
        if os.environ.get("SYNC_DUMP"):
            # 排查用：把将写入的计价配置整份落到文件（只在 dry-run 时）
            json.dump({k: new_opts[k] for k in new_opts if k != "RetryTimes"} | {"estimates": estimates, "video_params": video_params,
                                                                                 "agent_models": sorted(agent_models),
                                                                                 "channels": {k: {kk: vv for kk, vv in w.items() if kk != "key"}
                                                                                              for k, w in wanted.items()}},
                      open(os.environ["SYNC_DUMP"], "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=str)
            if os.environ.get("SYNC_DUMP_CATALOG"):
                # 同时把两份目录写到 dry-run 指定的位置（不覆盖线上目录），核对首页价格用
                write_catalog(routes, pricing, up_price, a.markup, a.retry, out_path=os.environ["SYNC_DUMP_CATALOG"])
                write_catalog(aroutes, pricing, up_price, a.markup, a.retry, out_path=os.environ["SYNC_DUMP_CATALOG"] + ".agent", agent=True)
        print("[dry-run] 将建/改 %d 个渠道，写 %d 个模型价格" % (len(wanted), len(model_ratio) + len(model_price)))
        return
    if not a.dry_run:
        with open(sd_path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(sorted(sync_disabled), f)
        os.replace(sd_path + ".tmp", sd_path)
    # 这次去掉的分档模型（如改名前的旧名）：先把它们从 billing_mode 里摘掉再写 billing_expr，
    # 否则 billing_mode 里还标着 tiered_expr、表达式却没了，宿主报「billing expression is required」整项拒绝（2026-11-20 踩过）
    dropped = {k for k, v in orig_mode.items() if v == "tiered_expr" and k not in billing_expr}
    if dropped:
        api.apply({"billing_setting.billing_mode": {k: v for k, v in orig_mode.items() if k not in dropped}})
        print("先摘掉 %d 个不再分档计价的模型：%s" % (len(dropped), "、".join(sorted(dropped)[:8])))
    api.apply(new_opts)
    if not a.dry_run:
        # 渠道 + 价格已成功应用，先把 key 指纹落盘：之后即使展示产物失败、price_watch 反复重试，
        # 也不会因为「指纹缺失」每轮都强制回写 468 条渠道（2026-11-30 复核 P3-A）。
        try:
            tmp = key_fp_path + ".tmp.%d" % os.getpid()
            with open(tmp, "w", encoding="ascii") as f:
                f.write(key_fp + "\n")
            os.replace(tmp, key_fp_path)
        except OSError as e:
            print("! key 指纹未更新：%s" % e)
    # 展示产物（模型元数据 / 两个 catalog / 闸门预估表）任一失败都不更新 digest，
    # 让 ops/price_watch.sh 下一轮重试；否则价格已生效、首页/预估表却可能一直陈旧（2026-11-30 独立审核 P2）。
    artifacts_ok = True
    try:
        sync_model_meta(api, routes, pricing)
    except relayctl.ApiError as e:  # 元数据只影响展示
        artifacts_ok = False
        print("! 模型元数据没同步：%s" % e)
    try:
        write_catalog(routes, pricing, up_price, a.markup, a.retry)
    except Exception as e:  # noqa: BLE001  首页目录生成失败不影响计费与渠道
        artifacts_ok = False
        print("! 首页模型目录没生成：%s" % e)
    try:
        # 代理价目录：不放 dist（www 整目录公开），放 monitor 的数据目录，monitor 只给 agent 分组的登录用户
        write_catalog(aroutes, pricing, up_price, a.markup, a.retry, out_path=AGENT_CATALOG, agent=True)
    except Exception as e:  # noqa: BLE001
        artifacts_ok = False
        print("! 代理价目录没生成：%s" % e)
    # 闸门预估表（闸门按文件修改时间热加载，不用重启）
    est_path = os.path.join(relayctl.ROOT, "deploy", "gate", "estimates.json")
    try:
        est = json.load(open(est_path, encoding="utf-8"))
        est.setdefault("models", {}).update(estimates)
        est["video_params"] = video_params
        # 代理价：agent 分组用户请求这些模型时，闸门把模型名换成「名字 + 后缀」（见 deploy/gate/agent.go）
        est["agent"] = {"group": AGENT_GROUP, "suffix": AGENT_SUFFIX, "models": sorted(agent_models)}
        # 原地写：compose 是单文件挂载，换 inode（os.replace）容器里就看不到新内容
        text = json.dumps(est, ensure_ascii=False, indent=2, sort_keys=True)
        with open(est_path, "r+", encoding="utf-8") as f:
            f.seek(0); f.write(text); f.truncate()
        print("闸门预估表：登记 %d 个模型，视频参数规则 %d 个" % (len(estimates), len(video_params)))
    except (OSError, ValueError) as e:
        artifacts_ok = False
        print("! 闸门预估表没更新：%s" % e)
    print("渠道：新建 %d、更新 %d、未变 %d、重新启用 %d、禁用下架 %d；价格已写入；自动路由失败重试 %d 次" % (
        created, updated, unchanged, enabled, disabled, a.retry))
    json.dump({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "upstream": up, "markup": a.markup,
               "channels": {"created": created, "updated": updated, "unchanged": unchanged,
                            "enabled": enabled, "disabled": disabled},
               "models": [{"model": m, "routes": n, "auto": auto, "cheapest": slug} for m, n, auto, slug in summary]},
              open(os.path.join(relayctl.ROOT, "reports", "sync-%s.json" % a.tag), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    if not a.dry_run and not artifacts_ok:
        # 写一个失败哨兵：即使 digest 文件里原本就是当前上游摘要（例如每小时兜底同步时失败），
        # ops/price_watch.sh 也会认为「不一致」并在下一轮重试，直到产物补齐。
        digest_path = os.path.join(relayctl.ROOT, "deploy", "data", "sync_digest.txt")
        try:
            tmp = digest_path + ".tmp.%d" % os.getpid()
            with open(tmp, "w", encoding="ascii") as f:
                f.write("artifacts-failed\n")
            os.replace(tmp, digest_path)
        except OSError as e:
            print("! digest 失败哨兵没写入：%s" % e)
        print("! 展示产物/预估表写入有失败：已写失败哨兵，下一轮探测会重试")
        raise SystemExit(1)
    if not a.dry_run:
        # 记下本次实际用于定价的价目快照摘要：ops/price_watch.sh 每 2 分钟比对，变化时才再跑全量同步
        try:
            import watch_upstream
            d = watch_upstream.digest(pricing)
            p = os.path.join(relayctl.ROOT, "deploy", "data", "sync_digest.txt")
            tmp = p + ".tmp.%d" % os.getpid()
            with open(tmp, "w", encoding="ascii") as f:
                f.write(d + "\n")
            os.replace(tmp, p)
        except Exception as e:  # noqa: BLE001 - digest 只影响探测频率，不能影响同步结果
            print("! digest 未更新：%s" % e)


if __name__ == "__main__":
    main()
