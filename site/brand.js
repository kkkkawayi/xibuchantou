/*
 * 品牌运行时：把 brand.json 里的配置应用到页面上。
 *
 * 目的：轮播图、客服微信、主题色这类东西，改 JSON 就生效，不用改 HTML/CSS。
 *
 * 约定（页面里放这些钩子，脚本自动填）：
 *   [data-brand-name]   文本替换成品牌名
 *   #carousel           有则渲染轮播（brand.json 的 carousel 数组）
 *   [data-wechat]       有则渲染客服微信
 *   [data-console-link] href 换成 brand.json 的 console_url
 *   :root 上的 --brand-accent 会同时写入 --accent / --bronze / --indigo 三个变量，
 *   因为三套模板用的强调色变量名不同。
 */
(function () {
  "use strict";

  // 页面在 /brands/<slug>/ 下，配置文件就在同目录，直接相对取，不用猜根路径
  var m = location.pathname.match(/\/brands\/([^/]+)\//);
  var url = m ? "brand.json" : "/brands/" + (document.documentElement.dataset.brand || "") + "/brand.json";

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c];
    });
  }

  function applyTheme(cfg) {
    var accent = cfg && cfg.theme && cfg.theme.accent;
    if (!accent) return;
    var vars = ["--brand-accent", "--accent", "--bronze", "--indigo"];
    vars.forEach(function (v) {
      document.documentElement.style.setProperty(v, accent);
    });
  }

  function applyText(cfg) {
    var map = {
      "[data-brand-tagline]": cfg.tagline,
      "[data-brand-footer]": cfg.footer_html,
      "[data-brand-icp]": cfg.legal_icp
    };
    Object.keys(map).forEach(function (sel) {
      if (!map[sel]) return;
      document.querySelectorAll(sel).forEach(function (el) { el.textContent = map[sel]; });
    });
  }

  function applyName(cfg) {
    if (!cfg.name) return;
    document.querySelectorAll("[data-brand-name]").forEach(function (el) {
      el.textContent = cfg.name;
    });
    // 标题整体重写：在旧标题前拼接会出现「新名 · 旧名 · …」
    document.title = cfg.name + (cfg.tagline ? " · " + cfg.tagline : "");
  }

  function renderCarousel(cfg) {
    var box = document.getElementById("carousel");
    if (!box || !cfg.carousel || !cfg.carousel.length) return;
    var i = 0;
    box.innerHTML = cfg.carousel.map(function (s, idx) {
      return '<figure class="slide' + (idx === 0 ? " is-on" : "") + '">' +
        (s.image ? '<img src="' + esc(s.image) + '" alt="' + esc(s.title || "") + '" loading="lazy">' : "") +
        '<figcaption><strong>' + esc(s.title || "") + '</strong>' +
        (s.text ? "<span>" + esc(s.text) + "</span>" : "") + "</figcaption></figure>";
    }).join("");
    var slides = box.querySelectorAll(".slide");
    if (slides.length < 2) return;
    setInterval(function () {
      slides[i].classList.remove("is-on");
      i = (i + 1) % slides.length;
      slides[i].classList.add("is-on");
    }, 5000);
  }

  function applyLinks(cfg) {
    // 「控制台」按钮指向本实例的控制台（install.sh / enable_https.sh 写入 console_url）
    var u = cfg.console_url;
    if (!u || !/^https?:\/\//.test(u)) return;
    document.querySelectorAll("[data-console-link]").forEach(function (a) { a.setAttribute("href", u); });
  }

  // 控制台首屏脚本有 1MB 多（压缩后），小带宽服务器上第一次打开要十几秒。访客停在营销页时，
  // 趁空闲把它预取进浏览器缓存（www 与 api 同站，缓存共用），点「控制台」时只需协商一下（304）。
  function prefetchConsole(cfg) {
    var u = cfg.console_url;
    var conn = navigator.connection || {};
    if (!u || conn.saveData || /2g/.test(conn.effectiveType || "")) return;
    var origin;
    try { origin = new URL(u, location.href).origin; } catch (e) { return; }
    var go = function () {
      fetch("/console-entry.json", { cache: "no-cache" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (m) {
          (m && m.assets || []).forEach(function (p) {
            if (!/^\/static\/[\w\/.-]+\.(js|css)$/.test(p)) return;
            var l = document.createElement("link");
            l.rel = "prefetch";
            l.href = origin + p;
            document.head.appendChild(l);
          });
        })
        .catch(function () {});
    };
    var idle = window.requestIdleCallback || function (f) { setTimeout(f, 1500); };
    if (document.readyState === "complete") idle(go);
    else window.addEventListener("load", function () { idle(go); });
  }

  function renderWechat(cfg) {
    var box = document.querySelector("[data-wechat]");
    if (!box || !cfg.wechat) return;
    box.innerHTML = '<span class="wx-label">客服微信</span><span class="wx-id">' +
      esc(cfg.wechat) + "</span>";
  }

  fetch(url, { cache: "no-store" })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (cfg) {
      if (!cfg) return;
      applyTheme(cfg);
      applyName(cfg);
      applyText(cfg);
      applyLinks(cfg);
      renderCarousel(cfg);
      renderWechat(cfg);
      prefetchConsole(cfg);
    })
    .catch(function () { /* 配置文件读不到就按 HTML 里的静态内容显示 */ });
})();
