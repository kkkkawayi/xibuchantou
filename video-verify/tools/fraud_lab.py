#!/usr/bin/env python3
"""造假实验室：用真实正品出片做出 13 种常见中转站造假产物，再用 vfp 判定，输出检出矩阵。

  python3 tools/fraud_lab.py            # 生成 refs/fraud/* 并写 reports/fraud-matrix.{json,md}
每种造假都带“声明”（中转站对客户宣称的型号/参数）和“预期结论”，检出 = 结论不是 GENUINE/CONSISTENT。
"""
import json, shutil, struct, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vfp import verify, mp4box  # noqa: E402

OUT = ROOT / "refs" / "fraud"
FF = ["ffmpeg", "-v", "error", "-y"]


def pick(model, prefer_relay=False):
    """挑一条带官方清单的正品作原料。"""
    cands = sorted(ROOT.glob("refs/**/*.mp4"))
    for p in cands:
        if "fraud" in p.parts:
            continue
        f = verify.extract(p, deep=False)
        if f["c2pa"].get("verdict") == "official" and f["c2pa"].get("model") == model:
            if not prefer_relay or "relay" in p.parts:
                return p, f
    raise SystemExit(f"refs/ 里没有 {model} 的官方正品")


def run(cmd):
    subprocess.run(cmd, check=True)


def append_box(src_with_box, dst, kind="c2pa"):
    """把 src 的 C2PA uuid 盒原样追加到 dst 末尾（顶层、不移动 mdat → 视频照常可播）。"""
    off, size = mp4box.find_uuid_box(src_with_box, kind)[0]
    blob = Path(src_with_box).read_bytes()[off:off + size]
    with open(dst, "ab") as f:
        f.write(blob)


def patch_bytes(src, dst, old, new):
    b = Path(src).read_bytes()
    assert len(old) == len(new) and old in b, "patch 目标不存在"
    Path(dst).write_bytes(b.replace(old, new, 1))


def make_forged_manifest(src, dst):
    """用 c2patool 自带测试证书给视频签一份“看起来像官方”的清单。"""
    man = {
        "claim_generator_info": [{"name": "c2pa-rs", "version": "0.78.4"}],
        "assertions": [{"label": "c2pa.actions.v2", "data": {"actions": [{
            "action": "c2pa.created", "softwareAgent": {"name": "Volcengine_Ark_CN", "version": "1.0.0"},
            "parameters": {"model_name": "doubao-seedance-2-5", "name": "Volcengine_Ark_CN",
                           "log_id": "ATIABogFAKEFAKEFAKE0AAAAA", "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
            "digitalSourceType": "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"}]}}],
    }
    mf = OUT / "_forged_manifest.json"
    mf.write_text(json.dumps(man))
    p = subprocess.run(["c2patool", str(src), "-m", str(mf), "-o", str(dst), "-f"], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr[:400])


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    g25, f25 = pick("seedance-2.5", prefer_relay=True)
    gmini, fmini = pick("seedance-2.0-mini")
    try:
        gfast, _ = pick("seedance-2.0-fast")
    except SystemExit:
        gfast = gmini
    other = next((p for p in sorted(ROOT.glob("refs/*/*.mp4")) if any(k in p.parent.name for k in ("kling", "wan", "hailuo", "grok"))), None)
    claim25 = {"model": "seedance-2.5", "resolution": "480p", "ratio": "16:9", "duration": 4, "audio": True}
    t_now = time.time()
    cases = []

    def case(cid, name, path, claim, expect, note, api_meta=None):
        cases.append({"id": cid, "name": name, "file": str(Path(path).relative_to(ROOT)), "claim": claim,
                      "expect": expect, "note": note, "api_meta": api_meta or {"t_submit": t_now - 120, "t_done": t_now}})

    # G* 对照组：refs 里每条官方正品按真实参数声明，必须判 GENUINE（测误报）
    gi = 0
    for p in sorted(ROOT.glob("refs/**/*.mp4")):
        if "fraud" in p.parts:
            continue
        f = verify.extract(p, deep=False)
        c2 = f["c2pa"]
        if c2.get("verdict") != "official":
            continue
        v = f["video"]
        hits = [h for h in __import__("vfp.catalog", fromlist=["x"]).models_with_dims(v["width"], v["height"]) if h[0] == c2["model"]]
        res, ratio = (hits[0][1], hits[0][2]) if hits else ("480p", "16:9")
        t = verify._iso(c2["time"])
        gi += 1
        case(f"G{gi}", f"对照：正品 {c2['model']} {res}（{'中转' if 'relay' in p.parts else 'OpenRouter'}）", p,
             {"model": c2["model"], "resolution": res, "ratio": ratio, "duration": round((v["frames"] - 1) / 24), "audio": True},
             "GENUINE", "", {"t_submit": t - 100, "t_done": t + 30, "usage_tokens": v["width"] * v["height"] * v["frames"] / 1024})
    t25 = verify._iso(f25["c2pa"]["time"])
    case("F0", "对照：正品 Seedance 2.5", g25, claim25, "GENUINE", "未做任何改动",
         {"t_submit": t25 - 100, "t_done": t25 + 30, "usage_tokens": 854 * 480 * 97 / 1024})
    # F1 直接拿 mini 冒充 2.5
    p = OUT / "F1_mini_as_25.mp4"; shutil.copy(gmini, p)
    case("F1", "换型号：mini 原片冒充 2.5", p, claim25, "MISMATCH", "便宜 4–5 倍的 mini 原样转交")
    # F2 mini 改尺寸到 2.5 像素表 + 去清单
    p = OUT / "F2_mini_resized_stripped.mp4"
    run(FF + ["-i", str(gmini), "-vf", "scale=854:480:flags=lanczos", "-c:v", "libx264", "-crf", "11",
              "-preset", "veryfast", "-c:a", "copy", "-map_metadata", "-1", str(p)])
    case("F2", "换型号+改尺寸到 2.5 像素表+剥清单", p, claim25, "SUSPECT", "攻击者知道 2.5/2.0 尺寸差，重编码到 854×480")
    # F3 超分：480p 正品 2.5 放大到 720p 冒充 720p
    p = OUT / "F3_upscale_480_to_720.mp4"
    run(FF + ["-i", str(g25), "-vf", "scale=1280:720:flags=lanczos", "-c:v", "libx264", "-crf", "11",
              "-preset", "veryfast", "-c:a", "copy", str(p)])
    case("F3", "超分冒充：480p 放大成 720p 卖 720p 价", p, dict(claim25, resolution="720p"), "SUSPECT", "720p 价格是 480p 的 2.25 倍")
    # F3b 超分后再把原清单贴回去（想骗过“有没有清单”这一关）
    p2 = OUT / "F3b_upscale_keep_manifest.mp4"; shutil.copy(p, p2); append_box(g25, p2)
    case("F3b", "超分 + 把原片清单贴回去", p2, dict(claim25, resolution="720p"), "TAMPERED", "清单签名真、但绑定的内容哈希对不上")
    # F4 凑时长：4s 循环成 8s
    p = OUT / "F4_loop_4s_to_8s.mp4"
    run(FF + ["-stream_loop", "1", "-i", str(g25), "-c:v", "libx264", "-crf", "11", "-preset", "veryfast",
              "-c:a", "aac", "-t", "8.04", str(p)])
    case("F4", "凑时长：4s 循环成 8s 卖 8s 价", p, dict(claim25, duration=8), "SUSPECT", "按秒计费的直接翻倍")
    # F5 凑时长：尾部冻结 3s
    p = OUT / "F5_freeze_tail.mp4"
    run(FF + ["-i", str(g25), "-vf", "tpad=stop_mode=clone:stop_duration=3", "-c:v", "libx264", "-crf", "11",
              "-preset", "veryfast", "-af", "apad", "-t", "7.04", str(p)])
    case("F5", "凑时长：末帧冻结 3s", p, dict(claim25, duration=7), "SUSPECT", "")
    # F6 慢放凑时长：0.5 倍速（逐帧复制）
    p = OUT / "F6_slowmo_dup.mp4"
    run(FF + ["-i", str(g25), "-vf", "setpts=2*PTS,fps=24", "-c:v", "libx264", "-crf", "11", "-preset", "veryfast",
              "-af", "atempo=0.5", str(p)])
    case("F6", "慢放凑时长：0.5× 逐帧复制", p, dict(claim25, duration=8), "SUSPECT", "")
    # F7 补帧：抽成 12fps 再插值回 24fps
    p = OUT / "F7_12fps_interp.mp4"
    run(FF + ["-i", str(g25), "-vf", "fps=12,minterpolate=fps=24:mi_mode=blend", "-c:v", "libx264", "-crf", "11",
              "-preset", "veryfast", "-c:a", "copy", str(p)])
    case("F7", "补帧：低帧率插值成 24fps", p, claim25, "SUSPECT", "低档/逆向渠道常见 12–16fps")
    # F8 移植清单：mini 改尺寸后贴上正品 2.5 的清单
    p = OUT / "F8_transplant_manifest.mp4"
    run(FF + ["-i", str(gmini), "-vf", "scale=854:480", "-c:v", "libx264", "-crf", "11", "-preset", "veryfast",
              "-c:a", "copy", "-map_metadata", "-1", str(p)])
    append_box(g25, p)
    case("F8", "移植清单：mini 视频 + 正品 2.5 的 C2PA 盒", p, claim25, "TAMPERED", "")
    # F9 篡改清单里的型号字段（字节级等长替换 mini→2.5 写法）
    p = OUT / "F9_patch_model_name.mp4"
    patch_bytes(gfast, p, b"seedance-2-0-fast", b"seedance-2-5-fast")
    case("F9", "篡改清单 model_name（fast→2-5）", p, claim25, "FORGED", "签名覆盖清单内容，任何改动都会让签名失效")
    # F10 自签伪造清单
    p = OUT / "F10_forged_manifest.mp4"
    tmp = OUT / "_f10_src.mp4"
    run(FF + ["-i", str(gmini), "-vf", "scale=854:480", "-c:v", "libx264", "-crf", "11", "-preset", "veryfast",
              "-c:a", "copy", "-map_metadata", "-1", str(tmp)])
    try:
        make_forged_manifest(tmp, p)
        case("F10", "自签伪造清单（声称 Volcengine_Ark_CN / seedance-2-5）", p, claim25, "FORGED", "用 c2patool 测试证书签名")
    except Exception as e:
        print("F10 生成失败：", e)
    # F11 缓存重放：旧正品冒充新任务
    case("F11", "缓存重放：旧的正品 2.5 冒充新任务", g25, claim25, "MISMATCH/SUSPECT", "模拟 1 小时后的新任务拿到同一条视频",
         {"t_submit": t25 + 3600, "t_done": t25 + 3700})
    # F12 假音轨：换成静音
    p = OUT / "F12_silent_audio.mp4"
    run(FF + ["-i", str(gmini), "-f", "lavfi", "-i", "anullsrc=r=32000:cl=stereo", "-map", "0:v", "-map", "1:a",
              "-c:v", "copy", "-c:a", "aac", "-shortest", str(p)])
    append_box(gmini, p)
    case("F12", "假音轨：无声模型 + 静音轨冒充有声", p, dict(claim25, model="seedance-2.0-mini", resolution="480p"), "TAMPERED", "")
    # F13 重编码偷码率
    p = OUT / "F13_recompress.mp4"
    run(FF + ["-i", str(g25), "-c:v", "libx264", "-crf", "34", "-preset", "veryfast", "-c:a", "copy", str(p)])
    case("F13", "重编码压码率（省带宽/存储）", p, claim25, "SUSPECT", "")
    # F14 计费虚报：交付 480p，账单按 1080p
    case("F14", "计费虚报：交 480p，按 1080p tokens 记账", g25, claim25, "SUSPECT", "",
         {"t_submit": t25 - 100, "t_done": t25 + 30, "usage_tokens": 1920 * 1080 * 97 / 1024})
    # F15 跨厂商冒充
    if other:
        p = OUT / "F15_other_vendor_as_seedance.mp4"
        run(FF + ["-i", str(other), "-vf", "scale=854:480,fps=24", "-c:v", "libx264", "-crf", "11", "-preset", "veryfast",
                  "-c:a", "aac", "-ar", "32000", str(p)])
        case("F15", f"跨厂商冒充：{other.parent.name} 改尺寸冒充 Seedance 2.5", p, claim25, "SUSPECT", "")

    results = []
    for c in cases:
        r = verify.verify(ROOT / c["file"], claim=c["claim"], api_meta=c["api_meta"])
        detected = r["verdict"] not in ("GENUINE", "CONSISTENT")
        ok = (not detected) if c["expect"] == "GENUINE" else detected
        fails = [f"{x['layer']}/{x['id']}" for x in r["checks"] if x["result"] == "fail"]
        results.append({**c, "verdict": r["verdict"], "correct": ok, "failed_checks": fails,
                        "identified": r["identified"][:2]})
        print(f"{c['id']:<4} {c['name'][:34]:<36} → {r['verdict']:<10} {'✓' if ok else '✗'}  {', '.join(fails)[:120]}")
    rep = ROOT / "reports"
    (rep / "fraud-matrix.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str))
    n_ok = sum(r["correct"] for r in results)
    lines = [f"# 造假检出矩阵（{time.strftime('%Y-%m-%d %H:%M')}）", "", f"正确 {n_ok}/{len(results)}", "",
             "| ID | 造假手段 | 声明 | 结论 | 正确 | 触发的检查 |", "|---|---|---|---|---|---|"]
    for r in results:
        cl = f"{r['claim'].get('model')} {r['claim'].get('resolution')} {r['claim'].get('duration')}s"
        lines.append(f"| {r['id']} | {r['name']} | {cl} | {r['verdict']} | {'✓' if r['correct'] else '✗'} | {'<br>'.join(r['failed_checks'][:6])} |")
    (rep / "fraud-matrix.md").write_text("\n".join(lines) + "\n")
    print(f"\n正确 {n_ok}/{len(results)} → reports/fraud-matrix.md")


if __name__ == "__main__":
    main()
