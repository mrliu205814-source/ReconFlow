## 接入与鉴权

示例地址为 `https://reconflow.example.invalid`。此为占位地址，请勿使用真实凭据。

每次请求在请求头中提供自有资产管理专用 Token，无需 ReconFlow 页面登录。示例中的尖括号表示占位符，调用前替换为实际值并保留字段规定的数据类型。请勿将凭据写入日志或提交到代码仓库。

```http
Authorization: Bearer <授权 Token>
```

## 接口速查

```http
POST /api/uic/external/institutions/owned-assets
GET /api/uic/external/institutions/owned-assets/export
```

## 批量导入

| 请求体参数 | 类型 | 必填 | 含义与约束 |
| --- | --- | --- | --- |
| `institution_name` | 字符串 | 是 | 机构全称，去首尾空白后精确匹配。仅传名称时，同名机构分别处理 |
| `module_code` | 字符串 | 是 | 一个已登记的服务模块编码，例如 `counterfeit_app` |
| `ops_tenant_id` | 字符串或整数 | 否 | OPS 机构 ID，推荐用字符串。与机构全称组合限定目标 |
| `items` | 对象数组 | 是 | 每批 1–500 条，每项对应一条资产 |
| `items[].values` | 非空对象 | 是 | 以字段编码为键，业务值为值。字段须在目标模块下启用且归属为模块字段 |

### 业务字段

到目标环境的「服务定义 → 对应服务模块 → 自有资产」核对字段编码、类型和必填标记。启用且标为必填的模块字段，每条资产都要提供有效值。机构名称、机构编号等公共字段由外层参数定位，软件编号等系统字段由 ReconFlow 管理。

| 模块 | `module_code` | 内置模块字段编码示例 |
| --- | --- | --- |
| 钓鱼网站 | `phishing_website` | `keyword`（模块资产关键字） |
| 仿冒应用 | `counterfeit_app` | `software_name`、`package_name` 等，见下表 |
| 欺诈公众号 | `fraud_official_account` | `keyword` |
| 欺诈社交媒体 | `fraud_social_media` | `keyword` |
| 欺诈电话传播 | `fraud_phone` | `keyword` |
| 数字资产泄露－源代码 | `asset_leak_source_code` | `keyword` |
| 数字资产泄露－网盘 | `asset_leak_cloud_drive` | `keyword` |
| 数字资产泄露－文库 | `asset_leak_document_library` | `keyword` |
| 暗网威胁 | `dark_web_threat` | `keyword` |
| 凭证泄露 | `credential_leak` | `keyword` |
| 网站安全 | `website_security` | `url`（网站链接）、`ip`（网站 IP） |

仿冒应用常用字段如下。各项必填性以该环境字段定义为准。

| 字段 | 值类型 | 含义 |
| --- | --- | --- |
| `software_name` | 字符串 | 官方软件名称 |
| `package_name` | 字符串 | 应用包名 |
| `version` | 字符串 | 应用版本号 |
| `apk_name` | 字符串 | 官方 APK 文件名 |
| `disabled_or_removed` | 布尔值 | 是否已停用／下架，使用 JSON 的 `true` 或 `false` |
| `match_by_name_only` | 布尔值 | 是否仅按软件名称匹配 |
| `title_filter_keywords` | 字符串或字符串数组 | 该应用的标题排除词，文本形式每行一个 |
| `certificate_sha256`、`certificate_sha256_alt` | 字符串 | 第一套、第二套证书 SHA-256，非空值须为 64 位十六进制 |
| `certificate_md5`、`certificate_md5_alt` | 字符串 | 第一套、第二套证书 MD5，非空值须为 32 位十六进制 |
| `file_sha256`、`file_md5` | 字符串 | 文件摘要，非空值分别为 64 位、32 位十六进制 |

导入会检查机构、全局模块及机构模块启用状态。按同一机构和模块的完整有效资产字段判重，重复跳过。同名应用可用不同包名、APK 名或其他业务字段区分。

### 请求示例

将以下内容保存为 UTF-8 文件 `owned-assets.json`，替换示例值。

```json
{
  "institution_name": "<机构名称>",
  "module_code": "counterfeit_app",
  "ops_tenant_id": "<OPS ID>",
  "items": [
    {"values": {"software_name": "<应用名 A>", "package_name": "<应用包名 A>"}},
    {"values": {"software_name": "<应用名 B>", "package_name": "<应用包名 B>"}}
  ]
}
```

```powershell
$uicBase = 'https://reconflow.example.invalid'
curl.exe --fail-with-body -X POST "$uicBase/api/uic/external/institutions/owned-assets" `
  -H "Authorization: Bearer $env:UIC_OWNED_ASSETS_TOKEN" `
  -H 'Content-Type: application/json' --data-binary '@owned-assets.json'
```

### 导入返回

`201` 响应包含 `success`、`message`、`data`。`data.module_code` 为本批模块，`matched_count` 为机构数，`created_count`、`skipped_count`、`failed_count` 为按机构累计的结果。

`data.results[]` 每个机构一项，含 `institution_id`（ReconFlow 内部 ID）、`institution_name`、`opsid` 和 `items[]`。`items[].row` 对应从 1 起算的请求行号，`status` 为 `created`、`skipped` 或 `failed`。失败行附 `error_code` 和 `message`。收到 `201` 后查看 `failed_count`。

## 导出

| 查询参数 | 类型 | 必填 | 含义与约束 |
| --- | --- | --- | --- |
| `module_code` | 字符串 | 是 | 目标服务模块编码 |
| `institution_name` | 字符串 | 否 | 按机构全称精确匹配，允许命中多家同名机构 |
| `ops_tenant_id` | 字符串 | 否 | OPS ID，可单独使用。两个机构筛选参数均省略时导出该模块的全部机构记录 |
| `format` | 字符串 | 否 | `xlsx`（默认）或 `json` |

```powershell
$uicBase = 'https://reconflow.example.invalid'
curl.exe --fail-with-body --get "$uicBase/api/uic/external/institutions/owned-assets/export" `
  -H "Authorization: Bearer $env:UIC_OWNED_ASSETS_TOKEN" `
  --data-urlencode 'module_code=counterfeit_app' --data-urlencode 'ops_tenant_id=<OPS ID>' `
  --data-urlencode 'format=xlsx' -o 'owned-assets-export.xlsx'
```

返回 `200` 和附件 `owned_assets.xlsx` 或 `owned_assets.json`。导出有效资产记录的当前启用字段。

- **JSON** 顶层 `items` 为记录数组，`total` 为条数。每项含 `institution_name`、`institution_id`、`opsid`、`module_code`、`record_id`（资产记录 ID）和 `values`（以字段编码为键）。
- **XLSX** 使用「数据」工作表。表头包含机构名称、ReconFlow 机构 ID、OPS ID、服务模块编码、自有资产 ID 和模块字段。程序对接建议使用 JSON。

## 常见失败

| 状态或位置 | 错误码 | 含义 |
| --- | --- | --- |
| HTTP `400` | `EXTERNAL_DATA_BATCH_INVALID` / `EXTERNAL_DATA_FIELD_REQUIRED` / `EXTERNAL_DATA_FIELD_UNKNOWN` / `EXTERNAL_DATA_FORMAT_INVALID` | 批大小、必填项、参数名或格式错误 |
| HTTP `401` | `UNAUTHORIZED` | Token 缺失、无效或使用了其他类别 Token |
| HTTP `404` | `INSTITUTION_NOT_FOUND` / `SERVICE_MODULE_NOT_FOUND` | 未匹配机构或模块 |
| HTTP `409` | `INSTITUTION_MATCH_CONFLICT` | 机构名称与 OPS ID 不一致 |
| HTTP `503` | `EXTERNAL_DATA_AUTH_UNAVAILABLE` | 请联系维护人员核对该类接口的凭据配置 |
| `201` 的失败行 | `REQUIRED_FIELDS_MISSING` / `SERVICE_FIELD_NOT_FOUND` / `SERVICE_FIELD_DISABLED` / `SERVICE_FIELD_NOT_EDITABLE` | 检查字段必填、编码、启用状态及字段归属 |
| `201` 的失败行 | `SERVICE_MODULE_DISABLED` / `INSTITUTION_DISABLED` / `INSTITUTION_SERVICE_NOT_ENABLED` 等 | 检查目标机构和服务启用状态 |
| `201` 的失败行 | `INVALID_APP_ASSET_BOOLEAN` / `INVALID_APP_ASSET_HASH` / `INVALID_APP_ASSET_TEXT` / `INVALID_APP_TITLE_FILTERS` | 仿冒应用字段类型或格式错误 |

整单失败返回 `success=false`、`error_code`、`message`，有补充信息时带 `detail`。
