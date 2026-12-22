"""把细分结论收敛成对外展示的三档：验证通过 / 可疑模型 / 虚假模型，并给一句话理由。"""

LEVEL = {
    "GENUINE": "pass",
    "MISMATCH": "fake", "FORGED": "fake", "TAMPERED": "fake",
    "SUSPECT": "suspect", "CONSISTENT": "suspect", "INVALID": "suspect", "NO_VIDEO": "suspect",
}
LABEL = {"pass": "验证通过", "suspect": "可疑模型", "fake": "虚假模型"}

_REASON = {
    "c2pa.model": "官方签名里写的真实型号与宣称不符",
    "c2pa.content_hash": "官方签名对不上视频内容（被转码/超分/移植过）",
    "c2pa.signature": "签名清单被篡改",
    "c2pa.chain": "签名方不是字节官方（伪造清单）",
    "c2pa.present": "缺少官方签名清单（正品 Seedance 2.x 都带）",
    "c2pa.freshness": "签名时间与任务时间对不上（疑似旧视频重放）",
    "dims": "分辨率像素与该型号官方规格不符",
    "dims_owner": "分辨率属于别的型号",
    "bit_depth": "位深与官方规格不符",
    "frames": "帧数与宣称时长不符（凑时长/补帧）",
    "encoder_profile": "编码参数不像官方出片流水线",
    "usage_tokens": "计费 tokens 与交付视频对不上",
    "freeze_loop": "画面有循环/冻结（凑时长）",
    "interpolation": "画面有插帧痕迹",
    "audio_silent": "音轨是静音（假装有声）",
    "audio_track": "缺少音轨",
    "mov444": "mov 输出不是 2.5 官方格式",
    "playable": "不是完整可解码的视频",
}


def summarize(result):
    """result: verify.verify() 的返回（或 {'verdict': 'NO_VIDEO', ...}）。"""
    v = result.get("verdict", "SUSPECT")
    level = LEVEL.get(v, "suspect")
    fails = [c for c in result.get("checks", []) if c["result"] == "fail"]
    order = list(_REASON)
    fails.sort(key=lambda c: order.index(c["id"]) if c["id"] in order else 99)
    if level == "pass":
        c2 = (result.get("features") or {}).get("c2pa") or {}
        reason = f"官方签名确认：{c2.get('model_name')}（{c2.get('signer') or '官方'}）"
    elif fails:
        reason = _REASON.get(fails[0]["id"], fails[0]["detail"][:60])
    elif v == "CONSISTENT":
        reason = "没有官方签名可核验，规格未见矛盾但无法证明"
    else:
        reason = result.get("reason") or "无法完成验证"
    return {"level": level, "label": LABEL[level], "verdict": v, "reason": reason}
