(() => {
  'use strict';

  const clean = value => String(value ?? '').trim();
  const lower = value => clean(value).toLowerCase();
  const defaultId = () => `row-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const uniqueScopes = values => [...new Set((values || []).map(lower).filter(Boolean))];
  const normalizeScopes = (rows, pluralField, legacyField, supportedValues) => (rows || []).map(source => {
    const legacy = lower(source?.[legacyField]);
    const values = Array.isArray(source?.[pluralField])
      ? uniqueScopes(source[pluralField])
      : (legacy === '__all__' ? uniqueScopes(supportedValues) : uniqueScopes([legacy]));
    return {...source, [pluralField]:values};
  });
  const normalizeSearchScopes = (rows, supportedValues) => normalizeScopes(rows, 'engines', 'engine', supportedValues);
  const normalizeSurveyScopes = (rows, supportedValues) => normalizeScopes(rows, 'platforms', 'platform', supportedValues);


  // Split editor state before candidate hydration, rather than hiding mixed rows in the DOM.
  const normalizeRealtimeSurveyGroups = (rows, {moduleCode='',taskMode='realtime',supportedValues=['fofa','hunter','quake','urlscan','community_search','es']}={}) => {
    if(moduleCode!=='phishing_website'||!['realtime','scheduled'].includes(taskMode))return rows;
    const used=new Set((rows || []).map(row=>row.id));
    return (rows || []).flatMap(source=>{
      const platforms=Array.isArray(source.platforms)?uniqueScopes(source.platforms):lower(source.platform)==='__all__'?uniqueScopes(supportedValues):uniqueScopes([source.platform]);
      const groups=platforms.includes('hunter')&&platforms.some(value=>value!=='hunter')?['other','hunter']:[platforms.includes('hunter')?'hunter':source.survey_group || 'other'];
      // Older drafts may contain selected IDs without platform metadata. Hydrate their
      // full original catalogue once before partitioning, so Hunter IDs are not erased.
      const originalCatalog=source.in_scope_queries || [];
      if(groups.length===2&&!source.survey_group_catalog_ready&&(source.queries || []).some(item=>!item.platform&&!originalCatalog.some(candidate=>Number(candidate.survey_query_id)===Number(item.survey_query_id))))return [source.survey_group_pending?source:{...source,survey_group_pending:true}];
      return groups.map((group,index)=>{
        const selected=platforms.filter(value=>(value==='hunter')===(group==='hunter'));
        const catalog=source.in_scope_queries || [],attributed=item=>item.platform || catalog.find(candidate=>Number(candidate.survey_query_id)===Number(item.survey_query_id))?.platform || (platforms.length===1?platforms[0]:'');
        const belongs=item=>attributed(item)?((attributed(item)==='hunter')===(group==='hunter')):group==='other';
        const filter=items=>(items || []).filter(belongs).map(item=>item.platform?item:{...item,platform:attributed(item)});
        const candidateItems=filter(catalog),queries=filter(source.queries);
        const oppositeIds=new Set([...catalog,...(source.queries || [])].filter(item=>attributed(item)&&!belongs(item)).map(item=>Number(item.survey_query_id)));
        let id=source.id;
        if(index){const base=`${source.id}:hunter`;id=base;let suffix=1;while(used.has(id))id=`${base}:${suffix++}`;used.add(id);}
        const next={...source,id,survey_group:group,platforms:selected,platform:selected.length===1?selected[0]:'',queries,
          ...(Array.isArray(source.excluded_survey_query_ids)?{excluded_survey_query_ids:source.excluded_survey_query_ids.filter(id=>!oppositeIds.has(Number(id)))}:{}),
          ...(Array.isArray(source.in_scope_queries)?{in_scope_queries:candidateItems}:{}),
          ...(Array.isArray(source.in_scope_survey_query_ids)?{in_scope_survey_query_ids:source.in_scope_survey_query_ids.filter(id=>!oppositeIds.has(Number(id)))}:{}),
          ...(group==='hunter'?{start_time:String(source.start_time || '').slice(0,10),end_time:String(source.end_time || '').slice(0,10)}:{})};
        delete next.survey_group_pending;
        // Keep already-normalized objects alive while asynchronous candidate requests hold them.
        return JSON.stringify(next)===JSON.stringify(source)?source:next;
      });
    });
  };

  const searchKey = row => [clean(row.org_name), uniqueScopes(row.engines || [row.engine]).sort().join(','), lower(row.keyword_type)].join('\u0000');
  const surveyKey = row => [clean(row.org_name), uniqueScopes(row.platforms || [row.platform]).sort().join(','), clean(row.start_time), clean(row.end_time)].join('\u0000');

  const expandSearchTemplate = ({
    organizations,
    engine,
    engines,
    keywordType,
    availableOrganizations,
    supportedOrganizations,
    existingRows,
    makeId = defaultId,
  }) => {
    const selectedEngines = uniqueScopes(Array.isArray(engines) ? engines : (lower(engine) === '__all__' ? [] : [engine]));
    const available = new Set(availableOrganizations || []);
    const supported = new Set(supportedOrganizations || []);
    const existing = new Set((existingRows || []).map(searchKey));
    const result = {rows: [], skippedDuplicates: [], skippedUnavailable: []};
    for (const orgName of organizations || []) {
      if (!supported.has(orgName)) {
        result.skippedUnavailable.push({org_name: orgName, reason: 'unsupported_mode'});
        continue;
      }
      if (!available.has(orgName)) {
        result.skippedUnavailable.push({org_name: orgName, reason: 'missing_keyword_type'});
        continue;
      }
      const row = {
        id: makeId(),
        org_name: orgName,
        engine: selectedEngines.length === 1 ? selectedEngines[0] : '',
        engines: selectedEngines,
        keyword_type: lower(keywordType),
        keywords: [],
      };
      if (existing.has(searchKey(row))) {
        result.skippedDuplicates.push({org_name: orgName, reason: 'duplicate'});
        continue;
      }
      existing.add(searchKey(row));
      result.rows.push(row);
    }
    return result;
  };

  const expandSurveyTemplate = ({
    organizations,
    platform,
    platforms,
    startTime,
    endTime,
    availableOrganizations,
    supportedOrganizations,
    existingRows,
    makeId = defaultId,
  }) => {
    const selectedPlatforms = uniqueScopes(Array.isArray(platforms) ? platforms : (lower(platform) === '__all__' ? [] : [platform]));
    const available = new Set(availableOrganizations || []);
    const supported = new Set(supportedOrganizations || []);
    const existing = new Set((existingRows || []).map(surveyKey));
    const result = {rows: [], skippedDuplicates: [], skippedUnavailable: []};
    for (const orgName of organizations || []) {
      if (!supported.has(orgName)) {
        result.skippedUnavailable.push({org_name: orgName, reason: 'unsupported_mode'});
        continue;
      }
      if (!available.has(orgName)) {
        result.skippedUnavailable.push({org_name: orgName, reason: 'missing_platform_queries'});
        continue;
      }
      const row = {
        id: makeId(),
        org_name: orgName,
        platform: selectedPlatforms.length === 1 ? selectedPlatforms[0] : '',
        platforms: selectedPlatforms,
        start_time: clean(startTime),
        end_time: clean(endTime),
        queries: [],
      };
      if (existing.has(surveyKey(row))) {
        result.skippedDuplicates.push({org_name: orgName, reason: 'duplicate'});
        continue;
      }
      existing.add(surveyKey(row));
      result.rows.push(row);
    }
    return result;
  };

  const api = {
    normalizeRealtimeSurveyGroups,
    normalizeSurveyGroups:normalizeRealtimeSurveyGroups,
    searchKey,
    surveyKey,
    normalizeSearchScopes,
    normalizeSurveyScopes,
    expandSearchTemplate,
    expandSurveyTemplate,
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window !== 'undefined') window.UICTaskRows = api;
})();
