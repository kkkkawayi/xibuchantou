#!/usr/bin/env python3
"""生成本机「审核台」：review/index.html（按 M1–M4 逐项点开审核 + 甲方/你自己要办的事清单）。

数据全部来自实测：reports/*.json 的验收结果、此刻各入口的探活结果、docs/*.md 渲染成网页。
review/ 已加入 .gitignore（页面里带本机测试实例的登录口令，不进仓库、不交付）。

用法：python3 tools/build_review.py && open review/index.html
"""
from __future__ import annotations

import glob
import html
import json
import os
import ssl
import time
import urllib.request

import markdown

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "review")
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                      urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
E = html.escape


def probe(url):
    try:
        req = urllib.request.Request(url, method="GET")
        with _OPENER.open(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:  # noqa: BLE001
        return 0


def report(name):
    try:
        return json.load(open(os.path.join(ROOT, "reports", name), encoding="utf-8"))
    except (OSError, ValueError):
        return None


def creds_from(path, kind):
    if not path or not os.path.exists(path):
        return None
    txt = open(path, encoding="utf-8").read().strip()
    if kind == "kv":
        kv = dict(l.split("=", 1) for l in txt.splitlines() if "=" in l)
        return kv.get("ADMIN_USER"), kv.get("ADMIN_PASS")
    u, _, p = txt.partition(" / ")
    return u.strip(), p.strip()


def render_docs():
    os.makedirs(os.path.join(OUT, "docs"), exist_ok=True)
    out = {}
    css = ("body{font:15px/1.75 -apple-system,'PingFang SC','Microsoft YaHei',sans-serif;max-width:920px;margin:0 auto;"
           "padding:32px 20px 80px;color:#1d1d1f;background:#fff}table{border-collapse:collapse;width:100%;font-size:14px;"
           "display:block;overflow-x:auto}th,td{border:1px solid #d9d9de;padding:6px 10px;text-align:left;vertical-align:top}"
           "th{background:#f5f5f7}code{background:#f2f2f5;padding:1px 5px;border-radius:4px;font-size:13px}"
           "pre{background:#f6f6f8;padding:12px 14px;border-radius:8px;overflow-x:auto}pre code{background:none;padding:0}"
           "h1{font-size:26px}h2{margin-top:2em;border-bottom:1px solid #e5e5ea;padding-bottom:4px}"
           "blockquote{margin:0;padding:6px 14px;border-left:3px solid #0a66d8;background:#f4f8fe;color:#333}"
           "a{color:#0a66d8}.back{font-size:13px}@media(prefers-color-scheme:dark){body{background:#111;color:#e8e8ea}"
           "th{background:#222}td,th{border-color:#333}code,pre{background:#1c1c1f}blockquote{background:#132033}}")
    for p in sorted(glob.glob(os.path.join(ROOT, "docs", "*.md"))):
        fn = os.path.basename(p)
        body = markdown.markdown(open(p, encoding="utf-8").read(), extensions=["tables", "fenced_code", "toc"])
        dst = os.path.join(OUT, "docs", fn[:-3] + ".html")
        with open(dst, "w", encoding="utf-8") as f:
            f.write('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                    "<title>%s</title><style>%s</style><p class=back><a href=\"../index.html\">← 返回审核台</a> · "
                    "源文件 docs/%s</p>%s" % (E(fn[:-3]), css, E(fn), body))
        out[fn[:-3]] = "docs/" + fn[:-3] + ".html"
    return out


def main():
    docs = render_docs()
    m1, m2, m3, m4 = (report(n) for n in ("m1-acceptance.json", "m2-rehearsal.json", "m3-acceptance.json",
                                         "m4-acceptance.json"))
    m2dir = (m2 or {}).get("dir", "")
    m3dir = (m3 or {}).get("dir", "")
    creds = {
        "main_admin": creds_from(os.path.join(ROOT, "deploy", "admin.local.env"), "kv"),
        "main_staff": creds_from(os.path.join(ROOT, "deploy", "admin.staff.env"), "slash"),
        "m2_admin": creds_from(os.path.join(m2dir, "deploy", "admin.local.env"), "kv") if m2dir else None,
        "m3_admin": creds_from(os.path.join(m3dir, "deploy", "admin.local.env"), "kv") if m3dir else None,
        "m3_staff": creds_from(os.path.join(m3dir, "deploy", "admin.staff.env"), "slash") if m3dir else None,
    }

    def cred(key, label):
        c = creds.get(key)
        if not c or not c[0]:
            return '<span class="muted">%s：未找到凭据文件</span>' % E(label)
        return ('<details class="cred"><summary>%s 登录口令（点开显示）</summary><code>%s</code> / <code>%s</code></details>'
                % (E(label), E(c[0]), E(c[1] or "")))

    def link(url, title, what, check=True, expect=None):
        st = probe(url) if check else None
        badge = ""
        if st is not None:
            ok = (st == expect) if expect else (200 <= st < 400 or st in (401,))
            label = ("符合预期 %s" % st) if expect and ok else ("在线 %s" % st if st else "离线")
            badge = '<span class="badge %s">%s</span>' % ("ok" if ok else "bad", label)
        return ('<li><a href="%s" target="_blank" rel="noopener">%s</a> %s<div class="what">%s</div></li>'
                % (E(url), E(title), badge, what))

    def doc(name, what=""):
        href = docs.get(name)
        if not href:
            return '<li class="muted">缺文档：%s</li>' % E(name)
        return '<li><a href="%s" target="_blank">📄 %s</a><div class="what">%s</div></li>' % (href, E(name), what)

    def result(rep, title):
        if not rep:
            return '<div class="result bad">%s：还没有验收报告</div>' % E(title)
        p, f = rep.get("passed", 0), rep.get("failed", 0)
        rows = "".join('<tr class="%s"><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>' % (
            "" if r["ok"] else "fail", "✔" if r["ok"] else "✘", E(r["group"]), E(r["name"]), E(r["detail"]))
            for r in rep.get("rows", []))
        return ('<details class="result %s"><summary><b>%s</b>：%d 通过 / %d 失败 · 实测于 %s（点开看逐项）</summary>'
                '<div class="tbl"><table><tr><th></th><th>分组</th><th>检查项</th><th>实测</th></tr>%s</table></div></details>'
                % ("ok" if f == 0 else "bad", E(title), p, f, E(rep.get("at", "")), rows))

    m2d = "xishu.localhost"
    sections = []

    # ---------------- M1
    sections.append(("m1", "M1 架构 + Docker 化 + 本地一键跑通", "20%", f"""
<p class="goal">需求书原文：架构方案确认 + Docker 化完成，本地一键跑通。</p>
{result(m1, "M1 验收脚本 ops/accept_m1.py")}
<h3>请你逐个点开审核</h3>
<ol class="review">
{doc("架构方案", "先看第一节总体架构图和第十一节「待甲方确认的四点」——这是要甲方签字的确认件。")}
{doc("M1验收记录", "30 项检查的人话版，可以直接转给甲方。")}
{link("http://127.0.0.1:8088/", "营销站（开发栈 · 国云智枢）", "首页现在直接是品牌页；看蓝色系主题、轮播、手机宽度（浏览器缩窄）有没有错位。")}
{link("http://127.0.0.1:8088/index.html", "三套界面方案对比页", "A 国云智枢 / B 中科云阶 / C 华宸云网，给甲方挑方向用（经销商实例上这个页面是 404，不会外露）。")}
{link("http://127.0.0.1:8089/", "控制台（用户/令牌/渠道/定价/日志/看板）", "用下面的管理员口令登录，看：渠道、模型定价、用户、日志、数据看板 是否都在。" + cred("main_admin", "控制台管理员"))}
{link("http://127.0.0.1:8090/login", "员工运营台（财务/客服/管理员）", "财务对账、月度报表、发票、工单、提现台账、品牌设置。" + cred("main_staff", "运营台管理员"))}
{link("http://127.0.0.1:8089/invoice/apply", "发票申请入口（客户填）", "填一张试试，提交后会给发票号和带密钥的查看链接。")}
{link("http://127.0.0.1:8090/ticket/new", "工单入口（客户提问题）", "公开提单页，提交后用工单号 + 校验码查询。")}
{link("http://127.0.0.1:3105/health", "巡检/告警服务健康", "ok=true 表示 new-api、闸门、发票、营销站都探活正常。")}
{link("http://127.0.0.1:8099/", "运行监控台（实时）", "可选：请求链路、容器、主机资源实时图。没开就跑 <code>bash ops/dashboard/run.sh open</code>。")}
</ol>"""))

    # ---------------- M2
    sections.append(("m2", "M2 首套生产部署（HTTPS + 域名）", "30%", f"""
<p class="goal">需求书原文：云服务器首套生产部署完成，HTTPS + 域名可访问。<br>
<b>正式验收必须在甲方买的服务器 + 已备案域名上做</b>（见下方「你要办的事」）。本机已用同一套脚本做了生产形态预演：
从仓库干净目录安装 → <code>tools/enable_https.sh</code> 开 HTTPS（用自签名证书代替 Let's Encrypt）。</p>
{result(m2, "M2 生产形态预演 ops/accept_m2.py")}
<h3>请你逐个点开审核</h3>
<p class="note">自签名证书会提示「不是私密连接」：点「高级」→「继续前往」即可（只有本机预演会这样，真上线用 Let's Encrypt 不会）。
*.localhost 在 Chrome 里天然指向本机，不用改 hosts。</p>
<ol class="review">
{link(f"http://www.{m2d}:18580/", "HTTP 入口（应自动跳到 HTTPS）", "地址栏应变成 https://www.xishu.localhost/（预演端口不同所以会打不开，这正说明跳转生效了；真服务器上是 80→443）。", check=False)}
{link(f"https://www.{m2d}:18543/", "官网 https://www.…", "地址栏有锁（预演为自签名）；首页是本品牌，不是方案对比页。")}
{link(f"https://api.{m2d}:18543/", "控制台 + API https://api.…", "用预演实例管理员登录，系统设置里「服务器地址」应已是 https://api.xishu.localhost。" + cred("m2_admin", "预演控制台管理员"))}
{link(f"https://staff.{m2d}:18543/login", "员工运营台 https://staff.…", "独立子域，同一张证书。")}
{doc("一页纸部署说明", "第 0 节准备清单、第 3 节「配域名和 HTTPS」是给甲方网管照做的，看看是否看得懂。")}
</ol>
<p class="muted">预演目录：{E(m2dir)}　停止：<code>cd {E(m2dir)}/deploy && docker compose -p m2rehearsal --profile edge --profile test down</code></p>"""))

    # ---------------- M3
    sections.append(("m3", "M3 品牌配置化 + 第二套 1 小时复制 + 预置上游实测", "30%", f"""
<p class="goal">需求书原文：品牌配置化 + 第二套实例 1 小时内复制成功 + 预置上游渠道实测可调通。<br>
本机模拟：<b>开发栈 = 甲方主平台</b>（上游接真实 DeepSeek），从空目录一键装出经销商「秦川智算」，出厂预置主平台为唯一货源，
终端客户调 deepseek-chat → 秦川智算 → 主平台 → DeepSeek，两边都扣费。实测从空目录到首个真实调用 <b>{E(str((m3 or {}).get("minutes_to_first_real_call", "?")))} 分钟</b>。</p>
{result(m3, "M3 验收 ops/accept_m3.py")}
<p class="note">真实模型的回复样例：「{E((m3 or {}).get("sample_reply", "")[:120])}」</p>
<h3>请你逐个点开审核</h3>
<ol class="review">
{link("http://127.0.0.1:8488/", "经销商官网（秦川智算）", "强调色应是后台改的红色 #9E2A2B（刻度线、强调处）、3 张轮播、客服微信 qinchuan-ai；全页没有「国云智枢」「示例品牌」字样。")}
{link("http://127.0.0.1:8488/brands/guoyun-zhishu/", "经销商实例上访问别的品牌", "应是 404：经销商站上看不到其他品牌包和方案稿。", expect=404)}
{link("http://127.0.0.1:8489/", "经销商控制台", "渠道页只有一条「西枢主平台（出厂预置）」；日志里有终端客户的 deepseek-chat 调用。" + cred("m3_admin", "经销商控制台管理员"))}
{link("http://127.0.0.1:8490/brand-settings", "经销商运营台 → 品牌设置", "改站名介绍/轮播/客服微信/主题色/页脚/备案号，保存后刷新官网立即生效——这就是「换皮不改代码」。" + cred("m3_staff", "经销商运营台管理员"))}
{link("http://127.0.0.1:8089/", "主平台（开发栈）控制台 → 用户管理 / 日志", "能看到经销商账号 dealer_qc_*，余额被扣了（批发收入），日志里能看到它的调用。")}
{doc("品牌配置说明", "哪些在后台改、哪些改 brand.json，给甲方运营看。")}
</ol>
<p class="muted">经销商目录：{E(m3dir)}　停止：<code>cd {E(m3dir)}/deploy && docker compose -p m3dealer --profile edge down</code></p>"""))

    # ---------------- M4
    sections.append(("m4", "M4 文档齐全 + 30 天缺陷修复期", "20%", f"""
<p class="goal">需求书原文：30 天缺陷修复期满，文档交付齐全。修复期是时间条款；这里验的是「修复期开始前交付物齐套、删了能恢复」。</p>
{result(m4, "M4 交付齐套 ops/accept_m4.py")}
<h3>请你逐个点开审核（文档已渲染成网页）</h3>
<ol class="review">
{doc("运维与后台操作手册", "给非技术人员：日常运营、每月对账、出问题怎么查、怎么恢复数据。")}
{doc("一页纸部署说明", "给经销商网管：1 小时装好一套。")}
{doc("安全自查报告-OWASP", "需求书 3.2.5：逐项标注已处理/不适用。")}
{doc("备份恢复演练", "需求书第五章：「删掉数据能恢复才算数」——含本次在经销商实例上的原地删除→恢复记录。")}
{doc("合规与许可证说明", "AGPL-3.0 + 第 7 条附加条款的处理方式（需甲方买断授权）。")}
{doc("缺陷修复期登记表", "30 天修复期的口径、响应时限、登记表模板。")}
{doc("交付物核对清单", "需求书逐条对照表。")}
{doc("员工权限说明")}
{doc("在线支付接入指南")}
{doc("私有仓库与代码托管")}
{doc("会上争议清单", "合同谈判用，不交付给甲方。")}
</ol>"""))

    # ---------------- 你要办的事
    todo = [
        ("商务", "M1", "把《架构方案》《M1验收记录》发给甲方，请对方书面确认第十一节四个问题（上游是不是 OpenAI 兼容接口、先上易支付还是支付宝直连、Logo/轮播素材谁出、证书用免费还是商业）", "确认后按合同收 M1 款 20%", "docs/架构方案.md 第十一节", ""),
        ("商务", "M1", "签合同前把《会上争议清单》里的 6 件事谈定（授权谁买、ICP 许可证、经销商备案主体、上游是否境内备案模型、支付商户号、尾款与竞业）", "这些不定下来，M2/M3 会卡在甲方侧", "docs/会上争议清单.md", ""),
        ("甲方", "M2", "甲方在腾讯云用<b>企业实名</b>账号买一台<b>中国境内</b>服务器：轻量应用服务器 4 核 8G、系统盘 ≥80G、Ubuntu 22.04、带宽 ≥5M；<b>包年包月且时长 ≥3 个月</b>（备案硬性要求，建议直接 1 年）", "第三方汇总的首年价约 450 元/年（4C8G），以下单页为准，注意续费价", "https://cloud.tencent.com/act/pro/lhsale", "https://cloud.tencent.com/document/product/243/18908"),
        ("甲方", "M2", "甲方给你临时操作权限：腾讯云「访问管理 CAM」建子用户只给该实例权限，或把你的 SSH 公钥加到服务器；同时在安全组放行 TCP 80/443，22 只放你的 IP", "需求书第四章：所有账号归甲方，你只拿临时权限", "", ""),
        ("甲方", "M2", "甲方买域名（.com/.cn 等可备案后缀），用<b>与营业执照一致的企业实名模板</b>，等域名实名审核通过（约 1–3 个工作日）", "域名持有者必须与备案主体一致，否则要先过户", "https://dnspod.cloud.tencent.com/", "https://cloud.tencent.com/document/product/243/9624"),
        ("甲方", "M2", "甲方在腾讯云 ICP 备案控制台/小程序提交首次备案：营业执照、法人身份证、网站负责人身份证（非法人需授权书）、手机号，法人和负责人刷脸核验", "腾讯云初审 1–2 个工作日，陕西管局约 1–20 个工作日；备案前域名解析到境内服务器会被拦截跳转", "https://console.cloud.tencent.com/beian", "https://cloud.tencent.com/document/product/243/9546"),
        ("甲方", "M2", "备案号下来后 30 日内办公安联网备案（全国互联网安全管理服务平台）", "逾期会影响网站", "https://beian.mps.gov.cn/", ""),
        ("你", "M2", "备案通过后：加 4 条 A 记录（@ / www / api / staff → 服务器 IP），服务器上 <code>./install.sh</code> 再 <code>tools/enable_https.sh --domain 域名 --email 邮箱 --staging</code>，通过后去掉 --staging 加 --install-cron 签正式证书", "全程按《一页纸部署说明》第 1–4 节，约 30 分钟；完成即 M2 验收（收 30%）", "docs/一页纸部署说明.md", ""),
        ("甲方", "M2", "甲方在企业微信<b>内部群</b>里添加群机器人，把 webhook 地址发给你，填进服务器 deploy/.env 的 WECOM_WEBHOOK_URL，在服务器上 <code>curl http://127.0.0.1:3105/test-alert</code> 验证", "外部群不能加机器人；webhook 里的 key 等同密码", "", ""),
        ("甲方", "M2", "甲方在 GitHub 或 Gitee 建<b>私有仓库</b>（归甲方账号），把你加为协作者；你把本地 git 推上去，之后每周至少推一次", "需求书 3.2.1 / 第八章第 4 条", "docs/私有仓库与代码托管.md", ""),
        ("甲方", "M3", "甲方确认主平台对外接口地址（https://api.甲方域名/v1，OpenAI 兼容），并在主平台后台为第二个经销商建账号 + 签发一把 Key，Key 只发给经销商网管存成 /root/.upstream.key", "M3 现场演示要用；本机已用同样流程跑通", "", ""),
        ("甲方", "M3", "甲方主平台要接<b>真实上游</b>：用甲方企业主体开通阿里云百炼 / DeepSeek 开放平台，拿 API Key 后在主平台后台渠道里添加（并补全模型单价）", "目前本机主平台的真实上游借的是你本机的 magpie 网关，仅用于演示", "https://bailian.console.aliyun.com/", "https://platform.deepseek.com/"),
        ("甲方", "M3", "准备第二台服务器 + 第二个已备案域名（经销商名下），和甲方约定现场演示的计时起止点并录屏：空服务器 → 首页可访问 + 一次真实调用成功", "需求书第五章 / 争议清单 D2", "", ""),
        ("甲方", "M3", "甲方提供品牌素材：Logo（SVG 或 512px PNG）、3–6 张轮播图、主题色、客服微信、关于页文案", "在运营台「品牌设置」里填，不改代码", "docs/品牌配置说明.md", ""),
        ("甲方", "M4", "甲方向 new-api 官方询价并签商业授权（发 support@quantumnous.com，草稿已写好）；买断前界面上的 AGPL 署名不能删", "白标 50 套属于网络服务分发，不买断就必须公开源码；官方禁止第三方代买", "docs/商用授权询价邮件.md", "https://github.com/QuantumNous/new-api"),
        ("甲方", "M4", "在线收款：甲方在支付宝开放平台用企业账号创建网页应用 → 签约「电脑网站支付」（需已备案网站 + 营业执照）→ 把 APPID、应用私钥、支付宝公钥交给你配置", "费率以签约页为准；没配之前只能人工补单", "https://open.alipay.com/", "docs/在线支付接入指南.md"),
        ("甲方", "M4", "资质：在线卖 token 属经营性互联网信息服务，需 ICP 经营许可证（B25，陕西通信管理局，注册资本 ≥100 万、要求公司自己缴社保的人员，法定审查 60 日内）；调用已备案大模型对外提供服务需向属地网信办做生成式 AI 应用登记，并在页面公示所用模型备案号", "甲方工商信息显示社保 0 人、经营范围无增值电信业务，需先补；这些写进合同由甲方负责", "https://tsm.miit.gov.cn/", "https://www.cac.gov.cn/"),
        ("你", "M4", "M3 验收签字后，在《缺陷修复期登记表》上填起算日，30 天内的问题都登记在表里；期满复跑 <code>python3 ops/accept_m4.py</code>，再收尾款 20%", "", "docs/缺陷修复期登记表.md", ""),
    ]
    rows = []
    for i, (who, ms, what, why, l1, l2) in enumerate(todo, 1):
        links = []
        for l in (l1, l2):
            if not l:
                continue
            if l.startswith("docs/"):
                name = os.path.basename(l).split(" ")[0][:-3]
                href = docs.get(name)
                links.append('<a href="%s" target="_blank">%s</a>' % (href, E(name)) if href else E(l))
            else:
                links.append('<a href="%s" target="_blank" rel="noopener">%s</a>' % (E(l), E(l.split("//")[-1].split("/")[0])))
        rows.append('<tr data-id="t%d"><td><input type="checkbox" aria-label="完成"></td><td>%d</td><td><span class="who %s">%s</span></td>'
                    '<td>%s</td><td>%s<div class="what">%s</div></td><td>%s</td></tr>'
                    % (i, i, {"甲方": "a", "你": "me", "商务": "biz"}[who], who, ms, what, E(why), " · ".join(links)))
    todo_html = ('<p class="goal">这些是本机替你做不了的：要甲方的企业主体、付款、刷脸，或要真实服务器/域名。按顺序办，勾选会记在这个浏览器里。</p>'
                 '<div class="tbl"><table class="todo"><tr><th>✓</th><th>#</th><th>谁办</th><th>里程碑</th><th>做什么</th><th>链接</th></tr>%s</table></div>'
                 % "".join(rows))

    nav = "".join('<a href="#%s">%s <small>%s</small></a>' % (k, E(t.split(" ")[0]), E(pay)) for k, t, pay, _ in sections)
    body = "".join('<section id="%s"><h2>%s <span class="pay">付款 %s</span></h2>%s</section>' % (k, E(t), E(pay), c)
                   for k, t, pay, c in sections)

    page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>聚合平台审核台</title>
<style>
:root{{--bg:#f5f5f7;--card:#fff;--ink:#1d1d1f;--ink2:#515154;--line:#e3e3e8;--blue:#0a66d8;--ok:#1a7f37;--bad:#c62828;--okbg:#e9f6ec;--badbg:#fdecec}}
@media (prefers-color-scheme:dark){{:root:not([data-theme="light"]){{--bg:#0f0f11;--card:#18181b;--ink:#ececee;--ink2:#a1a1a6;--line:#2c2c30;--okbg:#10291a;--badbg:#341414}}}}
:root[data-theme="dark"]{{--bg:#0f0f11;--card:#18181b;--ink:#ececee;--ink2:#a1a1a6;--line:#2c2c30;--okbg:#10291a;--badbg:#341414}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.7 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}}
header{{padding:28px 16px 8px;max-width:1080px;margin:0 auto}}h1{{margin:0;font-size:26px}}header p{{margin:6px 0 0;color:var(--ink2)}}
nav{{position:sticky;top:0;z-index:5;background:var(--bg);border-bottom:1px solid var(--line);padding:8px 16px;display:flex;gap:6px;flex-wrap:wrap;justify-content:center}}
nav a{{text-decoration:none;color:var(--ink);padding:5px 12px;border-radius:999px;border:1px solid var(--line);background:var(--card);font-size:14px}}nav a small{{color:var(--ink2)}}
main{{max-width:1080px;margin:0 auto;padding:8px 16px 80px}}section{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin:18px 0}}
h2{{margin:0 0 8px;font-size:20px}}.pay{{font-size:13px;color:var(--ink2);font-weight:400;margin-left:6px}}h3{{font-size:16px;margin:18px 0 6px}}
.goal{{color:var(--ink2);margin:4px 0 12px}}.note{{background:var(--bg);padding:8px 12px;border-radius:8px;font-size:14px}}
.result{{border-radius:10px;padding:8px 12px;margin:8px 0}}.result.ok{{background:var(--okbg)}}.result.bad{{background:var(--badbg)}}.result summary{{cursor:pointer}}
.tbl{{overflow-x:auto;margin-top:8px}}table{{border-collapse:collapse;width:100%;font-size:13.5px}}th,td{{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}}
tr.fail td{{color:var(--bad);font-weight:600}}ol.review{{padding-left:22px}}ol.review li{{margin:10px 0}}ol.review a{{color:var(--blue);font-weight:600}}
.what{{color:var(--ink2);font-size:14px}}.badge{{font-size:12px;padding:1px 7px;border-radius:999px;margin-left:4px}}.badge.ok{{background:var(--okbg);color:var(--ok)}}.badge.bad{{background:var(--badbg);color:var(--bad)}}
.cred{{margin-top:4px;font-size:13px}}.cred summary{{cursor:pointer;color:var(--blue)}}code{{background:var(--bg);padding:1px 5px;border-radius:4px;font-size:13px;word-break:break-all}}
.muted{{color:var(--ink2);font-size:13px}}.who{{font-size:12px;padding:1px 8px;border-radius:999px;white-space:nowrap}}.who.a{{background:#fff1d6;color:#8a5a00}}.who.me{{background:#e3efff;color:#0a4fb0}}.who.biz{{background:#efe6ff;color:#5b2fb0}}
table.todo td:nth-child(5){{min-width:320px}}table.todo tr.done td{{opacity:.45;text-decoration:line-through}}table.todo input{{width:18px;height:18px}}
@media(max-width:640px){{section{{padding:14px}}table.todo td:nth-child(5){{min-width:240px}}}}
</style></head><body>
<header><h1>聚合平台委托开发 · 审核台</h1>
<p>按需求书第六章 M1→M4 逐项点开审核；最后一栏是本机做不了、需要你或甲方去办的事。生成于 {time.strftime("%Y-%m-%d %H:%M")}（入口在线状态为生成时探测）。</p></header>
<nav>{nav}<a href="#todo">你要办的事 <small>{len(todo)} 项</small></a></nav>
<main>{body}<section id="todo"><h2>你要办的事（本机做不了的）</h2>{todo_html}</section>
<p class="muted">重新生成：<code>python3 tools/build_review.py</code>。本页含本机测试实例的登录口令，只放在已被 git 忽略的 review/ 目录，别转发。</p></main>
<script>
(function(){{var K="review-todo-v1",s={{}};try{{s=JSON.parse(localStorage.getItem(K)||"{{}}")}}catch(e){{}}
document.querySelectorAll("table.todo tr[data-id]").forEach(function(tr){{var id=tr.dataset.id,cb=tr.querySelector("input");
if(s[id]){{cb.checked=true;tr.classList.add("done")}}cb.addEventListener("change",function(){{s[id]=cb.checked;tr.classList.toggle("done",cb.checked);
try{{localStorage.setItem(K,JSON.stringify(s))}}catch(e){{}}}})}})}})();
</script></body></html>"""
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write(page)
    os.chmod(os.path.join(OUT, "index.html"), 0o600)
    print("审核台 → %s" % os.path.join(OUT, "index.html"))


if __name__ == "__main__":
    main()
