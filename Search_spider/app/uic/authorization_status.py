"""Canonical manual OPS authorization values; raw intake remains independent."""
from .service import UICError

AUTHORIZATION_STATUSES = ("Internal", "Paid", "POV", "Test")

def normalize_authorization_status(value, strict=False):
    clean = "" if value is None else str(value).strip()
    if not clean:
        return None
    canonical = {item.casefold(): item for item in AUTHORIZATION_STATUSES}
    canonical["签约"] = "Paid"
    canonical["测试"] = "Test"
    if clean.casefold() in canonical:
        return canonical[clean.casefold()]
    if strict:
        raise UICError(status=400, code="INVALID_AUTHORIZATION_STATUS",
                       message="授权状态只能选择推广、签约、POV、测试或未配置")
    return clean
