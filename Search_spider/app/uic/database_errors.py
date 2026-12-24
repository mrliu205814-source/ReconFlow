from __future__ import annotations

from .service import UICError


class UICDatabaseUnavailable(UICError):
    def __init__(self, message: str = "ReconFlow 数据库暂时不可用") -> None:
        super().__init__(status=503, code="UIC_DATABASE_UNAVAILABLE", message=message)


class UICDatabaseMisconfigured(UICError):
    def __init__(self, message: str = "ReconFlow 数据库配置错误") -> None:
        super().__init__(status=500, code="UIC_DATABASE_MISCONFIGURED", message=message)


class UICSchemaMissing(UICError):
    def __init__(self, message: str = "ReconFlow 数据库结构不完整") -> None:
        super().__init__(status=500, code="UIC_SCHEMA_MISSING", message=message)
