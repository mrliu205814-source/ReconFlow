(() => {
  'use strict';
  const surveyWizard = globalThis.UICSurveyQueryWizard || (typeof require === 'function' ? require('./survey_query_wizard.js') : {});
  const surveyPlatforms = globalThis.UICSurveyPlatforms || surveyWizard.platforms || {};

  const pageJump = () => globalThis.UICConfigPagination || (typeof window !== 'undefined' && window.UICConfigPagination) || (typeof require === 'function' ? require('./config_pagination.js') : null);

  const ENGINES = ['baidu', 'so360', 'bing', 'google', 'sogou'];
  const PLATFORMS = ['fofa', 'hunter', 'quake', 'urlscan', 'community_search', 'es'];
  const taskGroupLabels = {search:'引擎任务',other:'其他测绘',hunter:'Hunter 测绘',ds:'DS 测绘'};
  const surveyGroupKind = platform => ['hunter','ds'].includes(platform) ? platform : 'other';
  const SOURCE_CODE_METHODS = [
    {value:'external_api', label:'外部采集'},
    {value:'internal_manual', label:'站内采集'},
    {value:'cloud_google', label:'云端', engine:'google'},
  ];
  const CREDENTIAL_METHODS = [
    {value:'credential_leakage_api', label:'Credential Leakage'},
  ];
  const DARK_WEB_METHODS = [
    {value:'darkweb_api', label:'DarkWeb'},
    {value:'telegram_api', label:'Telegram'},
  ];
  const taskOptionValue = label => String(label || '').trim().toLocaleLowerCase();
  const CLOUD_DRIVE_PLATFORMS = ['百度网盘','天翼云盘','阿里云盘','115网盘','迅雷云盘','腾讯微盘','夸克网盘','移动云盘','蓝奏网盘']
    .map(label => ({value:taskOptionValue(label), label}));
  const DOCUMENT_LIBRARY_PLATFORMS = ['金融文库','31文库','安全文库','H3C文档','查字典范文','经管之家','文档大全','悟道方案网','七彩学科网','语雀','CSDN','OALib','KUPDF','人人文库','原创力文档','百度文库','道客巴巴','免费范文网','360文库','金锄头文库','豆丁网','蚂蚁文库','未来智库','稀土掘金','七七文库','文库吧','悟空智库','帮帮文库','腾讯文库','文档猫','万方数据','OFweek','第一范文网','三个皮匠报告','WDFXW文档分享网','筑龙网','夸克文档','免费文档','亿佰文档','博客园']
    .map(label => ({value:taskOptionValue(label), label, engine:label}));
  const ALL_SCOPE = '__all__';
  const ALL_ORGANIZATIONS = '__all_selected__';
  const RECENT_INSTITUTIONS_STORAGE_KEY = 'uic_recent_task_institutions_v1';
  const LAST_INSTITUTION_SELECTION_STORAGE_KEY = 'uic_last_task_institution_selection_v1';
  const LEGACY_DRAFT_KEY = 'uic_realtime_task_draft_v3';
  const PRECREATED_CONTENT_EDIT_ROUTE_KEY = 'uic_precreated_content_edit_route_v1';
  const DEFAULT_TASK_PRIORITY = 1;
  const institutionSearch = typeof require==='function'&&typeof module!=='undefined'&&module.exports?require('./institution_search.js'):globalThis.UICInstitutionSearch;
  const makeId = () => `row-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const dateOnly = value => String(value || '').slice(0, 10);
  const scheduledHunterDateOnly = value => {
    const text=String(value || '');
    if(!/[Tt ]\d{2}:\d{2}.*(?:[Zz]|[+-]\d{2}:?\d{2})$/.test(text))return dateOnly(text);
    const date=new Date(text);
    return Number.isNaN(date.getTime())?dateOnly(text):new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(date);
  };
  const previousDate = value => { const date=new Date(`${dateOnly(value)}T00:00:00`);date.setDate(date.getDate()-1);return `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`; };
  const uniqueNumbers = values => [...new Set((values || []).map(Number).filter(Number.isInteger))];
  const uniqueNames = values => [...new Set((values || []).map(value=>String(value || '').trim().toLowerCase()).filter(Boolean))];
  const institutionName = item => String(typeof item === 'string' ? item : (item?.org_name || item?.name || item?.value || item?.label || '')).trim();
  const institutionToken = item => String(typeof item === 'string' ? item : (item?.institution_id || item?.org_id || institutionName(item))).trim();
  const institutionLabel = item => {
    if (typeof item === 'string' || !item?.institution_id) return institutionName(item);
    const scope=item.customer_scope || item.profile?.customer_scope || '';
    const label=({domestic:'国内客户',international:'国际客户'})[scope] || scope;
    return `${institutionName(item)}${label ? ` · ${label}` : ''} · OPS ID: ${item.ops_tenant_id || '未提供'} · 机构 ID: ${item.institution_id}`;
  };
  const taskInstitutionLabel = item => item && typeof item==='object'
    ? `${institutionName(item)} · OPS ID: ${String(item.ops_tenant_id ?? '').trim() || '未提供'}`
    : institutionName(item);
  const normalizeInstitutionName = value => institutionName(value).normalize('NFKC').replace(/[\s\u3000]+/g, '').toLocaleLowerCase();
  const institutionRank = (name, selectedIndex, recentIndex) => {
    const indexFor = index => {
      if (typeof index === 'number') return index;
      if (index instanceof Map) return index.get(normalizeInstitutionName(name));
      if (Array.isArray(index)) return index.map(normalizeInstitutionName).indexOf(normalizeInstitutionName(name));
      return -1;
    };
    const selected = indexFor(selectedIndex);
    if (selected >= 0) return selected;
    const recent = indexFor(recentIndex);
    return recent >= 0 ? 100000 + recent : 200000;
  };
  const filterInstitutionCandidates = (items = [], query = '') => {
    const needle = String(query || '').trim().normalize('NFKC').toLocaleLowerCase();
    return (items || []).filter(item => item && (needle
      ? institutionSearch.matchesInstitutionRecord(item, needle)
      : item.enabled !== false));
  };
  const rankInstitutionCandidates = (items = [], selectedNames = [], recentNames = []) => {
    const toIndex = names => new Map((names || []).map(institutionToken).filter(Boolean).map(normalizeInstitutionName).map((name, index) => [name, index]));
    const selectedIndex = toIndex(selectedNames), recentIndex = toIndex(recentNames);
    return [...(items || [])].map((item, index) => ({item, index, name:institutionName(item)})).sort((left, right) => {
      const availability = Number(left.item?.enabled === false) - Number(right.item?.enabled === false);
      const difference = institutionRank(institutionToken(left.item), selectedIndex, recentIndex) - institutionRank(institutionToken(right.item), selectedIndex, recentIndex);
      return availability || difference || left.name.localeCompare(right.name, 'zh-Hans-CN') || left.index - right.index;
    }).map(entry => entry.item);
  };
  const readRecentInstitutions = (storage = globalThis.localStorage) => {
    try {
      const value = JSON.parse(storage?.getItem?.(RECENT_INSTITUTIONS_STORAGE_KEY) || '[]');
      if (!Array.isArray(value)) return [];
      const seen = new Set();
      return value.map(institutionName).filter(name => {
        const key = normalizeInstitutionName(name);
        if (!key || seen.has(key)) return false;
        seen.add(key); return true;
      }).slice(0, 20);
    } catch (_) { return []; }
  };
  const rememberRecentInstitutions = (storage = globalThis.localStorage, names = [], validNames) => {
    const available = validNames === undefined || validNames === null ? null : new Map((validNames || []).map(institutionName).filter(Boolean).map(name => [normalizeInstitutionName(name), name]));
    const seen = new Set();
    const normalize = value => {
      const name = institutionName(value), key = normalizeInstitutionName(name);
      if (!key || seen.has(key) || (available && !available.has(key))) return null;
      seen.add(key); return available?.get(key) || name;
    };
    const recent = [...(names || []), ...readRecentInstitutions(storage)].map(normalize).filter(Boolean).slice(0, 20);
    try { storage?.setItem?.(RECENT_INSTITUTIONS_STORAGE_KEY, JSON.stringify(recent)); } catch (_) {}
    return recent;
  };
  const taskInstitutionId = item => String(item?.institution_id || item?.org_id || '').trim();
  const rememberLastInstitutionSelection = (storage = globalThis.localStorage, items = []) => {
    const ids = [...new Set((items || []).map(taskInstitutionId).filter(Boolean))];
    try { storage?.setItem?.(LAST_INSTITUTION_SELECTION_STORAGE_KEY, JSON.stringify(ids)); } catch (_) {}
    return ids;
  };
  const readLastInstitutionSelection = (storage = globalThis.localStorage, organizations = []) => {
    try {
      const ids = JSON.parse(storage?.getItem?.(LAST_INSTITUTION_SELECTION_STORAGE_KEY) || '[]');
      if (!Array.isArray(ids)) return [];
      const available = new Map(filterInstitutionCandidates(organizations).map(item => [taskInstitutionId(item), item]).filter(([id]) => id));
      return [...new Set(ids.map(value => String(value || '').trim()).filter(Boolean))]
        .map(id => available.get(id))
        .filter(Boolean);
    } catch (_) { return []; }
  };
  const organizationOptionPlan = ({names=[], value='', allValue=ALL_ORGANIZATIONS, expanded=false} = {}) => {
    const labels = new Map((names || []).map(item=>[institutionToken(item),taskInstitutionLabel(item)]));
    const available = [...labels.keys()].filter(Boolean);
    if (!available.length) return [{value:'',label:'自动匹配数据库归属',selected:true}];
    const options = [];
    if (available.length > 1) options.push({value:allValue,label:'全部已选机构（批量展开）',selected:value===allValue});
    const visible = expanded ? available : available.filter(name => name === value);
    visible.forEach(name => options.push({value:name,label:labels.get(name),selected:name===value}));
    if (available.length === 1 && !visible.length) options.push({value:available[0],label:labels.get(available[0]),selected:true});
    return options;
  };
  const normalizeRowsForSelectedOrganizations = ({selectedNames = [], searchRows = [], surveyRows = []} = {}) => {
    const selected = [...new Map((selectedNames || []).map(institutionToken).filter(Boolean).map(name => [normalizeInstitutionName(name), name])).values()];
    const normalizeRow = row => {
      const current = institutionName(row?.institution_id || row?.org_name);
      if(row?.institution_id)return {...row,org_name:String(row.institution_id)};
      if(!current || current===ALL_ORGANIZATIONS || row.institution_scope==='selected')return {...row,org_name:selected.length===1?selected[0]:(selected.length?ALL_ORGANIZATIONS:''),institution_scope:'selected'};
      return {...row, org_name:current};
    };
    return {searchRows:(searchRows || []).map(normalizeRow), surveyRows:(surveyRows || []).map(normalizeRow)};
  };
  const engineValues = row => uniqueNames(row?.engines || (row?.engine === ALL_SCOPE ? ENGINES : [row?.engine]));
  const platformValues = row => uniqueNames(row?.platforms || (row?.platform === ALL_SCOPE ? PLATFORMS : [row?.platform]));
  const formatInvalidTaskReferences = (records = [], {scheduledTask=null,organizations=[]} = {}) => {
    const groups=new Map();
    for(const record of records){
      const key=JSON.stringify([record.kind,String(record.institutionId||''),record.moduleCode||'',String(record.id)]);
      if(!groups.has(key))groups.set(key,{...record,scopes:[]});
      const group=groups.get(key);group.scopes=[...new Set([...group.scopes,...(record.scopes||[])])];
    }
    const labels={baidu:'百度',so360:'360搜索',bing:'必应',google:'Google',sogou:'搜狗',...surveyPlatforms.labels};
    return [...groups.values()].map(record=>{
      const org=organizations.find(item=>String(item.institution_id||item.org_id||'')===String(record.institutionId||''));
      const orgLabel=org?.org_name||org?.name||record.institutionId||'';
      const references=record.kind==='keyword'&&String(scheduledTask?.institution_id||'')===String(record.institutionId||'')?scheduledTask?.reference_snapshot?.keywords||[]:[];
      const frozen=references.find(item=>String(item.keyword_id)===String(record.id)&&item.module_code===record.moduleCode);
      const value=String(frozen?.keyword||record.value||'');
      const fallback=/^(?:关键字|关键词|测绘语句)\s*#\s*\d+$/.test(value);
      const kind=record.kind==='keyword'?'关键词':'测绘语句';
      const scope=record.scopes.map(item=>labels[item]||item).join('、');
      return `${orgLabel?`${orgLabel}：`:''}${kind}${value&&!fallback?`「${value}」`:''} #${record.id}${scope?`（${scope}）`:''}`;
    });
  };
  const optionValues = options => (options || []).map(item => item.value);
  const defaultTaskOptions = () => ({
    search:true, survey:false, showGenericControls:true,
    searchLabel:'搜索引擎参数', surveyLabel:'测绘语句参数',
    optionLabel:'搜索引擎', optionValues:ENGINES.map(value => ({value, label:value, engine:value})),
    defaultValues:[...ENGINES],
  });
  const taskModuleTaskOptions = (moduleCode, {coreMode=false,moduleMode=false} = {}) => {
    const base = defaultTaskOptions();
    const definitions = {
      phishing_website: {...base, survey:true},
      asset_leak_source_code: {
        ...base, survey:false, searchLabel:'采集方式参数', optionLabel:'采集方式',
        optionValues:SOURCE_CODE_METHODS, defaultValues:optionValues(SOURCE_CODE_METHODS),
      },
      credential_leak: {
        ...base, survey:false, searchLabel:'采集方式参数', optionLabel:'采集方式',
        optionValues:CREDENTIAL_METHODS, defaultValues:optionValues(CREDENTIAL_METHODS),
      },
      dark_web_threat: {
        ...base, survey:false, searchLabel:'采集方式参数', optionLabel:'采集方式',
        optionValues:DARK_WEB_METHODS, defaultValues:optionValues(DARK_WEB_METHODS),
      },
      asset_leak_cloud_drive: {
        ...base, survey:false, searchLabel:'网盘平台参数', optionLabel:'网盘平台',
        optionValues:CLOUD_DRIVE_PLATFORMS, defaultValues:optionValues(CLOUD_DRIVE_PLATFORMS),
      },
      asset_leak_document_library: {
        ...base, survey:false, searchLabel:'文库平台参数', optionLabel:'文库平台',
        optionValues:DOCUMENT_LIBRARY_PLATFORMS, defaultValues:optionValues(DOCUMENT_LIBRARY_PLATFORMS),
      },
    };
    const options=definitions[String(moduleCode || '').trim().toLowerCase()] || base;
    if(moduleMode&&moduleCode==='asset_leak_source_code')return {...base,optionValues:[{value:'google',label:'Google',engine:'google'}],defaultValues:['google']};
    return coreMode && moduleCode!=='asset_leak_document_library'?{...options,searchLabel:base.searchLabel,optionLabel:base.optionLabel,optionValues:base.optionValues,defaultValues:base.defaultValues}:options;
  };
  const taskOptionExecutionEngines = (moduleCode, values = []) => {
    const options = new Map(taskModuleTaskOptions(moduleCode).optionValues.map(item => [String(item.value).toLowerCase(), item]));
    return uniqueNames(values.map(value => options.get(String(value || '').toLowerCase())?.engine).filter(Boolean));
  };
  const pickerItemKey = item => {
    const value = ['id', 'keyword_id', 'survey_query_id'].map(field => item?.[field]).find(candidate => candidate !== undefined && candidate !== null);
    return value === undefined ? undefined : String(value);
  };
  const pickerSummary = ({all = false, count = 0, total = 0} = {}) => all ? `已选择全部 ${total} 项` : (count ? `已选择 ${count} 项` : '请选择');
  const defaultSelectedOrganizations = (draftOrganizations = [], organizations = [], lastSelection = []) => {
    const available = new Map(filterInstitutionCandidates(organizations).map(item => [taskInstitutionId(item), item]));
    const selected = Array.isArray(draftOrganizations) && draftOrganizations.length ? draftOrganizations : (lastSelection || []);
    return selected.map(item => {
      const current = available.get(taskInstitutionId(item));
      return current ? {...item, ...current} : null;
    }).filter(item => item && taskInstitutionId(item) && String(item.org_name || item.name || '').trim());
  };
  const scopePickerSummary = (row = {}, state = {}, exclusionField = '') => {
    const exclusions = uniqueNumbers(row?.[exclusionField] || []);
    if (!row.picker_initialized && !exclusions.length) return '全部（默认全跑）';
    return pickerSummary(state);
  };
  const specificScopePresentation = (organizations = [], row = {}, state = {}, exclusionField = '') => ({
    disabled:!(organizations || []).length,
    summary:(organizations || []).length ? scopePickerSummary(row,state,exclusionField) : '请先选择机构',
  });
  const ensureTaskConditionRows = (organizations = [], searchRows = [], surveyRows = [], createSearch = () => ({}), createSurvey = () => ({}), preserveEmptySearchRows = false) => ({
    searchRows:(searchRows || []).length || preserveEmptySearchRows ? searchRows : [createSearch()],
    surveyRows:(surveyRows || []).length ? surveyRows : [createSurvey()],
  });
  const prepareTaskConditionRows = ({organizations = [], selectedNames = [], searchRows = [], surveyRows = [], createSearch = () => ({}), createSurvey = () => ({}), preserveEmptySearchRows = false} = {}) => {
    const ensured = ensureTaskConditionRows(organizations, searchRows, surveyRows, createSearch, createSurvey, preserveEmptySearchRows);
    return normalizeRowsForSelectedOrganizations({selectedNames, searchRows:ensured.searchRows, surveyRows:ensured.surveyRows.filter(Boolean)});
  };
  const pickerSelectionState = (scopeItems = [], selectedItems = []) => {
    const scopeKeys = new Set((scopeItems || []).map(pickerItemKey).filter(value => value !== undefined));
    const selectedKeys = new Set((selectedItems || []).map(pickerItemKey).filter(value => value !== undefined));
    const total = scopeKeys.size;
    const count = total ? [...selectedKeys].filter(key => scopeKeys.has(key)).length : selectedKeys.size;
    const all = total > 0 && count === total;
    const partial = count > 0 && !all;
    return {all, partial, count, total, summary:pickerSummary({all, count, total})};
  };
  const scheduleStartInput = value => {
    const raw=String(value || '').trim();
    if(!/(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw))return raw.replace(' ','T');
    const date=new Date(raw);if(Number.isNaN(date.getTime()))return '';
    const parts=Object.fromEntries(new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}).formatToParts(date).map(part=>[part.type,part.value]));
    const milliseconds=date.getUTCMilliseconds();
    const seconds=parts.second!=='00'||milliseconds?`:${parts.second}${milliseconds?'.'+String(milliseconds).padStart(3,'0').replace(/0+$/,''):''}`:'';
    return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}${seconds}`;
  };
  const isCalendarBoundary = value => /^\d{4}-\d{2}-\d{2}(?:T00:00(?::00(?:\.0+)?)?)?$/.test(value);
  const dsCalendarDates = range => {
    const start = scheduleStartInput(range.start_time), end = scheduleStartInput(range.end_time);
    return {start_time:dateOnly(start),end_time:isCalendarBoundary(end)?previousDate(end):dateOnly(end)};
  };
  const dsTimestampRange = ({start_time,end_time}) => {
    const followingDay=new Date(end_time+'T00:00:00Z');
    if(end_time)followingDay.setUTCDate(followingDay.getUTCDate()+1);
    return {start_time:start_time?start_time+'T00:00:00+08:00':'',
      end_time:end_time&&Number.isFinite(followingDay.getTime())?followingDay.toISOString().slice(0,10)+'T00:00:00+08:00':''};
  };
  const syncDsSurveyRange = (range, source, target) => {
    const dates=source==='hunter'?{start_time:dateOnly(range.start_time),end_time:dateOnly(range.end_time)}:dsCalendarDates(range);
    return {...range,...(target==='hunter'?dates:dsTimestampRange(dates))};
  };
  const normalizeTaskName = value => {
    const name = String(value ?? '').trim();
    if ([...name].length > 200) throw new Error('任务名称最多 200 个字符');
    return name;
  };
  const taskDraftKey = (moduleCode, taskMode = 'realtime') => `uic_task_draft_v4:${taskMode}:${moduleCode || 'unknown'}`;
  // Persist selection references, never the server's full candidate provenance.
  // Keep catalog identities so restoring a dynamic row cannot select new records.
  const draftFields=(value,fields)=>Object.fromEntries(fields.filter(key=>value?.[key]!==undefined).map(key=>[key,value[key]]));
  const compactDraftCandidate=item=>{
    const result=draftFields(item,['keyword_id','survey_query_id','platform','institution_id','org_name']);
    if(item?.keyword_id==null&&item?.survey_query_id==null)Object.assign(result,draftFields(item,['value','label','keyword_type']));
    return result;
  };
  const compactDraftRow=row=>{
    const result=draftFields(row,['id','institution_id','institution_scope','org_name','keyword_type','engine','engines','platform','platforms','policy_platforms','survey_group','survey_group_pending','survey_group_catalog_ready','scope_mode','picker_initialized','scope_revision','in_scope_keyword_ids','excluded_keyword_ids','in_scope_survey_query_ids','excluded_survey_query_ids','start_time','end_time','time','time_mode','timezone','shared_configuration_stale','layout_load_error']);
    for(const key of ['keywords','queries','in_scope_keywords','in_scope_queries'])if(Array.isArray(row?.[key]))result[key]=row[key].map(compactDraftCandidate);
    return result;
  };
  const compactDraftOrganizations=items=>(items || []).map(item=>draftFields(item,['institution_id','org_name','name']));
  const compactDraftContext=context=>context?{...draftFields(context,['kind','schedule_id','institution_id','institution_name','module_code','module_codes','row_version','intent','origin','timing_ready','content_ready','lifecycle_stage','organization_resolution','schedule_kind','schedule_config','first_start_at','max_runs','interval_minutes','interval_hours','interval_days','cron_expression','source_scheduled_group']),organizations:compactDraftOrganizations(context.organizations)}:context;
  const compactTaskDraft=(draft={})=>{
    const result=draftFields(draft,['priority','max_results','task_name','scheduleDraft','contentBinding','coreExecutionLimit','surveyGenerationDismissals']);
    result.organizations=compactDraftOrganizations(draft.organizations);
    for(const key of ['searchRows','surveyRows'])if(Array.isArray(draft[key]))result[key]=draft[key].map(compactDraftRow);
    if(draft.layoutMeta){
      result.layoutMeta={...draft.layoutMeta,removedKinds:Object.fromEntries(Object.entries(draft.layoutMeta.removedKinds || {}).map(([key,items])=>[key,items.map(item=>({index:item.index,row:compactDraftRow(item.row)}))]))};
    }
    for(const key of ['editContext','precreatedContentEditContext'])if(draft[key])result[key]=compactDraftContext(draft[key]);
    return result;
  };
  const persistTaskDraft=(storage,key,draft,onError=()=>{})=>{
    try{storage.setItem(key,JSON.stringify(compactTaskDraft(draft)));return true;}
    catch(error){onError(error);return false;}
  };
  const compactStoredTaskDrafts=storage=>{
    // Replace only valid task drafts, in place; never clear unrelated storage or
    // remove an old draft before a replacement has been successfully written.
    try{for(let index=0;index<storage.length;index++){
      const key=storage.key(index);if(!key?.startsWith('uic_task_draft_v4:')&&key!==LEGACY_DRAFT_KEY)continue;
      try{const raw=storage.getItem(key),draft=JSON.parse(raw);if(!draft||!Array.isArray(draft.organizations)||!['searchRows','surveyRows'].some(field=>Array.isArray(draft[field])))continue;
        const compact=JSON.stringify(compactTaskDraft(draft));if(compact.length<raw.length)storage.setItem(key,compact);
      }catch(_){}
    }}catch(_){}
  };
  const clearTaskDrafts = (storage = sessionStorage) => {
    for(let index=storage.length-1;index>=0;index--){
      const key=storage.key(index);
      if(key===LEGACY_DRAFT_KEY||key?.startsWith('uic_task_draft_v4:'))storage.removeItem(key);
    }
  };
  const scheduleEditKey = moduleCode => `uic_schedule_edit_v2:${moduleCode || 'unknown'}`;
  const precreatedContentEditKey = moduleCode => `uic_precreated_content_edit_v1:${moduleCode || 'unknown'}`;
  const precreatedContentEditRouteKey = () => PRECREATED_CONTENT_EDIT_ROUTE_KEY;
  const clearTaskEditorState = (moduleCode, taskMode = 'realtime', storage = sessionStorage) => {
    storage.removeItem(taskDraftKey(moduleCode, taskMode));
    if (taskMode === 'scheduled') storage.removeItem(scheduleEditKey(moduleCode));
  };
  const buildPrecreatedContentEditContext = ({task = {}, intent = {}, institution = {}} = {}) => {
    if(task.schedule_id&&intent.source_schedule_id&&String(task.schedule_id)!==String(intent.source_schedule_id))throw new Error('预创建任务内容编辑返回的任务标识不一致');
    const moduleCode = String(task.module_code || (task.module_codes || [])[0] || intent.module_code || '').trim();
    const scheduleId = String(task.schedule_id || intent.source_schedule_id || '').trim();
    const institutionId = String(task.institution_id || institution.institution_id || '').trim();
    const institutionName = String(institution.org_name || institution.name || (intent.org_names || [])[0] || intent.org_name || '').trim();
    return {
      kind:'precreated_content', schedule_id:scheduleId, institution_id:institutionId, ...(task.uic_id?{uic_id:task.uic_id}:{}),
      institution_name:institutionName, module_code:moduleCode, module_codes:moduleCode ? [moduleCode] : [],
      row_version:Number(task.row_version || intent.source_schedule_version || 0),
      intent:{...intent, module_code:moduleCode, source_schedule_id:scheduleId, source_schedule_version:Number(task.row_version || intent.source_schedule_version || 0)},
      origin:{institution_id:institutionId, org_name:institutionName, tab:'schedule'},
      timing_ready:Boolean(task.timing_ready), content_ready:Boolean(task.content_ready), lifecycle_stage:task.lifecycle_stage || 'precreated',
    };
  };
  const precreatedIdentityError = (route = {}, context = {}) => {
    if (!context || context.kind !== 'precreated_content' || !context.schedule_id || !context.module_code) return 'invalid_context';
    if (!route || !route.schedule_id || !route.module_code) return 'invalid_route';
    if (String(route.module_code) !== String(context.module_code)) return 'module_mismatch';
    if (String(route.schedule_id) !== String(context.schedule_id)) return 'schedule_mismatch';
    return '';
  };
  const readPrecreatedContentEditState = (storage = sessionStorage) => {
    const rawRoute = storage.getItem(PRECREATED_CONTENT_EDIT_ROUTE_KEY);
    if (!rawRoute) return {route:null,context:null,error:''};
    let route;
    try { route=JSON.parse(rawRoute); } catch (_) { return {route:null,context:null,error:'malformed_route'}; }
    if (!route || typeof route !== 'object' || Array.isArray(route) || !route.module_code || !route.schedule_id) return {route,context:null,error:'invalid_route'};
    const rawContext = storage.getItem(precreatedContentEditKey(route.module_code));
    if (!rawContext) return {route,context:null,error:'missing_context'};
    let context;
    try { context=JSON.parse(rawContext); } catch (_) { return {route,context:null,error:'malformed_context'}; }
    return {route,context,error:precreatedIdentityError(route,context)};
  };
  const readPrecreatedContentEditContext = (moduleCode = '', storage = sessionStorage) => {
    const normalizedModuleCode=String(moduleCode || '').trim();
    if(!normalizedModuleCode)return {context:null,error:''};
    const rawContext=storage.getItem(precreatedContentEditKey(normalizedModuleCode));
    if(!rawContext)return {context:null,error:''};
    let context;
    try { context=JSON.parse(rawContext); } catch (_) { return {context:null,error:'malformed_context'}; }
    if(!context || context.kind!=='precreated_content' || !context.schedule_id || !context.module_code)return {context,error:'invalid_context'};
    if(String(context.module_code)!==normalizedModuleCode)return {context,error:'module_mismatch'};
    return {context,error:''};
  };
  const resolvePrecreatedContentEditNavigation = (route = {}, context = {}, taskTab = 'realtime', selectModule = () => false) => {
    const identityError=precreatedIdentityError(route,context);
    if (identityError) return {taskTab,active:false,error:identityError};
    if (!selectModule(context.module_code)) return {taskTab,active:false,error:'module_unavailable'};
    return {taskTab:'scheduled',active:true,error:''};
  };
  const consumePrecreatedContentEditNavigation = ({route = null,context = null,error = ''} = {}, taskTab = 'realtime', selectModule = () => false, storage = sessionStorage) => {
    if(error)return {taskTab,active:false,error};
    if(!route)return {taskTab,active:false,error:''};
    const navigation=resolvePrecreatedContentEditNavigation(route,context,taskTab,selectModule);
    if(navigation.active)storage.removeItem(PRECREATED_CONTENT_EDIT_ROUTE_KEY);
    return navigation;
  };
  const precreatedEditorLock = (context = null, {taskMode = 'realtime', activeModuleCode = ''} = {}) => {
    const active = Boolean(context?.kind === 'precreated_content' && context.schedule_id && taskMode === 'scheduled' && context.module_code === activeModuleCode);
    return {active,lockInstitution:active,lockModule:active};
  };
  const clearPrecreatedContentEditorState = (context = {}, storage = sessionStorage) => {
    const moduleCode = context.module_code || '';
    storage.removeItem(precreatedContentEditKey(moduleCode));
    storage.removeItem(taskDraftKey(moduleCode, 'scheduled'));
    let route = null;
    try { route = JSON.parse(storage.getItem(PRECREATED_CONTENT_EDIT_ROUTE_KEY) || 'null'); } catch (_) {}
    if (!route || (route.module_code === moduleCode && String(route.schedule_id) === String(context.schedule_id))) storage.removeItem(PRECREATED_CONTENT_EDIT_ROUTE_KEY);
  };
  const recoverPrecreatedContentEdit = ({route = null,context = null,module_code:scopedModuleCode = ''} = {}, storage = sessionStorage) => {
    const moduleCode=route?.module_code || scopedModuleCode || context?.module_code || '';
    storage.removeItem(PRECREATED_CONTENT_EDIT_ROUTE_KEY);
    if(moduleCode)storage.removeItem(precreatedContentEditKey(moduleCode));
    return {taskTab:'realtime'};
  };
  const savePrecreatedContent = async ({context, intent, api, storage = sessionStorage, isActive = () => true}) => {
    const matchesCurrentContext = () => {
      const current=readPrecreatedContentEditContext(context?.module_code,storage);
      return {current,matches:!current.error && current.context && String(current.context.schedule_id)===String(context?.schedule_id) && String(current.context.module_code)===String(context?.module_code)};
    };
    const before=matchesCurrentContext();
    if(!before.matches) {
      const current=before.current;
      const error=new Error(`预创建任务编辑上下文与当前任务不一致：${current.error || 'identity_mismatch'}`);error.code='PRECREATED_EDIT_CONTEXT_MISMATCH';throw error;
    }
    const response = await api(`/api/uic/scheduled-tasks/${encodeURIComponent(context.schedule_id)}/content`, {method:'PATCH',body:{intent,expected_version:context.row_version}});
    if(!isActive()){const error=new Error('任务编辑会话已结束');error.code='STALE_SESSION';throw error;}
    const after=matchesCurrentContext();
    if(!after.matches) {
      const error=new Error(`预创建任务编辑上下文与当前任务不一致：${after.current.error || 'identity_mismatch'}`);error.code='PRECREATED_EDIT_CONTEXT_MISMATCH';throw error;
    }
    const task = response?.scheduled_task;
    if (!task || String(task.schedule_id) !== String(context.schedule_id)) throw new Error('预创建任务内容更新结果与当前编辑任务不一致');
    const promoted = task.lifecycle_stage === 'formal';
    if (promoted) {
      clearPrecreatedContentEditorState(context, storage);
      return {task,promoted:true,context:null};
    }
    const nextContext = {
      ...context, row_version:Number(task.row_version), lifecycle_stage:task.lifecycle_stage || 'precreated',
      timing_ready:Boolean(task.timing_ready), content_ready:Boolean(task.content_ready),
      intent:{...intent, source_schedule_id:context.schedule_id, source_schedule_version:Number(task.row_version)},
    };
    storage.setItem(precreatedContentEditKey(context.module_code), JSON.stringify(nextContext));
    return {task,promoted:false,context:nextContext};
  };
  const cancelPrecreatedContentEdit = (context = {}, storage = sessionStorage) => {
    clearPrecreatedContentEditorState(context, storage);
    return context.origin || {institution_id:context.institution_id || '',org_name:context.institution_name || '',tab:'schedule'};
  };
  const resolveInstitutionReturnTarget = (target = {}, institutions = []) => {
    const byId=target.institution_id ? institutions.find(item=>String(item.institution_id)===String(target.institution_id)) : null;
    const names=!target.institution_id&&target.org_name ? institutions.filter(item=>item.org_name===target.org_name) : [];
    const resolved=byId || (names.length===1 ? names[0] : null);
    return {institutionId:resolved?.institution_id || '',orgName:resolved?.org_name || target.org_name || '',tab:target.tab||'schedule'};
  };
  const normalizeSearchRows = (rows = [], moduleCode = '') => {
    const normalized = [], byKey = new Map();
    (rows || []).forEach(source => {
      const row = {...source, keyword_type:moduleCode || source.keyword_type || ''};
      row.engines = engineValues(row);
      const token=row.institution_id || row.org_name;
      const mode=row.scope_mode || ((row.keywords || []).length?'fixed':row.picker_initialized?'empty':'dynamic');
      const scopeKey=JSON.stringify([mode,!(row.keywords || []).length,[...(row.excluded_keyword_ids || [])].sort((a,b)=>a-b),row.start_time || '',row.end_time || '']);
      const key = token && row.engines.length && row.keyword_type ? `${token}\u0000${[...row.engines].sort().join(',')}\u0000${String(row.keyword_type).toLowerCase()}\u0000${scopeKey}` : '';
      if (!key || !byKey.has(key)) {
        row.keywords = [...(row.keywords || [])];
        row.in_scope_keyword_ids = uniqueNumbers(row.in_scope_keyword_ids || []);
        row.excluded_keyword_ids = uniqueNumbers(row.excluded_keyword_ids || []);
        normalized.push(row); if (key) byKey.set(key, row); return;
      }
      const target = byKey.get(key);
      target.keywords = [...new Map([...(target.keywords || []), ...(row.keywords || [])].map(item => [Number(item.keyword_id), item])).values()];
      target.in_scope_keyword_ids = uniqueNumbers([...(target.in_scope_keyword_ids || []), ...(row.in_scope_keyword_ids || [])]);
      if(target.in_scope_keywords || row.in_scope_keywords)target.in_scope_keywords=dedupeCandidates([...(target.in_scope_keywords || []),...(row.in_scope_keywords || [])],'keyword_id');
      const selected = new Set(uniqueNumbers(target.keywords.map(item => item.keyword_id)));
      target.excluded_keyword_ids = uniqueNumbers([...(target.excluded_keyword_ids || []), ...(row.excluded_keyword_ids || [])]).filter(id => !selected.has(id));
      target.picker_initialized = Boolean(target.picker_initialized || row.picker_initialized);
    });
    return normalized;
  };
  const normalizeOrganizationName = value => String(value || '').normalize('NFKC').replace(/[\s\u3000]+/g, '').toLocaleLowerCase();
  const resolveOrganizationCapability = (name, registry = [], selected = []) => {
    const token=String(name || '').trim();
    const explicit=[...(registry || []),...(selected || [])].find(item=>taskInstitutionId(item)===token);
    if(explicit)return explicit;
    const key = normalizeOrganizationName(name);
    if (!key) return null;
    const matches=(registry || []).filter(item=>normalizeOrganizationName(item?.org_name || item?.name)===key);
    if(matches.length)return matches.length===1 ? matches[0] : null;
    const fallback=(selected || []).filter(item=>normalizeOrganizationName(item?.org_name || item?.name)===key);
    return fallback.length===1 ? fallback[0] : null;
  };
  const filterDisabledTaskConditionRows = (rows = [], organizations = []) => (rows || []).filter(row => {
    const reference = String(row?.institution_id || row?.org_name || '').trim();
    if (!reference || reference === ALL_ORGANIZATIONS) return true;
    return resolveOrganizationCapability(reference, organizations)?.enabled !== false;
  });
  const markOrganizationConfigurationAvailable = (registry = [], selected = [], organization = {}) => {
    const id = String(organization?.institution_id || organization?.org_id || '').trim();
    const nameKey = normalizeOrganizationName(organization?.org_name || organization?.name);
    const matches = [...(registry || []), ...(selected || [])].filter(item => {
      const itemId = String(item?.institution_id || item?.org_id || '').trim();
      return (id && itemId === id) || (!id && nameKey && normalizeOrganizationName(item?.org_name || item?.name) === nameKey);
    });
    matches.forEach(item => { item.enabled = item.enabled !== false; });
    return matches.some(item => item.enabled !== false) ? 1 : 0;
  };
  const hydrateTaskInstitutionCapabilities = (institutions = [], candidates = []) => {
    const byId = new Map(), byName = new Map();
    (candidates || []).forEach(item => {
      const id = String(item?.institution_id || item?.org_id || '').trim();
      const key = normalizeOrganizationName(item?.org_name || item?.name);
      if (id) byId.set(id, item);
      if (key) byName.set(key, item);
    });
    return (institutions || []).map(item => {
      const id = String(item?.institution_id || item?.org_id || '').trim();
      const candidate = id ? byId.get(id) : byName.get(normalizeOrganizationName(item?.org_name || item?.name));
      return candidate ? {...item, enabled:candidate.enabled !== false} : item;
    });
  };
  const searchCapabilityWarning = (orgName = '', organization = null) => (
    orgName && organization?.enabled === false ? '该机构已停用，不能配置搜索引擎任务' : ''
  );
  const surveyCapabilityWarning = (orgName = '', organization = null) => {
    if (!orgName || organization?.enabled !== false) return '';
    return '该机构已停用，不能配置测绘语句';
  };
  const institutionId = value => String(value || '').trim();
  const resolveTaskOrganization = (task = {}, orgs = []) => {
    const intent = task.content_snapshot?.intent || task.intent || {};
    const id = institutionId(task.institution_id || task.org_id || (intent.institution_ids || [])[0]);
    const legacyName = String((intent.org_names || [])[0] || intent.org_name || task.org_name || '').trim();
    const legacyMatches=orgs.filter(item => legacyName && normalizeOrganizationName(item.org_name) === normalizeOrganizationName(legacyName));
    const matched = id
      ? orgs.find(item => institutionId(item.institution_id || item.org_id) === id)
      : orgs.find(item=>taskInstitutionId(item)===legacyName) || (legacyMatches.length===1 ? legacyMatches[0] : null);
    const authoritativeId = Boolean(id);
    return {
      institution_id: institutionId(matched?.institution_id || matched?.org_id || id),
      org_name: String(matched?.org_name || (authoritativeId ? '' : legacyName) || '').trim(),
      label: String(matched?.org_name || (authoritativeId ? id : legacyName) || '—').trim(),
      matched: Boolean(matched),
    };
  };
  const normalizeScheduleEditContext = (context = {}, orgs = []) => {
    const resolved = resolveTaskOrganization({
      ...context,
      intent: context.intent || {},
      content_snapshot: {intent:context.intent || {}},
    }, orgs);
    return {
      ...context,
      organization_resolution: resolved,
      organizations: resolved.matched ? orgs.filter(item => institutionId(item.institution_id || item.org_id) === resolved.institution_id || (!resolved.institution_id && normalizeOrganizationName(item.org_name) === normalizeOrganizationName(resolved.org_name))).slice(0, 1) : orgs.slice(0, 0),
    };
  };
  const buildScheduleEditContext = ({intent = {}, institutionId = '', moduleCode = '', schedule = {}} = {}, orgs = []) => normalizeScheduleEditContext({
    intent,
    institution_id:institutionId,
    module_code:moduleCode,
    schedule_kind:schedule.kind,
    max_runs:schedule.max_runs,
    first_start_at:schedule.first_start_at,
    interval_minutes:schedule.interval_minutes,
    interval_hours:schedule.interval_hours,
    interval_days:schedule.interval_days,
    cron_expression:schedule.cron_expression,
  }, orgs);
  const scheduleEditValue = (context, kind, scheduleFrequency = globalThis.UICScheduleFrequency) => {
    const field = {interval:'interval_minutes',interval_hours:'interval_hours',interval_days:'interval_days'}[kind];
    const direct = field ? context?.[field] : null;
    if (direct !== null && direct !== undefined && direct !== '') return direct;
    if (!scheduleFrequency) throw new Error('定时频率依赖未加载');
    return scheduleFrequency.editValue(context, kind) ?? null;
  };
  const buildTaskCenterSchedule = (source, firstStartAt, scheduleFrequency = globalThis.UICScheduleFrequency) => {
    if (!scheduleFrequency) throw new Error('定时频率依赖未加载');
    const schedule = scheduleFrequency.serialize(source);
    schedule.first_start_at = firstStartAt;
    return schedule;
  };
  const parseLegacyScheduleEditContext = (raw, resolveModule = () => ({moduleCode:'',blockedReason:''})) => {
    if (!raw) return {context:null,moduleCode:'',error:''};
    let context;
    try { context = JSON.parse(raw); } catch (_) { return {context:null,moduleCode:'',error:'malformed'}; }
    if (!context || typeof context !== 'object' || Array.isArray(context)) return {context:null,moduleCode:'',error:'malformed'};
    const resolution = resolveModule(context) || {};
    if (resolution.blockedReason) return {context,moduleCode:'',error:resolution.blockedReason};
    if (!resolution.moduleCode) return {context,moduleCode:'',error:'missing_module'};
    return {context,moduleCode:resolution.moduleCode,error:''};
  };
  const resolveLegacyScheduleEditNavigation = (result = {}, taskTab = 'realtime', selectModule = () => false) => {
    if (result.error || !result.context || !result.moduleCode) return {taskTab,migrate:false,error:result.error || 'missing_module'};
    if (!selectModule(result.moduleCode)) return {taskTab,migrate:false,error:'module_unavailable'};
    return {taskTab:'scheduled',migrate:true,error:''};
  };
  const hydrateOrganizationCandidates = (candidates = [], registry = []) => {
    const byName = new Map();
    (registry || []).forEach(item => {
      const key = normalizeOrganizationName(item?.org_name || item?.name);
      if (!key || !item?.institution_id) return;
      const entries = byName.get(key) || []; entries.push(item); byName.set(key, entries);
    });
    return (candidates || []).map(candidate => {
      const id=taskInstitutionId(candidate);
      if(id){
        const current=(registry || []).find(item=>taskInstitutionId(item)===id);
        if(!current)throw new Error(`机构映射缺失：${id}`);
        return {...candidate,...current,institution_id:id};
      }
      const key = normalizeOrganizationName(candidate?.org_name || candidate?.value || candidate?.label);
      const matches = byName.get(key) || [];
      if (!matches.length) throw new Error(`机构映射缺失：${candidate?.org_name || candidate?.value || ''}`);
      if (new Set(matches.map(item => String(item.institution_id))).size !== 1) throw new Error(`机构映射不唯一：${candidate?.org_name || candidate?.value || ''}`);
      return {...candidate, institution_id:String(matches[0].institution_id)};
    });
  };
  const selectedInstitutionIds = organizations => [...new Set((organizations || []).map(item => String(item?.institution_id || '').trim()).filter(Boolean))];
  const updateDynamicExclusions = ({scopeIds = [], selectedIds = [], exclusions = []} = {}) => {
    const scope = uniqueNumbers(scopeIds), selected = new Set(uniqueNumbers(selectedIds));
    const preserved = uniqueNumbers(exclusions).filter(id => !scope.includes(id));
    return [...new Set([...scope.filter(id => !selected.has(id)), ...preserved])];
  };
  const exclusionsSharedByAllRows = (rows, field) => {
    const values=(rows || []).map(row=>new Set(uniqueNumbers(row?.[field] || [])));
    return values.length ? [...values[0]].filter(id=>values.every(set=>set.has(id))) : [];
  };
  const selectionPolicy = ({searchRows = [], surveyRows = [], surveyEnabled = true} = {}) => {
    const normalized = normalizeSearchRows(searchRows);
    if (normalized.some(row => (row.keywords || []).length && !engineValues(row).length)) throw new Error('已选择搜索词，请选择搜索引擎');
    const executionEngines = row => taskOptionExecutionEngines(row.keyword_type || '', engineValues(row));
    const effectiveSearch = normalized.filter(row => row.org_name && row.org_name !== ALL_ORGANIZATIONS && executionEngines(row).length);
    return {
      keyword_mode: effectiveSearch.length ? 'dynamic_all' : 'disabled',
      excluded_keyword_ids: exclusionsSharedByAllRows(effectiveSearch, 'excluded_keyword_ids'),
      survey_mode: surveyEnabled ? 'dynamic_all' : 'disabled',
      excluded_survey_query_ids: surveyEnabled ? exclusionsSharedByAllRows(surveyRows, 'excluded_survey_query_ids') : [],
      search_engines: [...new Set(effectiveSearch.flatMap(executionEngines))],
      survey_platforms: surveyEnabled ? [...new Set(surveyRows.flatMap(row => row.platforms || (row.platform === ALL_SCOPE ? PLATFORMS : ((row.policy_platforms || []).length ? row.policy_platforms : [row.platform]))).filter(Boolean))] : [],
    };
  };
  const rowOrganizationMatches = (row, organization, itemField, idField) => {
    const organizationName = String(organization?.org_name || organization?.name || '').trim();
    const id=taskInstitutionId(organization);
    if (row?.org_name !== ALL_ORGANIZATIONS) {
      if(row?.institution_id)return String(row.institution_id)===id;
      if(id&&row?.org_name===id)return true;
      return normalizeOrganizationName(row?.org_name) === normalizeOrganizationName(organizationName);
    }
    const scopedItems = row?.[itemField] || [];
    return scopedItems.some(item =>
      (item?.institution_id ? String(item.institution_id)===id : normalizeOrganizationName(item?.org_name || item?.institution_name) === normalizeOrganizationName(organizationName))
      && Number.isInteger(Number(item?.[idField]))
    );
  };
  const scopeRowsForOrganization = (rows, organization, {itemField, scopeField, exclusionField, idField}) => (rows || [])
    .filter(row => rowOrganizationMatches(row, organization, itemField, idField))
    .map(row => {
      if (row.org_name !== ALL_ORGANIZATIONS) return row;
      const organizationName = String(organization?.org_name || organization?.name || '').trim();
      const matchesOrganization = item => item?.institution_id ? String(item.institution_id)===taskInstitutionId(organization) : normalizeOrganizationName(item?.org_name || item?.institution_name) === normalizeOrganizationName(organizationName);
      const selectedItems = (row[itemField] || []).filter(matchesOrganization);
      const scopeItems = (row[scopeField] || row[itemField] || []).filter(matchesOrganization);
      const scopeIds = new Set(uniqueNumbers(scopeItems.map(item => item?.[idField])));
      return {
        ...row,
        org_name: taskInstitutionId(organization) || organizationName,
        [itemField]: selectedItems,
        [exclusionField]: uniqueNumbers(row[exclusionField] || []).filter(id => scopeIds.has(id)),
      };
    });
  const institutionSelectionPlans = ({organizations = [], searchRows = [], surveyRows = [], surveyEnabled = true, conditions = null} = {}) => {
    const resolved = conditions || resolveTaskConditionRows({organizations,searchRows,surveyRows,surveyEnabled});
    if (resolved.errors.length) throw new Error(resolved.errors.join('；'));
    searchRows=resolved.searchRows;surveyRows=resolved.surveyRows;
    const seen = new Set();
    [...searchRows,...surveyRows].forEach(row=>{
      if(!row.org_name||row.org_name===ALL_ORGANIZATIONS||row.institution_id||organizations.some(item=>taskInstitutionId(item)===row.org_name))return;
      if(organizations.filter(item=>normalizeOrganizationName(item.org_name)===normalizeOrganizationName(row.org_name)).length>1)throw new Error(`机构映射不唯一：${row.org_name}`);
    });
    [...searchRows,...surveyRows].filter(row=>row.org_name===ALL_ORGANIZATIONS).forEach(row=>{
      [...(row.keywords || []),...(row.queries || [])].forEach(item=>{
        const name=item.org_name || item.institution_name;
        if(!item.institution_id&&name&&organizations.filter(org=>normalizeOrganizationName(org.org_name)===normalizeOrganizationName(name)).length>1)throw new Error(`机构映射不唯一：${name}`);
      });
    });
    return (organizations || []).map(organization => {
      const institution_id = institutionId(organization?.institution_id || organization?.org_id);
      const institution_name = String(organization?.org_name || organization?.name || '').trim();
      if (!institution_id) throw new Error(`机构映射缺失：${institution_name || '未命名机构'}`);
      if (seen.has(institution_id)) throw new Error(`机构配置重复：${institution_name || institution_id}`);
      seen.add(institution_id);
      const scopedSearchRows = scopeRowsForOrganization(searchRows, organization, {
        itemField:'keywords', scopeField:'in_scope_keywords', exclusionField:'excluded_keyword_ids', idField:'keyword_id',
      });
      const scopedSurveyRows = scopeRowsForOrganization(surveyRows, organization, {
        itemField:'queries', scopeField:'in_scope_queries', exclusionField:'excluded_survey_query_ids', idField:'survey_query_id',
      });
      return {
        institution_id,
        institution_name,
        selection_policy: taskConditionPolicy({searchRows:scopedSearchRows, surveyRows:scopedSurveyRows, surveyEnabled}),
      };
    });
  };
  const taskModuleCopy = moduleCode => {
    const {survey, optionLabel} = taskModuleTaskOptions(moduleCode);
    return {
      description: survey
        ? '使用当前模块的机构关键字和测绘语句，可分别设置搜索引擎、测绘平台及查询时间。'
        : `使用当前模块的机构关键字，可设置${optionLabel}和关键字范围。`,
      realtimeDescription: optionLabel === '搜索引擎'
        ? `一个主任务按机构拆为一级子任务，再按每个机构所选的搜索引擎${survey?'或测绘平台':''}拆为二级子任务。`
        : `按机构设置${optionLabel}和关键字范围，实际执行范围及任务数量以执行预览为准。`,
      institutionEmptyMessage: `没有匹配到机构；请检查名称。机构存在但当前模块无可用${survey?'关键字或测绘语句':'关键字'}时，选择后会明确提示缺少配置。`,
    };
  };
  const profileMarkup = (profile, moduleCode = profile) => {
    const marker = ({counterfeit_app:'counterfeit',social_phone:'social-phone'})[profile] || 'current';
    return `<div class="task-profile-note" data-task-profile-${marker}>${taskModuleCopy(moduleCode).description}</div>`;
  };
  const profileSections = profile => ({
    shared_current: {search:true, survey:true, showGenericControls:true, searchLabel:'搜索引擎参数', surveyLabel:'测绘语句参数'},
    counterfeit_app: {search:true, survey:true, showGenericControls:false, searchLabel:'仿冒应用机构关键字', surveyLabel:'仿冒应用机构测绘语句'},
    social_phone: {search:true, survey:true, showGenericControls:true, searchLabel:'机构关键字与搜索引擎', surveyLabel:'测绘平台入口（按需）'},
    legacy: {search:true, survey:true, showGenericControls:true, searchLabel:'搜索引擎参数', surveyLabel:'测绘语句参数'},
  }[profile] || {search:true, survey:true, showGenericControls:true, searchLabel:'搜索引擎参数', surveyLabel:'测绘语句参数'});
  const SAVED_TASK_CONTENT_MODE = 'saved_content';
  const MODULE_KEYWORDS_MODE='module_keywords';
  const moduleKeywordUI=()=>globalThis.UICModuleKeywords||(typeof require==='function'?require('./module_keywords.js'):null);
  const isModuleBinding=binding=>binding?.mode===MODULE_KEYWORDS_MODE&&binding.version===2;
  const usesModuleTaskEditor=editContext=>!editContext||isModuleBinding(editContext.intent?.content_binding);
  const SHARED_KEYWORDS_MODE = 'shared_keywords';
  const sourceTimingModules = ['phishing_website','counterfeit_app','asset_leak_source_code'];
  const usesCoreTaskEditor = moduleCode => Boolean(moduleCode);
  const filterTaskContentBinding = (binding, filter) => ({
    ...binding, overrides:(binding.overrides||[]).filter(filter),
    ...(binding.survey_additions?{survey_additions:binding.survey_additions.filter(filter)}:{}),
    ...(binding.references?{references:binding.references.filter(filter)}:{}),
    ...(isModuleBinding(binding)?{excluded_keywords:(binding.excluded_keywords||[]).filter(filter)}:{}),
    ...(binding.excluded_entries ? {excluded_entries:binding.excluded_entries.filter(filter)} : {}),
  });
  const usesTaskContentBinding = binding => isModuleBinding(binding)||['institution_core_all', SAVED_TASK_CONTENT_MODE, SHARED_KEYWORDS_MODE].includes(binding?.mode);
  const buildPreflightBody = ({organizations = [], registry = [], moduleCode = '', searchRows = [], surveyRows = [], surveyEnabled = true, schedule = {}, intent = null, conditions = null} = {}) => {
    if(usesTaskContentBinding(intent?.content_binding))return {institution_plans:organizations.map(org=>{const id=taskInstitutionId(org),search_selections=intent.search_selections.filter(item=>item.org_name===id),survey_selections=intent.survey_selections.filter(item=>item.org_name===id),selection_policy={...intent.selection_policy,search_engines:[...new Set(search_selections.map(item=>item.engine))],survey_platforms:[...new Set(survey_selections.map(item=>item.platform))],keyword_mode:search_selections.length?'dynamic_all':'disabled',survey_mode:survey_selections.length?'dynamic_all':'disabled'};return {institution_id:id,selection_policy,intent:{...intent,org_names:[id],search_selections,survey_selections,selection_policy,content_binding:filterTaskContentBinding(intent.content_binding,item=>item.institution_id===id),...(intent.source_schedules?{source_schedules:intent.source_schedules.filter(item=>item.institution_id===id)}:{})}};}),module_code:moduleCode,schedule};
    const hydrated = (organizations || []).some(item => !item?.institution_id) ? hydrateOrganizationCandidates(organizations, registry) : organizations;
    const selectionsFor = (rows, id, name) => (rows || []).filter(row => row.org_name===id || (
      hydrated.filter(item=>normalizeOrganizationName(item.org_name)===normalizeOrganizationName(name)).length===1
      && normalizeOrganizationName(row.org_name)===normalizeOrganizationName(name)
    )).map(row=>({...row,org_name:id}));
    return {
      institution_plans:institutionSelectionPlans({organizations:hydrated, searchRows, surveyRows, surveyEnabled, conditions})
        .map(({institution_id, institution_name, selection_policy}) => ({institution_id, selection_policy,
          ...(intent ? {intent:{...intent,org_names:[institution_id],
            search_selections:selectionsFor(intent.search_selections,institution_id,institution_name),
            survey_selections:selectionsFor(intent.survey_selections,institution_id,institution_name),
            ...(intent.task_option_selections ? {task_option_selections:selectionsFor(intent.task_option_selections,institution_id,institution_name)} : {}),
            selection_policy}} : {})})),
      module_code:String(moduleCode || ''),
      schedule,
    };
  };
  const dedupeCandidates = (items, idField) => [...new Map((items || []).map(item => [String(item?.[idField]), item]).filter(([id]) => id && id !== 'undefined')).values()];
  const loadScopedInstitutionCandidates = async ({kind,params={},institutionIds=[],load,isCurrent=()=>true}={}) => {
    if(!isCurrent())return [];
    if(params.org_name!==ALL_ORGANIZATIONS)return load(kind,params);
    const ids=[...new Set(institutionIds.map(value=>String(value || '').trim()).filter(Boolean))], results=new Array(ids.length);let next=0;
    const worker=async()=>{while(next<ids.length&&isCurrent()){
      const index=next++,id=ids[index];const items=await load(kind,{...params,org_name:id});
      if(!isCurrent())return;
      results[index]=(items || []).map(item=>({...item,institution_id:item.institution_id || id}));
    }};
    await Promise.all(Array.from({length:Math.min(4,ids.length)},worker));
    return isCurrent()?results.flat():[];
  };
  const initializeCandidateScope = (row,kind,items) => {
    const keyword=kind==='keyword',field=keyword?'keywords':'queries',idField=keyword?'keyword_id':'survey_query_id';
    const previousScope=row[keyword?'in_scope_keywords':'in_scope_queries'] || [];
    const knownInstitutions=new Set(previousScope.map(taskInstitutionId));
    const added=items.filter(item=>!knownInstitutions.has(taskInstitutionId(item)));
    row[keyword?'in_scope_keywords':'in_scope_queries']=items.map(item=>({...item}));
    row[keyword?'in_scope_keyword_ids':'in_scope_survey_query_ids']=uniqueNumbers(items.map(item=>item[idField]));
    if(row.picker_initialized){
      row[field]=(row[field] || []).map(previous=>({...previous,...items.find(item=>Number(item[idField])===Number(previous[idField])&&(keyword||item.platform===previous.platform))}));
      if(row.scope_mode==='dynamic'&&(row[field] || []).length&&previousScope.length)row[field]=dedupeCandidates([...(row[field] || []),...added.filter(item=>!(row[keyword?'excluded_keyword_ids':'excluded_survey_query_ids'] || []).includes(Number(item[idField])))],idField);
      return;
    }
    const previous=row[field] || [];
    row.scope_mode=row.scope_mode || (previous.length?'fixed':'dynamic');
    row[field]=previous.length?previous.map(item=>({...items.find(candidate=>Number(candidate[idField])===Number(item[idField])),...item,institution_id:item.institution_id || items.find(candidate=>Number(candidate[idField])===Number(item[idField]))?.institution_id})):items.filter(item=>!(row[keyword?'excluded_keyword_ids':'excluded_survey_query_ids'] || []).includes(Number(item[idField])));
    row.picker_initialized=true;
  };
  const loadSearchScopeCandidates = async ({loadCandidates, row}) => {
    const items = await loadCandidates('keyword', {org_name:row.org_name || '', keyword_type:row.keyword_type});
    return dedupeCandidates(items, 'keyword_id');
  };
  const loadSurveyScopeCandidates = async ({loadCandidates, row}) => {
    const platforms = (row.platforms || (row.platform === ALL_SCOPE ? PLATFORMS : [row.platform])).filter(Boolean);
    const results = await Promise.all(platforms.map(platform => loadCandidates('survey_query', {org_name:row.org_name || '', platform})));
    return [...new Map(results.flatMap((items, index) => (items || []).map(item => [`${platforms[index]}:${item.survey_query_id}`, {...item, platform:platforms[index]}]))).values()];
  };
  const hydrateLayoutCandidateRow=async({kind,row,loadCandidates,loadRow,isCurrent=()=>true})=>{
    const items=await(loadRow?loadRow():kind==='search'?loadSearchScopeCandidates({loadCandidates,row}):loadSurveyScopeCandidates({loadCandidates,row}));
    if(!isCurrent())return [];
    const owner=String(row.institution_id || row.org_name || '');
    const normalized=items.map(item=>({...item,institution_id:item.institution_id || (owner!=='__all_selected__'?owner:undefined),...(kind==='survey'?{picker_key:`${item.platform}:${item.survey_query_id}`,label:`${item.value} · ${item.platform}`}:{})}));
    initializeCandidateScope(row,kind==='search'?'keyword':'survey',normalized);return normalized;
  };
  const defaultSurveyTimeRange = ({taskMode='realtime',now=new Date(),yesterday=new Date(now.getTime()-86400000),formatDateTime=value=>new Date(value.getTime()-value.getTimezoneOffset()*60000).toISOString().slice(0,16)}={}) => {
    const start=new Date(now.getTime());
    if(taskMode==='realtime')start.setDate(start.getDate()-180);
    return {start_time:formatDateTime(taskMode==='realtime'?start:yesterday),end_time:formatDateTime(now)};
  };
  const completedCalendarDays='completed_calendar_days';
  const usesCompletedDays=platform=>platform==='hunter'||platform==='ds';
  const scheduledSurveyHint='手动设置的范围用于首次查询。后续自动续采，失败保留待补范围。';
  const scheduledCalendarHint='自动采集按北京时间的完整自然日计算，最晚采到计划触发的前一天。首次查询包含触发当天时，该日结束后会补查整天。';
  const hunterDayPrecision='Hunter 只支持按北京时间的自然日查询，包含起止日期，自动忽略小时和分钟。';
  const scheduledSurveyEditHint='修改首次查询范围不会重置已成功查询进度。';
  const surveyRowTime = (row, now = new Date(), taskMode = 'realtime') => {
    const platforms=platformValues(row),dynamic=taskMode!=='scheduled'&&platforms.length===1&&platforms[0]==='hunter'&&row.time_mode==='hunter_today_local_date';
    if(dynamic){
      const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(now);
      return {start_time:today,end_time:today,dynamic:true};
    }
    return {start_time:row.start_time || '',end_time:row.end_time || '',dynamic:false};
  };
  const realtimeSurveySyncRanges = (ranges, source, now) => ranges.map(range => {
    const time=surveyRowTime({...range,platforms:[source]},now);
    const bounds=source==='ds'?dsTimestampRange(dsCalendarDates(time)):time;
    const start=scheduleStartInput(bounds.start_time),end=scheduleStartInput(bounds.end_time);
    if(source==='hunter'){
      const startDate=dateOnly(start),endDate=dateOnly(end);
      const nextDay=new Date(endDate+'T00:00:00Z');
      if(!startDate||!endDate||startDate>endDate||Number.isNaN(nextDay.getTime()))throw new Error('请先填写有效的查询范围');
      nextDay.setUTCDate(nextDay.getUTCDate()+1);
      return {start_time:startDate+'T00:00',end_time:nextDay.toISOString().slice(0,16),time_mode:'',timezone:'Asia/Shanghai'};
    }
    if(!start||!end||!(Date.parse(start+'+08:00')<Date.parse(end+'+08:00')))throw new Error('请先填写有效的查询范围');
    return {start_time:start,end_time:end,time_mode:'',timezone:'Asia/Shanghai'};
  });
  const hunterTimeHint = (row, now = new Date(), taskMode = 'realtime') => {
    if(taskMode==='scheduled'&&row.time_mode===completedCalendarDays)return scheduledCalendarHint;
    const time=surveyRowTime(row,now,taskMode),start=dateOnly(time.start_time),end=dateOnly(time.end_time);
    const suffix=platformValues(row).some(platform=>platform!=='hunter')?' 其他平台保持当前时间精度。':'';
    if(!/^\d{4}-\d{2}-\d{2}$/.test(start)||!/^\d{4}-\d{2}-\d{2}$/.test(end))return `${hunterDayPrecision}请先设置完整时间窗口。${suffix}`;
    if(start>end)return `${hunterDayPrecision}请设置有效时间窗口。${suffix}`;
    if(taskMode==='scheduled')return `Hunter 首次采集日期：${start.replace(/-/g,'/')} —— ${end.replace(/-/g,'/')}。${hunterDayPrecision}${scheduledCalendarHint}`;
    return `Hunter 采集日期：${start.replace(/-/g,'/')} —— ${end.replace(/-/g,'/')}。${hunterDayPrecision}${suffix}`;
  };
  const restoreScheduleEditTimeModes = (rows, intent = {}, taskMode = 'realtime') => {
    if(taskMode==='scheduled')return rows.map(row=>{if(row.time_mode!=='hunter_today_local_date')return row;const {time_mode,...fixed}=row;return fixed;});
    const dynamicPlatforms=new Set((intent.survey_selections || []).filter(item=>item.time_mode==='hunter_today_local_date').map(item=>item.platform));
    return rows.map(row=>platformValues(row).length===1&&dynamicPlatforms.has(platformValues(row)[0])?{...row,time_mode:'hunter_today_local_date'}:row);
  };
  const hydrateScheduleEditSurveyRows = (intent, orgName, {taskMode='realtime',now=new Date(),yesterday=new Date(now.getTime()-86400000),nextId=makeId,formatDateTime=value=>new Date(value.getTime()-value.getTimezoneOffset()*60000).toISOString().slice(0,16)}={}) => (intent.survey_selections || []).map(item => {
    const policy=intent.selection_policy || {},dynamic=policy.survey_mode==='dynamic_all';
    const hunterDate=taskMode==='scheduled'?scheduledHunterDateOnly:dateOnly;
    const row={id:nextId(),org_name:orgName || item.org_name || '',platform:item.platform || '',platforms:[item.platform].filter(Boolean),
      queries:(item.survey_query_ids || []).map(id=>({survey_query_id:Number(id),platform:item.platform || '',value:`测绘语句 #${id}`,label:`测绘语句 #${id}`})),
      start_time:item.platform==='hunter'?hunterDate(item.time?.start_time || (taskMode==='scheduled'?formatDateTime(yesterday):'')):item.time?.start_time || formatDateTime(yesterday),
      end_time:item.platform==='hunter'&&taskMode==='scheduled'?hunterDate(item.time?.end_time || formatDateTime(now)):item.platform==='hunter'&&String(item.time?.end_time || '').includes('T')?previousDate(item.time.end_time):(item.time?.end_time || formatDateTime(now)),
      ...(taskMode!=='scheduled'&&item.time_mode==='hunter_today_local_date'?{time_mode:item.time_mode}:{}),
      ...(taskMode==='scheduled'&&item.time?.time_mode===completedCalendarDays?{time_mode:completedCalendarDays}:{}),
      ...(dynamic?{scope_mode:'dynamic',excluded_survey_query_ids:[...(policy.excluded_survey_query_ids || [])]}:{})};
    const time=surveyRowTime(row,now,taskMode);
    return {...row,start_time:time.start_time,end_time:time.end_time};
  });
  const buildSurveySelections = ({surveyRows = [],now=new Date(),taskMode='realtime'} = {}) => surveyRows
    .filter(row => row.org_name !== ALL_ORGANIZATIONS && (row.platforms || [row.platform]).filter(Boolean).length)
    .flatMap(row => {
      const platforms = (row.platforms || (row.platform === ALL_SCOPE ? PLATFORMS : [row.platform])).filter(Boolean);
      const queryIdsByPlatform = new Map();
      (row.queries || []).forEach(item => {
        const platform = item.platform || (platforms.length === 1 ? platforms[0] : '');
        if (!platform) return;
        const ids = queryIdsByPlatform.get(platform) || []; ids.push(Number(item.survey_query_id)); queryIdsByPlatform.set(platform, ids);
      });
      const time=surveyRowTime(row,now,taskMode);
      return platforms.map(platform => ({
        org_name:row.org_name || null,platform,survey_query_ids:uniqueNumbers(queryIdsByPlatform.get(platform) || []),
        time:{start_time:platform==='hunter'?dateOnly(time.start_time):time.start_time,
          end_time:platform==='hunter'?dateOnly(time.end_time):time.end_time,
          ...(taskMode==='scheduled'&&usesCompletedDays(platform)&&row.time_mode===completedCalendarDays?{time_mode:completedCalendarDays}:{})},
        ...(taskMode!=='scheduled'&&platform==='hunter'&&row.time_mode==='hunter_today_local_date'?{time_mode:row.time_mode}:{})
      }))
        .filter(selection => selection.survey_query_ids.length > 0 || row.scope_mode === 'dynamic');
    });
  // Resolve templates at the request boundary, independently of picker event order.
  const resolveTaskConditionRows = ({organizations = [], searchRows = [], surveyRows = [], surveyEnabled = true} = {}) => {
    const errors=[], warnings=[], byId=new Map(), byName=new Map();
    (organizations || []).forEach(org=>{
      const id=taskInstitutionId(org), name=institutionName(org);
      if(!id || org.enabled===false || byId.has(id)) {errors.push(`机构不可用或配置重复：${name || id || '未选择机构'}`);return;}
      byId.set(id,org);const key=normalizeOrganizationName(name), matches=byName.get(key)||[];matches.push(org);byName.set(key,matches);
    });
    const owner = (item, fallback=null) => {
      const id=taskInstitutionId(item), name=item?.org_name || item?.institution_name || item?.name;
      if(id)return byId.get(id) || null;
      if(name){const matches=byName.get(normalizeOrganizationName(name))||[];return matches.length===1?matches[0]:null;}
      return fallback;
    };
    const resolve = (rows,kind) => {
      const result=[], seen=new Set(), search=kind==='search';
      const field=search?'keywords':'queries', scopes=search?'in_scope_keywords':'in_scope_queries';
      const idField=search?'keyword_id':'survey_query_id', excluded=search?'excluded_keyword_ids':'excluded_survey_query_ids';
      (rows || []).forEach((source,index)=>{
        const items=source[field] || [], values=search?engineValues(source):platformValues(source);
        if(!values.length){if(items.length)errors.push(search?'已选择搜索词，请选择搜索引擎':'已选择测绘语句，请选择平台');return;}
        const reference=String(source.institution_id || source.org_name || '').trim();
        const template=!reference || reference===ALL_ORGANIZATIONS;
        let targets=[...byId.values()];
        if(!template){
          const matches=byName.get(normalizeOrganizationName(reference))||[];
          const org=byId.get(reference) || (!source.institution_id&&matches.length===1?matches[0]:null);
          if(!org){errors.push(`${matches.length>1?'机构映射不唯一':'机构不在当前选择或已停用'}：${reference}`);return;}
          targets=[org];
        }
        const proof=[...(source[scopes] || []),...items], owners=new Map();
        proof.forEach(item=>{
          const org=owner(item,template?null:targets[0]);
          if(!org){errors.push(`无法确认${search?'关键字':'测绘语句'} #${item[idField]} 的机构归属`);return;}
          const id=taskInstitutionId(org), key=Number(item[idField]);
          if(!Number.isInteger(key)||key<=0){errors.push(`无效的${search?'关键字':'测绘语句'}编号`);return;}
          if(owners.has(key)&&owners.get(key)!==id)errors.push(`配置 #${key} 的机构归属不一致`);
          owners.set(key,id);
          if(!template && id!==taskInstitutionId(targets[0]))errors.push(`配置 #${key} 不属于机构 ${reference}`);
        });
        const excludedIds=uniqueNumbers(source[excluded] || []);
        if(template && excludedIds.some(id=>!owners.has(id)))errors.push('无法确认排除项的机构归属，请重新读取当前选择范围');
        targets.forEach(org=>{
          const id=taskInstitutionId(org), selected=items.filter(item=>owners.get(Number(item[idField]))===id);
          const scopeItems=(source[scopes] || []).filter(item=>owners.get(Number(item[idField]))===id);
          const newDynamicInstitution=source.scope_mode==='dynamic'&&items.length&&!scopeItems.length&&(source[scopes] || []).length;
          if((source.picker_initialized || items.length) && !selected.length&&!newDynamicInstitution)return;
          const mode=source.scope_mode || ((!items.length&&!source.picker_initialized) || (source.picker_initialized&&((source[search?'in_scope_keyword_ids':'in_scope_survey_query_ids'] || []).length || scopeItems.length)) ? 'dynamic':'fixed');
          const row={...source,id:`${source.id || `${kind}-${index}`}:${id}`,institution_id:id,org_name:id,
            [field]:selected.map(item=>({...item})),[scopes]:scopeItems.map(item=>({...item})),
            [excluded]:excludedIds.filter(value=>!template || owners.get(value)===id),scope_mode:mode};
          if(search)row.engines=[...values];else row.platforms=[...values];
          const signature=JSON.stringify([id,values,[...selected.map(item=>Number(item[idField]))].sort((a,b)=>a-b),[...row[excluded]].sort((a,b)=>a-b),row.keyword_type||'',row.start_time||'',row.end_time||'',mode]);
          if(!seen.has(signature)){seen.add(signature);result.push(row);}
        });
      });
      return result;
    };
    const search=resolve(searchRows,'search'), survey=surveyEnabled?resolve(surveyRows,'survey'):[];
    for(const id of byId.keys()){
      const modes=new Set([...search,...survey].filter(row=>row.org_name===id).map(row=>row.scope_mode));
      if((modes.has('fixed')&&modes.has('dynamic'))||requiresFixedConditions({searchRows:search.filter(row=>row.org_name===id),surveyRows:survey.filter(row=>row.org_name===id)}))warnings.push(`${institutionName(byId.get(id))}按当前预览保存手选范围。以后同范围新建的配置会自动加入定时任务。`);
    }
    return {searchRows:search,surveyRows:survey,errors:[...new Set(errors)],warnings};
  };
  const requiresFixedConditions = ({searchRows=[],surveyRows=[]}={}) => {
    if([...searchRows,...surveyRows].some(row=>row.scope_mode==='fixed'))return true;
    return [[searchRows,'keywords','keyword_id','excluded_keyword_ids'],[surveyRows,'queries','survey_query_id','excluded_survey_query_ids']].some(([rows,field,idField,excluded])=>{
      const groups=new Map();rows.forEach(row=>{const scopeKey=field==='queries'&&row.survey_group?JSON.stringify([row.org_name,row.survey_group]):row.org_name;const group=groups.get(scopeKey)||new Set();group.add(JSON.stringify([uniqueNumbers((row[field] || []).map(item=>item[idField])).sort((a,b)=>a-b),uniqueNumbers(row[excluded] || []).sort((a,b)=>a-b)]));groups.set(scopeKey,group);});
      return [...groups.values()].some(group=>group.size>1);
    });
  };
  const taskConditionPolicy = ({searchRows=[],surveyRows=[],surveyEnabled=true}={}) => {
    if(requiresFixedConditions({searchRows,surveyRows}))return {};
    const policy=selectionPolicy({searchRows,surveyRows,surveyEnabled});
    const exclusions=(rows,field)=>{
      const groups=new Map();rows.forEach(row=>{const scopeKey=field==='excluded_survey_query_ids'&&row.survey_group?JSON.stringify([row.org_name,row.survey_group]):row.org_name;const list=groups.get(scopeKey)||[];list.push(row);groups.set(scopeKey,list);});
      return uniqueNumbers([...groups.values()].flatMap(group=>exclusionsSharedByAllRows(group,field)));
    };
    policy.excluded_keyword_ids=exclusions(searchRows,'excluded_keyword_ids');
    policy.excluded_survey_query_ids=exclusions(surveyRows,'excluded_survey_query_ids');
    policy.survey_mode=surveyEnabled&&surveyRows.length?'dynamic_all':'disabled';
    return policy;
  };
  const buildTaskIntent = ({organizations=[],searchRows=[],surveyRows=[],taskMode='realtime',moduleCode='',taskName,priority=1,maxResults=null,surveyEnabled=true,taskOptions=taskModuleTaskOptions(moduleCode),sourceScheduleId,sourceScheduleVersion,contentBinding,sourceSchedules}={}) => {
    surveyEnabled=surveyEnabled&&(!moduleCode||Boolean(taskModuleTaskOptions(moduleCode).survey));
    if(!surveyEnabled){
      surveyRows=[];
      if(contentBinding)contentBinding=filterTaskContentBinding(contentBinding,item=>item.source_kind!=='survey');
      sourceSchedules=(sourceSchedules||[]).filter(item=>item.source_kind!=='survey');
    }
    if(usesTaskContentBinding(contentBinding)){
      const ids=selectedInstitutionIds(organizations), searches=searchRows.filter(row=>ids.includes(row.institution_id||row.org_name)), surveys=surveyRows.filter(row=>ids.includes(row.institution_id||row.org_name));
      const search_selections=searches.flatMap(row=>engineValues(row).filter(engine=>!isModuleBinding(contentBinding)||moduleCode!=='asset_leak_source_code'||['google','cloud_google'].includes(engine)).map(engine=>({org_name:row.institution_id||row.org_name,engine:engine==='cloud_google'?'google':engine,keyword_type:moduleCode,keyword_ids:[]})));
      const survey_selections=surveyEnabled?buildSurveySelections({surveyRows:surveys.map(row=>({...row,org_name:row.institution_id||row.org_name,queries:[],scope_mode:'dynamic'})),taskMode}):[];
      const intent={org_names:ids,module_code:moduleCode,priority:Number(priority),max_results:maxResults==null||maxResults===''?null:Number(maxResults),selection_policy:{scope_mode:'dynamic',keyword_mode:search_selections.length?'dynamic_all':'disabled',search_engines:[...new Set(search_selections.map(item=>item.engine))],survey_platforms:[...new Set(survey_selections.map(item=>item.platform))],keyword_types:[moduleCode],survey_mode:survey_selections.length?'dynamic_all':'disabled'},search_selections,survey_selections,content_binding:filterTaskContentBinding(contentBinding,item=>ids.includes(item.institution_id))};
      if(taskName!==undefined)intent.task_name=normalizeTaskName(taskName);
      if(sourceScheduleId){intent.source_schedule_id=sourceScheduleId;intent.source_schedule_version=sourceScheduleVersion;}
      if(sourceSchedules?.length)intent.source_schedules=sourceSchedules.map(({institution_id,source_kind,source,schedule})=>({institution_id,source_kind,source,schedule:JSON.parse(JSON.stringify(schedule))}));
      return {intent,conditions:{searchRows:searches,surveyRows:surveys,errors:[],warnings:[]},errors:[],warnings:[]};
    }
    const conditions=resolveTaskConditionRows({organizations,searchRows:searchRows.map(row=>({...row,keyword_type:moduleCode || row.keyword_type})),surveyRows,surveyEnabled});
    const rows=conditions.searchRows;
    const intent={org_names:selectedInstitutionIds(organizations),priority:Number(priority),module_code:moduleCode,max_results:maxResults===null||maxResults===''?null:Number(maxResults),
      selection_policy:taskConditionPolicy({...conditions,surveyEnabled}),
      task_option_selections:rows.map(row=>({org_name:row.org_name,option_kind:taskOptions.optionLabel,option_values:engineValues(row),keyword_type:row.keyword_type,keyword_ids:uniqueNumbers(row.keywords.map(item=>item.keyword_id))})),
      search_selections:rows.flatMap(row=>taskOptionExecutionEngines(moduleCode,engineValues(row)).map(engine=>({org_name:row.org_name,engine,keyword_type:row.keyword_type,keyword_ids:uniqueNumbers(row.keywords.map(item=>item.keyword_id))}))),
      survey_selections:surveyEnabled?buildSurveySelections({surveyRows:conditions.surveyRows,taskMode}):[]};
    if(contentBinding)intent.content_binding=JSON.parse(JSON.stringify(contentBinding));
    if(sourceSchedules?.length)intent.source_schedules=sourceSchedules.map(({institution_id,source_kind,source,schedule})=>({institution_id,source_kind,source,schedule:JSON.parse(JSON.stringify(schedule))}));
    if(taskName !== undefined)intent.task_name=normalizeTaskName(taskName);
    if(sourceScheduleId){intent.source_schedule_id=sourceScheduleId;intent.source_schedule_version=sourceScheduleVersion;}
    return {intent,conditions,errors:conditions.errors,warnings:conditions.warnings};
  };
  const groupScheduleEditSurveyRows = (rows = [], candidatesByPlatform = {}, nextId = makeId) => {
    const groups = new Map();
    (rows || []).forEach((row, index) => {
      const platform = row.platform || (row.platforms || [])[0] || '';
      const scoped = candidatesByPlatform[row.org_name || ''];
      const candidates = dedupeCandidates(scoped?.[platform] || candidatesByPlatform[platform] || [], 'survey_query_id');
      const selectedIds = uniqueNumbers((row.queries || []).map(item => item.survey_query_id));
      const effectiveIds = selectedIds.length ? selectedIds : row.scope_mode === 'dynamic' ? uniqueNumbers(candidates.map(item => item.survey_query_id)) : [];
      const selected = candidates.filter(item => effectiveIds.includes(Number(item.survey_query_id)));
      const allSelectedResolved = effectiveIds.every(id => selected.some(item => Number(item.survey_query_id) === id));
      const excluded = new Set(uniqueNumbers(row.excluded_survey_query_ids || []));
      const isAll = candidates.length > 0 && allSelectedResolved && selected.length === candidates.length && !candidates.some(item => excluded.has(Number(item.survey_query_id)));
      const time = row.time || {};
      const start = row.start_time ?? time.start_time ?? '';
      const end = row.end_time ?? time.end_time ?? '';
      const eligible = isAll && platform !== 'hunter';
      let key = JSON.stringify([row.org_name || '', eligible ? 'all' : index, String(start), String(end), row.time_mode || '', row.scope_mode || (selectedIds.length ? 'fixed' : 'dynamic'), row.timezone || '', row.institution_scope || '']);
      if (groups.get(key)?.platforms.includes(platform)) key += ':' + index;
      let grouped = groups.get(key);
      if (!grouped) {
        grouped = {...row, id:row.id || nextId(), platform, platforms:[platform], queries:[], excluded_survey_query_ids:[...(row.excluded_survey_query_ids || [])]};
        groups.set(key, grouped);
      } else grouped.platforms.push(platform);
      const sourceQueries = isAll ? selected : (row.queries || []);
      grouped.queries.push(...sourceQueries.map(item => ({...item, platform, picker_key:`${platform}:${item.survey_query_id}`})));
      grouped.excluded_survey_query_ids.push(...(row.excluded_survey_query_ids || []));
      grouped.platform = grouped.platforms.length === PLATFORMS.length ? ALL_SCOPE : grouped.platforms.length === 1 ? grouped.platforms[0] : '';
    });
    return [...groups.values()].map(row => ({...row, excluded_survey_query_ids:uniqueNumbers(row.excluded_survey_query_ids)}));
  };
  const restoreScheduleEditSurveyGroups = async (rows = [], loadCandidates, {isCurrent = () => true} = {}) => {
    if (!isCurrent()) return rows;
    const catalogues = Object.create(null), requests = new Map();
    for (const row of rows) for (const platform of platformValues(row)) {
      const organization = row.org_name || '', key = JSON.stringify([organization, platform]);
      if (requests.has(key)) continue;
      requests.set(key, {organization, platform});
    }
    await Promise.all([...requests.values()].map(async ({organization, platform}) => {
      try {
        const items = await loadCandidates('survey_query', {org_name:organization, platform});
        if (!catalogues[organization]) catalogues[organization] = Object.create(null);
        catalogues[organization][platform] = (items || []).map(item => ({...item, platform}));
      } catch (_) { /* An incomplete catalogue must never broaden or merge a selection. */ }
    }));
    return isCurrent() ? groupScheduleEditSurveyRows(rows, catalogues) : rows;
  };
  const expandAllSurveyTemplates = async ({row, organizationNames = [], supportsSurvey = () => true, loadCandidates, makeId: nextId = makeId, existingRows = [], isTemplateCurrent = () => true} = {}) => {
    const revision = Number(row?.scope_revision || 0), templateId = row?.id, scopeNames = [...organizationNames];
    const expanded = [];
    for (const orgName of (organizationNames || []).filter(supportsSurvey)) {
      const candidates = await loadSurveyScopeCandidates({loadCandidates, row:{...row, org_name:orgName}});
      if (!isTemplateCurrent({id:templateId, revision, organizationNames:scopeNames})) return [];
      const platforms=platformValues(row);
      const candidate = {...row,id:nextId(),institution_scope:'explicit',org_name:orgName,platform:platforms.length===1?platforms[0]:(platforms.length===PLATFORMS.length?ALL_SCOPE:''),platforms,policy_platforms:platforms,queries:candidates.map(item=>({...item,picker_key:`${item.platform}:${item.survey_query_id}`})),excluded_survey_query_ids:[],in_scope_survey_query_ids:uniqueNumbers(candidates.map(item=>item.survey_query_id)),picker_initialized:true};
      if (!existingRows.some(other => other.org_name===orgName&&[...platformValues(other)].sort().join(',')===[...platforms].sort().join(',')&&other.start_time===row.start_time&&other.end_time===row.end_time)) expanded.push(candidate);
    }
    return expanded;
  };
  const resetRowScope = (row, kind) => {
    row.scope_revision = Number(row.scope_revision || 0) + 1;
    if (kind === 'keyword') { row.keywords=[]; row.in_scope_keyword_ids=[]; row.excluded_keyword_ids=[]; }
    else { row.queries=[]; row.in_scope_survey_query_ids=[]; row.excluded_survey_query_ids=[]; }
    row.picker_initialized = false;
    delete row.scope_mode;delete row.in_scope_keywords;delete row.in_scope_queries;
    return row.scope_revision;
  };
  const isScopeCurrent = (row, revision) => Number(row?.scope_revision || 0) === Number(revision || 0);
  const resetAllInstitutionTemplates = (rows = []) => (rows || []).filter(row => row?.org_name === ALL_ORGANIZATIONS).map(row => resetRowScope(row, row.keyword_type ? 'keyword' : 'survey'));
  const refreshInstitutionTemplateScopes = (rows=[],organizations=[]) => {
    const ids=new Set(organizations.map(taskInstitutionId));
    rows.filter(row=>row.org_name===ALL_ORGANIZATIONS).forEach(row=>{
      row.scope_revision=Number(row.scope_revision || 0)+1;
      for(const [field,scope,idField,excluded,scopeIds] of [['keywords','in_scope_keywords','keyword_id','excluded_keyword_ids','in_scope_keyword_ids'],['queries','in_scope_queries','survey_query_id','excluded_survey_query_ids','in_scope_survey_query_ids']]){
        if(!Array.isArray(row[field]))continue;
        const hadSelection=row[field].length>0;
        const removed=new Set([...(row[scope] || []),...(row[field] || [])].filter(item=>taskInstitutionId(item)&&!ids.has(taskInstitutionId(item))).map(item=>Number(item[idField])));
        row[field]=row[field].filter(item=>!removed.has(Number(item[idField])));
        if(row[scope])row[scope]=row[scope].filter(item=>!removed.has(Number(item[idField])));
        row[excluded]=(row[excluded] || []).filter(id=>!removed.has(Number(id)));
        row[scopeIds]=(row[scopeIds] || []).filter(id=>!removed.has(Number(id)));
        if(hadSelection&&!row[field].length&&row.scope_mode==='dynamic')row.picker_initialized=false;
      }
    });
  };
  const scheduledPlanKey = item => item.plan_key || item.institution_id;
  const scheduledPlanLabel = item => `${item.institution_name || item.institution_id || '未知机构'}${item.group_label?` · ${item.group_label}`:''}`;
  // A failed child disqualifies its whole institution. Continuing is an explicit choice
  // about other complete institutions, never about saving one half of a split.
  const eligibleScheduledPlans = ({ready=[],conflicts=[],invalid=[]}={}) => {
    const blocked=new Set(invalid.map(item=>item.institution_id));
    return {ready:ready.filter(item=>!blocked.has(item.institution_id)),conflicts:conflicts.filter(item=>!blocked.has(item.institution_id))};
  };
  const buildPreflightDecisions = ({ready=[],conflicts=[],invalid=[],conflictActions={},duplicateOverwrites={}}={}) => {
    const eligible=eligibleScheduledPlans({ready,conflicts,invalid});
    const decision=(item,defaultAction)=>{
      const metadata={institution_id:item.institution_id,...(item.plan_key?{plan_key:item.plan_key}:{})};
      const target=duplicateOverwrites[scheduledPlanKey(item)];
      if(target)return {...metadata,action:'overwrite',schedule_id:target.schedule_id,expected_version:target.row_version,
        ...(target.overwrite_archive?.length?{archive_schedule_ids:target.overwrite_archive.map(peer=>peer.schedule_id)}:{})};
      return {...metadata,action:defaultAction,...(item.schedule_id?{schedule_id:item.schedule_id,expected_version:item.row_version}:{})};
    };
    return [...eligible.ready.map(item=>decision(item,'create')),
      ...eligible.conflicts.map(item=>decision(item,item.duplicate_check?.peers?.length?'create':conflictActions[scheduledPlanKey(item)] || 'edit'))];
  };
  const preflightOutcomeState = (preflight={}) => {
    const eligible=eligibleScheduledPlans(preflight),available=[...eligible.ready,...eligible.conflicts];
    return {can_continue:Boolean(available.length),continue_label:'仅处理全部分组通过预检的机构',
      ready_names:available.map(scheduledPlanLabel),
      invalid_rows:(preflight.invalid || []).map(item=>({...item,institution_name:scheduledPlanLabel(item),message:item.message || '预检未通过'}))};
  };
  const applyReadOnlyControls = ({form, submitTask, saveScheduledTask} = {}) => {
    form?.querySelectorAll('input, select, textarea, button').forEach(control => {
      if (!control.matches?.('[data-cancel-schedule-edit], [data-cancel-task-edit]')) control.disabled = true;
    });
    if (submitTask) submitTask.hidden = true;
    if (saveScheduledTask) saveScheduledTask.hidden = true;
  };
  const previewSummaryMarkup = (summary = {}) => `<div class="task-preview-summary">
  <span>机构 <strong>${Number(summary.organization_count || 0)}</strong></span>
  <span>关键字 <strong>${Number(summary.unique_keyword_count || 0)}</strong> 个唯一值 · 预计执行 ${Number(summary.keyword_execution_count || 0)} 次</span>
  <span>测绘语句 <strong>${Number(summary.unique_survey_query_count || 0)}</strong> 条唯一值 · 预计执行 ${Number(summary.survey_query_execution_count || 0)} 次</span>
  <span>执行单元 <strong>${Number(summary.secondary_task_count || 0)}</strong> 个</span>
</div>`;
  const previewWarningsMarkup = (...warningGroups) => {
    const warnings = [...new Set(warningGroups.flatMap(group => Array.isArray(group) ? group : []).map(value => String(value || '').trim()).filter(Boolean))];
    if (!warnings.length) return '';
    const escapeWarning = value => String(value).replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
    return `<div class="task-mode-warning">${warnings.map(escapeWarning).join('<br>')}</div>`;
  };
  const readablePreviewRequest = (request = {}) => ({
    ...(request.module_code ? {module_code: request.module_code} : {}),
    priority: request.priority,
    max_results_per_org: request.max_results_per_org,
    organization_tasks: (request.organization_tasks || []).map(org => ({
      org_name: org.org_name,
      search_tasks: (org.search_tasks || []).map(task => ({
        engine: task.engine,
        keyword_groups: (task.keyword_groups || []).map(group => ({
          keyword_type: group.keyword_type,
          keywords: (group.keywords || []).map(keyword => keyword.value),
        })),
      })),
      survey_tasks: (org.survey_tasks || []).map(task => ({
        platform: task.platform,
        query_batches: (task.query_batches || []).map(batch => ({
          queries: (batch.queries || []).map(query => query.value),
          time: {...(batch.time || {})},
        })),
      })),
    })),
  });
  // Internal HTTP origins may not expose SubtleCrypto. Keep the same SHA-256
  // configuration summary there, without retaining any request values.
  const fallbackPreviewDigest = bytes => {
    const constants=[0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2];
    const hash=new Uint32Array([0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19]);
    const padded=new Uint8Array(Math.ceil((bytes.length+9)/64)*64);padded.set(bytes);padded[bytes.length]=0x80;
    const view=new DataView(padded.buffer);view.setUint32(padded.length-8,Math.floor(bytes.length/0x20000000));view.setUint32(padded.length-4,bytes.length*8);
    const rotate=(value,count)=>(value>>>count)|(value<<(32-count)), words=new Uint32Array(64);
    for(let offset=0;offset<padded.length;offset+=64){
      for(let i=0;i<16;i++)words[i]=view.getUint32(offset+i*4);
      for(let i=16;i<64;i++){const a=words[i-15],b=words[i-2];words[i]=(rotate(a,7)^rotate(a,18)^(a>>>3))+words[i-16]+(rotate(b,17)^rotate(b,19)^(b>>>10))+words[i-7];}
      let [a,b,c,d,e,f,g,h]=hash;
      for(let i=0;i<64;i++){
        const first=(h+(rotate(e,6)^rotate(e,11)^rotate(e,25))+((e&f)^(~e&g))+constants[i]+words[i])>>>0;
        const second=((rotate(a,2)^rotate(a,13)^rotate(a,22))+((a&b)^(a&c)^(b&c)))>>>0;
        h=g;g=f;f=e;e=(d+first)>>>0;d=c;c=b;b=a;a=(first+second)>>>0;
      }
      [a,b,c,d,e,f,g,h].forEach((word,index)=>{hash[index]+=word;});
    }
    return Array.from(hash,word=>word.toString(16).padStart(8,'0')).join('');
  };
  const previewIntentDigest = async text => {
    const input=new TextEncoder().encode(text);
    if (!globalThis.crypto?.subtle) return fallbackPreviewDigest(input);
    const bytes = await globalThis.crypto.subtle.digest('SHA-256', input);
    return Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, '0')).join('');
  };
  const taskPreviewScope = (owner,moduleCode,taskMode) => ({owner:String(owner ?? ''),module:String(moduleCode || ''),mode:String(taskMode || 'realtime')});
  const taskPreviewScopeKey = (prefix,scope) => `${prefix}:${encodeURIComponent(scope.owner)}:${encodeURIComponent(scope.module)}:${encodeURIComponent(scope.mode)}`;
  const TASK_PREVIEW_NAVIGATION_KEY = 'uic_pending_task_editor';
  const rememberTaskPreviewNavigation = (storage,scope) => { if(!scope.owner)return;try{storage?.setItem(TASK_PREVIEW_NAVIGATION_KEY,JSON.stringify(scope));}catch(_){} };
  const clearTaskPreviewNavigation = (storage,owner) => {
    try{const route=JSON.parse(storage?.getItem(TASK_PREVIEW_NAVIGATION_KEY)||'null');if(route?.owner===String(owner ?? ''))storage?.removeItem(TASK_PREVIEW_NAVIGATION_KEY);}catch(_){}
  };
  const readTaskPreviewNavigation = (storage,owner) => {
    try{
      const route=JSON.parse(storage?.getItem(TASK_PREVIEW_NAVIGATION_KEY)||'null');
      if(!route?.owner || route.owner!==String(owner ?? '') || !route.module || !['realtime','scheduled'].includes(route.mode))return null;
      const job=JSON.parse(storage?.getItem(taskPreviewScopeKey('uic_preview_job',route))||'null');
      const submission=JSON.parse(storage?.getItem(taskPreviewScopeKey('uic_pending_submission',route))||'null');
      const matching=record=>record?.owner===route.owner && record?.module===route.module && record?.mode===route.mode && typeof record?.digest==='string';
      return matching(job)&&job.job_id || matching(submission)&&submission.client_request_id ? route : null;
    }catch(_){return null;}
  };
  const createTaskRequestIdentity = ({storage,owner,moduleCode,taskMode,digest=previewIntentDigest}={}) => {
    const scope=taskPreviewScope(owner,moduleCode,taskMode),key=taskPreviewScopeKey('uic_pending_submission',scope);
    let configuration = '', requestId = '', version=0;
    const read = () => {try{const record=JSON.parse(storage?.getItem(key)||'null');return record?.owner===scope.owner && record?.module===scope.module && record?.mode===scope.mode && typeof record?.client_request_id==='string' && typeof record?.digest==='string'?record:null;}catch(_){return null;}};
    const clear = () => {try{storage?.removeItem(key);}catch(_){} };
    const identity={forIntent(intent) {
      const next = JSON.stringify(intent);
      if (next !== configuration || !requestId) {
        configuration = next;
        requestId = globalThis.crypto?.randomUUID?.() || `uic-${Date.now()}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
      }
      return requestId;
    },async prepare(intent) {
      const token=++version,text=JSON.stringify(intent),hash=await digest(text);
      if(token!==version)return null;
      const previous=read();
      if(hash && previous?.digest===hash){configuration=text;requestId=previous.client_request_id;}
      else identity.forIntent(intent);
      if(scope.owner && hash){try{storage?.setItem(key,JSON.stringify({...scope,client_request_id:requestId,digest:hash}));rememberTaskPreviewNavigation(storage,scope);}catch(_){} }
      return requestId;
    },async invalidateIntent(intent) {
      const token=++version,text=JSON.stringify(intent),hash=await digest(text);if(token!==version)return;
      if(read()?.digest!==hash)clear();
      if(configuration!==text){configuration='';requestId='';}
    },acknowledge(){version++;clear();configuration='';requestId='';if(!readTaskPreviewNavigation(storage,scope.owner))clearTaskPreviewNavigation(storage,scope.owner);}};
    return identity;
  };
  const createPreviewLoader = ({api, storage, owner, moduleCode, taskMode, isActive=()=>true, onState=()=>{}, onResult=()=>{}, digest=previewIntentDigest, setTimer=setTimeout, clearTimer=clearTimeout, debounceMs=220, pollMs=500}) => {
    const scope = taskPreviewScope(owner,moduleCode,taskMode);
    const storageKey = taskPreviewScopeKey('uic_preview_job',scope);
    let generation = 0, disposed = false, timer = null, wake = null, currentText = '', inFlight = null, completedJob = false;
    const current = token => !disposed && isActive() && token === generation;
    const emit = (token, state) => { if (current(token)) onState(state); };
    const read = () => { try { const meta=JSON.parse(storage?.getItem(storageKey) || 'null');return meta && meta.owner===scope.owner && meta.module===scope.module && meta.mode===scope.mode && typeof meta.job_id==='string' && typeof meta.digest==='string' ? meta : null; } catch (_) { return null; } };
    const clearStored = () => { try { storage?.removeItem(storageKey);if(!readTaskPreviewNavigation(storage,scope.owner))clearTaskPreviewNavigation(storage,scope.owner); } catch (_) {} };
    const remember = (jobId, hash) => { if (!scope.owner || !hash) return;try { storage?.setItem(storageKey,JSON.stringify({...scope,job_id:jobId,digest:hash}));rememberTaskPreviewNavigation(storage,scope); } catch (_) {} };
    const invalidate = () => {
      generation++; clearTimer(timer); timer=null;
      if (wake) { const resolve=wake;wake=null;resolve(); }
      inFlight=null;
      return generation;
    };
    const pause = token => new Promise(resolve => {
      if (!current(token)) return resolve();
      wake=resolve;timer=setTimer(()=>{timer=null;wake=null;resolve();},pollMs);
    });
    const failed = (token, error, terminal=false) => {
      if (!current(token)) return null;
      if (terminal || ['PREVIEW_JOB_NOT_FOUND','PREVIEW_PROCESS_RESTARTED','PREVIEW_TIMEOUT'].includes(error?.code)) clearStored();
      emit(token,{state:'failed',code:error?.code,message:error?.message || '预览生成失败',retryable:true,retry_after_seconds:error?.detail?.retry_after_seconds || 0});
      return null;
    };
    const accept = (token, result) => {
      if (!current(token)) return null;
      if (!result?.summary || !result?.preview_fingerprint) return failed(token,{message:'预览结果不完整，请重新生成'},true);
      completedJob=true;emit(token,{state:'completed',phase:'finished'});onResult(result);return result;
    };
    const poll = async (token, jobId) => {
      while (current(token)) {
        const job=await api(`/api/uic/realtime/tasks/preview-jobs/${encodeURIComponent(jobId)}`);
        if (!current(token)) return null;
        if (job.state==='completed') return accept(token,job.result);
        if (job.state==='failed' || job.state==='timed_out') return failed(token,job.error,true);
        if (!['queued','running'].includes(job.state)) return failed(token,{message:'预览状态无法识别，请重新生成'},true);
        emit(token,{state:job.state,phase:job.phase || job.state});await pause(token);
      }
      return null;
    };
    const storedFor = async (token, text) => {
      const meta=read();if(!meta)return null;
      const hash=await digest(text);if(!current(token))return null;
      if(!hash || hash!==meta.digest){clearStored();return null;}
      return meta;
    };
    const run = async (token, intent, fresh=false) => {
      if (!current(token)) return null;
      emit(token,{state:'checking',message:'正在检查当前任务配置'});
      if (!(intent.search_selections || []).length && !(intent.survey_selections || []).length) { emit(token,{state:'empty',message:'未生成预览：请至少添加一组有可执行内容的任务配置，未发送预览请求。'});return null; }
      try {
        const text=JSON.stringify(intent), existing=fresh || completedJob ? null : await storedFor(token,text);
        if (!current(token)) return null;
        if (existing) { emit(token,{state:'queued',phase:'queued',message:'正在恢复预览作业',restored:true});return await poll(token,existing.job_id); }
        clearStored();
        emit(token,{state:'loading',message:'正在生成任务预览'});
        completedJob=false;
        const preview=await api('/api/uic/realtime/tasks/preview',{method:'POST',body:intent});
        if (!current(token)) return null;
        if (!preview.job_id) { clearStored();return accept(token,preview); }
        const hash=await digest(text);if(!current(token))return null;
        remember(preview.job_id,hash);
        emit(token,preview.state==='completed'?{state:'loading',phase:preview.phase,message:'正在读取完整预览结果'}:{state:preview.state,phase:preview.phase || preview.state});
        return await poll(token,preview.job_id);
      } catch (error) { return failed(token,error); }
    };
    const restore = async intent => {
      const token=invalidate();currentText=JSON.stringify(intent);
      try {
        const existing=await storedFor(token,currentText);if(!existing || !current(token))return false;
        emit(token,{state:'queued',phase:'queued',message:'正在恢复预览作业',restored:true});await poll(token,existing.job_id);return true;
      } catch (error) { failed(token,error);return true; }
    };
    const generate = (intent,{fresh=false}={}) => {
      const text=JSON.stringify(intent);
      if(inFlight && text===currentText && !fresh)return inFlight;
      const token=invalidate();currentText=text;
      const promise=run(token,JSON.parse(text),fresh);inFlight=promise;
      void promise.finally(()=>{if(inFlight===promise)inFlight=null;});return promise;
    };
    const schedule = intent => {
      const token=invalidate(), text=JSON.stringify(intent);currentText=text;
      emit(token,{state:'stale',message:'配置已更新，正在检查预览范围'});
      timer=setTimer(async()=>{
        timer=null;if(!current(token))return;
        try {
          const existing=await storedFor(token,text);if(!current(token))return;
          if(existing){emit(token,{state:'queued',phase:'queued',message:'正在恢复预览作业',restored:true});await poll(token,existing.job_id);return;}
          if (!(intent.search_selections || []).length && !(intent.survey_selections || []).length) {emit(token,{state:'empty',message:'请至少添加一组有可执行内容的任务配置。'});return;}
          const policy=await api('/api/uic/realtime/tasks/preview-policy',{method:'POST',body:JSON.parse(text)});
          if(!current(token))return;
          if(policy.automatic===true && policy.requires_manual===false) await run(token,JSON.parse(text));
          else emit(token,{state:'manual',estimated_work:policy.estimated_work,message:'当前范围需要手动生成完整预览'});
        } catch(error) {emit(token,{state:'manual',message:`暂时无法判断预览范围：${error.message || '请求失败'}。请手动生成或重试。`,retryable:true});}
      },debounceMs);
    };
    return {schedule,generate,restore,rejectValidation:message=>{const token=invalidate();emit(token,{state:'invalid',message:`未生成预览：${message}`});return null;},invalidate:({discardStored=false}={})=>{if(discardStored)clearStored();const token=invalidate();emit(token,{state:'stale',message:'配置已更新，请等待预览更新或手动生成'});},dispose:()=>{disposed=true;invalidate();}};
  };
  const readableTaskMessage = (message,{organizations=[],serviceModules=[]}={}) => {
    const labels=new Map();
    organizations.forEach(org=>{const id=taskInstitutionId(org),name=institutionName(org);if(id&&name)labels.set(id,name);});
    serviceModules.forEach(module=>{const code=String(module.module_code || '').toLowerCase(),name=module.display_name || module.module_name || module.name;if(code&&name)labels.set(code,String(name));});
    return String(message ?? '').replace(/ORG-[A-Za-z0-9_-]+|[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+/g,token=>labels.get(token) || labels.get(token.toLowerCase()) || token);
  };
  const createTaskCandidateReader = ({request,isActive=()=>true,concurrency=2,sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms))}) => {
    const queue=[],pending=new Map(),delays=[250,750];let running=0,disposed=false,scopeGeneration=0;
    const stale=()=>Object.assign(new Error('任务编辑或机构范围已变化，已停止旧配置读取'),{code:'STALE_TASK_CANDIDATES'});
    const active=()=>!disposed&&isActive();
    const invalidateScope=()=>{scopeGeneration++;while(queue.length){const item=queue.shift();pending.delete(item.key);item.reject(stale());}};
    const current=item=>active()&&item.scope===scopeGeneration;
    const execute=async item=>{
      for(let attempt=0;;attempt++){
        if(!current(item))throw stale();
        try{const result=await request(item.url,item.options);if(!current(item))throw stale();return result;}
        catch(error){
          if(!current(item))throw stale();
          if(!['TASK_CENTER_BUSY','UIC_API_BUSY'].includes(error?.availabilityCode || error?.code)||attempt>=delays.length)throw error;
          await sleep(delays[attempt]);
        }
      }
    };
    const drain=()=>{
      while(running<concurrency&&queue.length){
        const item=queue.shift();running++;
        execute(item).then(value=>{pending.delete(item.key);item.resolve(value);},error=>{pending.delete(item.key);item.reject(error);}).finally(()=>{running--;drain();});
      }
    };
    return {
      read:(url,options)=>{
        if(!active())return Promise.reject(stale());
        const key=JSON.stringify([scopeGeneration,url,options || null]);if(pending.has(key))return pending.get(key);
        const promise=new Promise((resolve,reject)=>queue.push({key,url,options,resolve,reject,scope:scopeGeneration}));pending.set(key,promise);drain();return promise;
      },
      invalidateScope,
      dispose:()=>{disposed=true;invalidateScope();},
    };
  };
  const renderTaskPreviewState = ({status,statusNode,button,summaryNode,box,organizations=[],serviceModules=[]}) => {
    const phases={queued:'预览已提交，正在排队',reading:'正在读取机构配置',computing:'正在计算完整预览',finished:'预览已完成'};
    const message=readableTaskMessage(status.message,{organizations,serviceModules}) || phases[status.phase] || ({checking:'正在检查当前任务配置',loading:'正在生成任务预览',completed:'预览已完成',empty:'未生成预览：没有有效条件',invalid:'未生成预览：配置无效',manual:'尚未生成，点击后生成完整预览',stale:'配置已更新，请重新生成预览'}[status.state]) || '正在生成任务预览';
    const text=status.state==='failed'?`预览失败：${message}${status.retry_after_seconds?`，请 ${status.retry_after_seconds} 秒后重试`:'，可重新生成或重试'}`:message;
    if(statusNode){statusNode.textContent=text;statusNode.setAttribute?.('role','status');statusNode.setAttribute?.('aria-live','polite');}
    if(button){
      button.disabled=['checking','loading','queued','running'].includes(status.state);
      button.textContent=({checking:'正在检查…',loading:'正在生成…',queued:'排队中…',completed:'重新生成预览',failed:'重试生成预览'}[status.state]) || (status.state==='running'?({reading:'读取配置中…',computing:'生成预览中…'}[status.phase] || '正在生成…'):'生成完整预览');
    }
    if(status.state!=='completed'){if(summaryNode)summaryNode.innerHTML='';if(box)box.textContent=text;}
    return text;
  };
  const notifyScopedBackgroundError = (error, {isActive=()=>true, toast=()=>{}} = {}) => {
    if (!isActive()||error?.code==='STALE_TASK_CANDIDATES') return false;
    toast(error?.message || '后台加载失败', true);
    return true;
  };
  const bindTaskDispatchPauseNotice = ({target, notice, moduleCode, taskMode, immediateAvailable=false, api, isActive}) => {
    if (!notice || moduleCode !== 'phishing_website') return () => {};
    let generation = 0;
    const refresh = async () => {
      if (!isActive()) return;
      const request = ++generation;
      let state;
      try { state = await api('/api/uic/tasks/dispatch-pause', {cache:'no-store'}); } catch (_) {}
      if (request !== generation || !isActive()) return;
      const paused = state?.phishing_website === true;
      notice.hidden = !paused;
      notice.textContent = !paused ? '' : taskMode === 'scheduled'
        ? '钓鱼网站任务已暂停下发。'+(immediateAvailable?'立即执行将保存为待下发。':'')+'仍可保存定时任务，暂停期间的到期轮次将保留，供后续补发。'
        : '钓鱼网站任务已暂停下发。仍可提交实时任务，提交后将保存为待下发。';
    };
    target.addEventListener('focus', refresh);
    void refresh();
    return () => { ++generation; target.removeEventListener('focus', refresh); };
  };

  const taskSubmissionLabel = submission => submission?.state === 'pending' && submission.dispatch_paused === true
    ? '已保存，待下发'
    : ({pending:'提交处理中',dispatching:'提交处理中',outcome_unknown:'接收结果待确认',needs_attention:'需要处理（接收结果待确认）',rejected:'提交失败',confirmed:'接收已确认'}[submission?.state] || '接收结果待确认');

  const submissionEscape = value => String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const validateTaskSubmissionReceipt = (result, plan=null) => {
    const batch=result?.submission_batch;
    if(!batch){if(Number(plan?.task_count)>1)throw new Error('未取得全部分组回执，请保留原配置并按原请求编号核对');return null;}
    const states=new Set(['pending','dispatching','outcome_unknown','needs_attention','rejected','confirmed']);
    const items=batch.items,ids=new Set(),kinds=new Set();
    const valid=typeof batch.batch_id==='string'&&batch.batch_id&&result.submission?.submission_id===batch.batch_id&&Array.isArray(items)&&items.length>0&&items.every(item=>{
      const id=item?.submission?.submission_id,kind=item?.kind;
      if(!Object.hasOwn(taskGroupLabels,kind)||typeof id!=='string'||!id||ids.has(id)||kinds.has(kind)||!states.has(item.submission.state))return false;
      ids.add(id);kinds.add(kind);return true;
    });
    if(!valid||(plan&&(Number(plan.task_count)!==items.length||!(plan.groups || []).every(group=>kinds.has(group.kind)))))throw new Error('分组回执不完整，请保留原配置并按原请求编号核对');
    return {batch_id:batch.batch_id,items:items.map(item=>({kind:item.kind,label:item.label || taskGroupLabels[item.kind],submission:item.submission,...(item.task?{task:item.task}:{})}))};
  };
  const taskBatchStorageKey=(owner,moduleCode)=>taskPreviewScopeKey('uic_submission_batch',taskPreviewScope(owner,moduleCode,'realtime'));
  const rememberTaskSubmissionBatch=(storage,owner,moduleCode,batch)=>{
    if(!String(owner??'')||!moduleCode)return;
    storage?.setItem(taskBatchStorageKey(owner,moduleCode),JSON.stringify({owner:String(owner),module:moduleCode,batch}));
  };
  const readTaskSubmissionBatch=(storage,owner,moduleCode)=>{
    try{const record=JSON.parse(storage?.getItem(taskBatchStorageKey(owner,moduleCode)) || 'null');if(record?.owner!==String(owner??'')||record?.module!==moduleCode)return null;return validateTaskSubmissionReceipt({submission:{submission_id:record.batch?.batch_id},submission_batch:record.batch});}catch(_){return null;}
  };
  const submissionActions=item=>item.state==='rejected'&&item.can_retry?`<button class="button secondary small" type="button" data-submission-retry="${submissionEscape(item.submission_id)}">重试此任务</button>`:`<button class="button secondary small" type="button" data-submission-check="${submissionEscape(item.submission_id)}" ${item.can_check?'':'disabled'}>重新核对</button>`;
  const renderTaskSubmissionBatch=batch=>batch?`<div class="task-submission-batch" data-submission-batch="${submissionEscape(batch.batch_id)}"><h3>本次提交 · ${batch.items.length} 个独立任务</h3><p class="hint">每组分别确认；已确认的任务不会随其他组的核对或重试重复提交。</p>${batch.items.map(item=>{
    const task={...item.submission,...(item.submission.task || {}),...(item.task || {})};
    return `<div class="task-submission-group" data-submission-receipt-group="${submissionEscape(item.kind)}"><strong>${submissionEscape(item.label)}</strong><span data-submission-state="${submissionEscape(item.submission.state)}">${submissionEscape(taskSubmissionLabel(item.submission))}</span><span class="task-submission-identifiers">提交编号：${submissionEscape(item.submission.submission_id)}${task?.task_id?`<br>任务编号：${submissionEscape(task.task_id)}`:''}${task?.view_id?`<br>视图编号：${submissionEscape(task.view_id)}`:''}</span><span>${submissionEscape(item.submission.message || '')}</span><div>${item.submission.state==='confirmed'?'':submissionActions(item.submission)}</div></div>`;
  }).join('')}</div>`:'';
  const realtimeSubmissionPlanMarkup=plan=>{
    if(!plan||!Number.isInteger(Number(plan.task_count))||Number(plan.task_count)<1||!Array.isArray(plan.groups))return '';
    return `<div class="task-submission-plan" data-submission-plan><strong>本次将生成 ${Number(plan.task_count)} 个独立任务</strong>${plan.groups.map(group=>`<p data-submission-plan-group="${submissionEscape(group.kind)}">${submissionEscape(group.label)} · ${submissionEscape((group.platforms || []).join('、') || '无测绘平台')} · ${Number(group.organization_count)||0} 家机构 · ${Number(group.query_count)||0} 条测绘语句${group.has_search?' · 含搜索':''}${group.schedule?`<br><span class="hint">${submissionEscape(globalThis.UICScheduleFrequency?.label({schedule_kind:group.schedule.kind,interval_minutes:group.schedule.interval_minutes})||group.schedule.kind)} · 首次：${submissionEscape(scheduleStartInput(group.schedule.first_start_at))}</span>`:''}</p>`).join('')}</div>`;
  };

  const taskSubmissionPlan = (preview,taskMode) => taskMode==='scheduled'?preview?.scheduled_submission_plan:preview?.realtime_submission_plan;
  const scheduledSubmissionPlanMarkup = (plan,{organizations=[],surveyRows=[]}={}) => {
    if(!plan||!Number.isInteger(Number(plan.task_count))||Number(plan.task_count)<1||!Array.isArray(plan.groups)||plan.groups.length!==Number(plan.task_count))return '';
    const label=surveyPlatforms.label;
    return `<div class="task-submission-plan" data-scheduled-submission-plan><strong>本次将保存 ${Number(plan.task_count)} 个独立定时任务</strong><p class="hint">按每个来源设置的频率和首次开始时间分组，之后可分别编辑。新增计划默认启用，按首次开始时间和频率执行；原计划保留启停状态。</p>${plan.groups.some(group=>(group.platforms || []).length)?`<p class="hint" data-scheduled-incremental-hint>${scheduledSurveyHint}${plan.groups.some(group=>(group.platforms || []).some(usesCompletedDays))?` DS、Hunter：${scheduledCalendarHint}`:''}</p>`:''}${plan.groups.map(group=>{
      const org=organizations.find(item=>taskInstitutionId(item)===String(group.institution_id)),name=institutionName(org) || group.institution_name || group.institution_id;
      const sources=(group.sources || []).filter(item=>item.source_kind==='survey').map(item=>item.source);
      const rowPlatforms=row=>platformValues(row).filter(platform=>surveyGroupKind(platform)===group.kind&&
        (!sources.length||sources.includes(platform)));
      const rows=surveyRows.filter(row=>String(row.institution_id || row.org_name)===String(group.institution_id)&&rowPlatforms(row).length);
      const empty=[...new Set(rows.filter(row=>row.picker_initialized&&!row.layout_load_error).flatMap(row=>rowPlatforms(row)
        .filter(platform=>platform!=='ds'&&!(row.in_scope_queries || []).some(item=>item.platform===platform))))];
      const missingDsDomains=group.kind==='ds'&&Number(group.query_count)===0;
      const firstRanges=[...new Set(rows.map(row=>{
        if(row.time_mode===completedCalendarDays&&rowPlatforms(row).some(usesCompletedDays))return '按首次触发时间和频率自动计算';
        let time=surveyRowTime(row,new Date(),'scheduled');
        if(group.kind==='ds')time=dsCalendarDates(time);
        return `${time.start_time || '未设置'} 至 ${time.end_time || '未设置'}`;
      }))];
      return `<p data-scheduled-plan-institution="${submissionEscape(group.institution_id)}" data-submission-plan-group="${submissionEscape(group.kind)}">${submissionEscape(name)} · ${submissionEscape(group.label)} · ${submissionEscape((group.platforms || []).map(label).join('、') || '无测绘平台')} · ${Number(group.query_count)||0} ${group.kind==='ds'?'条 DS 输入（域名及语句）':'条测绘语句'}${group.has_search?' · 含搜索':''}${firstRanges.length?`<br><span class="hint">首次查询范围：${submissionEscape(firstRanges.join('；'))}</span>`:''}${empty.length?`<br><span class="hint">${submissionEscape(empty.map(label).join('、'))}：无可执行语句，不进入本次预览。</span>`:''}${missingDsDomains?'<br><span class="hint">暂无有效官方域名或搜索语句，执行时将跳过 DS。</span>':''}</p>`;
    }).join('')}</div>`;
  };
  const scheduledResultError = () => Object.assign(new Error('未取得完整的定时任务保存结果。当前草稿已保留，请先在定时任务列表核对全部分组和编号，勿直接重复保存。'),{code:'SCHEDULED_SAVE_RESULT_INVALID'});
  const validateScheduledSaveResult = (result,{sourceScheduleId='',plan=null}={}) => {
    const tasks=result?.scheduled_tasks,groups=result?.groups,count=Number(result?.task_count),ids=new Set(),keys=new Set();
    if(!Array.isArray(tasks)||!Array.isArray(groups)||!Number.isInteger(count)||count<1||tasks.length!==count||groups.length!==count||Number(plan?.task_count)!==count||!Array.isArray(plan?.groups)||plan.groups.length!==count)throw scheduledResultError();
    const expected=new Map(plan.groups.map(group=>[group.plan_key || `${group.institution_id}:${group.kind}`,group]));
    for(const task of tasks){
      const id=task?.schedule_id,key=task?.plan_key || `${task?.institution_id}:${task?.group_kind}`;
      if(typeof id!=='string'||!id||ids.has(id)||!Object.hasOwn(taskGroupLabels,task.group_kind)||task.plan_key!==key||keys.has(key)||!expected.has(key)||String(expected.get(key).institution_id)!==String(task.institution_id)||expected.get(key).kind!==task.group_kind||!Number.isInteger(Number(task.row_version))||Number(task.row_version)<1)throw scheduledResultError();
      ids.add(id);keys.add(key);
      const group=groups.find(group=>group.schedule_id===id);
      if(!group||group.kind!==task.group_kind||!group.label||!task.group_label)throw scheduledResultError();
    }
    const source=tasks.find(task=>task.schedule_id===sourceScheduleId);
    if(sourceScheduleId&&(!source||result.scheduled_task?.schedule_id!==sourceScheduleId||Number(result.scheduled_task.row_version)!==Number(source.row_version)))throw scheduledResultError();
    if(new Set(groups.map(group=>group.schedule_id)).size!==count)throw scheduledResultError();
    return result;
  };
  const saveScheduledSource = async ({api,intent,moduleCode,schedule,plan}) => {
    const result=await api('/api/uic/scheduled-tasks',{method:'POST',body:{intent,module_code:moduleCode,schedule}});
    return validateScheduledSaveResult(result,{sourceScheduleId:intent.source_schedule_id,plan});
  };
  const validateScheduledApplyResult = (batch,decisions=[]) => {
    const results=batch?.results;
    if(!Array.isArray(results)||results.length!==decisions.length||Number(batch.task_count)!==decisions.length||!Array.isArray(batch.scheduled_tasks))throw scheduledResultError();
    const seen=new Set(),ids=new Set();
    for(const decision of decisions){
      const key=scheduledPlanKey(decision),item=results.find(item=>scheduledPlanKey(item)===key);
      if(!item||seen.has(key)||item.institution_id!==decision.institution_id||item.action!==decision.action||!item.schedule_id||ids.has(item.schedule_id)||(decision.action!=='create'&&item.schedule_id!==decision.schedule_id))throw scheduledResultError();
      if(decision.plan_key&&(item.plan_key!==decision.plan_key||!Object.hasOwn(taskGroupLabels,item.group_kind)||!item.group_label))throw scheduledResultError();
      if(item.action==='edit'){if(!item.edit_intent_url)throw scheduledResultError();}
      else {
        const task=item.scheduled_task,listed=batch.scheduled_tasks.find(task=>task.schedule_id===item.schedule_id);
        const matchesGroup=entry=>{
          if(entry.save_receipt?.action==='reused')
            return entry.save_receipt.keeper?.schedule_id===entry.schedule_id&&entry.group_kind===item.group_kind&&entry.plan_key===item.plan_key;
          const marker=entry.content_snapshot?.scheduled_group;
          const sourceKey=marker?.version===2?marker.source_schedule_key:null;
          return entry.group_kind===item.group_kind&&
            (sourceKey?marker.kind===item.group_kind&&sourceKey===item.plan_key:entry.plan_key===item.plan_key);
        };
        if(!task||!listed||task.schedule_id!==item.schedule_id||task.institution_id!==item.institution_id||
           listed.institution_id!==item.institution_id||!Number.isInteger(Number(task.row_version))||
           Number(task.row_version)<1||Number(listed.row_version)!==Number(task.row_version)||
           (decision.plan_key&&(!matchesGroup(task)||!matchesGroup(listed))))throw scheduledResultError();
      }
      seen.add(key);ids.add(item.schedule_id);
    }
    if(batch.scheduled_tasks.length!==results.filter(item=>item.action!=='edit').length||new Set(batch.scheduled_tasks.map(task=>task.schedule_id)).size!==batch.scheduled_tasks.length)throw scheduledResultError();
    return batch;
  };
  const scheduledGroupEditIntent = (intent,kind,scopeQueries=[],marker=null) => {
    if(usesTaskContentBinding(intent.content_binding)&&intent.source_schedules?.length)return intent;
    if(kind==='other' && marker && marker.version!==2)return intent;
    if(!Object.hasOwn(taskGroupLabels,kind))return intent;
    const belongs=platform=>surveyGroupKind(platform)===kind;
    const survey=(intent.survey_selections || []).filter(item=>belongs(item.platform));
    const policy={...(intent.selection_policy || {})},known=new Map(scopeQueries.map(item=>[Number(item.survey_query_id),item.platform]));
    for(const selection of intent.survey_selections || [])for(const id of selection.survey_query_ids || [])known.set(Number(id),selection.platform);
    if(Object.keys(policy).length){
      policy.survey_platforms=(policy.survey_platforms || []).filter(belongs);
      policy.excluded_survey_query_ids=(policy.excluded_survey_query_ids || []).filter(id=>survey.length&&(!known.has(Number(id))||belongs(known.get(Number(id)))));
      if(!survey.length){policy.survey_mode='disabled';policy.survey_platforms=[];}
      if(kind!=='search'){policy.keyword_mode='disabled';policy.search_engines=[];policy.excluded_keyword_ids=[];}
      if(policy.reference_snapshot&&typeof policy.reference_snapshot==='object'){
        const snapshot={...policy.reference_snapshot};
        if(kind!=='search')snapshot.keywords=[];
        snapshot.survey_queries=(snapshot.survey_queries || []).filter(item=>kind!=='search'&&(!known.has(Number(item.survey_query_id))||belongs(known.get(Number(item.survey_query_id)))));
        policy.reference_snapshot=snapshot;
      }
    }
    return {...intent,search_selections:kind==='search'?(intent.search_selections || []):[],survey_selections:survey,selection_policy:policy};
  };
  const scheduledResultsKey = (owner,moduleCode) => `uic_scheduled_save_results_v1:${String(owner??'')}:${moduleCode}`;
  const scheduledReceiptLimit = 1000;
  const compactScheduledResults = entries => {
    const byId=new Map();
    for(const entry of entries){
      const items=Array.isArray(entry?.results)?entry.results:Array.isArray(entry?.scheduled_tasks)?entry.scheduled_tasks:[entry];
      for(const item of items.slice(-scheduledReceiptLimit)){
        const source={...(item?.scheduled_task || {}),...item};
        if(!source.schedule_id)continue;
        const receipt={};
        for(const key of ['schedule_id','uic_id','institution_id','plan_key','group_kind','group_label','action'])if(source[key]!=null)receipt[key]=String(source[key]).slice(0,256);
        if(Number(source.row_version)>0)receipt.row_version=Number(source.row_version);
        const previous=byId.get(receipt.schedule_id);byId.delete(receipt.schedule_id);byId.set(receipt.schedule_id,{...previous,...receipt});
      }
    }
    return [...byId.values()].slice(-scheduledReceiptLimit);
  };
  const readScheduledResults = (storage,owner,moduleCode) => {
    try{const record=JSON.parse(storage?.getItem(scheduledResultsKey(owner,moduleCode)) || 'null');return record?.owner===String(owner??'')&&record?.module===moduleCode&&Array.isArray(record.results)?compactScheduledResults(record.results):[];}catch(_){return [];}
  };
  const rememberScheduledResult = (storage,owner,moduleCode,result) => {
    if(!String(owner??'')||!moduleCode||typeof storage?.setItem!=='function')return false;
    try{
      const results=compactScheduledResults([...readScheduledResults(storage,owner,moduleCode),result]);
      storage.setItem(scheduledResultsKey(owner,moduleCode),JSON.stringify({owner:String(owner),module:moduleCode,results}));
      return true;
    }catch(_){return false;}
  };
  const receiptText = (receipt, future=false) => {
    if(!receipt)return '';
    const id=row=>row?.uic_id||row?.schedule_id||'';
    const keeper=id(receipt.keeper), archived=(receipt.archive||receipt.archived||[]).map(id).filter(Boolean);
    let text='';
    if(['reuse','reused'].includes(receipt.action))text=(future?'将复用':'已复用')+'完全相同的任务 '+keeper;
    else if(['updated','update'].includes(receipt.action))text=(future?'将保存到原任务 ':'已保存到原任务 ')+keeper;
    if(archived.length)text+='，'+(future?'将归档':'已归档')+'完全相同的任务 '+archived.join('、');
    return text;
  };
  const duplicatePlanText = plan => [...new Set([
    ...(plan.peers||[]).map(peer=>peer.summary),
    ...(plan.peers?.length?[receiptText(plan,true)]:[]),
  ].filter(Boolean))].join('。');
  const scheduledSaveSummary = result => (result.results || result.scheduled_tasks || []).map(item=>{
    const task=item.scheduled_task||item,detail=receiptText(task.save_receipt);
    return detail||((item.group_label||'')+' '+(task.uic_id||task.schedule_id)+(item.action==='edit'?'（待编辑）':item.action==='create'?(task.enabled?'（新建已启用）':'（新建未启用）'):''));
  }).join('；');

  const taskSubmissionPagination = (submissions=[],pagination={}) => {
    const total=Math.max(0,Number(pagination?.total)||submissions.length),pageSize=Math.max(1,Number(pagination?.page_size)||20);
    const pages=Math.max(1,Math.floor(Number(pagination?.pages)||Math.ceil(total/pageSize)));
    return {total,pages,page:Math.min(pages,Math.max(1,Math.floor(Number(pagination?.page)||1)))};
  };
  const renderTaskSubmissions = (submissions=[],pagination={}) => {
    const escape=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
    const seen=new Set(),items=submissions.filter(item=>item?.submission_id&&item.state!=='confirmed'&&!seen.has(item.submission_id)&&seen.add(item.submission_id));
    const {total,pages,page}=taskSubmissionPagination(items,pagination);
    if(!items.length&&!total)return '';
    const pager=`<div class="record-pager"><span>共 ${total} 条 · 第 ${page} / ${pages} 页</span><div class="button-row"><button class="button secondary small" type="button" data-submission-page="${Math.max(1,page-1)}" ${page<=1?'disabled':''}>上一页提交</button><button class="button secondary small" type="button" data-submission-page="${Math.min(pages,page+1)}" ${page>=pages?'disabled':''}>下一页提交</button>${pageJump().renderJump({page,pages,label:'待确认提交'})}</div></div>`;
    return `<div class="panel-head"><div><h2>待确认提交</h2><p>提交处理中或接收结果待确认的记录会保留在这里；重新核对沿用原提交编号。</p></div></div><div class="table-wrap"><table class="table"><thead><tr><th>提交编号</th><th>机构</th><th>状态</th><th>说明</th><th>更新时间</th><th>操作</th></tr></thead><tbody>${items.map(item=>`<tr><td>${escape(item.submission_id)}${item.submission_group?`<small class="cell-subtitle">${escape(item.submission_group.label || item.submission_group.kind)}</small>`:''}</td><td>${escape((item.org_names||[]).join('、'))||'—'}</td><td>${escape(taskSubmissionLabel(item))}</td><td>${escape(item.message)||'—'}</td><td>${escape(item.updated_at||item.created_at)||'—'}</td><td>${submissionActions(item)}</td></tr>`).join('')||'<tr><td colspan="6" class="empty">暂无待确认提交</td></tr>'}</tbody></table></div>${pager}`;
  };
  const initializeTaskHistory = ({document:pageDocument,api,toast,taskRecordState,loadTaskRecords,renderTaskRecordRows,renderTaskBasicInfo,renderTaskRecordPager,onTaskData=()=>{},isActive=()=>true,owner='',moduleCode='',storage=globalThis.sessionStorage,optimizedRefresh=null,filterMode='realtime'}) => {
    const deps={},checks=new Map();
    let disposed=false,refreshVersion=0,lastSubmissions=[],lastPagination={},batchLoaded=false,batchRefreshVersion=0;
    let latestBatch=readTaskSubmissionBatch(storage,owner,moduleCode);
    const refreshBatch=async()=>{
      if(!latestBatch)return;const id=latestBatch.batch_id,token=++batchRefreshVersion;
      try{const result=await api(`/api/uic/realtime/submissions/${encodeURIComponent(id)}`);if(!active()||token!==batchRefreshVersion||latestBatch?.batch_id!==id)return;const batch=validateTaskSubmissionReceipt(result);if(batch){latestBatch=batch;rememberTaskSubmissionBatch(storage,owner,moduleCode,batch);}}
      catch(error){if(active()&&token===batchRefreshVersion)batchRefreshError='回执状态刷新失败，仍显示上次记录；可刷新状态重新核对。';}
    };
    let batchRefreshError='';
    const applyBatchActionReceipt=(result,sourceId,action)=>{
      if(!latestBatch)return;
      let batch;
      if(result?.submission_batch)batch=validateTaskSubmissionReceipt(result);
      else {
        const submission=result?.submission,original=latestBatch.items.find(item=>item.submission.submission_id===sourceId);
        if(!original)return;
        if(!submission?.submission_id||(submission.submission_id!==sourceId&&!(action==='retry'&&submission.retry_of_submission_id===sourceId)))throw new Error('此组回执不完整，请按原提交编号重新核对');
        batch=validateTaskSubmissionReceipt({submission:{submission_id:latestBatch.batch_id},submission_batch:{batch_id:latestBatch.batch_id,items:latestBatch.items.map(item=>item===original?{kind:item.kind,label:item.label,submission,...(result.task?{task:result.task}:{})}:item)}});
      }
      if(batch?.batch_id!==latestBatch.batch_id)throw new Error('回执批次不匹配，请按原提交编号重新核对');
      ++batchRefreshVersion;latestBatch=batch;rememberTaskSubmissionBatch(storage,owner,moduleCode,batch);renderSubmissions(lastSubmissions,lastPagination);
    };
    const active=()=>!disposed&&isActive();
    const renderSubmissions = (submissions,pagination) => {
      if(!active())return;
      const box=pageDocument.querySelector('#taskSubmissionList');if(!box)return;
      const restore=globalThis.UICTaskCenterRefresh?.preserveDom(box);
      taskRecordState.submission_page=taskSubmissionPagination(submissions||[],pagination).page;
      lastSubmissions=submissions||[];lastPagination=pagination;
      box.innerHTML=renderTaskSubmissionBatch(latestBatch)+(batchRefreshError?`<p class="hint" role="status">${batchRefreshError}</p>`:'')+renderTaskSubmissions(submissions||[],pagination);box.hidden=!box.innerHTML;
      if(latestBatch&&!batchLoaded){batchLoaded=true;void refreshBatch().then(()=>{if(active())renderSubmissions(lastSubmissions,lastPagination);});}
      pageJump().bindJump(box,{onJump:async number=>{if(!active())return;taskRecordState.submission_page=number;await refreshTaskRecords();},onError:error=>toast(error.message,true)});
      box.querySelectorAll('[data-submission-page]').forEach(button=>button.onclick=async()=>{
        if(!active()||button.disabled)return;
        taskRecordState.submission_page=Number(button.dataset.submissionPage);
        await refreshTaskRecords();
      });
      box.querySelectorAll('[data-submission-retry]').forEach(button=>{
        const id=button.dataset.submissionRetry;if(!id)return;
        if(checks.has(id)){button.disabled=true;button.textContent='重试中…';}
        button.onclick=async()=>{
          if(!active()||button.disabled||checks.has(id))return;button.disabled=true;button.textContent='重试中…';
          const request=api(`/api/uic/realtime/submissions/${encodeURIComponent(id)}/retry`,{method:'POST'});checks.set(id,request);
          try{const result=await request;if(active()){applyBatchActionReceipt(result,id,'retry');await refreshTaskRecords({force:true});}}
          catch(error){if(active())toast(error.message || '此任务重试失败，请按原提交编号重新核对',true);}
          finally{checks.delete(id);if(active())renderSubmissions(lastSubmissions,lastPagination);}
        };
      });
      box.querySelectorAll('[data-submission-check]').forEach(button=>{
        const id=button.dataset.submissionCheck;
        if(checks.has(id)&&!button.disabled){button.disabled=true;button.textContent='核对中…';}
        button.onclick=async()=>{
          if(!active()||button.disabled||checks.has(id))return;
          button.disabled=true;button.textContent='核对中…';
          const request=api(`/api/uic/realtime/submissions/${encodeURIComponent(id)}/check`,{method:'POST'});checks.set(id,request);
          try{const result=await request;if(active()){applyBatchActionReceipt(result,id,'check');await refreshTaskRecords({force:true});}}
          catch(error){if(active())toast(error.message||'核对失败，请稍后按原编号重试',true);}
          finally{checks.delete(id);if(active()){button.disabled=false;button.textContent='重新核对';box.querySelectorAll('[data-submission-check]').forEach(current=>{if(current.dataset.submissionCheck===id&&current.textContent==='核对中…'){current.disabled=false;current.textContent='重新核对';}});}}
        };
      });
      restore?.();
    };
    const bindTaskRecordCopyActions = () => {
      pageDocument.querySelectorAll('[data-copy-value]').forEach(button => button.onclick = async () => { try { await navigator.clipboard.writeText(button.dataset.copyValue); toast('执行标识已复制'); } catch (_) { toast('复制失败，请手动复制', true); } });
    };
    const bindTaskRecordActions = () => {
      pageJump().bindJump(pageDocument.querySelector('#taskRecordPager'),{onJump:async number=>{if(!active())return;taskRecordState.page=number;await refreshTaskRecords();},onError:error=>toast(error.message,true)});
      pageDocument.querySelectorAll('[data-task-page]').forEach(button => button.onclick = async () => { if (button.disabled) return; taskRecordState.page = Number(button.dataset.taskPage); await refreshTaskRecords(); });
      pageDocument.querySelectorAll('[data-task-detail]').forEach(button => button.onclick = async () => {
        const row = pageDocument.querySelector(`[data-task-detail-row="${button.dataset.taskDetail}"]`); if (!row) return;
        row.hidden = !row.hidden; button.textContent = row.hidden ? '详情' : '收起';
        if(!row.hidden&&!row.dataset.loaded&&renderTaskBasicInfo){
          const cell=row.querySelector('td');cell.innerHTML='<div class="empty" role="status">正在加载完整配置…</div>';
          button.disabled=true;
          try{const result=await api(`/api/uic/realtime/tasks/${encodeURIComponent(button.dataset.taskDetail)}`);
            if(!isActive()||pageDocument.querySelector(`[data-task-detail-row="${button.dataset.taskDetail}"]`)!==row)return;
            cell.innerHTML=renderTaskBasicInfo(result.task);row.dataset.loaded='1';bindTaskRecordCopyActions();
          }catch(error){if(isActive()){cell.textContent='配置加载失败，请收起后重试';toast(error.message,true);}}
          finally{button.disabled=false;}
        }

      });
      pageDocument.querySelectorAll('[data-delete-task]').forEach(button => button.onclick = async () => {
        if (button.disabled || !window.confirm('确定永久删除该任务吗？这将同时删除 ReconFlow 记录、实时 API 主任务、所有子任务和结果，且不可恢复。')) return;
        button.disabled = true;
        try { await api(`/api/uic/realtime/tasks/${button.dataset.deleteTask}`, {method: 'DELETE'}); toast('任务及其实时数据已删除'); }
        catch (error) { toast(error.message.includes('执行中') ? '任务已开始执行，不能删除，列表已刷新。' : error.message, true); }
        await refreshTaskRecords();
      });
      bindTaskRecordCopyActions();
    };
    const refreshTaskRecords = async ({force=false,action='filter'}={}) => {
      const version=++refreshVersion;
      if(optimizedRefresh){batchLoaded=true;batchRefreshError='';await Promise.all([optimizedRefresh({force,action}),refreshBatch()]);if(active()&&version===refreshVersion)renderSubmissions(lastSubmissions,lastPagination);return;}
      batchLoaded=true;batchRefreshError='';
      const [loaded]=await Promise.all([loadTaskRecords({force}),refreshBatch()]);
      if(!active()||version!==refreshVersion)return;
      const data = loaded?.tasksData || loaded;
      onTaskData(data);
      pageDocument.querySelector('#taskRecordRows').innerHTML = renderTaskRecordRows(data.tasks || []);
      pageDocument.querySelector('#taskRecordPager').innerHTML = renderTaskRecordPager(data.pagination || {page:1,pages:1,total:0});
      renderSubmissions(data.submissions || [],data.submission_pagination);
      bindTaskRecordActions();
    };
    deps.bindTaskRecordActions = bindTaskRecordActions;
    pageDocument.querySelector('#refreshTasks').onclick = async () => { await refreshTaskRecords({force:true}); toast('任务状态已刷新'); };
    const filterBindings = [
      ['#taskFilterQuery', 'q', true], ['#taskFilterOrg', 'org_name', true], ['#taskFilterCreator', 'creator', true],
      ['#taskFilterStatus', 'status'], ['#taskFilterCreatedFrom', 'created_from'], ['#taskFilterCreatedTo', 'created_to'],
      ['#taskFilterPriority', 'priority'], ['#taskFilterExpired', 'expired'],
    ];
    let filterTimer = null;
    const manualFilters=Boolean(pageDocument.querySelector('#taskFilterSearch'));
    if(!manualFilters)filterBindings.forEach(([selector, key, debounce]) => {
      const control = pageDocument.querySelector(selector); if (!control) return;
      const update = () => { if(!active())return; taskRecordState[key] = control.value.trim(); taskRecordState.page = 1; taskRecordState.submission_page = 1; refreshTaskRecords(); };
      control[debounce ? 'oninput' : 'onchange'] = () => { clearTimeout(filterTimer); filterTimer = setTimeout(update, debounce ? 280 : 0); };
    });
    pageDocument.querySelector('#taskFilterReset').onclick = async () => {
      Object.assign(taskRecordState, {page:1, submission_page:1, q:'', org_name:'', status:'', creator:'', created_from:'', created_to:'', priority:'', expired:''});
      filterBindings.forEach(([selector]) => { const control=pageDocument.querySelector(selector); if(control)control.value=''; });
      await refreshTaskRecords();
    };
    if(manualFilters)window.UICTaskCenter.bindFilters(pageDocument,filterMode,taskRecordState,()=>refreshTaskRecords());
    bindTaskRecordActions();

    return {bindTaskRecordActions,refreshTaskRecords,renderSubmissions,dispose:()=>{disposed=true;refreshVersion++;clearTimeout(filterTimer);}};
  };


  function taskEditorScope(institutionId, searchRows, surveyRows) {
    const sources=(rows,key)=>[...new Set(rows.filter(row=>String(row.institution_id||row.org_name)===String(institutionId)).flatMap(row=>row[key]||[]))];
    return {engines:sources(searchRows,'engines'),platforms:sources(surveyRows,'platforms')};
  }

  // The editor owns a disposable working copy. Only explicit save returns mutations.
  const createCoreContentDraft=(catalog,binding={version:1,mode:SAVED_TASK_CONTENT_MODE,overrides:[]})=>{
    const clone=value=>JSON.parse(JSON.stringify(value)), base=clone(binding);
    const identity=entry=>JSON.stringify([entry.source_kind,entry.platform||'',entry.entry_id]);
    const indexEntries=current=>{
      const draft=clone(current);
      const rows=[...(draft.search_entries||[]).map(entry=>({...entry,source_kind:'search'})),...Object.entries(draft.survey_entries||{}).flatMap(([platform,items])=>items.map(entry=>({...entry,source_kind:'survey',platform})))];
      for(const entry of rows){const parts=[];for(const part of entry.parts||[]){if(part.core&&(!parts.length||parts[parts.length-1].core))parts.push({text:''});parts.push(part);}if(parts[parts.length-1]?.core)parts.push({text:''});entry.parts=parts;}
      return new Map(rows.map(entry=>[identity(entry),entry]));
    };
    let originals=indexEntries(catalog),entries=indexEntries(catalog);
    let cores=new Map((catalog.cores||[]).map(core=>[core.binding_key,clone(core)]));
    let originalCoreTexts=new Map((catalog.cores||[]).map(core=>[core.binding_key,core.core_text]));
    const changed=new Set(),removed=new Map(),surveyEdits=new Map(),taskSurveyEdits=new Map();
    let taskSurveyId=0;
    const surveyKey=(entry,query=entry.query??entry.value)=>JSON.stringify([entry.platform,query,entry.es_query_param||'']);
    const references=new Map((base.references||[]).map(item=>[item.reference_id,item]));
    const ref=entry=>({institution_id:catalog.institution_id,source_kind:entry.source_kind,...(entry.platform?{platform:entry.platform}:{}),entry_id:entry.entry_id});
    const value=entry=>{
      const key=identity(entry);
      if(entry.source==='task')return taskSurveyEdits.get(surveyKey(entry))??entry.value;
      if(entry.reference_id&&references.has(entry.reference_id)){
        return moduleKeywordUI().affixExample(entry.prefix||'',entry.suffix||'',references.get(entry.reference_id).core_text);
      }
      if(surveyEdits.has(key))return surveyEdits.get(key);
      if(entry.source_kind==='survey'&&typeof entry.value==='string'&&!changed.has(key)&&
         !entry.parts.some(part=>part.core&&cores.get(part.core)?.core_text!==originalCoreTexts.get(part.core)))return entry.value;
      return (entry.parts||[]).map(part=>{
        if(!part.core)return part.text||'';
        const word=cores.get(part.core)?.core_text??part.value??'';
        if(part.codec==='query_quote')return word.replaceAll('\\','\\\\').replaceAll('"','\\"');
        if(part.codec==='query_single_quote')return word.replaceAll('\\','\\\\').replaceAll("'","\\'");
        if(part.codec==='query_bare'&&!/^[\w.-]+$/u.test(word))return '"'+word.replaceAll('\\','\\\\').replaceAll('"','\\"')+'"';
        return word;
      }).join('');
    };
    const find=(kind,platform,id)=>entries.get(identity({source_kind:kind,platform,entry_id:id}));
    const coreUpdates=()=>(catalog.cores||[]).filter(core=>core.core_text!==cores.get(core.binding_key)?.core_text).map(core=>({binding_key:core.binding_key,core_key:core.core_key,revision:core.revision,core_text:cores.get(core.binding_key).core_text}));
    const refresh=next=>{
      const nextEntries=indexEntries(next), nextOriginals=indexEntries(next), nextCores=new Map((next.cores||[]).map(core=>[core.binding_key,clone(core)]));
      const conflict=()=>{throw new Error('机构内容已变化，当前草稿已保留，请重新打开后检查。');};
      for(const update of coreUpdates()){
        const core=nextCores.get(update.binding_key);
        if(!core||core.revision!==update.revision)conflict();
        core.core_text=update.core_text;
      }
      for(const key of changed){
        if(!nextEntries.has(key)||JSON.stringify(originals.get(key).parts)!==JSON.stringify(nextOriginals.get(key).parts))conflict();
        nextEntries.get(key).parts=entries.get(key).parts;
      }
      for(const key of surveyEdits.keys()){
        if(entries.get(key)?.library_target?.revision!==nextEntries.get(key)?.library_target?.revision)conflict();
      }
      // A library refresh must leave the dialog's task-only changes intact.
      const librarySurveys=new Set();
      for(const [key,entry] of nextEntries){
        if(entry.source==='task')nextEntries.delete(key);
        else if(entry.source_kind==='survey'&&!removed.has(key))librarySurveys.add(surveyKey(entry));
      }
      for(const [key,entry] of entries){
        if(entry.source!=='task')continue;
        const queryKey=surveyKey(entry);
        if(!librarySurveys.has(queryKey)||taskSurveyEdits.has(queryKey))nextEntries.set(key,entry);
      }
      catalog=next; originals=nextOriginals; entries=nextEntries; cores=nextCores;
      originalCoreTexts=new Map((next.cores||[]).map(core=>[core.binding_key,core.core_text]));
    };
    return {
      refresh,
      forgetLibraryTarget:target=>{
        const original=target.source==='core'&&(catalog.cores||[]).find(core=>core.core_key===target.id);
        for(const [key,entry] of entries){
          const item=entry.library_target;
          const deleted=item?.source===target.source&&item.id===target.id;
          if(deleted){entries.delete(key);surveyEdits.delete(key);}
          if(deleted||
            (original&&entry.parts.some(part=>part.core===original.binding_key)))changed.delete(key);
        }
        if(original)cores.set(original.binding_key,clone(original));
      },
      setExclusions:items=>{base.excluded_entries=clone(items);},
      addTaskSurveys:(items,{generated=false}={})=>{
        if(!items.length)return;
        const additions=base.survey_additions||[];
        const known=new Set([
          ...additions.filter(row=>row.institution_id===catalog.institution_id).map(row=>surveyKey(row)),
          ...[...entries.values()].filter(entry=>entry.source_kind==='survey'&&!removed.has(identity(entry)))
            .map(entry=>surveyKey(entry,value(entry))),
        ]);
        for(const {platform,query,es_query_param} of items){
          const mode=platform==='es'&&(generated||es_query_param==='phrase')?{es_query_param:'phrase'}:{};
          const addition={institution_id:catalog.institution_id,platform,query,...mode};
          const key=surveyKey(addition);
          if(known.has(key))continue;
          known.add(key);
          additions.push(addition);
          const entry={entry_id:'draft-survey-'+ ++taskSurveyId,source_kind:'survey',source:'task',platform,value:query,parts:[],generated,...mode};
          entries.set(identity(entry),entry);
        }
        base.survey_additions=additions;
      },
      includesOrigin:key=>[...references.values()].some(ref=>ref.institution_id===catalog.institution_id&&ref.origin_keyword_key===key),
      reference:ref=>{if(ref.institution_id===catalog.institution_id)references.set(ref.reference_id,clone(ref));},
      referenceText:id=>references.get(id)?.core_text||'',
      setReferenceText:(id,text)=>{if(references.has(id))references.get(id).core_text=text;},
      remove:(kind,platform,id)=>{
        const entry=find(kind,platform,id);
        if(!entry)return;
        if(kind==='survey'){
          const key=surveyKey(entry);
          // A matching library entry may hide its original task-only copy.
          if(entry.source==='task'||!taskSurveyEdits.has(key)){
            taskSurveyEdits.delete(key);
            if(base.survey_additions)base.survey_additions=base.survey_additions.filter(row=>row.institution_id!==catalog.institution_id||surveyKey(row)!==key);
            for(const [id,row] of entries)if(row.source==='task'&&surveyKey(row)===key)entries.delete(id);
          }
          if(entry.source==='task')return;
        }
        const key=identity(entry);removed.set(key,ref(entry));changed.delete(key);surveyEdits.delete(key);
      },
      setSurveyText:(platform,id,text)=>{
        const entry=find('survey',platform,id);
        if(entry?.source==='task'){
          const key=surveyKey(entry);
          if(text===entry.value)taskSurveyEdits.delete(key);else taskSurveyEdits.set(key,text);
          return;
        }
        if(!entry?.library_target)throw new Error('这条测绘语句尚未入库');
        const key=identity(entry);
        surveyEdits.delete(key);
        if(text.trim()!==value(entry).trim())surveyEdits.set(key,text);
      },
      coreValue:key=>cores.get(key)?.core_text||'',
      setCore:(key,text)=>{if(!cores.has(key))throw new Error('核心词归属已变化，请重新打开');cores.get(key).core_text=text;},
      setText:(kind,platform,id,index,text)=>{const entry=find(kind,platform,id);if(!entry||entry.parts[index]?.core)throw new Error('内容片段已变化');entry.parts[index].text=text;changed.add(identity(entry));},
      page:(kind,platform,query,pageNumber=1,platforms=Object.keys(catalog.survey_entries||{}))=>{
        const needle=String(query||'').trim().normalize('NFKC').toLocaleLowerCase();
        const matches=[...entries.values()].filter(entry=>!removed.has(identity(entry))&&entry.source!=='official_domain'&&entry.source_kind===kind&&(kind==='search'||(platforms.includes(entry.platform)&&(!platform||entry.platform===platform))))
          .map(entry=>({...entry,value:value(entry)})).filter(entry=>entry.value.normalize('NFKC').toLocaleLowerCase().includes(needle));
        if(kind==='survey')matches.sort((left,right)=>Number(Boolean(right.generated))-Number(Boolean(left.generated)));
        const pages=Math.max(1,Math.ceil(matches.length/8)),page=Math.min(Math.max(1,pageNumber),pages);
        return {items:matches.slice((page-1)*8,page*8),page,pages,total:matches.length};
      },
      payload:()=>{
        const overrides=(base.overrides||[]).filter(item=>item.institution_id!==catalog.institution_id||(!changed.has(identity(item))&&!removed.has(identity(item))&&!surveyEdits.has(identity(item))));
        for(const key of changed){const entry=entries.get(key);overrides.push({...ref(entry),parts:clone(entry.parts)});}
        const excluded_entries=[...(base.excluded_entries||[]),...removed.values()];
        const survey_updates=[...surveyEdits].map(([key,query])=>{
          const {entry_id,platform,library_target}=entries.get(key);
          return {entry_id,platform,revision:library_target.revision,query};
        });
        const content_binding={...base,overrides,...(references.size?{references:[...references.values()].map(clone)}:{}),...(excluded_entries.length?{excluded_entries}:{})};
        if(taskSurveyEdits.size)content_binding.survey_additions=(base.survey_additions||[]).map(row=>row.institution_id===catalog.institution_id
          ? {...row,query:taskSurveyEdits.get(surveyKey(row))??row.query}:row);
        return {revision:catalog.revision,core_updates:coreUpdates(),...(survey_updates.length?{survey_updates}:{}),content_binding};

      },
    };
  };

  const taskPageApi = {usesModuleTaskEditor,createCoreContentDraft,usesCoreTaskEditor,scheduleStartInput,normalizeTaskName,readableTaskMessage,createTaskCandidateReader,initializeTaskHistory, readTaskPreviewNavigation, clearTaskPreviewNavigation, createPreviewLoader, createTaskRequestIdentity, DEFAULT_TASK_PRIORITY, institutionLabel, taskInstitutionLabel, LAST_INSTITUTION_SELECTION_STORAGE_KEY, taskDraftKey, scheduleEditKey, precreatedContentEditKey, precreatedContentEditRouteKey, clearTaskEditorState, buildPrecreatedContentEditContext, readPrecreatedContentEditState, readPrecreatedContentEditContext, resolvePrecreatedContentEditNavigation, consumePrecreatedContentEditNavigation, precreatedEditorLock, clearPrecreatedContentEditorState, recoverPrecreatedContentEdit, savePrecreatedContent, cancelPrecreatedContentEdit, resolveInstitutionReturnTarget, pickerSelectionState, defaultSelectedOrganizations, scopePickerSummary, specificScopePresentation, ensureTaskConditionRows, prepareTaskConditionRows, normalizeSearchRows, normalizeOrganizationName, institutionRank, filterInstitutionCandidates, rankInstitutionCandidates, readRecentInstitutions, rememberRecentInstitutions, readLastInstitutionSelection, rememberLastInstitutionSelection, organizationOptionPlan, normalizeRowsForSelectedOrganizations, resolveOrganizationCapability, markOrganizationConfigurationAvailable, hydrateTaskInstitutionCapabilities, searchCapabilityWarning, surveyCapabilityWarning, resolveTaskOrganization, normalizeScheduleEditContext, buildScheduleEditContext, scheduleEditValue, buildTaskCenterSchedule, parseLegacyScheduleEditContext, resolveLegacyScheduleEditNavigation, hydrateOrganizationCandidates, selectedInstitutionIds, updateDynamicExclusions, selectionPolicy, institutionSelectionPlans, profileMarkup, profileSections, taskModuleCopy, taskModuleTaskOptions, taskOptionExecutionEngines, buildPreflightBody, buildPreflightDecisions, preflightOutcomeState, dedupeCandidates, loadSearchScopeCandidates, loadSurveyScopeCandidates, buildSurveySelections, groupScheduleEditSurveyRows, restoreScheduleEditSurveyGroups, expandAllSurveyTemplates, resetRowScope, resetAllInstitutionTemplates, isScopeCurrent, applyReadOnlyControls, previewSummaryMarkup, previewWarningsMarkup, readablePreviewRequest, notifyScopedBackgroundError};
  taskPageApi.taskEditorScope = taskEditorScope;
  taskPageApi.scheduledSaveSummary = scheduledSaveSummary;
  taskPageApi.filterDisabledTaskConditionRows = filterDisabledTaskConditionRows;
  taskPageApi.formatInvalidTaskReferences = formatInvalidTaskReferences;
  Object.assign(taskPageApi,{bindTaskDispatchPauseNotice,renderTaskSubmissions,taskSubmissionLabel,validateTaskSubmissionReceipt,renderTaskSubmissionBatch,realtimeSubmissionPlanMarkup,rememberTaskSubmissionBatch,readTaskSubmissionBatch,taskSubmissionPlan,scheduledSubmissionPlanMarkup,validateScheduledSaveResult,saveScheduledSource,validateScheduledApplyResult,scheduledGroupEditIntent,rememberScheduledResult,readScheduledResults});
  Object.assign(taskPageApi,{resolveTaskConditionRows,buildTaskIntent,renderTaskPreviewState,loadScopedInstitutionCandidates,initializeCandidateScope,hydrateLayoutCandidateRow,refreshInstitutionTemplateScopes,defaultSurveyTimeRange,surveyRowTime,hunterTimeHint,hydrateScheduleEditSurveyRows,restoreScheduleEditTimeModes});
  Object.assign(taskPageApi,{compactTaskDraft,persistTaskDraft,compactStoredTaskDrafts,clearTaskDrafts});
  if (typeof window !== 'undefined') window.UICTaskPage = taskPageApi;
  if (typeof module !== 'undefined' && module.exports) module.exports = taskPageApi;

  if (typeof window === 'undefined') return;

  window.initializeTaskCreationPage = function ({api, escapeHtml, toast, renderTasks, renderShell, tasks, orgs, serviceModules, user, taskModuleContext, activeModuleCode, canManageActiveModule, localDateTime, now, yesterday, taskRecordState, loadTaskRecords, renderTaskRecordRows, renderTaskBasicInfo, renderTaskRecordPager, taskMode='realtime', scheduleCreateContext=null, precreatedContentEditContext=null, deps={}}) {
    const pageDocument = deps.document || document, pickerApi = deps.picker || window.UICSearchPicker, taskRowsApi = deps.taskRows || window.UICTaskRows;
    let editorDisposed=false,scheduledSubmitting=false,submitting=false;
    const activeScope=typeof deps.isActive === 'function' ? deps.isActive : () => pageDocument.body?.isConnected !== false;
    const isPageActive=()=>!editorDisposed&&activeScope();
    if (!pickerApi || !taskRowsApi) throw new Error('任务编辑依赖未加载');
    const scheduleFrequency = globalThis.UICScheduleFrequency;
    if (!scheduleFrequency) throw new Error('定时频率依赖未加载');
    const form = pageDocument.querySelector('#taskForm');
    const searchBody = pageDocument.querySelector('#searchTaskRows');
    const surveyBody = pageDocument.querySelector('#surveyTaskRows');
    const previewBox = pageDocument.querySelector('#taskPayloadPreview');
    const previewSummary = pageDocument.querySelector('#taskPreviewSummary');
    const searchPickers = new Map(), surveyPickers = new Map();
    let selectedOrganizations = [], previewLoader = null, immediatePreviewLoader = null, searchRenderVersion = 0, surveyRenderVersion = 0, missingSummaryGeneration = 0;
    activeModuleCode = activeModuleCode || taskModuleContext?.activeModuleCode || '';
    // An in-flight realtime draft still needs its original scope and request ID.
    const draftMode=deps.resumeRealtime?'realtime':taskMode;
    const requestIdentity = createTaskRequestIdentity({storage:sessionStorage,owner:user?.user_id,moduleCode:activeModuleCode,taskMode:draftMode});
    const activeModule = (serviceModules || []).find(module => module.module_code === activeModuleCode) || {};
    let precreatedContentEdit = precreatedEditorLock(precreatedContentEditContext, {taskMode,activeModuleCode}).active
      ? normalizeScheduleEditContext(precreatedContentEditContext, orgs) : null;
    const draftStorageKey = taskDraftKey(activeModuleCode, draftMode);
    let draftStorageWarningShown=false;
    const warnDraftStorage=()=>{if(!draftStorageWarningShown){draftStorageWarningShown=true;toast('浏览器空间不足或禁止保存草稿，当前填写内容仍可继续创建；离开或刷新页面可能丢失未保存内容。',true);}};
    compactStoredTaskDrafts(sessionStorage);
    let planningWarnings = [], migratedLegacyDraft = false;
    let savedDraft = {};
    try {
      const scopedDraft = sessionStorage.getItem(draftStorageKey), legacyDraft = scopedDraft || draftMode !== 'realtime' ? null : sessionStorage.getItem(LEGACY_DRAFT_KEY);
      savedDraft = JSON.parse(scopedDraft || legacyDraft || '{}'); migratedLegacyDraft = Boolean(!scopedDraft && legacyDraft);
    } catch (_) { savedDraft = {}; }
    let scheduleEdit = null;
    try { scheduleEdit = taskMode === 'scheduled' && !deps.freshCreation ? JSON.parse(sessionStorage.getItem(scheduleEditKey(activeModuleCode)) || 'null') : null; } catch (_) { scheduleEdit = null; }
    if (scheduleEdit?.intent) scheduleEdit = normalizeScheduleEditContext(scheduleEdit, orgs);
    const editContext = precreatedContentEdit?.intent ? precreatedContentEdit : scheduleEdit?.intent ? scheduleEdit : null;
    const immediateButton = taskMode === 'scheduled' && !editContext ? pageDocument.querySelector('#submitImmediateTask') : null;
    const coreMode = usesCoreTaskEditor(activeModuleCode, editContext);
    const taskSurveyPlatforms = activeModuleCode === 'phishing_website' && coreMode ? [...PLATFORMS, 'ds'] : PLATFORMS;
    const sourceTiming = coreMode && sourceTimingModules.includes(activeModuleCode);
    const moduleMode=usesModuleTaskEditor(editContext)&&Boolean(moduleKeywordUI());
    const activeTaskOptions = taskModuleTaskOptions(activeModuleCode, {coreMode,moduleMode});
    const activeTaskOptionValues = optionValues(activeTaskOptions.optionValues);
    const canUseSurvey = Boolean(activeTaskOptions.survey);
    if(!canUseSurvey)for(const context of [scheduleEdit,precreatedContentEdit,savedDraft.editContext,savedDraft.precreatedContentEditContext]){
      const intent=context?.intent;if(!intent)continue;
      intent.survey_selections=[];
      if(intent.selection_policy)intent.selection_policy={...intent.selection_policy,survey_mode:'disabled',survey_platforms:[]};
      if(intent.content_binding)intent.content_binding=filterTaskContentBinding(intent.content_binding,item=>item.source_kind!=='survey');
      if(intent.source_schedules)intent.source_schedules=intent.source_schedules.filter(item=>item.source_kind!=='survey');
    }
    let hydrateScheduleEditSurveyGrouping = false;
    if (!precreatedContentEdit?.intent && scheduleEdit?.intent) {
      const intent = scheduleEdit.intent;
      const sameEditDraft = savedDraft.editContext?.intent?.source_schedule_id
        && savedDraft.editContext.intent.source_schedule_id === intent.source_schedule_id;
      if (!sameEditDraft) {
        hydrateScheduleEditSurveyGrouping = true;
        const resolvedOrgName = scheduleEdit.organization_resolution?.matched ? scheduleEdit.organization_resolution.institution_id : '';
        savedDraft = {
          organizations: scheduleEdit.organizations || [],
          searchRows: (intent.search_selections || []).map(item => ({id: makeId(), org_name: resolvedOrgName || item.org_name || '', engine: item.engine || '', keyword_type: item.keyword_type || '', keywords: (item.keyword_ids || []).map(id => ({keyword_id: Number(id), value: `关键字 #${id}`, label: `关键字 #${id}`}))})),
          surveyRows: hydrateScheduleEditSurveyRows(intent,resolvedOrgName,{now,yesterday,formatDateTime:localDateTime,taskMode}),
          task_name:intent.task_name || '',
          priority: String(intent.priority ?? DEFAULT_TASK_PRIORITY), max_results: intent.max_results || '',
        };
      }
      if (scheduleEdit.organization_resolution?.matched) {
        const currentOrgName = scheduleEdit.organization_resolution.institution_id;
        savedDraft.organizations = scheduleEdit.organizations || [];
        savedDraft.searchRows = (savedDraft.searchRows || []).map(row => ({...row, org_name:currentOrgName}));
        savedDraft.surveyRows = (savedDraft.surveyRows || []).map(row => ({...row, org_name:currentOrgName}));
      }
      savedDraft.editContext = scheduleEdit;
      persistTaskDraft(sessionStorage,draftStorageKey,savedDraft,warnDraftStorage);
    }
    if (precreatedContentEdit?.intent) {
      const intent = precreatedContentEdit.intent;
      const sameEditDraft = savedDraft.precreatedContentEditContext?.schedule_id === precreatedContentEdit.schedule_id;
      const resolvedOrgName = precreatedContentEdit.organization_resolution?.matched ? precreatedContentEdit.organization_resolution.institution_id : precreatedContentEdit.institution_id;
      if (!sameEditDraft) {
        hydrateScheduleEditSurveyGrouping = true;
        savedDraft = {
          organizations:precreatedContentEdit.organizations || [],
          searchRows:(intent.search_selections || []).map(item => ({id:makeId(),org_name:resolvedOrgName || item.org_name || '',engine:item.engine || '',keyword_type:activeModuleCode,keywords:(item.keyword_ids || []).map(id => ({keyword_id:Number(id),value:`关键字 #${id}`,label:`关键字 #${id}`}))})),
          surveyRows:hydrateScheduleEditSurveyRows(intent,resolvedOrgName,{now,yesterday,formatDateTime:localDateTime,taskMode}),
          task_name:intent.task_name || '',
          priority:String(intent.priority ?? DEFAULT_TASK_PRIORITY),max_results:intent.max_results || '',
        };
      }
      if (precreatedContentEdit.organization_resolution?.matched) {
        const currentOrgName = precreatedContentEdit.organization_resolution.institution_id;
        savedDraft.organizations = precreatedContentEdit.organizations || [];
        savedDraft.searchRows = (savedDraft.searchRows || []).map(row => ({...row,org_name:currentOrgName}));
        savedDraft.surveyRows = (savedDraft.surveyRows || []).map(row => ({...row,org_name:currentOrgName}));
      }
      savedDraft.precreatedContentEditContext = precreatedContentEdit;
      persistTaskDraft(sessionStorage,draftStorageKey,savedDraft,warnDraftStorage);
    }
    if ((scheduleCreateContext?.institution_id || scheduleCreateContext?.org_name) && !scheduleEdit?.intent && !precreatedContentEdit?.intent && !Array.isArray(savedDraft.organizations)) {
      const resolved=resolveTaskOrganization({institution_id:scheduleCreateContext.institution_id,intent:{org_names:[scheduleCreateContext.org_name]}},orgs);
      const institution=orgs.find(item=>taskInstitutionId(item)===resolved.institution_id);
      if(!institution)throw new Error('创建任务的机构不存在或机构名称不唯一，请返回机构中心重新选择');
      savedDraft = {...savedDraft,organizations:[institution]};
    }

    const defaultRowOrganization = () => selectedOrganizations.length > 1 ? ALL_ORGANIZATIONS : (taskInstitutionId(selectedOrganizations[0]) || '');
    const newSearchRow = ({empty=false} = {}) => ({id: makeId(), institution_scope:'selected', org_name: defaultRowOrganization(), engine: empty ? '' : ALL_SCOPE, engines:empty ? [] : [...activeTaskOptions.defaultValues], keyword_type: activeModuleCode, keywords: [], excluded_keyword_ids: [], in_scope_keyword_ids: []});
    const defaultSurveyRange=defaultSurveyTimeRange({taskMode,now,yesterday,formatDateTime:localDateTime});
    const newSurveyRow = () => ({id: makeId(), institution_scope:'selected', org_name: defaultRowOrganization(), platform: ALL_SCOPE, platforms:[...taskSurveyPlatforms], queries: [], excluded_survey_query_ids: [], in_scope_survey_query_ids: [], ...defaultSurveyRange});
    let searchRows = Array.isArray(savedDraft.searchRows) ? savedDraft.searchRows : [newSearchRow()];
    let surveyRows = canUseSurvey && Array.isArray(savedDraft.surveyRows) ? savedDraft.surveyRows : (canUseSurvey ? [newSurveyRow()] : []);
    if(moduleMode&&activeModuleCode==='asset_leak_source_code')searchRows=searchRows.map(row=>({...row,engine:engineValues(row).length?'google':'',engines:engineValues(row).length?['google']:[]}));
    if(coreMode)searchRows=searchRows.map(row=>({...row,engine:row.engine==='cloud_google'?'google':row.engine,engines:engineValues(row).map(value=>value==='cloud_google'?'google':value)}));
    searchRows = taskRowsApi.normalizeSearchScopes(searchRows, activeTaskOptionValues);
    surveyRows = canUseSurvey ? taskRowsApi.normalizeSurveyScopes(surveyRows, taskSurveyPlatforms) : [];
    if(draftMode==='scheduled'||precreatedContentEdit?.intent || scheduleEdit?.intent)surveyRows=restoreScheduleEditTimeModes(surveyRows,precreatedContentEdit?.intent || scheduleEdit?.intent || {},taskMode);
    searchRows.forEach(row => { row.keyword_type = activeModuleCode; row.excluded_keyword_ids = row.excluded_keyword_ids || []; row.engine=row.engines.length===1?row.engines[0]:(row.engines.length===activeTaskOptionValues.length?ALL_SCOPE:''); });
    searchRows = searchRows.map(row=>normalizeSearchRows([row],activeModuleCode)[0]);
    surveyRows.forEach(row => { row.excluded_survey_query_ids = row.excluded_survey_query_ids || []; row.platform=row.platforms.length===1?row.platforms[0]:(row.platforms.length===taskSurveyPlatforms.length?ALL_SCOPE:''); });
    const layoutApi=globalThis.UICTaskLayoutState;
    if(!layoutApi)throw new Error('任务布局依赖未加载');
    const storedBinding = editContext?.intent?.content_binding;
    const mode = editContext ? storedBinding?.mode || SAVED_TASK_CONTENT_MODE : moduleMode?MODULE_KEYWORDS_MODE:SHARED_KEYWORDS_MODE;
    const draftBinding = moduleMode ? (isModuleBinding(savedDraft.contentBinding)?savedDraft.contentBinding:null) : (!editContext||savedDraft.contentBinding?.mode===mode?savedDraft.contentBinding:null);
    let contentBinding = {version:moduleMode?2:1, overrides:[], ...(moduleMode?{references:[],excluded_keywords:[]}:{}),...storedBinding,...draftBinding,mode};
    const surveyGenerationDismissals=new Map(Object.entries(savedDraft.surveyGenerationDismissals||{}));
    if(editContext&&!moduleMode&&['counterfeit_app','asset_leak_source_code'].includes(activeModuleCode))contentBinding.keyword_affixes=storedBinding?.keyword_affixes||[];
    if(!canUseSurvey)contentBinding=filterTaskContentBinding(contentBinding,item=>item.source_kind!=='survey');
    let coreExecutionLimit=savedDraft.coreExecutionLimit || {value:'',edited:false};
    const coreCatalogs=new Map();
    const layoutMeta=savedDraft.layoutMeta?.version===1?savedDraft.layoutMeta:{};
    if(!layoutMeta.sourceSchedules)layoutMeta.sourceSchedules=precreatedContentEdit?.intent?.source_schedules || scheduleEdit?.intent?.source_schedules || [];
    if(!canUseSurvey)layoutMeta.sourceSchedules=layoutMeta.sourceSchedules.filter(item=>item.source_kind!=='survey');
    const layoutState=layoutApi.createState({...layoutMeta,moduleCode:activeModuleCode,searchRows,surveyRows});
    const splitSurveyGroups=activeModuleCode==='phishing_website'&&['realtime','scheduled'].includes(taskMode);
    const normalizeSurveyGroups=()=>{
      if(coreMode||!splitSurveyGroups)return;
      const previous=surveyRows,recovery=JSON.parse(JSON.stringify(layoutState.rowRecovery));surveyRows=taskRowsApi.normalizeRealtimeSurveyGroups(surveyRows,{moduleCode:activeModuleCode,taskMode,supportedValues:PLATFORMS});
      for(const row of surveyRows){
        const source=previous.find(item=>item.id===row.id) || previous.find(item=>String(row.id).startsWith(`${item.id}:hunter`));
        const allowed=value=>(value==='hunter')===(row.survey_group==='hunter');
        if(source&&recovery[source.id])layoutState.rowRecovery[row.id]={...recovery[source.id],parents:(recovery[source.id].parents || []).filter(value=>row.survey_group_pending||!['other','hunter'].includes(row.survey_group)||allowed(value))};
        if(source&&source.id!==row.id){if(layoutState.ui.rowEditors[source.id])layoutState.ui.rowEditors[row.id]=true;if(layoutState.ui.scopeEditors[source.id])layoutState.ui.scopeEditors[row.id]=true;}
      }
    };
    const syncLayout=()=>{normalizeSurveyGroups();layoutState.searchRows=searchRows;layoutState.surveyRows=surveyRows;layoutApi.setSelected(layoutState,selectedOrganizations.map(taskInstitutionId));return layoutState;};
    const acceptLayout=()=>{searchRows=layoutState.searchRows;surveyRows=layoutState.surveyRows;normalizeSurveyGroups();layoutState.surveyRows=surveyRows;};
    const activeLayoutRows=kind=>layoutApi.activeRows(syncLayout(),kind);
    if (migratedLegacyDraft) {
      if(persistTaskDraft(sessionStorage,draftStorageKey,{...savedDraft,searchRows,surveyRows},warnDraftStorage))sessionStorage.removeItem(LEGACY_DRAFT_KEY);
    }

    const candidateUrl = (kind, params = {}) => {
      const query = new URLSearchParams({kind});
      Object.entries(params).forEach(([key, value]) => {
        if (Array.isArray(value)) value.filter(Boolean).forEach(item => query.append(key, item));
        else if (value !== undefined && value !== null && value !== '') query.append(key, value);
      });
      return `/api/uic/task-candidates?${query}`;
    };
    const candidateReader=createTaskCandidateReader({request:api,isActive:isPageActive});
    const loadCandidates = async (kind, params = {}) => {
      if (kind === 'keyword_type' && Array.isArray(params.org_name)) {
        const data = await candidateReader.read('/api/uic/task-candidates', {
          method:'POST',
          body:{kind,org_names:params.org_name,q:params.q || ''},
        });
        return data.items || [];
      }
      const revision=selectedOrganizations.map(taskInstitutionId).join('\0');
      return loadScopedInstitutionCandidates({kind,params,institutionIds:selectedOrganizations.map(taskInstitutionId),isCurrent:()=>isPageActive()&&revision===selectedOrganizations.map(taskInstitutionId).join('\0'),load:async(candidateKind,candidateParams)=>(await candidateReader.read(candidateUrl(candidateKind,candidateParams))).items || []});
    };
    const selectedNames = () => selectedOrganizations.map(taskInstitutionId);
    const orgByName = name => resolveOrganizationCapability(name, orgs, selectedOrganizations);
    const supportsSearch = name => !name || orgByName(name)?.enabled !== false;
    const supportsSurvey = name => !name || orgByName(name)?.enabled !== false;
    const refreshMissingSummaries = async () => {
      if(coreMode)return;
      const generation = ++missingSummaryGeneration;
      const names = selectedNames();
      const current=()=>isPageActive()&&generation===missingSummaryGeneration;
      let keywordAvailable = new Set();
      const surveyAvailable=new Set();
      try{await Promise.all([
        (async()=>{if(!names.length)return;const types=await loadCandidates('keyword_type',{org_name:names});const activeType=types.find(item=>String(item.keyword_type || '').toLowerCase()===String(activeModuleCode).toLowerCase());keywordAvailable=new Set(activeType?.institution_ids || activeType?.org_names || []);})(),
        (async()=>{
          if(!canUseSurvey)return;
          let next=0;
          // Read the full legal catalogue, independent of this task's cleared or
          // removed rows, and share the row cache instead of repeating its requests.
          const worker=async()=>{while(next<names.length&&current()){
            const id=names[next++];
            const items=await rowCandidates('survey',{institution_id:id,org_name:id,platforms:PLATFORMS});
            if(items.some(item=>taskInstitutionId(item)===id))surveyAvailable.add(id);
          }};
          await Promise.all(Array.from({length:Math.min(2,names.length)},worker));
        })(),
      ]);}catch(error){if(current())notifyScopedBackgroundError(error,{isActive:current,toast});return;}
      if (!current()) return;
      const keywordMissing = names.filter(name => !keywordAvailable.has(name)).length;
      const surveyMissing = canUseSurvey ? names.filter(name => !surveyAvailable.has(name)).length : 0;
      const update = (kind, count, noun) => {
        const summary = pageDocument.querySelector(`[data-${kind}-missing-summary]`);
        const action = pageDocument.querySelector(`[data-${kind}-missing-action]`);
        if (!summary) return;
        summary.textContent = count ? `${count} 家缺少当前服务模块${noun}` : '';
        summary.hidden = !count;
        if (action) action.hidden = !count;
      };
      update('keyword', keywordMissing, '关键字');
      update('survey', surveyMissing, '测绘语句');
    };
    const syncVisibleRowValues = () => {
      searchRows.forEach(row => {
        const element = searchBody.querySelector(`[data-search-row="${row.id}"]`); if (!element) return;
        row.org_name = element.querySelector('.row-org')?.value ?? row.org_name;
      });
      surveyRows.forEach(row => {
        if (!surveyBody) return;
        const element = surveyBody.querySelector(`[data-survey-row="${row.id}"]`); if (!element) return;
        row.org_name = element.querySelector('.row-org')?.value ?? row.org_name;
        row.start_time = element.querySelector('.row-start')?.value ?? row.start_time;
        row.end_time = element.querySelector('.row-end')?.value ?? row.end_time;
      });
    };
    const inlineTimingDraft = () => {
      const section=pageDocument.querySelector('#taskScheduleSettings');
      if(!section?.querySelector('[name="schedule_kind"]'))return savedDraft.scheduleDraft;
      const values=Object.fromEntries([...section.querySelectorAll('[name]')].map(input=>[input.name,input.value]));
      const limit=form.elements.namedItem('max_runs');
      return {...values,max_runs:values.schedule_kind==='once'?1:limit.value,repeat_max_runs:limit.dataset.repeatMaxRuns || ''};
    };
    const saveDraft = () => {
      if(!isPageActive())return;
      previewLoader?.invalidate();
      if(immediatePreviewLoader)scheduleImmediatePreview();
      else if(previewLoader){try{void requestIdentity.invalidateIntent(buildIntent());}catch(error){previewLoader.rejectValidation(error.message);}}
      if(!sourceTiming&&taskMode==='scheduled'&&!precreatedContentEdit?.schedule_id)savedDraft.scheduleDraft=inlineTimingDraft();
      const normalizedSearchRows = searchRows;
      const data = new FormData(form);
      const advancedSummary=pageDocument.querySelector('#taskAdvancedSummary');
      if(advancedSummary){const value=String(data.get('priority') || DEFAULT_TASK_PRIORITY);advancedSummary.textContent=`优先级：${value==='1'?'正常 (1)':value} · 每机构结果数：${data.get('max_results') || '不限'}`;}
      persistTaskDraft(sessionStorage,draftStorageKey,{
        organizations: selectedOrganizations, searchRows: normalizedSearchRows, surveyRows,
        ...(coreMode?{contentBinding,coreExecutionLimit}:{}),
        ...(surveyGenerationDismissals.size?{surveyGenerationDismissals:Object.fromEntries(surveyGenerationDismissals)}:{}),
        layoutMeta:layoutApi.serializeMetadata(syncLayout()),
        priority: data.get('priority') ?? String(DEFAULT_TASK_PRIORITY),
        max_results: data.get('max_results') || '',
        task_name:data.get('task_name') || '',
        ...(taskMode === 'scheduled' ? {scheduleDraft:savedDraft.scheduleDraft} : {}),
        ...(taskMode === 'scheduled' && scheduleEdit ? {editContext:scheduleEdit} : {}),
        ...(taskMode === 'scheduled' && precreatedContentEdit ? {precreatedContentEditContext:precreatedContentEdit} : {}),
      },warnDraftStorage);
    };
    form.saveTaskDraft = () => { syncVisibleRowValues(); saveDraft(); };
    const goCreateConfiguration = () => { saveDraft(); pickerApi.closeAll?.(); renderShell('institutions'); };
    const organizationOptions = (value, expanded=false) => organizationOptionPlan({names:selectedOrganizations,value,expanded})
      .map(option=>`<option value="${escapeHtml(option.value)}" ${option.selected?'selected':''}>${escapeHtml(option.label)}</option>`).join('');
    const hydrateOrganizationSelect = (select, value) => {
      if (!select || select.dataset.organizationsHydrated === '1') return;
      select.innerHTML=organizationOptions(value,true);
      select.value=value;
      select.dataset.organizationsHydrated='1';
    };
    const bindOrganizationSelect = (select, value) => {
      if (!select) return;
      const hydrate=()=>hydrateOrganizationSelect(select,value);
      select.addEventListener('pointerdown',hydrate,{once:true});
      select.addEventListener('focus',hydrate,{once:true});
      select.addEventListener('keydown',event=>{if(['Enter',' ','ArrowDown','ArrowUp'].includes(event.key))hydrate();},{once:true});
    };
    const selectOptions = (values, selected, placeholder) => `<option value="${ALL_SCOPE}" ${selected === ALL_SCOPE ? 'selected' : ''}>全部（默认全跑）</option><option value="" ${!selected ? 'selected' : ''}>${placeholder}</option>${values.map(value => `<option value="${escapeHtml(value)}" ${value === selected ? 'selected' : ''}>${escapeHtml(value)}</option>`).join('')}`;
    const warnBatch = result => {
      const messages = [];
      result.skippedUnavailable.forEach(item => messages.push(`${item.org_name}：${item.reason === 'unsupported_mode' ? '该机构不支持这种执行方式' : '没有对应配置数据'}`));
      result.skippedDuplicates.forEach(item => messages.push(`${item.org_name}：相同条件已存在，未重复生成`));
      if (messages.length) {
        planningWarnings.push(...messages);
        window.alert(`批量生成已完成，但以下机构未生成：\n${messages.join('\n')}`);
      }
    };
    const duplicateSearch = row => searchRows.some(other => other.id !== row.id && row.org_name !== ALL_ORGANIZATIONS && other.org_name !== ALL_ORGANIZATIONS && taskRowsApi.searchKey(other) === taskRowsApi.searchKey(row));
    const duplicateSurvey = row => surveyRows.some(other => other.id !== row.id && row.org_name !== ALL_ORGANIZATIONS && other.org_name !== ALL_ORGANIZATIONS && taskRowsApi.surveyKey(other) === taskRowsApi.surveyKey(row));

    const expandSearchRow = async row => {
      const templateId = row.id, revision = Number(row.scope_revision || 0), names = selectedNames();
      const templateCurrent = () => searchRows.some(item => item.id === templateId && item === row) && isScopeCurrent(row, revision) && names.length === selectedNames().length && names.every((name, index) => name === selectedNames()[index]);
      const types = await loadCandidates('keyword_type', {org_name: selectedNames()});
      if (!templateCurrent()) return;
      const type = types.find(item => item.keyword_type === row.keyword_type);
      const executionEngines = taskOptionExecutionEngines(activeModuleCode, engineValues(row));
      const result = taskRowsApi.expandSearchTemplate({
        organizations: names, engines: executionEngines.length ? executionEngines : engineValues(row), keywordType: row.keyword_type,
        availableOrganizations: type?.institution_ids || type?.org_names || [],
        supportedOrganizations: names.filter(supportsSearch),
        existingRows: searchRows.filter(item => item.id !== row.id), makeId,
      });
      if (!templateCurrent()) return;
      const templateIndex = searchRows.findIndex(item => item.id === templateId);
      if (templateIndex < 0) return;
      searchRows.splice(templateIndex, 1, ...result.rows);
      warnBatch(result); saveDraft(); await renderSearchRows(); schedulePreview();
    };
    const expandSurveyRow = async row => {
      if (platformValues(row).length > 1) {
        const templateId = row.id, revision = Number(row.scope_revision || 0), names = selectedNames();
        const templateCurrent = () => surveyRows.some(item => item.id === templateId && item === row) && isScopeCurrent(row, revision) && names.length === selectedNames().length && names.every((name, index) => name === selectedNames()[index]);
        const expanded = await expandAllSurveyTemplates({row,organizationNames:names,supportsSurvey,loadCandidates,makeId,existingRows:surveyRows.filter(item=>item.id!==row.id),isTemplateCurrent:templateCurrent});
        if (!templateCurrent()) return;
        const templateIndex = surveyRows.findIndex(item => item.id === templateId);
        if (templateIndex < 0) return;
        surveyRows.splice(templateIndex, 1, ...expanded);
        if (!expanded.length) planningWarnings.push('没有可展开的测绘平台配置');
        saveDraft(); await renderSurveyRows(); schedulePreview(); return;
      }
      const templateId = row.id, revision = Number(row.scope_revision || 0), names = selectedNames();
      const templateCurrent = () => surveyRows.some(item => item.id === templateId && item === row) && isScopeCurrent(row, revision) && names.length === selectedNames().length && names.every((name, index) => name === selectedNames()[index]);
      const platform = platformValues(row)[0];
      const availability = await Promise.all(names.map(async name => ({name, items: supportsSurvey(name) ? await loadCandidates('survey_query', {org_name: name, platform}) : []})));
      if (!templateCurrent()) return;
      const result = taskRowsApi.expandSurveyTemplate({
        organizations: names, platforms: platformValues(row), startTime: row.start_time, endTime: row.end_time,
        availableOrganizations: availability.filter(item => item.items.length).map(item => item.name),
        supportedOrganizations: names.filter(supportsSurvey),
        existingRows: surveyRows.filter(item => item.id !== row.id), makeId,
      });
      if (!templateCurrent()) return;
      const templateIndex = surveyRows.findIndex(item => item.id === templateId);
      if (templateIndex < 0) return;
      surveyRows.splice(templateIndex, 1, ...result.rows);
      warnBatch(result); saveDraft(); await renderSurveyRows(); schedulePreview();
    };


    const dsCalendarDaysByFrequency={daily:1,weekly:7};
    const defaultDsFirstRange=schedule=>{
      const days=dsCalendarDaysByFrequency[schedule.kind],end=dateOnly(scheduleStartInput(schedule.first_start_at));
      const start=new Date(end+'T00:00:00Z');
      if(!days||!Number.isFinite(start.getTime()))return null;
      start.setUTCDate(start.getUTCDate()-days);
      return {start_time:start.toISOString().slice(0,10)+'T00:00:00+08:00',end_time:end+'T00:00:00+08:00',
        time_mode:completedCalendarDays,timezone:'Asia/Shanghai'};
    };
    const initialCoreSurveyRange=(row,source,schedule,time=surveyRowTime({...row,platforms:[source]},now,taskMode))=>{
      if(source==='ds'&&!editContext){
        if(taskMode==='scheduled'&&schedule.kind==='weekly'&&time.start_time===defaultSurveyRange.start_time&&time.end_time===defaultSurveyRange.end_time){
          const automatic=defaultDsFirstRange(schedule);
          if(automatic)return automatic;
        }
        const lastComplete=dateOnly(localDateTime(yesterday));
        const end=dateOnly(time.end_time);
        time=dsTimestampRange({start_time:dateOnly(time.start_time),end_time:end>lastComplete?lastComplete:end});
      }
      return {start_time:time.start_time,end_time:time.end_time,time_mode:row.time_mode||'',timezone:row.timezone||'Asia/Shanghai'};
    };
    const materializeCoreRows=()=>{
      for(const kind of ['search','survey']){
        const f=layoutApi.fields(kind),groups=new Map();
        for(const row of layoutState[f.rows]){
          const id=layoutApi.rowInstitution(row),ids=!id||id===ALL_ORGANIZATIONS?selectedNames():[id];
          for(const owner of ids){
            const old=groups.get(owner),parents=(row[f.parents]||[]).map(value=>value==='cloud_google'?'google':value).filter(value=>(kind==='search'?activeTaskOptionValues:taskSurveyPlatforms).includes(value));
            if(old)old[f.parents]=[...new Set([...old[f.parents],...parents])];
            else groups.set(owner,row.id==='core-'+kind+'-'+owner?row:{...row,id:'core-'+kind+'-'+owner,institution_id:owner,org_name:owner,institution_scope:'explicit',[f.parents]:parents,[f.children]:[],[f.catalog]:[],scope_mode:'dynamic',picker_initialized:false});
            if(kind==='survey')for(const platform of parents){
              const exists=layoutState.sourceSchedules.find(item=>item.institution_id===owner&&item.source_kind===kind&&item.source===platform);
              const item=exists||ensureCoreSchedule(owner,kind,platform,row);
              if(row.id!=='core-'+kind+'-'+owner){
                const range=initialCoreSurveyRange({...row,time_mode:row.time_mode??item.first_range?.time_mode},platform,item.schedule,
                  {start_time:row.start_time||row.time?.start_time||'',end_time:row.end_time||row.time?.end_time||''});
                const ranges=item.first_ranges||[];
                if(!ranges.some(old=>JSON.stringify(old)===JSON.stringify(range)))ranges.push(range);
                item.first_ranges=ranges;
                item.first_range=ranges[0];
              }else if(!item.first_range)item.first_range=initialCoreSurveyRange(row,platform,item.schedule,
                {start_time:row.start_time||'',end_time:row.end_time||''});
            }
          }
        }
        layoutState[f.rows]=[...groups.values()];
      }
    };
    const ensureCoreSchedule=(id,kind,source,row={})=>{
      let item=layoutState.sourceSchedules.find(item=>item.institution_id===id&&item.source_kind===kind&&item.source===source);
      if(!item){
        const defaultKind=taskMode==='scheduled'&&kind==='survey'&&source==='ds'?'weekly':'daily';
        const legacy=savedDraft.scheduleDraft||scheduleEdit||{},schedule={kind:legacy.schedule_kind||defaultKind,first_start_at:legacy.first_start_at||localDateTime(new Date(Date.now()+300000)),max_runs:legacy.max_runs??null};
        for(const key of ['interval_minutes','interval_hours','interval_days','cron_expression'])if(legacy[key]!=null)schedule[key]=legacy[key];
        if(schedule.kind==='interval_hours'&&schedule.interval_hours==null)schedule.interval_hours=scheduleEditValue(legacy,'interval_hours',scheduleFrequency);
        if(schedule.kind==='interval_days'&&schedule.interval_days==null)schedule.interval_days=scheduleEditValue(legacy,'interval_days',scheduleFrequency);
        if(coreExecutionLimit.edited){try{schedule.max_runs=scheduleFrequency.parseMaxRuns(coreExecutionLimit.value);}catch(_){}}
        if(schedule.kind==='once')schedule.max_runs=1;
        const range=kind==='survey'?initialCoreSurveyRange(row,source,schedule):undefined;
        layoutApi.setSourceSchedule(layoutState,id,kind,source,schedule,range);
        item=layoutState.sourceSchedules[layoutState.sourceSchedules.length-1];
        if(coreExecutionLimit.edited){try{item.repeat_max_runs=scheduleFrequency.parseMaxRuns(coreExecutionLimit.value);}catch(_){}}
      }
      return item;
    };
    const coreSourceSchedules=()=>{
      if(coreExecutionLimit.edited){if(coreExecutionLimit.error)throw new Error(coreExecutionLimit.error);scheduleFrequency.parseMaxRuns(coreExecutionLimit.value);}
      const result=[];
      for(const kind of ['search','survey'])for(const row of activeLayoutRows(kind))for(const source of row[layoutApi.fields(kind).parents]||[]){
        const item=ensureCoreSchedule(layoutApi.rowInstitution(row),kind,source,row),value=item.schedule;
        if(!['once','hourly','daily','weekly','monthly','interval','interval_hours','interval_days','cron'].includes(value.kind)||!value.first_start_at||!Number.isFinite(Date.parse(value.first_start_at)))throw new Error('请填写 '+source+' 的有效首次任务开始时间');
        const field={interval:'interval_minutes',interval_hours:'interval_hours',interval_days:'interval_days'}[value.kind];
        if(field){const number=Number(value[field]),min=value.kind==='interval'?5:1,max=value.kind==='interval'?52560:value.kind==='interval_hours'?8760:365;if(!Number.isInteger(number)||number<min||number>max)throw new Error(source+' 的间隔须为 '+min+'～'+max+' 的整数');}
        if(value.kind==='cron')scheduleFrequency.validateCron(value.cron_expression);
        result.push({...item,schedule:{...scheduleFrequency.serialize(value),first_start_at:value.first_start_at}});
      }
      return result;
    };
    const coreSurveyRows=()=>activeLayoutRows('survey').flatMap(row=>(row.platforms||[]).flatMap(platform=>{const item=ensureCoreSchedule(layoutApi.rowInstitution(row),'survey',platform,row);return (item.first_ranges?.length?item.first_ranges:[item.first_range||{}]).map(range=>({...row,...range,...(item.schedule.kind==='once'&&range.time_mode===completedCalendarDays?{time_mode:''}:{}),platform,platforms:[platform]}));}));
    const fetchCoreCatalog=(id,platforms)=>api('/api/uic/institutions/'+encodeURIComponent(id)+'/task-content',{method:'POST',body:{module_code:activeModuleCode,platforms:canUseSurvey?platforms:[],content_binding:filterTaskContentBinding(contentBinding,item=>item.institution_id===id)}});
    const loadCoreCatalog=async id=>{
      if(!coreCatalogs.has(id)){
        const promise=fetchCoreCatalog(id,taskSurveyPlatforms).catch(error=>{if(coreCatalogs.get(id)===promise)coreCatalogs.delete(id);throw error;});coreCatalogs.set(id,promise);
      }
      return coreCatalogs.get(id);
    };
    const prepareCoreRows=async(kind,version)=>{
      // Consolidation also handles institutions added by the existing scope picker.
      syncLayout();materializeCoreRows();searchRows=layoutState.searchRows;surveyRows=layoutState.surveyRows;
      const current=()=>isPageActive()&&version===(kind==='search'?searchRenderVersion:surveyRenderVersion);
      await Promise.all(activeLayoutRows(kind).map(async row=>{
        try{const catalog=await loadCoreCatalog(layoutApi.rowInstitution(row));if(!current())return;row.core_catalog=catalog;row.picker_initialized=false;delete row.layout_load_error;for(const source of row[layoutApi.fields(kind).parents]||[])ensureCoreSchedule(layoutApi.rowInstitution(row),kind,source,row);}
        catch(error){if(current())row.layout_load_error=error.message||'内容读取失败';}
      }));return current();
    };
    const coreConditionMarkup=(row,kind)=>{
      const id=layoutApi.rowInstitution(row),parents=row[layoutApi.fields(kind).parents]||[],options=kind==='search'?activeTaskOptionValues:taskSurveyPlatforms,disabled=canManageActiveModule?'':'disabled';
      const channels=parents.map(source=>{
        const item=ensureCoreSchedule(id,kind,source,row),value=item.schedule,range=item.first_range||{},catalog=row.core_catalog;
        const count=kind==='search'?(catalog?.search_entries||[]).length:(catalog?.survey_entries?.[source]||[]).length;
        const domainCount=(catalog?.survey_entries?.ds||[]).filter(entry=>entry.source==='official_domain').length;
        const countText = source === 'ds' ? (count ? domainCount+' 个官方域名 · '+(count-domainCount)+' 条搜索语句' :
          '无有效官方域名或搜索语句，可在编辑内容中添加') : count+' 条'+(count?'':' · 请到机构中心维护');
        const intervalKey={interval:'interval_minutes',interval_hours:'interval_hours',interval_days:'interval_days',cron:'cron_expression'}[value.kind];
        const timing=sourceTiming&&taskMode==='scheduled'&&!precreatedContentEdit?.schedule_id?'<label>执行频率<select class="select" data-line-kind '+disabled+'>'+scheduleFrequency.renderOptions(value.kind,escapeHtml)+'</select></label>'+(intervalKey?'<label>'+({interval:'间隔分钟',interval_hours:'间隔小时',interval_days:'间隔天数',cron:'Cron 表达式'}[value.kind])+'<input class="input" data-line-interval="'+intervalKey+'" type="'+(value.kind==='cron'?'text':'number')+'" value="'+escapeHtml(value[intervalKey]??'')+'" '+disabled+'></label>':'')+'<label>首次任务开始<input class="input" type="datetime-local" step="any" data-line-start value="'+escapeHtml(scheduleStartInput(value.first_start_at))+'" '+disabled+'></label>':'';
        return '<div class="task-core-channel" data-core-source="'+escapeHtml(source)+'"><div class="task-core-line"><strong>'+escapeHtml(layoutOptionLabel({value:source}))+'</strong>'+timing+'<span class="hint">'+escapeHtml(countText)+'</span>'+((sourceTiming&&taskMode==='scheduled'||kind==='survey'&&parents.length>1)?'<button class="text-btn" type="button" data-line-sync aria-expanded="false" '+disabled+'>同步设置</button><div data-sync-panel hidden></div>':'')+'</div>'+(kind==='survey'?(item.first_ranges?.length?item.first_ranges:[range]).map((window,index)=>{
          const automatic=taskMode==='scheduled'&&value.kind!=='once'&&usesCompletedDays(source)&&window.time_mode===completedCalendarDays;
          const fixed=window.time_mode==='hunter_today_local_date'&&taskMode!=='scheduled';
          const dates=source==='ds'?dsCalendarDates(window):window;
          const fields=[
            ['start_time',taskMode==='scheduled'?'首次查询开始':'查询开始'],
            ['end_time',taskMode==='scheduled'?'首次查询结束':'查询结束']
          ].map(([key,label])=>'<label>'+label+'<input class="input" type="'+(usesCompletedDays(source)?'date':'datetime-local')+'" data-line-range="'+key+'" value="'+escapeHtml(usesCompletedDays(source)?dateOnly(dates[key]):String(window[key]||'').slice(0,16))+'" '+(fixed?'disabled':disabled)+'></label>').join('');
          const note=automatic?'<p class="hint" data-automatic-first-range>当前首次范围按频率自动计算。修改起止时间后，首次查询使用填写的范围。</p>':'';
          return '<div class="task-core-range" data-range-index="'+index+'">'+fields+note+'</div>';
        }).join('')+'<p class="hint">'+escapeHtml(source==='ds'?'DS 按北京时间的完整自然日查询，包含起止日期。'+(taskMode==='scheduled'&&value.kind!=='once'?'手动范围用于首次查询。后续'+scheduledCalendarHint:''):taskMode==='scheduled'&&usesCompletedDays(source)&&value.kind!=='once'?'手动设置的范围用于首次查询。后续'+scheduledCalendarHint:source==='hunter'?hunterTimeHint({...row,...range,platforms:['hunter']},now,taskMode):taskMode==='scheduled'?scheduledSurveyHint:'查询当前选择的时间范围')+'</p>':'')+'</div>';
      }).join('');
      return '<div class="task-condition task-core-condition" data-'+kind+'-row="'+escapeHtml(row.id)+'"><div class="task-core-options">'+options.map(source=>'<label><input type="checkbox" data-core-option="'+escapeHtml(source)+'" '+(parents.includes(source)?'checked':'')+' '+disabled+'>'+escapeHtml(layoutOptionLabel({value:source}))+'</label>').join('')+'</div>'+channels+(row.layout_load_error?'<p class="task-row-error">'+escapeHtml(row.layout_load_error)+' <button type="button" class="text-btn" data-core-retry>重新读取</button></p>':'')+'</div>';
    };
    const bindCoreCondition=(element,row,kind)=>{
      const id=layoutApi.rowInstitution(row),f=layoutApi.fields(kind);
      element.querySelectorAll('[data-core-option]').forEach(input=>input.onchange=async()=>{row[f.parents]=[...element.querySelectorAll('[data-core-option]:checked')].map(item=>item.dataset.coreOption);row[f.parent]=row[f.parents].length===1?row[f.parents][0]:'';saveDraft();await(kind==='search'?renderSearchRows():renderSurveyRows());schedulePreview();});
      const retry=element.querySelector('[data-core-retry]');if(retry)retry.onclick=async()=>{coreCatalogs.delete(id);await Promise.all([renderSearchRows(),renderSurveyRows()]);saveDraft();schedulePreview();};
      element.querySelectorAll('[data-core-source]').forEach(channel=>{
        const source=channel.dataset.coreSource,item=ensureCoreSchedule(id,kind,source,row);
        channel.querySelectorAll('[data-line-kind],[data-line-interval],[data-line-start],[data-line-range]').forEach(input=>input.oninput=input.onchange=async()=>{
          const changingKind=input.hasAttribute('data-line-kind'),changingStart=input.hasAttribute('data-line-start');
          const previousKind=item.schedule.kind;
          if(changingKind){if(previousKind!=='once')item.repeat_max_runs=item.schedule.max_runs;item.schedule.kind=input.value;item.schedule.max_runs=input.value==='once'?1:item.repeat_max_runs??null;}
          else if(input.hasAttribute('data-line-interval'))item.schedule[input.dataset.lineInterval]=input.value;
          else if(changingStart)item.schedule.first_start_at=input.value;
          else {
            const rangeElement=input.closest('[data-range-index]'),index=Number(rangeElement.dataset.rangeIndex);
            const ranges=item.first_ranges?.length?item.first_ranges:[item.first_range||{}];
            const updated=source==='ds'?dsTimestampRange({start_time:rangeElement.querySelector('[data-line-range="start_time"]').value,
              end_time:rangeElement.querySelector('[data-line-range="end_time"]').value}):{[input.dataset.lineRange]:input.value};
            ranges[index]={...ranges[index],...updated,time_mode:''};
            item.first_ranges=ranges;
            item.first_range=ranges[0];
            rangeElement.querySelector('[data-automatic-first-range]')?.remove();
          }
          if(source==='ds'&&taskMode==='scheduled'&&(changingKind||changingStart)){
            const updated=defaultDsFirstRange(item.schedule);
            const keepDisplayedRange=changingKind&&dsCalendarDaysByFrequency[previousKind]&&!dsCalendarDaysByFrequency[item.schedule.kind];
            if(updated||keepDisplayedRange){
              const ranges=item.first_ranges?.length?item.first_ranges:[item.first_range||{}];
              item.first_ranges=ranges.map(range=>range.time_mode===completedCalendarDays?(updated||{...range,time_mode:''}):range);
              item.first_range=item.first_ranges[0];
              if(changingStart)channel.querySelectorAll('[data-range-index]').forEach((element,index)=>{
                const range=item.first_ranges[index];
                if(range.time_mode!==completedCalendarDays)return;
                const dates=dsCalendarDates(range);
                element.querySelectorAll('[data-line-range]').forEach(field=>{field.value=dates[field.dataset.lineRange];});
              });
            }
          }
          saveDraft();if(changingKind)await(kind==='search'?renderSearchRows():renderSurveyRows());schedulePreview();
        });
        const sync=channel.querySelector('[data-line-sync]');
        if(sync)sync.onclick=()=>{
          const panel=channel.querySelector('[data-sync-panel]');
          const realtime=taskMode!=='scheduled';
          const targets=row[f.parents].filter(value=>value!==source);
          panel.hidden=!panel.hidden;
          sync.setAttribute('aria-expanded',String(!panel.hidden));
          if(panel.hidden)return;
          const label=realtime?(source==='hunter'?'同步查询范围到（按北京时间整天换算）：':'同步查询范围到：'):'同步频率、首次开始'+(kind==='survey'?'及首次查询范围':'')+'到：';
          panel.innerHTML='<p class="hint">'+label+'</p>'+targets.map(target=>'<label><input type="checkbox" data-sync-target="'+escapeHtml(target)+'" checked>'+escapeHtml(layoutOptionLabel({value:target}))+'</label>').join('')+'<button type="button" class="text-btn" data-sync-apply>应用</button><button type="button" class="text-btn" data-sync-cancel>取消</button>';
          panel.querySelector('[data-sync-cancel]').onclick=()=>{
            panel.hidden=true;
            sync.setAttribute('aria-expanded','false');
            sync.focus();
          };
          const apply=panel.querySelector('[data-sync-apply]');
          panel.onchange=()=>{apply.disabled=!panel.querySelector('[data-sync-target]:checked');};
          panel.onchange();
          apply.onclick=async()=>{
            const selected=[...panel.querySelectorAll('[data-sync-target]:checked')].map(input=>input.dataset.syncTarget);
            if(!selected.length)return;
            if(realtime){
              let ranges;
              try{ranges=realtimeSurveySyncRanges(item.first_ranges?.length?item.first_ranges:[item.first_range||{}],source,now);}
              catch(error){toast(error.message,true);return;}
              for(const target of selected){
                const targetItem=ensureCoreSchedule(id,'survey',target,row);
                targetItem.first_ranges=ranges.map(range=>target==='ds'||source==='ds'&&target==='hunter'?syncDsSurveyRange(range,'ds',target):target==='hunter'
                  ? {...range,start_time:dateOnly(range.start_time),end_time:dateOnly(range.end_time)}
                  : {...range});
                targetItem.first_range=targetItem.first_ranges[0];
              }
            }else{
              layoutApi.syncSourceSchedule(layoutState,id,kind,source,selected);
              if(kind==='survey')for(const target of selected.filter(value=>source==='ds'||value==='ds')){
                const targetItem=ensureCoreSchedule(id,kind,target,row);
                const ranges=targetItem.first_ranges?.length?targetItem.first_ranges:[targetItem.first_range];
                targetItem.first_ranges=ranges.map(range=>syncDsSurveyRange(range,source,target));
                targetItem.first_range=targetItem.first_ranges[0];
              }
            }
            saveDraft();
            await(kind==='search'?renderSearchRows():renderSurveyRows());
            schedulePreview();
          };
        };
      });
    };
    const bindDsDomains=(dialog,section,id,onSaved,redraw,renderStatement)=>{
      const endpoint='/api/uic/institutions/'+encodeURIComponent(id)+'/profile/official-domains';
      section.innerHTML=`<p class="hint">DS 官方域名直接保存到机构公共信息，供 DS 任务使用。</p>
        <div class="task-ds-edit" data-ds-edit hidden><label>官方域名<input class="input" data-ds-value placeholder="如 www.example.com"></label><button class="button" type="button" data-ds-save>保存域名</button><button class="button secondary" type="button" data-ds-cancel>取消编辑</button></div>
        <p class="task-row-error" role="alert" data-ds-error></p><button type="button" class="text-btn" data-ds-retry hidden>重新读取域名</button>
        <p class="task-ds-empty" role="status" data-ds-empty hidden>暂无有效官方域名。已保存的 DS 搜索语句仍可单独执行。</p>`;
      const input=section.querySelector('[data-ds-value]'),editor=section.querySelector('[data-ds-edit]');
      const error=section.querySelector('[data-ds-error]'),retry=section.querySelector('[data-ds-retry]');
      const save=section.querySelector('[data-ds-save]'),cancel=section.querySelector('[data-ds-cancel]');
      let domains=[],version=null,editing=null,busy=false,attempted=false;
      const pageFor=(query,page)=>{
        const needle=query.trim().toLowerCase();
        const matches=domains.filter(domain=>domain.toLowerCase().includes(needle));
        const size=8,pages=Math.max(1,Math.ceil(matches.length/size)),current=Math.min(Math.max(1,page),pages);
        return {items:matches.slice((current-1)*size,current*size),page:current,pages,total:matches.length};
      };
      const drawRows=(list,{items})=>{
        section.querySelector('[data-ds-empty]').hidden=version===null||domains.length>0;
        section.setAttribute('aria-busy',String(busy));
        save.disabled=input.disabled=busy||version===null;
        cancel.disabled=busy;
        list.innerHTML=items.map(domain=>`<div class="task-core-entry task-ds-entry"><span class="tag">DS</span>${renderStatement('ds:'+domain,domain,'官方域名',true)}${canManageActiveModule?`<div class="task-core-editor-actions"><button type="button" class="button secondary small" data-ds-edit-domain="${escapeHtml(domain)}" ${busy||version===null?'disabled':''}>编辑</button><button type="button" class="button danger small" data-ds-delete-domain="${escapeHtml(domain)}" ${busy||version===null?'disabled':''}>删除</button></div>`:''}</div>`).join('')||
          (domains.length?'<p class="hint">没有匹配的官方域名。</p>':'');
        list.querySelectorAll('[data-ds-edit-domain]').forEach(button=>button.onclick=()=>{
          editing=button.dataset.dsEditDomain;editor.hidden=false;input.value=editing;error.textContent='';input.focus();
        });
        list.querySelectorAll('[data-ds-delete-domain]').forEach(button=>button.onclick=()=>{
          const domain=button.dataset.dsDeleteDomain;
          if(window.confirm(`删除官方域名 ${domain}？此修改会保存到机构公共信息。`))void persist('delete',{domain});
        });
      };
      const setDomains=result=>{domains=result.domains;version=result.profile_version;};
      const load=async(force=false)=>{
        if(busy||(attempted&&!force))return;
        attempted=busy=true;error.textContent='';retry.hidden=true;
        try{setDomains(await api(endpoint));}
        catch(reason){version=null;error.textContent=reason.message;retry.hidden=false;}
        finally{busy=false;if(dialog.open)redraw();}
      };
      const endEdit=()=>{editing=null;editor.hidden=true;};
      const persist=async(action,fields)=>{
        if(busy||version===null)return;
        busy=true;error.textContent='';redraw();
        try{
          setDomains(await api(endpoint,{method:'PATCH',body:{action,expected_version:version,...fields}}));
          endEdit();
          toast('机构官方域名已保存');
          try{await onSaved();}
          catch(reason){error.textContent='官方域名已保存。任务内容刷新失败，请重新打开。'+reason.message;}
        }catch(reason){
          error.textContent=reason.message;
          if(reason.code==='PROFILE_VERSION_CONFLICT'){
            version=null;retry.hidden=false;
          }
        }finally{busy=false;if(dialog.open)redraw();}
      };
      retry.onclick=()=>load(true);
      cancel.onclick=()=>{endEdit();error.textContent='';};
      save.onclick=()=>{
        if(!input.value.trim()){error.textContent='请填写官方域名';input.focus();return;}
        return persist('edit',{domain:editing,value:input.value.trim()});
      };
      input.onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();if(!save.disabled)save.click();}};
      dialog.addEventListener('cancel',event=>{if(busy&&version!==null)event.preventDefault();});
      return {load,pageFor,drawRows,isBusy:()=>busy&&version!==null};
    };
    const openCoreEditor=async id=>{
      const scope=taskEditorScope(id,activeLayoutRows('search'),canUseSurvey?activeLayoutRows('survey'):[]);
      if(!scope.engines.length&&!scope.platforms.length){toast('请先为该机构选择搜索引擎或测绘平台',true);return;}
      coreCatalogs.delete(id);
      let catalog;try{catalog=await fetchCoreCatalog(id,taskSurveyPlatforms);}catch(error){toast(error.message,true);return;}if(!isPageActive())return;
      const engineLabels=scope.engines.map(value=>value==='bing'?'Bing':layoutOptionLabel({value}));
      const selectedLabels=[...engineLabels,...scope.platforms.map(value=>layoutOptionLabel({value}))];
      const selectedPlatforms=scope.platforms;
      const hasDs=selectedPlatforms.includes('ds');
      const refreshDomains=async()=>{
        coreCatalogs.delete(id);
        if(!isPageActive())return;
        previewLoader.invalidate({discardStored:true});
        await renderSurveyRows();
        if(isPageActive())schedulePreview();
      };
      const platformMenu=includeAll=>'<select class="select" aria-label="测绘平台" data-editor-platform>'+
        (includeAll?'<option value="">全部已选平台</option>':'')+
        selectedPlatforms.map(value=>value==='ds'?'<option value="ds">DS 官方域名</option><option value="ds-expression">DS 搜索语句</option>':
          '<option value="'+escapeHtml(value)+'">'+escapeHtml(layoutOptionLabel({value}))+'</option>').join('')+'</select>';
      scope.platforms=selectedPlatforms;
      const hasSearch=scope.engines.length>0, hasSurvey=selectedPlatforms.length>0;
      const dsOnly=hasDs&&!hasSearch&&scope.platforms.length===1;
      const taskNumber=scheduleEdit?.uic_id||precreatedContentEdit?.uic_id||scheduleEdit?.intent?.source_schedule_id||precreatedContentEdit?.schedule_id;
      const wordDraft=moduleMode?moduleKeywordUI().keywordDraft(catalog,contentBinding):null;
      const working=createCoreContentDraft(canUseSurvey?catalog:{...catalog,survey_entries:{}},contentBinding),dialog=pageDocument.createElement('dialog');dialog.className='uic-dialog task-core-dialog';
      dialog.setAttribute('aria-label','编辑任务内容');
      const institution=selectedOrganizations.find(org=>taskInstitutionId(org)===id),editable=canManageActiveModule&&catalog.can_write!==false&&catalog.storage_ready!==false;
      const authoringApi=globalThis.UICTaskConfigurationAuthoring;
      const expandedStatements=new Set(), baseUrl='/api/uic/institutions/'+encodeURIComponent(id);
      const statement=(id,text,label,readonly)=>{
        const expanded=expandedStatements.has(id);
        return `<textarea class="input task-core-statement-input" rows="2" wrap="soft" data-statement-input aria-label="${escapeHtml(label)}" data-expanded="${expanded}" ${readonly?'readonly':''}>${escapeHtml(text)}</textarea>`+
          `<button type="button" class="button secondary small" data-statement-expand="${escapeHtml(id)}" aria-expanded="${expanded}">${expanded?'收起':'展开全文'}</button>`;
      };
      const canManageAffixes=editable&&['counterfeit_app','asset_leak_source_code'].includes(activeModuleCode);
      const finishTaskEdit=taskMode!=='scheduled'?'提交实时任务':precreatedContentEdit?.schedule_id?'保存预创任务内容':scheduleEdit?'保存定时任务修改':'创建定时任务';
      const open=()=>isPageActive()&&dialog.open;
      const emptiedPlatforms=new Set(surveyGenerationDismissals.get(id)||[]);
      let generationPending=false,generationAttempted=false,generationFailed=false,generationMessage='';
      let sourceFilter='',kind=hasSearch?'search':'survey',platform=hasDs&&scope.platforms.length===1?'ds':'',query='',dsQuery='',page=1,saving=false;
      const tabs=(hasSearch?'<button class="button secondary" type="button" data-editor-kind="search">'+(activeModuleCode==='phishing_website'?'普通关键词':'关键词')+'</button>':'')
        +(hasSurvey?'<button class="button secondary" type="button" data-editor-kind="survey">测绘语句</button>':'');
      const platformFilter=hasSurvey?platformMenu(!hasDs||scope.platforms.length>1):'';
      dialog.innerHTML='<form class="dialog-card"><h3>'+escapeHtml(institutionName(institution))+' · 编辑任务内容</h3>'+
        '<div class="task-mode-warning" data-editor-scope role="status"><strong>当前任务'+(selectedLabels.length===1?'仅选择了 ':'已选择 ')+escapeHtml(selectedLabels.join('、'))+'</strong></div>'+
        '<p class="hint">关键词和完整语句的机构库修改随应用保存。任务引用与移除随当前任务保存。</p>'+
        '<div class="task-core-editor-tabs">'+tabs+(editable&&authoringApi?'<button class="button secondary task-core-editor-add" type="button" data-editor-add></button>':'')+
        (hasSearch&&canManageAffixes?'<button class="button secondary" type="button" data-editor-affixes>自动适配规则</button>':'')+'</div>'+
        '<div class="task-core-editor-filter">'+platformFilter+'<input class="input" type="search" data-editor-search placeholder="搜索完整内容"></div>'+
        (hasDs?'<section data-ds-official-domains hidden></section>':'')+
        '<p class="hint" role="status" data-editor-generation hidden></p><button class="text-btn" type="button" data-editor-retry-generation hidden>重试生成</button><div data-editor-rows></div>'+
        '<div class="button-row" data-editor-pagination><button type="button" class="text-btn" data-editor-prev>上一页</button><span data-editor-count aria-live="polite"></span><button type="button" class="text-btn" data-editor-next>下一页</button><span data-editor-jump></span></div>'+
        '<p class="task-row-error" role="alert" data-editor-error></p><div class="button-row"><button class="button secondary" type="button" data-editor-cancel>'+(dsOnly?'关闭':'取消')+'</button><button class="button" type="submit" '+(editable?'':'disabled')+'>应用到任务草稿</button></div></form>';
      const list=dialog.querySelector('[data-editor-rows]'),error=dialog.querySelector('[data-editor-error]');
      const submitButton=dialog.querySelector('[type="submit"]');
      const domainSection=dialog.querySelector('[data-ds-official-domains]');
      const domains=domainSection?bindDsDomains(dialog,domainSection,id,async()=>{await refreshDomains();await reload();},()=>draw(),statement):null;
      const contentSearch=dialog.querySelector('[data-editor-search]');
      const pagination=dialog.querySelector('[data-editor-pagination]');
      const generationStatus=dialog.querySelector('[data-editor-generation]'),retryGeneration=dialog.querySelector('[data-editor-retry-generation]');
      const hint=dialog.querySelector('.dialog-card > .hint');
      hint.textContent+=` 从本次任务移除后，先应用到任务草稿，再点击「${finishTaskEdit}」。`;
      dialog.querySelector('[type="submit"]').textContent='应用到任务草稿';
      if(wordDraft){
        hint.textContent='应用时，本模块关键词修改会保存到机构库。引用副本、移除与恢复随当前任务保存。';
        hint.insertAdjacentHTML('afterend','<div data-module-fallback></div>');
        dialog.querySelector('[data-editor-rows]').insertAdjacentHTML('afterend','<div data-removed-words></div>');
        dialog.querySelector('[data-editor-search]').insertAdjacentHTML('afterend','<select class="select" data-source-filter aria-label="关键词来源"><option value="">全部来源</option><option value="own">本模块</option><option value="reference">引用副本</option><option value="fallback">未归属旧词兜底</option></select>');
      }
      if(hasSearch&&editable&&moduleKeywordUI())dialog.querySelector('.task-core-editor-tabs').insertAdjacentHTML('beforeend','<button class="button secondary" data-module-reference type="button">引用其他关键词</button>');
      const addButton=dialog.querySelector('[data-editor-add]');
      if(!editable)error.textContent=catalog.storage_ready===false?'核心词存储尚未就绪，请由管理员完成迁移后重新打开。':'当前权限仅可查看内容。';
      const reload=async()=>{
        coreCatalogs.delete(id);
        const local=working.payload().content_binding;
        const projection=wordDraft?wordDraft.binding(local.excluded_entries):{...contentBinding,...(local.references?{references:local.references}:{})};
        delete projection.survey_additions;
        const latest=await api(baseUrl+'/task-content',{method:'POST',body:{module_code:activeModuleCode,platforms:canUseSurvey?taskSurveyPlatforms:[],content_binding:filterTaskContentBinding(projection,r=>r.institution_id===id)}});
        if(!open())return;
        wordDraft?.refresh(latest);
        working.refresh(canUseSurvey?latest:{...latest,survey_entries:{}});
        catalog=latest;
        if(wordDraft&&kind==='survey')dialog.querySelector('[data-module-fallback]').innerHTML=moduleKeywordUI().fallbackNotice(catalog);
        draw();
      };
      const surveyCount=source=>working.page('survey',source,'',1,scope.platforms).total;
      const missingSurveyPlatforms=()=>{
        const excluded=working.payload().content_binding.excluded_entries||[];
        return scope.platforms.filter(source=>source!=='ds'&&!surveyCount(source)&&!emptiedPlatforms.has(source)&&
          !excluded.some(entry=>entry.source_kind==='survey'&&entry.institution_id===id&&entry.platform===source));
      };
      const generateMissingSurveys=async()=>{
        const preview=globalThis.UICSurveyBatchEditor?.previewDefaultQueries;
        if(!preview||!open()||!editable||editContext||kind!=='survey'||saving||generationAttempted)return;
        const missing=missingSurveyPlatforms();
        if(!missing.length)return;
        const names=sources=>sources.map(value=>layoutOptionLabel({value})).join('、');
        generationAttempted=generationPending=true;
        generationFailed=false;
        generationMessage='正在为 '+names(missing)+' 生成语句…';
        draw();
        try{
          const candidates=await preview({api,institutionId:id,platforms:missing,isCurrent:open});
          if(!open())return;
          const stillMissing=missingSurveyPlatforms().filter(source=>missing.includes(source));
          working.addTaskSurveys(candidates.filter(row=>stillMissing.includes(row.platform)&&row.query?.trim()),{generated:true});
          const generated=stillMissing.filter(surveyCount),empty=stillMissing.filter(source=>!surveyCount(source));
          generationMessage=[
            generated.length?'已为 '+names(generated)+' 自动生成语句。核对后可应用到任务草稿。':'',
            empty.length?names(empty)+' 暂无可生成的语句，可手动新增。':'',
          ].filter(Boolean).join(' ');
        }catch(reason){
          generationFailed=true;
          generationMessage='自动生成失败。'+(reason.message||'请重试或手动新增测绘语句。');
        }finally{
          generationPending=false;
          if(open())draw();
        }
      };
      retryGeneration.onclick=()=>{generationAttempted=false;void generateMissingSurveys();};
      const showAffixRules=async()=>{
        if(!open()||saving)return;
        const ruleUI=moduleKeywordUI();
        const ruleDialog=pageDocument.createElement('dialog');
        ruleDialog.className='uic-dialog';
        ruleDialog.setAttribute('aria-label','关键词自动适配规则');
        ruleDialog.innerHTML='<form class="dialog-card"><h3>关键词自动适配规则</h3>'+
          '<p class="hint">适用于当前模块的所有机构，在新建任务或重新保存任务内容时生效。</p>'+
          '<div data-affix-list aria-live="polite">正在读取规则…</div>'+
          '<label class="field">前缀<input class="input" name="prefix" maxlength="120" placeholder="留空则不加前缀"></label>'+
          '<label class="field">后缀<input class="input" name="suffix" maxlength="120" placeholder="留空则不加后缀"></label>'+
          '<p class="task-row-error" role="alert" data-affix-error></p>'+
          '<div class="button-row"><button class="button secondary" type="button" data-affix-close>关闭</button><button class="button" type="submit" disabled>新增规则</button></div></form>';
        const form=ruleDialog.querySelector('form'),submit=form.querySelector('[type="submit"]');
        const close=form.querySelector('[data-affix-close]'),message=form.querySelector('[data-affix-error]');
        const list=form.querySelector('[data-affix-list]');
        const endpoint='/api/uic/task-keyword-affixes/'+encodeURIComponent(activeModuleCode);
        let busy=false,changed=false,ready=false;
        const active=()=>open()&&ruleDialog.open;
        const describe=rule=>[rule.prefix,'关键词',rule.suffix].filter(Boolean).join(' ');
        const renderRules=data=>{
          ready=data.storage_ready===true&&data.can_write!==false;
          if(ruleUI){
            const rules=data.effective||[];
            list.innerHTML=rules.length?'<div class="table-wrap"><table class="table"><thead><tr><th>类型</th><th>前缀</th><th>后缀</th><th>示例</th><th>操作</th></tr></thead><tbody>'+rules.map((rule,index)=>'<tr><td>'+(rule.kind==='default'?'默认':'自定义')+'</td><td>'+escapeHtml(rule.prefix||'—')+'</td><td>'+escapeHtml(rule.suffix||'—')+'</td><td>'+escapeHtml(rule.example)+'</td><td><button type="button" class="button danger small" data-remove-rule="'+index+'" '+(ready?'':'disabled')+'>删除</button></td></tr>').join('')+'</tbody></table></div>':'<p class="hint">当前没有拼接规则，将直接使用原始关键词。</p>';
            list.querySelectorAll('[data-remove-rule]').forEach(button=>button.onclick=async()=>{
              if(busy||!ready||!active())return;
              const rule=rules[Number(button.dataset.removeRule)];
              busy=true;submit.disabled=true;close.disabled=true;message.textContent='';
              try{
                const updated=await api(endpoint+'/'+encodeURIComponent(rule.rule_key),{method:'DELETE',body:{revision:rule.revision}});
                if(active()){changed=true;renderRules(updated);}
              }catch(reason){if(active())message.textContent=reason.message;}
              finally{busy=false;if(active()){submit.disabled=!ready;close.disabled=false;}}
            });
          }else list.innerHTML='<p><strong>默认规则</strong> '+data.defaults.map(rule=>escapeHtml(describe(rule))).join('、')+'</p>'+
            '<p><strong>自定义规则</strong> '+(data.items.length?data.items.map(rule=>escapeHtml(describe(rule))).join('、'):'暂无')+'</p>';
          submit.disabled=!ready||busy;
          if(!ready)message.textContent='自动适配规则尚未启用，请联系管理员。';
        };
        if(ruleUI){
          form.querySelector('.hint').textContent='当前模块所有机构的新协议任务在下次执行时使用这些规则。'+(wordDraft?'':'当前旧任务继续使用原有规则。');
          const prefix=form.elements.namedItem('prefix'),suffix=form.elements.namedItem('suffix');
          const preview=pageDocument.createElement('p');preview.className='hint';preview.setAttribute('aria-live','polite');
          message.before(preview);
          const example=()=>{preview.textContent='示例 · '+moduleKeywordUI().affixExample(prefix.value,suffix.value);};
          prefix.oninput=suffix.oninput=example;example();
        }
        close.onclick=()=>{if(!busy)ruleDialog.close();};
        ruleDialog.addEventListener('cancel',event=>{if(busy)event.preventDefault();});
        ruleDialog.addEventListener('close',()=>{
          ruleDialog.remove();
          if(changed&&open())void reload().then(async()=>{await renderSearchRows();schedulePreview();}).catch(reason=>{if(open())error.textContent=reason.message;});
        });
        form.onsubmit=async event=>{
          event.preventDefault();
          if(busy||!ready)return;
          const prefix=form.elements.namedItem('prefix'),suffix=form.elements.namedItem('suffix');
          const trim=ruleUI?ruleUI.trimAffix:value=>value.trim();
          const values={prefix:trim(prefix.value),suffix:trim(suffix.value)};
          if(!values.prefix&&!values.suffix){message.textContent='请至少填写前缀或后缀之一。';return;}
          busy=true;submit.disabled=true;close.disabled=true;message.textContent='';
          try{
            const result=await api(endpoint,{method:'POST',body:values});
            if(!active())return;
            changed=changed||result.created===true;
            renderRules(result);prefix.value='';suffix.value='';if(ruleUI)prefix.oninput();
            toast(result.created?'规则已新增':'该规则已存在');
          }catch(reason){if(active())message.textContent=reason.message;}
          finally{busy=false;if(active()){submit.disabled=!ready;close.disabled=false;}}
        };
        pageDocument.body.appendChild(ruleDialog);ruleDialog.showModal();
        try{const data=await api(endpoint);if(active())renderRules(data);}
        catch(reason){if(active()){list.textContent='';message.textContent=reason.message;}}
      };
      const updateSurveySelection=async(items,join=true)=>{
        if(!open()||!items.length)return;
        const platforms=[...new Set(items.map(item=>item.platform))];
        const ids=new Set(items.map(item=>Number(item.survey_query_id)));
        const unfiltered=filterTaskContentBinding(contentBinding,item=>item.institution_id===id);
        delete unfiltered.excluded_entries;
        const fresh=await api(baseUrl+'/task-content',{method:'POST',body:{
          module_code:activeModuleCode,platforms,content_binding:unfiltered,
        }});
        if(!open())return;
        const refs=platforms.flatMap(source=>(fresh.survey_entries[source]||[])
          .filter(item=>ids.has(Number(item.legacy_query_id)))
          .map(item=>({institution_id:id,source_kind:'survey',platform:source,entry_id:item.entry_id})));
        if(refs.length!==ids.size)throw new Error('语句已保存，部分语句的任务归属未能核实');
        const key=item=>JSON.stringify([item.institution_id,item.source_kind,item.platform,item.entry_id]);
        const affected=new Set(refs.map(key));
        contentBinding.excluded_entries=(contentBinding.excluded_entries||[]).filter(item=>!affected.has(key(item)));
        if(!join)contentBinding.excluded_entries.push(...refs);
        working.setExclusions(contentBinding.excluded_entries);
        coreCatalogs.delete(id);
        saveDraft();
        if(!join)return;
        await applyConfigurationSelection({kind:'survey',items,targetInstitutionId:id});
        await reload();
      };
      const drawRemovedWords=()=>moduleKeywordUI().drawRemoved(dialog.querySelector('[data-removed-words]'),wordDraft,editable&&!saving,draw);
      const drawPagination=(result,label)=>{
        dialog.querySelector('[data-editor-count]').textContent='第 '+page+' / '+result.pages+' 页 · '+result.total+' 条';
        dialog.querySelector('[data-editor-prev]').disabled=page===1;
        dialog.querySelector('[data-editor-next]').disabled=page===result.pages;
        const jump=dialog.querySelector('[data-editor-jump]');
        jump.innerHTML=pageJump().renderJump({page,pages:result.pages,label});
        pageJump().bindJump(jump,{onJump:goToPage});
      };
      const bindStatementToggles=()=>{
        for(const button of list.querySelectorAll('[data-statement-expand]')){
          const input=button.closest('.task-core-entry').querySelector('[data-statement-input]');
          const id=button.dataset.statementExpand;
          button.onclick=()=>{
            const expand=!expandedStatements.has(id);
            if(expand)expandedStatements.add(id);else expandedStatements.delete(id);
            input.dataset.expanded=String(expand);
            button.setAttribute('aria-expanded',String(expand));
            button.textContent=expand?'收起':'展开全文';
          };
        }
      };
      const draw=()=>{
        const wordView=wordDraft&&kind==='search';
        const dsView=kind==='survey'&&platform==='ds';
        const referenceButton=dialog.querySelector('[data-module-reference]');
        if(referenceButton)referenceButton.hidden=kind!=='search';
        const affixButton=dialog.querySelector('[data-editor-affixes]');
        if(affixButton)affixButton.hidden=kind!=='search';
        const result=dsView?domains.pageFor(dsQuery,page):wordView?wordDraft.page(query,sourceFilter,page):working.page(kind,platform==='ds-expression'?'ds':platform,query,page,scope.platforms);
        generationStatus.textContent=generationMessage;
        generationStatus.hidden=kind!=='survey'||dsView||!generationMessage;
        retryGeneration.hidden=kind!=='survey'||dsView||!generationFailed;
        submitButton.disabled=!editable||saving||generationPending;
        submitButton.hidden=dsOnly&&dsView;
        if(wordDraft){
          dialog.querySelector('[data-module-fallback]').hidden=!wordView;
          const removed=dialog.querySelector('[data-removed-words]');
          removed.hidden=!wordView;
          if(wordView){
            drawRemovedWords();
            dialog.querySelector('[data-module-fallback]').innerHTML=moduleKeywordUI().fallbackNotice({
              keyword_fallback:result.fallbackCount>0,keyword_fallback_count:result.fallbackCount,
            });
          }
          dialog.querySelector('[data-source-filter]').hidden=!wordView;
        }
        page=result.page;const platformSelect=dialog.querySelector('[data-editor-platform]');if(platformSelect)platformSelect.hidden=kind==='search';dialog.querySelectorAll('[data-editor-kind]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.editorKind===kind)));
        if(addButton){
          addButton.textContent=kind==='search'?(activeModuleCode==='phishing_website'?'新增普通关键词':'新增关键词'):'新增测绘语句';
        }
        if(domainSection)domainSection.hidden=!dsView;
        hint.hidden=dsView;
        contentSearch.placeholder=dsView?'搜索官方域名':'搜索完整内容';
        contentSearch.setAttribute('aria-label',contentSearch.placeholder);
        const filterText=dsView?dsQuery:query;
        if(contentSearch.value!==filterText)contentSearch.value=filterText;
        pagination.hidden=dsView&&!result.total;
        drawPagination(result,dsView?'官方域名':kind==='survey'?'测绘语句':'关键词');
        if(dsView){domains.drawRows(list,result);bindStatementToggles();void domains.load();return;}
        if(wordView){
          moduleKeywordUI().drawCards(list,result,{editable:editable&&!saving,draft:wordDraft,onEdit:drawRemovedWords,engines:engineLabels,
            remove:entry=>{wordDraft.excludeEntry(entry.entry_id);draw();},
            erase:async entry=>{
              if(saving)return;
              saving=true;draw();
              try{
                await api(baseUrl+'/module-keywords/'+encodeURIComponent(entry.keyword_key),{method:'DELETE',body:{revision:entry.core.revision,ordinary_only:true}});
                if(!open())return;
                wordDraft.forget(entry.keyword_key);await reload();await renderSearchRows();schedulePreview();toast('已从机构库删除');
              }catch(reason){if(open())error.textContent=reason.message;}
              finally{saving=false;if(open())draw();}
            }});
        }else list.innerHTML=result.items.map(entry=>entry.source==='module_keyword'||entry.reference_id?
          '<div class="task-core-entry" data-entry-id="'+escapeHtml(entry.entry_id)+'"><span>'+escapeHtml(entry.value)+'</span>'+
          (entry.reference_id?'<label>'+escapeHtml(entry.module_name)+' · 本任务引用 · '+escapeHtml(moduleKeywordUI().searchReferenceUse(engineLabels))+'<input class="input" data-reference-text="'+escapeHtml(entry.reference_id)+'" value="'+escapeHtml(working.referenceText(entry.reference_id))+'" '+(editable?'':'disabled')+'></label>':'')+'<div class="task-core-editor-actions">'+
          (editable?'<button type="button" class="button secondary small" data-editor-remove>从本次任务移除</button>':'')+'</div></div>':
          '<div class="task-core-entry" data-entry-id="'+escapeHtml(entry.entry_id)+'">'+
          (kind==='survey'?'<span class="tag">'+escapeHtml(layoutOptionLabel({value:entry.platform}))+
            (entry.source==='task'?' · 仅本任务':'')+'</span>'+
            (entry.generated?'<span class="tag" data-editor-generated-badge>自动生成</span>':'')+
            statement(entry.entry_id,entry.value,'完整测绘语句',!editable||(!entry.library_target&&entry.source!=='task')||saving):entry.parts.map((part,index)=>'<input class="input task-core-part '+(part.core?'task-core-word':'')+'" aria-label="'+(part.core?'机构核心词':'任务文字')+'" '+'data-part-index="'+index+'" '+(part.core?'data-core-key="'+escapeHtml(part.core)+'"':'')+' value="'+escapeHtml(part.core?working.coreValue(part.core):part.text||'')+'" '+(editable?'':'disabled')+'>').join(''))+
          '<div class="task-core-editor-actions">'+(editable?'<button class="button secondary small" type="button" data-editor-remove>从本次任务移除</button>'
          +(entry.library_target?'<button class="button danger small" type="button" data-editor-delete-library '+(saving?'disabled':'')+'>从数据库移除</button>':''):'')+'</div></div>').join('')||((kind==='survey'&&generationPending&&!query)?'':'<p class="hint">没有匹配内容。</p>');
        bindStatementToggles();
        for(const input of list.querySelectorAll('[data-entry-id] [data-statement-input]')){
          if(input.readOnly)continue;
          const id=input.closest('[data-entry-id]').dataset.entryId;
          input.oninput=()=>working.setSurveyText(result.items.find(item=>item.entry_id===id).platform,id,input.value);
        }
        list.querySelectorAll('[data-editor-remove]').forEach(button=>button.onclick=()=>{
          if(saving)return;
          const entryId=button.closest('[data-entry-id]').dataset.entryId;
          const source=kind==='survey'?result.items.find(item=>item.entry_id===entryId).platform:'';
          working.remove(kind,source,entryId);
          if(source&&!surveyCount(source))emptiedPlatforms.add(source);
          draw();
        });
        list.querySelectorAll('[data-editor-delete-library]').forEach(button=>button.onclick=async()=>{
          if(saving)return;
          const entry=result.items.find(item=>item.entry_id===button.closest('[data-entry-id]').dataset.entryId);
          const target=entry?.library_target;
          if(!target)return;
          saving=true;button.disabled=true;error.textContent='';
          let deleted=false;
          try{
            await api(baseUrl+'/library-items/'+encodeURIComponent(target.source)+'/'+encodeURIComponent(target.id),{method:'DELETE',body:{revision:target.revision}});
            deleted=true;
            const refreshShared=globalThis.UICSharedConfiguration?.publish({
              origin:form,
              changes:[{kind:entry.source_kind==='survey'?'survey_query':'keyword',before:{institution_id:id},after:null}],
            });
            if(!open())return;
            working.forgetLibraryTarget(target);
            await Promise.all([reload(),refreshShared]);
            if(open()){await Promise.all([renderSearchRows(),renderSurveyRows()]);schedulePreview();toast('已从机构库删除');}
          }catch(reason){if(open())error.textContent=deleted?'已从机构库删除，重新读取失败：'+reason.message:reason.message;}
          finally{saving=false;if(open())draw();}
        });
        for(const input of list.querySelectorAll('[data-entry-id] input')){
          if(input.dataset.referenceText){
            input.oninput=()=>working.setReferenceText(input.dataset.referenceText,input.value);
            continue;
          }
          const entryId=input.closest('[data-entry-id]').dataset.entryId,index=Number(input.dataset.partIndex);
          if(!input.dataset.coreKey){
            input.oninput=()=>working.setText(kind,kind==='search'?'':platform,entryId,index,input.value);
            continue;
          }
          const updateCore=()=>{
            working.setCore(input.dataset.coreKey,input.value);
            for(const other of list.querySelectorAll('[data-core-key]')){
              if(other!==input&&other.dataset.coreKey===input.dataset.coreKey)other.value=input.value;
            }
          };
          input.oninput=updateCore;
        }
      };
      if(addButton){
        const authoring=authoringApi.createController({
          api,pageDocument,entryHost:null,standalone:true,surveyForTask:true,toast,
          onCreated:detail=>updateSurveySelection([detail.item]),
          onCreatedBatch:detail=>updateSurveySelection(detail.items),
          onSurveyCreatedOnly:detail=>updateSurveySelection(detail.items,false),
          activeModuleCode, writableModules:[serviceModules.find(module=>module.module_code===activeModuleCode)||{module_code:activeModuleCode}],
          getInstitutions:()=>[institution],getSelectedInstitutionIds:()=>[id],
          isCurrent:()=>isPageActive()&&dialog.open,
          onSaved:async detail=>{
            if(!open())return;
            try{
              if(detail?.kind==='official_domains'){await refreshDomains();await domains?.load(true);}
              await reload();
            }
            catch(reason){error.textContent=reason.message;return {refresh_error:reason.message};}
          },
        });
        addButton.onclick=()=>{
          if(saving||domains?.isBusy())return;
          if(kind==='search'&&wordDraft&&Array.isArray(catalog.enabled_module_codes)&&!catalog.enabled_module_codes.includes(activeModuleCode)){
            error.textContent='该机构尚未开启此服务模块，开启后才能新增关键词。';
            return;
          }
          if(kind==='search'&&wordDraft)moduleKeywordUI().openAdd({doc:pageDocument,live:open,base:baseUrl,api,moduleCode:activeModuleCode,moduleName:activeModule.display_name||activeModuleCode,enabledModuleCodes:catalog.enabled_module_codes,
            done:async result=>{await reload();await renderSearchRows();schedulePreview();toast('已新增 '+Number(result.created_count||0)+' 条，跳过重复 '+Number(result.duplicate_count||0)+' 条');}});
          else if(kind==='search')authoring.openKeywordAuthoring({institutionId:id,sharedCoreKeywords:contentBinding.mode===SHARED_KEYWORDS_MODE});
          else authoring.openSurveyAuthoring({allowedPlatforms:selectedPlatforms,initialPlatform:platform==='ds-expression'?'ds':platform||(selectedPlatforms.length===1?selectedPlatforms[0]:''),
            onDraftQueries:async({items,targetInstitutionId})=>{
              if(!open()||String(targetInstitutionId)!==String(id)||!items.every(item=>scope.platforms.includes(item.platform)))throw Error('机构或平台已变化，请重新选择语句');
              working.addTaskSurveys(items);draw();
            }});
        };
      }
      if(wordDraft){
        dialog.querySelector('[data-source-filter]').onchange=e=>{sourceFilter=e.target.value;page=1;draw();};
      }
      const reference=dialog.querySelector('[data-module-reference]');
      if(reference)reference.onclick=()=>moduleKeywordUI().openReferences({doc:pageDocument,live:open,api,base:baseUrl,moduleCode:activeModuleCode,modules:serviceModules,draft:wordDraft||working,engines:engineLabels,taskLabel:taskNumber||'当前任务草稿',
        done:async refs=>{refs.forEach(ref=>(wordDraft||working).reference(ref));await reload();}});
      const affixes=dialog.querySelector('[data-editor-affixes]');
      if(affixes)affixes.onclick=showAffixRules;
      dialog.querySelectorAll('[data-editor-kind]').forEach(button=>button.onclick=()=>{kind=button.dataset.editorKind;page=1;draw();void generateMissingSurveys();});
      const platformSelect=dialog.querySelector('[data-editor-platform]');if(platformSelect)platformSelect.onchange=event=>{platform=event.target.value;page=1;draw();};
      contentSearch.oninput=event=>{if(kind==='survey'&&platform==='ds')dsQuery=event.target.value;else query=event.target.value;page=1;draw();};
      contentSearch.onkeydown=event=>{if(event.key==='Enter')event.preventDefault();};
      const goToPage=value=>{page=value;draw();};
      dialog.querySelector('[data-editor-prev]').onclick=()=>goToPage(page-1);dialog.querySelector('[data-editor-next]').onclick=()=>goToPage(page+1);dialog.querySelector('[data-editor-cancel]').onclick=()=>{if(!saving&&!domains?.isBusy())dialog.close();};dialog.addEventListener('cancel',event=>{if(saving)event.preventDefault();});dialog.addEventListener('close',()=>dialog.remove());
      dialog.querySelector('form').onsubmit=async event=>{
        event.preventDefault();if(saving||domains?.isBusy()||generationPending||!editable)return;saving=true;submitButton.disabled=true;error.textContent='';
        const focused=pageDocument.activeElement;
        if(focused?.matches('[data-editor-rows] [data-core-key]'))focused.blur();
        const editorForm=event.currentTarget;
        if(wordDraft){
          dialog.setAttribute('aria-busy','true');
          editorForm.setAttribute('aria-disabled','true');
          editorForm.inert=true;
        }
        try{
          const payload=working.payload();
          // The server verifies unchanged reference text against its signed origin.
          const editedWords=wordDraft?[
            ...wordDraft.updates(),
            ...wordDraft.binding().references.filter(ref=>!ref.capture_token||ref.core_text!==ref.origin_text),
          ]:payload.core_updates;
          for(const {core_text} of editedWords){
            if(!core_text.trim())throw new Error('机构核心词框被清空了。请恢复原值。若只想去掉本次任务的整条语句，请用「从本次任务移除」。');
            if([...core_text.trim()].length>480||Array.from(core_text).some(char=>char.charCodeAt(0)<32))
              throw new Error('机构核心词每个最多 480 个字符，不能含制表符等控制字符。');
          }
          for(const {query} of payload.survey_updates||[]){
            const length=Array.from(query.trim()).length;
            if(!length)throw new Error('完整测绘语句不能为空。');
            if(length>surveyWizard.MAX_QUERY_LENGTH)
              throw new Error(`完整测绘语句最多 ${surveyWizard.MAX_QUERY_LENGTH} 个字符。`);
          }
          if(wordDraft){
            const words=wordDraft.binding(payload.content_binding.excluded_entries);
            payload.core_updates=wordDraft.updates();
            payload.content_binding.references=words.references;
            payload.content_binding.excluded_keywords=words.excluded_keywords;
            payload.content_binding.excluded_entries=words.excluded_entries;
          }
          payload.content_binding=filterTaskContentBinding(payload.content_binding,item=>item.institution_id===id);const result=await api('/api/uic/institutions/'+encodeURIComponent(id)+'/task-content',{method:'PATCH',body:{module_code:activeModuleCode,platforms:canUseSurvey?taskSurveyPlatforms:[],...payload}});if(!isPageActive())return;
          const others=filterTaskContentBinding(contentBinding,item=>item.institution_id!==id);
          contentBinding={...others,...(others.survey_additions||result.content_binding?.survey_additions?{survey_additions:[...(others.survey_additions||[]),...(result.content_binding?.survey_additions||[])]}:{}),...(moduleMode||result.content_binding?.references?{references:[...(others.references||[]),...(result.content_binding?.references||[])]}:{}),...(moduleMode?{excluded_keywords:[...others.excluded_keywords,...(result.content_binding?.excluded_keywords||[])]}:{}),overrides:[...others.overrides,...(result.content_binding?.overrides||[])],
            excluded_entries:[...(others.excluded_entries||[]),...(result.content_binding?.excluded_entries||[])]};
          const stillEmpty=[...emptiedPlatforms].filter(source=>!scope.platforms.includes(source)||!surveyCount(source));
          if(stillEmpty.length)surveyGenerationDismissals.set(id,stillEmpty);else surveyGenerationDismissals.delete(id);
          coreCatalogs.set(id,Promise.resolve(result.catalog));saveDraft();await Promise.all([renderSearchRows(),renderSurveyRows()]);schedulePreview();toast(result.survey_updated_count?'测绘语句已保存到机构库。':
            result.core_updated_count?`核心词已更新到机构库。请点击「${finishTaskEdit}」完成任务修改。`:`已应用到任务草稿。请点击「${finishTaskEdit}」完成。`);dialog.close();
        }catch(reason){error.textContent=reason.message||'保存失败，当前编辑内容已保留。';if(reason.code==='TASK_CONTENT_CHANGED'||reason.code?.includes('CONFLICT')||/版本|冲突/.test(reason.message||'')){error.textContent+=' 请取消后重新打开最新内容。';coreCatalogs.delete(id);}}
        finally{
          saving=false;submitButton.disabled=!editable;
          if(wordDraft){
            editorForm.inert=false;
            editorForm.removeAttribute('aria-disabled');
            dialog.removeAttribute('aria-busy');
            if(dialog.open&&focused?.isConnected)focused.focus({preventScroll:true});
          }
        }
      };
      pageDocument.body.appendChild(dialog);draw();dialog.showModal();void generateMissingSurveys();
    };

    const candidateCache=new Map();
    const rowActionVersions=new Map();let institutionMembershipVersion=0;
    const invalidateRowAction=row=>{const version=(rowActionVersions.get(row.id) || 0)+1;rowActionVersions.set(row.id,version);return version;};
    const layoutOptionLabel=option=>({baidu:'百度',so360:'360搜索',bing:'必应',google:'Google',sogou:'搜狗',...surveyPlatforms.labels})[option.value] || option.label || option.value;
    const layoutAllLabel=(kind,count)=>`全部${kind==='search'?(activeTaskOptions.optionLabel==='搜索引擎'?'引擎':activeTaskOptions.optionLabel):'平台'}（${count}）`;
    const rowCandidates=async(kind,row)=>{
      const f=layoutApi.fields(kind),id=layoutApi.rowInstitution(row);
      const parents=kind==='search'?engineValues(row):(layoutState.rowRecovery[row.id]?.parents || row.platforms || []);
      const cacheKey=JSON.stringify([kind,id,row.keyword_type || '',kind==='survey'?[...parents].sort():[]]);
      if(!candidateCache.has(cacheKey)){const promise=(kind==='search'?loadSearchScopeCandidates({loadCandidates,row}):loadSurveyScopeCandidates({loadCandidates,row:{...row,platforms:parents}})).catch(error=>{if(candidateCache.get(cacheKey)===promise)candidateCache.delete(cacheKey);throw error;});candidateCache.set(cacheKey,promise);}
      const items=await candidateCache.get(cacheKey);
      return items.map(item=>({...item,institution_id:item.institution_id || id,...(kind==='survey'?{picker_key:`${item.platform}:${item.survey_query_id}`}:{})}));
    };
    const prepareLayoutRows=async(kind,version)=>{
      if(coreMode)return prepareCoreRows(kind,version);
      const rows=activeLayoutRows(kind),f=layoutApi.fields(kind);let next=0;
      const current=()=>isPageActive()&&version===(kind==='search'?searchRenderVersion:surveyRenderVersion);
      const worker=async()=>{while(next<rows.length&&current()){
        const row=rows[next++];if(row.shared_configuration_stale)continue;
        try{const revision=Number(row.scope_revision || 0);await hydrateLayoutCandidateRow({kind,row,loadRow:()=>rowCandidates(kind,row),isCurrent:()=>current()&&isScopeCurrent(row,revision)});if(!current()||!isScopeCurrent(row,revision))continue;
          if(kind==='survey'&&splitSurveyGroups)row.survey_group_catalog_ready=true;
          delete row.layout_load_error;
        }catch(error){if(current())row.layout_load_error=readableTaskMessage(error.message,{organizations:orgs,serviceModules}) || '候选加载失败';}
      }};
      await Promise.all(Array.from({length:Math.min(4,rows.length)},worker));
      return current();
    };
    const commitLayout=async kind=>{
      acceptLayout();saveDraft();await(kind==='search'?renderSearchRows():renderSurveyRows());schedulePreview();
    };
    const conditionMarkup=(row,kind)=>{
      if(coreMode)return coreConditionMarkup(row,kind);
      const f=layoutApi.fields(kind),children=row[f.children] || [],catalog=row[f.catalog] || [],parents=row[f.parents] || [];
      const options=kind==='search'?activeTaskOptions.optionValues:PLATFORMS.filter(value=>!splitSurveyGroups||(value==='hunter')===(row.survey_group==='hunter')).map(value=>({value,label:value}));
      const labels=new Map(options.map(option=>[option.value,layoutOptionLabel(option)]));
      const parentText=parents.length===options.length&&options.every(option=>parents.includes(option.value))?layoutAllLabel(kind,options.length):parents.length?parents.map(value=>labels.get(value)||value).join('、'):`未选择${kind==='search'?activeTaskOptions.optionLabel:'平台'}`;
      const emptyPlatforms=kind==='survey'&&row.picker_initialized&&!row.layout_load_error?parents.filter(platform=>!catalog.some(item=>item.platform===platform)):[];
      const scopeText=!row.picker_initialized?'全部（待加载）':catalog.length&&children.length===catalog.length?`全部（${catalog.length} 条）`:`已选 ${children.length} / ${catalog.length} 条`;
      const open=Boolean(layoutState.ui.rowEditors[row.id]),time=kind==='survey'?surveyRowTime(row,new Date(),taskMode):null;
      const hunter=kind==='survey'&&parents.includes('hunter');
      const dateInput=splitSurveyGroups&&kind==='survey'&&row.survey_group==='hunter';
      const inputTime=value=>dateInput?dateOnly(value):String(value || '').length===10?`${value}T00:00`:value;
      const capabilityWarning=(kind==='search'?searchCapabilityWarning:surveyCapabilityWarning)(row.institution_id || row.org_name,orgByName(row.institution_id || row.org_name));
      const disabled=capabilityWarning||!canManageActiveModule?'disabled':'';
      const childKey=item=>kind==='search'?String(item.keyword_id):`${item.platform}:${item.survey_query_id}`;
      const selectedKeys=new Set(children.map(childKey));
      const allowed=kind==='survey'?(layoutState.rowRecovery[row.id]?.parents || parents):[];
      return `<div class="task-condition ${capabilityWarning?'task-condition-disabled':''}" data-${kind}-row="${escapeHtml(row.id)}">
        <div class="task-condition-main"><span class="task-parent-summary">${escapeHtml(parentText)}</span><span class="task-range-summary">${escapeHtml(scopeText)}</span>
        ${kind==='survey'?`<div class="task-time-range"><label>${taskMode==='scheduled'?'首次查询开始':'开始'}<input class="input compact row-start" type="${dateInput?'date':'datetime-local'}" value="${escapeHtml(inputTime(time.start_time))}" ${disabled} ${time.dynamic?'disabled':''}></label><label>${taskMode==='scheduled'?'首次查询结束':'结束'}<input class="input compact row-end" type="${dateInput?'date':'datetime-local'}" value="${escapeHtml(inputTime(time.end_time))}" ${disabled} ${time.dynamic?'disabled':''}></label></div>`:''}
        <button class="text-btn" type="button" data-edit-condition aria-expanded="${open}">${open?'收起':'修改'}</button><button class="text-btn ${kind==='search'?'remove-search':'remove-survey'}" type="button" aria-label="删除此条${kind==='search'?'搜索':'测绘'}条件" data-delete-condition ${disabled}>×</button></div>
        ${hunter?`<p class="hint task-hunter-hint">${escapeHtml(hunterTimeHint(row,new Date(),taskMode))}</p>`:''}
        ${kind==='survey'&&taskMode==='scheduled'?`<p class="hint" data-scheduled-incremental-hint>${scheduledSurveyHint}${scheduleEdit?.intent?` ${scheduledSurveyEditHint}`:''}</p>`:''}
        ${time?.dynamic?'<p class="hint">实际执行时按北京时间的运行当天查询；此处日期仅用于预览。</p>':''}
        ${capabilityWarning?`<p class="task-row-error">${escapeHtml(capabilityWarning)}</p>`:''}
        ${row.layout_load_error?`<p class="task-row-error">${escapeHtml(row.layout_load_error)} <button class="text-btn" type="button" data-retry-row>重新读取</button></p>`:''}
        ${emptyPlatforms.length?`<p class="hint" data-empty-platforms>${escapeHtml(emptyPlatforms.map(value=>layoutOptionLabel({value})).join('、'))}：无可执行语句，不进入本次预览。</p>`:''}
        ${!layoutApi.meaningful(row,kind)?'<p class="hint">当前条件未配置有效内容，不参与执行。</p>':''}
        <div class="task-scope-editor" ${open?'':'hidden'}><div class="task-scope-options"><span>${escapeHtml(kind==='search'?activeTaskOptions.optionLabel:'测绘平台')}</span><button class="text-btn" type="button" data-all-parents ${disabled}>全选</button><button class="text-btn" type="button" data-clear-parents ${disabled}>取消全选</button>${options.map(option=>`<label><input type="checkbox" data-parent-value="${escapeHtml(option.value)}" ${parents.includes(option.value)?'checked':''} ${disabled}>${escapeHtml(layoutOptionLabel(option))}</label>`).join('')}</div>
        <details class="task-scope-picker"><summary>${kind==='search'?'关键字范围':'测绘语句范围'} · ${escapeHtml(scopeText)}</summary><div class="task-scope-toolbar"><input class="input" type="search" data-content-filter placeholder="搜索${kind==='search'?'关键字':'测绘语句'}"><button class="text-btn" type="button" data-all-children ${disabled}>全选</button><button class="text-btn" type="button" data-clear-children ${disabled}>清空全部</button><span class="hint">作用于本条件的全部合法候选，搜索仅过滤显示</span></div><div class="task-scope-candidates">${catalog.length?catalog.map(item=>{const key=childKey(item),content=item.value || item.label || item.query || item.keyword || `#${item[f.id]}`,inactive=kind==='survey'&&!allowed.includes(item.platform);return `<div class="task-scope-option" data-content-value="${escapeHtml(content)}"><label><input type="checkbox" data-child-key="${escapeHtml(key)}" ${selectedKeys.has(key)?'checked':''} ${disabled} ${inactive?'disabled':''}><span class="task-scope-content" title="${escapeHtml(content)}">${escapeHtml(content)}${kind==='survey'?` · ${escapeHtml(surveyPlatforms.label(item.platform))}`:''}</span></label><button class="text-btn" type="button" data-view-content>查看完整内容</button><div class="task-full-content" hidden>${escapeHtml(content)}<button class="text-btn" type="button" data-close-content>返回</button></div></div>`;}).join(''):`<div class="hint">没有有效${kind==='search'?'关键字':'测绘语句'}，请到机构中心维护</div>`}</div><p class="hint" data-no-content-matches hidden>没有匹配内容</p></details></div></div>`;
    };
    const bindCondition=(element,row,kind)=>{
      if(coreMode)return bindCoreCondition(element,row,kind);
      const f=layoutApi.fields(kind);
      const retry=element.querySelector('[data-retry-row]');if(retry)retry.onclick=async()=>{if(retry.disabled)return;retry.disabled=true;retry.textContent='正在读取…';if(row.shared_configuration_stale){await refreshSavedConfigurationCandidates({kind:kind==='search'?'keyword':'survey',targetInstitutionId:layoutApi.rowInstitution(row)});return;}await(kind==='search'?renderSearchRows():renderSurveyRows());if(isPageActive()){saveDraft();schedulePreview();}};
      element.querySelector('[data-edit-condition]').onclick=()=>{layoutState.ui.rowEditors[row.id]=!layoutState.ui.rowEditors[row.id];const open=layoutState.ui.rowEditors[row.id];element.querySelector('.task-scope-editor').hidden=!open;const button=element.querySelector('[data-edit-condition]');button.textContent=open?'收起':'修改';button.setAttribute('aria-expanded',String(open));};
      element.querySelector('[data-delete-condition]').onclick=async()=>{syncLayout();layoutApi.deleteRow(layoutState,kind,row.id);await commitLayout(kind);};
      const setParents=async values=>{
        syncLayout();
        const actionVersion=invalidateRowAction(row),membershipVersion=institutionMembershipVersion;
        const actionCurrent=()=>isPageActive()&&rowActionVersions.get(row.id)===actionVersion&&institutionMembershipVersion===membershipVersion&&selectedNames().includes(layoutApi.rowInstitution(row))&&(kind==='search'?searchRows:surveyRows).includes(row);
        // Loading the chosen platform catalogue is an explicit user action. Rendering never restores an empty selection.
        if(kind==='survey'&&values.length){try{const id=layoutApi.rowInstitution(row),items=await loadSurveyScopeCandidates({loadCandidates,row:{...row,platforms:values}});if(!actionCurrent())return;row.in_scope_queries=[...new Map([...(row.in_scope_queries || []),...items.map(item=>({...item,institution_id:item.institution_id || id,picker_key:`${item.platform}:${item.survey_query_id}`}))].map(item=>[`${item.platform}:${item.survey_query_id}`,item])).values()];row.in_scope_survey_query_ids=uniqueNumbers(row.in_scope_queries.map(item=>item.survey_query_id));}catch(error){if(error?.code==='STALE_TASK_CANDIDATES')return;if(actionCurrent()){row.layout_load_error=readableTaskMessage(error.message,{organizations:orgs,serviceModules}) || '平台候选加载失败';drawLayoutKind(kind,kind==='search'?searchBody:surveyBody);}return;}}
        if(!actionCurrent())return;
        layoutApi.setParents(layoutState,kind,row,values);await commitLayout(kind);
      };
      element.querySelectorAll('[data-parent-value]').forEach(control=>control.onchange=()=>setParents([...element.querySelectorAll('[data-parent-value]:checked')].map(input=>input.dataset.parentValue)));
      element.querySelector('[data-all-parents]').onclick=()=>setParents(kind==='search'?activeTaskOptionValues:PLATFORMS.filter(value=>!splitSurveyGroups||(value==='hunter')===(row.survey_group==='hunter')));
      element.querySelector('[data-clear-parents]').onclick=()=>setParents([]);
      const scopeDetails=element.querySelector('.task-scope-picker');if(layoutState.ui.scopeEditors[row.id])scopeDetails.open=true;scopeDetails.ontoggle=()=>{layoutState.ui.scopeEditors[row.id]=scopeDetails.open;};
      const setChildren=async items=>{invalidateRowAction(row);layoutState.ui.scopeEditors[row.id]=scopeDetails.open;syncLayout();layoutApi.setChildren(layoutState,kind,row,items);await commitLayout(kind);};
      element.querySelector('[data-clear-children]').onclick=()=>setChildren([]);
      element.querySelector('[data-all-children]').onclick=()=>{const parents=layoutState.rowRecovery[row.id]?.parents || row[f.parents] || [];return setChildren((row[f.catalog] || []).filter(item=>kind==='search'||parents.includes(item.platform)));};
      element.querySelectorAll('[data-child-key]').forEach(control=>control.onchange=()=>{
        const keys=new Set([...element.querySelectorAll('[data-child-key]:checked')].map(input=>input.dataset.childKey));
        return setChildren((row[f.catalog] || []).filter(item=>keys.has(kind==='search'?String(item.keyword_id):`${item.platform}:${item.survey_query_id}`)));
      });
      const contentFilter=element.querySelector('[data-content-filter]');contentFilter.oninput=()=>{const needle=contentFilter.value.trim().toLocaleLowerCase();let matches=0;element.querySelectorAll('[data-content-value]').forEach(item=>{item.hidden=!item.dataset.contentValue.toLocaleLowerCase().includes(needle);if(!item.hidden)matches++;});element.querySelector('[data-no-content-matches]').hidden=matches>0;};
      element.querySelectorAll('[data-view-content]').forEach(button=>button.onclick=()=>{button.nextElementSibling.hidden=false;button.hidden=true;});
      element.querySelectorAll('[data-close-content]').forEach(button=>button.onclick=()=>{const full=button.closest('.task-full-content');full.hidden=true;full.previousElementSibling.hidden=false;});
      if(kind==='survey')for(const selector of ['.row-start','.row-end']){
        const input=element.querySelector(selector);
        input.oninput=input.onchange=()=>{row.start_time=element.querySelector('.row-start').value;row.end_time=element.querySelector('.row-end').value;if(row.time_mode===completedCalendarDays)row.time_mode='';const hint=element.querySelector('.task-hunter-hint');if(hint)hint.textContent=hunterTimeHint(row,new Date(),taskMode);const summary=surveyBody.querySelector('[data-layout-summary-text]');if(summary)summary.textContent=layoutSummaryText('survey');saveDraft();schedulePreview();};
      }
    };
    const addInstitutionCondition=async(kind,institutionId,surveyGroup=null)=>{
      if(!canManageActiveModule)return;
      if(!institutionId){layoutState.ui.expandedKinds[kind]=true;await(kind==='search'?renderSearchRows():renderSurveyRows());toast('请先展开要增加条件的机构');return;}
      const row=kind==='search'?newSearchRow():newSurveyRow();row.org_name=String(institutionId);row.institution_id=String(institutionId);row.institution_scope='explicit';
      if(kind==='survey'&&splitSurveyGroups){row.platforms=PLATFORMS.filter(value=>(value==='hunter')===(surveyGroup==='hunter'));row.platform=row.platforms.length===1?row.platforms[0]:'';row.survey_group=surveyGroup || 'other';}
      syncLayout();layoutState[layoutApi.fields(kind).rows].push(row);delete layoutState.removedKinds[layoutApi.key(layoutState,institutionId,kind)];layoutApi.openInstitution(layoutState,kind,institutionId);layoutState.ui.rowEditors[row.id]=true;await commitLayout(kind);
    };
    const layoutSummaryText=(kind,rows=activeLayoutRows(kind))=>{
      if(coreMode)return '已选 '+selectedOrganizations.length+' 家机构 · 机构已保存内容 · '+rows.reduce((sum,row)=>sum+(row[layoutApi.fields(kind).parents]||[]).length,0)+' 个来源';
      const availableOptions=kind==='search'?activeTaskOptions.optionValues:PLATFORMS.map(value=>({value,label:value}));
      const optionLabels=Object.fromEntries(availableOptions.map(item=>[item.value,layoutOptionLabel(item)]));
      const summary=layoutApi.summarize({rows,institutions:selectedOrganizations,kind,optionLabels});
      const f=layoutApi.fields(kind),validRows=rows.filter(row=>layoutApi.meaningful(row,kind));if(validRows.length&&validRows.every(row=>row[f.parents]?.length===availableOptions.length&&availableOptions.every(option=>row[f.parents].includes(option.value))))summary.options=layoutAllLabel(kind,availableOptions.length);
      return [summary.coverage,summary.options,summary.scope,summary.time].filter(Boolean).join(' · ');
    };
    const drawLayoutKind=(kind,body)=>{
      const scrollParents=[];
      for(let node=body;node;node=node.parentElement)scrollParents.push([node,node.scrollTop,node.scrollLeft]);
      const oldList=body.querySelector('.task-institution-list'),listScroll=oldList?[oldList.scrollTop,oldList.scrollLeft]:null;
      const scopes=new Map([...body.querySelectorAll(`[data-${kind}-row]`)].map(element=>{
        const active=element.ownerDocument.activeElement,candidates=element.querySelector('.task-scope-candidates');
        return [element.dataset[kind==='search'?'searchRow':'surveyRow'],{filter:element.querySelector('[data-content-filter]')?.value || '',scroll:candidates?[candidates.scrollTop,candidates.scrollLeft]:null,focus:element.contains(active)?{child:active.dataset.childKey,parent:active.dataset.parentValue,filter:active.hasAttribute('data-content-filter')}:null}];
      }));
      body.removeAttribute('aria-busy');
      const rows=activeLayoutRows(kind),label=kind==='search'?'搜索':'测绘',multi=selectedOrganizations.length>1;
      const expanded=layoutState.ui.expandedKinds[kind],filter=layoutState.ui.institutionFilters[kind] || '';
      const orgMarkup=org=>{
        const id=taskInstitutionId(org),own=rows.filter(row=>layoutApi.rowInstitution(row)===id),open=layoutState.ui.expandedInstitutionIds[kind]===id;
        const backup=layoutApi.hasBackup(layoutState,id,kind),matches=institutionName(org).toLocaleLowerCase().includes(filter.trim().toLocaleLowerCase());
        const otherRows=activeLayoutRows(kind==='search'?'survey':'search').filter(row=>layoutApi.rowInstitution(row)===id);
        return `<div class="task-org-item" data-layout-institution="${escapeHtml(id)}" ${matches?'':'hidden'}><div class="task-org-header"><button class="text-btn task-org-title" type="button" data-open-institution="${escapeHtml(id)}" aria-expanded="${open}" title="${escapeHtml(taskInstitutionLabel(org))}">${splitSurveyGroups?`<span class="task-org-name">${escapeHtml(institutionName(org))}</span><small class="task-org-ops">OPS ID: ${escapeHtml(String(org.ops_tenant_id ?? '').trim() || '未提供')}</small>`:escapeHtml(taskInstitutionLabel(org))}</button><span>${own.length?`${own.length} 组${label}配置`:`未添加${label}`}</span>${coreMode?`<button class="text-btn" type="button" data-edit-core="${escapeHtml(id)}">编辑内容</button>`:""}<button class="text-btn" type="button" data-kind-action="${escapeHtml(id)}" ${canManageActiveModule?'':'disabled'}>${own.length?'移除':backup?'恢复':'添加'}${label}</button></div>${moduleMode&&kind==='search'?moduleKeywordUI().fallbackNotice(own[0]?.core_catalog,id):''}<div class="task-org-content" ${open || !multi?'':'hidden'}>${!own.length&&!otherRows.some(row=>layoutApi.meaningful(row,kind==='search'?'survey':'search'))?'<p class="hint">该机构本次无可执行内容。</p>':''}${kind==='survey'&&splitSurveyGroups&&own.some(row=>row.survey_group_pending)?'<p class="task-row-error" role="status">测绘语句平台归属尚未读取完成，原选择已保留。读取失败时请重新加载后继续。</p>':''}${kind==='survey'&&splitSurveyGroups&&!coreMode?['other','hunter'].map(group=>{const groupRows=own.filter(row=>row.survey_group===group);return groupRows.length?`<section class="task-survey-group" data-survey-group="${group}"><div class="task-survey-group-head"><h4>${group==='hunter'?'Hunter 测绘 · 按天':'其他平台测绘'}</h4><button class="text-btn" type="button" data-add-survey-group="${group}" data-group-institution="${escapeHtml(id)}" ${canManageActiveModule?'':'disabled'}>增加条件</button></div>${groupRows.map(row=>conditionMarkup(row,kind)).join('')}</section>`:`<button class="text-btn" type="button" data-add-survey-group="${group}" data-group-institution="${escapeHtml(id)}" ${canManageActiveModule?'':'disabled'}>添加${group==='hunter'?' Hunter 测绘':'其他平台测绘'}</button>`;}).join(''):own.map(row=>conditionMarkup(row,kind)).join('')}${own.length&&!coreMode&&!(kind==='survey'&&splitSurveyGroups)?`<button class="text-btn" type="button" data-add-institution-condition="${escapeHtml(id)}" ${canManageActiveModule?'':'disabled'}>增加条件</button>`:own.length?'':`<p class="hint">尚未添加${label}配置，可${backup?'恢复此前完整配置':'添加自身有效配置'}。</p>`}</div></div>`;
      };
      const collapsedWarnings=moduleMode&&multi&&kind==='search'?selectedOrganizations.map(org=>{
        const id=taskInstitutionId(org),catalog=rows.find(row=>layoutApi.rowInstitution(row)===id)?.core_catalog;
        return catalog?.keyword_fallback?'<div class="module-summary-warning"><strong>'+escapeHtml(institutionName(org))+'</strong>'+moduleKeywordUI().fallbackNotice(catalog,id)+'</div>':'';
      }).join(''):'';
      body.innerHTML=selectedOrganizations.length?(multi?`<div class="task-layout-summary"><span data-layout-summary-text>${escapeHtml(layoutSummaryText(kind,rows))}</span><button class="text-btn" type="button" data-layout-modify aria-expanded="${expanded}">${expanded?'收起':'修改'}</button></div>${collapsedWarnings?`<div data-collapsed-warnings ${expanded?'hidden':''}>${collapsedWarnings}</div>`:''}<div data-kind-list ${expanded?'':'hidden'}><div class="task-institution-toolbar"><label>查找机构<input class="input" type="search" data-institution-filter value="${escapeHtml(filter)}" placeholder="机构名称"></label><button class="text-btn" type="button" data-clear-institution-filter>清除搜索</button><span data-institution-match-count></span></div><div class="task-institution-list">${selectedOrganizations.map(orgMarkup).join('')}<p class="hint" data-no-institution-matches hidden>未找到匹配机构</p></div></div>`:orgMarkup(selectedOrganizations[0])):'<p class="hint">请先选择任务机构</p>';
      const modify=body.querySelector('[data-layout-modify]');
      if(modify)modify.onclick=()=>{
        const expanded=!layoutState.ui.expandedKinds[kind];
        layoutState.ui.expandedKinds[kind]=expanded;
        body.querySelector('[data-kind-list]').hidden=!expanded;
        const warnings=body.querySelector('[data-collapsed-warnings]');
        if(warnings)warnings.hidden=expanded;
        modify.textContent=expanded?'收起':'修改';
        modify.setAttribute('aria-expanded',String(expanded));
      };
      const filterInput=body.querySelector('[data-institution-filter]');
      const filterInstitutions=()=>{if(!filterInput)return;layoutState.ui.institutionFilters[kind]=filterInput.value;const needle=filterInput.value.trim().toLocaleLowerCase();let count=0;body.querySelectorAll('[data-layout-institution]').forEach(item=>{const org=selectedOrganizations.find(org=>taskInstitutionId(org)===item.dataset.layoutInstitution);item.hidden=!institutionName(org).toLocaleLowerCase().includes(needle);if(!item.hidden)count++;});body.querySelector('[data-institution-match-count]').textContent=`匹配 ${count} / ${selectedOrganizations.length} 家`;body.querySelector('[data-no-institution-matches]').hidden=count>0;};
      if(filterInput){filterInput.oninput=filterInstitutions;body.querySelector('[data-clear-institution-filter]').onclick=()=>{filterInput.value='';filterInstitutions();filterInput.focus();};filterInstitutions();}
      body.querySelectorAll('[data-open-institution]').forEach(button=>button.onclick=()=>{
        const id=button.dataset.openInstitution,wasOpen=button.getAttribute('aria-expanded')==='true';
        if(wasOpen)layoutState.ui.expandedInstitutionIds[kind]=null;
        else{
          layoutApi.openInstitution(syncLayout(),kind,id);
          button.closest('.task-org-item').querySelectorAll(`[data-${kind}-row]`).forEach(element=>{
            if(coreMode)return;
            element.querySelector('.task-scope-editor').hidden=false;
            const edit=element.querySelector('[data-edit-condition]');edit.textContent='收起';edit.setAttribute('aria-expanded','true');
            element.querySelector('.task-scope-picker').open=true;
          });
        }
        body.querySelectorAll('[data-layout-institution]').forEach(item=>{const open=item.dataset.layoutInstitution===layoutState.ui.expandedInstitutionIds[kind];item.querySelector('[data-open-institution]').setAttribute('aria-expanded',String(open));item.querySelector('.task-org-content').hidden=multi&&!open;});
        if(!wasOpen){const list=body.querySelector('.task-institution-list');const item=button.closest('.task-org-item');if(list){list.scrollIntoView({block:'start',inline:'nearest'});list.scrollTop+=item.getBoundingClientRect().top-list.getBoundingClientRect().top;}}
      });
      body.querySelectorAll('[data-edit-core]').forEach(button=>button.onclick=()=>openCoreEditor(button.dataset.editCore));
      body.querySelectorAll('[data-kind-action]').forEach(button=>button.onclick=async event=>{event.stopPropagation();if(!canManageActiveModule)return;const id=button.dataset.kindAction;syncLayout();const own=activeLayoutRows(kind).some(row=>layoutApi.rowInstitution(row)===id);if(own)layoutApi.removeKind(layoutState,id,kind);else if(!layoutApi.restoreKind(layoutState,id,kind))return addInstitutionCondition(kind,id);await commitLayout(kind);});
      body.querySelectorAll('[data-add-survey-group]').forEach(button=>button.onclick=()=>addInstitutionCondition('survey',button.dataset.groupInstitution,button.dataset.addSurveyGroup));
      body.querySelectorAll('[data-add-institution-condition]').forEach(button=>button.onclick=()=>addInstitutionCondition(kind,button.dataset.addInstitutionCondition));
      rows.forEach(row=>{
        const element=[...body.querySelectorAll(`[data-${kind}-row]`)].find(item=>item.dataset[kind==='search'?'searchRow':'surveyRow']===row.id);if(!element)return;
        bindCondition(element,row,kind);
        const saved=scopes.get(row.id);if(!saved)return;
        const filter=element.querySelector('[data-content-filter]');if(filter){filter.value=saved.filter;filter.oninput();}
        const target=saved.focus?.filter?filter:saved.focus?.child?[...element.querySelectorAll('[data-child-key]')].find(item=>item.dataset.childKey===saved.focus.child):saved.focus?.parent?[...element.querySelectorAll('[data-parent-value]')].find(item=>item.dataset.parentValue===saved.focus.parent):null;
        target?.focus({preventScroll:true});
        const candidates=element.querySelector('.task-scope-candidates');if(candidates&&saved.scroll){candidates.scrollTop=saved.scroll[0];candidates.scrollLeft=saved.scroll[1];}
      });
      const list=body.querySelector('.task-institution-list');if(list&&listScroll){list.scrollTop=listScroll[0];list.scrollLeft=listScroll[1];}
      scrollParents.forEach(([node,top,left])=>{node.scrollTop=top;node.scrollLeft=left;});
    };
    async function renderSearchRows(){
      const version=++searchRenderVersion;searchPickers.forEach(picker=>picker.destroy());searchPickers.clear();
      if(await prepareLayoutRows('search',version))drawLayoutKind('search',searchBody);
    }
    async function renderSurveyRows(){
      if(!canUseSurvey||!surveyBody)return;
      const version=++surveyRenderVersion;
      if(!coreMode&&hydrateScheduleEditSurveyGrouping){
        const isCurrent=()=>isPageActive()&&version===surveyRenderVersion;
        const restored=await restoreScheduleEditSurveyGroups(surveyRows,loadCandidates,{isCurrent});
        if(!isCurrent())return;
        surveyRows=restored;
        hydrateScheduleEditSurveyGrouping=false;
      }
      normalizeSurveyGroups();
      surveyPickers.forEach(picker=>picker.destroy());surveyPickers.clear();
      if(await prepareLayoutRows('survey',version)){normalizeSurveyGroups();layoutState.surveyRows=surveyRows;drawLayoutKind('survey',surveyBody);}
    }


    let currentConditions=null,conditionWarnings=[];
    const buildIntent = (mode=taskMode) => {
      if(moduleMode&&!editContext){
        const blocked=[...activeLayoutRows('search'),...activeLayoutRows('survey')].find(row=>
          Array.isArray(row.core_catalog?.enabled_module_codes)&&!row.core_catalog.enabled_module_codes.includes(activeModuleCode));
        if(blocked){
          const institution=orgByName(layoutApi.rowInstitution(blocked));
          throw new Error(`机构“${institutionName(institution) || '所选机构'}”尚未开启当前服务模块，无法创建任务。`);
        }
      }
      for(const kind of ['search','survey']){const failed=activeLayoutRows(kind).find(row=>row.layout_load_error);if(failed){const org=orgs.find(item=>taskInstitutionId(item)===layoutApi.rowInstitution(failed));throw new Error(`机构“${institutionName(org) || '所选机构'}”的${kind==='survey'?'测绘语句':'关键字'}尚未读取成功，请点击该条件的“重新读取”后继续`);}}
      if(!coreMode&&splitSurveyGroups&&activeLayoutRows('survey').some(row=>row.survey_group_pending))throw new Error('测绘语句平台归属尚未读取完成，原选择已保留，请重新加载后继续');
      const data = new FormData(form);
      const currentSurveyRows=coreMode?coreSurveyRows():activeLayoutRows('survey');
      // The immediate action uses the visible bounds as a fixed one-off query.
      const selectedSurveys=mode===taskMode||deps.resumeRealtime?currentSurveyRows:currentSurveyRows.map(row=>({...row,time_mode:''}));
      const result=buildTaskIntent({organizations:selectedOrganizations,searchRows:activeLayoutRows('search'),surveyRows:selectedSurveys,moduleCode:activeModuleCode,taskMode:mode,
        ...(coreMode?{contentBinding:{...contentBinding,overrides:(contentBinding.overrides||[]).filter(item=>selectedNames().includes(item.institution_id))},sourceSchedules:sourceTiming&&mode==='scheduled'&&!precreatedContentEdit?.schedule_id?coreSourceSchedules():[]}:{}),
        taskName:data.get('task_name'),priority:data.get('priority'),maxResults:data.get('max_results'),surveyEnabled:canUseSurvey,taskOptions:activeTaskOptions,
        sourceScheduleId:precreatedContentEdit?.schedule_id || scheduleEdit?.intent?.source_schedule_id,
        sourceScheduleVersion:precreatedContentEdit?.row_version || scheduleEdit?.intent?.source_schedule_version});
      if(mode===taskMode){currentConditions=result.conditions;conditionWarnings=result.warnings;}
      if(result.errors.length)throw new Error(result.errors.join('；'));
      return result.intent;
    };
    const previewStatus = pageDocument.querySelector('#taskPreviewStatus');
    const generatePreview = pageDocument.querySelector('#generateTaskPreview');
    const executionMount=()=>{let mount=pageDocument.querySelector('#taskExecutionPreview');if(!mount){mount=previewSummary.ownerDocument.createElement('div');mount.id='taskExecutionPreview';previewSummary.appendChild(mount);}return mount;};
    const renderExecution=(state,preview=null)=>globalThis.UICTaskExecutionPreview?.renderExecutionPreview(executionMount(),{state,preview,selectedInstitutionCount:selectedOrganizations.length,onLocate:async({institutionId,kind})=>{
      if(!isPageActive()||!selectedNames().includes(String(institutionId))||!['search','survey'].includes(kind))return;
      layoutApi.openInstitution(layoutState,kind,institutionId);layoutState.ui.institutionFilters[kind]='';await(kind==='search'?renderSearchRows():renderSurveyRows());
      const body=kind==='search'?searchBody:surveyBody,item=[...(body?.querySelectorAll('[data-layout-institution]')||[])].find(element=>element.dataset.layoutInstitution===String(institutionId));item?.querySelector('[data-open-institution]')?.focus({preventScroll:true});const list=item?.closest('.task-institution-list');if(list){list.scrollIntoView({block:'start',inline:'nearest'});list.scrollTop+=item.getBoundingClientRect().top-list.getBoundingClientRect().top;}else item?.scrollIntoView({block:'nearest'});
    }});
    previewLoader = createPreviewLoader({api,storage:deps.resumeRealtime?undefined:sessionStorage,owner:user?.user_id,moduleCode:activeModuleCode,taskMode,isActive:isPageActive,
      onState:status=>{
        if(status.restored){const panel=pageDocument.querySelector('#taskPreviewPanel');if(panel)panel.open=true;}
        renderTaskPreviewState({status,statusNode:previewStatus,button:generatePreview,summaryNode:previewSummary,box:previewBox,organizations:orgs,serviceModules});
        if(splitSurveyGroups&&status.state!=='completed'){const submit=pageDocument.querySelector(taskMode==='scheduled'?'#saveScheduledTask':'#submitTask');if(submit)submit.textContent=taskMode==='scheduled'?(scheduleEdit?'保存定时任务修改':'创建定时任务'):'提交任务';}
        if(status.state!=='completed'){const state=status.state==='stale'?'stale':['failed','invalid'].includes(status.state)?'error':['loading','checking','queued','running'].includes(status.state)?'loading':'idle';renderExecution(state);}
      },
      onResult:preview=>{
        previewSummary.innerHTML=globalThis.UICTaskExecutionPreview?previewWarningsMarkup([...planningWarnings,...conditionWarnings],preview.warnings):`${previewSummaryMarkup(preview.summary)}${previewWarningsMarkup([...planningWarnings,...conditionWarnings],preview.warnings)}`;
        if(coreMode||splitSurveyGroups){const plan=taskSubmissionPlan(preview,taskMode);previewSummary.insertAdjacentHTML('afterbegin',taskMode==='scheduled'?scheduledSubmissionPlanMarkup(plan,{organizations:selectedOrganizations,surveyRows:coreMode?coreSurveyRows():activeLayoutRows('survey')}):realtimeSubmissionPlanMarkup(plan));const submit=pageDocument.querySelector(taskMode==='scheduled'?'#saveScheduledTask':'#submitTask');if(submit&&plan?.task_count)submit.textContent=taskMode==='scheduled'?(scheduleEdit?`保存 ${plan.task_count} 个定时任务修改`:`创建 ${plan.task_count} 个定时任务`):`提交 ${plan.task_count} 个任务`;}
        previewBox.textContent=JSON.stringify(readablePreviewRequest(preview.resolved_request || {}),null,2);
        renderExecution('ready',preview);
      },
    });
    let immediatePreviewKey='',immediatePreviewState='empty',immediateTaskCount=0;
    const updateImmediateButton=()=>{
      if(!immediateButton)return;
      immediateButton.textContent=immediateTaskCount?`立即执行 ${immediateTaskCount} 个任务`:'立即执行';
      immediateButton.disabled=!canManageActiveModule||scheduledSubmitting||submitting||
        !(immediateTaskCount||['manual','failed'].includes(immediatePreviewState));
    };
    if(immediateButton){
      immediateButton.hidden=!canManageActiveModule;
      immediatePreviewLoader=createPreviewLoader({api,taskMode:'realtime',isActive:isPageActive,
        ...(deps.resumeRealtime?{storage:sessionStorage,owner:user?.user_id,moduleCode:activeModuleCode}:{}),
        onState:({state})=>{immediatePreviewState=state;immediateTaskCount=0;updateImmediateButton();},
        onResult:preview=>{immediateTaskCount=preview.realtime_submission_plan?.task_count||0;updateImmediateButton();},
      });
    }
    const scheduleImmediatePreview=()=>{
      if(!immediatePreviewLoader||!canManageActiveModule)return;
      try{
        const intent=buildIntent('realtime');
        const revisions=[...activeLayoutRows('search'),...activeLayoutRows('survey')].map(row=>row.core_catalog?.revision);
        const key=JSON.stringify([intent,revisions]);
        if(key===immediatePreviewKey)return;
        immediatePreviewKey=key;
        void requestIdentity.invalidateIntent(intent);
        immediatePreviewLoader.schedule(intent);
      }catch(error){immediatePreviewKey='';immediatePreviewLoader.rejectValidation(error.message);}
    };
    const refreshPreview = ({fresh=true}={}) => {try{if(taskMode==='scheduled'&&!precreatedContentEdit?.schedule_id&&!deps.chooseScheduleDetails&&!readInlineSchedule({interactive:true}))return Promise.resolve(null);return previewLoader.generate(buildIntent(),{fresh});}catch(error){return Promise.resolve(previewLoader.rejectValidation(error.message));}};
    const schedulePreview = () => {scheduleImmediatePreview();try{if(taskMode==='scheduled'&&!precreatedContentEdit?.schedule_id&&!deps.chooseScheduleDetails&&!readInlineSchedule())return previewLoader.rejectValidation('请先配置有效的搜索频率与首次任务开始时间');return previewLoader.schedule(buildIntent());}catch(error){return previewLoader.rejectValidation(error.message);}};
    if(generatePreview)generatePreview.onclick=()=>{void refreshPreview({fresh:false});};
    form.disposeTaskPreview = () => {previewLoader.dispose();immediatePreviewLoader?.dispose();};

    const validateSelectedRecords = async (mode=taskMode) => {
      if(coreMode){buildIntent(mode);return true;}
      if([...activeLayoutRows('search'),...activeLayoutRows('survey')].some(row=>row.layout_load_error))buildIntent(mode);
      const invalid = [], invalidKeywords = new Set(), invalidQueries = new Set();
      for (const row of activeLayoutRows('search')) {
        if (!row.keywords?.length || !row.keyword_type) continue;
        const valid = await loadCandidates('keyword', {org_name: row.org_name || '', keyword_type: row.keyword_type});
        const byId = new Map(valid.map(item => [Number(item.keyword_id), item]));
        row.keywords.filter(item => !byId.has(Number(item.keyword_id))).forEach(item => { invalid.push({kind:'keyword',id:item.keyword_id,institutionId:row.institution_id||row.org_name,moduleCode:row.keyword_type,value:item.value,scopes:engineValues(row)}); invalidKeywords.add(`${row.id}:${item.keyword_id}`); });
      }
      for (const row of activeLayoutRows('survey')) {
        if (!row.queries?.length || !platformValues(row).length) continue;
        const valid = await loadSurveyScopeCandidates({loadCandidates,row});
        const idsByPlatform = new Map(); valid.forEach(item => { const ids=idsByPlatform.get(item.platform)||new Set();ids.add(Number(item.survey_query_id));idsByPlatform.set(item.platform,ids); });
        row.queries.filter(item => !idsByPlatform.get(item.platform || platformValues(row)[0])?.has(Number(item.survey_query_id))).forEach(item => { const platform=item.platform||platformValues(row)[0];invalid.push({kind:'survey',id:item.survey_query_id,institutionId:row.institution_id||row.org_name,moduleCode:platform,value:item.value,scopes:[platform]}); invalidQueries.add(`${row.id}:${item.survey_query_id}`); });
      }
      if (!invalid.length) return true;
      if(!isPageActive())return false;
      let scheduledTask=null;
      const sourceId=precreatedContentEdit?.schedule_id||scheduleEdit?.intent?.source_schedule_id;
      const sourceVersion=precreatedContentEdit?.row_version||scheduleEdit?.intent?.source_schedule_version;
      const expectedVersion=Number(sourceVersion);
      if(sourceId&&Number.isSafeInteger(expectedVersion)&&expectedVersion>0&&invalid.some(item=>item.kind==='keyword')){
        try{
          const response=await api(`/api/uic/scheduled-tasks/${encodeURIComponent(sourceId)}`),task=response.scheduled_task;
          if(task?.schedule_id===sourceId&&Number(task.row_version)===expectedVersion)scheduledTask=task;
        }catch(_){/* Label lookup is optional; current candidate validity remains authoritative. */}
      }
      if(!isPageActive())return false;
      const messages=formatInvalidTaskReferences(invalid,{scheduledTask,organizations:selectedOrganizations});
      if (!window.confirm(`以下已选内容当前不可用（已删除、停用或不在当前机构/模块范围）：\n${messages.join('\n')}\n\n点击“确定”仅从本次任务编辑中移除这些失效引用；点击“取消”保留当前内容继续编辑。`)) return false;
      searchRows.forEach(row => { row.keywords = (row.keywords || []).filter(item => !invalidKeywords.has(`${row.id}:${item.keyword_id}`)); });
      surveyRows.forEach(row => { row.queries = (row.queries || []).filter(item => !invalidQueries.has(`${row.id}:${item.survey_query_id}`)); });
      saveDraft(); await renderSearchRows(); await renderSurveyRows(); return true;
    };

    const organizationInput = form.querySelector('[name="org_names"]');
    const organizationPicker = pickerApi.mount(organizationInput, {
      multiple: true, idField: 'institution_id', labelField: 'identity_label', escape: escapeHtml,
      disabledItemLabel: item => item.enabled === false ? '已停用' : '',
      selectAllLabel:'全选',explicitBatchActions:true,summaryFormatter:state=>selectedOrganizations.length===1?taskInstitutionLabel(selectedOrganizations[0]):state.count?`已选 ${state.count} 家机构`:'请选择任务机构',
      renderBatchSize: 40, menuClass: 'institution-picker-menu',
      emptyMessage: taskModuleCopy(activeModuleCode).institutionEmptyMessage, onEmptyAction: goCreateConfiguration,
      load: async q => rankInstitutionCandidates(filterInstitutionCandidates(orgs, q), selectedNames(), readRecentInstitutions(localStorage)).map(item=>({...item,identity_label:taskInstitutionLabel(item)})),
      onChange: async items => {
        const membershipVersion=++institutionMembershipVersion;
        items = defaultSelectedOrganizations(items, orgs).map(item=>({...item,identity_label:taskInstitutionLabel(item)}));
        const removed = selectedNames().filter(name => !items.some(item => taskInstitutionId(item) === name));
        const added = items.map(taskInstitutionId).filter(name => !selectedNames().includes(name));
        if(removed.length||added.length){candidateReader.invalidateScope();candidateCache.clear();}
        selectedOrganizations = items;
        rememberLastInstitutionSelection(localStorage, selectedOrganizations);
        // Membership is independent of configuration. Unselected rows remain in the session cache.
        for(const id of added){if(layoutState.seenInstitutionIds.includes(id))continue;layoutState.seenInstitutionIds.push(id);for(const kind of canUseSurvey?['search','survey']:['search']){const row=kind==='search'?newSearchRow():newSurveyRow();row.org_name=id;row.institution_id=id;row.institution_scope='explicit';(kind==='search'?searchRows:surveyRows).push(row);}}
        if (added.length) rememberRecentInstitutions(localStorage, added, orgs.map(taskInstitutionId));
        saveDraft();
        // Replace both old member lists before awaiting either catalogue. A slow search
        // request must not leave the previous survey count or institution controls visible.
        for(const kind of canUseSurvey?['search','survey']:['search']){
          const body=kind==='search'?searchBody:surveyBody;if(!body)continue;
          body.setAttribute('aria-busy',String(items.length>0));
          body.innerHTML=items.length?`<p class="hint" role="status">已选 ${items.length} 家机构，正在加载${kind==='search'?'搜索':'测绘'}配置…</p>`:'<p class="hint">请先选择任务机构</p>';
          const warning=pageDocument.querySelector(`[data-${kind==='search'?'keyword':'survey'}-missing-summary]`);
          const action=pageDocument.querySelector(`[data-${kind==='search'?'keyword':'survey'}-missing-action]`);
          if(warning){warning.textContent='';warning.hidden=true;}if(action)action.hidden=true;
        }
        await Promise.all([renderSearchRows(),renderSurveyRows(),refreshMissingSummaries()]);
        if(isPageActive()&&membershipVersion===institutionMembershipVersion)schedulePreview();
      },
    });

    selectedOrganizations = defaultSelectedOrganizations(
      savedDraft.organizations?.length ? hydrateOrganizationCandidates(savedDraft.organizations,orgs) : [],
      orgs,
    ).map(item=>({...item,identity_label:taskInstitutionLabel(item)}));
    refreshMissingSummaries().catch(error => notifyScopedBackgroundError(error,{isActive:isPageActive,toast}));
    const selectionKey = (kind, orgName, id) => `${kind}:${orgName}:${id}`;
    const removeSelected = async (kind, keys) => {
      const remove = new Set(keys || []);
      if (kind === 'keyword') searchRows.forEach(row => {
        const removed = (row.keywords || []).filter(item => remove.has(selectionKey('keyword', row.org_name, Number(item.keyword_id ?? item.id))));
        row.keywords = (row.keywords || []).filter(item => !remove.has(selectionKey('keyword', row.org_name, Number(item.keyword_id ?? item.id))));
        row.excluded_keyword_ids = uniqueNumbers([...(row.excluded_keyword_ids || []), ...removed.map(item => Number(item.keyword_id ?? item.id))]);
        if(removed.length){invalidateRowAction(row);layoutApi.setChildren(syncLayout(),'search',row,row.keywords);}
      });
      else surveyRows.forEach(row => {
        const removed = (row.queries || []).filter(item => remove.has(selectionKey('survey', row.org_name, Number(item.survey_query_id ?? item.id))));
        row.queries = (row.queries || []).filter(item => !remove.has(selectionKey('survey', row.org_name, Number(item.survey_query_id ?? item.id))));
        row.excluded_survey_query_ids = uniqueNumbers([...(row.excluded_survey_query_ids || []), ...removed.map(item => Number(item.survey_query_id ?? item.id))]);
        if(removed.length){invalidateRowAction(row);layoutApi.setChildren(syncLayout(),'survey',row,row.queries);}
      });
      saveDraft();
      await (kind === 'keyword' ? renderSearchRows() : renderSurveyRows());
      schedulePreview();
    };
    const validateConfigurationSelection = detail => {
      const target = orgs.find(item => String(item.institution_id) === String(detail.targetInstitutionId));
      if (!target) throw new Error('目标机构不存在或当前不可见');
      if (target.enabled === false) throw new Error('该机构已停用，不能加入任务');
      if (detail.kind === 'keyword') {
        if (detail.item.module_code && String(detail.item.module_code) !== String(activeModuleCode)) throw new Error('只能加入当前服务模块的关键字');
        const source = detail.item.combinations || detail.item.keywords || [];
        const combinations = source.filter(item => item.enabled !== false && String(item.keyword_kind || detail.item.keyword_kind || 'monitor') === 'monitor');
        if (!combinations.length) throw new Error('没有可加入任务的启用监控词');
      } else {
        if (!canUseSurvey) throw new Error('当前服务模块不使用测绘语句');
        const item = detail.item;
        const id = Number(item.survey_query_id ?? item.id);
        if (!Number.isInteger(id) || !item.enabled) throw new Error('该测绘语句当前不可加入任务');
      }
      return target;
    };
    const applyConfigurationSelection = async detail => {
      const selections = detail.kind === 'survey' && Array.isArray(detail.items)
        ? detail.items.map(item => ({kind:'survey',item,targetInstitutionId:detail.targetInstitutionId})) : [detail];
      if (!selections.length) return;
      const targets = selections.map(validateConfigurationSelection);
      candidateReader.invalidateScope();candidateCache.clear();++searchRenderVersion;++surveyRenderVersion;
      searchRows = searchRows.filter(row => String(row?.org_name || '').trim());
      surveyRows = surveyRows.filter(row => String(row?.org_name || '').trim());
      for (let index=0; index<selections.length; index++) {
        const detail=selections[index], target=targets[index];
        if (!selectedInstitutionIds(selectedOrganizations).includes(String(target.institution_id))) {
          selectedOrganizations = [...selectedOrganizations, {...target, identity_label:taskInstitutionLabel(target)}];
          rememberLastInstitutionSelection(localStorage, selectedOrganizations);
          organizationPicker.setSelected(selectedOrganizations);
        }
        markOrganizationConfigurationAvailable(orgs, selectedOrganizations, target, detail.kind);
        if (detail.kind === 'keyword') {
          const source = detail.item.combinations || detail.item.keywords || [];
          const combinations = source.filter(item => item.enabled !== false && String(item.keyword_kind || detail.item.keyword_kind || 'monitor') === 'monitor');
          let row = searchRows.find(item => item.org_name === target.institution_id);
          if (!row) { row = newSearchRow(); row.institution_scope='explicit';row.institution_id=target.institution_id;row.org_name = target.institution_id; searchRows.push(row); }
          row.institution_scope='explicit';row.institution_id=target.institution_id;
          const existing = new Set((row.keywords || []).map(item => Number(item.keyword_id ?? item.id)));
          combinations.forEach(item => { const id=Number(item.keyword_id ?? item.id); if(Number.isInteger(id)&&!existing.has(id)){row.keywords.push({keyword_id:id,id,institution_id:target.institution_id,value:item.keyword,label:item.keyword,source_code:item.source_code,source_label:item.source_label});existing.add(id);} });
          row.excluded_keyword_ids = uniqueNumbers(row.excluded_keyword_ids || []).filter(id => !existing.has(id));
          row.picker_initialized = true;
          invalidateRowAction(row);
          const state=syncLayout();
          if(!row.engines?.length&&!state.rowRecovery[row.id]?.parents?.length)state.rowRecovery[row.id]={parents:[...activeTaskOptions.defaultValues]};
          layoutApi.setChildren(state,'search',row,row.keywords);
        } else {
          if (!canUseSurvey) throw new Error('当前服务模块不使用测绘语句');
          const item = detail.item;
          const id = Number(item.survey_query_id ?? item.id); if (!Number.isInteger(id) || !item.enabled) throw new Error('该测绘语句当前不可加入任务');
          let row = surveyRows.find(candidate => candidate.org_name === target.institution_id && platformValues(candidate).includes(item.platform));
          if (!row) { row = newSurveyRow(); row.institution_scope='explicit';row.institution_id=target.institution_id;row.org_name=target.institution_id; row.platform=item.platform; row.platforms=[item.platform]; row.queries=[]; surveyRows.push(row); }
          row.institution_scope='explicit';row.institution_id=target.institution_id;
          if (!(row.queries || []).some(candidate => Number(candidate.survey_query_id ?? candidate.id) === id)) row.queries.push({survey_query_id:id,id,institution_id:target.institution_id,platform:item.platform,picker_key:`${item.platform}:${id}`,value:item.query,label:item.query,source_code:item.source_code,source_label:item.source_label});
          row.excluded_survey_query_ids = uniqueNumbers(row.excluded_survey_query_ids || []).filter(value => value !== id);
          row.picker_initialized = true;
          invalidateRowAction(row);
        }
      }
      await renderSearchRows();
      await renderSurveyRows();
      saveDraft(); await refreshMissingSummaries(); schedulePreview();
    };
    const refreshSavedConfigurationCandidates = async ({kind,targetInstitutionId}) => {
      if(!isPageActive()||!['keyword','survey'].includes(kind)||kind==='survey'&&!canUseSurvey)return;
      const layoutKind=kind==='keyword'?'search':'survey',f=layoutApi.fields(layoutKind),mutationGeneration=globalThis.UICSharedConfiguration.generation();
      const rows=(layoutKind==='search'?searchRows:surveyRows).filter(row=>layoutApi.rowInstitution(row)===String(targetInstitutionId));
      if(!rows.length)return;
      candidateReader.invalidateScope();candidateCache.clear();++searchRenderVersion;++surveyRenderVersion;
      for(const row of rows){row.shared_configuration_stale=true;row.layout_load_error='共享配置已更新，正在重新读取…';}
      previewLoader.rejectValidation('共享配置已更新，请重新读取后生成预览。');saveDraft();drawLayoutKind(layoutKind,layoutKind==='search'?searchBody:surveyBody);
      const errors=[];
      await Promise.all(rows.map(async row=>{
        const version=invalidateRowAction(row),selected=[...(row[f.children] || [])];
        const current=()=>isPageActive()&&rowActionVersions.get(row.id)===version&&(layoutKind==='search'?searchRows:surveyRows).includes(row);
        try{
          row.picker_initialized=true;let catalog=[];
          await hydrateLayoutCandidateRow({kind:layoutKind,row,loadRow:async()=>{catalog=await rowCandidates(layoutKind,row);return catalog;},isCurrent:current});
          if(!current()){
            if(isPageActive()&&row.shared_configuration_stale&&mutationGeneration===globalThis.UICSharedConfiguration.generation()&&(layoutKind==='search'?searchRows:surveyRows).includes(row)&&layoutApi.rowInstitution(row)===String(targetInstitutionId)){
              // Preserve intervening selection edits without enrolling newly read candidates.
              const selectedIds=new Set((row[f.children]||[]).map(item=>Number(item[f.id])));
              row[f.exclusions]=uniqueNumbers([...(row[f.exclusions]||[]),...catalog.map(item=>Number(item[f.id]))]).filter(id=>!selectedIds.has(id));
              row.layout_load_error='读取期间条件已改变，请重新读取后生成预览。';errors.push(row.layout_load_error);
            }
            return;
          }
          row[f.children]=globalThis.UICSharedConfiguration.reconcileSelection(selected,catalog,f.id);
          const selectedIds=new Set(row[f.children].map(item=>Number(item[f.id])));
          row[f.exclusions]=uniqueNumbers([...(row[f.exclusions] || []),...catalog.map(item=>Number(item[f.id]))]).filter(id=>!selectedIds.has(id));
          delete row.shared_configuration_stale;delete row.layout_load_error;
        }catch(error){if(current()){row.layout_load_error=`共享配置已保存，但候选读取失败：${readableTaskMessage(error.message,{organizations:orgs,serviceModules})||'请重新读取'}`;errors.push(row.layout_load_error);}}
      }));
      if(!isPageActive())return;
      drawLayoutKind(layoutKind,layoutKind==='search'?searchBody:surveyBody);saveDraft();schedulePreview();
      if(errors.length)return {refresh_error:errors.join('；')};
    };
    globalThis.UICSharedConfiguration?.subscribe('task-editor-selection',async mutation=>{
      if(!isPageActive()||mutation.range||mutation.origin===form)return;
      const changed=mutation.changes||[];
      const institutions=new Set(changed.flatMap(change=>[change.before?.institution_id,change.after?.institution_id]).filter(Boolean).map(String));
      const kinds=new Set(changed.map(change=>change.kind.startsWith('survey')?'survey':'keyword'));
      if(coreMode&&institutions.size){
        for(const id of institutions)coreCatalogs.delete(id);
        previewLoader.rejectValidation('机构配置已更新，请重新生成预览。');
        await Promise.all([renderSearchRows(),renderSurveyRows()]);
        schedulePreview();
        return;
      }
      // Invalidate every affected row before the first asynchronous reconciliation.
      for(const kind of kinds)for(const row of (kind==='keyword'?searchRows:surveyRows))if(institutions.has(layoutApi.rowInstitution(row))){row.shared_configuration_stale=true;row.layout_load_error='共享配置已更新，正在重新读取…';}
      if(!institutions.size||!kinds.size)return;
      previewLoader.rejectValidation('共享配置已更新，请重新读取后生成预览。');saveDraft();drawLayoutKind('search',searchBody);if(canUseSurvey)drawLayoutKind('survey',surveyBody);
      const errors=[];
      for(const kind of kinds)for(const id of institutions){const result=await refreshSavedConfigurationCandidates({kind,targetInstitutionId:id});if(result?.refresh_error)errors.push(result.refresh_error);}
      if(errors.length)return {refresh_error:errors.join('；')};
    });
    const configurationLibrary = globalThis.UICConfigurationLibrary;
    if (!coreMode && configurationLibrary) configurationLibrary.createController({
      api,
      pageDocument,
      toast,
      getCurrentInstitutionIds: () => selectedInstitutionIds(selectedOrganizations),
      areAllCurrentInstitutionsSelected: () => {
        const available = filterInstitutionCandidates(orgs);
        return available.length > 0 && selectedInstitutionIds(selectedOrganizations).length === available.length;
      },
      getInstitutionLabel: id => institutionLabel(selectedOrganizations.find(item => String(item.institution_id) === String(id)) || id),
      getInstitutions: () => filterInstitutionCandidates(orgs),
      getServiceModules: () => serviceModules,
      validateSelection: detail => validateConfigurationSelection(detail),
      onSelect: detail => applyConfigurationSelection(detail),
      onDeselect: detail => {
        const target = orgs.find(item => String(item.institution_id) === String(detail.targetInstitutionId));
        if (!target) return;
        if (detail.kind === 'keyword') {
          const keys = (detail.item.combinations || detail.item.keywords || []).map(item => selectionKey('keyword', target.institution_id, Number(item.keyword_id ?? item.id)));
          return removeSelected('keyword', keys);
        }
        if (canUseSurvey) return removeSelected('survey', [selectionKey('survey', target.institution_id, Number(detail.item.survey_query_id ?? detail.item.id))]);
      },
    });
    const resolveDraftRow = row => {
      if(!row.org_name || row.org_name===ALL_ORGANIZATIONS)return row;
      const institution=resolveOrganizationCapability(row.institution_id || row.org_name,orgs,selectedOrganizations);
      if(!institution)throw new Error(`机构映射缺失或不唯一：${row.org_name}，请重新选择机构`);
      const migrated={...row,org_name:taskInstitutionId(institution),institution_id:taskInstitutionId(institution),institution_scope:'explicit'};
      return migrated;
    };
    const originalConditionCount = searchRows.length + surveyRows.length;
    searchRows=filterDisabledTaskConditionRows(searchRows, orgs).map(resolveDraftRow);
    surveyRows=filterDisabledTaskConditionRows(surveyRows, orgs).map(resolveDraftRow);
    if (searchRows.length + surveyRows.length < originalConditionCount) toast('已移除停用机构的任务条件，请重新检查配置。', true);
    const initialNormalizedRows = normalizeRowsForSelectedOrganizations({selectedNames:selectedNames(),searchRows,surveyRows:canUseSurvey?surveyRows:[]});
    searchRows = initialNormalizedRows.searchRows;
    surveyRows = canUseSurvey ? initialNormalizedRows.surveyRows : [];
    syncLayout();if(coreMode)materializeCoreRows();else layoutApi.materializeTemplates(layoutState,selectedOrganizations,resolveTaskConditionRows);acceptLayout();
    layoutState.seenInstitutionIds=[...new Set([...layoutState.seenInstitutionIds,...selectedNames(),...searchRows.map(layoutApi.rowInstitution),...surveyRows.map(layoutApi.rowInstitution)])];
    organizationPicker.setSelected(selectedOrganizations);
    if (scheduleCreateContext) organizationInput.disabled = true;
    if (scheduleEdit?.intent?.source_schedule_id) organizationInput.disabled = true;
    if (precreatedContentEdit?.schedule_id) organizationInput.disabled = true;
    const nameInput=form.elements.namedItem('task_name');
    if(nameInput){nameInput.value=savedDraft.task_name || '';const validateName=()=>{try{normalizeTaskName(nameInput.value);nameInput.setCustomValidity('');}catch(error){nameInput.setCustomValidity(error.message);}};nameInput.addEventListener('input',validateName);nameInput.addEventListener('invalid',()=>{const details=nameInput.closest('details');if(details)details.open=true;});validateName();}
    if (savedDraft.priority) form.priority.value = savedDraft.priority;
    if (savedDraft.max_results) form.max_results.value = savedDraft.max_results;
    const initialAdvancedSummary=pageDocument.querySelector('#taskAdvancedSummary');if(initialAdvancedSummary){const value=String(form.elements.namedItem('priority')?.value || DEFAULT_TASK_PRIORITY);initialAdvancedSummary.textContent=`优先级：${value==='1'?'正常 (1)':value} · 每机构结果数：${form.elements.namedItem('max_results')?.value || '不限'}`;}
    form.querySelectorAll('[name="priority"],[name="max_results"],[name="task_name"]').forEach(input => input.oninput = input.onchange = () => { saveDraft(); schedulePreview(); });
    if(!deps.editorOnly)deps.taskHistory=initializeTaskHistory({document:pageDocument,api,toast,taskRecordState,loadTaskRecords,renderTaskRecordRows,renderTaskBasicInfo,renderTaskRecordPager,isActive:isPageActive,owner:user?.user_id,moduleCode:activeModuleCode});

    // Timing belongs to this editor, so authoring roundtrips and native folds keep their state.
    let scheduleSettings=null,executionLimitFields=null;
    let advancedSettings=form.querySelector('#taskAdvancedSettings');
    advancedSettings?.querySelector('[data-task-execution-limit]')?.remove();
    const mountExecutionLimit=(value)=>{
      if(!advancedSettings){
        advancedSettings=pageDocument.createElement('details');
        advancedSettings.id='taskAdvancedSettings';
        advancedSettings.className='config-section task-advanced-settings';
        advancedSettings.innerHTML='<summary><strong>高级设置</strong></summary>';
        form.insertBefore(advancedSettings,form.querySelector('#taskPreviewPanel'));
      }
      executionLimitFields=pageDocument.createElement('fieldset');
      executionLimitFields.setAttribute('data-task-execution-limit','');
      executionLimitFields.innerHTML=scheduleFrequency.limitField(value,escapeHtml).replace('执行次数上限（选填）','执行次数')
        +'<p class="task-row-error" data-run-limit-error role="alert" hidden></p>';
      (advancedSettings.querySelector('.task-advanced-fields')||advancedSettings).appendChild(executionLimitFields);
      return executionLimitFields.querySelector('[name="max_runs"]');
    };
    const timingControl=name=>name==='max_runs'?form.elements.namedItem(name):scheduleSettings?.querySelector(`[name="${name}"]`);
    const readInlineSchedule = ({interactive=false}={}) => {
      if(sourceTiming){
        try{return {schedule:coreSourceSchedules()[0]?.schedule || {kind:'daily',first_start_at:localDateTime(new Date(Date.now()+300000)),max_runs:null}};}
        catch(error){
          if(interactive){
            if(coreExecutionLimit.error&&executionLimitFields){
              advancedSettings.open=true;
              timingControl('max_runs').focus();
            }
            toast(error.message,true);
          }
          return null;
        }
      }
      if(!scheduleSettings)return null;
      const kind=timingControl('schedule_kind'),firstStart=timingControl('first_start_at');
      const invalid=(message,control)=>{
        const invalidLimit=control?.name==='max_runs';
        const section=invalidLimit?advancedSettings:scheduleSettings;
        const error=invalidLimit?executionLimitFields.querySelector('[data-run-limit-error]'):scheduleSettings.querySelector('#taskScheduleError');
        if(interactive||!error.hidden){error.textContent=message;error.hidden=false;}
        if(interactive){section.open=true;control?.focus();}
        return null;
      };
      if(!kind.value)return invalid('请选择搜索频率',kind);
      if(![...kind.options].some(option=>option.value===kind.value))return invalid('请选择有效的搜索频率',kind);
      const constraints=[['interval_minutes','间隔分钟数须为 5～52560 的整数'],['interval_hours','间隔小时数须为 1～8760 的整数'],['interval_days','间隔天数须为 1～365 的整数'],['cron_expression','请填写 5 段 Cron 表达式'],['max_runs','执行次数须为 1～2147483647 的整数，留空表示持续执行']];
      for(const [name,message] of constraints){const input=timingControl(name);if(!input.disabled&&!input.validity.valid)return invalid(message,input);}
      if(kind.value==='cron'){try{scheduleFrequency.validateCron(timingControl('cron_expression').value);}catch(error){return invalid(error.message,timingControl('cron_expression'));}}
      if(!firstStart.value||!firstStart.validity.valid)return invalid('请填写有效的首次任务开始时间',firstStart);
      const value=inlineTimingDraft();
      try{
        const firstStartAt=scheduleEdit?.first_start_at&&firstStart.value===scheduleSettings.dataset.originalFirstStartInput?scheduleEdit.first_start_at:firstStart.value;
        const schedule=buildTaskCenterSchedule({kind:kind.value,max_runs:value.max_runs,interval_minutes:value.interval_minutes,interval_hours:value.interval_hours,interval_days:value.interval_days,cron_expression:value.cron_expression},firstStartAt,scheduleFrequency);
        scheduleSettings.querySelector('#taskScheduleError').hidden=true;
        executionLimitFields.querySelector('[data-run-limit-error]').hidden=true;
        return {schedule};
      }catch(error){return invalid(error.message,timingControl('max_runs'));}
    };
    if(sourceTiming)form.querySelector('#taskScheduleSettings')?.remove();
    if(sourceTiming&&taskMode==='scheduled'&&!precreatedContentEdit?.schedule_id){
      const selectedSchedules=()=>['search','survey'].flatMap(kind=>activeLayoutRows(kind).flatMap(row=>(row[layoutApi.fields(kind).parents]||[]).map(source=>ensureCoreSchedule(layoutApi.rowInstitution(row),kind,source,row))));
      const repeatValues=[...new Set(selectedSchedules().filter(item=>item.schedule.kind!=='once').map(item=>String(item.schedule.max_runs??'')))];
      const initialValue=coreExecutionLimit.edited?coreExecutionLimit.value:repeatValues.length===1?repeatValues[0]:'';
      const limit=mountExecutionLimit(initialValue),error=executionLimitFields.querySelector('[data-run-limit-error]');
      const hint=executionLimitFields.querySelector('[data-run-limit-hint]');hint.textContent=(repeatValues.length>1&&!coreExecutionLimit.edited?'当前各来源原有次数不同，输入后统一设置。':'')+'留空不限次数；仅一次固定执行 1 次。修改后应用于所选来源，切回循环时使用此次数。';
      limit.disabled=!canManageActiveModule;
      if(coreExecutionLimit.error){limit.setCustomValidity(coreExecutionLimit.error);error.textContent=coreExecutionLimit.error;error.hidden=false;}
      const changed=()=>{
        coreExecutionLimit={value:limit.value,edited:true};limit.setCustomValidity('');
        try{
          if(!limit.validity.valid)throw new Error('执行次数须为 1～2147483647 的整数，留空表示持续执行');
          const runs=scheduleFrequency.parseMaxRuns(limit.value);
          for(const item of selectedSchedules()){item.repeat_max_runs=runs;item.schedule.max_runs=item.schedule.kind==='once'?1:runs;}
          error.hidden=true;hint.textContent='留空不限次数；仅一次固定执行 1 次。修改后应用于所选来源，切回循环时使用此次数。';
        }catch(reason){coreExecutionLimit.error=reason.message;limit.setCustomValidity(reason.message);error.textContent=reason.message;error.hidden=false;}
        saveDraft();schedulePreview();
      };
      limit.addEventListener('input',changed);limit.addEventListener('change',changed);
    }
    if(!sourceTiming&&taskMode==='scheduled'&&!precreatedContentEdit?.schedule_id){
      scheduleSettings=pageDocument.querySelector('#taskScheduleSettings');
      if(!scheduleSettings){
        scheduleSettings=pageDocument.createElement('details');scheduleSettings.id='taskScheduleSettings';scheduleSettings.className='config-section task-schedule-settings';
        form.insertBefore(scheduleSettings,pageDocument.querySelector('#taskAdvancedSettings')||pageDocument.querySelector('#taskPreviewPanel'));
      }
      const timingDraft=savedDraft.scheduleDraft || scheduleEdit || {};
      const selectedKind=timingDraft.schedule_kind || '';
      scheduleSettings.open=!selectedKind;
      const firstStart=scheduleEdit?.first_start_at?scheduleStartInput(scheduleEdit.first_start_at):localDateTime(new Date(Date.now()+5*60*1000));
      scheduleSettings.innerHTML=`<summary><strong>执行频率</strong><span class="hint" id="taskScheduleSummary"></span></summary><fieldset class="task-schedule-fields grid-2"><div class="field"><label>搜索频率</label><select class="select" name="schedule_kind" required><option value="">请选择搜索频率</option>${scheduleFrequency.renderOptions(selectedKind,escapeHtml)}</select></div><div class="field"><label>首次任务开始时间</label><input class="input" type="datetime-local" step="any" name="first_start_at" value="${escapeHtml(scheduleStartInput(timingDraft.first_start_at || firstStart))}" required></div><div class="field" data-interval-field hidden><label>间隔分钟数（至少 5 分钟）</label><input class="input" type="number" name="interval_minutes" min="5" max="52560" step="1" value="${escapeHtml(scheduleEditValue(timingDraft,'interval',scheduleFrequency)??60)}"></div><div class="field" data-hours-field hidden><label>间隔小时数（1～8760）</label><input class="input" type="number" name="interval_hours" min="1" max="8760" step="1" placeholder="请输入正整数，例如 6" value="${escapeHtml(scheduleEditValue(timingDraft,'interval_hours',scheduleFrequency)??'')}"></div><div class="field" data-days-field hidden><label>间隔天数（1～365）</label><input class="input" type="number" name="interval_days" min="1" max="365" step="1" placeholder="请输入正整数，例如 3" value="${escapeHtml(scheduleEditValue(timingDraft,'interval_days',scheduleFrequency)??'')}"></div><div class="field" data-cron-field hidden><label>5 段 Cron 表达式</label><input class="input" name="cron_expression" value="${escapeHtml(timingDraft.cron_expression||'0 * * * *')}"></div></fieldset><p id="taskScheduleError" class="task-row-error" role="alert" hidden></p>`;
      if(scheduleEdit?.first_start_at){const input=pageDocument.createElement('input');input.type='datetime-local';input.value=scheduleStartInput(scheduleEdit.first_start_at);scheduleSettings.dataset.originalFirstStartInput=input.value;}
      const limit=mountExecutionLimit(timingDraft.max_runs),kind=timingControl('schedule_kind');
      limit.dataset.repeatMaxRuns=timingDraft.repeat_max_runs || '';
      const toggleLimit=scheduleFrequency.bindLimit(form,kind,selectedKind);
      const toggleFrequency=()=>{
        const fields=scheduleFrequency.visibleFields(kind.value);
        for(const [selector,name,key] of [['[data-interval-field]','interval_minutes','minutes'],['[data-hours-field]','interval_hours','hours'],['[data-days-field]','interval_days','days'],['[data-cron-field]','cron_expression','cron']]){
          scheduleSettings.querySelector(selector).hidden=!fields[key];const input=timingControl(name);input.required=fields[key];input.disabled=!fields[key]||!canManageActiveModule;
        }
        toggleLimit();if(!canManageActiveModule)limit.disabled=true;
      };
      const updateSummary=()=>{
        const draft=inlineTimingDraft();
        const minutes=kind.value==='interval_hours'?Number(draft.interval_hours)*60:kind.value==='interval_days'?Number(draft.interval_days)*1440:draft.interval_minutes;
        let runLimit='次数待检查';try{const runs=kind.value==='once'?1:scheduleFrequency.parseMaxRuns(draft.max_runs);runLimit=runs===null?'不限次数':`最多 ${runs} 次`;}catch(_){}
        scheduleSettings.querySelector('#taskScheduleSummary').textContent=kind.value?`${scheduleFrequency.label({schedule_kind:kind.value,interval_minutes:minutes})} · 首次：${timingControl('first_start_at').value.replace('T',' ')||'未填写'} · ${runLimit}`:'请选择搜索频率';
      };
      const timingChanged=()=>{toggleFrequency();updateSummary();saveDraft();schedulePreview();};
      scheduleSettings.addEventListener('input',timingChanged);scheduleSettings.addEventListener('change',timingChanged);
      limit.addEventListener('input',timingChanged);limit.addEventListener('change',timingChanged);
      for(const input of [...scheduleSettings.querySelectorAll('[name]'),limit]){
        input.addEventListener('invalid',event=>{event.preventDefault();if(canManageActiveModule)readInlineSchedule({interactive:true});});
      }
      toggleFrequency();updateSummary();
    }
    const chooseScheduleDetails = deps.chooseScheduleDetails || (() => readInlineSchedule({interactive:true}));
    const reviewScheduleMatches=(plans,{creating=false}={})=>new Promise(resolve=>{
      const matches=plans.filter(plan=>duplicatePlanText(plan));
      if(!matches.length)return resolve({});
      const dialog=pageDocument.createElement('dialog');dialog.className='uic-dialog task-duplicate-review';dialog.setAttribute('aria-label','定时任务查重');
      const targets=matches.map(plan=>(plan.peers||[]).filter(peer=>peer.schedule_id&&Number(peer.row_version)>0));
      const matchesMarkup=creating?matches.map((plan,index)=>{
        const peers=targets[index],receipt=receiptText(plan,true);
        const options=(peers.length===1?'':'<option value="">请选择原任务</option>')+
          peers.map(peer=>'<option value="'+escapeHtml(peer.schedule_id)+'">'+escapeHtml(peer.uic_id||peer.schedule_id)+'</option>').join('');
        return '<section><strong>'+escapeHtml(scheduledPlanLabel(plan))+'</strong><ul>'+
          plan.peers.map(peer=>'<li>'+escapeHtml(peer.summary)+'</li>').join('')+'</ul>'+
          (receipt?'<p class="hint">继续新建时'+escapeHtml(receipt)+'</p>':'')+
          '<label class="field">覆盖目标<select class="select" data-duplicate-target>'+options+'</select></label></section>';
      }).join(''):matches.map(plan=>'<p>'+escapeHtml(duplicatePlanText(plan))+'</p>').join('');
      dialog.innerHTML='<form method="dialog" class="dialog-card"><h3>定时任务查重</h3>'+
        matchesMarkup+(creating?'<p class="hint" data-overwrite-help aria-live="polite"></p>':'')+
        '<div class="button-row dialog-actions"><button type="submit" value="cancel" class="button secondary">返回修改</button>'+
        (creating?'<button type="submit" value="overwrite" class="button secondary" disabled>覆盖原任务</button>':'')+
        '<button type="submit" value="save" class="button">'+(creating?'继续新建':'确认保存')+'</button></div></form>';
      const selectors=[...dialog.querySelectorAll('[data-duplicate-target]')],overwrite=dialog.querySelector('[value="overwrite"]');
      const selected=()=>selectors.map((select,index)=>targets[index].find(peer=>peer.schedule_id===select.value));
      if(overwrite){
        const help=dialog.querySelector('[data-overwrite-help]');
        const update=()=>{
          const peers=selected(),incomplete=peers.some(peer=>!peer);
          const selectedIds=new Set(peers.map(peer=>peer?.schedule_id));
          const sameTarget=selectedIds.size!==peers.length;
          const archives=peers.flatMap(peer=>peer?.overwrite_archive||[]);
          const conflictingArchive=archives.some(peer=>selectedIds.has(peer.schedule_id));
          overwrite.disabled=incomplete||sameTarget||conflictingArchive;
          help.textContent=incomplete?'请为每个匹配分组选择覆盖目标。':
            sameTarget?'同一任务只能覆盖一次，请选择不同的目标。':
            conflictingArchive?'所选原任务将被另一组归档，请调整覆盖目标。':
            '覆盖将把当前配置保存到所选任务，保留任务编号和运行记录。'+
              (archives.length?' 完全相同的任务 '+[...new Set(archives.map(peer=>peer.uic_id||peer.schedule_id))].join('、')+
                ' 也将归档并停用，运行记录会保留。':'');
        };
        selectors.forEach(select=>select.onchange=update);update();
      }
      dialog.addEventListener('close',()=>{
        const result=dialog.returnValue==='save'?{}:dialog.returnValue==='overwrite'&&overwrite&&!overwrite.disabled
          ? {duplicateOverwrites:Object.fromEntries(selected().map((peer,index)=>[scheduledPlanKey(matches[index]),peer]))}:null;
        dialog.remove();resolve(result);
      },{once:true});
      pageDocument.body.appendChild(dialog);dialog.showModal();
    });
    const chooseConflictDecisions = deps.chooseConflictDecisions || (conflicts => new Promise(resolve => {
      if (!conflicts.length) return resolve([]);
      const dialog = pageDocument.createElement('dialog'); dialog.className = 'uic-dialog';
      dialog.innerHTML = `<form method="dialog" class="dialog-card"><div class="config-title"><div><h3>定时任务冲突</h3><div class="hint">每个分组可编辑原任务、继续新建或覆盖原任务；同一机构的全部分组须一起确认。可将同一选择应用到全部冲突。</div></div></div><div class="field"><label>应用到全部冲突</label><select class="select" name="all_action"><option value="">逐家选择</option><option value="edit">编辑原任务</option><option value="create">继续新建</option><option value="overwrite">覆盖原任务</option></select></div>${conflicts.map(item=>`<div class="field"><label>${escapeHtml(scheduledPlanLabel(item))}（${escapeHtml(item.uic_id||item.schedule_id)}）</label><select class="select" data-conflict-action="${escapeHtml(scheduledPlanKey(item))}"><option value="edit">编辑原任务</option><option value="create">继续新建</option><option value="overwrite">覆盖原任务</option></select></div>`).join('')}<div class="button-row dialog-actions"><button class="button secondary" type="button" data-cancel>取消</button><button class="button" type="submit">应用决定</button></div></form>`;
      pageDocument.body.appendChild(dialog); const card=dialog.querySelector('form');
      card.all_action.onchange=()=>{card.querySelectorAll('[data-conflict-action]').forEach(control=>{if(card.all_action.value)control.value=card.all_action.value;control.disabled=Boolean(card.all_action.value);});};
      card.onsubmit=event=>{event.preventDefault();dialog.close('save');}; dialog.querySelector('[data-cancel]').onclick=()=>dialog.close('cancel');
      dialog.addEventListener('close',()=>{const allAction=card.all_action.value;const decisions=dialog.returnValue==='save'?conflicts.map(item=>({institution_id:item.institution_id,...(item.plan_key?{plan_key:item.plan_key}:{}),action:allAction||[...card.querySelectorAll('[data-conflict-action]')].find(control=>control.dataset.conflictAction===scheduledPlanKey(item)).value,schedule_id:item.schedule_id,expected_version:item.row_version})):null;dialog.remove();resolve(decisions);}); dialog.showModal();
    }));
    const choosePreflightOutcome = deps.choosePreflightOutcome || (preflight => new Promise(resolve => {
      const state=preflightOutcomeState(preflight);
      if (!state.invalid_rows.length) return resolve({includeReady:true});
      const dialog=pageDocument.createElement('dialog');dialog.className='uic-dialog';
      const readyMarkup=state.ready_names.length?`<div class="field"><label>可继续处理</label><div class="task-outcome-list success">${state.ready_names.map(name=>`<div>${escapeHtml(name)}</div>`).join('')}</div></div>`:'';
      const invalidMarkup=state.invalid_rows.map(item=>`<div class="task-outcome-error"><strong>${escapeHtml(item.institution_name)}</strong><span>${escapeHtml(item.message)}</span><details><summary>技术信息</summary><code>${escapeHtml(item.institution_id)}</code></details></div>`).join('');
      dialog.innerHTML=`<form method="dialog" class="dialog-card"><div class="config-title"><div><h3>${state.can_continue?'部分机构未通过预检':'所有机构均未通过预检'}</h3><div class="hint">请根据下面的中文机构名和具体原因修正配置。</div></div></div>${readyMarkup}<div class="field"><label>未通过机构</label><div class="task-outcome-list error">${invalidMarkup}</div></div><div class="button-row dialog-actions"><button class="button secondary" type="button" data-cancel>返回修改</button>${state.can_continue?`<button class="button" type="submit">${state.continue_label}</button>`:''}</div></form>`;
      pageDocument.body.appendChild(dialog);const card=dialog.querySelector('form');
      dialog.querySelector('[data-cancel]').onclick=()=>dialog.close('cancel');
      card.onsubmit=event=>{event.preventDefault();dialog.close('continue');};
      dialog.addEventListener('close',()=>{const result=dialog.returnValue==='continue'?{includeReady:true}:null;dialog.remove();resolve(result);});
      dialog.showModal();
    }));
    pageDocument.querySelector('#saveScheduledTask').onclick = async () => {
      const button = pageDocument.querySelector('#saveScheduledTask'); if(button.disabled||submitting||!isPageActive())return;scheduledSubmitting=true;button.disabled = true;updateImmediateButton();
      const timingFields=[scheduleSettings?.querySelector('fieldset'),executionLimitFields].filter(Boolean);
      const timingWasDisabled=timingFields.map(fields=>fields.disabled);
      try {
        saveDraft();
        const details=precreatedContentEdit?.schedule_id?null:await chooseScheduleDetails();
        if(!precreatedContentEdit?.schedule_id&&(!details||!isPageActive()))return;
        timingFields.forEach(fields=>{fields.disabled=true;});
        const timingUnchanged=async()=>Boolean(precreatedContentEdit?.schedule_id)||JSON.stringify((await chooseScheduleDetails())?.schedule)===JSON.stringify(details?.schedule);
        if (!(await validateSelectedRecords())||!isPageActive()) return;
        if(!(await timingUnchanged()))return toast('频率配置已变化，请重新预览后保存',true);
        const intent = buildIntent();
        if (!intent.org_names.length) return toast('保存定时任务时至少选择一个机构', true);
        if (!intent.search_selections.length && !intent.survey_selections.length) return toast('请至少添加一组有可执行内容的任务配置', true);
        if (!canManageActiveModule) return toast('当前服务模块仅可查看，不能创建任务', true);
        const preview = await refreshPreview(); if(!isPageActive())return; if (!preview) return toast('任务预览未通过，请按预览原因修改', true);
        if(!isPageActive() || JSON.stringify(intent)!==JSON.stringify(buildIntent()) || !(await timingUnchanged()))return toast('配置已变化，请重新预览后保存',true);
        if (precreatedContentEdit?.schedule_id) {
          const result = await savePrecreatedContent({context:precreatedContentEdit,intent,api,storage:sessionStorage,isActive:isPageActive});
          if(!isPageActive())return;
          if (result.promoted) {
            precreatedContentEdit = null;
            toast(`预创任务已转为正式任务：${result.task.uic_id || result.task.schedule_id}`);
            if (deps.onPrecreatedPromoted) await deps.onPrecreatedPromoted(result.task);
            else await renderTasks();
            return;
          }
          precreatedContentEdit = result.context;
          saveDraft();
          toast('任务内容已保存，等待时间配置完成后自动转为正式任务');
          if(deps.onSubmitted)await deps.onSubmitted(result.task);
          return;
        }
        if(!isPageActive() || JSON.stringify(intent)!==JSON.stringify(buildIntent()) || !(await timingUnchanged()))return toast('配置已变化，请重新预览后保存',true);
        const sourceScheduleId = scheduleEdit?.intent?.source_schedule_id;
        const preserveNewerDraft=async task=>{
          const changed=JSON.stringify(intent)!==JSON.stringify(buildIntent())||!(await timingUnchanged());
          if(!isPageActive())return true;
          if(!changed)return false;
          scheduleEdit={...scheduleEdit,intent:{...scheduleEdit.intent,source_schedule_version:task.row_version}};
          sessionStorage.setItem(scheduleEditKey(activeModuleCode),JSON.stringify(scheduleEdit));
          saveDraft();toast('原任务已保存。当前配置有新变化，请核对草稿后再次保存。',true);
          return true;
        };
        if(sourceScheduleId){
          const checked=await api('/api/uic/scheduled-tasks/duplicate-check',{method:'POST',body:{intent,module_code:activeModuleCode,schedule:details.schedule}});
          if(!isPageActive()||!await reviewScheduleMatches(checked.duplicate_check.plans)||!isPageActive())return;
          if(JSON.stringify(intent)!==JSON.stringify(buildIntent())||!await timingUnchanged())return toast('配置已变化，请重新预览后保存',true);
        }
        if (sourceScheduleId && (coreMode||activeModuleCode==='phishing_website')) {
          const contentResponse=await saveScheduledSource({api,intent,moduleCode:activeModuleCode,schedule:details.schedule,plan:taskSubmissionPlan(preview,taskMode)});
          if(!isPageActive())return;
          const receiptSaved=rememberScheduledResult(sessionStorage,user?.user_id,activeModuleCode,contentResponse);
          if(await preserveNewerDraft(contentResponse.scheduled_task))return;
          clearTaskEditorState(activeModuleCode,taskMode,sessionStorage);scheduleEdit=null;
          toast(`定时任务修改已保存：${scheduledSaveSummary(contentResponse)}。新增计划默认启用，原计划保留启停状态。${receiptSaved?'':' 定时任务已保存，但浏览器未能缓存结果；请到任务列表核对，勿重复保存。'}`,!receiptSaved);
          if(deps.onSubmitted)await deps.onSubmitted(contentResponse);else await renderTasks();return;
        }
        if (sourceScheduleId) {
          const contentResponse = await api('/api/uic/scheduled-tasks', {method:'POST',body:{intent,module_code:activeModuleCode,schedule:details.schedule}});
          if(!isPageActive())return;
          const contentTask = contentResponse.scheduled_task;
          if (!contentTask || String(contentTask.schedule_id) !== String(sourceScheduleId)) throw new Error('定时任务内容更新结果与当前编辑任务不一致');
          if(await preserveNewerDraft(contentTask))return;
          clearTaskEditorState(activeModuleCode, taskMode, sessionStorage); scheduleEdit = null;
          toast('定时任务修改已保存'); if(deps.onSubmitted)await deps.onSubmitted(contentTask);else await renderTasks(); return;
        }
        const preflightBody = buildPreflightBody({organizations:selectedOrganizations,registry:orgs,moduleCode:activeModuleCode,searchRows,surveyRows,surveyEnabled:canUseSurvey,schedule:details.schedule,intent,conditions:currentConditions});
        if (preflightBody.institution_plans.length !== intent.org_names.length) return toast('所选机构缺少内部 ID，请刷新后重试', true);
        const preflightResponse = await api('/api/uic/scheduled-tasks/preflight', {method:'POST', body:preflightBody});
        if(!isPageActive())return;
        const preflight = preflightResponse.preflight || preflightResponse;
        const outcome=await choosePreflightOutcome(preflight);if(outcome===null||!isPageActive())return;
        const eligible=eligibleScheduledPlans(preflight);
        const matchPlans=[...eligible.ready,...eligible.conflicts].filter(item=>item.duplicate_check)
          .map(item=>({...item.duplicate_check,institution_name:item.institution_name}));
        const review=await reviewScheduleMatches(matchPlans,{creating:true});if(!review||!isPageActive())return;
        const conflictDecisions = await chooseConflictDecisions(eligible.conflicts.filter(item=>!item.duplicate_check?.peers?.length)); if (conflictDecisions === null||!isPageActive()) return;
        if(!isPageActive() || JSON.stringify(intent)!==JSON.stringify(buildIntent()) || !(await timingUnchanged()))return toast('配置已变化，请重新预览后保存',true);
        const decisions = buildPreflightDecisions({...preflight,duplicateOverwrites:review.duplicateOverwrites,
          conflictActions:Object.fromEntries((conflictDecisions || []).map(item=>[scheduledPlanKey(item),item.action]))});
        const appliedResponse = await api('/api/uic/scheduled-tasks/apply', {method:'POST',body:{preflight_id:preflight.preflight_id,decisions}});
        if(!isPageActive())return;
        const applied = (coreMode||activeModuleCode==='phishing_website')?validateScheduledApplyResult(appliedResponse.batch || appliedResponse,decisions):(appliedResponse.batch || appliedResponse);
        const receiptSaved=rememberScheduledResult(sessionStorage,user?.user_id,activeModuleCode,applied);
        const editResult = (applied.results || []).find(item=>item.action==='edit');
        if (editResult) {
          if (!editResult.edit_intent_url) throw new Error('定时任务编辑入口缺失');
          const data=await api(editResult.edit_intent_url);
          if(!isPageActive())return;
          const editIntent=activeModuleCode==='phishing_website'?scheduledGroupEditIntent(data.intent||data,editResult.group_kind,surveyRows.flatMap(row=>[...(row.in_scope_queries || []),...(row.queries || [])]),(data.intent || data).source_scheduled_group || {}):(data.intent||data);
          const context=buildScheduleEditContext({intent:editIntent,institutionId:editResult.institution_id,moduleCode:activeModuleCode,schedule:details.schedule},orgs);
          sessionStorage.setItem(scheduleEditKey(activeModuleCode),JSON.stringify(context));
          sessionStorage.removeItem(draftStorageKey); scheduleEdit = context;
          toast(`已打开${editResult.group_label || ''}原定时任务编辑；本次各组结果：${scheduledSaveSummary(applied)}${receiptSaved?'':' 定时任务已保存，但浏览器未能缓存结果；请到任务列表核对，勿重复保存。'}`,!receiptSaved); scheduledSubmitting=false;await renderTasks({reuseData:true}); return;
        }
        clearTaskEditorState(activeModuleCode, taskMode, sessionStorage); scheduleEdit = null;
        toast(`定时任务已保存：${scheduledSaveSummary(applied)}。新增计划默认启用，已有计划保留启停状态。${receiptSaved?'':' 定时任务已保存，但浏览器未能缓存结果；请到任务列表核对，勿重复保存。'}`,!receiptSaved);
        if(scheduleCreateContext&&!deps.freshCreation){sessionStorage.setItem('uic_open_institution',JSON.stringify({institution_id:scheduleCreateContext.institution_id,org_name:scheduleCreateContext.org_name,tab:'schedule'}));sessionStorage.removeItem('uic_schedule_create_context');if(deps.onSubmitted)await deps.onSubmitted(applied);renderShell('institutions');return;}
        if(deps.onSubmitted)await deps.onSubmitted(applied);else await renderTasks();
      } catch (error) {
        if(!isPageActive())return;
        if (error?.code === 'SCHEDULED_SAVE_RESULT_INVALID') {toast(error.message,true);if(deps.onError)deps.onError(error);return;}
        if (error?.code === 'SCHEDULED_TASK_CONFLICT') {
          toast('定时任务已被其他人修改，请取消编辑后重新打开最新任务。当前草稿已保留。', true);
          return;
        }
        if (error?.code === 'PRECREATED_EDIT_CONTEXT_MISMATCH') {
          toast('预创任务编辑上下文已被其他页面替换，当前草稿未提交也未清除。请返回机构中心重新打开任务。', true);
          return;
        }
        if(deps.onError)deps.onError(error);else throw error;
      } finally { timingFields.forEach((fields,index)=>{fields.disabled=timingWasDisabled[index];});scheduledSubmitting=false;button.disabled = false;updateImmediateButton(); }
    };
    const cancelTaskEdit = pageDocument.querySelector('#cancelTaskEdit');
    if (cancelTaskEdit) cancelTaskEdit.onclick = async () => {
      if(!isPageActive()||scheduledSubmitting||submitting)return;
      if(deps.onCancel)return deps.onCancel();
      if (precreatedContentEdit?.schedule_id) {
        const origin = cancelPrecreatedContentEdit(precreatedContentEdit, sessionStorage);
        precreatedContentEdit = null;
        sessionStorage.setItem('uic_open_institution', JSON.stringify(origin));
        renderShell('institutions');
        return;
      }
      clearTaskEditorState(activeModuleCode, taskMode, sessionStorage); scheduleEdit = null;
      await renderTasks({reuseData:true});
    };

    const applyReadOnly = () => {
      if (canManageActiveModule) return;
      const submitTask = pageDocument.querySelector('#submitTask'), saveScheduledTask = pageDocument.querySelector('#saveScheduledTask');
      applyReadOnlyControls({form, submitTask, saveScheduledTask});
      if(coreMode)form.querySelectorAll('[data-layout-modify],[data-open-institution],[data-edit-core],[data-institution-filter],[data-clear-institution-filter]').forEach(control=>{control.disabled=false;});
    };
    Promise.all([renderSearchRows(), renderSurveyRows()]).then(() => { applyReadOnly(); schedulePreview(); });
    const submitRealtimeTask = async (button,{fromSchedule=false}={}) => {
      if(submitting||scheduledSubmitting||button.disabled||!isPageActive())return;
      submitting=true;
      button.disabled = true;
      const scheduleButton=fromSchedule?pageDocument.querySelector('#saveScheduledTask'):null;
      const scheduleWasDisabled=scheduleButton?.disabled;
      if(scheduleButton)scheduleButton.disabled=true;
      try {
        if (!(await validateSelectedRecords('realtime'))||!isPageActive()) return;
        const intent = buildIntent('realtime');
        if (!canManageActiveModule) return toast('当前服务模块仅可查看，不能创建任务', true);
        if (!intent.search_selections.length && !intent.survey_selections.length) return toast('请至少添加一组有可执行内容的任务配置', true);
        const ignored = searchRows.some(row => (engineValues(row).length || row.keyword_type || row.keywords?.length) && (!engineValues(row).length || !row.keyword_type || !supportsSearch(row.org_name))) || surveyRows.some(row => (platformValues(row).length || row.queries?.length) && (!platformValues(row).length || !supportsSurvey(row.org_name)));
        if (ignored && !window.confirm('存在未填写完整或机构不支持的保留内容，本次提交会忽略这些内容。是否继续？')) return;
        const preview = await (fromSchedule?immediatePreviewLoader.generate(intent,{fresh:true}):refreshPreview());
        if(!isPageActive())return;
        if(!preview)return toast('任务预览未通过，请按预览原因修改',true);
        if(fromSchedule&&!preview.realtime_submission_plan?.task_count)return toast('当前配置没有可立即执行的任务',true);
        if(JSON.stringify(intent)!==JSON.stringify(buildIntent('realtime')))return toast('配置已变化，请重新预览后提交',true);
        const summary = preview.summary;
        if (!window.confirm(`${preview.realtime_submission_plan?.task_count?`本次将生成 ${preview.realtime_submission_plan.task_count} 个独立任务。`:''}预计涉及 ${summary.organization_count} 个机构、${summary.unique_keyword_count} 个唯一关键字（${summary.keyword_execution_count} 次执行输入）、${summary.unique_survey_query_count} 条唯一测绘语句（${summary.survey_query_execution_count} 次执行输入），拆分为 ${summary.primary_task_count} 个一级子任务和 ${summary.secondary_task_count} 个二级子任务。确认执行？`)) return;
        if (preview.is_global_expansion && !window.confirm('这是全库范围查询，请再次确认执行。')) return;
        const clientRequestId=await requestIdentity.prepare(intent);
        if(!isPageActive())return;
        if(!clientRequestId || JSON.stringify(intent)!==JSON.stringify(buildIntent('realtime')))return toast('配置已变化，请重新预览后提交',true);
        const result = await api('/api/uic/realtime/tasks', {method: 'POST', body: {...intent, preview_fingerprint: preview.preview_fingerprint,client_request_id:clientRequestId}});
        if(!isPageActive())return;
        const batch=validateTaskSubmissionReceipt(result,preview.realtime_submission_plan);
        const submission=result.submission;
        const task=submission ? (submission.state==='confirmed' ? result.task||submission.task : null) : result.task;
        if(!task&&!submission?.submission_id)throw new Error('未取得提交确认记录，请使用原配置重试核对');
        if(batch){rememberTaskSubmissionBatch(sessionStorage,user?.user_id,activeModuleCode,batch);const receiptBox=pageDocument.querySelector('#taskSubmissionList');if(receiptBox){receiptBox.innerHTML=renderTaskSubmissionBatch(batch);receiptBox.hidden=false;}}
        requestIdentity.acknowledge();
        if(JSON.stringify(intent)!==JSON.stringify(buildIntent('realtime')))return;
        clearTaskPreviewNavigation(sessionStorage,user?.user_id);
        sessionStorage.removeItem(draftStorageKey);
        if(batch)toast(batch.items.map(item=>`${item.label}：${taskSubmissionLabel(item.submission)}`).join('；'),batch.items.some(item=>item.submission.state==='rejected'));
        else if(task)toast(`任务已提交：${task.task_id}`);
        else toast(`${taskSubmissionLabel(submission)}${submission.message?'：'+submission.message:''}`,submission.state==='rejected');
        if(deps.onSubmitted)await deps.onSubmitted(task||submission,'realtime');else await renderTasks();
      } catch(error){if(!isPageActive())return;if(deps.onError)deps.onError(error);else throw error;
      } finally {
        submitting=false;
        if(scheduleButton)scheduleButton.disabled=scheduleWasDisabled;
        if(fromSchedule)updateImmediateButton();else button.disabled=false;
      }
    };
    if(immediateButton)immediateButton.onclick=()=>submitRealtimeTask(immediateButton,{fromSchedule:true});
    form.onsubmit=event=>{event.preventDefault();if(taskMode!=='scheduled')return submitRealtimeTask(pageDocument.querySelector('#submitTask'));};
    const intentSignature=()=>{try{return JSON.stringify({intent:buildIntent(),...(taskMode==='scheduled'&&!precreatedContentEdit?.schedule_id?{timing:inlineTimingDraft()}:{})});}catch(error){return JSON.stringify({searchRows,surveyRows,organizations:selectedOrganizations,error:error.message});}};
    const initialIntent=intentSignature();
    const disposeDispatchPauseNotice = bindTaskDispatchPauseNotice({
      target:window, notice:pageDocument.querySelector('[data-task-dispatch-pause]'),
      moduleCode:activeModuleCode, taskMode, immediateAvailable:Boolean(immediateButton), api, isActive:isPageActive,
    });
    const cancelTaskEditorState=()=>{
      clearTaskPreviewNavigation(sessionStorage,user?.user_id);
      if(precreatedContentEdit?.schedule_id){const origin=cancelPrecreatedContentEdit(precreatedContentEdit,sessionStorage);precreatedContentEdit=null;return origin;}
      clearTaskEditorState(activeModuleCode,draftMode,sessionStorage);
      if(scheduleCreateContext)sessionStorage.removeItem('uic_schedule_create_context');
      return null;
    };
    const disposeTaskEditor=()=>{
      if(editorDisposed)return;editorDisposed=true;disposeDispatchPauseNotice();candidateReader.dispose();form.disposeTaskPreview();++searchRenderVersion;++surveyRenderVersion;++missingSummaryGeneration;
      pageDocument.querySelectorAll('dialog').forEach(dialog=>{if(dialog.open)dialog.close('cancel');dialog.remove();});
      for(const picker of [...searchPickers.values(),...surveyPickers.values()])picker?.destroy?.();
      organizationPicker?.destroy?.();deps.taskHistory?.dispose?.();
    };
    return {disposeTaskEditor,cancelTaskEditorState,isBusy:()=>submitting||scheduledSubmitting,isDirty:()=>{syncVisibleRowValues();return intentSignature()!==initialIntent;}};
  };
})();
