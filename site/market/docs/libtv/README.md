# LibTV 桥接工具：西枢词元（西部产投）

LibTV 不能填第三方 API Key（CLI 的接口地址写死 `api.liblib.tv`，出片请求里没有 key / base_url 字段）。`libtv_xishu.py` 在画布外完成生成：
读 LibTV 视频节点 → 调本站 `POST /v1/video/generations` → 等出片 → `libtv upload` 拿 LibTV 地址 → 删掉上传产生的临时资源节点 → `libtv node <id> -u url=[…]` 写回原节点。

- 对外地址：`https://api.xibuchantou.com/market/docs/libtv/libtv_xishu.py`、`…/libtv/SKILL.md`；用户指南 `site/market/docs/libtv.html`；一键配置页 `site/market/docs/libtv-setup.html`
- 站点副本：`site/market/docs/libtv/`（改完这里要同步复制过去，并改 `VERSION`）
- 发布前检查：`python3 integrations/libtv/check_release.py`（本地 vs 站点副本），发布后加 `--online` 校验线上
- 只用 Python 标准库；画布操作全部走 LibTV 官方 CLI（不调 LibTV 私有接口）

## 一键配置（给非技术用户）

- 落地页：`site/market/docs/libtv-setup.html` → `https://api.xibuchantou.com/libtv`
- 向导 `libtv_xishu_setup.py`：本机 `127.0.0.1` 页面，自动装 LibTV CLI（官方 zip 直装到 `~/.libtv`，不改 shell 配置）、`libtv login web`、保存西枢 Key、列出/新建画布、生成桌面「西枢出片」图标；Key 只写 `~/.config/libtv-xishu/config.json`（600，Windows/FAT 上 600 不保证）。
- 引导文件（**推荐 macOS 用 `.terminal`**，双击即可，不需要可执行权限）：
  - `setup-macos.terminal`（推荐）
  - `setup-macos.command`（需要 `bash 文件名` 或先 `chmod +x`）
  - `setup-windows.cmd`（内部走 `setup.ps1`；`irm | iex` 也支持）
  - `setup-linux.sh`
  - `setup.sh`（macOS/Linux 的 `curl … | bash` 入口）
- **实际步骤（不是全自动）**：最少两步需要用户操作——浏览器登录 LibTV、粘贴西枢令牌；多个画布需要选一下，没有画布可以一键新建；系统权限（macOS 首次打开、Windows SmartScreen、终端权限）可能需要确认。
- 桥接 1.0.3 起默认读配置里的 `project_uuid`（命令行 `-p` 优先），桌面图标可以直接 `python3 libtv_xishu.py watch`，不依赖当前目录的 `.libtv/project.json`。
- 这些文件都要同步到 `site/market/docs/libtv/`；向导启动时会下载最新桥接，但**不会把本机更高版本降级**（先下到临时文件、读 VERSION 再决定）。
- 白标部署：默认指向西枢主站。经销商把整套文件放到自己站点时：`setup.sh` / `setup-linux.sh` / `setup-windows.cmd` / `setup.ps1` 支持 `LIBTV_XISHU_BASE`，`setup-macos.command` 支持 `LIBTV_XISHU_SETUP_URL`，向导支持 `LIBTV_XISHU_PUBLIC_BASE`；落地页的 console/sign-up 与命令块按当前域名生成。`setup-macos.terminal` 是静态 Terminal 配置，经销商需要把里面的域名替换成本站（或改用命令方式）。
- 自定义目录：CLI 不在 `~/.libtv` 时，向导生成的桌面图标会设置 `LIBTV_BIN`；`APP_DIR` 自定义时还会设置 `LIBTV_XISHU_HOME`。命令行也可以直接设 `LIBTV_CLI_INSTALL_DIR`。

## 数据流向（隐私）

- 西枢令牌只发往你填写的接口地址（默认 `https://api.xibuchantou.com`），用于验证/查询余额、提交和查询视频任务；不会发往其它第三方。
- 提示词、参考素材会发往西枢词元（出片必需）：≤4MB 图片会下载后以 base64 内容随请求提交；视频 / 音频 / 大图发地址给西枢转存（由西枢服务器拉取）。成片会由工具上传回 LibTV。
- LibTV 登录凭据由 LibTV 命令行保存在本机，向导不读取、不上传。
- 任务记录在本机 `~/.libtv-xishu/xishu-tasks.jsonl`（旧版 `./.libtv/xishu-tasks.jsonl` 仍会读取）；成片另存 `xishu-out/`。
- SSRF 防护只拒绝字面私网/回环/link-local/保留地址，并逐跳校验重定向；本机 Clash fake-ip 下不对域名做 DNS 解析，因此无法完全防 DNS rebinding（残余风险已记录）。

## 已确认的 LibTV 行为（CLI 1.0.2，2026-11-26 实测）

- `libtv node <名>` 返回 `data.params`：`prompt`、`model`（查询时是模型名如「Seedance 2.0 VIP」，创建时回显 key `star-video2`）、`modeType`、`count`、`settings{ratio,resolution,duration,enableSound}`、`imageList/videoList/audioList=[{nodeId,url}]`、`textList=[{nodeId,content:[…]}]`。
- 视频节点 `-u url='["…"]'` 就能让画布直接显示成片；多个地址显示为叠放的多个结果。
- `libtv upload` 返回 `cdnUrl`（`libtv-res.liblib.art`，按文件 sha1 命名，同一文件地址相同）；删掉资源节点后地址仍可访问。上传不扣 LibTV 积分。
- LibTV CDN 回 `application/octet-stream`，所以图片下载后以 data URL 提交（≤4MB；data: URL 总量上限 8MB），视频 / 音频 / 大图走本站转存 `POST /v1/api/asset/upload {"URL":…}`。
- `-s model=` 只接受模型名（`Seedance 2.0 VIP`），不接受 key。
- 网页不实时同步 CLI 写入：出片后要刷新画布；没刷新时编辑节点会把成片盖掉，用 `restore` 放回。

## 测试记录

用户指南：https://api.xibuchantou.com/libtv ；命令行参数见本目录 SKILL.md。
