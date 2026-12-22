"""画面层取证：原生分辨率（抓超分冒充）、重复帧/循环/冻结（抓凑时长）、补帧（抓低帧率冒充 24fps）、
静音音轨（抓“假装有声”）、色度分辨率（抓 4:2:0 转 4:4:4 冒充 2.5 mov）。全部只用 OpenCV + numpy。
"""
import subprocess
import numpy as np

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None


def read_frames(path, max_frames=400):
    cap = cv2.VideoCapture(str(path))
    frames = []
    while len(frames) < max_frames:
        ok, f = cap.read()
        if not ok:
            break
        frames.append(f)
    cap.release()
    return frames


def _psnr(a, b):
    mse = np.mean((a.astype(np.float32) - b.astype(np.float32)) ** 2)
    return 99.0 if mse < 1e-6 else 10 * np.log10(255.0 ** 2 / mse)


def native_resolution(frames, scales=(0.5, 0.6, 0.667, 0.75, 0.85)):
    """重采样残差曲线：对帧做“缩到 s 倍再放回”，若视频本来就是从 s 倍尺寸超分上来的，
    这一步几乎不丢信息（PSNR 很高）。返回每个 s 的中位 PSNR 与估计的原生高度。"""
    if not frames:
        return {}
    idx = np.linspace(0, len(frames) - 1, min(8, len(frames))).astype(int)
    h, w = frames[0].shape[:2]
    curve = {}
    for s in scales:
        vals = []
        for i in idx:
            g = cv2.cvtColor(frames[i], cv2.COLOR_BGR2GRAY)
            sw, sh = max(16, int(round(w * s))), max(16, int(round(h * s)))
            small = cv2.resize(g, (sw, sh), interpolation=cv2.INTER_AREA)
            back = cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC)
            vals.append(_psnr(g[4:-4, 4:-4], back[4:-4, 4:-4]))
        curve[str(s)] = round(float(np.median(vals)), 2)
    # 高频能量占比（Nyquist 外圈 / 全部），超分视频外圈几乎为 0
    hf = []
    for i in idx:
        g = cv2.cvtColor(frames[i], cv2.COLOR_BGR2GRAY).astype(np.float32)
        F = np.abs(np.fft.fftshift(np.fft.fft2(g - g.mean())))
        cy, cx = g.shape[0] // 2, g.shape[1] // 2
        yy, xx = np.ogrid[:g.shape[0], :g.shape[1]]
        r = np.maximum(np.abs(yy - cy) / cy, np.abs(xx - cx) / cx)
        tot = F.sum() + 1e-9
        hf.append(float(F[r > 0.7].sum() / tot))
    return {"psnr_curve": curve, "hf_energy_ratio": round(float(np.median(hf)), 4), "frame_hw": [h, w]}


def temporal(frames):
    """重复帧比例、最长冻结段、循环（后段与前段高度相似）、补帧（隔帧≈相邻两帧平均）。"""
    if len(frames) < 4:
        return {}
    small = [cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (96, 54), interpolation=cv2.INTER_AREA).astype(np.float32)
             for f in frames]
    diffs = np.array([np.mean(np.abs(small[i + 1] - small[i])) for i in range(len(small) - 1)])
    dup = diffs < 0.35
    longest, cur = 0, 0
    for d in dup:
        cur = cur + 1 if d else 0
        longest = max(longest, cur)
    tail_freeze = 0
    for d in dup[::-1]:
        if not d:
            break
        tail_freeze += 1
    # 循环：第 i 帧与 ≥12 帧之后某帧几乎一致（排除静止画面：要求中间有明显运动）
    loop_hits = 0
    motion = float(np.median(diffs)) if len(diffs) else 0
    if motion > 0.8:
        n = len(small)
        for i in range(0, n, 3):
            for j in range(i + 12, n, 2):
                if np.mean(np.abs(small[i] - small[j])) < max(0.6, motion * 0.25):
                    loop_hits += 1
                    break
    # 补帧：中点预测残差在奇偶帧上呈两极化
    mid = np.array([np.mean(np.abs(small[i] - (small[i - 1] + small[i + 1]) / 2)) for i in range(1, len(small) - 1)])
    odd, even = mid[0::2], mid[1::2]
    interp_ratio = float((min(odd.mean(), even.mean()) + 1e-6) / (max(odd.mean(), even.mean()) + 1e-6)) if len(mid) > 6 else 1.0
    # 场景硬切（拼接多段凑时长）
    cuts = int(np.sum(diffs > max(25.0, 6 * (np.median(diffs) + 1e-6))))
    return {"frames": len(frames), "dup_ratio": round(float(dup.mean()), 3), "longest_freeze": int(longest),
            "tail_freeze": int(tail_freeze), "median_motion": round(motion, 3),
            "loop_hits": int(loop_hits), "interp_parity_ratio": round(interp_ratio, 3), "hard_cuts": cuts}


def chroma_detail(path):
    """解码成原生像素格式，看 U/V 平面是否真的有全分辨率细节（4:4:4 是否是 4:2:0 上采样冒充）。"""
    try:
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                "stream=width,height,pix_fmt", "-of", "csv=p=0", str(path)],
                               capture_output=True, text=True, timeout=30).stdout.strip().split(",")
        w, h, pf = int(probe[0]), int(probe[1]), probe[2]
    except Exception:
        return {}
    if not pf.startswith("yuv444"):
        return {"pix_fmt": pf}
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "yuv444p", "-"], capture_output=True, timeout=60).stdout
    if len(raw) < w * h * 3:
        return {"pix_fmt": pf}
    u = np.frombuffer(raw[w * h:2 * w * h], np.uint8).reshape(h, w).astype(np.float32)
    s = cv2.resize(cv2.resize(u, (w // 2, h // 2), interpolation=cv2.INTER_AREA), (w, h), interpolation=cv2.INTER_LINEAR)
    return {"pix_fmt": pf, "chroma_444_psnr_vs_420": round(_psnr(u, s), 2)}


def audio_stats(path):
    """音轨 RMS / 峰值（dBFS）。静音轨 = 中转站给不出声的模型硬塞了一条空音轨。"""
    out = subprocess.run(["ffmpeg", "-v", "info", "-i", str(path), "-map", "0:a:0?", "-af", "volumedetect",
                          "-f", "null", "-"], capture_output=True, text=True, timeout=60).stderr
    r = {}
    for line in out.splitlines():
        if "mean_volume" in line:
            r["mean_db"] = float(line.split(":")[-1].replace("dB", "").strip())
        if "max_volume" in line:
            r["max_db"] = float(line.split(":")[-1].replace("dB", "").strip())
    return r


def analyze(path):
    if cv2 is None:
        return {"error": "缺 opencv-python"}
    frames = read_frames(path)
    return {"native": native_resolution(frames), "temporal": temporal(frames),
            "chroma": chroma_detail(path), "audio": audio_stats(path)}
