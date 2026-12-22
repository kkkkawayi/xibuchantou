# video-verify · 视频 API 指纹验证功能区

按 **API Key** 或 **视频文件** 判定真实来源（厂商 / 代际 / 档位）并识别中转站造假。2026-10-24 建立。

```bash
python3 verify_video.py serve                         # 网页功能区 http://127.0.0.1:8767
python3 verify_video.py analyze x.mp4 --model seedance-2.5 --resolution 480p --ratio 16:9 --duration 4
python3 verify_video.py probe --base https://tokease.com --key-env TOKEASE_API_KEY      # 免费探测
python3 verify_video.py verify-key --base https://tokease.com --key-env TOKEASE_API_KEY \
        --model seedance2.5 --claim seedance-2.5 --yes                                  # 付费实测（≈¥3）
python3 tools/fraud_lab.py        # 造假实验 → reports/fraud-matrix.md
python3 tools/learn_profiles.py   # 新样本进 refs/ 后重学型号画像 → vfp/profiles.json
```
依赖：`ffmpeg/ffprobe`、`c2patool`（`brew install c2patool`）、`opencv-python`、`numpy`。
密钥放 `~/.config/video-verify/keys.env`（600 权限，不进仓库）；网页里输入的 Key 只在内存里用。

## 一、核心发现：Seedance 官方出片自带“官方签名指纹”（C2PA）

实测（2026-10-24，BytePlus 经 OpenRouter 7 条 + 火山方舟经 Tokease 5 条）：Seedance 2.x 的 MP4 顶层有一个
`uuid D8FEC3D6-1B0E-483C-9297-5828877EC481` 盒 = C2PA 清单，内容：

| 字段 | BytePlus（海外） | 火山方舟（国内） |
|---|---|---|
| softwareAgent | `BytePlus_ModelArk` | `Volcengine_Ark_CN` |
| model_name | `dreamina-seedance-2-5` / `-2-0` / `-2-0-fast` / `-2-0-mini` | `doubao-seedance-2-5` / … |
| 其它 | `log_id`、生成时间、`digitalSourceType=trainedAlgorithmicMedia` | 同 |
| 签名证书主体 | `Byteplus Pte. Ltd.`（NTRSG-202024632W） | `北京火山引擎科技有限公司`（NTRCN-91110108MA01R70K8D） |
| 证书链 | GlobalSign GCC R45 SMIME CA 2025 → GlobalSign Secure Mail Root R45 | 同 |
| 内容绑定 | `c2pa.hash.bmff.v3`（SHA-256 覆盖除 ftyp/free/uuid 外的全部盒） | 同 |

所以：换型号 → 清单写着真型号；超分/转码/截断/补帧/换音轨 → 内容哈希不符；把正品清单移植到别的视频 → 哈希不符；
改清单字段 → 断言哈希不符；自签伪造 → 证书主体不是 BytePlus/火山。**Seedance 1.5 pro 没有清单**；国内出片里没见到 TC260 XMP 隐式标识（代码也会解析）。

## 二、型号区分速查（无清单时的第二、三层证据）

| | 2.5 | 2.0 | 2.0 fast | 2.0 mini | 1.5 pro |
|---|---|---|---|---|---|
| 480p 16:9 尺寸 | **854×480** | 864×496 | 864×496 | 864×496 | 864×496 |
| 分辨率 | 480/720/1080(10bit) | 480/720/1080/**4K(HEVC Main10)** | 480/720 | 480/720 | 480/720/1080 |
| 时长 | **4–30s** | 4–15s | 4–15s | 4–15s | 4–12s |
| 帧数 | 24×秒+1 | 同 | 同 | 同 | 同 |
| x264 SEI | **crf=11 me=hex subme=2 mbtree=1** | crf=20 me=dia subme=1 mbtree=0 | 同 2.0 | 同 2.0 | Baseline、x264 core 148 |
| 封装 | Lavf58.76.100 | 同 | 同 | 同 | **Lavf57.56.101，AAC 44.1k** |
| 独有能力 | mov(yuv444p+PCM)、>15 参考素材、纯音频参考 | 4K | — | — | — |
| 计费 | tokens = 宽×高×帧数/1024（Ark 原样） | 同 | 同 | 同 | — |

fast 与 mini 在封装/编码层**完全相同**，只能靠 C2PA 区分。可灵/海螺/Vidu：OpenRouter 余额与 Tokease 余额都用完了，**暂无实测样本**
（规格写在 `vfp/catalog.py`，样本到位后 `learn_profiles.py` 自动学画像）。

## 三、Tokease（词易国际 · new-api v1.10.24.1）实测结论

| 站内模型名 | 结论 | C2PA 型号 / 签名方 | 渠道折扣 |
|---|---|---|---|
| seedance2.5 ×2 | **GENUINE** | doubao-seedance-2-5 / 北京火山引擎 | 77% |
| Seedance 2.0 | **GENUINE** | doubao-seedance-2-0 / 北京火山引擎 | 82% |
| seedance2.0-mini | **GENUINE** | doubao-seedance-2-0-mini / 北京火山引擎 | 36% |
| seedance2.0-fast | **GENUINE** | doubao-seedance-2-0-fast / 北京火山引擎 | 66% |

旁证：usage tokens 与文件按公式算出的完全相等；画面与提示词一致；清单时间落在提交–完成窗口内。
值得注意：`seedance2.5` 渠道响应里 model 写成 `doubao-seedance-2-5-260628-max`（官方 ID 没有 `-max`），站内任务 ID 与视频 URL 里的上游任务 ID 不同，
且“坏图片探针”被异步受理、报错是非 Ark 格式（`Reference material … tos: request error`）→ 这条渠道中间还有一层二次封装/转售，但最终出片是火山方舟正品。
`seedance2.5-kuanshen`（宽审）同样是这套非 Ark 格式，泄露的上游 ID 是 `dreamina-seedance-2-5-260628-max`（BytePlus 命名）；
`seedance2.5-huoshan`、`seedance2.0-mini` 是 Ark 原生同步报错（直连方舟）。宽审/超分/huoshan 渠道因余额不足（剩 $0.04）**未出片验证**。

## 三b、Tokease 逐渠道复测（2026-10-25）

渠道用「模型名/路由后缀」钉死（Tokease 前端 channelRoute 里的写法，如 `seedance2.5/ql3`）。17 个 Seedance 渠道都做了免费探针，10 个出片验证，全部**验证通过**。详表：`reports/tokease/channel-summary.md`。
- 上游分两类：① 直连火山方舟（报错是 Ark 原生格式，同步拒绝）；② 中间多一层封装（报错是 `Reference material … tos`，泄露的上游 ID 带 `-max`）。第②类里 `kuanshen`（宽审）实际是 **BytePlus 海外官方**（清单签名方 Byteplus Pte. Ltd.），`seedance2.5/sy` 是火山方舟。
- 并发：`seedance2.0-mini/ly3` 6 路同时提交，6/6 受理、6/6 正品，log_id 全不同（没有拿旧视频重放），单条 71–128s，6 路总耗时 133s，是真并行。
- 未出片：`Seedance 2.0/ly4`、`Seedance 2.0/sy`、`Seedance2.0-4k/bc2`、`seedance2.5-chaofen/hs2`（最低 720p）、`seedance2.5-huoshan/ly`、`seedance2.5/hs`、`seedance2.5/ly1`，余额用完（约需 $2.5）。
- 新探针：`duration=3`（Seedance 2.x/2.5 全型号非法）+ 不可下载的首帧图。Ark 报错原文会带上游真实型号（`for model doubao-seedance-2-5`）。中转站会把未知路由后缀静默回落到默认渠道。
- 已整合进聚合平台：营销站与控制台右侧「视频验真」侧边栏，见 `docs/视频API验真说明.md`。

## 四、造假实验（`reports/fraud-matrix.md`）

11 条正品对照 + 16 种造假，**27/27 判对**（正品零误报；画像与对照组同源，属样本内结果）。手段与触发的检查：
换型号原片（清单型号+尺寸）、换型号+改尺寸+剥清单（缺清单+编码器）、超分（缺清单）、超分+贴回清单（哈希）、循环/冻结/慢放凑时长（帧数+重复帧）、
补帧（帧数+奇偶残差）、移植清单（哈希）、篡改清单字段（清单完整性）、自签伪造（证书主体）、缓存重放（清单时间）、静音假音轨（哈希+静音）、压码率（缺清单+编码器）、计费虚报（tokens 公式）。

**已知局限**：① 画面层“原生分辨率”在 H.264 压缩后与正品重叠，只作参考不计分；② 无清单渠道（如可灵/海螺）只能做到“与画像一致/冲突”，证明力弱于清单；
③ 缓存重放若中转站在提交后立刻拿一条“新鲜正品”冒充别的提示词，需配合画面-提示词一致性（人工看帧，或后续接 VLM）；④ 清单信任根是钉死的 GlobalSign 根 + 两个组织标识，厂商换证书要更新 `vfp/provenance.py`。

## 五、踩坑

- **探针只能用“对所有型号都非法”的参数。** 2026-10-24 用 `resolution=4K` 当“报错探针”，OpenRouter 上 seedance-2.0 恰好支持 4K → 生成了一条 $3.6 的 4K 视频；
  三个 passthrough 探针也被当成正常任务出了片（$1.25）。`vfp/probe.py` 现在只用“首帧图片地址不可下载”这一必失败探针。
- OpenRouter 视频任务按最高价预扣，key 显示余额 $5 但账户余额不足时一律 402。
- 本机 8765 被 rokid viewer 占用，网页功能区用 8767。
- `ffprobe` 曾因 x265 动态库版本不匹配无法启动 → `brew upgrade ffmpeg`（8.0.1 → 9.0.2）。
