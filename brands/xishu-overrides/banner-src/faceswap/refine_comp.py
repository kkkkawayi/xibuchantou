import json, cv2, numpy as np
info=json.load(open('crops.json')); pick=['f0b','f1a','f2b','f3a']
out=cv2.imread('swap.png').astype(np.float32); H,W=out.shape[:2]
for d,p in zip(info,pick):
    x0=d['x0']; lm=np.array(d['lm']); f=cv2.resize(cv2.imread(p+'.png'),(H,H),interpolation=cv2.INTER_AREA).astype(np.float32)
    base=out[:,x0:x0+H]
    fw=np.ptp(lm[:,0]); fh=np.ptp(lm[:,1]); cx=lm[:,0].mean()-x0; cy=lm[:,1].mean()
    m=np.zeros((H,H),np.float32); cv2.ellipse(m,(int(cx),int(cy+.15*fh)),(int(fw*.95),int(fh*1.3)),0,0,360,1,-1)
    m=cv2.GaussianBlur(m,(0,0),fh*.12)[...,None]
    # 轻微对齐整体色调，避免融合圈外有色差
    ring=(m[...,0]>.05)&(m[...,0]<.4)
    for c in range(3): f[...,c]+= (base[...,c][ring].mean()-f[...,c][ring].mean())
    out[:,x0:x0+H]=f*m+base*(1-m)
cv2.imwrite('final.png',np.clip(out,0,255).astype(np.uint8))
