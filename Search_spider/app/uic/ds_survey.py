"""Official-domain inputs for the DS collection platform."""

from .survey_generation_sources import _values, normalize_official_domain
from .service import UICError

DS_PLATFORM = 'ds'


def ds_domain_required():
    return UICError(status=400, code='TASK_DS_OFFICIAL_DOMAIN_REQUIRED',
                    message='所选机构没有可用于 DS 的有效官方域名或搜索语句，请在「编辑任务内容」中选择 DS 并添加。')


def official_domain_values(profile):
    return _values(profile.get('official_domains'), multiline=True) if isinstance(profile, dict) else []


def normalized_official_domains(values):
    domains = (normalize_official_domain(value) for value in values)
    return list(dict.fromkeys(domain for domain in domains if domain))


def ds_official_domains(repository, institution_id):
    row = repository.fetch_one(
        'SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?', (institution_id,)
    )
    profile = repository.decode_json(row['profile_json'], {}) if row else {}
    return normalized_official_domains(official_domain_values(profile))


def generation(domains, rules):
    from .survey_generation_sources import domain_search_token
    from .syntax_rule_service import query_violations

    groups = {}
    for host in domains:
        token = domain_search_token(host) or host.split('.')[-2]
        groups.setdefault(token.replace('-', ''), []).append(host)
    output = []
    for term, hosts in groups.items():
        items, errors = [], []
        output.append(dict(domains=hosts, term=term, items=items, errors=errors))
        if len(term) < 3:
            errors.append('核心词不足 3 个有效字符')
            continue
        literal = f'"{term}"' if term.upper() in ('AND', 'NOT', 'OR') else term
        query = f'domain={literal}'
        violations = query_violations(DS_PLATFORM, query, rules)
        if violations:
            errors.append('连续子串 · ' + violations[0]['message'])
        else:
            items.append(dict(label='连续子串', query=query))
    return output


def schedule_impact(repository, institution_id):
    rows = repository.fetch_all(
        "SELECT schedule_id,row_version,next_run_at,enabled,content_snapshot_json FROM uic_scheduled_tasks "
        "WHERE institution_id=? AND module_code='phishing_website' AND archived_at IS NULL "
        "AND deleted_at IS NULL ORDER BY schedule_id", (institution_id,))
    result = []
    for row in rows:
        snapshot = repository.decode_json(row.pop('content_snapshot_json'), {}) or {}
        intent = snapshot.get('intent') or {}
        for selection in intent.get('survey_selections') or []:
            if selection.get('platform') == DS_PLATFORM:
                result.append({**row, 'time': selection.get('time') or {}})
                break
    return result


def export_inputs(repository, ids, kind):
    from .institution_task_library import library_target
    from .collection_info_parser import digest

    for offset in range(0, len(ids), 128):
        chunk = tuple(ids[offset:offset + 128])
        where = " WHERE institution_id IN (" + ",".join("?" for _ in chunk) + ")"
        if kind in ('expression', 'all'):
            for source, table, column, predicate in (
                    ('survey_query', 'uic_survey_queries', 'query', 'enabled=1 ORDER BY survey_query_id'),
                    ('imported', 'uic_institution_imported_statements', 'query_text', 'deleted_at IS NULL ORDER BY statement_key')):
                for row in repository.fetch_all(
                        f"SELECT * FROM {table}{where} AND platform='ds' AND {predicate}", chunk):
                    target = library_target(source, row)
                    yield row['institution_id'], dict(ds_input_type='expression', query=row[column],
                        source=source, id=target['id'], revision=target['revision'])
        if kind in ('official_domain', 'all'):
            for row in repository.fetch_all("SELECT institution_id,profile_json FROM uic_institution_profiles" + where, chunk):
                iid = row['institution_id']
                profile = repository.decode_json(row['profile_json'], {})
                for host in normalized_official_domains(official_domain_values(profile)):
                    yield iid, dict(ds_input_type='official_domain', query=host, source='official_domain',
                                    id=host, revision=digest([iid, DS_PLATFORM, host]))
