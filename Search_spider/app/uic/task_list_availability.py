"""Invocation-local bulk configuration reads for task-list presentation only."""
from __future__ import annotations

from collections import defaultdict
import json

from .service import UICError
from .task_configuration_service import TaskConfigurationService
from .task_parameters import read_task_parameters


def batches(values, size=200):
    for offset in range(0, len(values), size):
        yield values[offset:offset + size]


class _ReadMemo:
    """Only shared configuration reads, never task/runtime status reads or writes."""
    def __init__(self, repository):
        self.repository = repository
        self.one, self.all = {}, {}

    def __getattr__(self, name):
        return getattr(self.repository, name)

    def fetch_one(self, sql, params=()):
        key = (sql, tuple(params))
        if key not in self.one:
            self.one[key] = self.repository.fetch_one(sql, params)
        return self.one[key]

    def fetch_all(self, sql, params=()):
        key = (sql, tuple(params))
        if key not in self.all:
            self.all[key] = self.repository.fetch_all(sql, params)
        return self.all[key]


class _AvailabilityConfiguration(TaskConfigurationService):
    def __init__(self, repository, ids, module, policy):
        super().__init__(repository)
        self.keywords, self.surveys = defaultdict(list), defaultdict(list)
        # The database associates configuration rows with canonical institutions;
        # Python must not substitute its equality for MariaDB collation rules.
        for group in batches(ids):
            marks = ','.join('?' for _ in group)
            if policy['keyword_mode'] != 'disabled':
                rows = repository.fetch_all(
                    'SELECT i.institution_id AS availability_institution_id,k.keyword_id,k.keyword,k.enabled '
                    'FROM uic_institutions i JOIN uic_keyword_configs k ON k.institution_id=i.institution_id '
                    f'WHERE i.institution_id IN ({marks}) AND k.module_code=? AND k.deleted_at IS NULL '
                    "AND COALESCE(k.keyword_kind,'monitor')='monitor' ORDER BY k.keyword_id",
                    tuple(group + [module]))
                for row in rows:
                    self.keywords[str(row['availability_institution_id'])].append(row)
            if policy['survey_mode'] != 'disabled':
                platforms = policy['survey_platforms']
                platform_sql = (' AND q.platform IN (' + ','.join('?' for _ in platforms) + ')') if platforms else ''
                rows = repository.fetch_all(
                    'SELECT i.institution_id AS availability_institution_id,q.survey_query_id,q.query,q.enabled '
                    'FROM uic_institutions i JOIN uic_survey_queries q ON q.institution_id=i.institution_id '
                    f'WHERE i.institution_id IN ({marks}){platform_sql} ORDER BY q.survey_query_id',
                    tuple(group + platforms))
                for row in rows:
                    self.surveys[str(row['availability_institution_id'])].append(row)

    def _keyword_rows(self, institution_id, module_code):
        return self.keywords[institution_id]

    def _survey_rows(self, institution_id, platforms):
        return self.surveys[institution_id]

    def runtime_filters(self, institution_id, module_code):
        # This private resolver is used only for ['availability']. Runtime
        # filters cannot change its counts or exclusion validation. Institutions
        # have already been resolved (including hierarchy errors) by the caller.
        return {'exclude_keywords': [], 'whitelist_entries': []}


class TaskListAvailability:
    def __init__(self, service, rows):
        self.service = service
        self.repository = _ReadMemo(service.repository)
        self.rows = rows
        self.references = {}
        self.resolvers = {}
        self.results = {}
        self.loaded = False

    @staticmethod
    def _references(repository, row, org_names):
        payload = read_task_parameters(row.get('parameters_json'))
        organizations = list(payload.get('organization_tasks') or [])
        if not organizations:
            organizations = [{'org_name': name, 'institution_id': row.get('institution_id') if len(org_names) == 1 else None} for name in org_names]
        elif len(organizations) == 1 and not organizations[0].get('institution_id'):
            organizations[0] = {**organizations[0], 'institution_id': row.get('institution_id')}
        return [(str(ref.get('institution_id') or '').strip(), str(ref.get('org_name') or '').strip()) for ref in organizations]

    def _load_references(self):
        references = []
        for row in self.rows:
            if not str(row.get('module_code') or '').strip():
                continue
            names = self.repository.decode_json(row.get('org_names_json'), [])
            if not names and str(row.get('org_name') or '').strip():
                names = [str(row['org_name']).strip()]
            references.extend(self._references(self.repository, row, names))
        references = list(dict.fromkeys(references))
        # Retain the original predicates and bound values in each branch. A
        # derived table of string parameters can change MariaDB coercibility.
        for group in batches(references, 100):
            selects, params = [], []
            for index, (institution_id, name) in enumerate(group):
                if institution_id:
                    predicate = 'institution_id=?'
                    params.append(institution_id)
                    if name:
                        predicate += ' AND name=? COLLATE NOCASE'
                        params.append(name)
                elif name:
                    predicate = 'name=? COLLATE NOCASE'
                    params.append(name)
                else:
                    predicate = '0=1'
                selects.append(f'SELECT {index} AS reference_index,institution_id FROM '
                    f'(SELECT institution_id FROM uic_institutions WHERE {predicate} LIMIT 2) AS ref_{index}')
            matched = defaultdict(list)
            for row in self.repository.fetch_all(' UNION ALL '.join(selects), tuple(params)):
                matched[int(row['reference_index'])].append(str(row['institution_id']))
            for index, reference in enumerate(group):
                self.references[reference] = matched[index][0] if len(matched[index]) == 1 else None
        # Registry presentation rejects cyclic parent paths. Resolve parent IDs
        # in SQL as the original registry does, then validate paths in memory.
        parents = {str(row['institution_id']): row['parent_id'] for row in self.repository.fetch_all(
            'SELECT i.institution_id,p.institution_id AS parent_id FROM uic_institutions i '
            'LEFT JOIN uic_institutions p ON p.institution_id=i.parent_institution_id')}
        for reference, institution_id in self.references.items():
            seen, current = set(), institution_id
            while current is not None:
                if current in seen:
                    self.references[reference] = None
                    break
                seen.add(current)
                current = parents.get(current)
        self.loaded = True

    def __call__(self, *, row, module_code, org_names):
        if not module_code:
            return None
        # Explicit injected configurations retain their own behavior.
        if type(self.service.task_configuration_service) is not TaskConfigurationService:
            return self.service._configuration_availability(row=row, module_code=module_code, org_names=org_names)
        if not self.loaded:
            self._load_references()
        payload = read_task_parameters(row.get('parameters_json'))
        raw_policy = payload.get('selection_policy')
        resolutions = []
        try:
            policy = self.service.task_configuration_service.normalize_policy(raw_policy)
        except UICError:
            policy = None
        if policy is not None:
            key = (module_code, json.dumps(policy, sort_keys=True))
            if key not in self.resolvers:
                ids = sorted({value for value in self.references.values() if value is not None})
                self.resolvers[key] = _AvailabilityConfiguration(self.repository, ids, module_code, policy)
            resolver = self.resolvers[key]
            for reference in self._references(self.repository, row, org_names):
                institution_id = self.references.get(reference)
                if institution_id is None:
                    continue
                result_key = (key, institution_id)
                if result_key not in self.results:
                    try:
                        self.results[result_key] = resolver.resolve(institution_id, module_code, raw_policy)['availability']
                    except UICError:
                        self.results[result_key] = None
                result = self.results[result_key]
                if result is not None:
                    resolutions.append(result)
        return TaskConfigurationService.availability(
            keyword_total=sum(item['keyword_counts']['total_count'] for item in resolutions),
            keyword_available=sum(item['keyword_counts']['available_count'] for item in resolutions),
            survey_total=sum(item['survey_counts']['total_count'] for item in resolutions),
            survey_available=sum(item['survey_counts']['available_count'] for item in resolutions))
