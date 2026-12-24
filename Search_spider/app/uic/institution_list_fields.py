from .service_catalog import gray_list_fields


LIST_FIELD_TYPES = frozenset({"text", "textarea", "domain", "ip", "url"})


def list_fields(repository, module_code, list_kind, *, include_disabled=False):
    fields = {field["field_code"]: {**field, "enabled": True, "help_text": ""}
              for field in gray_list_fields(module_code)} if list_kind == "gray" else {}
    rows = repository.fetch_all(
        "SELECT * FROM uic_service_list_fields WHERE module_code=? AND list_kind=? ORDER BY sort_order,list_field_id",
        (module_code, list_kind),
    )
    for row in rows:
        code = row["field_code"]
        if row.get("deleted_at"):
            fields.pop(code, None)
            continue
        validation = repository.decode_json(row.get("validation_json"), {})
        if isinstance(validation, dict):
            validation.pop("at_least_one", None)
        else:
            validation = {}
        fields[code] = {
            **fields.get(code, {}), **{key: value for key, value in row.items() if key not in {"validation_json", "deleted_at"}},
            "enabled": bool(row["enabled"]), "required": bool(row["required"]),
            "validation": validation,
        }
    return sorted((field for field in fields.values() if include_disabled or field["enabled"]),
                  key=lambda field: field["sort_order"])


def scope_white_fields(fields, scope, *, external=False):
    if not scope:
        return fields
    return [field for field in fields if field["field_code"] == scope or (
                scope == "domain" and not external and field["field_code"].startswith("custom_"))]
