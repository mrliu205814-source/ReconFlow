from __future__ import annotations

from typing import Final

COUNTERFEIT_REVIEW_FIELD_TYPES: Final = {
    "apk_name": "text",
    "title_filter_keywords": "textarea",
    "match_by_name_only": "boolean",
    "certificate_sha256_alt": "hash",
    "certificate_md5_alt": "hash",
}


SERVICE_FIELD_TYPES: Final = frozenset(
    {
        "text",
        "textarea",
        "number",
        "boolean",
        "url",
        "domain",
        "ip",
        "email",
        "phone",
        "image",
        "hash",
        "system_id",
        "institution_ref",
    }
)

SERVICE_FIELD_OWNERSHIPS: Final = frozenset({"public", "system", "module"})

PUBLIC_INSTITUTION_FIELDS: Final = {
    "institution_id": {"display_name": "机构编号", "data_type": "system_id"},
    "institution_name": {"display_name": "机构名称", "data_type": "institution_ref"},
    "parent_institution": {"display_name": "上级机构", "data_type": "institution_ref"},
    "aliases": {"display_name": "机构别名", "data_type": "text"},
    "official_domains": {"display_name": "官方域名", "data_type": "domain"},
    "official_emails": {"display_name": "官方邮箱", "data_type": "email"},
    "institution_phone": {"display_name": "机构电话", "data_type": "phone"},
    "address": {"display_name": "地址", "data_type": "textarea"},
}

SERVICE_MODULES: Final = (
    {"module_code": "phishing_website", "display_name": "钓鱼网站", "description": "维护钓鱼网站识别所需的机构与备案特征。"},
    {"module_code": "counterfeit_app", "display_name": "仿冒应用", "description": "维护官方应用、包名和证书摘要等识别特征。"},
    {"module_code": "fraud_official_account", "display_name": "欺诈公众号", "description": "维护官方公众号账号名称与账号标识。"},
    {"module_code": "fraud_social_media", "display_name": "欺诈社交媒体", "description": "维护官方社交媒体账号名称与账号标识。"},
    {"module_code": "fraud_phone", "display_name": "欺诈电话传播", "description": "维护机构电话与传播文本特征。"},
    {"module_code": "asset_leak_source_code", "display_name": "数字资产泄露－源代码", "description": "维护源代码泄露检索使用的域名和邮箱。"},
    {"module_code": "asset_leak_cloud_drive", "display_name": "数字资产泄露－网盘", "description": "维护网盘资源泄露检索信息。"},
    {"module_code": "asset_leak_document_library", "display_name": "数字资产泄露－文库", "description": "维护文库资源泄露检索信息。"},
    {"module_code": "dark_web_threat", "display_name": "暗网威胁", "description": "维护暗网威胁检索使用的机构信息与关键字。"},
    {"module_code": "credential_leak", "display_name": "凭证泄露", "description": "维护凭证泄露检索使用的域名和邮箱。"},
    {"module_code": "website_security", "display_name": "网站安全", "description": "维护网站安全识别使用的 URL、域名与 IP。"},
)

SERVICE_PERMISSION_MAP: Final = {
    module["module_code"]: f"service.{module['module_code']}.write"
    for module in SERVICE_MODULES
}


GRAY_LIST_EXCLUDED_MODULES: Final = frozenset({"dark_web_threat", "credential_leak", "website_security"})
GRAY_LIST_FIELDS: Final = (
    {"field_code": "domain", "field_name": "域名", "data_type": "domain", "required": True},
    {"field_code": "updated_at", "field_name": "更新时间", "data_type": "datetime", "required": False, "read_only": True},
    {"field_code": "note", "field_name": "备注", "data_type": "text", "required": False},
)


def gray_list_fields(module_code: str) -> list[dict]:
    if module_code in GRAY_LIST_EXCLUDED_MODULES:
        return []
    return [{**field, "module_code": module_code, "list_kind": "gray", "sort_order": order * 10,
             "validation": {}} for order, field in enumerate(GRAY_LIST_FIELDS, start=1)]


def _field(
    field_code: str,
    field_name: str,
    data_type: str,
    help_text: str,
    *,
    ownership: str = "module",
    public_field_code: str | None = None,
) -> dict[str, str | None]:
    return {
        "field_code": field_code,
        "field_name": field_name,
        "data_type": data_type,
        "help_text": help_text,
        "ownership": ownership,
        "public_field_code": public_field_code,
    }


INITIAL_SERVICE_FIELDS: Final = {
    "phishing_website": (
        _field("institution_name", "机构名称", "institution_ref", "关联机构名称", ownership="public", public_field_code="institution_name"),
        _field("keyword", "关键字", "text", "钓鱼网站识别关键字"),
        _field("official_domain", "官方域名", "domain", "机构官方域名", ownership="public", public_field_code="official_domains"),
    ),
    "counterfeit_app": (
        _field("institution_id", "机构编号", "system_id", "关联机构的唯一编号", ownership="public", public_field_code="institution_id"),
        _field("institution_name", "机构名称", "institution_ref", "关联机构名称", ownership="public", public_field_code="institution_name"),
        _field("software_id", "软件编号", "system_id", "软件记录唯一编号", ownership="system"),
        _field("owning_institution", "所属机构", "institution_ref", "软件所属机构", ownership="public", public_field_code="institution_name"),
        _field("software_name", "软件名称", "text", "官方软件名称"),
        _field("package_name", "包名", "text", "应用包名"),
        _field("version", "版本号", "text", "应用版本号"),
        _field("certificate_sha256", "证书 SHA256", "hash", "证书 SHA256 摘要"),
        _field("certificate_md5", "证书 MD5", "hash", "证书 MD5 摘要"),
        _field("file_sha256", "文件 SHA256", "hash", "文件 SHA256 摘要，可留空"),
        _field("file_md5", "文件 MD5", "hash", "文件 MD5 摘要，可留空"),
        _field("disabled_or_removed", "是否已停用/下架", "boolean", "官方软件当前是否已停用或下架"),
        _field("apk_name", "APK 文件名", "text", "官方 APK 文件名，仅作审核资料留档"),
        _field("title_filter_keywords", "本应用标题排除词", "textarea", "每行一个，仅对本应用生效"),
        _field("match_by_name_only", "仅按软件名称匹配", "boolean", "将仅按名称匹配要求下发给审核服务器"),
        _field("certificate_sha256_alt", "第二套证书 SHA256", "hash", "64 位十六进制，可留空"),
        _field("certificate_md5_alt", "第二套证书 MD5", "hash", "32 位十六进制，可留空"),
    ),
    "fraud_official_account": (
        _field("institution_name", "机构名称", "institution_ref", "关联机构名称", ownership="public", public_field_code="institution_name"),
        _field("keyword", "关键字", "text", "公众号识别关键字"),
    ),
    "fraud_social_media": (
        _field("institution_name", "机构名称", "institution_ref", "关联机构名称", ownership="public", public_field_code="institution_name"),
        _field("keyword", "关键字", "text", "社交媒体识别关键字"),
    ),
    "fraud_phone": (
        _field("institution_name", "机构名称", "institution_ref", "关联机构名称", ownership="public", public_field_code="institution_name"),
        _field("keyword", "关键字", "text", "电话传播识别关键字"),
    ),
    "asset_leak_source_code": (
        _field("institution_name", "机构名称", "institution_ref", "关联机构名称", ownership="public", public_field_code="institution_name"),
        _field("keyword", "关键字", "text", "源代码泄露检索关键字"),
    ),
    "asset_leak_cloud_drive": (
        _field("institution_name", "机构名称", "institution_ref", "关联机构名称", ownership="public", public_field_code="institution_name"),
        _field("keyword", "关键字", "text", "网盘资源泄露检索关键字"),
    ),
    "asset_leak_document_library": (
        _field("institution_name", "机构名称", "institution_ref", "关联机构名称", ownership="public", public_field_code="institution_name"),
        _field("keyword", "关键字", "text", "文库资源泄露检索关键字"),
    ),
    "dark_web_threat": (
        _field("institution_name", "机构名称", "institution_ref", "暗网检索使用的机构名称", ownership="public", public_field_code="institution_name"),
        _field("keyword", "关键字", "text", "暗网威胁检索关键字"),
    ),
    "credential_leak": (
        _field("institution_name", "机构名称", "institution_ref", "关联机构名称", ownership="public", public_field_code="institution_name"),
        _field("keyword", "关键字", "text", "凭证泄露检索关键字"),
    ),
    "website_security": (
        _field("url", "URL", "url", "网站完整 URL"),
        _field("domain", "域名", "domain", "网站域名", ownership="public", public_field_code="official_domains"),
        _field("ip", "IP", "ip", "网站 IP 地址"),
    ),
}


def seed_counterfeit_review_fields(connection, now):
    """Add only absent App fields; preserve every existing definition and value."""
    report = {"added_fields": [], "field_type_conflicts": []}
    for index, field in enumerate(INITIAL_SERVICE_FIELDS["counterfeit_app"], start=1):
        code = field["field_code"]
        if code not in COUNTERFEIT_REVIEW_FIELD_TYPES:
            continue
        existing = connection.execute(
            "SELECT data_type FROM uic_service_fields WHERE module_code='counterfeit_app' AND field_code=?", (code,)
        ).fetchone()
        if existing is not None:
            if existing["data_type"] != field["data_type"]:
                report["field_type_conflicts"].append({"module_code": "counterfeit_app", "field_code": code,
                    "expected_type": field["data_type"], "actual_type": existing["data_type"]})
            continue
        cursor = connection.execute(
            "INSERT OR IGNORE INTO uic_service_fields(module_code,field_code,field_name,data_type,help_text,sort_order,enabled,ownership,created_at,updated_at) "
            "VALUES('counterfeit_app',?,?,?,?,?,1,'module',?,?)",
            (code, field["field_name"], field["data_type"], field["help_text"], index * 10, now, now),
        )
        if cursor.rowcount == 1:
            report["added_fields"].append(code)
    return report


INITIAL_SERVICE_LIST_FIELDS: Final = {
    "counterfeit_app": (
        {"field_code":"domain","field_name":"域名","data_type":"domain","required":False,"validation":{}},
        {"field_code":"title_filter_keywords","field_name":"标题过滤关键词","data_type":"text","required":False,"validation":{}},
    ),
    "phishing_website": (
        {"field_code":"domain","field_name":"域名","data_type":"domain","required":False,"validation":{}},
        {"field_code":"ip","field_name":"IP","data_type":"ip","required":False,"validation":{}},
    ),
    "website_security": (
        {"field_code":"url","field_name":"URL","data_type":"url","required":False,"validation":{}},
        {"field_code":"ip","field_name":"IP","data_type":"ip","required":False,"validation":{}},
    ),
    "fraud_official_account": tuple(
        {"field_code":code,"field_name":name,"data_type":data_type,"required":True,"validation":{}}
        for code,name,data_type in (("username","用户名","text"),("user_id","用户ID","text"),("platform","平台","text"),("profile_url","主页链接","url"))
    ),
    "fraud_social_media": tuple(
        {"field_code":code,"field_name":name,"data_type":data_type,"required":True,"validation":{}}
        for code,name,data_type in (("username","用户名","text"),("user_id","用户ID","text"),("platform","平台","text"),("profile_url","主页链接","url"))
    ),
    "fraud_phone": tuple(
        {"field_code":code,"field_name":name,"data_type":data_type,"required":True,"validation":{}}
        for code,name,data_type in (("username","用户名","text"),("user_id","用户ID","text"),("platform","平台","text"),("profile_url","主页链接","url"))
    ),
}


RETIRED_INITIAL_SERVICE_FIELDS: Final = {
    "phishing_website": ("institution_id","icp","public_security_record","service_phone","address","copyright","icon"),
    "fraud_official_account": ("account_name","account_id"),
    "fraud_social_media": ("account_name","account_id"),
    "fraud_phone": ("institution_phone","text_feature"),
    "asset_leak_source_code": ("domain","email"),
    "asset_leak_cloud_drive": ("platform_name","resource_name","resource_url","search_keyword"),
    "asset_leak_document_library": ("platform_name","resource_name","resource_url","search_keyword"),
    "dark_web_threat": ("institution_alias","dark_web_keyword"),
    "credential_leak": ("domain","email"),
}
