#!/usr/bin/env python3
"""从 refs/ 里的真实出片学“型号画像”，写 vfp/profiles.json。

标签来源（只用可信标签）：
  * 有官方 C2PA 签名的视频 → 用清单里的 model_name（密码学标签，最可信）
  * OpenRouter 官方渠道且无 C2PA 的厂商（可灵/海螺/万相/Grok/Seedance 1.5）→ 用 OpenRouter 模型目录名
造假测试产物（refs/fraud/）和来路不明的中转站出片不参与学习。
"""
import json, sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vfp import verify  # noqa: E402

DIR_LABEL = {
    "bytedance__seedance-1-5-pro": "seedance-1.5-pro",
    "kwaivgi__kling-v3.0-std": "kling-v3", "kwaivgi__kling-v3.0-pro": "kling-v3",
    "minimax__hailuo-3-max": "hailuo-3", "minimax__hailuo-3": "hailuo-3",
    "alibaba__wan-3.0": "wan-3.0", "x-ai__grok-imagine-video-1.5-lite": "grok-imagine-1.5",
}


def main():
    prof = defaultdict(lambda: defaultdict(set))
    samples = defaultdict(list)
    for mp4 in sorted(ROOT.glob("refs/**/*.mp4")):
        if "fraud" in mp4.parts:
            continue
        f = verify.extract(mp4, deep=False)
        c2 = f["c2pa"]
        if c2.get("verdict") == "official" and c2.get("model"):
            label, src = c2["model"], "c2pa"
        elif mp4.parent.name in DIR_LABEL:
            label, src = DIR_LABEL[mp4.parent.name], "openrouter-official"
        else:
            print("跳过（无可信标签）", mp4.relative_to(ROOT), c2.get("verdict"))
            continue
        v, a, c = f["video"], f["audio"] or {}, f["container"]
        p = prof[label]
        p["encoder_tag"].add(c["encoder_tag"])
        p["structure_hash"].add(c["structure_hash"])
        p["codec"].add(f"{v['codec']}/{v['profile']}")
        p["pix_fmt"].add(v["pix_fmt"])
        p["dims"].add(f"{v['width']}x{v['height']}")
        p["fps"].add(v["fps"])
        sig = v.get("encoder_sei")
        p["x264"].add(json.dumps(sig, sort_keys=True) if sig else None)
        p["audio"].add(f"{a.get('codec')}/{a.get('sample_rate')}/{a.get('channels')}" if a else "none")
        p["c2pa"].add(bool(c2.get("present")))
        samples[label].append({"file": str(mp4.relative_to(ROOT)), "label_source": src, "bpp": v["bpp"],
                               "signer": c2.get("signer"), "frames": v["frames"]})
        print(f"{label:<20} ← {mp4.relative_to(ROOT)} ({src})")
    out = {}
    for k, p in prof.items():
        out[k] = {kk: sorted(vv, key=lambda x: (x is None, str(x))) for kk, vv in p.items()}
        bpps = [s["bpp"] for s in samples[k] if s["bpp"]]
        out[k]["bpp_range"] = [min(bpps), max(bpps)] if bpps else None
        out[k]["n_samples"] = len(samples[k])
        out[k]["samples"] = samples[k]
    (ROOT / "vfp" / "profiles.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
    print("写入 vfp/profiles.json：", {k: v["n_samples"] for k, v in out.items()})


if __name__ == "__main__":
    main()
