/* 控制台「文档」页的内容（relay-console.js 在打开 #docs 时按需加载）。
   超级管理员看到「管理员手册」各章 + 用户手册；其他人只看到用户手册。
   块格式：{h} 小标题 / {p} 段落 / {ul}/{ol} 列表 / {code} 代码 / {table:{head,rows}} 表格 / {note} 提示。
   文本里 `xx` 渲染成行内代码；{{BASE}} 替换为当前站点地址，{{MODEL}} 替换为当前账号可用的第一个模型。 */
window.__relayDocs = {
  admin: [
    {
      id: "modules", title: "模块说明",
      blocks: [
        { h: "控制台（所有登录用户）" },
        { table: { head: ["模块", "用途", "怎么用"], rows: [
          ["概览", "余额、近 24 小时消耗、请求量", "登录后的首页；右侧「钱包」直达充值"],
          ["数据看板", "按模型、按时间的用量统计", "选时间范围查看；导出给财务对账"],
          ["API 密钥", "客户调用接口用的 sk- 密钥", "「创建 API 密钥」→ 可设额度上限、过期时间、可用模型、IP 白名单"],
          ["使用日志", "每次调用的模型、tokens、扣费", "按时间、模型、密钥筛选；客户对账以此为准"],
          ["审计日志", "登录、改密码、改 Key 等敏感操作", "排查账号被盗、误操作"],
          ["任务日志", "视频 / 图片等异步任务", "看任务状态与扣费，点任务可预览 / 下载成片"],
          ["模型真伪验证", "Seedance 2.x 出片的真实模型率", "每个完成的视频任务自动核验；也可手动上传核验"],
          ["开发票", "客户申请发票", "填开票信息 → 勾选已到账订单 → 申请"],
          ["钱包", "充值、余额、充值记录", "接好收款后客户在这里自助充值"],
          ["个人资料 / 安全与访问", "账号信息、改密码、两步验证", "超级管理员务必开两步验证"]
        ] } },
        { h: "管理员（侧栏「管理员」组）" },
        { table: { head: ["模块", "用途", "怎么用"], rows: [
          ["渠道", "上游接入（上游地址 + 上游 API Key + 模型）", "见「上游与模型」"],
          ["模型", "模型资料、广场展示、价格同步", "新模型上架后在这里补展示信息"],
          ["用户", "客户账号、余额、分组", "「添加用户」；调额度在用户详情里操作（敏感操作会要求二次验证）"],
          ["兑换码", "生成充值码（线下收款后发码）", "「创建代码」→ 填额度与数量 → 发给客户在钱包里兑换"],
          ["发票管理", "处理客户的开票申请（仅超级管理员）", "见「发票与验真」"],
          ["订阅", "包月套餐", "本项目未启用，可忽略"],
          ["系统信息 / 任务插件", "版本与运行信息、异步任务插件", "一般不用动"],
          ["系统设置", "注册、计费、支付、模型、安全等全局配置", "常用位置见下表"]
        ] } },
        { h: "系统设置里常用的位置" },
        { table: { head: ["要做的事", "位置"], rows: [
          ["开 / 关客户自助注册", "系统设置 → 身份验证 → 基本身份验证"],
          ["收款（易支付）、每单位售价、最低充值", "系统设置 → 计费与支付 → 支付网关"],
          ["模型价格（倍率）", "系统设置 → 计费与支付 → 模型定价"],
          ["余额显示成人民币 / 美元", "系统设置 → 计费与支付 → 货币与展示"],
          ["侧栏显示哪些模块", "系统设置 → 站点与品牌 → 侧边栏模块"],
          ["顶部导航（首页即模型广场；排行榜、文档、关于）", "系统设置 → 站点与品牌 → 顶部导航（「模型广场」已关闭，首页就是模型广场）"],
          ["站内公告", "系统设置 → 站点与品牌 → 系统公告"]
        ] } },
        { h: "控制台之外" },
        { ul: [
          "员工运营台（安装时打印的地址，生产为 `https://staff.你的域名`）：财务看账、客服看用户和工单，看不到渠道密钥、不能改价格。首次打开 `/setup` 用 `deploy/.env` 里的 `STAFF_ADMIN_TOKEN` 建主管账号。",
          "营销站（`https://你的域名`）：品牌、介绍、轮播、客服微信在员工运营台「品牌设置」里改，改完即时生效。",
          "巡检告警：`deploy/.env` 填 `WECOM_WEBHOOK_URL`（企业微信群机器人）后重启 monitor；渠道大面积失败、单客户爆量、余额透支、发现虚假视频都会推送。"
        ] }
      ]
    },
    {
      id: "upstream", title: "上游与模型",
      blocks: [
        { h: "接入一个上游（渠道）" },
        { ol: [
          "管理员 → 渠道 → 创建渠道。",
          "类型选 `OpenAI`（OpenAI 兼容接口都选它，包括甲方主平台、DeepSeek、阿里云百炼的兼容模式）。",
          "Base URL 填上游地址，只写到域名，不要带 `/v1`，例如 `https://api.主平台域名`。",
          "密钥填上游给的 API Key。Seedance/异步任务请 **一 key 一渠道**：多个 Key 写在一个渠道里会让任务轮询、素材、样片成片、取消用到错的 key；普通对话才可以把多个 Key 一行一个轮流用。",
          "模型填站内对外提供的模型名，逗号分隔；可点「获取模型列表」从上游拉取。",
          "站内名和上游名不一致时填「模型重定向」，例如 `{\"deepseek-chat\": \"deepseek-v4-flash\"}`：客户调 `deepseek-chat`，实际转给上游的 `deepseek-v4-flash`。",
          "分组保持 `default`；同一模型有多个渠道时，用优先级 / 权重分流，失败会按重试次数切换。",
          "保存后点「测试」，返回成功即可；新渠道约 15 秒内生效。"
        ] },
        { note: "出厂预置的上游渠道由安装脚本按 `--upstream-url`、`--upstream-key-file`、`--upstream-models` 自动建好。换上游 Key：渠道 → 编辑 → 密钥，保存即生效，不用重启。渠道密钥只有超级管理员能看到，员工运营台读不到。" },
        { h: "批量接入多线路上游（灵鲸等）" },
        { p: "上游同一个模型有多条供应商线路、价格不同时，用同步脚本一次接全，价格跟着上游走：" },
        { code: "UPSTREAM_KEY=sk-上游密钥 python3 ops/sync_upstream.py --upstream https://tokease.cn \\\n  --tag tokease --label 灵鲸 --markup 1.2 --types all" },
        { ul: [
          "每条线路一个渠道（名称「灵鲸·模型·线路」，tag `tokease`）；客户用 `模型/线路`（如 `seedance2.5/ql3`）指定供应商，价格 = 该线路上游价 × 加价倍率。",
          "客户只写模型名（如 `seedance2.5`）就是自动路由：按价格从低到高排优先级，最便宜的先用、失败自动换下一条（系统设置里的重试次数）；按最便宜那条计价，按最便宜线路的模型价计费，其他线路只能用不超过最便宜价 × 加价倍率（当前 1.0）且价差不越界的进入自动路由，失败切换不改价。",
          "重跑即同步：价格更新、新线路新增、上游下架的线路不再出现在自动路由里；同时更新闸门预估表 `deploy/gate/estimates.json`。建议每天跑一次（服务器 crontab）。",
          "Seedance 视频（按 token）走火山方舟格式（渠道类型 45）。按秒计费的视频（万相、HappyHorse、MiniMax-H3、可灵、Seedance 超分）走本站任务插件 `upstream-video`（渠道类型 61，插件页可见），客户调 `/v1/videos`，请求体原样转给上游；单价写在「计费表达式」里（时长 × 分辨率，可灵按有无音轨两档），出片后按上游回报的实际时长 / 分辨率结算。",
          "图片走 OpenAI 兼容 `/v1/images/generations`，按张计价，与上游逐档 1:1：有分档的（Seedream、通义 3.0 Pro、可灵图片、Vidu）按 `size` 落档（`1K` / `2K` / `4K`，或 宽x高 按高：≤1024 为 1K、≤2048 为 2K、更大为 4K；不写按 2K），Vidu 另分文生图 / 图生图（请求带 `image` / `images` 参考图）；Seedream 5.0-pro / 5.5 参考图超出免费张数每张另加收（pro 前 1 张免费、5.5 无免费）；语音识别走 `/v1/audio/transcriptions`，按音频秒数计价（每秒单价与灵鲸一致，按上传文件时长向上取整到秒）。",
          "内置的「阿里百炼」任务插件已停用：它会认领 qwen-image / wan / z-image 等模型名，导致这些模型只能走百炼原生渠道。以后要接百炼官方渠道时再到插件页启用。",
          "同步脚本已装进服务器 root crontab：每天 04:20 自动跑一次，日志 `/var/log/relay-sync.log`，上游密钥在 `/etc/relay/tokease.env`（仅 root 可读）。",
          "售价（2026-12-16 起，`--markup 1.0`）：灵鲸线路 = 线路成本（本站在灵鲸的底价，线路原价 × 线路折扣）+ 官方价 × 3%（普通加 3 个点，`ops/sync_upstream.py` 的 `PRICE_POINTS`），不再封顶灵鲸网站价（底价与灵鲸展示价相同的线路也在上面加 3 个点）；专线（yys）按当前启用渠道的结算折扣动态同步——成本 = 电信官方价 × 渠道结算折扣（t 组/ndyjy4 6.2 折、p 组/s1-nd 6 折；4K 固定走 6.2 折组）；普通 = 成本 + 官方价 × 5%、代理 = 成本 + 官方价 × 1%（所有分辨率含 4K 统一）；当前按标准价执行：全部档位普通 6.5 折 / 代理 6.1 折（按启用渠道结算组动态计算）；4K 官方价 2.0 26/16、2.5 31/19 元/M；价格由 `ops/sync_upstream.py` + `ops/price_guard.py` 每次同步按渠道 `model_mapping` 自动重算（展示/兜底值在 `ops/extra_models.json`，渠道组折扣、加点与临时承诺价在 `ops/price_guard.json`）。`ops/audit_pricing.py` 每次同步后逐项核对。",
          "代理价：用户分组 `agent` 的账号按代理价计费（灵鲸线路 = 底价 + 官方价 × 1%，不封顶；专线 = 成本折扣 + 官方价 × 1%（所有分辨率含 4K 统一）——当前全部档位标准价 6.1 折（按启用渠道结算组动态计算）；同步脚本给每条线路建一个只在 agent 分组可用的「·代理」孪生渠道和「模型名~agent」的价格，闸门把代理的请求自动换成代理价模型名，代理照常写原模型名；价格页、模型列表、使用日志里不显示带 `~agent` 的名字。开通 / 取消：控制台「代理管理 → 代理价账号」，或在「代理申请审批」里点通过（自动开通）。改分组后该账号要重新登录。代理价按账号分组生效，密钥分组要留空（跟随账号）；密钥单独选了 default 分组的仍按普通价计费。",
          "专线的渠道（含孪生渠道）不归同步脚本管，改模型名或价格后跑 `sudo python3 ops/yys_channels.py`（按 `ops/extra_models.json` 的 `channel` 字段建 / 改），再跑一次同步。"
        ] },
        { h: "给模型定价" },
        { ul: [
          "系统设置 → 计费与支付 → 模型定价：每个对外模型都必须有价格，没定价的模型会被拒绝调用。",
          "模型倍率 1 = 每 100 万输入 tokens 2 元（平台按人民币本位记账）；补全倍率 = 输出单价是输入单价的几倍。例如倍率 25、补全倍率 4：输入 50 元 / 百万 tokens，输出 200 元 / 百万 tokens。",
          "余额按人民币记账：500000 额度 = 1 元，充多少元就是多少余额；「支付网关」里的每单位售价现在是 1。",
          "新模型同时在 `deploy/gate/estimates.json` 登记单次调用的估算额度（元），闸门按它和余额决定能并发几个请求；不登记按默认值估算。改完 `docker compose restart gate`。"
        ] },
        { h: "排查" },
        { table: { head: ["现象", "原因与处理"], rows: [
          ["无可用渠道", "模型名不在任何启用的渠道里，或渠道被禁用；新建渠道等 15 秒"],
          ["模型倍率未设置", "到「模型定价」补价格"],
          ["上游 401 / 403", "渠道里的上游 Key 失效或没权限，换 Key"],
          ["上游 429", "上游限流；加 Key 或加渠道分流"]
        ] } }
      ]
    },
    {
      id: "api", title: "调用接口",
      blocks: [
        { p: "对客户提供的是 OpenAI 兼容接口，客户把 Base URL 和 API Key 换成本站的即可，主流 SDK 和客户端都能直接用。" },
        { table: { head: ["项目", "值"], rows: [
          ["Base URL", "`{{BASE}}/v1`"],
          ["认证", "请求头 `Authorization: Bearer sk-…`（控制台「API 密钥」里创建）"],
          ["对话", "`POST /v1/chat/completions`（支持 `stream: true`）"],
          ["Responses", "`POST /v1/responses`"],
          ["模型列表", "`GET /v1/models`（只列出该 Key 可用的模型）"],
          ["向量", "`POST /v1/embeddings`（需渠道里有向量模型）"]
        ] } },
        { h: "示例" },
        { code: "curl {{BASE}}/v1/chat/completions \\\n  -H \"Authorization: Bearer sk-你的密钥\" \\\n  -H \"Content-Type: application/json\" \\\n  -d '{\"model\": \"{{MODEL}}\", \"messages\": [{\"role\": \"user\", \"content\": \"你好\"}]}'" },
        { h: "错误码" },
        { table: { head: ["HTTP", "含义"], rows: [
          ["401", "Key 无效、已删除或已过期"],
          ["403 / 无权使用该模型", "Key 限制了可用模型，或请求 IP 不在白名单"],
          ["429 `concurrency_limited_by_balance`", "余额只够支撑当前这几个并发请求，等前面的结束或充值"],
          ["429 其他", "请求过快（每 IP 限流）或上游限流"],
          ["503 无可用渠道", "该模型当前没有可用上游"]
        ] } }
      ]
    },
    {
      id: "payment", title: "收款接入",
      blocks: [
        { note: "所有收款方式开通前都要先在「系统设置 → 计费与支付 → 支付网关」点「确认合规」（照抄声明后确认）。不确认的话，支付平台的到账通知一律被拒，客户付了钱余额不增加。" },
        { h: "方式一：易支付（第三方聚合支付，上线推荐）" },
        { ol: [
          "向易支付平台开商户，拿到：接口地址、商户 ID（PID）、商户密钥。",
          "支付网关里填：支付地址 = 接口地址（例如 `https://pay.平台域名`，不带 `/submit.php`）；易支付商户 ID = PID；易支付密钥 = 商户密钥。",
          "充值方式勾选支付宝 / 微信；填每单位售价（人民币，现为 1）、最低充值金额、充值金额选项。",
          "易支付后台的异步通知地址填 `https://api.你的域名/api/user/epay/notify`（站点必须公网可达、已开 HTTPS）。",
          "用测试账号充最小金额：钱包 → 充值 → 付款 → 5–20 秒内「充值记录」变为成功即通。"
        ] },
        { table: { head: ["协议要点", "说明"], rows: [
          ["下单", "浏览器跳转到 `支付地址/submit.php`，参数 `pid, type, out_trade_no, notify_url, return_url, name, money, sign, sign_type=MD5`"],
          ["签名", "参数按键名排序拼成 `k=v&…`，末尾拼商户密钥后取 MD5（小写）；`sign`、`sign_type` 和空值不参与"],
          ["到账通知", "平台 GET 回调 `notify_url`，`trade_status=TRADE_SUCCESS`；验签通过才入账，金额以本站订单为准，重复通知不会重复加钱"]
        ] } },
        { h: "方式二：支付宝收款码 + 到账确认（内置，开站默认）" },
        { ul: [
          "支付网关里：支付地址 = `{{BASE}}/pay`，易支付商户 ID = `1001`，易支付密钥 = `deploy/.env` 里的 `PAY_EPAY_KEY`。",
          "把企业支付宝收款码图片替换 `deploy/pay/assets/alipay_qr.png`，即时生效。客户充值时看到收款码和精确到分的应付金额（每单随机立减 1–9 分，用来区分订单）。",
          "人工确认：打开 `{{BASE}}/pay/admin?token=PAY_ADMIN_TOKEN`（口令在 `deploy/.env`），核对支付宝到账后点「确认到账」。",
          "自动确认：手机上的通知转发工具把支付宝「收款 xx.xx 元」通知 POST 到 `{{BASE}}/pay/hook/PAY_HOOK_TOKEN`，按金额匹配唯一待付订单自动到账。"
        ] },
        { h: "方式三：支付宝官方接口（电脑网站支付 / 当面付）" },
        { ul: [
          "需要：企业支付宝 + 营业执照，开放平台创建应用拿 APPID，签约「电脑网站支付」或「当面付」（审核 1–3 个工作日），生成 RSA2 应用私钥并上传公钥，拿到支付宝公钥；电脑网站支付还要求网站已备案。",
          "状态：签名 / 验签模块已就绪（`deploy/pay/alipay.py`，`python3 ops/test_alipay.py` 自测），拿到 APPID 和密钥后联调接入下单与查单；接入前先用方式一或方式二。"
        ] }
      ]
    },
    {
      id: "invoice", title: "发票与验真",
      blocks: [
        { h: "发票管理（仅超级管理员）" },
        { ol: [
          "客户在「开发票」里勾选本人已到账的订单提交申请；订单归属与金额由服务端按充值记录核验，同一订单不能重复申请。",
          "管理员 → 发票管理 → 「待开具」里逐条处理：在开票系统（诺诺 / 百望等）开好票后点「标记已开具」；申请有误点「作废」。",
          "月底选月份「导出 CSV」交给财务（Excel 直接打开）。",
          "普通管理员、客户、员工运营台都没有处理和导出权限。"
        ] },
        { note: "本系统生成的是票样和开票台账，正式发票在税务开票系统里开。" },
        { h: "模型真伪验证" },
        { ul: [
          "每个完成的 Seedance 2.x 视频任务出片后自动下载核验：先查字节官方 C2PA 签名（签名型号、签名方、内容哈希），再比对模型指纹（分辨率、编码、帧数、音轨）。",
          "结论：真实 / 可疑（无官方签名或有改动）/ 虚假（签名型号与宣称不符、签名伪造）。下载失败记「未能验证」，不计入真实率。",
          "出片链接 24 小时过期：monitor 或 vverify 停机超过 24 小时，期间的任务就验不到了。",
          "判成虚假会推送企业微信告警；真实率持续下降时检查对应渠道的上游。"
        ] }
      ]
    },
    {
      id: "ops", title: "运维",
      blocks: [
        { table: { head: ["事项", "做法"], rows: [
          ["备份", "每天自动一份到 `deploy/backups/`，保留 7 天；立即备份：`docker compose --profile edge exec -T backup sh /app/backup.sh once`"],
          ["恢复", "`ops/restore.sh deploy/backups/relay-时间.tar.gz`（加 `--all` 连发票 / 支付 / 运营台一起恢复），原库保留不删"],
          ["HTTPS", "`tools/enable_https.sh --domain 你的域名 --email 邮箱 --install-cron`，证书自动续期"],
          ["巡检", "`curl http://127.0.0.1:巡检端口/health`；`/test-alert` 测试告警通道"],
          ["改价格 / 换 Key / 加模型", "都在控制台里完成，不用重启"],
          ["升级 new-api", "改 `deploy/compose.yaml` 的镜像版本后 `docker compose --profile edge up -d new-api`，先备份"]
        ] } },
        { p: "详细步骤见仓库 `docs/一页纸部署说明.md` 与 `docs/运维与后台操作手册.md`。" }
      ]
    }
  ],
  user: [
    {
      id: "start", title: "快速开始",
      blocks: [
        { ol: [
          "充值：钱包 → 选择金额 → 支付；到账后余额立即可用。",
          "创建密钥：API 密钥 → 创建 API 密钥，复制 `sk-` 开头的密钥，不要发给他人。分组保持「默认分组」即可（平台只有这一个对外分组）；代理账号的所有密钥一律按代理价计费，不需要管密钥分组（系统自动设为跟随账号）。",
          "调用：把客户端或 SDK 的 Base URL 改成 `{{BASE}}/v1`，API Key 填刚才的密钥。"
        ] },
        { code: "curl {{BASE}}/v1/chat/completions \\\n  -H \"Authorization: Bearer sk-你的密钥\" \\\n  -H \"Content-Type: application/json\" \\\n  -d '{\"model\": \"{{MODEL}}\", \"messages\": [{\"role\": \"user\", \"content\": \"你好\"}]}'" },
        { code: "from openai import OpenAI\n\nclient = OpenAI(base_url=\"{{BASE}}/v1\", api_key=\"sk-你的密钥\")\nresp = client.chat.completions.create(\n    model=\"{{MODEL}}\",\n    messages=[{\"role\": \"user\", \"content\": \"你好\"}],\n)\nprint(resp.choices[0].message.content)" }
      ]
    },
    {
      id: "api", title: "接口与模型",
      blocks: [
        { table: { head: ["项目", "值"], rows: [
          ["Base URL", "`{{BASE}}/v1`"],
          ["认证", "`Authorization: Bearer sk-你的密钥`"],
          ["对话", "`POST /v1/chat/completions`，流式输出加 `\"stream\": true`"],
          ["模型列表", "`GET /v1/models`"],
          ["指定供应商", "模型名后加 `/线路`，如 `deepseek-v4-flash/xy2`；只写模型名则自动选最便宜的可用线路"],
          ["视频（Seedance，按 token）", "`POST /v1/video/generations`，参数放 `metadata`：`{\"model\":\"seedance2.5\",\"prompt\":\"…\",\"metadata\":{\"resolution\":\"480p\",\"ratio\":\"16:9\",\"duration\":5,\"generate_audio\":false}}`；查询 `GET /v1/video/generations/{task_id}`。视频 token 按**输出分辨率分档计价**（480p / 720p / 1080p / 4k 单价各不相同，见模型广场每个模型的价格表）；带参考视频（`metadata.content` 里放 `{\"type\":\"video_url\",\"video_url\":{\"url\":\"…\"},\"role\":\"reference_video\"}` 做编辑 / 延长）按价格表里「含视频输入」那一档计；4k 每百万 token 单价比 1080p 低，但同样时长的 token 约是 1080p 的 4 倍（价格表里附了每 5 秒折算价）；4k 自 2026-12-03 起开放（官转线路出片，单价见模型广场价格表）；提交时按「时长 × 分辨率 × 比例」用与实际输出像素一致的公式预扣，**请写明 `resolution`、`ratio` 和 `duration`**；不写比例按 16:9 估（adaptive 按同档最大面积）、不写分辨率按 720p、不写时长按 5 秒预扣（2.5 约 ¥4.88/条），写 -1 按所选分辨率 × 模型上限（2.5 为 30 秒）预扣；写明这三项时预扣与实扣一致（2026-12-15 起），出片后按上游回报的实际 token 结算，多冻结的自动退回（带参考视频时输入视频秒数不在请求里，该部分完成时按实际结算）；`doubao-seedance-2-5-260628` 支持**样片模式**：`metadata.draft=true` 先出 480p 样片，满意后 `metadata.content` 只放 `{\"type\":\"draft_task\",\"draft_task\":{\"id\":\"样片任务ID\"}}` 转 1080p 成片（不写 prompt，时长比例等沿用样片，见模型详情里的接口文档 8.6）；素材请用公网 URL 直接写进 `metadata.content` 的 image_url / video_url / audio_url（URL 直传）：不经过素材库，**没有素材库的并发 / 频率限制**——批量 / 高并发请走这种方式；素材库 `/v1/api/asset` 统一走火山原生素材库（限 300 RPM；`AssetProvider` 旧参数会被忽略）；同一账号下的素材与素材组，无论用哪个令牌创建都能正常访问，列表返回名下全部素材"],
          ["视频（MAGI-2 / 万相 / HappyHorse / MiniMax-H3 / 可灵 / Seedance 超分，按秒）", "`POST /v1/videos`，请求体照该模型官方文档原样写，例如 `{\"model\":\"MiniMax-H3\",\"prompt\":\"…\",\"duration\":4,\"resolution\":\"768P\",\"ratio\":\"16:9\"}`、`{\"model\":\"wan3.0-video\",\"prompt\":\"…\",\"duration\":5,\"metadata\":{\"resolution\":\"480p\"}}`、`{\"model\":\"Kling-3.0\",\"prompt\":\"…\",\"seconds\":\"5\",\"size\":\"1280x720\"}`；查询 `GET /v1/videos/{id}`，完成后返回 `video_url`。按「时长 × 分辨率单价」预扣，出片后按实际时长、分辨率结算；**请写明分辨率**，不写按最高档预扣。Seedance 超分、可灵 O1 / 3.0 Omni 分两套单价：文生 / 图生视频一套，传了输入视频（`metadata.video_urls`、`base_video` 等）的按「视频生视频」那套；MiniMax-H3 参考图超出 5 张、输入视频按秒另计。MAGI-2（`magi-2`）：4–30 秒、1080p、原生音频，参数放 `metadata`（`resolution` 仅 `1080p` / `duration` / `ratio` / `generate_audio`），参考图放顶层 `images: [\"https://…\"]`；按秒计费（kz4 ¥0.515/秒、fz6 ¥0.54/秒，代理价 ¥0.505/¥0.53）；完整参数、示例与火山原生写法见 `/market/docs/magi-2.html`"],
          ["视频（上游官方兼容路径）", "万相 / HappyWan / HappyHorse / magi-2 / 可灵等任务插件模型也接受上游文档同款 `POST {{BASE}}/v1/video/generations`（与 `/v1/videos` 等价，返回 `object=video.generation`、完成后的视频在 `output.video_url`）；查询 `GET {{BASE}}/v1/video/generations/{id}`"],
          ["视频（可灵 4.x 官方原生路径）", "`kling-4.0` / `kling-4.0-flash` / `kling-4.5-preview` 按可灵官方原生端点调用：模型名写在路径最后一段、请求体不传 `model`；`POST {{BASE}}/text-to-video/{model}`、`POST {{BASE}}/image-to-video/{model}`、`POST {{BASE}}/omni-video/{model}`（4.5-preview 还支持 `POST {{BASE}}/draft-to-video/{model}` 样片转 1080p）；查询 `GET {{BASE}}/tasks?task_ids=<id>`，返回可灵原生 `{code,data:[{status,outputs}]}` 形态；仍经站内计费与余额并发限制"],
          ["视频（火山方舟官方写法）", "Seedance（`doubao-seedance-2-0-260128` / `doubao-seedance-2-5-260628`）也可按火山方舟官方接口调用：`POST {{BASE}}/api/v3/contents/generations/tasks`（请求体与官方一致，`content` 里放文字与素材）、`GET …/tasks/{id}`、`GET …/tasks`（列表）、`DELETE …/tasks/{id}`；官方 SDK 把 `base_url` 设成 `{{BASE}}/api/v3`、`api_key` 填本站密钥即可。素材数量上限、样片、素材库 `asset://`、错误码与官方一致，详见 `/market/docs/seedance-yys.html` 第 6 节"],
          ["官方原生接口（火山方舟全模型）", "对话 `POST {{BASE}}/api/v3/chat/completions`、图片 `POST {{BASE}}/api/v3/images/generations`、语音合成 `POST {{BASE}}/api/v3/audio/speech` / 方舟原生 `POST {{BASE}}/api/v3/tts/unidirectional`、语音识别 `POST {{BASE}}/api/v3/audio/transcriptions`、模型列表 `GET {{BASE}}/api/v3/models` 等官方原生路径同样可用（带 `/ark/api/v3/` 前缀等价），全经站内闸门计费；官方 model id（如 `doubao-seed-2-1-pro-260915`）可用，自动对应站内模型名"],
          ["LibTV 画布", "不想写代码：打开 `{{BASE}}/libtv` 一键配置（自动装 LibTV 命令行、登录、保存令牌、选画布、生成桌面图标）；手动步骤见 `/market/docs/libtv.html`"],
          ["图片", "`POST /v1/images/generations`，如 `{\"model\":\"qwen-image-3.0\",\"prompt\":\"…\",\"size\":\"1024x1024\",\"n\":1}`；按张计价，分档的模型按 `size` 落档：`1K`（或 宽x高 且高 ≤ 1024）、`2K`（高 ≤ 2048，不写也按 2K）、`4K`（更大），Vidu 带参考图按图生图价；Seedream 5.0-pro / 5.5 带参考图时超出免费张数每张另加收（见模型详情价格表）。默认 `response_format` 为 `url`（响应很小）；用 `b64_json` 时响应体很大（4K 约 8–10MB），慢网络下容易超时，建议优先用 `url`"],
          ["取回图片结果", "图片结果会自动暂存 72 小时：若请求超时 / 没收到响应，用**同一个 API 密钥**调 `GET /v1/images/generations/{请求 ID}` 即可取回下载地址（返回 `data[].url`；`b64_json` 的结果已转存为本站 `/files/` 链接）。请求 ID 以控制台「使用日志」里显示的为准（响应头 `X-Request-Id` 中上游透传的那个 ID 也能用）；只能查自己账号的请求"],
          ["取回视频结果", "异步视频任务完成后，除 `GET /v1/video/generations/{task_id}` 外，还可在控制台「任务日志」（/usage-logs/task）里点开任务，直接预览并下载成片；成片链接约 24 小时有效，请及时转存"],
          ["语音识别", "`POST /v1/audio/transcriptions`，multipart 上传 `file` + `model`（如 `fun-asr`、`qwen-audio-3.0-asr-flash`）；按音频秒数计价（每秒单价见模型广场，时长按上传文件解析并向上取整到秒）"],
          ["语音合成", "`POST /v1/audio/speech`，如 `{\"model\":\"seed-tts-2.0\",\"input\":\"你好\",\"voice\":\"saturn_zh_female_keainvsheng_tob\",\"response_format\":\"mp3\"}`；按输入字符数计价（元/万字符见模型广场；普通与代理价不同）"],
          ["Prompt 合规助手（内容审核 / 敏感词）", "免费：打开 `{{BASE}}/market/compliance.html`（所有人可用，管理员与普通用户同权限），粘贴提示词即可找出可能触发内容审核的词并给出合规、最小改动的改写建议；也可 `POST {{BASE}}/public/compliance/check`，请求体 `{\"prompt\":\"…\"}`（返回 findings 与 suggested_prompt）。视频接口返回内容审核 / 版权类错误时，`error` 里也会带 `compliance`（工具地址）与 `suggested_prompt`（同步错误时）。完整规则见 `/market/docs/prompt-compliance.md`"],
          ["可用模型", "{{MODELS}}"]
        ] } },
        { p: "各模型的线路与单价在「首页」模型广场查看，点卡片「详情」可看全部线路。" }
      ]
    },
    {
      id: "billing", title: "充值与计费",
      blocks: [
        { ul: [
          "按实际用量计费：输入、输出 tokens 分别计价，每次调用的扣费在「使用日志」里逐条可查。",
          "余额按人民币显示；充值时按页面显示的金额支付。",
          "并发与余额挂钩：余额只够支撑当前进行中的请求时，新请求会返回 429（`concurrency_limited_by_balance`），等前面的请求结束或充值后即可。",
          "每个密钥可单独设额度上限、过期时间、可用模型和 IP 白名单（API 密钥 → 编辑），适合分给不同项目或同事。",
          "代理账号按代理价计费：其名下所有密钥一律按代理价（不需要管密钥分组）；调用时照常写模型名，系统自动按代理价扣费；登录后首页模型广场和「模型广场」价格页显示的就是代理价（卡片上标「代理 6.X 折」）。",
          "折扣透明可核对：「使用日志」每条消费记录新增「折扣」列，标出用量（token / 秒 / 张）、官方原价、折扣与实付；鼠标悬停可看计算式。侧栏「折扣验算」可按模型与档位手算：折扣 = 你的价 ÷ 官方价（例：官方价 70 元/百万 tokens → 代理价 42.7 元/百万 tokens = 6.1 折）。「账单导出」的按日 / 按周 / 按月（全部时间）/ 按模型 / 按令牌 / 视频任务表和导出的对账单 CSV 同步带官方原价、折扣、实付金额、节省与未匹配官方价金额；「导出全部账单」含按月与按周汇总，方便对账。价格接口：GET /pricing.json（以及 /catalog.json 的 routes[].pricing_rows、/api/pricing 的 data[].pricing_rows）每条给出原价 official_price、折扣 discount / discount_label、折扣后价格 final_price 与单位，字段说明见 /market/docs/price-api.html。"
        ] }
      ]
    },
    {
      id: "invoice", title: "开发票",
      blocks: [
        { ol: [
          "侧栏「开发票」→「开票信息」：填抬头、纳税人识别号、收票邮箱（开户行、备注可选）。",
          "在「可开票订单」里勾选已到账的充值订单，可多笔合并，点「申请开票」并确认。",
          "「开票记录」里看进度：待开具 → 已开具；点「查看」打开票样。"
        ] },
        { note: "每笔充值订单只能开一次票；抬头和税号以提交时的开票信息为准，提交前请核对。" }
      ]
    },
    {
      id: "faq", title: "常见问题",
      blocks: [
        { table: { head: ["提示", "原因与处理"], rows: [
          ["401 无效的令牌 / InvalidToken", "请求头需为 Authorization: Bearer sk-你的令牌（Bearer 后有一个空格，令牌到「令牌管理」复制完整一串）；未带请求头、格式不对、令牌无效/已删除/已过期都会返回 401，报错信息里会写明具体是哪一种，照提示改即可"],
          ["403 / 无权使用该模型", "该密钥限制了可用模型或 IP"],
          ["内容审核未通过 / 敏感词（input text / output video may contain sensitive information；copyright restrictions）", "上游不会指出具体是哪个词。把提示词贴到 **Prompt 合规助手**：`{{BASE}}/market/compliance.html`（免费，也可 `POST {{BASE}}/public/compliance/check`，请求体 `{\"prompt\":\"…\"}`）——它会找出可能触发审核的词并给出**合规、最小改动**的同义改写（如把受版权保护的 IP 角色换成原创形象描述）。视频接口返回这类错误的 `error` 里也会带 `compliance`（工具地址）和 `suggested_prompt`（规则库改写后的提示词，若有改动）。注意：只提供合规改写，不做谐音字 / 近音字 / 形近字 / 删字等规避审核的写法，最终是否通过以上游审核为准"],
          ["429 concurrency_limited_by_balance", "余额不足以支撑更多并发，等请求结束或充值"],
          ["429 其他", "请求太快，稍后重试"],
          ["503 无可用渠道", "该模型暂不可用，换模型或稍后再试"],
          ["付款后余额没增加", "等 1–2 分钟后刷新「钱包 → 充值记录」；仍未到账联系客服并提供订单号"]
        ] } },
        { ul: [
          "密钥泄露：立即在「API 密钥」删除并新建。",
          "账号安全：在「安全与访问」开启两步验证。",
          "「模型真伪验证」显示本站 Seedance 视频出片的真实模型率，可用来确认买到的是宣称的模型。"
        ] }
      ]
    }
  ]
};
