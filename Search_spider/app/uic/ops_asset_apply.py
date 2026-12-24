"""OPS values are plain content. Match existing rows independently of field evolution."""
import json

from .institution_list_service import InstitutionListService
from .repository import utc_now_text
from .service import UICError


def asset_key(values, archived=()):
    # Missing optional fields and explicitly empty optional fields represent the same asset.
    return InstitutionListService._content_identity(values, archived=archived)


def ensure_fields(service, connection, module_code, assets):
    # Serialize field additions even when a module has no existing field rows.
    connection.execute(service._for_update('SELECT module_code FROM uic_service_modules WHERE module_code=?'),
                       (module_code,)).fetchone()
    rows = [dict(row) for row in connection.execute(service._for_update(
        "SELECT * FROM uic_service_list_fields WHERE module_code=? AND list_kind='white' ORDER BY sort_order,list_field_id"),
        (module_code,)).fetchall()]
    existing = {row['field_code']: row for row in rows}
    order = max((row['sort_order'] for row in rows), default=0)
    for code in sorted({code for asset in assets for code in asset}):
        if code in existing:
            if not existing[code]['enabled'] and not existing[code].get('deleted_at'):
                connection.execute('UPDATE uic_service_list_fields SET enabled=1 WHERE list_field_id=?',
                                   (existing[code]['list_field_id'],))
            continue
        order += 10
        connection.execute("INSERT INTO uic_service_list_fields(module_code,list_kind,field_code,field_name,data_type,required,sort_order,validation_json,enabled) "
            "VALUES(?,'white',?,?,'text',0,?,'{}',1)",
            (module_code, code, service.ASSET_VALUE_FIELD_NAMES.get(code, code), order))
    # Use a current locking read through this connection. A plain RR SELECT can
    # still see the schema from before another transaction committed a field.
    return [dict(row) for row in connection.execute(service._for_update(
        "SELECT * FROM uic_service_list_fields WHERE module_code=? AND list_kind='white' AND enabled=1 "
        "AND deleted_at IS NULL ORDER BY sort_order,list_field_id"),
        (module_code,)).fetchall()]


def apply_assets(service, connection, actor, institution, update, delete, pending_items):
    now = utc_now_text()
    messages = []
    # Reserve every affected parent before any field lock, independent of the
    # order in which modules appeared in the push (also used by pending applies).
    changes = [
        (operation, module, assets)
        for operation, customer_assets in (('update', update), ('delete', delete))
        for kind, assets in customer_assets.items()
        for module in service._customer_asset_module_codes(kind)
    ]
    for module in sorted({module for _, module, _ in changes}):
        connection.execute(service._for_update('SELECT module_code FROM uic_service_modules WHERE module_code=?'),
                           (module,)).fetchone()
    for operation, module, assets in changes:
        fields = ensure_fields(service, connection, module, assets)
        archived = service.lists._archived_fields(connection, module, 'white')
        rows = [dict(row) for row in connection.execute(service._for_update(
            "SELECT * FROM uic_institution_list_entries WHERE institution_id=? AND module_code=? AND list_kind='white' ORDER BY list_entry_id DESC"),
            (institution['institution_id'], module)).fetchall()]
        existing, projected = {}, {}
        for row in rows:
            values = service.repository.decode_json(row['values_json'], {})
            existing.setdefault(asset_key(values), []).append(row)
            if archived:
                projected.setdefault(asset_key(values, archived), []).append(row)
        seen = set()
        deleted_ids = set()
        for values in assets:
            key = asset_key(values)
            projected_key = asset_key(values, archived)
            seen_key = key if operation == 'delete' or key in existing else projected_key
            if seen_key in seen:
                continue
            seen.add(seen_key)
            matches = existing.get(key, [])
            if not matches and archived and projected_key:
                candidates = projected.get(projected_key, [])
                current = [row for row in candidates if row['deleted_at'] is None and row['list_entry_id'] not in deleted_ids]
                matches = current or (candidates if operation == 'update' else [])
                if len(matches) > 1:
                    raise UICError(status=409, code='OPS_ASSET_ARCHIVED_FIELD_AMBIGUOUS', message='字段删除后匹配到多条资产，请核对机构记录')
            active = next((row for row in matches if row['deleted_at'] is None), None)
            if operation == 'delete':
                if active is None:
                    messages.append({'operation': 'delete', 'module_code': module, 'values': dict(values),
                                     'status': 'noop', 'message': '目标不存在，无需停用'})
                    continue
                # Equal legacy rows can predate the shared duplicate guard.
                # This explicit asset stop applies to each equal active row;
                # their contents and records remain preserved.
                for target in (row for row in matches if row['deleted_at'] is None and row['list_entry_id'] not in deleted_ids):
                    cursor = connection.execute('UPDATE uic_institution_list_entries SET deleted_at=?,deleted_by=?,updated_by=?,updated_at=? '
                        'WHERE list_entry_id=? AND deleted_at IS NULL',
                        (now, actor['user_id'], actor['user_id'], now, target['list_entry_id']))
                    service._require_one(cursor)
                    deleted_ids.add(target['list_entry_id'])
                continue
            if not projected_key:
                messages.append({'operation': 'update', 'module_code': module, 'values': dict(values),
                                 'status': 'noop', 'message': '没有可写入的资产字段'})
                continue
            normalized = {field['field_code']: values.get(field['field_code'], '') for field in fields}
            fingerprint = service.lists._fingerprint(normalized, fields)
            target = active or next(iter(matches), None)
            previous = service.repository.decode_json(target['values_json'], {}) if target else {}
            if target and any(previous.get(code) for code in archived):
                fingerprint = target['row_fingerprint']
            encoded = json.dumps({**previous, **normalized}, ensure_ascii=False, separators=(',', ':'))
            if target:
                cursor = connection.execute('UPDATE uic_institution_list_entries SET values_json=?,row_fingerprint=?,deleted_at=NULL,deleted_by=NULL,updated_by=?,updated_at=? '
                    'WHERE list_entry_id=?', (encoded, fingerprint, actor['user_id'], now, target['list_entry_id']))
                service._require_one(cursor)
            else:
                service._insert_one(connection, 'INSERT INTO uic_institution_list_entries(institution_id,module_code,list_kind,values_json,row_fingerprint,created_by,updated_by,created_at,updated_at) '
                    "VALUES(?,?,'white',?,?,?,?,?,?)", (institution['institution_id'], module, encoded, fingerprint, actor['user_id'], actor['user_id'], now, now))
    return messages
