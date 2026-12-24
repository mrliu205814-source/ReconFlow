from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from .apk_analyzer import APKAnalyzer
from .service import UICError


def parse_apk_file(path: Path, *, filename: str) -> dict[str, Any]:
    analyzer = APKAnalyzer(Path(path))
    software_name = analyzer.get_app_name()
    certificate_sha256 = analyzer.get_certificate_sha256()
    certificate_md5 = analyzer.get_certificate_md5()
    warnings: list[str] = []
    if not software_name:
        warnings.append("未能从 APK 中直接解析软件名称，请人工确认后补充。")
    if not certificate_sha256:
        warnings.append("未解析到签名证书摘要，可按需手工补充。")
    return {
        "filename": str(filename or "app.apk"),
        "software_name": software_name,
        "package_name": analyzer.get_package(),
        "version": analyzer.get_version_name(),
        "certificate_sha256": certificate_sha256,
        "certificate_md5": certificate_md5,
        "file_sha256": analyzer.get_file_sha256(),
        "file_md5": analyzer.get_file_md5(),
        "warnings": warnings,
    }


def parse_apk(content: bytes, *, filename: str = "app.apk") -> dict[str, Any]:
    """Compatibility wrapper for existing byte-based callers."""
    if not content:
        raise UICError(status=400, code="APK_EMPTY", message="APK 文件不能为空")
    file_descriptor, temporary_name = tempfile.mkstemp(prefix="uic-apk-compat-", suffix=".apk")
    try:
        with os.fdopen(file_descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        return parse_apk_file(Path(temporary_name), filename=filename)
    finally:
        Path(temporary_name).unlink(missing_ok=True)
