# 上游接口文档归档

> 说明：本文件多为 2026-11 的历史归档记录；后续 4K 已于 2026-12-03 开放（t 组官转），价格规则与当前官方价请以 `site/market/docs/seedance-yys.html`、`ops/extra_models.json`、`ops/price_guard.json` 为准。

- `Seedance-ND-接口文档-v1.1-20261123.md`：运营商（西部产投 / 电信智云）2026-11-23 发来的《Seedance ND 接口文档》v1.1（群内第 11 版）。原文照存，未改。

## 与我们实现的对应关系

| 上游文档 | 本站 |
|---|---|
| `BASE_URL=https://aigw.telecomjs.com` | `https://api.xibuchantou.com`（白标，客户看不到上游域名） |
| 模型 `doubao-seedance-2-0-s1-nd` / `2-5-s1-nd` | 对外 `doubao-seedance-2-0-260128` / `doubao-seedance-2-5-260628`，兼容 `*-s1-nd`、`/yys`、`/dx` 旧写法 |
| `POST /api/v3/contents/generations/tasks` 等原生写法 | 已支持（monitor `asset.py` 翻译层，见第 6 节文档） |
| `POST /v1/api/asset?Action=…` 素材库 | 已支持，并按用户隔离、记归属（monitor `asset.py`） |
| 素材通道 `AssetProvider`（天翼云默认 / `volcengine` 火山） | 2026-11-23 已支持：按素材组 / 素材记住通道，查改删自动补；来源不匹配（409）自动换通道重试并纠正记录 |
| 真人 H5 会话 | 已支持（`CreateVisualValidateSession` / `GetVisualValidateResult`，等待中报 `PENDING`） |
| 4K（文档写 2.0 支持） | 2026-12-03 起已开放：4K 走 t 组官转 ndyjy4（2026-12-16 核对官方价 2.0 26/16、2.5 31/19 元/M） |
| 价格表（46/28/51/31/26/16、70/42/77/46+4K 31/19） | 当前价格规则见 `site/market/docs/seedance-yys.html` 第 10 节与 `ops/price_guard.json`（历史 11-20 为 7 折/6.6 折，已多次调整） |

## 2026-11-23 群聊里的配额说法（未写进上游文档）

- 模型 RPM 各 12,000、并发各 200（高级权益包；达到 200 后可申请提到 300、400…）；
- 素材 QPM 200、素材库容量 5,000,000 个；
- 素材可选天翼云对象存储（无容量限制）或火山素材库，逻辑相同；
- 4K 暂不支持。

## 2026-11-24 上游对素材通道的最新口径（用户转达，覆盖上条素材限流）

- 素材按通道分两类：**天翼云对象存储 = 无限素材并发**；**火山原生素材库 = 有限 300 RPM**。
- **默认不传 `AssetProvider` 走天翼云**；客户确实要用火山官方素材库时才加 `"AssetProvider":"volcengine"`（请求 JSON 顶层，不是 URL 参数）。
- 本站实现：客户不传就不带上游字段，跟随上游默认（天翼云）；显式 `volcengine` 才走火山。素材组 / 素材的通道记在本站 `asset_owner.provider`，查改删自动补；来源不匹配自动换通道重试并纠正记录。
- 文档 `site/market/docs/seedance-yys.html` 第 1、5 节已按此口径更新（含 429 `TooManyRequests` 与降级到天翼云的建议），PDF 同步。

零成本复核（服务器直连上游，用渠道 503 的 key，全部用非法 `ratio=7:3` 让请求在创建任务前被拒，0 成本）：

- 并发 20 / 100 / 210 条同时发 → 全部返回 400（ratio 非法），**没有再出现 429201**（2026-11-22 同一 key 20 条时是 10 受理 + 10×429201）；
- 同一分钟 410 条 → **没有 429202**（2026-11-22 是 10 次/分钟）；
- 说明并发 / RPM 限制确实已放宽；但非法请求不占用任务并发名额，**200 个并发任务本身没有用真实任务验证**（真实任务会产生视频费用）。

## 2026-12-15 上游口径（用户转达，已反映到接口文档）

- 「上传素材用 URL 接口，火山的素材并发有点小；用 URL 接口的话没有并发限制。现在接的是 t 组。」
- 实测：t 组 key 的素材库只有火山原生通道（`ark-media-asset.tos-cn-beijing.volces.com`），传 `AssetProvider=volcengine` 会被拒（`AssetProvider is supported only by channel 1`）；p 组 key 素材库默认天翼云（`zhenjiang1.zos.ctyun.cn`，不限并发）+ volcengine 可选。
- 站点处理（2026-12-15 18:15 北京 已完成切换，用户确认「要切过去」）：
  - 文档改为推荐素材直接用公网 URL 写进生成请求 `content`（URL 直传，不经过素材库，没有素材并发限制）；同时文档已改写素材库说明：统一走火山原生素材库（限 300 RPM），`AssetProvider` 旧参数会被忽略，同一账号的素材/素材组无论用哪个令牌都能访问。
  - monitor 素材库默认 key 已切到 t 组（`deploy/.env`：`ASSET_UPSTREAM_KEY` = `/etc/relay/t4k.env`；新增 `ASSET_UPSTREAM_KEY_LEGACY` = 旧 p 组 key `/etc/relay/dx2.env`）。新素材组/素材/认证会话走 t 组（火山素材库）；历史 583 条归属记录（440 素材/92 组/49 认证）迁移为 `upkey=p`，按记录自动走 p 组 key 继续可访问；同一用户跨 key 跨令牌统一可见（`asset_owner.upkey` + monitor 按 key 路由，列表跨 key 合并分页）。
  - 旧的 p 组 key 仍需保留，直到旧素材处理完；如果 p key 停用，旧素材将无法再访问。

## 2026-12-29 线路 / 上游模型名对照（控制台改渠道前先看）

电信 aigw 当前 `/v1/models` 实测（t key 与 p key）：

- **t 组（官转，线上 yys 渠道全部走这组，key `/etc/relay/t4k.env`）**：`doubao-seedance-2-0-ndyjy4`、`doubao-seedance-2-0-fast-ndyjy4`、`doubao-seedance-2-0-mini-ndyjy4`、`doubao-seedance-2-5-ndyjy4`、`doubao-seedance-2-5-flash-ndyjy4`（2.0 / 2.5 支持 4K；fast / mini / 2.5-flash 仅 480p / 720p，2.5-flash 不支持 draft）
- **p 组（《Seedance ND 接口文档》的 ND 网关，key `/etc/relay/dx2.env`）**：`doubao-seedance-2-0-s1-nd`、`doubao-seedance-2-5-s1-nd`（没有 fast / mini / 2.5-flash；实测不支持 4K；4K 请求由闸门 upshim 自动换 t 组模型 + t key）
- 裸 `-nd` 名字（`doubao-seedance-2-0-nd`、`doubao-seedance-2-5-flash-nd`）上游**不存在**，t / p 两个 key 提交都回 404 `InvalidEndpointOrModel.NotFound`。

要点：渠道 `model_mapping` 写的是上游真实接入点名称（t 组 `*-ndyjy4`、p 组 `*-s1-nd`），不是「线路名」；**换组必须同时换 key**（t key 调 s1-nd 404，p key 调 ndyjy4 404）；`base_url` 保持 `http://gate:8081`（4K 分流、失败任务状态改写、素材 URL 改写、渠道连接测试都靠它）；新模型要先登记 `ops/extra_models.json` 再跑同步，价格由平台统一维护（普通 6.5 折 / 代理 6.1 折），不要在控制台手填。渠道配置体检：`sudo python3 ops/check_yys_channels.py --fix`（每小时同步后也会自动跑一次）。

## 2026-12-29 全部 yys 渠道切换到 ND 线路（seedance | p）+ Seedance 2.6

- 智云门户「模型广场」ND 线路（`seedance | p` 聚合组，新 key `key-nd`，6 个模型）：
  `doubao-seedance-2-0-s1-nd`、`doubao-seedance-2-5-s1-nd`、`doubao-seedance-2-0-mini-nd`、`doubao-seedance-2-0-fast-nd`、`doubao-seedance-2-5-flash-nd`、`doubao-seedance-2-6-nd`。
- 门户限时折扣（成本）：ND 除 2.6 外 5.8 折（0.58）、ND 2.6 6.5 折（0.65）；旧 t 组（`*-ndyjy4`）5.9 折（0.59，仅兜底）。
- 对外售价（2026-12-29 起）：成本 + 7 个点（普通）/ +3 个点（代理）→ 非 2.6 ND 模型 6.5 / 6.1 折（与之前一致）；2.6 7.2 / 6.8 折。
- ND 线路实测**原生支持 4K**（2.0 / 2.5 / 2.6；单测 4k + 非法时长返回 duration 校验，说明分辨率通过）；mini / fast / 2.5-flash 仍仅 480p / 720p；**2.6 无 480p**、不支持样片模式、支持 mp4/mov、时长 4–30 或 -1。
- 因此不再需要闸门 `GATE_SHIM_4K_MODELS` 把 s1-nd 切到 t 组 ndyjy4（4K 直接走 ND key）；t 组 key `/etc/relay/t4k.env` 留作旧渠道/兜底，旧 p key `/etc/relay/dx2.env` 继续给 monitor 旧素材（legacy）使用。
- 新 key 文件：服务器 `/etc/relay/nd.env`（root 600；不写明文到记忆）。渠道 key / mapping 全部改为 ND 线路。
