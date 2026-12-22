---
name: libtv-xishu
description: 用西枢词元（西部产投）的 Seedance 2.0 / 2.5 给 LibTV 画布里的视频节点出片，费用走西枢账户、不扣 LibTV 积分。用户说「用西枢给镜头 X 出片」「LibTV 里用西枢 / 西部产投的 Seedance」「这些视频节点用西枢生成」时使用。
---

# LibTV × 西枢词元

LibTV 不能填第三方 API Key。`libtv_xishu.py` 读 LibTV 视频节点的设置，调用西枢词元 Seedance 接口出片，再用 LibTV 官方 CLI 把成片写回同一个节点。

用户不想用命令行时，直接发一键配置页：https://api.xibuchantou.com/libtv （自动安装 LibTV CLI、登录、保存令牌、选择画布、生成桌面「西枢出片」图标）。最少两步需要用户操作：**浏览器登录 LibTV、粘贴西枢令牌**；多个画布需要选一下，没有画布可以一键新建；系统权限可能需要确认（macOS 首次打开、Windows SmartScreen 等）。

前提：已装 LibTV CLI 并 `libtv login web`；已 `python3 libtv_xishu.py login` 保存西枢令牌；当前目录已 `libtv project use <项目UUID>`（或每条命令加 `-p <项目UUID>`）。
脚本下载：https://api.xibuchantou.com/market/docs/libtv/libtv_xishu.py ；说明：https://api.xibuchantou.com/market/docs/libtv.html

## 步骤

1. `python3 libtv_xishu.py doctor`，四项都是 ✓ 再继续。
2. 搭节点（用 LibTV CLI，见 libtv-cli skill）：视频节点模型选 `Seedance 2.0 VIP` 或 `Seedance 2.5`（`-s model=` 只接受模型名），写 `--prompt`，用 `--left` 连参考图 / 参考视频；**不要 `--run`**（那会扣 LibTV 积分）。
3. 先试运行看请求和预计费用：`python3 libtv_xishu.py run <节点名…> --dry-run`
4. 出片：`python3 libtv_xishu.py run <节点名…>`（或 `-g <分组>` 处理整组）。每条约 2–4 分钟，成片写回原节点，本机 `xishu-out/` 留一份。
5. 中断后取回：从 `~/.libtv-xishu/xishu-tasks.jsonl`（旧版 `./.libtv/xishu-tasks.jsonl` 也读）找任务 ID，`python3 libtv_xishu.py fetch <任务ID> -n <节点名>`，不要重新 run（会重复扣费）。

## 规则

- **单实例**：`run` / `watch` 同一时间只能有一个（`~/.libtv-xishu/xishu.lock` 非阻塞独占锁）。第二个会提示「已有一个守候/出片进程在运行」，不要绕过。
- 只支持 Seedance：节点选了别的模型会报错；要强制改用加 `--model 2.0` / `--model 2.5`（样片 `--model 2.5-draft`）。
- 清晰度 480p / 720p / 1080p（4K 未开放）；时长 2.0 为 4–15 秒、2.5 为 4–30 秒，Auto = 智能时长（按模型最长时长估价、预扣，出片后按实际结算）。
- 生成条数只支持 1 / 2 / 4；其它数字直接报错，不会静默截断。
- 参考视频 / 参考音频单个文件 ≤30MB（本站转存上限），超了先压缩；图片 ≤4MB 直接随请求提交；`data:` URL 上限 8MB。
- 视频编辑 / 视频延长模式：比例和时长由工具自动省略（跟随原视频），不要再要求用户填。
- 2.5 样片只出 480p 样片；转 1080p 成片要按 `https://api.xibuchantou.com/market/docs/seedance-yys.html#draft` 用 API 提交，工具暂不支持一步转成片。
- 守候模式启动时若画布上已有「西枢…」节点，会先列出并要求确认；非交互运行加 `--yes`，否则会退出。
- 单个节点预计超过 ¥20 不提交；用户确认后才加 `--max-cost <金额>`（守候模式要重启命令）。
- 出片前把预计费用告诉用户；批量出片（多个节点或多条）先 `--dry-run` 汇总再执行。
