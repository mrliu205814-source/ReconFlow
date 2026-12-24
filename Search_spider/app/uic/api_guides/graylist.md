## 接入与鉴权

示例地址为 `https://reconflow.example.invalid`。此为占位地址，请勿使用真实凭据。

每次请求在请求头中提供灰名单管理专用 Token，无需 ReconFlow 页面登录。示例中的尖括号表示占位符，调用前替换为实际值并保留字段规定的数据类型。请勿将凭据写入日志或提交到代码仓库。

```http
Authorization: Bearer <授权 Token>
```

## 接口速查

```http
POST /api/uic/external/institutions/graylist
GET /api/uic/external/institutions/graylist/export
```

## 导出查询参数

| 参数 | 类型 | 必填 | 含义与约束 |
| --- | --- | --- | --- |
| `module_code` | 字符串 | 是 | 一个支持灰名单的服务模块编码，见下表 |
| `institution_name` | 字符串 | 否 | ReconFlow 机构全称，去首尾空白后精确匹配。只填机构名称可能命中多家同名机构 |
| `ops_tenant_id` | 字符串 | 否 | OPS 机构 ID，可单独筛选，也可与机构全称联合核对。两个机构筛选参数都省略时查询该模块所有机构 |
| `q` | 字符串 | 否 | 在机构名称和参与搜索的灰名单字段内按文本包含匹配 |
| `field_domain` | 字符串 | 否 | 按灰名单原文内容包含匹配，例如 `<域名>` |
| `field_note` | 字符串 | 否 | 按备注内容包含匹配 |
| `format` | 字符串 | 否 | `xlsx`（默认）或 `json` |

指定多个筛选条件时同时生效。`domain` 字段保存规则原文，可能包含大小写、路径或其他字符。字段筛选使用文本匹配。查询参数中带有空格、中文、`&` 等特殊字符时需要 URL 编码。

### 服务模块编码

| 支持导入和导出的模块 | `module_code` |
| --- | --- |
| 钓鱼网站 | `phishing_website` |
| 仿冒应用 | `counterfeit_app` |
| 欺诈公众号 | `fraud_official_account` |
| 欺诈社交媒体 | `fraud_social_media` |
| 欺诈电话传播 | `fraud_phone` |
| 数字资产泄露－源代码 | `asset_leak_source_code` |
| 数字资产泄露－网盘 | `asset_leak_cloud_drive` |
| 数字资产泄露－文库 | `asset_leak_document_library` |

| 未开放灰名单的模块 | `module_code` |
| --- | --- |
| 暗网威胁 | `dark_web_threat` |
| 凭证泄露 | `credential_leak` |
| 网站安全 | `website_security` |

上表三个模块请求导入或导出时返回 `409 LIST_NOT_CONFIGURED`。

## 导入请求

请求使用 `Content-Type: application/json`。一批提交一个机构名称和一个模块，`items` 包含 1 至 500 条记录。

| 字段 | 类型 | 必填 | 含义与约束 |
| --- | --- | --- | --- |
| `institution_name` | 字符串 | 是 | ReconFlow 机构名称，去首尾空白后精确匹配。只填名称时，逐家处理所有同名机构 |
| `module_code` | 字符串 | 是 | 见上表支持灰名单的服务模块 |
| `ops_tenant_id` | 字符串或整数 | 否 | 与机构名称同时核对。有同名机构时可用此字段精确指定 |
| `items` | 数组 | 是 | 1 至 500 条记录 |
| `items[].domain` | 字符串 | 是 | 灰名单内容。去首尾空白，保留大小写、路径和内部符号 |
| `items[].note` | 字符串 | 否 | 备注，可省略或填空字符串 |

`updated_at` 由 ReconFlow 生成。导入只新增记录，同一机构、同一模块下已存在的相同灰名单记录会跳过。停用机构或未启用服务模块的机构会返回对应的逐条失败原因。

将以下请求保存为 UTF-8 文件 `graylist-import.json`。

```json
{
  "institution_name": "<机构名称>",
  "module_code": "phishing_website",
  "ops_tenant_id": "<OPS ID>",
  "items": [
    {"domain": "<灰名单原文 A>", "note": "<备注>"},
    {"domain": "<灰名单原文 B>"}
  ]
}
```

在 PowerShell 中用环境变量传入 Token。

```powershell
$uicBase = 'https://reconflow.example.invalid'
curl.exe --fail-with-body --request POST "$uicBase/api/uic/external/institutions/graylist" `
  -H "Authorization: Bearer $env:UIC_GRAYLIST_TOKEN" `
  -H 'Content-Type: application/json' `
  --data-binary '@graylist-import.json'
```

### 导入返回

批次完成后返回 HTTP `201`。响应的 `data` 包含匹配机构数 `matched_count`、新增数 `created_count`、跳过数 `skipped_count`、失败数 `failed_count`。从 `data.results[].items` 查看逐条结果。

| 字段 | 说明 |
| --- | --- |
| `row` | 从 1 开始的请求行号 |
| `status` | `created`（新增）、`skipped`（跳过）或 `failed`（失败） |
| `error_code`、`message` | 失败原因，仅失败记录返回 |

## 导出调用示例

PowerShell 示例使用环境变量 `UIC_GRAYLIST_TOKEN` 传入 Token。

```powershell
$uicBase = 'https://reconflow.example.invalid'
curl.exe --fail-with-body --get "$uicBase/api/uic/external/institutions/graylist/export" `
  -H "Authorization: Bearer $env:UIC_GRAYLIST_TOKEN" `
  --data-urlencode 'module_code=phishing_website' --data-urlencode 'ops_tenant_id=<OPS ID>' `
  --data-urlencode 'field_domain=<域名>' --data-urlencode 'format=json' `
  -o 'graylist-export.json'
```

## 导出返回

`200` 响应体为附件。JSON 文件的 `items` 为记录数组，`total` 为记录数。匹配的机构没有符合条件的记录时，返回 `{"items":[],"total":0}`。外部导出固定包含域名原文、更新时间和备注三个业务字段。页面自定义字段由 ReconFlow 页面导出提供。

| JSON 记录字段 | XLSX 表头 | 含义 |
| --- | --- | --- |
| `institution_name` | 机构名称 | ReconFlow 机构全称 |
| `institution_id` | ReconFlow 机构 ID | ReconFlow 内部机构 ID |
| `opsid` | OPS ID | OPS 机构 ID，机构未关联 OPS 时可为空 |
| `module_code` | 服务模块编码 | 灰名单所属模块 |
| `domain` | 域名 | 保存的灰名单内容原文 |
| `updated_at` | 更新时间 | ReconFlow 记录最近更新时间 |
| `note` | 备注 | 灰名单备注，可为空 |

XLSX 使用「数据」工作表。使用上表所列的中文表头。单次导出最多 200,000 条，超过上限时用机构名称或 OPS ID 缩小范围。遇到超长内容可用 JSON 保留原文。

## 常见失败

| 状态 | 错误码 | 含义与处理 |
| --- | --- | --- |
| `400` | `EXTERNAL_DATA_FIELD_REQUIRED` / `EXTERNAL_DATA_FIELD_UNKNOWN` / `EXTERNAL_DATA_FORMAT_INVALID` | 核对必填模块、查询字段和格式 |
| `400` | `EXTERNAL_DATA_BATCH_INVALID` | `items` 应包含 1 至 500 条记录 |
| `401` | `UNAUTHORIZED` | 核对环境及灰名单专用 Token |
| `201` 中某条 `failed` | `INSTITUTION_DISABLED` / `INSTITUTION_SERVICE_NOT_ENABLED` / `SERVICE_MODULE_DISABLED` | 核对机构和模块是否启用 |
| `201` 中某条 `failed` | `EXTERNAL_DATA_FIELD_REQUIRED` / `EXTERNAL_DATA_FIELD_UNKNOWN` / `EXTERNAL_DATA_FIELD_INVALID` | 核对该行的 `domain`、`note` 及字段类型 |
| `404` | `INSTITUTION_NOT_FOUND` / `SERVICE_MODULE_NOT_FOUND` | 未匹配机构或模块 |
| `409` | `INSTITUTION_MATCH_CONFLICT` / `LIST_NOT_CONFIGURED` | 机构身份不一致或该模块未配置灰名单 |
| `413` | `EXTERNAL_DATA_EXPORT_TOO_LARGE` | 缩小机构范围后重新导出 |
| `413` | `GRAYLIST_XLSX_CELL_TOO_LONG` | 切换为 `format=json` 导出超长内容 |
| `503` | `EXTERNAL_DATA_AUTH_UNAVAILABLE` | 请 ReconFlow 管理员核对灰名单独立 Token 摘要配置 |

失败响应含 `success=false`、`error_code`、`message`，必要时带 `detail`。
