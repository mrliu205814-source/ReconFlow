## 1. 接入与鉴权

示例地址为 `https://reconflow.example.invalid`。此为占位地址，请勿使用真实凭据。

每次请求在请求头中提供采集数量优化专用 Token，无需 ReconFlow 页面登录。示例中的尖括号表示占位符，调用前替换为实际值并保留字段规定的数据类型。请勿将凭据写入日志或提交到代码仓库。

```http
Authorization: Bearer <授权 Token>
```

PowerShell 7 初始化示例，先在调用端配置环境变量 `UIC_API_TOKEN`。

```powershell
$url = "https://reconflow.example.invalid/api/uic/external/collection-volume"
$headers = @{ Authorization = "Bearer $env:UIC_API_TOKEN" }
```

## 2. 拉取待优化语句

`GET /api/uic/external/collection-volume`

默认按北京时间昨天的计划触发日，拉取**没有明确采集数量的全部逐语句终态记录**，仍须能关联当前可回写配置。例如同一语句昨天因 Quake 无积分跳过，回执已结束且未报告数量，就会出现在未知结果中。

同一轮、同一平台、同一语句只计一次。只认逐语句回执中的非负整数 `raw_result_count`，0 单独成档。分片全部结束且数量都有效时求和，任一分片数量缺失则归为未知。未结束的记录、整轮被调度跳过的任务不参与。仅有平台汇总的历史轮次在页面单列说明，不能生成回写候选。

| 需要的数据 | URL 查询参数 |
| --- | --- |
| 全部数量未知 | 不传 `min_quantity` 和 `max_quantity`，也不传 `unknown_reason` |
| 零采集，恰好 0 条 | `?min_quantity=0&max_quantity=0` |
| 正常，1 至 199 条 | `?min_quantity=1&max_quantity=199` |
| 偏高，200 至 499 条 | `?min_quantity=200&max_quantity=499` |
| 需关注，500 至 999 条 | `?min_quantity=500&max_quantity=999` |
| 异常，至少 1000 条 | `?min_quantity=1000` |
| 全部已知数量，含 0 | `?min_quantity=0` |
| 沿用旧版 0 至 199 条 | `?min_quantity=0&max_quantity=199` |
| 只查 Quake 无积分 | `?platform=quake&unknown_reason=quota_exhausted` |
| 只查执行报错且无数量 | `?unknown_reason=execution_error` |
| 只查正常执行但无数量 | `?unknown_reason=no_count` |

**只传上限时，下限默认是 200。** `max_quantity=499` 查 200 至 499 条。只传 `max_quantity=0` 或 `max_quantity=199` 都会返回 HTTP 400。查 0 至 499 条要同时传 `min_quantity=0&max_quantity=499`。

举例来说，A 采集到 350 条，B 采集到 80 条，C 已执行但数量缺失。不传上下限只返回 C，传 `min_quantity=200` 只返回 A，传 `min_quantity=0` 返回 A 和 B。如果两类都需要，请分两次查询，按同一版本的 `candidate_id` 合并命中记录，每个候选仅回写一次。

### 查询参数

全部可选。只支持下表字段，每次可指定一个机构、一个平台。

| 参数 | 允许值 | 省略时的行为 |
| --- | --- | --- |
| `start_date` | 起始日，`YYYY-MM-DD` | 仅给结束日则只查结束日 |
| `end_date` | 结束日，`YYYY-MM-DD` | 仅给起始日则只查起始日。两者都省略查昨天 |
| `min_quantity` | 含下限，`0`、`1`、`200`、`500`、`1000` | 只给上限时取 200，两个数量参数都省略时只查未知 |
| `max_quantity` | 含上限，`0`、`199`、`499`、`999` | 已传下限时无上限 |
| `unknown_reason` | 下表中的一个英文原因代码，只能用于未知数量查询 | 未知查询不限制原因 |
| `ds_input_type` | `official_domain` 官方域名、`expression` 搜索语句、`all` 两者都查。只影响 DS 记录 | DS 仅返回官方域名，不附加类型字段 |
| `institution_name` | ReconFlow 机构全名，去掉首尾空白后精确匹配 | 全部机构 |
| `platform` | `ds`、`es`、`fofa`、`hunter`、`quake`、`urlscan`、`community_search` | 全部平台 |
| `format` | `json` 或 `xlsx` | `json` |

- 日期按计划触发时间筛选，含起止日，最早为北京时间今天往前 29 天，最晚为今天。起始日不能晚于结束日。
- 数量可跨档组合，但边界必须在表中，且下限不能大于上限。`min_quantity=650` 无效。
- 查询使用 `institution_name`。同名机构按各自的 机构 ID 分开返回，名称未匹配时返回空列表。查询时传旧参数 `institution_id`、`opsid` 或 `ops_tenant_id` 会报错。回写仍使用候选标识和版本。
- 外部接口可查近 30 个北京时间自然日。逐语句执行记录及关联执行按 30 天保留，满足清理条件后才删除。已清理的旧记录不会自动恢复。ReconFlow 采集数量图及明细仍最多展示 7 天。

### 数量未知的原因

每条 `items[].matches[]` 命中记录分别判断原因。`unknown_reason` 用于程序筛选，`unknown_reason_label` 用于显示。`quantity` 为 `null` 才有这两个字段。`quantity` 为数字 0 表示明确返回 0 条，不属于未知。执行结果与数量分开判断，例如执行报错但已返回 300 条时，按 300 条筛选，执行结果仍可为失败。

| `unknown_reason` | 中文分类 | 判断依据或示例 |
| --- | --- | --- |
| `quota_exhausted` | 平台无积分 | 回执有明确额度耗尽诊断，例如 Quake 的 `QUAKE_QUOTA_EXHAUSTED`、Hunter 的 `40204` 或权益积分余额为 0 |
| `execution_error` | 执行报错 | 有执行或尝试证据，回执表明失败或包含错误，例如分页超时且未返回数量 |
| `limit_reached` | 达到上限跳过 | `remote_input_state=skipped_limit_reached`，已达到本轮上限 |
| `disabled` | 平台禁用 | `remote_input_state=skipped_disabled`，平台被禁用而跳过 |
| `not_executed` | 其他未执行 | 回执明确标记 `executed=false`，未命中前述具体跳过原因 |
| `missing_receipt` | 缺少回执 | 语句单元已结束，但没有可用的逐语句回执 |
| `unconfirmed` | 执行情况不明 | 有回执，但执行标记和尝试次数不足以确认是否实际执行 |
| `partial` | 部分完成未报数量 | 有执行证据，部分完成，未报告有效数量且没有更具体的错误 |
| `no_count` | 正常执行但无数量 | 有执行证据且未发现错误，数量字段缺失、为 `null` 或不是有效的非负整数 |

同一语句有多个缺量分片时，按上表从上到下取一个主要原因。同一候选在不同轮次可能有不同原因，筛选后 `matches` 只保留符合条件的轮次。需要查多个原因时可不传原因并在本地筛选，也可分别请求后按候选和版本合并。

页面还显示第 10 类“仅平台回执”（`platform_only`）。这类历史记录没有可定位的逐语句候选，外部接口不返回，也不能用作筛选值。页面记录数与接口候选数可能不同。

**避免 HTTP 400**。不能把 `unknown_reason` 与任意数量上下限混用，不能传空字符串、中文分类名、逗号拼接的多个代码或 `platform_only`。查全部未知时直接省略这些参数。

### PowerShell 7 查询示例

先执行第 1 节初始化代码。以下均为 GET。日期按北京时间计算。

```powershell
# 旧协议。默认查询昨天数量未知的候选
$result = Invoke-RestMethod -Method Get -Uri $url -Headers $headers
$result.total

# 单独查询零采集与 1 至 199 条
$zero = Invoke-RestMethod -Method Get -Uri "${url}?min_quantity=0&max_quantity=0" -Headers $headers
$normal = Invoke-RestMethod -Method Get -Uri "${url}?min_quantity=1&max_quantity=199" -Headers $headers

# 最近 7 个自然日（含今天），只查 Quake 无积分
$today = [DateTimeOffset]::UtcNow.ToOffset([TimeSpan]::FromHours(8))
$start = $today.AddDays(-6).ToString('yyyy-MM-dd')
$end = $today.ToString('yyyy-MM-dd')
$quotaUri = "${url}?start_date=$start&end_date=$end&platform=quake&unknown_reason=quota_exhausted"
$quota = Invoke-RestMethod -Method Get -Uri $quotaUri -Headers $headers

# 对每个候选逐条读取命中记录。用 $null 判断未知，避免把 0 也当作空值
foreach ($item in $quota.items) {
    foreach ($hit in $item.matches) {
        [pscustomobject]@{
            institution = $item.institution_name
            platform = $item.platform
            query = $item.original_query
            planned_at = $hit.planned_at
            quantity = if ($null -eq $hit.quantity) { '未知' } else { $hit.quantity }
            reason = $hit.unknown_reason
            label = $hit.unknown_reason_label
            result = $hit.execution_result
        }
    }
}

# 下载同一筛选范围的 Excel
Invoke-WebRequest -Uri "$quotaUri&format=xlsx" -Headers $headers -OutFile './quake-quota.xlsx'

# 分别查询昨天的执行报错、正常执行但无数量
$failed = Invoke-RestMethod -Method Get -Uri "${url}?unknown_reason=execution_error" -Headers $headers
$noCount = Invoke-RestMethod -Method Get -Uri "${url}?unknown_reason=no_count" -Headers $headers

# 查询昨天所有已知数量的 DS 表达式，含 0 条
$expressions = Invoke-RestMethod -Method Get -Uri "${url}?platform=ds&ds_input_type=expression&min_quantity=0" -Headers $headers

# 供第 3 节回写示例使用。替换机构全名，查询昨天 500 至 999 条的 DS 官方域名
$institutionName = [uri]::EscapeDataString('<机构名称>')
$uri = "${url}?institution_name=$institutionName&platform=ds&min_quantity=500&max_quantity=999"
$filtered = Invoke-RestMethod -Method Get -Uri $uri -Headers $headers
```

### JSON 响应示例

GET 成功时以附件形式返回 `collection-volume.json`，可直接解析响应正文。以下模拟新版不传数量参数时的响应，日期仅作示例。示例标识和版本仅用于展示结构，实际回写须使用接口返回的完整值。

```json
{
  "timezone": "Asia/Shanghai",
  "start_date": "<开始日期>",
  "end_date": "<结束日期>",
  "min_quantity": null,
  "max_quantity": null,
  "total": 1,
  "items": [
    {
      "candidate_id": "<候选A>",
      "expected_version": "<版本A>",
      "institution_id": "<机构 ID>",
      "institution_name": "<机构名称>",
      "opsid": "<OPS ID>",
      "platform": "ds",
      "original_query": "<域名>",
      "matches": [
        {
          "run_id": "<执行 ID>",
          "schedule_id": "<计划 ID>",
          "quantity": null,
          "windows": [{"start": "<开始日期>", "end": "<结束日期>"}],
          "started_at": "<实际启动时间>",
          "planned_at": "<计划触发时间>",
          "unknown_reason": "no_count",
          "unknown_reason_label": "正常执行但无数量",
          "status": "succeeded",
          "execution_result": "采集完成"
        }
      ]
    }
  ]
}
```

| 字段 | 含义与用法 |
| --- | --- |
| `total`、`items` | 候选数和候选数组。无命中时分别为 `0` 和 `[]`。上下限均为 `null` 表示只查未知。下限有值且上限为 `null` 表示无上限 |
| `candidate_id`、`expected_version` | 候选标识与配置版本。按同一条候选成对保存，回写时原样传入 |
| `institution_id`、`institution_name`、`opsid` | ReconFlow 机构 ID、机构名称、OPS 机构 ID。未绑定 OPS 时 `opsid` 可为空 |
| `platform`、`original_query` | 来源平台和原语句。DS 默认返回原官方域名，显式查询表达式时返回语句原文 |
| `ds_input_type` | 显式传入同名查询参数时，DS 候选返回 `official_domain` 或 `expression`，其他平台不返回 |
| `matches[]` | 该候选所有符合筛选条件的记录，含未执行终态。`schedule_id` 为任务 ID，`run_id` 为执行 ID |
| `matches[].unknown_reason`、`matches[].unknown_reason_label` | 未知数量命中的主要原因代码和中文说明。已知数量不返回这两个字段 |
| `quantity` | 该次执行的逐语句、去重前采集量。未知数量返回 `null`，0 表示确实采集到 0 条。只有平台总数、无法定位到具体语句的记录不返回 |
| `windows[]` | 本次实际采集范围，可有多段。DS 和 Hunter 显示到日，其他平台按回执精度返回。DS 的结束日期不计入采集范围 |
| `planned_at`、`started_at` | 北京时间计划触发时间和实际开始时间，分别到秒、到分钟。实际开始时间缺失时为 `null` |
| `status`、`execution_result` | `succeeded` 采集完成、`partial` 部分完成、`failed` 采集失败。数量达标时也要留意执行状态 |

例如同一条语句一天内分别采集 499、500、1000 条，传 `min_quantity=500` 只返回 **1 个候选、2 条命中记录**。两次各 300 条不会合并成 600 条。只返回仍能定位到当前配置且原文匹配的候选，历史回执仍保留在 ReconFlow。

### Excel 响应

`format=xlsx` 返回 `collection-volume.xlsx`。工作表「语句」每行一个候选，工作表「命中记录」每行一次命中，按「候选标识」关联。超长原语句会拆到「原语句（续2）」等列，需按列顺序拼接。数量未知时 Excel 的采集数量单元格留空，「命中记录」末列补充「数量未知原因」，原列顺序保持不变。回写只接收 JSON。

## 3. 批量回写优化结果

`POST /api/uic/external/collection-volume/replace`，请求头另加 `Content-Type: application/json; charset=utf-8`。

请求体最外层只允许 `items`，值为非空数组。每个元素对应一条原配置。需要把一条原语句拆成多条时，把全部新值写在**同一个元素**的 `new_queries` 中。

| 每项字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `candidate_id` | 字符串 | 是 | GET 返回的完整候选标识 |
| `expected_version` | 字符串 | 是 | 同一候选对应的配置版本 |
| `new_queries` | 字符串数组或显式空值 | 是 | 非空数组用于替换，空值用于仅删除。DS 官方域名只接受完整域名。DS 表达式按语句校验，删除时只接受空数组 |
| `original_query` | 字符串 | 否 | 对账用，提供时须与拉取原文完全一致 |
| `write_if_source_changed` | 布尔值 | 否 | 默认 `false`。仅在原配置已修改或消失时决定是否补写。请用布尔值，不要传字符串 |

**回写协议保持不变。** 只发送上表中的字段。不要把 GET 整条对象直接提交，`unknown_reason`、`unknown_reason_label`、`ds_input_type`、`platform`、`institution_id`、`matches` 等额外字段会导致该项失败。

### 请求示例

第一项把一个 DS 域名拆成两个新域名，第二项展示普通语句的写法。两个候选须分别取自各自的拉取结果。

```json
{
  "items": [
    {
      "candidate_id": "<候选A>",
      "expected_version": "<版本A>",
      "original_query": "<域名>",
      "new_queries": ["<新域名 A>", "<新域名 B>"],
      "write_if_source_changed": false
    },
    {
      "candidate_id": "<候选B>",
      "expected_version": "<版本B>",
      "new_queries": ["<新语句 A>", "<新语句 B>"]
    }
  ]
}
```

### 仅删除原语句

**仅删除时优先传空数组，DS 表达式只接受空数组。** 无需修改时请从 `items` 中移除该候选。下例是完整的删除请求，两个标识都必须来自同一条拉取结果。

```json
{
  "items": [
    {"candidate_id": "<候选A>", "expected_version": "<版本A>", "new_queries": []}
  ]
}
```

- 除 DS 表达式外，明确传 `[]`、`null`、`""`、纯空白字符串，或全部由空值组成的数组（例如 `[null, " "]`），都表示仅删除。漏传字段、空值与有效值混用、数字、布尔值和对象会导致该项失败。
- 普通语句和 DS 表达式按语句库规则移除原语句，不新增语句。DS 官方域名候选**保留档案中的原官方域名**，仅从该机构当前使用它的已有 DS 任务中排除。已冻结内容和历史回执保留。
- 删除仍须校验版本。原配置已变更或消失时返回失败，即使设置 `write_if_source_changed=true` 也不会删除当前配置。

### DS 搜索语句

省略 `ds_input_type` 时，DS 仍只返回官方域名，旧候选仍可按原版本回写。新调用可使用 `GET /api/uic/external/collection-volume?platform=ds&ds_input_type=expression&min_quantity=0`，或将类型设为 `all` 同时获取官方域名和语句。显式传 `official_domain` 可获取标注类型的域名。扩展响应的 DS 行携带 `ds_input_type`，Excel 有带类型的 DS 候选时，「语句」页在末尾增加「DS 输入类型」。命中量按每条输入的回执统计，不能用来推算实际请求次数或唯一域名数。

回写路径和鉴权不变。服务端核对签名、所属机构、来源及版本。表达式候选的替换示例如下。仅删除时传 `"new_queries":[]`，缺字段、空白、null、空白数组元素、无效语句或包含原语句均会导致该项失败。不会写入官方域名。

```json
{"items":[{"candidate_id":"从查询结果原样取值","expected_version":"对应版本","new_queries":["<新表达式 A>","<新表达式 B>"]}]}
```

### DS 域名格式

直接传完整主机名，例如 `<完整域名>` 或 `<多级域名>`。允许多级子域名、纯数字中间段和段内连字符。服务端按 IDNA 转换为小写 ASCII，去掉末尾的点，保留全部层级。转换后至少两段，单段 1 至 63 个字符，全长不超过 253 个字符。各段使用字母、数字或内部连字符，并须通过 IDNA 校验。IP 地址、下划线、协议、路径、端口和通配符不能作为回写域名。通过格式校验不代表域名已解析或可访问。

### 替换对配置和任务的影响

| 回写时的原配置 | 处理结果 |
| --- | --- |
| 普通语句及 DS 表达式，版本一致 | 新语句写入同机构、同平台的语句库，按语句库删除规则移除原语句，更新当前使用原语句的相关任务 |
| DS，原域名仍在 | 新域名加入机构公共信息的官方域名字段。**档案保留原域名**，同机构当前使用该域名的所有相关已有 DS 任务会排除它 |
| 原配置已修改或消失，默认 `false` | 该项失败，保留当前配置。重新拉取并核对后再决定如何处理 |
| 原配置已修改或消失，新值非空且显式传 `true` | 只补写新值，跳过重复，保留他人已修改的配置，不执行原值删除或相关任务排除 |

**`true` 不是通用的“仅新增”开关。** 原配置仍匹配时，无论开关取值如何都会正常替换。候选标识无效或版本与候选不配对时，开启补写也不会通过校验。

同一项内的新值先去重，已存在的值跳过新增。请勿把原值作为唯一的新值提交来表示“不改”，无需修改的候选应直接从请求中移除。替换结果参与后续轮次的输入解析，保留已冻结执行内容和历史回执，不触发历史重跑。

### PowerShell 提交示例

下面从第 2 节的 `$filtered` 中选择唯一匹配的测试域名，构造单项请求。请替换测试机构名称及 ID、原域名和新域名，先预览请求。

```powershell
$selected = @($filtered.items | Where-Object {
    $_.institution_id -eq '<机构 ID>' -and $_.platform -eq 'ds' -and $_.original_query -eq '<域名>'
})
if ($selected.Count -ne 1) { throw '未匹配到唯一候选，请核对筛选条件' }
$candidate = $selected[0]
$body = @{
    items = @(
        @{
            candidate_id = $candidate.candidate_id
            expected_version = $candidate.expected_version
            original_query = $candidate.original_query
            new_queries = @('<新域名 A>', '<新域名 B>')
            write_if_source_changed = $false
        }
    )
} | ConvertTo-Json -Depth 8
$body
```

**以下代码会实际写入。** 核对目标环境、候选和新值后，再单独执行。

```powershell
$response = Invoke-RestMethod -Method Post -Uri "$url/replace" -Headers $headers -ContentType 'application/json; charset=utf-8' -Body $body
$response.data | Select-Object replaced_count, added_only_count, deleted_count, failed_count
$response.data.items | Select-Object row, status, affected_schedule_ids, error_code, message, source_code, source_message
if ($response.data.failed_count -gt 0) { Write-Warning '有回写项失败，请按 row 核对，避免重复提交成功项' }
```

### 响应示例与结果判定

以下对应上面的两项 JSON 请求。第一项成功，第二项因原语句已被修改而失败。

```json
{
  "success": true,
  "message": "ok",
  "data": {
    "replaced_count": 1,
    "added_only_count": 0,
    "deleted_count": 0,
    "failed_count": 1,
    "items": [
      {
        "row": 1,
        "candidate_id": "<候选A>",
        "status": "replaced",
        "created": [{"value": "<新域名 A>"}],
        "skipped": [{"value": "<新域名 B>"}],
        "affected_schedule_ids": ["<计划 ID>", "<计划 ID B>"]
      },
      {
        "row": 2,
        "candidate_id": "<候选B>",
        "status": "failed",
        "error_code": "COLLECTION_SOURCE_CHANGED",
        "message": "原语句已被修改，请重新拉取"
      }
    ]
  }
}
```

**HTTP 200 和 `success: true` 只能说明批次已处理。** 每项独立提交，单项业务失败只回滚该项。按 `row`（从 1 开始）与 `candidate_id` 对应原请求。

| `data.items[].status` | 含义 | 调用方应检查 |
| --- | --- | --- |
| `replaced` | 已执行正常替换 | `created` 新增值、`skipped` 已有值、`affected_schedule_ids` 本次更新的任务 ID，可为空 |
| `added_only` | 原配置有变化，仅执行补写 | 除上述字段外，查看 `source_code`、`source_message` 确认补写原因。不要把它算作已替换 |
| `deleted` | 仅删除或 DS 任务排除 | `created`、`skipped` 均为空数组，`affected_schedule_ids` 列出实际更新的任务 |
| `failed` | 该项失败 | 查看 `error_code`、`message`，修正后只处理需要重试的项 |

`created` 和 `skipped` 均为对象数组。DS 官方域名对象含 `value`，其他平台还含 `source` 和 `id`。四个计数分别统计正常替换、仅补写、仅删除和失败的请求项数，不代表新建语句条数。

## 4. 常见问题与重试

### 整个请求失败

请求级错误通常从 JSON 顶层读取 `error_code` 和 `message`，例如以下响应。

```json
{
  "success": false,
  "error_code": "UNAUTHORIZED",
  "message": "外部接口 Token 无效"
}
```

| HTTP | 错误码 | 处理方式 |
| --- | --- | --- |
| 400 | `COLLECTION_OPTIMIZATION_INVALID` | 检查查询参数、近 30 天日期、数量档位，或 POST 顶层是否只有非空 `items` 数组 |
| 400 | `INVALID_JSON` / `INVALID_REQUEST` | 检查 JSON 语法、编码和顶层对象类型 |
| 401 | `UNAUTHORIZED` | 检查 Bearer 请求头、环境和专用 Token |
| 413 | `REQUEST_BODY_TOO_LARGE` | 按候选拆分批次，保留同一候选的完整新值数组 |
| 503 | `EXTERNAL_DATA_AUTH_UNAVAILABLE` | 联系 ReconFlow 维护方核对独立 Token 配置，检查是否与其他类别共用了凭据 |

若返回 404 或 HTML 页面，先核对环境是否已部署该版本，以及基础地址前缀是否正确。

### HTTP 200 但单项失败

| 单项错误码 | 处理方式 |
| --- | --- |
| `COLLECTION_OPTIMIZATION_INVALID` | 核对候选标识与版本是否成对、是否多传字段、原文是否完全一致、新值是否有效。Token 轮换后重新拉取 |
| `COLLECTION_SOURCE_CHANGED` / `COLLECTION_SOURCE_MISSING` | 原配置已修改或消失，先核对当前配置。确认仅需补写时，可沿用有效的原候选和配对版本，显式设置 `write_if_source_changed: true` |
| `COLLECTION_SCHEDULE_CHANGED` | 相关任务同时发生变更，重新拉取并核对任务后再提交 |
| `COLLECTION_SCHEDULE_EXCLUSIONS_FULL` | 相关任务的排除条目已达上限，请任务维护人处理后再试 |

若提交后超时或连接中断，部分项目可能已经提交。先核对机构语句库、官方域名和任务配置，再决定是否重试。不要直接重放整个批次，也不要自动开启补写。
