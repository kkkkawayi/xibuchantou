#!/usr/bin/env python3
"""对外价格接口补充字段：原价 / 折扣 / 折扣后价格（+ 代理价），并生成独立只读 /pricing.json。

背景（2026-12-16 用户要求）：「我们的价格接口（别的 AI 调用时）也给出原价，折扣，折扣后的价格等信息」。
价格接口有两处对外：
  1. /catalog.json（公开模型目录，正常价）与 /public/catalog-agent（代理价目录，登录代理可见）
     —— 只给现有 routes[].prices / detail_prices 行数组保持原样（前端、折扣日志、模型文档都按数组解析），
        在旁边新增结构化字段 pricing_rows / detail_pricing_rows：
          {label, unit, official_price(原价/官方价), discount(折扣系数=final/official),
           discount_label(如 6.5折), final_price(折扣后价格/本站售价)}
        代理价目录里 final_price 即代理价（所以折扣=代理折扣）。
  2. /pricing.json —— 新的紧凑只读接口：所有模型 × 线路 × 档位，字段同上，适合别的 AI 直接调。
  另外 deploy/monitor/agentprice.py 会把同样的 pricing_rows 注入 /api/pricing（new-api 价格接口，
  按登录用户角色：普通/代理取对应目录）。

用法：
  python3 ops/price_interface.py --apply     # 改写 dist/catalog.json、catalog-agent.json，写 dist/pricing.json
  python3 ops/price_interface.py             # 只打印摘要（--check）
依赖：sync_upstream.py 已生成 catalog；本脚本幂等，可在每次同步后重复跑。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CATALOG = os.path.join(ROOT, "dist", "catalog.json")
AGENT_CATALOG = os.path.join(ROOT, "deploy", "data", "monitor", "catalog-agent.json")
PRICING_JSON = os.path.join(ROOT, "dist", "pricing.json")

FIELDS = {
    "label": "价格项（如 480p / 1080p / 输入 / 输出 / 4k·含视频输入）",
    "unit": "计价单位（M tokens=元/百万 token；秒=元/秒；张=元/张；万字符=元/万字符；次=元/次）",
    "official_price": "原价：模型官方公布价（官方价 / 划线价）",
    "final_price": "折扣后价格：本站对你的实际售价（代理价目录里是代理价）",
    "discount": "折扣系数 = final_price / official_price（如 0.65；无官方价或官方价低于售价时为 null）",
    "discount_label": "中文折扣（如 6.5折；无折扣/无官方价时为 null）",
}


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def discount_of(final_price, official_price):
    """返回 (discount, discount_label)。官方价缺失 / <=0 / 低于售价（无折扣可言）时 (None, None)。"""
    if not _num(final_price) or not _num(official_price) or official_price <= 0 or final_price <= 0:
        return None, None
    if official_price + 1e-9 < final_price:
        return None, None
    ratio = final_price / official_price
    if ratio >= 0.995:
        # 没打折（等于官方价）：discount 仍给 1.0，label 给「原价」
        return round(ratio, 6), "原价"
    z = round(ratio * 10.0, 2)
    s = ("%g" % z)
    return round(ratio, 6), s + "折"


def build_pricing_rows(rows, unit):
    out = []
    for row in rows or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        label = str(row[0])
        final = row[1]
        official = row[2] if len(row) > 2 else None
        disc, dlabel = discount_of(final, official)
        out.append({
            "label": label,
            "unit": unit,
            "official_price": official if _num(official) else None,
            "discount": disc,
            "discount_label": dlabel,
            "final_price": final if _num(final) else None,
        })
    return out


def enrich_catalog_obj(cat):
    """原地给 catalog 的每个 route 加 pricing_rows / detail_pricing_rows，返回处理的路由数。"""
    n = 0
    models = cat.get("models") if isinstance(cat, dict) else None
    if not isinstance(models, list):
        return 0
    for m in models:
        for r in (m.get("routes") or []):
            unit = r.get("unit") or ""
            r["pricing_rows"] = build_pricing_rows(r.get("prices") or [], unit)
            if r.get("detail_prices"):
                r["detail_pricing_rows"] = build_pricing_rows(r.get("detail_prices") or [], unit)
            else:
                r.pop("detail_pricing_rows", None)
            n += 1
    cat["pricing_fields"] = FIELDS
    cat["pricing_updated_at"] = cat.get("updated_at")
    return n


def build_pricing_json(cat):
    """由（已增强的）普通价 catalog 生成紧凑公开价格接口 /pricing.json。"""
    models_out = []
    for m in cat.get("models") or []:
        routes = []
        for r in m.get("routes") or []:
            ro = {
                "route": r.get("slug") or "",
                "supplier": r.get("supplier") or "",
                "auto": bool(r.get("auto")),
                "unit": r.get("unit") or "",
                "prices": r.get("pricing_rows") or [],
            }
            if r.get("detail_pricing_rows"):
                ro["detail_prices"] = r["detail_pricing_rows"]
            routes.append(ro)
        models_out.append({
            "model": m.get("name") or "",
            "kind": m.get("kind") or "",
            "category": m.get("category") or "",
            "vendor": m.get("vendor") or "",
            "endpoint": m.get("endpoint") or [],
            "routes": routes,
        })
    return {
        "schema": 1,
        "updated_at": cat.get("updated_at") or 0,
        "currency": cat.get("currency") or "CNY",
        "name": "西枢词元模型价格接口",
        "note": "官方价即原价；折扣 = 折扣后价格 / 官方价；折扣后价格为本站对普通客户的售价（代理价仅登录代理账号后可见）",
        "fields": FIELDS,
        "price_interfaces": {
            "catalog": "/catalog.json",
            "pricing": "/pricing.json",
            "new_api": "/api/pricing",
        },
        "models": models_out,
    }


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write_compact(path, obj):
    """catalog 原先就是紧凑 JSON；保持紧凑 + 原子替换（dist / data/monitor 都是整目录挂载）。"""
    body = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(body)
    try:
        os.chmod(tmp, 0o644)   # monitor 容器以 65534 运行，要能读
    except OSError:
        pass
    os.replace(tmp, path)


def apply(verbose=True):
    result = {"normal": 0, "agent": 0, "pricing_json": False}
    cat = _load(CATALOG)
    n = enrich_catalog_obj(cat)
    _write_compact(CATALOG, cat)
    result["normal"] = n
    pj = build_pricing_json(cat)
    _write_compact(PRICING_JSON, pj)
    result["pricing_json"] = True
    if os.path.exists(AGENT_CATALOG):
        ac = _load(AGENT_CATALOG)
        na = enrich_catalog_obj(ac)
        _write_compact(AGENT_CATALOG, ac)
        result["agent"] = na
    if verbose:
        print("价格接口字段：普通目录 %d 条线路，代理目录 %d 条线路，/pricing.json 模型 %d 个" % (
            result["normal"], result["agent"], len(pj["models"])))
    return result


def check(verbose=True):
    cat = _load(CATALOG)
    rows = 0
    disc = 0
    for m in cat.get("models") or []:
        for r in m.get("routes") or []:
            pr = r.get("pricing_rows") or []
            rows += len(pr)
            disc += sum(1 for x in pr if x.get("discount") is not None)
    out = {"models": len(cat.get("models") or []), "routes": sum(len(m.get("routes") or []) for m in cat.get("models") or []),
           "pricing_rows": rows, "with_discount": disc, "pricing_json_exists": os.path.exists(PRICING_JSON)}
    if verbose:
        print("catalog 检查：%s" % json.dumps(out, ensure_ascii=False))
    return out


def main():
    ap = argparse.ArgumentParser(description="对外价格接口补充 原价/折扣/折扣后价格 字段 + /pricing.json")
    ap.add_argument("--apply", action="store_true", help="改写 catalog / catalog-agent / pricing.json（默认只检查）")
    ap.add_argument("--seed", action="store_true", help=argparse.SUPPRESS)  # 暂无用途，预留
    a = ap.parse_args()
    if a.apply:
        apply()
        check()
        return 0
    # 默认：若 catalog 还没 pricing_rows 则提示；否则打印摘要
    try:
        cat = _load(CATALOG)
    except (OSError, ValueError) as e:
        print("读不到 catalog：%s" % e)
        return 2
    if not any((r.get("pricing_rows") for m in (cat.get("models") or []) for r in (m.get("routes") or []))):
        print("catalog 尚无 pricing_rows 字段；运行 --apply 生成")
        return 1
    check()
    return 0


if __name__ == "__main__":
    sys.exit(main())
