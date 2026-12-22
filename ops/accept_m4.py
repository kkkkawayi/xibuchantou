#!/usr/bin/env python3
"""M4 验收（交付齐套）：文档齐全 + 前三个里程碑验收全过 + 「删了能恢复」原地演练 + 仓库无密钥。

30 天缺陷修复期本身是时间条款，脚本管不了；这里验的是「缺陷期开始前，交付物是齐的、可复现的」。

原地恢复演练在 M3 的经销商实例（/tmp/m3dealer-*，一次性测试实例）上做，不碰本机开发栈：
  立即备份 → 误删一个客户（连同其 Key）→ 确认登录不了 → ops/restore.sh 恢复
  → 客户能登录、原来的 Key 能调用真实模型、闸门就绪、运营台能读账（只读授权已补回）。

用法：python3 ops/accept_m4.py
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleanroom as cr  # noqa: E402

ROOT = cr.ROOT
DOCS = {
    "一页纸部署说明.md": ["enable_https.sh", "install.sh"],
    "运维与后台操作手册.md": ["restore.sh"],
    "安全自查报告-OWASP.md": ["A01", "A10"],
    "备份恢复演练.md": ["恢复"],
    "合规与许可证说明.md": ["AGPL"],
    "架构方案.md": ["组件清单"],
    "品牌配置说明.md": ["品牌设置"],
    "员工权限说明.md": ["finance"],
    "在线支付接入指南.md": ["支付宝"],
    "私有仓库与代码托管.md": ["协作者"],
    "缺陷修复期登记表.md": ["缺陷"],
    "M1验收记录.md": ["30"],
}


def main():
    R = cr.Rows()
    print("M4 验收（交付齐套）\n")

    print("== A 文档 ==")
    for fn, words in DOCS.items():
        p = os.path.join(ROOT, "docs", fn)
        text = open(p, encoding="utf-8").read() if os.path.exists(p) else ""
        miss = [w for w in words if w not in text]
        R.rec("A 文档", fn, text and not miss, "缺关键词 %s" % miss if miss else "%d 行" % text.count("\n"))

    print("\n== B 前序里程碑 ==")
    for fn, label in (("m1-acceptance.json", "M1 本地一键跑通"), ("m2-rehearsal.json", "M2 生产形态预演"),
                      ("m3-acceptance.json", "M3 第二套实例+真实调用"), ("hardening.json", "加固自检"),
                      ("redteam-regress.json", "红队回归")):
        p = os.path.join(ROOT, "reports", fn)
        try:
            d = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError):
            R.rec("B 里程碑", label, False, "没有 reports/%s" % fn)
            continue
        failed = d.get("failed", d.get("open"))   # 红队回归报告用 open 表示「仍可复现」
        R.rec("B 里程碑", label, failed == 0, "%s，失败 %s" % (d.get("at", ""), failed))

    print("\n== C 删了能恢复（经销商测试实例上原地演练）==")
    m3 = json.load(open(os.path.join(ROOT, "reports", "m3-acceptance.json"), encoding="utf-8"))
    dst = m3["dir"]
    dep = os.path.join(dst, "deploy")
    ok = os.path.isdir(dep) and subprocess.run(["docker", "inspect", "m3dealer-postgres-1"],
                                               capture_output=True).returncode == 0
    if not R.rec("C 恢复", "M3 经销商实例在运行", ok, dst):
        return R.dump(os.path.join(ROOT, "reports", "m4-acceptance.json"))
    env = cr.read_env(os.path.join(dep, ".env"))
    nb = "http://127.0.0.1:%s" % env.get("NEWAPI_PORT", "3400")
    edge = "http://127.0.0.1:%s" % env.get("CONSOLE_PORT", "8489")
    adm = cr.read_env(os.path.join(dep, "admin.local.env"))
    ah, _ = cr.login(nb, adm["ADMIN_USER"], adm["ADMIN_PASS"])

    stamp = time.strftime("%H%M%S")
    cu, cp = "victim_%s" % stamp, "Vi!%sxQ9z" % stamp
    uid = cr.create_user(nb, ah, cu, cp, 1_000_000, "演练客户")
    uh, _ = cr.login(nb, cu, cp)
    key = cr.create_key(nb, uh, "演练Key")

    def psql(sql):
        p = subprocess.run(["docker", "exec", "-i", "m3dealer-postgres-1", "psql", "-U", "relay", "-d", "relay",
                            "-tA", "-v", "ON_ERROR_STOP=1"], input=sql, capture_output=True, text=True)
        return p.returncode, p.stdout.strip(), p.stderr.strip()

    rc, out, err, _ = cr.run(["docker", "compose", "--profile", "edge", "exec", "-T", "backup", "sh",
                              "/app/backup.sh", "once"], cwd=dep, timeout=300)
    newest = sorted(glob.glob(os.path.join(dep, "backups", "relay-*.tar.gz")), key=os.path.getmtime)[-1:]
    R.rec("C 恢复", "立即备份一份（backup.sh once）", rc == 0 and newest, os.path.basename(newest[0]) if newest else err[-120:])

    rc, out, err = psql("DELETE FROM tokens WHERE user_id = %d; DELETE FROM users WHERE id = %d; "
                        "SELECT count(*) FROM users WHERE id = %d;" % (uid, uid, uid))
    s, r = cr.http("POST", nb + "/api/user/login", {"username": cu, "password": cp})
    R.rec("C 恢复", "模拟误删客户后确实登录不了", out.endswith("0") and not r.get("success"),
          "库里剩 %s 条；登录：%s" % (out[-1:], r.get("message", "")[:40]))

    rc, out, err, dur = cr.run(["bash", "ops/restore.sh", newest[0], "--yes"], cwd=dst, timeout=900)
    R.rec("C 恢复", "ops/restore.sh 原地恢复成功", rc == 0, "耗时 %.0f 秒；%s" % (
        dur, " / ".join(l.strip() for l in out.splitlines() if "用户数" in l or "闸门" in l)[:120] or err[-150:]))

    s, r = cr.http("POST", nb + "/api/user/login", {"username": cu, "password": cp})
    R.rec("C 恢复", "被删客户回来了，能登录", r.get("success"), r.get("message", "")[:40] or "ok")
    t0 = time.time()
    while True:
        s, r = cr.http("POST", edge + "/v1/chat/completions", {
            "model": "deepseek-chat", "max_tokens": 400,
            "messages": [{"role": "user", "content": "回复两个字：恢复"}]}, {"Authorization": "Bearer " + key}, timeout=120)
        if s == 200 or time.time() - t0 > 45:
            break
        time.sleep(3)
    txt = ((r.get("choices") or [{}])[0].get("message") or {}).get("content", "") if s == 200 else str(r)[:80]
    R.rec("C 恢复", "他原来的 Key 照常调用真实模型", s == 200, "HTTP %s：%s" % (s, txt[:40]))
    rc, out, err = psql("SET ROLE staff_ro; SELECT count(*) FROM users;")
    last = out.splitlines()[-1] if out else ""
    R.rec("C 恢复", "运营台只读账号授权已补回（能读账）", rc == 0 and last.isdigit(), "users=%s" % last if last else err[-100:])
    rc, out, err = psql("SET ROLE staff_ro; SELECT key FROM channels LIMIT 1;")
    R.rec("C 恢复", "运营台仍读不到渠道密钥", rc != 0 and "permission denied" in err, err[-60:])

    print("\n== D 仓库卫生 ==")
    files = cr.git_files()
    pat = re.compile(rb"sk-[A-Za-z0-9]{32,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}"
                     rb"|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"   # JWT
                     rb"|qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=[0-9a-f-]{20,}")    # 企业微信 webhook
    hits = []
    for rel in files:
        p = os.path.join(ROOT, rel)
        if os.path.isfile(p) and os.path.getsize(p) < 5_000_000:
            if pat.search(open(p, "rb").read()):
                hits.append(rel)
    R.rec("D 仓库", "交付文件里没有真实密钥/私钥", not hits, hits or "%d 个文件扫描 0 命中" % len(files))
    st = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout
    n = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    R.rec("D 仓库", "提交记录完整（%s 个提交）" % n, int(n or 0) >= 1,
          "工作区有 %d 处未提交" % len(st.splitlines()) if st.strip() else "工作区干净")

    return R.dump(os.path.join(ROOT, "reports", "m4-acceptance.json"), {"drill_instance": dst})


if __name__ == "__main__":
    sys.exit(main())
