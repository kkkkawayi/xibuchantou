# 西枢词元（xibuchantou.com）源码交接说明

本仓库是 **西枢词元 / 聚合中转站** 的完整源码快照（2026-12-21），用于项目交接。
本仓库是公开仓库，**不包含任何生产密钥、密码、数据库或用户数据**；服务器登录与各类密钥另行通过私有交接包移交。

## 线上信息（公开可查部分）

| 项 | 值 |
| --- | --- |
| 控制台 / API | https://api.xibuchantou.com |
| 营销站 | https://www.xibuchantou.com |
| 员工运营台 | https://staff.xibuchantou.com |
| 文档 / 模型广场 | https://api.xibuchantou.com/market/ |
| 价格接口 | https://api.xibuchantou.com/pricing.json |
| 服务器 | 腾讯云 CVM 北京 `101.43.161.190`（实例 `ins-q8wj01pp`，Ubuntu 22.04） |
| 部署目录（服务器） | `/home/ubuntu/xishu`（无 git，部署文件为直接拷贝；以本仓库为源码基线） |
| 备案 | 陕ICP备2026031614号 |

服务器部署近期的生产配置快照在 `deploy/nginx/prod/`（`relay.conf`、`security-headers.inc`），与本地开发版 `deploy/nginx/conf.d/relay.conf` 不同，线上以 `deploy/nginx/prod/` 为准。

## 目录结构

- `deploy/`：Docker Compose、nginx、gate（Go 限流/计费闸门与视频参数/素材/样片处理）、monitor（巡检、素材库代理、价格/日志折扣、任务 ID）、pay（农行收款码/支付宝适配）、invoice（开票）、sms（注册验证码）、staff（员工运营台）、plugins（new-api 任务插件）
- `ops/`：上游价格同步（灵鲸 + 电信 yys 线路）、定价保底、价格审计、sync/watch 脚本；`extra_models.json`、`price_guard.json`、`route_caps.json` 等配置
- `site/`：控制台注入脚本（`relay-console.js`、`relay-ext.js`、`relay-pages.js`、`relay-docs.js`、`skin.js`）、模型广场（`market/`）、文档页（`market/docs/`）
- `brands/`：白标品牌包（当前线上为 `brands/xishu`）
- `integrations/`：Toonflow 供应商插件、LibTV 桥接脚本/一键配置向导
- `tools/`：部署、HTTPS、前端白标等工具
- `docs/`：架构、运维手册、在线支付、ICP 备案、价格/接口说明等
- `video-verify/`：视频真伪验证（C2PA / 模型指纹）
- `site/market/docs/`：公开接口文档（Seedance 运营商线路、MAGI-2、示例响应、LibTV/Toonflow 接入、价格接口）

## 先读这些文档

1. `docs/运维与后台操作手册.md`
2. `docs/一页纸部署说明.md`
3. `docs/架构方案.md`
4. `docs/在线支付接入指南.md`、`docs/农行公户收款码接入.md`、`docs/支付宝切换对公收款.md`
5. `docs/ICP备案材料清单-20261101.md`
6. `docs/员工权限说明.md`

## 关键配置 / 运行说明

- 生产服务器：`ssh ubuntu@101.43.161.190`（sudo 免密，`sudo -i` 即 root）；登录凭据与 `.env`、上游密钥等只在私有交接包中。
- 容器：12 个运行中容器全部 `restart: unless-stopped`，`docker.service` enabled，服务器重启后自动恢复。
- 定时任务（root crontab）：证书续期（acme.sh DNS 验证）、每小时价格同步/2 分钟价格监听、每日价格审计、算力价同步等。
- 价格规则：灵鲸线路（普通 +3 点 / 代理 +1 点，不封顶）；电信/运营商 yys 线路按 `ops/price_guard.json` 动态计算（当前 t/p 组结算 6 折，普通 6.5 折 / 代理 6.1 折，全分辨率统一，含 4K）。所有价格写入、官方价审计、网站文档自动同步见 `ops/sync_upstream.py`、`ops/price_guard.py`、`ops/audit_pricing.py`、`ops/audit_official_prices.py`、`ops/sync_telecom_prices.py`。
- 前端说明：
  - 控制台首页 = new-api 控制台嵌入 `/market/` iframe（`relay-console.js` 通过 postMessage 推送主题、语言、登录态与代理价目录）。
  - 代理账号（用户分组 `agent`）的模型价格目录只通过 `relay-console.js` 拉取 `/public/catalog-agent` 后推给 iframe；`market.js` 收到目录后按目录签名去重，避免宿主 class 变化重发同一目录导致抽屉被 `render()` 关闭（2026-12-21 修复）。

## 安全提示

- 不要在本仓库提交任何 `.env`、密钥、密码、数据库文件、用户数据或备份。
- 部署前请改掉各类默认口令与测试账号；生产凭据见私有交接包，交接完成后请轮换。
