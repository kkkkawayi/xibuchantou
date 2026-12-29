import sys, json, cv2, numpy as np
sys.argv=['x']; exec(open('../team9/faceswap.py').read().split('group = cv2.imread')[0])
img=cv2.imread('swap.png'); T=group_marks(img,4); H,W=img.shape[:2]; info=[]
for i,t in enumerate(T):
    cx=int(t[:,0].mean()); x0=max(0,min(W-H,cx-H//2))
    cv2.imwrite(f'c{i}.png', img[:, x0:x0+H]); info.append(dict(x0=x0, lm=t.tolist()))
json.dump(info, open('crops.json','w')); print([d['x0'] for d in info])
