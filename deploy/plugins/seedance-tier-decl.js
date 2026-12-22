// 用量声明插件：只向宿主声明「按 token 计价的 Seedance 模型」的用量字段（tokens / resolution / video_input），
// 让这些模型可以配置模型级 tiered_expr（按分辨率分档的 token 单价）。
//
// 它不声明 routes / protocols / channelTypes，因此不接管任何请求：本模型的请求仍由内置豆包任务插件
// （渠道类型 45）执行，用量事实（facts）也由内置插件产出；本插件只负责让宿主的定价校验知道这些模型
// 有哪些用量键。模型清单由 ops/sync_upstream.py 写入（"__MODELS__" 占位符）。

export const meta = {
  apiVersion: 1,
  key: "seedance-tier",
  name: "Seedance Tier Declarations",
  icon: "Doubao.Color",
  description: {
    en: "Declares token, resolution and reference-video usage fields for token-priced Seedance models so per-resolution pricing can be configured. It does not relay any request.",
    zh: "为按 token 计价的 Seedance 模型声明 tokens / resolution / video_input 用量字段，用于配置按分辨率分档定价；不接管任何请求。",
  },
  version: "1.0.0",
  author: { name: "relay" },
  channelTypes: [],
  models: ["__MODELS__"],
  fetchMode: "per_task",
  upstreams: ["vendor"],
  usageSchema: {
    tokens: {
      type: "number",
      unit: "token",
      description: { en: "Billing tokens reported by the vendor", zh: "上游回报的计费 Token 数" },
    },
    resolution: {
      enum: ["480p", "720p", "1080p", "4k"],
      enumLabels: {
        "480p": { en: "480p", zh: "480p" },
        "720p": { en: "720p", zh: "720p" },
        "1080p": { en: "1080p", zh: "1080p" },
        "4k": { en: "4K", zh: "4K" },
      },
      description: { en: "Output video resolution tier", zh: "输出视频分辨率档" },
    },
    video_input: {
      enum: ["none", "video"],
      enumLabels: {
        none: { en: "No reference video", zh: "无参考视频" },
        video: { en: "With reference video", zh: "有参考视频" },
      },
      description: { en: "Reference video input", zh: "参考视频输入" },
    },
  },
  usageExamples: [
    { label: "480p 4s", facts: { tokens: 38880, resolution: "480p", video_input: "none" } },
    { label: "720p 5s", facts: { tokens: 108000, resolution: "720p", video_input: "none" } },
    { label: "1080p 5s", facts: { tokens: 243000, resolution: "1080p", video_input: "none" } },
  ],
  routes: [],
  protocols: [],
};

export const protocols = {};

// 宿主要求每个任务插件都导出这几个 driver 钩子（注册期只检查可调用，不执行）。
// 本插件不接管请求，所以一律拒绝；真正的请求由内置豆包插件执行。
function declarationsOnly() {
  throw new Error("seedance-tier only declares usage fields; it does not relay requests");
}

export function buildSubmitRequest() { return declarationsOnly(); }
export function parseSubmitResponse() { return declarationsOnly(); }
export function parseTaskResult() { return declarationsOnly(); }
export function buildQueryRequest() { return declarationsOnly(); }
