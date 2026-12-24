(() => {
  'use strict';

  const summarizeTaskParameters = parameters => {
    const organizations = parameters?.organization_tasks || [];
    const keywordKeys = new Set(), surveyKeys = new Set();
    let keywordExecutionCount = 0, surveyExecutionCount = 0, secondaryTaskCount = 0;
    organizations.forEach(org => {
      const engines = new Set(), platforms = new Set();
      (org.search_tasks || []).forEach(task => {
        if (task.engine) engines.add(String(task.engine).toLowerCase());
        const groups = task.keyword_groups || (task.keyword_type ? [{keyword_type:task.keyword_type, keywords:task.keywords || []}] : []);
        groups.forEach(group => (group.keywords || []).forEach(keyword => {
          keywordExecutionCount += 1;
          keywordKeys.add(keyword?.keyword_id != null ? `id:${keyword.keyword_id}` : `value:${org.org_name || ''}:${keyword?.value || keyword?.keyword || keyword}`);
        }));
      });
      (org.survey_tasks || []).forEach(task => {
        if (task.platform) platforms.add(String(task.platform).toLowerCase());
        const batches = task.query_batches || [{queries:task.queries || []}];
        batches.forEach(batch => (batch.queries || []).forEach(query => {
          surveyExecutionCount += 1;
          surveyKeys.add(query?.survey_query_id != null ? `id:${query.survey_query_id}` : `value:${org.org_name || ''}:${query?.value || query?.query || query}`);
        }));
      });
      secondaryTaskCount += engines.size + platforms.size;
    });
    return {
      organization_count: organizations.length,
      unique_keyword_count: keywordKeys.size,
      keyword_execution_count: keywordExecutionCount,
      unique_survey_query_count: surveyKeys.size,
      survey_query_execution_count: surveyExecutionCount,
      primary_task_count: organizations.length,
      secondary_task_count: secondaryTaskCount,
    };
  };

  const api = {summarizeTaskParameters};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window !== 'undefined') window.UICTaskRecordSummary = api;
})();
