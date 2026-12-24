## 接入与鉴权

示例地址为 `https://reconflow.example.invalid`。此为占位地址，请勿使用真实凭据。

每次请求在请求头中提供白名单管理专用 Token，无需 ReconFlow 页面登录。示例中的尖括号表示占位符，调用前替换为实际值并保留字段规定的数据类型。请勿将凭据写入日志或提交到代码仓库。

```http
Authorization: Bearer <授权 Token>
```

## 接口速查

```http
POST /api/uic/external/institutions/lists/white
POST /api/uic/external/institutions/{institution_id}/lists/white
GET /api/uic/external/service-definitions/{module_code}/lists/white/export
```

## 导入

### 机构定位

| 参数 | 位置与类型 | 必填 | 含义与约束 |
| --- | --- | --- | --- |
| `institution_name` | 请求体，字符串 | 按名称导入时必填 | 机构全称，去首尾空白后精确匹配。仅传名称时，命中的每家同名机构分别导入 |
| `institution_id` | 按 ID 导入的路径，字符串 | 该路径必填 | ReconFlow 内部机构 ID。此路径直接使用 URL 中的 ID 定位 |
| `institution_id` | 按名称导入的请求体，字符串 | 否 | 与机构全称组合核对 ReconFlow 内部 ID |
| `ops_tenant_id` | 按名称导入的请求体，字符串或整数 | 否 | OPS 机构 ID，推荐用字符串，与名称及已提供的 机构 ID 共同匹配 |

### 业务参数

以下字段适用于两个 POST 入口。

| 请求体参数 | 类型 | 必填 | 含义与约束 |
| --- | --- | --- | --- |
| `module_code` | 字符串 | 是 | 已配置可用白名单字段的服务模块编码 |
| `values` | 对象 | 单条导入时提供 | 以白名单字段编码为键，按当前模块字段的必填设置填写。批量导入时选填，给本次各条域名设置共用字段 |
| `domains` | 字符串数组 | 批量域名导入时必填 | 每次 1–1,000 个域名，仅用于有可写域名字段的模块。批量模式使用数组中的域名填充每条记录 |

### 可填字段

目标环境中「服务定义 → 对应模块 → 白名单」的字段编码和必填标记是业务字段依据。下表列出内置字段，管理员可调整字段启用和必填设置。

| 模块 | 常见字段和含义 | 必填说明 |
| --- | --- | --- |
| 钓鱼网站 `phishing_website` | `domain`（域名）、`ip`（IP 地址） | 以目标环境设置为准 |
| 仿冒应用 `counterfeit_app` | `domain`（域名） | 按字段设置校验，调用时填写具体域名 |
| 网站安全 `website_security` | `url`（完整网站 URL）、`ip`（IP 地址） | 以目标环境设置为准 |
| 欺诈公众号 `fraud_official_account`、欺诈社交媒体 `fraud_social_media`、欺诈电话传播 `fraud_phone` | `username`（用户名）、`user_id`（平台用户 ID）、`platform`（平台）、`profile_url`（主页链接） | 内置定义均为必填，以目标环境设置为准 |
| 数字资产泄露－源代码 `asset_leak_source_code`、数字资产泄露－网盘 `asset_leak_cloud_drive`、数字资产泄露－文库 `asset_leak_document_library` | 按目标环境配置的白名单字段 | 以目标环境设置为准 |
| 暗网威胁 `dark_web_threat`、凭证泄露 `credential_leak` | 按目标环境配置的白名单字段 | 以目标环境设置为准。没有可对外字段时返回 `LIST_NOT_CONFIGURED` |

- `domain` 填域名，例如 `<域名>`，接口会转为小写并去除末尾点。`ip` 填 IPv4 或 IPv6。URL 字段填 HTTP 或 HTTPS 协议开头的完整地址。
- 仿冒应用的外部接口覆盖域名白名单。标题过滤关键词在 ReconFlow 对应页面维护。`custom_*` 是 ReconFlow 页面维护的扩展字段，外部白名单接口排除这类字段。
- 导入用于新增。按名称提交和批量域名提交遇到重复记录时计入 `skipped_count`。按 机构 ID 提交单条，遇重复记录返回 `409 LIST_ENTRY_DUPLICATE`。批量域名中有校验失败时，接口报对应行号。

### 请求示例

按机构名称导入单条。将以下内容保存为 UTF-8 文件 `whitelist.json`，替换示例值。

```json
{
  "institution_name": "<机构名称>",
  "ops_tenant_id": "<OPS ID>",
  "module_code": "counterfeit_app",
  "values": {"domain": "<域名 A>"}
}
```

```powershell
$uicBase = 'https://reconflow.example.invalid'
curl.exe --fail-with-body -X POST "$uicBase/api/uic/external/institutions/lists/white" `
  -H "Authorization: Bearer $env:UIC_WHITELIST_TOKEN" `
  -H 'Content-Type: application/json' --data-binary '@whitelist.json'
```

按 机构 ID 批量导入时，将路径改为 `/api/uic/external/institutions/{institution_id}/lists/white`，把 `{institution_id}` 换成实际 ID，再提交以下结构。

```json
{
  "module_code": "counterfeit_app",
  "domains": ["<域名 A>", "<域名 B>"]
}
```

### 导入返回

`201` 响应包含 `success`、`message`、`data`。新增条目包含 `list_entry_id`、`institution_id`、`institution_name`、`module_code`、`list_kind`、`values`、`created_at`、`updated_at`、`deleted_at`。

| 入口 | `data` 结构 |
| --- | --- |
| 按名称，单条或域名批量 | `institution_name`、`matched_count`、`created_count`、`skipped_count`、`results[]`。每个机构结果含 `institution_id`、`name`、`ops_tenant_id`、计数和 `entries[]` |
| 按 机构 ID，单条 | `entry` 为本次新增条目 |
| 按 机构 ID，域名批量 | `entries[]` 为新增条目，`created_count` 和 `skipped_count` 为本次计数 |

## 导出

| 参数 | 位置与类型 | 必填 | 含义与约束 |
| --- | --- | --- | --- |
| `module_code` | 路径，字符串 | 是 | 将 `{module_code}` 替换成服务模块编码 |
| `institution_name` | 查询，字符串 | 否 | 按机构全称精确匹配，可以命中多家同名机构 |
| `institution_id` | 查询，字符串 | 否 | ReconFlow 内部 ID，可单独过滤，或与名称／OPS ID 联合核对 |
| `ops_tenant_id` | 查询，字符串 | 否 | OPS ID，可单独过滤，或与名称／机构 ID 联合核对 |
| `q` | 查询，字符串 | 否 | 在机构名称及可导出的白名单字段内按文本包含匹配 |
| `field_<字段编码>` | 查询，字符串 | 否 | 指定白名单字段按文本包含匹配，如 `field_domain=<域名>`。多个字段过滤同时生效 |
| `format` | 查询，字符串 | 否 | `xlsx`（默认）、`csv`、`json`、`zip`。`csv-zip` 也是 ZIP 的可用写法 |

三个机构筛选参数都省略时，导出相应模块的机构记录。`list_scope` 仅用于 ReconFlow 页面，外部导出请省略。

```powershell
$uicBase = 'https://reconflow.example.invalid'
curl.exe --fail-with-body --get "$uicBase/api/uic/external/service-definitions/counterfeit_app/lists/white/export" `
  -H "Authorization: Bearer $env:UIC_WHITELIST_TOKEN" `
  --data-urlencode 'institution_name=<机构名称>' --data-urlencode 'field_domain=<域名>' `
  --data-urlencode 'format=xlsx' -o 'whitelist-export.xlsx'
```

返回 `200` 和附件。使用机构名称或 OPS ID 匹配时，响应头 `X-UIC-Matched-Institution-Count` 为匹配机构数，机构分组可包含零条记录的机构。

| 格式 | 文件结构 |
| --- | --- |
| Excel | 按名称或 OPS ID 匹配时有「机构索引」和分机构工作表，索引包含 机构 ID、OPS ID、页名和条数。其余查询返回「白名单」工作表 |
| CSV | 一份 UTF-8 CSV，按名称或 OPS ID 匹配时带 `ReconFlow 机构 ID` 和 `OPS ID` 列 |
| JSON | 顶层有 `version`（值为 2）、`scope`、`categories`、`institutions[]`。机构有 `institution_id`、`name`、`ops_tenant_id`，记录在 `lists.white[]`，含 `list_entry_id`、`module_code` 和 `values` |
| ZIP | 包含 CSV 与 `manifest.json`。按名称或 OPS ID 匹配时每家机构一份 CSV，清单含机构 ID、文件名和条数 |

## 常见失败

| 状态 | 错误码 | 含义 |
| --- | --- | --- |
| `400` | `INSTITUTION_NAME_REQUIRED` / `INSTITUTION_NAME_INVALID` / `INSTITUTION_ID_INVALID` | 名称或 ID 缺失或格式错误 |
| `400` | `LIST_MODULE_REQUIRED` / `LIST_ENTRY_FIELD_REQUIRED` / `LIST_ENTRY_FIELD_INVALID` / `LIST_DOMAIN_BATCH_INVALID` | 模块、字段或域名批次校验失败 |
| `400` | `LIST_SCOPE_INVALID` / `EXPORT_FORMAT_INVALID` | 核对导出范围和文件格式 |
| `401` | `UNAUTHORIZED` | Token 缺失或无效 |
| `404` | `INSTITUTION_NOT_FOUND` | 未匹配机构 |
| `409` | `INSTITUTION_MATCH_CONFLICT` / `LIST_NOT_CONFIGURED` / `LIST_DOMAIN_BATCH_UNSUPPORTED` / `LIST_ENTRY_DUPLICATE` | 机构身份不一致、字段未配置、模块不支持批量域名或单条记录重复 |
| `503` | `EXTERNAL_WHITELIST_UNAVAILABLE` | 独立白名单 Token 配置不可用 |

失败响应含 `success=false`、`error_code`、`message`，必要时带 `detail`。
