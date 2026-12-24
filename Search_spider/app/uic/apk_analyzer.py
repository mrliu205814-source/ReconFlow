from __future__ import annotations

import hashlib
import shutil
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from androguard.core.apk import APK

from .service import UICError


HASH_CHUNK_SIZE = 8 * 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024 * 1024


class APKAnalyzer:
    """Path-based APK metadata analyzer adapted from the supplied implementation."""

    def __init__(self, apk_path: Path) -> None:
        self.apk_path = Path(apk_path)
        self._apk: APK | None = None
        self._text_manifest: dict[str, str] | None = None
        self._certificates: list[Any] | None = None
        self._file_md5: str | None = None
        self._file_sha256: str | None = None
        if not self.apk_path.is_file():
            raise UICError(status=400, code="APK_FILE_NOT_FOUND", message="APK 文件不存在")
        file_size = self.apk_path.stat().st_size
        if file_size <= 0:
            raise UICError(status=400, code="APK_EMPTY", message="APK 文件不能为空")
        self._check_disk_space(file_size)
        manifest = self._read_manifest()
        if manifest.lstrip().startswith((b"<", b"<?xml")):
            self._text_manifest = self._parse_text_manifest(manifest)
        else:
            try:
                self._apk = APK(str(self.apk_path))
            except Exception as exc:
                raise UICError(status=400, code="APK_PARSE_FAILED", message="APK 内容无法解析") from exc

    def _check_disk_space(self, file_size: int) -> None:
        required = file_size * 2
        try:
            file_free = shutil.disk_usage(self.apk_path.parent).free
            temp_free = shutil.disk_usage(tempfile.gettempdir()).free
        except OSError:
            return
        if file_free < required or temp_free < required:
            raise UICError(status=507, code="APK_DISK_SPACE_INSUFFICIENT", message="磁盘可用空间不足，无法解析 APK")

    def _read_manifest(self) -> bytes:
        try:
            with zipfile.ZipFile(self.apk_path) as archive:
                try:
                    info = archive.getinfo("AndroidManifest.xml")
                except KeyError as exc:
                    raise UICError(status=400, code="APK_MANIFEST_MISSING", message="APK 缺少 AndroidManifest.xml") from exc
                if info.file_size > MAX_MANIFEST_BYTES:
                    raise UICError(status=400, code="APK_MANIFEST_INVALID", message="AndroidManifest.xml 过大")
                return archive.read(info)
        except UICError:
            raise
        except zipfile.BadZipFile as exc:
            raise UICError(status=400, code="APK_INVALID", message="APK 文件损坏或格式无效") from exc
        except OSError as exc:
            raise UICError(status=400, code="APK_INVALID", message="APK 文件无法读取") from exc

    @staticmethod
    def _parse_text_manifest(manifest: bytes) -> dict[str, str]:
        try:
            root = ET.fromstring(manifest.decode("utf-8"))
        except (UnicodeDecodeError, ET.ParseError) as exc:
            raise UICError(status=400, code="APK_MANIFEST_INVALID", message="AndroidManifest.xml 内容无效") from exc
        android_ns = "{http://schemas.android.com/apk/res/android}"
        application = root.find("application")
        return {
            "software_name": "" if application is None else str(application.attrib.get(f"{android_ns}label") or "").strip(),
            "package_name": str(root.attrib.get("package") or "").strip(),
            "version": str(root.attrib.get(f"{android_ns}versionName") or root.attrib.get(f"{android_ns}versionCode") or "").strip(),
        }

    def get_app_name(self) -> str:
        if self._text_manifest is not None:
            return self._text_manifest["software_name"]
        try:
            return str(self._apk.get_app_name() or "").strip() if self._apk is not None else ""
        except Exception:
            return ""

    def get_package(self) -> str:
        if self._text_manifest is not None:
            return self._text_manifest["package_name"]
        try:
            return str(self._apk.get_package() or "").strip() if self._apk is not None else ""
        except Exception:
            return ""

    def get_version_name(self) -> str:
        if self._text_manifest is not None:
            return self._text_manifest["version"]
        if self._apk is None:
            return ""
        try:
            return str(self._apk.get_androidversion_name() or "").strip()
        except Exception:
            try:
                return str(self._apk.get_androidversion_code() or "").strip()
            except Exception:
                return ""

    def _load_certificates(self) -> list[Any]:
        if self._certificates is not None:
            return self._certificates
        certificates: list[Any] = []
        if self._apk is not None:
            try:
                certificates = list(self._apk.get_certificates() or [])
            except Exception:
                certificates = []
        if not certificates:
            certificates = self._load_v1_certificates()
        self._certificates = certificates
        return certificates

    def _load_v1_certificates(self) -> list[Any]:
        try:
            from asn1crypto import cms
            with zipfile.ZipFile(self.apk_path) as archive:
                entries = sorted(
                    name for name in archive.namelist()
                    if name.upper().startswith("META-INF/") and name.upper().endswith((".RSA", ".DSA", ".EC"))
                )
                for entry in entries:
                    try:
                        signed_data = cms.ContentInfo.load(archive.read(entry))["content"]
                        return [certificate.chosen for certificate in signed_data["certificates"]]
                    except Exception:
                        continue
        except Exception:
            return []
        return []

    def _certificate_der(self) -> bytes | None:
        certificates = self._load_certificates()
        if not certificates:
            return None
        try:
            return bytes(certificates[0].dump())
        except Exception:
            return None

    def get_certificate_md5(self) -> str:
        certificate = self._certificate_der()
        return hashlib.md5(certificate).hexdigest().upper() if certificate else ""

    def get_certificate_sha256(self) -> str:
        certificate = self._certificate_der()
        return hashlib.sha256(certificate).hexdigest().upper() if certificate else ""

    def _calculate_file_hashes(self) -> None:
        if self._file_md5 is not None and self._file_sha256 is not None:
            return
        md5_hash = hashlib.md5()
        sha256_hash = hashlib.sha256()
        try:
            with self.apk_path.open("rb") as handle:
                while chunk := handle.read(HASH_CHUNK_SIZE):
                    md5_hash.update(chunk)
                    sha256_hash.update(chunk)
        except OSError as exc:
            raise UICError(status=400, code="APK_HASH_FAILED", message="APK 文件哈希计算失败") from exc
        self._file_md5 = md5_hash.hexdigest().upper()
        self._file_sha256 = sha256_hash.hexdigest().upper()

    def get_file_md5(self) -> str:
        self._calculate_file_hashes()
        return self._file_md5 or ""

    def get_file_sha256(self) -> str:
        self._calculate_file_hashes()
        return self._file_sha256 or ""
