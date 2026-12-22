/* 模型排行榜：数据 /public/rankings2?period=&category=；图表是手写 SVG（堆叠柱 / 堆叠面积），不引第三方库。动态文本全部转义。 */
(function () {
  "use strict";
  var EN = {
    "AI 模型排行榜": "AI Model Rankings", "基于本站真实用量的模型与供应商排行": "Model and provider rankings based on real usage on this platform",
    "最新数据周期始于": "Latest period starts", "热门模型": "Top models", "模型调用量趋势": "Model usage trend", "模型排行榜": "Leaderboard",
    "调用量与较上一周期的变化": "Usage and change vs previous period", "供应商份额": "Provider share", "按模型用量统计的供应商份额": "Provider share by model usage",
    "调用量": "Usage", "百分比": "Percent", "排名变化": "Rank changes", "与上一周期相比": "Compared with the previous period",
    "全部": "All", "文本": "Text", "图片": "Image", "视频": "Video", "过去24小时": "Past 24 hours", "过去7天": "Past 7 days", "过去30天": "Past 30 days", "过去一年": "Past year",
    "搜索榜内模型": "Search models", "全部供应商": "All providers", "按调用量排序": "Sort by usage", "按增长率排序": "Sort by growth",
    "显示更多": "Show more", "收起": "Show less", "新上榜": "New", "没有匹配的模型": "No matching models", "暂无排行数据": "No ranking data yet", "重置筛选": "Reset filters",
    "排名上升": "Rising", "排名下降": "Falling", "暂无上升模型": "No rising models", "暂无下降模型": "No falling models", "其他": "Others",
    "所有系列已隐藏": "All series hidden", "恢复全部": "Show all", "排行榜加载失败": "Failed to load rankings", "重试": "Retry",
    "刷新失败，当前显示上次成功加载的数据": "Refresh failed — showing the last loaded data", "刷新": "Refresh", "未知供应商": "Unknown provider", "加载中": "Loading", "供应商": "Provider", "排序": "Sort", "时间范围": "Time range"
  };
  var lang = "zh";
  function t(s) { return lang === "en" ? (EN[s] || s) : s; }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function $(s, r) { return (r || document).querySelector(s); }
  function $$(s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); }
  function svg(paths, size) {
    return '<svg width="' + (size || 16) + '" height="' + (size || 16) + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + paths + "</svg>";
  }
  var IC = {
    layers: '<path d="m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/>',
    text: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
    image: '<rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.09-3.09a2 2 0 0 0-2.82 0L6 21"/>',
    video: '<path d="m16 13 5.22 3.48a.5.5 0 0 0 .78-.42V7.94a.5.5 0 0 0-.76-.43L16 10.5"/><rect x="2" y="6" width="14" height="12" rx="2"/>',
    column: '<path d="M3 3v16a2 2 0 0 0 2 2h16"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/>',
    list: '<path d="M10 12h11"/><path d="M10 18h11"/><path d="M10 6h11"/><path d="M4 10h2"/><path d="M4 6h1v4"/><path d="M6 18H4c0-1 2-2 2-3s-1-1.5-2-1"/>',
    pie: '<path d="M21 12c.552 0 1.005-.449.95-.998a10 10 0 0 0-8.953-8.951c-.55-.055-.998.398-.998.95v8a1 1 0 0 0 1 1z"/><path d="M21.21 15.89A10 10 0 1 1 8 2.83"/>',
    activity: '<path d="M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"/>',
    cal: '<path d="M8 2v4"/><path d="M16 2v4"/><rect width="18" height="18" x="3" y="4" rx="2"/><path d="M3 10h18"/><path d="M8 14h.01"/><path d="M12 14h.01"/><path d="M16 14h.01"/><path d="M8 18h.01"/><path d="M12 18h.01"/><path d="M16 18h.01"/>',
    building: '<path d="M6 22V4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v18Z"/><path d="M6 12H4a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h2"/><path d="M18 9h2a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-2"/><path d="M10 6h4"/><path d="M10 10h4"/><path d="M10 14h4"/><path d="M10 18h4"/>',
    sort: '<path d="m3 16 4 4 4-4"/><path d="M7 20V4"/><path d="M11 4h10"/><path d="M11 8h7"/><path d="M11 12h4"/>',
    down: '<path d="m6 9 6 6 6-6"/>', up: '<path d="m18 15-6-6-6 6"/>',
    refresh: '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
    reset: '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
    x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>', search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    tup: '<polyline points="22 7 13.5 15.5 8.5 10.5 2 17"/><polyline points="16 7 22 7 22 13"/>', tdown: '<polyline points="22 17 13.5 8.5 8.5 13.5 2 7"/><polyline points="16 17 22 17 22 11"/>',
    aup: '<path d="m5 12 7-7 7 7"/><path d="M12 19V5"/>', adown: '<path d="M12 5v14"/><path d="m19 12-7 7-7-7"/>'
  };
  var CATS = [["all", "全部", "layers"], ["text", "文本", "text"], ["image", "图片", "image"], ["video", "视频", "video"]];
  var SECTIONS = [["top-models", "热门模型", "column"], ["leaderboard", "模型排行榜", "list"], ["market-share", "供应商份额", "pie"], ["ranking-changes", "排名变化", "activity"]];
  var PERIODS = [["today", "过去24小时"], ["week", "过去7天"], ["month", "过去30天"], ["year", "过去一年"]];
  var ICON_FILE = { "Qwen.Color": "qwen-color", "Doubao.Color": "doubao-color", "Minimax.Color": "minimax-color", "DeepSeek.Color": "deepseek-color", "Moonshot": "moonshot",
    "Zhipu.Color": "zhipu-color", "Kling": "kling-color", "Kling.Color": "kling-color", "XiaomiMiMo": "xiaomimimo", "Hunyuan.Color": "hunyuan-color", "Vidu": "vidu-color" };
  var MONO = { moonshot: 1, xiaomimimo: 1 };
  var PALETTE = ["#4f6bed", "#0e9f6e", "#d9480f", "#7048e8", "#1c7ed6", "#c2255c", "#2b8a3e", "#e67700"];

  var st = { cat: "all", period: "week", range: "year", f: { query: "", vendor: "", sort: "usage" }, more: false, pct: true, hidden: { model: [], vendor: [] } };
  var cache = {}, inflight = {};

  function H(n) { n = Number(n); return !isFinite(n) || n <= 0 ? "0" : n >= 1e9 ? (n / 1e9).toFixed(2) + "B" : n >= 1e6 ? (n / 1e6).toFixed(2) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "K" : String(Math.round(n)); }
  function share(s) { s = Number(s); return !isFinite(s) ? "—" : s > 0 && s < 0.01 ? "<0.01%" : s.toFixed(s >= 10 ? 1 : 2) + "%"; }
  function growth(s) { if (s == null) return "—"; s = Number(s); return !isFinite(s) ? "—" : (s > 0 ? "+" : "") + s.toFixed(1) + "%"; }
  function color(name) {
    var s = String(name).trim().toLowerCase();
    if (s === "others") return "#8b929c";
    var h = 2166136261;
    for (var i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619) >>> 0;
    return "hsl(" + (h % 3600) / 10 + ", " + (60 + (h >>> 12) % 20) + "%, " + (45 + (h >>> 20) % 10) + "%)";
  }
  function icon(it) {
    var f = ICON_FILE[it.vendor_icon];
    if (f) return '<img src="/market/icons/' + f + '.svg" alt=""' + (MONO[f] ? ' class="mono"' : "") + ">";
    var s = String(it.vendor || it.model_name || "?"), h = 0;
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return '<span class="letter" style="background:' + PALETTE[h % PALETTE.length] + '">' + esc(s.charAt(0).toUpperCase()) + "</span>";
  }
  function vname(it) { return (lang === "en" && it.vendor_name_en) || it.vendor || t("未知供应商"); }

  // ------------------------------------------------------------ 数据
  function load(period, force) {
    var k = period + ":" + st.cat;
    if (!force && cache[k] && (cache[k].data || cache[k].loading)) return;
    var prev = cache[k] || {};
    cache[k] = { data: prev.data || null, loading: true, error: "" };
    var my = inflight[k] = {};
    fetch("/public/rankings2?period=" + period + "&category=" + st.cat, { cache: "no-cache", credentials: "omit" })
      .then(function (r) { return r.json(); })
      .then(function (j) { if (!j || !j.success || !j.data) throw new Error("failed"); if (inflight[k] === my) cache[k] = { data: j.data, loading: false, error: "" }; })
      .catch(function (e) { if (inflight[k] === my) cache[k] = { data: prev.data || null, loading: false, error: String(e && e.message || e) }; })
      .then(function () { if (inflight[k] === my) renderData(); });
  }
  function slot(period) { return cache[period + ":" + st.cat] || { data: null, loading: true, error: "" }; }
  function wrap(s, inner) {
    if (s.error && !s.data) return '<div class="rankings-empty" role="alert"><span>' + t("排行榜加载失败") + '</span><button type="button" class="rankings-more" data-retry>' + svg(IC.refresh, 14) + t("重试") + "</button></div>";
    if (!s.data) return '<div class="rankings-loading" role="status" aria-label="' + t("加载中") + '"><span></span><span></span><span></span></div>';
    return (s.error ? '<div class="rankings-refresh-error" role="alert"><span>' + t("刷新失败，当前显示上次成功加载的数据") + '</span><button type="button" class="rankings-more" data-retry>' + svg(IC.refresh, 14) + t("重试") + "</button></div>" : "") + inner();
  }

  // ------------------------------------------------------------ 图表
  function series(hist, kind) {
    var key = kind === "vendor" ? "vendor" : "model";
    var pts = ((hist && hist.points) || []).filter(function (p) { return p[key] && isFinite(Date.parse(p.ts)) && Number(p.tokens) >= 0; });
    var names = [];
    ((kind === "vendor" ? hist && hist.vendors : hist && hist.models) || []).concat(pts.map(function (p) { return { name: p[key] }; })).forEach(function (x) { if (x.name && names.indexOf(x.name) < 0) names.push(x.name); });
    var by = {};
    pts.forEach(function (p) { var k = Date.parse(p.ts); (by[k] = by[k] || {})[p[key]] = (by[k][p[key]] || 0) + Number(p.tokens); });
    var keys = Object.keys(by).map(Number).sort(function (a, b) { return a - b; });
    var step = (st.range === "today" ? 3600 : st.range === "year" ? 604800 : 86400) * 1000;
    if (keys.length > 1 && (keys[keys.length - 1] - keys[0]) / step <= 366) {
      for (var x = keys[0]; x <= keys[keys.length - 1]; x += step) if (!by[x]) by[x] = {};
      keys = Object.keys(by).map(Number).sort(function (a, b) { return a - b; });
    }
    return { names: names, times: keys, by: by };
  }
  function nice(v) { if (v <= 0) return 1; var p = Math.pow(10, Math.floor(Math.log10(v))), n = v / p; return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * p; }
  function fmtTime(ms, full) {
    var d = new Date(ms + 8 * 3600e3), loc = lang === "en" ? "en-US" : "zh-CN";
    var o = st.range === "today" ? { hour: "2-digit", minute: "2-digit", timeZone: "UTC" } : { month: "short", day: "numeric", timeZone: "UTC" };
    if (full) { o = Object.assign({ year: "numeric", month: "short", day: "numeric", timeZone: "UTC" }, st.range === "today" ? { hour: "2-digit", minute: "2-digit" } : {}); }
    return new Intl.DateTimeFormat(loc, o).format(d);
  }
  function chartHTML(hist, kind, pct) {
    var s = series(hist, kind), hidden = st.hidden[kind];
    var any = s.times.some(function (k) { return Object.keys(s.by[k]).some(function (n) { return s.by[k][n] > 0; }); });
    if (!any) return '<div class="rankings-empty rankings-empty--chart">' + t("暂无排行数据") + "</div>";
    var allHidden = s.names.length && s.names.every(function (n) { return hidden.indexOf(n) >= 0; });
    var legend = '<div class="rankings-legend" aria-label="图例">' + s.names.map(function (n) {
      return '<button type="button" class="rankings-legend-item" data-legend="' + esc(n) + '" data-kind="' + kind + '" aria-pressed="' + (hidden.indexOf(n) < 0) + '" title="' + esc(n === "Others" ? t("其他") : n) + '"><span class="rankings-swatch" style="background:' + color(n) + '"></span><span>' + esc(n === "Others" ? t("其他") : n) + "</span></button>";
    }).join("") + (s.names.some(function (n) { return hidden.indexOf(n) >= 0; }) ? '<button type="button" class="rankings-legend-reset" data-legend-reset="' + kind + '">' + svg(IC.reset, 13) + t("恢复全部") + "</button>" : "") + "</div>";
    return '<div class="rankings-history"><div class="rankings-chart" data-chart="' + kind + '" data-pct="' + (pct ? 1 : 0) + '" role="img" aria-label="' + esc(kind === "vendor" ? t("供应商份额") : t("模型调用量趋势")) + '">' +
      (allHidden ? '<div class="rankings-empty rankings-empty--chart" role="status">' + t("所有系列已隐藏") + "</div>" : "") + "</div>" + legend + "</div>";
  }
  var charts = {};
  function drawChart(el) {
    var kind = el.getAttribute("data-chart"), pct = el.getAttribute("data-pct") === "1";
    var hist = (slot(st.range).data || {})[kind === "vendor" ? "vendor_share_history" : "models_history"];
    var s = series(hist, kind), hidden = st.hidden[kind];
    var names = s.names.filter(function (n) { return hidden.indexOf(n) < 0; });
    if (!names.length || !s.times.length) return;
    var area = kind === "vendor" && s.times.length > 1, n = s.times.length;
    var rows = s.times.map(function (k) {
      var tot = s.names.reduce(function (a, nm) { return a + (s.by[k][nm] || 0); }, 0);
      return names.map(function (nm) { var v = s.by[k][nm] || 0; return pct ? (tot ? v * 100 / tot : 0) : v; });
    });
    var maxV = pct ? 100 : nice(Math.max.apply(null, rows.map(function (r) { return r.reduce(function (a, b) { return a + b; }, 0); })) || 1);
    var W = el.clientWidth || 600, Hh = el.clientHeight || 320, pl = Math.max(36, (pct ? 4 : H(maxV).length) * 7 + 14), pr = 8, pt = 16, pb = 26, w = W - pl - pr, h = Hh - pt - pb;
    var y = function (v) { return pt + h - (v / maxV) * h; };
    var band = w / n, x = function (i) { return area ? pl + (n === 1 ? w / 2 : i * w / (n - 1)) : pl + band * i + band / 2; };
    var g = "", ax = getComputedStyle(document.documentElement).getPropertyValue("--axis").trim() || "#737780", grid = getComputedStyle(document.documentElement).getPropertyValue("--grid").trim() || "#e8e9ed";
    for (var gi = 0; gi <= 4; gi++) {
      var gv = maxV * gi / 4, gy = y(gv);
      g += '<line x1="' + pl + '" x2="' + (W - pr) + '" y1="' + gy + '" y2="' + gy + '" stroke="' + grid + '" stroke-dasharray="3 4"/>' +
        '<text x="' + (pl - 8) + '" y="' + (gy + 4) + '" text-anchor="end" font-size="11" fill="' + ax + '">' + (pct ? Math.round(gv) + "%" : H(gv)) + "</text>";
    }
    var lw = st.range === "today" ? 40 : lang === "en" ? 44 : 46, every = Math.max(1, Math.ceil((lw + 28) / (area ? w / Math.max(1, n - 1) : band)));
    for (var li = 0; li < n; li += every) g += '<text x="' + x(li) + '" y="' + (Hh - 6) + '" text-anchor="middle" font-size="11" fill="' + ax + '">' + esc(fmtTime(s.times[li])) + "</text>";
    var marks = "", stroke = document.documentElement.classList.contains("dark") ? "#16161a" : "#ffffff";
    if (area) {
      var base = s.times.map(function () { return 0; });
      names.forEach(function (nm, si) {
        var top = rows.map(function (r, i) { return base[i] + r[si]; });
        var d = "M" + top.map(function (v, i) { return x(i) + "," + y(v); }).join("L") + "L" + base.map(function (v, i) { return x(i) + "," + y(v); }).reverse().join("L") + "Z";
        marks += '<path d="' + d + '" fill="' + color(nm) + '" fill-opacity=".86"/>';
        base = top;
      });
    } else {
      var bw = Math.min(48, band * 0.8);
      rows.forEach(function (r, i) {
        var acc = 0;
        r.forEach(function (v, si) {
          if (v <= 0) return;
          var y0 = y(acc), y1 = y(acc + v);
          marks += '<rect x="' + (x(i) - bw / 2) + '" y="' + y1 + '" width="' + bw + '" height="' + Math.max(0.5, y0 - y1) + '" fill="' + color(names[si]) + '" stroke="' + stroke + '" stroke-width=".5"/>';
          acc += v;
        });
      });
    }
    el.innerHTML = '<svg viewBox="0 0 ' + W + " " + Hh + '" preserveAspectRatio="none">' + g + '<rect class="xhair" x="0" y="' + pt + '" width="0" height="' + h + '" fill="' + grid + '" fill-opacity=".35" visibility="hidden"/>' + marks + "</svg>";
    charts[kind] = { s: s, names: names, rows: rows, x: x, band: band, area: area, pct: pct, pl: pl, w: w, n: n };
  }
  function tip(el, ev) {
    var c = charts[el.getAttribute("data-chart")]; if (!c) return;
    var r = el.getBoundingClientRect(), mx = ev.clientX - r.left;
    var i = c.area ? Math.round((mx - c.pl) / (c.n > 1 ? c.w / (c.n - 1) : 1)) : Math.floor((mx - c.pl) / c.band);
    var tipEl = $(".chart-tip", el), xh = $(".xhair", el);
    if (i < 0 || i >= c.n || mx < c.pl - 4) { if (tipEl) tipEl.remove(); if (xh) xh.setAttribute("visibility", "hidden"); return; }
    var bw = c.area ? 2 : c.band;
    xh.setAttribute("x", c.x(i) - bw / 2); xh.setAttribute("width", bw); xh.setAttribute("visibility", "visible");
    var items = c.names.map(function (nm, si) { return [nm, c.rows[i][si]]; }).filter(function (p) { return p[1] > 0; }).sort(function (a, b) { return b[1] - a[1]; });
    if (!tipEl) { tipEl = document.createElement("div"); tipEl.className = "chart-tip"; el.appendChild(tipEl); }
    tipEl.innerHTML = "<b>" + esc(fmtTime(c.s.times[i], true)) + "</b>" + (items.length ? items.map(function (p) {
      return '<div><span class="rankings-swatch" style="background:' + color(p[0]) + '"></span><span>' + esc(p[0] === "Others" ? t("其他") : p[0]) + "</span><span>" + (c.pct ? p[1].toFixed(1) + "%" : H(p[1])) + "</span></div>";
    }).join("") : "<div><span>—</span></div>");
    var left = Math.min(r.width - tipEl.offsetWidth - 4, Math.max(4, mx + 14));
    tipEl.style.left = left + "px"; tipEl.style.top = "12px";
  }

  // ------------------------------------------------------------ 列表
  function identity(it, vendorOnly) {
    var title = vendorOnly ? vname(it) : it.model_name;
    return '<span class="rankings-vendor-icon" aria-hidden="true">' + icon(it) + '</span><div class="rankings-identity">' +
      (vendorOnly ? '<strong title="' + esc(title) + '">' + esc(title) + "</strong>" : '<a data-model="' + esc(it.model_name) + '" title="' + esc(title) + '">' + esc(title) + "</a>") +
      '<span class="rankings-author" title="' + esc(vendorOnly ? it.top_model : vname(it)) + '">' + esc(vendorOnly ? it.top_model || "—" : vname(it)) + "</span></div>";
  }
  function filteredModels(models) {
    var q = st.f.query.trim().toLowerCase();
    var list = models.filter(function (m) {
      return (!st.f.vendor || m.vendor === st.f.vendor) && (!q || [m.model_name, m.vendor, m.vendor_name_en].some(function (v) { return String(v || "").toLowerCase().indexOf(q) >= 0; }));
    });
    if (st.f.sort === "growth") list = list.slice().sort(function (a, b) { return (Number(b.growth_pct) || 0) - (Number(a.growth_pct) || 0) || a.rank - b.rank; });
    return list;
  }
  function boardList(models) {
    var list = filteredModels(models), shown = st.more ? list : list.slice(0, 10), half = Math.ceil(shown.length / 2);
    if (!shown.length) return '<div class="rankings-empty">' + t(models.length ? "没有匹配的模型" : "暂无排行数据") + (models.length ? '<button type="button" class="rankings-more" data-reset>' + t("重置筛选") + "</button>" : "") + "</div>";
    var col = function (arr) {
      return '<ol class="rankings-list">' + arr.map(function (m) {
        return '<li class="rankings-row"><span class="rankings-number">' + m.rank + ".</span>" + identity(m) + '<div class="rankings-metric"><strong title="' + t("调用量") + '">' + H(m.total_tokens) + "</strong>" +
          (m.previous_rank == null ? '<span class="rankings-new">' + t("新上榜") + "</span>" : '<span class="' + (m.growth_pct > 0 ? "rankings-positive" : m.growth_pct < 0 ? "rankings-negative" : "") + '">' + growth(m.growth_pct) + "</span>") + "</div></li>";
      }).join("") + "</ol>";
    };
    return '<div class="rankings-columns">' + col(shown.slice(0, half)) + col(shown.slice(half)) + "</div>" +
      (list.length > 10 ? '<button class="rankings-more" type="button" data-more>' + t(st.more ? "收起" : "显示更多") + svg(st.more ? IC.up : IC.down, 15) + "</button>" : "");
  }
  function boardHTML(d) {
    var models = d.models || [], vendors = [];
    models.forEach(function (m) { if (m.vendor && !vendors.some(function (v) { return v.vendor === m.vendor; })) vendors.push(m); });
    if (st.f.vendor && !vendors.some(function (v) { return v.vendor === st.f.vendor; })) st.f.vendor = "";
    var count = filteredModels(models).length;
    return '<div class="rankings-filters"><div class="rankings-search">' + svg(IC.search, 15) + '<input aria-label="' + t("搜索榜内模型") + '" placeholder="' + t("搜索榜内模型") + '" data-q value="' + esc(st.f.query) + '">' +
      '<span class="rankings-search-count" role="status" data-count>' + count + '</span><button type="button" class="rankings-search-clear" data-clear aria-label="清空搜索" style="visibility:' + (st.f.query ? "visible" : "hidden") + '">' + svg(IC.x, 14) + "</button></div>" +
      '<label class="sel sel-vendor">' + svg(IC.building, 15) + '<span class="sr-only">' + t("供应商") + '</span><select data-vendor><option value="">' + t("全部供应商") + "</option>" +
      vendors.map(function (v) { return '<option value="' + esc(v.vendor) + '"' + (v.vendor === st.f.vendor ? " selected" : "") + ">" + esc(vname(v)) + "</option>"; }).join("") + "</select>" + svg(IC.down, 14) + "</label>" +
      '<label class="sel sel-sort">' + svg(IC.sort, 15) + '<span class="sr-only">' + t("排序") + '</span><select data-sort><option value="usage">' + t("按调用量排序") + '</option><option value="growth"' + (st.f.sort === "growth" ? " selected" : "") + ">" + t("按增长率排序") + "</option></select>" + svg(IC.down, 14) + "</label></div>" +
      '<div data-board-list>' + boardList(models) + "</div>";
  }
  function vendorsHTML(vs) {
    if (!vs || !vs.length) return "";
    var half = Math.ceil(vs.length / 2), col = function (arr) {
      return '<ol class="rankings-list">' + arr.map(function (v) {
        return '<li class="rankings-row"><span class="rankings-number">' + v.rank + ".</span>" + identity(v, true) + '<div class="rankings-metric"><strong>' + share(v.share) + '</strong><span title="' + t("调用量") + '">' + H(v.total_tokens) + "</span></div></li>";
      }).join("") + "</ol>";
    };
    return '<div class="rankings-columns rankings-vendors">' + col(vs.slice(0, half)) + col(vs.slice(half)) + "</div>";
  }
  function changesHTML(d) {
    return '<div class="rankings-columns">' + [[d.top_movers || [], true], [d.top_droppers || [], false]].map(function (p) {
      var up = p[1];
      return '<div><h3 class="rankings-subheading">' + svg(up ? IC.tup : IC.tdown, 17) + t(up ? "排名上升" : "排名下降") + "</h3>" + (p[0].length ? '<ol class="rankings-list">' + p[0].map(function (m) {
        return '<li class="rankings-row"><span class="rankings-number">' + m.current_rank + ".</span>" + identity(m) + '<div class="rankings-metric"><strong class="' + (up ? "rankings-positive" : "rankings-negative") + '" aria-label="' + t(up ? "排名上升" : "排名下降") + '">' +
          svg(up ? IC.aup : IC.adown, 14) + Math.abs(m.rank_delta || 0) + '</strong><span class="' + (m.growth_pct > 0 ? "rankings-positive" : m.growth_pct < 0 ? "rankings-negative" : "") + '">' + growth(m.growth_pct) + "</span></div></li>";
      }).join("") + "</ol>" : '<div class="rankings-empty">' + t(up ? "暂无上升模型" : "暂无下降模型") + "</div>") + "</div>";
    }).join("") + "</div>";
  }

  // ------------------------------------------------------------ 渲染
  function periodSelect(which) {
    var v = st[which];
    return '<label class="sel sel-period">' + svg(IC.cal, 15) + '<span class="sr-only">' + t("时间范围") + '</span><select data-which="' + which + '">' +
      PERIODS.map(function (p) { return '<option value="' + p[0] + '"' + (p[0] === v ? " selected" : "") + ">" + t(p[1]) + "</option>"; }).join("") + "</select>" + svg(IC.down, 14) + "</label>";
  }
  function renderStatic() {
    document.documentElement.lang = lang === "en" ? "en" : "zh-CN";
    document.title = t("AI 模型排行榜");
    $("#cats").innerHTML = CATS.map(function (c) { return '<button type="button" data-cat="' + c[0] + '" aria-pressed="' + (st.cat === c[0]) + '">' + svg(IC[c[2]], 16) + t(c[1]) + "</button>"; }).join("");
    $("#side-nav").innerHTML = '<span class="rankings-nav-indicator" id="ind" aria-hidden="true"></span>' + SECTIONS.map(function (s) {
      return '<a href="#' + s[0] + '" data-sec="' + s[0] + '">' + svg(IC[s[2]], 16) + t(s[1]) + "</a>";
    }).join("");
    $$("[data-t]").forEach(function (el) { if (!el.hasAttribute("data-zh")) el.setAttribute("data-zh", el.textContent.trim()); el.textContent = t(el.getAttribute("data-zh")); });
    $$("[data-period]").forEach(function (el) { el.innerHTML = periodSelect(el.getAttribute("data-period")); });
    $$("[data-pct]").forEach(function (b) { b.setAttribute("aria-pressed", String((b.getAttribute("data-pct") === "1") === st.pct)); });
    var rb = $("#refresh"); rb.innerHTML = svg(IC.refresh, 17); rb.title = rb.ariaLabel = t("刷新");
    spy(true);
  }
  function renderData() {
    var P = slot(st.period), R = slot(st.range);
    var trend = $("[data-slot=trend]"), board = $("[data-slot=board]"), sh = $("[data-slot=share]"), ch = $("[data-slot=changes]");
    trend.innerHTML = wrap(R, function () { return chartHTML(R.data.models_history, "model", false); });
    var focused = document.activeElement && document.activeElement.hasAttribute("data-q");
    board.innerHTML = wrap(P, function () { return boardHTML(P.data); });
    if (focused) { var qi = $("[data-q]"); if (qi) { qi.focus(); qi.setSelectionRange(qi.value.length, qi.value.length); } }
    sh.innerHTML = wrap(R, function () { return chartHTML(R.data.vendor_share_history, "vendor", st.pct) + vendorsHTML(R.data.vendors); });
    ch.innerHTML = wrap(P, function () { return changesHTML(P.data); });
    $$("[data-chart]").forEach(function (el) { if (!$(".rankings-empty", el)) drawChart(el); });
    var latest = 0;
    ((R.data && R.data.models_history && R.data.models_history.points) || []).forEach(function (p) { var v = Date.parse(p.ts); if (v > latest) latest = v; });
    var dl = $("#date-line");
    dl.hidden = !latest;
    if (latest) dl.textContent = t("最新数据周期始于") + " " + new Intl.DateTimeFormat(lang === "en" ? "en-US" : "zh-CN", { year: "numeric", month: "short", day: "numeric", timeZone: "Asia/Shanghai" }).format(new Date(latest));
    var rb = $("#refresh"), busy = P.loading || R.loading;
    rb.disabled = busy; rb.classList.toggle("spin", busy);
    spy(true);
  }
  function loadAll(force) { load(st.period, force); if (st.range !== st.period) load(st.range, force); renderData(); syncUrl(); }
  function syncUrl() {
    var q = new URLSearchParams();
    if (st.cat !== "all") q.set("category", st.cat);
    if (st.period !== "week") q.set("period", st.period);
    if (st.range !== "year") q.set("range", st.range);
    var s = q.toString() ? "?" + q.toString() : "";
    try { history.replaceState(null, "", location.pathname + s + location.hash); if (window.parent !== window) window.parent.postMessage({ relayRankQuery: s }, "*"); } catch (er) { /* 忽略 */ }
  }

  // ------------------------------------------------------------ 左侧锚点导航（滚动高亮 + 滑块）
  var lockUntil = 0, cur = SECTIONS[0][0];
  function spy(instant) {
    if (Date.now() >= lockUntil) {
      var off = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop) || 84, active = SECTIONS[0][0];
      var atEnd = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
      SECTIONS.forEach(function (s) { var el = document.getElementById(s[0]); if (el && el.getBoundingClientRect().top <= off + 8) active = s[0]; });
      cur = atEnd ? SECTIONS[SECTIONS.length - 1][0] : active;
    }
    var side = $("#side"), ind = $("#ind");
    side.setAttribute("data-instant", instant ? "true" : "false");
    $$("[data-sec]").forEach(function (a) {
      if (a.getAttribute("data-sec") !== cur) { a.removeAttribute("aria-current"); return; }
      a.setAttribute("aria-current", "location");
      ind.style.width = a.offsetWidth + "px"; ind.style.height = a.offsetHeight + "px"; ind.style.transform = "translate(" + a.offsetLeft + "px," + a.offsetTop + "px)";
      // 窄屏时导航是横向吸顶条：只横向滚导航条本身（不能用 scrollIntoView，会把整页拉回顶部）
      var nav = a.parentNode;
      if (nav.scrollWidth > nav.clientWidth) {
        var l = a.offsetLeft, r = l + a.offsetWidth;
        if (l < nav.scrollLeft) nav.scrollLeft = l; else if (r > nav.scrollLeft + nav.clientWidth) nav.scrollLeft = r - nav.clientWidth;
      }
    });
  }
  var raf = 0;
  window.addEventListener("scroll", function () { if (!raf) raf = requestAnimationFrame(function () { raf = 0; spy(false); }); }, { passive: true });
  window.addEventListener("resize", function () { $$("[data-chart]").forEach(function (el) { if (!$(".rankings-empty", el)) drawChart(el); }); spy(true); });

  // ------------------------------------------------------------ 交互
  document.addEventListener("click", function (e) {
    var el = e.target.closest("[data-cat]");
    if (el) { st.cat = el.getAttribute("data-cat"); st.more = false; st.hidden = { model: [], vendor: [] }; renderStatic(); loadAll(); window.scrollTo(0, 0); return; }
    el = e.target.closest("[data-sec]");
    if (el) {
      e.preventDefault();
      var target = document.getElementById(el.getAttribute("data-sec"));
      cur = el.getAttribute("data-sec"); lockUntil = Date.now() + 900; spy(false);
      if (target) target.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
      return;
    }
    if (e.target.closest("#refresh")) { loadAll(true); return; }
    if (e.target.closest("[data-retry]")) { loadAll(true); return; }
    if (e.target.closest("[data-more]")) { st.more = !st.more; $("[data-board-list]").innerHTML = boardList((slot(st.period).data || {}).models || []); return; }
    if (e.target.closest("[data-reset]")) { st.f = { query: "", vendor: "", sort: "usage" }; st.more = false; renderData(); return; }
    if (e.target.closest("[data-clear]")) { st.f.query = ""; renderData(); var q = $("[data-q]"); if (q) q.focus(); return; }
    el = e.target.closest("[data-pct]");
    if (el) { st.pct = el.getAttribute("data-pct") === "1"; $$("[data-pct]").forEach(function (b) { b.setAttribute("aria-pressed", String(b === el)); }); renderData(); return; }
    el = e.target.closest("[data-legend]");
    if (el) { var k = el.getAttribute("data-kind"), n = el.getAttribute("data-legend"), h = st.hidden[k], i = h.indexOf(n); if (i >= 0) h.splice(i, 1); else h.push(n); renderData(); return; }
    el = e.target.closest("[data-legend-reset]");
    if (el) { st.hidden[el.getAttribute("data-legend-reset")] = []; renderData(); return; }
    el = e.target.closest("[data-model]");
    if (el) { try { window.parent.postMessage({ relayOpenModel: el.getAttribute("data-model") }, "*"); } catch (er) { /* 忽略 */ } }
  });
  var composing = false;
  document.addEventListener("compositionstart", function (e) { if (e.target.hasAttribute && e.target.hasAttribute("data-q")) composing = true; });
  document.addEventListener("compositionend", function (e) { if (e.target.hasAttribute && e.target.hasAttribute("data-q")) { composing = false; setQuery(e.target.value); } });
  function setQuery(v) {
    st.f.query = v; st.more = false;
    var models = (slot(st.period).data || {}).models || [];
    $("[data-board-list]").innerHTML = boardList(models);
    var c = $("[data-count]"); if (c) c.textContent = filteredModels(models).length;
    var cl = $("[data-clear]"); if (cl) cl.style.visibility = v ? "visible" : "hidden";
  }
  document.addEventListener("input", function (e) { if (e.target.hasAttribute("data-q") && !composing) setQuery(e.target.value); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && e.target.hasAttribute && e.target.hasAttribute("data-q") && !composing) { e.target.value = ""; setQuery(""); } });
  document.addEventListener("change", function (e) {
    var w = e.target.getAttribute("data-which");
    if (w) { st[w] = e.target.value; if (w === "range") st.hidden = { model: [], vendor: [] }; renderStatic(); loadAll(); return; }
    if (e.target.hasAttribute("data-vendor")) { st.f.vendor = e.target.value; st.more = false; renderData(); return; }
    if (e.target.hasAttribute("data-sort")) { st.f.sort = e.target.value; st.more = false; renderData(); }
  });
  document.addEventListener("mousemove", function (e) { var el = e.target.closest && e.target.closest("[data-chart]"); $$("[data-chart]").forEach(function (c) { if (c !== el) { var tp = $(".chart-tip", c); if (tp) tp.remove(); var xh = $(".xhair", c); if (xh) xh.setAttribute("visibility", "hidden"); } }); if (el) tip(el, e); });
  document.addEventListener("mouseleave", function () { $$(".chart-tip").forEach(function (n) { n.remove(); }); });

  // ------------------------------------------------------------ 主题 / 语言（跟随宿主）
  function setTheme(mode) {
    var dark = mode === "dark" || (mode === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
    var was = document.documentElement.classList.contains("dark");
    document.documentElement.classList.toggle("dark", !!dark);
    if (was !== !!dark) $$("[data-chart]").forEach(function (el) { if (!$(".rankings-empty", el)) drawChart(el); });
  }
  var qs = new URLSearchParams(location.search);
  setTheme(qs.get("theme") || "system");
  try { var l0 = qs.get("lang") || localStorage.getItem("i18nextLng") || navigator.language; lang = /^en/i.test(l0 || "") ? "en" : "zh"; } catch (er) { /* 忽略 */ }
  if (/^(all|text|image|video)$/.test(qs.get("category") || "")) st.cat = qs.get("category");
  if (/^(today|week|month|year)$/.test(qs.get("period") || "")) st.period = qs.get("period");
  if (/^(today|week|month|year)$/.test(qs.get("range") || "")) st.range = qs.get("range");
  window.addEventListener("message", function (e) {
    var d = e.data; if (!d || typeof d !== "object") return;
    if (d.themeMode) setTheme(d.themeMode);
    if (d.lang) { var l = /^en/i.test(d.lang) ? "en" : "zh"; if (l !== lang) { lang = l; renderStatic(); renderData(); } }
  });
  renderStatic();
  loadAll();
  if (location.hash && document.getElementById(location.hash.slice(1))) setTimeout(function () { document.getElementById(location.hash.slice(1)).scrollIntoView(); }, 300);
  try { window.parent !== window && window.parent.postMessage({ relayFrameReady: "rankings" }, "*"); } catch (er) { /* 忽略 */ }
})();
