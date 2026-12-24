"""Public audit diagnostics. Never copy free text, submitted values or raw responses."""
import re


_PHISHING = "MODULE_DISPATCH_PHISHING_"
_LIMIT_MESSAGES = {
    _PHISHING + "INSTITUTION_COUNT_LIMIT": r"钓鱼审核包含 [0-9]{1,10} 家机构，(?:协议要求|ReconFlow 限制为) 1 至 [0-9]{1,10} 家，未发送",
    _PHISHING + "PAYLOAD_SIZE_LIMIT": r"钓鱼审核 JSON 共 [0-9]{1,12} 字节，协议上限 [0-9]{1,12} 字节，未发送",
}
_REASONS = {
    _PHISHING + "INSTITUTION_COUNT_LIMIT": "钓鱼审核机构数量超出 ReconFlow 限制，未发送",
    _PHISHING + "PAYLOAD_SIZE_LIMIT": "钓鱼审核请求大小超出协议上限，未发送",
    _PHISHING + "PARENT_REQUIRED": "缺少上级机构信息",
    _PHISHING + "OPS_ID_REQUIRED": "机构缺少 OPS ID",
    _PHISHING + "DUPLICATE_OPS_ID": "机构 OPS ID 重复",
    _PHISHING + "HIERARCHY_INVALID": "机构层级关系无效",
    _PHISHING + "INSTITUTION_REQUIRED": "机构基础信息不完整",
    _PHISHING + "PRIORITY_INVALID": "任务优先级无效",
    _PHISHING + "LIST_ENTRIES_INVALID": "机构名单条目无效",
    _PHISHING + "RESOURCE_OR_SNAPSHOT_UNAVAILABLE": "审核资源或请求快照不可用",
    _PHISHING + "RESOURCE_UNAVAILABLE": "审核资源不可用",
    _PHISHING + "IMAGE_SIZE_LIMIT": "审核图片大小超出限制",
    "MODULE_DISPATCH_PRIMARY_INSTITUTION_REQUIRED": "缺少主机构 ID",
    "MODULE_DISPATCH_INSTITUTION_METADATA_REQUIRED": "缺少机构元数据",
    "MODULE_DISPATCH_APPLICATION_SOFTWARE_NAME_REQUIRED": "缺少应用软件名称",
    "APP_AUDIT_LEGACY_SNAPSHOT_REQUIRED": "历史审核缺少完整原请求",
    "APP_AUDIT_SNAPSHOT_IDENTITY_CONFLICT": "审核请求快照的任务身份冲突",
    "APP_AUDIT_SNAPSHOT_UNAVAILABLE": "审核请求快照不可用",
    "TASK_CONFLICT": "审核系统返回任务冲突",
    "IDEMPOTENCY_CONFLICT": "审核系统返回幂等冲突",
    "VALIDATION_ERROR": "审核请求参数校验失败",
    "AUDIT_RESPONSE_IDENTITY_MISMATCH": "审核响应与请求的任务标识不一致",
    "UNAUTHORIZED": "审核接口身份验证失败",
    "FORBIDDEN": "审核接口拒绝访问",
    "NOT_FOUND": "审核接口未找到请求的资源",
    "BAD_REQUEST": "审核请求参数无效",
    "REJECTED": "审核系统拒绝接收",
    "INTERNAL_ERROR": "审核系统内部错误",
}


def audit_diagnostics(result, packet):
    code = result.get("error_code")
    parts = []
    if isinstance(code, str) and code in _REASONS:
        packet["错误码"] = code
        message = result.get("message")
        if (result.get("reason") == "invalid_payload" and code in _LIMIT_MESSAGES
                and isinstance(message, str) and re.fullmatch(_LIMIT_MESSAGES[code], message)):
            parts.append(message)
        else:
            parts.append(_REASONS[code])
    missing = packet.get("缺少字段", [])
    invalid = [key for key in packet.get("失败字段", []) if key not in missing]
    if missing:
        parts.append("缺少字段 " + "、".join(missing))
    if invalid:
        parts.append("校验失败字段 " + "、".join(invalid))
    if parts:
        packet["错误原因"] = "，".join(parts)


# Map only known protocol errors to public messages. The upstream's arbitrary
# text, tokens, inputs and request URLs must never enter the queue or spool.
_REMOTE_REASONS = {
    "TASK_NOT_FOUND": "任务不存在或结果已过期",
    "TASK_EXPIRED": "任务结果已过期",
    "VIEW_NOT_FOUND": "任务视图不存在",
    "TASK_CONFLICT": "任务状态冲突",
    "VALIDATION_ERROR": "请求参数校验失败",
    "UNAUTHORIZED": "接口身份验证失败",
    "FORBIDDEN": "接口拒绝访问",
    "NOT_FOUND": "未找到请求的资源",
    "BAD_REQUEST": "请求参数无效",
    "REJECTED": "接口拒绝请求",
    "IDEMPOTENCY_CONFLICT": "幂等请求冲突",
    "INVALID_RESPONSE": "接口响应格式无效",
    "RESPONSE_TOO_LARGE": "接口响应大小超限",
    "INTEGRATION_TOKEN_INVALID": "接口凭据无效",
    "RATE_LIMITED": "请求频率超限",
    "TOO_MANY_REQUESTS": "请求频率超限",
    "INTERNAL_ERROR": "接口内部错误",
    "REMOTE_REALTIME_UNAVAILABLE": "采集服务连接失败或超时",
    "REMOTE_REALTIME_INVALID_RESPONSE": "接口响应格式无效",
    "REMOTE_REALTIME_IDENTITY_MISMATCH": "响应的任务或视图与请求不一致",
    "AUDIT_RESPONSE_IDENTITY_MISMATCH": "审核响应的任务或视图与请求不一致",
}
_HTTP_REASONS = {400: "请求参数无效", 401: "身份验证失败", 403: "接口拒绝访问",
                 404: "未找到请求的资源", 409: "请求冲突", 410: "资源已失效",
                 422: "请求校验失败", 429: "请求频率超限", 503: "接口暂时不可用",
                 504: "网关响应超时"}


def remote_diagnostics(status, code, reason=None):
    if isinstance(code, str) and code in _REMOTE_REASONS:
        return {"错误码": code, "错误原因": _REMOTE_REASONS[code]}
    fallback = {"timeout": "接口请求超时", "unavailable": "接口不可用",
                "invalid_response": "接口响应格式无效"}.get(reason)
    return {"错误原因": fallback or _HTTP_REASONS.get(status,
            "接口未返回有效的成功结果" if 200 <= status < 300 else "接口请求失败")}
