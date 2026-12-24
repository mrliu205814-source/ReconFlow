"""Project applied OPS phishing monitor words into independently owned Body cores."""
from __future__ import annotations

import unicodedata

from .repository import utc_now_text


OPS_SOURCE = 'ops_sync'


def body_identity(value):
    return unicodedata.normalize('NFKC', str(value or '').strip()).casefold()


def recompute_ops_body_keyword(connection, core_id):
    """Keep OPS ownership when query links are added or removed; return handled."""
    core = connection.execute(
        'SELECT * FROM uic_survey_keywords WHERE survey_keyword_id=?', (core_id,)
    ).fetchone()
    if core is None or core['source_code'] != OPS_SOURCE or core['field_type'] != 'body':
        return False
    words = connection.execute(
        "SELECT keyword FROM uic_keyword_configs WHERE institution_id=? "
        "AND module_code='phishing_website' AND keyword_kind='monitor' "
        'AND enabled=1 AND deleted_at IS NULL', (core['institution_id'],)
    ).fetchall()
    raw_enabled = any(body_identity(row['keyword']) == body_identity(core['keyword']) for row in words)
    aggregate = connection.execute(
        'SELECT COUNT(*) AS association_count,MAX(q.enabled) AS enabled '
        'FROM uic_survey_keyword_query_links l JOIN uic_survey_queries q '
        'ON q.survey_query_id=l.survey_query_id WHERE l.survey_keyword_id=?', (core_id,)
    ).fetchone()
    latest = connection.execute(
        'SELECT link_id FROM uic_survey_keyword_query_links WHERE survey_keyword_id=? '
        'ORDER BY created_at DESC,link_id DESC LIMIT 1', (core_id,)
    ).fetchone()
    values = (int(raw_enabled or bool(aggregate['enabled'])), int(aggregate['association_count']),
              int(latest['link_id']) if latest else None)
    if values != (core['enabled'], core['association_count'], core['latest_link_id']):
        connection.execute(
            'UPDATE uic_survey_keywords SET enabled=?,association_count=?,latest_link_id=?,updated_at=? '
            'WHERE survey_keyword_id=?', (*values, utc_now_text(), core_id)
        )
    return True


def sync_phishing_body_keyword(connection, institution, keyword, *, actor_user_id=None, create=True):
    """Reuse existing typed words without changing manual provenance or switches."""
    value = str(keyword).strip()
    identity = body_identity(value)
    if not identity:
        return 'empty'
    candidates = connection.execute(
        "SELECT * FROM uic_survey_keywords WHERE institution_id=? AND field_type='body' "
        'ORDER BY survey_keyword_id', (institution['institution_id'],)
    ).fetchall()
    core = next((row for row in candidates if body_identity(row['keyword']) == identity), None)
    if core is not None:
        if core['source_code'] != OPS_SOURCE:
            return 'existing'
        recompute_ops_body_keyword(connection, int(core['survey_keyword_id']))
        return 'reused'
    if not create:
        return 'missing'
    now = utc_now_text()
    cursor = connection.execute(
        'INSERT INTO uic_survey_keywords(org_name,institution_id,field_type,keyword,normalized_value,'
        'source_code,enabled,association_count,created_by,updated_by,created_at,updated_at) '
        "VALUES(?,?,'body',?,?,'ops_sync',0,0,?,?,?,?)",
        (institution['name'], institution['institution_id'], value, identity,
         actor_user_id, actor_user_id, now, now)
    )
    recompute_ops_body_keyword(connection, int(cursor.lastrowid))
    return 'created'
