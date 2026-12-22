# Toonflow 供应商：西枢词元（西部产投）

`xishu.ts` 是 Toonflow 2.x 的媒体供应商文件，让 Toonflow 画布的视频节点直接调用本站 Seedance 2.0 / 2.5。

- 对外地址：`https://api.xibuchantou.com/market/docs/toonflow/xishu.ts`（站点副本 `site/market/docs/toonflow/xishu.ts`，改完这里要同步复制过去）
- 版本清单：`site/market/docs/toonflow/xishu.json`，`checkForUpdates` 读它；发新版时同时改 `xishu.ts` 里的 `version` 和这个文件
- 用户指南：`site/market/docs/toonflow.html`
- 调用：`POST /v1/video/generations`（metadata + content）、`GET /v1/video/generations/{id}`；视频 / 音频 / 4MB 以上图片先传 `/v1/api/asset/upload`；余额读 `/api/usage/token/`
- 宿主规则（Toonflow `apps/server/src/utils/media/provider.ts`）：id/label/icon/readme/models 必须是字面量，version/rules 可用顶层 const；不能 import；运行在只有 Buffer/URL/AbortSignal/setTimeout 等的 VM 里，没有 console/crypto/structuredClone
