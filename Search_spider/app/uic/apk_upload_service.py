from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
import time
from pathlib import Path
from typing import Any, AsyncIterable, Callable

from app.performance_logging import performance_event

from .apk_parser import parse_apk_file
from .service import UICError


MAX_APK_BYTES = 300 * 1024 * 1024


class APKUploadService:
    def __init__(
        self,
        repository: Any,
        *,
        identity_service: Any,
        module_status_service: Any,
        temp_root: Path,
        parser: Callable[..., dict[str, Any]] = parse_apk_file,
        max_bytes: int = MAX_APK_BYTES,
        timeout_seconds: float = 120.0,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.module_status_service = module_status_service
        self.temp_root = Path(temp_root).resolve()
        self.temp_root.mkdir(parents=True, exist_ok=True)
        self.parser = parser
        self.max_bytes = int(max_bytes)
        self.timeout_seconds = float(timeout_seconds)

    def authorize(self, actor: dict[str, Any], institution_id: str) -> dict[str, Any]:
        self.identity_service.require_permission(actor, "service.counterfeit_app.write")
        institution = self.repository.fetch_one(
            "SELECT institution_id,name,enabled FROM uic_institutions WHERE institution_id=?",
            (str(institution_id or "").strip(),),
        )
        if institution is None:
            raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="机构不存在")
        if not bool(institution.get("enabled")):
            raise UICError(status=409, code="INSTITUTION_DISABLED", message="机构已停用")
        module = self.repository.fetch_one(
            "SELECT enabled FROM uic_service_modules WHERE module_code='counterfeit_app'"
        )
        if module is None or not bool(module.get("enabled")):
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="服务模块已停用")
        self.module_status_service.require_enabled(institution["institution_id"], "counterfeit_app")
        return institution

    async def preview(
        self,
        actor: dict[str, Any],
        institution_id: str,
        filename: str,
        chunks: AsyncIterable[bytes],
    ) -> dict[str, Any]:
        self.authorize(actor, institution_id)
        clean_filename = Path(str(filename or "")).name
        if not clean_filename:
            raise UICError(status=400, code="APK_FILE_REQUIRED", message="请选择 APK 文件")
        if Path(clean_filename).suffix.lower() != ".apk":
            raise UICError(status=400, code="APK_EXTENSION_INVALID", message="仅支持 .apk 文件")

        file_descriptor, temporary_name = tempfile.mkstemp(prefix="uic-apk-preview-", suffix=".apk", dir=str(self.temp_root))
        temporary_path = Path(temporary_name)
        total = 0
        parse_task: asyncio.Task[dict[str, Any]] | None = None
        started = time.perf_counter()
        upload_finished = sync_finished = parse_started = None
        outcome = 'failed'
        reason_code = None
        try:
            with os.fdopen(file_descriptor, "wb") as handle:
                async for chunk in chunks:
                    if not isinstance(chunk, (bytes, bytearray, memoryview)):
                        raise UICError(status=400, code="APK_UPLOAD_INVALID", message="APK 上传内容无效")
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise UICError(status=413, code="APK_TOO_LARGE", message="APK 文件不能超过 300 MB")
                    handle.write(chunk)
                upload_finished = time.perf_counter()
                handle.flush()
                os.fsync(handle.fileno())
                sync_finished = time.perf_counter()
            if total == 0:
                raise UICError(status=400, code="APK_EMPTY", message="APK 文件不能为空")
            try:
                parse_started = time.perf_counter()
                parse_task = asyncio.create_task(
                    asyncio.to_thread(self.parser, temporary_path, filename=clean_filename)
                )
                parsed = await asyncio.wait_for(
                    asyncio.shield(parse_task),
                    timeout=self.timeout_seconds,
                )
                outcome = 'success'
                return parsed
            except asyncio.TimeoutError as exc:
                raise UICError(status=408, code="APK_PARSE_TIMEOUT", message="APK 解析超时") from exc
            except UICError:
                raise
            except Exception as exc:
                raise UICError(status=400, code="APK_PARSE_FAILED", message="APK 内容无法解析") from exc
        except UICError as exc:
            reason_code = exc.code
            raise
        except asyncio.CancelledError:
            outcome = 'cancelled'
            raise
        finally:
            finished = time.perf_counter()
            performance_event(
                'apk_preview', outcome=outcome, reason_code=reason_code, request_bytes=total,
                duration_ms=(finished - started) * 1000,
                upload_ms=((upload_finished or finished) - started) * 1000,
                disk_sync_ms=((sync_finished or finished) - upload_finished) * 1000 if upload_finished else None,
                parse_ms=(finished - parse_started) * 1000 if parse_started else None,
            )
            if parse_task is not None and not parse_task.done():
                parse_task.add_done_callback(lambda task: self._cleanup_after_parse(task, temporary_path))
            else:
                self._unlink_temp(temporary_path)

    @staticmethod
    def _unlink_temp(path: Path) -> None:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)

    @classmethod
    def _cleanup_after_parse(cls, task: asyncio.Task[dict[str, Any]], path: Path) -> None:
        with contextlib.suppress(BaseException):
            task.result()
        cls._unlink_temp(path)
