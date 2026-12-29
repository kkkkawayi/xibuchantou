/* 控制台扩展（2026-11-14，对齐 tokease 的其余页面）。依赖 relay-console.js 导出的 window.__relayKit，必须在它之后加载。
 *  · 顶栏：首页后加「算力」（/#compute），「排行榜」显示为「模型排行榜」；已登录宽屏显示「提供算力」；搜索按钮（⌘/Ctrl+K）。
 *  · /#compute、/rankings：在顶栏下方铺一个 iframe（/market/compute.html、/market/rankings.html），主题/语言跟随宿主。
 *  · 侧栏：账单导出、供应商入驻、报价管理，以及管理员的入驻审批/算力咨询/渠道监测/矩形热图/Token 使用统计/用户令牌/
 *    代理管理/结算单导出/首页热门/配置快照。页面实现在 /relay-pages.js，第一次打开时才下载。 */
(function () {
  "use strict";
  var K = window.__relayKit;
  if (!K || window.__relayExt) return;
  window.__relayExt = true;
  var esc = K.esc;

  // ---------------------------------------------------------------- 站点扩展开关（算力页是否显示等）
  var EXT = { compute_enabled: true };
  K.nativeFetch("/public/site-ext", { cache: "no-cache" }).then(function (r) { return r.ok ? r.json() : null; })
    .then(function (j) { if (j && j.data) { EXT = j.data; K.schedule(); } }).catch(function () { });
  function zh() { return K.hostLang() !== "en"; }

  // ---------------------------------------------------------------- 扩展控制台页（懒加载 /relay-pages.js）
  Object.assign(K.ICON, {
    gpu: '<rect width="16" height="16" x="4" y="4" rx="2"/><rect width="6" height="6" x="9" y="9" rx="1"/><path d="M15 2v2"/><path d="M15 20v2"/><path d="M2 15h2"/><path d="M2 9h2"/><path d="M20 15h2"/><path d="M20 9h2"/><path d="M9 2v2"/><path d="M9 20v2"/>',
    sheet: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M8 13h2"/><path d="M14 13h2"/><path d="M8 17h2"/><path d="M14 17h2"/>',
    handshake: '<path d="m11 17 2 2a1 1 0 1 0 3-3"/><path d="m14 14 2.5 2.5a1 1 0 1 0 3-3l-3.88-3.88a3 3 0 0 0-4.24 0l-.88.88a1 1 0 1 1-3-3l2.81-2.81a5.79 5.79 0 0 1 7.06-.87l.47.28a2 2 0 0 0 1.42.25L21 4"/><path d="m21 3 1 11h-2"/><path d="M3 3 2 14l6.5 6.5a1 1 0 1 0 3-3"/><path d="M3 4h8"/>',
    tag: '<path d="M12.586 2.586A2 2 0 0 0 11.172 2H4a2 2 0 0 0-2 2v7.172a2 2 0 0 0 .586 1.414l8.704 8.704a2.426 2.426 0 0 0 3.42 0l6.58-6.58a2.426 2.426 0 0 0 0-3.42z"/><circle cx="7.5" cy="7.5" r=".5" fill="currentColor"/>',
    inbox: '<polyline points="22 12 16 12 14 15 10 15 8 12 2 12"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
    pulse: '<path d="M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"/>',
    grid: '<rect width="7" height="7" x="3" y="3" rx="1"/><rect width="7" height="7" x="14" y="3" rx="1"/><rect width="7" height="7" x="14" y="14" rx="1"/><rect width="7" height="7" x="3" y="14" rx="1"/>',
    gauge: '<path d="m12 14 4-4"/><path d="M3.34 19a10 10 0 1 1 17.32 0"/>',
    key: '<path d="m15.5 7.5 2.3 2.3a1 1 0 0 0 1.4 0l2.1-2.1a1 1 0 0 0 0-1.4L19 4"/><path d="m21 2-9.6 9.6"/><circle cx="7.5" cy="15.5" r="5.5"/>',
    network: '<rect x="16" y="16" width="6" height="6" rx="1"/><rect x="2" y="16" width="6" height="6" rx="1"/><rect x="9" y="2" width="6" height="6" rx="1"/><path d="M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3"/><path d="M12 12V8"/>',
    flame: '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
    camera: '<path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3l-2.5-3z"/><circle cx="12" cy="13" r="3"/>',
    percent: '<line x1="19" y1="5" x2="5" y2="19"/><circle cx="6.5" cy="6.5" r="2.5"/><circle cx="17.5" cy="17.5" r="2.5"/>'
  });
  var EXT_PAGES = {
    "discount-verify": { label: "折扣验算", icon: "percent" },
    statement: { label: "账单导出", icon: "sheet" },
    "price-trend": { label: "价格动态", icon: "pulse" },
    "prompt-compliance": { label: "Prompt 合规性修改审查", icon: "shield" },
    "aff-apply": { label: "代理申请", icon: "handshake" },
    "aff-income": { label: "收益明细", icon: "sheet" },
    "supplier-apply": { label: "供应商入驻", icon: "handshake" },
    quotes: { label: "报价管理", icon: "tag" },
    "supplier-apps": { label: "入驻审批", icon: "inbox", admin: true },
    "compute-leads": { label: "算力咨询", icon: "gpu", admin: true },
    "channel-quality": { label: "渠道监测", icon: "pulse", admin: true },
    "channel-heatmap": { label: "矩形热图", icon: "grid", admin: true },
    "token-usage": { label: "Token 使用统计", icon: "gauge", admin: true },
    "admin-tokens": { label: "用户令牌", icon: "key", admin: true },
    distributors: { label: "代理管理", icon: "network", admin: true },
    settlement: { label: "结算单导出", icon: "sheet", admin: true },
    "hot-models": { label: "首页热门", icon: "flame", admin: true },
    snapshots: { label: "配置快照", icon: "camera", admin: true }
  };
  var implP = null;
  function impl() {
    if (implP) return implP;
    implP = new Promise(function (ok, bad) {
      var s = document.createElement("script");
      s.src = "/relay-pages.js?v=" + (window.__relayExtVer || "1");
      s.onload = function () { window.__relayPagesImpl ? ok(window.__relayPagesImpl) : bad(new Error("页面脚本没有加载成功")); };
      s.onerror = function () { implP = null; bad(new Error("页面脚本加载失败，请刷新重试")); };
      document.head.appendChild(s);
    });
    return implP;
  }
  Object.keys(EXT_PAGES).forEach(function (id) {
    var def = EXT_PAGES[id];
    K.PAGES[id] = { label: def.label, icon: def.icon, admin: !!def.admin, render: function (root) {
      root.innerHTML = K.loading();
      var me = K.getMe();
      var go = function () {
        impl().then(function (P) {
          if (K.cur().root !== root) return;
          var m = K.getMe();
          if (def.admin && !(m && Number(m.role) >= 10)) { root.innerHTML = K.loading("需要管理员权限"); return; }
          P[id](root, K, def);
        }).catch(function (e) { if (K.cur().root === root) root.innerHTML = K.loading(esc(e.message)); });
      };
      if (me) go(); else K.me().then(go, function () { root.innerHTML = K.loading("请先登录"); });
    } };
  });

  // 侧栏：把扩展页插到对应分组
  function navItem(tplLi, id) { return document.querySelector('[data-relay-nav="' + id + '"]') || K.makeNav(tplLi, id); }
  function placeAfter(anchorLi, ids) {
    var after = anchorLi;
    ids.forEach(function (id) {
      var item = navItem(anchorLi, id);
      if (after.nextElementSibling !== item) after.insertAdjacentElement("afterend", item);
      after = item;
    });
  }
  function liOf(sel) { var a = document.querySelector('[data-slot="sidebar"] ' + sel); return a && a.closest('[data-slot="sidebar-menu-item"]'); }
  function sideNav() {
    if (!document.querySelector('[data-slot="sidebar"]')) return;
    var vv = liOf('[data-relay-nav="vverify"]') || liOf('a[data-slot="sidebar-menu-button"][href="/usage-logs/task"]');
    if (vv) placeAfter(vv, ["discount-verify", "statement", "price-trend", "prompt-compliance"]);
    var rt = liOf('[data-relay-nav="routing"]');
    if (rt) placeAfter(rt, ["supplier-apply"]);
    var cu = liOf('[data-relay-nav="customers"]');
    if (cu) placeAfter(cu, ["quotes", "aff-income", "aff-apply"]);
    var me = K.getMe();
    var admins = Object.keys(EXT_PAGES).filter(function (id) { return EXT_PAGES[id].admin; });
    if (!me || Number(me.role) < 10) { admins.forEach(function (id) { var n = document.querySelector('[data-relay-nav="' + id + '"]'); if (n) n.remove(); }); return; }
    var sup = liOf('[data-relay-nav="suppliers"]') || liOf('a[data-slot="sidebar-menu-button"][href="/channels"]');
    if (sup) placeAfter(sup, admins);
  }

  // ---------------------------------------------------------------- 顶栏：算力 / 模型排行榜 / 提供算力 / 搜索
  var CP = "/#compute", meTried = false, nativeSearch = false;
  function onCompute() { return location.pathname === "/" && location.hash === "#compute"; }
  function go(path) {
    var samePath = path.split("#")[0] === location.pathname;
    history.pushState(history.state, "", path);
    if (!samePath) window.dispatchEvent(new PopStateEvent("popstate", { state: history.state }));
    K.schedule();
    window.scrollTo(0, 0);
  }
  function homeLinks() {
    return Array.prototype.filter.call(document.querySelectorAll('header a[href="/"]:not(.group):not([aria-label]), .fixed.inset-0 nav a[href="/"]'), function (a) {
      return !a.querySelector("img") && !a.hasAttribute("data-relay-compute");
    });
  }
  function headerNav() {
    var show = EXT.compute_enabled !== false;
    homeLinks().forEach(function (home) {
      var nx = home.nextElementSibling;
      var cp = nx && nx.hasAttribute("data-relay-compute") ? nx : null;
      if (!show) { if (cp) cp.remove(); return; }
      if (!cp) {
        cp = home.cloneNode(true);
        ["aria-current", "data-status", "data-relay-home", "data-relay-on", "data-relay-off"].forEach(function (k) { cp.removeAttribute(k); });
        cp.setAttribute("data-relay-compute", "");
        cp.setAttribute("href", CP);
        home.insertAdjacentElement("afterend", cp);
      }
      // 手机抽屉菜单的项带入场动画类（开/关时 React 只改 class 属性，不触发我们的同步）：
      // 让克隆项跟着它后面那个原生项（「控制台」，非当前页样式）的 class 与入场延迟走
      var sib = cp.nextElementSibling;
      if (home.closest(".fixed.inset-0") && sib && !cp.__relayMirror) {
        cp.__relayMirror = true;
        var mirror = function () { cp.className = sib.className; cp.style.transitionDelay = sib.style.transitionDelay; };
        mirror();
        new MutationObserver(mirror).observe(sib, { attributes: true, attributeFilter: ["class", "style"] });
      }
      if (home.closest(".fixed.inset-0") && zh() && /^主页$/.test(home.textContent.trim()) && !home.hasAttribute("data-relay-home")) home.setAttribute("data-relay-home", "");
      var label = zh() ? "算力" : "Compute";
      if (cp.textContent !== label) { cp.textContent = label; cp.title = label; }
      if (onCompute()) { cp.setAttribute("data-relay-on", ""); home.setAttribute("data-relay-off", ""); home.removeAttribute("data-relay-on"); }
      else cp.removeAttribute("data-relay-on");
    });
    // 「排行榜」→「模型排行榜」（只改视觉，不动 React 管的文本节点）
    document.querySelectorAll('header a[href="/rankings"], .fixed.inset-0 nav a[href="/rankings"]').forEach(function (a) {
      var z = /^排行榜$/.test(a.textContent.trim());
      if (z !== a.hasAttribute("data-relay-rk")) z ? a.setAttribute("data-relay-rk", "") : a.removeAttribute("data-relay-rk");
    });
    // 提供算力（已登录、宽屏，放在站点名后面；与 tokease 一样）
    var brand = document.querySelector('header [class*="system-brand"]');
    var me = K.getMe(), btn = document.querySelector("[data-relay-supply]");
    if (!me && !meTried && /(^|;\s*)new_api_has_session=/.test(document.cookie || "")) { meTried = true; K.me().then(K.schedule, function () { }); }
    if (brand && me && me.id && EXT.supplier_apply !== false) {
      if (!btn) {
        btn = document.createElement("a");
        btn.setAttribute("data-relay-supply", "");
        btn.href = "/dashboard/overview#supplier-apply";
        brand.appendChild(btn);
      }
      btn.textContent = zh() ? "提供算力" : "Become a supplier";
    } else if (btn) btn.remove();
    // 搜索按钮：放在语言按钮前（控制台顶栏自带「搜索 ⌘K」时不重复加）
    var sb0 = document.querySelector("[data-relay-search]");
    nativeSearch = Array.prototype.some.call(document.querySelectorAll("header button, header [role=button]"), function (b) {
      return b !== sb0 && /搜索|Search/i.test(b.textContent) && /K/.test(b.textContent);
    });
    if (nativeSearch) { if (sb0) sb0.remove(); return; }
    var langBtn = Array.prototype.filter.call(document.querySelectorAll('header button[data-slot="dropdown-menu-trigger"]'), function (b) { return /语言|language/i.test(b.textContent); })[0];
    var sb = document.querySelector("[data-relay-search]");
    if (langBtn && (!sb || sb.nextElementSibling !== langBtn)) {
      if (!sb) {
        sb = document.createElement("button");
        sb.type = "button"; sb.setAttribute("data-relay-search", "");
        sb.className = langBtn.className;
        sb.innerHTML = K.svg("search", "size-4") + '<span class="sr-only">搜索</span>';
        sb.title = "搜索（⌘K）";
      }
      langBtn.insertAdjacentElement("beforebegin", sb);
    }
  }
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a[href]");
    if (a && a.hasAttribute("data-relay-compute")) { e.preventDefault(); e.stopPropagation(); closeMobileMenu(); go(CP); return; }
    if (a && a.hasAttribute("data-relay-supply")) {
      e.preventDefault(); e.stopPropagation();
      go("/dashboard/overview#supplier-apply");
      return;
    }
    // 在算力页点「首页」：去掉 #compute
    if (a && onCompute() && a.getAttribute("href") === "/" && !a.closest("[data-relay-root]")) { e.preventDefault(); e.stopPropagation(); closeMobileMenu(); go("/"); return; }
    if (e.target.closest && e.target.closest("[data-relay-search]")) { e.preventDefault(); openSearch(); return; }
    // 顶栏被压暗（算力表单 / 弹层打开）时点顶栏 = 关闭弹层
    if (document.documentElement.classList.contains("relay-modal") && e.target.closest && e.target.closest("header")) {
      var f = activeFrame(); if (f && f.contentWindow) { e.preventDefault(); e.stopPropagation(); try { f.contentWindow.postMessage({ closeSheet: true }, "*"); } catch (er) { /* 忽略 */ } }
    }
  }, true);
  function closeMobileMenu() {
    // 我们拦下了点击（宿主的 Link 不会再收起抽屉），抽屉开着就替用户点一下汉堡按钮
    var btn = document.querySelector('header button[aria-label="切换导航菜单"], header button[aria-label*="menu" i]');
    var ov = document.querySelector(".fixed.inset-0 nav") && document.querySelector(".fixed.inset-0 nav").closest(".fixed.inset-0");
    if (!btn || !ov) return;
    var cs = getComputedStyle(ov);
    if (cs.visibility !== "hidden" && cs.pointerEvents !== "none" && parseFloat(cs.opacity) > 0.5) btn.click();
  }

  // ---------------------------------------------------------------- 顶栏下方的整页 iframe（算力 / 模型排行榜）
  var FRAMES = { compute: "/market/compute.html", rankings: "/market/rankings.html" };
  var box = null, frames = {}, lastState = "";
  function route() { return onCompute() && EXT.compute_enabled !== false ? "compute" : location.pathname === "/rankings" ? "rankings" : null; }
  function activeFrame() { var r = route(); return r ? frames[r] : null; }
  function push(f) { if (f && f.contentWindow) try { f.contentWindow.postMessage(K.hostState(), "*"); } catch (er) { /* 忽略 */ } }
  function frameSync() {
    var r = route(), html = document.documentElement;
    html.classList.toggle("relay-xframe", !!r);
    if (!r) {
      if (box && box.style.display !== "none") {
        box.style.display = "none";
        Object.keys(frames).forEach(function (k) { try { frames[k].contentWindow.postMessage({ closeSheet: true }, "*"); } catch (er) { /* 忽略 */ } });
        if (!document.querySelector('iframe[src*="/market/"]:not([src*="compute"]):not([src*="rankings"])')) html.classList.remove("relay-modal");
      }
      return;
    }
    var hdr = document.querySelector("header");
    if (!hdr) return;
    if (!box) { box = document.createElement("div"); box.id = "relay-xframe"; document.body.appendChild(box); }
    var top = Math.max(0, Math.round(hdr.getBoundingClientRect().bottom));
    box.style.cssText = "position:fixed;left:0;right:0;bottom:0;top:" + top + "px;z-index:30;background:var(--background)";
    Object.keys(frames).forEach(function (k) {
      var on = k === r;
      if (!on && frames[k].style.display !== "none") { try { frames[k].contentWindow.postMessage({ closeSheet: true }, "*"); } catch (er) { /* 忽略 */ } html.classList.remove("relay-modal"); }
      frames[k].style.display = on ? "block" : "none";
    });
    if (!frames[r]) {
      var f = document.createElement("iframe");
      f.src = FRAMES[r] + (r === "rankings" && location.search ? location.search : "");
      f.title = r === "compute" ? "算力" : "模型排行榜";
      f.style.cssText = "display:block;width:100%;height:100%;border:0";
      f.addEventListener("load", function () { push(f); });
      box.appendChild(f);
      frames[r] = f;
    }
    var stt = JSON.stringify(K.hostState());
    if (stt !== lastState) { lastState = stt; Object.keys(frames).forEach(function (k) { push(frames[k]); }); }
    if (box.style.display === "none") box.style.display = "";
  }
  window.addEventListener("resize", frameSync);
  window.addEventListener("message", function (e) {
    var d = e.data, src = null;
    Object.keys(frames).forEach(function (k) { if (frames[k].contentWindow === e.source) src = k; });
    if (!src || !d || typeof d !== "object") return;
    if (typeof d.relayModal === "boolean") document.documentElement.classList.toggle("relay-modal", d.relayModal);
    if (typeof d.relayOpenModel === "string" && /^[\w.\-:/ ]{1,80}$/.test(d.relayOpenModel)) {
      // 排行榜点模型名：回首页并打开该模型详情
      window.__relayOpenModel = d.relayOpenModel;
      go("/");
    }
    if (typeof d.relayNavigate === "string" && /^\/(?!\/)[\w\-\/.?=&#%]*$/.test(d.relayNavigate)) go(d.relayNavigate);
    if (src === "rankings" && typeof d.relayRankQuery === "string" && /^(\?[\w=&]*)?$/.test(d.relayRankQuery) && location.pathname === "/rankings")
      history.replaceState(history.state, "", "/rankings" + d.relayRankQuery + location.hash);
  });
  // 首页模型广场 iframe 就绪后把要打开的模型交给它
  setInterval(function () {
    var m = window.__relayOpenModel; if (!m || location.pathname !== "/" || location.hash) return;
    var f = document.querySelector('iframe[src*="/market/"]:not([src*="compute"]):not([src*="rankings"])');
    if (f && f.contentWindow) { try { f.contentWindow.postMessage({ openModel: m }, "*"); } catch (er) { /* 忽略 */ } }
  }, 400);
  window.addEventListener("message", function (e) { if (e.data && e.data.relayOpenModelAck) window.__relayOpenModel = null; });

  // ---------------------------------------------------------------- 搜索（⌘/Ctrl + K）
  var SEARCH = [
    ["首页", "/", "模型广场 价格 模型"], ["算力", CP, "GPU 租赁 采购 报价 compute"], ["模型排行榜", "/rankings", "排行 用量 rankings"], ["文档", "/#docs", "接入 API docs"], ["关于", "/about", "联系 公司 about"],
    ["数据看板", "/dashboard/overview", "概览 仪表盘 dashboard"], ["模型看板", "/dashboard/models", "统计"], ["令牌管理", "/keys", "API Key 密钥 token"], ["使用日志", "/usage-logs/common", "请求日志 消费 调用记录"],
    ["审计日志", "/usage-logs/audit", "操作日志 操作审计"], ["任务日志", "/usage-logs/task", "视频 任务"], ["操练场", "/playground", "playground 测试 调试"],
    ["账单导出", "/dashboard/overview#statement", "对账单 计费汇总 导出 CSV"], ["价格动态", "/dashboard/overview#price-trend", "涨价 降价 调价"],
    ["Prompt 合规性修改审查", "/dashboard/overview#prompt-compliance", "敏感词 合规 改写 Prompt 审核"],
    ["代理申请", "/dashboard/overview#aff-apply", "成为代理 营业执照"], ["收益明细", "/dashboard/overview#aff-income", "返利 分成 客户充值"], ["模型真伪验证", "/dashboard/overview#vverify", "验货 C2PA"],
    ["钱包管理", "/wallet", "充值 余额 支付宝 topup"], ["发票管理", "/dashboard/overview#invoice", "开票 发票"], ["个人设置", "/profile", "资料"], ["安全与访问", "/security", "密码 两步验证"],
    ["智能路由", "/dashboard/overview#routing", "线路 路由"], ["供应商入驻", "/dashboard/overview#supplier-apply", "提供算力 合作"],
    ["分销概览", "/dashboard/overview#aff", "邀请 返利 代理"], ["客户管理", "/dashboard/overview#customers", "代理 客户"], ["报价管理", "/dashboard/overview#quotes", "折扣 报价单"]
  ];
  var ADMIN_SEARCH = [["渠道", "/channels", "渠道管理 channel"], ["供应商管理", "/dashboard/overview#suppliers", "供应商"], ["入驻审批", "/dashboard/overview#supplier-apps", "申请审批 供应商"],
    ["算力咨询", "/dashboard/overview#compute-leads", "线索 算力 设置 加价"], ["渠道监测", "/dashboard/overview#channel-quality", "成功率 延迟 同名模型"], ["矩形热图", "/dashboard/overview#channel-heatmap", "热力图"],
    ["Token 使用统计", "/dashboard/overview#token-usage", "成本 缓存命中 TPM RPM"], ["用户令牌", "/dashboard/overview#admin-tokens", "全部令牌"], ["用户管理", "/users", "用户"],
    ["代理管理", "/dashboard/overview#distributors", "分销 代理商"], ["结算单导出", "/dashboard/overview#settlement", "结算 月度"], ["首页热门", "/dashboard/overview#hot-models", "热门 模型"],
    ["配置快照", "/dashboard/overview#snapshots", "备份 恢复 价格规则"], ["发票审批", "/dashboard/overview#invoices", "发票"], ["兑换码", "/redemption-codes", "兑换码"],
    ["订阅", "/subscriptions", "订阅管理"], ["模型", "/models/metadata", "模型管理"], ["系统设置", "/system-settings/site", "设置"]];
  var models = null;
  function openSearch() {
    if (document.getElementById("relay-search")) return;
    var C = K.C, me = K.getMe();
    var list = SEARCH.concat(me && Number(me.role) >= 10 ? ADMIN_SEARCH : []);
    if (!models) K.nativeFetch("/catalog.json", { cache: "no-cache" }).then(function (r) { return r.json(); }).then(function (c) { models = (c.models || []).map(function (m) { return m.name; }); draw(); }).catch(function () { models = []; });
    var w = document.createElement("div");
    w.id = "relay-search";
    w.innerHTML = '<div class="' + C.overlay + '" data-x></div><div role="dialog" aria-modal="true" aria-label="搜索" class="bg-background ring-foreground/10 fixed top-[12vh] left-1/2 z-50 w-full max-w-[calc(100%-2rem)] -translate-x-1/2 rounded-xl p-2 text-sm ring-1 shadow-lg sm:max-w-lg">' +
      '<div class="flex items-center gap-2 border-b px-2 pb-2">' + K.svg("search", "size-4 text-muted-foreground") + '<input data-q class="h-9 flex-1 bg-transparent outline-none" placeholder="搜索页面或模型…" autocomplete="off"><kbd class="text-muted-foreground text-xs">Esc</kbd></div>' +
      '<div data-list class="max-h-[60vh] overflow-y-auto py-1"></div></div>';
    document.body.appendChild(w);
    var q = w.querySelector("[data-q]"), box = w.querySelector("[data-list]"), sel = 0, items = [];
    function draw() {
      var s = q.value.trim().toLowerCase();
      items = list.filter(function (x) { return !s || (x[0] + " " + x[2]).toLowerCase().indexOf(s) >= 0; }).map(function (x) { return { t: x[0], href: x[1], sub: "页面" }; });
      if (s && models) models.filter(function (m) { return m.toLowerCase().indexOf(s) >= 0; }).slice(0, 8).forEach(function (m) { items.push({ t: m, model: m, sub: "模型" }); });
      items = items.slice(0, 30); if (sel >= items.length) sel = 0;
      box.innerHTML = items.length ? items.map(function (it, i) {
        return '<button type="button" data-i="' + i + '" class="flex w-full items-center justify-between gap-3 rounded-md px-3 py-2 text-left ' + (i === sel ? "bg-muted" : "hover:bg-muted") + '"><span>' + esc(it.t) + '</span><span class="text-muted-foreground text-xs">' + esc(it.sub) + "</span></button>";
      }).join("") : '<div class="text-muted-foreground px-3 py-6 text-center">没有结果</div>';
    }
    function pick(i) {
      var it = items[i]; if (!it) return;
      close();
      if (it.model) { window.__relayOpenModel = it.model; go("/"); return; }
      if (/^\/(dashboard|keys|usage-logs|playground|wallet|profile|security|channels|users|redemption-codes|subscriptions|models|system-settings)/.test(it.href) && !document.querySelector('[data-slot="sidebar"]')) { location.assign(it.href); return; }
      go(it.href);
    }
    function close() { w.remove(); }
    w.addEventListener("click", function (e) { if (e.target.closest("[data-x]")) close(); var b = e.target.closest("[data-i]"); if (b) pick(+b.getAttribute("data-i")); });
    q.addEventListener("input", function () { sel = 0; draw(); });
    q.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") { e.preventDefault(); sel = Math.min(items.length - 1, sel + 1); draw(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); sel = Math.max(0, sel - 1); draw(); }
      else if (e.key === "Enter") { e.preventDefault(); pick(sel); }
      else if (e.key === "Escape") close();
    });
    draw(); q.focus();
  }
  document.addEventListener("keydown", function (e) {
    if (!nativeSearch && (e.metaKey || e.ctrlKey) && (e.key === "k" || e.key === "K") && !e.altKey) { e.preventDefault(); openSearch(); }
  });

  // ---------------------------------------------------------------- 样式
  var st = document.createElement("style");
  st.textContent =
    'a[data-relay-rk]{font-size:0!important}a[data-relay-rk]::after{content:"模型排行榜";font-size:.875rem}' +
    '.fixed.inset-0 nav a[data-relay-rk]::after,.fixed.inset-0 nav a[data-relay-home]::after{font-size:1rem}' +
    '.fixed.inset-0 nav a[data-relay-rk],.fixed.inset-0 nav a[data-relay-home]{gap:0!important}' +
    'html.relay-xframe,html.relay-xframe body{overflow:clip!important;height:100%}' +
    '[data-relay-supply]{display:none;flex:none;align-items:center;height:28px;margin-left:12px;padding:0 12px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap;' +
    'color:#fff;background:linear-gradient(135deg,#2563eb,#6a3ac7);box-shadow:0 4px 12px rgba(37,99,235,.25);text-decoration:none}' +
    '@media (min-width:1280px){header [data-relay-supply]{display:inline-flex}}' +
    '#relay-xframe iframe{color-scheme:normal}';
  (document.head || document.documentElement).appendChild(st);


  // ---------------------------------------------------------------- 使用日志「折扣」列（2026-12-16）
  // monitor taskids.proxy_logs 给每条消费日志补 _discount（官方原价/折扣/实付）；这里拦截日志列表响应并把「折扣」列插进原生表格。
  (function () {
    var state = { items: null, applying: false, timer: null };
    function isLogList(url) {
      try {
        var p = new URL(url, location.origin).pathname;
        if (p.length > 1) p = p.replace(/\/+$/, "");
        return p === "/api/log/self" || p === "/api/log";
      } catch (e) { return false; }
    }
    function onLogData(j) {
      if (!j || !j.data || !Array.isArray(j.data.items)) return;
      state.items = j.data.items;
      scheduleApply();
    }
    if (typeof window.fetch === "function" && !window.fetch.__relayDiscount) {
      var of = window.fetch;
      var nf = function (input, init) {
        var url = typeof input === "string" ? input : (input && input.url) || "";
        var p = of.apply(this, arguments);
        if (isLogList(url)) {
          try {
            p.then(function (resp) {
              try { resp.clone().json().then(onLogData).catch(function () { }); } catch (e) { }
            }).catch(function () { });
          } catch (e) { }
        }
        return p;
      };
      nf.__relayDiscount = true;
      window.fetch = nf;
    }
    if (window.XMLHttpRequest && !window.XMLHttpRequest.prototype.__relayDiscount) {
      var xo = XMLHttpRequest.prototype.open, xs = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function (m, u) { this.__relayUrl = u; return xo.apply(this, arguments); };
      XMLHttpRequest.prototype.send = function () {
        if (isLogList(this.__relayUrl)) {
          this.addEventListener("load", function () {
            try { onLogData(JSON.parse(this.responseText)); } catch (e) { }
          });
        }
        return xs.apply(this, arguments);
      };
      XMLHttpRequest.prototype.__relayDiscount = true;
    }
    function discountCell(d) {
      if (!d) return '<span style="color:var(--muted-foreground)">—</span>';
      var rateTxt = d.label || "";
      var noDisc = rateTxt === "无折扣" || rateTxt === "原价" || rateTxt === "退款";
      var st = noDisc ? "color:var(--muted-foreground);font-weight:600" : "color:#d97706;font-weight:700";
      var sub = d.refund ? ('退款 ' + K.esc(d.refund_text || "")) : (d.orig_text ? ('原价 ' + K.esc(d.orig_text)) : "");
      return '<div title="' + K.esc(d.formula || "") + '" style="display:flex;flex-direction:column;gap:1px;line-height:1.35">' +
        '<span style="' + st + '">' + K.esc(rateTxt || "—") + "</span>" +
        (sub ? '<span style="font-size:11px;color:var(--muted-foreground)">' + sub + "</span>" : "") + "</div>";
    }
    function apply() {
      if (state.applying) return;
      var items = state.items;
      if (!items || !items.length || location.pathname !== "/usage-logs/common") return;
      state.applying = true;
      try {
        Array.prototype.slice.call(document.querySelectorAll("table")).forEach(function (tbl) {
          var headRow = tbl.querySelector("thead tr");
          if (!headRow) return;
          var qth = headRow.querySelector('th[data-column-id="quota"]');
          if (!qth) return;
          var rows = Array.prototype.slice.call(tbl.querySelectorAll("tbody tr"));
          if (!rows.length || rows.length !== items.length) return;
          if (!headRow.querySelector('th[data-column-id="relay_discount"]')) {
            var th = qth.cloneNode(false);
            th.setAttribute("data-column-id", "relay_discount");
            th.style.width = "168px";
            th.title = "折扣 = 实付 ÷ 官方原价（按模型广场官方价）；鼠标悬停查看计算式，详情见左侧「折扣验算」";
            var dv = document.createElement("div"); dv.textContent = "折扣";
            th.appendChild(dv);
            qth.parentNode.insertBefore(th, qth.nextSibling);
          }
          rows.forEach(function (tr, i) {
            var qtd = tr.querySelector('td[data-column-id="quota"]');
            if (!qtd) return;
            var it = items[i] || {};
            var d = it._discount || null;
            if (!tr.querySelector('td[data-column-id="relay_discount"]')) {
              var td = qtd.cloneNode(false);
              td.setAttribute("data-column-id", "relay_discount");
              td.innerHTML = discountCell(d);
              qtd.parentNode.insertBefore(td, qtd.nextSibling);
            }
            var ttd = tr.querySelector('td[data-column-id="prompt_tokens"]');
            if (ttd && d && d.usage_text) {
              var txt = (ttd.innerText || "").trim();
              if (!txt || txt === "-" || txt === "—") {
                var parts = d.usage_text.split(" · ");
                ttd.innerHTML = '<div class="flex flex-col gap-0.5"><span class="font-mono text-xs font-medium tabular-nums">' + K.esc(parts[0]) + "</span>" +
                  (parts.length > 1 ? '<span style="font-size:11px;color:var(--muted-foreground)">' + K.esc(parts.slice(1).join(" · ")) + "</span>" : "") + "</div>";
              }
            }
          });
        });
      } catch (e) { /* 注入失败不影响页面 */ }
      state.applying = false;
    }
    function scheduleApply() {
      clearTimeout(state.timer);
      state.timer = setTimeout(apply, 80);
    }
    try {
      new MutationObserver(function () { if (!state.applying) scheduleApply(); }).observe(document.documentElement, { childList: true, subtree: true });
    } catch (e) { }
    window.addEventListener("popstate", scheduleApply);
    var lastPath = location.pathname;
    setInterval(function () {
      if (location.pathname !== lastPath) { lastPath = location.pathname; scheduleApply(); }
      else if (location.pathname === "/usage-logs/common") apply();
    }, 1000);
    window.__relayDiscountApply = apply;
  })();

  K.hooks.push(sideNav, headerNav, frameSync);
  K.schedule();
})();
