/* 控制台扩展页：模型真伪验证、开发票。
   渲染在 new-api 自己的布局里（侧栏、顶栏不动，只替换内容区），样式全部复用 new-api 的类名，
   亮/暗主题跟随宿主。入口是侧栏「常规」里的两项，地址用 #vverify / #invoice（不触发整页跳转）。
   身份：沿用宿主页面的登录态（见下方「登录态」）。
   所有动态文本经 esc() 转义。 */
(function () {
  "use strict";
  if (window.__relayConsole) return;
  window.__relayConsole = true;

  // ---------------------------------------------------------------- 登录态
  // 不另起一套登录：access token 来自宿主自己的请求和它的 /api/user/auth/refresh 响应。
  // 只有宿主空闲、token 过期时才自己刷新，而且严格照宿主的协议来：同名 navigator.locks 串行、
  // 带 X-Auth-Session、单飞、遇到 AUTH_REFRESH_RACE 退避重试——否则会把宿主的会话顶掉。
  var AUTH = null, AUTH_EXP = 0, SID = null, LOCK = null, ME = null;
  function sameOriginApi(url) {
    try { var u = new URL(url, location.href); return u.origin === location.origin && u.pathname.indexOf("/api/") === 0; } catch (e) { return false; }
  }
  function grab(url, name, value) {
    var v = String(value || "");
    if (!/^authorization$/i.test(name) || !/^bearer\s+\S+/i.test(v) || /^bearer\s+sk-/i.test(v) || !sameOriginApi(url)) return;
    if (AUTH !== v) { AUTH = v; AUTH_EXP = 0; ME = null; }   // 换了登录态（退出后换账号登录）就重新取身份
  }
  function takeBundle(text) {
    try {
      var j = typeof text === "string" ? JSON.parse(text) : text;
      var d = j && j.success && j.data;
      if (!d || !d.access_token) return;
      var v = "Bearer " + d.access_token;
      if (AUTH !== v) ME = null;
      AUTH = v; AUTH_EXP = Number(d.access_expires_at) || 0;
      if (d.session && d.session.sid) SID = d.session.sid;
    } catch (e) { /* 忽略 */ }
  }
  var REFRESH_PATH = "/api/user/auth/refresh";
  var xhrOpen = XMLHttpRequest.prototype.open, xhrSet = XMLHttpRequest.prototype.setRequestHeader, xhrSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, url) { this.__relayUrl = String(url || ""); return xhrOpen.apply(this, arguments); };
  XMLHttpRequest.prototype.setRequestHeader = function (k, v) {
    try { grab(this.__relayUrl, k, v); if (/^x-auth-session$/i.test(k) && v) SID = String(v); } catch (e) { /* 忽略 */ }
    return xhrSet.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function () {
    var x = this;
    if (x.__relayUrl && x.__relayUrl.indexOf(REFRESH_PATH) >= 0) x.addEventListener("load", function () {
      try { if (x.status === 200 && (x.responseType === "" || x.responseType === "text")) takeBundle(x.responseText); else if (x.status === 200 && x.responseType === "json") takeBundle(x.response); } catch (e) { /* 忽略 */ }
    });
    return xhrSend.apply(this, arguments);
  };
  var nativeFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    var url = typeof input === "string" ? input : (input && input.url) || "";
    try {
      var h = (init && init.headers) || (input && input.headers);
      if (h && typeof h.forEach === "function" && !Array.isArray(h)) h.forEach(function (v, k) { grab(url, k, v); });
      else if (Array.isArray(h)) h.forEach(function (p) { grab(url, p[0], p[1]); });
      else if (h) Object.keys(h).forEach(function (k) { grab(url, k, h[k]); });
    } catch (e) { /* 忽略 */ }
    var p = nativeFetch(input, init);
    if (url.indexOf(REFRESH_PATH) >= 0) p.then(function (r) { if (r.ok) r.clone().text().then(takeBundle).catch(function () { }); }).catch(function () { });
    return p;
  };
  if (navigator.locks && navigator.locks.request) {
    var lockReq = navigator.locks.request.bind(navigator.locks);
    navigator.locks.request = function (name) {
      if (typeof name === "string" && /:auth-refresh$/.test(name)) LOCK = name;   // 记下宿主的刷新锁名（带品牌前缀）
      return lockReq.apply(null, arguments);
    };
  }
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  var REFRESHING = null;
  function refreshAuth(stale) {
    if (REFRESHING) return REFRESHING;
    var attempt = function (n) {
      // 等锁期间宿主可能已经刷新过了：拿到的新 token 直接用
      if (AUTH && AUTH !== stale && (!AUTH_EXP || AUTH_EXP > Date.now() / 1000 + 15)) return Promise.resolve(AUTH);
      var h = { "Content-Type": "application/json" };
      if (SID) h["X-Auth-Session"] = SID;
      return nativeFetch(REFRESH_PATH, { method: "POST", credentials: "same-origin", headers: h }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (r.ok && j.success && j.data && j.data.access_token) { takeBundle(j); return AUTH; }
          if (r.status === 409 && j.code === "AUTH_REFRESH_RACE" && n < 3) return wait([250, 600, 1200][n]).then(function () { return attempt(n + 1); });
          throw new Error(r.status === 401 ? "登录已失效，请重新登录" : "登录状态暂时不可用，请刷新页面");
        });
      });
    };
    var run = function () { return attempt(0); };
    var p = LOCK && navigator.locks ? navigator.locks.request(LOCK, { mode: "exclusive" }, run) : run();
    REFRESHING = p.then(function (v) { REFRESHING = null; return v; }, function (e) { REFRESHING = null; throw e; });
    return REFRESHING;
  }
  function token() {
    if (AUTH && (!AUTH_EXP || AUTH_EXP > Date.now() / 1000 + 15)) return Promise.resolve(AUTH);
    return refreshAuth(AUTH);
  }
  function api(url, opts) {
    opts = opts || {};
    var send = function (auth) {
      var h = Object.assign({ Accept: "application/json" }, opts.headers || {}, { Authorization: auth });
      return nativeFetch(url, Object.assign({}, opts, { headers: h, credentials: "same-origin" }));
    };
    return token().then(function (used) {
      return send(used).then(function (r) {
        if (r.status !== 401) return r;
        return refreshAuth(used).then(send);
      });
    });
  }
  function apiJSON(url, opts) {
    return api(url, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok || j.ok === false || j.success === false) throw new Error(j.error || j.message || ("请求失败（" + r.status + "）"));
        return j;
      });
    });
  }
  var MEP = null;
  function me() {
    if (ME) return Promise.resolve(ME);
    if (!MEP) MEP = apiJSON("/api/user/self").then(function (j) { ME = j.data || {}; MEP = null; return ME; },
      function (e) { setTimeout(function () { MEP = null; }, 5000); throw e; });   // 未登录时别每次 DOM 变化都去请求
    return MEP;
  }

  // ---------------------------------------------------------------- 工具
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function pad(n) { return n < 10 ? "0" + n : "" + n; }
  function fmtTime(ts) {
    if (!ts) return "—";
    var d = new Date(ts * 1000);
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }
  function yuan(cents) { return "¥" + ((cents || 0) / 100).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function pct(v) { return v == null ? "—" : (Math.round(v * 10) / 10) + "%"; }
  function store(k, v) { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { return null; } }

  // new-api 的组件类名（从宿主页面原样取来，保证同一套样式）
  var C = {
    page: "flex min-h-0 flex-1 flex-col",
    main: "flex min-h-0 flex-1 flex-col overflow-hidden",
    head: "shrink-0 px-3 pt-3 pb-2.5 sm:px-4 sm:pt-5 sm:pb-3",
    headRow: "flex flex-wrap items-center justify-between gap-x-3 gap-y-2 sm:gap-x-4",
    h2: "truncate text-base font-bold tracking-tight sm:text-lg",
    actions: "flex max-w-full shrink-0 flex-wrap items-center justify-end gap-2 sm:gap-x-4",
    body: "min-h-0 flex-1 overflow-auto px-3 pt-1 pb-3 sm:px-4 sm:pt-1.5 sm:pb-4",
    stack: "flex flex-col gap-4",
    card: "bg-card overflow-hidden rounded-2xl border shadow-xs",
    cardHead: "flex flex-wrap items-center justify-between gap-2 border-b px-4 py-3 sm:px-5",
    cardTitle: "text-sm font-semibold",
    cardDesc: "text-muted-foreground text-xs",
    tile: "bg-background/60 rounded-lg border px-2 py-1.5 sm:rounded-xl sm:p-3",
    tileLabel: "text-muted-foreground flex items-center gap-1 text-[11px] font-medium sm:gap-2 sm:text-xs",
    tileValue: "text-foreground font-mono text-base font-semibold tracking-tight break-all tabular-nums sm:text-2xl",
    tileSub: "text-muted-foreground/60 line-clamp-1 text-[11px] leading-relaxed sm:text-xs",
    bubble: "flex shrink-0 items-center justify-center [&>svg]:shrink-0 size-4 rounded-sm [&>svg]:size-2.5 sm:size-7 sm:rounded-md sm:[&>svg]:size-3.5",
    btnBase: "group/button inline-flex shrink-0 items-center justify-center border bg-clip-padding font-medium whitespace-nowrap transition-all outline-none select-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 active:not-aria-[haspopup]:translate-y-px disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0",
    btnSm: "h-7 gap-1 rounded-md px-2.5 text-[0.8rem] [&_svg:not([class*='size-'])]:size-3.5",
    btnMd: "h-8 gap-1.5 rounded-lg px-2.5 text-sm [&_svg:not([class*='size-'])]:size-4",
    primary: "border-transparent bg-primary text-primary-foreground [a]:hover:bg-primary/80",
    outline: "border-border bg-background hover:bg-muted hover:text-foreground dark:border-input dark:bg-input/30 dark:hover:bg-input/50",
    ghost: "border-transparent hover:bg-muted hover:text-foreground dark:hover:bg-muted/50 text-muted-foreground",
    destructive: "border-transparent bg-destructive/10 text-destructive hover:bg-destructive/20 dark:bg-destructive/20 dark:hover:bg-destructive/30",
    tabsList: "group/tabs-list inline-flex w-fit items-center rounded-lg p-[3px] text-muted-foreground bg-muted max-w-full flex-wrap justify-start",
    tab: "text-foreground/60 hover:text-foreground dark:text-muted-foreground dark:hover:text-foreground relative inline-flex h-[calc(100%-1px)] flex-1 items-center justify-center gap-1.5 rounded-md border border-transparent px-1.5 py-0.5 text-sm font-medium whitespace-nowrap transition-all data-active:bg-background data-active:text-foreground group-data-[variant=default]/tabs-list:data-active:shadow-sm dark:data-active:border-input dark:data-active:bg-input/30",
    input: "border-input placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-ring/50 disabled:bg-input/50 dark:bg-input/30 w-full min-w-0 rounded-lg border bg-transparent px-2.5 py-1 transition-colors outline-none focus-visible:ring-3 disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50 h-8 text-sm",
    select: "border-input focus-visible:border-ring focus-visible:ring-ring/50 dark:bg-input/30 dark:hover:bg-input/50 flex w-fit items-center justify-between gap-1.5 rounded-lg border bg-transparent py-1 pr-2 pl-2.5 text-sm whitespace-nowrap transition-colors outline-none focus-visible:ring-3 h-8",
    label: "text-muted-foreground text-xs font-medium",
    tableWrap: "relative w-full overflow-x-auto px-2 sm:px-3",
    table: "w-full caption-bottom text-sm tabular-nums [&_td]:text-sm [&_td]:font-medium [&_th]:text-sm",
    thead: "[&_tr]:border-b [background-color:var(--table-header)]",
    tr: "border-b transition-colors hover:[background-color:color-mix(in_oklch,var(--muted)_50%,var(--background))]",
    th: "text-foreground h-10 px-2 text-left align-middle font-medium whitespace-nowrap",
    td: "p-2 align-middle whitespace-nowrap py-2",
    tbody: "[&_tr:last-child]:border-0",
    muted: "text-muted-foreground",
    status: "inline-flex w-fit items-center gap-1 font-medium whitespace-nowrap rounded-4xl h-5 text-xs leading-none",
    badge: "inline-flex w-fit shrink-0 items-center justify-center gap-1 overflow-hidden border whitespace-nowrap h-5 rounded-full px-1.5 py-0 text-xs leading-none font-medium tabular-nums border-muted-foreground/30 bg-muted text-muted-foreground",
    empty: "text-muted-foreground flex items-center justify-center text-sm",
    checkbox: "peer border-input dark:bg-input/30 data-checked:border-primary data-checked:bg-primary data-checked:text-primary-foreground dark:data-checked:bg-primary relative flex size-4 shrink-0 items-center justify-center rounded-sm border transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50 cursor-pointer",
    overlay: "fixed inset-0 z-50 bg-black/10 supports-backdrop-filter:backdrop-blur-xs",
    dialog: "bg-background ring-foreground/10 fixed top-1/2 left-1/2 z-50 grid w-full max-w-[calc(100%-2rem)] -translate-x-1/2 -translate-y-1/2 gap-4 rounded-xl p-4 text-sm ring-1 sm:max-w-md",
    alert: "rounded-lg border px-3 py-2 text-sm"
  };
  function btn(kind, size, inner, attrs) {
    return '<button type="button" class="' + C.btnBase + " " + (size === "sm" ? C.btnSm : C.btnMd) + " " + C[kind] + '"' + (attrs || "") + ">" + inner + "</button>";
  }

  var ICON = {
    scan: '<path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/><circle cx="12" cy="12" r="3"/><path d="m16 16-1.9-1.9"/>',
    receipt: '<path d="M4 2v20l2-1 2 1 2-1 2 1 2-1 2 1 2-1 2 1V2l-2 1-2-1-2 1-2-1-2 1-2-1-2 1Z"/><path d="M14 8H8"/><path d="M16 12H8"/><path d="M13 16H8"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    shield: '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
    alert: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    x: '<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/>',
    close: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    help: '<circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><path d="M12 17h.01"/>',
    upload: '<path d="M12 3v12"/><path d="m17 8-5-5-5 5"/><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>',
    download: '<path d="M12 15V3"/><path d="m7 10 5 5 5-5"/><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>',
    user: '<path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
    wallet: '<path d="M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1"/><path d="M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4"/>',
    clock: '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
    chevron: '<path d="m9 18 6-6-6-6"/>',
    search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    book: '<path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/>',
    copy: '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
    store: '<path d="m2 7 4.41-4.41A2 2 0 0 1 7.83 2h8.34a2 2 0 0 1 1.42.59L22 7"/><path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8"/><path d="M15 22v-4a2 2 0 0 0-2-2h-2a2 2 0 0 0-2 2v4"/><path d="M2 7h20"/><path d="M22 7v3a2 2 0 0 1-2 2a2.7 2.7 0 0 1-1.59-.63.7.7 0 0 0-.82 0A2.7 2.7 0 0 1 16 12a2.7 2.7 0 0 1-1.59-.63.7.7 0 0 0-.82 0A2.7 2.7 0 0 1 12 12a2.7 2.7 0 0 1-1.59-.63.7.7 0 0 0-.82 0A2.7 2.7 0 0 1 8 12a2.7 2.7 0 0 1-1.59-.63.7.7 0 0 0-.82 0A2.7 2.7 0 0 1 4 12a2 2 0 0 1-2-2V7"/>',
    refresh: '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
    plus: '<path d="M5 12h14"/><path d="M12 5v14"/>',
    settings: '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/>'
  };
  function svg(name, cls) {
    return '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="lucide ' + (cls || "") + '" aria-hidden="true">' + ICON[name] + "</svg>";
  }

  // 结果档位 → 文案与颜色（与 new-api 的状态色一致：success / warning / destructive）
  var LEVEL = {
    pass: { text: "真实", cls: "text-success", icon: "check" },
    suspect: { text: "可疑", cls: "text-warning", icon: "alert" },
    fake: { text: "虚假", cls: "text-destructive", icon: "x" },
    error: { text: "未能验证", cls: "text-muted-foreground", icon: "help" }
  };
  function statusTag(level) {
    var l = LEVEL[level] || LEVEL.error;
    return '<span class="' + C.status + " " + l.cls + '"><span class="size-1.5 rounded-full bg-current"></span>' + l.text + "</span>";
  }
  function tile(label, value, sub, icon, tone, valueCls) {
    return '<div class="' + C.tile + '"><div class="flex flex-col gap-1 sm:gap-2">' +
      '<div class="' + C.tileLabel + '">' + (icon ? '<span class="' + C.bubble + " " + tone + '" aria-hidden="true">' + svg(icon) + "</span>" : "") +
      '<span class="line-clamp-1 leading-snug">' + esc(label) + "</span></div>" +
      '<div class="' + C.tileValue + (valueCls ? " " + valueCls : "") + '">' + value + "</div>" +
      (sub ? '<p class="' + C.tileSub + '">' + sub + "</p>" : "") + "</div></div>";
  }
  function cardHead(title, desc, right) {
    return '<div class="' + C.cardHead + '"><div class="flex flex-col gap-0.5"><div class="' + C.cardTitle + '">' + esc(title) + "</div>" +
      (desc ? '<div class="' + C.cardDesc + '">' + desc + "</div>" : "") + "</div>" + (right ? '<div class="flex flex-wrap items-center gap-2">' + right + "</div>" : "") + "</div>";
  }
  function table(heads, rowsHtml, emptyText) {
    var h = '<div class="' + C.tableWrap + '"><table class="' + C.table + '"><thead class="' + C.thead + '"><tr class="border-b">' +
      heads.map(function (x) { return '<th class="' + C.th + (x.r ? " text-right" : "") + '">' + x.t + "</th>"; }).join("") +
      '</tr></thead><tbody class="' + C.tbody + '">';
    if (rowsHtml) h += rowsHtml;
    else h += '<tr><td colspan="' + heads.length + '" class="' + C.td + ' h-28 text-center text-muted-foreground font-normal">' + esc(emptyText) + "</td></tr>";
    return h + "</tbody></table></div>";
  }
  function tabs(items, active, attr) {
    return '<div class="' + C.tabsList + '" data-variant="default" role="tablist">' + items.map(function (x) {
      return '<button type="button" role="tab" class="' + C.tab + '" ' + attr + '="' + esc(x.v) + '"' +
        (x.v === active ? ' data-active="" aria-selected="true"' : ' aria-selected="false"') + ">" + x.t + "</button>";
    }).join("") + "</div>";
  }

  // 弹窗（只用宿主的样式类；Esc / 点遮罩关闭）
  function dialog(title, bodyHtml, footHtml) {
    closeDialog();
    var wrap = document.createElement("div");
    wrap.setAttribute("data-relay-dialog", "");
    wrap.innerHTML = '<div class="' + C.overlay + '" data-close></div>' +
      '<div role="dialog" aria-modal="true" class="' + C.dialog + '">' +
      '<div class="flex items-start justify-between gap-4"><h2 class="text-base leading-none font-medium">' + esc(title) + "</h2>" +
      '<button type="button" class="' + C.btnBase + " " + C.btnSm + " " + C.ghost + ' -mt-1 size-7 px-0" data-close aria-label="关闭">' + svg("close") + "</button></div>" +
      '<div class="flex flex-col gap-3" data-body>' + bodyHtml + "</div>" +
      (footHtml ? '<div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end" data-foot>' + footHtml + "</div>" : "") + "</div>";
    document.body.appendChild(wrap);
    wrap.addEventListener("click", function (e) { if (e.target.closest("[data-close]")) closeDialog(); });
    var f = wrap.querySelector("input,select,textarea"); if (f) setTimeout(function () { f.focus(); }, 30);
    return wrap;
  }
  function closeDialog() { document.querySelectorAll("[data-relay-dialog]").forEach(function (n) { n.remove(); }); }
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeDialog(); });
  function field(label, name, value, opts) {
    opts = opts || {};
    return '<label class="flex flex-col gap-1.5"><span class="' + C.label + '">' + esc(label) + (opts.required ? ' <span class="text-destructive">*</span>' : "") + "</span>" +
      (opts.textarea
        ? '<textarea name="' + name + '" rows="2" maxlength="' + (opts.max || 200) + '" class="' + C.input.replace("h-8", "min-h-16 py-1.5") + '">' + esc(value) + "</textarea>"
        : '<input name="' + name + '" value="' + esc(value) + '" maxlength="' + (opts.max || 100) + '" class="' + C.input + '"' + (opts.type ? ' type="' + opts.type + '"' : "") + (opts.placeholder ? ' placeholder="' + esc(opts.placeholder) + '"' : "") + ">") +
      "</label>";
  }
  function notice(html, tone) {
    return '<div class="' + C.alert + " " + (tone === "error" ? "border-destructive/30 bg-destructive/5 text-destructive" : "bg-muted/40 text-muted-foreground") + '">' + html + "</div>";
  }
  function toast(msg, tone) {
    var n = document.createElement("div");
    n.className = "bg-popover text-popover-foreground fixed right-4 bottom-4 z-50 rounded-lg border px-3 py-2 text-sm shadow-md" + (tone === "error" ? " text-destructive" : "");
    n.textContent = msg;
    document.body.appendChild(n);
    setTimeout(function () { n.remove(); }, 2800);
  }

  // ---------------------------------------------------------------- 路由与挂载
  var PAGES = {
    vverify: { label: "模型真伪验证", icon: "scan", render: renderVerify },
    invoice: { label: "发票管理", icon: "receipt", render: renderInvoice },
    invoices: { label: "发票审批", icon: "receipt", render: renderInvoiceAdmin, root: true },
    topup: { label: "钱包管理", icon: "wallet", render: renderTopup, native: "/wallet" },
    routing: { label: "智能路由", icon: "route", render: renderRouting },
    aff: { label: "分销概览", icon: "share", render: renderAff },
    customers: { label: "客户管理", icon: "users", render: renderCustomers },
    suppliers: { label: "供应商管理", icon: "store", render: renderSuppliers, admin: true },
    docs: { label: "文档", icon: "book", render: renderDocs, hidden: true }
  };
  function routeId() {
    var m = /^#([\w-]+)$/.exec(location.hash || "");
    if (m && Object.prototype.hasOwnProperty.call(PAGES, m[1])) return m[1];   // 含 relay-ext.js 注册的扩展页
    // 钱包页整页换成 tokease 同款充值页（原生菜单「钱包管理」保持高亮）
    return location.pathname === "/wallet" && !location.hash ? "topup" : null;
  }
  var cur = { id: null, root: null, path: "", demoted: [] };
  // relay-ext.js（算力 / 排行榜顶栏、扩展控制台页）复用这里的登录态、样式类与挂载机制
  var KIT = window.__relayKit = { hooks: [], PAGES: PAGES, cur: function () { return cur; }, getMe: function () { return ME; } };

  function inset() { return document.querySelector('[data-slot="sidebar-inset"]'); }
  function unmount() {
    var samePath = cur.path === location.pathname;
    if (cur.root) cur.root.remove();
    var host = inset();
    if (host) host.querySelectorAll(":scope > [data-relay-hidden]").forEach(function (n) {
      n.removeAttribute("data-relay-hidden"); n.style.removeProperty("display");
    });
    cur.demoted.forEach(function (a) {
      if (a.isConnected && a.getAttribute("data-relay-was-active") != null) {
        if (samePath) a.setAttribute("data-active", "");
        a.removeAttribute("data-relay-was-active");
      }
    });
    cur.demoted = [];
    document.querySelectorAll("[data-relay-nav] [data-slot=sidebar-menu-button]").forEach(function (a) { a.removeAttribute("data-active"); a.removeAttribute("aria-current"); });
    closeDialog();
    cur.id = null; cur.root = null;
  }
  function mount(id, host) {
    if (cur.root) cur.root.remove();
    var root = document.createElement("div");
    root.className = C.page;
    root.setAttribute("data-relay-root", id);
    host.appendChild(root);
    cur.id = id; cur.root = root; cur.path = location.pathname;
    PAGES[id].render(root);
  }
  function syncActive(id) {
    document.querySelectorAll('[data-slot="sidebar-menu-button"]').forEach(function (a) {
      var mine = a.closest("[data-relay-nav]");
      if (mine) {
        var on = id && mine.getAttribute("data-relay-nav") === id;
        if (on && !a.hasAttribute("data-active")) { a.setAttribute("data-active", ""); a.setAttribute("aria-current", "page"); }
        if (!on && a.hasAttribute("data-active")) { a.removeAttribute("data-active"); a.removeAttribute("aria-current"); }
      } else if (id && PAGES[id].native && a.getAttribute("href") === PAGES[id].native) {
        if (!a.hasAttribute("data-active")) a.setAttribute("data-active", "");
      } else if (id && a.hasAttribute("data-active")) {
        a.removeAttribute("data-active");
        a.setAttribute("data-relay-was-active", "");
        if (cur.demoted.indexOf(a) < 0) cur.demoted.push(a);
      }
    });
  }
  // ---------------------------------------------------------------- 首页 / 关于里的模型广场 iframe
  // 1) 高度贴满顶栏以下的视口，不出现外层滚动条（new-api 默认给 h-screen，会比视口多出一个顶栏高）
  // 2) 首页 /#docs 时让 iframe 切到「接入文档」，并把顶栏高亮从「主页」挪到「文档」
  function marketFrame() { return document.querySelector('iframe[src*="/market/"]'); }
  function fitFrame(f) {
    // 首页顶栏是透明悬浮在内容上面的：把 iframe 往下推到顶栏下沿，高度 = 视口 - 顶栏，外层不再滚动
    var hdr = document.querySelector("header");
    var hb = hdr ? Math.round(hdr.getBoundingClientRect().bottom + window.scrollY) : 0;
    var cur = parseFloat(f.style.marginTop) || 0;
    var top = Math.round(f.getBoundingClientRect().top + window.scrollY - cur);
    var mt = Math.max(0, hb - top);
    if (cur !== mt) f.style.marginTop = mt + "px";
    var h = Math.max(320, window.innerHeight - Math.max(hb, top));
    if (f.style.height !== h + "px") f.style.height = h + "px";
  }
  function framePage() { return location.pathname === "/" && location.hash === "#docs" ? "docs" : (location.pathname === "/about" ? "about" : "home"); }
  // 宿主主题 / 语言 / 登录态推给 iframe（new-api 的「关于」页不会推，首页只在加载时推一次）
  // 语言以 i18next 存的为准（new-api 不维护 <html lang>，它一直是 en）
  function hostLang() {
    var l = store("i18nextLng") || navigator.language || "zh";
    return /^en/i.test(l) ? "en" : "zh";
  }
  function hostState() {
    var html = document.documentElement;
    return { themeMode: html.classList.contains("dark") ? "dark" : "light", lang: hostLang(), loggedIn: !!(ME && ME.id), agent: !!(ME && ME.group === "agent") };
  }
  // 代理价（2026-11-20）：用户分组 agent 的客户（代理）在首页模型广场看到代理价。
  // 代理价目录不公开（monitor /public/catalog-agent 只给 agent 分组的登录用户），宿主带凭据取来推给 iframe
  var AGENT_CAT = null, AGENT_CATP = null;
  function agentCatalog() {
    if (!(ME && ME.id && ME.group === "agent")) return Promise.resolve(null);
    if (AGENT_CAT) return Promise.resolve(AGENT_CAT);
    if (!AGENT_CATP) AGENT_CATP = api("/public/catalog-agent", { headers: { "New-Api-User": String(ME.id) }, cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (j) { AGENT_CAT = j && j.success ? j.data : null; if (!AGENT_CAT) setTimeout(function () { AGENT_CATP = null; }, 30000); return AGENT_CAT; },
        function () { setTimeout(function () { AGENT_CATP = null; }, 30000); return null; });
    return AGENT_CATP;
  }
  // 切语言时 i18next 写 localStorage：同页写入不触发 storage 事件，包一层 setItem 及时推给 iframe
  (function () {
    try {
      var orig = Storage.prototype.setItem;
      Storage.prototype.setItem = function (k, v) {
        var r = orig.apply(this, arguments);
        if (k === "i18nextLng") setTimeout(function () { pushState(marketFrame()); }, 0);
        return r;
      };
    } catch (er) { /* 忽略 */ }
  })();
  function pushState(f) {
    if (!f || !f.contentWindow) return;
    try { f.contentWindow.postMessage(hostState(), "*"); } catch (er) { /* 忽略 */ }
    agentCatalog().then(function (c) {
      if (c && f.contentWindow) try { f.contentWindow.postMessage({ agentCatalog: c }, "*"); } catch (er) { /* 忽略 */ }
    });
  }
  var lastFrameClass = null;
  new MutationObserver(function () {
    // 打开/关闭抽屉只切 relay-modal 遮罩（不涉及主题/布局），别因此给 iframe 重发主题与代理价目录
    var key = String(document.documentElement.getAttribute("class") || "").replace(/\brelay-modal\b/g, "").replace(/\s+/g, " ").trim();
    if (key === lastFrameClass) return;
    lastFrameClass = key;
    pushState(marketFrame());
  }).observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
  // 顶栏文案「主页」→「首页」：只做视觉替换（不动 React 管的文本节点，切语言不会错乱）
  function renameHome() {
    document.querySelectorAll('header a[href="/"]:not(.group), [role="dialog"] a[href="/"]').forEach(function (a) {
      var zh = a.textContent.trim() === "主页";
      if (zh && !a.hasAttribute("data-relay-home")) a.setAttribute("data-relay-home", "");
      if (!zh && a.hasAttribute("data-relay-home")) a.removeAttribute("data-relay-home");
    });
  }
  // 登录 / 注册 / 找回密码页没有顶栏：右上角放「返回首页」
  function backButton() {
    var on = /^\/(sign-in|sign-up|register|login|forgot-password|reset)/.test(location.pathname);
    var b = document.querySelector("[data-relay-back]");
    if (on && !b) {
      b = document.createElement("a");
      b.setAttribute("data-relay-back", "");
      b.href = "/";
      b.className = C.btnBase + " " + C.btnMd + " " + C.outline;
      b.innerHTML = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>返回首页';
      b.addEventListener("click", function (e) {
        e.preventDefault();
        history.pushState(history.state, "", "/");
        window.dispatchEvent(new PopStateEvent("popstate", { state: history.state }));
      });
      document.body.appendChild(b);
    } else if (!on && b) b.remove();
  }
  function syncFrame() {
    if (location.pathname !== "/") { var bt0 = document.getElementById("relay-boot"); if (bt0 && document.getElementById("root").childNodes.length) bt0.remove(); }
    renameHome();
    backButton();
    var f = marketFrame();
    if (f && !f.__relayStateHooked) {
      f.__relayStateHooked = true;
      f.addEventListener("load", function () { pushState(f); });
    }
    // 登录态（决定横幅里显示「免费注册」还是「进入控制台」）：宿主带过登录凭据才去查，未登录不打 /api/user/self（免得控制台报 401）
    if (f && AUTH && !ME && !MEP) me().then(function () { pushState(f); }).catch(function () { pushState(f); });
    // 有模型广场 iframe 的页面（首页 / 关于）外层不滚动，滚动只在 iframe 里，避免双滚动条
    document.documentElement.classList.toggle("relay-market", !!f);
    document.documentElement.classList.toggle("relay-dash", !!document.querySelector('[data-slot="sidebar"]'));
    document.documentElement.classList.toggle("relay-wide", /^\/(rankings|pricing|about|user-agreement|privacy-policy)?$/.test(location.pathname) && !document.querySelector('[data-slot="sidebar"]'));
    if (!f) document.documentElement.classList.remove("relay-modal");
    if (f) {
      fitFrame(f);
      var page = framePage();
      if (!f.__relayLoadHooked) {
        f.__relayLoadHooked = true;
        f.addEventListener("load", function () { f.__relayPage = null; syncFrame(); });
      }
      if (f.__relayPage !== page && f.contentWindow) {
        try { f.contentWindow.postMessage({ page: page }, "*"); f.__relayPage = page; } catch (er) { /* 还没加载完，load 时再发 */ }
      }
    }
    // 顶栏高亮：首页文档态下「文档」亮、「主页」不亮
    var docsOn = location.pathname === "/" && location.hash === "#docs";
    document.querySelectorAll("header a[href]").forEach(function (a) {
      var u; try { u = new URL(a.getAttribute("href"), location.href); } catch (er) { return; }
      if (u.origin !== location.origin) return;
      var isDocs = u.pathname === "/" && u.hash === "#docs", isHome = u.pathname === "/" && !u.hash;
      if (!isDocs && !isHome) return;
      var want = isDocs ? docsOn : (location.pathname === "/" && !docsOn);
      if (want) { a.setAttribute("data-relay-on", ""); a.removeAttribute("data-relay-off"); }
      else if (isHome && location.pathname === "/") { a.setAttribute("data-relay-off", ""); a.removeAttribute("data-relay-on"); }
      else { a.removeAttribute("data-relay-on"); a.removeAttribute("data-relay-off"); }
    });
  }
  window.addEventListener("resize", function () { var f = marketFrame(); if (f) fitFrame(f); });
  document.addEventListener("click", function (e) {
    if (!document.documentElement.classList.contains("relay-modal") || !e.target.closest("header")) return;
    e.preventDefault(); e.stopPropagation();
    var f = marketFrame(); if (f && f.contentWindow) try { f.contentWindow.postMessage({ closeSheet: true }, "*"); } catch (er) { /* 忽略 */ }
  }, true);
  // 模型广场里的「进入控制台 / 注册 / 排行榜…」按钮：走宿主自己的路由跳转（不整页重载，顶栏不闪）
  window.addEventListener("message", function (e) {
    var f = marketFrame(), d = e.data;
    if (!f || e.source !== f.contentWindow || !d) return;
    if (d.relayMarketReady) { var bt = document.getElementById("relay-boot"); if (bt) bt.remove(); return; }
    if (typeof d.relayModal === "boolean") { document.documentElement.classList.toggle("relay-modal", d.relayModal); return; }
    if (typeof d.relayNavigate !== "string") return;
    document.documentElement.classList.remove("relay-modal");
    var path = d.relayNavigate;
    if (!/^\/(?!\/)[\w\-\/.?=&#%]*$/.test(path)) return;           // 只接受站内路径
    try { e.source.postMessage({ relayNavAck: path }, "*"); } catch (er) { /* 忽略 */ }
    if (path === "/#docs" || path === "/") {
      history.pushState(history.state, "", path);
      if (location.pathname !== "/") window.dispatchEvent(new PopStateEvent("popstate", { state: history.state }));
      schedule();
      window.scrollTo(0, 0);
      return;
    }
    history.pushState(history.state, "", path);
    window.dispatchEvent(new PopStateEvent("popstate", { state: history.state }));
    window.scrollTo(0, 0);
  });
  // 首屏骨架：控制台入口脚本 1.8MB，1Mbps 下要十几秒；body 一出现就先画出页面大致形状（与 tokease 同款亮光扫过）
  (function bootSkeleton() {
    function B(w, h, r, extra) { return '<span class="rb-b" style="width:' + w + ';height:' + h + 'px;border-radius:' + (r || 6) + 'px;' + (extra || "") + '"></span>'; }
    function build() {
      if (document.getElementById("relay-boot")) return true;
      var rootEl = document.getElementById("root");
      if (!rootEl) return false;                 // 等 #root 解析出来，骨架要排在它后面（#root 有内容后用兄弟选择器隐藏）
      if (rootEl.childNodes.length) return true;  // 控制台已经渲染（缓存命中），不需要骨架
      var home = location.pathname === "/";
      var head = '<div class="rb-head">' + B("28px", 28, 8) + B("88px", 16) + '<span style="flex:1"></span>' + B("44px", 14) + B("44px", 14) + B("44px", 14) + B("44px", 14) + B("60px", 30, 999) + "</div>";
      var body;
      if (home) {
        // 与首页 iframe（/market/index.html）的内联骨架同一套结构和样式，iframe 骨架接手时不跳
        var sb = function (c) { return '<span class="sk-b ' + c + '"></span>'; };
        var pills = function (n) { var h = ""; for (var k = 0; k < n; k++) h += sb("sk-pill"); return '<div class="sk-pills">' + h + "</div>"; };
        var row = '<div class="sk-row">' + sb("sk-cell") + sb("sk-cell") + sb("sk-cell") + sb("sk-cell") + "</div>";
        var card = '<div class="sk-card"><div class="sk-card-head">' + sb("sk-av") + '<div class="sk-card-title">' + sb("sk-l-lg") + sb("sk-l-md") + "</div>" + sb("sk-ic") + "</div>" +
          '<div class="sk-price">' + row + row + row + '</div><div class="sk-foot">' + sb("sk-tag") + sb("sk-det") + "</div></div>";
        var cards = ""; for (var i = 0; i < 9; i++) cards += card;
        body = '<div class="mk-page-bg rb-main"><div class="sk"><div class="sk-hero"><span class="sk-hero-dots"><i class="on"></i><i></i><i></i><i></i></span></div>' +
          '<div class="sk-layout"><aside class="sk-side"><div class="sk-head">' + sb("sk-l-md") + sb("sk-det") + '</div><div class="sk-tools">' + sb("sk-in") + sb("sk-in") + "</div>" +
          '<div class="sk-filter">' + sb("sk-l-sm") + pills(4) + '</div><div class="sk-filter">' + sb("sk-l-sm") + pills(5) + '</div><div class="sk-filter">' + sb("sk-l-sm") + pills(3) + "</div></aside>" +
          '<div class="sk-content"><div class="sk-grid">' + cards + "</div></div></div></div></div>";
      } else {
        body = '<div style="padding:24px 32px;display:grid;gap:16px">' + B("220px", 28) + B("360px", 14) + '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px">' +
          B("100%", 120, 12) + B("100%", 120, 12) + B("100%", 120, 12) + "</div>" + B("100%", 320, 12) + "</div>";
      }
      var d = document.createElement("div");
      d.id = "relay-boot"; d.setAttribute("aria-hidden", "true");
      if (home) {
        // 首页：控制台顶栏渲染出来后，骨架退到顶栏下方继续显示，等首页 iframe 自己的骨架画好（relayMarketReady）再撤，最多 15 秒
        d.className = "rb-wait";
        // 兜底：控制台渲染出来后 15 秒 iframe 仍没回话就撤（计时从 #root 有内容起算，1Mbps 下脚本本身可能要下载几十秒）
        var since = 0, iv = setInterval(function () {
          if (!d.parentNode) { clearInterval(iv); return; }
          if (!since && rootEl.childNodes.length) since = Date.now();
          if (since && Date.now() - since > 15000) { clearInterval(iv); d.remove(); }
        }, 500);
      }
      d.innerHTML = head + body;
      rootEl.insertAdjacentElement("afterend", d);
      return true;
    }
    if (!build()) {
      var mo = new MutationObserver(function () { if (build()) mo.disconnect(); });
      mo.observe(document.documentElement, { childList: true, subtree: true });
    }
  })();
  (function () {
    var st = document.createElement("style");
    st.textContent =
      // 顶栏外链（文档）也用站内链接的配色；高亮态与宿主激活项一致（字重 + 前景色）
      'header a[data-relay-on]{color:var(--foreground)!important;font-weight:600!important}' +
      'header a[data-relay-off]{color:var(--muted-foreground)!important;font-weight:500!important}' +
      'header a[href$="/#docs"] svg.lucide-external-link,header a[href$="/#docs"] [class*="external"]{display:none!important}' +
      'iframe[src*="/market/"]{display:block;border:0;width:100%}' +
      'html.relay-market,html.relay-market body{overflow:clip!important;height:100%}' +
      // 全站同一套字体（首页 iframe 里也用这套）
      ':root{--font-ui-sans:"Public Sans Variable","Public Sans","PingFang SC","Hiragino Sans GB","Microsoft YaHei",-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}' +
      // 暗色：冷调深灰（与首页模型广场同一套色值）
      '.dark{--background:#16161a!important;--card:#26272d!important;--popover:#26272d!important;--muted:#2b2c31!important;--secondary:#2b2c31!important;' +
      '--border:rgba(255,255,255,.08)!important;--input:rgba(255,255,255,.14)!important;--sidebar:#131317!important}' +
      // 顶栏：首页 / 排行榜 / 关于的公共顶栏通栏铺开，与下方内容左右对齐；两种顶栏统一 56px 高
      ':root{--app-header-height:3.5rem}' +
      'header.fixed.inset-x-0>div.max-w-7xl{max-width:none!important;padding-left:24px!important;padding-right:24px!important}' +
      // 公共页（排行榜等）正文也通栏，左边缘与顶栏 logo、首页内容对齐（32px）
      'html.relay-wide .max-w-7xl:not(header *):not(header),html.relay-wide .max-w-\\[1280px\\]{max-width:none!important;padding-left:32px!important;padding-right:32px!important}' +
      'header.fixed.inset-x-0 nav.h-16{height:56px!important}' +
      // 顶栏当前项：灰色胶囊（不改布局，用阴影撑出内边距）
      'header nav a[aria-current="page"]:not(.group):not([data-relay-off]),header nav a[data-relay-on]:not(.group){color:var(--foreground)!important;font-weight:600!important;background:rgba(46,50,56,.06);box-shadow:0 0 0 6px rgba(46,50,56,.06);border-radius:6px}' +
      '.dark header nav a[aria-current="page"]:not(.group):not([data-relay-off]),.dark header nav a[data-relay-on]:not(.group){background:rgba(255,255,255,.1);box-shadow:0 0 0 6px rgba(255,255,255,.1)}' +
      'header.fixed nav a[aria-current="page"]:not(.group):not([data-relay-off]),header.fixed nav a[data-relay-on]:not(.group){box-shadow:none}' +
      // 首页详情弹窗打开时，顶栏一起压暗、不可点（和弹窗遮罩同一层感觉）
      // 遮罩色与首页 iframe 里详情抽屉的遮罩一致（tokease：rgba(22,22,26,.6)）；点顶栏区域等于点遮罩，关闭抽屉
      'html.relay-modal header{pointer-events:auto!important}html.relay-modal header>*{pointer-events:none!important}' +
      'html.relay-modal header::after{content:"";position:absolute;inset:0;z-index:100;background:rgba(22,22,26,.6);cursor:default}' +
      // 登录 / 注册页右上角「返回首页」
      '[data-relay-back]{position:fixed;top:14px;right:20px;z-index:60}' +
      // 首屏脚本没下载完前（1Mbps 下可能十几秒）给一个品牌色的加载占位，而不是一片空白
      // 控制台脚本还没下载完时的骨架（见下方 bootSkeleton）；React 挂载后 #root 非空即隐藏
      '#root:not(:empty)~#relay-boot:not(.rb-wait){display:none}' +
      '#relay-boot{position:fixed;inset:0;z-index:2147483000;overflow:hidden;background:#fff;animation:rb-enter .18s ease-out both}' +
      '.dark #relay-boot{background:#16161a}' +
      '@media (prefers-color-scheme:dark){html:not(.light) #relay-boot{background:#16161a}}' +
      '#relay-boot .rb-b{position:relative;display:block;overflow:hidden;border-radius:6px;background:rgba(100,116,139,.13)}' +
      '#relay-boot .rb-b::after{content:"";position:absolute;inset:0;transform:translateX(-100%);background:linear-gradient(90deg,transparent,rgba(255,255,255,.72),transparent);animation:rb-shimmer 1.55s ease-in-out infinite}' +
      '.dark #relay-boot .rb-b{background:rgba(148,163,184,.16)}.dark #relay-boot .rb-b::after{background:linear-gradient(90deg,transparent,rgba(255,255,255,.09),transparent)}' +
      '@media (prefers-color-scheme:dark){html:not(.light) #relay-boot .rb-b{background:rgba(148,163,184,.16)}html:not(.light) #relay-boot .rb-b::after{background:linear-gradient(90deg,transparent,rgba(255,255,255,.09),transparent)}}' +
      '#relay-boot .rb-head{display:flex;align-items:center;gap:24px;height:56px;padding:0 32px;box-sizing:border-box}' +
      "#relay-boot .mk-page-bg{ background: linear-gradient(#e8f0fe, #fff, #f8f9fa); }.dark #relay-boot .mk-page-bg, .dark #relay-boot .mk-page-bg{ background: linear-gradient(rgba(99, 102, 241, .1) 0%, transparent 50%, rgba(20, 184, 166, .08) 100%); }#relay-boot .sk{ width: 100%; animation: rb-sk-enter 180ms ease-out both; }#relay-boot .sk-hero{ position: relative; width: 100%; aspect-ratio: 6.4 / 1; background: #111827; overflow: hidden; }#relay-boot .sk-hero-dots{ position: absolute; left: 50%; bottom: 20px; transform: translateX(-50%); display: flex; align-items: center; gap: 10px; padding: 10px 14px; border-radius: 999px; background: rgba(255, 255, 255, .62); box-shadow: 0 8px 22px rgba(15, 23, 42, .14); }#relay-boot .sk-hero-dots i{ width: 12px; height: 12px; border-radius: 999px; background: rgba(255, 255, 255, .4); box-shadow: inset 0 0 0 1px rgba(255, 255, 255, .42), 0 2px 7px rgba(15, 23, 42, .12); }#relay-boot .sk-hero-dots i.on{ width: 32px; background: #f59e0b; box-shadow: 0 2px 8px rgba(245, 158, 11, .45); }#relay-boot .sk-layout{ display: flex; gap: 16px; padding: 24px 16px 0; }#relay-boot .sk-side{ width: 300px; min-width: 300px; padding: 16px; box-sizing: border-box; }#relay-boot .sk-head{ display: flex; align-items: center; justify-content: space-between; margin-bottom: 16px; }#relay-boot .sk-tools{ display: grid; gap: 8px; margin-bottom: 20px; }#relay-boot .sk-filter + .sk-filter{ margin-top: 16px; }#relay-boot .sk-pills{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }#relay-boot .sk-content{ flex: 1; min-width: 0; padding: 8px; }#relay-boot .sk-grid{ display: grid; grid-template-columns: repeat(auto-fill, minmax(310px, 1fr)); gap: 12px; }#relay-boot .sk-card{ min-width: 0; min-height: 278px; padding: 18px; box-sizing: border-box; overflow: hidden; border: 1px solid rgba(59, 130, 246, .1); border-radius: 10px; background: rgba(255, 255, 255, .62); }.dark #relay-boot .sk-card{ border-color: rgba(255, 255, 255, .08); background: #35363c; }#relay-boot .sk-card-head{ display: flex; align-items: flex-start; gap: 12px; }#relay-boot .sk-card-title{ display: grid; flex: 1; min-width: 0; gap: 8px; padding-top: 2px; }#relay-boot .sk-price{ display: grid; gap: 8px; margin-top: 18px; padding: 12px; border: 1px solid rgba(59, 130, 246, .1); border-radius: 8px; background: rgba(255, 255, 255, .42); }.dark #relay-boot .sk-price{ border-color: rgba(255, 255, 255, .08); background: rgba(255, 255, 255, .035); }#relay-boot .sk-row{ display: grid; grid-template-columns: .75fr 1fr 1fr .65fr; gap: 8px; }#relay-boot .sk-foot{ display: flex; justify-content: space-between; gap: 12px; margin-top: 16px; }#relay-boot .sk-b{ position: relative; display: block; overflow: hidden; border-radius: 6px; background: rgba(100, 116, 139, .13); }#relay-boot .sk-b::after{ content: \"\"; position: absolute; inset: 0; transform: translateX(-100%); background: linear-gradient(90deg, transparent, rgba(255, 255, 255, .72), transparent); animation: rb-sk-shimmer 1.55s ease-in-out infinite; }.dark #relay-boot .sk-b{ background: rgba(148, 163, 184, .16); }.dark #relay-boot .sk-b::after{ background: linear-gradient(90deg, transparent, rgba(255, 255, 255, .09), transparent); } @keyframes rb-sk-shimmer { 100% { transform: translateX(100%); } }#relay-boot .sk-l-sm{ width: 34%; height: 12px; }#relay-boot .sk-l-md{ width: 62%; height: 15px; }#relay-boot .sk-l-lg{ width: 78%; height: 20px; }#relay-boot .sk-in{ width: 100%; height: 32px; border-radius: 8px; }#relay-boot .sk-pill{ width: 70px; height: 30px; border-radius: 8px; }#relay-boot .sk-pill:nth-child(2n){ width: 88px; }#relay-boot .sk-av{ width: 42px; height: 42px; flex: none; border-radius: 9px; }#relay-boot .sk-ic{ width: 28px; height: 28px; flex: none; border-radius: 7px; }#relay-boot .sk-cell{ width: 100%; height: 12px; }#relay-boot .sk-tag{ width: 72px; height: 24px; border-radius: 999px; }#relay-boot .sk-det{ width: 30px; height: 24px; border-radius: 7px; } @keyframes rb-skeleton-loading { 0% { background-position: 100% 50%; } 100% { background-position: 0 50%; } } @keyframes rb-sk-enter { from { opacity: 0; } to { opacity: 1; } }@media (max-width: 767px){#relay-boot .sk-hero{ aspect-ratio: auto; height: 360px; }#relay-boot .sk-layout{ flex-direction: column; padding-top: 24px; }#relay-boot .sk-side{ width: 100%; min-width: 100%; padding: 0 0 4px; }#relay-boot .sk-content{ padding: 0; }#relay-boot .sk-grid{ grid-template-columns: minmax(0, 1fr); }#relay-boot .sk-card{ min-height: 260px; }#relay-boot .sk-card:nth-child(n + 5){ display: none; }}@media (prefers-reduced-motion: reduce){#relay-boot .sk, #relay-boot .sk-b::after{ animation: none; }}" +
      '#root:not(:empty)~#relay-boot.rb-wait{display:block;top:56px}#root:not(:empty)~#relay-boot.rb-wait .rb-head{display:none}' +
      '@keyframes rb-shimmer{100%{transform:translateX(100%)}}@keyframes rb-enter{from{opacity:0}}' +
      '@media (prefers-reduced-motion:reduce){#relay-boot,#relay-boot .rb-b::after{animation:none}}' +
      '@keyframes relay-spin{to{transform:rotate(360deg)}}' +
      // 扩展页表格列间距（金额右对齐后紧挨着下一列）
      '[data-relay-root] table th,[data-relay-root] table td{padding-left:.75rem!important;padding-right:1rem!important}' +
      '[data-relay-root] table th.text-right,[data-relay-root] table td.text-right{padding-right:1.5rem!important}' +
      // 控制台内所有路由都高亮顶栏「控制台」
      'html.relay-dash header nav a[href="/dashboard"]{color:var(--foreground)!important;font-weight:600!important;background:rgba(46,50,56,.06);box-shadow:0 0 0 6px rgba(46,50,56,.06);border-radius:6px}' +
      '.dark.relay-dash header nav a[href="/dashboard"]{background:rgba(255,255,255,.1);box-shadow:0 0 0 6px rgba(255,255,255,.1)}' +
      'a[data-relay-home]{font-size:0!important}a[data-relay-home]::after{content:"首页";font-size:.875rem}';
    (document.head || document.documentElement).appendChild(st);
  })();

  function sync() {
    syncFrame();
    injectNav();
    restyleNav();
    KIT.hooks.forEach(function (fn) { try { fn(); } catch (er) { /* 扩展钩子出错不影响原有页面 */ } });
    var id = routeId();
    var host = inset();
    if (!id || !host) { if (cur.root) unmount(); return; }
    if (cur.id !== id || !cur.root || !host.contains(cur.root)) mount(id, host);
    Array.prototype.forEach.call(host.children, function (n) {
      if (n !== cur.root && !n.hasAttribute("data-relay-hidden")) { n.setAttribute("data-relay-hidden", ""); n.style.display = "none"; }
    });
    syncActive(id);
  }

  // 侧栏：在「任务日志」后面放两项，节点从宿主的菜单项克隆，样式与交互态完全一致
  function injectNav() {
    var anchor = document.querySelector('[data-slot="sidebar"] a[data-slot="sidebar-menu-button"][href="/usage-logs/task"]') ||
      document.querySelector('[data-slot="sidebar"] a[data-slot="sidebar-menu-button"][href="/keys"]');
    var li = anchor && anchor.closest('[data-slot="sidebar-menu-item"]');
    if (!li || !li.parentElement) return;
    var list = li.parentElement;
    var after = li;
    ["vverify"].forEach(function (id) {
      var item = document.querySelector('[data-relay-nav="' + id + '"]');
      if (!item) item = makeNav(li, id);
      if (after.nextElementSibling !== item) after.insertAdjacentElement("afterend", item);
      after = item;
    });
    // 个人中心：钱包管理 → 发票管理 → 个人设置 → 安全与访问 → 智能路由（与 tokease 顺序一致）
    var wa = document.querySelector('[data-slot="sidebar"] a[data-slot="sidebar-menu-button"][href="/wallet"]');
    var wli = wa && wa.closest('[data-slot="sidebar-menu-item"]');
    if (wli) {
      var inv = document.querySelector('[data-relay-nav="invoice"]') || makeNav(li, "invoice");
      if (wli.nextElementSibling !== inv) wli.insertAdjacentElement("afterend", inv);
      var plist = wli.parentElement;
      var lastNative = Array.prototype.filter.call(plist.children, function (n) { return !n.hasAttribute("data-relay-nav"); }).pop();
      var rt = document.querySelector('[data-relay-nav="routing"]') || makeNav(li, "routing");
      if (lastNative && lastNative !== wli && lastNative.nextElementSibling !== rt) lastNative.insertAdjacentElement("afterend", rt);
      else if (!rt.parentElement) plist.appendChild(rt);
      // 代理分销：自建一个分组，放在个人中心分组后面
      var pg = plist.closest('[data-slot="sidebar-group"]');
      var ag = document.querySelector('[data-relay-group="aff"]');
      if (pg && !ag) {
        ag = pg.cloneNode(false); ag.setAttribute("data-relay-group", "aff");
        var lab = pg.querySelector('[data-slot="sidebar-group-label"]');
        if (lab) { var l2 = lab.cloneNode(false); l2.textContent = "代理分销"; ag.appendChild(l2); }
        var ul = plist.cloneNode(false); ag.appendChild(ul);
        ["aff", "customers"].forEach(function (id) { ul.appendChild(makeNav(li, id)); });
      }
      if (pg && ag && pg.nextElementSibling !== ag) pg.insertAdjacentElement("afterend", ag);
    }
    // 超级管理员：管理员组「兑换码」后面加「发票管理」（普通管理员和用户看不到；接口也只认超级管理员）
    var adminAnchor = document.querySelector('[data-slot="sidebar"] a[data-slot="sidebar-menu-button"][href="/redemption-codes"]') ||
      document.querySelector('[data-slot="sidebar"] a[data-slot="sidebar-menu-button"][href="/users"]');
    var adminLi = adminAnchor && adminAnchor.closest('[data-slot="sidebar-menu-item"]');
    var existing = document.querySelector('[data-relay-nav="invoices"]');
    if (!adminLi || !ME) { if (!ME && adminLi) me().then(schedule).catch(function () { }); return; }
    // 管理员（role ≥ 10）：「渠道管理」后面加「供应商管理」——按供应商（渠道标签）聚合查看与批量管理渠道
    var chAnchor = document.querySelector('[data-slot="sidebar"] a[data-slot="sidebar-menu-button"][href="/channels"]');
    var chLi = chAnchor && chAnchor.closest('[data-slot="sidebar-menu-item"]');
    var sup = document.querySelector('[data-relay-nav="suppliers"]');
    if (chLi && Number(ME.role) >= 10) {
      if (!sup) sup = makeNav(chLi, "suppliers");
      if (chLi.nextElementSibling !== sup) chLi.insertAdjacentElement("afterend", sup);
    } else if (sup && Number(ME.role) < 10) sup.remove();
    if (Number(ME.role) < 100) { if (existing) existing.remove(); return; }
    if (!existing) existing = makeNav(adminLi, "invoices");
    if (adminLi.nextElementSibling !== existing) adminLi.insertAdjacentElement("afterend", existing);
  }

  // 侧栏项：从宿主的菜单项克隆，样式与交互态完全一致（relay-ext.js 也用它）
  function makeNav(li, id) {
    var item = li.cloneNode(true);
    (function () {
      item.setAttribute("data-relay-nav", id);
      var a = item.querySelector('[data-slot="sidebar-menu-button"]');
      a.setAttribute("href", "#" + id);
      ["data-active", "aria-current", "data-status", "data-relay-was-active"].forEach(function (k) { a.removeAttribute(k); });
      var old = a.querySelector("svg");
      var cls = old ? (old.getAttribute("class") || "").replace(/lucide-[\w-]+/g, "") : "lucide shrink-0";
      if (old) old.insertAdjacentHTML("beforebegin", svg(PAGES[id].icon, cls.replace(/\blucide\b/, "").trim()));
      if (old) old.remove();
      var spans = a.querySelectorAll("span");
      if (spans.length) spans[spans.length - 1].textContent = PAGES[id].label;
      a.addEventListener("click", function () {
        // 移动端侧栏是抽屉：点了以后收起来，和原生菜单一致
        if (a.closest('[data-mobile="true"]')) setTimeout(function () {
          document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        }, 0);
      });
    })();
    return item;
  }

  // 点宿主自己的导航时先把扩展页收起来（含「点当前所在页」这种路由不变的情况）
  document.addEventListener("click", function (e) {
    var dl = e.target.closest && e.target.closest("a[href]");
    if (dl && !dl.closest("[data-relay-root]")) {
      var u = null;
      try { u = new URL(dl.getAttribute("href"), location.href); } catch (er) { u = null; }
      // 顶栏「文档」（docs_link = /#docs）：在首页 iframe 里打开公开接入文档，不新开标签页、不离开这套顶栏
      if (u && u.origin === location.origin && u.hash === "#docs" && u.pathname === "/") {
        e.preventDefault();
        if (location.pathname === "/") { if (location.hash !== "#docs") history.pushState(history.state, "", "/#docs"); schedule(); }
        else { history.pushState(history.state, "", "/#docs"); window.dispatchEvent(new PopStateEvent("popstate", { state: history.state })); }
        return;
      }
      if (u && u.origin === location.origin && u.hash === "#docs") {
        e.preventDefault();
        if (inset()) { history.pushState(history.state, "", location.pathname + location.search + "#docs"); schedule(); }
        else location.assign("/dashboard/overview#docs");
        return;
      }
      // 在首页文档页时点「主页」：去掉 #docs 回到模型广场
      if (u && u.origin === location.origin && u.pathname === "/" && !u.hash && location.pathname === "/" && location.hash === "#docs") {
        e.preventDefault();
        history.pushState(history.state, "", "/");
        schedule();
        return;
      }
    }
    if (!cur.root) return;
    var a = e.target.closest && e.target.closest("a[href]");
    if (!a || a.closest("[data-relay-nav]") || a.closest("[data-relay-root]") || a.target === "_blank") return;
    var href = a.getAttribute("href") || "";
    if (href.charAt(0) !== "/") return;
    // 去别的页：路由会新开一条历史，返回键还能回到这里；点的是当前所在页（路由不动）时才就地去掉锚点
    if (a.pathname !== location.pathname) return;   // 路由换页时 URL 变化会触发 sync 自动收起，不闪原页面
    if (PAGES[cur.id] && PAGES[cur.id].native === a.pathname && !location.hash) { e.preventDefault(); return; }
    history.replaceState(history.state, "", location.pathname + location.search);
    unmount();
  }, true);

  var scheduled = false;
  function schedule() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(function () { scheduled = false; sync(); });
  }
  ["pushState", "replaceState"].forEach(function (k) {
    var orig = history[k];
    history[k] = function () { var r = orig.apply(this, arguments); schedule(); return r; };
  });
  window.addEventListener("hashchange", schedule);
  window.addEventListener("popstate", schedule);
  new MutationObserver(function (list) {
    for (var i = 0; i < list.length; i++) {
      var t = list[i].target;
      if (!(cur.root && cur.root.contains(t))) { schedule(); return; }
    }
  }).observe(document.documentElement, { childList: true, subtree: true });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", schedule, { once: true });
  else schedule();

  function shell(root, title, actionsHtml, bodyHtml) {
    root.innerHTML = '<main class="' + C.main + '"><div class="' + C.head + '"><div class="' + C.headRow + '">' +
      '<div class="min-w-0 flex-1"><h2 class="' + C.h2 + '">' + esc(title) + "</h2></div>" +
      '<div class="' + C.actions + '" data-actions>' + (actionsHtml || "") + "</div></div></div>" +
      '<div class="' + C.body + '"><div class="' + C.stack + '" data-content>' + (bodyHtml || "") + "</div></div></main>";
    return { actions: root.querySelector("[data-actions]"), content: root.querySelector("[data-content]") };
  }
  function loading(h) { return '<div class="' + C.card + '"><div class="' + C.empty + ' h-40">' + (h || "加载中…") + "</div></div>"; }

  // ================================================================ 模型真伪验证
  var RANGES = [{ v: "1", t: "24 小时" }, { v: "7", t: "7 天" }, { v: "30", t: "30 天" }];

  function renderVerify(root) {
    var days = store("relay:vverify:days") || "7";
    if (!RANGES.some(function (r) { return r.v === days; })) days = "7";
    var s = shell(root, "模型真伪验证",
      tabs(RANGES, days, "data-days") + btn("outline", "sm", svg("upload") + "上传核验", ' data-upload'), loading());
    s.actions.addEventListener("click", function (e) {
      var t = e.target.closest("[data-days]");
      if (t) {
        days = t.getAttribute("data-days");
        store("relay:vverify:days", days);
        s.actions.querySelectorAll("[data-days]").forEach(function (b) {
          var on = b.getAttribute("data-days") === days;
          if (on) b.setAttribute("data-active", ""); else b.removeAttribute("data-active");
          b.setAttribute("aria-selected", on ? "true" : "false");
        });
        load();
      }
      if (e.target.closest("[data-upload]")) openUpload();
    });
    var openRow = null;
    s.content.addEventListener("click", function (e) {
      var tr = e.target.closest("tr[data-row]");
      if (!tr) return;
      var i = tr.getAttribute("data-row");
      openRow = openRow === i ? null : i;
      s.content.querySelectorAll("tr[data-detail]").forEach(function (d) { d.hidden = d.getAttribute("data-detail") !== openRow; });
      s.content.querySelectorAll("tr[data-row] [data-chevron]").forEach(function (c) {
        c.style.transform = c.closest("tr").getAttribute("data-row") === openRow ? "rotate(90deg)" : "";
      });
    });
    function load() {
      apiJSON("/vverify/api/stats?days=" + encodeURIComponent(days), { cache: "no-store" })
        .then(function (d) { if (cur.root === root) { s.content.innerHTML = verifyBody(d); bindChart(s.content, d); } })
        .catch(function (e) { s.content.innerHTML = loading("验货数据暂不可用（" + esc(e.message) + "）"); });
    }
    load();
  }

  function rateTone(v) { return v == null ? "" : v >= 99 ? "text-success" : v >= 90 ? "text-warning" : "text-destructive"; }

  function verifyBody(d) {
    var c = d.counts || {};
    var rangeText = { "1": "近 24 小时", "7": "近 7 天", "30": "近 30 天" }[String(d.days)] || "";
    var hero = '<div class="' + C.card + '"><div class="grid xl:grid-cols-[minmax(0,1fr)_19rem]">' +
      '<div class="flex min-w-0 flex-col gap-2 p-3 sm:p-5">' +
      '<div class="flex flex-wrap items-end justify-between gap-2"><div class="flex flex-col gap-1">' +
      '<div class="text-muted-foreground text-xs sm:text-sm">' + esc(rangeText) + " · 真实模型率</div>" +
      '<div class="font-mono text-3xl font-semibold tracking-tight tabular-nums sm:text-4xl ' + rateTone(d.rate) + '">' + pct(d.rate) + "</div></div>" +
      '<div class="text-muted-foreground text-xs sm:text-sm tabular-nums">已核验 ' + esc(d.judged || 0) + " 条</div></div>" +
      '<div class="relative" data-chart>' + chartSvg(d) + '<div data-tip hidden class="bg-popover text-popover-foreground pointer-events-none absolute z-10 rounded-lg border px-2.5 py-1.5 text-xs shadow-md"></div></div>' +
      "</div>" +
      '<div class="grid grid-cols-2 content-start gap-1.5 border-t p-3 sm:gap-3 sm:p-5 xl:border-t-0 xl:border-l">' +
      tile("真实", String(c.pass || 0), "", "shield", "bg-success/10 text-success") +
      tile("可疑", String(c.suspect || 0), "", "alert", "bg-warning/10 text-warning") +
      tile("虚假", String(c.fake || 0), "", "x", "bg-destructive/10 text-destructive") +
      tile("未能验证", String(c.error || 0), "不计入真实率", "help", "bg-muted text-muted-foreground") +
      "</div></div></div>";

    var models = (d.models || []).map(function (m) {
      var w = m.rate == null ? 0 : Math.max(2, m.rate);
      return '<tr class="' + C.tr + '"><td class="' + C.td + '">' + esc(m.claim) + "</td>" +
        '<td class="' + C.td + ' text-right">' + esc(m.judged) + "</td>" +
        '<td class="' + C.td + ' w-[40%] min-w-48"><div class="flex items-center gap-2"><div class="bg-muted h-1.5 flex-1 overflow-hidden rounded-full"><div class="h-full rounded-full bg-current ' + (rateTone(m.rate) || "text-muted-foreground") + '" style="width:' + w + '%"></div></div>' +
        '<span class="w-14 text-right font-mono ' + rateTone(m.rate) + '">' + pct(m.rate) + "</span></div></td>" +
        '<td class="' + C.td + ' text-right text-success">' + esc(m.pass) + "</td>" +
        '<td class="' + C.td + ' text-right text-warning">' + esc(m.suspect) + "</td>" +
        '<td class="' + C.td + ' text-right text-destructive">' + esc(m.fake) + "</td>" +
        '<td class="' + C.td + ' text-right text-muted-foreground">' + esc(m.error) + "</td></tr>";
    }).join("");
    var byModel = '<div class="' + C.card + '">' + cardHead("按型号", "") +
      table([{ t: "型号" }, { t: "已核验", r: 1 }, { t: "真实率" }, { t: "真实", r: 1 }, { t: "可疑", r: 1 }, { t: "虚假", r: 1 }, { t: "未能验证", r: 1 }], models, "暂无数据") + "</div>";

    var rows = (d.latest || []).map(function (x, i) {
      return '<tr class="' + C.tr + ' cursor-pointer" data-row="' + i + '">' +
        '<td class="' + C.td + ' text-muted-foreground"><span class="inline-flex items-center gap-1.5"><span data-chevron class="inline-flex transition-transform [&>svg]:size-3.5">' + svg("chevron") + "</span>" + esc(fmtTime(x.t_done || x.t)) + "</span></td>" +
        '<td class="' + C.td + '">' + esc(x.model) + "</td>" +
        '<td class="' + C.td + '">' + esc(x.claim) + "</td>" +
        '<td class="' + C.td + '">' + statusTag(x.level) + "</td>" +
        '<td class="' + C.td + ' max-w-md truncate font-normal text-muted-foreground" title="' + esc(x.reason) + '">' + esc(x.reason) + "</td></tr>" +
        '<tr data-detail="' + i + '" hidden class="border-b bg-muted/30"><td colspan="5" class="px-4 py-3 sm:px-5">' + evidence(x.details) + "</td></tr>";
    }).join("");
    var list = '<div class="' + C.card + '">' + cardHead("核验记录", "") +
      table([{ t: "完成时间" }, { t: "站内模型" }, { t: "核验型号" }, { t: "结果" }, { t: "依据" }], rows, "这段时间没有 Seedance 2.x 出片") + "</div>";
    return hero + byModel + list;
  }

  function kv(k, v) {
    return '<div class="flex gap-3"><span class="text-muted-foreground w-20 shrink-0">' + esc(k) + '</span><span class="min-w-0 break-all">' + (v == null || v === "" ? "—" : esc(v)) + "</span></div>";
  }
  function evidence(d) {
    if (!d) return '<div class="text-muted-foreground text-xs">无详细证据</div>';
    var c2 = d.c2pa || {};
    var fp = (d.fingerprint && d.fingerprint.features) || {};
    var v = d.video || {};
    var ranked = (d.fingerprint && d.fingerprint.ranked) || [];
    var near = ranked.length ? ranked.slice(0, 3).map(function (r) { return r.model + " " + Math.round((r.score || 0) * (r.score <= 1 ? 100 : 1)) + "%"; }).join(" · ") :
      (d.identified || []).map(function (x) { return x[0] + " " + Math.round((x[1] || 0) * (x[1] <= 1 ? 100 : 1)) + "%"; }).join(" · ");
    var fails = (d.checks || []).filter(function (x) { return x.result === "fail"; });
    return '<div class="grid gap-4 text-xs md:grid-cols-2">' +
      '<div class="flex flex-col gap-1.5"><div class="font-medium text-sm">官方签名（C2PA）</div>' +
      kv("状态", { official: "官方签名有效", absent: "无签名", forged: "伪造签名", tampered: "内容被改动", untrusted: "非官方签发", unknown: "无法读取" }[c2.verdict] || c2.verdict) + kv("签名型号", c2.model_name) + kv("签名方", c2.signer) + kv("签名时间", c2.time) + kv("log_id", c2.log_id) + "</div>" +
      '<div class="flex flex-col gap-1.5"><div class="font-medium text-sm">模型指纹</div>' +
      kv("最接近", near) + kv("分辨率", fp.dims || v.dims) + kv("编码", fp.codec ? (fp.codec + " " + (fp.profile || "") + (fp.pix_fmt ? " · " + fp.pix_fmt : "")) : v.codec) +
      kv("帧", (fp.fps || v.fps ? (fp.fps || v.fps) + " fps" : "") + (fp.frames || v.frames ? " · " + (fp.frames || v.frames) + " 帧" : "")) + kv("音轨", fp.audio) + kv("编码器", fp.encoder_tag) + "</div>" +
      (fails.length ? '<div class="flex flex-col gap-1 md:col-span-2"><div class="font-medium text-sm">未通过</div>' +
        fails.map(function (f) { var t = String(f.detail || ""); return '<div class="text-destructive break-all" title="' + esc(t) + '">' + esc(f.layer) + " · " + esc(t.length > 140 ? t.slice(0, 140) + "…" : t) + "</div>"; }).join("") + "</div>" : "") +
      "</div>";
  }

  // 真实率折线：每个桶一个点，没有出片的桶留空不连线；浅色柱是该桶核验量
  function chartSvg(d) {
    var pts = d.series || [];
    var W = 720, H = 220, L = 40, R = 12, T = 12, B = 26;
    var iw = W - L - R, ih = H - T - B, n = Math.max(pts.length, 1);
    var step = iw / n;
    var maxJ = Math.max(1, Math.max.apply(null, pts.map(function (p) { return p.judged || 0; })));
    var x = function (i) { return L + step * i + step / 2; };
    var y = function (v) { return T + ih - (v / 100) * ih; };
    var g = '<svg viewBox="0 0 ' + W + " " + H + '" class="h-56 w-full sm:h-64" preserveAspectRatio="none" role="img" aria-label="真实模型率走势">';
    g += '<defs><linearGradient id="relay-rate-fill" x1="0" x2="0" y1="0" y2="1"><stop offset="0%" stop-color="currentColor" stop-opacity="0.22"/><stop offset="100%" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs>';
    [0, 25, 50, 75, 100].forEach(function (v) {
      g += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + y(v) + '" y2="' + y(v) + '" stroke="var(--border)" stroke-dasharray="' + (v === 0 ? "0" : "3 3") + '" vector-effect="non-scaling-stroke"/>';
      g += '<text x="' + (L - 6) + '" y="' + (y(v) + 3.5) + '" text-anchor="end" font-size="10" fill="var(--muted-foreground)">' + v + "%</text>";
    });
    pts.forEach(function (p, i) {
      if (!p.judged) return;
      var bh = (p.judged / maxJ) * ih * 0.35;
      g += '<rect x="' + (x(i) - Math.min(step * 0.3, 10)) + '" y="' + (T + ih - bh) + '" width="' + Math.min(step * 0.6, 20) + '" height="' + bh + '" rx="2" fill="var(--muted-foreground)" opacity="0.14"/>';
    });
    var every = Math.ceil(n / 8);
    pts.forEach(function (p, i) {
      if (i % every && i !== n - 1) return;
      var lab = esc(p.label || "");
      g += '<text x="' + x(i) + '" y="' + (H - 8) + '" text-anchor="middle" font-size="10" fill="var(--muted-foreground)">' + lab + "</text>";
    });
    var segs = [], seg = [];
    pts.forEach(function (p, i) { if (p.rate == null) { if (seg.length) segs.push(seg); seg = []; } else seg.push([x(i), y(p.rate)]); });
    if (seg.length) segs.push(seg);
    g += '<g class="text-chart-1">';
    segs.forEach(function (s) {
      var line = s.map(function (q, k) { return (k ? "L" : "M") + q[0].toFixed(1) + " " + q[1].toFixed(1); }).join(" ");
      if (s.length > 1) g += '<path d="' + line + " L" + s[s.length - 1][0].toFixed(1) + " " + y(0) + " L" + s[0][0].toFixed(1) + " " + y(0) + ' Z" fill="url(#relay-rate-fill)"/>';
      g += '<path d="' + line + '" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>';
    });
    pts.forEach(function (p, i) {
      if (p.rate == null) return;
      g += '<circle cx="' + x(i) + '" cy="' + y(p.rate) + '" r="3" fill="var(--background)" stroke="currentColor" stroke-width="2" vector-effect="non-scaling-stroke"/>';
    });
    g += "</g>";
    if (!pts.some(function (p) { return p.judged; })) g += '<text x="' + (L + iw / 2) + '" y="' + (T + ih / 2) + '" text-anchor="middle" font-size="12" fill="var(--muted-foreground)">这段时间没有 Seedance 2.x 出片</text>';
    g += '<line data-cursor x1="0" x2="0" y1="' + T + '" y2="' + (T + ih) + '" stroke="var(--muted-foreground)" stroke-opacity="0.35" vector-effect="non-scaling-stroke" visibility="hidden"/>';
    return g + "</svg>";
  }
  function bindChart(scope, d) {
    var box = scope.querySelector("[data-chart]");
    if (!box) return;
    var svgEl = box.querySelector("svg"), tip = box.querySelector("[data-tip]"), cursor = box.querySelector("[data-cursor]");
    var pts = d.series || [];
    var W = 720, L = 40, R = 12, n = Math.max(pts.length, 1), step = (W - L - R) / n;
    box.addEventListener("mousemove", function (e) {
      var r = svgEl.getBoundingClientRect();
      var vx = (e.clientX - r.left) / r.width * W;
      var i = Math.floor((vx - L) / step);
      if (i < 0 || i >= pts.length) { tip.hidden = true; cursor.setAttribute("visibility", "hidden"); return; }
      var p = pts[i], when = p.full || p.label || "";
      tip.innerHTML = '<div class="font-medium">' + esc(when) + "</div>" +
        (p.judged ? '<div class="font-mono ' + rateTone(p.rate) + '">真实率 ' + pct(p.rate) + "</div>" +
          '<div class="text-muted-foreground">核验 ' + esc(p.judged) + " · 真实 " + esc(p.pass) + " · 可疑 " + esc(p.suspect) + " · 虚假 " + esc(p.fake) + "</div>"
          : '<div class="text-muted-foreground">无出片</div>');
      tip.hidden = false;
      var cx = L + step * i + step / 2;
      cursor.setAttribute("x1", cx); cursor.setAttribute("x2", cx); cursor.setAttribute("visibility", "visible");
      var px = (cx / W) * r.width;
      tip.style.left = Math.min(Math.max(px - tip.offsetWidth / 2, 0), r.width - tip.offsetWidth) + "px";
      tip.style.top = "0px";
    });
    box.addEventListener("mouseleave", function () { tip.hidden = true; cursor.setAttribute("visibility", "hidden"); });
  }

  function openUpload() {
    var claims = ["seedance-2.5", "seedance-2.0", "seedance-2.0-fast", "seedance-2.0-mini"];
    var w = dialog("上传核验",
      '<label class="flex flex-col gap-1.5"><span class="' + C.label + '">视频文件</span><input type="file" accept="video/mp4,video/quicktime" class="' + C.input + ' py-1 file:border-0 file:bg-transparent file:text-sm file:font-medium" data-file></label>' +
      '<label class="flex flex-col gap-1.5"><span class="' + C.label + '">宣称型号</span><select class="' + C.select + ' w-full" data-claim><option value="">不指定</option>' +
      claims.map(function (c) { return "<option>" + c + "</option>"; }).join("") + "</select></label><div data-result></div>",
      btn("outline", "md", "关闭", " data-close") + btn("primary", "md", svg("upload") + "开始核验", " data-go"));
    var go = w.querySelector("[data-go]"), out = w.querySelector("[data-result]");
    go.addEventListener("click", function () {
      var f = w.querySelector("[data-file]").files[0];
      if (!f) { out.innerHTML = notice("请选择视频文件", "error"); return; }
      go.disabled = true;
      out.innerHTML = notice("核验中…");
      api("/vverify/api/upload", { method: "POST", headers: { "X-Claim": JSON.stringify({ model: w.querySelector("[data-claim]").value }) }, body: f })
        .then(function (r) { return r.json(); }).then(function (j) {
          if (!j.job_id) throw new Error(j.error || "上传失败");
          var timer = setInterval(function () {
            api("/vverify/api/jobs/" + encodeURIComponent(j.job_id), { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (s) {
              if (s.status === "running") return;
              clearInterval(timer); go.disabled = false;
              if (s.status !== "done" || !s.result) { out.innerHTML = notice(esc(s.error || "核验失败"), "error"); return; }
              var lv = { pass: "pass", suspect: "suspect", fake: "fake" }[s.result.level] || "error";
              out.innerHTML = '<div class="flex flex-col gap-2 rounded-lg border p-3"><div class="flex items-center justify-between gap-2">' + statusTag(lv) +
                '<span class="text-muted-foreground text-xs">' + esc(f.name) + "</span></div><div class=\"text-sm\">" + esc(s.result.reason) + "</div>" + evidence(s.result.details) + "</div>";
            }).catch(function () { /* 下一轮再试 */ });
          }, 2500);
        }).catch(function (e) { go.disabled = false; out.innerHTML = notice(esc(e.message), "error"); });
    });
  }

  // ================================================================ 文档
  function loadDocs() {
    if (window.__relayDocs) return Promise.resolve(window.__relayDocs);
    return new Promise(function (res, rej) {
      var sc = document.createElement("script");
      sc.src = "/relay-docs.js";
      sc.onload = function () { window.__relayDocs ? res(window.__relayDocs) : rej(new Error("文档加载失败")); };
      sc.onerror = function () { rej(new Error("文档加载失败")); };
      document.head.appendChild(sc);
    });
  }
  function inline(t, vars) {
    return esc(t).replace(/\{\{(\w+)\}\}/g, function (m, k) { return vars[k] != null ? vars[k] : m; })
      .replace(/`([^`]+)`/g, '<code class="bg-muted rounded px-1 py-0.5 font-mono text-[0.8rem]">$1</code>');
  }
  function docBlock(b, vars) {
    if (b.h) return '<h3 class="text-sm font-semibold sm:text-base">' + inline(b.h, vars) + "</h3>";
    if (b.p) return '<p class="text-sm leading-relaxed">' + inline(b.p, vars) + "</p>";
    if (b.note) return '<div class="bg-muted/40 rounded-lg border px-3 py-2 text-sm leading-relaxed">' + inline(b.note, vars) + "</div>";
    if (b.ul || b.ol) {
      var tag = b.ul ? "ul" : "ol";
      return "<" + tag + ' class="flex flex-col gap-1.5 pl-5 text-sm leading-relaxed ' + (b.ul ? "list-disc" : "list-decimal") + '">' +
        (b.ul || b.ol).map(function (x) { return "<li>" + inline(x, vars) + "</li>"; }).join("") + "</" + tag + ">";
    }
    if (b.code) {
      var raw = String(b.code).replace(/\{\{(\w+)\}\}/g, function (m, k) { return vars[k + "_RAW"] != null ? vars[k + "_RAW"] : m; });
      return '<div class="relative"><pre class="bg-muted overflow-x-auto rounded-lg p-3 pr-10 font-mono text-xs leading-relaxed whitespace-pre" data-code>' + esc(raw) + "</pre>" +
        '<button type="button" class="' + C.btnBase + " " + C.btnSm + " " + C.ghost + ' absolute top-1.5 right-1.5 size-7 px-0" data-copy aria-label="复制">' + svg("copy") + "</button></div>";
    }
    if (b.table) {
      return '<div class="overflow-x-auto rounded-lg border"><table class="' + C.table + '"><thead class="' + C.thead + '"><tr class="border-b">' +
        b.table.head.map(function (h) { return '<th class="' + C.th + '">' + inline(h, vars) + "</th>"; }).join("") + '</tr></thead><tbody class="' + C.tbody + '">' +
        b.table.rows.map(function (r) {
          return '<tr class="border-b">' + r.map(function (c, i) {
            return '<td class="p-2 align-top text-sm leading-relaxed whitespace-normal' + (i === 0 ? " font-medium whitespace-nowrap" : " font-normal") + '">' + inline(c, vars) + "</td>";
          }).join("") + "</tr>";
        }).join("") + "</tbody></table></div>";
    }
    return "";
  }
  function renderDocs(root) {
    var s = shell(root, "文档", "", loading());
    Promise.all([loadDocs(), me().catch(function () { return {}; }),
      apiJSON("/api/user/models").then(function (j) { return j.data || []; }).catch(function () { return []; }),
      // 示例里的模型要是对话模型（不能拿图片 / 视频模型去调 chat/completions）
      fetch("/catalog.json", { credentials: "omit" }).then(function (r) { return r.ok ? r.json() : {}; }).catch(function () { return {}; })])
      .then(function (r) {
        if (cur.root !== root) return;
        var docs = r[0], u = r[1], models = r[2];
        var chat = ((r[3] && r[3].models) || []).filter(function (m) { return m.kind === "openai" && m.category === "text"; }).map(function (m) { return m.name; });
        var sample = ["deepseek-v4-flash"].concat(chat).filter(function (m) { return models.indexOf(m) >= 0; })[0] ||
          models.filter(function (m) { return m.indexOf("/") < 0; })[0] || "deepseek-v4-flash";
        var isRoot = Number(u.role) >= 100;
        var sections = isRoot ? docs.admin.concat([{ id: "user", title: "用户手册", user: true }]) : docs.user;
        var vars = {
          BASE: esc(location.origin), BASE_RAW: location.origin,
          MODEL: esc(sample), MODEL_RAW: sample,
          MODELS: models.length ? models.filter(function (m) { return m.indexOf("/") < 0; }).slice(0, 24).map(function (m) { return '<code class="bg-muted rounded px-1 py-0.5 font-mono text-[0.8rem]">' + esc(m) + "</code>"; }).join(" ") +
            (models.length > 24 ? " 等共 " + esc(models.length) + " 个（含指定线路），完整列表与价格见「首页」" : "") : "见「首页」模型广场"
        };
        var active = sections[0].id;
        s.actions.innerHTML = tabs(sections.map(function (x) { return { v: x.id, t: esc(x.title) }; }), active, "data-doc");
        function draw() {
          var sec = sections.filter(function (x) { return x.id === active; })[0];
          var list = sec.user ? docs.user : [sec];
          s.content.innerHTML = list.map(function (x) {
            return '<div class="' + C.card + '">' + cardHead(x.title, "") + '<div class="flex flex-col gap-3 p-4 sm:p-5">' +
              x.blocks.map(function (b) { return docBlock(b, vars); }).join("") + "</div></div>";
          }).join("");
          var body = s.content.parentElement; if (body) body.scrollTop = 0;
        }
        s.actions.onclick = function (e) {
          var t = e.target.closest("[data-doc]");
          if (!t) return;
          active = t.getAttribute("data-doc");
          s.actions.querySelectorAll("[data-doc]").forEach(function (b) {
            if (b === t) b.setAttribute("data-active", ""); else b.removeAttribute("data-active");
            b.setAttribute("aria-selected", b === t ? "true" : "false");
          });
          draw();
        };
        s.content.onclick = function (e) {
          var b = e.target.closest("[data-copy]");
          if (!b) return;
          var text = b.parentElement.querySelector("[data-code]").textContent;
          (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(function () { toast("已复制"); }, function () { toast("复制失败，请手动选择", "error"); });
        };
        draw();
      }).catch(function (e) { s.content.innerHTML = loading(esc(e.message)); });
  }

  // ================================================================ 开发票
  var INV = "/invoice/console/api";
  var INV_STATUS = { issued: { t: "待开具", cls: "text-warning" }, billed: { t: "已开具", cls: "text-success" }, void: { t: "已作废", cls: "text-muted-foreground" } };
  function invTag(st) {
    var s = INV_STATUS[st] || { t: st, cls: "text-muted-foreground" };
    return '<span class="' + C.status + " " + s.cls + '"><span class="size-1.5 rounded-full bg-current"></span>' + esc(s.t) + "</span>";
  }

  function renderInvoice(root) {
    var s = shell(root, "开发票",
      btn("outline", "sm", svg("user") + "开票信息", " data-profile") + btn("primary", "sm", svg("receipt") + '申请开票<span data-selcount></span>', " data-apply disabled"),
      loading());
    invoiceMine(s);
  }

  function renderInvoiceAdmin(root) {
    var s = shell(root, "发票管理", "", loading());
    me().then(function (u) {
      if (cur.root !== root) return;
      if (Number(u.role) < 100) { s.content.innerHTML = loading("仅超级管理员可处理发票"); return; }
      invoiceAdmin(s);
    }).catch(function (e) { s.content.innerHTML = loading(esc(e.message)); });
  }

  function invoiceMine(s) {
    s.content.innerHTML = loading();
    var ctx = null, picked = {};
    var applyBtn = function () { return s.actions.querySelector("[data-apply]"); };
    function refreshPick() {
      var ids = Object.keys(picked), sum = 0;
      (ctx.orders || []).forEach(function (o) { if (picked[o.order_id]) sum += o.amount_cents; });
      var b = applyBtn();
      if (b) { b.disabled = !ids.length; b.querySelector("[data-selcount]").textContent = ids.length ? "（" + ids.length + " 笔 " + yuan(sum) + "）" : ""; }
      s.content.querySelectorAll("[data-pick]").forEach(function (cb) {
        var on = cb.getAttribute("data-pick") === "*" ? ids.length && ids.length === (ctx.orders || []).length : !!picked[cb.getAttribute("data-pick")];
        if (on) cb.setAttribute("data-checked", ""); else cb.removeAttribute("data-checked");
        cb.setAttribute("aria-checked", on ? "true" : "false");
        cb.innerHTML = on ? svg("check", "size-3") : "";
      });
    }
    function load(after) {
      apiJSON(INV + "/context").then(function (j) {
        ctx = j;
        var keep = {};   // 刷新后保留仍可开票的勾选（比如先去填了开票信息再回来申请）
        (j.orders || []).forEach(function (o) { if (picked[o.order_id]) keep[o.order_id] = 1; });
        picked = keep;
        var st = j.stats || {};
        var head = '<div class="' + C.card + '"><div class="grid grid-cols-3 gap-1.5 p-3 sm:gap-3 sm:p-5">' +
          tile("可开票金额", yuan(st.available_cents), (j.orders || []).length + " 笔订单", "wallet", "bg-chart-1/10 text-chart-1") +
          tile("待开具", yuan(st.pending_cents), "", "clock", "bg-warning/10 text-warning") +
          tile("已开具", yuan(st.billed_cents), "", "receipt", "bg-success/10 text-success") + "</div></div>";
        var cb = function (id) { return '<span role="checkbox" tabindex="0" aria-checked="false" class="' + C.checkbox + '" data-pick="' + esc(id) + '"></span>'; };
        var orders = (j.orders || []).map(function (o) {
          return '<tr class="' + C.tr + ' cursor-pointer" data-order="' + esc(o.order_id) + '"><td class="' + C.td + ' w-10">' + cb(o.order_id) + "</td>" +
            '<td class="' + C.td + ' font-mono">' + esc(o.order_id) + "</td>" +
            '<td class="' + C.td + ' text-muted-foreground">' + esc({ alipay: "支付宝", wxpay: "微信", abc: "农行扫码付" }[o.payment_method] || o.payment_method || "—") + "</td>" +
            '<td class="' + C.td + ' text-muted-foreground">' + esc(fmtTime(o.complete_time)) + "</td>" +
            '<td class="' + C.td + ' text-right font-mono">' + yuan(o.amount_cents) + "</td></tr>";
        }).join("");
        var ordersCard = '<div class="' + C.card + '">' + cardHead("可开票订单", "") +
          table([{ t: (j.orders || []).length ? cb("*") : "" }, { t: "订单号" }, { t: "支付方式" }, { t: "到账时间" }, { t: "金额", r: 1 }], orders, "暂无可开票订单") + "</div>";
        var inv = (j.invoices || []).map(function (x) {
          return '<tr class="' + C.tr + '"><td class="' + C.td + ' text-muted-foreground">' + esc(fmtTime(x.created_at)) + "</td>" +
            '<td class="' + C.td + ' font-mono">' + esc(x.invoice_no) + "</td>" +
            '<td class="' + C.td + ' max-w-60 truncate">' + esc(x.buyer_name) + "</td>" +
            '<td class="' + C.td + ' text-right">' + esc(x.order_count || 1) + "</td>" +
            '<td class="' + C.td + ' text-right font-mono">' + yuan(x.amount_cents) + "</td>" +
            '<td class="' + C.td + '">' + invTag(x.status) + "</td>" +
            '<td class="' + C.td + ' text-right"><a class="' + C.btnBase + " " + C.btnSm + " " + C.ghost + '" href="' + esc(x.view_url) + '" target="_blank" rel="noopener">查看</a></td></tr>';
        }).join("");
        var invCard = '<div class="' + C.card + '">' + cardHead("开票记录", "") +
          table([{ t: "申请时间" }, { t: "发票号" }, { t: "抬头" }, { t: "订单数", r: 1 }, { t: "金额", r: 1 }, { t: "状态" }, { t: "", r: 1 }], inv, "还没有开票记录") + "</div>";
        s.content.innerHTML = head + ordersCard + invCard;
        refreshPick();
        if (typeof after === "function") after();
      }).catch(function (e) { s.content.innerHTML = loading(esc(e.message)); });
    }
    s.content.onclick = function (e) {
      if (!ctx) return;
      var row = e.target.closest("[data-order]"), all = e.target.closest('[data-pick="*"]');
      if (all) {
        var full = Object.keys(picked).length === (ctx.orders || []).length;
        picked = {};
        if (!full) ctx.orders.forEach(function (o) { picked[o.order_id] = 1; });
        refreshPick(); return;
      }
      if (row) { var id = row.getAttribute("data-order"); if (picked[id]) delete picked[id]; else picked[id] = 1; refreshPick(); }
    };
    s.content.onkeydown = function (e) { if ((e.key === " " || e.key === "Enter") && e.target.matches("[data-pick]")) { e.preventDefault(); e.target.click(); } };
    s.actions.onclick = function (e) {
      if (e.target.closest("[data-profile]")) openProfile(ctx && ctx.profile, load);
      if (e.target.closest("[data-apply]") && ctx) {
        var p = ctx.profile || {};
        if (!p.buyer_name || !p.buyer_taxno || !p.buyer_email) {
          openProfile(p, function () { load(function () { var b = applyBtn(); if (b && !b.disabled) b.click(); }); }, true);
          return;
        }
        var ids = Object.keys(picked), sum = 0;
        ctx.orders.forEach(function (o) { if (picked[o.order_id]) sum += o.amount_cents; });
        var w = dialog("确认开票",
          '<div class="flex flex-col gap-1.5 rounded-lg border p-3 text-sm">' + kv("抬头", p.buyer_name) + kv("税号", p.buyer_taxno) + kv("收票邮箱", p.buyer_email) +
          (p.buyer_bank ? kv("开户行", p.buyer_bank) : "") + kv("订单", ids.length + " 笔") + '<div class="flex gap-3"><span class="text-muted-foreground w-20 shrink-0">金额</span><span class="font-mono font-semibold">' + yuan(sum) + "</span></div></div><div data-err></div>",
          btn("outline", "md", "取消", " data-close") + btn("primary", "md", "提交申请", " data-ok"));
        w.querySelector("[data-ok]").addEventListener("click", function (ev) {
          ev.currentTarget.disabled = true;
          apiJSON(INV + "/apply", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ order_ids: ids }) })
            .then(function () { closeDialog(); toast("已提交开票申请"); load(); })
            .catch(function (er) { w.querySelector("[data-ok]").disabled = false; w.querySelector("[data-err]").innerHTML = notice(esc(er.message), "error"); });
        });
      }
    };
    load();
  }

  function openProfile(p, done, needed) {
    p = p || {};
    var w = dialog("开票信息",
      (needed ? notice("申请前请先填写开票信息") : "") +
      field("抬头（购买方名称）", "buyer_name", p.buyer_name, { required: 1, max: 100 }) +
      field("纳税人识别号", "buyer_taxno", p.buyer_taxno, { required: 1, max: 40 }) +
      field("收票邮箱", "buyer_email", p.buyer_email, { required: 1, max: 120, type: "email" }) +
      field("开户行及账号", "buyer_bank", p.buyer_bank, { max: 200 }) +
      field("备注", "remark", p.remark, { max: 500, textarea: 1 }) + "<div data-err></div>",
      btn("outline", "md", "取消", " data-close") + btn("primary", "md", "保存", " data-ok"));
    w.querySelector("[data-ok]").addEventListener("click", function (ev) {
      var body = {};
      w.querySelectorAll("[name]").forEach(function (n) { body[n.name] = n.value.trim(); });
      ev.currentTarget.disabled = true;
      apiJSON(INV + "/profile", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
        .then(function () { closeDialog(); toast("开票信息已保存"); if (done) done(); })
        .catch(function (er) { w.querySelector("[data-ok]").disabled = false; w.querySelector("[data-err]").innerHTML = notice(esc(er.message), "error"); });
    });
  }

  var USERS = {};
  function invoiceAdmin(s) {
    var st = "issued", page = 1, q = "";
    var month = new Date().getFullYear() + "-" + pad(new Date().getMonth() + 1);
    s.content.innerHTML = '<div class="' + C.card + '"><div class="flex flex-wrap items-center gap-2 border-b px-4 py-3 sm:px-5" data-bar></div><div data-list>' + '<div class="' + C.empty + ' h-40">加载中…</div>' + "</div></div>";
    var bar = s.content.querySelector("[data-bar]"), listBox = s.content.querySelector("[data-list]");
    function drawBar(counts) {
      counts = counts || {};
      bar.innerHTML = tabs([
        { v: "issued", t: "待开具 <span class=\"tabular-nums\">" + (counts.issued || 0) + "</span>" },
        { v: "billed", t: "已开具 <span class=\"tabular-nums\">" + (counts.billed || 0) + "</span>" },
        { v: "void", t: "已作废 <span class=\"tabular-nums\">" + (counts.void || 0) + "</span>" },
        { v: "all", t: "全部 <span class=\"tabular-nums\">" + (counts.all || 0) + "</span>" }], st, "data-st") +
        '<div class="ml-auto flex w-full flex-wrap items-center gap-2 sm:w-auto">' +
        '<div class="relative min-w-0 flex-1 sm:w-56 sm:flex-none"><span class="text-muted-foreground pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 [&>svg]:size-3.5">' + svg("search") + '</span><input data-q class="' + C.input + ' pl-8" placeholder="搜索发票号、订单号、抬头" value="' + esc(q) + '"></div>' +
        '<input data-month type="month" aria-label="导出月份" class="' + C.input.replace("w-full ", "") + ' w-40" value="' + esc(month) + '">' +
        btn("outline", "md", svg("download") + "导出 CSV", " data-export") + "</div>";
    }
    function load() {
      apiJSON(INV + "/admin/context?" + new URLSearchParams({ status: st, page: String(page), per: "50", q: q }).toString()).then(function (j) {
        if (!bar.querySelector("[data-q]") || document.activeElement !== bar.querySelector("[data-q]")) drawBar(j.counts);
        else bar.querySelectorAll("[data-st]").forEach(function (b, i) {
          var k = ["issued", "billed", "void", "all"][i]; b.querySelector("span").textContent = (j.counts || {})[k] || 0;
        });
        var items = j.items || [];
        var rows = items.map(function (x) {
          var acts = '<a class="' + C.btnBase + " " + C.btnSm + " " + C.ghost + '" href="' + esc(x.view_url) + '" target="_blank" rel="noopener">查看</a>';
          if (x.status === "issued") acts += btn("ghost", "sm", "标记已开具", ' data-set="billed" data-no="' + esc(x.invoice_no) + '"');
          if (x.status !== "void") acts += btn("ghost", "sm", '<span class="text-destructive">作废</span>', ' data-set="void" data-no="' + esc(x.invoice_no) + '"');
          return '<tr class="' + C.tr + '"><td class="' + C.td + ' text-muted-foreground">' + esc(fmtTime(x.created_at)) + "</td>" +
            '<td class="' + C.td + ' font-mono">' + esc(x.invoice_no) + "</td>" +
            '<td class="' + C.td + '" data-uid="' + esc(x.user_id || 0) + '">' + (x.user_id ? "#" + esc(x.user_id) : "—") + "</td>" +
            '<td class="' + C.td + ' max-w-60 truncate" title="' + esc(x.buyer_name) + '">' + esc(x.buyer_name) + "</td>" +
            '<td class="' + C.td + ' font-mono text-muted-foreground">' + esc(x.buyer_taxno) + "</td>" +
            '<td class="' + C.td + ' text-muted-foreground">' + esc(x.buyer_email) + "</td>" +
            '<td class="' + C.td + ' text-right">' + esc(x.order_count || 1) + "</td>" +
            '<td class="' + C.td + ' text-right font-mono">' + yuan(x.amount_cents) + "</td>" +
            '<td class="' + C.td + '">' + invTag(x.status) + "</td>" +
            '<td class="' + C.td + ' text-right"><div class="inline-flex gap-1">' + acts + "</div></td></tr>";
        }).join("");
        var pages = Math.max(1, Math.ceil((j.total || 0) / (j.per || 50)));
        listBox.innerHTML = table([{ t: "申请时间" }, { t: "发票号" }, { t: "用户" }, { t: "抬头" }, { t: "税号" }, { t: "收票邮箱" }, { t: "订单数", r: 1 }, { t: "金额", r: 1 }, { t: "状态" }, { t: "操作", r: 1 }], rows, "没有发票") +
          (pages > 1 ? '<div class="flex items-center justify-end gap-2 border-t px-4 py-2.5 text-sm sm:px-5"><span class="text-muted-foreground tabular-nums">' + page + " / " + pages + "</span>" +
            btn("outline", "sm", "上一页", ' data-page="-1"' + (page <= 1 ? " disabled" : "")) + btn("outline", "sm", "下一页", ' data-page="1"' + (page >= pages ? " disabled" : "")) + "</div>" : "");
        fillUsers(listBox);
      }).catch(function (e) { listBox.innerHTML = '<div class="' + C.empty + ' h-40">' + esc(e.message) + "</div>"; });
    }
    function fillUsers(box) {
      var todo = [];
      box.querySelectorAll("[data-uid]").forEach(function (td) {
        var id = td.getAttribute("data-uid");
        if (id === "0") return;
        var show = function (u) { td.innerHTML = esc(u.display_name || u.username || ("#" + id)) + ' <span class="text-muted-foreground text-xs">#' + esc(id) + "</span>"; };
        if (USERS[id]) { USERS[id].then(show).catch(function () { }); return; }
        var job = {};
        USERS[id] = new Promise(function (res, rej) { job.run = function () {
          return apiJSON("/api/user/" + encodeURIComponent(id)).then(function (j) { res(j.data || {}); }, function (e) { delete USERS[id]; rej(e); });
        }; });
        USERS[id].then(show).catch(function () { });
        todo.push(job);
      });
      // 限并发：一页最多 50 个用户，别一口气打满宿主的限流
      var next = function () { var j = todo.shift(); if (j) j.run().then(next, next); };
      for (var k = 0; k < 3; k++) next();
    }
    var timer = null;
    s.content.oninput = function (e) {
      if (!e.target.matches("[data-q]")) return;
      clearTimeout(timer);
      timer = setTimeout(function () { q = e.target.value.trim(); page = 1; load(); }, 300);
    };
    s.content.onchange = function (e) { if (e.target.matches("[data-month]")) month = e.target.value; };
    s.content.onclick = function (e) {
      var t = e.target.closest("[data-st]");
      if (t) {
        st = t.getAttribute("data-st"); page = 1;
        bar.querySelectorAll("[data-st]").forEach(function (b) { if (b === t) b.setAttribute("data-active", ""); else b.removeAttribute("data-active"); });
        load(); return;
      }
      var pg = e.target.closest("[data-page]");
      if (pg) { page += Number(pg.getAttribute("data-page")); load(); return; }
      if (e.target.closest("[data-export]")) {
        if (!month) { toast("请选择月份", "error"); return; }
        api(INV + "/admin/export.csv?month=" + encodeURIComponent(month)).then(function (r) {
          if (!r.ok) return r.json().then(function (j) { throw new Error(j.error || "导出失败"); });
          return r.blob();
        }).then(function (b) {
          var a = document.createElement("a");
          a.href = URL.createObjectURL(b); a.download = "invoice-" + month + ".csv";
          document.body.appendChild(a); a.click(); a.remove();
          setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
        }).catch(function (er) { toast(er.message, "error"); });
        return;
      }
      var set = e.target.closest("[data-set]");
      if (set) {
        var no = set.getAttribute("data-no"), to = set.getAttribute("data-set");
        var doIt = function () {
          return apiJSON(INV + "/admin/status", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ invoice_no: no, status: to }) })
            .then(function () { closeDialog(); toast(to === "billed" ? "已标记为已开具" : "已作废"); load(); })
            .catch(function (er) { toast(er.message, "error"); });
        };
        if (to === "void") {
          var w = dialog("作废发票", '<div class="text-sm">作废后不可恢复：<span class="font-mono">' + esc(no) + "</span></div>",
            btn("outline", "md", "取消", " data-close") + btn("destructive", "md", "作废", " data-ok"));
          w.querySelector("[data-ok]").addEventListener("click", doIt);
        } else doIt();
      }
    };
    drawBar();
    load();
  }
  // ================================================================ 供应商管理（管理员）
  // 供应商 = 一组上游渠道（new-api 的渠道标签 tag）。这里按供应商聚合看渠道数、模型数、调用量、成功率、消耗，
  // 并能整组启用/停用、改名与优先级、逐条测试渠道、新增一个供应商（建渠道 + 拉模型列表）。数据全部来自 new-api 管理接口，
  // 调用统计来自 monitor 的只读聚合（/public/admin/channel-stats，服务端校验管理员身份）。
  var CH_TYPES = [
    { v: 1, t: "OpenAI 兼容" }, { v: 14, t: "Anthropic Claude" }, { v: 24, t: "Google Gemini" }, { v: 43, t: "DeepSeek" },
    { v: 45, t: "火山方舟（豆包）" }, { v: 17, t: "阿里云百炼" }, { v: 25, t: "Moonshot（Kimi）" }, { v: 26, t: "智谱 GLM" }
  ];
  var CH_TYPE_NAME = { 1: "OpenAI 兼容", 14: "Anthropic", 24: "Gemini", 43: "DeepSeek", 45: "火山方舟", 17: "阿里百炼", 25: "Moonshot", 26: "智谱", 61: "任务插件" };
  var SUP_LABEL = { tokease: "灵鲸" };   // 历史标签的中文名（新建的供应商直接用中文名做标签）
  function supName(tag) { return tag ? (SUP_LABEL[tag] ? SUP_LABEL[tag] + "（" + tag + "）" : tag) : "未分组"; }
  function chStatus(st) {
    return st === 1 ? '<span class="' + C.status + ' text-success"><span class="size-1.5 rounded-full bg-current"></span>启用</span>'
      : st === 3 ? '<span class="' + C.status + ' text-warning"><span class="size-1.5 rounded-full bg-current"></span>自动停用</span>'
        : '<span class="' + C.status + ' text-muted-foreground"><span class="size-1.5 rounded-full bg-current"></span>已停用</span>';
  }
  function renderSuppliers(root) {
    var days = store("relay:sup:days") || "1";
    if (!RANGES.some(function (r) { return r.v === days; })) days = "1";
    var st = { chans: [], stats: {}, price: 1, qpu: 500000, open: {}, q: "" };
    var s = shell(root, "供应商管理",
      tabs(RANGES, days, "data-days") + btn("outline", "sm", svg("refresh") + "刷新", " data-sup-reload") +
      btn("primary", "sm", svg("plus") + "新增供应商", " data-sup-add"), loading());
    function hdr() { return ME && ME.id ? { "New-Api-User": String(ME.id) } : {}; }
    function call(method, url, body) {
      var o = { method: method, headers: Object.assign({ "Content-Type": "application/json" }, hdr()), cache: "no-store" };
      if (body !== undefined) o.body = JSON.stringify(body);
      return apiJSON(url, o);
    }
    function yuanQ(q) { return "¥" + (q / st.qpu * st.price).toLocaleString("zh-CN", { maximumFractionDigits: q / st.qpu * st.price >= 100 ? 2 : 4 }); }
    function loadChannels() {
      var all = [];
      function page(p) {
        return call("GET", "/api/channel/?p=" + p + "&page_size=100").then(function (j) {
          var d = j.data || {}, items = d.items || [];
          all = all.concat(items);
          if (items.length && all.length < (d.total || 0) && p < 50) return page(p + 1);
          return all;
        });
      }
      return page(1);
    }
    function load() {
      s.content.innerHTML = loading();
      Promise.all([
        me().then(function () { return loadChannels(); }),
        api("/public/admin/channel-stats?days=" + days, { headers: hdr(), cache: "no-store" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
        nativeFetch("/api/status", { cache: "no-store" }).then(function (r) { return r.json(); }).catch(function () { return null; })
      ]).then(function (res) {
        if (cur.root !== root) return;
        st.chans = res[0] || [];
        st.stats = (res[1] && res[1].data && res[1].data.channels) || {};
        st.statsOk = !!(res[1] && res[1].success);
        var sd = res[2] && res[2].data;
        if (sd) { st.price = Number(sd.price || sd.usd_exchange_rate) || 1; st.qpu = Number(sd.quota_per_unit) || 500000; }
        draw();
      }).catch(function (e) {
        if (cur.root === root) s.content.innerHTML = loading("加载失败：" + esc(e.message) + "（需要管理员账号）");
      });
    }
    function groups() {
      var m = {};
      st.chans.forEach(function (c) {
        var k = c.tag || "";
        var g = m[k] || (m[k] = { tag: k, chans: [], on: 0, auto: 0, models: {}, types: {}, ok: 0, fail: 0, quota: 0, wsec: 0, last: 0, pmin: null, pmax: null, rt: 0, rtn: 0 });
        g.chans.push(c);
        if (c.status === 1) g.on++; else if (c.status === 3) g.auto++;
        String(c.models || "").split(",").forEach(function (x) { x = x.trim(); if (x) g.models[x.split("/")[0]] = 1; });
        g.types[c.type] = (g.types[c.type] || 0) + 1;
        var p = Number(c.priority || 0); g.pmin = g.pmin == null ? p : Math.min(g.pmin, p); g.pmax = g.pmax == null ? p : Math.max(g.pmax, p);
        if (c.status === 1 && c.response_time > 0) { g.rt += c.response_time; g.rtn++; }
        var x = st.stats[String(c.id)];
        if (x) { g.ok += x.ok; g.fail += x.fail; g.quota += x.quota; g.wsec += x.avg_seconds * x.ok; g.last = Math.max(g.last, x.last_at || 0); }
      });
      return Object.keys(m).map(function (k) { return m[k]; }).sort(function (a, b) { return (b.ok + b.fail) - (a.ok + a.fail) || b.chans.length - a.chans.length; });
    }
    function rateOf(ok, fail) { return ok + fail ? 100 * ok / (ok + fail) : null; }
    function draw() {
      var gs = groups(), tot = { ok: 0, fail: 0, quota: 0, on: 0, n: st.chans.length };
      gs.forEach(function (g) { tot.ok += g.ok; tot.fail += g.fail; tot.quota += g.quota; tot.on += g.on; });
      var rng = (RANGES.filter(function (r) { return r.v === days; })[0] || {}).t;
      var tiles = '<div class="grid grid-cols-2 gap-2 sm:grid-cols-4 sm:gap-3">' +
        tile("供应商", String(gs.length), "按渠道标签归组", "store", "bg-primary/10 text-primary") +
        tile("渠道（启用/全部）", tot.on + " / " + tot.n, tot.n - tot.on ? (tot.n - tot.on) + " 条停用或被自动禁用" : "全部启用", "shield", "bg-success/10 text-success") +
        tile("近 " + rng + "调用", (tot.ok + tot.fail).toLocaleString("zh-CN"), st.statsOk ? "成功率 " + pct(rateOf(tot.ok, tot.fail)) : "统计服务暂不可用", "clock", "bg-warning/10 text-warning") +
        tile("近 " + rng + "消耗", yuanQ(tot.quota), "按本站售价计", "wallet", "bg-primary/10 text-primary") + "</div>";
      var rows = gs.map(function (g, i) {
        var rate = rateOf(g.ok, g.fail), open = !!st.open[g.tag];
        var types = Object.keys(g.types).map(function (t) { return (CH_TYPE_NAME[t] || "类型 " + t) + (Object.keys(g.types).length > 1 ? " ×" + g.types[t] : ""); }).join("、");
        var allOff = g.on === 0;
        var ops = g.tag ? btn("ghost", "sm", allOff ? "全部启用" : "全部停用", ' data-sup-switch="' + i + '"') + btn("ghost", "sm", svg("settings") + "设置", ' data-sup-edit="' + i + '"') : "";
        var r = '<tr class="' + C.tr + '" data-sup-row="' + i + '"><td class="' + C.td + '"><button type="button" class="flex items-center gap-1.5 text-left" data-sup-toggle="' + i + '" aria-expanded="' + open + '" title="' + (open ? "收起渠道" : "展开渠道") + '">' +
          '<span class="text-muted-foreground transition-transform" style="' + (open ? "transform:rotate(90deg)" : "") + '">' + svg("chevron", "size-4") + '</span><span class="flex flex-col"><span class="font-semibold">' + esc(supName(g.tag)) + "</span>" +
          '<span class="text-muted-foreground max-w-[220px] truncate text-xs font-normal" title="' + esc(types) + '">' + esc(types) + "</span></span></button></td>" +
          '<td class="' + C.td + '">' + (g.on === g.chans.length ? '<span class="text-success">' + g.on + "</span>" : g.on) + " / " + g.chans.length + (g.auto ? ' <span class="text-warning text-xs">（' + g.auto + " 自动停用）</span>" : "") + "</td>" +
          '<td class="' + C.td + ' text-right">' + Object.keys(g.models).length + "</td>" +
          '<td class="' + C.td + ' text-right">' + (g.ok + g.fail).toLocaleString("zh-CN") + "</td>" +
          '<td class="' + C.td + ' text-right ' + rateTone(rate) + '">' + pct(rate) + "</td>" +
          '<td class="' + C.td + ' text-right">' + (g.ok ? (g.wsec / g.ok).toFixed(2) + " s" : "—") + "</td>" +
          '<td class="' + C.td + ' text-right">' + yuanQ(g.quota) + "</td>" +
          '<td class="' + C.td + ' text-right">' + (g.pmin === g.pmax ? g.pmin : g.pmin + " ~ " + g.pmax) + "</td>" +
          '<td class="' + C.td + ' text-right"><div class="flex justify-end gap-1">' + ops + "</div></td></tr>";
        if (open) r += '<tr data-sup-detail="' + i + '"><td colspan="9" class="bg-muted/30 p-2 sm:p-3"><div class="max-h-[560px] overflow-auto">' + chanTable(g) + "</div></td></tr>";
        return r;
      }).join("");
      s.content.innerHTML = tiles +
        '<div class="' + C.card + '">' + cardHead("供应商列表", "一个供应商 = 一组上游渠道（同一渠道标签）。自动路由按「优先级高 → 价格低」选渠道，失败自动切到下一条。" +
          (st.statsOk ? "" : ' <span class="text-warning">调用统计暂不可用，其他功能正常。</span>')) +
        table([{ t: "供应商" }, { t: "渠道 启用/全部" }, { t: "模型", r: 1 }, { t: "调用", r: 1 }, { t: "成功率", r: 1 }, { t: "平均耗时", r: 1 }, { t: "消耗", r: 1 }, { t: "优先级", r: 1 }, { t: "操作", r: 1 }],
          rows, "还没有任何渠道，点右上角「新增供应商」开始") + "</div>" +
        '<div class="' + C.card + '">' + cardHead("怎么用", "") + '<div class="text-muted-foreground flex flex-col gap-1.5 px-4 py-3 text-sm sm:px-5">' +
          "<p>· <b>新增供应商</b>：填上游的接口地址和密钥，一键拉取它支持的模型，建成一组渠道。新模型需在「系统设置 → 分组与模型定价设置」配好价格后才对客户开放。</p>" +
          "<p>· <b>主备切换</b>：给主供应商设更高的优先级；同优先级之间按价格从低到高、按权重分流。整组停用后流量自动转到其他供应商。</p>" +
          "<p>· <b>聚合平台整站导入</b>（如灵鲸这类 new-api 系平台，几十个模型、上百条线路、价格每天自动同步）由运维脚本 <code>ops/sync_upstream.py</code> 完成，导入后同样在这里统一管理。</p>" +
          "<p>· 单条渠道的密钥、模型映射等细项仍在左侧「渠道管理」里编辑。</p></div></div>";
    }
    function chanTable(g) {
      var list = g.chans.slice().sort(function (a, b) { return (b.priority || 0) - (a.priority || 0) || a.id - b.id; });
      var rows = list.map(function (c) {
        var x = st.stats[String(c.id)] || { ok: 0, fail: 0, quota: 0 };
        var models = String(c.models || "").split(",").filter(Boolean);
        return '<tr class="' + C.tr + '"><td class="' + C.td + '"><div class="max-w-[240px] truncate" title="' + esc(c.name) + '"><span class="text-muted-foreground mr-1.5 text-xs">#' + c.id + "</span>" + esc(c.name) + "</div></td>" +
          '<td class="' + C.td + '"><div class="text-muted-foreground max-w-[200px] truncate text-xs font-normal" title="' + esc(models.join(", ")) + '">' + esc(models.slice(0, 3).join(", ")) + (models.length > 3 ? " 等 " + models.length + " 个" : "") + "</div></td>" +
          '<td class="' + C.td + '">' + chStatus(c.status) + "</td>" +
          '<td class="' + C.td + ' text-right">' + (c.priority || 0) + "</td>" +
          '<td class="' + C.td + ' text-right" data-rt="' + c.id + '">' + (c.response_time ? (c.response_time / 1000).toFixed(2) + " s" : "—") + "</td>" +
          '<td class="' + C.td + ' text-right">' + (x.ok + x.fail) + "</td>" +
          '<td class="' + C.td + ' text-right ' + rateTone(rateOf(x.ok, x.fail)) + '">' + pct(rateOf(x.ok, x.fail)) + "</td>" +
          '<td class="' + C.td + ' text-right">' + yuanQ(x.quota) + "</td>" +
          '<td class="' + C.td + ' text-right"><div class="flex justify-end gap-1">' + btn("ghost", "sm", "测试", ' data-ch-test="' + c.id + '"') +
          btn("ghost", "sm", c.status === 1 ? "停用" : "启用", ' data-ch-switch="' + c.id + '"') + "</div></td></tr>";
      }).join("");
      return '<div class="bg-card rounded-xl border">' + table([{ t: "渠道" }, { t: "模型" }, { t: "状态" }, { t: "优先级", r: 1 }, { t: "测速", r: 1 }, { t: "调用", r: 1 }, { t: "成功率", r: 1 }, { t: "消耗", r: 1 }, { t: "操作", r: 1 }], rows, "无渠道") + "</div>";
    }
    function busy(b, on) { if (b) { b.disabled = on; b.style.opacity = on ? ".6" : ""; } }
    s.actions.addEventListener("click", function (e) {
      var t = e.target.closest("[data-days]");
      if (t) {
        days = t.getAttribute("data-days"); store("relay:sup:days", days);
        s.actions.querySelectorAll("[data-days]").forEach(function (b) {
          var on = b.getAttribute("data-days") === days;
          if (on) b.setAttribute("data-active", ""); else b.removeAttribute("data-active");
          b.setAttribute("aria-selected", on ? "true" : "false");
        });
        load(); return;
      }
      if (e.target.closest("[data-sup-reload]")) { load(); return; }
      if (e.target.closest("[data-sup-add]")) openAdd();
    });
    s.content.addEventListener("click", function (e) {
      var gs = groups(), b;
      if ((b = e.target.closest("[data-sup-toggle]"))) { var g0 = gs[+b.getAttribute("data-sup-toggle")]; st.open[g0.tag] = !st.open[g0.tag]; draw(); return; }
      if ((b = e.target.closest("[data-sup-switch]"))) {
        var g = gs[+b.getAttribute("data-sup-switch")], enable = g.on === 0;
        if (!enable && !confirm("停用「" + supName(g.tag) + "」的全部 " + g.chans.length + " 条渠道？停用后它的流量会转到其他供应商；没有其他供应商的模型将暂时不可用。")) return;
        busy(b, true);
        call("POST", "/api/channel/tag/" + (enable ? "enabled" : "disabled"), { tag: g.tag })
          .then(function () { toast(enable ? "已启用全部渠道" : "已停用全部渠道"); load(); })
          .catch(function (er) { busy(b, false); toast(er.message, "error"); });
        return;
      }
      if ((b = e.target.closest("[data-sup-edit]"))) { openEdit(gs[+b.getAttribute("data-sup-edit")]); return; }
      if ((b = e.target.closest("[data-ch-test]"))) {
        var id = b.getAttribute("data-ch-test"); busy(b, true); b.textContent = "测试中…";
        call("GET", "/api/channel/test/" + id).then(function (j) {
          var sec = j.time != null ? Number(j.time) : null;
          toast("渠道 #" + id + " 可用" + (sec != null ? "，耗时 " + sec.toFixed(2) + " 秒" : ""));
          var cell = s.content.querySelector('[data-rt="' + id + '"]'); if (cell && sec != null) cell.textContent = sec.toFixed(2) + " s";
        }).catch(function (er) { toast("渠道 #" + id + " 测试失败：" + er.message, "error"); })
          .then(function () { busy(b, false); b.textContent = "测试"; });
        return;
      }
      if ((b = e.target.closest("[data-ch-switch]"))) {
        var cid = +b.getAttribute("data-ch-switch"), c = st.chans.filter(function (x) { return x.id === cid; })[0];
        if (!c) return;
        busy(b, true);
        call("POST", "/api/channel/" + cid + "/status", { status: c.status === 1 ? 2 : 1 })
          .then(function () { c.status = c.status === 1 ? 2 : 1; toast(c.status === 1 ? "已启用" : "已停用"); draw(); })
          .catch(function (er) { busy(b, false); toast(er.message, "error"); });
      }
    });
    function openEdit(g) {
      var w = dialog("设置供应商 · " + supName(g.tag),
        field("供应商名称（渠道标签）", "new_tag", g.tag, { required: true, max: 40 }) +
        '<div class="grid grid-cols-2 gap-3">' + field("优先级（整组统一，越大越优先）", "priority", g.pmin === g.pmax ? String(g.pmin) : "", { type: "number", placeholder: "当前 " + g.pmin + " ~ " + g.pmax + "，留空不改" }) +
        field("权重（同优先级内分流）", "weight", "", { type: "number", placeholder: "留空不改" }) + "</div>" +
        notice("改名会同时改这一组 " + g.chans.length + " 条渠道的标签。统一优先级会覆盖组内原有的按价排序（灵鲸这类按价格自动排好的组一般留空）。"),
        btn("outline", "md", "取消", " data-close") + btn("primary", "md", "保存", " data-save"));
      w.querySelector("[data-save]").addEventListener("click", function (e) {
        var v = function (n) { return (w.querySelector('[name="' + n + '"]').value || "").trim(); };
        var body = { tag: g.tag }, nt = v("new_tag");
        if (!nt) { toast("名称不能为空", "error"); return; }
        if (nt !== g.tag) body.new_tag = nt;
        if (v("priority") !== "" && v("priority") !== (g.pmin === g.pmax ? String(g.pmin) : "")) body.priority = parseInt(v("priority"), 10);
        if (v("weight") !== "") body.weight = parseInt(v("weight"), 10);
        if (Object.keys(body).length === 1) { closeDialog(); return; }
        busy(e.target, true);
        call("PUT", "/api/channel/tag", body).then(function () {
          if (body.new_tag) { st.open[body.new_tag] = st.open[g.tag]; }
          closeDialog(); toast("已保存"); load();
        }).catch(function (er) { busy(e.target, false); toast(er.message, "error"); });
      });
    }
    function openAdd() {
      var w = dialog("新增供应商",
        field("供应商名称", "tag", "", { required: true, max: 40, placeholder: "如：火山引擎、阿里云、某聚合平台" }) +
        '<label class="flex flex-col gap-1.5"><span class="' + C.label + '">接口类型 <span class="text-destructive">*</span></span><select name="type" class="' + C.select + ' w-full">' +
          CH_TYPES.map(function (x) { return '<option value="' + x.v + '">' + esc(x.t) + "</option>"; }).join("") + "</select></label>" +
        field("接口地址（Base URL）", "base_url", "", { placeholder: "如 https://api.example.com（不含 /v1）；官方地址可留空", max: 300 }) +
        field("API 密钥（多把密钥每行一把，会合成一条多密钥渠道轮询使用）", "key", "", { required: true, max: 8000, textarea: true }) +
        '<label class="flex flex-col gap-1.5"><span class="' + C.label + '">模型（逗号分隔） <span class="text-destructive">*</span></span>' +
          '<textarea name="models" rows="3" maxlength="8000" class="' + C.input.replace("h-8", "min-h-20 py-1.5") + '" placeholder="点下面「从上游获取」自动填入，或手动填写"></textarea></label>' +
        '<div class="flex items-center justify-between gap-2">' + btn("outline", "sm", svg("download") + "从上游获取模型列表", " data-fetch") + '<span class="text-muted-foreground text-xs" data-fetch-msg></span></div>' +
        field("优先级（越大越优先，默认 0）", "priority", "0", { type: "number" }) +
        notice("保存后会建成一条带「" + "供应商名称" + "」标签的渠道并立即测试一次。客户能否调用新模型取决于「系统设置 → 分组与模型定价设置」里是否配了价格。"),
        btn("outline", "md", "取消", " data-close") + btn("primary", "md", "保存并测试", " data-save"));
      w.querySelector('[role="dialog"]').classList.add("sm:max-w-lg");
      function val(n) { var el = w.querySelector('[name="' + n + '"]'); return el ? String(el.value || "").trim() : ""; }
      w.querySelector("[data-fetch]").addEventListener("click", function (e) {
        var msg = w.querySelector("[data-fetch-msg]");
        if (!val("key")) { msg.textContent = "先填 API 密钥"; return; }
        busy(e.target.closest("button"), true); msg.textContent = "正在向上游拉取…";
        call("POST", "/api/channel/fetch_models", { base_url: val("base_url"), type: +val("type"), key: val("key").split("\n")[0] })
          .then(function (j) {
            var list = (j.data || []).map(String).filter(Boolean);
            w.querySelector('[name="models"]').value = list.join(",");
            msg.textContent = "取到 " + list.length + " 个模型，可删掉不需要的";
          }).catch(function (er) { msg.textContent = "拉取失败：" + er.message; })
          .then(function () { busy(e.target.closest("button"), false); });
      });
      w.querySelector("[data-save]").addEventListener("click", function (e) {
        var tag = val("tag"), models = val("models").split(/[,，\s]+/).filter(Boolean);
        if (!tag || !val("key") || !models.length) { toast("名称、密钥、模型都要填", "error"); return; }
        if (st.chans.some(function (c) { return c.tag === tag; }) && !confirm("已有名为「" + tag + "」的供应商，继续会给它再加一条渠道。继续？")) return;
        var b = e.target.closest("button"); busy(b, true);
        var ch = { type: +val("type"), name: tag + "·" + (CH_TYPE_NAME[val("type")] || "渠道"), key: val("key"), base_url: val("base_url"),
          models: models.join(","), group: "default", tag: tag, priority: parseInt(val("priority"), 10) || 0, weight: 1, auto_ban: 1, status: 1 };
        call("POST", "/api/channel/", { mode: val("key").indexOf("\n") >= 0 ? "multi_to_single" : "single", multi_key_mode: "random", channel: ch })
          .then(function () { return loadChannels(); })
          .then(function (list) {
            st.chans = list; st.open[tag] = true; closeDialog(); draw();
            var mine = list.filter(function (c) { return c.tag === tag; }).sort(function (a, b) { return b.id - a.id; })[0];
            toast("已新增供应商「" + tag + "」，正在测试…");
            if (mine) call("GET", "/api/channel/test/" + mine.id + "?model=" + encodeURIComponent(models[0]))
              .then(function (j) { toast("测试通过" + (j.time != null ? "，耗时 " + Number(j.time).toFixed(2) + " 秒" : "")); })
              .catch(function (er) {
                if (/price not configured|价格未配置/i.test(er.message)) toast("渠道已建好。模型「" + models[0] + "」还没配价格，到「系统设置 → 分组与模型定价设置」配好后客户就能调用", "error");
                else toast("渠道已建好，但测试失败：" + er.message + "（检查地址、密钥或模型名）", "error");
              });
          })
          .catch(function (er) { busy(b, false); toast("保存失败：" + er.message, "error"); });
      });
    }
    me().then(function (u) {
      if (cur.root !== root) return;
      if (Number(u.role) < 10) { s.content.innerHTML = loading("只有管理员可以查看供应商"); return; }
      load();
    }, function () { s.content.innerHTML = loading("请先登录"); });
  }

  // ================================================================ 钱包管理（充值）/ 分销概览 / 客户管理 / 智能路由
  // 版式对齐 tokease 控制台：圆形图标标题行 + 蓝色「账户统计」横幅 + 金额/支付方式 + 预设额度卡片 + 兑换码。
  // 数据全部来自 new-api 原生接口（/api/user/self、/api/user/topup/info、/api/user/amount、/api/user/pay、/api/user/topup、
  // /api/user/aff、/api/user/aff_transfer）与 monitor 的 /public/aff/customers；智能路由读 /catalog.json（与首页同源）。
  (function () {
    var st = document.createElement("style");
    st.textContent =
      ".rx-wrap{display:flex;flex-direction:column;gap:16px}" +
      ".rx-card{border:1px solid var(--border);background:var(--card);border-radius:16px;overflow:hidden}" +
      ".rx-head{display:flex;align-items:center;gap:12px;padding:16px 20px}" +
      ".rx-ic{flex:none;width:44px;height:44px;border-radius:999px;display:flex;align-items:center;justify-content:center;color:#fff;" +
      "background:linear-gradient(135deg,#93c5fd,#3b82f6);box-shadow:0 6px 16px rgba(59,130,246,.28)}.rx-ic svg{width:20px;height:20px}" +
      ".rx-title{font-size:16px;font-weight:600;line-height:1.3}.rx-sub{font-size:13px;color:var(--muted-foreground)}" +
      ".rx-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;height:36px;padding:0 16px;border-radius:10px;border:0;" +
      "background:#2563eb;color:#fff;font-size:14px;font-weight:600;cursor:pointer;white-space:nowrap}.rx-btn:hover{background:#1d4ed8}" +
      ".rx-btn:disabled{opacity:.5;cursor:not-allowed}.rx-btn svg{width:16px;height:16px}" +
      ".rx-btn.ghost{background:transparent;color:var(--foreground);border:1px solid var(--border)}.rx-btn.ghost:hover{background:var(--muted)}" +
      ".rx-stats{position:relative;margin:0 16px;border-radius:12px;color:#fff;overflow:hidden;padding:18px 24px 22px;" +
      "background:url(/market/hero/topup-bg.webp) center/cover no-repeat,linear-gradient(120deg,#1e3a8a,#2563eb 55%,#4f46e5)}" +
      ".rx-stats h3{margin:0 0 10px;font-size:17px;font-weight:600}" +
      ".rx-grid3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));text-align:center}" +
      ".rx-stat b{display:block;font-size:30px;font-weight:700;letter-spacing:.5px;font-variant-numeric:tabular-nums;line-height:1.3}" +
      ".rx-stat span{display:inline-flex;align-items:center;gap:6px;margin-top:6px;font-size:13px;opacity:.85}.rx-stat span svg{width:15px;height:15px}" +
      ".rx-body{padding:20px 16px 22px}.rx-row{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:24px}" +
      ".rx-label{display:flex;align-items:baseline;gap:8px;margin:0 0 10px;font-size:14px;font-weight:600}.rx-label small{font-weight:400;color:var(--muted-foreground)}" +
      ".rx-input{width:100%;height:40px;padding:0 12px;border-radius:10px;border:1px solid transparent;background:var(--muted);color:var(--foreground);font-size:15px;outline:none}" +
      ".rx-input:focus{border-color:#3b82f6;background:var(--card)}" +
      ".rx-hint{margin-top:8px;font-size:12px;color:var(--muted-foreground)}" +
      ".rx-pay{display:flex;flex-wrap:wrap;gap:12px}" +
      ".rx-paybtn{display:inline-flex;align-items:center;gap:8px;height:40px;padding:0 18px;border-radius:10px;border:1px solid var(--border);" +
      "background:var(--card);color:var(--foreground);font-size:14px;font-weight:500;cursor:pointer}.rx-paybtn svg{width:20px;height:20px}" +
      ".rx-paybtn:hover{border-color:#3b82f6;box-shadow:0 0 0 1px #3b82f6 inset}.rx-paybtn:disabled{opacity:.5;cursor:not-allowed}" +
      ".rx-amts{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:4px}" +
      ".rx-amt{position:relative;height:84px;border-radius:12px;border:1px solid var(--border);background:var(--card);color:var(--foreground);" +
      "font-size:20px;font-weight:700;cursor:pointer;font-variant-numeric:tabular-nums}.rx-amt>svg{position:absolute;left:14px;top:12px;width:20px;height:20px;color:var(--muted-foreground)}" +
      ".rx-amt:hover{border-color:#93c5fd}.rx-amt.on{border-color:#3b82f6;box-shadow:0 0 0 1px #3b82f6 inset;background:rgba(59,130,246,.06);color:#2563eb}" +
      ".rx-amt em{position:absolute;right:10px;top:10px;font-style:normal;font-size:11px;font-weight:600;color:#ea580c;background:rgba(234,88,12,.1);border-radius:999px;padding:1px 7px}" +
      ".rx-amt small{display:block;font-size:12px;font-weight:500;color:var(--muted-foreground)}" +
      ".rx-sec{padding:14px 20px;border-bottom:1px solid var(--border);font-size:15px;font-weight:600}" +
      ".rx-redeem{display:flex;gap:10px;padding:16px 20px 20px}.rx-redeem .rx-input{flex:1}" +
      ".rx-note{margin:0 16px 4px;padding:10px 12px;border-radius:10px;background:var(--muted);color:var(--muted-foreground);font-size:13px;line-height:1.6}" +
      ".rx-link{display:flex;gap:10px;align-items:center}.rx-link code{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;height:40px;line-height:40px;padding:0 12px;border-radius:10px;background:var(--muted);font-size:13px}" +
      ".rx-qr{width:132px;height:132px;padding:8px;border-radius:12px;border:1px solid var(--border);background:#fff}.rx-qr img,.rx-qr svg{width:100%;height:100%}" +
      ".rx-tools{display:flex;flex-wrap:wrap;gap:10px;align-items:center;padding:14px 20px;border-bottom:1px solid var(--border)}.rx-tools .rx-input{max-width:280px;height:36px}" +
      ".rx-tbl{width:100%;border-collapse:collapse;font-size:13px}.rx-tbl th{text-align:left;font-weight:500;color:var(--muted-foreground);background:var(--muted);padding:10px 14px;white-space:nowrap}" +
      ".rx-tbl td{padding:10px 14px;border-top:1px solid var(--border);white-space:nowrap;font-variant-numeric:tabular-nums}.rx-tbl .r{text-align:right}" +
      ".rx-scroll{overflow-x:auto}.rx-empty{padding:40px;text-align:center;color:var(--muted-foreground);font-size:13px}" +
      ".rx-chip{display:inline-flex;align-items:center;height:22px;padding:0 8px;margin:2px 4px 2px 0;border-radius:999px;font-size:12px;background:rgba(59,130,246,.1);color:#2563eb}" +
      ".rx-chip.off{background:var(--muted);color:var(--muted-foreground)}.rx-tabs{display:flex;flex-wrap:wrap;gap:6px}" +
      ".rx-tab{height:32px;padding:0 12px;border-radius:8px;border:1px solid var(--border);background:var(--card);color:var(--foreground);font-size:13px;cursor:pointer}" +
      ".rx-tab.on{background:#2563eb;border-color:#2563eb;color:#fff}" +
      ".rx-policy{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:14px 20px;font-size:13px;color:var(--muted-foreground)}" +
      ".rx-badge{display:inline-flex;align-items:center;height:24px;padding:0 10px;border-radius:999px;background:rgba(22,163,74,.12);color:#16a34a;font-weight:600;font-size:12px}" +
      ".dark .rx-amt.on,.dark .rx-chip{color:#93c5fd}.dark .rx-qr{background:#fff}" +
      "@media (max-width:768px){.rx-row{grid-template-columns:minmax(0,1fr)}.rx-amts{grid-template-columns:repeat(2,minmax(0,1fr))}" +
      ".rx-stat b{font-size:20px}.rx-stats{padding:14px 12px 16px}.rx-head{padding:14px 16px}.rx-redeem{flex-direction:column}}";
    (document.head || document.documentElement).appendChild(st);
  })();

  var RX_ICON = {
    card: '<rect width="20" height="14" x="2" y="5" rx="2"/><path d="M2 10h20"/>',
    coins: '<circle cx="8" cy="8" r="6"/><path d="M18.09 10.37A6 6 0 1 1 10.34 18"/><path d="M7 6h1v4"/><path d="m16.71 13.88.7.71-2.82 2.82"/>',
    bank: '<path d="M10 18v-7"/><path d="M11.12 2.198a2 2 0 0 1 1.76.006l7.866 3.847c.476.233.31.949-.22.949H3.474c-.53 0-.695-.716-.22-.949z"/><path d="M14 18v-7"/><path d="M18 18v-7"/><path d="M3 22h18"/><path d="M6 18v-7"/>',
    bill: '<path d="M4 2v20l2-1 2 1 2-1 2 1 2-1 2 1 2-1 2 1V2l-2 1-2-1-2 1-2-1-2 1-2-1-2 1Z"/><path d="M16 8h-6a2 2 0 1 0 0 4h4a2 2 0 1 1 0 4H8"/><path d="M12 17.5v-11"/>',
    trend: '<path d="M16 7h6v6"/><path d="m22 7-8.5 8.5-5-5L2 17"/>',
    bars: '<path d="M3 3v16a2 2 0 0 0 2 2h16"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/>',
    gift: '<rect x="3" y="8" width="18" height="4" rx="1"/><path d="M12 8v13"/><path d="M19 12v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-7"/><path d="M7.5 8a2.5 2.5 0 0 1 0-5A4.8 8 0 0 1 12 8a4.8 8 0 0 1 4.5-5 2.5 2.5 0 0 1 0 5"/>',
    users: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    share: '<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m8.59 13.51 6.83 3.98"/><path d="m15.41 6.51-6.82 3.98"/>',
    route: '<circle cx="6" cy="19" r="3"/><path d="M9 19h8.5a3.5 3.5 0 0 0 0-7h-11a3.5 3.5 0 0 1 0-7H15"/><circle cx="18" cy="5" r="3"/>',
    wallet2: '<path d="M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1"/><path d="M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4"/>',
    shield: '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
    arrow: '<path d="M5 12h14"/><path d="m12 5 7 7-7 7"/>'
  };
  ICON.route = RX_ICON.route; ICON.share = RX_ICON.share; ICON.users = RX_ICON.users;
  function rxi(n, color) {
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="' + (color || "currentColor") + '" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + RX_ICON[n] + "</svg>";
  }
  function rxHead(icon, title, sub, right) {
    return '<div class="rx-head"><span class="rx-ic">' + rxi(icon) + '</span><div class="min-w-0 flex-1"><div class="rx-title">' + esc(title) +
      '</div><div class="rx-sub">' + esc(sub) + "</div></div>" + (right || "") + "</div>";
  }
  function rxFrame(root, inner) {
    root.innerHTML = '<main class="' + C.main + '"><div class="' + C.body + ' sm:pt-4"><div class="rx-wrap" data-content>' + inner + "</div></div></main>";
    return root.querySelector("[data-content]");
  }
  function uidHdr(extra) { return Object.assign({}, extra || {}, ME && ME.id ? { "New-Api-User": String(ME.id) } : {}); }
  function rxCall(method, url, body) {
    var o = { method: method, headers: uidHdr(body !== undefined ? { "Content-Type": "application/json" } : {}), cache: "no-store" };
    if (body !== undefined) o.body = JSON.stringify(body);
    return api(url, o).then(function (r) { return r.json().catch(function () { return {}; }); });
  }
  // 站点计价口径：/api/status（公开）。CNY 展示 = 额度 / quota_per_unit × usd_exchange_rate
  var SITE = null;
  function siteStatus() {
    if (SITE) return Promise.resolve(SITE);
    return nativeFetch("/api/status", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (j) {
      var d = (j && j.data) || {};
      var type = d.quota_display_type || "USD";
      SITE = { qpu: Number(d.quota_per_unit) || 500000, type: type,
        rate: type === "CNY" ? Number(d.usd_exchange_rate) || 1 : (type === "CUSTOM" ? Number(d.custom_currency_exchange_rate) || 1 : 1),
        sym: type === "CNY" ? "¥" : (type === "CUSTOM" ? (d.custom_currency_symbol || "¤") : "$") };
      return SITE;
    }).catch(function () { return { qpu: 500000, type: "CNY", rate: 1, sym: "¥" }; });
  }
  function qMoney(q, s) {
    var v = (Number(q) || 0) / s.qpu * s.rate;
    return s.sym + v.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function fmtNum(n) { return (Number(n) || 0).toLocaleString("zh-CN"); }
  function fmtTs(ts) { return ts ? fmtTime(ts) : "—"; }
  function postForm(url, data) {
    var f = document.createElement("form");
    f.action = url; f.method = "POST";
    var safari = /Safari/.test(navigator.userAgent) && !/Chrome/.test(navigator.userAgent);
    if (!safari) f.target = "_blank";
    Object.keys(data || {}).forEach(function (k) {
      var i = document.createElement("input"); i.type = "hidden"; i.name = k; i.value = String(data[k]); f.appendChild(i);
    });
    document.body.appendChild(f); f.submit(); document.body.removeChild(f);
  }
  var PAY_STYLE = {
    alipay: { name: "支付宝", icon: "card", color: "#1677ff" },
    wxpay: { name: "微信", icon: "card", color: "#16a34a" },
    abc: { name: "农行扫码付", icon: "bank", color: "#16a34a" },
    stripe: { name: "Stripe", icon: "card", color: "#635bff" }
  };

  // ---------------------------------------------------------------- 钱包管理（/wallet）
  function renderTopup(root) {
    var c = rxFrame(root, '<div class="rx-card">' + rxHead("card", "账户充值", "多种充值方式，安全便捷") + '<div class="rx-body">' + loading().replace(C.card, "") + "</div></div>");
    var S, info, sel = null, brand = null;
    Promise.all([siteStatus(), rxCall("GET", "/api/user/self").then(function (j) { return j && j.success ? (ME = j.data) : null; }, function () { return null; }),
      rxCall("GET", "/api/user/topup/info").catch(function () { return {}; }),
      nativeFetch("/market/brand.json", { cache: "no-store" }).then(function (r) { return r.json(); }).catch(function () { return null; })
    ]).then(function (res) {
      if (cur.root !== root) return;
      S = res[0]; var u = res[1];
      if (!u) { c.innerHTML = loading("请先登录"); return; }
      info = (res[2] && res[2].data) || {};
      brand = res[3] || {};
      draw(u);
    });
    function draw(u) {
      var methods = (info.pay_methods || []).filter(function (m) { return m && m.type; });
      var online = !!info.enable_online_topup && methods.length > 0;
      var opts = (info.amount_options || []).filter(function (x) { return Number(x) > 0; });
      var disc = info.discount || {};
      var min = Number(info.min_topup) || 1;
      var payBtns = methods.map(function (m) {
        var p = PAY_STYLE[m.type] || { name: m.name || m.type, icon: "card", color: m.color || "#2563eb" };
        return '<button type="button" class="rx-paybtn" data-pay="' + esc(m.type) + '"' + (online ? "" : " disabled") + ">" + rxi(p.icon, p.color) + esc(m.name || p.name) + "</button>";
      }).join("") + '<button type="button" class="rx-paybtn" data-corp>' + rxi("bank") + "对公转账</button>";
      var cards = opts.map(function (a) {
        var d = Number(disc[a] || disc[String(a)] || 1);
        return '<button type="button" class="rx-amt" data-amt="' + a + '">' + rxi("coins") + (d > 0 && d < 1 ? "<em>" + (Math.round(d * 100) / 10) + "折</em>" : "") +
          S.sym + Number(a).toFixed(2) + (d > 0 && d < 1 ? "<small>实付 " + S.sym + (a * d).toFixed(2) + "</small>" : "") + "</button>";
      }).join("");
      c.innerHTML =
        '<div class="rx-card">' + rxHead("card", "账户充值", "多种充值方式，安全便捷", '<button type="button" class="rx-btn" data-bills>' + rxi("bill") + "账单</button>") +
        '<div class="rx-stats"><h3>账户统计</h3><div class="rx-grid3">' +
        '<div class="rx-stat"><b>' + qMoney(u.quota, S) + "</b><span>" + rxi("wallet2") + "当前余额</span></div>" +
        '<div class="rx-stat"><b>' + qMoney(u.used_quota, S) + "</b><span>" + rxi("trend") + "历史消耗</span></div>" +
        '<div class="rx-stat"><b>' + fmtNum(u.request_count) + "</b><span>" + rxi("bars") + "请求次数</span></div></div></div>" +
        '<div class="rx-body"><div class="rx-row"><div><div class="rx-label">充值金额</div>' +
        '<input class="rx-input" data-amount type="number" min="' + min + '" step="1" inputmode="numeric" value="' + (opts[0] || min) + '">' +
        '<div class="rx-hint">充值金额需为不小于 ' + min + " 的整数（单位：元）</div></div>" +
        '<div><div class="rx-label">选择支付方式</div><div class="rx-pay">' + payBtns + "</div>" +
        (online ? "" : '<div class="rx-hint">在线支付暂未开通，可使用兑换码或对公转账</div>') + "</div></div>" +
        (cards ? '<div class="rx-label" style="margin-top:24px">选择充值额度</div><div class="rx-amts">' + cards + "</div>" : "") +
        "</div></div>" +
        '<div class="rx-card"><div class="rx-sec">兑换码充值</div><div class="rx-redeem">' +
        '<input class="rx-input" data-code maxlength="64" placeholder="请输入兑换码"' + (info.enable_redemption === false ? " disabled" : "") + ">" +
        '<button type="button" class="rx-btn" data-redeem' + (info.enable_redemption === false ? " disabled" : "") + ">" + rxi("gift") + "兑换额度</button></div>" +
        (info.enable_redemption === false ? '<div class="rx-note" style="margin-bottom:16px">兑换码功能暂未开放</div>' : "") + "</div>";
      var inp = c.querySelector("[data-amount]");
      function mark() {
        var v = Number(inp.value);
        c.querySelectorAll("[data-amt]").forEach(function (b) { b.classList.toggle("on", Number(b.getAttribute("data-amt")) === v); });
      }
      mark();
      inp.addEventListener("input", mark);
      c.addEventListener("click", function (e) {
        var t;
        if ((t = e.target.closest("[data-amt]"))) { inp.value = t.getAttribute("data-amt"); mark(); return; }
        if ((t = e.target.closest("[data-pay]"))) { confirmPay(t.getAttribute("data-pay"), inp.value, methods, min); return; }
        if (e.target.closest("[data-corp]")) { corp(); return; }
        if (e.target.closest("[data-bills]")) { bills(); return; }
        if ((t = e.target.closest("[data-redeem]"))) { redeem(t); }
      });
    }
    function confirmPay(type, raw, methods, min) {
      var amount = Number(raw);
      var m = methods.filter(function (x) { return x.type === type; })[0] || {};
      var mmin = Math.max(min, Number(m.min_topup) || 0);
      if (!/^\d+$/.test(String(raw).trim()) || amount < mmin) { toast("充值金额需为不小于 " + mmin + " 的整数", "error"); return; }
      var name = m.name || (PAY_STYLE[type] || {}).name || type;
      var w = dialog("确认充值",
        '<div class="grid grid-cols-[88px_1fr] gap-y-2 text-sm"><span class="' + C.muted + '">充值金额</span><b>' + S.sym + amount.toFixed(2) + "</b>" +
        '<span class="' + C.muted + '">支付方式</span><span>' + esc(name) + "</span>" +
        '<span class="' + C.muted + '">实付金额</span><b data-real>计算中…</b></div>',
        btn("outline", "md", "取消", " data-close") + btn("primary", "md", "确认支付", " data-go"));
      rxCall("POST", "/api/user/amount", { amount: amount, payment_method: type }).then(function (j) {
        var el = w.querySelector("[data-real]"); if (!el) return;
        el.textContent = j && j.message === "success" && j.data != null ? "¥" + Number(j.data).toFixed(2) : "¥" + amount.toFixed(2);
      });
      w.querySelector("[data-go]").addEventListener("click", function (e) {
        var b = e.target.closest("button"); b.disabled = true; b.textContent = "正在创建订单…";
        rxCall("POST", "/api/user/pay", { amount: amount, payment_method: type }).then(function (j) {
          if (j && j.message === "success" && j.url) {
            postForm(j.url, j.data || {}); closeDialog(); toast("正在跳转到支付页面，完成付款后余额自动到账");
          } else if (j && j.data && j.data.pay_link) {
            window.open(j.data.pay_link, "_blank"); closeDialog();
          } else { b.disabled = false; b.textContent = "确认支付"; toast("下单失败：" + ((j && (typeof j.data === "string" ? j.data : j.message)) || "请稍后重试"), "error"); }
        }, function (er) { b.disabled = false; b.textContent = "确认支付"; toast("下单失败：" + er.message, "error"); });
      });
    }
    function corp() {
      var ct = (brand && brand.about_page && brand.about_page.contact) || {};
      var rows = [["联系电话", ct.phone], ["联系邮箱", ct.email], ["工作时间", ct.hours]].filter(function (r) { return r[1]; });
      dialog("对公转账",
        '<p class="text-sm leading-relaxed">企业客户可通过对公转账充值：联系客服获取收款账户，转账时备注您的用户名' + (ME && ME.username ? "（<b>" + esc(ME.username) + "</b>）" : "") +
        "，到账核对后为您入账，并可在「发票管理」申请增值税发票。</p>" +
        (rows.length ? '<div class="grid grid-cols-[72px_1fr] gap-y-1.5 text-sm">' + rows.map(function (r) { return '<span class="' + C.muted + '">' + r[0] + "</span><span>" + esc(r[1]) + "</span>"; }).join("") + "</div>" : ""),
        btn("primary", "md", "知道了", " data-close"));
    }
    function bills() {
      var w = dialog("充值账单", '<div data-list>' + loading().replace(C.card, "") + "</div>");
      w.querySelector('[role="dialog"]').style.maxWidth = "min(760px, calc(100% - 2rem))";
      rxCall("GET", "/api/user/topup/self?p=1&page_size=50").then(function (j) {
        var items = (j && j.data && (j.data.items || j.data.data)) || [];
        var ST = { success: "成功", pending: "待支付", failed: "失败", expired: "已过期" };
        w.querySelector("[data-list]").innerHTML = items.length ? '<div class="rx-scroll" style="max-height:60vh"><table class="rx-tbl"><thead><tr><th>订单号</th><th class="r">充值额度</th><th class="r">支付金额</th><th>支付方式</th><th>状态</th><th>创建时间</th></tr></thead><tbody>' +
          items.map(function (x) {
            return "<tr><td>" + esc(x.trade_no) + '</td><td class="r">' + S.sym + Number(x.amount || 0).toFixed(2) + '</td><td class="r">¥' + Number(x.money || 0).toFixed(2) +
              "</td><td>" + esc((PAY_STYLE[x.payment_method] || {}).name || x.payment_method || "—") + "</td><td>" + esc(ST[x.status] || x.status) + "</td><td>" + fmtTs(x.create_time) + "</td></tr>";
          }).join("") + "</tbody></table></div>" : '<div class="rx-empty">暂无充值记录</div>';
      });
    }
    function redeem(b) {
      var code = (c.querySelector("[data-code]").value || "").trim();
      if (!code) { toast("请输入兑换码", "error"); return; }
      b.disabled = true;
      rxCall("POST", "/api/user/topup", { key: code }).then(function (j) {
        b.disabled = false;
        if (j && j.success) { toast("兑换成功，到账 " + qMoney(j.data, S)); ME = null; renderTopup(root); }
        else toast("兑换失败：" + ((j && j.message) || "兑换码无效"), "error");
      }, function (er) { b.disabled = false; toast("兑换失败：" + er.message, "error"); });
    }
  }

  // ---------------------------------------------------------------- 分销概览
  function loadQrLib() {
    if (window.qrcode) return Promise.resolve(window.qrcode);
    return new Promise(function (ok, no) {
      var s = document.createElement("script"); s.src = "/pay/static/qrcode.js"; s.async = true;
      s.onload = function () { window.qrcode ? ok(window.qrcode) : no(new Error("qrcode")); }; s.onerror = no;
      document.head.appendChild(s);
    });
  }
  function renderAff(root) {
    var c = rxFrame(root, '<div class="rx-card">' + rxHead("share", "分销概览", "邀请好友注册使用，获得邀请奖励") + loading().replace(C.card, "") + "</div>");
    Promise.all([siteStatus(), rxCall("GET", "/api/user/self"), rxCall("GET", "/api/user/aff")]).then(function (res) {
      if (cur.root !== root) return;
      var S = res[0], u = (res[1] && res[1].data) || null, code = res[2] && res[2].data;
      if (!u) { c.innerHTML = loading("请先登录"); return; }
      ME = u;
      var link = code ? location.origin + "/sign-up?aff=" + encodeURIComponent(code) : "";
      c.innerHTML = '<div class="rx-card">' + rxHead("share", "代理数据看板", "邀请的用户注册后，邀请奖励计入「待使用收益」，可随时划转到账户余额") +
        '<div class="rx-stats"><h3>收益统计</h3><div class="rx-grid3">' +
        '<div class="rx-stat"><b>' + qMoney(u.aff_quota, S) + "</b><span>" + rxi("wallet2") + "待使用收益</span></div>" +
        '<div class="rx-stat"><b>' + qMoney(u.aff_history_quota, S) + "</b><span>" + rxi("trend") + "总收益</span></div>" +
        '<div class="rx-stat"><b>' + fmtNum(u.aff_count) + "</b><span>" + rxi("users") + "邀请人数</span></div></div></div>" +
        '<div class="rx-body" style="display:flex;gap:12px;justify-content:flex-end"><button type="button" class="rx-btn ghost" data-go-cust>' + rxi("users") + "客户管理</button>" +
        '<button type="button" class="rx-btn" data-transfer' + (Number(u.aff_quota) > 0 ? "" : " disabled") + ">" + rxi("arrow") + "划转到余额</button></div></div>" +
        '<div class="rx-card"><div class="rx-sec">邀请链接</div><div class="rx-body"><div class="rx-row" style="grid-template-columns:minmax(0,1fr) auto;align-items:center">' +
        '<div><div class="rx-link"><code data-link>' + esc(link || "暂未生成邀请码") + '</code><button type="button" class="rx-btn" data-copy' + (link ? "" : " disabled") + ">复制</button></div>" +
        '<div class="rx-hint">把链接发给好友，对方通过该链接注册即成为您的客户；也可以让对方扫描右侧注册二维码。</div></div>' +
        '<div style="display:flex;flex-direction:column;align-items:center;gap:6px"><div class="rx-qr" data-qr></div><button type="button" class="rx-btn ghost" style="height:30px;font-size:12px" data-dlqr>下载二维码</button></div>' +
        "</div></div></div>";
      if (link) loadQrLib().then(function (qr) {
        var q = qr(0, "M"); q.addData(link); q.make();
        var box = c.querySelector("[data-qr]"); if (box) box.innerHTML = q.createSvgTag({ cellSize: 4, margin: 0, scalable: true });
      }).catch(function () { var box = c.querySelector("[data-qr]"); if (box) box.parentNode.style.display = "none"; });
      c.addEventListener("click", function (e) {
        if (e.target.closest("[data-copy]")) {
          (navigator.clipboard ? navigator.clipboard.writeText(link) : Promise.reject()).then(function () { toast("邀请链接已复制"); }, function () { toast("复制失败，请手动选择", "error"); });
        } else if (e.target.closest("[data-dlqr]")) {
          var sv = c.querySelector("[data-qr] svg"); if (!sv) return;
          var a = document.createElement("a");
          a.href = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(sv.outerHTML.replace("<svg", '<svg style="background:#fff"'));
          a.download = "注册二维码.svg"; a.click();
        } else if (e.target.closest("[data-go-cust]")) {
          history.pushState(history.state, "", location.pathname + "#customers"); schedule();
        } else if (e.target.closest("[data-transfer]")) {
          var max = (Number(u.aff_quota) || 0) / S.qpu * S.rate;
          var w = dialog("划转到余额", field("划转金额（" + S.sym + "）", "amt", max.toFixed(2), { type: "number" }) +
            '<p class="' + C.muted + ' text-xs">可划转 ' + qMoney(u.aff_quota, S) + "，划转后计入账户余额，可直接用于调用模型。</p>",
            btn("outline", "md", "取消", " data-close") + btn("primary", "md", "确认划转", " data-ok"));
          w.querySelector("[data-ok]").addEventListener("click", function () {
            var v = Number(w.querySelector('[name="amt"]').value);
            if (!(v > 0) || v > max + 1e-9) { toast("金额需大于 0 且不超过可划转金额", "error"); return; }
            rxCall("POST", "/api/user/aff_transfer", { quota: Math.round(v / S.rate * S.qpu) }).then(function (j) {
              if (j && j.success) { closeDialog(); toast("划转成功"); ME = null; renderAff(root); }
              else toast("划转失败：" + ((j && j.message) || "请稍后重试"), "error");
            });
          });
        }
      });
    });
  }

  // ---------------------------------------------------------------- 客户管理
  function renderCustomers(root) {
    var c = rxFrame(root, '<div class="rx-card">' + rxHead("users", "客户管理", "通过您的邀请链接注册的用户") + loading().replace(C.card, "") + "</div>");
    Promise.all([siteStatus(), me().catch(function () { return null; })]).then(function (res) {
      var S = res[0];
      if (!res[1]) { c.innerHTML = loading("请先登录"); return; }
      rxCall("GET", "/public/aff/customers").then(function (j) {
        if (cur.root !== root) return;
        var list = (j && j.success && j.data && j.data.customers) || null;
        if (!list) { c.innerHTML = '<div class="rx-card">' + rxHead("users", "客户管理", "通过您的邀请链接注册的用户") + '<div class="rx-empty">客户数据暂时无法加载，请稍后再试</div></div>'; return; }
        var q = "", act = "all";
        var DAY = 86400, now = Date.now() / 1000;
        function rows() {
          return list.filter(function (x) {
            if (q && (x.username + " " + x.display_name).toLowerCase().indexOf(q) < 0) return false;
            if (act === "7" && !(x.last_login_at > now - 7 * DAY)) return false;
            if (act === "30" && !(x.last_login_at > now - 30 * DAY)) return false;
            return true;
          });
        }
        function sum(k, arr) { return arr.reduce(function (s, x) { return s + (Number(x[k]) || 0); }, 0); }
        function draw() {
          var r = rows();
          c.querySelector("[data-count]").textContent = (q || act !== "all" ? "筛选 " + r.length + " / " : "") + "共 " + list.length + " 位客户";
          c.querySelector("[data-tb]").innerHTML = r.length ? r.map(function (x) {
            return "<tr><td>" + esc(x.display_name || x.username) + (x.display_name && x.display_name !== x.username ? ' <span class="' + C.muted + '">' + esc(x.username) + "</span>" : "") +
              "</td><td>" + fmtTs(x.created_at) + "</td><td>" + fmtTs(x.last_login_at) + '</td><td class="r">¥' + Number(x.topup_money).toFixed(2) + '</td><td class="r">' + fmtNum(x.topup_count) +
              '</td><td class="r">' + qMoney(x.used_quota, S) + '</td><td class="r">' + fmtNum(x.request_count) + "</td></tr>";
          }).join("") : '<tr><td colspan="7" class="rx-empty">' + (list.length ? "没有符合条件的客户" : "还没有客户。到「分销概览」复制邀请链接发给好友吧") + "</td></tr>";
        }
        c.innerHTML = '<div class="rx-card">' + rxHead("users", "客户管理", "通过您的邀请链接注册的用户",
          '<button type="button" class="rx-btn ghost" data-export>' + rxi("bill") + "导出客户</button>") +
          '<div class="rx-stats"><h3>客户概况</h3><div class="rx-grid3">' +
          '<div class="rx-stat"><b>' + fmtNum(list.length) + "</b><span>" + rxi("users") + "客户数</span></div>" +
          '<div class="rx-stat"><b>¥' + sum("topup_money", list).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + "</b><span>" + rxi("wallet2") + "客户累计充值</span></div>" +
          '<div class="rx-stat"><b>' + qMoney(sum("used_quota", list), S) + "</b><span>" + rxi("trend") + "客户累计消耗</span></div></div></div>" +
          '<div style="height:16px"></div><div class="rx-tools" style="border-top:1px solid var(--border)"><input class="rx-input" data-q placeholder="搜索客户用户名">' +
          '<div class="rx-tabs"><button type="button" class="rx-tab on" data-act="all">全部</button><button type="button" class="rx-tab" data-act="7">近 7 日活跃</button><button type="button" class="rx-tab" data-act="30">近 30 日活跃</button></div>' +
          '<span class="' + C.muted + ' text-xs" style="margin-left:auto" data-count></span></div>' +
          '<div class="rx-scroll"><table class="rx-tbl"><thead><tr><th>客户</th><th>注册时间</th><th>最近登录</th><th class="r">累计充值</th><th class="r">充值笔数</th><th class="r">累计消耗</th><th class="r">请求次数</th></tr></thead><tbody data-tb></tbody></table></div></div>';
        draw();
        c.querySelector("[data-q]").addEventListener("input", function (e) { q = e.target.value.trim().toLowerCase(); draw(); });
        c.addEventListener("click", function (e) {
          var t = e.target.closest("[data-act]");
          if (t) { act = t.getAttribute("data-act"); c.querySelectorAll("[data-act]").forEach(function (b) { b.classList.toggle("on", b === t); }); draw(); return; }
          if (e.target.closest("[data-export]")) {
            var cell = function (v) { v = String(v == null ? "" : v); if (/^[=+\-@]/.test(v)) v = "'" + v; return '"' + v.replace(/"/g, '""') + '"'; };
            var csv = "﻿" + ["客户,用户名,注册时间,最近登录,累计充值(元),充值笔数,累计消耗,请求次数"].concat(rows().map(function (x) {
              return [x.display_name || x.username, x.username, fmtTs(x.created_at), fmtTs(x.last_login_at), Number(x.topup_money).toFixed(2), x.topup_count, qMoney(x.used_quota, S), x.request_count].map(cell).join(",");
            })).join("\r\n");
            var a = document.createElement("a");
            a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
            a.download = "客户列表.csv"; a.click(); setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
          }
        });
      });
    });
  }

  // ---------------------------------------------------------------- 智能路由（只读：平台当前的路由策略）
  function renderRouting(root) {
    var c = rxFrame(root, '<div class="rx-card">' + rxHead("route", "智能路由", "每个模型接入多条线路，按价格从低到高自动选择，失败自动切换") + loading().replace(C.card, "") + "</div>");
    nativeFetch("/catalog.json", { cache: "no-cache" }).then(function (r) { return r.json(); }).then(function (cat) {
      if (cur.root !== root) return;
      var models = (cat && (cat.models || cat)) || [];
      var CATS = [["all", "全部归类"], ["text", "文本"], ["image", "图片"], ["video", "视频"], ["audio", "音频"]];
      var q = "", kind = "all";
      function low(m) {
        var best = null;
        (m.routes || []).forEach(function (r) { var p = r.prices && r.prices[0]; if (p && (best == null || p[1] < best[0])) best = [p[1], r.unit, p[0]]; });
        return best;
      }
      function draw() {
        var list = models.filter(function (m) {
          if (kind !== "all" && m.category !== kind) return false;
          return !q || String(m.name).toLowerCase().indexOf(q) >= 0;
        });
        c.querySelector("[data-count]").textContent = "共 " + list.length + " 个模型";
        c.querySelector("[data-tb]").innerHTML = list.length ? list.map(function (m) {
          var rs = (m.routes || []).slice().sort(function (a, b) { return ((a.prices[0] || [])[1] || 0) - ((b.prices[0] || [])[1] || 0); });
          var lo = low(m);
          return "<tr><td><b>" + esc(m.name) + '</b><div class="' + C.muted + ' text-xs">' + esc(m.vendor || "") + "</div></td>" +
            '<td style="white-space:normal;min-width:260px">' + rs.map(function (r) {
              return '<span class="rx-chip' + (r.auto ? "" : " off") + '" title="' + esc(r.supplier || "") + (r.latency_ms ? " · " + r.latency_ms + "ms" : "") + '">' + esc(r.slug) + "</span>";
            }).join("") + '</td><td class="r">' + (lo ? "¥" + Number(lo[0]).toLocaleString("zh-CN", { maximumFractionDigits: 4 }) + '<div class="' + C.muted + ' text-xs">' + esc(lo[2] || "") + " / " + esc(lo[1] || "") + "</div>" : "—") +
            '</td><td><code class="text-xs">' + esc(m.name) + "</code>" + (rs[0] ? '<div class="' + C.muted + ' text-xs">固定线路：' + esc(m.name + "/" + rs[0].slug) + "</div>" : "") + "</td></tr>";
        }).join("") : '<tr><td colspan="4" class="rx-empty">没有匹配的模型归类</td></tr>';
      }
      c.innerHTML = '<div class="rx-card">' + rxHead("route", "智能路由", "每个模型接入多条线路，按价格从低到高自动选择，失败自动切换") +
        '<div class="rx-policy"><span>当前策略</span><span class="rx-badge">跟随平台</span><span>低价优先 · 故障自动切换下一条线路 · 蓝色为参与自动路由的线路，灰色为备用线路（可用「模型名/线路」固定调用）</span></div>' +
        '<div class="rx-tools" style="border-top:1px solid var(--border)"><input class="rx-input" data-q placeholder="搜索模型名称"><div class="rx-tabs">' +
        CATS.map(function (x, i) { return '<button type="button" class="rx-tab' + (i ? "" : " on") + '" data-k="' + x[0] + '">' + x[1] + "</button>"; }).join("") +
        '</div><span class="' + C.muted + ' text-xs" style="margin-left:auto" data-count></span></div>' +
        '<div class="rx-scroll"><table class="rx-tbl"><thead><tr><th>模型</th><th>线路（按价格排序）</th><th class="r">最低参考价</th><th>调用方式</th></tr></thead><tbody data-tb></tbody></table></div></div>';
      draw();
      c.querySelector("[data-q]").addEventListener("input", function (e) { q = e.target.value.trim().toLowerCase(); draw(); });
      c.addEventListener("click", function (e) {
        var t = e.target.closest("[data-k]"); if (!t) return;
        kind = t.getAttribute("data-k"); c.querySelectorAll("[data-k]").forEach(function (b) { b.classList.toggle("on", b === t); }); draw();
      });
    }).catch(function () { c.innerHTML = loading("路由数据暂时无法加载"); });
  }

  // ---------------------------------------------------------------- 侧栏：分组与名称对齐 tokease（控制台 / 个人中心 / 代理分销）
  var NAV_RENAME = { "/dashboard/overview": "数据看板", "/dashboard/models": "模型看板", "/keys": "令牌管理", "/wallet": "钱包管理", "/profile": "个人设置", "/playground": "操练场" };
  var GROUP_RENAME = { "常规": "控制台", "个人": "个人中心" };
  function setText(el, txt) {
    if (!el) return;
    var tn = null;
    for (var i = 0; i < el.childNodes.length; i++) if (el.childNodes[i].nodeType === 3 && el.childNodes[i].nodeValue.trim()) { tn = el.childNodes[i]; break; }
    if (tn) { if (tn.nodeValue !== txt) tn.nodeValue = txt; } else if (el.textContent !== txt) el.textContent = txt;
  }
  Object.assign(KIT, { api: api, apiJSON: apiJSON, me: me, nativeFetch: nativeFetch, C: C, btn: btn, svg: svg, ICON: ICON, RX_ICON: RX_ICON, rxi: rxi, rxHead: rxHead,
    rxFrame: rxFrame, rxCall: rxCall, uidHdr: uidHdr, esc: esc, fmtTime: fmtTime, toast: toast, notice: notice, dialog: dialog, closeDialog: closeDialog,
    field: field, loading: loading, store: store, hostLang: hostLang, hostState: hostState, schedule: schedule, siteStatus: siteStatus, makeNav: makeNav, inset: inset });
  function restyleNav() {
    if (hostLang() === "en") return;
    document.querySelectorAll('[data-slot="sidebar"] [data-slot="sidebar-group-label"]').forEach(function (l) {
      if (l.closest("[data-relay-group]")) return;
      var t = l.textContent.trim(); if (GROUP_RENAME[t]) setText(l, GROUP_RENAME[t]);
    });
    Object.keys(NAV_RENAME).forEach(function (href) {
      document.querySelectorAll('[data-slot="sidebar"] a[data-slot="sidebar-menu-button"][href="' + href + '"]').forEach(function (a) {
        var sp = a.querySelectorAll("span"); if (sp.length) setText(sp[sp.length - 1], NAV_RENAME[href]);
      });
    });
  }
})();
