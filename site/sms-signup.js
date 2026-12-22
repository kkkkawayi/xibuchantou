/* 注册 / 登录页改造（配合 deploy/sms/app.py）：
 * 注册：顶部一个「手机号或邮箱」输入框 + 统一的「获取验证码」，再设置密码；不用填用户名——用户名就是手机号或邮箱。
 *       隐藏原生用户名栏；提交时把 phone+sms_code 或 email+email_code 塞进 /api/user/register 请求体，由 sms 服务校验并定用户名。
 * 登录：账号栏改成「手机号或邮箱」。
 * 后端 SMS_REQUIRED=0 时 /sms/config 返回 required=false，本脚本什么都不做。 */
(function () {
  "use strict";
  var PHONE = /^1[3-9]\d{9}$/, EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
  // 原生「发送验证码」按钮（outline 款）的类名，原生页面里找不到同款时用
  var BTN = "group/button inline-flex shrink-0 items-center justify-center rounded-lg border bg-clip-padding text-sm font-medium whitespace-nowrap transition-all outline-none select-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 active:not-aria-[haspopup]:translate-y-px disabled:pointer-events-none disabled:opacity-50 border-border bg-background hover:bg-muted hover:text-foreground dark:border-input dark:bg-input/30 dark:hover:bg-input/50 h-8 gap-1.5 px-2.5";
  var st = { id: "", code: "", until: {}, required: null, interval: 60, ttl: 300, timer: 0 };
  var REG = /\/api\/user\/register(?:\?|$)/;

  function kind(v) {
    v = (v || "").trim();
    if (PHONE.test(v)) return "phone";
    if (EMAIL.test(v)) return "email";
    return "";
  }

  function addFields(url, body) {
    if (!st.required || !REG.test(String(url || "")) || typeof body !== "string") return body;
    try {
      var d = JSON.parse(body);
      if (!d || typeof d !== "object") return body;
      var v = st.id.trim(), k = kind(v);
      delete d.email; delete d.verification_code;
      if (k === "phone") { d.phone = v; d.sms_code = st.code; d.username = v; }
      else if (k === "email") { d.email = v; d.email_code = st.code; d.username = v; }
      return JSON.stringify(d);
    } catch (e) {
      return body;
    }
  }

  // new-api 用 axios（XHR）发注册；fetch 也兜一下
  var xOpen = XMLHttpRequest.prototype.open, xSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, url) {
    this.__smsPost = String(m || "").toUpperCase() === "POST" ? String(url || "") : "";
    return xOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (body) {
    if (this.__smsPost) body = addFields(this.__smsPost, body);
    return xSend.call(this, body);
  };
  var nFetch = window.fetch;
  window.fetch = function (input, init) {
    try {
      var url = typeof input === "string" ? input : (input && input.url) || "";
      if (init && String(init.method || "").toUpperCase() === "POST" && typeof init.body === "string") {
        var b = addFields(url, init.body);
        if (b !== init.body) init = Object.assign({}, init, { body: b });
      }
    } catch (e) { /* 不影响原请求 */ }
    return nFetch.call(this, input, init);
  };

  function config() {
    if (st.required !== null) return Promise.resolve(st.required);
    if (st.loading) return st.loading;
    st.loading = nFetch.call(window, "/sms/config", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : {}; })
      .then(function (j) { st.required = !!j.required; st.interval = j.interval || 60; st.ttl = j.ttl || 300; return st.required; })
      .catch(function () { st.required = false; return false; });
    return st.loading;
  }

  // React 受控输入框：走原型 setter + input 事件，表单状态才会跟着变
  function setNative(input, v) {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, v);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text) n.textContent = text;
    return n;
  }

  // 只改文字节点，不动 React 的节点结构
  function relabel(label, text) {
    if (!label) return;
    var w = document.createTreeWalker(label, NodeFilter.SHOW_TEXT), n;
    while ((n = w.nextNode())) {
      if (n.nodeValue.trim()) { if (n.nodeValue !== text) n.nodeValue = text; return; }
    }
  }

  function mountSignIn() {
    var u = document.querySelector('form input[name="username"]');
    if (!u || u.getAttribute("data-relay-ph") === "1") return;
    config().then(function (on) {
      if (!on || !u.isConnected) return;
      u.setAttribute("data-relay-ph", "1");
      u.placeholder = "手机号或邮箱";
      var item = u.closest('[data-slot="form-item"]');
      relabel(item && item.querySelector("label"), "手机号或邮箱");
    });
  }

  function hideNative(form, item, user) {
    item.style.display = "none";
    // 用户名是原生必填项：先填个占位值让原生校验通过，真正的用户名由 sms 服务按手机号 / 邮箱定
    if (!user.value) setNative(user, "u" + String(Date.now()).slice(-8));
    // new-api 的邮箱验证应已关掉；万一没关，原生邮箱栏也藏起来，免得要填两遍
    var email = form.querySelector('input[name="email"]');
    var eItem = email && email.closest('[data-slot="form-item"]');
    if (eItem) {
      eItem.style.display = "none";
      var next = eItem.nextElementSibling;
      if (next && !next.hasAttribute("data-relay-sms") && next.querySelector("input") && next.querySelector("button")) next.style.display = "none";
    }
  }

  function mountSignUp() {
    var form = document.querySelector("form");
    var user = form && form.querySelector('input[name="username"]');
    var item = user && user.closest('[data-slot="form-item"]');
    if (!item) return;
    if (form.querySelector("[data-relay-sms]")) { hideNative(form, item, user); return; }   // React 重渲染后再藏一次
    config().then(function (on) {
      if (!on || form.querySelector("[data-relay-sms]") || !item.isConnected) return;
      hideNative(form, item, user);

      var labelCls = (item.querySelector("label") || {}).className || "text-sm font-medium";
      var inputCls = user.className;
      var nativeBtn = form.querySelector('[data-slot="button"]:not([type="submit"]):not([aria-label])');
      var btnCls = nativeBtn && /border-border/.test(nativeBtn.className) ? nativeBtn.className : BTN;

      var box = el("div", item.className || "grid gap-2");
      box.setAttribute("data-relay-sms", "id");
      var label = el("label", labelCls, "手机号或邮箱");
      label.setAttribute("for", "relay-sms-id");
      var id = el("input", inputCls);
      id.id = "relay-sms-id";
      id.type = "text";
      id.placeholder = "请输入手机号或邮箱";
      id.autocomplete = "username";
      id.maxLength = 100;
      id.value = st.id;
      box.appendChild(label); box.appendChild(id);

      var row = el("div", "flex items-end gap-2");
      row.setAttribute("data-relay-sms", "row");
      var wrap = el("div", "flex-1");
      var code = el("input", inputCls);
      code.id = "relay-sms-code";
      code.placeholder = "验证码";
      code.autocomplete = "one-time-code";
      code.inputMode = "numeric";
      code.maxLength = 6;
      code.value = st.code;
      var btn = el("button", btnCls, "获取验证码");
      btn.type = "button";
      wrap.appendChild(code); row.appendChild(wrap); row.appendChild(btn);

      var msg = el("p", "text-muted-foreground text-xs", "手机号或邮箱就是你的登录账号，不用另设用户名");
      msg.setAttribute("data-relay-sms", "msg");

      function say(text, bad) {
        msg.textContent = text;
        msg.className = bad ? "text-sm text-destructive" : "text-sm text-muted-foreground";
      }
      function tick() {
        clearTimeout(st.timer);
        var left = Math.ceil(((st.until[st.id.trim()] || 0) - Date.now()) / 1000);
        if (left > 0) {
          btn.disabled = true;
          btn.textContent = left + " 秒后重发";
          st.timer = setTimeout(tick, 1000);
        } else {
          btn.disabled = false;
          btn.textContent = "获取验证码";
        }
      }

      id.addEventListener("input", function () { st.id = id.value.trim(); tick(); });
      code.addEventListener("input", function () {
        st.code = code.value.replace(/\D/g, "").slice(0, 6);
        if (code.value !== st.code) code.value = st.code;
      });
      btn.addEventListener("click", function () {
        var v = st.id.trim(), k = kind(v);
        if (!k) { say("请输入 11 位中国大陆手机号或正确的邮箱", true); id.focus(); return; }
        btn.disabled = true;
        btn.textContent = "发送中…";
        var body = {}; body[k] = v;
        nFetch.call(window, "/sms/send", {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body)
        }).then(function (r) {
          return r.json().catch(function () { return { success: false, message: r.status === 429 || r.status === 503 ? "操作太频繁，请稍后再试" : "发送失败，请稍后再试" }; });
        }).then(function (j) {
          if (j.success) {
            say((k === "phone" ? "短信" : "邮件") + "验证码已发送，" + Math.round(st.ttl / 60) + " 分钟内有效" + (k === "email" ? "（没收到请看垃圾箱）" : ""), false);
            st.until[v] = Date.now() + (j.interval || st.interval) * 1000;
            code.focus();
          } else {
            say(j.message || "发送失败，请稍后再试", true);
            var s = /(\d+)\s*秒/.exec(j.message || "");
            st.until[v] = s ? Date.now() + s[1] * 1000 : 0;
          }
          tick();
        }).catch(function () {
          say("网络异常，请稍后再试", true);
          btn.disabled = false;
          btn.textContent = "获取验证码";
        });
      });

      item.parentNode.insertBefore(box, item);
      item.parentNode.insertBefore(row, item);
      item.parentNode.insertBefore(msg, item);
      tick();
    });
  }

  function mount() {
    var p = location.pathname.replace(/\/+$/, "");
    if (p === "/sign-up") mountSignUp();
    else if (p === "/sign-in" || p === "/login") mountSignIn();
  }

  var queued = false;
  function schedule() {
    if (queued) return;
    queued = true;
    requestAnimationFrame(function () { queued = false; mount(); });
  }
  function start() {
    new MutationObserver(schedule).observe(document.body, { childList: true, subtree: true });
    schedule();
  }
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
