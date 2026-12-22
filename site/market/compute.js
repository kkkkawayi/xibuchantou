/* 算力页脚本：报价渲染、顾问联系方式、咨询表单、主题/语言跟随宿主。所有动态文本都转义后再写入。 */
(function () {
  "use strict";
  var EN = {
    "算力服务": "Compute Services", "联系我们": "Contact", "解决方案": "Solutions", "服务优势": "Why us", "最新报价": "Latest prices", "获取方案": "Get a plan",
    "专业算力服务 · 稳定交付": "Professional compute · reliable delivery", "算力": "Compute, ", "一站式": "one-stop",
    "从 GPU 算力租赁到整机设备采购，按需匹配配置、周期与预算。价格透明、响应迅速，为 AI 训练、推理与创新业务提供可靠支撑。":
      "From GPU rental to full-server purchase, matched to your configuration, term and budget. Transparent prices and fast response for AI training, inference and new products.",
    "填写咨询表单": "Request a quote", "查看今日报价": "Today's prices", "灵活租赁": "Flexible rental", "设备采购": "Hardware purchase", "专业选型": "Expert sizing", "快速响应": "Fast response",
    "最新行情报价": "Latest market quote", "今日已核对": "Checked today", "最近核对": "Last checked", "实时行情会有波动，最终价格以顾问确认为准": "Market prices move; the advisor confirms the final price",
    "租赁配置": "rental configs", "设备选择": "hardware options", "八卡整机租赁低至": "8-GPU server rental from", "行情透明": "Transparent",
    "高性能算力": "High performance", "灵活配置": "Flexible configs", "价格透明": "Transparent pricing", "专业支持": "Expert support",
    "算力租赁 & 设备行情报价单": "GPU rental & hardware price list", "覆盖主流 NVIDIA 与国产算力配置。可根据训练规模、推理并发和项目周期，为您匹配更合适的方案。":
      "Mainstream NVIDIA and domestic accelerators. We match a plan to your training scale, inference concurrency and project term.",
    "算力租赁报价": "GPU rental", "设备采购报价": "Hardware purchase", "型号": "Model", "显存": "Memory", "规格": "Spec", "价格（元/月）": "Price (CNY/month)", "价格（元）": "Price (CNY)", "价格": "Price",
    "报价加载中…": "Loading prices…", "报价暂时无法加载，请联系顾问获取最新价格。": "Prices are unavailable right now — please contact an advisor.",
    "注：市场行情实时变化，页面报价仅供参考，实际价格与库存请联系顾问确认。": "Note: market prices change in real time. Prices here are for reference; contact an advisor for final price and stock.",
    "联系顾问": "Contact an advisor", "不止提供算力，更提供可落地的方案": "Not just compute — a plan you can ship", "从需求沟通、配置选择到资源交付，全程由专业顾问协助，让采购更简单、项目更高效。":
      "From requirements to configuration and delivery, an advisor helps the whole way.",
    "高性能资源": "High-performance resources", "主流 GPU 型号与优质设备，满足训练、微调、推理等多种 AI 场景。": "Mainstream GPUs and quality hardware for training, fine-tuning and inference.",
    "多种显存、配置与周期可选，可根据业务节奏快速调整算力规模。": "Choose memory, configuration and term; scale with your business.",
    "持续更新市场行情，报价结构清晰，帮助您更准确地规划项目预算。": "Prices updated daily with a clear structure for budgeting.",
    "专业服务": "Expert service", "专属顾问快速响应，从算力选型到交付使用，为项目稳定运行护航。": "A dedicated advisor from sizing to delivery.",
    "告诉我们您的需求，获取专属算力方案": "Tell us what you need and get a tailored compute plan", "短期算力租赁、长期资源规划或整机采购，均可快速匹配配置、库存与实时价格。":
      "Short-term rental, long-term planning or full-server purchase — matched to configuration, stock and live prices.",
    "实时库存": "Live stock", "配置建议": "Sizing advice", "项目报价": "Project quote", "直接联系顾问": "Talk to an advisor", "联系电话": "Phone", "算力顾问": "Advisor",
    "复制电话": "Copy number", "扫码添加客服": "Scan to add us", "获取实时库存、报价与配置建议": "Live stock, quotes and sizing advice", "微信扫码咨询": "WeChat",
    "联系客服": "Support", "电话咨询": "Call us", "获取专属算力方案": "Get a tailored plan", "留下联系方式，算力顾问会尽快与您联系。": "Leave your contact and an advisor will reach out soon.",
    "称呼": "Name", "公司 / 单位": "Company", "需求类型": "Request type", "算力租赁": "GPU rental", "方案咨询": "Consulting", "需求描述": "Details",
    "提交咨询": "Submit", "提交成功": "Submitted", "顾问会在工作时间内尽快联系您。": "An advisor will contact you during business hours.", "完成": "Done",
    "已复制联系电话": "Number copied", "请填写称呼和联系电话": "Please enter your name and phone", "联系电话格式不正确": "Invalid phone number", "提交中…": "Submitting…",
    "提交失败，请稍后再试或直接电话联系": "Submit failed — try again later or call us",
    "八卡整机": "8-GPU server", "8 卡整机": "8-GPU server", "推荐": "Pick"
  };
  var lang = "zh", data = null, brand = {};
  function t(s) { return lang === "en" ? (EN[s] || s) : s; }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function $(s) { return document.querySelector(s); }
  function getJSON(u) { return fetch(u, { cache: "no-cache", credentials: "omit" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }); }

  // 价格：≥1 万写成「1.3 万」，否则千分位；英文写成 ¥13,000
  function price(v, monthly) {
    var s;
    if (lang === "en") s = "¥" + Number(v).toLocaleString("en-US");
    else if (v >= 10000) s = String(Math.round(v / 100) / 100).replace(/\.0+$/, "") + " 万";
    else s = Number(v).toLocaleString("zh-CN");
    return s + (monthly ? (lang === "en" ? " / mo" : " / 月") : "");
  }
  function dateText(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || "");
    if (!m) return "—";
    return lang === "en" ? new Date(+m[1], +m[2] - 1, +m[3]).toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric" })
      : m[1] + " 年 " + (+m[2]) + " 月 " + (+m[3]) + " 日";
  }
  function bjToday() { return new Date(Date.now() + 8 * 3600e3).toISOString().slice(0, 10); }

  function applyText() {
    document.documentElement.lang = lang === "en" ? "en" : "zh-CN";
    document.querySelectorAll("[data-t]").forEach(function (el) {
      if (!el.hasAttribute("data-zh")) el.setAttribute("data-zh", el.getAttribute("data-t") || el.textContent.trim());
      var k = el.getAttribute("data-zh");
      if (k === "brandName") return;
      el.textContent = t(k);
    });
    var ta = document.querySelector("textarea[name=message]");
    if (ta) ta.placeholder = lang === "en" ? "e.g. 8× H20 141G, 6 months, LLM inference" : "例如：8 卡 H20 141G，租期 6 个月，用于大模型推理";
  }
  function rows(list, monthly) {
    if (!list || !list.length) return '<tr class="empty-row"><td colspan="4">' + esc(t(data ? "报价暂时无法加载，请联系顾问获取最新价格。" : "报价加载中…")) + "</td></tr>";
    return list.map(function (r) {
      return '<tr><td data-label="' + esc(t("型号")) + '"><span class="gpu-name">' + esc(r.model) + "</span>" + (r.recommended ? '<span class="recommended">' + esc(t("推荐")) + "</span>" : "") +
        '</td><td data-label="' + esc(t("显存")) + '"><span class="memory-pill">' + esc(r.memory) + '</span></td><td data-label="' + esc(t("规格")) + '">' + esc(t(r.spec)) +
        '</td><td data-label="' + esc(t("价格")) + '"><span class="price">' + esc(price(r.price, monthly)) + "</span></td></tr>";
    }).join("");
  }
  function render() {
    applyText();
    var name = brand.name || "西枢词元";
    $("[data-t=brandName]").textContent = lang === "en" ? name + " " + t("算力服务") : name + "算力服务";
    document.title = lang === "en" ? "Compute — " + name : "算力一站式解决方案 - " + name;
    var rental = (data && data.rental) || [], device = (data && data.device) || [];
    $("#rental-body").innerHTML = rows(rental, true);
    $("#device-body").innerHTML = rows(device, false);
    $("#rental-count").textContent = data ? rental.length + (lang === "en" ? "" : " 款") : "—";
    $("#device-count").textContent = data ? device.length + (lang === "en" ? "" : " 款") : "—";
    $("#rental-sub").textContent = data ? rental.length + (lang === "en" ? " configs · CNY/month" : " 款配置 · 元/月") : "";
    $("#device-sub").textContent = data ? device.length + (lang === "en" ? " servers · full price" : " 款设备 · 整机价") : "";
    var eight = rental.filter(function (r) { return /八卡|8\s*卡/.test(r.spec); });
    var low = (eight.length ? eight : rental).reduce(function (m, r) { return m == null || r.price < m ? r.price : m; }, null);
    $("#lowest").innerHTML = low == null ? "—" : "¥" + esc(Number(low).toLocaleString(lang === "en" ? "en-US" : "zh-CN")) + " <em>" + (lang === "en" ? "/ mo" : "/ 月") + "</em>";
    var d = data && data.date;
    $("#card-date").textContent = dateText(d);
    // 日期是本站每天核对上游行情的日期（价格本身可能多日未变），所以写「已核对」而不是「已更新」
    $("#update-chip").textContent = t(d && d === bjToday() ? "今日已核对" : "最近核对");
    $("#pricing-date").textContent = d ? dateText(d) + (lang === "en" ? " checked · synced daily" : " 核对 · 每日自动同步") : "—";
    var ct = (brand.about_page && brand.about_page.contact) || {}, st = (data && data.contact) || {};
    var phone = st.phone || ct.phone || "", advisor = st.advisor || (lang === "en" ? "Compute advisor" : "专属算力顾问");
    var digits = phone.replace(/[^\d+]/g, "");
    $("#phone-text").textContent = phone || "—";
    $("#advisor-text").textContent = advisor;
    ["#tel-link", "#mobile-tel"].forEach(function (s) { var a = $(s); if (digits) a.href = "tel:" + digits; });
    $("#copy-phone").setAttribute("data-phone", phone);
    var qr = st.wechat_qr || ct.wechat_qr || "";
    $("#qr-side").hidden = !qr;
    if (qr && $("#qr-img").getAttribute("src") !== qr) $("#qr-img").src = qr;
    if (st.wechat_caption || ct.wechat_caption) $("#qr-caption").textContent = st.wechat_caption || ct.wechat_caption;
    $("#footer-text").textContent = "© " + new Date().getFullYear() + " " + name + (lang === "en" ? " Compute · Professional compute for your AI business" : "算力服务 · 专业算力服务，为您的 AI 业务保驾护航");
  }

  function toast(msg) {
    var n = document.createElement("div"); n.className = "toast"; n.textContent = msg; document.body.appendChild(n);
    setTimeout(function () { n.remove(); }, 1800);
  }
  $("#copy-phone").addEventListener("click", function () {
    var p = this.getAttribute("data-phone") || "", st = $("#copy-status");
    if (!p) return;
    var ok = function () { st.textContent = t("已复制联系电话"); toast(t("已复制联系电话")); };
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(p).then(ok, function () { st.textContent = (lang === "en" ? "Phone: " : "联系电话：") + p; });
    else st.textContent = (lang === "en" ? "Phone: " : "联系电话：") + p;
  });
  // 页内锚点：在 iframe 里平滑滚动；品牌回顶部
  document.addEventListener("click", function (e) {
    var a = e.target.closest("a[href^='#']");
    if (a) { var el = document.querySelector(a.getAttribute("href")); if (el) { e.preventDefault(); el.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" }); } return; }
    if (e.target.closest("[data-top]")) window.scrollTo({ top: 0, behavior: "smooth" });
    if (e.target.closest("[data-form]")) { e.preventDefault(); openForm(); }
    if (e.target.closest("[data-close]") || e.target === $("#lead-modal")) closeForm();
  });

  // 咨询表单
  var lastFocus = null;
  function modal(on) { try { window.parent !== window && window.parent.postMessage({ relayModal: !!on }, "*"); } catch (er) { /* 忽略 */ } }
  function openForm() {
    lastFocus = document.activeElement;
    $("#lead-fields").hidden = false; $("#lead-done").hidden = true; $("#form-msg").textContent = "";
    $("#lead-modal").hidden = false; modal(true);
    setTimeout(function () { $("#lead-form [name=name]").focus(); }, 30);
  }
  function closeForm() { if ($("#lead-modal").hidden) return; $("#lead-modal").hidden = true; modal(false); if (lastFocus) lastFocus.focus(); }
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeForm(); });
  $("#lead-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var f = e.target, msg = $("#form-msg"), btn = $("#lead-submit");
    var body = { name: f.name.value.trim(), phone: f.phone.value.trim(), company: f.company.value.trim(), kind: f.kind.value, message: f.message.value.trim(), website: f.website.value, lang: lang };
    if (!body.name || !body.phone) { msg.textContent = t("请填写称呼和联系电话"); return; }
    if (!/^[+\d][\d\s\-()]{5,24}$/.test(body.phone)) { msg.textContent = t("联系电话格式不正确"); return; }
    btn.disabled = true; btn.textContent = t("提交中…"); msg.textContent = "";
    fetch("/public/compute/lead", { method: "POST", headers: { "Content-Type": "application/json" }, credentials: "omit", body: JSON.stringify(body) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { if (!r.ok || !j.success) throw new Error(j.message || ""); }); })
      .then(function () { $("#lead-fields").hidden = true; $("#lead-done").hidden = false; f.reset(); })
      .catch(function (er) { msg.textContent = er.message || t("提交失败，请稍后再试或直接电话联系"); })
      .then(function () { btn.disabled = false; btn.textContent = t("提交咨询"); });
  });

  // 主题 / 语言：宿主 postMessage {themeMode, lang}；单独打开时跟随系统
  function setTheme(mode) {
    var dark = mode === "dark" || (mode === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.classList.toggle("dark", !!dark);
  }
  var qs = new URLSearchParams(location.search);
  setTheme(qs.get("theme") || "system");
  try { var l0 = qs.get("lang") || localStorage.getItem("i18nextLng") || navigator.language; lang = /^en/i.test(l0 || "") ? "en" : "zh"; } catch (er) { /* 忽略 */ }
  window.addEventListener("message", function (e) {
    var d = e.data; if (!d || typeof d !== "object") return;
    if (d.themeMode) setTheme(d.themeMode);
    if (d.lang) { var l = /^en/i.test(d.lang) ? "en" : "zh"; if (l !== lang) { lang = l; render(); } }
    if (d.closeSheet) closeForm();
    if (d.scrollTo && document.getElementById(d.scrollTo)) document.getElementById(d.scrollTo).scrollIntoView();
  });
  render();
  Promise.all([getJSON("/public/compute"), getJSON("/market/brand.json")]).then(function (res) {
    var c = res[0];
    data = c && c.success && c.data ? c.data : (c && c.rental ? c : null);
    brand = res[1] || {};
    if (!data) data = { rental: [], device: [] };      // 取不到就不显示价格（不回落上游原价）
    render();
  });
  try { window.parent !== window && window.parent.postMessage({ relayFrameReady: "compute" }, "*"); } catch (er) { /* 忽略 */ }
})();
