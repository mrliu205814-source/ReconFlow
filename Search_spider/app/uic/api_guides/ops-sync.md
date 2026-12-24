## 接口说明

供 OPS 向 ReconFlow 推送机构数据。此入口不要求专用 Token。请求可能创建机构、更新配置或生成审核项，请仅由指定对接系统在核实变更范围后提交。

```http
POST https://reconflow.example.invalid/api/uic/external/ops-sync/institutions
Content-Type: application/json
```

## 机构字段

请求体是 JSON 对象，`institutions` 必须是非空数组。每个元素表示一个机构事件。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `ops_tenant_id` | 字符串 | 必填，OPS 机构标识，不得为空 |
| `institution_name` | 字符串 | 必填，机构全称，不得为空 |
| `customer_scope` | 字符串 | 可选，国内客户或国际客户 |
| `enabled` | 布尔值 | 独立状态事件。true 启用，false 停用，不与业务变更混用 |
| `update` | 对象 | 新增或更新的业务内容 |
| `delete` | 对象 | 删除或停用的业务内容 |

## 业务变更

按需在 `update` 或 `delete` 中提供下列字段。不要把业务字段直接放到机构根节点。

- `ops` 为对象。授权状态 `authorization_status`、服务起止日期 `service_start_date` 和 `service_end_date` 为字符串。总配额 `quota_total`、已用配额 `quota_used` 为非负整数，删除配额时两者同时给出。
- `modules` 为对象数组，每项包含非空字符串 `module_name` 和布尔值 `monitoring_enabled`。
- `customer_assets` 为按资产类别组织的对象。类别为 `websites`、`apps`、`public_accounts_and_mini_programs`、`social_media_accounts`、`code_repositories` 或 `phone_numbers`。各类别取对象数组，资产字段值为字符串，字段名非空且不超过 64 个字符。
- `keywords` 为对象数组。每项填写 `keyword` 和 `keyword_type`，类型为关注词或排除词。可选的 `related_monitor_object_types` 为字符串数组，填写对应的监测对象类型。

## 请求示例

替换下列占位符，保存为 UTF-8 文件 `ops-sync.json`。示例提交关注词变更。

```json
{
  "institutions": [
    {
      "ops_tenant_id": "<OPS ID>",
      "institution_name": "<机构全称>",
      "update": {
        "keywords": [{"keyword": "<关键词>", "keyword_type": "关注词"}]
      }
    }
  ]
}
```

```bash
curl --fail-with-body -X POST 'https://reconflow.example.invalid/api/uic/external/ops-sync/institutions' \
  -H 'Content-Type: application/json' --data-binary '@ops-sync.json'
```

## 回执与审核

成功后检查 `data.sync` 中的批次标识 `sync_id`、接收数 `received_count`、新建数 `created_count`、待审核数 `pending_count` 和逐项结果 `reviews`。按各项的 `review_status` 和 `outcome` 确认处理结果。存在待审核项时，等待审核完成。发生超时时先核对处理记录，避免重复提交。

## 常见错误

以下请求校验失败通常返回 HTTP 400。

| 错误码 | 处理 |
| --- | --- |
| `OPS_SYNC_EMPTY` | 检查 institutions 数组 |
| `OPS_SYNC_TENANT_ID_REQUIRED` / `OPS_SYNC_INSTITUTION_NAME_REQUIRED` | 补全 OPS ID 和机构全称 |
| `INVALID_CUSTOMER_SCOPE` | 使用约定范围 |
| `OPS_SYNC_STATUS_MIXED_EVENT` / `OPS_SYNC_ENABLED_INVALID` | 拆分状态事件，使用 JSON 布尔值 |
| `OPS_SYNC_LEGACY_ROOT_FIELDS` / `OPS_SYNC_INVALID_PAYLOAD` | 按错误详情检查业务字段层级、类型和模块映射 |
