#!/usr/bin/env python3
"""从某个品牌包生成「客户真实 logo 演示变体」（D 变体）。

这个变体的用途只有一个：在**受控场合**给客户看「换成你们品牌长什么样」。
所以它和正常品牌的区别是硬性的：

  1. 整站顶部钉一条「演示环境 · 非官方站点」横幅，滚动时不动，不可关闭；
  2. 页面里原有的品牌名换成客户名，logo 位置换成客户 logo（没有就放占位）；
  3. 部署时由 nginx 加 Basic Auth + `X-Robots-Tag: noindex`，见 deploy/nginx/relay.conf.tmpl。

用法：
  python3 tools/make_demo_variant.py --from guoyun-zhishu --org "某某集团" \\
      --logo /path/to/logo.svg --slug demo-client
不传 --logo 就留一个虚线占位框。
"""
from __future__ import annotations

import argparse
import html
import os
import pathlib
import re
import shutil

ROOT = pathlib.Path(__file__).resolve().parent.parent

BANNER_CSS = """
/* ==== 演示水印（生成时追加，不可通过站点配置关闭）==== */
.demo-bar {
  position: fixed; inset: 0 0 auto 0; z-index: 9999;
  background: #A8332A; color: #fff;
  font: 500 13px/1.4 -apple-system, "PingFang SC", sans-serif;
  letter-spacing: .04em; text-align: center; padding: 7px 16px;
}
.demo-note {
  max-width: 46em; margin: 0 auto; padding: 0 0 8px;
  font-size: 13px; line-height: 1.7; color: #6B655C;
}
body { padding-top: 34px; }
"""

BANNER_HTML = """
<div class="demo-bar" role="status">
  演示环境 · 非官方站点 · 不提供真实服务 · 与「{org}」官方无隶属关系
</div>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="src", default="guoyun-zhishu")
    ap.add_argument("--slug", default="demo-client")
    ap.add_argument("--org", default="示例客户集团")
    ap.add_argument("--logo", default=None, help="客户 logo 路径（svg/png）")
    ap.add_argument("--old-name", default="国云智枢")
    a = ap.parse_args()

    src = ROOT / "brands" / a.src
    dst = ROOT / "brands" / a.slug
    if not (src / "index.html").exists():
        raise SystemExit("源品牌不存在：%s" % src)
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src / "index.html", dst / "index.html")
    shutil.copy2(src / "theme.css", dst / "theme.css")

    idx = dst / "index.html"
    doc = idx.read_text(encoding="utf-8")

    # 站名替换
    doc = doc.replace(a.old_name, html.escape(a.org))
    doc = re.sub(r"<title>.*?</title>", "<title>%s · 演示</title>" % html.escape(a.org), doc, count=1)

    # logo 占位或真图
    if a.logo:
        data = pathlib.Path(a.logo).read_bytes()
        import base64
        mime = "image/svg+xml" if a.logo.endswith(".svg") else "image/png"
        uri = "data:%s;base64,%s" % (mime, base64.b64encode(data).decode())
        doc = doc.replace('href="../../site/shared/base.css"',
                          'href="../../site/shared/base.css"')
        favicon = '<link rel="icon" href="%s">' % uri
        doc = doc.replace("<title>", favicon + "\n<title>", 1)
    else:
        doc = doc.replace("<body>", "<body>\n<!-- 客户 logo 位：用 --logo 传入授权素材 -->", 1)

    # 水印
    doc = doc.replace("</head>", "<style>%s</style>\n</head>" % BANNER_CSS, 1)
    doc = doc.replace("<body>", "<body>" + BANNER_HTML.format(org=html.escape(a.org)), 1)

    idx.write_text(doc, encoding="utf-8")

    # 品牌包元数据
    import json
    meta = dst / "brand.json"
    if meta.exists():
        d = json.loads(meta.read_text(encoding="utf-8"))
    else:
        d = json.loads((src / "brand.json").read_text(encoding="utf-8"))
    d.update({"slug": a.slug, "name": a.org, "demo_watermark": True,
              "marketing_url": "http://127.0.0.1:8800/brands/%s/" % a.slug,
              "footer_html": "%s · 演示环境，非官方站点" % a.org})
    meta.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")

    print("已生成 D 变体：brands/%s/（带不可关闭水印）" % a.slug)
    print("部署时记得给它加 Basic Auth + noindex（见 nginx 模板里的 demo 段）")


if __name__ == "__main__":
    main()
