// 上游视频透传插件：把客户的视频请求原样转给「带线路后缀的 new-api 系上游」（如灵鲸 tokease.cn），
// 只把 model 换成上游线路名（如 wan3.0-video/al24）。请求体保持上游文档里的官方格式，客户照上游文档传参即可。
//
// 上游端点：Kling 系走 /v1/videos，其余（万相 / HappyHorse / MiniMax-H3 / Seedance 超分）走 /v1/video/generations。
// 计费：按秒。提交时按请求里的时长与分辨率预扣，完成后按上游回报的实际时长 / 分辨率结算；
// 单价由 ops/sync_upstream.py 写进 billing_setting.plugin_billing_expr（键 "upstream-video::模型名"）。

export const meta = {
  apiVersion: 1,
  key: "upstream-video",
  name: "Upstream Video Relay",
  icon: "OpenAI",
  description: {
    en: "Relays video tasks to an upstream New API gateway in its documented format, billed per second",
    zh: "把视频任务按上游文档格式原样转发到上游 New API 网关，按秒计费",
  },
  version: "1.0.0",
  author: { name: "relay" },
  channelTypes: [],
  models: ["__MODELS__"],
  fetchMode: "per_task",
  upstreams: ["vendor"],
  usageSchema: {
    // 键名避开请求体里的同名字段（seconds / resolution）：宿主会拿请求里的同名字段直接校验
    video_seconds: { type: "number", unit: "second", description: { en: "Video generation unit price", zh: "视频生成单价" } },
    video_resolution: { enum: ["480p", "720p", "768p", "1080p", "1440p", "2160p"], description: { en: "Output video resolution", zh: "输出视频分辨率" } },
    video_audio: { enum: ["off", "on"], description: { en: "Native audio track", zh: "是否生成音轨" } },
    // 请求里有没有输入视频：上游对「视频生视频」（编辑 / 延长 / 超分输入视频）单独定价
    video_src: { enum: ["none", "video"], description: { en: "Input video (video-to-video)", zh: "是否输入视频（视频生视频）" } },
    // 参考素材（MiniMax-H3 系列另收）：参考图张数、输入视频秒数。提交时按请求估，完成后按上游回报的 usage 结算
    video_in_images: { type: "number", unit: "count", description: { en: "Reference images", zh: "参考图张数" } },
    video_in_seconds: { type: "number", unit: "second", description: { en: "Input video seconds", zh: "输入视频秒数" } },
  },
  usageExamples: [
    { label: "480p 5s", facts: { video_seconds: 5, video_resolution: "480p", video_audio: "off", video_src: "none", video_in_images: 0, video_in_seconds: 0 } },
    { label: "720p 5s", facts: { video_seconds: 5, video_resolution: "720p", video_audio: "off", video_src: "none", video_in_images: 0, video_in_seconds: 0 } },
    { label: "1080p 5s", facts: { video_seconds: 5, video_resolution: "1080p", video_audio: "off", video_src: "none", video_in_images: 0, video_in_seconds: 0 } },
    { label: "720p 5s 视频生视频", facts: { video_seconds: 5, video_resolution: "720p", video_audio: "off", video_src: "video", video_in_images: 0, video_in_seconds: 4 } },
  ],
  routes: [],
  protocols: ["openai_video"],
};

function trimmed(value) {
  return String(value === undefined || value === null ? "" : value).trim();
}

function plainObject(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : null;
}

function isKling(model) {
  return /^kling/i.test(trimmed(model));
}

// 可灵 4.x（4.0 / 4.0-flash / 4.5-preview）：模型和操作写在路径里（/text-to-video/{model} 等），查询走 /tasks?task_ids=
function baseModel(model) {
  return trimmed(model).split("/")[0];
}

function isKling4(model) {
  return /^kling-4(?:[.\-]|$)/i.test(baseModel(model));
}

function submitPath(model) {
  return isKling(model) ? "/v1/videos" : "/v1/video/generations";
}

// 分辨率统一成「短边 + p」：720p / 768P / 1280x720 / 2K / 4k 都能认
function normResolution(value) {
  const s = trimmed(value).toLowerCase();
  if (!s) return "";
  const wh = s.match(/^(\d{3,4})\s*[x*×]\s*(\d{3,4})$/);
  let side = 0;
  if (wh) side = Math.min(Number(wh[1]), Number(wh[2]));
  else if (s === "4k" || s === "uhd") side = 2160;
  else if (s === "2k" || s === "qhd") side = 1440;
  else if (s === "fhd") side = 1080;
  else {
    const m = s.match(/^(\d{3,4})p$/);
    if (m) side = Number(m[1]);
  }
  if (!side) return "";
  if (side <= 540) return "480p";
  if (side <= 720) return "720p";
  if (side <= 800) return "768p";
  if (side <= 1080) return "1080p";
  if (side <= 1440) return "1440p";
  return "2160p";
}

function requestParamsObj(req) {
  // happywan 等官方写法把 resolution / duration / audio 放在顶层 parameters（或 input.parameters）里
  const input = plainObject(req.input) || {};
  return plainObject(req.parameters) || plainObject(input.parameters) || {};
}
function requestResolution(req) {
  const md = plainObject(req.metadata) || {};
  const p = requestParamsObj(req);
  const st = plainObject(req.settings) || {};
  return normResolution(req.resolution || md.resolution || p.resolution || st.resolution || req.size || md.size || p.size);
}

function requestSeconds(req) {
  const md = plainObject(req.metadata) || {};
  const p = requestParamsObj(req);
  const st = plainObject(req.settings) || {};
  // 几个时长字段都写了时按最长的预扣（上游认哪个字段各家不一），完成后按实际时长结算
  let best = 0;
  for (const v of [req.duration, req.seconds, md.duration, md.seconds, p.duration, p.seconds, st.duration, st.seconds]) {
    const n = Number(v);
    if (v !== undefined && v !== null && v !== "" && Number.isFinite(n) && n > 0) best = Math.max(best, Math.min(Math.ceil(n), 60));
  }
  return best || 5;
}

// 有音轨的线路更贵（如可灵，且默认出有声片）。各家开关字段名不一（generate_audio / sound / audio / enable_audio …）：
// 请求体或 metadata 里名字含 audio / sound 的字段明确写了「关」才按无音轨计，否则按有音轨预扣
function wantsAudio(req) {
  const off = { false: 1, "false": 1, off: 1, "0": 1, no: 1, none: 1 };
  let decided = null;
  const scan = function (obj) {
    if (!obj) return;
    for (const key of Object.keys(obj)) {
      if (!/audio|sound/i.test(key) || /^(reference_audio|audio_url|audio_urls)$/i.test(key)) continue;
      const v = obj[key];
      const isOff = v === false || v === 0 || (typeof v === "string" && off[v.trim().toLowerCase()]);
      if (!isOff) return (decided = true);
      if (decided === null) decided = false;
    }
  };
  scan(req);
  if (decided !== true) scan(plainObject(req.metadata));
  if (decided !== true) scan(requestParamsObj(req));
  return decided !== false;
}

function hasImage(req) {
  const md = plainObject(req.metadata) || {};
  if (Array.isArray(req.images) && req.images.length) return true;
  if (trimmed(req.image) || trimmed(req.input_reference) || trimmed(md.first_frame_image) || trimmed(md.first_frame_url)) return true;
  if (Array.isArray(req.content)) return req.content.some((c) => c && c.type === "image_url");
  return false;
}

// 有没有输入视频（视频生视频）：上游文档的 metadata.video_urls / video_url，或火山原生 content[] 里的 video_url 项
function hasVideoInput(req) {
  const md = plainObject(req.metadata) || {};
  for (const obj of [req, md]) {
    for (const key of ["video_urls", "videos", "reference_videos", "input_videos"]) {
      const v = obj[key];
      if (Array.isArray(v) ? v.some((x) => trimmed(x && typeof x === "object" ? x.url || x.video_url : x)) : trimmed(v)) return true;
    }
    for (const key of ["video_url", "video", "reference_video", "input_video"]) {
      const v = obj[key];
      if (v && (typeof v !== "object" || trimmed(v.url || v.video_url))) return true;
    }
    if (Array.isArray(obj.content) && obj.content.some((c) => c && (c.type === "video_url" || Object.prototype.hasOwnProperty.call(c, "video_url")))) return true;
  }
  return looksLikeVideo(req, 0);
}

// 各家字段名不一（可灵 base_video / feature_video、腾讯云 FileInfos 等）：请求里任何地方出现视频地址 / 视频素材就算输入了视频。
// 跳过提示词类字段，免得提示词里写了 .mp4 被误判
const VIDEO_URL = /\.(mp4|mov|webm|mkv|avi|m4v)(\?|#|$)|^data:video\//i;
const VIDEO_KEY = /^(base_video|feature_video|ref_video|reference_video|input_video|source_video|video)$/i;
function looksLikeVideo(v, depth) {
  if (depth > 6 || v === null || v === undefined) return false;
  if (typeof v === "string") return VIDEO_URL.test(v.trim());
  if (Array.isArray(v)) return v.some((x) => looksLikeVideo(x, depth + 1));
  if (typeof v !== "object") return false;
  for (const key of Object.keys(v)) {
    if (/prompt|text|description|caption/i.test(key)) continue;
    const x = v[key];
    if (VIDEO_KEY.test(key) && (typeof x === "string" ? trimmed(x) : x && typeof x === "object")) return true;
    if (/^(type|category)$/i.test(key) && /^(video|video_url|base_video|feature_video|ref_video|reference_video|input_video)$/i.test(trimmed(x))) return true;
    if (looksLikeVideo(x, depth + 1)) return true;
  }
  return false;
}

// 请求里的参考图张数（首尾帧 + 参考图），只用于提交时预扣；完成后按上游 usage.input_image_count 结算
function inputImageCount(req) {
  const md = plainObject(req.metadata) || {};
  let n = 0;
  for (const obj of [req, md]) {
    for (const key of ["images", "reference_images", "image_urls"]) if (Array.isArray(obj[key])) n += obj[key].filter((x) => trimmed(x && typeof x === "object" ? x.url : x)).length;
    for (const key of ["image", "first_frame_url", "last_frame_url", "first_frame_image", "last_frame_image", "input_reference"]) if (typeof obj[key] === "string" && trimmed(obj[key])) n += 1;
  }
  return n;
}

function authHeaders(ctx) {
  return { "Content-Type": "application/json", Accept: "application/json", Authorization: "Bearer " + ctx.apiKey };
}

// ---- 可灵 4.0 / 4.0-flash：私有路径 /{text|image|omni}-video/{model}，查询 /tasks?task_ids= ----
function kling4Images(req) {
  const md = plainObject(req.metadata) || {};
  const out = [];
  const add = (v) => {
    if (!v) return;
    if (Array.isArray(v)) { v.forEach(add); return; }
    if (typeof v === "string") {
      const s = trimmed(v);
      if (/^https?:\/\//.test(s) || /^data:image\//.test(s)) out.push(s);
      return;
    }
    if (typeof v === "object") {
      const s = trimmed(v.url || v.image_url || v.image || v.uri);
      if (s) out.push(s);
    }
  };
  for (const obj of [req, md]) {
    for (const key of ["images", "image_urls", "reference_images", "image", "input_reference", "first_frame_url", "first_frame_image", "last_frame_url", "last_frame_image"]) add(obj[key]);
  }
  return out;
}

function kling4Videos(req) {
  const md = plainObject(req.metadata) || {};
  const out = [];
  const add = (v, type) => {
    if (!v) return;
    if (Array.isArray(v)) { v.forEach((x) => add(x, type)); return; }
    if (typeof v === "string") {
      const s = trimmed(v);
      if (/^https?:\/\//.test(s)) out.push({ url: s, type: type });
      return;
    }
    if (typeof v === "object") {
      const s = trimmed(v.url || v.video_url || v.uri);
      if (s) out.push({ url: s, type: type });
    }
  };
  for (const obj of [req, md]) {
    for (const key of ["base_video", "base_video_url"]) add(obj[key], "base");
    for (const key of ["video_urls", "videos", "reference_videos", "input_videos", "video_url", "video", "reference_video", "input_video"]) add(obj[key], "feature");
  }
  return out;
}

function kling4Is45(model) {
  return /^kling-4\.5/i.test(baseModel(model));
}

function kling4IsFlash(model) {
  return /^kling-4\.0-flash/i.test(baseModel(model));
}

function kling4Resolution(req, model) {
  const res = requestResolution(req);
  if (kling4Is45(model)) return res === "480p" ? "480p" : "1080p";
  if (kling4IsFlash(model)) return "720p";
  return res === "720p" ? "720p" : "1080p";
}

function kling4Ratio(req) {
  const md = plainObject(req.metadata) || {};
  const st = plainObject(req.settings) || {};
  const raw = trimmed(req.ratio || req.aspect_ratio || md.ratio || md.aspect_ratio || st.aspect_ratio || st.ratio).toLowerCase();
  if (["21:9", "16:9", "9:16", "1:1", "adaptive"].includes(raw)) return raw;
  const m = trimmed(req.size || md.size).match(/^(\d{3,4})\s*[x*×]\s*(\d{3,4})$/);
  if (m) {
    const w = Number(m[1]), h = Number(m[2]);
    if (w > 0 && h > 0) {
      const r = w / h;
      if (r > 1.8) return "21:9";
      if (r > 1.15) return "16:9";
      if (r >= 0.87) return "1:1";
      return "9:16";
    }
  }
  return "16:9";
}

function kling4Seconds(req, model) {
  const base = baseModel(model);
  const max = kling4IsFlash(base) ? 20 : 30;
  const md = plainObject(req.metadata) || {};
  const st = plainObject(req.settings) || {};
  const p = requestParamsObj(req);
  let raw = 0;
  for (const v of [req.duration, req.seconds, md.duration, md.seconds, p.duration, p.seconds, st.duration, st.seconds]) {
    const n = Number(v);
    if (v !== undefined && v !== null && v !== "" && Number.isFinite(n) && n > 0) raw = Math.max(raw, n);
  }
  if (!raw) raw = kling4Is45(base) ? 5 : 10; // 文档默认：4.0 / 4.0-flash 不传时长 10 秒；4.5-preview 示例 5 秒
  return Math.max(3, Math.min(max, Math.ceil(raw)));
}

function buildKling4Submit(ctx, model) {
  const req = Object.assign({}, ctx.requestBody || {});
  const md = plainObject(req.metadata) || {};
  const base = baseModel(model);
  const is45 = kling4Is45(base);
  const prompt = trimmed(req.prompt || md.prompt || req.text || md.text);
  const images = kling4Images(req);
  const videos = kling4Videos(req);
  const inSettings = plainObject(req.settings) || {};
  // 原生请求里的 settings（分辨率 / 比例 / 时长 / prompt_mode 等）原样保留；站内旧写法才补默认值
  const settings = Object.assign({}, inSettings);
  const providedRes = trimmed(inSettings.resolution).toLowerCase();
  settings.resolution = providedRes || kling4Resolution(req, model);
  const durRaw = Number(inSettings.duration !== undefined ? inSettings.duration : inSettings.seconds);
  settings.duration = Number.isFinite(durRaw) && durRaw > 0 ? Math.ceil(durRaw) : kling4Seconds(req, model);
  const opHint = trimmed(req._relay_kling_op || "").toLowerCase();
  let op = "";
  if (["text", "image", "omni", "draft"].includes(opHint)) op = opHint;
  if (!op) {
    if (trimmed(req.draft_id || md.draft_id)) op = "draft";
    else if (Array.isArray(req.contents) && req.contents.length) {
      const types = req.contents.map((c) => trimmed(c && c.type).toLowerCase());
      if (types.some((t) => ["base_video", "feature_video", "refer_image", "element", "voice"].includes(t))) op = "omni";
      else if (types.some((t) => ["first_frame", "middle_frame", "last_frame"].includes(t))) op = "image";
      else op = "text";
    } else if (videos.length) op = "omni";
    else if (images.length > 1) op = is45 ? "image" : "omni";
    else if (images.length === 1) op = "image";
    else op = "text";
  }
  if (is45 && op === "omni") op = images.length || videos.length ? "image" : "text";
  let path, body, action;
  if (op === "draft") {
    path = "/draft-to-video/" + base;
    body = { draft_id: trimmed(req.draft_id || md.draft_id) };
    action = "image_to_video";
  } else if (op === "image") {
    path = "/image-to-video/" + base;
    let contents;
    if (Array.isArray(req.contents) && req.contents.length) contents = req.contents;
    else {
      contents = [{ type: "prompt", text: prompt }];
      if (images.length >= 2) {
        contents.push({ type: "first_frame", url: images[0] });
        contents.push({ type: "last_frame", url: images[1] });
      } else if (images.length === 1) {
        contents.push({ type: "first_frame", url: images[0] });
      }
    }
    if (inSettings.aspect_ratio === undefined) delete settings.aspect_ratio;
    body = { contents: contents, settings: settings };
    action = "image_to_video";
  } else if (op === "omni") {
    path = "/omni-video/" + base;
    let contents;
    if (Array.isArray(req.contents) && req.contents.length) contents = req.contents;
    else {
      contents = [{ type: "prompt", text: prompt }];
      const baseVid = videos.find((v) => v.type === "base");
      if (baseVid) contents.push({ type: "base_video", url: baseVid.url });
      for (const v of videos.filter((x) => x.type !== "base")) contents.push({ type: "feature_video", url: v.url });
      images.forEach((u, i) => contents.push({ type: "refer_image", url: u, id: "image_" + (i + 1) }));
    }
    if (inSettings.aspect_ratio === undefined) settings.aspect_ratio = kling4Ratio(req);
    body = { contents: contents, settings: settings };
    action = "video_to_video";
  } else {
    path = "/text-to-video/" + base;
    if (inSettings.aspect_ratio === undefined) settings.aspect_ratio = kling4Ratio(req);
    body = { prompt: prompt, settings: settings };
    action = "text_to_video";
  }
  const options = plainObject(req.options);
  if (options && Object.keys(options).length) body.options = options;
  return { url: ctx.baseUrl + path, method: "POST", headers: authHeaders(ctx), body, action };
}

export function buildSubmitRequest(ctx) {
  const req = Object.assign({}, ctx.requestBody || {});
  const model = ctx.upstreamModel || req.model;
  if (isKling4(model)) return buildKling4Submit(ctx, model);
  req.model = model;
  return {
    url: ctx.baseUrl + submitPath(model),
    method: "POST",
    headers: authHeaders(ctx),
    body: req,
    action: hasImage(req) ? "image_to_video" : "text_to_video",
  };
}

function errorText(body) {
  if (!body || typeof body !== "object") return "";
  const e = body.error;
  if (e && typeof e === "object") return trimmed(e.message || e.code);
  if (typeof e === "string") return e;
  if (body.success === false || (body.code && body.code !== "success" && body.code !== 0 && body.message)) return trimmed(body.message);
  return "";
}

function taskIdOf(body) {
  const data = plainObject(body && body.data) || {};
  return trimmed(body.task_id || body.id || data.task_id || data.id);
}

export function parseSubmitResponse(ctx, resp) {
  const body = resp.body || {};
  const err = errorText(body);
  const id = taskIdOf(body);
  if (!id) throw new Error(err || "upstream returned no task id");
  return { taskId: id, taskData: body };
}

export function extractUsage(ctx) {
  if (ctx.usagePurpose === "billing_ratios") return null;
  const req = ctx.requestBody || {};
  const model = ctx.upstreamModel || ctx.model;
  if (isKling4(model)) {
    const op = trimmed(req._relay_kling_op || "").toLowerCase();
    const isDraft = op === "draft" || (trimmed(req.draft_id) && !Array.isArray(req.contents));
    let res = kling4Resolution(req, model);
    let secs = kling4Seconds(req, model);
    if (isDraft) {
      res = trimmed(req._relay_kling_draft_resolution) || "1080p";
      const ds = Number(req._relay_kling_draft_seconds);
      secs = Number.isFinite(ds) && ds > 0 ? Math.ceil(ds) : 5;
    }
    return {
      video_seconds: secs,
      video_resolution: res,
      video_audio: "on",
      video_src: hasVideoInput(req) ? "video" : "none",
      video_in_images: 0,
      video_in_seconds: 0,
    };
  }
  // 没写分辨率时按该模型最高档预扣（计费表达式里未登记的档按最高档），完成后按上游回报的实际分辨率结算
  return {
    video_seconds: requestSeconds(req),
    video_resolution: requestResolution(req) || "2160p",
    video_audio: wantsAudio(req) ? "on" : "off",
    video_src: hasVideoInput(req) ? "video" : "none",
    video_in_images: inputImageCount(req),
    video_in_seconds: 0,
  };
}

export function buildQueryRequest(ctx) {
  const model = ctx.upstreamModel || ctx.model;
  if (isKling4(model)) {
    return {
      url: ctx.baseUrl + "/tasks?task_ids=" + encodeURIComponent(ctx.taskId),
      method: "GET",
      headers: { Accept: "application/json", Authorization: "Bearer " + ctx.apiKey },
    };
  }
  return {
    url: ctx.baseUrl + submitPath(model) + "/" + encodeURIComponent(ctx.taskId),
    method: "GET",
    headers: { Accept: "application/json", Authorization: "Bearer " + ctx.apiKey },
  };
}

// 上游有两种查询回包：OpenAI 视频对象 {status: completed, output.video_url} 与 new-api 任务对象 {code, data: {status: SUCCESS, result_url}}
// 可灵 4.0 的 data 是数组（一次可查多个任务），取第一个
function taskView(body) {
  let data = plainObject(body && body.data);
  if (!data && Array.isArray(body && body.data)) data = plainObject(body.data[0]);
  if (data && (data.status !== undefined || data.result_url !== undefined)) return data;
  return body || {};
}

const STATUS = {
  queued: "QUEUED", pending: "QUEUED", submitted: "QUEUED", not_start: "QUEUED", queueing: "QUEUED",
  in_progress: "IN_PROGRESS", processing: "IN_PROGRESS", running: "IN_PROGRESS", generating: "IN_PROGRESS",
  completed: "SUCCESS", succeeded: "SUCCESS", success: "SUCCESS",
  failed: "FAILURE", failure: "FAILURE", cancelled: "FAILURE", canceled: "FAILURE", expired: "FAILURE",
};

function videoUrlOf(view) {
  if (!view || typeof view !== "object") return "";
  const out = plainObject(view.output) || {};
  const content = plainObject(view.content) || {};
  for (const v of [out.video_url, content.video_url, content.url, view.video_url, view.result_url, view.url]) {
    if (/^https?:\/\//.test(trimmed(v))) return trimmed(v);
  }
  // 可灵 4.0：outputs 是 [{type:"video", url}] 数组
  if (Array.isArray(view.outputs)) {
    for (const item of view.outputs) {
      if (!item || typeof item !== "object") continue;
      const t = trimmed(item.type).toLowerCase();
      if (t && t !== "video") continue;
      const u = trimmed(item.url || item.video_url);
      if (/^https?:\/\//.test(u)) return u;
    }
  }
  if (Array.isArray(view.data)) {
    for (const item of view.data) {
      const u = trimmed(item && (item.url || item.video_url));
      if (/^https?:\/\//.test(u)) return u;
    }
  }
  return "";
}

export function parseTaskResult(ctx, body) {
  const view = taskView(body);
  const raw = trimmed(view.status).toLowerCase();
  const status = STATUS[raw];
  if (!status) {
    const err = errorText(body);
    if (err) return { code: 0, status: "FAILURE", progress: "100%", reason: err };
    return { status: "UNKNOWN", reason: "unrecognized status: " + raw };
  }
  let pct = Number(String(view.progress === undefined ? "" : view.progress).replace("%", ""));
  if (!Number.isFinite(pct)) pct = status === "IN_PROGRESS" ? 50 : 30;
  const result = { code: 0, status: status, progress: status === "SUCCESS" || status === "FAILURE" ? "100%" : Math.max(0, Math.min(99, pct)) + "%" };
  if (status === "SUCCESS") {
    const url = videoUrlOf(view);
    if (url) result.url = url;
  }
  if (status === "FAILURE") result.reason = errorText(view) || trimmed(view.message) || trimmed(view.fail_reason) || "task " + raw;
  return result;
}

export function extractUsageOnComplete(_task, _taskResult, body) {
  const view = taskView(body);
  const usage = plainObject(view.usage) || {};
  const md = plainObject(view.metadata) || {};
  const facts = {};
  // 万相等只在 usage.SR 里回报实际短边（如 1080），没写分辨率时靠它结算
  const res = normResolution(view.resolution || view.size || md.resolution || md.size || (usage.SR ? usage.SR + "p" : ""));
  if (res) facts.video_resolution = res;
  const outDur = Array.isArray(view.outputs) && view.outputs[0] ? view.outputs[0].duration : undefined;
  for (const v of [usage.output_seconds, usage.output_video_duration, usage.output_duration, view.duration, view.seconds, md.duration, md.seconds, outDur]) {
    const n = Number(v);
    if (v !== undefined && v !== null && v !== "" && Number.isFinite(n) && n > 0 && n <= 60) {
      facts.video_seconds = Math.ceil(n);
      break;
    }
  }
  // 参考素材：上游回报了就按回报的结算（MiniMax-H3：usage.input_seconds / input_image_count；可灵 4.0：usage.input_duration；
  // happywan / happywan-prime：usage.input_video_duration 是输入视频秒数 —— 2026-12-16 补，之前漏了这个字段导致有参考视频时少收输入视频秒数）
  let inSecRaw;
  for (const v of [usage.input_seconds, usage.input_duration, usage.input_video_duration, view.input_video_duration, md.input_video_duration]) {
    if (v !== undefined && v !== null && v !== "" && Number.isFinite(Number(v))) { inSecRaw = Number(v); break; }
  }
  if (Number.isFinite(inSecRaw) && inSecRaw >= 0 && inSecRaw <= 3600) facts.video_in_seconds = Math.ceil(inSecRaw);
  const inImg = Number(usage.input_image_count);
  if (Number.isFinite(inImg) && inImg >= 0 && inImg <= 100) facts.video_in_images = Math.floor(inImg);
  return Object.keys(facts).length ? facts : null;
}

function artifactUrl(task) {
  const data = (task && task.data) || {};
  return videoUrlOf(taskView(data)) || trimmed(task && task.result_url);
}

export function listArtifacts(task) {
  if (task.status !== "SUCCESS") return [];
  return artifactUrl(task) ? [{ key: "video", type: "video", mimeType: "video/mp4" }] : [];
}

export function buildContentRequest(ctx) {
  if (ctx.artifactKey !== "video") throw new Error("artifact_not_found");
  const url = artifactUrl(ctx);
  if (!url) throw new Error("artifact_not_found");
  return { url: url, method: ctx.clientRequest.method, credentialless: true };
}

export const protocols = {
  openai_video: {
    decodeRequest: function (ctx) {
      if (!ctx.body || ctx.body.kind !== "json") throw new Error("JSON body required");
      const req = plainObject(ctx.body.value);
      if (!req) throw new Error("request body must be an object");
      if (req.metadata !== undefined && !plainObject(req.metadata)) throw new Error("metadata must be an object");
      return {
        kind: "submit",
        model: ctx.model,
        action: hasImage(req) ? "image_to_video" : "text_to_video",
        requestBody: Object.assign({}, req, { model: ctx.model }),
      };
    },
    render: function (ctx, task) {
      const statuses = { NOT_START: "queued", SUBMITTED: "queued", QUEUED: "queued", IN_PROGRESS: "in_progress", SUCCESS: "completed", FAILURE: "failed" };
      const output = {
        id: task.task_id,
        object: "video",
        model: task.properties && task.properties.origin_model_name ? task.properties.origin_model_name : "",
        status: statuses[task.status] || "unknown",
        progress: Number(String(task.progress || "0").replace("%", "")),
        created_at: task.created_at,
      };
      if (task.updated_at && (task.status === "SUCCESS" || task.status === "FAILURE")) output.completed_at = task.updated_at;
      const url = artifactUrl(task);
      if (task.status === "SUCCESS" && url) output.video_url = url;
      if (task.status === "FAILURE") output.error = { message: task.fail_reason || "task failed" };
      return output;
    },
  },
};
