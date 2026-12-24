"""Data shared by all rows of one read-only scheduled configuration preview."""
from functools import cached_property


class ScheduledPreviewReads:
    def __init__(self, repository, schedule):
        self.repository = repository
        self.scope = (str(schedule['schedule_id']), str(schedule['institution_id']))
        self.survey_queries = {}

    def load_survey_queries(self, query_ids):
        ids = list(dict.fromkeys(int(value) for value in query_ids if value is not None and value != ''))
        missing = [value for value in ids if value not in self.survey_queries]
        for offset in range(0, len(missing), 250):
            batch = missing[offset:offset + 250]
            marks = ','.join('?' for _ in batch)
            rows = self.repository.fetch_all(
                f'SELECT survey_query_id,query,platform,enabled,institution_id,generated_from '
                f'FROM uic_survey_queries WHERE survey_query_id IN ({marks})', tuple(batch),
            )
            self.survey_queries.update(dict.fromkeys(batch))
            self.survey_queries.update((int(row['survey_query_id']), row) for row in rows)

    def survey_query(self, query_id):
        try:
            key = int(query_id)
        except (TypeError, ValueError):
            return None
        if key not in self.survey_queries:
            self.load_survey_queries((key,))
        return self.survey_queries.get(key)

    @cached_property
    def query_schema_ready(self):
        from .scheduled_execution_service import ScheduledExecutionService

        return ScheduledExecutionService(self.repository).query_schema_ready()

    @cached_property
    def membership_schema_ready(self):
        from .scheduled_query_membership import ScheduledQueryMembershipService

        return ScheduledQueryMembershipService(self.repository).generation_schema_ready()

    @cached_property
    def range_schema_ready(self):
        from .scheduled_range_progress import ScheduledRangeProgress

        return ScheduledRangeProgress(self.repository).ready()

    @cached_property
    def cursors(self):
        rows = self.repository.fetch_all(
            'SELECT * FROM uic_schedule_query_cursors WHERE schedule_id=? AND institution_id=?', self.scope,
        )
        result = {}
        for row in rows:
            result.setdefault((row['platform'], str(row['query_id'])), {})[row['query_version']] = row
        return result

    @cached_property
    def memberships(self):
        rows = self.repository.fetch_all(
            'SELECT * FROM uic_schedule_query_memberships WHERE schedule_id=? AND institution_id=?', self.scope,
        )
        return {(row['platform'], str(row['query_id'])): row for row in rows}

    @cached_property
    def ranges(self):
        rows = self.repository.fetch_all(
            'SELECT * FROM uic_schedule_query_range_state WHERE schedule_id=? AND institution_id=?', self.scope,
        )
        return {(row['platform'], str(row['query_id'])): row for row in rows}

    @cached_property
    def operational_evidence(self):
        from .query_operational_state import PreviewOperationalEvidence

        return PreviewOperationalEvidence(self.repository, self.scope)
