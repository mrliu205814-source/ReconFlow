## 接入与鉴权

示例地址为 `https://reconflow.example.invalid`。此为占位地址，请勿使用真实凭据。

每次请求在请求头中提供机构公共信息专用 Token，无需 ReconFlow 页面登录。示例中的尖括号表示占位符，调用前替换为实际值并保留字段规定的数据类型。请勿将凭据写入日志或提交到代码仓库。

```http
Authorization: Bearer <授权 Token>
```

公共信息和单张图片接口共用同一类凭据。资料变更须送审，审核通过后生效。

## 单张图片接口

| 用途 | 方法与完整路径 | 成功响应 |
| --- | --- | --- |
| 查询清单 | `GET /api/uic/external/institutions/public-profile/export` | 200，传 `format=json` |
| 下载图片和资料 | `GET /api/uic/external/institutions/public-profile/export` | 200，省略 `format`，返回 ZIP |
| 新增 | `POST /api/uic/external/institutions/media` | 202 |
| 替换 | `PATCH /api/uic/external/institutions/media` | 202 |
| 删除 | `DELETE /api/uic/external/institutions/media` | 202 |

### 机构匹配和查询

| 字段 | 必填 | 类型和填写方式 |
| --- | --- | --- |
| `institution_name` | 是 | 字符串，ReconFlow 机构全称，去首尾空白后精确匹配。不能用简称 |
| `opsid` 或 `ops_tenant_id` | 否 | OPS ID，字符串或整数，建议字符串。JSON 清单和单图写入任选一个键。ZIP 只允许 `ops_tenant_id` |
| `institution_id` | 否 | ReconFlow 内部 ID 字符串，如 `<机构 ID>`。仅 JSON 清单、单图写入可用，不能代替全称 |
| `format` | 仅清单必填 | 查询参数固定 `json`。下载 ZIP 省略此键。写请求不传 |

选填项没有值时直接省略。查询可列出所有同名机构。单张图片写入必须唯一命中，提供的所有标识必须一致。匹配多家时返回 409，补充已核实的 OPS ID 或 机构 ID 后再提交。不可默认取第一条。替换与删除还会校验图片归属、类别和版本。

```bash
curl --get "https://reconflow.example.invalid/api/uic/external/institutions/public-profile/export" \
  -H "Authorization: Bearer $UIC_PUBLIC_PROFILE_TOKEN" \
  --data-urlencode "institution_name=<机构名称>" --data "format=json"
```

返回 `data.institutions[]`（即使机构暂无图片也会列出）和 `data.items[]`。每张图包含 `institution_name`、`institution_id`、`opsid`、`media_kind`、`media_id`、`revision`、`original_name`、`content_type`、`byte_size`、`created_at` 和 `zip_path`。ZIP 序号可能变化，禁止用序号、文件名或数组位置定位删除。

### 单图写入字段

每次只提交一张。下表字段放在 JSON 顶层。机构选填 ID 规则同上。

| 字段 | POST 新增 | PATCH 替换 | DELETE 删除 | 填写方式 |
| --- | --- | --- | --- | --- |
| `institution_name` | 必填 | 必填 | 必填 | ReconFlow 机构全称 |
| `opsid` 或 `ops_tenant_id` | 选填 | 选填 | 选填 | OPS ID，二选一 |
| `institution_id` | 选填 | 选填 | 选填 | 机构 ID |
| `media_kind` | 必填 | 必填 | 必填 | 小写 `logo` 或 `icon`，替换时保持原类别 |
| `media_id` | 不传 | 必填 | 必填 | 清单中的正整数，不加引号 |
| `revision` | 不传 | 必填 | 必填 | 清单中的版本字符串，原样回传 |
| `original_name` | 必填 | 必填 | 不传 | 新文件名，最多 191 个字符，不含路径 |
| `content_base64` | 必填 | 必填 | 不传 | 新文件原始字节的标准 Base64 字符串，不含 data URL 前缀和换行 |

单张最多 5 MiB，Logo 和 Icon 各最多 20 张。支持 PNG、JPEG、WebP，Icon 可用 ICO，Logo 可按整包规则转换 SVG。相同机构同类图片会检查重复。

### 新增示例

```json
{"institution_name":"<机构名称>","media_kind":"logo","original_name":"<图片文件名>","content_base64":"<图片 Base64>"}
```

### 替换示例

示例中的图片 ID 为占位符。实际提交时请替换为查询返回的整数并去掉引号。

```json
{
  "institution_name": "<机构名称>",
  "media_kind": "logo",
  "media_id": "<图片 ID>",
  "revision": "<记录版本>",
  "original_name": "<图片文件名>",
  "content_base64": "<图片 Base64>"
}
```

### 删除示例

```json
{"institution_name":"<机构名称>","opsid":"<OPS ID>","media_kind":"icon","media_id":"<图片 ID>","revision":"<记录版本>"}
```

将上面的机构名称和标识换成目标环境的数据。下面用 Python 生成新增请求，替换和删除时分别使用 `requests.patch` 和 `requests.delete`，同样传 `json=`。

```python
import os, base64, requests
from pathlib import Path
image = Path("logo.png")
response = requests.post(
    "https://reconflow.example.invalid" + "/api/uic/external/institutions/media",
    headers={"Authorization": "Bearer " + os.environ["UIC_PUBLIC_PROFILE_TOKEN"]},
    json={"institution_name": "<机构名称>", "media_kind": "logo", "original_name": image.name,
          "content_base64": base64.b64encode(image.read_bytes()).decode("ascii")},
    timeout=30)
response.raise_for_status()
batch = response.json()["data"]
print(batch["batch_id"], batch["status"])
```

### 响应、送审和冲突

HTTP 202 且 `data.status=pending` 表示已送审，记录 `data.batch_id`。相同申请仍待审时复用该批次。审核页标明「新增图片」「替换图片」「删除图片」，替换分别显示原图和新图，删除显示待删除。驳回、撤回不改正式图片。审核通过后替换保留原图片 ID，版本会变，再次操作先查询。待审期间名称、OPS ID 或目标原图若发生变化，审核时可能返回冲突。

| HTTP | 处理方式 |
| --- | --- |
| 400 | 核对必填字段、未知字段、文件名、Base64、图片类型和 ID 类型 |
| 401 / 503 | 核对公共信息 Token 和环境配置，禁止改用关键词 Token |
| 404 | 全称未命中，核对机构名称 |
| 409 | 同名未消歧、ID 冲突、图片归属或版本不符、重复或超限。查看 `error_code` 和 `message`，重新查询核实 |
| 413 | 文件或请求体超限 |

### 与整包导入的区别

`POST /api/uic/institutions/profile/import-by-name` 允许一次提交域名、电话等资料和新增图片，按全称给每一家同名机构分别送审。整包不支持替换、删除指令。新增域名并删除旧图时，整包接口送审域名，再单独调用 `DELETE /media` 送审删图，两批可分别通过或驳回。整包字段和示例见 [机构公共信息导入导出](ReconFlow机构公共信息导入导出API调用文档.md)。
