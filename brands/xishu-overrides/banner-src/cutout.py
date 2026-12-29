"""白底 -> 透明：从边缘泛洪找背景（容差），背景里的淡色光晕按亮度转为半透明，然后裁到内容。"""
import sys, numpy as np, cv2
from PIL import Image
src, dst = sys.argv[1:3]
im = np.array(Image.open(src).convert("RGB")).astype(np.int16)
h, w, _ = im.shape
mn = im.min(axis=2); mx = im.max(axis=2)
# 近白：最小通道 > 228 且饱和度低
nearwhite = ((mn > 228) & (mx - mn < 26)).astype(np.uint8)
n, lab = cv2.connectedComponents(nearwhite, connectivity=4)
border = set(np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))) - {0}
bg = np.isin(lab, list(border))
# 前景 alpha：非背景=255；背景=0；边界羽化
alpha = np.where(bg, 0, 255).astype(np.uint8)
# 背景内的淡光晕（偏蓝紫的亮色）保留一部分：按与白的距离
edge = np.concatenate([im[0], im[-1], im[:, 0], im[:, -1]])
bgc = np.median(edge, axis=0)
dist = np.abs(im - bgc).max(axis=2).astype(np.float32)
soft = ((dist - 14) * 5).clip(0, 255).astype(np.uint8)
alpha = np.where(bg, np.minimum(soft, 255), alpha)
alpha = cv2.GaussianBlur(alpha, (3, 3), 0)
rgba = np.dstack([im.astype(np.uint8), alpha])
ys, xs = np.where(alpha > 40)
pad = 24
y0, y1 = max(ys.min() - pad, 0), min(ys.max() + pad, h); x0, x1 = max(xs.min() - pad, 0), min(xs.max() + pad, w)
crop = rgba[y0:y1, x0:x1]
# 补成正方形
ch, cw = crop.shape[:2]; s = max(ch, cw)
sq = np.zeros((s, s, 4), np.uint8); sq[(s - ch)//2:(s - ch)//2 + ch, (s - cw)//2:(s - cw)//2 + cw] = crop
Image.fromarray(sq).resize((1024, 1024), Image.LANCZOS).save(dst)
print(dst, s)
