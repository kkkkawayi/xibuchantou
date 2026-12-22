# Seedance ND 接口文档

版本：v1.1  
适用范围：通过 ND 网关调用 Seedance 视频服务的客户

## 1. 基础信息

```text
BASE_URL=https://aigw.telecomjs.com
```

所有请求使用 Bearer Token：

```http
Authorization: Bearer {API_KEY}
Content-Type: application/json
```

模型列表：

```http
GET {BASE_URL}/v1/models
```

当前公开模型：

| 对外模型名 |
|---|
| `doubao-seedance-2-0-s1-nd` |
| `doubao-seedance-2-5-s1-nd` |

分辨率能力：

| 模型 | 支持分辨率 |
|---|---|
| `doubao-seedance-2-0-s1-nd` | `480p`、`720p`、`1080p`、`4k` |
| `doubao-seedance-2-5-s1-nd` | `480p`、`720p`、`1080p` |

## 2. 素材库接口

统一入口：

```http
POST {BASE_URL}/v1/api/asset?Action={ACTION}&Version=2024-01-01
```

素材库可用于两个公开模型。素材 URL 必须无需登录，并在视频任务完成前保持有效。

素材存储通道由请求 JSON 的顶层字段选择：

| 请求体 | 素材通道 |
|---|---|
| 不传 `AssetProvider` | 默认天翼云对象存储 |
| `"AssetProvider":"volcengine"` | 火山原生素材库 |

`AssetProvider` 不是 URL 参数，必须写在 JSON 请求体顶层。字段名固定为 `AssetProvider`，值仅支持 `volcengine`（值不区分大小写）。素材组、素材及其后续查询、修改、删除应使用相同来源；来源不匹配返回 `409 AssetProviderMismatch`。

素材库按 API Key 及用户隔离。必须用同一枚智云 API Key 创建素材组和素材，并用该 Key 继续查询或发起视频；不能混用其他平台或其他 Key 创建的素材 ID。

### 2.1 创建素材组

```bash
curl -X POST "$BASE_URL/v1/api/asset?Action=CreateAssetGroup&Version=2024-01-01" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "GroupType":"AIGC",
    "ProjectName":"default",
    "Name":"demo",
    "Description":"可选说明"
  }'
```

成功响应中的 `Result.Id` 或 `Result.GroupId` 是素材组 ID。

如需创建在火山原生素材库，在上述 JSON 顶层额外加入 `"AssetProvider":"volcengine"`。

### 2.2 登记素材

```bash
curl -X POST "$BASE_URL/v1/api/asset?Action=CreateAsset&Version=2024-01-01" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "GroupId":"group_xxx",
    "AssetType":"Image",
    "URL":"https://cdn.example.com/person.jpg",
    "Name":"人物图"
  }'
```

`AssetType` 支持 `Image`、`Video`、`Audio`。成功响应中的 `Result.Id` 或 `Result.AssetId` 是素材 ID，视频请求中写作 `asset://{素材ID}`。

如果所在素材组使用火山通道，登记素材的 JSON 顶层也必须加入 `"AssetProvider":"volcengine"`。

### 2.3 查询和删除

```http
POST ...?Action=ListAssetGroups&Version=2024-01-01
POST ...?Action=GetAssetGroup&Version=2024-01-01
POST ...?Action=ListAssets&Version=2024-01-01
POST ...?Action=GetAsset&Version=2024-01-01
POST ...?Action=DeleteAsset&Version=2024-01-01
POST ...?Action=DeleteAssetGroup&Version=2024-01-01
```

分页请求示例：

```json
{"PageNumber":1,"PageSize":100}
```

查询、修改或删除火山素材时，在原请求体顶层同样加入：

```json
{"AssetProvider":"volcengine","Id":"asset_xxx"}
```

不带该字段的新建请求始终保持默认天翼云通道。

> 智云目前会在其网关内部直接缓存 `ListAssetGroups` 和 `ListAssets`，列表请求不一定会转发到本服务，因此暂不能依赖 `AssetProvider` 在智云端过滤列表。创建、详情、更新和删除会正常下传该字段；对火山资源进行这些 ID 精确操作时，仍必须携带 `AssetProvider`。如需在列表中按存储通道精确分流，需由智云放开该字段的转发及缓存键。

## 3. 真人 H5 会话

创建会话：

```http
POST {BASE_URL}/v1/api/asset?Action=CreateVisualValidateSession&Version=2024-01-01
```

```json
{
  "CallbackURL":"https://client.example.com/callback",
  "ProjectName":"default"
}
```

响应中的 `Result.H5Link` 用于打开认证页面，`Result.BytedToken` 用于查询结果。

查询结果：

```http
POST {BASE_URL}/v1/api/asset?Action=GetVisualValidateResult&Version=2024-01-01
```

```json
{"BytedToken":"{BYTED_TOKEN}"}
```

认证状态必须以接口返回为准，不应自行伪造成功结果。

## 4. 原生视频任务

### 4.1 创建任务

```http
POST {BASE_URL}/api/v3/contents/generations/tasks
```

文生视频：

```json
{
  "model":"doubao-seedance-2-0-s1-nd",
  "content":[
    {"type":"text","text":"人物自然转身，镜头稳定，光线柔和"}
  ],
  "resolution":"1080p",
  "duration":5,
  "generate_audio":false,
  "watermark":false
}
```

素材生视频：

```json
{
  "model":"doubao-seedance-2-5-s1-nd",
  "content":[
    {"type":"text","text":"人物自然转身，画面稳定"},
    {"type":"image_url","image_url":{"url":"asset://asset_xxx"}}
  ],
  "resolution":"720p",
  "duration":5,
  "generate_audio":false
}
```

常用字段：

| 字段 | 必填 | 说明 |
|---|---:|---|
| `model` | 是 | 上表中的公开模型名 |
| `content` | 是 | 文本和素材内容 |
| `resolution` | 否 | `480p`、`720p`、`1080p`、`4k`，受模型能力限制 |
| `duration` | 否 | 视频时长，单位秒，受上游限制 |
| `ratio` | 否 | 输出比例；首帧任务应遵循素材比例 |
| `generate_audio` | 否 | 是否生成音频 |
| `watermark` | 否 | 是否添加水印 |
| `seed` | 否 | 随机种子 |

### 4.2 创建响应

创建成功后，`id` 和 `task_id` 直接返回真实 `cgt-*`：

```json
{
  "id":"cgt-20261114123456-ab12c",
  "task_id":"cgt-20261114123456-ab12c"
}
```

客户端保存该值，用于查询、取消和下载。创建接口返回后即可使用，不需要自行转换 ID。

### 4.3 查询任务

```http
GET {BASE_URL}/api/v3/contents/generations/tasks/{cgt_id}
```

```json
{
  "id":"cgt-20261114123456-ab12c",
  "task_id":"cgt-20261114123456-ab12c",
  "model":"doubao-seedance-2-0-s1-nd",
  "status":"succeeded",
  "content":{"video_url":"https://.../video.mp4"},
  "usage":{"total_tokens":50000}
}
```

状态：`queued`、`running`、`succeeded`、`failed`。

### 4.4 任务列表与取消

```http
GET    {BASE_URL}/api/v3/contents/generations/tasks?page_num=1&page_size=20
DELETE {BASE_URL}/api/v3/contents/generations/tasks/{cgt_id}
```

任务列表支持 `filter.status`、`filter.model`、`filter.task_ids`。

### 4.5 视频下载

优先使用任务返回的 `content.video_url`。如网关已启用视频代理，也可使用：

```http
GET {BASE_URL}/v1/videos/{cgt_id}/content
```

成功时返回 `video/mp4` 二进制流；标准 Range 请求可用于断点下载。

## 5. 兼容接口

```http
POST {BASE_URL}/v1/videos/generations
GET  {BASE_URL}/v1/videos/generations/task/{cgt_id}
```

兼容接口使用 `size` 表示分辨率；原生接口使用 `resolution`。没有历史兼容需求时，建议使用原生接口。

## 6. 官方 Token 价格

价格单位为人民币元/百万 Token。含视频表示输入内容包含视频素材。

| 对外模型名 | 480p/720p 无视频 | 480p/720p 含视频 | 1080p 无视频 | 1080p 含视频 | 4K 无视频 | 4K 含视频 |
|---|---:|---:|---:|---:|---:|---:|
| `doubao-seedance-2-0-s1-nd` | 46 | 28 | 51 | 31 | 26 | 16 |
| `doubao-seedance-2-5-s1-nd` | 70 | 42 | 77 | 46 | 不支持 | 不支持 |

平台按估算用量预扣，成功后按上游实际 Token 结算，多扣退款、少扣补扣；失败、取消、超时或无效参数退款。不支持的模型与分辨率组合会在提交前拒绝。

## 7. 错误格式

视频接口：

```json
{
  "error": {
    "code":"InvalidParameter",
    "message":"详细错误信息"
  }
}
```

素材接口：

```json
{
  "ResponseMetadata": {
    "Error":{"Code":"NotFound","Message":"asset not found"}
  }
}
```

常见错误：

| HTTP | code/Code | 说明 |
|---:|---|---|
| 400 | `InvalidParameter` | 参数缺失、格式错误或组合不支持 |
| 401 | `Invalid token` | API Key 无效或已禁用 |
| 404 | `TaskNotFound` | 任务、素材或素材组不存在 |
| 502 | `UpstreamError` | 上游服务异常 |
| 503 | `ServiceUnavailable` | 当前没有可用服务 |

## 8. 推荐调用顺序

1. `GET /v1/models` 确认模型；
2. 创建素材组；
3. 登记素材并等待素材可用；
4. 按需创建真人 H5 会话；
5. 创建视频任务；
6. 使用返回的 `cgt-*` 查询状态；
7. 成功后读取 `content.video_url` 或下载视频；
8. 保存任务 ID、Token 用量和账单记录。
