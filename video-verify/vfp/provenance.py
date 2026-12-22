"""密码学/合规层指纹：C2PA 签名清单 + TC260 (GB 45438-2025) AIGC 隐式标识。

为什么这是“唯一官网指纹”：
  BytePlus ModelArk 出片时在 MP4 顶层 uuid 盒里嵌了 C2PA 清单，内含 model_name / log_id / 时间，
  并用 Byteplus Pte. Ltd. 的 GlobalSign 组织验证证书签名；清单里的 c2pa.hash.bmff.v3 把整份视频内容
  （除 ftyp/free/uuid 外）绑定成 SHA-256。中转站：
    * 换模型 → model_name 直接写着真实模型；
    * 超分/转码/截断/补帧 → bmffHash 不匹配；
    * 把正品清单移植到别的视频上 → bmffHash 不匹配；
    * 自己伪造清单 → 没有 BytePlus 私钥，签名链到不了 GlobalSign 或主体不是 BytePlus；
    * 删掉清单 → “2.x 正品必有清单”这条规则直接判缺失。
  唯一绕不过去的是“缓存重放”（拿一条旧的正品视频冒充新任务）→ 用清单时间 + log_id 去重来抓。
"""
import json, re, shutil, subprocess
from pathlib import Path

TRUST = Path(__file__).with_name("trust")
ROOT_PEM = TRUST / "globalsign_secure_mail_root_r45.pem"

# 已知“官方出片方”签名主体（组织名 + 组织标识，取自证书 Subject，由 CA 做过组织验证）
OFFICIAL_SIGNERS = {
    "BytePlus ModelArk (海外 · ByteDance)": {"O": "Byteplus Pte. Ltd.", "organizationIdentifier": "NTRSG-202024632W"},
    "火山方舟 Volcengine Ark (国内 · 北京火山引擎)": {"O": "北京火山引擎科技有限公司", "organizationIdentifier": "NTRCN-91110108MA01R70K8D"},
}
# 两家都由 GlobalSign GCC R45 SMIME CA 2025 → GlobalSign Secure Mail Root R45 签发（2026-10 实测）
# 清单 model_name → 归一化型号
MODEL_NAME_MAP = {
    "dreamina-seedance-2-5": "seedance-2.5", "doubao-seedance-2-5": "seedance-2.5",
    "dreamina-seedance-2-0": "seedance-2.0", "doubao-seedance-2-0": "seedance-2.0",
    "dreamina-seedance-2-0-fast": "seedance-2.0-fast", "doubao-seedance-2-0-fast": "seedance-2.0-fast",
    "dreamina-seedance-2-0-mini": "seedance-2.0-mini", "doubao-seedance-2-0-mini": "seedance-2.0-mini",
}

TC260_FIELDS = ("Label", "ContentProducer", "ProduceID", "ReservedCode1",
                "ContentPropagator", "PropagateID", "ReservedCode2")


def normalize_model_name(name):
    if not name:
        return None
    n = name.lower()
    base = re.sub(r"-\d{6}$", "", n)  # 只去掉结尾的 -260628 版本日期；带其它后缀的变体原样保留，不并入正式型号
    return MODEL_NAME_MAP.get(base, n)


def _subject_fields(pem):
    out = subprocess.run(["openssl", "x509", "-noout", "-subject", "-nameopt", "sep_multiline,utf8"],
                         input=pem.encode(), capture_output=True).stdout.decode()
    f = {}
    for line in out.splitlines()[1:]:
        if "=" in line:
            k, v = line.strip().split("=", 1)
            f[k.strip()] = v.strip()
    fp = subprocess.run(["openssl", "x509", "-noout", "-fingerprint", "-sha256"], input=pem.encode(),
                        capture_output=True).stdout.decode().strip().split("=")[-1]
    f["sha256"] = fp
    return f


def c2pa(path):
    """返回 dict：present / trusted / hash_ok / signer / model_name / log_id / time / failures / verdict。"""
    res = {"present": False, "tool": bool(shutil.which("c2patool"))}
    if not res["tool"]:
        res["verdict"] = "unknown"; res["note"] = "未安装 c2patool（brew install c2patool）"
        return res
    try:
        p = subprocess.run(["c2patool", str(path), "trust", "--trust_anchors", str(ROOT_PEM)],
                           capture_output=True, text=True, timeout=120)
        d = json.loads(p.stdout)
        if not d.get("active_manifest") or d["active_manifest"] not in d.get("manifests", {}):
            raise ValueError("no active manifest")
    except subprocess.TimeoutExpired:
        res["verdict"] = "unknown"; res["note"] = "c2patool 超时"
        return res
    except Exception:
        err = (p.stderr or p.stdout).strip()[:300]
        res["verdict"] = "absent"
        res["note"] = err or "无 C2PA 清单"
        return res
    res["present"] = True
    am = d["manifests"][d["active_manifest"]]
    vr = (d.get("validation_results") or {}).get("activeManifest") or {}
    succ = [x["code"] for x in vr.get("success", [])]
    fail = [x["code"] for x in vr.get("failure", [])] + [x["code"] for x in d.get("validation_status") or []
                                                         if x["code"] not in [y["code"] for y in vr.get("failure", [])]]
    res["validation_state"] = d.get("validation_state")
    res["success_codes"] = succ
    res["failures"] = sorted(set(fail))
    res["hash_ok"] = "assertion.bmffHash.match" in succ and not any("bmffHash" in c or "dataHash" in c for c in fail)
    res["signature_ok"] = "claimSignature.validated" in succ
    res["chain_trusted"] = "signingCredential.trusted" in succ
    res["claim_generator"] = [g.get("name") + "/" + str(g.get("version")) for g in am.get("claim_generator_info", [])]
    acts = [a for a in am.get("assertions", []) if a["label"].startswith("c2pa.actions")]
    if acts:
        a0 = acts[0]["data"]["actions"][0]
        prm = a0.get("parameters") or {}
        res["action"] = a0.get("action")
        res["software_agent"] = (a0.get("softwareAgent") or {}).get("name") if isinstance(a0.get("softwareAgent"), dict) else a0.get("softwareAgent")
        res["digital_source_type"] = (a0.get("digitalSourceType") or "").rsplit("/", 1)[-1]
        res["model_name"] = prm.get("model_name")
        res["model"] = normalize_model_name(prm.get("model_name"))
        res["log_id"] = prm.get("log_id")
        res["time"] = prm.get("time") or a0.get("when")
    si = am.get("signature_info") or {}
    res["issuer_display"] = si.get("issuer")
    res["cert_serial"] = si.get("cert_serial_number")
    # 签名主体核验：证书链到 GlobalSign 根之后，还要核对 Subject 组织 —— 任何人都能买 S/MIME 证书
    try:
        certs = subprocess.run(["c2patool", str(path), "--certs"], capture_output=True, text=True, timeout=60).stdout
    except subprocess.TimeoutExpired:
        certs = ""
    pems = re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", certs, re.S)
    if pems:
        leaf = _subject_fields(pems[0])
        res["signer_subject"] = {k: leaf.get(k) for k in ("O", "organizationIdentifier", "CN", "C", "sha256")}
        res["signer"] = None
        for name, want in OFFICIAL_SIGNERS.items():
            if all(leaf.get(k) == v for k, v in want.items()):
                res["signer"] = name
    # 清单自身完整性：断言哈希/签名任何不符都说明清单被改过（与“视频内容被改”分开判）
    content_codes = ("bmffHash", "dataHash")
    res["manifest_integrity_ok"] = not any(
        ("mismatch" in c.lower() or "invalid" in c.lower() or "missing" in c.lower())
        and not any(k in c for k in content_codes) for c in res["failures"])
    if not res["signature_ok"] or not res.get("signer") or not res["manifest_integrity_ok"]:
        res["verdict"] = "forged"        # 签名坏了 / 签名者不是官方 / 清单内容被篡改
    elif not res["hash_ok"]:
        res["verdict"] = "tampered"      # 正品清单，但视频内容被动过（转码/超分/移植）
    elif res["chain_trusted"] and res.get("validation_state") == "Trusted" and not res["failures"]:
        # 白名单式判定：任何未预期的失败码（吊销、超出有效期、general.error…）都不能算 official
        res["verdict"] = "official"
    else:
        res["verdict"] = "untrusted"
    return res


def tc260(xmp_packets):
    """解析 GB 45438-2025 隐式标识（XMP 里 TC260 命名空间的 AIGC 字段，常见为 JSON 串）。"""
    out = []
    for x in xmp_packets or []:
        if "AIGC" not in x and "TC260" not in x.upper():
            continue
        item = {"raw": x[:2000]}
        m = re.search(r"AIGC\s*=\s*[\"']({.*?})[\"']", x, re.S) or re.search(r"<[^>]*AIGC[^>]*>\s*({.*?})\s*<", x, re.S)
        if m:
            try:
                item["fields"] = json.loads(m.group(1).replace("&quot;", '"'))
            except Exception:
                item["fields_raw"] = m.group(1)[:500]
        else:
            item["fields"] = {k: v for k in TC260_FIELDS
                              for v in re.findall(rf"{k}[\"'=:>\s]+([^\"'<,}}]+)", x)[:1]}
        cp = (item.get("fields") or {}).get("ContentProducer", "")
        if isinstance(cp, str) and len(cp) >= 22 and cp.startswith("00"):
            item["producer_uscc"] = cp[4:22]  # GB 45438：第 5–22 位是统一社会信用代码
        out.append(item)
    return out
