/* 模型广场：控制台首页（new-api「首页内容」填本页 URL → 以 iframe 嵌在控制台自己的顶栏下面）。
 * 版式与交互对齐 tokease.cn 首页：满宽横幅轮播、左侧筛选栏、玻璃感价格卡片、右侧大抽屉详情（通用与渠道 / 基本信息）。
 * 同一页面还承担「文档」「关于」两个子页：
 *   首页      /market/                 （控制台 / 路由）
 *   文档      /market/  + 宿主发 {page:"docs"}（控制台 /#docs）
 *   关于      /market/?page=about       （控制台「关于」页内容填这个 URL）
 * iframe 是沙箱、无同源权限：数据请求走匿名 CORS；主题 / 语言 / 登录态跟随宿主 postMessage 的 {themeMode, lang, loggedIn, page}；
 * 站内跳转发 {relayNavigate} 给宿主路由（600ms 无 ack 才顶层跳）；抽屉打开时发 {relayModal} 让宿主压暗顶栏。
 * 数据：/market/brand.json（品牌与横幅）、/catalog.json（模型目录，ops/sync_upstream.py 生成）、/public/perf（近 24h 成功率）。
 * catalog 没有的信息（分时时段表、模型发布时间等）一律不展示，不编造。
 */
(function () {
  "use strict";

  var qs = new URLSearchParams(location.search);
  var embedded = window.top !== window.self;
  // 直接打开本页（不在控制台里）时回到控制台首页，保证只有一套顶栏
  if (!embedded && !qs.has("standalone")) {
    location.replace("/" + (qs.get("page") === "docs" ? "#docs" : qs.get("page") === "about" ? "about" : ""));
    return;
  }

  var MIN_SKELETON_MS = 700;   // 数据到了也至少显示这么久的骨架，再淡入（与 tokease 的等待感一致）
  var state = {
    page: qs.get("page") || (location.hash === "#docs" ? "docs" : "home"),
    lang: "zh", brand: {}, catalog: { models: [] }, perf: {}, modelDocs: {}, loggedIn: false, ready: false,
    agentCatalogSig: "",
    // 与 tokease 一致：「热门筛选」其实是排序（热门 / 价格 / 折扣率 / 供应商等级 / 时延），默认热门在前、显示全部，每页 40 张
    f: { q: "", vendor: "", tag: "", supplier: "", sort: "hot" }, pg: 1,
  };
  // 代理价目录的轻量签名：宿主会重复推同一份目录（postMessage 结构化克隆，每次都是新对象），签名没变就不当更新
  function agentCatalogSig(c) {
    var ms = (c && c.models) || [], a = ms[0] || {}, z = ms[ms.length - 1] || {};
    function firstPrice(m) { var r = (m.routes && m.routes[0]) || {}, p = (r.prices && r.prices[0]) || []; return p.join(":"); }
    return [c && c.updated_at || "", c && c.pricing_updated_at || "", ms.length, a.name || "", firstPrice(a), z.name || "", firstPrice(z)].join("|");
  }

  // ---------------------------------------------------------------- 文案
  var EN = {
    "筛选": "Filters", "重置": "Reset", "模糊搜索模型名称": "Search models", "热门筛选": "Popular", "全部": "All", "热门": "Hot",
    "模型类型": "Vendors", "全部模型": "All models", "标签": "Tags", "全部标签": "All tags", "供应商类型": "Supplier", "全部类型": "All types",
    "排序": "Sort", "热门优先": "Popular", "价格最低": "Lowest price", "名称": "Name",
    "价格项": "Item", "平台价": "Price", "代理价": "Agent price", "官方价": "Official", "折扣": "Off", "详情": "Details", "分时计费": "Time-based",
    "按量计费": "Pay as you go", "按秒计费": "Per second", "按张计费": "Per image", "按次计费": "Per call",
    "语音合成": "Speech synthesis", "文本": "Text", "TTS": "TTS",
    "文本": "Text", "视频": "Video", "图片": "Image", "音频": "Audio", "多模态": "Multimodal", "超分": "Upscale",
    "价格": "Price", "折扣率": "Discount", "供应商等级": "Supplier tier", "时延": "Latency", "分页": "Pagination", "上一页": "Previous", "下一页": "Next", "第": "Page ", "页": "",
    "在线 API 文档": "Online API docs", "点击查看 通用与渠道": "Click to view routes", "最低价": "Lowest", "默认使用最低价渠道文档": "Docs for the lowest-price route by default", "使用不带渠道后缀的通用模型名启用自动路由。": "Use the plain model name (no route suffix) to enable auto routing.", "自动路由设置": "Auto routing", "登录后可配置当前模型的自动路由。": "Sign in to configure auto routing for this model.", "API 列表": "API list", "参数说明": "parameters", "参数": "Parameter", "类型": "Type", "必填": "Required", "示例值": "Example",
    "是": "Yes", "否": "No", "请求头": "Headers", "请求示例": "Request example", "响应示例": "Response example", "已打开": "Opened", "的文档": "docs",
    "查看 API 文档": "View API docs", "模型的详细描述和基本特性": "Model description and basic features", "供应商信息": "Supplier",
    "没有符合条件的模型": "No models match the filters", "复制成功": "Copied", "复制": "Copy", "复制模型名": "Copy model name",
    "输入": "Input", "输出": "Output", "缓存读取": "Cache read",
    "近 24 小时": "Last 24 hours", "成功率": "Success rate", "平均耗时": "Avg latency", "调用次数": "Calls",
    "原厂直连": "Vendor direct", "模型原厂": "Vendor direct", "云服务商": "Cloud provider", "公有云": "Cloud provider", "词元工厂": "Token factory", "聚合平台": "Aggregator",
    "用户协议": "Terms", "隐私政策": "Privacy", "LibTV 一键接入": "LibTV setup",
    "用 LibTV 画布出片？一键接入西枢 Seedance": "Using LibTV? Connect to Xishu Seedance in one click",
    "通用与渠道": "Routes", "基本信息": "Overview", "关闭": "Close", "稳定接入": "Stable access", "自动路由，强烈建议": "Auto routing, recommended",
    "可用线路自动进入路由，系统优先选择低价线路，请求失败时自动切换到下一条。": "Available routes join auto routing: the cheapest is tried first and failures switch to the next.",
    "API 文档": "API docs", "查看": "View", "新窗口打开": "Open in new tab", "下载 PDF": "Download PDF", "第一步": "Step 1", "第二步": "Step 2", "第三步": "Step 3",
    "接口地址": "Endpoint", "2选1复制使用": "Copy either", "按工具要求复制 BaseURL 或完整 API 端点即可。": "Copy the BaseURL or the full endpoint, whichever your tool needs.",
    "基础地址": "Base", "用途说明": "Usage",
    "BaseURL 是 OpenAI 兼容客户端的基础地址，路径固定为 /v1，适用于各类 OpenAI SDK、客户端、工作流工具与自建应用的服务地址配置。":
      "BaseURL is the base address for OpenAI-compatible clients (fixed /v1 path) — use it in SDKs, chat clients, workflow tools and your own apps.",
    "完整端点适合直接发 HTTP 请求的场景（curl、脚本、后端服务）。请配合第二步的模型名和第三步的 API Key 一起使用。":
      "Use the full endpoint for raw HTTP calls (curl, scripts, back-end services), together with the model name from step 2 and the API key from step 3.",
    "选择模型名": "Pick a model name", "根据路由策略选择模型名。": "Choose the name according to the routing you want.",
    "自动路由：只写模型名，系统按价格从低到高选线路，失败自动切换。": "Auto routing: just the model name — cheapest route first, automatic failover.",
    "指定线路：固定走这条线路、按该线路价格计费；该线路失败时不会切到其他线路。": "Pinned route: always this route at its price; no failover to other routes.",
    "复制 API Key": "Copy API key", "登录后可创建并复制 API Key": "Sign in to create and copy an API key", "请先登录后继续": "Please sign in first",
    "去登录": "Sign in", "在控制台「令牌」页创建并复制密钥（sk- 开头）": "Create and copy a key (sk-…) on the console Tokens page", "去创建": "Create",
    "线路价格": "Route pricing", "价格信息": "Item", "该线路为分时计费：价格按上游当前时段价同步（上游变价后约 2 分钟生效），以下为当前时段价，实际扣费以使用日志为准。":
      "This route uses time-based pricing; the table shows the current period's price, updated within ~2 minutes of an upstream change — the usage log shows what was actually charged.",
    "该线路为分时计费：不同时段单价可能不同，以下为当前时段价，实际扣费以使用日志为准。":
      "This route uses time-based pricing; the table shows the current period's price — the usage log shows what was actually charged.",
    "自动路由按模型的最低价线路计价（失败切换线路不改变计费），下表为这条线路。": "Auto routing bills at the model's cheapest route (failover does not change the billed price); the table shows that route.",
    "测速延迟": "Latency", "线路": "Route", "供应商": "Supplier", "调用方式": "How to call", "接入示例": "Example",
    "厂商": "Vendor", "类型": "Type", "计费方式": "Billing", "接口": "Endpoint", "可选分辨率": "Resolutions", "线路数": "Routes", "简介": "About",
    "请求体按该模型官方文档的字段原样传（metadata、images、ratio 等原样转发）。按「时长 × 分辨率单价」预扣，出片后按实际时长与分辨率结算，请写明分辨率。":
      "Send the body exactly as in the model's official docs (metadata, images, ratio are passed through). Billed per second × resolution, settled on the actual output; please set the resolution.",
    "multipart 上传音频，按音频秒数计价（向上取整到秒）。": "Upload audio as multipart; billed per audio second (rounded up).",
    "上一张": "Previous", "下一张": "Next", "加载中...": "Loading...",
    "联系信息": "Contact", "联系电话": "Phone", "商务合作邮箱": "Business email", "工作时间": "Hours", "地址": "Address", "微信二维码": "WeChat QR code",
    "扫码添加微信，欢迎沟通合作": "Scan to add us on WeChat", "企业简介": "About us", "核心团队": "Team", "合作伙伴": "Partners",
    "团队介绍即将上线，敬请期待": "Team introduction coming soon", "诚邀公有云厂商、Token 工厂、渠道代理与生态伙伴共建词元网络": "We welcome cloud vendors, token factories, resellers and ecosystem partners",
    "按实际视频 token 计费：token 数 =(24×时长秒+1)×宽×高÷1024（向下取整）。提交时按请求的时长、分辨率、比例用同一公式预扣（不写分辨率按 720p、不写比例按 16:9、不写时长按 5 秒；写 -1 按模型上限），出片后按上游回报的实际 token 结算，多退少补、失败全额退回。":
      "Billed per actual video token: tokens = floor((24×seconds+1)×width×height/1024). The pre-charge uses the same formula on the requested duration, resolution and ratio (defaults: 720p, 16:9, 5s; -1 = model max), then settles on the tokens reported upstream; over-reserved balance is refunded and failed tasks are fully refunded.",
  };
  function t(s) { return state.lang === "en" ? (EN[s] || s) : s; }

  // ---------------------------------------------------------------- 工具
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function $(s, r) { return (r || document).querySelector(s); }
  function $$(s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); }
  function getJSON(url) {
    return fetch(url, { cache: "no-cache", credentials: "omit" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });
  }
  function money(v) {
    if (v == null || isNaN(v)) return "—";
    var a = Math.abs(v), d = a >= 100 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 4 : 6;
    return "¥" + Number(v.toFixed(d)).toString();
  }
  // 折扣：本站价 / 官方价；≥9.95 折视为不打折
  function zhe(ratio) {
    if (ratio == null || !(ratio > 0) || ratio >= 0.995) return null;
    var z = ratio * 10;
    if (state.lang === "en") return "-" + Math.round((1 - ratio) * 100) + "%";
    return (z < 1 ? z.toFixed(2) : z.toFixed(1)).replace(/\.0$/, "") + "折";
  }
  function officialOf(p) { return p[2] != null && p[2] > 0 ? p[2] : null; }   // 官方价（上游列表价），低于本站价也展示
  function offOf(p) { var off = officialOf(p); return off && off >= p[1] ? off : null; }   // 仅官方价≥本站价时用于算折扣
  function discount(p) { var off = offOf(p); return off ? zhe(p[1] / off) : null; }
  function ratioOf(r) {
    // 卡片头部折扣与灵鲸模型广场一致：取各价格项里折扣最大（比例最小）的一档。
    // 之前取「最保守」的一档，缓存读取折扣与输入/输出不同时（如 deepseek-v4-pro 8.3 折 vs 2.9 折）会和上游页面明显对不上。
    var best = null;
    r.prices.forEach(function (p) { var off = offOf(p); if (off) { var z = p[1] / off; if (best == null || z < best) best = z; } });
    return best;
  }
  var ICON = {
    check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>',
    info: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm1 15h-2v-6h2v6Zm0-8h-2V7h2v2Z"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
    copyFill: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 4a3 3 0 0 1 3-3h9a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3h-1V9a4 4 0 0 0-4-4H7V4Z"/><path d="M5 7a3 3 0 0 0-3 3v9a3 3 0 0 0 3 3h9a3 3 0 0 0 3-3v-9a3 3 0 0 0-3-3H5Z"/></svg>',
    search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
    x: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>',
    right: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>',
    left: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 18-6-6 6-6"/></svg>',
    down: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>',
    doc: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M6 2h9l5 5v13a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2Zm2 9v2h8v-2H8Zm0 4v2h6v-2H8Zm0-8v2h4V7H8Z"/></svg>',
    link: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/></svg>',
    list: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/></svg>',
    key: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M15.5 2a6.5 6.5 0 0 0-6.2 8.5L2 17.8V22h4.2v-2.3h2.3v-2.3h2.3l2.7-2.7A6.5 6.5 0 1 0 15.5 2Zm1.8 6.5a1.8 1.8 0 1 1 0-3.6 1.8 1.8 0 0 1 0 3.6Z"/></svg>',
    clock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="17" rx="2"/><path d="M3 9h18M8 2v4M16 2v4"/><circle cx="15.5" cy="15.5" r="3"/><path d="M15.5 14v1.6l1 .8"/></svg>',
    ok: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm-1.2 14.2-4-4 1.4-1.4 2.6 2.6 5.6-5.6 1.4 1.4-7 7Z"/></svg>',
    layers: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 2 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5"/><path d="m3 17 9 5 9-5"/></svg>',
    route: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="6" cy="19" r="3"/><circle cx="18" cy="5" r="3"/><path d="M9 19h8.5a3.5 3.5 0 0 0 0-7h-11a3.5 3.5 0 0 1 0-7H15"/></svg>',
    shield: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z"/><path d="m9 12 2 2 4-4"/></svg>',
    receipt: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 2v20l3-2 3 2 3-2 3 2 3-2 1 .7V2l-1 .7L16 1l-3 2-3-2-3 2-3-2Z"/><path d="M8 8h8M8 12h8M8 16h5"/></svg>',
    eye: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>',
    lock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="11" width="16" height="11" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>',
  };
  // 厂商图标（@lobehub/icons-static-svg，MIT；单色图标在暗色下反色）
  var VENDOR_ICON = {
    "Qwen.Color": "qwen-color", "Doubao.Color": "doubao-color", "Minimax.Color": "minimax-color", "DeepSeek.Color": "deepseek-color",
    "Moonshot": "moonshot", "Zhipu.Color": "zhipu-color", "Kling": "kling-color", "Kling.Color": "kling-color",
    "XiaomiMiMo": "xiaomimimo", "Hunyuan.Color": "hunyuan-color", "Vidu": "vidu-color",
  };
  var MONO = { moonshot: 1, xiaomimimo: 1 };
  var PALETTE = ["#4f6bed", "#0e9f6e", "#d9480f", "#7048e8", "#1c7ed6", "#c2255c", "#2b8a3e", "#e67700"];
  function vendorIcon(m, size) {
    var f = m && VENDOR_ICON[m.vendor_icon];
    if (f) return '<img src="/market/icons/' + f + '.svg" width="' + size + '" height="' + size + '" alt="' + esc(m.vendor) + '"' + (MONO[f] ? ' class="mono-icon"' : "") + ">";
    var h = 0, s = String((m && (m.vendor || m.name)) || "?");
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return '<span class="letter" style="background:' + PALETTE[h % PALETTE.length] + '" aria-hidden="true">' + esc(s.charAt(0).toUpperCase()) + "</span>";
  }
  // 上游的供应商类型换成对客户有意义的说法
  var SUPPLIER = { "官转": "原厂直连", "公有云": "云服务商", "模型原厂": "原厂直连", "AIDC": "词元工厂", "词元工厂": "词元工厂", "企业中转站": "聚合平台", "聚合平台": "聚合平台" };
  function supplierOf(r) { return SUPPLIER[r.supplier] || r.supplier || "云服务商"; }
  function toast(msg) {
    var el = $("#toast");
    el.innerHTML = ICON.ok + "<span>" + esc(msg) + "</span>"; el.hidden = false;
    el.style.animation = "none"; void el.offsetWidth; el.style.animation = "";
    clearTimeout(toast.t); toast.t = setTimeout(function () { el.hidden = true; }, 1600);
  }
  function copy(text) {
    var ok = false, ta = document.createElement("textarea");
    ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(ta);
    if (ok) return toast(t("复制成功"));
    if (navigator.clipboard) navigator.clipboard.writeText(text).then(function () { toast(t("复制成功")); }, function () { toast(text); });
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-copy]");
    if (b) { e.preventDefault(); e.stopPropagation(); copy(b.getAttribute("data-copy")); }
  }, true);

  // ---------------------------------------------------------------- 主题 / 语言 / 子页（跟随控制台）
  function setTheme(mode) {
    var dark = mode === "dark" || (mode === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.classList.toggle("dark", !!dark);
  }
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || typeof d !== "object") return;
    if (d.themeMode) setTheme(d.themeMode);
    var changed = false;
    if (d.lang) {
      var l = /^en/i.test(d.lang) ? "en" : "zh";
      if (l !== state.lang) { state.lang = l; changed = true; }
    }
    if (typeof d.loggedIn === "boolean" && d.loggedIn !== state.loggedIn) { state.loggedIn = d.loggedIn; if (sheet.model) renderSheetBody(); }
    // 代理价：宿主确认登录的是代理（用户分组 agent）后推来代理价目录，整份替换；不是代理了就换回公开价。
    // 宿主在 html class 变化（含打开抽屉时加 relay-modal）时会重发代理目录；按引用比较会被克隆对象误判成换了目录
    // → render() 关掉刚打开的抽屉（代理账号首页点详情闪退），所以按目录签名去重。
    if (d.agentCatalog && Array.isArray(d.agentCatalog.models)) {
      var asig = agentCatalogSig(d.agentCatalog);
      if (asig !== state.agentCatalogSig) {
        state.agentCatalogSig = asig; state.agentCatalog = d.agentCatalog;
        if (applyCatalog()) changed = true;
      }
    }
    if (d.agent === false && state.agentCatalog) { state.agentCatalogSig = ""; state.agentCatalog = null; if (applyCatalog()) changed = true; }
    if (d.closeSheet) { if ($(".doc-sheet")) closeDocSheet(); closeSheet(); }
    var pageChanged = false;
    if (d.page && d.page !== state.page && /^(home|docs|about)$/.test(d.page)) { state.page = d.page; changed = true; pageChanged = true; window.scrollTo(0, 0); }
    // 排行榜 / 搜索里点模型名：宿主回首页后让这里打开该模型详情
    if (typeof d.openModel === "string") {
      try { e.source.postMessage({ relayOpenModelAck: true }, "*"); } catch (er) { /* 忽略 */ }
      if (state.ready) openModelByName(d.openModel); else state.pendingModel = d.openModel;
    }
    // 目录/语言等变化重画列表时，如果抽屉开着（且不是切页）就别把它关掉——applyCatalog 已刷新抽屉内容
    if (changed && state.ready) render(false, !pageChanged && !!sheet.model);
  });

  // ---------------------------------------------------------------- 数据
  function models() { return state.catalog.models || []; }
  function priceLabel() { return state.isAgent ? "代理价" : "平台价"; }
  // 公开目录 / 代理价目录二选一（代理价目录在宿主确认是代理后才推来）；返回是否换了
  function applyCatalog() {
    if (!state.publicCatalog) return false;
    var want = state.agentCatalog || state.publicCatalog;
    if (state.catalog === want) return false;
    state.catalog = want; state.isAgent = want === state.agentCatalog;
    if (sheet.model) {
      var nm = models().filter(function (m) { return m.name === sheet.model.name; })[0];
      if (nm) { sheet.model = nm; renderSheetBody(); }
    }
    return state.ready;
  }
  // 首页热门：后台「首页热门」可追加（add）或整体替换（replace）上游的「热门」标记（/public/site-ext）
  var HOT = { models: [], mode: "" };
  // 客户只写模型名时（自动路由）按「未被 blocklist 排除的最便宜线路」计价。卡片/详情默认展示这一条，
  // 避免目录展示被 blocklist 掉的更便宜线路、实际却按更贵的自动路由线路收费（2026-11-22 独立审核指出：
  // qwen3.8-max-0902 展示 xg ¥7.08 而自动路由 al22 ¥12.00，差 69.5%）。没有 auto 线路时退回第一条。
  function autoRoute(m) {
    var rs = m.routes || [];
    return rs.filter(function (r) { return r.auto; })[0] || rs[0] || null;
  }
  function isHot(m) {
    if (HOT.mode === "replace") return HOT.models.indexOf(m.name) >= 0;
    return m.tags.indexOf("热门") >= 0 || HOT.models.indexOf(m.name) >= 0;
  }
  function billingOf(m) {
    // 与灵鲸模型广场一致：卡片底部统一显示「按量计费」（具体单位看价格表表头）
    return "按量计费";
  }
  function unitLabel(u) {
    if (u === "M tokens") return "/M";
    return state.lang === "en" ? ({ "秒": "/s", "张": "/image", "次": "/call", "万字符": "/10k chars" }[u] || "") : "/" + u;
  }
  // 价格项后缀：·有声（有音轨档）、·含视频输入（Seedance 带参考视频）、·视频生视频（输入视频）、·图生图（带参考图）
  var ITEM_SUFFIX = { "·视频生视频": " · video-to-video", "·含视频输入": " · video input", "·图生图": " · image-to-image", "·有声": " · audio" };
  function itemLabel(s) {
    var base = s, tail = "";
    for (var k in ITEM_SUFFIX) {
      if (base.indexOf(k) >= 0) { base = base.replace(k, ""); tail += state.lang === "en" ? ITEM_SUFFIX[k] : " · " + k.slice(1); }
    }
    if (state.lang === "en") {
      base = base.replace(/^参考图（超出(\d+)张，每张）$/, "Reference image (beyond $1, each)")
                 .replace(/^参考图（无免费，每张）$/, "Reference image (no free, each)")
                 .replace(/^输入视频（每秒）·(.+)$/, "Input video (/s) · $1")
                 .replace(/^输入视频（每秒）$/, "Input video (/s)");
    }
    return (state.lang === "en" ? t(base) : base) + tail;
  }
  // Seedance 按 token 计价：按「5 秒 16:9 一条」折算给个直观价。
  // 官方像素公式 (24×5+1)×宽×高÷1024：480p 2.0 系 864×496 → 50,638 token；2.5 系 854×480 → 48,437；720p 108,900；1080p 245,025；4k 980,100
  var CLIP_TOKENS = { "720p": 108900, "1080p": 245025, "4k": 980100 };
  function clipTokensFor(m, res) {
    if (res === "480p") return (m && /2[-.]5/i.test(m.name || "")) ? 48437 : 50638;
    return CLIP_TOKENS[res] || 0;
  }
  function clipHint(p, unit, m) {
    var tok = clipTokensFor(m, p[0]);
    if (unit !== "M tokens" || !tok) return "";
    var v = p[1] * tok / 1e6;
    return '<small class="clip-hint">' + (state.lang === "en" ? "≈ ¥" + v.toFixed(2) + " / 5s" : "5 秒约 ¥" + v.toFixed(2)) + "</small>";
  }
  function minPrice(m) {
    var r = autoRoute(m); if (!r) return Infinity;
    // 排序按主档价：带参考视频那套单价更低，不拿它当「最低价」
    var main = r.prices.filter(function (p) { return p[0].indexOf("·含视频输入") < 0; });
    return Math.min.apply(null, (main.length ? main : r.prices).map(function (p) { return p[1]; }));
  }
  function counts(key) {
    var out = {};
    models().forEach(function (m) {
      var vals = key === "tag" ? m.tags
        : key === "supplier" ? m.routes.map(supplierOf).filter(function (v, i, a) { return a.indexOf(v) === i; })
          : [m.vendor];
      vals.forEach(function (v) { if (v) out[v] = (out[v] || 0) + 1; });
    });
    var keys = Object.keys(out);
    var FIX = { tag: ["热门", "超分", "多模态", "视频", "图片", "文本", "音频", "ASR", "asr", "TTS"], supplier: ["词元工厂", "聚合平台", "云服务商", "原厂直连"] }[key];
    if (FIX) keys.sort(function (a, b) { var ia = FIX.indexOf(a), ib = FIX.indexOf(b); return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || (a < b ? -1 : 1); });
    else if (key === "vendor") keys.sort(function (a, b) { return a < b ? -1 : a > b ? 1 : 0; });   // 与 tokease 同序：DeepSeek、Minimax、Vidu、可灵、字节跳动…
    else keys.sort(function (a, b) { return out[b] - out[a] || (a < b ? -1 : 1); });
    return keys.map(function (k) { return [k, out[k]]; });
  }
  function filtered() {
    var f = state.f, q = f.q.trim().toLowerCase();
    var list = models().filter(function (m) {
      if (q && (m.name + " " + m.vendor + " " + m.vendor_en + " " + m.tags.join(" ")).toLowerCase().indexOf(q) < 0) return false;
      if (f.vendor && m.vendor !== f.vendor) return false;
      if (f.tag && m.tags.indexOf(f.tag) < 0) return false;
      if (f.supplier && !m.routes.some(function (r) { return supplierOf(r) === f.supplier; })) return false;
      return true;
    });
    var order = { text: 0, video: 1, image: 2, audio: 3 };
    var SUP_RANK = { "原厂直连": 0, "云服务商": 1, "词元工厂": 2, "聚合平台": 3 };
    var supRank = function (m) { return Math.min.apply(null, m.routes.map(function (r) { var k = SUP_RANK[supplierOf(r)]; return k == null ? 9 : k; }).concat([9])); };
    var lat = function (m) { var v = (autoRoute(m) || {}).latency_ms; return v && v > 0 && v <= 60000 ? v : 1e9; };
    var rat = function (m) { var v = ratioOf(autoRoute(m) || { prices: [] }); return v == null ? 9 : v; };
    list.sort(function (a, b) {
      if (f.sort === "discount") return (rat(a) - rat(b)) || (isHot(b) - isHot(a)) || a.name.localeCompare(b.name);
      if (f.sort === "supplier") return (supRank(a) - supRank(b)) || (isHot(b) - isHot(a)) || a.name.localeCompare(b.name);
      if (f.sort === "latency") return (lat(a) - lat(b)) || a.name.localeCompare(b.name);
      if (f.sort === "price") {
        var ua = (autoRoute(a) || {}).unit || "", ub = (autoRoute(b) || {}).unit || "";
        if (ua !== ub) return (order[a.category] - order[b.category]) || ua.localeCompare(ub);
        return minPrice(a) - minPrice(b);
      }
      if (f.sort === "name") return a.name.localeCompare(b.name);
      return (isHot(b) - isHot(a)) || (order[a.category] - order[b.category]) || a.name.localeCompare(b.name);
    });
    return list;
  }
  function navLink(path, label, cls) {
    return '<a class="' + cls + '" href="' + esc(path) + '" target="_top" data-nav>' + label + "</a>";
  }
  // 站内跳转交给控制台路由（不整页重载）；控制台没回应时退回普通的顶层跳转
  var navWait = null;
  function navigate(href) {
    closeSheet(true);
    try { window.parent.postMessage({ relayNavigate: href }, "*"); } catch (er) { /* 忽略 */ }
    clearTimeout(navWait);
    navWait = setTimeout(function () { try { window.top.location.href = href; } catch (er) { location.href = href; } }, 600);
  }
  document.addEventListener("click", function (e) {
    var a = e.target.closest("a[data-nav]");
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.button) return;
    e.preventDefault();
    navigate(a.getAttribute("href"));
  });
  window.addEventListener("message", function (e) { if (e.data && e.data.relayNavAck) clearTimeout(navWait); });

  // ---------------------------------------------------------------- 横幅（满宽底图 + 标题 + 一句话；宣传运营方）
  function defaultBanner(b) {
    var op = b.operator || "西部产投", name = b.name || "西枢词元";
    return [
      { title: name, text: op + "旗下企业级大模型 API 服务平台 · 一个接口、一套密钥接入主流国产模型", link: "/register",
        title_en: name, text_en: "Enterprise LLM API platform by " + op + " — one endpoint and one key for leading models" },
      { title: "多线路冗余，故障自动切换", text: "每个模型接入多家供应线路，按价格从低到高自动路由；单条线路异常时自动切到下一条", link: "/#docs",
        title_en: "Multiple routes, automatic failover", text_en: "Several supply routes per model, cheapest first; if one fails the next takes over" },
      { title: "提示词与回复正文不留存", text: "平台只记录计费所需的用量；视频出片逐条核验官方签名，真实模型率公开可查", link: "/about",
        title_en: "Prompts and replies are never stored", text_en: "Only billing usage is recorded; every video is checked against the vendor's signature" },
      { title: "对公结算，在线开票", text: "企业客户在控制台在线申请增值税发票，用量按密钥、按模型逐条可查", link: "/dashboard",
        title_en: "Company billing, online invoices", text_en: "Request VAT invoices in the console; every call is itemised per key and per model" },
    ];
  }
  function slides() {
    var b = state.brand, list = (b.banner && b.banner.length ? b.banner : defaultBanner(b));
    return list.map(function (s, i) {
      var en = state.lang === "en";
      var title = String((en && s.title_en) || s.title || "").replace(/<\/?em>/g, "");
      var text = (en && s.text_en) || s.text || "";
      var link = s.link || (s.cta && s.cta[0] && s.cta[0][0]) || "";
      if (state.loggedIn && link === "/register") link = "/dashboard";
      var img = s.image && /^(https?:\/\/|\/(?!\/))/.test(s.image) ? s.image : "/market/hero/h" + (i % 4 + 1) + ".svg";
      // bare：底图已排好字（宣传图），不叠遮罩和标题，标题只作无障碍名称
      return { title: title, text: text, link: /^\/(?!\/)/.test(link) ? link : "", img: img, bare: !!s.bare };
    });
  }
  function heroHTML() {
    var list = slides();
    var html = list.map(function (s, i) {
      return '<div class="hero-slide' + (i ? "" : " on") + '" aria-hidden="' + (i ? "true" : "false") + '">' +
        '<img src="' + esc(s.img) + '" alt="" ' + (i ? 'loading="lazy"' : 'loading="eager"') + ' decoding="async" draggable="false">' +
        (s.bare ? '<h2 class="sr-only">' + esc(s.title) + "</h2>" :
        '<div class="hero-shade" aria-hidden="true"></div><div class="hero-body"><div class="hero-text">' +
        '<h2 role="heading">' + esc(s.title) + "</h2>" + (s.text ? "<p>" + esc(s.text) + "</p>" : "") + "</div></div>") +
        (s.link ? '<a class="hero-link" href="' + esc(s.link) + '" target="_top" data-nav aria-label="' + esc(s.title) + '"' + (i ? ' tabindex="-1"' : "") + "></a>" : "") + "</div>";
    }).join("");
    var ctl = list.length > 1 ? '<button type="button" class="hero-arrow prev" aria-label="' + t("上一张") + '">' + ICON.left + "</button>" +
      '<button type="button" class="hero-arrow next" aria-label="' + t("下一张") + '">' + ICON.right + "</button>" +
      '<div class="hero-dots">' + list.map(function (_, i) {
        return '<button type="button" data-slide="' + i + '"' + (i ? "" : ' class="on"') + ' aria-label="' + (i + 1) + " / " + list.length + '"></button>';
      }).join("") + "</div>" : "";
    var allBare = list.every(function (s) { return s.bare; });
    return '<section class="home-hero-carousel' + (allBare ? " is-bare" : "") + '" aria-label="' + esc(state.brand.name || "") + '">' + html + ctl + "</section>";
  }
  var timer = null;
  function startSlides() {
    clearInterval(timer);
    var root = $(".home-hero-carousel"); if (!root) return;
    var ss = $$(".hero-slide", root), dots = $$(".hero-dots button", root), i = 0;
    if (ss.length < 2) return;
    function go(n) {
      ss[i].classList.remove("on"); ss[i].setAttribute("aria-hidden", "true"); dots[i].classList.remove("on");
      var a = $(".hero-link", ss[i]); if (a) a.tabIndex = -1;
      i = (n + ss.length) % ss.length;
      ss[i].classList.add("on"); ss[i].setAttribute("aria-hidden", "false"); dots[i].classList.add("on");
      a = $(".hero-link", ss[i]); if (a) a.tabIndex = 0;
    }
    function auto() { clearInterval(timer); timer = setInterval(function () { go(i + 1); }, 5000); }
    dots.forEach(function (d) { d.addEventListener("click", function () { go(+d.getAttribute("data-slide")); auto(); }); });
    $(".hero-arrow.prev", root).addEventListener("click", function () { go(i - 1); auto(); });
    $(".hero-arrow.next", root).addEventListener("click", function () { go(i + 1); auto(); });
    root.addEventListener("mouseenter", function () { clearInterval(timer); });
    root.addEventListener("mouseleave", auto);
    // 手机：左右滑动切换（窄屏宣传图隐藏了箭头）
    var x0 = null;
    root.addEventListener("touchstart", function (e) { x0 = e.touches[0].clientX; }, { passive: true });
    root.addEventListener("touchend", function (e) {
      if (x0 == null) return;
      var dx = e.changedTouches[0].clientX - x0; x0 = null;
      if (Math.abs(dx) > 40) { go(i + (dx < 0 ? 1 : -1)); auto(); }
    }, { passive: true });
    auto();
  }

  // ---------------------------------------------------------------- 首页：左侧筛选
  var SUP_TAG = { "词元工厂": "t-green", "聚合平台": "t-lime", "云服务商": "t-green", "原厂直连": "t-yellow" };
  function group(key, variant, title, items, allLabel, iconFn, supplierTags) {
    var cur = state.f[key], total = models().length;
    return '<div class="sbg sbg-' + variant + '"><div class="sbg-title">' + t(title) + '</div><div class="sbg-list">' +
      '<button type="button" class="sbg-button' + (cur ? "" : " on") + '" data-f="' + key + '" data-v="" aria-pressed="' + !cur + '"><span class="sbg-content"><span class="lbl">' + t(allLabel) +
      '</span><span class="sbg-badge">' + total + "</span></span></button>" + items.map(function (it) {
        var on = cur === it[0];
        return '<button type="button" class="sbg-button' + (on ? " on" : "") + '" data-f="' + key + '" data-v="' + esc(it[0]) + '" aria-pressed="' + on + '"><span class="sbg-content">' +
          (iconFn ? '<span class="sbg-icon">' + iconFn(it[0]) + "</span>" : "") +
          (supplierTags ? '<span class="s-tag ' + (SUP_TAG[it[0]] || "t-green") + '"><span>' + esc(t(it[0])) + "</span></span>" : '<span class="lbl">' + esc(t(it[0])) + "</span>") +
          '<span class="sbg-badge">' + it[1] + "</span></span></button>";
      }).join("") + "</div></div>";
  }
  var SORTS = [["hot", "热门"], ["price", "价格"], ["discount", "折扣率"], ["supplier", "供应商等级"], ["latency", "时延"]];
  function renderSortSelect() {
    var box = $("#sortsel"); if (!box) return;
    var cur = SORTS.filter(function (o) { return o[0] === state.f.sort; })[0] || SORTS[0];
    box.innerHTML = '<button type="button" class="hfs-trigger" aria-haspopup="listbox" aria-expanded="false" data-sortbtn><span class="prefix">' + t("热门筛选") + '</span><span class="hfs-val">' +
      t(cur[1]) + '</span><span class="arrow">' + ICON.down + "</span></button>" +
      '<div class="hfs-pop" role="listbox" hidden>' + SORTS.map(function (o) {
        var on = o[0] === state.f.sort;
        return '<div class="hfs-opt' + (on ? " on" : "") + '" role="option" aria-selected="' + on + '" tabindex="0" data-sortopt="' + o[0] + '"><span class="ck">' + (on ? ICON.check : "") + "</span><span>" + t(o[1]) + "</span></div>";
      }).join("") + "</div>";
  }
  function sidebarFilters() {
    var byVendor = {};
    models().forEach(function (m) { if (!byVendor[m.vendor]) byVendor[m.vendor] = m; });
    return group("vendor", "violet", "模型类型", counts("vendor"), "全部模型", function (v) { return vendorIcon(byVendor[v], 16); }) +
      group("tag", "rose", "标签", counts("tag"), "全部标签") +
      group("supplier", "blue", "供应商类型", counts("supplier"), "全部类型", null, true);
  }
  function sidebarHTML() {
    return '<aside class="home-model-sidebar"><div class="home-sidebar-header"><div class="home-sidebar-title"><h2>' + t("筛选") +
      '</h2><button type="button" class="s-btn" data-reset>' + t("重置") + "</button></div>" +
      '<div class="home-sidebar-tools"><label class="home-filter-input">' + ICON.search +
      '<input id="q" type="search" autocomplete="off" placeholder="' + t("模糊搜索模型名称") + '" aria-label="' + t("模糊搜索模型名称") + '" value="' + esc(state.f.q) + '"></label>' +
      '<div class="home-filter-select" id="sortsel"></div></div></div>' +
      '<div class="home-sidebar-filters" id="filters">' + sidebarFilters() + "</div></aside>";
  }

  // ---------------------------------------------------------------- 首页：模型卡片（home-model-card）
  var CAT_TAG = { text: ["文本", "t-orange"], video: ["视频", "t-cyan"], image: ["图片", "t-amber"], audio: ["音频", "t-blue"] };
  var EXTRA_TAG = { "多模态": "t-lblue", "ASR": "t-indigo", "超分": "t-violet" };
  function tag(label, cls) { return '<span class="s-tag ' + cls + '"><span>' + esc(t(label)) + "</span></span>"; }
  function routeChip(r, cls) {
    var home = cls === "home-model-route-chip";
    // 首页卡片上的线路 chip 是按钮：点一下复制线路后缀（与 tokease 一致，title「copy 后缀」）
    return (home ? '<button type="button" class="' + cls + '" title="copy ' + esc(r.slug) + '" data-copy-route="' + esc(r.slug) + '">' : '<span class="' + cls + '" title="' + esc(t(supplierOf(r)) + " · " + r.slug) + '">') +
      '<span class="' + (home ? "home-model-route-chip-supplier" : "sup") + '">' + esc(t(supplierOf(r))) + '</span><span class="' + (home ? "home-model-route-chip-dot" : "dot") + '">' + (home ? "." : "·") +
      '</span><span class="' + (home ? "home-model-route-chip-suffix" : "suf") + '">' + esc(r.slug) + "</span>" + (home ? "</button>" : "</span>");
  }
  function hotPill() { return '<span class="home-model-hot-pill"><span class="pill-text">' + t("热门") + "</span></span>"; }
  function timePill() { return '<span class="home-model-time-pricing-pill"><span class="pill-text">' + t("分时计费") + "</span></span>"; }
  function capPills(r) {
    return (r && r.cap_labels && r.cap_labels.length)
      ? r.cap_labels.map(function (lb) { return '<span class="s-tag t-blue"><span>' + esc(lb) + "</span></span>"; }).join("")
      : "";
  }
  function otherLabels(r) {
    var caps = (r && r.cap_labels) || [];
    return ((r && r.labels) || []).filter(function (lb) { return caps.indexOf(lb) < 0; })
      .map(function (lb) { return '<span class="s-tag t-grey"><span>' + esc(lb) + "</span></span>"; }).join("");
  }
  function qualityTag(r) {
    var q = r && r.quality;
    return q ? '<span class="s-tag t-grey">' + (state.lang === "en" ? "Quality " : "质量 ") + esc(q) + "</span>" : "";
  }
  function discountTag(text) { return '<span class="home-model-discount-tag"><span class="pill-text">' + esc(text) + "</span></span>"; }
  function glassTable(r, limit, m) {
    var rows = r.prices.slice(0, limit || 99), u = unitLabel(r.unit);
    return '<div class="glass"><div class="glass-row head"><div>' + t("价格项") + "</div><div>" + t(priceLabel()) + u + "</div><div>" + t("官方价") + u + "</div><div>" + t("折扣") + "</div></div>" +
      rows.map(function (p) {
        var official = officialOf(p), off = offOf(p), d = discount(p);
        return '<div class="glass-row"><div class="it">' + esc(itemLabel(p[0])) + clipHint(p, r.unit, m) + '</div><div class="pp">' + money(p[1]) + '</div><div class="op">' +
          (official ? (off ? "<s>" + money(official) + "</s>" : money(official)) : "—") + "</div><div>" + (d ? '<span class="dz">' + d + "</span>" : "—") + "</div></div>";
      }).join("") + "</div>";
  }
  // 卡片只放前 3 档价格；后面还有档位（如 4k、有声、视频生视频）时写一行提示，免得以为没有这一档
  function morePrices(r, limit) {
    var rest = r.prices.slice(limit);
    if (!rest.length) return "";
    var names = rest.map(function (p) { return itemLabel(p[0]); });
    var big = names.filter(function (x) { return /^(4k|2k)\b/i.test(x); });
    var show = (big.length ? big : names).slice(0, 2).join("、");
    return '<div class="home-model-more-prices">' + (state.lang === "en"
      ? "+" + rest.length + " more tiers (" + esc(show) + (rest.length > 2 ? ", …" : "") + ") · see Details"
      : "另有 " + rest.length + " 档（" + esc(show) + (rest.length > 2 ? " 等" : "") + "），点「详情」看全部") + "</div>";
  }
  // 参考图加价（Seedream 5.0-pro / 5.5）：卡片价格表下方补一行，和灵鲸卡片一致
  function imgRefNote(r) {
    var x = r && r.img_ref;
    if (!x) return "";
    var u = state.lang === "en" ? "/image" : "/张";
    var desc = x.free > 0
      ? (state.lang === "en" ? "first " + x.free + " free, extra charged per image" : "前" + x.free + "张免费，超出每张加收")
      : (state.lang === "en" ? "charged per reference image" : "每张参考图加收");
    return '<div class="home-model-more-prices">' + (state.lang === "en" ? "Reference image +" : "参考图加价 ")
      + money(x.price) + u + " · " + desc + "</div>";
  }
  // 视频模型规格行（对齐灵鲸首页：「文生视频 · 768p · /秒」）
  function videoSpecText(m) {
    if (!m || (m.kind !== "plugin-video" && m.kind !== "volc-seedance-video" && m.kind !== "seedance-video")) return "";
    var r = autoRoute(m) || (m.routes || [])[0];
    if (!r) return "";
    var rs = m.resolutions || [];
    if (rs.length !== 1) return "";   // 多档模型（专线）不显示单档规格行，避免和价格表矛盾
    var res = rs[0] || "";
    var u = r.unit === "秒" ? (state.lang === "en" ? "/s" : "/秒") : "/M token";
    var label = m.video_kind === "i2v" ? (state.lang === "en" ? "Image to video" : "图生视频")
      : m.video_kind === "v2v" ? (state.lang === "en" ? "Video to video" : "视频生视频")
      : (state.lang === "en" ? "Text to video" : "文生视频");
    return label + " · " + res + " · " + u;
  }
  function videoSpecLine(m) {
    var s = videoSpecText(m);
    return s ? '<div class="hm-spec">' + esc(s) + "</div>" : "";
  }
  var TAG_COLORS = { "文本": "t-orange", "视频": "t-cyan", "图片": "t-amber", "音频": "t-blue", "多模态": "t-lblue", "ASR": "t-indigo", "asr": "t-indigo", "超分": "t-violet", "TTS": "t-indigo", "语音": "t-blue" };
  function bottomTags(m) {
    var list = [[billingOf(m), "t-violet"]], seen = {};
    function add(x, cls) { if (!x || x === "热门" || seen[x]) return; seen[x] = 1; list.push([x, cls || TAG_COLORS[x] || "t-grey"]); }
    var c = CAT_TAG[m.category]; if (c) add(c[0], c[1]);
    (m.tags || []).forEach(function (x) { add(x, TAG_COLORS[x] || EXTRA_TAG[x]); });
    var shown = list.slice(0, 3), more = list.length - shown.length;
    return shown.map(function (x) { return tag(x[0], x[1]); }).join("") + (more > 0 ? '<span class="s-tag home-model-more-tag">+' + more + "</span>" : "");
  }
  function cardHTML(m) {
    var r = autoRoute(m) || { prices: [], unit: "", slug: "" }, d = zhe(ratioOf(r));
    var desc = state.lang === "en" ? (m.desc_en || m.desc) : m.desc;
    return '<article class="home-model-card" data-model="' + esc(m.name) + '" tabindex="0" aria-label="' + esc(m.name) + '"><div class="home-model-card-body">' +
      '<div class="hm-head"><div class="hm-icon">' + vendorIcon(m, 32) + '</div><div style="min-width:0"><div class="hm-title-row"><h3 class="home-model-card-title" title="' + esc(m.name) + '">' + esc(m.name) + "</h3>" +
      '<button type="button" class="s-btn s-btn-icon" aria-label="' + t("复制模型名") + '" title="' + t("复制模型名") + '" data-copy="' + esc(m.name) + '">' + ICON.copy + "</button></div>" +
      '<div class="home-model-title-meta">' + (r.slug ? routeChip(r, "home-model-route-chip") : "") + (d ? discountTag((state.isAgent ? (state.lang === "en" ? "Agent " : "代理 ") : "") + d) : "") + (r.timed ? timePill() : "") + (isHot(m) ? hotPill() : "") + "</div></div></div>" +
      videoSpecLine(m) +
      '<div class="home-model-price-block">' + glassTable(r, 3, m) + morePrices(r, 3) + imgRefNote(r) + "</div>" +
      (desc ? '<div class="home-model-description-slot" title="' + t("点击查看 通用与渠道") + '"><span class="home-model-description">' + esc(desc) + "</span></div>" : "") +
      '<div class="hm-foot"><div class="home-model-bottom-tags">' + bottomTags(m) + "</div>" +
      '<button type="button" class="home-model-detail-btn" data-detail="' + esc(m.name) + '">' + t("详情") + ICON.right + "</button></div></div></article>";
  }
  var PAGE = 40;
  function renderCards() {
    var list = filtered(), pages = Math.max(1, Math.ceil(list.length / PAGE));
    if (state.pg > pages) state.pg = pages;
    var cur = list.slice((state.pg - 1) * PAGE, state.pg * PAGE);
    $("#cards").innerHTML = cur.length ? cur.map(cardHTML).join("") : '<div class="empty">' + t("没有符合条件的模型") + "</div>";
    var pg = $("#pager");
    if (!pg) return;
    if (pages <= 1) { pg.innerHTML = ""; pg.hidden = true; return; }
    pg.hidden = false;
    var btn = function (n, html, aria, dis, on) {
      return '<button type="button" class="pg-item' + (on ? " on" : "") + '"' + (dis ? " disabled" : "") + ' data-page="' + n + '" aria-label="' + esc(aria) + '"' + (on ? ' aria-current="page"' : "") + ">" + html + "</button>";
    };
    var h = btn(state.pg - 1, ICON.left, t("上一页"), state.pg <= 1);
    for (var i = 1; i <= pages; i++) h += btn(i, String(i), t("第") + i + t("页"), false, i === state.pg);
    pg.innerHTML = h + btn(state.pg + 1, ICON.right, t("下一页"), state.pg >= pages);
  }
  function gotoPage(n) {
    state.pg = n; renderCards();
    var w = $(".home-model-content"); if (w) window.scrollTo({ top: w.getBoundingClientRect().top + window.scrollY - 16, behavior: "smooth" });
  }
  function renderFilters() { $("#filters").innerHTML = sidebarFilters(); }
  function libtvCTA() {
    return '<a class="libtv-cta" href="/libtv" target="_blank" rel="noopener">' +
      '<span class="libtv-cta-tag">LibTV</span><span>' + t("用 LibTV 画布出片？一键接入西枢 Seedance") + '</span><span class="libtv-cta-arrow">→</span></a>';
  }
  function renderHome() {
    $("#view").innerHTML = heroHTML() + libtvCTA() + '<div class="home-model-layout">' + sidebarHTML() +
      '<div class="home-model-content"><div class="home-model-card-wrapper"><div class="home-model-cards-grid" id="cards"></div>' +
      '<nav class="home-model-pagination" id="pager" aria-label="' + t("分页") + '" hidden></nav></div></div></div>' + featuresHTML();
    renderSortSelect(); renderCards(); startSlides();
    var lay = $(".home-model-layout");
    lay.addEventListener("input", function (e) { if (e.target.id === "q") { state.f.q = e.target.value; state.pg = 1; renderCards(); } });
    var closePop = function () { var pop = $(".hfs-pop"); if (pop && !pop.hidden) { pop.hidden = true; $("[data-sortbtn]").setAttribute("aria-expanded", "false"); } };
    document.addEventListener("click", function (e) { if (!e.target.closest("#sortsel")) closePop(); });
    lay.addEventListener("keydown", function (e) {
      var o = e.target.closest && e.target.closest("[data-sortopt]");
      if (o && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); o.click(); }
      if (e.key === "Escape") closePop();
    });
    lay.addEventListener("click", function (e) {
      if (e.target.closest("[data-sortbtn]")) {
        var pop = $(".hfs-pop"); pop.hidden = !pop.hidden; $("[data-sortbtn]").setAttribute("aria-expanded", String(!pop.hidden));
        if (!pop.hidden) { var on = $(".hfs-opt.on", pop); if (on) on.focus(); }
        return;
      }
      var so = e.target.closest("[data-sortopt]");
      if (so) { state.f.sort = so.getAttribute("data-sortopt"); state.pg = 1; renderSortSelect(); renderCards(); return; }
      var pgb = e.target.closest("[data-page]");
      if (pgb) { if (!pgb.disabled) gotoPage(+pgb.getAttribute("data-page")); return; }
      var rc = e.target.closest("[data-copy-route]");
      if (rc) { e.stopPropagation(); copy(rc.getAttribute("data-copy-route")); return; }
      var c = e.target.closest("[data-f]");
      if (c) { state.f[c.getAttribute("data-f")] = c.getAttribute("data-v"); state.pg = 1; renderFilters(); renderCards(); return; }
      if (e.target.closest("[data-reset]")) {
        state.f = { q: "", vendor: "", tag: "", supplier: "", sort: "hot" }; state.pg = 1;
        $("#q").value = ""; renderSortSelect(); renderFilters(); renderCards(); return;
      }
      var s = e.target.closest("[data-sort]");
      if (s) { state.f.sort = s.getAttribute("data-sort"); renderFilters(); renderCards(); return; }
      var card = e.target.closest("[data-detail]") || e.target.closest(".home-model-card");
      if (card) openSheet(card.getAttribute("data-detail") || card.getAttribute("data-model"));
    });
    lay.addEventListener("keydown", function (e) {
      if ((e.key === "Enter" || e.key === " ") && e.target.classList && e.target.classList.contains("home-model-card")) { e.preventDefault(); openSheet(e.target.getAttribute("data-model")); }
    });
  }

  // ---------------------------------------------------------------- 首页底部：平台特性（与 tokease 同版式，文案与配图是我们自己的）
  function featuresHTML() {
    var n = models().length;
    var items = [
      ["/market/features/f1.svg", "一个 API Key，调用全部模型", "统一的 OpenAI 兼容接口，" + n + " 个国内主流模型一套密钥直接调用，现有 SDK 改个地址即可接入。"],
      ["/market/features/f2.svg", "多线路自动切换", "每个模型接入多家供应线路，按价格从低到高自动路由，单条线路异常时自动切到下一条。"],
      ["/market/features/f3.svg", "灵活计费，对公结算", "按实际用量逐条计费，余额不足即拒绝不产生欠费；企业客户可在控制台在线申请发票。"],
      ["/market/features/f4.svg", "正文不留存，用量可查", "提示词与回复不落库、不写日志，只记录计费所需的用量；每次调用的扣费在使用日志里逐条可查。"],
    ];
    if (state.lang === "en") items = [
      ["/market/features/f1.svg", "One API key for every model", "An OpenAI-compatible endpoint for " + n + " models; point your existing SDK at it and go."],
      ["/market/features/f2.svg", "Automatic failover", "Several supply routes per model, tried from cheapest up; a failing route hands over to the next."],
      ["/market/features/f3.svg", "Flexible billing, invoices", "Pay per use with itemised charges; companies can request VAT invoices in the console."],
      ["/market/features/f4.svg", "No content retention", "Prompts and replies are never stored; every call's charge is listed in the usage log."],
    ];
    return '<section class="home-feature-section"><span class="hfs-orb a"></span><span class="hfs-orb b"></span><span class="hfs-orb c"></span><div class="home-feature-grid">' +
      items.map(function (it) {
        return '<div class="home-feature-card"><img src="' + it[0] + '" alt="" loading="lazy"><div><h3>' + esc(it[1]) + "</h3><p>" + esc(it[2]) + "</p></div></div>";
      }).join("") + "</div></section>";
  }

  // ---------------------------------------------------------------- 详情：右侧大抽屉
  var sheet = { model: null, tab: "routes", sel: "auto", lastFocus: null };
  function latencyHTML(ms) {
    if (!ms || ms <= 0 || ms > 60000) return '<span class="lat l0">—</span>';   // 上游测速偶尔回报离谱值，超过 60 秒不展示
    var cls = ms < 1000 ? "l1" : ms < 3000 ? "l2" : ms < 10000 ? "l3" : "l4";
    return '<span class="lat ' + cls + '">' + (ms >= 1000 ? (ms / 1000).toFixed(2) + "s" : ms + "ms") + "</span>";
  }
  function example(m, name) {
    var base = location.origin;
    var H = '  -H "Authorization: Bearer sk-你的密钥" \\\n', J = '  -H "Content-Type: application/json" \\\n';
    var res = (m.resolutions || [])[0] || "720p";
    switch (m.kind) {
      case "plugin-video":
        var img = /i2v|r2v|edit|ref|omni|o1/i.test(m.name) ? ", \"images\": [\"https://example.com/first-frame.jpg\"]" : "";
        return "curl " + base + "/v1/videos \\\n" + H + J + "  -d '{\"model\": \"" + name + "\", \"prompt\": \"黄昏的海边，海浪拍打礁石\", \"duration\": 5, \"resolution\": \"" + res + "\"" + img + "}'\n\n" +
          "# 查询进度，完成后返回 video_url\ncurl " + base + "/v1/videos/{id} \\\n  -H \"Authorization: Bearer sk-你的密钥\"";
      case "volc-seedance-video":
      case "seedance-video":
        return "curl " + base + "/v1/video/generations \\\n" + H + J + "  -d '{\"model\": \"" + name + "\", \"prompt\": \"黄昏的海边，海浪拍打礁石\",\n       \"metadata\": {\"resolution\": \"720p\", \"ratio\": \"16:9\", \"duration\": 5, \"generate_audio\": true}}'\n\n" +
          "# 查询进度\ncurl " + base + "/v1/video/generations/{task_id} \\\n  -H \"Authorization: Bearer sk-你的密钥\"";
      case "image":
        return "curl " + base + "/v1/images/generations \\\n" + H + J + "  -d '{\"model\": \"" + name + "\", \"prompt\": \"一只坐在窗台上的橘猫，写实摄影\", \"size\": \"1024x1024\", \"n\": 1}'";
      case "tts":
        return "curl " + base + "/v1/audio/speech \\\n" + H + J + "  -d '{\"model\": \"" + name + "\", \"input\": \"你好，欢迎使用西枢词元\", \"voice\": \"saturn_zh_female_keainvsheng_tob\"}' --output speech.mp3";
      case "asr":
        return "curl " + base + "/v1/audio/transcriptions \\\n" + H + "  -F \"model=" + name + "\" \\\n  -F \"file=@meeting.mp3\"";
      default:
        return "curl " + base + "/v1/chat/completions \\\n" + H + J + "  -d '{\"model\": \"" + name + "\", \"messages\": [{\"role\": \"user\", \"content\": \"你好\"}], \"stream\": true}'";
    }
  }
  function copyBtn(text, label) {
    return '<button type="button" class="s-btn s-btn-light s-btn-sm" data-copy="' + esc(text) + '" aria-label="' + esc(label || t("复制")) + '">' + ICON.copyFill + "<span>" + t("复制") + "</span></button>";
  }
  function autoRoutes(m) { var a = m.routes.filter(function (r) { return r.auto; }); return a.length ? a : m.routes.slice(0, 1); }
  function selectorHTML(m) {
    var ar = autoRoutes(m), ratios = m.routes.map(ratioOf).filter(function (x) { return x != null && x < 0.995; });
    var range = "";
    if (ratios.length) {
      var lo = Math.min.apply(null, ratios), hi = Math.max.apply(null, ratios), a = zhe(lo), b = zhe(hi);
      range = a === b ? a : a + " ~ " + b;
    }
    var autoCard = '<div class="channel-selector-card auto' + (sheet.sel === "auto" ? " on" : "") + '" role="button" tabindex="0" data-sel="auto" aria-pressed="' + (sheet.sel === "auto") + '"><span class="channel-selector-active-outline"></span><div class="csc-pad">' +
      '<div class="csc-row cw"><span class="channel-route-chip"><span class="sup">' + t("稳定接入") + "</span></span>" + (range ? discountTag(range) : "") + "</div>" +
      '<span class="csc-sub">' + t("自动路由，强烈建议") + '</span><div class="channel-selector-divider"></div>' +
      '<span class="csc-desc">' + t("可用线路自动进入路由，系统优先选择低价线路，请求失败时自动切换到下一条。") + "</span>" +
      '<div class="auto-route-suffix-tags">' + ar.slice(0, 4).map(function (r) { return tag(r.slug, "t-blue"); }).join("") +
      (ar.length > 4 ? '<span class="s-tag t-grey">+' + (ar.length - 4) + "</span>" : "") + "</div></div></div>";
    var cards = m.routes.map(function (r) {
      var on = sheet.sel === r.slug, u = unitLabel(r.unit);
      return '<div class="channel-selector-card' + (on ? " on" : "") + '" role="button" tabindex="0" data-sel="' + esc(r.slug) + '" aria-pressed="' + on + '"><span class="channel-selector-active-outline"></span>' +
        '<div class="csc-top"><div class="csc-row">' + routeChip(r, "channel-route-chip") + qualityTag(r) + "</div>" +
        '<div class="channel-selector-divider"></div>' + ((r.timed || (r.cap_labels && r.cap_labels.length) || (r.labels && r.labels.length)) ? '<div class="mb8">' + (r.timed ? timePill() : "") + capPills(r) + otherLabels(r) + "</div>" : "") +
        '<div class="channel-price-list">' + r.prices.map(function (p) {
          var d = discount(p), off = officialOf(p);
          var badge = d || (off != null && Math.abs(off - p[1]) < 1e-9 ? (state.lang === "en" ? "list" : "原价") : "—");
          return '<span class="channel-price-label">' + esc(itemLabel(p[0])) + '</span><span class="channel-price-value">' + money(p[1]) + u + "</span>" +
            '<span class="channel-price-discount' + (d ? "" : " eq") + '">' + badge + "</span>";
        }).join("") + "</div></div>" +
        '<div class="csc-foot">' + latencyHTML(r.latency_ms) + (r.rpm ? '<span class="csc-rpm">' + r.rpm + " RPM</span>" : "") + '<button type="button" class="s-btn s-btn-sm" data-docs="' + esc(r.slug) + '" aria-label="' + esc(r.slug) + " - " + t("API 文档") + '">' + t("API 文档") + "</button></div></div>";
    }).join("");
    var spec = videoSpecText(m);
    return '<aside class="channel-selector-pane">' +
      (spec ? '<div class="sheet-video-spec"><b>' + (state.lang === "en" ? "Video specs" : "视频规格") + "</b><span>" + esc(spec) + "</span></div>" : "") +
      '<div class="channel-selector-list">' + autoCard + cards + "</div></aside>";
  }
  function priceSection(m) {
    var r = sheet.sel === "auto" ? (autoRoute(m) || null) : m.routes.filter(function (x) { return x.slug === sheet.sel; })[0];
    if (!r) return "";
    var u = unitLabel(r.unit);
    // 详情价格表展开该线路的全部档位（detail_prices，如 480p/720p/1080p、含视频输入、素材加价）；
    // 卡片与线路选择卡只用 prices 的公共最高档一行（与灵鲸一致）
    var rows = r.detail_prices || r.prices;
    return '<section class="d-sec"><div class="tp-head"><div class="tp-l"><span class="tp-icon">' + ICON.clock + "</span><div><b>" + t("线路价格") + "</b><small>" +
      esc(t(supplierOf(r)) + " · " + r.slug) + "</small></div></div>" + '<div class="tp-tags">' + (r.timed ? timePill() : "") + capPills(r) + otherLabels(r) + "</div></div>" +
      '<div class="tp-card"><div class="channel-price-glass-table"><div class="cpg-row head"><span>' + t("价格信息") + "</span><span>" + t(priceLabel()) + u + "</span><span>" + t("官方价") + u + "</span><span>" + t("折扣") + "</span></div>" +
      rows.map(function (p) {
        var official = officialOf(p), off = offOf(p), d = discount(p);
        return '<div class="cpg-row"><span>' + esc(itemLabel(p[0])) + clipHint(p, r.unit, m) + '</span><span class="pp">' + money(p[1]) + "</span><span>" + (official ? (off ? "<s>" + money(official) + "</s>" : money(official)) : "—") +
          "</span><span>" + (d ? '<span class="dz">' + d + "</span>" : "—") + "</span></div>";
      }).join("") + "</div>" +
      (sheet.sel === "auto" ? '<p class="tp-note">' + t("自动路由按模型的最低价线路计价（失败切换线路不改变计费），下表为这条线路。") + "</p>" : "") +
      (r.timed ? '<p class="tp-note">' + t("该线路为分时计费：不同时段单价可能不同，以下为当前时段价，实际扣费以使用日志为准。") + "</p>" : "") +
      (state.isAgent ? '<p class="tp-note">' + t("你当前是代理账号：表格里的「折扣」就是你的代理折扣 = 代理价 ÷ 官方价（下单自动按代理价计费）。") + "</p>" : "") + "</div></section>";
  }
  function apiModelName(m, sel) {
    // 语音合成（seed-tts-2.0）是 extra 模型，只有通用名、没有「模型名/线路」写法
    if (!sel || sel === "auto" || (m && m.kind === "tts")) return m.name;
    return m.name + "/" + sel;
  }
  function docsHTML(m) {
    var base = location.origin, ep = base + (m.endpoint[1] || "/v1/chat/completions"), name = apiModelName(m, sheet.sel);
    var kind = (m.endpoint[1] || "").replace(/^\/v1\//, "").split("/")[0] || "chat";
    return '<section class="channel-detail-content" id="docs-pane">' +
      '<div class="model-api-docs-card"><div class="madc-l"><span class="madc-icon">' + ICON.doc + "</span><div><strong>" + t("API 文档") + "</strong>" +
      (sheet.sel === "auto" && m.routes[0] ? tag("最低价", "t-blue") + '<small class="madc-sub">' + t("默认使用最低价渠道文档") + "：" + esc(apiModelName(m, m.routes[0].slug)) + "</small>" : "") + "</div></div>" +
      '<button type="button" class="s-btn s-btn-light s-btn-sm" data-docopen title="' + t("查看 API 文档") + '">' + t("查看") + "</button></div>" +
      '<section class="d-sec" id="step1"><div class="step-head"><span class="step-badge">' + ICON.link + t("第一步") + '</span><div><div class="step-title">' + t("接口地址") + tag("2选1复制使用", "t-blue") + "</div>" +
      '<div class="step-sub">' + t("按工具要求复制 BaseURL 或完整 API 端点即可。") + "</div></div></div>" +
      '<div class="ep"><div class="ep-h"><b><i></i>BaseURL</b><span>' + t("基础地址") + '</span></div><div class="ep-v"><span class="mono">' + esc(base + "/v1") + "</span>" + copyBtn(base + "/v1", t("复制") + " BaseURL") + "</div>" +
      "<details><summary>" + t("用途说明") + "</summary><div>" + t("BaseURL 是 OpenAI 兼容客户端的基础地址，路径固定为 /v1，适用于各类 OpenAI SDK、客户端、工作流工具与自建应用的服务地址配置。") + "</div></details></div>" +
      '<div class="ep"><div class="ep-h"><b><i class="g"></i>' + esc(kind) + "</b><span>" + esc(m.endpoint[0] || "POST") + '</span></div><div class="ep-v"><span class="mono">' + esc(ep) + "</span>" + copyBtn(ep, t("复制") + " API") + "</div>" +
      "<details><summary>" + t("用途说明") + "</summary><div>" + t("完整端点适合直接发 HTTP 请求的场景（curl、脚本、后端服务）。请配合第二步的模型名和第三步的 API Key 一起使用。") + "</div></details></div></section>" +
      '<section class="d-sec"><div class="step-head"><span class="step-badge">' + ICON.list + t("第二步") + '</span><div><div class="step-title">' + t("选择模型名") + "</div>" +
      '<div class="step-sub">' + (sheet.sel === "auto" ? t("使用不带渠道后缀的通用模型名启用自动路由。") : t("根据路由策略选择模型名。")) + '</div></div></div><div class="name-row"><span class="mono">' + esc(name) + "</span>" + copyBtn(name) + "</div>" +
      '<div class="step-note">' + (sheet.sel === "auto" ? t("自动路由：只写模型名，系统按价格从低到高选线路，失败自动切换。") : t("指定线路：固定走这条线路、按该线路价格计费；该线路失败时不会切到其他线路。")) + "</div></section>" +
      '<section class="d-sec"><div class="step-head"><span class="step-badge">' + ICON.key + t("第三步") + '</span><div><div class="step-title">' + t("复制 API Key") + "</div>" +
      '<div class="step-sub">' + t("登录后可创建并复制 API Key") + '</div></div></div><div class="name-row"><span>' +
      (state.loggedIn ? t("在控制台「令牌」页创建并复制密钥（sk- 开头）") : t("请先登录后继续")) + "</span>" +
      (state.loggedIn ? navLink("/console/token", t("去创建"), "s-btn s-btn-light s-btn-sm") : navLink("/login", t("去登录"), "s-btn s-btn-light s-btn-sm")) + "</div></section>" +
      priceSection(m) + "</section>";
  }
  function basicHTML(m) {
    // 与 tokease 一致：一张「基本信息」卡（描述、供应商信息、标签）；接入示例在「API 文档」抽屉里
    var desc = state.lang === "en" ? (m.desc_en || m.desc) : m.desc;
    if (!desc) { var dd = docFor(m.name); if (dd && dd.summary && dd.summary[0]) desc = dd.summary[0].replace(/`/g, ""); }
    var c = CAT_TAG[m.category], tags = [];
    if (c) tags.push(tag(c[0], c[1]));
    m.tags.forEach(function (x) { if (EXTRA_TAG[x]) tags.push(tag(x, EXTRA_TAG[x])); });
    return '<div class="basic"><section class="d-sec basic-card"><div class="bc-head"><span class="bc-icon">' + ICON.info + "</span><div><b>" + t("基本信息") + "</b><small>" +
      t("模型的详细描述和基本特性") + "</small></div></div>" + (desc ? '<p class="bc-desc">' + esc(desc) + "</p>" : "") +
      '<p class="bc-desc">' + t("供应商信息") + "：" + esc(state.lang === "en" ? m.vendor_en : m.vendor) + " · " + esc(m.endpoint.join(" ")) + "</p>" +
      '<div class="bc-tags">' + tags.join("") + "</div></section></div>";
  }
  function copyBtnPlain(text) { return '<button type="button" class="s-btn s-btn-icon" aria-label="' + t("复制") + '" data-copy="' + esc(text) + '">' + ICON.copy + "</button>"; }
  // 在线 API 文档：从详情抽屉左侧再滑出一个文档抽屉（参数说明 / 请求头 / 请求示例 / 响应示例，都可复制）
  var DOC_PARAMS = {
    chat: [["model", "string", 1, "MODEL"], ["messages", "array", 1, ""], ["messages[].role", "string", 1, "user"], ["messages[].content", "string", 1, "你好"], ["stream", "boolean", 0, "false"], ["max_tokens", "integer", 0, "1024"]],
    seedance: [["model", "string", 1, "MODEL"], ["prompt", "string", 1, "黄昏的海边"], ["metadata.resolution", "string", 0, "720p"], ["metadata.ratio", "string", 0, "16:9"], ["metadata.duration", "integer", 0, "5"], ["metadata.generate_audio", "boolean", 0, "true"]],
    video: [["model", "string", 1, "MODEL"], ["prompt", "string", 1, "黄昏的海边"], ["duration", "integer", 0, "5"], ["resolution", "string", 0, "RES"], ["images", "array", 0, "[\"https://…\"]"], ["metadata", "object", 0, "{}"]],
    image: [["model", "string", 1, "MODEL"], ["prompt", "string", 1, "一只橘猫"], ["size", "string", 0, "1024x1024"], ["n", "integer", 0, "1"]],
    asr: [["model", "string", 1, "MODEL"], ["file", "file", 1, "meeting.mp3"], ["response_format", "string", 0, "json"]],
    tts: [["model", "string", 1, "MODEL"], ["input", "string", 1, "你好，欢迎使用西枢词元"], ["voice", "string", 0, "saturn_zh_female_keainvsheng_tob"], ["response_format", "string", 0, "mp3"]],
  };
  function docKind(m) { return m.kind === "plugin-video" ? "video" : (m.kind === "volc-seedance-video" || m.kind === "seedance-video") ? "seedance" : m.kind === "image" ? "image" : m.kind === "asr" ? "asr" : m.kind === "tts" ? "tts" : "chat"; }
  // 每个模型的使用说明（/market/model-docs.json，ops/gen_model_docs.py 生成）：简介 / 接口 / 参数 / 示例 / 注意事项
  function mdInline(s) {
    return esc(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  }
  function docFor(name) {
    var base = String(name || "").split("/")[0].replace(/~agent$/, "");
    return (state.modelDocs && state.modelDocs[base]) || null;
  }
  function docPriceCard(m) {
    var pinned = sheet && sheet.sel && sheet.sel !== "auto" && m.routes;
    var r = pinned ? m.routes.filter(function (x) { return x.slug === sheet.sel; })[0] : autoRoute(m);
    if (!r) r = (m.routes || [])[0];
    if (!r) return "";
    var rows = r.detail_prices || r.prices || [];
    var u = unitLabel(r.unit);
    return '<section class="ds-card inner"><h4>' + mdInline((pinned ? "价格（当前线路 `" : "价格（自动路由 `") + r.slug + "`，实时）") + '</h4>' +
      '<div style="overflow-x:auto"><table class="ds-table"><thead><tr><th>' + t("价格项") + '</th><th>' + t(priceLabel()) + esc(u) + '</th><th>' + t("官方价") + esc(u) + '</th></tr></thead><tbody>' +
      rows.map(function (p) {
        var off = officialOf(p);
        return "<tr><td>" + mdInline(itemLabel(p[0])) + "</td><td>" + esc(money(p[1])) + "</td><td>" + (off ? esc(money(off)) : "—") + "</td></tr>";
      }).join("") + "</tbody></table></div>" +
      '<p style="margin:8px 0 0;font-size:12px;color:var(--text-2)">' + (pinned ? "以上为当前选中线路的价格；自动路由会按模型的最低价线路计价。实际扣费以使用日志为准。" : "自动路由按模型的最低价线路计价（失败切换线路不改变计费）；其他线路价格见「通用与渠道 → 线路价格」。实际扣费以使用日志为准。") + "</p></section>";
  }
  function showModelDocSheet(m, name, d) {
    var o = document.createElement("div");
    o.className = "doc-sheet";
    o.setAttribute("role", "dialog"); o.setAttribute("aria-label", t("在线 API 文档"));
    var body = "";
    if (d.summary && d.summary.length) {
      body += '<section class="ds-card"><h4>模型说明</h4>' + d.summary.map(function (s) {
        return '<p style="margin:0 0 8px;color:var(--text-1);line-height:1.7;font-size:14px">' + mdInline(s) + "</p>";
      }).join("") + "</section>";
    }
    if (d.api && d.api.length) {
      body += '<section class="ds-card"><h4>' + t("API 列表") + "</h4>" + d.api.map(function (a) {
        return '<div class="ds-api" style="flex-wrap:wrap"><span class="s-tag t-green"><span>' + esc(a.method || "POST") + "</span></span><b>" + esc(a.label || "") +
          '</b><span class="mono" style="word-break:break-all">' + esc(a.path || "") + "</span></div>" +
          (a.desc ? '<p style="margin:0 0 8px 4px;font-size:12.5px;color:var(--text-2);line-height:1.65">' + mdInline(a.desc) + "</p>" : "");
      }).join("") + "</section>";
    }
    (d.params || []).forEach(function (tb) {
      body += '<section class="ds-card inner"><h4>' + mdInline(tb.title || "参数") + '</h4><div style="overflow-x:auto"><table class="ds-table"><thead><tr>' +
        (tb.head || []).map(function (h) { return "<th>" + esc(h) + "</th>"; }).join("") + "</tr></thead><tbody>" +
        (tb.rows || []).map(function (r) { return "<tr>" + r.map(function (c) { return "<td>" + mdInline(c) + "</td>"; }).join("") + "</tr>"; }).join("") +
        "</tbody></table></div></section>";
    });
    (d.examples || []).forEach(function (ex) {
      body += '<section class="ds-card inner"><h4>' + esc(ex.title || t("请求示例")) + "</h4>" + codeBlock(ex.code || "") + "</section>";
    });
    body += docPriceCard(m);
    if (d.notes && d.notes.length) {
      body += '<section class="ds-card inner"><h4>注意事项</h4><ul style="margin:0;padding-left:18px;color:var(--text-1);font-size:13px;line-height:1.8">' +
        d.notes.map(function (n) { return "<li>" + mdInline(n) + "</li>"; }).join("") + "</ul></section>";
    }
    o.innerHTML = '<div class="ds-head"><span class="s-tag t-green"><span>API</span></span><b>' + t("在线 API 文档") + "</b><small>" + esc(name) + '</small><button type="button" class="sheet-close" data-docclose aria-label="' + t("关闭") + '">' + ICON.x + "</button></div>" +
      '<div class="ds-body">' + body + "</div>";
    o.addEventListener("click", function (e) { if (e.target.closest("[data-docclose]")) closeDocSheet(); });
    var sh = $(".sheet"); (sh || document.body).appendChild(o);
    toast(t("已打开") + " " + name + " " + t("的文档"));
  }
  function openDocSheet(m, name) {
    var old = $(".doc-sheet"); if (old) old.remove();
    if (m.docs_url) { openFullDoc(m, name); return; }
    var mdDoc = docFor(name);
    if (mdDoc) { showModelDocSheet(m, name, mdDoc); return; }
    var k = docKind(m), base = location.origin, ep = (m.endpoint[1] || "/v1/chat/completions"), res = (m.resolutions || [])[0] || "720p";
    var title = { chat: "Chat Completions API", seedance: "Video Generations API", video: "Videos API", image: "Image Generations API", asr: "Audio Transcriptions API", tts: "Audio Speech API" }[k];
    var rows = DOC_PARAMS[k].map(function (p) {
      var ex = p[3] === "MODEL" ? name : p[3] === "RES" ? res : p[3];
      return "<tr><td><span class=\"s-tag t-lblue\"><span>" + esc(p[0]) + "</span></span></td><td>" + p[1] + "</td><td>" + (p[2] ? '<span class="s-tag t-red"><span>' + t("是") + "</span></span>" : '<span class="s-tag t-grey"><span>' + t("否") + "</span></span>") + "</td><td>" + esc(ex) + "</td></tr>";
    }).join("");
    var hdr = k === "asr" ? '{\n  "Content-Type": "multipart/form-data",\n  "Authorization": "Bearer sk-你的密钥"\n}' : '{\n  "Content-Type": "application/json",\n  "Authorization": "Bearer sk-你的密钥"\n}';
    var resp = { chat: '{\n  "id": "chatcmpl-…",\n  "object": "chat.completion",\n  "choices": [{"index": 0, "message": {"role": "assistant", "content": "你好！"}}],\n  "usage": {"prompt_tokens": 9, "completion_tokens": 12, "total_tokens": 21}\n}',
      seedance: '{\n  "task_id": "task_…",\n  "status": "queued"\n}\n\n# GET ' + base + '/v1/video/generations/{task_id} 查询，完成后 status=SUCCESS 并返回 result_url',
      video: '{\n  "id": "task_…",\n  "object": "video",\n  "status": "queued"\n}\n\n# GET ' + base + '/v1/videos/{id} 查询，完成后 status=completed 并返回 video_url',
      image: '{\n  "created": 1793000000,\n  "data": [{"url": "https://…/image.png"}]\n}',
      asr: '{\n  "text": "欢迎使用语音识别服务。",\n  "duration": 2.1\n}',
      tts: '# 返回音频二进制（audio/mpeg 等，取决于 response_format），不是 JSON\n# 按 input 的字符数计费：元/万字符 ÷ 10000 × 字符数' }[k];
    var o = document.createElement("div");
    o.className = "doc-sheet";
    o.setAttribute("role", "dialog"); o.setAttribute("aria-label", t("在线 API 文档"));
    o.innerHTML = '<div class="ds-head"><span class="s-tag t-green"><span>API</span></span><b>' + t("在线 API 文档") + "</b><small>" + esc(name) + '</small><button type="button" class="sheet-close" data-docclose aria-label="' + t("关闭") + '">' + ICON.x + "</button></div>" +
      '<div class="ds-body"><section class="ds-card"><h4>' + t("API 列表") + '</h4><div class="ds-api"><span class="s-tag t-green"><span>' + esc(m.endpoint[0] || "POST") + "</span></span><b>" + title + "</b><span>" + esc(ep) + "</span></div>" +
      '<section class="ds-card inner"><h4>' + (k === "asr" ? "Form" : "Body") + " " + t("参数说明") + '</h4><table class="ds-table"><thead><tr><th>' + t("参数") + "</th><th>" + t("类型") + "</th><th>" + t("必填") + "</th><th>" + t("示例值") + "</th></tr></thead><tbody>" + rows + "</tbody></table></section>" +
      '<section class="ds-card inner"><h4>' + t("请求头") + "</h4>" + codeBlock(hdr) + "</section>" +
      '<section class="ds-card inner"><h4>' + t("请求示例") + "</h4>" + codeBlock(example(m, name)) + "</section>" +
      '<section class="ds-card inner"><h4>' + t("响应示例") + "</h4>" + codeBlock(resp) + "</section>" +
      (m.kind === "plugin-video" ? '<p class="hint">' + t("请求体按该模型官方文档的字段原样传（metadata、images、ratio 等原样转发）。按「时长 × 分辨率单价」预扣，出片后按实际时长与分辨率结算，请写明分辨率。") + "</p>" : "") +
      (m.kind === "volc-seedance-video" || m.kind === "seedance-video" ? '<p class="hint">' + t("按实际视频 token 计费：token 数 =(24×时长秒+1)×宽×高÷1024（向下取整）。提交时按请求的时长、分辨率、比例用同一公式预扣（不写分辨率按 720p、不写比例按 16:9、不写时长按 5 秒；写 -1 按模型上限），出片后按上游回报的实际 token 结算，多退少补、失败全额退回。") + "</p>" : "") +
      "</section></div>";
    o.addEventListener("click", function (e) { if (e.target.closest("[data-docclose]")) closeDocSheet(); });
    var sh = $(".sheet"); (sh || document.body).appendChild(o);
    toast(t("已打开") + " " + name + " " + t("的文档"));
  }
  // 有完整接口文档的模型（专线 Seedance：素材库、原生写法等），抽屉里直接嵌整份文档，另给新窗口打开 / 下载 PDF
  function openFullDoc(m, name) {
    var url = m.docs_url, pdf = url.replace(/\.html$/, ".pdf");
    var o = document.createElement("div");
    o.className = "doc-sheet doc-full";
    o.setAttribute("role", "dialog"); o.setAttribute("aria-label", t("在线 API 文档"));
    o.innerHTML = '<div class="ds-head"><span class="s-tag t-green"><span>API</span></span><b>' + t("在线 API 文档") + "</b><small>" + esc(name) + "</small>" +
      '<a class="s-btn s-btn-light s-btn-sm" href="' + esc(url) + '" target="_blank" rel="noopener">' + t("新窗口打开") + "</a>" +
      '<a class="s-btn s-btn-light s-btn-sm" href="' + esc(pdf) + '" target="_blank" rel="noopener" download>' + t("下载 PDF") + "</a>" +
      '<button type="button" class="sheet-close" data-docclose aria-label="' + t("关闭") + '">' + ICON.x + "</button></div>" +
      '<iframe class="ds-frame" src="' + esc(url) + '" title="' + esc(name) + '" loading="lazy"></iframe>';
    o.addEventListener("click", function (e) { if (e.target.closest("[data-docclose]")) closeDocSheet(); });
    var sh = $(".sheet"); (sh || document.body).appendChild(o);
    toast(t("已打开") + " " + name + " " + t("的文档"));
  }
  function closeDocSheet() { var d = $(".doc-sheet"); if (d) { d.classList.add("closing"); setTimeout(function () { d.remove(); }, 180); } }
  function renderSheetBody() {
    var o = $(".sheet"), m = sheet.model; if (!o || !m) return;
    var pane = $(".channel-selector-pane", o), keep = pane ? pane.scrollTop : 0;
    var docs = $("#docs-pane", o), keepR = docs ? docs.scrollTop : 0;
    $$(".tab", o).forEach(function (b) { var on = b.getAttribute("data-tab") === sheet.tab; b.classList.toggle("on", on); b.setAttribute("aria-selected", on); });
    $(".sheet-body", o).innerHTML = sheet.tab === "routes" ? '<div class="model-channel-workspace">' + selectorHTML(m) + docsHTML(m) + "</div>" : basicHTML(m);
    pane = $(".channel-selector-pane", o); if (pane) pane.scrollTop = keep;
    docs = $("#docs-pane", o); if (docs) docs.scrollTop = keepR;
  }
  function openSheet(name) {
    var m = models().filter(function (x) { return x.name === name; })[0];
    if (!m) return;
    closeSheet(true);
    // 与 tokease 一致：详情默认「自动路由」（推荐），客户可点线路卡钉子线路
    sheet = { model: m, tab: "routes", sel: "auto", lastFocus: document.activeElement };
    var o = document.createElement("div");
    o.className = "sheet";
    o.innerHTML = '<div class="sheet-mask" data-close></div><div class="sheet-inner" role="dialog" aria-modal="true" aria-label="' + esc(m.name) + '">' +
      '<div class="sheet-header"><div class="model-detail-header"><div class="mdh-name"><span class="mdh-icon">' + vendorIcon(m, 24) + "</span><p>" + esc(m.name) + "</p></div>" +
      '<div class="tabs" role="tablist"><button type="button" role="tab" class="tab" data-tab="routes">' + t("通用与渠道") + '</button><button type="button" role="tab" class="tab" data-tab="basic">' + t("基本信息") + "</button></div></div>" +
      '<button type="button" class="sheet-close" data-close aria-label="' + t("关闭") + '">' + ICON.x + '</button></div><div class="sheet-body"></div></div>';
    o.addEventListener("click", function (e) {
      if (e.target.closest("[data-close]")) { closeSheet(); return; }
      var tb = e.target.closest("[data-tab]");
      if (tb) { sheet.tab = tb.getAttribute("data-tab"); renderSheetBody(); return; }
      var dc = e.target.closest("[data-docs]");
      if (dc) { sheet.sel = dc.getAttribute("data-docs"); renderSheetBody(); openDocSheet(m, apiModelName(m, sheet.sel)); return; }
      if (e.target.closest("[data-docopen]")) { openDocSheet(m, apiModelName(m, sheet.sel)); return; }
      var sel = e.target.closest("[data-sel]");
      if (sel && !e.target.closest("[data-copy],a,button")) { sheet.sel = sel.getAttribute("data-sel"); renderSheetBody(); }
    });
    o.addEventListener("keydown", function (e) {
      var sel = e.target.closest && e.target.closest("[data-sel]");
      if (sel && e.target === sel && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); sheet.sel = sel.getAttribute("data-sel"); renderSheetBody(); var n = $('[data-sel="' + CSS.escape(sheet.sel) + '"]'); if (n) n.focus(); }
      if (e.key === "Tab") {   // 焦点留在抽屉里
        var f = $$('button, a[href], [tabindex="0"], summary', o).filter(function (x) { return x.offsetParent !== null; });
        if (!f.length) return;
        if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
      }
    });
    document.body.appendChild(o);
    document.body.style.overflow = "hidden";
    renderSheetBody();
    var x = $(".sheet-close", o); if (x) x.focus({ preventScroll: true });
    try { window.parent.postMessage({ relayModal: true }, "*"); } catch (er) { /* 忽略 */ }
  }
  function closeSheet(now) {
    var o = $(".sheet");
    if (!o) return;
    var last = sheet.lastFocus;
    sheet = { model: null, tab: "routes", sel: "auto", lastFocus: null };
    document.body.style.overflow = "";
    try { window.parent.postMessage({ relayModal: false }, "*"); } catch (er) { /* 忽略 */ }
    if (now || matchMedia("(prefers-reduced-motion: reduce)").matches) o.remove();
    else { o.classList.add("closing"); setTimeout(function () { o.remove(); }, 180); }
    if (last && last.focus && document.contains(last)) try { last.focus({ preventScroll: true }); } catch (er) { /* 忽略 */ }
  }
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") { if ($(".doc-sheet")) closeDocSheet(); else closeSheet(); } });

  // ---------------------------------------------------------------- 文档
  function codeBlock(text) { return '<pre class="code">' + copyBtnPlain(text) + "<code>" + esc(text) + "</code></pre>"; }
  function renderDocs() {
    var base = location.origin;
    var rows = [
      ["对话", "POST /v1/chat/completions", "OpenAI 格式；流式输出加 \"stream\": true"],
      ["视频（Seedance 2.x）", "POST /v1/video/generations", "参数放 metadata：resolution / ratio / duration / generate_audio；查询 GET /v1/video/generations/{task_id}"],
      ["视频（MAGI-2 / 万相 / HappyHorse / MiniMax-H3 / 可灵 / Seedance 超分）", "POST /v1/videos", "请求体按该模型官方文档原样传；查询 GET /v1/videos/{id}，完成后返回 video_url。MAGI-2（magi-2）4–30 秒、1080p，参数放 metadata（resolution / duration / ratio / generate_audio），参考图放顶层 images"],
      ["视频（上游官方兼容路径）", "POST /v1/video/generations", "万相 / HappyWan / HappyHorse / magi-2 / 可灵等任务插件模型同样接收：返回 object=video.generation（output.video_url）；查询 GET /v1/video/generations/{id}"],
      ["视频（可灵 4.x 官方原生路径）", "POST /text-to-video/{model} 等", "模型名写在路径最后一段，请求体不传 model：/text-to-video、/image-to-video、/omni-video、/draft-to-video；查询 GET /tasks?task_ids=…（返回可灵原生 {code,data} 形态）"],
      ["图片", "POST /v1/images/generations", "OpenAI 格式：prompt / size / n；Seedream 5.0-pro / 5.5 参考图超出免费张数后每张另加收（见模型详情价格表）"],
      ["语音识别", "POST /v1/audio/transcriptions", "multipart 上传 file + model，按音频秒数计价（向上取整到秒）"],
      ["语音合成（Seed-TTS 2.0）", "POST /v1/audio/speech", "OpenAI 格式：input / voice / response_format；按万字符计价（可用音色见模型详情）"],
      ["模型列表", "GET /v1/models", "当前密钥可用的模型"],
      ["视频（火山方舟官方写法）", "POST /api/v3/contents/generations/tasks", "Seedance（doubao-seedance-2-0-260128 / 2-5-260628）：请求体与火山官方一致；查询、列表、取消见下方第 3 节"],
      ["素材库（火山方舟官方写法）", "POST /v1/api/asset?Action=…&Version=2024-01-01", "CreateAssetGroup / CreateAsset / GetAsset 等，生成时用 asset://素材ID 引用"],
      ["官方原生接口（火山方舟，全模型）", "POST /api/v3/chat/completions 等", "对话、图片、语音、模型列表按方舟官方原生路径接收（见第 3 节），仍经站内计费；/ark/api/v3/ 前缀等价"],
    ];
    var volc = [
      ["提交任务", "POST /api/v3/contents/generations/tasks"],
      ["查询任务", "GET /api/v3/contents/generations/tasks/{id}"],
      ["任务列表", "GET /api/v3/contents/generations/tasks?page_num=1&page_size=20"],
      ["取消 / 删除", "DELETE /api/v3/contents/generations/tasks/{id}"],
    ];
    $("#view").innerHTML = '<div class="wrap page doc"><div class="p-head"><div><h1>接入文档</h1><p>兼容 OpenAI 协议：把 Base URL 换成本站地址、填上密钥即可。</p></div>' +
      navLink("/console/token", "去创建密钥" + ICON.right, "btn btn-primary") + "</div>" +
      '<div class="panel"><h2>1. 快速开始</h2><ol><li>注册并登录控制台，在「令牌」页新建密钥（sk- 开头）。</li><li>在「钱包」充值后即可调用；每次调用的扣费在「使用日志」里逐条可查。</li>' +
      '<li>SDK 的 Base URL 改成 <code class="inl">' + esc(base) + '/v1</code>，API Key 填刚建的密钥。</li></ol>' +
      codeBlock("from openai import OpenAI\n\nclient = OpenAI(base_url=\"" + base + "/v1\", api_key=\"sk-你的密钥\")\nresp = client.chat.completions.create(\n    model=\"deepseek-v4-flash\",\n    messages=[{\"role\": \"user\", \"content\": \"你好\"}],\n)\nprint(resp.choices[0].message.content)") + "</div>" +
      '<div class="panel"><h2>2. 接口一览</h2><div class="dtable"><table><thead><tr><th>能力</th><th>接口</th><th>说明</th></tr></thead><tbody>' +
      rows.map(function (r) { return "<tr><td>" + esc(r[0]) + '</td><td><code class="inl">' + esc(r[1]) + "</code></td><td>" + esc(r[2]) + "</td></tr>"; }).join("") + "</tbody></table></div>" +
      '<p>每个模型都有独立的使用说明：在首页模型广场点卡片「详情」→「API 文档 → 查看」，可看到该模型的简介、接口、请求参数、请求示例、实时价格与注意事项。</p>' +
      '<p>MAGI-2（<code class="inl">magi-2</code>，按秒计费：kz4 ¥0.515/秒 起）的完整参数、请求示例、火山原生写法与计费见 <a href="/market/docs/magi-2.html" target="_blank" rel="noopener">MAGI-2 视频生成接口文档</a>（模型详情「API 文档」也会直接打开该文档）。</p></div>' +
      '<div class="panel" id="volc"><h2>3. 火山方舟官方写法（视频 / 对话 / 图片 / 语音）</h2><p>已按火山方舟官方接口写好的代码不用改请求体：地址换成本站、密钥换成本站 sk- 令牌即可。官方 SDK（Python / Go / Java）把 base_url 设成 <code class="inl">' + esc(base) + '/api/v3</code>。' +
      '参数、素材数量上限（2.0 参考图 9 张 / 视频 3 个 / 音频 3 段，2.5 为 30 / 10 / 10）、素材库 asset://、样片模式（2.5）、错误码都与官方一致；4k 自 2026-12-03 起开放。</p>' +
      '<div class="dtable"><table><thead><tr><th>操作</th><th>接口</th></tr></thead><tbody>' +
      volc.map(function (r) { return "<tr><td>" + esc(r[0]) + '</td><td><code class="inl">' + esc(r[1]) + "</code></td></tr>"; }).join("") + "</tbody></table></div>" +
      codeBlock("from volcenginesdkarkruntime import Ark   # pip install 'volcengine-python-sdk[ark]'\n\nclient = Ark(base_url=\"" + base + "/api/v3\", api_key=\"sk-你的密钥\")\ntask = client.content_generation.tasks.create(\n    model=\"doubao-seedance-2-0-260128\",\n    content=[{\"type\": \"text\", \"text\": \"清晨的城市天际线，航拍缓慢推进\"}],\n    resolution=\"480p\", ratio=\"16:9\", duration=4,\n)\nprint(client.content_generation.tasks.get(task_id=task.id).status)") +
      '<p>完整参数、素材库、样片模式与错误码见 <a href="/market/docs/seedance-yys.html#native" target="_blank" rel="noopener">Seedance 视频生成接口文档</a>（第 5、6、8.6 节）。</p>' +
      '<p>除视频任务外，对话 <code class="inl">POST /api/v3/chat/completions</code>、图片 <code class="inl">POST /api/v3/images/generations</code>、语音合成 <code class="inl">POST /api/v3/audio/speech</code> 与方舟原生 <code class="inl">POST /api/v3/tts/unidirectional</code>、语音识别 <code class="inl">POST /api/v3/audio/transcriptions</code>、模型列表 <code class="inl">GET /api/v3/models</code> 等官方原生路径也同样接收（<code class="inl">/ark/api/v3/</code> 前缀等价），仍经站内闸门计费；官方对话 model id（如 <code class="inl">doubao-seed-2-1-lite-260915</code>）会自动对应站内模型名 <code class="inl">Doubao-seed-2.1-lite</code>。</p></div>' +
      '<div class="panel"><h2>4. 自动路由与指定线路</h2><p>同一个模型通常有多家供应线路、价格不同。只写模型名（如 <code class="inl">deepseek-v4-flash</code>）走自动路由：按价格从低到高选线路，失败自动换下一条；' +
      '模型名后加 <code class="inl">/线路</code>（如 <code class="inl">deepseek-v4-flash/xy2</code>）固定走那一家，按该线路价格计费。各模型的线路与价格见首页卡片的「详情」。</p></div>' +
      '<div class="panel"><h2>5. 计费</h2><ul><li>对话按输入、输出、缓存读取 tokens 分别计价（每百万 tokens）。</li><li>Seedance 视频按视频 tokens 计价；其余视频按「秒 × 分辨率单价」，先按请求预扣，出片后按实际结算。</li>' +
      "<li>图片按张、语音识别按音频秒数、语音合成按万字符计价；部分模型（如 Seedream 参考图）有额外档位，以模型详情价格表为准。</li><li>余额不足时请求会被拒绝，不会产生欠费；企业客户可在控制台「开发票」申请发票。</li></ul></div>" +
      '<div class="panel"><h2>6. 常见错误</h2><div class="dtable"><table><thead><tr><th>HTTP</th><th>含义</th><th>处理</th></tr></thead><tbody>' +
      "<tr><td>401</td><td>密钥无效或已禁用</td><td>检查 Authorization 头，或在「令牌」页重建密钥</td></tr>" +
      "<tr><td>403</td><td>余额不足或无权使用该模型</td><td>充值，或换用密钥允许的模型</td></tr>" +
      "<tr><td>429</td><td>请求过快或并发超限</td><td>降低并发；并发上限随账户余额提高</td></tr>" +
      "<tr><td>503</td><td>该模型暂无可用线路</td><td>稍后重试，或换用其他模型 / 指定其他线路</td></tr></tbody></table></div></div></div>";
  }

  // ---------------------------------------------------------------- 关于（控制台「关于」页 iframe）
  // 「关于」页：版式按甲方给的参考稿（居中品牌标题 → 联系信息卡 + 微信二维码 → 企业简介 → 四张能力卡 → 核心团队 → 合作伙伴）。
  // 文案全部来自 brand.json 的 about_page（运营方自己的内容），没配时用平台默认介绍兜底。正文里 **粗体** 会加粗显示。
  function richText(s) { return esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>"); }
  function renderAbout() {
    var b = state.brand, op = b.operator || "西部产投", ap = b.about_page || {}, c = ap.contact || {};
    var ms = models(), routes = ms.reduce(function (s, m) { return s + m.routes.length; }, 0);
    var title = ap.title || b.name || "";
    var intro = ap.intro && ap.intro.length ? ap.intro : [
      "**" + (b.name || "本平台") + "**由" + op + "运营，面向企业与开发者提供国内主流大模型的统一接入、计量计费与对公结算服务。",
      "平台已接入 " + ms.length + " 个模型、" + routes + " 条供应线路，兼容 OpenAI 标准调用协议；按价格自动路由，单条线路异常自动切换。"];
    var feats = ap.features && ap.features.length ? ap.features : [
      ["智能流量路由", "多渠道竞价与拥塞感知调度，低价优先、故障自动切换"],
      ["全维度计费审计", "按量计费、缓存计费、分时计费，每一次调用可追溯"],
      ["正文不留存", "提示词与回复不落库、不写日志，只记录计费所需的用量"],
      ["对公结算", "企业客户在线申请发票，用量逐条可查，便于部门核算"]];
    var rows = "";
    if (c.phone) rows += '<div class="ab-item"><span>' + t("联系电话") + '</span><a class="ab-big" href="tel:' + esc(String(c.phone).replace(/[^+\d]/g, "")) + '">' + esc(c.phone) + "</a></div>";
    if (c.email) rows += '<div class="ab-item"><span>' + t("商务合作邮箱") + '</span><a class="ab-big" href="mailto:' + esc(c.email) + '" target="_blank" rel="noopener">' + esc(c.email) + "</a></div>";
    var meta = (c.hours ? "<p>" + t("工作时间") + "：" + esc(c.hours) + "</p>" : "") + (c.address ? "<p>" + t("地址") + "：" + esc(c.address) + "</p>" : "");
    var qr = c.wechat_qr ? '<figure class="ab-qr"><img src="' + esc(c.wechat_qr) + '" alt="' + esc(t("微信二维码")) + '" width="180" height="180"><figcaption>' + esc(c.wechat_caption || t("扫码添加微信，欢迎沟通合作")) + "</figcaption></figure>" : "";
    function block(list, empty) {
      if (list && list.length) return '<div class="ab-people">' + list.map(function (x) {
        return '<div class="ab-person">' + (x.logo ? '<img src="' + esc(x.logo) + '" alt="">' : "") + "<b>" + esc(x.name || "") + "</b>" + (x.desc ? "<p>" + esc(x.desc) + "</p>" : "") + "</div>";
      }).join("") + "</div>";
      return '<div class="ab-empty">' + esc(empty) + "</div>";
    }
    $("#view").innerHTML = '<div class="ab">' +
      '<header class="ab-hero">' + (b.favicon || b.logo_data_uri ? '<img class="ab-logo" src="' + esc(b.favicon || b.logo_data_uri) + '" alt="">' : "") +
        "<h1>" + esc(title) + "</h1></header>" +
      (ap.slogan || b.tagline ? '<p class="ab-slogan">' + esc(ap.slogan || b.tagline) + "</p>" : "") + '<i class="ab-bar" aria-hidden="true"></i>' +
      (rows || meta || qr ? '<section class="ab-contact"><div class="ab-contact-main"><h2>' + t("联系信息") + "</h2>" + rows + (meta ? '<div class="ab-meta">' + meta + "</div>" : "") + "</div>" + qr + "</section>" : "") +
      '<section class="ab-sec"><h2>' + t("企业简介") + '</h2><div class="ab-intro">' + intro.map(function (x) { return "<p>" + richText(x) + "</p>"; }).join("") + "</div>" +
        '<div class="ab-feats">' + feats.map(function (f) { return '<div class="ab-feat"><h3>' + esc(f[0]) + "</h3><p>" + esc(f[1]) + "</p></div>"; }).join("") + "</div></section>" +
      '<section class="ab-sec"><h2>' + t("核心团队") + "</h2>" + block(ap.team, ap.team_placeholder || t("团队介绍即将上线，敬请期待")) + "</section>" +
      '<section class="ab-sec"><h2>' + t("合作伙伴") + "</h2>" + block(ap.partners, ap.partners_placeholder || t("诚邀公有云厂商、Token 工厂、渠道代理与生态伙伴共建词元网络")) + "</section>" +
      "</div>";
  }

  // ---------------------------------------------------------------- 渲染
  function render(fade, keepSheet) {
    if (!keepSheet) closeSheet(true);
    clearInterval(timer);
    document.documentElement.lang = state.lang === "en" ? "en" : "zh-CN";
    $$("[data-i18n]").forEach(function (el) { el.textContent = t(el.getAttribute("data-i18n")); });
    var v = $("#view");
    v.classList.toggle("mk-page-bg", state.page === "home");
    v.classList.toggle("ab-page-bg", state.page === "about");
    document.documentElement.classList.toggle("ab-mode", state.page === "about");
    if (state.page === "docs") renderDocs();
    else if (state.page === "about") renderAbout();
    else renderHome();
    v.removeAttribute("aria-busy");
    // 与 tokease 一致：数据到了直接出内容，不做模糊淡入
  }

  // 首页骨架已由 index.html 内联画好；文档/关于子页不需要骨架
  if (state.page !== "home") { var sk = $("#sk"); if (sk) sk.style.display = "none"; }
  var t0 = typeof window.__mkT0 === "number" ? window.__mkT0 : 0;
  function openModelByName(n) { if (state.page === "home" && models().some(function (m) { return m.name === n; })) openSheet(n); }
  getJSON("/public/site-ext").then(function (j) {
    var d = j && j.data;
    if (d && Array.isArray(d.hot_models)) { HOT = { models: d.hot_models, mode: d.hot_mode || "add" }; if (state.ready && state.page === "home") render(); }
  });
  Promise.all([getJSON("/market/brand.json"), getJSON("/catalog.json"), getJSON("/public/perf"), getJSON("/market/model-docs.json")]).then(function (res) {
    state.brand = res[0] || {};
    state.publicCatalog = state.catalog = res[1] && res[1].models ? res[1] : { models: [] };
    applyCatalog();
    state.perf = (res[2] && res[2].data && res[2].data.models) || {};
    state.modelDocs = (res[3] && res[3].docs) || {};
    $$("[data-brand-name]").forEach(function (el) { el.textContent = (state.brand.operator || "") + (state.brand.operator && state.brand.name ? " · " : "") + (state.brand.name || "") + (state.lang === "en" ? " All rights reserved" : " 版权所有"); });
    $$("[data-year]").forEach(function (el) { el.textContent = new Date().getFullYear(); });
    var icp = $("[data-icp]"); if (icp && state.brand.legal_icp) { icp.textContent = state.brand.legal_icp; $("[data-icp-wrap]").hidden = false; }
    var sep = $("[data-legal-sep]"); if (sep) sep.hidden = !(state.brand.legal_user_agreement || state.brand.legal_privacy_policy);
    // 协议正文没配置时不放链接（点进去是空页）
    $$('.foot a[href="/user-agreement"]').forEach(function (a) { a.hidden = !state.brand.legal_user_agreement; });
    $$('.foot a[href="/privacy-policy"]').forEach(function (a) { a.hidden = !state.brand.legal_privacy_policy; });
    var now = window.performance && performance.now ? performance.now() : MIN_SKELETON_MS;
    var wait = state.page === "home" ? Math.max(0, MIN_SKELETON_MS - (now - t0)) : 0;
    setTimeout(function () { state.ready = true; render(state.page === "home"); if (state.pendingModel) { openModelByName(state.pendingModel); state.pendingModel = null; } }, wait);
  });
})();
