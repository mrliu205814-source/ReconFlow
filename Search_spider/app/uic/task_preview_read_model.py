"""Invocation-local, consistent bulk reads for realtime task preview."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from .service import UICError
from .task_catalog import UICLocalTaskCatalog
from .task_configuration_service import TaskConfigurationService


class TaskPreviewReadSnapshot:
    # WHERE predicates and candidate match flags both bind requested keys:
    # keywords <= 400 IDs + 4 * 100 types + 1 module; surveys <= 400 + 2 * 200.
    # Keep every query below 900 parameters on both supported backends.
    BATCH_SIZE = 400
    TYPE_BATCH_SIZE = 100
    PLATFORM_BATCH_SIZE = 200

    @classmethod
    def load(cls, repository, actor: dict[str, Any], intent: dict[str, Any]):
        snapshot = cls()
        snapshot.repository = repository
        snapshot.keywords_by_type = defaultdict(list)
        snapshot.surveys_by_platform = defaultdict(list)
        snapshot.exclusions_by_institution = defaultdict(list)
        snapshot.whitelist_by_institution = defaultdict(list)
        snapshot.source_buckets = {}
        with repository.preview_read_transaction():
            snapshot.organizations = [
                {'institution_id': str(row['institution_id']), 'org_name': str(row['name']),
                 'enabled': bool(row['enabled']), 'uic_enabled': bool(row['enabled'])}
                for row in repository.fetch_all('SELECT institution_id,name,enabled FROM uic_institutions ORDER BY name COLLATE NOCASE')
            ]
            snapshot.by_id = {row['institution_id']: row for row in snapshot.organizations}
            snapshot.by_name = defaultdict(list)
            for row in snapshot.organizations:
                snapshot.by_name[UICLocalTaskCatalog._name_key(row['org_name'])].append(row)
            raw = intent if isinstance(intent, dict) else {}
            search = cls._selection_rows(raw.get('search_selections'))
            survey = cls._selection_rows(raw.get('survey_selections'))
            top = raw.get('org_names')
            references = (list(top) if isinstance(top, list) else []) + [raw.get('org_name')]
            references += [item.get('org_name') for item in search + survey]
            selected = set()
            # Include every ambiguous-name match; normalization retains the
            # original error order and emits the ambiguity error itself.
            for reference in references:
                clean = str(reference or '').strip()
                rows = [snapshot.by_id[clean]] if clean in snapshot.by_id else snapshot.by_name.get(UICLocalTaskCatalog._name_key(clean), [])
                selected.update(row['institution_id'] for row in rows)
            has_top = any(str(value or '').strip() for value in top) if isinstance(top, list) else bool(str(raw.get('org_name') or '').strip())
            if not has_top and any(not str(item.get('org_name', raw.get('org_name')) or '').strip() for item in search + survey):
                selected.update(row['institution_id'] for row in snapshot.organizations if row['enabled'])
            module = str(raw.get('module_code') or '').strip().lower()
            snapshot.core_content = None
            if raw.get('content_binding') is not None:
                from .ds_survey import DS_PLATFORM
                from .task_core_content_service import TaskCoreContentService
                snapshot.core_content = TaskCoreContentService(repository).load_snapshot(
                    sorted(selected), module, include_affixes=True, binding=raw.get('content_binding'),
                    include_ds=any(str(item.get('platform') or '').strip().lower() == DS_PLATFORM for item in survey))
            types = sorted({str(item.get('keyword_type') or '').strip().lower() for item in search})
            platforms = sorted({'es' if str(item.get('platform') or '').strip().lower() == 'kafka_consumer' else str(item.get('platform') or '').strip().lower() for item in survey})
            for ids in cls._batches(sorted(selected)):
                marks = ','.join('?' for _ in ids)
                if search or survey:
                    for index, type_batch in enumerate(list(cls._batches(types, size=cls.TYPE_BATCH_SIZE)) or [[]]):
                        snapshot._load_keyword_batch(ids, type_batch, module, include_exclusions=index == 0)
                for platform_batch in cls._batches(platforms, size=cls.PLATFORM_BATCH_SIZE):
                    platform_marks = ','.join('?' for _ in platform_batch)
                    match_flags = ','.join(
                        f'CASE WHEN platform=? THEN 1 ELSE 0 END AS candidate_match_{index}'
                        for index in range(len(platform_batch))
                    )
                    for row in repository.fetch_all(
                        f'SELECT survey_query_id,institution_id,org_name,platform,query,generated_from,{match_flags} '
                        f'FROM uic_survey_queries WHERE institution_id IN ({marks}) AND platform IN ({platform_marks}) AND enabled=1 ORDER BY org_name,survey_query_id',
                        tuple(platform_batch + ids + platform_batch),
                    ):
                        for index, platform in enumerate(platform_batch):
                            if row[f'candidate_match_{index}']:
                                snapshot.surveys_by_platform[platform].append(row)
                if module:
                    for row in repository.fetch_all(
                        'SELECT institution_id,list_entry_id,values_json FROM uic_institution_list_entries '
                        f"WHERE institution_id IN ({marks}) AND module_code=? AND list_kind='white' AND deleted_at IS NULL ORDER BY list_entry_id",
                        tuple(ids + [module]),
                    ):
                        snapshot.whitelist_by_institution[str(row['institution_id'])].append(row)
            snapshot.archived_whitelist_fields = (TaskConfigurationService.archived_whitelist_fields(repository, module)
                                                   if snapshot.whitelist_by_institution else ())
        for rows in snapshot.keywords_by_type.values():
            rows.sort(key=lambda row: (str(row['org_name']), int(row['keyword_id'])))
        for rows in snapshot.surveys_by_platform.values():
            rows.sort(key=lambda row: (str(row['org_name']), int(row['survey_query_id'])))
        for rows in snapshot.exclusions_by_institution.values():
            rows.sort(key=lambda row: int(row['keyword_id']))
        return snapshot

    @classmethod
    def _batches(cls, values, *, size=None):
        size = size or cls.BATCH_SIZE
        for offset in range(0, len(values), size):
            yield values[offset:offset + size]

    @staticmethod
    def _selection_rows(value):
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    def _load_keyword_batch(self, ids, types, module, *, include_exclusions):
        marks = ','.join('?' for _ in ids)
        type_predicate = '(k.module_code=? OR (k.module_code IS NULL AND k.keyword_type=?))'
        type_sql = ' OR '.join(type_predicate for _ in types) or '0=1'
        match_flags = ''.join(
            f',CASE WHEN {type_predicate} THEN 1 ELSE 0 END AS candidate_match_{index}'
            for index in range(len(types))
        )
        type_params = [value for kind in types for value in (kind, kind)]
        exclusion_sql = "k.keyword_kind='exclude'" if include_exclusions else '0=1'
        rows = self.repository.fetch_all(
            'SELECT k.keyword_id,k.institution_id,k.org_name,COALESCE(k.module_code,k.keyword_type) AS keyword_type,'
            'k.module_code,k.legacy_type,k.classification_status,k.keyword,k.keyword_kind,k.source_keyword_bucket,'
            'i.institution_id AS exclusion_institution_id,'
            "CASE WHEN k.keyword_kind='exclude' THEN 1 ELSE 0 END AS is_exclusion,"
            f'CASE WHEN k.module_code=? THEN 1 ELSE 0 END AS runtime_module_matches{match_flags} '
            'FROM uic_keyword_configs k JOIN uic_institutions i ON '
            '(k.institution_id=i.institution_id OR (k.institution_id IS NULL AND k.org_name=i.name)) '
            f'WHERE i.institution_id IN ({marks}) AND k.enabled=1 AND k.deleted_at IS NULL '
            f"AND ({exclusion_sql} OR (COALESCE(k.keyword_kind,'monitor')='monitor' AND ({type_sql}))) "
            'ORDER BY k.org_name,k.keyword_id',
            tuple([module] + type_params + ids + type_params),
        )
        for row in rows:
            if row['is_exclusion']:
                # Preserve database equality, including MariaDB name collation.
                self.exclusions_by_institution[str(row['exclusion_institution_id'])].append(row)
            else:
                # Associate with every requested key using the database's own
                # equality, including case/accent/PAD SPACE rules on MariaDB.
                # Keep the stored type/platform intact for legacy output fields.
                for index, kind in enumerate(types):
                    if row[f'candidate_match_{index}']:
                        self.keywords_by_type[kind].append(row)
                self.source_buckets[int(row['keyword_id'])] = row.get('source_keyword_bucket')

    def get_organization(self, reference):
        clean = str(reference or '').strip()
        if not clean:
            return None
        if clean in self.by_id:
            row = self.by_id[clean]
        else:
            matches = self.by_name.get(UICLocalTaskCatalog._name_key(clean), [])
            if len(matches) > 1:
                raise UICError(status=409, code='INSTITUTION_AMBIGUOUS', message='机构名称不唯一，请使用 ReconFlow 机构 ID')
            row = matches[0] if matches else None
        return row if row and row['enabled'] else None

    def exclusions(self, institution_id):
        return [str(row['keyword']) for row in self.exclusions_by_institution[institution_id]]

    def runtime_filter_rows(self, institution_id, module_code):
        return ([row for row in self.exclusions_by_institution[institution_id] if row['runtime_module_matches']], self.whitelist_by_institution[institution_id])
