"""西枢词元首页横幅：AI 底图 + HTML 排字 -> 3200x500 webp。用法: python3 gen.py OUTDIR"""
import asyncio, os, sys
from playwright.async_api import async_playwright
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = sys.argv[1]
I = {  # lucide 图标
 "box": '<path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>',
 "route": '<circle cx="6" cy="19" r="3"/><path d="M9 19h8.5a3.5 3.5 0 0 0 0-7h-11a3.5 3.5 0 0 1 0-7H15"/><circle cx="18" cy="5" r="3"/>',
 "lock": '<rect width="18" height="11" x="3" y="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
 "receipt": '<path d="M4 2v20l2-1 2 1 2-1 2 1 2-1 2 1 2-1 2 1V2l-2 1-2-1-2 1-2-1-2 1-2-1-2 1Z"/><path d="M14 8H8"/><path d="M16 12H8"/><path d="M13 16H8"/>',
 "badge": '<path d="M3.85 8.62a4 4 0 0 1 4.78-4.77 4 4 0 0 1 6.74 0 4 4 0 0 1 4.78 4.78 4 4 0 0 1 0 6.74 4 4 0 0 1-4.77 4.78 4 4 0 0 1-6.75 0 4 4 0 0 1-4.78-4.77 4 4 0 0 1 0-6.76Z"/><path d="m9 12 2 2 4-4"/>',
 "building": '<rect width="16" height="20" x="4" y="2" rx="2"/><path d="M9 22v-4h6v4"/><path d="M8 6h.01M16 6h.01M12 6h.01M12 10h.01M12 14h.01M16 10h.01M16 14h.01M8 10h.01M8 14h.01"/>',
 "shield": '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
}
def ico(n): return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' + I[n] + "</svg>"
CSS = """*{box-sizing:border-box}html,body{margin:0;width:1600px;height:250px;overflow:hidden;font-family:"PingFang SC","Hiragino Sans GB",system-ui,sans-serif}
.s{position:relative;width:1600px;height:250px;background-size:cover;background-position:center;color:#fff}
.sh{position:absolute;inset:0}.c{position:absolute;inset:0;display:flex;align-items:center;padding:0 72px}
h1{margin:0;font-size:44px;font-weight:800;letter-spacing:2px;line-height:1.15}
h1 small{font-size:26px;font-weight:600;margin-left:12px;letter-spacing:1px}
.line{width:56px;height:4px;border-radius:4px;background:linear-gradient(90deg,#38bdf8,#818cf8);margin:14px 0 12px}
p{margin:0;font-size:19px;line-height:1.6;opacity:.92}.ft{font-size:13px;opacity:.65;margin-top:8px}
.cards{display:flex;gap:16px;margin-left:auto}
.card{width:236px;height:150px;border-radius:16px;padding:18px 18px;background:linear-gradient(160deg,rgba(255,255,255,.16),rgba(255,255,255,.05));
 border:1px solid rgba(147,197,253,.45);box-shadow:inset 0 1px 0 rgba(255,255,255,.25),0 10px 30px rgba(2,6,23,.35);backdrop-filter:blur(6px)}
.card .t{display:flex;align-items:center;gap:10px;font-size:22px;font-weight:700}.card svg{width:30px;height:30px;color:#7dd3fc}
.card .d{margin-top:12px;font-size:15px;line-height:1.65;opacity:.88}
.price{width:250px;text-align:center;padding:16px}.price .m{font-size:21px;font-weight:700}
.price .v{margin:4px 0;font-size:16px}.price .v b{font-size:54px;font-weight:900;font-style:italic;background:linear-gradient(180deg,#fef08a,#f59e0b);-webkit-background-clip:text;color:transparent;margin:0 4px}
.price .n{font-size:14px;opacity:.85}"""
def page(bg, inner, shade=""):
    return f'<!doctype html><meta charset="utf-8"><style>{CSS}</style><div class="s" style="background-image:url(file://{HERE}/bg_{bg}.jpg)"><div class="sh" style="{shade}"></div><div class="c">{inner}</div></div>'
def card(i, t, d): return f'<div class="card"><div class="t">{ico(i)}{t}</div><div class="d">{d}</div></div>'
S = {
 "b1-team": page("team1", '<div style="color:#0f172a"><h1>西枢词元团队</h1><div class="line"></div><p style="color:#334155">立足陕西 · 服务全国开发者与企业客户<br>让每一次大模型调用稳定、透明、可追溯</p><div class="ft" style="color:#475569;opacity:.9">西部产投（陕西）控股有限公司</div></div>'),
 "b2-brand": page("techbg", '<div style="width:420px"><h1>西枢词元</h1><div class="line"></div><p>西部产投旗下<br>企业级大模型 API 服务平台</p></div><div class="cards">' +
   card("box", "原厂直连", "直连模型原厂与公有云<br>一个密钥调用全部模型") + card("route", "多线路路由", "每个模型多家线路<br>低价优先 · 故障自动切换") +
   card("lock", "正文零留存", "只记录计费所需用量<br>提示词与回复不留存") + card("receipt", "在线开票", "支付宝在线充值<br>控制台申请增值税发票") + "</div>",
   "background:linear-gradient(90deg,rgba(2,6,23,.35),rgba(2,6,23,0) 40%)"),
 "b3-promo": page("promobg", '<div style="width:300px"><h1 style="font-size:46px;background:linear-gradient(180deg,#fff,#c7d2fe);-webkit-background-clip:text;color:transparent">热门模型</h1><div class="line" style="background:linear-gradient(90deg,#fde68a,#f59e0b)"></div><p style="font-size:22px;font-weight:700;color:#fde68a">对比官方价 低至 3.1 折</p><div class="ft">按输入单价计 · 以模型广场实时价格为准</div></div>' +
   '<div class="cards" style="gap:18px">' +
   '<div class="card price"><div class="m">Kimi K3.1 Pro</div><div class="v">低至<b>3.1</b>折</div><div class="n">输入 ¥4.03 / 百万 tokens</div></div>' +
   '<div class="card price"><div class="m">GLM-5.3</div><div class="v">低至<b>3.3</b>折</div><div class="n">输入 ¥2.64 / 百万 tokens</div></div>' +
   '<div class="card price"><div class="m">DeepSeek V4 Pro</div><div class="v">低至<b>4.0</b>折</div><div class="n">输入 ¥3.60 / 百万 tokens</div></div></div>',
   "background:linear-gradient(90deg,rgba(2,6,23,.55),rgba(2,6,23,0) 22%,rgba(2,6,23,0) 50%,rgba(2,6,23,.35) 70%)"),
 "b4-office": page("team2", '<div><h1>一个接口，接入主流国产大模型</h1><div class="line"></div><p>DeepSeek · 通义千问 · Kimi · GLM · 豆包 · MiniMax 等 80+ 模型<br>兼容 OpenAI 调用协议，改一行 Base URL 即可接入</p></div>',
   "background:linear-gradient(90deg,rgba(2,6,23,.55),rgba(2,6,23,.15) 55%,rgba(2,6,23,0))"),
 "b0-boss": page("boss2", '<div><div style="font-size:16px;letter-spacing:4px;color:#fde68a;margin-bottom:12px">西枢词元 · XISHU TOKEN</div><h1 style="font-size:56px;letter-spacing:4px">Token 驱动产业智能化</h1><div class="line" style="background:linear-gradient(90deg,#fde68a,#f59e0b)"></div><p>西部产投旗下企业级大模型 API 服务平台<br>为企业提供稳定、合规、可追溯的模型调用</p></div>',
   "background:linear-gradient(90deg,rgba(60,0,0,.35),rgba(60,0,0,0) 55%)"),
 "b5-boss-blue": page("boss1", '<div><div style="font-size:16px;letter-spacing:4px;color:#93c5fd;margin-bottom:10px">西枢词元 · XISHU TOKEN</div><h1 style="font-size:52px">Token 驱动产业智能化</h1><div class="line"></div><p>西部产投旗下企业级大模型 API 服务平台，为企业提供稳定、合规、可追溯的模型调用</p></div>'),
 "b6-xian": page("team4", '<div style="max-width:560px"><h1 style="font-size:38px">从西部出发<br>让每个词元都可溯源</h1><div class="line"></div><p>视频出片逐条核验官方签名 · 真实模型率公开可查<br>每次调用按密钥、按模型逐条可查</p></div>',
   "background:linear-gradient(90deg,rgba(2,6,23,.75),rgba(2,6,23,.45) 38%,rgba(2,6,23,0) 52%)"),
 "b7-compliance": page("techbg", '<div style="width:440px"><h1>合规运营</h1><div class="line"></div><p>国资背景 · 依法备案<br>企业采购放心用</p></div><div class="cards">' +
   card("badge", "ICP 备案", "陕ICP备2026031614号<br>工信部备案可查") + card("building", "运营主体", "西部产投（陕西）<br>控股有限公司") +
   card("shield", "数据合规", "对话正文不留存<br>访问日志依法留存") + "</div>", "background:linear-gradient(90deg,rgba(2,6,23,.35),rgba(2,6,23,0) 40%)"),
}
async def main():
    os.makedirs(OUT, exist_ok=True)
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome", headless=True)
        pg = await b.new_page(viewport={"width": 1600, "height": 250}, device_scale_factor=2)
        for k, html in S.items():
            fn = os.path.join(HERE, k + ".html"); open(fn, "w").write(html)
            await pg.goto("file://" + fn); await pg.wait_for_timeout(300)
            png = os.path.join(OUT, k + ".png"); await pg.screenshot(path=png)
        await b.close()
    from PIL import Image
    for k in S:
        png = os.path.join(OUT, k + ".png"); Image.open(png).convert("RGB").save(os.path.join(OUT, k + ".webp"), quality=84, method=6); os.replace(png, os.path.join(HERE, k + ".png"))
asyncio.run(main())
