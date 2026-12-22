# 聚合中转站企业测试

面向企业/国企客户的**白标 LLM API 聚合中转站**。同一套内核，换一个品牌包就是另一家企业的站点。

底座是开源的 new-api（`v1.0.0-rc.46`），外面加了三层自研件：
按余额限并发的**闸门**、**收款适配层**、**开票服务**；再把边缘、容器、配置按企业验收标准加固了一遍。

---

## 先看这三套界面（本轮要你审的）

本地起静态服务后打开：

```bash
cd ~/Desktop/聚合中转站企业测试
python3 -m http.server 8800 --bind 127.0.0.1
```

| 方案 | 地址 | 设计方向 |
| --- | --- | --- |
| **A 极简政务蓝** | <http://127.0.0.1:8800/brands/guoyun-zhishu/> | 靛墨 + 纸白，宋体标题，发丝线结构。记忆点：首屏「多个上游穿过同一道闸口」的线图 |
| **B 未来国资科技** | <http://127.0.0.1:8800/brands/zhongke-yunjie/> | 暗色仪表盘，单一蓝。记忆点：首屏底部全幅吞吐曲线 |
| **C 国匠留白** | <http://127.0.0.1:8800/brands/huachen-yunwang/> | 冷白纸 + 墨 + 一枚朱红印章，竖排中文标题 |
| **D 客户真实 logo 变体** | 待你指定企业后生成 | 整站挂「演示环境·非官方站点」水印 + Basic Auth + noindex，只做离线/受控演示 |

三套都是**虚构品牌**。真实企业 logo 只走 D 变体，且不公网裸奔——用别家商标做成对外可收款的
"官方站点"属于冒用商标，见 `docs/合规与许可证说明.md`。

控制台（已换皮）：<http://127.0.0.1:8089/>（管理员账号在 `deploy/admin.local.env`）。

---

## 跑起来

```bash
cd deploy
bash gen-env.sh                      # 生成 .env（幂等，密钥随机）
docker compose --profile edge --profile test up -d --build

# 初始化 + 下发品牌与安全配置
cd ..
python3 ops/relayctl.py setup
python3 ops/relayctl.py brand guoyun-zhishu
python3 ops/relayctl.py guard
python3 ops/relayctl.py dilige
python3 ops/relayctl.py pricing
python3 ops/relayctl.py channels

# 把上游前端产物换成我方品牌（白标的关键一步）
python3 tools/vendor_frontend.py --base http://127.0.0.1:8089 --brand guoyun-zhishu
```

端口：营销站 `8088`，控制台/API `8089`，new-api 直连 `3100`，闸门 `3101`，收款 `3102`，开票 `3103`。

---

## 验一遍

| 命令 | 验什么 | 期望 |
| --- | --- | --- |
| `python3 ops/e2e.py --base http://127.0.0.1:8089` | 建号→开 Key→调用→计量→开票→对账 | 全绿 |
| `python3 ops/verify_hardening.py --base http://127.0.0.1:8089` | 34 项加固逐条核验 | 34/34 |
| `python3 privacy/canary.py --base http://127.0.0.1:8089 --auto-key` | 对话正文零留存 | CLEAN（0 命中） |
| `python3 ops/scan_traces.py --base http://127.0.0.1:8089` | 上游品牌痕迹 | 0 命中 |
| `python3 ops/loadtest.py --users 100 --concurrency 40 --seconds 30` | 并发与账务一致性 | 差额 0 |
| `python3 ops/redteam_regress.py` | 红队 4 个问题的回归 | 7/7 已修复 |

报告都落在 `reports/`。

### 实测数据（本机 Docker Desktop）

| 规模 | 请求 | 吞吐 | p50 / p95 / p99 | 错误 | 账务 |
| --- | ---: | ---: | --- | ---: | --- |
| 50 账号 / 20 并发 | 7,352 | 367 req/s | 56 / 71 / 87 ms | 0 | 差额 0 |
| 100 账号 / 40 并发 | 13,910 | 462 req/s | 85 / 128 / 169 ms | 0 | 差额 0 |
| **1000 账号 / 150 并发** | 52,978 | **879 req/s** | 167 / 299 / 373 ms | 0 | 差额 0 |

上游是确定性假上游（每次固定 1000 输入 / 500 输出 token），所以"余额变化 == 笔数 × 单笔费用"能断言到 0 差额。

---

## 目录

```
brands/<slug>/        品牌包：index.html + theme.css + brand.json
site/shared/          跨品牌共用样式基元
site/skin.js          控制台换肤脚本（nginx 注入，不改源码）
tools/                nginx 配置生成、前端产物品牌化
deploy/               compose、nginx、gate、pay、invoice
ops/                  配置下发、e2e、加固核验、压测、痕迹扫描
privacy/              金丝雀验证
reports/              每次测试的留证
docs/                 报价表、合规与许可证、加固清单、红队报告…
```

---

## 关键设计

**白标不改源码。** 品牌数据走 new-api 的 `options` 表（`provision` 幂等下发）；
前端产物里的模板字符串由 `tools/vendor_frontend.py` 在构建时替换；
控制台用 nginx 注入 `skin.js` 补最后一点。升级上游时重跑这两个脚本即可。

**多品牌 = 一品牌一实例。** new-api 没有多租户（官方 PR 已关闭），所以按域名分发到不同容器 + 独立库，
不搞共享后端的伪多租户——避免 OAuth 回调、passkey RPID、邮件模板串号。

**并发透支靠闸门堵。** new-api 官方明确不修配额 TOCTOU（issue #5690，"需要严格控制额度请自行二开"）。
`deploy/gate` 在转发前按账户在途占用 × 单笔均价对比余额，超出直接 429。

**零留存是可验证的。** 见 `docs/隐私清白验证.md` 与 `privacy/canary.py`。

---

## 还没做完

- 真实上游（阿里云百炼 / DeepSeek 官方）的密钥还没填，现在是假上游跑通全链路。
- 真实开票要接诺诺/百望，得先有运营主体的营业执照与税号。
- `216.36.109.6` 的部署没做——从本机连不上：本机公网出口就是它，而它是 Clash 的代理节点，
  连它会回环（`kex_exchange_identification: Connection closed`）。修法是先加直连规则：
  `python3 ~/Desktop/api-hub/ops/clash_direct_rule.py 216.36.109.6`。
- 渠道 `base_url` 的 SSRF 只能靠管理员权限约束，上生产要加宿主机的 `DOCKER-USER` 出站规则（见红队复测报告）。
- 商用授权买断还在走流程，买断前界面保留 AGPL 要求的署名与项目链接。
