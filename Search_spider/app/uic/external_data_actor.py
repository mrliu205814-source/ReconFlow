"""Request scope for writes already authorized by a category-specific Bearer token."""
from contextlib import contextmanager
from contextvars import ContextVar


# Shared services can issue nested audit writes with only a nullable user ID.
# This context carries display information only, never authorization.
external_audit_name = ContextVar("external_audit_name", default=None)


class ExternalDataActor(dict):
    _names = {"keywords": "外部关键词 API", "owned_assets": "外部自有资产 API", "graylist": "外部灰名单 API",
              "collection_optimization": "外部采集数量优化 API"}

    def __init__(self, category: str, module_code: str):
        # Common writers accept a nullable user ID for foreign keys and audits.
        super().__init__(user_id=None)
        self.category = category
        self.module_code = module_code
        self.name = self._names[category]

    @contextmanager
    def auditing(self):
        token = external_audit_name.set(self.name)
        try:
            yield self
        finally:
            external_audit_name.reset(token)

    def require_scope(self, module_code, *categories):
        if module_code != self.module_code or self.category not in categories:
            from .service import UICError
            raise UICError(status=403, code="PERMISSION_DENIED", message="超出外部接口的写入范围")
