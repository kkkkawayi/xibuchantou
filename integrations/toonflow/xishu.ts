/**
 * 西枢词元（西部产投）Toonflow 媒体供应商：Seedance 2.0 / 2.5（专线）。
 *
 * 接口（文档 https://api.xibuchantou.com/market/docs/seedance-yys.html）：
 * - 提交 POST {接口地址}/v1/video/generations（参数放 metadata，素材放 metadata.content）
 * - 查询 GET  {接口地址}/v1/video/generations/{task_id}
 * - 参考视频 / 音频、较大的图片先传 POST {接口地址}/v1/api/asset/upload，换成 72 小时有效的公网地址
 * - 余额   GET  {接口地址}/api/usage/token/
 * 鉴权统一为 Authorization: Bearer sk-…（控制台「令牌管理」创建）。
 */

const rules = [
  {
    type: "input",
    field: "apiKey",
    title: "API Key",
    value: "",
    props: { type: "password", showPassword: true, autocomplete: "off", placeholder: "sk-…，在西枢词元控制台「令牌管理」创建" },
  },
  {
    type: "input",
    field: "baseUrl",
    title: "接口地址",
    value: "https://api.xibuchantou.com",
    props: { placeholder: "https://api.xibuchantou.com；用经销商站点的令牌时改成该站点域名" },
  },
] as const;

const version = "1.0.5";

const DEFAULT_BASE_URL = "https://api.xibuchantou.com";
const UPDATE_BASE_URL = "https://api.xibuchantou.com/market/docs/toonflow";
/** 本站额度单位：500000 = ¥1。 */
const QUOTA_PER_YUAN = 500000;
const SUBMIT_TIMEOUT_MS = 120_000;
const QUERY_TIMEOUT_MS = 60_000;
const UPLOAD_TIMEOUT_MS = 300_000;
const FIRST_POLL_MS = 5_000;
const POLL_MS = 8_000;
const VIDEO_DEADLINE_MS = 60 * 60_000;
/** 本站上传接口单文件上限。 */
const UPLOAD_MAX_BYTES = 30 * 1024 * 1024;
/** 不超过这个大小的图片直接以 data URL 随请求提交，更大的先上传。 */
const INLINE_IMAGE_MAX_BYTES = 4 * 1024 * 1024;

type Config = { apiKey?: string; baseUrl?: string };
type Ctx = ProviderContext<Config>;
type Kind = "image" | "video" | "audio";

interface ModelSpec {
  label: string;
  durationMin: number;
  durationMax: number;
  maxImages: number;
  maxVideos: number;
  maxAudios: number;
  draft: boolean;
  /** 标准价（元 / 百万 token）：[480p·720p, 1080p, 480p·720p 含视频输入, 1080p 含视频输入]。 */
  price: [number, number, number, number];
}

const SPECS: Record<string, ModelSpec> = {
  "doubao-seedance-2-0-260128": {
    label: "Seedance 2.0", durationMin: 4, durationMax: 15, maxImages: 9, maxVideos: 3, maxAudios: 3, draft: false,
    price: [29.9, 33.15, 18.2, 20.15],
  },
  "doubao-seedance-2-5-260628": {
    label: "Seedance 2.5", durationMin: 4, durationMax: 30, maxImages: 30, maxVideos: 10, maxAudios: 10, draft: true,
    price: [45.5, 50.05, 27.3, 29.9],
  },
};

const RATIOS = ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9", "adaptive"];
const RESOLUTIONS = ["480p", "720p", "1080p"];
const FRAME_MODES = ["singleImage", "startEndRequired", "endFrameOptional", "startFrameOptional"];
/** 估价用的输出像素（宽 × 高），按 Seedance 各档位的实际出片尺寸。 */
const PIXELS: Record<string, Record<string, number>> = {
  "480p": { "16:9": 864 * 496, "4:3": 752 * 560, "1:1": 640 * 640, "3:4": 560 * 752, "9:16": 496 * 864, "21:9": 992 * 432 },
  "720p": { "16:9": 1280 * 720, "4:3": 1112 * 834, "1:1": 960 * 960, "3:4": 834 * 1112, "9:16": 720 * 1280, "21:9": 1470 * 630 },
  "1080p": { "16:9": 1920 * 1080, "4:3": 1664 * 1248, "1:1": 1440 * 1440, "3:4": 1248 * 1664, "9:16": 1080 * 1920, "21:9": 2206 * 946 },
};

function fail(message: string): never {
  throw new Error(message);
}

function taskFailed(message: string): Error {
  return Object.assign(new Error(message), { code: "MEDIA_TASK_FAILED" });
}

function abortError(): Error {
  const error = new Error("操作已取消");
  error.name = "AbortError";
  return error;
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(abortError());
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(abortError());
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

function withTimeout(signal: AbortSignal | undefined, ms: number): AbortSignal {
  const timeout = AbortSignal.timeout(ms);
  return signal ? AbortSignal.any([signal, timeout]) : timeout;
}

function readKey(ctx: Ctx): string {
  const key = typeof ctx.config.apiKey === "string" ? ctx.config.apiKey.trim().replace(/^Bearer\s+/i, "") : "";
  if (!key) fail("请先在供应商设置里填写西枢词元的 API Key（sk-…）");
  return key;
}

function readBaseUrl(ctx: Ctx): string {
  const raw = typeof ctx.config.baseUrl === "string" && ctx.config.baseUrl.trim() ? ctx.config.baseUrl.trim() : DEFAULT_BASE_URL;
  if (!URL.canParse(raw)) fail("接口地址不是有效的链接");
  const url = new URL(raw);
  if (url.protocol !== "https:" && url.protocol !== "http:") fail("接口地址必须以 https:// 开头");
  if (url.username || url.password || url.search || url.hash) fail("接口地址只填域名，例如 https://api.xibuchantou.com");
  // 用户常把文档里的 /v1 或 /api/v3 一起粘进来，这里统一去掉。
  return (url.origin + url.pathname).replace(/\/+$/, "").replace(/\/(?:v1|api\/v3|ark\/api\/v3)$/, "");
}

function asObject(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

/** 本站错误统一为 {error:{code,param,message,request_id}}；拼成一句给用户看的话，带请求 ID 方便找客服。 */
function describeError(ctx: Ctx, payload: unknown, status: number): string {
  const body = asObject(payload);
  const error = asObject(body.error);
  const message = typeof error.message === "string" && error.message ? error.message
    : typeof body.message === "string" && body.message ? body.message : "";
  const code = typeof error.code === "string" ? error.code : typeof body.code === "string" ? body.code : "";
  const param = typeof error.param === "string" && error.param ? error.param : "";
  const requestId = typeof error.request_id === "string" ? error.request_id : "";
  const reason = message || ctx.tool.errorMessage(payload) || `HTTP ${status}`;
  const extra = [code && code !== "success" ? code : "", param ? `参数 ${param}` : "", requestId ? `请求 ID ${requestId}` : ""].filter(Boolean).join("，");
  return extra ? `${reason}（${extra}）` : reason;
}

async function readJson(ctx: Ctx, response: Response, what: string): Promise<Record<string, unknown>> {
  const text = await response.text();
  let payload: unknown = text;
  try { payload = text ? JSON.parse(text) : {}; } catch { /* 非 JSON 时按原文报错 */ }
  if (!response.ok) {
    const hint = response.status === 401 ? "（API Key 无效或已禁用）" : response.status === 429 ? "（请求太频繁，请稍后再试）" : "";
    fail(`${what}失败：${describeError(ctx, payload, response.status)}${hint}`);
  }
  if (typeof payload !== "object" || payload === null) fail(`${what}失败：接口返回的不是 JSON（HTTP ${response.status}），请检查接口地址`);
  return payload as Record<string, unknown>;
}

function isPrivateHost(host: string): boolean {
  const h = host.toLowerCase().replace(/^\[|\]$/g, "");
  return h === "localhost" || h.endsWith(".local") || h === "::1" || /^127\./.test(h) || /^10\./.test(h)
    || /^192\.168\./.test(h) || /^172\.(1[6-9]|2\d|3[01])\./.test(h) || /^169\.254\./.test(h) || h === "0.0.0.0";
}

function decodeBase64(data: string): Uint8Array {
  const content = data.replace(/^data:[^;,]+;base64,/, "").replace(/\s/g, "");
  return new Uint8Array(Buffer.from(content, "base64"));
}

function defaultMime(kind: Kind): string {
  return kind === "image" ? "image/png" : kind === "video" ? "video/mp4" : "audio/mpeg";
}

async function upload(ctx: Ctx, key: string, base: string, bytes: Uint8Array, mimeType: string, what: string): Promise<string> {
  if (bytes.byteLength > UPLOAD_MAX_BYTES) {
    fail(`${what}有 ${(bytes.byteLength / 1048576).toFixed(1)} MB，超过 30 MB 上传上限。请压缩后再用，或放到自己的公网地址后登记到素材库（asset://）`);
  }
  const response = await ctx.tool.fetch(`${base}/v1/api/asset/upload`, {
    method: "POST",
    headers: { Authorization: `Bearer ${key}`, "Content-Type": mimeType },
    body: bytes,
    signal: withTimeout(ctx.signal, UPLOAD_TIMEOUT_MS),
  });
  const payload = await readJson(ctx, response, `${what}上传`);
  const result = asObject(payload.Result);
  if (typeof result.URL !== "string" || !result.URL) {
    const error = asObject(asObject(payload.ResponseMetadata).Error);
    fail(`${what}上传失败：${typeof error.Message === "string" ? error.Message : "接口没有返回地址"}`);
  }
  return result.URL;
}

/** 把宿主给的素材变成本站能用的地址：公网链接原样用，小图片转 data URL，视频 / 音频 / 大图片先上传。 */
async function mediaRef(ctx: Ctx, key: string, base: string, input: MediaInput, kind: Kind, what: string): Promise<string> {
  if (!input || typeof input !== "object") fail(`${what}格式无法识别`);
  if (input.type === "url") {
    const url = typeof input.url === "string" ? input.url.trim() : "";
    if (url.startsWith("asset://")) return url;
    if (!URL.canParse(url)) fail(`${what}的链接无效`);
    const parsed = new URL(url);
    if (parsed.protocol === "data:") return url;
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") fail(`${what}必须是 http(s) 链接`);
    if (!isPrivateHost(parsed.hostname)) return url;
    // 本机或内网地址上游拉不到，先下载再传到本站。
    const response = await ctx.tool.fetch(url, { signal: withTimeout(ctx.signal, UPLOAD_TIMEOUT_MS) });
    if (!response.ok) fail(`${what}读取失败：HTTP ${response.status}`);
    const bytes = new Uint8Array(await response.arrayBuffer());
    const mime = (response.headers.get("content-type") || input.mimeType || defaultMime(kind)).split(";")[0].trim();
    return upload(ctx, key, base, bytes, mime, what);
  }
  const mimeType = typeof input.mimeType === "string" && input.mimeType.trim() ? input.mimeType.trim() : defaultMime(kind);
  const bytes = input.type === "base64" ? decodeBase64(typeof input.data === "string" ? input.data : "")
    : input.type === "binary" && input.data ? input.data : fail(`${what}格式无法识别`);
  if (!bytes.byteLength) fail(`${what}是空文件`);
  if (kind === "image" && bytes.byteLength <= INLINE_IMAGE_MAX_BYTES) {
    return `data:${mimeType};base64,${Buffer.from(bytes).toString("base64")}`;
  }
  return upload(ctx, key, base, bytes, mimeType, what);
}

function flattenMode(mode: unknown): string[] {
  const out: string[] = [];
  const visit = (value: unknown) => {
    if (typeof value === "string") out.push(value);
    else if (Array.isArray(value)) value.forEach(visit);
  };
  visit(mode);
  return out;
}

/** Toonflow 的引用标记 {{ref N}} 按「图片 → 视频 → 音频」的顺序换成 Seedance 认得的「图N / 视频N / 音频N」。 */
function rewriteRefs(prompt: string, images: number, videos: number, audios: number): string {
  return prompt.replace(/\{\{ref (\d+)\}\}/g, (match, raw: string) => {
    const n = Number(raw);
    if (n >= 1 && n <= images) return `图${n}`;
    if (n > images && n <= images + videos) return `视频${n - images}`;
    if (n > images + videos && n <= images + videos + audios) return `音频${n - images - videos}`;
    return match;
  });
}

function pickResolution(value: unknown): string | undefined {
  if (value === undefined || value === null || value === "") return undefined;
  const text = String(value).trim().toLowerCase();
  if (!RESOLUTIONS.includes(text)) fail(`分辨率只能选 480p、720p 或 1080p（收到 ${String(value)}）`);
  return text;
}

function pickRatio(value: unknown): string | undefined {
  if (value === undefined || value === null || value === "") return undefined;
  const text = String(value).trim().toLowerCase();
  if (!RATIOS.includes(text)) fail(`画面比例只能是 ${RATIOS.join(" / ")}（收到 ${String(value)}）`);
  return text;
}

function pickDuration(value: unknown, spec: ModelSpec | undefined): number | undefined {
  if (value === undefined || value === null || value === "") return undefined;
  const n = Number(value);
  if (!Number.isInteger(n)) fail(`时长必须是整数秒（收到 ${String(value)}）`);
  if (spec && n !== -1 && (n < spec.durationMin || n > spec.durationMax)) {
    fail(`${spec.label} 的时长是 ${spec.durationMin}–${spec.durationMax} 秒（收到 ${n}）`);
  }
  return n;
}

async function buildBody(ctx: Ctx, key: string, base: string, request: VideoRequest): Promise<Record<string, unknown>> {
  const spec = SPECS[request.model];
  const other = asObject(request.other);
  const modes = flattenMode(request.mode);
  const images = Array.isArray(request.images) ? request.images : [];
  const videos = Array.isArray(request.videos) ? request.videos : [];
  const audios = Array.isArray(request.audios) ? request.audios : [];

  let first = request.firstFrame;
  let last = request.lastFrame;
  let references = images;
  if (!first && images.length && modes.some(mode => FRAME_MODES.includes(mode))) {
    first = images[0];
    references = images.slice(1);
    if (!last && references.length && (modes.includes("startEndRequired") || modes.includes("endFrameOptional"))) {
      last = references[0];
      references = references.slice(1);
    }
  }
  if ((first || last) && (references.length || videos.length || audios.length)) {
    fail("首帧 / 尾帧不能和参考图、参考视频、参考音频同时使用，请只用其中一种");
  }
  if (spec) {
    if (references.length > spec.maxImages) fail(`${spec.label} 最多 ${spec.maxImages} 张参考图`);
    if (videos.length > spec.maxVideos) fail(`${spec.label} 最多 ${spec.maxVideos} 段参考视频`);
    if (audios.length > spec.maxAudios) fail(`${spec.label} 最多 ${spec.maxAudios} 段参考音频`);
  }

  const content: Record<string, unknown>[] = [];
  if (first) content.push({ type: "image_url", image_url: { url: await mediaRef(ctx, key, base, first, "image", "首帧图片") }, role: "first_frame" });
  if (last) content.push({ type: "image_url", image_url: { url: await mediaRef(ctx, key, base, last, "image", "尾帧图片") }, role: "last_frame" });
  for (const [i, item] of references.entries()) {
    content.push({ type: "image_url", image_url: { url: await mediaRef(ctx, key, base, item, "image", `参考图 ${i + 1}`) }, role: "reference_image" });
  }
  for (const [i, item] of videos.entries()) {
    content.push({ type: "video_url", video_url: { url: await mediaRef(ctx, key, base, item, "video", `参考视频 ${i + 1}`) }, role: "reference_video" });
  }
  for (const [i, item] of audios.entries()) {
    content.push({ type: "audio_url", audio_url: { url: await mediaRef(ctx, key, base, item, "audio", `参考音频 ${i + 1}`) }, role: "reference_audio" });
  }

  const prompt = rewriteRefs(typeof request.prompt === "string" ? request.prompt.trim() : "", references.length, videos.length, audios.length);
  if (!prompt) fail("请先填写提示词");

  const draft = other.draft === true;
  if (draft && spec && !spec.draft) fail(`${spec.label} 不支持样片模式，只有 Seedance 2.5 支持`);
  const metadata: Record<string, unknown> = {};
  // 样片只出 480p：不写分辨率，由本站按 480p 出片和计费。
  const resolution = draft ? undefined : pickResolution(firstDefined(request.resolution, other.resolution));
  if (resolution) metadata.resolution = resolution;
  const ratio = pickRatio(firstDefined(request.ratio, other.ratio)) ?? (first ? "adaptive" : undefined);
  if (ratio) metadata.ratio = ratio;
  const duration = pickDuration(firstDefined(request.duration, other.duration), spec);
  if (duration !== undefined) metadata.duration = duration;
  if (typeof request.generateAudio === "boolean") metadata.generate_audio = request.generateAudio;
  metadata.watermark = request.watermark === true;
  if (other.seed !== undefined && other.seed !== null && other.seed !== "") {
    const seed = Number(other.seed);
    if (!Number.isInteger(seed) || seed < -1) fail("随机种子要填 -1（随机）或非负整数");
    metadata.seed = seed;
  }
  if (other.cameraFixed === true) metadata.camera_fixed = true;
  if (draft) metadata.draft = true;
  if (content.length) metadata.content = content;
  return { model: request.model, prompt, metadata };
}

function firstDefined(...values: unknown[]): unknown {
  for (const value of values) if (value !== undefined && value !== null && value !== "") return value;
  return undefined;
}

async function waitForVideo(ctx: Ctx, key: string, base: string, taskId: string, deadline: number, firstWait: number): Promise<MediaAsset[]> {
  let wait = firstWait;
  for (;;) {
    await sleep(wait, ctx.signal);
    wait = POLL_MS;
    if (Date.now() > deadline) fail(`等待视频超时，任务 ${taskId} 可能仍在排队，请稍后在西枢词元控制台「任务日志」查看`);
    let payload: Record<string, unknown>;
    try {
      const response = await ctx.tool.fetch(`${base}/v1/video/generations/${encodeURIComponent(taskId)}`, {
        headers: { Authorization: `Bearer ${key}` },
        signal: withTimeout(ctx.signal, QUERY_TIMEOUT_MS),
      });
      if (response.status >= 500 || response.status === 429) continue; // 网关抖动时继续等，不判失败
      payload = await readJson(ctx, response, "查询视频任务");
    } catch (error) {
      if (ctx.signal?.aborted) throw abortError();
      if (error instanceof Error && /失败：/.test(error.message)) throw error;
      continue; // 网络错误重试
    }
    const data = asObject(payload.data);
    const status = typeof data.status === "string" ? data.status.toUpperCase() : "";
    if (status === "SUCCESS") {
      const url = typeof data.result_url === "string" && data.result_url ? data.result_url
        : asObject(asObject(data.data).content).video_url;
      if (typeof url !== "string" || !url) fail(`任务 ${taskId} 已成功，但没有返回视频地址`);
      return [{ mediaType: "video", type: "url", url, mimeType: "video/mp4" }];
    }
    if (status === "FAILURE" || status === "FAILED" || status === "CANCELLED" || status === "EXPIRED") {
      const upstream = asObject(asObject(data.data).error);
      const code = typeof upstream.code === "string" && upstream.code ? `（${upstream.code}）` : "";
      const reason = typeof data.fail_reason === "string" && data.fail_reason ? data.fail_reason : status;
      throw taskFailed(`视频生成失败：${reason}${code}；费用已自动退回。任务 ID ${taskId}`);
    }
    // SUBMITTED / QUEUED / IN_PROGRESS / NOT_START 等都表示仍在处理。
  }
}

function estimateTokens(pixels: number, seconds: number): number {
  return (pixels * (seconds * 24 + 1)) / 1024;
}

export default {
  id: "xishu",
  label: "西枢词元（西部产投）",
  icon: "https://api.xibuchantou.com/logo.png",
  version,
  apiUrl: "https://api.xibuchantou.com",
  readme: `**西枢词元**（西部产投）提供火山方舟官方 Seedance 2.0 / 2.5 视频生成（专线），按 token 计费，当前普通客户为火山官方价 6.5 折，代理账号 6.1 折（API 所有分辨率含 4K 统一；本工具可选 480p / 720p / 1080p）。

1. 在 [西枢词元控制台](https://api.xibuchantou.com) 注册并充值，在「令牌管理」创建令牌（sk-…）。
2. 把令牌填到上面的 API Key；「接口地址」保持默认。用的是经销商站点的令牌，就改成那个站点的域名。
3. 在视频节点里选「Seedance 2.0」或「Seedance 2.5」即可出片。

- 支持文生视频、首帧 / 首尾帧、多参考图、参考视频、参考音频；分辨率 480p / 720p / 1080p。
- Seedance 2.5 可开「样片模式」：先出便宜的 480p 样片，满意后在控制台或接口里转 1080p 成片。
- 参考视频 / 音频会先上传到本站，72 小时后自动删除；单个文件不超过 30 MB。
- 含真人面部的参考图可能被上游审核拦截（不扣费），可先在控制台做真人认证并登记素材库。
- 失败的任务自动全额退款。接口文档：https://api.xibuchantou.com/market/docs/seedance-yys.html`,
  rules,
  models: [
    {
      id: "doubao-seedance-2-0-260128",
      label: "Seedance 2.0",
      type: "video",
      mode: ["text", "singleImage", "startEndRequired", "endFrameOptional", ["imageReference:9", "videoReference:3", "audioReference:3"]],
      audio: "optional",
      durationResolutionMap: [{ duration: [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], resolution: ["480p", "720p", "1080p"] }],
      rules: [
        { type: "inputNumber", field: "seed", title: "随机种子（-1 为随机）", value: -1, props: { min: -1, precision: 0 } },
        { type: "switch", field: "cameraFixed", title: "固定机位", value: false },
      ],
    },
    {
      id: "doubao-seedance-2-5-260628",
      label: "Seedance 2.5",
      type: "video",
      mode: ["text", "singleImage", "startEndRequired", "endFrameOptional", ["imageReference:30", "videoReference:10", "audioReference:10"]],
      audio: "optional",
      durationResolutionMap: [{
        duration: [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30],
        resolution: ["480p", "720p", "1080p"],
      }],
      rules: [
        { type: "switch", field: "draft", title: "样片模式（固定 480p，低价试片）", value: false },
        { type: "inputNumber", field: "seed", title: "随机种子（-1 为随机）", value: -1, props: { min: -1, precision: 0 } },
        { type: "switch", field: "cameraFixed", title: "固定机位", value: false },
      ],
    },
  ],

  async generateVideo(this: Ctx, request: VideoRequest): Promise<MediaAsset[]> {
    const key = readKey(this);
    const base = readBaseUrl(this);
    const body = await buildBody(this, key, base, request);
    const deadline = Date.now() + VIDEO_DEADLINE_MS;
    // 先记下「正在提交」：万一提交途中程序退出，恢复时不会盲目重提导致重复扣费。
    await this.saveTaskData?.({ kind: "submitting", model: request.model, deadline });
    const response = await this.tool.fetch(`${base}/v1/video/generations`, {
      method: "POST",
      headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: withTimeout(this.signal, SUBMIT_TIMEOUT_MS),
    });
    const payload = await readJson(this, response, "提交视频任务");
    const taskId = typeof payload.task_id === "string" && payload.task_id ? payload.task_id
      : typeof payload.id === "string" && payload.id ? payload.id : "";
    if (!taskId) fail("提交成功但没有返回任务 ID，请到控制台「任务日志」确认，避免重复提交");
    await this.saveTaskData?.({ kind: "video", taskId, model: request.model, deadline });
    return waitForVideo(this, key, base, taskId, deadline, FIRST_POLL_MS);
  },

  async resumeTask(this: Ctx, data: ProviderTaskData): Promise<MediaAsset[]> {
    if (data.kind === "submitting") {
      throw taskFailed("上次提交时程序中断，不确定任务是否已创建。请到西枢词元控制台「任务日志」确认，没有再重新生成，避免重复扣费");
    }
    if (data.kind !== "video" || typeof data.taskId !== "string" || !data.taskId || typeof data.deadline !== "number") {
      throw taskFailed("任务恢复数据无效");
    }
    const deadline = Math.max(data.deadline, Date.now() + 10 * 60_000);
    return waitForVideo(this, readKey(this), readBaseUrl(this), data.taskId, deadline, 0);
  },

  async getBalance(this: Ctx) {
    const key = readKey(this);
    const base = readBaseUrl(this);
    const response = await this.tool.fetch(`${base}/api/usage/token/`, {
      headers: { Authorization: `Bearer ${key}` },
      signal: withTimeout(this.signal, QUERY_TIMEOUT_MS),
    });
    const payload = await readJson(this, response, "查询余额");
    const data = asObject(payload.data);
    const user = asObject(data.user_quota);
    const yuan = (value: unknown) => Math.round((Number(value) / QUOTA_PER_YUAN) * 100) / 100;
    if (typeof user.total_available !== "number") fail("查询余额失败：接口没有返回账户额度");
    return {
      balance: yuan(user.total_available),
      unit: "元",
      keyBalance: data.unlimited_quota === true || typeof data.total_available !== "number" ? null : yuan(data.total_available),
      totalConsumption: typeof user.total_used === "number" ? yuan(user.total_used) : undefined,
    };
  },

  async getPrice(this: Ctx, request: ProviderPriceRequest) {
    if (request.type !== "video") return null;
    const spec = SPECS[request.model];
    if (!spec) return null;
    const other = asObject(request.other);
    const draft = other.draft === true && spec.draft;
    const resolution = draft ? "480p" : String(request.resolution || "720p").toLowerCase();
    const ratio = String(request.ratio || "16:9").toLowerCase();
    const seconds = request.duration === undefined || request.duration === null ? 5 : Number(request.duration);
    if (!PIXELS[resolution] || !Number.isFinite(seconds) || seconds <= 0) return null;
    const table = (request.model === "doubao-seedance-2-5-260628" && resolution === "480p")
      ? Object.assign({}, PIXELS["480p"], { "16:9": 854 * 480, "9:16": 480 * 854, "4:3": 752 * 560, "3:4": 560 * 752, "1:1": 640 * 640, "21:9": 992 * 432 })
      : PIXELS[resolution];
    const pixels = table[ratio] ?? table["16:9"];
    const videos = Array.isArray(request.videos) ? request.videos : [];
    const refSeconds = videos.reduce((sum, item) => sum + (typeof item.duration === "number" ? item.duration : 0), 0);
    if (videos.length && refSeconds <= 0) return null;
    const hd = resolution === "1080p";
    const rate = videos.length ? (hd ? spec.price[3] : spec.price[2]) : (hd ? spec.price[1] : spec.price[0]);
    const tokens = estimateTokens(pixels, seconds + refSeconds);
    const price = (tokens * rate) / 1_000_000;
    return {
      price: `约 ¥${price.toFixed(2)}`,
      tips: `按标准价估算（约 ${Math.round(tokens / 1000)}k token × ¥${rate}/百万）；代理账号更低，实际按出片 token 结算，以控制台扣费为准`,
    };
  },

  async checkForUpdates(this: Ctx) {
    try {
      const response = await this.tool.fetch(`${UPDATE_BASE_URL}/xishu.json`, { signal: withTimeout(this.signal, QUERY_TIMEOUT_MS) });
      if (!response.ok) return { hasUpdate: false, latestVersion: version, notice: "" };
      const info = asObject(await response.json());
      const latest = typeof info.version === "string" ? info.version : version;
      const newer = latest.split(".").map(Number).reduce((cmp, part, i) => cmp || part - (Number(version.split(".")[i]) || 0), 0) > 0;
      return { hasUpdate: newer, latestVersion: latest, notice: typeof info.notice === "string" ? info.notice : "" };
    } catch {
      return { hasUpdate: false, latestVersion: version, notice: "" };
    }
  },

  async updateVendor(this: Ctx): Promise<string> {
    const response = await this.tool.fetch(`${UPDATE_BASE_URL}/xishu.ts`, { signal: withTimeout(this.signal, QUERY_TIMEOUT_MS) });
    if (!response.ok) fail(`下载更新失败：HTTP ${response.status}`);
    return response.text();
  },
} satisfies ProviderDefinition<typeof rules>;
