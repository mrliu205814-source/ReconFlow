## 接口说明

指定对接系统使用以下只读接口导出机构、服务模块、关键词和测绘语句。此入口不要求专用 Token。仅在获准的对接范围内使用，导出结果可能包含客户数据，请妥善保管。

```http
POST https://reconflow.example.invalid/api/uic/external/institutions/export
Content-Type: application/json
```

## 请求参数

请求体为 JSON 对象。以下筛选均可省略。数组元素必须为字符串，即使 ID 只包含数字也需要加引号。

| 字段 | 类型 | 用途 |
| --- | --- | --- |
| `institution_ids` | 字符串数组 | 按 ReconFlow 机构 ID 匹配 |
| `ops_tenant_ids` | 字符串数组 | 按 OPS ID 匹配 |
| `institution_names` | 字符串数组 | 按机构全称匹配，同名可能命中多家 |
| `module_codes` | 字符串数组 | 按服务模块编码筛选 |
| `module_names` | 字符串数组 | 按模块显示名筛选 |
| `ds_input_type` | 字符串 | `expression`、`official_domain` 或 `all`，分别追加 DS 表达式、官方域名或两者 |

三类机构筛选按并集合并，并包含命中机构的上级路径及全部下级。模块编码和名称的结果也取并集。缺省或全部为空的机构筛选会导出全部机构，未限制模块则返回全部模块。建议先按单个机构和指定模块核对范围。

## 请求示例

将占位符替换后，以 UTF-8 保存为 `export.json`。

```json
{
  "institution_ids": ["<机构 ID>"],
  "module_codes": ["<模块编码>"],
  "ds_input_type": "all"
}
```

```bash
curl --fail-with-body -X POST 'https://reconflow.example.invalid/api/uic/external/institutions/export' \
  -H 'Content-Type: application/json' --data-binary '@export.json'
```

## 返回结果

成功后读取 `data.export`。其中 `schema` 为 `uic.institution_export.v1`，`generated_at` 为生成时间，`institutions` 为机构数组。无匹配时数组为空。

每个机构含 `institution_name`、`institution_id`、`ops_tenant_id` 和 `modules`。各模块返回 `module_name`、`enabled_keywords`、`exclude_keywords` 和 `survey_queries`。仅钓鱼网站模块包含测绘语句，其他模块该数组为空。指定 DS 类型时，附加行还包括来源、类型、标识和版本。

## 常见错误

| HTTP | 错误码 | 处理 |
| --- | --- | --- |
| 400 | `INVALID_JSON` | 检查 JSON 编码和语法 |
| 400 | `EXTERNAL_EXPORT_INVALID_FILTER` | 根据 `detail.field` 核对请求体、数组类型、元素和 DS 类型 |
