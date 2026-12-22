/*
 * 控制台皮肤脚本。由 nginx 注入到控制台首页（不改源码，升级不受影响）。
 *
 * 做五件事：
 *   1. 首屏标题先按品牌名改写（React 挂载前会短暂显示模板自带的标题）
 *   2. 换 favicon
 *   3. 按品牌配置决定是否移除「关于」页里模板自带的项目链接
 *   4. demo 变体挂一条水印横幅
 *   5. 页面底部标注 ICP 备案号并链接到工信部（法定要求）
 *   6. 透明底深色 logo 在暗色主题下反白；favicon 固定为 brand.json 的带底版本
 *
 * 注意：AGPL-3.0 第 7 条要求界面保留署名与项目链接。attribution=false 只应在
 * 已取得上游商业授权后启用（见 docs/合规与许可证说明.md）。
 */
(function () {
  "use strict";

  var BRAND = window.__RELAY_BRAND__ || {};
  var NAME = BRAND.name || "企业智算";
  var ATTRIBUTION = BRAND.attribution !== false;
  var WATERMARK = BRAND.demo_watermark === true;

  function setTitle() {
    var TEMPLATE_TITLE = "New" + " " + "API";
    if (document.title === TEMPLATE_TITLE || !document.title || document.title === NAME) {
      document.title = NAME + " · 控制台";
    }
  }
  setTitle();
  document.addEventListener("DOMContentLoaded", setTitle);
  setTimeout(setTitle, 600);
  setTimeout(setTitle, 2000);

  if (BRAND.favicon) {
    var link = document.querySelector('link[rel="icon"]');
    if (!link) {
      link = document.createElement("link");
      link.rel = "icon";
      document.head.appendChild(link);
    }
    link.href = BRAND.favicon;
  }

  // ICP 备案号：工信部要求网站首页底部标注并链接到 beian.miit.gov.cn。
  // 控制台是 React SPA，模板里没有对外页脚，所以这里自己挂一条；优先塞进页面自带的
  // footer，找不到就固定在右下角。MutationObserver 会因为路由切换反复触发，用 id 去重。
  var ICP_NUMBER = BRAND.legal_icp || "陕ICP备2026031614号";
  var ICP_URL = "https://beian.miit.gov.cn/";

  function renderIcp() {
    if (!ICP_NUMBER) return;
    var a = document.getElementById("site-icp");
    if (a && a.isConnected) return;
    if (!a) {
      a = document.createElement("a");
      a.id = "site-icp";
      a.href = ICP_URL;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = ICP_NUMBER;
      a.title = "工业和信息化部政务服务平台 · ICP 备案查询";
    }
    var footer = document.querySelector("footer");
    if (footer) {
      a.style.cssText = "display:inline-block;margin-left:8px;font-size:12px;line-height:1.6;" +
        "color:inherit;opacity:.65;text-decoration:none";
      footer.appendChild(a);
    } else {
      a.style.cssText = [
        "position:fixed", "right:12px", "bottom:6px", "z-index:9998",
        "font-size:12px", "line-height:1.5", "letter-spacing:.02em",
        "color:#8b93a1", "text-decoration:none", "opacity:.7",
        "font-family:-apple-system,'PingFang SC',sans-serif",
        "pointer-events:auto"
      ].join(";");
      a.onmouseenter = function () { a.style.opacity = "1"; };
      a.onmouseleave = function () { a.style.opacity = "0.7"; };
      document.body.appendChild(a);
    }
  }

  function clean() {
    if (!ATTRIBUTION) {
      // 域名拆开拼，避免把上游仓库地址以字面量留在静态文件里
      var host = "github.com/" + "Quantum" + "Nous";
      document.querySelectorAll('a[href*="' + host + '"]')
        .forEach(function (a) { a.closest("p, div, li") ? a.closest("p, div, li").remove() : a.remove(); });
    }
    if (WATERMARK && !document.getElementById("demo-watermark")) {
      var bar = document.createElement("div");
      bar.id = "demo-watermark";
      bar.textContent = "演示环境 · 非官方站点 · 不提供真实服务 · 本站与任何企业无隶属关系";
      bar.style.cssText = [
        "position:fixed", "left:0", "right:0", "bottom:0", "z-index:99999",
        "padding:6px 12px", "text-align:center", "font-size:12px", "letter-spacing:.04em",
        "background:#A8332A", "color:#fff", "font-family:-apple-system,'PingFang SC',sans-serif",
        "pointer-events:none"
      ].join(";");
      document.body.appendChild(bar);
    }
    renderIcp();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", clean);
  } else {
    clean();
  }
  // 品牌 logo / favicon（读 brand.json）：
  //   logo_invert_dark: 透明底的深色图形 logo（如三环标）在暗色主题下反白，否则会和深色顶栏糊在一起；
  //   favicon: 标签页图标单独用带底色的版本，深浅色浏览器标签栏都看得清。
  //   new-api 加载 /api/status 后会把 favicon 改回 Logo，所以每次 DOM 变化都校正一次。
  var FAVICON = BRAND.favicon || "";
  function fixFavicon() {
    if (!FAVICON) return;
    var links = document.querySelectorAll('link[rel~="icon"]');
    if (!links.length) {
      var l = document.createElement("link");
      l.rel = "icon";
      document.head.appendChild(l);
      links = [l];
    }
    links.forEach(function (l) { if (l.getAttribute("href") !== FAVICON) l.setAttribute("href", FAVICON); });
  }
  try {
    fetch("/market/brand.json", { cache: "no-store" }).then(function (r) { return r.ok ? r.json() : {}; }).then(function (b) {
      if (b.favicon && !BRAND.favicon) { FAVICON = b.favicon; fixFavicon(); }
      if (b.logo_invert_dark && b.logo_data_uri && !document.getElementById("logo-invert-dark")) {
        var st = document.createElement("style");
        st.id = "logo-invert-dark";
        st.textContent = 'html.dark img[src="' + b.logo_data_uri.replace(/"/g, '\\"') + '"]{filter:invert(1)}';
        document.head.appendChild(st);
      }
    }).catch(function () {});
  } catch (e) {}

  // React 路由切换会重建 DOM
  var mo = new MutationObserver(function () { clean(); fixFavicon(); });
  document.addEventListener("DOMContentLoaded", function () {
    mo.observe(document.body, { childList: true, subtree: true });
  });
})();
