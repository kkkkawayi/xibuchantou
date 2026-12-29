/* 扩展控制台页（relay-ext.js 第一次打开时懒加载）。样式沿用控制台已有的 rx-* 卡片/表格与 new-api 类名，亮暗主题跟随宿主。
 * 数据：monitor /public/*（统计、入驻、咨询、快照等）与 new-api 管理接口（快照恢复）。所有动态文本经 esc() 转义。 */
(function () {
  "use strict";
  var K, esc;
  var P = window.__relayPagesImpl = {};

  // ---------------------------------------------------------------- 公共小工具
  function call(method, url, body) {
    var o = { method: method, headers: K.uidHdr(body !== undefined ? { "Content-Type": "application/json" } : {}), cache: "no-store" };
    if (body !== undefined) o.body = JSON.stringify(body);
    return K.api(url, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok || j.success === false) throw new Error(j.message || ("请求失败（" + r.status + "）"));
        return j;
      });
    });
  }
  function num(n) { return Number(n || 0).toLocaleString("zh-CN"); }
  function tok(n) { n = Number(n) || 0; return n >= 1e9 ? (n / 1e9).toFixed(2) + "B" : n >= 1e6 ? (n / 1e6).toFixed(2) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "K" : String(Math.round(n)); }
  function yuan(v, d) { v = Number(v) || 0; return "¥" + v.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: d == null ? (Math.abs(v) >= 100 ? 2 : 4) : d }); }
  function ts(t) { return t ? K.fmtTime(t) : "—"; }
  function head(icon, title, sub, right) { return K.rxHead(icon, title, sub, right); }
  function tabs(items, active, attr) {
    return '<div class="rx-tabs">' + items.map(function (x) { return '<button type="button" class="rx-tab' + (x[0] === active ? " on" : "") + '" ' + (attr || "data-tab") + '="' + esc(x[0]) + '">' + esc(x[1]) + "</button>"; }).join("") + "</div>";
  }
  function table(cols, rows, empty) {
    return '<div class="rx-scroll"><table class="rx-tbl"><thead><tr>' + cols.map(function (c) { return '<th class="' + (c[1] || "") + '">' + esc(c[0]) + "</th>"; }).join("") +
      "</tr></thead><tbody>" + (rows.length ? rows.join("") : '<tr><td colspan="' + cols.length + '" class="rx-empty">' + esc(empty || "暂无数据") + "</td></tr>") + "</tbody></table></div>";
  }
  function td(v, cls) { return '<td class="' + (cls || "") + '">' + v + "</td>"; }
  function stat(label, value, sub) {
    return '<div class="xp-stat"><div class="xp-stat-l">' + esc(label) + '</div><div class="xp-stat-v">' + value + "</div>" + (sub ? '<div class="xp-stat-s">' + sub + "</div>" : "") + "</div>";
  }
  function pill(text, tone) { return '<span class="xp-pill ' + (tone || "") + '">' + esc(text) + "</span>"; }
  function csv(name, rows) {
    var body = rows.map(function (r) {
      return r.map(function (v) {
        var s = v == null ? "" : String(v);
        if (/^[=+\-@\t\r]/.test(s) && !/^-?\d+(\.\d+)?$/.test(s)) s = "'" + s;      // 防 Excel 公式注入（负数放行）
        return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
      }).join(",");
    }).join("\r\n");
    var a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob(["﻿" + body], { type: "text/csv;charset=utf-8" }));
    a.download = name; document.body.appendChild(a); a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  }
  function monthNow() { var d = new Date(Date.now() + 8 * 3600e3); return d.toISOString().slice(0, 7); }
  function frame(root, inner) { return K.rxFrame(root, inner); }
  function mounted(root) { return K.cur().root === root; }
  function fail(el, e) { el.innerHTML = '<div class="rx-empty">' + esc((e && e.message) || "加载失败") + "</div>"; }
  function btn(label, attrs, ghost) { return '<button type="button" class="rx-btn' + (ghost ? " ghost" : "") + '" ' + (attrs || "") + ">" + esc(label) + "</button>"; }
  function sbtn(label, attrs) { return '<button type="button" class="xp-sbtn" ' + (attrs || "") + ">" + esc(label) + "</button>"; }
  function val(form, n) { var el = form.querySelector('[name="' + n + '"]'); return el ? (el.type === "checkbox" ? el.checked : String(el.value || "").trim()) : ""; }
  var catalogP = null;
  function catalog() { if (!catalogP) catalogP = K.nativeFetch("/catalog.json", { cache: "no-cache" }).then(function (r) { return r.json(); }).catch(function () { catalogP = null; return { models: [] }; }); return catalogP; }

  // 补充样式（只用宿主的 CSS 变量，亮暗自动）
  (function () {
    var st = document.createElement("style");
    st.textContent =
      ".xp-stats{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:12px;padding:16px 20px}" +
      ".xp-stat{border:1px solid var(--border);border-radius:12px;padding:12px 14px;background:color-mix(in oklch,var(--muted) 40%,var(--card))}" +
      ".xp-stat-l{font-size:12px;color:var(--muted-foreground)}.xp-stat-v{margin-top:4px;font-size:20px;font-weight:700;font-variant-numeric:tabular-nums}.xp-stat-s{font-size:11px;color:var(--muted-foreground);margin-top:2px}" +
      ".xp-pill{display:inline-flex;align-items:center;height:22px;padding:0 8px;border-radius:999px;font-size:12px;font-weight:600;background:var(--muted);color:var(--muted-foreground)}" +
      ".xp-pill.ok{background:rgba(22,163,74,.12);color:#16a34a}.xp-pill.warn{background:rgba(234,88,12,.12);color:#ea580c}.xp-pill.bad{background:rgba(220,38,38,.12);color:#dc2626}.xp-pill.info{background:rgba(37,99,235,.12);color:#2563eb}" +
      ".dark .xp-pill.info{color:#93c5fd}.dark .xp-pill.ok{color:#4ade80}" +
      ".xp-sbtn{height:26px;padding:0 10px;border-radius:7px;border:1px solid var(--border);background:var(--card);color:var(--foreground);font-size:12px;cursor:pointer;white-space:nowrap}.xp-sbtn:hover{background:var(--muted)}" +
      ".xp-sbtn.danger{color:#dc2626}.xp-actions{display:flex;gap:6px;flex-wrap:wrap}" +
      ".xp-form{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 18px;padding:18px 20px}.xp-form .full{grid-column:1/-1}" +
      ".xp-form label{display:flex;flex-direction:column;gap:6px;font-size:13px;font-weight:500}.xp-form label em{color:#dc2626;font-style:normal}" +
      ".xp-form textarea,.xp-form select{width:100%;padding:8px 12px;border-radius:10px;border:1px solid transparent;background:var(--muted);color:var(--foreground);font-size:14px;outline:none}" +
      ".xp-form textarea{min-height:80px;resize:vertical}.xp-form textarea:focus,.xp-form select:focus{border-color:#3b82f6;background:var(--card)}" +
      ".xp-checks{display:flex;flex-wrap:wrap;gap:8px}.xp-check{display:inline-flex!important;flex-direction:row!important;align-items:center;gap:6px!important;height:32px;padding:0 12px;border:1px solid var(--border);border-radius:8px;cursor:pointer;font-weight:400!important}" +
      ".xp-check input{accent-color:#2563eb}.xp-msg{min-height:18px;font-size:13px;color:#dc2626}.xp-msg.ok{color:#16a34a}" +
      ".xp-sub{padding:12px 20px 0;font-size:13px;color:var(--muted-foreground);line-height:1.7}.xp-wrapcell{white-space:normal!important;min-width:220px;max-width:420px;line-height:1.5}" +
      ".xp-heat{overflow-x:auto;padding:16px 20px}.xp-heat table{border-collapse:separate;border-spacing:2px;font-size:11px}.xp-heat th{font-weight:500;color:var(--muted-foreground);padding:0 4px;white-space:nowrap}" +
      ".xp-heat td.c{width:18px;min-width:18px;height:18px;border-radius:3px}.xp-heat td.n{white-space:nowrap;padding-right:8px;max-width:220px;overflow:hidden;text-overflow:ellipsis}" +
      ".xp-legend{display:flex;align-items:center;gap:8px;padding:0 20px 16px;font-size:12px;color:var(--muted-foreground)}.xp-legend i{display:inline-block;width:14px;height:14px;border-radius:3px}" +
      ".xp-chart{padding:8px 20px 4px}.xp-chart svg{display:block;width:100%;height:150px}" +
      ".xp-pick{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:6px;max-height:420px;overflow:auto;padding:12px 20px}" +
      ".xp-pick label{display:flex;align-items:center;gap:8px;padding:6px 10px;border:1px solid var(--border);border-radius:8px;font-size:13px;cursor:pointer}.xp-pick label.on{border-color:#3b82f6;background:rgba(59,130,246,.06)}" +
      "@media (max-width:768px){.xp-form{grid-template-columns:minmax(0,1fr)}.xp-stats{grid-template-columns:repeat(2,minmax(0,1fr));padding:12px}}";
    document.head.appendChild(st);
  })();

  // ================================================================ 账单导出（对账单 / 计费汇总）
  P.statement = function (root, kit) {
    K = kit; esc = K.esc;
    var month = monthNow(), tab = "day", data = null, allBusy = false;
    var AGG = { day: ["by_day", "按日", "日期"], week: ["by_week", "按周", "周"], month: ["by_month", "按月", "月份"], model: ["by_model", "按模型", "模型"], token: ["by_token", "按令牌", "令牌"] };
    var c = frame(root, '<div class="rx-card">' + head("bill", "账单导出", "按月/按周/按日对账，导出对账单与计费汇总（CSV，Excel 可直接打开）。每笔都标明官方原价、折扣与实付金额",
      '<div class="xp-actions"><input type="month" class="rx-input" style="width:160px;height:36px" data-month value="' + month + '">' + btn("全部时间", "data-month-all") + btn("导出对账单", "data-exp-all") + btn("导出全部账单", "data-exp-full") + btn("导出当前汇总", "data-exp-cur", true) + "</div>") +
      '<div data-body>' + K.loading() + "</div></div>");
    function load() {
      c.querySelector("[data-body]").innerHTML = '<div class="rx-empty">加载中…</div>';
      call("GET", "/public/user/statement?month=" + month).then(function (j) {
        if (!mounted(root)) return;
        data = j.data;
        if (tab === "month" && !data.by_month) tab = "day";
        draw();
      }).catch(function (e) { fail(c.querySelector("[data-body]"), e); });
    }
    function aggRow(x, labelCol) {
      var hasOrig = x.orig_cost > 0;
      return "<tr>" + td(esc(x.key || "（未命名）")) + td(num(x.calls), "r") + td(num(x.prompt_tokens), "r") + td(num(x.completion_tokens), "r") +
        td(hasOrig ? yuan(x.orig_cost) : "—", "r") +
        td(hasOrig ? '<b style="color:#ea580c">' + esc(x.discount_label || "—") + "</b>" : "—", "r") +
        td(yuan(x.cost), "r") + td(hasOrig ? yuan(x.saved) : "—", "r") +
        td(x.unpriced_cost > 0 ? yuan(x.unpriced_cost) : "—", "r") + "</tr>";
    }
    function draw() {
      var t = data.total, rows;
      var cols = [[AGG[tab] ? AGG[tab][2] : ""], ["调用次数", "r"], ["输入 tokens", "r"], ["输出 tokens", "r"], ["官方原价", "r"], ["折扣", "r"], ["实付金额", "r"], ["节省", "r"], ["未匹配官方价", "r"]];
      var TST = { SUCCESS: "成功", FAILURE: "失败", IN_PROGRESS: "生成中", QUEUED: "排队中", SUBMITTED: "排队中", NOT_START: "排队中" };
      if (tab === "task") {
        cols = [["提交时间"], ["本站任务 ID"], ["官方任务 ID"], ["模型"], ["状态"], ["官方原价", "r"], ["折扣", "r"], ["实扣", "r"], ["节省", "r"]];
        rows = (data.tasks || []).map(function (x) {
          var hasOrig = x.orig_cost > 0;
          return "<tr>" + td(ts(x.submit_time)) + td('<code style="font-size:12px">' + esc(x.task_id) + "</code>") + td(x.upstream_task_id ? '<code style="font-size:12px">' + esc(x.upstream_task_id) + "</code>" : "—") +
            td(esc(x.model)) + td(esc(TST[x.status] || x.status)) +
            td(hasOrig ? yuan(x.orig_cost) : "—", "r") +
            td(hasOrig ? '<b style="color:#ea580c">' + esc(x.discount_label || "—") + "</b>" : "—", "r") +
            td(yuan(x.cost), "r") + td(hasOrig ? yuan(x.saved) : "—", "r") + "</tr>";
        });
      } else if (tab === "topup") {
        cols = [["订单号"], ["支付方式"], ["到账时间"], ["金额", "r"]];
        rows = data.topups.map(function (x) { return "<tr>" + td(esc(x.trade_no)) + td(esc(x.method || "—")) + td(ts(x.time)) + td(yuan(x.money, 2), "r") + "</tr>"; });
      } else {
        var key = AGG[tab] ? AGG[tab][0] : "by_day";
        rows = (data[key] || []).map(function (x) { return aggRow(x); });
      }
      var tabDefs = [["day", "按日"], ["week", "按周"]];
      if (data.by_month) tabDefs.push(["month", "按月"]);
      tabDefs = tabDefs.concat([["model", "按模型"], ["token", "按令牌"], ["task", "视频任务"], ["topup", "充值记录"]]);
      var hasOrig = t.orig_cost > 0;
      var unNames = (data.unpriced || []).slice(0, 4).map(function (x) { return x.key; }).join("、");
      var note = '<div class="rx-sub" style="margin-top:10px">折扣 = 实付 ÷ 官方原价（官方价取模型广场，多笔按实付加权）；节省 = 官方原价 − 对应实付。' +
        (t.unpriced_calls ? '另有 ' + num(t.unpriced_calls) + ' 笔共 ' + yuan(t.unpriced_cost) + ' 暂无法匹配官方价' + (unNames ? '（' + esc(unNames) + ((data.unpriced || []).length > 4 ? ' 等' : '') + '）' : '') + '，列在「未匹配官方价」，不计入官方原价、折扣与节省。' : '') + '</div>';
      c.querySelector("[data-body]").innerHTML = '<div class="xp-stats">' + stat("调用次数", num(t.calls)) + stat("输入 tokens", tok(t.prompt_tokens)) + stat("输出 tokens", tok(t.completion_tokens)) +
        stat("实付金额", yuan(t.cost)) + stat("官方原价", hasOrig ? yuan(t.orig_cost) : "—") + stat("折扣", hasOrig ? t.discount_label : "—") +
        stat("节省", hasOrig ? yuan(t.saved) : "—") + stat("充值金额", yuan(t.topup, 2)) + '</div><div class="rx-tools">' + tabs(tabDefs, tab) +
        '<span class="rx-sub" style="margin-left:auto">' + esc(data.month === "all" ? "全部时间" : data.month) + "（北京时间）</span></div>" + note + table(cols, rows, "所选时间没有记录");
    }
    var taskHead = ["提交时间", "完成时间", "本站任务ID", "官方任务ID", "模型", "状态", "官方原价(元)", "折扣", "实扣(元)", "节省(元)"];
    function taskRows(d) {
      return (d.tasks || []).map(function (x) {
        return [ts(x.submit_time), x.finish_time ? ts(x.finish_time) : "", x.task_id, x.upstream_task_id || "", x.model, x.status,
          x.orig_cost > 0 ? x.orig_cost : "", x.orig_cost > 0 ? x.discount_label : "", x.cost, x.orig_cost > 0 ? x.saved : ""];
      });
    }
    function sect(d, title, key) {
      return [[title], ["", "调用次数", "输入tokens", "输出tokens", "官方原价(元)", "折扣", "实付金额(元)", "节省(元)", "未匹配官方价实付(元)"]].concat((d[key] || []).map(function (x) {
        var hasOrig = x.orig_cost > 0;
        return [x.key, x.calls, x.prompt_tokens, x.completion_tokens, hasOrig ? x.orig_cost : "", hasOrig ? x.discount_label : "", x.cost, hasOrig ? x.saved : "", x.unpriced_cost > 0 ? x.unpriced_cost : ""];
      })).concat([[]]);
    }
    function monthSect(d) {
      return [["按月"], ["月份", "调用次数", "输入tokens", "输出tokens", "官方原价(元)", "折扣", "实付金额(元)", "节省(元)", "未匹配官方价实付(元)", "充值金额(元)"]].concat((d.by_month || []).map(function (x) {
        var hasOrig = x.orig_cost > 0;
        return [x.key, x.calls, x.prompt_tokens, x.completion_tokens, hasOrig ? x.orig_cost : "", hasOrig ? x.discount_label : "", x.cost, hasOrig ? x.saved : "", x.unpriced_cost > 0 ? x.unpriced_cost : "", x.topup];
      })).concat([[]]);
    }
    function topupRows(d) {
      return (d.topups || []).map(function (x) { return [x.trade_no, x.method, ts(x.time), x.money]; });
    }
    function statementRows(d) {
      var me = K.getMe() || {}, rows = [["对账单", d.month === "all" ? "全部" : d.month], ["账号", me.username || ""]];
      if (d.range && d.range.length === 2) rows.push(["时间范围", d.range[0] + " 至 " + d.range[1]]);
      var hasOrig = d.total.orig_cost > 0;
      rows = rows.concat([["调用次数", d.total.calls], ["官方原价(元)", hasOrig ? d.total.orig_cost : ""], ["折扣", hasOrig ? d.total.discount_label : ""],
        ["实付金额(元)", d.total.cost], ["节省(元)", hasOrig ? d.total.saved : ""], ["充值金额(元)", d.total.topup],
        ["说明", "折扣 = 实付 ÷ 官方原价（官方价取模型广场，多笔按实付加权）；无官方价的记录不计入折扣/节省"], []]);
      if (d.unpriced_calls) rows.splice(rows.length - 1, 0, ["未计入折扣笔数/金额(元)", d.unpriced_calls, d.unpriced_cost],
        ["未计入折扣的模型", (d.unpriced || []).map(function (x) { return x.key + "(" + x.calls + "笔," + x.cost + "元)"; }).join("；")]);
      if (d.by_month && d.by_month.length) rows = rows.concat(monthSect(d));
      if (d.by_week && d.by_week.length) rows = rows.concat(sect(d, "按周", "by_week"));
      return rows.concat(sect(d, "按日", "by_day")).concat(sect(d, "按模型", "by_model")).concat(sect(d, "按令牌", "by_token"))
        .concat([["视频任务"], taskHead]).concat(taskRows(d)).concat([[]])
        .concat([["充值记录"], ["订单号", "支付方式", "到账时间", "金额(元)"]]).concat(topupRows(d));
    }
    c.addEventListener("click", function (e) {
      var tb = e.target.closest("[data-tab]");
      if (tb && data) { tab = tb.getAttribute("data-tab"); draw(); return; }
      if (e.target.closest("[data-exp-full]")) {
        var fb = e.target.closest("[data-exp-full]");
        if (allBusy) return;
        allBusy = true; fb.disabled = true;
        call("GET", "/public/user/statement?month=all").then(function (j) { csv("对账单-全部.csv", statementRows(j.data)); })
          .catch(function (er) { if (K.toast) K.toast(er.message || "导出失败"); })
          .then(function () { allBusy = false; fb.disabled = false; });
        return;
      }
      if (!data) return;
      if (e.target.closest("[data-exp-all]")) {
        csv("对账单-" + data.month + ".csv", statementRows(data));
      }
      if (e.target.closest("[data-exp-cur]")) {
        if (tab === "task") csv("视频任务-" + data.month + ".csv", [taskHead].concat(taskRows(data)));
        else if (tab === "topup") csv("充值记录-" + data.month + ".csv", [["订单号", "支付方式", "到账时间", "金额(元)"]].concat(topupRows(data)));
        else if (tab === "month") {
          csv("计费汇总-按月-" + data.month + ".csv", monthSect(data).slice(1, -1));
        } else {
          var m = AGG[tab] || AGG.day;
          csv("计费汇总-" + m[1] + "-" + data.month + ".csv", sect(data, m[2], m[0]).slice(1, -1));
        }
      }
    });
    c.addEventListener("change", function (e) {
      if (e.target.hasAttribute("data-month") && /^\d{4}-\d{2}$/.test(e.target.value)) { month = e.target.value; load(); }
    });
    c.addEventListener("click", function (e) {
      if (e.target.closest("[data-month-all]")) {
        month = "all";
        var mi = c.querySelector("input[data-month]"); if (mi) mi.value = "";
        load();
      }
    });
    load();
  };

  // ================================================================ 供应商入驻（提供算力）
  var TYPES = [["llm", "大语言模型"], ["vision", "视觉模型"], ["multimodal", "多模态模型"], ["image", "图片"], ["video", "视频"], ["audio", "音频"], ["tool", "AI工具API"], ["gpu", "GPU 算力"], ["other", "其他"]];
  var MODES = [["token", "按Token计费"], ["times", "按次计费"], ["monthly", "包月"], ["custom", "定制化报价"]];
  var APP_ST = { pending: ["审核中", "warn"], approved: ["已通过", "ok"], rejected: ["未通过", "bad"] };
  P["supplier-apply"] = function (root, kit) {
    K = kit; esc = K.esc;
    var me = K.getMe() || {};
    var c = frame(root, '<div class="rx-card">' + head("users", "供应商入驻", "提供模型 API 或 GPU 算力资源，与平台合作分发。提交后由平台审核并与您联系") +
      '<form class="xp-form" data-form novalidate>' +
      '<label>公司名称 <em>*</em><input class="rx-input" name="company" maxlength="80"></label><label>联系人 <em>*</em><input class="rx-input" name="contact" maxlength="40" value="' + esc(me.display_name || "") + '"></label>' +
      '<label>联系电话 <em>*</em><input class="rx-input" name="phone" maxlength="30" inputmode="tel"></label><label>邮箱<input class="rx-input" name="email" maxlength="80" value="' + esc(me.email || "") + '"></label>' +
      '<label class="full">核心服务类型 <em>*</em><div class="xp-checks">' + TYPES.map(function (t) { return '<label class="xp-check"><input type="checkbox" name="t_' + t[0] + '">' + esc(t[1]) + "</label>"; }).join("") + "</div></label>" +
      '<label class="full">支持的模型<textarea name="models" maxlength="800" placeholder="每行一个，例如：deepseek-v4-flash、qwen3.8-max、8×H20 141G"></textarea></label>' +
      '<label>API 接口地址<input class="rx-input" name="api_base" maxlength="200" placeholder="https://"></label>' +
      '<label>定价模式<select name="pricing_mode">' + MODES.map(function (m) { return '<option value="' + m[0] + '">' + esc(m[1]) + "</option>"; }).join("") + "</select></label>" +
      '<label class="full">供给能力<input class="rx-input" name="capacity" maxlength="300" placeholder="例如：TPM 500 万、并发 200、可用 GPU 64 卡"></label>' +
      '<label class="full">补充说明<textarea name="note" maxlength="1000" placeholder="流式/结构化输出/多模态支持、故障计费规则、参考单价等"></textarea></label>' +
      '<label class="xp-check full" style="justify-self:start"><input type="checkbox" name="agree">我承诺提交的信息真实有效，并同意平台审核</label>' +
      '<div class="full" style="display:flex;align-items:center;gap:12px">' + btn("提交申请", 'type="submit" data-submit').replace('type="button" ', "") + '<span class="xp-msg" data-msg></span></div></form></div>' +
      '<div class="rx-card"><div class="rx-sec">我的申请</div><div data-my>' + '<div class="rx-empty">加载中…</div></div></div>');
    function my() {
      call("GET", "/public/supplier/my").then(function (j) {
        if (!mounted(root)) return;
        var types = j.data.types || {}, modes = j.data.modes || {};
        c.querySelector("[data-my]").innerHTML = table([["提交时间"], ["公司"], ["联系人"], ["服务类型"], ["定价"], ["状态"], ["审核意见"]], (j.data.items || []).map(function (a) {
          var s = APP_ST[a.status] || [a.status, ""];
          return "<tr>" + td(ts(a.created_at)) + td(esc(a.company)) + td(esc(a.contact) + " " + esc(a.phone)) + td(esc((a.service_types || "").split(",").map(function (k) { return types[k] || k; }).join("、")), "xp-wrapcell") +
            td(esc(modes[a.pricing_mode] || a.pricing_mode)) + td(pill(s[0], s[1])) + td(esc(a.review_note || "—"), "xp-wrapcell") + "</tr>";
        }), "还没有提交过申请");
      }).catch(function (e) { fail(c.querySelector("[data-my]"), e); });
    }
    c.querySelector("[data-form]").addEventListener("submit", function (e) {
      e.preventDefault();
      var f = e.target, msg = c.querySelector("[data-msg]"), b = c.querySelector("[data-submit]");
      var body = { company: val(f, "company"), contact: val(f, "contact"), phone: val(f, "phone"), email: val(f, "email"), models: val(f, "models"), api_base: val(f, "api_base"),
        pricing_mode: val(f, "pricing_mode"), capacity: val(f, "capacity"), note: val(f, "note"), agree: val(f, "agree"),
        service_types: TYPES.filter(function (t) { return val(f, "t_" + t[0]); }).map(function (t) { return t[0]; }) };
      if (!body.company || !body.contact || !body.phone) { msg.className = "xp-msg"; msg.textContent = "请填写公司名称、联系人和联系电话"; return; }
      if (!body.service_types.length) { msg.className = "xp-msg"; msg.textContent = "请至少选择一项核心服务类型"; return; }
      if (!body.agree) { msg.className = "xp-msg"; msg.textContent = "请勾选信息真实性承诺"; return; }
      b.disabled = true;
      call("POST", "/public/supplier/apply", body).then(function () { msg.className = "xp-msg ok"; msg.textContent = "已提交，平台审核后会与您联系"; f.reset(); my(); })
        .catch(function (er) { msg.className = "xp-msg"; msg.textContent = er.message; }).then(function () { b.disabled = false; });
    });
    my();
  };

  // ================================================================ 报价管理（代理分销：给客户出报价单）
  P.quotes = function (root, kit) {
    K = kit; esc = K.esc;
    var items = [], models = [];
    var c = frame(root, '<div class="rx-card">' + head("bill", "报价管理", "按模板给客户出具报价单：设默认折扣与单个模型折扣，导出 CSV", btn("新建模板", "data-new")) +
      '<div class="rx-note" style="margin:0 20px 14px">报价单用于对外报价；客户实际扣费按平台价格。如需给客户实际折扣，请联系平台管理员设置分组倍率。</div><div data-list>' + '<div class="rx-empty">加载中…</div></div></div>' +
      '<div class="rx-card" data-preview hidden></div>');
    function load() {
      Promise.all([call("GET", "/public/quotes"), catalog()]).then(function (r) {
        if (!mounted(root)) return;
        items = r[0].data.items || []; models = (r[1] && r[1].models) || [];
        c.querySelector("[data-list]").innerHTML = table([["模板名称"], ["默认折扣", "r"], ["单独设置的模型", "r"], ["备注"], ["更新时间"], ["操作"]], items.map(function (q) {
          return "<tr>" + td("<b>" + esc(q.name) + "</b>") + td(zhe(q.discount), "r") + td(Object.keys(q.overrides || {}).length, "r") + td(esc(q.note || "—"), "xp-wrapcell") + td(ts(q.updated_at)) +
            td('<div class="xp-actions">' + sbtn("预览", 'data-pv="' + q.id + '"') + sbtn("导出报价单", 'data-ex="' + q.id + '"') + sbtn("编辑", 'data-ed="' + q.id + '"') + sbtn("删除", 'class="xp-sbtn danger" data-del="' + q.id + '"') + "</div>") + "</tr>";
        }), "还没有报价模板，点右上角「新建模板」");
      }).catch(function (e) { fail(c.querySelector("[data-list]"), e); });
    }
    function zhe(d) { d = Number(d) || 1; return d === 1 ? "原价" : (Math.round(d * 1000) / 100) + " 折"; }
    function lines(q) {
      var out = [];
      models.forEach(function (m) {
        var r = (m.routes || [])[0]; if (!r) return;
        var d = (q.overrides || {})[m.name] != null ? q.overrides[m.name] : q.discount;
        (r.prices || []).forEach(function (p) { out.push([m.name, m.vendor || "", ({ text: "文本", image: "图片", video: "视频", audio: "音频" })[m.category] || m.category || "", p[0], r.unit || "", p[1], zhe(d), Math.round(p[1] * d * 10000) / 10000]); });
      });
      return out;
    }
    function find(id) { return items.filter(function (q) { return String(q.id) === String(id); })[0]; }
    function edit(q) {
      q = q || { name: "", discount: 1, overrides: {}, note: "" };
      var ov = Object.keys(q.overrides || {}).map(function (k) { return k + "=" + Math.round(q.overrides[k] * 100); }).join("\n");
      var d = K.dialog(q.id ? "编辑报价模板" : "新建报价模板",
        K.field("模板名称", "name", q.name, { required: true, max: 40 }) + K.field("默认折扣（%，90 = 九折，100 = 原价）", "discount", Math.round((q.discount || 1) * 100), { type: "number" }) +
        K.field("单独设置的模型（每行「模型名=折扣%」）", "overrides", ov, { textarea: true, max: 6000 }) + K.field("备注", "note", q.note || "", { max: 300 }) + '<div class="xp-msg" data-m></div>',
        K.btn("outline", "md", "取消", " data-close") + K.btn("primary", "md", "保存", " data-ok"));
      d.querySelector("[data-ok]").addEventListener("click", function () {
        var g = function (n) { return (d.querySelector('[name="' + n + '"]').value || "").trim(); };
        var o = {};
        g("overrides").split(/\n+/).forEach(function (ln) { var m = /^\s*([^=]+?)\s*=\s*(\d+(?:\.\d+)?)\s*%?\s*$/.exec(ln); if (m) o[m[1]] = Number(m[2]) / 100; });
        call("POST", "/public/quotes", { id: q.id, name: g("name"), discount: Number(g("discount") || 100) / 100, overrides: o, note: g("note") })
          .then(function () { K.closeDialog(); K.toast("已保存"); load(); }).catch(function (e) { d.querySelector("[data-m]").textContent = e.message; });
      });
    }
    c.addEventListener("click", function (e) {
      var t = e.target.closest("button"); if (!t) return;
      if (t.hasAttribute("data-new")) return edit();
      var q;
      if ((q = find(t.getAttribute("data-ed")))) return edit(q);
      if ((q = find(t.getAttribute("data-del")))) { if (window.confirm("删除报价模板「" + q.name + "」？")) call("POST", "/public/quotes", { action: "delete", id: q.id }).then(load); return; }
      if ((q = find(t.getAttribute("data-ex")))) return csv("报价单-" + q.name + ".csv", [["模型", "厂商", "类型", "价格项", "计价单位", "平台价(元)", "折扣", "报价(元)"]].concat(lines(q)));
      if ((q = find(t.getAttribute("data-pv")))) {
        var pv = c.querySelector("[data-preview]"); pv.hidden = false;
        pv.innerHTML = '<div class="rx-sec">报价预览：' + esc(q.name) + "</div>" + table([["模型"], ["厂商"], ["价格项"], ["计价单位"], ["平台价", "r"], ["折扣", "r"], ["报价", "r"]],
          lines(q).slice(0, 400).map(function (l) { return "<tr>" + td(esc(l[0])) + td(esc(l[1])) + td(esc(l[3])) + td(esc(l[4])) + td(yuan(l[5]), "r") + td(esc(l[6]), "r") + td("<b>" + yuan(l[7]) + "</b>", "r") + "</tr>"; }));
        pv.scrollIntoView({ behavior: "smooth" });
      }
    });
    load();
  };

  // ================================================================ 入驻审批（管理员）
  P["supplier-apps"] = function (root, kit) {
    K = kit; esc = K.esc;
    var filter = "pending", data = null;
    var c = frame(root, '<div class="rx-card">' + head("users", "入驻审批", "「提供算力 / 供应商入驻」提交的合作申请。通过后请在「供应商管理」接入其渠道") + '<div data-body><div class="rx-empty">加载中…</div></div></div>');
    function load() { call("GET", "/public/admin/supplier-apps").then(function (j) { if (!mounted(root)) return; data = j.data; draw(); }).catch(function (e) { fail(c.querySelector("[data-body]"), e); }); }
    function draw() {
      var list = (data.items || []).filter(function (a) { return filter === "all" || a.status === filter; }), types = data.types || {}, modes = data.modes || {};
      var n = function (s) { return (data.items || []).filter(function (a) { return s === "all" || a.status === s; }).length; };
      c.querySelector("[data-body]").innerHTML = '<div class="rx-tools">' + tabs([["pending", "待审核 " + n("pending")], ["approved", "已通过 " + n("approved")], ["rejected", "未通过 " + n("rejected")], ["all", "全部 " + n("all")]], filter) + "</div>" +
        table([["提交时间"], ["申请账号"], ["公司 / 联系人"], ["服务类型"], ["模型与能力"], ["接口 / 定价"], ["状态"], ["操作"]], list.map(function (a) {
          var s = APP_ST[a.status] || [a.status, ""];
          return "<tr>" + td(ts(a.created_at)) + td(esc(a.username) + '<div class="rx-sub">#' + a.user_id + "</div>") +
            td("<b>" + esc(a.company) + "</b><div class=\"rx-sub\">" + esc(a.contact) + " · " + esc(a.phone) + (a.email ? " · " + esc(a.email) : "") + "</div>", "xp-wrapcell") +
            td(esc((a.service_types || "").split(",").map(function (k) { return types[k] || k; }).join("、")), "xp-wrapcell") +
            td(esc(a.models || "—") + (a.capacity ? '<div class="rx-sub">' + esc(a.capacity) + "</div>" : "") + (a.note ? '<div class="rx-sub">' + esc(a.note) + "</div>" : ""), "xp-wrapcell") +
            td(esc(a.api_base || "—") + '<div class="rx-sub">' + esc(modes[a.pricing_mode] || a.pricing_mode || "") + "</div>", "xp-wrapcell") +
            td(pill(s[0], s[1]) + (a.review_note ? '<div class="rx-sub">' + esc(a.review_note) + "</div>" : "") + (a.reviewed_by ? '<div class="rx-sub">' + esc(a.reviewed_by) + " " + ts(a.reviewed_at) + "</div>" : "")) +
            td('<div class="xp-actions">' + (a.status !== "approved" ? sbtn("通过", 'data-st="approved" data-id="' + a.id + '"') : "") + (a.status !== "rejected" ? sbtn("驳回", 'class="xp-sbtn danger" data-st="rejected" data-id="' + a.id + '"') : "") + "</div>") + "</tr>";
        }), "没有申请");
    }
    c.addEventListener("click", function (e) {
      var tb = e.target.closest("[data-tab]"); if (tb) { filter = tb.getAttribute("data-tab"); draw(); return; }
      var b = e.target.closest("[data-st]"); if (!b) return;
      var stv = b.getAttribute("data-st"), id = +b.getAttribute("data-id");
      var d = K.dialog(stv === "approved" ? "通过申请" : "驳回申请", K.field(stv === "approved" ? "审核意见（可选，申请人可见）" : "驳回原因（申请人可见）", "note", "", { textarea: true, max: 500 }),
        K.btn("outline", "md", "取消", " data-close") + K.btn("primary", "md", "确定", " data-ok"));
      d.querySelector("[data-ok]").addEventListener("click", function () {
        call("POST", "/public/admin/supplier-app", { id: id, status: stv, review_note: d.querySelector("[name=note]").value }).then(function () { K.closeDialog(); load(); }).catch(function (er) { K.toast(er.message, "error"); });
      });
    });
    load();
  };

  // ================================================================ 算力咨询（管理员）：算力页设置 + 咨询线索
  var LEAD_ST = { new: ["待跟进", "warn"], contacted: ["已联系", "info"], won: ["已成交", "ok"], invalid: ["无效", ""] };
  var KIND = { rental: "算力租赁", device: "设备采购", plan: "方案咨询" };
  P["compute-leads"] = function (root, kit) {
    K = kit; esc = K.esc;
    var filter = "all", leads = null;
    var c = frame(root, '<div class="rx-card" data-set><div class="rx-empty">加载中…</div></div><div class="rx-card">' +
      head("users", "咨询线索", "算力页「填写咨询表单」提交的客户需求（配置了企业微信告警群时会同时推送）", btn("导出 CSV", "data-exp", true)) + '<div data-leads><div class="rx-empty">加载中…</div></div></div>');
    function settings(j) {
      var s = j.settings || {}, sync = j.sync || {}, pub = j.public || {};
      var ch = (sync.changes || []).map(function (x) { return esc(x.model + " " + x.memory) + "：" + yuan(x.from, 0) + " → " + yuan(x.to, 0); }).join("；");
      c.querySelector("[data-set]").innerHTML = head("coins", "算力页设置", "顶栏「算力」页的报价来自上游行情，每天 04:25 自动同步；这里可设加价与顾问联系方式",
        '<a class="rx-btn ghost" href="/#compute">预览算力页</a>') +
        '<div class="xp-stats">' + stat("最近同步", sync.synced_at ? ts(sync.synced_at) : "未同步") + stat("租赁配置", (pub.rental || []).length + " 款") + stat("设备选择", (pub.device || []).length + " 款") +
        stat("上游标注日期", esc(sync.source_date || "—")) + stat("最近价格变动", esc(sync.price_changed_at || "—")) + "</div>" +
        (ch ? '<div class="xp-sub">本次同步价格变动：' + ch + "</div>" : "") +
        '<form class="xp-form" data-sf><label class="xp-check full" style="justify-self:start"><input type="checkbox" name="enabled"' + (s.enabled !== false ? " checked" : "") + '>在顶栏显示「算力」页</label>' +
        '<label>加价倍率（1 = 与上游一致）<input class="rx-input" name="markup" type="number" step="0.01" min="0.5" max="5" value="' + esc(s.markup || 1) + '"></label>' +
        '<label>算力顾问称呼<input class="rx-input" name="advisor" maxlength="30" value="' + esc(s.advisor || "") + '" placeholder="留空显示「专属算力顾问」"></label>' +
        '<label>联系电话<input class="rx-input" name="phone" maxlength="30" value="' + esc(s.phone || "") + '" placeholder="留空用「关于」页的电话"></label>' +
        '<label>微信二维码图片地址<input class="rx-input" name="wechat_qr" maxlength="300" value="' + esc(s.wechat_qr || "") + '" placeholder="留空用「关于」页的二维码"></label>' +
        '<label class="full">二维码说明<input class="rx-input" name="wechat_caption" maxlength="40" value="' + esc(s.wechat_caption || "") + '" placeholder="获取实时库存、报价与配置建议"></label>' +
        '<div class="full" style="display:flex;gap:12px;align-items:center">' + btn("保存设置", "data-save") + '<span class="xp-msg" data-m></span></div></form>';
    }
    function loadSet() { call("GET", "/public/admin/compute/settings").then(function (j) { if (mounted(root)) settings(j.data); }).catch(function (e) { fail(c.querySelector("[data-set]"), e); }); }
    function loadLeads() { call("GET", "/public/admin/compute/leads").then(function (j) { if (!mounted(root)) return; leads = j.data; draw(); }).catch(function (e) { fail(c.querySelector("[data-leads]"), e); }); }
    function draw() {
      var cnt = leads.counts || {}, all = leads.items || [];
      var list = all.filter(function (l) { return filter === "all" || l.status === filter; });
      c.querySelector("[data-leads]").innerHTML = '<div class="rx-tools">' + tabs([["all", "全部 " + all.length]].concat(Object.keys(LEAD_ST).map(function (k) { return [k, LEAD_ST[k][0] + " " + (cnt[k] || 0)]; })), filter) + "</div>" +
        table([["提交时间"], ["称呼"], ["联系电话"], ["公司"], ["类型"], ["需求描述"], ["状态"], ["跟进备注"], ["操作"]], list.map(function (l) {
          var s = LEAD_ST[l.status] || [l.status, ""];
          return "<tr>" + td(ts(l.created_at)) + td(esc(l.name)) + td('<a href="tel:' + esc(l.phone.replace(/[^\d+]/g, "")) + '">' + esc(l.phone) + "</a>") + td(esc(l.company || "—")) + td(esc(KIND[l.kind] || l.kind)) +
            td(esc(l.message || "—"), "xp-wrapcell") + td(pill(s[0], s[1])) + td(esc(l.note || "—") + (l.handled_by ? '<div class="rx-sub">' + esc(l.handled_by) + " " + ts(l.handled_at) + "</div>" : ""), "xp-wrapcell") +
            td(sbtn("跟进", 'data-follow="' + l.id + '"')) + "</tr>";
        }), "还没有咨询");
    }
    c.addEventListener("click", function (e) {
      if (e.target.closest("[data-save]")) {
        e.preventDefault();
        var f = c.querySelector("[data-sf]");
        call("POST", "/public/admin/compute/settings", { enabled: val(f, "enabled"), markup: Number(val(f, "markup") || 1), advisor: val(f, "advisor"), phone: val(f, "phone"), wechat_qr: val(f, "wechat_qr"), wechat_caption: val(f, "wechat_caption") })
          .then(function (j) { settings(j.data); var m = c.querySelector("[data-m]"); m.className = "xp-msg ok"; m.textContent = "已保存，算力页刷新后生效"; })
          .catch(function (er) { var m = c.querySelector("[data-m]"); m.className = "xp-msg"; m.textContent = er.message; });
        return;
      }
      var tb = e.target.closest("[data-tab]"); if (tb && leads) { filter = tb.getAttribute("data-tab"); draw(); return; }
      if (e.target.closest("[data-exp]") && leads) {
        csv("算力咨询线索.csv", [["提交时间", "称呼", "联系电话", "公司", "类型", "需求描述", "状态", "跟进备注", "跟进人"]].concat((leads.items || []).map(function (l) {
          return [ts(l.created_at), l.name, l.phone, l.company, KIND[l.kind] || l.kind, l.message, (LEAD_ST[l.status] || [l.status])[0], l.note, l.handled_by];
        })));
        return;
      }
      var fb = e.target.closest("[data-follow]"); if (!fb || !leads) return;
      var l = (leads.items || []).filter(function (x) { return String(x.id) === fb.getAttribute("data-follow"); })[0]; if (!l) return;
      var d = K.dialog("跟进：" + l.name + " " + l.phone, '<label class="flex flex-col gap-1.5"><span class="' + K.C.label + '">状态</span><select name="status" class="' + K.C.input + '">' +
        Object.keys(LEAD_ST).map(function (k) { return '<option value="' + k + '"' + (k === l.status ? " selected" : "") + ">" + LEAD_ST[k][0] + "</option>"; }).join("") + "</select></label>" +
        K.field("跟进备注", "note", l.note || "", { textarea: true, max: 500 }), K.btn("outline", "md", "取消", " data-close") + K.btn("primary", "md", "保存", " data-ok"));
      d.querySelector("[data-ok]").addEventListener("click", function () {
        call("POST", "/public/admin/compute/lead", { id: l.id, status: d.querySelector("[name=status]").value, note: d.querySelector("[name=note]").value }).then(function () { K.closeDialog(); loadLeads(); }).catch(function (er) { K.toast(er.message, "error"); });
      });
    });
    loadSet(); loadLeads();
  };

  // ================================================================ 渠道监测 / 同名模型对比（管理员）
  function rateTone(r) { return r == null ? "" : r >= 98 ? "ok" : r >= 90 ? "warn" : "bad"; }
  P["channel-quality"] = function (root, kit) {
    K = kit; esc = K.esc;
    var hours = 24, view = "channel", q = "", model = "", data = null;
    var c = frame(root, '<div class="rx-card">' + head("bars", "渠道监测", "按渠道统计成功率与耗时；「同名模型对比」看同一模型在各条线路上的表现") + '<div data-body><div class="rx-empty">加载中…</div></div></div>');
    function load() { c.querySelector("[data-body]").innerHTML = '<div class="rx-empty">加载中…</div>'; call("GET", "/public/admin/channel-quality?hours=" + hours).then(function (j) { if (!mounted(root)) return; data = j.data; draw(); }).catch(function (e) { fail(c.querySelector("[data-body]"), e); }); }
    function draw() {
      var chans = data.channels || [], byId = {};
      chans.forEach(function (ch) { byId[ch.id] = ch; });
      var act = chans.filter(function (x) { return x.ok + x.fail > 0; });
      var ok = act.reduce(function (a, x) { return a + x.ok; }, 0), bad = act.reduce(function (a, x) { return a + x.fail; }, 0);
      var tools = '<div class="rx-tools">' + tabs([["6", "6 小时"], ["24", "24 小时"], ["72", "3 天"], ["168", "7 天"]], String(hours), "data-h") + tabs([["channel", "按渠道"], ["model", "同名模型对比"]], view, "data-v") +
        '<input class="rx-input" data-q placeholder="' + (view === "channel" ? "搜索渠道名称 / ID" : "搜索模型") + '" value="' + esc(q) + '" style="margin-left:auto"></div>';
      var stats = '<div class="xp-stats">' + stat("有调用的渠道", act.length + " / " + chans.length) + stat("调用", num(ok + bad)) + stat("整体成功率", ok + bad ? (ok * 100 / (ok + bad)).toFixed(2) + "%" : "—") +
        stat("失败", num(bad)) + stat("成功率低于 90%", act.filter(function (x) { return x.success_rate != null && x.success_rate < 90; }).length + " 个") + "</div>";
      var body;
      if (view === "channel") {
        var list = chans.filter(function (x) { return !q || String(x.name).toLowerCase().indexOf(q) >= 0 || String(x.id) === q; })
          .sort(function (a, b) { return (b.ok + b.fail > 0) - (a.ok + a.fail > 0) || (a.success_rate == null ? 101 : a.success_rate) - (b.success_rate == null ? 101 : b.success_rate) || b.fail - a.fail; });
        body = table([["ID", "r"], ["渠道"], ["状态"], ["调用", "r"], ["失败", "r"], ["成功率", "r"], ["平均耗时", "r"], ["P95 耗时", "r"], ["优先级", "r"], ["最后调用"]], list.slice(0, 400).map(function (x) {
          return "<tr>" + td(x.id, "r") + td(esc(x.name), "xp-wrapcell") + td(pill(x.status === 1 ? "启用" : "停用", x.status === 1 ? "ok" : "")) + td(num(x.ok + x.fail), "r") + td(num(x.fail), "r") +
            td(x.success_rate == null ? "—" : pill(x.success_rate.toFixed(1) + "%", rateTone(x.success_rate)), "r") + td(x.ok ? x.avg_seconds + "s" : "—", "r") + td(x.ok ? x.p95_seconds + "s" : "—", "r") + td(x.priority, "r") + td(ts(x.last_at)) + "</tr>";
        }), "没有渠道");
      } else {
        var names = Object.keys(data.by_model || {}).filter(function (n) { return !q || n.toLowerCase().indexOf(q) >= 0; }).sort(function (a, b) {
          var s = function (n) { return data.by_model[n].reduce(function (t, x) { return t + x.ok + x.fail; }, 0); }; return s(b) - s(a);
        });
        if (!model || names.indexOf(model) < 0) model = names[0] || "";
        var rows = (data.by_model[model] || []).slice().sort(function (a, b) { return b.ok + b.fail - (a.ok + a.fail); });
        body = '<div class="rx-tools"><span class="rx-sub">模型</span><select class="rx-input" data-model style="max-width:320px;height:36px">' + names.map(function (n) { return '<option' + (n === model ? " selected" : "") + ">" + esc(n) + "</option>"; }).join("") + "</select>" +
          '<span class="rx-sub">' + rows.length + " 条线路有调用</span></div>" +
          table([["渠道"], ["状态"], ["调用", "r"], ["失败", "r"], ["成功率", "r"], ["平均耗时", "r"], ["消耗", "r"]], rows.map(function (x) {
            var ch = byId[x.id] || { name: "#" + x.id }, r = x.ok + x.fail ? x.ok * 100 / (x.ok + x.fail) : null;
            return "<tr>" + td(esc(ch.name) + ' <span class="rx-sub">#' + x.id + "</span>", "xp-wrapcell") + td(pill(ch.status === 1 ? "启用" : "停用", ch.status === 1 ? "ok" : "")) + td(num(x.ok + x.fail), "r") + td(num(x.fail), "r") +
              td(r == null ? "—" : pill(r.toFixed(1) + "%", rateTone(r)), "r") + td(x.ok ? x.avg_seconds + "s" : "—", "r") + td(yuan(x.cost), "r") + "</tr>";
          }), "该时段没有调用");
      }
      c.querySelector("[data-body]").innerHTML = tools + stats + body;
    }
    c.addEventListener("click", function (e) {
      var h = e.target.closest("[data-h]"); if (h) { hours = +h.getAttribute("data-h"); load(); return; }
      var v = e.target.closest("[data-v]"); if (v && data) { view = v.getAttribute("data-v"); q = ""; draw(); }
    });
    c.addEventListener("input", function (e) { if (e.target.hasAttribute("data-q") && data) { q = e.target.value.trim().toLowerCase(); var pos = e.target.selectionStart; draw(); var i = c.querySelector("[data-q]"); i.focus(); i.setSelectionRange(pos, pos); } });
    c.addEventListener("change", function (e) { if (e.target.hasAttribute("data-model")) { model = e.target.value; draw(); } });
    load();
  };

  // ================================================================ 矩形热图（管理员）：渠道 × 小时 成功率
  P["channel-heatmap"] = function (root, kit) {
    K = kit; esc = K.esc;
    var hours = 24, metric = "rate";
    var c = frame(root, '<div class="rx-card">' + head("bars", "矩形热图", "每个格子是一个渠道一小时内的表现：颜色表示成功率（或调用量），悬停看明细") + '<div data-body><div class="rx-empty">加载中…</div></div></div>');
    function color(ok, fail) {
      var n = ok + fail; if (!n) return "var(--muted)";
      if (metric === "volume") return "rgba(37,99,235," + Math.min(1, 0.15 + Math.log10(n + 1) / 3).toFixed(2) + ")";
      var r = ok / n; return r >= 0.98 ? "#16a34a" : r >= 0.9 ? "#84cc16" : r >= 0.7 ? "#f59e0b" : r >= 0.4 ? "#f97316" : "#dc2626";
    }
    function load() {
      c.querySelector("[data-body]").innerHTML = '<div class="rx-empty">加载中…</div>';
      call("GET", "/public/admin/channel-quality?hours=" + hours).then(function (j) {
        if (!mounted(root)) return;
        var d = j.data, now = Math.floor(Date.now() / 3600e3) * 3600, hs = [];
        for (var i = hours - 1; i >= 0; i--) hs.push(now - i * 3600);
        var cell = {}, vol = {};
        (d.heatmap || []).forEach(function (x) { cell[x.id + ":" + x.h] = x; vol[x.id] = (vol[x.id] || 0) + x.ok + x.fail; });
        var names = {}; (d.channels || []).forEach(function (x) { names[x.id] = x.name; });
        var ids = Object.keys(vol).sort(function (a, b) { return vol[b] - vol[a]; }).slice(0, 60);
        var step = Math.max(1, Math.ceil(hs.length / 24));
        var fmtH = function (t) { var dt = new Date((t + 8 * 3600) * 1000); return (dt.getUTCMonth() + 1) + "/" + dt.getUTCDate() + " " + dt.getUTCHours() + ":00"; };
        c.querySelector("[data-body]").innerHTML = '<div class="rx-tools">' + tabs([["6", "6 小时"], ["24", "24 小时"], ["72", "3 天"], ["168", "7 天"]], String(hours), "data-h") +
          tabs([["rate", "成功率"], ["volume", "调用量"]], metric, "data-m") + '<span class="rx-sub" style="margin-left:auto">按调用量显示前 ' + ids.length + " 个渠道</span></div>" +
          (ids.length ? '<div class="xp-heat"><table><thead><tr><th></th>' + hs.map(function (t, i) { return "<th>" + (i % step === 0 ? esc(String(new Date((t + 8 * 3600) * 1000).getUTCHours())) : "") + "</th>"; }).join("") + "</tr></thead><tbody>" +
            ids.map(function (id) {
              return '<tr><td class="n" title="' + esc(names[id] || "#" + id) + '">' + esc(names[id] || "#" + id) + "</td>" + hs.map(function (t) {
                var x = cell[id + ":" + t] || { ok: 0, fail: 0 };
                return '<td class="c" style="background:' + color(x.ok, x.fail) + '" title="' + esc((names[id] || "#" + id) + " · " + fmtH(t) + " · 成功 " + x.ok + " / 失败 " + x.fail) + '"></td>';
              }).join("") + "</tr>";
            }).join("") + "</tbody></table></div>" +
            (metric === "rate" ? '<div class="xp-legend"><i style="background:#16a34a"></i>≥98%<i style="background:#84cc16"></i>≥90%<i style="background:#f59e0b"></i>≥70%<i style="background:#f97316"></i>≥40%<i style="background:#dc2626"></i>&lt;40%<i style="background:var(--muted)"></i>无调用</div>'
              : '<div class="xp-legend"><i style="background:rgba(37,99,235,.2)"></i>少<i style="background:rgba(37,99,235,.6)"></i><i style="background:rgba(37,99,235,1)"></i>多</div>')
            : '<div class="rx-empty">该时段没有调用</div>');
      }).catch(function (e) { fail(c.querySelector("[data-body]"), e); });
    }
    c.addEventListener("click", function (e) {
      var h = e.target.closest("[data-h]"); if (h) { hours = +h.getAttribute("data-h"); load(); return; }
      var m = e.target.closest("[data-m]"); if (m) { metric = m.getAttribute("data-m"); load(); }
    });
    load();
  };

  // ================================================================ Token 使用统计（管理员）
  P["token-usage"] = function (root, kit) {
    K = kit; esc = K.esc;
    var days = 7, group = "model", data = null;
    var c = frame(root, '<div class="rx-card">' + head("trend", "Token 使用统计", "全站 Token 用量、缓存命中、成本与峰值 RPM/TPM，可按模型 / 渠道 / 用户拆分", btn("导出 CSV", "data-exp", true)) + '<div data-body><div class="rx-empty">加载中…</div></div></div>');
    function bars(daily) {
      if (!daily.length) return "";
      var W = 800, H = 150, max = Math.max.apply(null, daily.map(function (d) { return d.tokens; })) || 1, bw = W / daily.length;
      return '<div class="xp-chart"><svg viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="none">' + daily.map(function (d, i) {
        var h = Math.max(1, d.tokens / max * (H - 20));
        return '<rect x="' + (i * bw + bw * 0.15) + '" y="' + (H - 16 - h) + '" width="' + bw * 0.7 + '" height="' + h + '" rx="3" fill="#3b82f6"><title>' + esc(d.day + " · " + tok(d.tokens) + " tokens · " + num(d.calls) + " 次 · " + yuan(d.cost)) + "</title></rect>" +
          (daily.length <= 31 && (i % Math.ceil(daily.length / 10) === 0) ? '<text x="' + (i * bw + bw / 2) + '" y="' + (H - 3) + '" font-size="11" text-anchor="middle" fill="currentColor" opacity=".55">' + esc(d.day.slice(5)) + "</text>" : "");
      }).join("") + "</svg></div>";
    }
    function load() {
      c.querySelector("[data-body]").innerHTML = '<div class="rx-empty">加载中…</div>';
      call("GET", "/public/admin/token-usage?days=" + days + "&group=" + group).then(function (j) {
        if (!mounted(root)) return; data = j.data; var t = data.total;
        c.querySelector("[data-body]").innerHTML = '<div class="rx-tools">' + tabs([["1", "今天"], ["7", "7 天"], ["30", "30 天"], ["90", "90 天"]], String(days), "data-d") + tabs([["model", "按模型"], ["channel", "按渠道"], ["user", "按用户"]], group, "data-g") + "</div>" +
          '<div class="xp-stats">' + stat("调用次数", num(t.calls), "失败 " + num(t.errors)) + stat("输入 tokens", tok(t.prompt_tokens)) + stat("输出 tokens", tok(t.completion_tokens)) +
          stat("缓存命中", tok(t.cache_tokens), "命中率 " + t.cache_rate + "%") + stat("消耗（售价）", yuan(t.cost)) + stat("峰值 RPM", num(t.peak_rpm)) + stat("峰值 TPM", tok(t.peak_tpm)) + "</div>" +
          bars(data.daily || []) +
          table([[group === "model" ? "模型" : group === "channel" ? "渠道" : "用户"], ["调用", "r"], ["输入", "r"], ["输出", "r"], ["缓存命中", "r"], ["命中率", "r"], ["消耗", "r"], ["平均耗时", "r"]], (data.items || []).map(function (x) {
            return "<tr>" + td(esc(group === "model" ? x.key : (x.label || "") + " #" + x.key)) + td(num(x.calls), "r") + td(tok(x.prompt_tokens), "r") + td(tok(x.completion_tokens), "r") + td(tok(x.cache_tokens), "r") +
              td(x.cache_rate + "%", "r") + td(yuan(x.cost), "r") + td(x.avg_seconds + "s", "r") + "</tr>";
          }), "该时段没有调用");
      }).catch(function (e) { fail(c.querySelector("[data-body]"), e); });
    }
    c.addEventListener("click", function (e) {
      var d = e.target.closest("[data-d]"); if (d) { days = +d.getAttribute("data-d"); load(); return; }
      var g = e.target.closest("[data-g]"); if (g) { group = g.getAttribute("data-g"); load(); return; }
      if (e.target.closest("[data-exp]") && data) csv("Token使用统计-" + days + "天-" + group + ".csv", [[group, "名称", "调用", "输入tokens", "输出tokens", "缓存命中tokens", "命中率%", "消耗(元)", "平均耗时(秒)"]].concat(
        (data.items || []).map(function (x) { return [x.key, x.label, x.calls, x.prompt_tokens, x.completion_tokens, x.cache_tokens, x.cache_rate, x.cost, x.avg_seconds]; })));
    });
    load();
  };

  // ================================================================ 用户令牌（管理员，只读，密钥脱敏）
  P["admin-tokens"] = function (root, kit) {
    K = kit; esc = K.esc;
    var q = "", page = 1;
    var c = frame(root, '<div class="rx-card">' + head("users", "用户令牌", "全站所有用户的 API 令牌（密钥只显示首尾 4 位）；要停用请到「用户管理」或让用户在「令牌管理」里操作") +
      '<div class="rx-tools"><input class="rx-input" data-q placeholder="用户名 / 令牌名 / 用户 ID"><button type="button" class="rx-btn" data-go>搜索</button></div><div data-body><div class="rx-empty">加载中…</div></div></div>');
    var TS = { 1: ["启用", "ok"], 2: ["已停用", ""], 3: ["已过期", "warn"], 4: ["已用尽", "bad"] };
    function load() {
      call("GET", "/public/admin/tokens?page=" + page + "&q=" + encodeURIComponent(q)).then(function (j) {
        if (!mounted(root)) return; var d = j.data, pages = Math.max(1, Math.ceil(d.total / 50));
        c.querySelector("[data-body]").innerHTML = table([["ID", "r"], ["用户"], ["令牌名"], ["密钥"], ["状态"], ["分组"], ["剩余额度", "r"], ["已用", "r"], ["创建"], ["最近使用"], ["过期"]], d.items.map(function (x) {
          var s = TS[x.status] || [String(x.status), ""];
          return "<tr>" + td(x.id, "r") + td(esc(x.username) + ' <span class="rx-sub">#' + x.user_id + "</span>") + td(esc(x.name)) + td("<code>" + esc(x.key) + "</code>") + td(pill(s[0], s[1])) + td(esc(x.group || "default")) +
            td(x.unlimited ? "不限" : yuan(x.remain, 2), "r") + td(yuan(x.used), "r") + td(ts(x.created_time)) + td(ts(x.accessed_time)) + td(x.expired_time > 0 ? ts(x.expired_time) : "永不") + "</tr>";
        }), "没有令牌") + '<div class="rx-tools" style="border-top:1px solid var(--border);border-bottom:0"><span class="rx-sub">共 ' + num(d.total) + " 个 · 第 " + page + " / " + pages + " 页</span>" +
          '<span style="margin-left:auto"></span>' + sbtn("上一页", 'data-p="-1"' + (page <= 1 ? " disabled" : "")) + sbtn("下一页", 'data-p="1"' + (page >= pages ? " disabled" : "")) + "</div>";
      }).catch(function (e) { fail(c.querySelector("[data-body]"), e); });
    }
    c.addEventListener("click", function (e) {
      if (e.target.closest("[data-go]")) { q = c.querySelector("[data-q]").value.trim(); page = 1; load(); return; }
      var p = e.target.closest("[data-p]"); if (p && !p.disabled) { page += +p.getAttribute("data-p"); load(); }
    });
    c.addEventListener("keydown", function (e) { if (e.key === "Enter" && e.target.hasAttribute("data-q")) { q = e.target.value.trim(); page = 1; load(); } });
    load();
  };

  // ================================================================ 代理管理（管理员）
  P.distributors = function (root, kit) {
    K = kit; esc = K.esc;
    var data = null;
    var c = frame(root, '<div class="rx-card">' + head("share", "代理管理", "所有发展过客户的代理（邀请人）：客户数、客户充值与消耗、返利收益", btn("导出 CSV", "data-exp", true)) + '<div data-body><div class="rx-empty">加载中…</div></div></div>' +
      '<div class="rx-card"><div class="rx-sec">代理价账号</div><div class="rx-sub" style="margin:-4px 0 10px">开通后该账号按代理价计费：灵鲸线路 = 底价 + 1 个点（普通客户 + 3 个点，不封顶）；专线 = 官方价加点（普通客户 + 5 个点、代理 + 1 个点，所有分辨率含 4K 统一）——当前标准价 代理 6.1 折 / 普通 6.5 折（全部档位，按启用渠道结算组动态计算）；首页模型广场和价格页对它显示代理价。' +
      '开通 / 取消后该账号需要重新登录（分组变了，旧登录会失效），API 密钥不用重建；开通后该账号的<b>所有密钥一律按代理价</b>，不需要管密钥分组（系统会自动把该账号下密钥设为跟随用户分组）。</div>' +
      '<div class="xp-actions" style="margin-bottom:10px"><input class="rx-input" data-agent-q placeholder="用户 ID、用户名或手机号" style="max-width:240px">' + btn("开通代理价", "data-agent-add") + '</div>' +
      '<div data-agents><div class="rx-empty">加载中…</div></div></div>' +
      '<div class="rx-card"><div class="rx-sec">代理申请审批</div><div data-apps><div class="rx-empty">加载中…</div></div></div>');
    // 开通 / 取消代理价 = 改 new-api 用户分组（agent / default）。用管理员自己的登录调 new-api 原生接口，monitor 只读不写
    // 手机号注册的用户名全是数字，不能一见数字就当 ID：先按用户名 / 邮箱精确匹配，没有再按 ID 查
    function findUser(q) {
      q = String(q || "").trim();
      if (!q) return Promise.reject(new Error("请输入用户 ID、用户名或手机号"));
      return call("GET", "/api/user/search?keyword=" + encodeURIComponent(q) + "&p=1&page_size=20").then(function (j) {
        var items = (j.data && (j.data.items || j.data)) || [];
        var hit = items.filter(function (u) { return u.username === q || u.email === q; })[0];
        if (hit) return hit;
        if (!/^\d+$/.test(q)) throw new Error("找不到用户 " + q);
        return call("GET", "/api/user/" + q).then(function (j) { return j.data; }, function () { throw new Error("找不到用户 " + q); });
      });
    }
    function setGroup(uid, group) {
      return call("GET", "/api/user/" + uid).then(function (j) {
        var u = j.data || {};
        if (!u.id) throw new Error("找不到用户 #" + uid);
        if (u.group === group) return u;
        return call("PUT", "/api/user/", { id: u.id, username: u.username, display_name: u.display_name || "", group: group, remark: u.remark || "" })
          .then(function () { return u; });
      });
    }
    function agents() {
      call("GET", "/public/admin/agents").then(function (j) {
        if (!mounted(root)) return;
        c.querySelector("[data-agents]").innerHTML = table([["账号"], ["余额", "r"], ["累计消耗", "r"], ["请求数", "r"], ["注册时间"], ["提醒"], ["操作"]], (j.data.items || []).map(function (u) {
          return "<tr>" + td(esc(u.username) + (u.display_name ? ' <span class="rx-sub">' + esc(u.display_name) + "</span>" : "") + ' <span class="rx-sub">#' + u.id + "</span>") +
            td(yuan(u.quota, 2), "r") + td(yuan(u.used, 2), "r") + td(num(u.requests), "r") + td(ts(u.created_at)) +
            td(u.other_tokens ? pill(u.other_tokens + " 个密钥分组待自动跟随账号", "warn") : "—") +
            td(sbtn("取消代理价", 'class="xp-sbtn danger" data-agent-del="' + u.id + '"')) + "</tr>";
        }), "还没有代理价账号");
      }).catch(function (e) { fail(c.querySelector("[data-agents]"), e); });
    }
    c.addEventListener("click", function (e) {
      if (e.target.closest("[data-agent-add]")) {
        var inp = c.querySelector("[data-agent-q]");
        findUser(inp.value).then(function (u) {
          if (u.role >= 10) throw new Error("管理员账号不用开通代理价");
          return setGroup(u.id, "agent").then(function () { K.toast("已为 " + u.username + " 开通代理价（该账号需重新登录）"); inp.value = ""; agents(); });
        }).catch(function (er) { K.toast(er.message, "error"); });
        return;
      }
      var del = e.target.closest("[data-agent-del]");
      if (del) {
        var uid = +del.getAttribute("data-agent-del");
        var dd = K.dialog("取消代理价", '<div class="rx-sub">取消后该账号按普通价计费，需要重新登录。</div>', K.btn("outline", "md", "取消", " data-close") + K.btn("primary", "md", "确定", " data-ok"));
        dd.querySelector("[data-ok]").addEventListener("click", function () {
          setGroup(uid, "default").then(function () { K.closeDialog(); K.toast("已取消代理价"); agents(); }).catch(function (er) { K.toast(er.message, "error"); });
        });
      }
    });
    agents();
    function apps() {
      call("GET", "/public/admin/distributor-apps").then(function (j) {
        if (!mounted(root)) return;
        c.querySelector("[data-apps]").innerHTML = table([["提交时间"], ["申请账号"], ["类型"], ["名称 / 信用代码"], ["联系人"], ["推广渠道 / 说明"], ["营业执照"], ["状态"], ["操作"]], (j.data.items || []).map(function (a) {
          var s = APP_ST[a.status] || [a.status, ""];
          return "<tr>" + td(ts(a.created_at)) + td(esc(a.username) + ' <span class="rx-sub">#' + a.user_id + "</span>") + td(a.kind === "company" ? "企业" : "个人") +
            td("<b>" + esc(a.name) + "</b>" + (a.credit_code ? '<div class="rx-sub">' + esc(a.credit_code) + "</div>" : ""), "xp-wrapcell") + td(esc(a.contact) + '<div class="rx-sub">' + esc(a.phone) + "</div>") +
            td(esc(a.channels || "—") + (a.note ? '<div class="rx-sub">' + esc(a.note) + "</div>" : ""), "xp-wrapcell") + td(a.license_size ? sbtn("查看", 'data-lic="' + a.id + '"') : "—") +
            td(pill(s[0], s[1]) + (a.review_note ? '<div class="rx-sub">' + esc(a.review_note) + "</div>" : "")) +
            td('<div class="xp-actions">' + (a.status !== "approved" ? sbtn("通过", 'data-dst="approved" data-id="' + a.id + '" data-uid="' + a.user_id + '"') : "") + (a.status !== "rejected" ? sbtn("驳回", 'class="xp-sbtn danger" data-dst="rejected" data-id="' + a.id + '" data-uid="' + a.user_id + '"') : "") + "</div>") + "</tr>";
        }), "还没有代理申请");
      }).catch(function (e) { fail(c.querySelector("[data-apps]"), e); });
    }
    c.addEventListener("click", function (e) {
      var lb = e.target.closest("[data-lic]");
      if (lb) {
        call("GET", "/public/admin/distributor-apps?license=" + lb.getAttribute("data-lic")).then(function (j) {
          var src = j.data.license || "";
          if (!/^data:image\/(png|jpeg|webp);base64,/.test(src)) return K.toast("没有执照图片", "error");
          K.dialog("营业执照", '<img alt="营业执照" style="max-width:100%;border-radius:8px" src="' + esc(src) + '">');
        }).catch(function (er) { K.toast(er.message, "error"); });
        return;
      }
      var b = e.target.closest("[data-dst]"); if (!b) return;
      var stv = b.getAttribute("data-dst"), id = +b.getAttribute("data-id");
      var uidApp = +b.getAttribute("data-uid");
      var d = K.dialog(stv === "approved" ? "通过代理申请" : "驳回代理申请", K.field("审核意见（申请人可见）", "note", "", { textarea: true, max: 500 }) +
        (stv === "approved" ? '<div class="rx-sub" style="margin-top:8px">通过后自动为该账号开通代理价（需要重新登录）。</div>' : ""),
        K.btn("outline", "md", "取消", " data-close") + K.btn("primary", "md", "确定", " data-ok"));
      d.querySelector("[data-ok]").addEventListener("click", function () {
        call("POST", "/public/admin/distributor-app", { id: id, status: stv, review_note: d.querySelector("[name=note]").value })
          .then(function () { return stv === "approved" && uidApp ? setGroup(uidApp, "agent") : null; })
          .then(function () { K.closeDialog(); apps(); agents(); if (stv === "approved") K.toast("已通过并开通代理价"); })
          .catch(function (er) { K.toast(er.message, "error"); });
      });
    });
    apps();
    call("GET", "/public/admin/distributors").then(function (j) {
      if (!mounted(root)) return; data = j.data.items || [];
      var tot = function (k) { return data.reduce(function (a, x) { return a + (x[k] || 0); }, 0); };
      c.querySelector("[data-body]").innerHTML = '<div class="xp-stats">' + stat("代理人数", num(data.length)) + stat("客户总数", num(tot("customers"))) + stat("客户累计充值", yuan(tot("customer_topup"), 2)) +
        stat("待使用返利", yuan(tot("aff_quota"), 2)) + stat("累计返利", yuan(tot("aff_history"), 2)) + "</div>" +
        table([["代理"], ["邀请码"], ["客户数", "r"], ["客户累计充值", "r"], ["客户消耗", "r"], ["待使用返利", "r"], ["累计返利", "r"], ["注册时间"]], data.map(function (x) {
          return "<tr>" + td(esc(x.username) + (x.display_name ? ' <span class="rx-sub">' + esc(x.display_name) + "</span>" : "") + ' <span class="rx-sub">#' + x.id + "</span>") + td("<code>" + esc(x.aff_code || "—") + "</code>") +
            td(num(x.customers), "r") + td(yuan(x.customer_topup, 2), "r") + td(yuan(x.customer_used), "r") + td(yuan(x.aff_quota, 2), "r") + td(yuan(x.aff_history, 2), "r") + td(ts(x.created_at)) + "</tr>";
        }), "还没有代理发展客户");
    }).catch(function (e) { fail(c.querySelector("[data-body]"), e); });
    c.addEventListener("click", function (e) {
      if (e.target.closest("[data-exp]") && data) csv("代理管理.csv", [["用户ID", "用户名", "显示名", "邀请码", "客户数", "客户累计充值(元)", "客户消耗(元)", "待使用返利(元)", "累计返利(元)"]].concat(
        data.map(function (x) { return [x.id, x.username, x.display_name, x.aff_code, x.customers, x.customer_topup, x.customer_used, x.aff_quota, x.aff_history]; })));
    });
  };

  // ================================================================ 结算单导出（管理员，按月按用户）
  P.settlement = function (root, kit) {
    K = kit; esc = K.esc;
    var month = monthNow(), data = null;
    var hist = []; try { hist = JSON.parse(K.store("relay:settle-exports") || "[]"); } catch (er) { hist = []; }
    var c = frame(root, '<div class="rx-card">' + head("bill", "结算单导出", "按月汇总每个用户的充值、消费与余额，导出给财务对账",
      '<div class="xp-actions"><input type="month" class="rx-input" style="width:160px;height:36px" data-month value="' + month + '">' + btn("导出结算单", "data-exp") + "</div>") +
      '<div data-body><div class="rx-empty">加载中…</div></div></div><div class="rx-card"><div class="rx-sec">导出记录（本浏览器）</div><div data-hist></div></div>');
    function drawHist() { c.querySelector("[data-hist]").innerHTML = table([["导出时间"], ["月份"], ["用户数", "r"], ["消费合计", "r"], ["充值合计", "r"]], hist.slice(0, 20).map(function (h) { return "<tr>" + td(ts(h.at)) + td(esc(h.month)) + td(num(h.users), "r") + td(yuan(h.cost), "r") + td(yuan(h.topup, 2), "r") + "</tr>"; }), "还没有导出过"); }
    function load() {
      c.querySelector("[data-body]").innerHTML = '<div class="rx-empty">加载中…</div>';
      call("GET", "/public/admin/settlement?month=" + month).then(function (j) {
        if (!mounted(root)) return; data = j.data; var t = data.total;
        c.querySelector("[data-body]").innerHTML = '<div class="xp-stats">' + stat("有业务的用户", num(data.items.length)) + stat("调用次数", num(t.calls)) + stat("消费合计", yuan(t.cost)) + stat("充值合计", yuan(t.topup, 2), num(t.topups) + " 笔") + "</div>" +
          table([["用户"], ["调用", "r"], ["输入 tokens", "r"], ["输出 tokens", "r"], ["本月消费", "r"], ["本月充值", "r"], ["当前余额", "r"]], data.items.map(function (x) {
            return "<tr>" + td(esc(x.username) + ' <span class="rx-sub">#' + x.user_id + "</span>") + td(num(x.calls), "r") + td(tok(x.prompt_tokens), "r") + td(tok(x.completion_tokens), "r") + td(yuan(x.cost), "r") + td(yuan(x.topup, 2), "r") + td(yuan(x.balance, 2), "r") + "</tr>";
          }), "本月没有业务");
      }).catch(function (e) { fail(c.querySelector("[data-body]"), e); });
    }
    c.addEventListener("click", function (e) {
      if (!e.target.closest("[data-exp]") || !data) return;
      csv("结算单-" + data.month + ".csv", [["结算单", data.month], [], ["用户ID", "用户名", "显示名", "调用次数", "输入tokens", "输出tokens", "本月消费(元)", "本月充值(元)", "充值笔数", "当前余额(元)"]].concat(
        data.items.map(function (x) { return [x.user_id, x.username, x.display_name, x.calls, x.prompt_tokens, x.completion_tokens, x.cost, x.topup, x.topups, x.balance]; }))
        .concat([[], ["合计", "", "", data.total.calls, data.total.prompt_tokens, data.total.completion_tokens, data.total.cost, data.total.topup, data.total.topups]]));
      hist.unshift({ at: Math.floor(Date.now() / 1000), month: data.month, users: data.items.length, cost: data.total.cost, topup: data.total.topup });
      K.store("relay:settle-exports", JSON.stringify(hist.slice(0, 50))); drawHist();
    });
    c.addEventListener("change", function (e) { if (e.target.hasAttribute("data-month") && /^\d{4}-\d{2}$/.test(e.target.value)) { month = e.target.value; load(); } });
    drawHist(); load();
  };

  // ================================================================ 首页热门（管理员）
  P["hot-models"] = function (root, kit) {
    K = kit; esc = K.esc;
    var c = frame(root, '<div class="rx-card">' + head("trend", "首页热门", "决定首页模型广场哪些模型带「热门」标记（「只看热门」筛选与排序也按它）") + '<div data-body><div class="rx-empty">加载中…</div></div></div>');
    Promise.all([call("GET", "/public/admin/hot-models"), catalog()]).then(function (r) {
      if (!mounted(root)) return;
      var cur = r[0].data || { models: [], mode: "add" }, models = (r[1].models || []), sel = cur.models.slice(), mode = cur.mode || "add", q = "";
      function draw() {
        var up = models.filter(function (m) { return (m.tags || []).indexOf("热门") >= 0; }).map(function (m) { return m.name; });
        var list = models.filter(function (m) { return !q || m.name.toLowerCase().indexOf(q) >= 0; });
        c.querySelector("[data-body]").innerHTML = '<div class="rx-tools">' + tabs([["add", "在上游热门基础上追加"], ["replace", "完全自定义"]], mode, "data-mode") +
          '<input class="rx-input" data-q placeholder="搜索模型" value="' + esc(q) + '"><span class="rx-sub" style="margin-left:auto">已选 ' + sel.length + " 个" + (mode === "add" ? " · 上游热门 " + up.length + " 个" : "") + "</span>" + btn("保存", "data-save") + "</div>" +
          '<div class="xp-pick">' + list.map(function (m) {
            var on = sel.indexOf(m.name) >= 0, upHot = up.indexOf(m.name) >= 0;
            return '<label class="' + (on ? "on" : "") + '"><input type="checkbox" data-m="' + esc(m.name) + '"' + (on ? " checked" : "") + ">" + esc(m.name) + (upHot ? ' <span class="xp-pill warn" style="margin-left:auto">上游热门</span>' : "") + "</label>";
          }).join("") + "</div>";
      }
      c.addEventListener("click", function (e) {
        var md = e.target.closest("[data-mode]"); if (md) { mode = md.getAttribute("data-mode"); draw(); return; }
        if (e.target.closest("[data-save]")) call("POST", "/public/admin/hot-models", { models: sel, mode: mode }).then(function () { K.toast("已保存，首页刷新后生效"); }).catch(function (er) { K.toast(er.message, "error"); });
      });
      c.addEventListener("change", function (e) {
        var n = e.target.getAttribute && e.target.getAttribute("data-m"); if (n == null) return;
        var i = sel.indexOf(n); if (e.target.checked && i < 0) sel.push(n); if (!e.target.checked && i >= 0) sel.splice(i, 1);
        e.target.closest("label").classList.toggle("on", e.target.checked);
        var s = c.querySelector(".rx-tools .rx-sub"); if (s) s.textContent = "已选 " + sel.length + " 个";
      });
      c.addEventListener("input", function (e) { if (e.target.hasAttribute("data-q")) { q = e.target.value.trim().toLowerCase(); var p = e.target.selectionStart; draw(); var i = c.querySelector("[data-q]"); i.focus(); i.setSelectionRange(p, p); } });
      draw();
    }).catch(function (e) { fail(c.querySelector("[data-body]"), e); });
  };

  // ================================================================ 配置快照（管理员）：系统设置 + 渠道配置，可下载、对比、恢复价格规则
  var SECRET = /(token|secret|key|password|passwd|private|webhook|smtp)/i;
  var PRICE_KEYS = ["ModelRatio", "CompletionRatio", "CacheRatio", "CreateCacheRatio", "ModelPrice", "GroupRatio", "UserUsableGroups", "GroupGroupRatio", "AutoGroups",
    "ImageRatio", "AudioRatio", "AudioCompletionRatio", "billing_setting.plugin_billing_expr", "billing_setting.billing_mode", "billing_setting.billing_expr"];
  P.snapshots = function (root, kit) {
    K = kit; esc = K.esc;
    var c = frame(root, '<div class="rx-card">' + head("bill", "配置快照", "保存系统设置（价格倍率、分组等，不含任何密钥）与渠道配置（不含渠道密钥），可下载、与当前对比、一键恢复价格规则",
      '<div class="xp-actions"><input class="rx-input" data-note placeholder="快照备注（可选）" style="width:220px;height:36px">' + btn("创建快照", "data-new") + "</div>") + '<div data-body><div class="rx-empty">加载中…</div></div></div><div class="rx-card" data-diff hidden></div>');
    function collect() {
      var chans = [];
      function page(p) {
        return call("GET", "/api/channel/?p=" + p + "&page_size=100").then(function (j) {
          var d = j.data || {}, it = d.items || [];
          chans = chans.concat(it);
          return it.length && chans.length < (d.total || 0) && p < 50 ? page(p + 1) : chans;
        });
      }
      return Promise.all([call("GET", "/api/option/"), page(1)]).then(function (r) {
        var opts = (r[0].data || []).filter(function (o) { return !SECRET.test(o.key) && String(o.value || "").length < 2000000; });
        var keep = ["id", "name", "type", "status", "priority", "weight", "models", "group", "tag", "base_url", "model_mapping", "auto_ban", "test_model", "setting", "param_override", "other"];   // 不存 header_override（可能带鉴权头）
        return { options: opts, channels: chans.map(function (ch) { var o = {}; keep.forEach(function (k) { if (ch[k] !== undefined) o[k] = ch[k]; }); return o; }) };
      });
    }
    function load() {
      call("GET", "/public/admin/snapshots").then(function (j) {
        if (!mounted(root)) return;
        c.querySelector("[data-body]").innerHTML = table([["时间"], ["创建人"], ["备注"], ["内容", "r"], ["大小", "r"], ["操作"]], (j.data.items || []).map(function (s) {
          var sm = s.summary || {};
          return "<tr>" + td(ts(s.created_at)) + td(esc(s.created_by)) + td(esc(s.note || "—"), "xp-wrapcell") + td((sm.options || 0) + " 项设置 · " + (sm.channels || 0) + " 个渠道", "r") + td((s.size / 1024).toFixed(0) + " KB", "r") +
            td('<div class="xp-actions">' + sbtn("对比当前", 'data-diff-id="' + s.id + '"') + sbtn("下载", 'data-dl="' + s.id + '"') + sbtn("恢复价格规则", 'data-restore="' + s.id + '"') + sbtn("删除", 'class="xp-sbtn danger" data-del="' + s.id + '"') + "</div>") + "</tr>";
        }), "还没有快照。建议改价、批量调渠道前先建一个");
      }).catch(function (e) { fail(c.querySelector("[data-body]"), e); });
    }
    function get(id) { return call("GET", "/public/admin/snapshots?id=" + id).then(function (j) { return j.data; }); }
    function diff(snap, now) {
      var so = {}, no = {}; snap.options.forEach(function (o) { so[o.key] = o.value; }); now.options.forEach(function (o) { no[o.key] = o.value; });
      var keys = Object.keys(so).concat(Object.keys(no)).filter(function (k, i, a) { return a.indexOf(k) === i && so[k] !== no[k]; });
      var sc = {}, nc = {}; snap.channels.forEach(function (x) { sc[x.id] = x; }); now.channels.forEach(function (x) { nc[x.id] = x; });
      var ch = [];
      Object.keys(sc).concat(Object.keys(nc)).filter(function (k, i, a) { return a.indexOf(k) === i; }).forEach(function (id) {
        var a = sc[id], b = nc[id];
        if (!a) ch.push([id, (b || {}).name, "新增"]); else if (!b) ch.push([id, a.name, "已删除"]);
        else { var f = ["status", "priority", "weight", "models", "group", "tag", "base_url"].filter(function (k) { return JSON.stringify(a[k]) !== JSON.stringify(b[k]); }); if (f.length) ch.push([id, b.name, "变化：" + f.join("、")]); }
      });
      return { keys: keys, so: so, no: no, ch: ch };
    }
    c.addEventListener("click", function (e) {
      var t = e.target.closest("button"); if (!t) return;
      if (t.hasAttribute("data-new")) {
        t.disabled = true;
        collect().then(function (data) { return call("POST", "/public/admin/snapshots", { note: c.querySelector("[data-note]").value.trim(), data: data }); })
          .then(function () { K.toast("快照已保存"); c.querySelector("[data-note]").value = ""; load(); }).catch(function (er) { K.toast(er.message, "error"); }).then(function () { t.disabled = false; });
        return;
      }
      var id;
      if ((id = t.getAttribute("data-dl"))) {
        get(id).then(function (s) {
          var a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([JSON.stringify(s.body, null, 1)], { type: "application/json" }));
          a.download = "配置快照-" + s.id + "-" + new Date(s.created_at * 1000).toISOString().slice(0, 10) + ".json"; document.body.appendChild(a); a.click(); setTimeout(function () { a.remove(); }, 500);
        }).catch(function (er) { K.toast(er.message, "error"); });
        return;
      }
      if ((id = t.getAttribute("data-diff-id"))) {
        var box = c.querySelector("[data-diff]"); box.hidden = false; box.innerHTML = '<div class="rx-empty">对比中…</div>';
        Promise.all([get(id), collect()]).then(function (r) {
          var d = diff(r[0].body, r[1]);
          box.innerHTML = '<div class="rx-sec">快照 #' + esc(id) + " 与当前对比：设置差异 " + d.keys.length + " 项，渠道差异 " + d.ch.length + " 个</div>" +
            table([["设置项"], ["快照里"], ["当前"]], d.keys.map(function (k) {
              var cut = function (v) { v = v == null ? "（无）" : String(v); return v.length > 160 ? v.slice(0, 160) + "…（" + v.length + " 字）" : v; };
              return "<tr>" + td("<b>" + esc(k) + "</b>" + (PRICE_KEYS.indexOf(k) >= 0 ? " " + pill("价格规则", "info") : "")) + td(esc(cut(d.so[k])), "xp-wrapcell") + td(esc(cut(d.no[k])), "xp-wrapcell") + "</tr>";
            }), "设置没有变化") + table([["渠道 ID", "r"], ["名称"], ["差异"]], d.ch.slice(0, 300).map(function (x) { return "<tr>" + td(esc(x[0]), "r") + td(esc(x[1] || "")) + td(esc(x[2])) + "</tr>"; }), "渠道没有变化");
          box.scrollIntoView({ behavior: "smooth" });
        }).catch(function (er) { box.innerHTML = '<div class="rx-empty">' + esc(er.message) + "</div>"; });
        return;
      }
      if ((id = t.getAttribute("data-restore"))) {
        get(id).then(function (s) {
          var so = {}; s.body.options.forEach(function (o) { so[o.key] = o.value; });
          var keys = PRICE_KEYS.filter(function (k) { return so[k] !== undefined; });
          if (!keys.length) { K.toast("这个快照里没有价格规则", "error"); return; }
          if (!window.confirm("把以下价格规则恢复成快照 #" + id + " 的值？\n" + keys.join("\n") + "\n\n注意：每天 04:20 的上游同步会再次覆盖倍率。建议恢复前先创建一个当前快照。")) return;
          var chain = Promise.resolve(), done = [];
          keys.forEach(function (k) { chain = chain.then(function () { return call("PUT", "/api/option/", { key: k, value: so[k] }).then(function () { done.push(k); }); }); });
          chain.then(function () { K.toast("已恢复 " + done.length + " 项价格规则"); }).catch(function (er) { K.toast("恢复到一半出错（已恢复 " + done.length + " 项）：" + er.message, "error"); });
        }).catch(function (er) { K.toast(er.message, "error"); });
        return;
      }
      if ((id = t.getAttribute("data-del")) && window.confirm("删除快照 #" + id + "？")) call("POST", "/public/admin/snapshots", { action: "delete", id: +id }).then(load);
    });
    load();
  };

  // ================================================================ 价格动态（数据看板）
  P["price-trend"] = function (root, kit) {
    K = kit; esc = K.esc;
    var days = 30;
    var c = frame(root, '<div class="rx-card">' + head("trend", "价格动态", "模型广场价格的每日变动记录（与上游同步后自动比对，涨价/降价一目了然）") + '<div data-body><div class="rx-empty">加载中…</div></div></div>');
    function load() {
      K.nativeFetch("/public/price-changes?days=" + days, { cache: "no-cache" }).then(function (r) { return r.json(); }).then(function (j) {
        if (!mounted(root)) return;
        var d = j.data || {}, items = d.items || [];
        var up = items.filter(function (x) { return x.new > x.old; }).length;
        c.querySelector("[data-body]").innerHTML = '<div class="rx-tools">' + tabs([["7", "7 天"], ["30", "30 天"], ["90", "90 天"]], String(days), "data-d") + '<span class="rx-sub" style="margin-left:auto">跟踪 ' + num(d.tracking) + " 个价格项" + (d.since ? " · 最近比对 " + ts(d.since) : "") + "</span></div>" +
          '<div class="xp-stats">' + stat("变动", num(items.length) + " 项") + stat("降价", num(items.length - up)) + stat("涨价", num(up)) + "</div>" +
          table([["时间"], ["模型"], ["厂商"], ["价格项"], ["原价", "r"], ["现价", "r"], ["变化", "r"]], items.map(function (x) {
            var pct = x.old ? (x.new - x.old) * 100 / x.old : 0;
            return "<tr>" + td(ts(x.at)) + td("<b>" + esc(x.model) + "</b>") + td(esc(x.vendor || "—")) + td(esc(x.item) + ' <span class="rx-sub">/ ' + esc(x.unit || "") + "</span>") +
              td(yuan(x.old), "r") + td(yuan(x.new), "r") + td(pill((pct > 0 ? "+" : "") + pct.toFixed(1) + "%", pct > 0 ? "bad" : "ok"), "r") + "</tr>";
          }), "这段时间价格没有变动");
      }).catch(function (e) { fail(c.querySelector("[data-body]"), e); });
    }
    c.addEventListener("click", function (e) { var b = e.target.closest("[data-d]"); if (b) { days = +b.getAttribute("data-d"); load(); } });
    load();
  };

  // ================================================================ 代理申请（个人 / 企业）
  P["aff-apply"] = function (root, kit) {
    K = kit; esc = K.esc;
    var me = K.getMe() || {}, lic = "";
    var c = frame(root, '<div class="rx-card">' + head("share", "代理申请", "成为平台代理：邀请客户注册使用，按平台规则获得返利。企业申请需上传营业执照") +
      '<form class="xp-form" data-form novalidate><label class="full">申请类型<div class="rx-tabs"><button type="button" class="rx-tab on" data-kind="personal">个人代理</button><button type="button" class="rx-tab" data-kind="company">企业代理</button></div></label>' +
      '<label><span data-name-label>姓名</span> <em>*</em><input class="rx-input" name="name" maxlength="80"></label>' +
      '<label data-co hidden>统一社会信用代码 <em>*</em><input class="rx-input" name="credit_code" maxlength="18" placeholder="18 位"></label>' +
      '<label>联系人 <em>*</em><input class="rx-input" name="contact" maxlength="40" value="' + esc(me.display_name || "") + '"></label>' +
      '<label>联系电话 <em>*</em><input class="rx-input" name="phone" maxlength="30" inputmode="tel"></label>' +
      '<label class="full" data-co hidden>营业执照 <em>*</em><input type="file" accept="image/png,image/jpeg,image/webp" data-file><span class="rx-hint" data-file-hint>PNG / JPG / WebP，2MB 以内</span></label>' +
      '<label class="full">推广渠道 / 客户来源<textarea name="channels" maxlength="500" placeholder="例如：企业客户资源、技术社群、软件集成商"></textarea></label>' +
      '<label class="full">补充说明<textarea name="note" maxlength="1000"></textarea></label>' +
      '<label class="xp-check full" style="justify-self:start"><input type="checkbox" name="agree">我承诺提交的信息真实有效，并同意平台审核</label>' +
      '<div class="full" style="display:flex;align-items:center;gap:12px"><button class="rx-btn" type="submit" data-submit>提交申请</button><span class="xp-msg" data-msg></span></div></form></div>' +
      '<div class="rx-card"><div class="rx-sec">我的申请</div><div data-my><div class="rx-empty">加载中…</div></div></div>');
    var kind = "personal";
    function my() {
      call("GET", "/public/distributor/my").then(function (j) {
        if (!mounted(root)) return;
        c.querySelector("[data-my]").innerHTML = table([["提交时间"], ["类型"], ["名称"], ["联系人"], ["状态"], ["审核意见"]], (j.data.items || []).map(function (a) {
          var s = APP_ST[a.status] || [a.status, ""];
          return "<tr>" + td(ts(a.created_at)) + td(a.kind === "company" ? "企业" : "个人") + td(esc(a.name)) + td(esc(a.contact) + " " + esc(a.phone)) + td(pill(s[0], s[1])) + td(esc(a.review_note || "—"), "xp-wrapcell") + "</tr>";
        }), "还没有提交过申请");
      }).catch(function (e) { fail(c.querySelector("[data-my]"), e); });
    }
    c.addEventListener("click", function (e) {
      var k = e.target.closest("[data-kind]"); if (!k) return;
      kind = k.getAttribute("data-kind");
      c.querySelectorAll("[data-kind]").forEach(function (b) { b.classList.toggle("on", b === k); });
      c.querySelectorAll("[data-co]").forEach(function (el) { el.hidden = kind !== "company"; });
      c.querySelector("[data-name-label]").textContent = kind === "company" ? "企业名称" : "姓名";
    });
    c.addEventListener("change", function (e) {
      if (!e.target.hasAttribute("data-file")) return;
      var f = e.target.files[0], hint = c.querySelector("[data-file-hint]"); lic = "";
      if (!f) return;
      if (!/^image\/(png|jpeg|webp)$/.test(f.type) || f.size > 2 * 1024 * 1024) { hint.textContent = "请选择 2MB 以内的 PNG / JPG / WebP 图片"; return; }
      var rd = new FileReader(); rd.onload = function () { lic = String(rd.result || ""); hint.textContent = "已选择：" + f.name; }; rd.readAsDataURL(f);
    });
    c.querySelector("[data-form]").addEventListener("submit", function (e) {
      e.preventDefault();
      var f = e.target, msg = c.querySelector("[data-msg]"), b = c.querySelector("[data-submit]");
      var body = { kind: kind, name: val(f, "name"), credit_code: val(f, "credit_code"), contact: val(f, "contact"), phone: val(f, "phone"), channels: val(f, "channels"), note: val(f, "note"), agree: val(f, "agree"), license: kind === "company" ? lic : "" };
      if (!body.name || !body.contact || !body.phone) { msg.className = "xp-msg"; msg.textContent = "请填写名称、联系人和联系电话"; return; }
      if (kind === "company" && (!body.credit_code || !lic)) { msg.className = "xp-msg"; msg.textContent = "企业申请请填写统一社会信用代码并上传营业执照"; return; }
      if (!body.agree) { msg.className = "xp-msg"; msg.textContent = "请勾选信息真实性承诺"; return; }
      b.disabled = true;
      call("POST", "/public/distributor/apply", body).then(function () { msg.className = "xp-msg ok"; msg.textContent = "已提交，平台审核后会与您联系"; f.reset(); lic = ""; my(); })
        .catch(function (er) { msg.className = "xp-msg"; msg.textContent = er.message; }).then(function () { b.disabled = false; });
    });
    my();
  };

  // ================================================================ 收益明细（代理：客户每笔充值 + 返利余额）
  P["aff-income"] = function (root, kit) {
    K = kit; esc = K.esc;
    var month = monthNow(), data = null;
    var c = frame(root, '<div class="rx-card">' + head("coins", "收益明细", "您邀请的客户每笔到账充值；返利计入「待使用收益」，可在「分销概览」划转到余额",
      '<div class="xp-actions"><input type="month" class="rx-input" style="width:160px;height:36px" data-month value="' + month + '">' + btn("导出 CSV", "data-exp", true) + "</div>") + '<div data-body><div class="rx-empty">加载中…</div></div></div>');
    function load() {
      call("GET", "/public/aff/topups?month=" + month).then(function (j) {
        if (!mounted(root)) return; data = j.data;
        c.querySelector("[data-body]").innerHTML = '<div class="xp-stats">' + stat("本月客户充值", yuan(data.total, 2), num(data.items.length) + " 笔") + stat("待使用收益", yuan(data.aff_quota, 2)) +
          stat("累计收益", yuan(data.aff_history, 2)) + stat("邀请人数", num(data.aff_count)) + "</div>" +
          table([["到账时间"], ["客户"], ["订单号"], ["支付方式"], ["金额", "r"]], data.items.map(function (x) {
            return "<tr>" + td(ts(x.time)) + td(esc(x.customer)) + td("<code>" + esc(x.trade_no) + "</code>") + td(esc(x.method || "—")) + td(yuan(x.money, 2), "r") + "</tr>";
          }), "本月客户没有充值");
      }).catch(function (e) { fail(c.querySelector("[data-body]"), e); });
    }
    c.addEventListener("click", function (e) {
      if (e.target.closest("[data-exp]") && data) csv("收益明细-" + data.month + ".csv", [["到账时间", "客户", "订单号", "支付方式", "金额(元)"]].concat(data.items.map(function (x) { return [ts(x.time), x.customer, x.trade_no, x.method, x.money]; })));
    });
    c.addEventListener("change", function (e) { if (e.target.hasAttribute("data-month") && /^\d{4}-\d{2}$/.test(e.target.value)) { month = e.target.value; load(); } });
    load();
  };

  // ================================================================ 折扣验算（所有登录用户）
  // 与 monitor/taskids.py 的 _discount_info 同一口径：折扣 = 你的价 ÷ 官方价（官方价取模型广场）；官方原价 × 折扣 = 实付。
  P["discount-verify"] = function (root, kit) {
    K = kit; esc = K.esc;
    var me = K.getMe() || {};
    var isAgent = (me.group || "") === "agent";
    var priceLabel = isAgent ? "代理价" : "平台价";
    var models = [], curModel = null, curRows = [];
    function fmtY(v) {
      if (v == null || !isFinite(v)) return "—";
      var a = Math.abs(v), d = a >= 100 ? 2 : a >= 1 ? 4 : a >= 0.01 ? 6 : 8;
      return "¥" + String(Number(v.toFixed(d)));
    }
    function fmtNum(v) { return Number(v).toLocaleString("zh-CN", { maximumFractionDigits: 6 }); }
    function unitTxt(u) { return u === "M tokens" ? "百万 tokens" : (u === "万字符" ? "万字符" : (u || "单位")); }
    function discLabel(price, off) {
      var r = price / off;
      if (r <= 0.995) { var z = Math.round(r * 100) / 10; return { r: r, text: (z % 1 === 0 ? String(z) : z.toFixed(1)) + "折" }; }
      if (r <= 1.005) return { r: r, text: "原价" };
      return { r: r, text: "无折扣" };
    }
    var c = frame(root, '<div class="rx-card">' + head("bill", "折扣验算", "官方原价 × 折扣 = 实付：和「使用日志 → 折扣」列同一套算法（官方价取模型广场「官方价」）") +
      '<div class="xp-sub">你当前是 <b>' + (isAgent ? "代理账号" : "普通账号") + "</b>，本页显示的是你的" + priceLabel + "与对应折扣。选模型 → 选档位 → 输入用量（可不填）即可核对。</div>" +
      '<div class="rx-tools" style="padding:12px 20px 0;flex-wrap:wrap;gap:8px;align-items:center">' +
      '<input class="rx-input" list="dv-models" data-model placeholder="输入或选择模型名（如 doubao-seedance-2-5-260628）" style="max-width:360px">' +
      '<datalist id="dv-models"></datalist>' +
      '<select class="rx-input" data-tier style="max-width:420px" disabled><option value="">先选择模型</option></select>' +
      '<input class="rx-input" data-qty type="number" min="0" step="any" placeholder="用量（可选）" style="width:150px">' +
      '<span class="rx-sub" data-unit></span></div>' +
      '<div data-out style="padding:14px 20px 0"></div>' +
      '<div class="xp-sub" style="padding:0 20px 18px">折扣 = 你的' + priceLabel + ' ÷ 官方价（例：代理价 42.7 元/百万 tokens ÷ 官方价 70 元/百万 tokens = 0.61 → <b>6.1 折</b>）。'
      + '视频按 token 计费（tokens = ⌊(24×秒+1)×宽×高÷1024⌋）；图片按张；按秒视频按秒；语音按字符。'
      + '用别的 AI 估算折扣不准，常见原因是把输入/输出/缓存 token 混算、拿预扣金额当实付、或用了不对的官方价——以使用日志每条扣费与本页公式为准。</div></div>');
    function modelRows(m) {
      var rows = [], seen = {};
      (m.routes || []).forEach(function (r) {
        var unit = r.unit || "";
        (r.detail_prices || r.prices || []).forEach(function (p) {
          if (!p || p.length < 2) return;
          var key = p[0] + "|" + p[1] + "|" + (p[2] == null ? "" : p[2]) + "|" + unit;
          if (seen[key]) return; seen[key] = 1;
          rows.push({ label: String(p[0]), price: Number(p[1]), official: p[2] == null ? null : Number(p[2]), unit: unit });
        });
      });
      return rows;
    }
    function renderOut() {
      var out = c.querySelector("[data-out]");
      var sel = c.querySelector("[data-tier]");
      var row = curRows[+sel.value];
      if (!row) { out.innerHTML = ""; return; }
      var qtxt = c.querySelector("[data-qty]").value.trim();
      var q = parseFloat(qtxt);
      var hasQ = qtxt !== "" && isFinite(q) && q > 0;
      if (!row.official) { out.innerHTML = '<div class="rx-empty">该档位没有登记官方价，无法计算折扣。</div>'; return; }
      var dl = discLabel(row.price, row.official);
      var unit = row.unit || "";
      var origAmt, payAmt, per;
      if (unit === "M tokens") { per = "百万 tokens"; origAmt = hasQ ? row.official * q / 1e6 : row.official; payAmt = hasQ ? row.price * q / 1e6 : row.price; }
      else if (unit === "万字符") { per = "万字符"; origAmt = hasQ ? row.official * q / 10000 : row.official; payAmt = hasQ ? row.price * q / 10000 : row.price; }
      else { per = unit || "单位"; origAmt = hasQ ? row.official * q : row.official; payAmt = hasQ ? row.price * q : row.price; }
      var qtyTxt = hasQ ? (fmtNum(q) + " " + (unit === "M tokens" ? "tokens" : per)) : ("1 " + per);
      var warning = dl.r > 1.005 ? '<div class="xp-pill warn" style="margin-top:8px">该档位售价比官方价高 ' + ((dl.r - 1) * 100).toFixed(1) + "%（无折扣）</div>" : "";
      out.innerHTML = '<div class="xp-stats" style="padding:0">' +
        '<div class="xp-stat"><div class="xp-stat-l">官方原价</div><div class="xp-stat-v">' + fmtY(origAmt) + '</div><div class="xp-stat-s">官方价 ' + fmtY(row.official) + " / " + esc(per) + '</div></div>' +
        '<div class="xp-stat"><div class="xp-stat-l">折扣</div><div class="xp-stat-v" style="color:#d97706">' + esc(dl.text) + '</div><div class="xp-stat-s">你的' + priceLabel + " ÷ 官方价 = " + dl.r.toFixed(4) + '</div></div>' +
        '<div class="xp-stat"><div class="xp-stat-l">实付（' + priceLabel + '）</div><div class="xp-stat-v">' + fmtY(payAmt) + '</div><div class="xp-stat-s">你的价 ' + fmtY(row.price) + " / " + esc(per) + '</div></div></div>' +
        '<p class="rx-sub" style="padding:10px 0 0">验算式：官方价 ' + fmtY(row.official) + "/" + esc(per) + " × " + esc(qtyTxt) + " = " + fmtY(origAmt) +
        "；× " + esc(dl.text) + " = <b>" + fmtY(payAmt) + "</b>（你的" + priceLabel + " " + fmtY(row.price) + "/" + esc(per) + " × " + esc(qtyTxt) + " = " + fmtY(payAmt) + "）</p>" + warning;
    }
    function pickModel() {
      var inp = c.querySelector("[data-model]");
      var sel = c.querySelector("[data-tier]");
      var q = (inp.value || "").trim().toLowerCase();
      var m = models.filter(function (x) { return x.name.toLowerCase() === q; })[0] || null;
      curModel = m;
      curRows = m ? modelRows(m) : [];
      var withOff = curRows.filter(function (r) { return r.official; });
      c.querySelector("[data-unit]").textContent = "";
      if (!m) { sel.innerHTML = '<option value="">先选择模型</option>'; sel.disabled = true; c.querySelector("[data-out]").innerHTML = ""; return; }
      if (!withOff.length) { sel.innerHTML = '<option value="">该模型没有登记官方价</option>'; sel.disabled = true; c.querySelector("[data-out]").innerHTML = ""; return; }
      sel.disabled = false;
      sel.innerHTML = withOff.map(function (r) { return '<option value="' + curRows.indexOf(r) + '">' + esc(r.label) + " ｜ 官方 " + fmtY(r.official) + " → " + (isAgent ? "代理价 " : "平台价 ") + fmtY(r.price) + "（" + discLabel(r.price, r.official).text + "）</option>"; }).join("");
      renderOut();
    }
    c.addEventListener("input", function (e) {
      if (e.target.matches && (e.target.matches("[data-model]") || e.target.matches("[data-qty]"))) {
        if (e.target.matches("[data-model]")) pickModel(); else renderOut();
      }
    });
    c.addEventListener("change", function (e) { if (e.target.matches && e.target.matches("[data-tier]")) renderOut(); });
    var req = isAgent ? call("GET", "/public/catalog-agent").then(function (j) { return j.data; })
                      : K.nativeFetch("/catalog.json", { cache: "no-cache" }).then(function (r) { return r.json(); });
    req.then(function (cat) {
      if (!mounted(root)) return;
      models = (cat && cat.models) || [];
      c.querySelector("#dv-models").innerHTML = models.map(function (m) { return '<option value="' + esc(m.name) + '"></option>'; }).join("");
    }).catch(function (e) { fail(c.querySelector("[data-out]"), e); });
  };


  // ================================================================ Prompt 合规性修改审查（所有登录用户）
  // 与公开页面 /market/compliance.html 同一接口（/public/compliance/check，免费）：找出可能触发内容审核的词，
  // 给出合规、尽量小改动的改写建议；只做同义/中性改写，不做谐音字、形近字、删字等规避审核的写法。
  P["prompt-compliance"] = function (root, kit) {
    K = kit; esc = K.esc;
    var c = frame(root, '<div class="rx-card">' + head("shield", "Prompt 合规性修改审查", "找出视频提示词中可能触发内容审核的词，给出合规、尽量小改动的改写建议（免费，所有用户可用）") +
      '<div class="xp-sub">把被「敏感词 / 内容审核未通过」拦住的提示词贴到下面，系统会按规则库（+ 可选 AI）找出可能触发审核的词并给出<b>合规、最小改动</b>的改写建议；'
      + '不提供谐音字、形近字、删字等规避审核的写法，最终以上游审核为准。也可以直接打开公开页面 '
      + '<a href="/market/compliance.html" target="_blank" rel="noopener" style="color:#2563eb">/market/compliance.html</a>。</div>' +
      '<div class="xp-form" style="grid-template-columns:1fr">' +
      '<label class="full">视频提示词（或上游报错原文）<textarea data-prompt rows="5" placeholder="例如：傍晚的城市天台上，蜘蛛侠蹲在楼顶边缘眺望霓虹灯下的街道。"></textarea></label>' +
      '</div>' +
      '<div class="rx-tools" style="padding:0 20px 10px;flex-wrap:wrap;gap:10px;align-items:center">' +
      '<button type="button" class="rx-btn" data-go>检测并给出合规改写</button>' +
      '<label class="xp-check"><input type="checkbox" data-ai checked> 同时用 AI 检查（勾选时提示词会发给模型服务处理）</label>' +
      '<span class="rx-sub" style="padding:0" data-msg></span>' +
      '</div>' +
      '<div data-out style="padding:0 20px 18px"></div>' +
      '<p class="rx-sub" style="padding:0 20px 18px">免费使用 · 不做谐音字、近音字、形近字、拆字、删字等规避审核的写法 · 不保存提示词正文（不勾选 AI 时只在规则库内匹配，不发外部）。</p></div>');
    var btn = c.querySelector("[data-go]");
    function showMsg(t, ok) {
      var m = c.querySelector("[data-msg]");
      m.textContent = t || "";
      m.style.color = t ? (ok ? "#16a34a" : "#dc2626") : "";
    }
    function render(d) {
      var fs = d.findings || [];
      var rows = fs.map(function (f) {
        var rk = f.risk === "ai" ? "info" : (f.risk === "high" ? "bad" : (f.risk === "medium" ? "warn" : ""));
        var rl = f.risk === "high" ? "高风险" : (f.risk === "medium" ? "中风险" : (f.risk === "low" ? "低风险" : "AI 提示"));
        return "<tr>" + td("<b>" + esc(f.term) + "</b>") + td(pill(rl, rk)) + td(esc(f.category || "")) +
          td('<span class="xp-wrapcell">' + esc(f.why || "") + "</span>") + td(esc(f.suggestion || "")) +
          td('<span class="xp-wrapcell">' + esc(f.note || "") + "</span>") + "</tr>";
      });
      var html = '<div class="xp-stats" style="padding:0 0 12px">' +
        stat("命中风险词", num(fs.length), d.engine === "rules+ai" ? "规则库 + AI 检测" : "规则库检测") +
        stat("建议改写", d.changed ? "已生成" : "无需修改", d.changed ? "见下方建议提示词" : "规则库没有命中") + "</div>";
      if (fs.length) {
        html += table([["词", ""], ["风险", ""], ["类别", ""], ["原因", ""], ["合规改写建议", ""], ["改写说明", ""]], rows, "没有命中");
      } else {
        html += '<div class="rx-empty">未发现明显风险词。如果仍被拦截，可能是画面语境、图片素材或版权内容，请换更中性、不指向具体作品或真人的描述。</div>';
      }
      if (d.changed && d.suggested_prompt) {
        html += '<div class="xp-sub" style="padding:14px 0 6px"><b>建议提示词（最小改动）</b></div>' +
          '<textarea class="rx-input" data-sug rows="4" style="width:100%">' + esc(d.suggested_prompt) + "</textarea>" +
          '<div style="margin-top:8px"><button type="button" class="xp-sbtn" data-copy>复制建议提示词</button></div>';
      }
      if (d.disclaimer) html += '<p class="rx-sub" style="padding:10px 0 0">' + esc(d.disclaimer) + "</p>";
      var out = c.querySelector("[data-out]");
      out.innerHTML = html;
      var cp = out.querySelector("[data-copy]");
      if (cp) cp.addEventListener("click", function () {
        var ta = out.querySelector("[data-sug]");
        try {
          navigator.clipboard.writeText(ta.value).then(function () { cp.textContent = "已复制"; setTimeout(function () { cp.textContent = "复制建议提示词"; }, 1500); }, function () { ta.select(); document.execCommand("copy"); });
        } catch (e) { ta.select(); document.execCommand("copy"); }
      });
    }
    function run() {
      var p = (c.querySelector("[data-prompt]").value || "").trim();
      showMsg("");
      if (!p) { showMsg("请先填写提示词"); return; }
      var label = btn.textContent;
      btn.disabled = true; btn.textContent = "检测中…";
      call("POST", "/public/compliance/check", { prompt: p, use_ai: c.querySelector("[data-ai]").checked })
        .then(function (j) { if (mounted(root)) render(j.data); })
        .catch(function (e) { if (mounted(root)) showMsg((e && e.message) || "检测失败，请稍后再试"); })
        .then(function () { btn.disabled = false; btn.textContent = label; });
    }
    btn.addEventListener("click", run);
    c.querySelector("[data-prompt]").addEventListener("keydown", function (e) { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") run(); });
  };

})();
