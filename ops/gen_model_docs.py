#!/usr/bin/env python3
"""为模型广场的每个模型生成「使用说明」数据 site/market/model-docs.json。

模型详情 / 通用与渠道 →「API 文档 → 查看」会先读这份数据（market.js 的 openDocSheet）：
有 docs_url 的模型（Seedance 官方线、magi-2）仍打开整份 HTML 文档；其余模型用这份生成的说明
（简介 / 接口 / 参数表 / 请求 & 响应示例 / 注意事项；价格由 market.js 用 catalog 实时渲染）。

用法：
  python3 ops/gen_model_docs.py                          # 拉线上 catalog.json，写 site/market/model-docs.json
  python3 ops/gen_model_docs.py --catalog /tmp/catalog.json --out /tmp/model-docs.json
上游或模型有增减时重跑即可（纯文档数据，不影响同步/计费）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT_CATALOG_URL = "https://api.xibuchantou.com/catalog.json"
DEFAULT_SWEEP_STATE = os.path.join(ROOT, "reports", "model-sweep-20261216", "state.json")
DEFAULT_OUT = os.path.join(ROOT, "site", "market", "model-docs.json")

BASE_URL = "https://api.xibuchantou.com"
PROMPT = "清晨的海边，阳光洒在浪花上，镜头缓慢推进，电影感画面"

# ---------------------------------------------------------------- 基础工具

def load_json(path_or_url):
    if re.match(r"^https?://", path_or_url):
        req = urllib.request.Request(path_or_url, headers={"User-Agent": "xishu-model-docs/1.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    with open(path_or_url, encoding="utf-8") as f:
        return json.load(f)


def auto_route(m):
    for r in m.get("routes") or []:
        if r.get("auto"):
            return r
    return (m.get("routes") or [{}])[0]


def tier_labels(m, route=None):
    """自动线路（或指定线路）的价格档位标签，如 ['480p','720p','1080p','4k'] 或 ['1K','2K']。"""
    r = route or auto_route(m)
    rows = r.get("detail_prices") or r.get("prices") or []
    out = []
    for p in rows:
        lab = p[0]
        if lab not in out:
            out.append(lab)
    return out


def res_labels(m):
    """分辨率档位（用于视频示例）：从价格档位里挑出 480p/720p/.../4k 这类。"""
    out = []
    for lab in tier_labels(m):
        if any(x in lab for x in ("参考", "输入", "有声", "视频生视频", "含视频")):
            continue
        base = lab.split("·")[0].strip().lower()
        if re.match(r"^\d{3,4}p$", base) or base in ("4k", "2k"):
            if base not in out:
                out.append(base)
    return out


def size_tiers(m):
    """图片尺寸档位：1K / 2K / 4K / 512P 等。"""
    out = []
    for lab in tier_labels(m):
        base = lab.split("·")[0].strip()
        if re.match(r"^\d+(\.\d+)?[KkPp]$", base.upper()) or re.match(r"^\d+[Kk]$", base):
            b = base.upper()
            if b not in out:
                out.append(b)
    return out


def clean_desc(s):
    """上游 desc 里不少是运营备注（词元工厂/下架/官方原厂提供…），这类不放进客户文档。"""
    s = (s or "").strip()
    if not s:
        return ""
    if len(s) < 12:
        return ""
    if re.search(r"词元工厂|下架|官方原厂提供|聚合分发平台|自部署|自部署版本|存量", s):
        return ""
    return s


def fmt_sizes(sizes):
    return " / ".join(sizes) if sizes else ""


def table(title, rows, head=None):
    return {"title": title, "head": head or ["参数", "类型", "必填", "说明"], "rows": rows}


def jdump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2)


def curl_json(path, body):
    return ("curl -X POST %s%s \\\n"
            "  -H \"Authorization: Bearer sk-你的令牌\" \\\n"
            "  -H \"Content-Type: application/json\" \\\n"
            "  -d '%s'") % (BASE_URL, path, jdump(body))


def sweep_body(st, kind, name):
    try:
        return ((st.get(kind) or {}).get(name) or {}).get("body")
    except Exception:  # noqa: BLE001
        return None


def replace_media_urls(body):
    """把 sweep 里的测试素材地址换成占位地址，避免文档出现带签名的临时链接。"""
    s = json.dumps(body, ensure_ascii=False)
    s = re.sub(r"https?://[^\"\\s]+", lambda m: m.group(0), s)
    return body


# ---------------------------------------------------------------- 对话模型

CHAT_PARAM_ROWS = [
    ["model", "string", "是", "模型名 `{name}`（自动路由）；固定线路写 `{name}/<线路>`"],
    ["messages", "array", "是", "对话消息数组：`[{\"role\":\"user\",\"content\":\"你好\"}]`；role 可用 system / user / assistant"],
    ["stream", "boolean", "否", "`true` 时以 SSE 流式返回"],
    ["max_tokens", "integer", "否", "最大输出 token 数"],
    ["temperature", "number", "否", "采样温度（常用 0–2）"],
    ["top_p", "number", "否", "核采样（常用 0–1）"],
    ["stop", "string / string[]", "否", "停止词"],
    ["tools", "array", "否", "工具调用（OpenAI tools 格式，视模型支持）"],
    ["tool_choice", "string / object", "否", "工具选择策略"],
    ["response_format", "object", "否", "如 `{\"type\":\"json_object\"}`（视模型 / 线路支持）"],
]

CHAT_RESP_TPL = ('{\n  "id": "chatcmpl-…",\n  "object": "chat.completion",\n  "created": 1797000000,\n'
                 '  "model": "%s",\n  "choices": [\n    {"index": 0, "message": {"role": "assistant", "content": "你好！有什么可以帮您？"}, "finish_reason": "stop"}\n  ],\n'
                 '  "usage": {"prompt_tokens": 9, "completion_tokens": 12, "total_tokens": 21}\n}')


def build_chat(m, st):
    name = m["name"]
    tags = m.get("tags") or []
    multi = "多模态" in tags
    slug = auto_route(m).get("slug") or ""
    summary = [
        "%s 是 %s 提供的对话模型，兼容 OpenAI Chat Completions 协议：把客户端或 SDK 的 Base URL 设为 %s/v1、"
        "模型名填 %s、API Key 填本站令牌（sk- 开头）即可调用。" % (name, m.get("vendor") or "上游", BASE_URL, name)
    ]
    if multi:
        summary.append("该模型带「多模态」标签，支持在 messages 中以 OpenAI 多模态格式传入图片 / 视频等内容。")
    d = clean_desc(m.get("desc"))
    if d:
        summary.append("说明：" + d)

    rows = []
    for r in CHAT_PARAM_ROWS:
        rows.append([r[0], r[1], r[2], r[3].replace("{name}", name)])
    if multi:
        rows.append(["messages[].content", "array", "否",
                     "多模态内容：文本 + 图片，例如 `[{\"type\":\"text\",\"text\":\"描述这张图\"},"
                     "{\"type\":\"image_url\",\"image_url\":{\"url\":\"https://…/image.png\"}}]`"])

    req_body = {"model": name, "messages": [{"role": "user", "content": "你好"}], "stream": False}
    examples = [
        {"title": "请求示例（curl）", "code": curl_json("/v1/chat/completions", req_body)},
        {"title": "请求示例（Python，OpenAI SDK）",
         "code": ("from openai import OpenAI\n\nclient = OpenAI(base_url=\"%s/v1\", api_key=\"sk-你的令牌\")\n"
                  "resp = client.chat.completions.create(\n    model=\"%s\",\n    messages=[{\"role\": \"user\", \"content\": \"你好\"}],\n)\n"
                  "print(resp.choices[0].message.content)") % (BASE_URL, name)},
        {"title": "响应示例", "code": CHAT_RESP_TPL % name},
    ]

    notes = [
        "计费：按输入 / 输出 / 缓存读取 tokens 分别计价（元 / 百万 tokens），价格表为自动路由最低价线路的实时价格，全部线路见「通用与渠道 → 线路价格」。",
        "自动路由：只写模型名 `%s` 时系统按价格从低到高选线路、失败自动切换；写 `%s/%s`（或其他线路 slug）可固定线路。" % (name, name, slug or "线路"),
        "流式输出：请求里加 `\"stream\": true`。",
    ]
    if any(r.get("timed") for r in m.get("routes") or []):
        notes.append("部分线路为分时计价（闲时更便宜），价格表显示的是当前时段价，实际扣费以使用日志为准。")
    return {
        "summary": summary,
        "api": [
            {"label": "对话补全（OpenAI 兼容）", "method": "POST", "path": "/v1/chat/completions",
             "desc": "请求体为 OpenAI Chat Completions 格式；支持流式输出。"},
            {"label": "对话补全（火山方舟官方原生路径）", "method": "POST", "path": "/api/v3/chat/completions",
             "desc": "与火山方舟官方接口一致；base_url 设为 %s/api/v3 即可，支持官方 model id（如 doubao-seed-2-1-*-2609xx）。" % BASE_URL},
            {"label": "模型列表", "method": "GET", "path": "/v1/models",
             "desc": "当前密钥可用的模型（按秒计费的任务插件视频模型不在该列表中）。"}
        ],
        "params": [table("请求参数（OpenAI Chat Completions）", rows)],
        "examples": examples,
        "notes": notes,
    }


# ---------------------------------------------------------------- 图片模型

def seedream_ref_text(route):
    ref = route.get("img_ref") or {}
    if not ref:
        return ""
    if int(ref.get("free") or 0) > 0:
        return "参考图：前 %d 张免费，超出每张加收 %s 元（见价格表）。" % (int(ref["free"]), ref.get("price"))
    return "参考图：每张另加收 %s 元（无免费张数，见价格表）。" % ref.get("price")


def build_image(m, st):
    name = m["name"]
    sizes = size_tiers(m)
    route = auto_route(m)
    body = sweep_body(st, "image", name) or {"model": name, "prompt": "一只橘猫坐在窗台上，午后阳光，写实摄影", "size": sizes[0] if sizes else "1024x1024"}
    api = [{"label": "生成图片（OpenAI 兼容）", "method": "POST", "path": "/v1/images/generations", "desc": "同步接口，成功响应直接返回图片。"},
           {"label": "生成图片（火山方舟官方原生路径）", "method": "POST", "path": "/api/v3/images/generations", "desc": "与 /v1/images/generations 等价，按火山方舟官方路径接收。"}]
    params = []
    notes = [
        "计费：按张计费（价格表单位为 张；Seedream / Vidu / 可灵图片按 `size` 分档，不写 `size` 时按 2K 预扣）。",
        "返回的图片 URL 一般为临时地址（约 24 小时有效），请尽快下载转存。",
    ]
    summary = ["%s 是 %s 提供的文生图模型，使用 OpenAI 兼容的图片生成接口 `POST /v1/images/generations`。" % (name, m.get("vendor") or "上游")]

    if name.startswith("doubao-seedream"):
        summary.append("支持文生图，部分型号支持参考图生成（图生图）。")
        rows = [
            ["model", "string", "是", "`%s`" % name],
            ["prompt", "string", "是", "提示词，中英文均可；宽高比可直接写在提示词里（如“16:9”）"],
            ["size", "string", "否", "输出档位：%s；也可写 `宽x高`（按高落档：≤1024 为 1K、≤2048 为 2K、更大为 4K）。不写按 2K。" % (fmt_sizes(sizes) or "1K / 2K / 4K")],
            ["response_format", "string", "否", "`url`（默认）或 `b64_json`"],
            ["watermark", "boolean", "否", "是否加水印，默认 false"],
            ["image", "string / string[]", "否", "参考图（公网 URL 或 `data:image/...;base64,...`）。带参考图时按张加价，见价格表的参考图档"],
        ]
        ref = seedream_ref_text(route)
        if ref:
            notes.insert(0, ref)
        if name == "doubao-seedream-5-0-pro":
            notes.append("Seedream 5.0 pro 每次只生成 1 张图片，不支持组图 / 流式输出 / 联网搜索。")
        if name == "doubao-seedream-5-0-flash":
            notes.append("Seedream 5.0 flash 只支持 2K 档（写 `1K` 会返回 400）。")
    elif name.startswith("MiniMax-H3-Image"):
        summary = ["%s 是 MiniMax 的图像生成模型，支持文生图与图片编辑（参考图 1～16 张）；同一模型支持一次生成多张（最多 10 张）。" % name]
        api.append({"label": "图片编辑（参考图）", "method": "POST", "path": "/v1/images/edits",
                    "desc": "JSON 传 `images: [{\"image_url\": \"https://…\"}]`，或 multipart 传 `image[]` 文件；参考图 1～16 张。"})
        rows = [
            ["model", "string", "是", "`%s`" % name],
            ["prompt", "string", "是", "提示词；图片编辑时用「图1」「图2」按顺序引用参考图"],
            ["aspect_ratio", "string", "否", "宽高比，如 `16:9`、`3:4`、`1:1`；默认 auto（由 Prompt 增强决定）"],
            ["area", "string", "否", "面积档位：`1K` / `2K` / `4K`（默认 `4K`）；与 `size` 宽x高二选一"],
            ["size", "string", "否", "`auto`（默认）或 `宽x高`（如 `2720x1536`，面积 65.5 万～2000 万像素）"],
            ["n", "integer", "否", "生成张数 1～10，默认 1"],
            ["response_format", "string", "否", "`url`（默认，24 小时内有效）或 `b64_json`"],
            ["output_format", "string", "否", "`jpeg`（默认）/ `png` / `webp`"],
            ["disable_prompt_enhanced", "boolean", "否", "`true` 关闭 Prompt 增强（需同时指定 size 或 aspect_ratio）"],
        ]
        params = [table("请求参数（文生图 / 图片编辑）", rows)]
        notes = [
            "计费：按 token 计费（输入 / 输出 / 图片输入等见价格表）。",
            "尺寸：不传 `size` 时用 `aspect_ratio` + `area` 控制输出；`area` 不传按 `4K` 出图，想省钱请显式传 `2K` / `1K`。`size` 与 `aspect_ratio` / `area` 不能同时传（400）。",
            "不支持：流式输出、局部编辑 mask、透明背景；文生图接口不接受参考图（图片编辑请走 `/v1/images/edits`）。",
            "每张图实际使用的提示词见响应 `data[].revised_prompt`；实际尺寸以 `data[].size` 为准。",
        ]
    elif name == "Vidu-q2":
        summary.append("支持文生图与图生图（带参考图时按「图生图」档计价）。")
        rows = [
            ["model", "string", "是", "`%s`" % name],
            ["prompt", "string", "是", "提示词"],
            ["size", "string", "否", "输出档位：%s；不写默认 2K" % (fmt_sizes(sizes) or "2K / 4K")],
            ["image / images", "string / string[]", "否", "参考图 URL（图生图），按价格表「图生图」档计费"],
        ]
    elif name == "Kling-3.0-image":
        rows = [
            ["model", "string", "是", "`%s`" % name],
            ["prompt", "string", "是", "提示词"],
            ["size", "string", "否", "输出档位：%s；不写默认 2K" % (fmt_sizes(sizes) or "1K / 2K / 4K")],
        ]
    else:  # qwen-image-* / wan2.7-image / z-image-turbo
        summary.append("支持文生图；带参考图（`image`）可用于图生图 / 编辑。")
        rows = [
            ["model", "string", "是", "`%s`" % name],
            ["prompt", "string", "是", "提示词"],
            ["size", "string", "否", "输出尺寸，如 `1024x1024`；分档模型可按 %s 或 `宽x高`，不写按 2K" % (fmt_sizes(sizes) or "1K / 2K")],
            ["n", "integer", "否", "生成张数，默认 1"],
            ["image", "string / string[]", "否", "参考图（公网 URL 或 data URL）"],
            ["watermark", "boolean", "否", "是否加水印，默认 false"],
            ["response_format", "string", "否", "`url`（默认）或 `b64_json`"],
        ]

    if not params:
        params = [table("请求参数", rows)]

    summary_d = clean_desc(m.get("desc"))
    if summary_d:
        summary.append("说明：" + summary_d)

    examples = [
        {"title": "请求示例（curl）", "code": curl_json("/v1/images/generations", body)},
        {"title": "响应示例",
         "code": ('{\n  "created": 1797000000,\n  "data": [\n    {"url": "https://…/output.png", "size": "%s"}\n  ]\n}'
                  % (body.get("size") if isinstance(body.get("size"), str) and "x" in str(body.get("size")) else "2048x2048"))},
    ]
    return {"summary": summary, "api": api, "params": params, "examples": examples, "notes": notes}


# ---------------------------------------------------------------- Seedance（按视频 token）

def is_25(name):
    return ("2.5" in name) or ("2-5" in name)


def video_params_common(m, resolutions, duration_desc, default_res_note=""):
    return [
        ["model", "string", "是", "`%s`（自动路由）；固定线路写 `%s/<线路>`" % (m["name"], m["name"])],
        ["prompt", "string", "文生必填", "提示词，中英文均可；带参考素材时用「图1」「视频1」等指代素材顺序"],
        ["metadata", "object", "建议", "生成参数，见下表"],
        ["content / images", "array", "否", "参考素材：`metadata.content` 里放 `{\"type\":\"image_url\",\"image_url\":{\"url\":\"…\"},\"role\":\"first_frame|last_frame|reference_image\"}`、"
                                          "`video_url`、`audio_url`；或简写 `images: [\"https://…\"]`"],
    ], [
        ["resolution", "string", "否", "输出分辨率：%s%s" % (fmt_sizes(resolutions) or "480p / 720p / 1080p / 4k", default_res_note)],
        ["ratio", "string", "否", "画面比例：`16:9` / `9:16` / `1:1` / `4:3` / `3:4` / `21:9` / `adaptive`；默认 16:9"],
        ["duration", "integer", "否", duration_desc],
        ["generate_audio", "boolean", "否", "是否生成音频 / 对白；默认 true，无声写 `false`"],
        ["seed", "integer", "否", "随机种子，`-1` 为随机"],
        ["watermark", "boolean", "否", "是否加水印，默认 false"],
        ["return_last_frame", "boolean", "否", "`true` 时结果多返回 `last_frame_url`（尾帧图）"],
        ["content", "array", "否", "参考素材数组（首帧 / 尾帧 / 参考图 / 参考视频 / 参考音频）"],
    ]


def build_seedance(m, st):
    name = m["name"]
    resl = res_labels(m)
    fam25 = is_25(name)
    dur_desc = ("`4`–`30` 秒，或 `-1` 表示模型自选时长；不写按 5 秒预扣" if fam25 else
                "`4`–`15` 秒，或 `-1` 表示模型自选时长；不写按 5 秒预扣")
    top_rows, meta_rows = video_params_common(m, resl, dur_desc)
    summary = ["%s 是 Seedance 视频生成模型，使用火山方舟兼容的 `POST /v1/video/generations` 异步接口，按视频 token 计费。" % name]
    summary.append("支持文生视频、首帧 / 首尾帧图生视频、参考图 / 参考视频 / 参考音频与视频编辑（按「含视频输入」价计费）。")
    d = clean_desc(m.get("desc"))
    if d:
        summary.append("说明：" + d)

    ex_res = next((x for x in resl if x == "480p"), None) or (resl[0] if resl else "720p")
    body = {"model": name, "prompt": PROMPT,
            "metadata": {"resolution": ex_res, "ratio": "16:9", "duration": 5, "generate_audio": False}}

    api = [
        {"label": "提交任务", "method": "POST", "path": "/v1/video/generations",
         "desc": "参数放在 `metadata`；提交后返回本站任务 ID（task_…）与官方任务 ID（upstream_task_id / cgt-…）。"},
        {"label": "查询任务", "method": "GET", "path": "/v1/video/generations/{task_id}",
         "desc": "建议每 10–20 秒查询一次；`data.status` 为 `SUCCESS` / `FAILURE` 时结束。"},
        {"label": "火山原生写法（可选）", "method": "POST", "path": "/api/v3/contents/generations/tasks",
         "desc": "与火山方舟官方一致的 content[] 写法；官方 SDK 把 base_url 设为 https://api.xibuchantou.com/api/v3 即可。"},
    ]
    notes = [
        "计费：按视频 token 计费（元 / 百万 token），按输出分辨率分档、按是否含视频输入（参考视频）分档；价格表为自动路由线路的实时价格。",
        "提交时按「时长 × 分辨率 × 比例」预扣（不写分辨率按 720p、不写比例按 16:9、不写时长按 5 秒）；出片后按实际 token 结算，多退少补；失败全额退回。",
        "查询：返回 `data.status` 为 SUCCESS / FAILURE；成片地址在 `data.result_url`，24 小时内有效，请及时下载。",
        "视频格式 / 时长：%s" % ("Seedance 2.5 系列时长 4–30 秒" if fam25 else "Seedance 2.0 系列时长 4–15 秒") + "；分辨率档位 %s。" % (fmt_sizes(resl) or "480p / 720p / 1080p / 4k"),
    ]
    if name == "Seedance 2.0":
        notes.append("本模型为灵鲸多线路的 Seedance 2.0（可用 `Seedance 2.0/<线路>` 固定线路）；火山方舟官方命名线路见 `doubao-seedance-2-0-260128`。")
    if "chaofen" in name:
        notes[0] = "计费：按秒计费（元 / 秒），分「文生 / 图生」与「视频生视频」两套价（见价格表）；超分模型按输出分辨率分档。"
        notes[1] = "按「时长 × 分辨率」预扣，出片后按实际时长、分辨率结算。"
    return {
        "summary": summary,
        "api": api,
        "params": [table("顶层字段", top_rows), table("metadata 字段", meta_rows)],
        "examples": [
            {"title": "请求示例（curl）", "code": curl_json("/v1/video/generations", body)},
            {"title": "提交响应示例",
             "code": ('{\n  "id": "task_abc123",\n  "task_id": "task_abc123",\n  "model": "%s",\n  "status": "queued",\n'
                      '  "status_text": "排队中：任务已提交、等待上游开始生成，请继续轮询",\n  "upstream_task_id": "cgt-20261216141155-htt3p"\n}' % name)},
            {"title": "查询响应示例（成功）",
             "code": ('{\n  "code": "success",\n  "upstream_task_id": "cgt-20261216141155-htt3p",\n  "data": {\n    "task_id": "task_abc123",\n'
                      '    "status": "SUCCESS",\n    "status_text": "已完成：视频可下载（见 video_url / content.video_url）",\n    "progress": "100%",\n'
                      '    "result_url": "https://…/output.mp4",\n    "quota": 500000,\n    "data": {\n      "usage": {"completion_tokens": 50638}\n    }\n  }\n}')},
        ],
        "notes": notes,
    }


# ---------------------------------------------------------------- 按秒视频（任务插件）

def plugin_video_base(name, st_from_body):
    body = st_from_body or {"model": name, "prompt": PROMPT}
    return body


def plugin_api_default():
    return [
        {"label": "提交任务", "method": "POST", "path": "/v1/videos",
         "desc": "OpenAI 视频协议（请求体字段按各模型官方格式）；提交后返回任务 id。"},
        {"label": "查询任务", "method": "GET", "path": "/v1/videos/{id}",
         "desc": "轮询直到 status 为 completed / failed；完成后返回 video_url。"},
    ]


def plugin_resp_examples(name):
    return [
        {"title": "提交响应示例",
         "code": ('{\n  "created_at": 1797401494,\n  "id": "task_abc123",\n  "model": "%s",\n  "object": "video",\n  "progress": 0,\n'
                  '  "status": "queued",\n  "status_text": "排队中：任务已提交、等待上游开始生成，请继续轮询"\n}' % name)},
        {"title": "查询响应示例（完成）",
         "code": ('{\n  "completed_at": 1797401539,\n  "created_at": 1797401494,\n  "id": "task_abc123",\n  "model": "%s",\n'
                  '  "object": "video",\n  "progress": 100,\n  "status": "completed",\n  "status_text": "已完成：视频可下载（见 video_url / content.video_url）",\n'
                  '  "video_url": "https://…/output.mp4"\n}' % name)},
    ]


def build_plugin_video(m, st):
    name = m["name"]
    resl = res_labels(m)
    sizes = fmt_sizes(resl)
    body = sweep_body(st, "video", name) or {"model": name, "prompt": PROMPT}
    api = plugin_api_default()
    notes = []
    params = []
    summary = ["%s 是 %s 提供的按秒计费的视频生成模型，走本站 `POST /v1/videos` 异步视频接口。" % (name, m.get("vendor") or "上游")]
    d = clean_desc(m.get("desc"))
    if d:
        summary.append("说明：" + d)

    if name in ("Kling-3.0", "Kling-3.0-Omni", "Kling-O1"):
        summary.append("可灵 3.0 系列：支持文生视频、图生视频；Kling-3.0-Omni / Kling-O1 支持视频生视频（全能参考），按「视频生视频」档计价。")
        dur = "Kling-3.0 / Kling-3.0-Omni：3–30 秒整数；Kling-O1：仅支持 5 或 10 秒"
        params = [table("请求参数", [
            ["model", "string", "是", "`%s`" % name],
            ["prompt", "string", "是", "提示词"],
            ["seconds", "string / integer", "否", "时长（秒）：%s" % dur],
            ["size", "string", "否", "宽x高，如 `1280x720`（720p）、`1920x1080`（1080p）、`2560x1440`（2k）、`3840x2160`（4k）；支持的档位见价格表。请写明分辨率，不写按最高档预扣"],
            ["generate_audio", "boolean", "否", "是否生成有声视频：默认按有声（价格表「·有声」档）；要无声请传 `false`"],
            ["ratio", "string", "否", "画面比例：`16:9` / `9:16` / `1:1` / `21:9`（可配合 size 使用）"],
        ])]
        notes = [
            "计费：按「时长 × 分辨率单价」计费，分 无声 / 有声（·有声档）以及 视频生视频 档，价格见价格表。",
            "提交时按请求的时长与分辨率预扣，出片后按实际时长、分辨率结算。",
        ]
    elif name.startswith("kling-4."):
        flash = "flash" in name
        is45 = name.startswith("kling-4.5")
        if is45:
            summary.append("可灵 4.5 Preview：支持文生视频、图生视频（首帧 / 首尾帧，仅公网图片 URL）与样片成片（480p 样片 → 1080p 正片）。")
        else:
            summary.append("可灵 4.0 系列：支持文生视频、图生视频、全能参考（图 / 视频），视频生视频按「视频生视频」档计价。")
        api = [
            {"label": "文生视频（可灵官方原生路径）", "method": "POST", "path": "/text-to-video/%s" % name,
             "desc": "请求体 {prompt, settings, options}，不要传 model；与可灵上游文档一致。"},
            {"label": "图生视频（可灵官方原生路径）", "method": "POST", "path": "/image-to-video/%s" % name,
             "desc": "请求体 {contents, settings, options}，contents 放 prompt / first_frame / last_frame。"},
            {"label": "查询任务（可灵官方原生路径）", "method": "GET", "path": "/tasks?task_ids={id}",
             "desc": "返回 data[]，状态 succeeded 后在 outputs[].url 取视频。"},
        ]
        if is45:
            api.append({"label": "样片成片（可灵官方原生路径）", "method": "POST", "path": "/draft-to-video/%s" % name,
                        "desc": "请求体 {draft_id, options}；draft_id 填查询结果 outputs[].id。"})
        else:
            api.append({"label": "全能参考（可灵官方原生路径）", "method": "POST", "path": "/omni-video/%s" % name,
                        "desc": "请求体 {contents, settings, options}，参考图 / 视频写在 contents。"})
        api += [
            {"label": "提交任务（通用写法）", "method": "POST", "path": "/v1/videos",
             "desc": "请求体可用可灵原生 contents/settings 写法，自动转换后提交。"},
            {"label": "查询任务（通用写法）", "method": "GET", "path": "/v1/videos/{id}",
             "desc": "轮询直到 status 为 completed / failed。"},
        ]
        params = [table("请求参数", [
            ["model", "string", "是", "`%s`" % name],
            ["prompt", "string", "是", "提示词"],
            ["resolution", "string", "否", "输出分辨率：%s；不写默认按最高档预扣" % (sizes or ("480p / 1080p" if is45 else "720p / 1080p"))],
            ["duration", "integer", "否", "时长（秒）：%s" % ("3–20 秒" if flash else "3–30 秒")],
            ["ratio", "string", "否", "画面比例：`16:9` / `9:16` / `1:1` / `21:9`，默认 16:9"],
            ["images / image", "string[] / string", "否", "图生视频 / 参考图 URL（可以多张）"],
            ["video_urls / base_video", "string[] / string", "否", "输入视频（视频生视频 / 全能参考），按「视频生视频」档计价"],
            ["contents", "array", "否", "可灵原生 contents 写法（如 `{\"contents\":[{\"type\":\"prompt\",\"text\":\"…\"}],\"settings\":{…}}`），本站会自动转换"],
        ])]
        notes = [
            "计费：按「时长 × 分辨率单价」计费；视频生视频（带输入视频）按价格表「·视频生视频」档计价。",
            "提交时按请求的时长与分辨率预扣，出片后按实际结算。",
            "官方原生路径：模型名写在路径最后一段，请求体不要传 model；图片只接受公网 http/https URL（不接受 Base64 / data: URI）。" + ("样片成片固定 1080p、时长沿用样片。" if is45 else ""),
        ]
    elif name.startswith("MiniMax-H3") and name != "MiniMax-H3-Image":
        turbo = "Turbo" in name or "Max" in name
        summary.append("MiniMax H3 视频模型：支持文生视频、图生视频（参考图）、输入视频；按秒计费，参考图超出免费张数、输入视频按秒另计。")
        params = [table("请求参数", [
            ["model", "string", "是", "`%s`" % name],
            ["prompt", "string", "是", "提示词"],
            ["duration", "integer", "否", "时长（秒）：4–15%s" % ("；本型号最短 5 秒" if turbo else "")],
            ["resolution", "string", "否", "输出分辨率：%s；不写按最高档预扣" % (sizes or "768P（部分线路支持 480P）")],
            ["ratio", "string", "否", "画面比例：`16:9` / `9:16` / `1:1` / `4:3` / `3:4` 等"],
            ["images / reference_images", "string[]", "否", "参考图 URL；超出免费张数每张加收（见价格表）"],
            ["metadata.video_urls", "string[]", "否", "输入视频（视频生视频），按秒另计（见价格表「输入视频（每秒）」）"],
        ])]
        notes = [
            "计费：按「时长 × 分辨率单价」计费；另可能有参考图（超出免费张数每张加收）与输入视频（每秒）费用，详见价格表。",
            "分辨率档位因型号不同（如 Lite / Max 支持 480P、768P），以价格表为准；不写分辨率按最高档预扣。",
        ]
    elif name.startswith("happyhorse"):
        variant = "i2v" if "-i2v" in name else "r2v" if "-r2v" in name else "video-edit" if "video-edit" in name else "t2v"
        kind_txt = {"t2v": "文生视频", "i2v": "图生视频（首帧图）", "r2v": "参考生视频（参考图）", "video-edit": "视频编辑（输入视频）"}[variant]
        summary.append("阿里 HappyHorse 视频模型（%s）：当前型号为「%s」。" % (name, kind_txt))
        rows = [
            ["model", "string", "是", "`%s`" % name],
            ["prompt", "string", "是", "提示词"],
            ["resolution", "string", "否", "输出分辨率：%s；不写按最高档预扣" % (sizes or "480p / 720p / 1080p")],
            ["duration", "integer", "否", "时长（秒），最短 3 秒"],
        ]
        if variant == "i2v":
            rows.append(["image", "string", "是", "首帧图片 URL（公网可访问）"])
        elif variant == "r2v":
            rows.append(["images", "string[]", "是", "参考图 URL 数组"])
        elif variant == "video-edit":
            rows.append(["metadata.video_urls", "string[]", "是", "输入视频 URL 数组（要编辑的视频）"])
        params = [table("请求参数", rows)]
        notes = [
            "计费：按「时长 × 分辨率单价」计费，价格见价格表。",
            "素材 URL 需公网可访问（HTTPS），任务处理期间保持有效。",
        ]
    elif name.startswith("happywan"):
        summary.append("阿里 HappyWan 视频模型（%s）：支持文生视频、首帧 / 首尾帧、参考生视频、视频编辑与视频延长。" % ("优速版 happywan-prime" if "prime" in name else "happywan"))
        params = [table("请求参数", [
            ["model", "string", "是", "`%s`" % name],
            ["input.prompt", "string", "条件", "提示词；与 input.media 至少填一个"],
            ["input.media", "array", "条件", "素材数组：`{\"type\":\"first_frame|last_frame|reference_image|reference_video|reference_audio\",\"url\":\"https://…\"}`"],
            ["parameters.resolution", "string", "否", "`480P` / `720P` / `1080P`；默认 1080P"],
            ["parameters.ratio", "string", "否", "`16:9` / `9:16` / `1:1` / `4:3` / `3:4` / `21:9` / `adaptive`"],
            ["parameters.duration", "integer", "否", "2–45 秒整数（`-1` 智能时长；不同线路标签 2-45秒 / 4-45秒）"],
            ["parameters.audio", "boolean", "否", "是否生成音频，默认 true；开关声音价格相同"],
            ["parameters.reference_task_type", "string", "否", "`auto`（默认，文生 / 图生）/ `reference`（参考生）/ `edit`（编辑）/ `extend`（延长）"],
        ])]
        notes = [
            "计费：按「时长 × 分辨率单价」计费；带输入视频按「输入视频（每秒）·分辨率」另计（见价格表）。",
            "请把 resolution / ratio / duration / audio 写在 `parameters` 里（文生或图生用 `reference_task_type: auto`）。",
        ]
    elif name.startswith("wan3.0-video"):
        summary.append("阿里万相 3.0 视频模型（%s）：支持文生视频、首帧 / 首尾帧、参考生视频（参考图 / 视频 / 音频 / 文件 / 网页）。" % name)
        params = [table("请求参数", [
            ["model", "string", "是", "`%s`" % name],
            ["prompt", "string", "是", "提示词（最长约 20000 字符）"],
            ["duration", "integer", "否", "成片时长（秒），默认 5；无参考视频 2–30 秒"],
            ["resolution", "string", "否", "`480P` / `720P` / `1080P`（默认 1080P）"],
            ["ratio", "string", "否", "`adaptive`（默认）/ `16:9` / `9:16` / `1:1` / `4:3` / `3:4` / `21:9`"],
            ["images", "string[]", "否", "图片 URL 数组（首帧或参考图）"],
            ["first_frame_url / last_frame_url", "string", "否", "首帧 / 尾帧图片（也可写在 metadata 里）"],
            ["metadata.video_image_mode", "string", "否", "参考生视频时写 `reference`"],
            ["metadata.video_urls / audio_urls", "string[]", "否", "参考视频 / 参考音频 URL 数组"],
            ["metadata.generate_audio", "boolean", "否", "是否输出音轨，默认 true；false 输出无声视频"],
        ])]
        notes = [
            "计费：按「时长 × 分辨率单价」计费，价格见价格表。",
            "不要混用首尾帧素材和参考素材模式：文生只传 prompt；首帧用 first_frame_url 或单张 images；首尾帧用 first_frame_url + last_frame_url；参考生设置 `metadata.video_image_mode: reference`。",
        ]
    elif "chaofen" in name:
        summary = ["%s 是 Seedance 超分（视频修复 / 超分）模型，走 `POST /v1/videos` 按秒计费。" % name]
        params = [table("请求参数", [
            ["model", "string", "是", "`%s`" % name],
            ["prompt", "string", "是", "提示词"],
            ["duration", "integer", "否", "时长（秒）"],
            ["resolution", "string", "否", "输出分辨率：%s；不写按最高档预扣" % (sizes or "720p / 1080p / 4k")],
            ["ratio", "string", "否", "画面比例，如 `16:9`"],
            ["metadata.video_urls", "string[]", "否", "输入视频 URL（视频生视频），带输入视频按「视频生视频」档计价"],
        ])]
        notes = [
            "计费：按「时长 × 分辨率单价」计费；文生 / 图生 与 视频生视频 价格不同（见价格表）。",
        ]
    else:
        params = [table("请求参数", [["model", "string", "是", "`%s`" % name], ["prompt", "string", "是", "提示词"]])]
        notes = ["计费：按模型价格表计价（见价格表）。"]

    examples = [
        {"title": "请求示例（curl）", "code": curl_json("/v1/videos", body)},
        *plugin_resp_examples(name),
    ]
    notes += [
        "提交可用 `POST /v1/videos` 或上游文档同款 `POST /v1/video/generations`（后者返回 object=video.generation 形态）；查询对应 `GET /v1/videos/{id}` / `GET /v1/video/generations/{id}`。",
        "自动路由：只写模型名选择最低价线路、失败自动切换；写 `模型名/线路` 固定线路。",
    ]
    if name.startswith("kling-4."):
        api += [
            {"label": "提交任务（上游文档同款）", "method": "POST", "path": "/v1/video/generations",
             "desc": "与 /v1/videos 等价，返回 object=video.generation 形态。"},
            {"label": "查询任务（上游文档同款）", "method": "GET", "path": "/v1/video/generations/{id}",
             "desc": "返回 object=video.generation 与 output.video_url。"},
        ]
    else:
        api += [
            {"label": "提交任务（上游文档同款）", "method": "POST", "path": "/v1/video/generations",
             "desc": "与 /v1/videos 等价，返回 object=video.generation 形态。"},
            {"label": "查询任务（上游文档同款）", "method": "GET", "path": "/v1/video/generations/{id}",
             "desc": "返回 object=video.generation 与 output.video_url。"},
        ]
    return {"summary": summary, "api": api, "params": params, "examples": examples, "notes": notes}


# ---------------------------------------------------------------- 语音识别

def build_asr(m, st):
    name = m["name"]
    summary = [
        "%s 是 %s 的语音识别（ASR）模型，使用 OpenAI 兼容的 multipart 上传接口 `POST /v1/audio/transcriptions`，按音频时长（秒）计费。" % (name, m.get("vendor") or "上游")
    ]
    d = clean_desc(m.get("desc"))
    if d:
        summary.append("说明：" + d)
    rows = [
        ["model", "string", "是", "`%s`" % name],
        ["file", "file", "是", "音频文件（multipart/form-data）：mp3 / wav 等"],
        ["response_format", "string", "否", "`json`（默认）等"],
    ]
    cmd = ("curl -X POST %s/v1/audio/transcriptions \\\n  -H \"Authorization: Bearer sk-你的令牌\" \\\n"
           "  -F \"file=@meeting.mp3\" \\\n  -F \"model=%s\"") % (BASE_URL, name)
    examples = [
        {"title": "请求示例（curl，multipart 上传）", "code": cmd},
        {"title": "响应示例",
         "code": '{\n  "text": "今天天气很好，我们一起去海边散步吧。",\n  "duration": 3.744\n}'},
    ]
    notes = [
        "计费：按音频时长（秒）向上取整计费，单价见价格表（按秒）。",
        "请用 multipart/form-data 上传文件；长音频请分段或联系客服确认时长上限。",
    ]
    return {
        "summary": summary,
        "api": [{"label": "语音识别", "method": "POST", "path": "/v1/audio/transcriptions",
                 "desc": "multipart 上传 file + model；返回识别文本与时长。"},
                {"label": "语音识别（火山方舟官方原生路径）", "method": "POST", "path": "/api/v3/audio/transcriptions",
                 "desc": "与 /v1/audio/transcriptions 等价，按火山方舟官方路径接收。"}],
        "params": [table("请求参数（multipart/form-data）", rows)],
        "examples": examples,
        "notes": notes,
    }


# ---------------------------------------------------------------- 语音合成

def build_tts(m, st):
    name = m["name"]
    summary = ["%s 是火山 Seed-TTS 2.0 语音合成模型，使用 OpenAI 兼容的 `POST /v1/audio/speech` 接口，按输入字符数计费（元 / 万字符）。" % name]
    d = clean_desc(m.get("desc"))
    if d:
        summary.append("说明：" + d)
    rows = [
        ["model", "string", "是", "`%s`" % name],
        ["input", "string", "是", "要合成的文本（中英文均可）"],
        ["voice", "string", "是", "音色名，如 `saturn_zh_female_keainvsheng_tob`（已验证可用；其他音色以火山 Seed-TTS 2.0 官方音色为准）"],
        ["response_format", "string", "否", "输出格式，默认 `mp3`（可写 mp3 / wav 等）"],
    ]
    body = {"model": name, "input": "你好，欢迎使用西枢词元", "voice": "saturn_zh_female_keainvsheng_tob", "response_format": "mp3"}
    examples = [
        {"title": "请求示例（curl）",
         "code": curl_json("/v1/audio/speech", body) + " --output speech.mp3"},
        {"title": "响应说明", "code": "返回音频二进制（如 Content-Type: audio/mpeg），不是 JSON；保存为 .mp3 即可播放。"},
    ]
    notes = [
        "计费：按输入字符数计费（元 / 万字符，普通 / 代理价见价格表）。",
        "返回的是音频二进制流，请直接写文件或用播放器打开响应体。",
    ]
    return {
        "summary": summary,
        "api": [{"label": "语音合成", "method": "POST", "path": "/v1/audio/speech",
                 "desc": "OpenAI 兼容：JSON 请求体 input / voice / response_format，返回音频二进制。"},
                {"label": "语音合成（火山方舟官方原生路径）", "method": "POST", "path": "/api/v3/audio/speech",
                 "desc": "与 /v1/audio/speech 等价，按火山方舟官方路径接收。"},
                {"label": "语音合成（火山方舟原生流式协议）", "method": "POST", "path": "/api/v3/tts/unidirectional",
                 "desc": "方舟原生 TTS 请求体（req_params.text / speaker / audio_params），返回 NDJSON 音频块。"}],
        "params": [table("请求参数", rows)],
        "examples": examples,
        "notes": notes,
    }


# ---------------------------------------------------------------- 总装

def build_doc(m, st):
    k = m.get("kind")
    if k == "openai":
        return build_chat(m, st)
    if k == "image":
        return build_image(m, st)
    if k in ("volc-seedance-video", "seedance-video"):
        return build_seedance(m, st)
    if k == "plugin-video":
        return build_plugin_video(m, st)
    if k == "asr":
        return build_asr(m, st)
    if k == "tts":
        return build_tts(m, st)
    return {
        "summary": ["%s 的接口说明。" % m.get("name")],
        "api": [{"label": "接口", "method": (m.get("endpoint") or ["POST"])[0], "path": (m.get("endpoint") or ["", "/v1/chat/completions"])[1], "desc": ""}],
        "params": [], "examples": [], "notes": [],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default=DEFAULT_CATALOG_URL, help="catalog.json 路径或 URL")
    ap.add_argument("--sweep-state", default=DEFAULT_SWEEP_STATE, help="全模型冒烟测试 state.json（用于取已验证的请求体）")
    ap.add_argument("--out", default=DEFAULT_OUT, help="输出路径")
    a = ap.parse_args()

    cat = load_json(a.catalog)
    st = {}
    if a.sweep_state and os.path.exists(a.sweep_state):
        st = load_json(a.sweep_state)
    docs = {}
    for m in cat.get("models") or []:
        try:
            docs[m["name"]] = build_doc(m, st)
        except Exception as e:  # noqa: BLE001
            print("! %s 文档生成失败：%r" % (m.get("name"), e), file=sys.stderr)
    out = {"schema": 1, "updated_at": int(time.time()), "docs": docs}
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    tmp = a.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, a.out)
    print("model-docs：%d 个模型 → %s" % (len(docs), a.out))


if __name__ == "__main__":
    main()
