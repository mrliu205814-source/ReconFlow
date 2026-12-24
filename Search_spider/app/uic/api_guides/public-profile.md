## 接入与鉴权

示例地址为 `https://reconflow.example.invalid`。此为占位地址，请勿使用真实凭据。

每次请求在请求头中提供机构公共信息专用 Token，无需 ReconFlow 页面登录。示例中的尖括号表示占位符，调用前替换为实际值并保留字段规定的数据类型。请勿将凭据写入日志或提交到代码仓库。

```http
Authorization: Bearer <授权 Token>
```

公共信息和单张图片接口共用同一类凭据。资料变更须送审，审核通过后生效。

## 导入机构公共信息

`POST /api/uic/institutions/profile/import-by-name`，请求类型为 `multipart/form-data`。

| 参数 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- |
| `file` | 文件 | 是 | 上传一份 UTF-8 JSON 或 ZIP。ZIP 内须恰好包含一份 `采集信息.json` |
| `logo` | 文件，可重复 | 否 | 上传 JSON 时可附加 Logo，支持 PNG、JPG、JPEG、WEBP、SVG |
| `icon` | 文件，可重复 | 否 | 上传 JSON 时可附加 Icon，支持 PNG、JPG、JPEG、WEBP、ICO |
| `sync_configuration` | 表单文本 | 否 | 默认 `true`，同时提交采集文件中附带的关键词与测绘配置。传小写 `false` 时只提交公共资料和图片 |

JSON 根节点必须有对象 `orgInfo`。匹配使用顶层 `orgName`，缺失时回退到 `orgInfo.机构全称`，至少填写一处。两处均有值时优先按 `orgName` 匹配，档案全称可不同。整包会给每家同名机构送审，导出文件提供的 `opsid` 不能用于限定整包接收方。

```json
{
  "orgName": "<机构名称>",
  "orgInfo": {
    "机构全称": "<机构名称>",
    "简称": "<简称>",
    "域名": ["<完整域名>"],
    "邮箱": ["<邮箱>"],
    "电话": ["<电话>"]
  }
}
```

可选公共字段还包括繁体和英文的全称、简称，俗称、曾用名、统一社会信用代码、地址和机构简介。字段值可以是字符串或字符串数组。测绘配置可通过 `orgInfo.测绘搜索语法` 提交。

- 机构全称精确匹配现有机构。同名匹配到多家时，每家各提交一个审核批次。需要逐家检查 `results`，导入接口目前按名称匹配。
- ZIP 图片放在 `采集信息.json` 的同一目录。示例文件名为 `Logo_官网_1.png` 和 `Icon_官网_1.ico`。上传 ZIP 时图片放在包内。
- JSON 最大 1 MiB，单张图片最大 5 MiB，每类最多 20 张。文件合计上限 24 MiB，ZIP 内读取的资料也受该上限约束。

### 调用示例

Windows PowerShell 中，先设置 `$env:UIC_PUBLIC_PROFILE_TOKEN`，再运行下列任一导入方式。

```powershell
$uicBase = 'https://reconflow.example.invalid'

curl.exe --fail-with-body --header "Authorization: Bearer $env:UIC_PUBLIC_PROFILE_TOKEN" `
  --form 'file=@机构资料.zip' --form 'sync_configuration=false' `
  "$uicBase/api/uic/institutions/profile/import-by-name"

curl.exe --fail-with-body --header "Authorization: Bearer $env:UIC_PUBLIC_PROFILE_TOKEN" `
  --form 'file=@采集信息.json' --form 'logo=@logo.png' --form 'icon=@icon.ico' `
  "$uicBase/api/uic/institutions/profile/import-by-name"
```

### 导入响应

HTTP `200` 表示送审请求已处理。看 `data.results[]` 逐项确认结果，管理员可在 ReconFlow 的「机构信息同步」审核。

| 响应字段 | 含义 |
| --- | --- |
| `institution_name` | 请求匹配使用的机构全称 |
| `matched_count`、`succeeded_count`、`failed_count` | 匹配机构数、送审处理成功数和失败数 |
| `results[].institution_id`、`success` | ReconFlow 内部机构 ID 及该机构是否已处理成功 |
| `results[].batch_id`、`status` | 批次标识和审核状态。新建待处理批次通常为 `pending` |
| `results[].accepted_query_count`、`rejected_query_count`、`keyword_count`、`image_count` | 本批次记录的测绘语句、关键词及图片计数 |
| `results[].error_code`、`message` | 单家送审失败时的原因 |
| `warnings` | 部分采集配置存在不支持的平台时的提示 |

## 导出机构公共信息

`GET /api/uic/external/institutions/public-profile/export`，使用 URL 查询参数。

| 参数 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- |
| `institution_name` | 字符串 | 是 | 机构全称，去除首尾空白后精确匹配 |
| `ops_tenant_id` | 字符串 | 否 | OPS 机构 ID，用于从同名机构中选择目标。名称和 ID 须同时匹配 |

```powershell
$uicBase = 'https://reconflow.example.invalid'

curl.exe --fail-with-body --get --header "Authorization: Bearer $env:UIC_PUBLIC_PROFILE_TOKEN" `
  --data-urlencode 'institution_name=<机构名称>' --data-urlencode 'ops_tenant_id=<OPS ID>' `
  --output 'public-profile.zip' "$uicBase/api/uic/external/institutions/public-profile/export"
```

HTTP `200` 返回 `application/zip`，内有 `采集信息.json` 和已有的 Logo、Icon。JSON 中的 `institution_id` 是 ReconFlow 内部 ID，`opsid` 是输出里记录的 OPS 机构 ID。请求筛选使用 `ops_tenant_id`。

单家机构的文件直接放在 ZIP 中。同名多家会按机构放入 `1/`、`2/` 等目录。导入只接受一份 `采集信息.json`，如需回传，先把对应目录单独打包并核对同名送审范围。

## 常见响应

| HTTP 状态 | 含义 |
| --- | --- |
| `400` | 缺少必填项、文件格式错误，或请求包含未支持字段。ZIP 导出传旧请求参数 `opsid` 时返回 `EXTERNAL_DATA_FIELD_UNKNOWN` |
| `401` | Token 缺失或无效 |
| `404` | 没有匹配的机构 |
| `409` | 导出时机构全称与所填 OPS 机构 ID 不匹配 |
| `413` | 上传文件超过允许大小 |
| `503` | 服务端鉴权配置不可用 |
