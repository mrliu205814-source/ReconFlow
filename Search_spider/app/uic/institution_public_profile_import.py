"""Read a collector export and append its public profile to one institution."""

import io
import json
import os
import re
import zipfile
from pathlib import Path, PurePosixPath

from .institution_core_keyword_service import InstitutionCoreKeywordService
from .institution_media_service import MAX_ACTIVE_MEDIA_PER_KIND, MAX_MEDIA_BYTES
from .security import match_persistent_bearer_token
from .service import UICError


MAX_PACKAGE_BYTES = 12 * 1024 * 1024
MAX_EXTERNAL_PACKAGE_BYTES = 24 * 1024 * 1024
MAX_JSON_BYTES = 1024 * 1024
LIST_FIELDS = {"aliases", "official_domains", "official_emails", "phones"}
COLLECTION_FIELDS = {
    "chinese_full_name": ("机构全称",),
    "chinese_short_name": ("简称",),
    "traditional_full_name": ("繁体全称",),
    "traditional_short_name": ("繁体简称",),
    "english_full_name": ("英文全称",),
    "english_short_name": ("英文简称",),
    "aliases": ("俗称", "曾用名"),
    "official_domains": ("域名",),
    "official_emails": ("邮箱",),
    "phones": ("电话",),
    "unified_social_credit_code": ("统一社会信用代码",),
    "address": ("地址",),
    "summary": ("机构简介",),
}
IMAGE_SUFFIXES = {
    "logo": {".png", ".jpg", ".jpeg", ".webp", ".svg"},
    "icon": {".png", ".jpg", ".jpeg", ".webp", ".ico"},
}


def _invalid(message):
    return UICError(status=400, code="PUBLIC_PROFILE_IMPORT_INVALID", message=message)


def _values(value):
    items = value if isinstance(value, list) else [value]
    return [line.strip() for item in items if isinstance(item, str)
            for line in item.splitlines() if line.strip()]


def profile_fields_to_append(current, fields):
    from .survey_generation_sources import normalize_official_domain

    merged = {}
    for field, incoming in fields.items():
        existing = _values(current.get(field))
        values = list(dict.fromkeys(existing))
        if field == "official_domains":
            seen = {normalize_official_domain(value) or value for value in values}
            for value in incoming:
                key = normalize_official_domain(value) or value
                if key not in seen:
                    values.append(value)
                    seen.add(key)
        else:
            values = list(dict.fromkeys([*values, *incoming]))
        if values != existing:
            merged[field] = values if field in LIST_FIELDS else "\n".join(values)
    return merged


def _read_member(archive, member, limit):
    if member.file_size > limit:
        raise _invalid(f"{PurePosixPath(member.filename).name} 超过大小限制")
    with archive.open(member) as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise _invalid(f"{PurePosixPath(member.filename).name} 超过大小限制")
    return content


def read_collection_profile(filename, body, *, max_package_bytes=MAX_PACKAGE_BYTES):
    images = []
    if filename.lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(body)) as archive:
                members = archive.infolist()
                if len(members) > 200:
                    raise _invalid("压缩包内文件数量过多")
                documents = [member for member in members
                             if PurePosixPath(member.filename).name == "采集信息.json"]
                if len(documents) != 1:
                    raise _invalid("压缩包须包含一份采集信息.json")
                document = documents[0]
                folder = PurePosixPath(document.filename).parent
                seen = set()
                body = _read_member(archive, document, MAX_JSON_BYTES)
                counts = dict.fromkeys(IMAGE_SUFFIXES, 0)
                total = len(body)
                for member in members:
                    path = PurePosixPath(member.filename)
                    if path.parent != folder or member.is_dir():
                        continue
                    match = re.fullmatch(r"(logo|icon)_官网(?:_[0-9]+)?(\.[a-z]+)", path.name.lower())
                    if not match:
                        continue
                    kind, suffix = match.groups()
                    if suffix not in IMAGE_SUFFIXES[kind]:
                        continue
                    if path.name.lower() in seen:
                        raise _invalid(f"压缩包中包含重名图片：{path.name}")
                    seen.add(path.name.lower())
                    counts[kind] += 1
                    if counts[kind] > MAX_ACTIVE_MEDIA_PER_KIND:
                        raise _invalid(f"压缩包中 {kind} 图片数量超过上限")
                    image = _read_member(archive, member, MAX_MEDIA_BYTES)
                    total += len(image)
                    if total > max_package_bytes:
                        raise UICError(status=413, code="INSTITUTION_MEDIA_TOO_LARGE",
                                       message=f"导入文件解压后总计不能超过 {max_package_bytes // (1024 * 1024)} MiB")
                    images.append((kind, (path.name, image)))
        except (OSError, ValueError, NotImplementedError, RuntimeError, zipfile.BadZipFile) as exc:
            raise _invalid("压缩包损坏或无法读取") from exc
    elif not filename.lower().endswith(".json"):
        raise _invalid("请选择采集信息.json 或机构导出 ZIP")
    if len(body) > MAX_JSON_BYTES:
        raise _invalid("采集信息.json 不能超过 1 MiB")
    try:
        document = json.loads(body.decode("utf-8-sig"))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise _invalid("采集信息.json 格式无效") from exc
    info = document.get("orgInfo") if isinstance(document, dict) else None
    if not isinstance(info, dict):
        raise _invalid("采集信息.json 缺少机构信息 orgInfo")
    fields = {}
    for field, names in COLLECTION_FIELDS.items():
        values = [value for name in names for value in _values(info.get(name))]
        if field == "official_domains":
            values = values or _values(document.get("officialDomain"))
        if values:
            fields[field] = values
    return fields, images, document


def import_public_profile(institutions, media, actor, institution_id, fields, images, *, configuration_document=None,
                          expected_name=None, parsed_configuration=None, saved_files=None, configuration_fingerprint=None):
    repository = institutions.repository
    added_images = []
    skipped_images = 0
    configuration = None
    if not fields and not images and configuration_document is None and parsed_configuration is None:
        raise _invalid("没有可导入的公共字段或图片")
    image_items = prepare_collection_images(images.items() if isinstance(images, dict) else images)
    try:
        with repository.transaction(immediate=True):
            lock = " FOR UPDATE" if getattr(repository, "backend_name", "sqlite") == "mariadb" else ""
            if expected_name is not None and lock:
                # Match the configuration writers' account/module/institution
                # lock order before reading any repeatable-read snapshot.
                actor_params = (actor["user_id"],)
                repository.fetch_all("SELECT user_id FROM uic_users WHERE user_id=? FOR UPDATE", actor_params)
                repository.fetch_all(
                    "SELECT module_code FROM uic_user_modules WHERE user_id=? ORDER BY module_code FOR UPDATE",
                    actor_params,
                )
            current_target = repository.fetch_one(
                "SELECT institution_id, name FROM uic_institutions WHERE institution_id=?" + lock,
                (institution_id,),
            )
            if expected_name is not None and (
                not current_target or str(current_target["name"]).strip() != expected_name
            ):
                raise UICError(status=409, code="COLLECTION_INSTITUTION_MISMATCH",
                               message="机构名称已变更，本次未写入该机构")
            if expected_name is not None:
                from .configuration_mutation_service import live_actor

                actor = live_actor(repository, actor)
            institution = institutions.get_institution(actor=actor, institution_id=institution_id)
            if configuration_document is not None or parsed_configuration is not None:
                configuration = InstitutionCoreKeywordService(repository).append_collection_info(
                    actor, institution_id, configuration_document, parsed=parsed_configuration,
                    fingerprint=configuration_fingerprint,
                )
            merged = profile_fields_to_append(institution["profile"] or {}, fields)
            if merged:
                institutions.save_profile(
                    actor=actor, institution_id=institution_id,
                    profile=merged, expected_version=institution["profile_version"], merge=True,
                )
            for kind, (name, content) in image_items:
                if media.has_identical_media(institution_id, kind, content):
                    skipped_images += 1
                    continue
                item = media.upload_media(
                    actor=actor, institution_id=institution_id, media_kind=kind,
                    original_name=name, content_type="", content=content,
                )
                added_images.append(Path(item["absolute_path"]).relative_to(media.storage_root).as_posix())
    except Exception:
        for storage_key in added_images:
            media._unlink_storage_file(storage_key)
        raise
    if saved_files is not None:
        saved_files.extend(added_images)
    return {"profile_fields_updated": len(merged), "images_added": len(added_images),
            "images_skipped": skipped_images,
            **({"configuration": configuration} if configuration is not None else {})}



def authorize_import_token(authorization):
    matches = match_persistent_bearer_token(authorization, os.getenv("UIC_PUBLIC_PROFILE_IMPORT_TOKEN_SHA256", ""))
    if matches is None:
        raise UICError(status=503, code="PUBLIC_PROFILE_IMPORT_UNAVAILABLE", message="机构导入服务未配置")
    if not matches:
        raise UICError(status=401, code="UNAUTHORIZED", message="机构导入 Token 无效")


def prepare_collection_images(images, *, max_package_bytes=MAX_PACKAGE_BYTES):
    from .svg_logo_renderer import convert_logo_svg

    prepared = []
    total = 0
    for kind, image in images:
        name, content = convert_logo_svg(*image) if kind == "logo" else image
        total += len(content)
        if total > max_package_bytes:
            raise UICError(status=413, code="INSTITUTION_MEDIA_TOO_LARGE",
                           message=f"导入图片总计不能超过 {max_package_bytes // (1024 * 1024)} MiB")
        prepared.append((kind, (name, content)))
    return prepared


def import_public_profile_by_name(repository, institutions, media, filename, body, files, *, sync_configuration):
    from .collection_info_parser import collection_org_name, parse_collection_info
    from .profile_sync_download import original_upload
    from .read_work import private_read_service
    from .syntax_rule_service import PLATFORMS, unsupported_platform_message

    fields, images, document = read_collection_profile(filename, body, max_package_bytes=MAX_EXTERNAL_PACKAGE_BYTES)
    name = collection_org_name(document)
    if not isinstance(name, str) or not name.strip():
        raise _invalid("机构名称缺失或无效")
    name = name.strip()
    rows = repository.fetch_all(
        "SELECT institution_id, name FROM uic_institutions WHERE name=? COLLATE NOCASE ORDER BY institution_id",
        (name,),
    )
    targets = [str(row["institution_id"]) for row in rows if str(row["name"]).strip() == name]
    if not targets:
        raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="未找到同名机构")

    # Parse once for shared validation before any targets can commit writes.
    parsed = parse_collection_info(document, allow_empty=True) if sync_configuration else None
    institutions = private_read_service(institutions, repository)
    media = private_read_service(media, repository)
    from .profile_sync_service import ProfileSyncService

    service = ProfileSyncService(repository, institutions, media)
    files = tuple(files)
    prepared_images = service.prepare_images(
        prepare_collection_images([*images, *files], max_package_bytes=MAX_EXTERNAL_PACKAGE_BYTES),
    )
    source = original_upload(filename, body, files)
    results = []
    for institution_id in targets:
        try:
            stats = service.enqueue_external(institution_id, name, fields, prepared_images, parsed, source=source)
        except UICError as error:
            results.append({"institution_id": institution_id, "success": False,
                            "error_code": error.code, "message": error.message})
        else:
            results.append({"institution_id": institution_id, "success": True,
                            **{key: stats[key] for key in ("batch_id", "status", "accepted_query_count",
                                                          "rejected_query_count", "keyword_count", "image_count")}})
    succeeded = sum(item["success"] for item in results)
    response = {"institution_name": name, "matched_count": len(results), "succeeded_count": succeeded,
                "failed_count": len(results) - succeeded, "results": results}
    if parsed:
        unsupported = dict.fromkeys(row["platform_label"] for row in parsed["statements"]
                                    if row["platform"] not in PLATFORMS)
        if unsupported:
            response["warnings"] = [unsupported_platform_message(label) for label in unsupported]
    return response
