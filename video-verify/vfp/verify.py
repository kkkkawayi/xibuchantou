"""判定引擎：一份视频（+ 可选的声明参数 + 可选的 API 响应）→ 逐层检查 → 真实来源排名 + 结论。

结论等级：
  GENUINE      密码学层确认：官方签名、内容未被改动、型号与声明一致
  MISMATCH     密码学层或规格层确认：实际型号/参数与声明不一致（掉包、降级、超分冒充等）
  TAMPERED     官方签名存在但内容被改动过（转码/超分/截断/移植清单）
  FORGED       带了清单但签名无效或签名者不是官方（伪造出处）
  SUSPECT      无密码学证据，规格/编码器/画面层出现与声明矛盾的迹象
  CONSISTENT   无密码学证据，但各层都与声明一致（只能说“没发现问题”，不是证明）
"""
import json, re, subprocess, time
from datetime import datetime, timezone
from pathlib import Path

from . import mp4box, provenance, visual, catalog


def ffprobe(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
                       capture_output=True, text=True, timeout=60)
    return json.loads(p.stdout or "{}")


def _x264_sig(text):
    if not text or "options:" not in text:
        return None
    opts = dict(kv.split("=", 1) for kv in text.split("options:")[1].split() if "=" in kv)
    keep = ("me", "subme", "analyse", "ref", "bframes", "b_pyramid", "keyint", "keyint_min", "rc", "crf",
            "rc_lookahead", "mbtree", "aq", "lookahead_threads", "8x8dct", "cabac", "trellis", "weightp", "scenecut")
    m = re.search(r"core (\d+)", text)
    core = f"x264 core {m.group(1)}" if m else text.split(" - ")[0].strip()
    return {"core": core, **{k: opts[k] for k in keep if k in opts}}


def extract(path, deep=True):
    """全部可观测特征。"""
    path = Path(path)
    fp = ffprobe(path)
    box = mp4box.parse(path)
    v = next((s for s in fp.get("streams", []) if s.get("codec_type") == "video"), {})
    a = next((s for s in fp.get("streams", []) if s.get("codec_type") == "audio"), {})
    vt = next((t for t in box["tracks"] if t.get("handler_type") == "vide"), {})
    at = next((t for t in box["tracks"] if t.get("handler_type") == "soun"), {})
    sei = next((s["text"] for s in vt.get("sei", []) if "text" in s), None)
    fr = v.get("r_frame_rate", "0/1").split("/")
    fps = round(int(fr[0]) / max(1, int(fr[1])), 3) if len(fr) == 2 else None
    nb = int(v.get("nb_frames") or vt.get("sample_count") or 0)
    w, h = v.get("width"), v.get("height")
    br = int(v.get("bit_rate") or 0)
    f = {
        "file": str(path), "size": path.stat().st_size,
        "container": {"encoder_tag": (fp.get("format", {}).get("tags") or {}).get("encoder"),
                      "major_brand": box.get("major_brand"), "compatible_brands": box.get("compatible_brands"),
                      "top_level": box["top_level"], "structure_hash": box["structure_hash"],
                      "faststart": box["moov_before_mdat"], "mvhd_creation_time": (box.get("mvhd") or {}).get("creation_time"),
                      "text_tags": box["text_tags"], "uuid_boxes": [(u["kind"], u["size"]) for u in box["uuid_boxes"]]},
        "video": {"codec": v.get("codec_name"), "profile": v.get("profile"), "level": v.get("level"),
                  "pix_fmt": v.get("pix_fmt"), "width": w, "height": h, "fps": fps, "frames": nb,
                  "duration": float(v.get("duration") or 0), "bitrate": br,
                  "bpp": round(br / (w * h * fps), 4) if br and w and h and fps else None,
                  "color": [v.get("color_range"), v.get("color_space"), v.get("color_primaries")],
                  "has_b_frames": vt.get("has_ctts"), "sync_samples": vt.get("sync_sample_count"),
                  "timescale": (vt.get("mdhd") or {}).get("timescale"), "handler": vt.get("handler_name"),
                  "encoder_sei": _x264_sig(sei), "encoder_sei_raw": (sei or "")[:300]},
        "audio": ({"codec": a.get("codec_name"), "profile": a.get("profile"), "sample_rate": int(a.get("sample_rate") or 0),
                   "channels": a.get("channels"), "frames": int(a.get("nb_frames") or 0),
                   "duration": float(a.get("duration") or 0), "handler": at.get("handler_name")} if a else None),
        "xmp": box["xmp_packets"],
    }
    f["c2pa"] = provenance.c2pa(path)
    f["tc260"] = provenance.tc260(box["xmp_packets"])
    if deep:
        f["visual"] = visual.analyze(path)
    return f


# ---------- 来源识别（不看声明） ----------

def _match_profile(f, prof):
    """与一个实测型号画像的匹配度（0–1）+ 命中/冲突的特征。"""
    hits, conflicts = [], []

    def chk(name, val, allowed):
        if not allowed:
            return
        (hits if val in allowed else conflicts).append(f"{name}={val}")

    v, a, c = f["video"], f["audio"] or {}, f["container"]
    chk("encoder_tag", c["encoder_tag"], prof.get("encoder_tag"))
    chk("structure", c["structure_hash"], prof.get("structure_hash"))
    chk("codec", f"{v['codec']}/{v['profile']}", prof.get("codec"))
    chk("pix_fmt", v["pix_fmt"], prof.get("pix_fmt"))
    chk("dims", f"{v['width']}x{v['height']}", prof.get("dims"))
    chk("fps", v["fps"], prof.get("fps"))
    sig = v.get("encoder_sei") or {}
    chk("x264", json.dumps(sig, sort_keys=True) if sig else None, prof.get("x264"))
    chk("audio", f"{a.get('codec')}/{a.get('sample_rate')}/{a.get('channels')}" if a else "none", prof.get("audio"))
    chk("c2pa", f["c2pa"].get("present"), prof.get("c2pa"))
    tot = len(hits) + len(conflicts)
    return (len(hits) / tot if tot else 0.0), hits, conflicts


def identify(f, profiles=None):
    profiles = profiles if profiles is not None else catalog.load_profiles()
    c2 = f["c2pa"]
    # 只有“官方且内容未改”时清单里的型号才代表这份视频；tampered 的清单可能是从别的视频移植来的
    if c2.get("verdict") == "official" and c2.get("model"):
        return [{"model": c2["model"], "score": 1.0, "basis": "C2PA 官方签名清单 model_name=" + str(c2.get("model_name"))}]
    ranked = []
    for name, prof in profiles.items():
        s, hits, conf = _match_profile(f, prof)
        ranked.append({"model": name, "score": round(s, 3), "hits": hits, "conflicts": conf, "basis": "实测画像匹配"})
    dims = catalog.models_with_dims(f["video"]["width"], f["video"]["height"])
    for r in ranked:
        if dims and not any(d[0] == r["model"] for d in dims) and catalog.SPECS.get(r["model"], {}).get("resolutions"):
            r["score"] = round(r["score"] * 0.5, 3)
            r["conflicts"].append("尺寸不在该型号官方像素表")
    ranked.sort(key=lambda r: -r["score"])
    enc_alien = ranked and all(any(c.startswith(("encoder_tag=", "x264=")) for c in r["conflicts"]) for r in ranked)
    if ranked and (ranked[0]["score"] < 0.85 or enc_alien):
        ranked.insert(0, {"model": "非官方直出（二次编码/未知来源）", "score": round(1 - ranked[0]["score"], 3),
                          "basis": "封装/编码器参数与所有已知官方出片画像都不符；最接近：" + ranked[0]["model"],
                          "hits": [], "conflicts": []})
    return ranked[:6]


# ---------- 声明核验 ----------

def _iso(ts):
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def verify(path, claim=None, api_meta=None, deep=True, seen_log_ids=None):
    """claim: {model, resolution, ratio, duration, audio(bool), output_format}
       api_meta: {t_submit, t_done, usage_tokens, task_id, video_url, resp_model}"""
    claim = claim or {}
    api_meta = api_meta or {}
    f = extract(path, deep=False)
    if not f["video"]["codec"] or not f["video"]["width"] or "moov" not in f["container"]["top_level"]:
        return {"verdict": "INVALID", "claim": claim, "identified": [], "features": f,
                "checks": [{"layer": "文件", "id": "playable", "result": "fail", "severity": "high",
                            "detail": "不是可解码的完整 MP4/MOV（缺 moov 或无视频流：截断/下载不完整/非视频）"}]}
    if deep:
        f["visual"] = visual.analyze(path)
    v, a, c2 = f["video"], f["audio"], f["c2pa"]
    checks = []

    def add(layer, cid, ok, msg, severity="high"):
        checks.append({"layer": layer, "id": cid, "result": ("pass" if ok is True else "fail" if ok is False else "info"),
                       "severity": severity, "detail": msg})

    model = claim.get("model")
    spec = catalog.SPECS.get(model, {})

    # 1 密码学层
    if c2.get("present"):
        sig_ok = bool(c2.get("signature_ok") and c2.get("manifest_integrity_ok", True))
        add("密码学", "c2pa.signature", sig_ok,
            f"签名{'有效' if c2.get('signature_ok') else '无效'}、清单{'完整' if c2.get('manifest_integrity_ok', True) else '被改过（' + ','.join(c2.get('failures') or []) + '）'}；签发方={c2.get('signer') or (c2.get('signer_subject') or {}).get('O')}")
        add("密码学", "c2pa.chain", bool(c2.get("chain_trusted") and c2.get("signer")),
            f"证书链到 GlobalSign 根且主体为官方：{c2.get('signer') or '否'}")
        add("密码学", "c2pa.content_hash", c2.get("hash_ok"), "清单绑定的视频内容哈希" + ("一致" if c2.get("hash_ok") else "不一致（文件被转码/超分/截断/移植过）"))
        if model:
            add("密码学", "c2pa.model", c2.get("model") == model, f"清单 model_name={c2.get('model_name')} → {c2.get('model')}；声明={model}")
        t = _iso(c2.get("time") or "")
        if not t and api_meta.get("t_submit"):
            add("密码学", "c2pa.freshness", False, "清单里没有可解析的生成时间，无法排除缓存重放")
        if t and api_meta.get("t_submit"):
            fresh = (api_meta["t_submit"] - 300) <= t <= (api_meta.get("t_done") or time.time()) + 300
            add("密码学", "c2pa.freshness", fresh, f"清单生成时间 {c2.get('time')}；任务提交于 {datetime.fromtimestamp(api_meta['t_submit'], timezone.utc).isoformat(timespec='seconds')}" + ("" if fresh else "（早于提交 → 缓存重放）"))
        if seen_log_ids is not None and c2.get("log_id"):
            add("密码学", "c2pa.log_id_unique", c2["log_id"] not in seen_log_ids, f"log_id={c2['log_id']}" + ("" if c2["log_id"] not in seen_log_ids else " 已出现过 → 重放"))
    else:
        exp = spec.get("c2pa_expected")
        add("密码学", "c2pa.present", False if exp else None,
            "无 C2PA 清单" + ("；官方 BytePlus 出片的 Seedance 2.x 都带清单 → 被剥离/重编码/非官方渠道" if exp else "（该型号官方出片本就不带或未知）"),
            "high" if exp else "info")
    if f["tc260"]:
        add("合规", "tc260", None, "TC260 隐式标识：" + json.dumps([x.get("fields") for x in f["tc260"]], ensure_ascii=False)[:300], "info")

    # 2 规格层
    if model and spec.get("resolutions") and claim.get("resolution"):
        exp = catalog.expected_dims(model, claim["resolution"], claim.get("ratio", "16:9"))
        if exp:
            add("规格", "dims", (v["width"], v["height"]) == tuple(exp),
                f"实际 {v['width']}×{v['height']}，{model} {claim['resolution']} {claim.get('ratio', '16:9')} 官方应为 {exp[0]}×{exp[1]}")
        other = [m for m, r, q in catalog.models_with_dims(v["width"], v["height"])]
        if exp and (v["width"], v["height"]) != tuple(exp) and other:
            add("规格", "dims_owner", False, f"该尺寸属于：{sorted(set(other))}")
        bd = (spec.get("bit_depth") or {}).get(claim["resolution"].lower())
        if bd:
            real_bd = 10 if "10" in (v["pix_fmt"] or "") else 8
            add("规格", "bit_depth", real_bd == bd, f"位深 {real_bd}bit（{v['pix_fmt']}），官方 {claim['resolution']} 应为 {bd}bit")
    # 2b 编码器层：与该型号官方出片流水线的实测画像比对（没有 C2PA 时这是主要证据）
    prof = catalog.load_profiles().get(model) if model else None
    if prof:
        exp = catalog.expected_dims(model, claim.get("resolution", ""), claim.get("ratio", "16:9")) if claim.get("resolution") else None
        if exp and f"{exp[0]}x{exp[1]}" not in prof.get("dims", []):
            add("编码器", "encoder_profile", None, f"{model} {claim.get('resolution')} 暂无实测画像，跳过编码器比对", "info")
        else:
            _, hits, conflicts = _match_profile(f, {k: prof.get(k) for k in ("encoder_tag", "codec", "pix_fmt", "fps", "x264", "audio", "structure_hash")})
            add("编码器", "encoder_profile", not conflicts,
                (f"与 {model} 官方出片画像冲突：{'; '.join(conflicts)}" if conflicts else f"与 {model} 官方出片画像一致（{len(hits)} 项）")
                + f"（画像样本 {prof.get('n_samples')} 条）", "medium")
    if spec.get("fps"):
        add("规格", "fps", abs((v["fps"] or 0) - spec["fps"]) < 0.01, f"帧率 {v['fps']}，官方 {spec['fps']}")
    if claim.get("duration") and spec.get("frames_rule") == "24*d+1":
        want = 24 * int(claim["duration"]) + 1
        add("规格", "frames", v["frames"] == want, f"帧数 {v['frames']}，{claim['duration']}s 官方应为 {want}（24×秒+1）")
    if claim.get("duration") and spec.get("durations"):
        lo, hi = spec["durations"]
        add("规格", "duration_range", lo <= int(claim["duration"]) <= hi, f"声明时长 {claim['duration']}s，{model} 官方区间 {lo}–{hi}s")
    if spec.get("audio") and claim.get("audio", True):
        add("规格", "audio_track", a is not None, "有音轨" if a else "无音轨（官方默认有声）")
    if claim.get("output_format") == "mov":
        add("能力", "mov444", (v["pix_fmt"] or "").startswith("yuv444") and (a or {}).get("codec", "").startswith("pcm"),
            f"mov 应为 H.264 yuv444p + PCM：实际 {v['pix_fmt']} + {(a or {}).get('codec')}")

    # 3 计费层（Ark 计费公式：tokens = 宽×高×帧数/1024）
    if api_meta.get("usage_tokens"):
        calc = v["width"] * v["height"] * v["frames"] / 1024
        add("计费", "usage_tokens", abs(api_meta["usage_tokens"] - calc) <= max(2, calc * 0.002),
            f"上报 {api_meta['usage_tokens']} tokens，按交付文件计算 {calc:.0f}（宽×高×帧/1024）")

    # 4 画面层
    vis = f.get("visual") or {}
    nat, tmp = vis.get("native") or {}, vis.get("temporal") or {}
    if nat.get("psnr_curve"):
        # 实测：经过 H.264 压缩后，超分与正品在这两个指标上重叠（正品 hf 0.097–0.154，480→720 超分 0.082），
        # 只作参考不计分；超分冒充靠 C2PA 哈希/缺失 + 像素表 + 编码器画像来抓。
        p50, p75 = nat["psnr_curve"].get("0.5"), nat["psnr_curve"].get("0.75")
        weak = (nat.get("hf_energy_ratio") or 1) < 0.085
        add("画面", "native_resolution", None,
            f"重采样残差 PSNR@0.5={p50}dB @0.75={p75}dB，高频能量占比 {nat.get('hf_energy_ratio')}"
            + ("（偏低，可能是放大来的，仅供参考）" if weak else "（仅供参考）"), "info")
    if tmp:
        add("画面", "freeze_loop", not (tmp.get("tail_freeze", 0) >= 6 or tmp.get("loop_hits", 0) >= 4 or tmp.get("dup_ratio", 0) >= 0.3),
            f"重复帧 {tmp.get('dup_ratio')}，尾部冻结 {tmp.get('tail_freeze')} 帧，循环命中 {tmp.get('loop_hits')}", "medium")
        add("画面", "interpolation", tmp.get("interp_parity_ratio", 1) >= 0.45,
            f"奇偶帧中点残差比 {tmp.get('interp_parity_ratio')}（<0.45 像补帧凑帧率）", "medium")
    au = vis.get("audio") or {}
    if a and au.get("max_db") is not None:
        add("画面", "audio_silent", au["max_db"] > -60, f"音轨峰值 {au['max_db']} dBFS" + ("（空音轨）" if au["max_db"] <= -60 else ""), "medium")
    ch = vis.get("chroma") or {}
    if "chroma_444_psnr_vs_420" in ch:
        add("画面", "chroma_444_real", ch["chroma_444_psnr_vs_420"] < 48,
            f"4:4:4 色度与“4:2:0 上采样”的 PSNR={ch['chroma_444_psnr_vs_420']}dB（过高=假 4:4:4）", "medium")

    # 5 协议层
    if api_meta.get("resp_model"):
        add("协议", "resp_model", None, f"轮询响应里的上游模型字段：{api_meta['resp_model']}", "info")
    if api_meta.get("video_url"):
        add("协议", "video_host", None, f"视频地址：{api_meta['video_url'][:120]}", "info")

    ranked = identify(f)
    fails_hi = [c for c in checks if c["result"] == "fail" and c["severity"] == "high"]
    fails_md = [c for c in checks if c["result"] == "fail" and c["severity"] == "medium"]
    crypto_fail = {c["id"] for c in fails_hi if c["layer"] == "密码学"}
    # 官方签名清单验签通过、内容哈希未改、清单型号与声明一致（否则 c2pa.model 是 high 级失败），就是正品：
    # 编码器画像、补帧等 medium 级启发式只是旁证，画像库没跟上官方新版流水线时会误报，不能盖过密码学证据
    if c2.get("verdict") == "official" and not fails_hi:
        verdict = "GENUINE"
    elif c2.get("verdict") == "tampered":
        verdict = "TAMPERED"
    elif c2.get("verdict") == "forged":
        verdict = "FORGED"
    elif "c2pa.model" in crypto_fail or any(c["id"] in ("dims", "dims_owner", "bit_depth", "frames", "mov444") for c in fails_hi):
        verdict = "MISMATCH"
    elif fails_hi or fails_md:
        verdict = "SUSPECT"
    else:
        verdict = "CONSISTENT"
    return {"verdict": verdict, "claim": claim, "identified": ranked, "checks": checks, "features": f}
