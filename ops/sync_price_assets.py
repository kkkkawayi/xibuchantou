#!/usr/bin/env python3
"""把电信（yys）最新价格同步到「网站手册 / 控制台文档 / 集成工具价格表」。

数据来源（全部是同步后的实际值，不另算价）：
  · dist/catalog.json            普通价目录（模型广场同源）
  · deploy/data/monitor/catalog-agent.json  代理价目录
  · ops/price_guard.json         结算折扣 / 加点 / 临时承诺价状态
  · ops/extra_models.json        官方原价（由 ops/sync_telecom_prices.py 每日从火山方舟更新）

被改写的文件（幂等，无变化不写盘）：
  · site/market/docs/seedance-yys.html  第 10 节价格表、5 秒折算表、规则说明、样片示例金额
  · site/market/docs/libtv.html / toonflow.html / toonflow/xishu.json / toonflow/xishu.ts /
    libtv/libtv_xishu.py（本地 integrations 与站点副本同步）
  · site/relay-docs.js / relay-pages.js  管理员说明与折扣验算示例里的当前折扣/价格
  · （在 Mac 上执行且存在 Chrome 时）重出 site/market/docs/seedance-yys.pdf

用法：
  python3 ops/sync_price_assets.py            # 检查会改什么（不改文件）
  python3 ops/sync_price_assets.py --apply    # 写文件
  python3 ops/sync_price_assets.py --apply --pdf   # 同时用本机 Chrome 重出 PDF（Mac）
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import price_guard  # noqa: E402
import telecom_pricing as tp  # noqa: E402
from price_interface import discount_of  # noqa: E402

CATALOG = os.path.join(ROOT, "dist", "catalog.json")
AGENT_CATALOG = os.path.join(ROOT, "deploy", "data", "monitor", "catalog-agent.json")
DOC_YYS = os.path.join(ROOT, "site", "market", "docs", "seedance-yys.html")
DOC_YYS_PDF = os.path.join(ROOT, "site", "market", "docs", "seedance-yys.pdf")
DOC_LIBTV = os.path.join(ROOT, "site", "market", "docs", "libtv.html")
DOC_TOONFLOW = os.path.join(ROOT, "site", "market", "docs", "toonflow.html")
RELAY_DOCS = os.path.join(ROOT, "site", "relay-docs.js")
RELAY_PAGES = os.path.join(ROOT, "site", "relay-pages.js")
LIBS = [
    os.path.join(ROOT, "integrations", "libtv", "libtv_xishu.py"),
    os.path.join(ROOT, "site", "market", "docs", "libtv", "libtv_xishu.py"),
    os.path.join(ROOT, "integrations", "toonflow", "xishu.ts"),
    os.path.join(ROOT, "site", "market", "docs", "toonflow", "xishu.ts"),
    os.path.join(ROOT, "site", "market", "docs", "toonflow", "xishu.json"),
]

M20 = "doubao-seedance-2-0-260128"
M25 = "doubao-seedance-2-5-260628"
M215 = "doubao-seedance-2-0-mini-260615"
M20F = "doubao-seedance-2-0-fast-260128"
M25F = "doubao-seedance-2-5-flash-261115"
M26 = "doubao-seedance-2-6-261215"


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _yys_rows(cat, name):
    for m in (cat.get("models") or []):
        if m.get("name") != name:
            continue
        for r in (m.get("routes") or []):
            if r.get("slug") == "yys":
                rows = r.get("detail_prices") or r.get("prices") or []
                out = {}
                for row in rows:
                    if isinstance(row, (list, tuple)) and len(row) >= 2:
                        out[str(row[0])] = (row[1], row[2] if len(row) > 2 else None)
                return out
    return {}


def _fmt2(v):
    return "%.2f" % float(v)


def _num_g(v):
    s = ("%.4f" % float(v)).rstrip("0").rstrip(".")
    return s


def _label_sp(rate):
    """0.65 → '6.5 折'（文档正文带空格写法）。"""
    return "%.1f 折" % (round(float(rate) * 10, 2)) if round(float(rate) * 10, 2) % 1 else "%g 折" % round(float(rate) * 10, 2)


class Ctx:
    """一次生成用的所有数值：从 catalog 的 yys 实际展示价 + extra_models 官方价 + price_guard 状态算。"""

    def __init__(self):
        self.cat_n = _load(CATALOG)
        self.cat_a = _load(AGENT_CATALOG) if os.path.exists(AGENT_CATALOG) else {"models": []}
        self.n20, self.n25 = _yys_rows(self.cat_n, M20), _yys_rows(self.cat_n, M25)
        self.a20, self.a25 = _yys_rows(self.cat_a, M20), _yys_rows(self.cat_a, M25)
        self.n215, self.a215 = _yys_rows(self.cat_n, M215), _yys_rows(self.cat_a, M215)
        self.n20f, self.a20f = _yys_rows(self.cat_n, M20F), _yys_rows(self.cat_a, M20F)
        self.n25f, self.a25f = _yys_rows(self.cat_n, M25F), _yys_rows(self.cat_a, M25F)
        self.n26, self.a26 = _yys_rows(self.cat_n, M26), _yys_rows(self.cat_a, M26)
        if not self.n20 or not self.n25 or not self.a20 or not self.a25:
            raise RuntimeError("catalog 里缺 yys 的 Seedance 2.0/2.5 价格行（先跑一次 sync_upstream）")
        # 折扣（按 480p 算，全文统一）
        self.nl = self._disc(self.n20["480p"])
        self.al = self._disc(self.a20["480p"])
        self.nls = self.nl.replace("折", " 折")
        self.als = self.al.replace("折", " 折")
        self.cfg = price_guard.load_config()
        self.promo = price_guard.promo_info(cfg=self.cfg)
        self.settle = {k: float(v) for k, v in (self.cfg.get("telecom_settlement") or {}).items()}
        self.groups, self.g4 = tp.discount_groups(self.cfg)
        self.pts = price_guard.telecom_points()
        self.mm = price_guard.min_margin(self.cfg)
        self.today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")

    @staticmethod
    def _disc(pair):
        d, lbl = discount_of(pair[0], pair[1])
        return lbl or ""

    def price(self, model, label, agent=False):
        if model == "2.0":
            rows = self.a20 if agent else self.n20
        elif model == "2.5":
            rows = self.a25 if agent else self.n25
        elif model == "2.0-mini":
            rows = self.a215 if agent else self.n215
        elif model == "2.5-flash":
            rows = self.a25f if agent else self.n25f
        elif model == "2.6":
            rows = self.a26 if agent else self.n26
        else:  # "2.0-fast"
            rows = self.a20f if agent else self.n20f
        return float(rows[label][0])

    def official(self, model, label):
        if model == "2.0":
            rows = self.n20
        elif model == "2.5":
            rows = self.n25
        elif model == "2.0-mini":
            rows = self.n215
        elif model == "2.5-flash":
            rows = self.n25f
        elif model == "2.6":
            rows = self.n26
        else:  # "2.0-fast"
            rows = self.n20f
        return rows[label][1]

    def std_rates(self, group, now_after_promo=True):
        """返回 (普通折扣 rate, 代理折扣 rate) for given group —— 不含临时承诺价。"""
        cost = float(self.settle.get(group, 0))
        out = {}
        for role in ("normal", "agent"):
            margin = max(float(self.pts.get(role, 0.0)), self.mm)
            out[role] = cost + margin
        return out

    def group_labels(self):
        gs = {}
        for g, d in self.groups.items():
            sr = self.std_rates(g)
            gs[g] = {"cost_label": _label_sp(d["discount"]), "normal_label": _label_sp(sr["normal"]),
                     "agent_label": _label_sp(sr["agent"]), "normal": sr["normal"], "agent": sr["agent"],
                     "discount": d["discount"]}
        return gs

    def promo_state_text(self):
        """一段描述当前折扣 + 到期后标准价的文字（供多份文档复用）。"""
        gl = self.group_labels()
        if self.promo.get("active"):
            until = self.promo.get("until_dt")
            until_h = until.strftime("%Y-%m-%d %H:%M") if until else self.promo.get("until", "")
            after = "；".join("%s 组（结算 %s）普通 %s / 代理 %s" % (g, gl[g]["cost_label"], gl[g]["normal_label"], gl[g]["agent_label"]) for g in sorted(gl))
            # 倒挂点数（代理折扣低于成本折扣时）
            inv = 0.0
            for g in gl:
                inv = max(inv, gl[g]["discount"] - float(self.promo["rates"].get("agent", 0)))
            inv_txt = "，允许代理临时倒挂 %g 个点" % round(inv * 100, 2) if inv > 1e-9 else ""
            return "当前为临时承诺价（截止 %s 北京时间%s）：全部档位普通 %s / 代理 %s；到期后按渠道结算组恢复标准价：%s" % (
                until_h, inv_txt, _label_sp(self.promo["rates"].get("normal", 0)), _label_sp(self.promo["rates"].get("agent", 0)), after)
        return "当前为常规价：普通 %s / 代理 %s（成本折扣 + 加点，按启用渠道结算组动态计算；各档统一）" % (self.nls, self.als)

    def until_human(self):
        until = self.promo.get("until_dt")
        return until.strftime("%Y-%m-%d %H:%M") if until else str(self.promo.get("until") or "")


def _write_if_changed(path, new, changes, rel=None):
    old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
    if old == new:
        return False
    changes.append(rel or os.path.relpath(path, ROOT))
    return True


def update_seedance_yys(ctx, apply, changes):
    p = DOC_YYS
    old = open(p, encoding="utf-8").read()
    s = old

    def pf(model, label):
        return _fmt2(ctx.price(model, label))

    # 1) 主价格表两行
    for model, zh in (("2.0", "Seedance 2.0"), ("2.5", "Seedance 2.5")):
        vals = [pf(model, x) for x in ("480p", "1080p", "4k", "480p·含视频输入", "1080p·含视频输入", "4k·含视频输入")]
        row = "<tr><td>%s</td>%s</tr>" % (zh, "".join("<td>%s</td>" % v for v in vals))
        pat = re.compile(r"<tr><td>%s</td>(?:<td>[^<]*</td>){6}</tr>" % re.escape(zh))
        if not pat.search(s):
            raise RuntimeError("seedance-yys.html 找不到 %s 价格表行" % zh)
        s = pat.sub(row, s, count=1)

    # 1b) Seedance 2.0-mini / 2.0-fast / 2.5-flash（仅 480p / 720p）与 2.6（720p / 1080p / 4k）行
    add_rows = []
    for model, zh, rows in (("2.0-mini", "Seedance 2.0-mini", ctx.n215), ("2.0-fast", "Seedance 2.0-fast", ctx.n20f),
                            ("2.5-flash", "Seedance 2.5-flash", ctx.n25f), ("2.6", "Seedance 2.6", ctx.n26)):
        if not rows:
            continue
        col0 = "480p" if "480p" in rows else "720p"   # 表头第一列是「480p / 720p」；2.6 只有 720p
        vals = [pf(model, x) if x in rows else "—" for x in (col0, "1080p", "4k", col0 + "·含视频输入", "1080p·含视频输入", "4k·含视频输入")]
        row = "<tr><td>%s</td>%s</tr>" % (zh, "".join("<td>%s</td>" % v for v in vals))
        pat = re.compile(r"<tr><td>%s</td>(?:<td>[^<]*</td>){6}</tr>" % re.escape(zh))
        if pat.search(s):
            s = pat.sub(lambda m: row, s, count=1)
        else:
            add_rows.append(row)
    if add_rows:
        ms = list(re.finditer(r"<tr><td>Seedance [^<]+</td>(?:<td>[^<]*</td>){6}</tr>", s))
        if not ms:
            raise RuntimeError("seedance-yys.html 找不到 Seedance 价格表行，无法插入 mini/fast/2.5-flash/2.6")
        pos = ms[-1].end()
        s = s[:pos] + "\n    " + "\n    ".join(add_rows) + s[pos:]

    # 2) 5 秒 16:9 折算表（tokens 固定）
    tokens = {"480p": (50638, 48437), "720p": (108900, 108900), "1080p": (245025, 245025), "4k": (980100, 980100)}
    for res, (t20, t25) in tokens.items():
        a20 = t20 * ctx.price("2.0", res) / 1e6
        a25 = t25 * ctx.price("2.5", res) / 1e6
        pat = re.compile(r"(<tr><td>%s</td><td>%s</td><td>约 ¥)[\d.]+(</td><td>%s</td><td>约 ¥)[\d.]+(</td></tr>)" % (
            re.escape(res), format(t20, ","), format(t25, ",")))
        rep = r"\g<1>%.2f\g<2>%.2f\g<3>" % (a20, a25)
        if not pat.search(s):
            raise RuntimeError("seedance-yys.html 找不到 5 秒表 %s 行" % res)
        s = pat.sub(rep, s, count=1)

    # 2b) mini / fast / 2.5-flash 的 5 秒折算说明（id=mini-fast-5s）
    p5 = []
    for model, zh, rows, t480 in (("2.0-mini", "Seedance 2.0-mini", ctx.n215, 50638),
                                  ("2.0-fast", "Seedance 2.0-fast", ctx.n20f, 50638),
                                  ("2.5-flash", "Seedance 2.5-flash", ctx.n25f, 48437)):
        if not rows or "480p" not in rows or "720p" not in rows:
            continue
        a480 = t480 * ctx.price(model, "480p") / 1e6
        a720 = 108900 * ctx.price(model, "720p") / 1e6
        p5.append("%s 480p 约 ¥%.2f、720p 约 ¥%.2f" % (zh, a480, a720))
    if p5:
        txt5 = ("Seedance 2.0-mini / 2.0-fast / 2.5-flash 仅支持 480p / 720p；5 秒 16:9 按普通价约："
                + "；".join(p5) + "（token 数：2.0 系列同 Seedance 2.0、2.5-flash 同 Seedance 2.5；代理价见模型广场）。")
        pat5 = re.compile(r'<p class="muted" id="mini-fast-5s">[^<]*</p>')
        if pat5.search(s):
            s = pat5.sub(lambda m: '<p class="muted" id="mini-fast-5s">%s</p>' % txt5, s, count=1)

    # 2c) Seedance 2.6 的 5 秒折算说明（仅 720p / 1080p / 4k，无 480p 与样片模式）
    if ctx.n26 and "720p" in ctx.n26:
        a720 = 108900 * ctx.price("2.6", "720p") / 1e6
        a1080 = 245025 * ctx.price("2.6", "1080p") / 1e6 if "1080p" in ctx.n26 else 0
        a4k = 980100 * ctx.price("2.6", "4k") / 1e6 if "4k" in ctx.n26 else 0
        txt26 = ("Seedance 2.6 仅支持 720p / 1080p / 4k（无 480p，不支持样片模式）；5 秒 16:9 按普通价约："
                 "720p 约 ¥%.2f、1080p 约 ¥%.2f、4k 约 ¥%.2f（token 数同 Seedance 2.5；代理价见模型广场）。" % (a720, a1080, a4k))
        p26 = '<p class="muted" id="seedance26-5s">%s</p>' % txt26
        pat26 = re.compile(r'<p class="muted" id="seedance26-5s">[^<]*</p>')
        if pat26.search(s):
            s = pat26.sub(lambda m: p26, s, count=1)
        else:
            m5 = re.search(r'<p class="muted" id="mini-fast-5s">[^<]*</p>', s)
            if m5:
                s = s[:m5.end()] + "\n  " + p26 + s[m5.end():]

    # 3) 第 10 节规则说明段
    o20_4k, o20v_4k = ctx.official("2.0", "4k"), ctx.official("2.0", "4k·含视频输入")
    o25_4k, o25v_4k = ctx.official("2.5", "4k"), ctx.official("2.5", "4k·含视频输入")
    o26_4k = ctx.official("2.6", "4k") if ctx.n26 and "4k" in ctx.n26 else 0
    o26v_4k = ctx.official("2.6", "4k·含视频输入") if ctx.n26 and "4k·含视频输入" in ctx.n26 else 0

    def _disc26(rows):
        if not rows:
            return ""
        k = "720p" if "720p" in rows else next(iter(rows))
        return ctx._disc(rows[k]).replace("折", " 折")
    n26l, a26l = _disc26(ctx.n26), _disc26(ctx.a26)
    gl = ctx.group_labels()
    if ctx.promo.get("active"):
        tail = "当前为临时承诺价（截止 %s 北京时间）；到期后按渠道结算组恢复标准价：%s。" % (
            ctx.until_human(), "；".join("%s 组（结算 %s）普通 %s / 代理 %s" % (g, gl[g]["cost_label"], gl[g]["normal_label"], gl[g]["agent_label"]) for g in sorted(gl)))
    else:
        p_lbl = gl.get("p", {})
        tail = ("当前按渠道结算折扣动态定价：ND 线路（p 组，结算 %s）普通 %s / 代理 %s；"
                "Seedance 2.6（结算 6.5 折）普通 %s / 代理 %s（所有分辨率统一，含 4K 与含视频输入）。" % (
                    p_lbl.get("cost_label", "5.8 折"), p_lbl.get("normal_label", "6.5 折"),
                    p_lbl.get("agent_label", "6.1 折"), n26l or "7.2 折", a26l or "6.8 折"))
    para = ("<p class=\"muted\">上表为当前价格（%s）：普通客户为火山官方价 %s，代理账号 %s（所有分辨率统一，含 4K 与含视频输入）；"
            "Seedance 2.6 单独定价：普通 %s、代理 %s。"
            "4K 官方价为 Seedance 2.0 %s / %s、Seedance 2.5 %s / %s、Seedance 2.6 %s / %s（元/百万 token，含视频输入对应 %s、%s、%s）。%s"
            "登录后在控制台首页和「模型广场」价格页看到的就是实时价。</p>") % (
        ctx.today, ctx.nls, ctx.als, n26l or "7.2 折", a26l or "6.8 折",
        _num_g(o20_4k), _num_g(o20v_4k), _num_g(o25_4k), _num_g(o25v_4k), _num_g(o26_4k), _num_g(o26v_4k),
        _num_g(o20v_4k), _num_g(o25v_4k), _num_g(o26v_4k), tail)
    pat = re.compile(r'<p class="muted">上表为当前价格[^<]*</p>')
    if not pat.search(s):
        raise RuntimeError("seedance-yys.html 找不到「上表为当前价格」段")
    s = pat.sub(lambda m: para, s, count=1)

    # 4) 样片示例金额（2.5 480p 38,830 token；1080p 196,425 token）
    d_amt = 38830 * ctx.price("2.5", "480p") / 1e6
    f_amt = 196425 * ctx.price("2.5", "1080p") / 1e6
    pat = re.compile(r"(样片 38,830 token，按当前标准价约 ¥)[\d.]+(；转成片 196,425 token，约 ¥)[\d.]+(；)")
    if pat.search(s):
        s = pat.sub(lambda m: m.group(1) + "%.2f" % d_amt + m.group(2) + "%.2f" % f_amt + m.group(3), s, count=1)

    # 5) 页脚更新日期
    s2 = re.sub(r"更新于 \d{4}-\d{2}-\d{2}", "更新于 " + ctx.today, s)
    if s2 == s and not re.search(r"更新于 \d{4}-\d{2}-\d{2}", s):
        pass
    s = s2
    if s != old:
        changes.append(os.path.relpath(p, ROOT))
        if apply:
            open(p, "w", encoding="utf-8").write(s)
        return True
    return False


def _update_discount_sentence(text, ctx):
    """把「当前普通客户为火山(方舟)官方价 X 折，代理账号 Y 折」换成当前折扣（保留原文的火山/火山方舟写法）。"""
    return re.sub(r"(当前普通客户为火山(?:方舟)?官方价\s*)[\d.]+ ?折(，代理账号\s*)[\d.]+ ?折",
                  lambda m: m.group(1) + ctx.nls + m.group(2) + ctx.als, text)


def update_docs_simple(ctx, apply, changes):
    # libtv.html / toonflow.html
    for p in (DOC_LIBTV, DOC_TOONFLOW):
        if not os.path.exists(p):
            continue
        old = open(p, encoding="utf-8").read()
        s = _update_discount_sentence(old, ctx)
        if p == DOC_TOONFLOW:
            a = 40594 * ctx.price("2.0", "480p") / 1e6
            b = 80770 * ctx.price("2.0", "480p·含视频输入") / 1e6
            s = re.sub(r"(实测 Seedance 2\.0、480p、16:9、4 秒约 ¥)[\d.]+( 一条，带 4 秒参考视频约 ¥)[\d.]+",
                       lambda m: m.group(1) + "%.2f" % a + m.group(2) + "%.2f" % b, s)
        if s != old:
            changes.append(os.path.relpath(p, ROOT))
            if apply:
                open(p, "w", encoding="utf-8").write(s)


def update_relay_docs(ctx, apply, changes):
    p = RELAY_DOCS
    old = open(p, encoding="utf-8").read()
    s = old
    gl = ctx.group_labels()
    o20_4k, o20v_4k = ctx.official("2.0", "4k"), ctx.official("2.0", "4k·含视频输入")
    o25_4k, o25v_4k = ctx.official("2.5", "4k"), ctx.official("2.5", "4k·含视频输入")
    # 管理员段：当前承诺价/标准价 + 4K 官方价
    if ctx.promo.get("active"):
        inv = 0.0
        for g in gl:
            inv = max(inv, gl[g]["discount"] - float(ctx.promo["rates"].get("agent", 0)))
        inv_txt = "，允许代理临时倒挂 %g 个点" % round(inv * 100, 2) if inv > 1e-9 else ""
        state = ("当前 %s 起按承诺价执行：全部档位普通 %s / 代理 %s（截止 %s 北京时间%s；到期后按渠道结算组恢复标准价：%s）"
                 % (ctx.today, _label_sp(ctx.promo["rates"]["normal"]), _label_sp(ctx.promo["rates"]["agent"]),
                    ctx.until_human(), inv_txt,
                    "；".join("%s 组 普通 %s / 代理 %s" % (g, gl[g]["normal_label"], gl[g]["agent_label"]) for g in sorted(gl))))
    else:
        state = ("当前按标准价执行：全部档位普通 %s / 代理 %s（按启用渠道结算组动态计算）" % (ctx.nls, ctx.als))
    rep = "%s；4K 官方价 2.0 %s/%s、2.5 %s/%s 元/M；" % (state, _num_g(o20_4k), _num_g(o20v_4k), _num_g(o25_4k), _num_g(o25v_4k))
    pat = re.compile(r"(（所有分辨率含 4K 统一）；)当前[\s\S]*?(；4K 官方价 [^；]*；)")
    if pat.search(s):
        s = pat.sub(lambda m: m.group(1) + rep, s, count=1)
    else:
        raise RuntimeError("relay-docs.js 找不到专线售价规则段（所有分辨率含 4K 统一）；当前…；4K 官方价…）")
    # 代理价段：当前全部档位临时承诺价 X 折（...）
    if ctx.promo.get("active"):
        agtxt = ("——当前全部档位临时承诺价 %s（截止 %s 北京时间；到期后按渠道结算组恢复标准价：%s）" % (
            _label_sp(ctx.promo["rates"]["agent"]), ctx.until_human(),
            "；".join("%s 组 代理 %s / 普通 %s" % (g, gl[g]["agent_label"], gl[g]["normal_label"]) for g in sorted(gl))))
    else:
        agtxt = "——当前全部档位标准价 %s（按启用渠道结算组动态计算）" % ctx.als
    pat = re.compile(r"(（所有分辨率含 4K 统一）)——当前全部档位[\s\S]*?(；同步脚本)")
    if pat.search(s):
        s = pat.sub(lambda m: m.group(1) + agtxt + m.group(2), s, count=1)
    else:
        raise RuntimeError("relay-docs.js 找不到代理价规则段（——当前全部档位…；同步脚本）")
    # 折扣验算示例：官方价 70 → 代理价 42.7 = 6.1 折（用 2.5 480p 实际值）
    off = ctx.official("2.5", "480p")
    ap = ctx.price("2.5", "480p", agent=True)
    d, lbl = discount_of(ap, off)
    ex = "例：官方价 %s 元/百万 tokens → 代理价 %s 元/百万 tokens = %s" % (_num_g(off), _num_g(ap), _label_sp(d) if d else "")
    pat = re.compile(r"例：官方价 [\d.]+ 元/百万 tokens → 代理价 [\d.]+ 元/百万 tokens = [\d.]+ ?折")
    if pat.search(s):
        s = pat.sub(lambda m: ex, s, count=1)
    if s != old:
        changes.append(os.path.relpath(p, ROOT))
        if apply:
            open(p, "w", encoding="utf-8").write(s)


def update_relay_pages(ctx, apply, changes):
    p = RELAY_PAGES
    old = open(p, encoding="utf-8").read()
    s = old
    gl = ctx.group_labels()
    if ctx.promo.get("active"):
        st = ("——当前临时承诺价 代理 %s / 普通 %s（全部档位，截止 %s 北京时间；到期后按渠道结算组恢复标准价：%s）" % (
            _label_sp(ctx.promo["rates"]["agent"]), _label_sp(ctx.promo["rates"]["normal"]), ctx.until_human(),
            "；".join("%s 组 代理 %s / 普通 %s" % (g, gl[g]["agent_label"], gl[g]["normal_label"]) for g in sorted(gl))))
    else:
        st = "——当前标准价 代理 %s / 普通 %s（全部档位，按启用渠道结算组动态计算）" % (ctx.als, ctx.nls)
    pat = re.compile(r"——当前[\s\S]*?；首页模型广场")
    if pat.search(s):
        s = pat.sub(lambda m: st + "；首页模型广场", s, count=1)
    else:
        raise RuntimeError("relay-pages.js 找不到代理价账号说明段（——当前…；首页模型广场）")
    # 折扣验算示例（代理价 / 官方价）
    off = ctx.official("2.5", "480p")
    ap = ctx.price("2.5", "480p", agent=True)
    d, lbl = discount_of(ap, off)
    if d:
        ex = "例：代理价 %s 元/百万 tokens ÷ 官方价 %s 元/百万 tokens = %s → <b>%s</b>" % (
            _num_g(ap), _num_g(off), _num_g(d), _label_sp(d))
        pat = re.compile(r"例：代理价 [\d.]+ 元/百万 tokens ÷ 官方价 [\d.]+ 元/百万 tokens = [\d.]+ → <b>[\d.]+ ?折</b>")
        if pat.search(s):
            s = pat.sub(lambda m: ex, s, count=1)
    if s != old:
        changes.append(os.path.relpath(p, ROOT))
        if apply:
            open(p, "w", encoding="utf-8").write(s)


def update_libs(ctx, apply, changes):
    t20 = (ctx.price("2.0", "480p"), ctx.price("2.0", "1080p"), ctx.price("2.0", "480p·含视频输入"), ctx.price("2.0", "1080p·含视频输入"))
    t25 = (ctx.price("2.5", "480p"), ctx.price("2.5", "1080p"), ctx.price("2.5", "480p·含视频输入"), ctx.price("2.5", "1080p·含视频输入"))
    def tup(t):
        return "(" + ", ".join(_num_g(x) for x in t) + ")"
    def arr(t):
        return "[" + ", ".join(_num_g(x) for x in t) + "]"
    for p in LIBS:
        if not os.path.exists(p):
            continue
        old = open(p, encoding="utf-8").read()
        s = old
        if p.endswith(".py"):
            # libtv_xishu.py：MODEL_20 / MODEL_25 的 price=(...)
            pat20 = re.compile(r'(MODEL_20:[^\n]*\n\s*price=)\([^)]*\)')
            pat25 = re.compile(r'(MODEL_25:[^\n]*\n\s*price=)\([^)]*\)')
            if pat20.search(s):
                s = pat20.sub(lambda m: m.group(1) + tup(t20), s, count=1)
            if pat25.search(s):
                s = pat25.sub(lambda m: m.group(1) + tup(t25), s, count=1)
        elif p.endswith(".ts"):
            s = re.sub(r'("doubao-seedance-2-0-260128": \{[\s\S]*?price: )\[[^\]]*\]', lambda m: m.group(1) + arr(t20), s, count=1)
            s = re.sub(r'("doubao-seedance-2-5-260628": \{[\s\S]*?price: )\[[^\]]*\]', lambda m: m.group(1) + arr(t25), s, count=1)
            s = _update_discount_sentence(s, ctx)
        elif p.endswith(".json"):
            try:
                d = json.loads(s)
            except ValueError:
                d = None
            if isinstance(d, dict) and "notice" in d:
                d["notice"] = "统一折扣说明：普通 %s / 代理 %s（含 4K）" % (ctx.nls, ctx.als)
                s = json.dumps(d, ensure_ascii=False) + ("\n" if s.endswith("\n") else "")
        if s != old:
            changes.append(os.path.relpath(p, ROOT))
            if apply:
                open(p, "w", encoding="utf-8").write(s)


def _wkhtml_print_html(src):
    """把页面 CSS 变量展开、去掉暗色主题规则——wkhtmltopdf 的 QtWebKit 不支持 var()/prefers-color-scheme。"""
    m = re.search(r":root\{(--[^}]*)\}", src)
    vars_ = {}
    if m:
        for part in m.group(1).split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                vars_[k.strip()] = v.strip()

    def remove_block(text, marker):
        i = text.find(marker)
        while i != -1:
            j = text.find("{", i)
            if j == -1:
                break
            depth, k = 0, j
            while k < len(text):
                if text[k] == "{":
                    depth += 1
                elif text[k] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                k += 1
            text = text[:i] + text[k + 1:]
            i = text.find(marker)
        return text

    out = remove_block(src, "@media (prefers-color-scheme:dark)")
    out = remove_block(out, ':root[data-theme="dark"]')

    def rep(mm):
        name, fb = mm.group(1), mm.group(2)
        return vars_.get(name, fb.strip() if fb else mm.group(0))
    out = re.sub(r"var\((--[a-z0-9-]+)(?:,\s*([^)]+))?\)", rep, out)
    # 服务器上只有 WenQuanYi Zen Hei 中文字体；确保正文/CSS 字体回落到它
    out = out.replace("font:15px/1.7 -apple-system,BlinkMacSystemFont,\"PingFang SC\",\"Microsoft YaHei\",\"Segoe UI\",sans-serif",
                      "font:12.5px/1.65 \"WenQuanYi Zen Hei\",sans-serif")
    return out


def render_pdf(ctx, apply, changes, force=False):
    """重出 seedance-yys.pdf：Mac 上用 Chrome headless；服务器上用 wkhtmltopdf（预先把 CSS var() 展开）。"""
    chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    wk = shutil.which("wkhtmltopdf")
    if not os.path.exists(DOC_YYS):
        return False
    if os.path.exists(chrome):
        if not apply:
            return True
        r = subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                            "--print-to-pdf=" + DOC_YYS_PDF, "file://" + DOC_YYS],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
        if r.returncode == 0 and os.path.exists(DOC_YYS_PDF):
            changes.append(os.path.relpath(DOC_YYS_PDF, ROOT))
            return True
        return False
    if wk:
        if not apply:
            return True
        import tempfile
        tmp_html = os.path.join(tempfile.gettempdir(), "seedance-yys.print.html")
        tmp_out = os.path.join(tempfile.gettempdir(), "seedance-yys.pdf.tmp")
        tmp_pdf = DOC_YYS_PDF + ".tmp.pdf"
        with open(tmp_html, "w", encoding="utf-8") as f:
            f.write(_wkhtml_print_html(open(DOC_YYS, encoding="utf-8").read()))
        r = subprocess.run([wk, "--enable-local-file-access", "--print-media-type",
                            "--margin-top", "12", "--margin-bottom", "12",
                            "--margin-left", "10", "--margin-right", "10",
                            tmp_html, tmp_out],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
        if r.returncode == 0 and os.path.exists(tmp_out) and os.path.getsize(tmp_out) > 50000:
            shutil.copyfile(tmp_out, tmp_pdf)
            os.replace(tmp_pdf, DOC_YYS_PDF)
            try:
                os.chmod(DOC_YYS_PDF, 0o644)
            except OSError:
                pass
            changes.append(os.path.relpath(DOC_YYS_PDF, ROOT))
            return True
        print("! wkhtmltopdf 重出 PDF 失败 rc=%s" % r.returncode)
        return False
    return False


def main():
    ap = argparse.ArgumentParser(description="把最新电信价格同步到手册/文档/集成工具价格表")
    ap.add_argument("--apply", action="store_true", help="写文件（默认只检查）")
    ap.add_argument("--pdf", action="store_true", help="同时用本机 Chrome 重出 seedance-yys.pdf（仅 Mac）")
    a = ap.parse_args()
    ctx = Ctx()
    changes = []
    doc_changed = update_seedance_yys(ctx, a.apply, changes)
    update_docs_simple(ctx, a.apply, changes)
    update_relay_docs(ctx, a.apply, changes)
    update_relay_pages(ctx, a.apply, changes)
    update_libs(ctx, a.apply, changes)
    if a.pdf or (a.apply and doc_changed):
        render_pdf(ctx, a.apply, changes, force=True)
    if changes:
        print(("已更新：" if a.apply else "将更新：") + "、".join(dict.fromkeys(changes)))
    else:
        print("手册/文档/集成价格表已是最新（无变化）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
