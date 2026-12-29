"""调 tokease 图像接口。用法: imggen.py MODEL OUT.png PROMPT_FILE SIZE [ref.jpg ...]"""
import base64, json, os, sys, time, urllib.request
model, out, pf, size, *refs = sys.argv[1:]
key = [l.split("=",1)[1].strip() for l in open(os.path.join(os.path.dirname(out) or ".", "tk.env")) if l.startswith("TK_KEY=")][0] if os.path.exists(os.path.join(os.path.dirname(out) or ".", "tk.env")) else os.environ["TK_KEY"]
body = {"model": model, "prompt": open(pf).read(), "size": size, "n": 1, "response_format": "url", "watermark": False}
if refs:
    imgs = ["data:image/jpeg;base64," + base64.b64encode(open(r, "rb").read()).decode() for r in refs]
    body["image"] = imgs if len(imgs) > 1 else imgs[0]
if False:
    body["sequential_image_generation"] = "disabled"
req = urllib.request.Request("https://tokease.cn/v1/images/generations", json.dumps(body).encode(),
    {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
t = time.time()
try:
    r = json.load(urllib.request.urlopen(req, timeout=600))
except urllib.error.HTTPError as e:
    print("HTTP", e.code, e.read()[:800].decode("utf8", "replace")); sys.exit(1)
d = r.get("data") or []
if not d:
    print(json.dumps(r, ensure_ascii=False)[:800]); sys.exit(1)
it = d[0]
data = base64.b64decode(it["b64_json"]) if it.get("b64_json") else urllib.request.urlopen(it["url"], timeout=300).read()
open(out, "wb").write(data)
print("OK", out, len(data), "%.1fs" % (time.time() - t), json.dumps(r.get("usage", {})))
