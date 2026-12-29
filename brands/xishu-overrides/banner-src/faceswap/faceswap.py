"""把真人照片的脸按关键点对齐贴回 AI 合影，保证长相与本人一致。
用法: faceswap.py 合影.png 输出.png 左1照片 左2照片 ...（按画面从左到右的顺序）"""
import sys, cv2, numpy as np, mediapipe as mp
FM = mp.solutions.face_mesh
OVAL = [10,338,297,332,284,251,389,356,454,323,361,288,397,365,379,378,400,377,152,148,176,149,150,136,172,58,132,93,234,127,162,21,54,103,67,109]
# 对齐用的稳定点：眼角、眉、鼻、嘴角、下巴、颧骨
ALIGN = [33,133,362,263,70,300,1,4,61,291,199,152,234,454,168,6]
def marks(img, n):
    with FM.FaceMesh(static_image_mode=True, max_num_faces=n, refine_landmarks=True, min_detection_confidence=.3) as fm:
        r = fm.process(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    h, w = img.shape[:2]
    out = [np.array([(p.x*w, p.y*h) for p in f.landmark], np.float32) for f in (r.multi_face_landmarks or [])]
    return sorted(out, key=lambda a: a[:,0].mean())
def group_marks(img, n):
    # 超宽图直接跑 FaceMesh 会被缩得太小：先用 Haar 找脸框，再对每个脸框的方形裁剪单独跑
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    cc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    boxes = sorted(cc.detectMultiScale(g, 1.1, 6, minSize=(80, 80)), key=lambda b: -b[2]*b[3])[:n]
    res = []
    for x, y, w, h in boxes:
        c = int(max(w, h)*1.9); cx, cy = x+w//2, y+h//2
        x0, y0 = max(0, cx-c//2), max(0, cy-c//2); crop = img[y0:y0+c, x0:x0+c]
        m = marks(crop, 1)
        if m: res.append(m[0] + np.array([x0, y0], np.float32))
    return sorted(res, key=lambda a: a[:,0].mean())
def lab_match(src, dst, m):
    s = cv2.cvtColor(src, cv2.COLOR_BGR2LAB).astype(np.float32); d = cv2.cvtColor(dst, cv2.COLOR_BGR2LAB).astype(np.float32)
    k = m > .5
    for c in range(3):
        ms, ss = s[...,c][k].mean(), s[...,c][k].std()+1e-6; md, sd = d[...,c][k].mean(), d[...,c][k].std()+1e-6
        # 亮度只校正均值、对比度轻微靠拢，色度完全对齐目标
        g = 1.0 if c == 0 else sd/ss
        if c == 0: g = (sd/ss)**.5
        s[...,c] = (s[...,c]-ms)*g + md
    return cv2.cvtColor(np.clip(s,0,255).astype(np.uint8), cv2.COLOR_LAB2BGR)
group = cv2.imread(sys.argv[1]); out = group.copy(); srcs = sys.argv[3:]
T = group_marks(group, len(srcs)); print("faces in group:", len(T))
assert len(T) == len(srcs)
for tl, sp in zip(T, srcs):
    src = cv2.imread(sp); sl = marks(src, 1)[0]
    M, _ = cv2.estimateAffinePartial2D(sl[ALIGN], tl[ALIGN], method=cv2.LMEDS)
    warped = cv2.warpAffine(src, M, (group.shape[1], group.shape[0]), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
    wl = (np.c_[sl, np.ones(len(sl))] @ M.T).astype(np.float32)
    mask = np.zeros(group.shape[:2], np.uint8)
    # 取真人脸轮廓与 AI 脸轮廓的交集，避免贴出边界
    m1 = np.zeros_like(mask); cv2.fillConvexPoly(m1, cv2.convexHull(wl[OVAL].astype(np.int32)), 255)
    m2 = np.zeros_like(mask); cv2.fillConvexPoly(m2, cv2.convexHull(tl[OVAL].astype(np.int32)), 255)
    mask = cv2.bitwise_and(m1, m2)
    fh = np.ptp(tl[:,1]); k = max(3, int(fh*.06)) | 1
    mask = cv2.erode(mask, np.ones((k,k),np.uint8))
    mf = cv2.GaussianBlur(mask.astype(np.float32)/255, (0,0), fh*.035)
    core = cv2.erode(mask, np.ones((k*2+1,k*2+1),np.uint8)).astype(np.float32)/255
    warped = lab_match(warped, group, core)
    # 泊松融合：边界颜色与 AI 皮肤自动衔接，消除肤色接缝；再用羽化遮罩柔化最外圈
    ys, xs = np.where(mask > 0); x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    pad = 6; sub = warped[y0-pad:y1+pad+1, x0-pad:x1+pad+1]; msub = mask[y0-pad:y1+pad+1, x0-pad:x1+pad+1]
    blended = cv2.seamlessClone(sub, out, msub, (int((x0+x1)/2), int((y0+y1)/2)), cv2.NORMAL_CLONE)
    out = (blended*mf[...,None] + out*(1-mf[...,None])).astype(np.uint8) if False else blended
    print(sp, "scale %.2f" % np.sqrt(abs(np.linalg.det(M[:,:2]))), "face h %.0f" % fh)
cv2.imwrite(sys.argv[2], out)
