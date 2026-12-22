"""员工运营台 · HTML 模板层（纯标准库）。

约定：
  - 所有动态内容一律经 esc() 转义，模板本身不拼任何原始值。
  - 页面**没有任何 JavaScript**：CSP 只放 style 的 inline，脚本全禁。
  - 视觉：白底黑字、1px 细线、无阴影、无圆角（最多 2px）、系统字体栈。
"""
from __future__ import annotations

import html

SITE = "聚合中转站"

ROLE_LABEL = {"finance": "财务", "support": "客服", "admin": "管理员"}

NAV = {
    "finance": [
        ("finance", "财务概览", "/finance"),
        ("daily", "按天明细", "/finance/daily"),
        ("withdrawals", "佣金提现", "/finance/withdrawals"),
        ("report", "月度对账", "/report"),
    ],
    "support": [
        ("support", "用户查询", "/support"),
        ("tickets", "工单", "/tickets"),
    ],
    "admin": [
        ("finance", "财务概览", "/finance"),
        ("report", "月度对账", "/report"),
        ("withdrawals", "佣金提现", "/finance/withdrawals"),
        ("support", "用户查询", "/support"),
        ("tickets", "工单", "/tickets"),
        ("admin", "员工管理", "/admin"),
        ("brand", "品牌设置", "/brand-settings"),
        ("audit", "审计日志", "/admin/audit"),
    ],
}

CSS = """
:root{
  --ink:#111111; --ink-2:#3c3c3c; --muted:#767676;
  --line:#e2e2e2; --rule:#111111; --bg:#ffffff; --bg-2:#fafafa; --warn:#a8332a;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:var(--bg);color:var(--ink)}
body{font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}
a{color:var(--ink);text-decoration:none;border-bottom:1px solid var(--line)}
a:hover{border-bottom-color:var(--ink)}
header.top{border-bottom:1px solid var(--rule)}
.top-in{max-width:1180px;margin:0 auto;padding:0 24px;height:56px;display:flex;align-items:center;gap:30px}
.brand{font-size:15px;font-weight:600;letter-spacing:.05em;white-space:nowrap}
.brand small{font-weight:400;color:var(--muted);font-size:12px;letter-spacing:.02em;margin-left:9px}
nav{display:flex;gap:20px;font-size:13px;min-width:0;overflow-x:auto}
nav a{border:0;color:var(--ink-2);padding:3px 0;border-bottom:1px solid transparent;white-space:nowrap}
nav a.on{color:var(--ink);border-bottom-color:var(--rule)}
.who{margin-left:auto;font-size:12px;color:var(--muted);display:flex;gap:14px;align-items:center;white-space:nowrap}
.who form{margin:0}
.linkbtn{font:inherit;font-size:12px;background:none;border:0;padding:0;color:var(--muted);cursor:pointer;text-decoration:underline}
.linkbtn:hover{color:var(--ink)}
main{max-width:1180px;margin:0 auto;padding:26px 24px 72px}
h1{font-size:19px;font-weight:600;margin:0 0 5px;letter-spacing:.02em}
h2{font-size:14px;font-weight:600;margin:28px 0 10px;letter-spacing:.03em}
h3{font-size:13px;font-weight:600;margin:0 0 10px;letter-spacing:.03em;color:var(--ink-2)}
.sub{color:var(--muted);font-size:12.5px;margin:0 0 22px;line-height:1.7}
.cards{display:grid;grid-template-columns:repeat(4,1fr);border:1px solid var(--line);margin:0 0 26px}
.card{padding:15px 18px;border-right:1px solid var(--line);min-width:0}
.card:last-child{border-right:0}
.card .k{font-size:12px;color:var(--muted);margin-bottom:7px}
.card .v{font-size:22px;font-variant-numeric:tabular-nums;letter-spacing:-.015em;line-height:1.2}
.card .n{font-size:11.5px;color:var(--muted);margin-top:5px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{border-bottom:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top}
th{font-weight:500;color:var(--muted);font-size:12px;letter-spacing:.04em;background:var(--bg-2);border-top:1px solid var(--line);white-space:nowrap}
tbody tr:last-child td{border-bottom:1px solid var(--line)}
.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12px}
.wrap{word-break:break-word;white-space:pre-wrap}
.panel{border:1px solid var(--line);padding:18px;margin:0 0 24px}
.panel > h3:first-child{margin-top:0}
.row{display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap}
label{display:block;font-size:12px;color:var(--muted);margin:0 0 4px}
.field{margin-bottom:14px}
input[type=text],input[type=password],input[type=search],select,textarea{
  font:inherit;font-size:13px;padding:6px 9px;border:1px solid var(--line);border-radius:2px;
  background:#fff;color:var(--ink);width:100%;max-width:100%}
input:focus,textarea:focus,select:focus{outline:0;border-color:var(--ink)}
textarea{min-height:96px;resize:vertical;line-height:1.6}
button{font:inherit;font-size:13px;padding:6px 15px;border:1px solid var(--ink);border-radius:2px;
  background:var(--ink);color:#fff;cursor:pointer;white-space:nowrap}
button:hover{background:#000}
button.ghost{background:#fff;color:var(--ink)}
button.ghost:hover{background:var(--bg-2)}
button.small{font-size:12px;padding:3px 10px}
.badge{display:inline-block;border:1px solid var(--line);border-radius:2px;padding:0 6px;
  font-size:11.5px;color:var(--ink-2);line-height:1.6;white-space:nowrap}
.badge.on{border-color:var(--ink);color:var(--ink)}
.badge.off{border-style:dashed;color:var(--muted)}
.notice{border:1px solid var(--ink);padding:10px 14px;margin:0 0 20px;font-size:13px;line-height:1.7}
.notice.err{border-color:var(--warn);color:var(--warn)}
.note{font-size:12px;color:var(--muted);border-top:1px solid var(--line);margin-top:30px;padding-top:14px;line-height:1.85}
.note b{font-weight:600;color:var(--ink-2)}
.empty{color:var(--muted);font-size:13px;padding:16px 10px}
.toolbar{display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap;margin:0 0 18px}
.toolbar form{display:flex;gap:10px;align-items:flex-end;flex-wrap:wrap;margin:0}
.toolbar .grow{flex:0 0 auto}
.toolbar .spacer{margin-left:auto}
.msg{border:1px solid var(--line);border-left:2px solid var(--ink);padding:12px 14px;margin:0 0 12px;font-size:13px}
.msg .meta{font-size:11.5px;color:var(--muted);margin-bottom:5px}
.msg.staff{border-left-color:var(--muted);background:var(--bg-2)}
.kv{display:grid;grid-template-columns:120px 1fr;gap:7px 16px;font-size:13px;margin:0 0 22px}
.kv dt{color:var(--muted);font-size:12px}
.kv dd{margin:0;word-break:break-word}
.authbox{max-width:380px;margin:8vh auto 0;border:1px solid var(--line);padding:26px 26px 22px}
.authbox h1{font-size:17px;margin-bottom:4px}
.authbox .sub{margin-bottom:20px}
.authbox .sub a{font-size:12.5px}
.authbox button{width:100%;padding:8px;margin-top:4px}
.actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.actions form{margin:0}
.actions input[type=text]{width:110px;font-size:12px;padding:3px 7px}
.hint{font-size:11.5px;color:var(--muted);margin:-6px 0 16px;line-height:1.7}
.split{display:grid;grid-template-columns:1fr 1fr;gap:0 22px}
input[type=color]{width:46px;height:31px;padding:1px 2px;border:1px solid var(--line);
  border-radius:2px;background:#fff;vertical-align:middle}
.cbrow td{padding:6px 8px}
.cbrow input{font-size:12.5px;padding:4px 7px}
@media (max-width:860px){
  .split{grid-template-columns:1fr}
}
@media (max-width:860px){
  .cards{grid-template-columns:repeat(2,1fr)}
  .card:nth-child(2){border-right:0}
  .card:nth-child(1),.card:nth-child(2){border-bottom:1px solid var(--line)}
  .top-in{gap:16px;padding:0 16px}
  main{padding:22px 16px 60px}
  .kv{grid-template-columns:1fr;gap:2px 0}
  .kv dd{margin-bottom:10px}
}
@media (max-width:520px){ .cards{grid-template-columns:1fr} .card{border-right:0;border-bottom:1px solid var(--line)} }
"""


def esc(v) -> str:
    """唯一的转义入口。None 输出空串。"""
    if v is None:
        return ""
    return html.escape(str(v), quote=True)


def badge(text, on=True, off_style=False) -> str:
    cls = "badge off" if off_style else ("badge on" if on else "badge")
    return '<span class="%s">%s</span>' % (cls, esc(text))


def page(title, body, *, staff=None, active=None, flash=None, flash_err=False,
         subtitle=None, csrf=None, head_extra=""):
    """整页骨架。staff 为 None 时输出无导航的极简版（登录/工单页）。"""
    head = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="robots" content="noindex,nofollow,noarchive">'
        '<title>%s · %s</title><style>%s</style>%s</head><body>'
        % (esc(title), esc(SITE), CSS, head_extra)
    )

    if staff:
        items = NAV.get(staff["role"], [])
        links = "".join(
            '<a href="%s"%s>%s</a>' % (esc(href), ' class="on"' if key == active else "", esc(label))
            for key, label, href in items
        )
        csrf_field = '<input type="hidden" name="csrf" value="%s">' % esc(csrf or "")
        who = (
            '<div class="who"><span>%s · %s</span>'
            '<a href="/me/password">改密码</a>'
            '<form method="post" action="/logout">%s<button class="linkbtn" type="submit">退出</button></form>'
            "</div>" % (esc(staff["username"]), esc(ROLE_LABEL.get(staff["role"], staff["role"])), csrf_field)
        )
        header = (
            '<header class="top"><div class="top-in">'
            '<span class="brand">%s<small>员工运营台</small></span>'
            "<nav>%s</nav>%s</div></header>" % (esc(SITE), links, who)
        )
    else:
        header = (
            '<header class="top"><div class="top-in">'
            '<span class="brand">%s<small>员工运营台</small></span>'
            '<div class="who"><a href="/ticket/new">提交工单</a></div>'
            "</div></header>" % esc(SITE)
        )

    parts = [head, header, "<main>", "<h1>%s</h1>" % esc(title)]
    if subtitle:
        parts.append('<p class="sub">%s</p>' % subtitle)   # subtitle 由调用方保证已转义
    if flash:
        parts.append('<div class="notice%s">%s</div>' % (" err" if flash_err else "", esc(flash)))
    parts.append(body)
    parts.append("</main></body></html>")
    return "".join(parts)


def error_page(code, message, staff=None, csrf=None):
    body = (
        '<p class="sub">%s</p><p><a href="/">返回首页</a></p>' % esc(message)
    )
    return page("-" if code else "错误", body.replace('class="sub"', 'class="notice"'),
                staff=staff, csrf=csrf)


def table(headers, rows, *, empty="暂无数据", num_cols=(), raw_cols=()) -> str:
    """headers: list[str]；rows: list[list[str|int]]；num_cols: 右对齐索引；raw_cols: 已转义不再处理。"""
    out = ["<table><thead><tr>"]
    for h in headers:
        out.append("<th>%s</th>" % esc(h))
    out.append("</tr></thead><tbody>")
    if not rows:
        out.append('<tr><td class="empty" colspan="%d">%s</td></tr>' % (len(headers), esc(empty)))
    for r in rows:
        out.append("<tr>")
        for i, c in enumerate(r):
            cls = "num" if i in num_cols else ""
            val = c if i in raw_cols else esc(c)
            out.append('<td class="%s">%s</td>' % (cls, val) if cls else "<td>%s</td>" % val)
        out.append("</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def cards(items) -> str:
    """items: list[(标题, 主值, 副注)]"""
    out = ['<div class="cards">']
    for k, v, n in items:
        out.append(
            '<div class="card"><div class="k">%s</div><div class="v">%s</div><div class="n">%s</div></div>'
            % (esc(k), esc(v), esc(n))
        )
    out.append("</div>")
    return "".join(out)


def field(label, name, *, type="text", value="", placeholder="", required=False, autocomplete="off") -> str:
    return (
        '<div class="field"><label for="%s">%s</label>'
        '<input id="%s" type="%s" name="%s" value="%s" placeholder="%s"%s autocomplete="%s"></div>'
        % (esc(name), esc(label), esc(name), esc(type), esc(name), esc(value), esc(placeholder),
           " required" if required else "", esc(autocomplete))
    )


def csrf_input(token) -> str:
    return '<input type="hidden" name="csrf" value="%s">' % esc(token or "")


def footnote(*lines) -> str:
    return '<div class="note">%s</div>' % "<br>".join(lines)
