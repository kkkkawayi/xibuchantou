/* 模型广场：控制台首页（new-api「首页内容」填本页 URL → 以 iframe 嵌在控制台自己的顶栏下面）。
 * 同一页面还承担「文档」「关于」两个子页：
 *   首页      /market/                 （控制台 / 路由）
 *   文档      /market/  + 宿主发 {page:"docs"}（控制台 /#docs，relay-console.js 负责把顶栏「文档」导到这里）
 *   关于      /market/?page=about       （控制台「关于」页内容填这个 URL）
 * iframe 是沙箱、无同源权限：数据请求都走匿名 CORS（nginx 对这几个公开地址放了 Access-Control-Allow-Origin: *），
 * 主题 / 语言跟随宿主 postMessage 的 {themeMode} / {lang}；跳转控制台页面一律 target=_top。
 * 数据：/market/brand.json（品牌与横幅）、/catalog.json（模型目录，ops/sync_upstream.py 生成）、/public/perf（近 24h 成功率）。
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

  var state = {
    page: qs.get("page") || (location.hash === "#docs" ? "docs" : "home"),
    lang: "zh", brand: {}, catalog: { models: [] }, perf: {}, loggedIn: false,
    f: { q: "", hot: "", vendor: "", tag: "", supplier: "", sort: "hot" },
  };

  // ---------------------------------------------------------------- 文案
  var EN = {
    "筛选": "Filters", "重置": "Reset", "模糊搜索模型名称": "Search models", "热门筛选": "Popular", "全部": "All", "热门": "Hot",
    "模型类型": "Vendors", "全部模型": "All models", "标签": "Tags", "全部标签": "All tags", "供应商类型": "Supplier", "全部类型": "All types",
    "价格项": "Item", "平台价": "Price", "官方价": "Official", "折扣": "Off", "详情": "Details", "分时计费": "Time-based",
    "按量计费": "Per token", "按秒计费": "Per second", "按张计费": "Per image", "按次计费": "Per call",
    "文本": "Text", "视频": "Video", "图片": "Image", "音频": "Audio", "多模态": "Multimodal", "超分": "Upscale",
    "个模型": "models", "条线路": "routes", "热门优先": "Popular", "价格最低": "Lowest price", "名称": "Name",
    "没有符合条件的模型": "No models match the filters", "已复制": "Copied", "复制": "Copy",
    "输入": "Input", "输出": "Output", "缓存读取": "Cache read", "单价": "Unit", "视频 tokens": "Video tokens",
    "近 24 小时": "Last 24 hours", "成功率": "Success rate", "平均耗时": "Avg latency", "调用次数": "Calls",
    "调用方式": "How to call", "线路与价格": "Routes & pricing", "接入示例": "Example", "线路": "Route", "供应商": "Supplier",
    "测速延迟": "Latency", "自动路由": "Auto", "价格": "Price", "用户协议": "Terms", "隐私政策": "Privacy",
    "模型原厂": "Vendor direct", "公有云": "Public cloud", "词元工厂": "Token factory", "聚合平台": "Aggregator",
    "按价格从低到高选线路（下表打 ✓ 的参与），某条线路失败自动换下一条。": "Routes are tried from cheapest up (those marked ✓ below); if one fails the next is used.",
    "指定线路": "Pin a route", "固定走某一家供应商、按该线路价格计费，例如": "Always use one supplier, billed at that route's price, e.g.",
    "请求体按该模型官方文档的字段原样传（metadata、images、ratio 等原样转发）。按「时长 × 分辨率单价」预扣，出片后按实际时长与分辨率结算，请写明分辨率。":
      "Send the body exactly as in the model's official docs (metadata, images, ratio are passed through). Billed per second × resolution, settled on the actual output; please set the resolution.",
    "multipart 上传音频，单段建议不超过 5 分钟，按次计价。": "Upload audio as multipart; keep each clip under 5 minutes. Billed per call.",
    "去创建密钥": "Create an API key", "接入文档": "API docs", "条线路": "routes",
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
  function discount(ours, off) {
    if (!ours || !off || off <= 0) return null;
    var z = ours / off * 10;
    if (z >= 9.95) return null;
    if (state.lang === "en") return "-" + Math.round((1 - z / 10) * 100) + "%";
    return (z < 1 ? z.toFixed(2) : z.toFixed(1)).replace(/\.0$/, "") + "折";
  }
  var ICON = {
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
    search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
    x: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M18 6 6 18M6 6l12 12"/></svg>',
    arrow: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>',
    layers: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m12 2 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5"/><path d="m3 17 9 5 9-5"/></svg>',
    route: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="19" r="3"/><circle cx="18" cy="5" r="3"/><path d="M9 19h8.5a3.5 3.5 0 0 0 0-7h-11a3.5 3.5 0 0 1 0-7H15"/></svg>',
    building: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="2" width="16" height="20" rx="2"/><path d="M9 22v-4h6v4M8 6h.01M16 6h.01M12 6h.01M12 10h.01M12 14h.01M16 10h.01M16 14h.01M8 10h.01M8 14h.01"/></svg>',
    shield: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z"/><path d="m9 12 2 2 4-4"/></svg>',
    refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-3-6.7L21 8"/><path d="M21 3v5h-5"/></svg>',
    receipt: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 2v20l3-2 3 2 3-2 3 2 3-2 1 .7V2l-1 .7L16 1l-3 2-3-2-3 2-3-2Z"/><path d="M8 8h8M8 12h8M8 16h5"/></svg>',
    eye: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>',
    lock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="11" width="16" height="11" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>',
    gauge: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 14 16 9"/><path d="M3.3 19a10 10 0 1 1 17.4 0"/></svg>',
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
    size = size || 30;
    var f = m && VENDOR_ICON[m.vendor_icon];
    if (f) return '<img src="/market/icons/' + f + '.svg" width="' + size + '" height="' + size + '" alt="' + esc(m.vendor) + '"' + (MONO[f] ? ' class="mono-icon"' : "") + ">";
    var h = 0, s = String((m && (m.vendor || m.name)) || "?");
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return '<span class="letter" style="background:' + PALETTE[h % PALETTE.length] + ";width:" + size + "px;height:" + size + 'px">' + esc(s.charAt(0).toUpperCase()) + "</span>";
  }
  // 上游的供应商类型换成对客户有意义的说法
  var SUPPLIER = { "官转": "模型原厂", "模型原厂": "模型原厂", "公有云": "公有云", "AIDC": "词元工厂", "词元工厂": "词元工厂", "企业中转站": "聚合平台", "聚合平台": "聚合平台" };
  function supplierOf(r) { return SUPPLIER[r.supplier] || r.supplier || "公有云"; }
  function toast(msg) {
    var el = $("#toast"); el.textContent = msg; el.hidden = false;
    clearTimeout(toast.t); toast.t = setTimeout(function () { el.hidden = true; }, 1400);
  }
  function copy(text) {
    var ok = false, ta = document.createElement("textarea");
    ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(ta);
    if (ok) return toast(t("已复制"));
    if (navigator.clipboard) navigator.clipboard.writeText(text).then(function () { toast(t("已复制")); }, function () { toast(text); });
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
    if (d.lang) {
      var l = /^en/i.test(d.lang) ? "en" : "zh";
      if (l !== state.lang) { state.lang = l; render(); }
    }
    if (typeof d.loggedIn === "boolean" && d.loggedIn !== state.loggedIn) { state.loggedIn = d.loggedIn; if (state.page === "home") render(); }
    if (d.page && d.page !== state.page && /^(home|docs|about)$/.test(d.page)) { state.page = d.page; render(); window.scrollTo(0, 0); }
  });

  // ---------------------------------------------------------------- 数据
  function models() { return state.catalog.models || []; }
  function isHot(m) { return m.tags.indexOf("热门") >= 0; }
  function billingOf(m) {
    var u = (m.routes[0] || {}).unit;
    return u === "秒" ? "按秒计费" : u === "张" ? "按张计费" : u === "次" ? "按次计费" : "按量计费";
  }
  function unitLabel(u) {
    if (u === "M tokens") return "/M";
    return state.lang === "en" ? ({ "秒": "/s", "张": "/image", "次": "/call" }[u] || "") : "/" + u;
  }
  function itemLabel(s) { return state.lang === "en" ? t(s.replace("·有声", "")) + (s.indexOf("·有声") >= 0 ? " · audio" : "") : s.replace("·有声", " · 有声"); }
  function minPrice(m) {
    var r = m.routes[0]; if (!r) return Infinity;
    return Math.min.apply(null, r.prices.map(function (p) { return p[1]; }));
  }
  function counts(key) {
    var out = {};
    models().forEach(function (m) {
      var vals = key === "tag" ? m.tags.filter(function (x) { return x !== "热门"; })
        : key === "supplier" ? m.routes.map(supplierOf).filter(function (v, i, a) { return a.indexOf(v) === i; })
          : [m.vendor];
      vals.forEach(function (v) { if (v) out[v] = (out[v] || 0) + 1; });
    });
    var keys = Object.keys(out);
    if (key === "vendor") keys.sort(function (a, b) { return a < b ? -1 : a > b ? 1 : 0; });
    else keys.sort(function (a, b) { return out[b] - out[a] || (a < b ? -1 : 1); });
    return keys.map(function (k) { return [k, out[k]]; });
  }
  function filtered() {
    var f = state.f, q = f.q.trim().toLowerCase();
    var list = models().filter(function (m) {
      if (q && (m.name + " " + m.vendor + " " + m.vendor_en + " " + m.tags.join(" ")).toLowerCase().indexOf(q) < 0) return false;
      if (f.hot && !isHot(m)) return false;
      if (f.vendor && m.vendor !== f.vendor) return false;
      if (f.tag && m.tags.indexOf(f.tag) < 0) return false;
      if (f.supplier && !m.routes.some(function (r) { return supplierOf(r) === f.supplier; })) return false;
      return true;
    });
    var order = { text: 0, video: 1, image: 2, audio: 3 };
    list.sort(function (a, b) {
      if (f.sort === "price") {
        var ua = (a.routes[0] || {}).unit || "", ub = (b.routes[0] || {}).unit || "";
        if (ua !== ub) return (order[a.category] - order[b.category]) || ua.localeCompare(ub);
        return minPrice(a) - minPrice(b);
      }
      if (f.sort === "name") return a.name.localeCompare(b.name);
      return (isHot(b) - isHot(a)) || (order[a.category] - order[b.category]) || a.name.localeCompare(b.name);
    });
    return list;
  }
  function topLink(path, label, cls, icon) {
    return '<a class="btn ' + cls + '" href="' + path + '" target="_top" data-nav>' + esc(label) + (icon ? ICON[icon] : "") + "</a>";
  }
  // 站内跳转交给控制台路由（不整页重载）；控制台没回应时退回普通的顶层跳转
  var navWait = null;
  document.addEventListener("click", function (e) {
    var a = e.target.closest("a[data-nav]");
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.button) return;
    e.preventDefault();
    var href = a.getAttribute("href");
    closeDialog();
    try { window.parent.postMessage({ relayNavigate: href }, "*"); } catch (er) { /* 忽略 */ }
    clearTimeout(navWait);
    navWait = setTimeout(function () { try { window.top.location.href = href; } catch (er) { location.href = href; } }, 600);
  });
  window.addEventListener("message", function (e) { if (e.data && e.data.relayNavAck) clearTimeout(navWait); });

  // ---------------------------------------------------------------- 横幅（宣传运营方）
  function defaultBanner(b) {
    var op = b.operator || "西部产投";
    return [
      { eyebrow: op + " · " + (b.name || "西枢词元"), title: "企业级大模型 <em>API 服务平台</em>",
        text: op + "运营的大模型接入平台：一个接口、一套密钥，接入 DeepSeek、通义千问、Kimi、智谱、MiniMax、Seedance、可灵等主流国产模型，按量计费、对公结算。",
        creds: "catalog", cta: [["/register", "免费注册", "primary"], ["/dashboard", "进入控制台", "ghost"]],
        eyebrow_en: op + " · " + (b.name || ""), title_en: "Enterprise LLM <em>API platform</em>",
        text_en: "One endpoint and one key for DeepSeek, Qwen, Kimi, GLM, MiniMax, Seedance, Kling and more. Pay as you go, invoices for companies.",
        cta_en: [["/register", "Sign up", "primary"], ["/dashboard", "Open console", "ghost"]] },
      { eyebrow: "稳定可靠", title: "多线路冗余，<em>故障自动切换</em>",
        text: "每个模型接入多家供应线路，按价格从低到高自动路由；单条线路异常时自动切到下一条，业务不中断。也可以用「模型/线路」固定走某一家。",
        creds: [["route", "多线路", "每个模型多家供应商"], ["refresh", "自动切换", "失败自动重试下一条"], ["gauge", "实时测速", "线路延迟与成功率公开"]],
        cta: [["/#docs", "接入文档", "primary"], ["/rankings", "查看排行榜", "ghost"]],
        eyebrow_en: "Reliable", title_en: "Multiple routes, <em>automatic failover</em>",
        text_en: "Every model has several supply routes, picked from cheapest up; if one fails the next takes over. Pin a route with model/route.",
        creds_en: [["route", "Multi-route", "Several suppliers per model"], ["refresh", "Failover", "Retries the next route"], ["gauge", "Live latency", "Latency and success rate"]],
        cta_en: [["/#docs", "API docs", "primary"], ["/rankings", "Rankings", "ghost"]] },
      { eyebrow: "数据安全", title: "提示词与回复 <em>正文不留存</em>",
        text: "平台只记录计费所需的用量，不保存对话正文；视频出片逐条核验官方签名，真实模型率在控制台公开可查。",
        creds: [["lock", "0 留存", "正文不落库、不写日志"], ["eye", "视频验真", "Seedance 2.x 官方签名核验"], ["shield", "额度保护", "按余额限制并发，不会透支"]],
        cta: [["/register", "免费注册", "primary"], ["/about", "了解" + op, "ghost"]],
        eyebrow_en: "Data safety", title_en: "Prompts and replies <em>are never stored</em>",
        text_en: "Only billing usage is recorded, never message content. Every video is checked against the vendor's official signature.",
        creds_en: [["lock", "Zero retention", "No content in DB or logs"], ["eye", "Video check", "Official Seedance signatures"], ["shield", "Spend guard", "Concurrency capped by balance"]],
        cta_en: [["/register", "Sign up", "primary"], ["/about", "About " + op, "ghost"]] },
      { eyebrow: "企业服务", title: "对公结算，<em>在线开票</em>",
        text: "企业客户可在控制台在线申请增值税发票，用量按密钥、按模型逐条可查，便于部门核算与审计。",
        creds: [["receipt", "在线开票", "控制台提交，财务统一处理"], ["layers", "逐条账单", "每次调用的扣费可查"], ["building", op, "平台运营主体"]],
        cta: [["/dashboard", "进入控制台", "primary"], ["/#docs", "接入文档", "ghost"]],
        eyebrow_en: "For companies", title_en: "Company billing, <em>online invoices</em>",
        text_en: "Request VAT invoices in the console; every call is itemised per key and per model.",
        creds_en: [["receipt", "Invoices", "Requested in the console"], ["layers", "Itemised", "Every call is listed"], ["building", op, "Platform operator"]],
        cta_en: [["/dashboard", "Open console", "primary"], ["/#docs", "API docs", "ghost"]] },
    ];
  }
  function bannerHTML() {
    var b = state.brand, slides = (b.banner && b.banner.length ? b.banner : defaultBanner(b));
    // 英文界面：横幅条目里有 *_en 字段就用英文
    if (state.lang === "en") slides = slides.map(function (s) {
      return Object.assign({}, s, { eyebrow: s.eyebrow_en || s.eyebrow, title: s.title_en || s.title, text: s.text_en || s.text,
        creds: s.creds_en || s.creds, cta: s.cta_en || s.cta });
    });
    // 已登录：「免费注册」换成「进入控制台」
    if (state.loggedIn) slides = slides.map(function (s) {
      return Object.assign({}, s, { cta: (s.cta || []).map(function (c) {
        return c[0] === "/register" ? ["/dashboard", state.lang === "en" ? "Open console" : "进入控制台", c[2]] : c;
      }).filter(function (c, i, arr) { return arr.findIndex(function (x) { return x[0] === c[0]; }) === i; }) });
    });
    var ms = models(), routes = ms.reduce(function (s, m) { return s + m.routes.length; }, 0), vendors = counts("vendor").length;
    var html = slides.map(function (s, i) {
      var creds = s.creds === "catalog"
        ? (state.lang === "en" ? [["layers", ms.length, "models online"], ["route", routes, "supply routes"], ["building", vendors, "model vendors"]]
          : [["layers", ms.length, "个模型在线"], ["route", routes, "条供应线路"], ["building", vendors, "家模型厂商"]])
        : (s.creds || []);
      return '<div class="slide' + (i ? "" : " on") + '"><div><span class="eyebrow"><i></i>' + esc(s.eyebrow || "") + "</span>" +
        // 标题只允许 <em> 做强调色，其余标签一律去掉
        "<h1>" + esc(s.title || "").replace(/&lt;(\/?)em&gt;/g, "<$1em>") + "</h1><p>" + esc(s.text || "") + '</p><div class="cta">' +
        (s.cta || []).map(function (c) { return topLink(c[0], c[1], c[2] === "primary" ? "btn-primary" : "btn-ghost", c[2] === "primary" ? "arrow" : ""); }).join("") +
        '</div></div><div class="creds">' + creds.map(function (c) {
          return '<div class="cred">' + (ICON[c[0]] || "") + "<div><b>" + esc(c[1]) + "</b><span>" + esc(c[2]) + "</span></div></div>";
        }).join("") + "</div></div>";
    }).join("");
    var dots = slides.length > 1 ? '<div class="dots">' + slides.map(function (_, i) {
      return '<button type="button" data-slide="' + i + '"' + (i ? "" : ' class="on"') + ' aria-label="第 ' + (i + 1) + ' 屏"></button>';
    }).join("") + "</div>" : "";
    return '<section class="banner"><span class="glow2"></span><div class="wrap slides">' + html + "</div>" + dots + "</section>";
  }
  var timer = null;
  function startSlides() {
    clearInterval(timer);
    var slides = $$(".slide"), dots = $$(".dots button"), i = 0;
    if (slides.length < 2) return;
    function go(n) {
      slides[i].classList.remove("on"); dots[i].classList.remove("on");
      i = (n + slides.length) % slides.length;
      slides[i].classList.add("on"); dots[i].classList.add("on");
    }
    function auto() { clearInterval(timer); timer = setInterval(function () { go(i + 1); }, 6000); }
    dots.forEach(function (d) { d.addEventListener("click", function () { go(+d.getAttribute("data-slide")); auto(); }); });
    var banner = $(".banner");
    banner.addEventListener("mouseenter", function () { clearInterval(timer); });
    banner.addEventListener("mouseleave", auto);
    auto();
  }

  // ---------------------------------------------------------------- 首页：筛选 + 卡片
  function chips(key, items, allLabel, iconFn) {
    var cur = state.f[key], total = models().length;
    return '<div class="chips"><button type="button" class="chip' + (cur ? "" : " on") + '" data-f="' + key + '" data-v="">' + t(allLabel) +
      '<span class="n">' + total + "</span></button>" + items.map(function (it) {
        return '<button type="button" class="chip' + (cur === it[0] ? " on" : "") + '" data-f="' + key + '" data-v="' + esc(it[0]) + '">' +
          (iconFn ? iconFn(it[0]) : "") + esc(t(it[0])) + '<span class="n">' + it[1] + "</span></button>";
      }).join("") + "</div>";
  }
  function filtersHTML() {
    var byVendor = {};
    models().forEach(function (m) { if (!byVendor[m.vendor]) byVendor[m.vendor] = m; });
    var active = (state.f.vendor ? 1 : 0) + (state.f.tag ? 1 : 0) + (state.f.supplier ? 1 : 0) + (state.f.hot ? 1 : 0);
    return '<div class="f-head"><h2>' + t("筛选") + '</h2><div style="display:flex;gap:8px"><button type="button" class="btn btn-outline btn-sm f-toggle" data-toggle>' +
      (state.lang === "en" ? "More filters" : "更多筛选") + (active ? " · " + active : "") + '</button><button type="button" class="btn btn-outline btn-sm" data-reset>' + t("重置") + "</button></div></div>" +
      '<div class="search">' + ICON.search + '<input class="input" id="q" type="search" autocomplete="off" placeholder="' + t("模糊搜索模型名称") + '" value="' + esc(state.f.q) + '"></div><div class="f-body">' +
      '<select class="select" id="hot" aria-label="' + t("热门筛选") + '"><option value="">' + t("热门筛选") + "　" + t("全部") + '</option><option value="1"' +
      (state.f.hot ? " selected" : "") + ">" + t("热门筛选") + "　" + t("热门") + "</option></select>" +
      '<div class="f-sec"><h4>' + t("模型类型") + "</h4>" + chips("vendor", counts("vendor"), "全部模型", function (v) { return vendorIcon(byVendor[v], 18); }) + "</div>" +
      '<div class="f-sec"><h4>' + t("标签") + "</h4>" + chips("tag", counts("tag"), "全部标签") + "</div>" +
      '<div class="f-sec"><h4>' + t("供应商类型") + "</h4>" + chips("supplier", counts("supplier"), "全部类型") + "</div></div>";
  }
  function priceTable(r, limit) {
    var rows = r.prices.slice(0, limit || 99);
    return '<div class="ptable"><table><thead><tr><th>' + t("价格项") + "</th><th>" + t("平台价") + unitLabel(r.unit) + "</th><th>" + t("官方价") +
      unitLabel(r.unit) + "</th><th>" + t("折扣") + "</th></tr></thead><tbody>" + rows.map(function (p) {
        var off = p[2] && p[2] >= p[1] ? p[2] : null, d = discount(p[1], off);
        return "<tr><td>" + esc(itemLabel(p[0])) + '</td><td class="ours">' + money(p[1]) + '</td><td class="offi">' + (off ? money(off) : "—") +
          "</td><td>" + (d ? '<span class="dz">' + d + "</span>" : "—") + "</td></tr>";
      }).join("") + "</tbody></table></div>";
  }
  function bestDiscount(r) {
    var best = null;
    // 折扣胶囊取各价格项里最保守（折扣最小）的一档，避免挑最大值显得虚标
    r.prices.forEach(function (p) { if (p[2] && p[2] >= p[1]) { var z = p[1] / p[2]; if (best == null || z > best) best = z; } });
    return best == null ? null : discount(best, 1);
  }
  function catTag(c) { return '<span class="tag t-' + c + '">' + t({ text: "文本", image: "图片", video: "视频", audio: "音频" }[c] || c) + "</span>"; }
  function cardHTML(m) {
    var r = m.routes[0] || { prices: [], unit: "" }, d = bestDiscount(r);
    var desc = state.lang === "en" ? (m.desc_en || m.desc) : m.desc;
    var extra = m.tags.filter(function (x) { return x === "多模态" || x === "超分"; });
    return '<article class="card" data-model="' + esc(m.name) + '" tabindex="0"><div class="c-top"><span class="logo-box">' + vendorIcon(m) + "</span>" +
      '<div class="c-title"><h3 title="' + esc(m.name) + '">' + esc(m.name) + '</h3><div class="pills">' +
      '<span class="pill src" title="' + esc(t(supplierOf(r)) + " · " + r.slug) + '">' + esc(t(supplierOf(r))) + '<span class="sl">' + esc(r.slug) + "</span></span>" +
      (d ? '<span class="pill off">' + d + "</span>" : "") + (r.timed ? '<span class="pill time">' + t("分时计费") + "</span>" : "") +
      (isHot(m) ? '<span class="pill hot">' + t("热门") + "</span>" : "") + "</div></div>" +
      '<button type="button" class="icon-btn" title="' + t("复制") + '" data-copy="' + esc(m.name) + '">' + ICON.copy + "</button></div>" +
      priceTable(r, 3) + '<p class="c-desc">' + esc(desc || "") + "</p>" +
      '<div class="c-foot"><div class="tags"><span class="tag bill">' + t(billingOf(m)) + "</span>" + catTag(m.category) +
      extra.map(function (x) { return '<span class="tag">' + esc(t(x)) + "</span>"; }).join("") +
      (m.routes.length > 1 ? '<span class="tag">' + m.routes.length + " " + t("条线路") + "</span>" : "") +
      '</div><button type="button" class="btn btn-link btn-sm" data-detail="' + esc(m.name) + '">' + t("详情") + ICON.arrow + "</button></div></article>";
  }
  function renderCards() {
    var list = filtered();
    $("#cards").innerHTML = list.length ? list.map(cardHTML).join("") : '<div class="empty">' + t("没有符合条件的模型") + "</div>";
    $("#count").innerHTML = "<b>" + list.length + "</b> / " + models().length + " " + t("个模型");
  }
  function renderFilters() {
    var box = $(".filters"), focused = document.activeElement && document.activeElement.id === "q";
    box.innerHTML = filtersHTML();
    box.querySelectorAll(".f-sec .chips").forEach(function (c) { c.classList.add("scroll"); });
    if (focused) { var q = $("#q"); q.focus(); q.setSelectionRange(q.value.length, q.value.length); }
  }
  function renderHome() {
    $("#view").innerHTML = bannerHTML() + '<section class="wrap market"><aside class="filters"></aside><div>' +
      '<div class="g-head"><span class="count" id="count"></span><div class="seg" id="sort">' +
      [["hot", "热门优先"], ["price", "价格最低"], ["name", "名称"]].map(function (o) {
        return '<button type="button" data-sort="' + o[0] + '"' + (state.f.sort === o[0] ? ' class="on"' : "") + ">" + t(o[1]) + "</button>";
      }).join("") + '</div></div><div class="cards" id="cards"></div></div></section>';
    renderFilters(); renderCards(); startSlides();
    var market = $(".market");
    market.addEventListener("input", function (e) { if (e.target.id === "q") { state.f.q = e.target.value; renderCards(); } });
    market.addEventListener("change", function (e) { if (e.target.id === "hot") { state.f.hot = e.target.value; renderFilters(); renderCards(); } });
    market.addEventListener("click", function (e) {
      var c = e.target.closest("[data-f]");
      if (c) { state.f[c.getAttribute("data-f")] = c.getAttribute("data-v"); renderFilters(); renderCards(); return; }
      if (e.target.closest("[data-toggle]")) { $(".filters").classList.toggle("open"); return; }
      if (e.target.closest("[data-reset]")) { state.f = { q: "", hot: "", vendor: "", tag: "", supplier: "", sort: state.f.sort }; renderFilters(); renderCards(); return; }
      var s = e.target.closest("[data-sort]");
      if (s) { state.f.sort = s.getAttribute("data-sort"); $$("#sort button").forEach(function (b) { b.classList.toggle("on", b === s); }); renderCards(); return; }
      var card = e.target.closest("[data-detail]") || e.target.closest(".card");
      if (card) showDetail(card.getAttribute("data-detail") || card.getAttribute("data-model"));
    });
    market.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && e.target.classList && e.target.classList.contains("card")) showDetail(e.target.getAttribute("data-model"));
    });
  }

  // ---------------------------------------------------------------- 详情对话框
  function example(m, slug) {
    var name = slug ? m.name + "/" + slug : m.name, base = location.origin;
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
      case "asr":
        return "curl " + base + "/v1/audio/transcriptions \\\n" + H + "  -F \"model=" + name + "\" \\\n  -F \"file=@meeting.mp3\"";
      default:
        return "curl " + base + "/v1/chat/completions \\\n" + H + J + "  -d '{\"model\": \"" + name + "\", \"messages\": [{\"role\": \"user\", \"content\": \"你好\"}], \"stream\": true}'";
    }
  }
  // 上游测速偶尔回报离谱值（几百秒），超过 60 秒的不展示
  function latency(ms) {
    if (!ms || ms <= 0 || ms > 60000) return "—";
    return ms >= 1000 ? (ms / 1000).toFixed(1) + " s" : ms + " ms";
  }
  function codeBlock(text) {
    return '<pre class="code"><button type="button" class="icon-btn" title="' + t("复制") + '" data-copy="' + esc(text) + '">' + ICON.copy + "</button><code>" + esc(text) + "</code></pre>";
  }
  function closeDialog() {
    var had = $$(".overlay").length;
    $$(".overlay").forEach(function (n) { n.remove(); });
    document.body.style.overflow = "";
    if (had) try { window.parent.postMessage({ relayModal: false }, "*"); } catch (er) { /* 忽略 */ }
  }
  function openDialog(html) {
    closeDialog();
    var o = document.createElement("div");
    o.className = "overlay";
    o.innerHTML = '<div class="dialog" role="dialog" aria-modal="true"><button type="button" class="icon-btn x" data-close aria-label="关闭">' + ICON.x + "</button>" + html + "</div>";
    o.addEventListener("click", function (e) { if (e.target === o || e.target.closest("[data-close]")) closeDialog(); });
    document.body.appendChild(o);
    document.body.style.overflow = "hidden";
    try { window.parent.postMessage({ relayModal: true }, "*"); } catch (er) { /* 忽略 */ }
  }
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeDialog(); });
  function showDetail(name) {
    var m = models().filter(function (x) { return x.name === name; })[0];
    if (!m) return;
    var perf = state.perf[m.name], desc = state.lang === "en" ? (m.desc_en || m.desc) : m.desc, first = m.routes[0] || {};
    var rows = m.routes.map(function (r) {
      return '<tr><td data-l="' + t("线路") + '"><code>' + esc(r.slug) + '</code></td><td data-l="' + t("供应商") + '">' + esc(t(supplierOf(r))) +
        '</td><td data-l="' + t("测速延迟") + '">' + latency(r.latency_ms) + '</td><td data-l="' + t("自动路由") + '">' +
        (r.auto ? '<span class="ok">✓</span>' : "—") + '</td><td class="pl">' + r.prices.map(function (p) {
          var off = p[2] && p[2] >= p[1] ? p[2] : null, dd = discount(p[1], off);
          return "<div>" + esc(itemLabel(p[0])) + "：<b>" + money(p[1]) + "</b>" + unitLabel(r.unit) + (off ? "<s>" + money(off) + "</s>" : "") +
            (dd ? ' <span class="dz">' + dd + "</span>" : "") + "</div>";
        }).join("") + (r.timed ? '<div><span class="pill time">' + t("分时计费") + "</span></div>" : "") +
        '</td><td><button type="button" class="icon-btn" title="' + t("复制") + " " + esc(m.name + "/" + r.slug) + '" data-copy="' + esc(m.name + "/" + r.slug) + '">' + ICON.copy + "</button></td></tr>";
    }).join("");
    openDialog('<div class="d-head"><span class="logo-box">' + vendorIcon(m) + "</span><div><h2>" + esc(m.name) +
      '<button type="button" class="icon-btn" title="' + t("复制") + '" data-copy="' + esc(m.name) + '">' + ICON.copy + "</button></h2>" +
      '<div class="d-sub"><span>' + esc(state.lang === "en" ? m.vendor_en : m.vendor) + "</span>" + catTag(m.category) + '<span class="tag bill">' + t(billingOf(m)) +
      "</span><code>" + esc(m.endpoint.join(" ")) + "</code></div></div></div>" + (desc ? '<p class="d-desc">' + esc(desc) + "</p>" : "") +
      (perf ? '<div class="d-sec"><h3>' + t("近 24 小时") + '</h3><div class="stats"><div class="stat"><span>' + t("成功率") + "</span><b>" + perf.success_rate + "%</b></div>" +
        (perf.avg_seconds > 0 ? '<div class="stat"><span>' + t("平均耗时") + "</span><b>" + perf.avg_seconds + " s</b></div>" : "") +
        '<div class="stat"><span>' + t("调用次数") + "</span><b>" + perf.calls + "</b></div></div></div>" : "") +
      '<div class="d-sec"><h3>' + t("调用方式") + '</h3><div class="how"><div><b>' + t("自动路由") + "：<code>" + esc(m.name) + "</code></b><p>" + t("按价格从低到高选线路（下表打 ✓ 的参与），某条线路失败自动换下一条。") + "</p></div>" +
      "<div><b>" + t("指定线路") + "：<code>" + esc(m.name) + "/" + t("线路") + "</code></b><p>" + t("固定走某一家供应商、按该线路价格计费，例如") + " <code>" + esc(m.name + "/" + first.slug) + "</code></p></div></div></div>" +
      '<div class="d-sec"><h3>' + t("线路与价格") + '</h3><div class="rtable"><table><thead><tr><th>' + t("线路") + "</th><th>" + t("供应商") + "</th><th>" + t("测速延迟") + "</th><th>" +
      t("自动路由") + "</th><th>" + t("价格") + "</th><th></th></tr></thead><tbody>" + rows + "</tbody></table></div></div>" +
      '<div class="d-sec"><h3>' + t("接入示例") + "</h3>" + codeBlock(example(m)) +
      (m.kind === "plugin-video" ? '<p class="hint">' + t("请求体按该模型官方文档的字段原样传（metadata、images、ratio 等原样转发）。按「时长 × 分辨率单价」预扣，出片后按实际时长与分辨率结算，请写明分辨率。") + "</p>" : "") +
      (m.kind === "asr" ? '<p class="hint">' + t("multipart 上传音频，单段建议不超过 5 分钟，按次计价。") + "</p>" : "") +
      '<div class="cta-row">' + topLink("/console/token", t("去创建密钥"), "btn-primary btn-sm", "arrow") + topLink("/#docs", t("接入文档"), "btn-outline btn-sm") + "</div></div>");
  }

  // ---------------------------------------------------------------- 文档
  function renderDocs() {
    var base = location.origin;
    var rows = [
      ["对话", "POST /v1/chat/completions", "OpenAI 格式；流式输出加 \"stream\": true"],
      ["视频（Seedance 2.x）", "POST /v1/video/generations", "参数放 metadata：resolution / ratio / duration / generate_audio；查询 GET /v1/video/generations/{task_id}"],
      ["视频（万相 / HappyHorse / MiniMax-H3 / 可灵 / Seedance 超分）", "POST /v1/videos", "请求体按该模型官方文档原样传；查询 GET /v1/videos/{id}，完成后返回 video_url"],
      ["图片", "POST /v1/images/generations", "OpenAI 格式：prompt / size / n"],
      ["语音识别", "POST /v1/audio/transcriptions", "multipart 上传 file + model，单段建议不超过 5 分钟"],
      ["模型列表", "GET /v1/models", "当前密钥可用的模型"],
    ];
    $("#view").innerHTML = '<div class="wrap page doc"><div class="p-head"><div><h1>接入文档</h1><p>兼容 OpenAI 协议：把 Base URL 换成本站地址、填上密钥即可。</p></div>' +
      topLink("/console/token", "去创建密钥", "btn-primary", "arrow") + "</div>" +
      '<div class="panel"><h2>1. 快速开始</h2><ol><li>注册并登录控制台，在「令牌」页新建密钥（sk- 开头）。</li><li>在「钱包」充值后即可调用；每次调用的扣费在「使用日志」里逐条可查。</li>' +
      '<li>SDK 的 Base URL 改成 <code class="inl">' + esc(base) + '/v1</code>，API Key 填刚建的密钥。</li></ol>' +
      codeBlock("from openai import OpenAI\n\nclient = OpenAI(base_url=\"" + base + "/v1\", api_key=\"sk-你的密钥\")\nresp = client.chat.completions.create(\n    model=\"deepseek-v4-flash\",\n    messages=[{\"role\": \"user\", \"content\": \"你好\"}],\n)\nprint(resp.choices[0].message.content)") + "</div>" +
      '<div class="panel"><h2>2. 接口一览</h2><div class="dtable"><table><thead><tr><th>能力</th><th>接口</th><th>说明</th></tr></thead><tbody>' +
      rows.map(function (r) { return "<tr><td>" + esc(r[0]) + '</td><td><code class="inl">' + esc(r[1]) + "</code></td><td>" + esc(r[2]) + "</td></tr>"; }).join("") + "</tbody></table></div></div>" +
      '<div class="panel"><h2>3. 自动路由与指定线路</h2><p>同一个模型通常有多家供应线路、价格不同。只写模型名（如 <code class="inl">deepseek-v4-flash</code>）走自动路由：按价格从低到高选线路，失败自动换下一条；' +
      '模型名后加 <code class="inl">/线路</code>（如 <code class="inl">deepseek-v4-flash/xy2</code>）固定走那一家，按该线路价格计费。各模型的线路与价格见首页卡片的「详情」。</p></div>' +
      '<div class="panel"><h2>4. 计费</h2><ul><li>对话按输入、输出、缓存读取 tokens 分别计价（每百万 tokens）。</li><li>Seedance 视频按视频 tokens 计价；其余视频按「秒 × 分辨率单价」，先按请求预扣，出片后按实际结算。</li>' +
      "<li>图片按张、语音识别按次计价。</li><li>余额不足时请求会被拒绝，不会产生欠费；企业客户可在控制台「开发票」申请发票。</li></ul></div>" +
      '<div class="panel"><h2>5. 常见错误</h2><div class="dtable"><table><thead><tr><th>HTTP</th><th>含义</th><th>处理</th></tr></thead><tbody>' +
      "<tr><td>401</td><td>密钥无效或已禁用</td><td>检查 Authorization 头，或在「令牌」页重建密钥</td></tr>" +
      "<tr><td>403</td><td>余额不足或无权使用该模型</td><td>充值，或换用密钥允许的模型</td></tr>" +
      "<tr><td>429</td><td>请求过快或并发超限</td><td>降低并发；并发上限随账户余额提高</td></tr>" +
      "<tr><td>503</td><td>该模型暂无可用线路</td><td>稍后重试，或换用其他模型 / 指定其他线路</td></tr></tbody></table></div></div></div>";
  }

  // ---------------------------------------------------------------- 关于（控制台「关于」页 iframe）
  function renderAbout() {
    var b = state.brand, op = b.operator || "西部产投", c = b.contacts || {};
    var ms = models(), routes = ms.reduce(function (s, m) { return s + m.routes.length; }, 0);
    var contact = (c.phones || []).map(function (p) { return "<div><span>电话</span>" + esc(p) + "</div>"; }).join("") +
      (c.emails || []).map(function (e) { return '<div><span>邮箱</span><a href="mailto:' + esc(e) + '" target="_blank">' + esc(e) + "</a></div>"; }).join("") +
      (c.address ? "<div><span>地址</span>" + esc(c.address) + "</div>" : "") +
      (c.wechat_qr ? '<div><span>企业微信</span><img src="' + esc(c.wechat_qr) + '" alt="企业微信二维码"></div>' : "");
    var feats = [
      ["layers", "统一接入", ms.length + " 个模型、" + routes + " 条供应线路，一个接口、一套密钥全部调用，兼容 OpenAI 协议。"],
      ["route", "多线路冗余", "每个模型接入多家供应商，按价格自动路由，单条线路异常自动切换。"],
      ["lock", "正文不留存", "提示词与回复不落库、不写日志，只记录计费所需的用量。"],
      ["eye", "视频验真", "Seedance 2.x 出片逐条核验官方签名，真实模型率公开可查。"],
      ["shield", "额度保护", "按账户余额限制并发，余额不足即拒绝，不产生欠费。"],
      ["receipt", "对公结算", "企业客户在线申请发票，用量逐条可查，便于部门核算。"],
    ];
    $("#view").innerHTML = '<div class="wrap page"><div class="about-hero"><span class="eyebrow"><i></i>' + esc(op + " · " + (b.name || "")) + "</span>" +
      "<h1>" + esc(b.about_title || (op + "旗下企业级大模型服务平台")) + "</h1><p>" + esc(b.about || ((b.name || "本平台") + "由" + op + "运营，面向企业与开发者提供国内主流大模型的统一接入、计量计费与对公结算服务。")) + "</p></div>" +
      '<div class="feat">' + feats.map(function (f) { return "<div>" + ICON[f[0]] + "<b>" + esc(f[1]) + "</b><p>" + esc(f[2]) + "</p></div>"; }).join("") + "</div>" +
      (contact ? '<div class="panel" style="margin-top:16px"><h2>联系我们</h2><div class="contact">' + contact + "</div></div>" : "") + "</div>";
  }

  // ---------------------------------------------------------------- 渲染
  function render() {
    closeDialog();
    clearInterval(timer);
    document.documentElement.lang = state.lang === "en" ? "en" : "zh-CN";
    $$("[data-i18n]").forEach(function (el) { el.textContent = t(el.getAttribute("data-i18n")); });
    if (state.page === "docs") renderDocs();
    else if (state.page === "about") renderAbout();
    else renderHome();
  }

  Promise.all([getJSON("/market/brand.json"), getJSON("/catalog.json"), getJSON("/public/perf")]).then(function (res) {
    state.brand = res[0] || {};
    state.catalog = res[1] && res[1].models ? res[1] : { models: [] };
    state.perf = (res[2] && res[2].data && res[2].data.models) || {};
    $$("[data-brand-name]").forEach(function (el) { el.textContent = (state.brand.operator ? state.brand.operator + " · " : "") + (state.brand.name || ""); });
    var icp = $("[data-icp]"); if (icp && state.brand.legal_icp) icp.textContent = "　" + state.brand.legal_icp;
    // 协议正文没配置时不放链接（点进去是空页）
    $$('.foot a[href="/user-agreement"]').forEach(function (a) { a.hidden = !state.brand.legal_user_agreement; });
    $$('.foot a[href="/privacy-policy"]').forEach(function (a) { a.hidden = !state.brand.legal_privacy_policy; });
    render();
  });
})();
