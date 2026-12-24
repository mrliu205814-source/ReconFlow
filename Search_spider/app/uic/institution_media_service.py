from __future__ import annotations

import errno
import io
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image, UnidentifiedImageError
from core.logging.logger import log_warning

from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError, UICService


MAX_MEDIA_BYTES = 5 * 1024 * 1024
MAX_ACTIVE_MEDIA_PER_KIND = 20
ALLOWED_MEDIA_KINDS = frozenset({"logo", "icon"})
FORMAT_METADATA = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "WEBP": ("image/webp", ".webp"),
}
ICON_FORMAT_METADATA = {**FORMAT_METADATA,"ICO": ("image/x-icon", ".ico")}
IMPORT_MEDIA_MAX_BYTES = 2 * 1024 * 1024
IMPORT_EXTENSIONS = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
MAX_STORAGE_KEY_LENGTH = 240


class InstitutionMediaService:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService,
        storage_root: Path,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.storage_root = Path(storage_root).resolve()
        self.storage_root.mkdir(parents=True, exist_ok=True)

    def upload_media(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        media_kind: str,
        original_name: str,
        content_type: str,
        content: bytes,
        audit_action: str = "institution.media.create",
    ) -> dict[str, Any]:
        del content_type
        self._require_enabled_actor(actor)
        institution = self._require_institution(institution_id)
        kind = self._validate_media_kind(media_kind)
        label = self._kind_label(kind)

        if not content:
            raise UICError(
                status=400,
                code="INVALID_INSTITUTION_MEDIA",
                message=f"{label}内容无效",
            )
        if len(content) > MAX_MEDIA_BYTES:
            raise UICError(
                status=413,
                code="INSTITUTION_MEDIA_TOO_LARGE",
                message=f"{label}不能超过 5 MB",
            )

        active = self.repository.fetch_all(
            "SELECT media_id FROM uic_institution_media "
            f"WHERE institution_id=? AND media_kind=? AND deleted_at IS NULL LIMIT {MAX_ACTIVE_MEDIA_PER_KIND}" + self._row_lock(),
            (institution["institution_id"], kind),
        )
        if len(active) >= MAX_ACTIVE_MEDIA_PER_KIND:
            raise UICError(
                status=409,
                code="INSTITUTION_MEDIA_LIMIT",
                message=f"每个机构最多保存 20 张{label}",
            )

        resolved_content_type, extension = self.inspect_upload(kind, content)
        storage_key = f"{institution['institution_id']}/{uuid.uuid4().hex}{extension}"
        self._write_storage_file(storage_key, content)

        now = utc_now_text()
        try:
            with self.repository.transaction():
                media_id = self.repository.execute(
                    "INSERT INTO uic_institution_media("
                    "institution_id,media_kind,original_name,content_type,byte_size,"
                    "storage_key,source,created_by,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        institution["institution_id"],
                        kind,
                        str(original_name or f"{kind}{extension}"),
                        resolved_content_type,
                        len(content),
                        storage_key,
                        "upload",
                        actor["user_id"],
                        now,
                    ),
                )
                self.repository.add_audit(
                    actor_user_id=actor["user_id"],
                    action=audit_action,
                    target_type="institution_media",
                    target_id=str(media_id),
                    detail={
                        "institution_id": institution["institution_id"],
                        "media_kind": kind,
                        "byte_size": len(content),
                    },
                )
                return self.get_media(media_id, include_absolute_path=True)
        except Exception:
            self._unlink_storage_file(storage_key)
            raise

    @staticmethod
    def inspect_upload(kind: str, content: bytes) -> tuple[str, str]:
        try:
            with Image.open(io.BytesIO(content)) as image:
                image.load()
                image_format = str(image.format or "").upper()
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise UICError(
                status=400,
                code="INVALID_INSTITUTION_MEDIA",
                message="仅支持 PNG、JPEG 或 WebP 图片",
            ) from exc
        formats=ICON_FORMAT_METADATA if kind=='icon' else FORMAT_METADATA
        if image_format not in formats:
            raise UICError(
                status=400,
                code="INVALID_INSTITUTION_MEDIA",
                message="Icon 支持 PNG、JPEG、WebP 或原始 ICO 文件" if kind=='icon' else "仅支持 PNG、JPEG 或 WebP 图片",
            )

        return formats[image_format]

    def import_media(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        media_kind: str,
        original_name: str,
        content: bytes,
    ) -> dict[str, Any] | None:
        from .svg_logo_renderer import convert_logo_svg

        self._require_enabled_actor(actor)
        kind = self._validate_media_kind(media_kind)
        suffix = Path(original_name).suffix.lower()
        if suffix not in IMPORT_EXTENSIONS and not (kind == "icon" and suffix == ".ico"):
            raise UICError(status=400, code="INVALID_INSTITUTION_MEDIA", message="图片文件后缀不受支持")
        if len(content) > IMPORT_MEDIA_MAX_BYTES:
            raise UICError(status=413, code="INSTITUTION_MEDIA_TOO_LARGE", message="单张数据包图片不能超过 2 MiB")
        if suffix == ".svg":
            original_name, content = convert_logo_svg(original_name, content)
        with self.repository.transaction(immediate=True):
            self._lock_media_target(institution_id)
            if self.has_identical_media(institution_id, kind, content):
                return None
            return self.upload_media(actor=actor, institution_id=institution_id, media_kind=kind,
                                     original_name=original_name, content_type="", content=content,
                                     audit_action="institution.media.import")

    def _row_lock(self):
        return " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""

    def _lock_media_target(self, institution_id):
        if self._row_lock():
            self.repository.fetch_one("SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE",
                                      (institution_id,))

    def upload_files(self, actor, institution_id, images):
        self._require_enabled_actor(actor)
        uploaded = []
        created = []
        try:
            with self.repository.transaction(immediate=True):
                self._lock_media_target(institution_id)
                for kind, (name, content) in images:
                    existing_id = self._identical_media_id(institution_id, kind, content)
                    if existing_id is not None:
                        uploaded.append(self.get_media(existing_id, include_absolute_path=True))
                        continue
                    item = self.upload_media(actor=actor, institution_id=institution_id, media_kind=kind,
                                             original_name=name, content_type="", content=content)
                    created.append(item)
                    uploaded.append(item)
        except Exception:
            for item in created:
                self._unlink_storage_file(Path(item["absolute_path"]).relative_to(self.storage_root).as_posix())
            raise
        return uploaded

    def list_media(self, institution_id: str, media_kind: str) -> list[dict[str, Any]]:
        institution = self._require_institution(institution_id)
        kind = self._validate_media_kind(media_kind)
        rows = self.repository.fetch_all(
            "SELECT * FROM uic_institution_media WHERE institution_id=? "
            "AND media_kind=? AND deleted_at IS NULL ORDER BY media_id",
            (institution["institution_id"], kind),
        )
        return [self._present(row) for row in rows]

    def has_identical_media(self, institution_id: str, media_kind: str, content: bytes) -> bool:
        return self._identical_media_id(institution_id, media_kind, content) is not None

    def _identical_media_id(self, institution_id: str, media_kind: str, content: bytes) -> int | None:
        rows = self.repository.fetch_all(
            "SELECT media_id,storage_key FROM uic_institution_media WHERE institution_id=? "
            "AND media_kind=? AND (byte_size=? OR byte_size IS NULL) AND deleted_at IS NULL ORDER BY media_id" + self._row_lock(),
            (institution_id, media_kind, len(content)),
        )
        for row in rows:
            try:
                if self._resolve_storage_key(row["storage_key"]).read_bytes() == content:
                    return int(row["media_id"])
            except FileNotFoundError:
                continue
        return None

    def list_grouped(self, institution_id: str) -> dict[str, list[dict[str, Any]]]:
        institution = self._require_institution(institution_id)
        rows = self.repository.fetch_all(
            "SELECT * FROM uic_institution_media WHERE institution_id=? "
            "AND deleted_at IS NULL ORDER BY media_id",
            (institution['institution_id'],),
        )
        grouped = {"logo": [], "icon": []}
        for row in rows:
            if row['media_kind'] in grouped:
                grouped[row['media_kind']].append(self._present(row))
        return grouped

    def get_media(
        self,
        media_id: int,
        *,
        include_absolute_path: bool = False,
    ) -> dict[str, Any]:
        row = self.repository.fetch_one(
            "SELECT * FROM uic_institution_media "
            "WHERE media_id=? AND deleted_at IS NULL",
            (int(media_id),),
        )
        if row is None:
            raise UICError(
                status=404,
                code="INSTITUTION_MEDIA_NOT_FOUND",
                message="机构图片不存在",
            )
        result = self._present(row)
        if include_absolute_path:
            result["absolute_path"] = str(self._resolve_storage_key(str(row["storage_key"])))
        return result

    def file_path(self, media_id: int) -> tuple[Path, str]:
        media = self.get_media(media_id, include_absolute_path=True)
        path = Path(media["absolute_path"]).resolve()
        if not path.is_file():
            raise UICError(
                status=404,
                code="INSTITUTION_MEDIA_FILE_NOT_FOUND",
                message="机构图片文件不存在",
            )
        return path, str(media["content_type"])

    def delete_media(self, *, actor: dict[str, Any], media_id: int) -> dict[str, Any]:
        self._require_enabled_actor(actor)
        with self.repository.transaction(immediate=True):
            from .configuration_mutation_service import live_actor
            actor = live_actor(self.repository, actor, locked=True)
            lock = ' FOR UPDATE' if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb' else ''
            current = self.repository.fetch_one(
                'SELECT * FROM uic_institution_media WHERE media_id=?' + lock, (int(media_id),))
            if current is None:
                raise UICError(status=404, code='INSTITUTION_MEDIA_NOT_FOUND', message='机构图片不存在')
            if current['deleted_at'] is not None:
                return {'deleted':True, 'already_processed':True}
            self.repository.execute(
                'UPDATE uic_institution_media SET deleted_at=?,deleted_by=? WHERE media_id=?',
                (utc_now_text(), actor['user_id'], int(media_id)))
            self.repository.add_audit(
                actor_user_id=actor['user_id'], action='institution.media.delete',
                target_type='institution_media', target_id=str(media_id),
                detail={'institution_id':current['institution_id'], 'media_kind':current['media_kind']})
            # Rollback must retain the live file. A committed tombstone prevents
            # retries from repeating the unlink; crash leftovers require manual cleanup.
            self.repository.after_commit(lambda: self._unlink_storage_file(str(current['storage_key'])))
        return {'deleted':True, 'already_processed':False}

    def _resolve_storage_key(self, storage_key: str) -> Path:
        clean = str(storage_key or "").strip()
        invalid = (
            not clean
            or len(clean) > MAX_STORAGE_KEY_LENGTH
            or clean.casefold().startswith("data:")
            or "\x00" in clean
            or "\\" in clean
            or ":" in clean
        )
        relative = PurePosixPath(clean)
        if invalid or relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
            raise UICError(status=400, code="INVALID_INSTITUTION_MEDIA_STORAGE_KEY", message="图片存储路径无效")
        target = (self.storage_root / Path(*relative.parts)).resolve()
        try:
            target.relative_to(self.storage_root)
        except ValueError as exc:
            raise UICError(
                status=400,
                code="INVALID_INSTITUTION_MEDIA_STORAGE_KEY",
                message="图片存储路径无效",
            ) from exc
        return target

    def _write_storage_file(self, storage_key: str, content: bytes) -> None:
        target = self._resolve_storage_key(storage_key)
        write_started = False
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            write_started = True
            target.write_bytes(content)
        except OSError as exc:
            if write_started:
                self._unlink_storage_file(storage_key)
            self._log_storage_warning(
                "uic_institution_media_write_failed | "
                f"storage_key={storage_key!r} | error={type(exc).__name__} | errno={exc.errno}"
            )
            if isinstance(exc, PermissionError) or exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                error = UICError(status=503, code="INSTITUTION_MEDIA_STORAGE_PERMISSION_DENIED",
                                 message="图片存储目录不可写，请联系管理员修复上传权限后重试")
            elif exc.errno in (errno.ENOSPC, errno.EDQUOT):
                error = UICError(status=507, code="INSTITUTION_MEDIA_STORAGE_FULL",
                                 message="图片存储空间不足，请联系管理员处理后重试")
            else:
                error = UICError(status=503, code="INSTITUTION_MEDIA_STORAGE_UNAVAILABLE",
                                 message="图片暂时无法保存，请稍后重试；若持续失败，请联系管理员")
            raise error from exc

    def _unlink_storage_file(self, storage_key: str) -> None:
        try:
            self._resolve_storage_key(storage_key).unlink(missing_ok=True)
        except Exception as exc:
            self._log_storage_warning(
                "uic_institution_media_orphan_cleanup_pending | "
                f"storage_key={storage_key!r} | error={type(exc).__name__}"
            )

    @staticmethod
    def _log_storage_warning(message: str) -> None:
        try:
            log_warning(message)
        except Exception:
            # A full or unwritable log disk must not hide the original storage error.
            pass

    def upload_icon(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        original_name: str,
        content_type: str,
        content: bytes,
    ) -> dict[str, Any]:
        return self.upload_media(
            actor=actor,
            institution_id=institution_id,
            media_kind="icon",
            original_name=original_name,
            content_type=content_type,
            content=content,
        )

    def list_icons(self, institution_id: str) -> list[dict[str, Any]]:
        return self.list_media(institution_id, "icon")

    def get_icon(
        self,
        media_id: int,
        *,
        include_absolute_path: bool = False,
    ) -> dict[str, Any]:
        return self.get_media(
            media_id,
            include_absolute_path=include_absolute_path,
        )

    def delete_icon(self, *, actor: dict[str, Any], media_id: int) -> dict[str, Any]:
        return self.delete_media(actor=actor, media_id=media_id)

    def _require_institution(self, institution_id: str) -> dict[str, Any]:
        row = self.repository.fetch_one(
            "SELECT institution_id,name FROM uic_institutions "
            "WHERE institution_id=?",
            (str(institution_id or "").strip(),),
        )
        if row is None:
            raise UICError(
                status=404,
                code="INSTITUTION_NOT_FOUND",
                message="机构不存在",
            )
        return row

    @staticmethod
    def _validate_media_kind(media_kind: str) -> str:
        kind = str(media_kind or "").strip().lower()
        if kind not in ALLOWED_MEDIA_KINDS:
            raise UICError(
                status=400,
                code="INVALID_INSTITUTION_MEDIA_KIND",
                message="图片类别只支持 logo 或 icon",
            )
        return kind

    @staticmethod
    def _kind_label(media_kind: str) -> str:
        return "Logo 图片" if media_kind == "logo" else "Icon 图片"

    @staticmethod
    def _require_enabled_actor(actor: dict[str, Any]) -> None:
        if not bool(actor.get("enabled")):
            raise UICError(
                status=403,
                code="PERMISSION_DENIED",
                message="当前账号已停用",
            )

    @staticmethod
    def _present(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "media_id": int(row["media_id"]),
            "institution_id": row["institution_id"],
            "media_kind": row["media_kind"],
            "original_name": row["original_name"],
            "content_type": row.get("content_type"),
            "byte_size": int(row.get("byte_size") or 0),
            "source": row["source"],
            "url": f"/uic/media/{int(row['media_id'])}",
            "created_at": row["created_at"],
        }
