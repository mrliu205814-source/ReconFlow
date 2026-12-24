## 接入与鉴权

示例地址为 `https://reconflow.example.invalid`。此为占位地址，请勿使用真实凭据。

每次请求在请求头中提供关键词与测绘语句专用 Token，无需 ReconFlow 页面登录。示例中的尖括号表示占位符，调用前替换为实际值并保留字段规定的数据类型。请勿将凭据写入日志或提交到代码仓库。

```http
Authorization: Bearer <授权 Token>
```

## 接口速查

| 用途 | 方法与完整路径 | 成功响应 |
| --- | --- | --- |
| 新增 | `POST /api/uic/external/institutions/keywords` | 201，逐机构逐行返回 |
| 查询可编辑记录 | `GET /api/uic/external/institutions/keywords/export` | 200，传 `editable=1`，返回 `data.items` |
| 文件导出 | `GET /api/uic/external/institutions/keywords/export` | 200，省略 `editable`，返回 XLSX 或 JSON 附件 |
| 修改 | `PATCH /api/uic/external/institutions/keywords` | 200，逐行检查 |
| 删除 | `DELETE /api/uic/external/institutions/keywords` | 200，逐行检查 |

每次指定一个模块。`module_code` 使用下表的英文编码。机构和模块均须启用才可写入。相同文本在不同模块可以同时存在，请勿按文本跨模块操作。

### 服务模块编码

| 模块 | `module_code` |
| --- | --- |
| 钓鱼网站 | `phishing_website` |
| 仿冒应用 | `counterfeit_app` |
| 欺诈公众号 | `fraud_official_account` |
| 欺诈社交媒体 | `fraud_social_media` |
| 欺诈电话传播 | `fraud_phone` |
| 数字资产泄露－源代码 | `asset_leak_source_code` |
| 数字资产泄露－网盘 | `asset_leak_cloud_drive` |
| 数字资产泄露－文库 | `asset_leak_document_library` |
| 暗网威胁 | `dark_web_threat` |
| 凭证泄露 | `credential_leak` |
| 网站安全 | `website_security` |

普通关键词和排除词按目标模块导入，测绘关键词、测绘语句和 DS 域名限钓鱼网站。

## 批量导入

| 请求体参数 | 类型 | 必填 | 含义与约束 |
| --- | --- | --- | --- |
| `institution_name` | 字符串 | 是 | 机构全称，去首尾空白后精确匹配。仅传名称时，命中的每家同名机构各处理一遍 |
| `module_code` | 字符串 | 是 | 一个已登记的服务模块编码。例如 `phishing_website`（钓鱼网站）、`counterfeit_app`（仿冒应用） |
| `ops_tenant_id` | 字符串或整数 | 否 | OPS 机构 ID，推荐用字符串。与名称共同匹配，可限定同名机构中的目标 |
| `items` | 对象数组 | 是 | 每批 1–500 条，同一批可混合下表的类型 |

| `items[].type` 必填值 | 该类型的其他必填字段 | 含义与约束 |
| --- | --- | --- |
| `keyword` | `keyword` | 普通搜索关键词，非空字符串 |
| `exclude` | `keyword` | 当前机构、当前模块的搜索排除词，非空字符串 |
| `survey_keyword` | `field_type`、`keyword` | 测绘关键词类型和关键词原文，限 `phishing_website` |
| `survey_query` | `platform`、`query` | 平台编码和完整测绘语句，限 `phishing_website` |

- `field_type` 可使用 `title`、`body`、`mapping`、`domain`、`ip`、`host`、`port`、`server`、`certificate`、`protocol`、`header`、`service`、`app`、`icon`、`fofa_icon`、`icp_keywords`、`url`、`page.url`、`es_keyword` 和已登记的自定义类型编码。每种类型按对应格式校验。普通词使用 `type=keyword`。`official_domain`、`official_icp_name` 是系统维护的排除类型。
- 常规测绘平台编码为 `fofa`、`hunter`、`quake`、`urlscan`、`community_search`、`es`。完整语句最长 2,000 字符，并受该环境的平台语法规则约束。DS 平台编码为 `ds`，输入规则见下节。
- 每条只填写该类型列出的字段。导入目标需满足机构、全局模块及机构模块启用要求。

### DS 域名和搜索表达式

限定 `phishing_website`、`type=survey_query` 和 `platform=ds`。`query` 必填。`ds_input_type` 在新增 DS 记录时选填，其他平台不传。

| 值 | `query` 填写内容 | 结果 |
| --- | --- | --- |
| 省略或 `official_domain` | 完整域名，例如 `<完整域名>`，不带协议、端口或路径 | 规范化后追加到公共档案官方域名，重复跳过。关键词接口不能修改、删除官方域名 |
| `expression` | 完整 DS 搜索表达式，例如 `<DS 表达式>` | 保存为可编辑测绘语句，按语法规则校验 |

```json
{
  "institution_name": "<机构名称>",
  "module_code": "phishing_website",
  "ops_tenant_id": "<OPS ID>",
  "items": [
    {"type": "survey_query", "platform": "ds", "query": "<测绘语句>"},
    {"type": "survey_query", "platform": "ds", "query": "<测绘语句>", "ds_input_type": "expression"}
  ]
}
```

### 请求示例

将请求体保存为 UTF-8 文件 `keywords.json`，替换机构全称和 OPS ID。

```json
{
  "institution_name": "<机构名称>",
  "module_code": "phishing_website",
  "ops_tenant_id": "<OPS ID>",
  "items": [
    {"type": "keyword", "keyword": "<关键词>"},
    {"type": "exclude", "keyword": "<关键词>"},
    {"type": "survey_keyword", "field_type": "title", "keyword": "<关键词>"},
    {"type": "survey_query", "platform": "fofa", "query": "<测绘语句>"}
  ]
}
```

PowerShell 示例使用环境变量 `UIC_KEYWORDS_TOKEN` 传入 Token。

```powershell
$uicBase = 'https://reconflow.example.invalid'
curl.exe --fail-with-body -X POST "$uicBase/api/uic/external/institutions/keywords" `
  -H "Authorization: Bearer $env:UIC_KEYWORDS_TOKEN" `
  -H 'Content-Type: application/json' --data-binary '@keywords.json'
```

### 导入返回

响应包含 `success`、`message`、`data`。`201` 表示批次已处理，结果可包含失败行。

| `data` 字段 | 含义 |
| --- | --- |
| `module_code` | 本次导入的模块编码 |
| `matched_count` | 命中的机构数 |
| `created_count` / `skipped_count` / `failed_count` | 按机构累计的新增、重复跳过、失败条数 |
| `results[]` | 每个机构一项，包含 `institution_id`（ReconFlow 内部 ID）、`institution_name`、`opsid` 及 `items[]` |
| `results[].items[]` | `row` 是从 1 起算的请求行号，`status` 为 `created`、`skipped` 或 `failed`，失败行附 `error_code` 和 `message` |

## 普通文件导出

| 查询参数 | 类型 | 必填 | 含义与约束 |
| --- | --- | --- | --- |
| `module_code` | 字符串 | 是 | 导出一个已登记的模块。完整测绘语句归属 `phishing_website` |
| `institution_name` | 字符串 | 否 | 按机构全称精确匹配，可与 `ops_tenant_id` 组合 |
| `ops_tenant_id` | 字符串 | 否 | 按 OPS ID 精确筛选，可单独使用。两个机构筛选参数均省略时导出该模块的全部机构记录 |
| `format` | 字符串 | 否 | `xlsx`（默认）或 `json` |
| `ds_input_type` | 字符串 | 否 | 钓鱼网站可传 `expression`、`official_domain` 或 `all`，分别追加 DS 表达式、官方域名或两类记录。省略沿用原范围 |

```powershell
$uicBase = 'https://reconflow.example.invalid'
curl.exe --fail-with-body --get "$uicBase/api/uic/external/institutions/keywords/export" `
  -H "Authorization: Bearer $env:UIC_KEYWORDS_TOKEN" `
  --data-urlencode 'module_code=phishing_website' --data-urlencode 'ops_tenant_id=<OPS ID>' `
  --data-urlencode 'format=json' -o 'keywords-export.json'
```

普通导出含「关键词」和「测绘语句」两个数组或工作表。附件中的「机构ID」可能为 OPS ID。修改、删除请先查下面的可编辑清单，使用其中的 ReconFlow `institution_id`。普通导出不含独立排除词。

## 查询可编辑记录

`GET /api/uic/external/institutions/keywords/export`

| 查询参数 | 必填 | 类型和填写方式 |
| --- | --- | --- |
| `module_code` | 是 | 字符串，模块编码见上表 |
| `editable` | 是 | 固定 `1`，不传则走普通文件导出 |
| `format` | 否 | 可编辑模式默认且仅支持 `json` |
| `institution_name` | 否 | 机构全称，精确匹配，支持与 `ops_tenant_id` 同传 |
| `ops_tenant_id` | 否 | OPS ID，可单用。不接受查询键 `opsid` |
| `institution_id` | 否 | ReconFlow 机构 ID，不可与前两项同时传 |

不传机构筛选项会查询整个模块。没有机构 ID 时用全称查询，核对返回的 `institution_name`、`opsid`、`institution_id` 后锁定一家。返回 `data.total` 和 `data.items[]`。DS 仅列可编辑表达式。本模式不传 DS 筛选参数。

```bash
curl --get "https://reconflow.example.invalid/api/uic/external/institutions/keywords/export" \
  -H "Authorization: Bearer $UIC_KEYWORDS_TOKEN" \
  --data-urlencode "institution_name=<机构名称>" \
  --data-urlencode "module_code=phishing_website" --data "editable=1" --data "format=json"
```

## 修改与删除

`PATCH` 和 `DELETE` 共用 `/api/uic/external/institutions/keywords`。顶层只接受以下三个字段。

| 字段 | 必填 | 类型和填写方式 |
| --- | --- | --- |
| `institution_id` | 是 | 字符串，取自同环境可编辑清单，不填 OPS ID 或名称 |
| `module_code` | 是 | 字符串，和查询时一致 |
| `items` | 是 | 对象数组，1 至 500 行 |

每行都必填字符串 `type`、`id`、`revision`，直接复制查询结果，保留大小写和类型。下表列出额外字段。删除只需定位字段，省略新值。

| `type` | PATCH 和 DELETE 额外必填 | PATCH 新值，必填 |
| --- | --- | --- |
| `keyword` 普通词 | 无 | `keyword` 新文本 |
| `exclude` 排除词 | 无 | `keyword` 新文本 |
| `survey_keyword` 测绘关键词 | `field_type` 原类型 | `keyword` 新文本 |
| `survey_query` 测绘语句 | `source` 原来源（`survey_query` 或 `imported`）和 `platform` 原平台 | `query` 新完整语句 |

DS 语句可附加 `ds_input_type=expression`。行内的 `institution_id`、`institution_name`、`opsid`、`module_code` 可省略，传入则必须与目标一致。禁止借修改变更归属、类型、来源或平台。

### 修改示例

```json
{
  "institution_id":"<机构 ID>",
  "module_code":"phishing_website",
  "items":[
    {"type":"keyword","id":"<记录 ID>","revision":"<记录版本>","keyword":"<关键词>"},
    {"type":"survey_query","id":"<记录 ID>","revision":"<记录版本>","source":"survey_query","platform":"fofa","query":"<测绘语句>"}
  ]
}
```

### 删除示例

```json
{
  "institution_id":"<机构 ID>",
  "module_code":"phishing_website",
  "items":[
    {"type":"survey_keyword","id":"<记录 ID>","revision":"<记录版本>","field_type":"title"},
    {"type":"survey_query","id":"<记录 ID>","revision":"<记录版本>","source":"imported","platform":"hunter"}
  ]
}
```

示例标识都需换成查询值。HTTP 200 仍可能部分失败。检查 `data.updated_count`、`deleted_count`、`failed_count` 以及 `data.items[]` 的 `row`（从 1 开始）、`status`（`updated`、`deleted`、`failed`）。失败行含 `error_code` 和 `message`。版本冲突先重新查询、比对，按最新意图重提失败行。

同名词存在于仿冒应用和钓鱼网站时，删除仿冒应用的普通词会保留钓鱼网站的词。组内改名会影响其他排除词时拒绝该项。测绘词和语句仅限 `phishing_website`。DS 在可编辑清单中仅包含表达式，公共档案的官方域名不在修改或删除范围内。

普通词沿用页面的联动生成规则。钓鱼网站普通词更新时，系统会重新生成对应语句，之前手改过的联动语句也可能被替换。同批提交普通词和语句时，先处理普通词，再校验语句。已经失效的语句修改返回失败，各项结果仍按提交时的行号排列。

语句修改保留共享引用，引用它的任务下次解析时使用新值，删除后不再使用该引用。任务独立覆盖、无引用的独立输入按原规则处理。不会改写已冻结的请求、历史结果或任务启停状态。

## 常见失败

| 状态或位置 | 错误码 | 含义 |
| --- | --- | --- |
| HTTP `400` | `EXTERNAL_DATA_BATCH_INVALID` / `EXTERNAL_DATA_FIELD_REQUIRED` / `EXTERNAL_DATA_FIELD_UNKNOWN` / `EXTERNAL_DATA_FORMAT_INVALID` | 批大小、必填项、参数名或格式错误 |
| HTTP `401` | `UNAUTHORIZED` | Token 缺失、无效或使用了其他类别 Token |
| HTTP `404` | `INSTITUTION_NOT_FOUND` / `SERVICE_MODULE_NOT_FOUND` | 未匹配机构或模块 |
| HTTP `409` | `INSTITUTION_MATCH_CONFLICT` | 名称与 OPS ID 不一致 |
| HTTP `503` | `EXTERNAL_DATA_AUTH_UNAVAILABLE` | 请联系维护人员核对该类接口的凭据配置 |
| `201` 的失败行 | `EXTERNAL_DATA_KEYWORD_TYPE_INVALID` / `EXTERNAL_DATA_SURVEY_MODULE_INVALID` / `INVALID_SURVEY_PLATFORM` 等 | 按行检查关键词类型、机构和模块状态、平台及语法 |
