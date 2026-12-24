(function (root, factory) {
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) {
    root.UICSurveyPlatforms = api.platforms;
    root.UICSurveyQueryWizard = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const MAX_QUERY_LENGTH = 2000;
  const AUTO_PLATFORMS = ['fofa', 'hunter', 'quake', 'community_search', 'urlscan', 'es'];
  const MANUAL_PLATFORMS = [...AUTO_PLATFORMS, 'ds'];
  const BATCH_PLATFORMS = ['quake', 'fofa', 'hunter', 'community_search', 'urlscan', 'es', 'ds'];
  const PLATFORM_LABELS = Object.freeze({
    fofa:'FOFA', hunter:'Hunter', quake:'Quake', urlscan:'URLScan', community_search:'Community Search', es:'ES', ds:'DS',
  });
  function platformLabel(value, fallback) {
    const key = String(value ?? '').trim().toLowerCase();
    if (['社区检索','community search','communitysearch'].includes(key)) return PLATFORM_LABELS.community_search;
    return Object.hasOwn(PLATFORM_LABELS,key) ? PLATFORM_LABELS[key] : (fallback || value || '');
  }
  function describeKeywordField(label, fields=[]) {
    const details = fields.map(field=>({...field, platformLabel:platformLabel(field.platform)}));
    const names = [...new Set(details.map(field=>field.field))];
    const providers = [...new Set(details.map(field=>field.platformLabel))];
    let suffix = '';
    if (providers.length===1) {
      const platform = providers[0];
      suffix = (label.includes(platform)?'':platform+' ')+names.join(' / ');
    } else if (names.length===1 || (names.length===2 && !names.some(name=>name.toLowerCase()===label.toLowerCase()))) {
      suffix = names.join(' / ');
    }
    return {label:suffix ? label+' · '+suffix : label, fields:details};
  }
  const platforms = Object.freeze({labels:PLATFORM_LABELS, label:platformLabel, describeKeywordField});
  const KEYWORD_GROUP_LABELS = {
    title:'Title', body:'Body', domain:'Domain', icon:'icon', fofa_icon:'FOFA icon',
  };
  const EXCLUSION_GROUPS = {
    official_domains:{key:'exclude_domains',label:'官方域名'},
    official_icp_names:{key:'official_icp_names',label:'备案主体（需人工核实）'},
  };
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const clone = value => JSON.parse(JSON.stringify(value));

  function initialState() {
    return {
      topMode:'manual', manualMode:'conditions', step:1,
      institutionId:'', institutionName:'', platform:'fofa',
      batchPlatform:'', batchText:'', batchPreview:null, batchError:'', batchSaving:false,
      generationOptions:null, generationSelection:null, generationPreview:null,
      generationError:'', keywordSearch:'', expandedCandidateDetails:[], selectionNotice:'', conflictDecisions:{}, conditions:[], dirty:false,
    };
  }

  function defaultGenerationSelection(options) {
    const items=Object.values(options.keywords||{}).flat();
    const stable=Boolean(options.candidate_generation_available || items.some(item=>item.candidate_id));
    const result={platforms:[...(options.platforms||[])],generation_mode:'separate',exclude_domains:(options.official_domains||[]).filter(item=>item.selected!==false).map(item=>item.value),official_icp_names:(options.official_icp_names||[]).filter(item=>item.selected===true).map(item=>item.value)};
    if(stable) Object.assign(result,{candidate_ids:items.filter(item=>item.can_select!==false&&item.selected!==false&&!item.excluded_by_user&&item.candidate_id).map(item=>item.candidate_id),source_fingerprint:options.source_fingerprint,decision_changes:[]});
    else result.keyword_ids=items.filter(item=>item.selected!==false&&item.survey_keyword_id!=null).map(item=>item.survey_keyword_id);
    if(options.copied_keywords?.length)result.copied_keywords=clone(options.copied_keywords);
    return result;
  }
  const STATUS_LABELS={new:'新增',unchanged:'已有可复用',existing:'已有可复用',content_changed:'内容变化',duplicate:'重复',unsupported:'不适用',used:'已使用',unused:'未使用',needs_review:'待核实',not_applicable:'不适用'};
  const SOURCE_LABELS={institution:'机构资料',profile:'机构档案',survey_keyword:'关键词库',ops_keyword:'OPS 钓鱼关注词',phishing_keyword:'钓鱼网站关键词',media:'原始图标',library_copy:'配置库复制'};
  const SOURCE_FIELDS={org_name:'主名称',name:'名称',aliases:'别名',official_domains:'官网域名',official_websites:'官网',phone:'公共电话',telephone:'公共电话',email:'公共邮箱',emails:'公共邮箱',keyword:'关键词',chinese_full_name:'中文全称',chinese_short_name:'中文简称',traditional_full_name:'繁体全称',traditional_short_name:'繁体简称',english_full_name:'英文全称',english_short_name:'英文简称',institution_phone:'公共电话',phones:'公共电话',official_emails:'公共邮箱'};
  function sourceLabels(item) {
    return (item.sources||[]).map(source=>{
      const parts=[SOURCE_LABELS[source.kind]||'机构来源'];
      if(source.kind==='library_copy')parts.push(...[source.institution_name,source.module_name||source.module_code].filter(Boolean));
      if(SOURCE_FIELDS[source.field])parts.push(SOURCE_FIELDS[source.field]);
      if(source.original_name||source.original_filename)parts.push(source.original_name||source.original_filename);
      if(source.keyword_kind)parts.push(source.keyword_kind==='exclude'?'排除词':'监控词');
      if(source.enabled===true||source.enabled===1)parts.push('已启用');
      if(source.enabled===false||source.enabled===0)parts.push('已停用');
      return parts.join(' · ');
    }).join('；')||'已有关键词';
  }
  function isManualQuery(item) {
    return typeof item.original_query==='string'&&item.query!==item.original_query;
  }
  function candidateWarnings(item, options) {
    if(isManualQuery(item))return '<p class="hint" role="status">语句已手动修改，官网过滤以最终语句为准</p>';
    const warnings=(item.warnings||[]).filter(value=>value!=='rule_requires_capability_verification')
      .filter(value=>!['本条语句未添加官网过滤条件，结果中仍可能出现官网。','本次未应用官网排除条件。','本平台官网排除的域名边界语义尚未核实，本次未应用官网排除条件。'].includes(value))
      .map(value=>/[\u3400-\u9fff]/.test(value)?value:'该条件存在适用性限制，请核实后保存');
    const skipped=(item.skipped_exclusions||[]).map(value=>typeof value==='string'?value:value.value||'')
      .filter(raw=>!(/^(unverified_domain_boundary|unsupported_domain_scope|unsupported_icp_name|unsupported_official_icp):/.test(raw)))
      .map(raw=>{
        const match=raw.match(/^invalid_official_domain:(.+)$/);
        if(match){
          const host=match[1],domain=(options?.official_domains||[]).find(candidate=>candidate.value===host);
          return `此条语句未添加对「${domain?.display_value||host}」的官网过滤条件：官网域名格式无效。`;
        }
        return /[\u3400-\u9fff]/.test(raw)?raw:'部分过滤条件未加入本条语句';
      });
    return warnings.length||skipped.length?`<div class="survey-source-warnings" role="status"><ul>${[...new Set([...warnings,...skipped])].map(value=>`<li>${escapeHtml(value)}</li>`).join('')}</ul></div>`:'';
  }
  function candidateQueryDetails(item, options) {
    const generated=!isManualQuery(item);
    return `<div class="survey-candidate-meta"><span>${(item.source_keywords||[]).length} 个${generated?'':'原始'}输入关键字</span>${generated?`<span>已添加过滤 ${(item.applied_exclusions||[]).length} 项</span><span>未添加过滤 ${(item.skipped_exclusions||[]).length} 项</span>${item.split_reason?`<span>${escapeHtml(/uic_query_length_limit/.test(item.split_reason)?'按语句长度拆分':/safe_limit/.test(item.split_reason)?'按平台条件数拆分':/[\u3400-\u9fff]/.test(item.split_reason)?item.split_reason:'按平台规则拆分')}</span>`:''}`:''}</div>${candidateWarnings(item,options)}`;
  }
  function usageLabel(item, platforms) {
    return platforms.map(platform=>{
      const use=item.usage?.[platform];
      const status=use?.status || (item.platforms&&!item.platforms.includes(platform)?'not_applicable':'needs_review');
      return `${PLATFORM_LABELS[platform]||platform}：${STATUS_LABELS[status]||'待核实'}${status==='used'?` ${Number(use.query_count||0)} 条（启用 ${Number(use.enabled_count||0)} · 停用 ${Number(use.disabled_count||0)}）`:''}`;
    }).join('；') || '请选择平台查看使用情况';
  }
  function userError(error) {
    if(error?.code==='INSTITUTION_DISABLED')return '机构已停用，无法自动生成';
    if(Number(error?.status)===409 || /STALE|FINGERPRINT|SOURCE_CHANGED/.test(error?.code||error?.message||''))return '来源资料或已有语句发生变化，当前草稿已保留。请返回选择内容并刷新来源，再检查预览后保存。';
    const message=String(error?.message||'');
    return /[\u3400-\u9fff]/.test(message)?message:'操作未完成，请稍后重试。当前草稿已保留。';
  }

  function autoPlatforms() { return [...AUTO_PLATFORMS]; }

  function invalidateBatchPreview(state) {
    state.batchPreview = null;
    state.batchError = '';
    state.step = 1;
  }

  function reduceState(current, action) {
    const state = clone(current || initialState());
    const type = String(action?.type || '');
    if (type === 'SET_TOP_MODE') { state.topMode = action.value; state.step = 1; state.dirty = true; }
    if (type === 'SET_STEP') state.step = Number(action.value) || 1;
    if (type === 'SET_MANUAL_MODE') { state.manualMode = String(action.value || 'conditions'); invalidateBatchPreview(state); state.dirty = true; }
    if (type === 'SET_INSTITUTION') { state.institutionId = String(action.value || ''); state.institutionName = String(action.name || ''); state.generationOptions = null; state.generationSelection = null; state.generationPreview = null; state.conflictDecisions = {}; state.keywordSearch=''; state.expandedCandidateDetails=[]; state.generationError=''; state.selectionNotice=''; invalidateBatchPreview(state); state.dirty = true; }
    if (type === 'SET_PLATFORM') { state.platform = String(action.value || 'fofa'); invalidateBatchPreview(state); state.dirty = true; }
    if (type === 'SET_BATCH_PLATFORM') {
      state.batchPlatform = MANUAL_PLATFORMS.includes(action.value) ? action.value : '';
      invalidateBatchPreview(state);
      state.dirty = true;
    }
    if (type === 'SET_BATCH_TEXT') { state.batchText = String(action.value ?? ''); invalidateBatchPreview(state); state.dirty = true; }
    if (type === 'SET_BATCH_PREVIEW') { state.batchPreview = clone(action.value ?? null); state.batchError = ''; }
    if (type === 'SET_BATCH_ERROR') state.batchError = String(action.value || '');
    if (type === 'SET_BATCH_SAVING') state.batchSaving = Boolean(action.value);
    if (type === 'SET_GENERATION_OPTIONS') { state.generationOptions = clone(action.value); state.generationError = ''; }
    if (type === 'SET_GENERATION_SELECTION') { state.generationSelection = clone(action.value); state.generationPreview = null; state.step = 1; state.dirty = true; }
    if (type === 'SET_AUTO_PREVIEW') { state.generationPreview = clone(action.value); state.generationError = ''; }
    if (type === 'SET_AUTO_ERROR') state.generationError = String(action.value || '');
    if (type === 'TOGGLE_AUTO_CANDIDATE' && state.generationPreview) {
      state.generationPreview.candidates = state.generationPreview.candidates.map(item => item.candidate_id === action.candidateId ? {...item, selected:Boolean(action.selected)} : item);
      state.dirty = true;
    }
    if (type === 'EDIT_AUTO_QUERY' && state.generationPreview) {
      state.generationPreview.candidates = state.generationPreview.candidates.map(item => item.candidate_id === action.candidateId ? {...item, query:String(action.query ?? '')} : item);
      state.dirty = true;
    }
    if (type === 'RESTORE_AUTO_QUERY' && state.generationPreview) {
      state.generationPreview.candidates = state.generationPreview.candidates.map(item => item.candidate_id === action.candidateId ? {...item, query:item.original_query} : item);
      state.dirty = true;
    }
    if (type === 'SET_CONFLICT_DECISION') { state.conflictDecisions[action.candidateId] = action.decision; state.dirty = true; }
    if (type === 'SET_CONDITIONS') { state.conditions = clone(action.value || []); state.dirty = true; }
    if (type === 'MARK_CLEAN') state.dirty = false;
    return state;
  }

  const BATCH_HEADER_ALIASES = {'奇安信':'hunter','社区检索':'community_search','community search':'community_search',communitysearch:'community_search'};
  const BATCH_EXAMPLES = {
    fofa:'title="示例公司"', hunter:'web.title="示例公司"', quake:'title:"示例公司"',
    community_search:'title="示例公司"', urlscan:'page.title:"示例公司"', es:'示例关键词', ds:'domain=example',
  };
  const batchExamples = platforms => platforms.map(platform =>
    platformLabel(platform)+'\n'+BATCH_EXAMPLES[platform]).join('\n\n');
  const BATCH_EXAMPLE = batchExamples(BATCH_PLATFORMS)+'\n\n{"query":{"match":{"title":"示例公司"}}}';

  function parseBatchInput(text, selectedPlatform = '') {
    const queries = [], errors = [];
    let platform = selectedPlatform;
    String(text ?? '').split(/\r\n|\n|\r/).forEach((line,index) => {
      const query = line.trim(), line_number = index + 1;
      if (!query) return;
      if (!selectedPlatform) {
        const key = query.replace(/[:：]\s*$/,'').trim().toLowerCase();
        const header = MANUAL_PLATFORMS.includes(key) ? key : Object.hasOwn(BATCH_HEADER_ALIASES,key) && BATCH_HEADER_ALIASES[key];
        if (header) { platform = header; return; }
      }
      if (platform !== 'es' && platform !== 'ds') {
        const heading = /^(?:机构(?:名称)?|目标机构|单位(?:名称)?|公司名称|组织(?:名称)?|关键[字词]|institution(?:\s+name)?|keywords?)(?:\s*[:：]|\s*$)/i.test(query);
        const expression = /["'`=<>\[\]{}]/.test(query) || /^(?:(?:NOT\b|[-(])\s*)*[\w.]+\s*:\s*[^：:\s]/i.test(query);
        if (heading || !expression) {
          const hint = selectedPlatform ? '已选择平台，请每行填写一条完整语句。' : '请检查平台标题或语句。';
          errors.push({line_number,message:`第 ${line_number} 行无法识别：${query}。${hint}`});
          platform = selectedPlatform;
          return;
        }
      }
      if (!platform) {
        errors.push({line_number,message:`第 ${line_number} 行缺少有效的平台标题，请选择平台或在语句前填写平台标题。`});
        return;
      }
      queries.push({platform,line_number,query});
    });
    return {queries,errors};
  }
  function parseBatchQueryLines(text, platform) { return parseBatchInput(text,platform).queries; }
  function createBatchDraft(allowedPlatforms) {
    const allowed = [...new Set(allowedPlatforms)].filter(platform => MANUAL_PLATFORMS.includes(platform));
    const blocks = new Map(allowed.map(platform => [platform, []]));
    const generated = new Map(allowed.map(platform => [platform, new Map()]));
    let dsLines = new Map();
    function capture(value, platform, isDsExpression) {
      const parsed = parseBatchInput(value, platform);
      if (parsed.errors.length) throw new Error(parsed.errors[0].message);
      if ((platform && !blocks.has(platform)) || parsed.queries.some(row => !blocks.has(row.platform))) {
        throw new Error('输入中含有当前任务未选择的平台。');
      }
      if (!platform) {
        for (const line of value.split(/\r?\n/)) {
          const key = line.trim().replace(/[:：]$/, '').trim().toLowerCase();
          const header = MANUAL_PLATFORMS.includes(key) ? key : BATCH_HEADER_ALIASES[key];
          if (header && !blocks.has(header)) throw new Error('输入中含有当前任务未选择的平台。');
        }
      }
      // Keep mixed DS statements separate from legacy official domains.
      const expressions = [];
      if (!platform && isDsExpression) {
        parsed.queries = parsed.queries.filter(row => {
          if (row.platform !== 'ds' || !isDsExpression(row.query)) return true;
          expressions.push(row);
          return false;
        });
      }
      if (!platform || platform === 'ds') {
        dsLines = new Map(parsed.queries.filter(row=>row.platform==='ds').reverse().map(row=>[row.query,row.line_number]));
      }
      for (const source of platform ? [platform] : allowed) {
        const lines = [...new Set(parsed.queries.filter(row => row.platform === source).map(row => row.query))];
        blocks.set(source, lines);
        for (const query of generated.get(source).keys()) {
          if (!lines.includes(query)) generated.get(source).delete(query);
        }
      }
      return expressions;
    }
    function reconcile(sources, candidates) {
      let added = 0;
      for (const platform of sources.filter(source => blocks.has(source))) {
        const origins = generated.get(platform);
        const desired = new Map(candidates.filter(row => row.platform === platform).map(row => [row.query, row]));
        const lines = blocks.get(platform).filter(query => !origins.has(query) || desired.has(query));
        for (const query of origins.keys()) if (!desired.has(query)) origins.delete(query);
        for (const [query, candidate] of desired) {
          if (!lines.includes(query)) {
            lines.push(query);
            origins.set(query, candidate);
            added++;
          } else if (origins.has(query)) {
            origins.set(query, candidate);
          }
        }
        blocks.set(platform, lines);
      }
      return added;
    }
    function append(platform, query) {
      const lines = blocks.get(platform);
      if (lines && !lines.includes(query)) lines.push(query);
    }
    function text(platform, dsExpressions = []) {
      if (platform) return (blocks.get(platform) || []).join('\n\n');
      return [...blocks].map(([p,lines]) => [p,p === 'ds' ? [...lines,...dsExpressions] : lines])
        .filter(([,lines]) => lines.length)
        .map(([source,lines]) => platformLabel(source)+'\n'+lines.join('\n\n')).join('\n\n');
    }
    function rows() {
      return [...blocks].flatMap(([platform,lines]) => lines.map(query => {
        const origin = generated.get(platform).get(query)?.generation_origin;
        return {platform, query, ...(platform==='ds' ? {line_number:dsLines.get(query)} : {}), ...(origin ? {generation_origin:origin} : {}), validate_syntax:true};
      }));
    }
    return {capture, reconcile, append, text, rows};
  }
  function buildBatchPreviewPayload(state) {
    const parsed = parseBatchInput(state.batchText,state.batchPlatform);
    if (parsed.errors.length) throw new Error(parsed.errors.map(error=>error.message).join('\n'));
    return {queries:parsed.queries};
  }
  function buildBatchCommitPayload(state, submitMode) {
    return {...buildBatchPreviewPayload(state), preview_fingerprint:state.batchPreview?.preview_fingerprint || '', submit_mode:submitMode};
  }
  function buildAutoPreviewPayload(state) { return {selection:clone(state.generationSelection || {})}; }
  function buildAutoCommitPayload(state, submitMode) {
    return {
      selection:clone(state.generationSelection || {}),
      preview_fingerprint:state.generationPreview?.preview_fingerprint || '',
      candidates:(state.generationPreview?.candidates || []).map(item => ({candidate_id:item.candidate_id, query:item.query, selected:item.selected !== false})),
      conflict_decisions:clone(state.conflictDecisions || {}), submit_mode:submitMode,
    };
  }
  async function joinTaskItems({items, onCreated, onCreatedBatch, institutionId}) {
    if (items?.length && typeof onCreatedBatch === 'function') {
      await onCreatedBatch({kind:'survey',items,targetInstitutionId:institutionId});
      return;
    }
    for (const item of items || []) await onCreated({kind:'survey', item, targetInstitutionId:institutionId});
  }

  function openSurveyQueryWizard({api, pageDocument, toast, institutions, selectedInstitutionIds, conditionHelpers, onCreated, onCreatedBatch, onCreatedOnly, onSaved=()=>{}, onViewKeywords, onCopyKeywords, onAddKeyword, onEditKeyword, standalone=false, autoJoin=false, isCurrent=()=>true}) {
    let state = initialState();
    const customSelected = new Set();
    let batchRequestId = 0;
    let optionsRequestId = 0;
    let autoRequestId = 0;
    let rememberRequestId = 0;
    let saveRequestId = 0;
    let closed = false;
    const preferred = (selectedInstitutionIds || []).length === 1 ? String(selectedInstitutionIds[0]) : '';
    const institutionRows = (institutions || []).filter(item => item && item.institution_id && (!standalone||String(item.institution_id)===preferred));
    const findInstitution = id => institutionRows.find(item => String(item.institution_id) === String(id));
    if (preferred) {
      const item = findInstitution(preferred);
      state.institutionId = preferred;
      state.institutionName = item?.org_name || item?.name || '';
    }
    state.conditions = [conditionHelpers.defaultSurveyCondition('fofa')];

    const dialog = pageDocument.createElement('dialog');
    dialog.className = 'dialog survey-query-wizard';
    dialog.innerHTML = '<section class="dialog-card survey-wizard-card"><div data-survey-wizard-root></div></section>';
    pageDocument.body.appendChild(dialog);
    const root = dialog.querySelector('[data-survey-wizard-root]');
    const active=()=>!closed&&isCurrent();
    const rawApi=api;api=(...args)=>{if(!active())throw new Error('登录或页面已变化，请重新打开创建窗口');return rawApi(...args);};
    const notifySaved=async detail=>{try{const receipt=await onSaved(detail);return receipt?.refresh_errors||(receipt?.refresh_error?[receipt.refresh_error]:[]);}catch(error){return [userError(error)];}};
    const savedToast=(message,errors=[])=>toast(errors.length?message+'；部分页面未能刷新，请在错误提示处重新读取。':message,Boolean(errors.length));
    const institutionOptions = () => `<option value="">请选择机构</option>${institutionRows.map(item => `<option data-institution-name="${escapeHtml(item.org_name || item.name || '')}" value="${escapeHtml(item.institution_id)}" ${String(item.institution_id)===state.institutionId?'selected':''}>${escapeHtml(item.org_name||item.name||item.institution_id)}</option>`).join('')}`;
    const isBatch = () => state.topMode === 'manual' && state.manualMode === 'batch';
    const progress = () => {
      const labels = isBatch() ? ['填写语句','预览校验'] : ['选择内容','预览语句','确认保存'];
      return `<div class="survey-wizard-progress ${isBatch()?'survey-batch-progress':''}" aria-label="创建进度">${labels.map((label,index)=>`<div class="survey-wizard-progress-item ${state.step===index+1?'is-current':state.step>index+1?'is-done':''}"><span>${index+1}</span><b>${label}</b></div>`).join('')}</div>`;
    };
    const header = () => `<div class="survey-wizard-header"><div><h3>创建测绘语句</h3><p class="hint">选择创建方式，检查完整语句后保存。</p></div><div class="button-row"><button class="button secondary small" type="button" data-view-survey-keywords="current">查看当前机构关键字</button><button class="icon-button" type="button" data-wizard-cancel aria-label="取消">×</button></div></div><div class="survey-wizard-tabs"><button type="button" data-top-mode="manual" class="${state.topMode==='manual'?'is-active':''}">手动创建</button><button type="button" data-top-mode="auto" class="${state.topMode==='auto'?'is-active':''}">自动生成</button></div>${progress()}`;
    const saveButtons=(disabled='')=>{
      const busy=state.batchSaving?'正在处理…':'';
      const saveOnly=standalone||!autoJoin?'<button class="button secondary" type="button" data-wizard-save="create-only" '+disabled+'>'+(busy||(standalone?'保存配置':'创建但不加入任务'))+'</button>':'';
      return saveOnly+(standalone?'':'<button class="button" type="button" data-wizard-save="join-task" '+disabled+'>'+(busy||'创建并加入任务')+'</button>');
    };
    const footer = ({next=true, save=false}={}) => `<div class="survey-wizard-actions"><button class="button secondary" type="button" data-wizard-cancel>取消</button><button class="button secondary" type="button" data-wizard-back ${state.step===1?'disabled':''}>返回上一步</button>${next?'<button class="button" type="button" data-wizard-next>下一步</button>':''}${save?saveButtons():''}</div>`;

    function renderConditionRows() {
      const raw = state.platform === 'es';
      const fields = conditionHelpers.fieldOptions(state.platform);
      const operators = conditionHelpers.operatorOptions(state.platform);
      const connectors = conditionHelpers.connectorOptions(state.platform);
      const prefixes = conditionHelpers.prefixOptions(state.platform);
      const suffixes = conditionHelpers.suffixOptions(state.platform);
      return `<div class="survey-condition-grid-labels" aria-hidden="true"><span>前括号</span><span>字段</span><span>运算符</span><span>值</span><span>后括号</span><span>连接符</span><span>删除</span></div><datalist id="wizardSurveyFields">${fields.map(value=>`<option value="${escapeHtml(value)}"></option>`).join('')}</datalist><datalist id="wizardSurveyOperators">${operators.map(value=>`<option value="${escapeHtml(value)}"></option>`).join('')}</datalist><datalist id="wizardSurveyConnectors">${connectors.map(value=>`<option value="${escapeHtml(value)}"></option>`).join('')}</datalist><datalist id="wizardSurveyPrefixes">${prefixes.map(value=>`<option value="${escapeHtml(value)}"></option>`).join('')}</datalist><datalist id="wizardSurveySuffixes">${suffixes.map(value=>`<option value="${escapeHtml(value)}"></option>`).join('')}</datalist><div data-condition-rows>${state.conditions.map((row,index)=>`<div class="survey-condition-grid" data-condition-row="${index}"><input class="input" data-condition-key="prefix" list="wizardSurveyPrefixes" value="${escapeHtml(raw?'':row.prefix||'')}" ${raw?'disabled':''}><input class="input" data-condition-key="field" list="wizardSurveyFields" value="${escapeHtml(raw?'':row.field||'')}" ${raw?'disabled':''}><input class="input" data-condition-key="operator" list="wizardSurveyOperators" value="${escapeHtml(raw?'':row.operator||'')}" ${raw?'disabled':''}><input class="input" data-condition-key="value" value="${escapeHtml(row.value||'')}" required><input class="input" data-condition-key="suffix" list="wizardSurveySuffixes" value="${escapeHtml(raw?'':row.suffix||'')}" ${raw?'disabled':''}><input class="input" data-condition-key="connector" list="wizardSurveyConnectors" value="${escapeHtml(index===state.conditions.length-1?'':row.connector||connectors[0]||'')}" ${index===state.conditions.length-1?'disabled':''}><button class="button danger" type="button" data-condition-delete="${index}" ${state.conditions.length===1?'disabled':''}>删除</button></div>`).join('')}</div><button class="button secondary" type="button" data-condition-add>＋ 增加条件</button><label class="field"><span>完整语句预览</span><textarea class="textarea" rows="4" data-condition-preview readonly>${escapeHtml(conditionPreview())}</textarea></label>`;
    }
    function conditionPreview() { try { return conditionHelpers.composeSurveyExpression(state.platform, state.conditions); } catch (_) { return ''; } }
    function manualStepOne() {
      const modeCard = `<div class="survey-mode-cards"><button type="button" class="survey-mode-card ${state.manualMode==='conditions'?'is-active':''}" data-manual-mode="conditions"><b>条件拼装</b><span>按字段、运算符和连接符构造语句</span></button><button type="button" class="survey-mode-card ${isBatch()?'is-active':''}" data-manual-mode="batch"><b>批量完整语句</b><span>直接粘贴完整语句，每行保存为一条记录</span></button></div>`;
      const batch = isBatch();
      const selected = batch ? state.batchPlatform : state.platform;
      const options = MANUAL_PLATFORMS.map(value=>`<option value="${value}" ${selected===value?'selected':''}>${PLATFORM_LABELS[value]}</option>`).join('');
      const selectors = `<div class="grid-2"><label class="field"><span>目标机构</span><select class="select" data-institution>${institutionOptions()}</select></label><label class="field"><span>测绘平台</span><select class="select" ${batch?'data-batch-platform':'data-platform'}>${batch?'<option value="">按平台标题识别（多平台）</option>':''}${options}</select></label></div>`;
      if (batch) {
        const parsed = parseBatchInput(state.batchText,state.batchPlatform);
        const label = selected ? '完整测绘语句' : '平台标题和完整测绘语句';
        const scope = selected ? `每行一条，均归入 ${PLATFORM_LABELS[selected]}。` : '按平台分段粘贴，每个平台标题独占一行。';
        const placeholder = selected === 'ds' ? '每行一个官方域名' : selected === 'es' ? '关键词' : selected ? '每行粘贴一条完整语句' : batchExamples(BATCH_PLATFORMS);
        return `${modeCard}${selectors}<p class="hint survey-batch-scope" id="survey-batch-scope">${scope}</p><p class="hint" id="survey-batch-rules">${(!selected || selected==='es')?'ES 支持直接输入关键词。':''}空行不计数，最多 500 条，每条最多 ${MAX_QUERY_LENGTH} 个字符。</p><label class="field survey-batch-field"><span>${label}</span><textarea class="textarea survey-batch-input" rows="12" data-batch-text aria-label="${label}" aria-describedby="survey-batch-rules survey-batch-scope" placeholder="${escapeHtml(placeholder)}">
${escapeHtml(state.batchText)}</textarea></label><div class="survey-batch-input-meta" aria-live="polite"><span data-batch-count>${parsed.queries.length} / 500 条已识别语句</span><div class="survey-batch-platform-counts">${BATCH_PLATFORMS.map(platform=>`<span data-batch-platform-count="${platform}">${PLATFORM_LABELS[platform]} ${parsed.queries.filter(item=>item.platform===platform).length} 条</span>`).join('')}</div></div><details class="survey-batch-help"><summary>多平台粘贴示例</summary><p class="hint">选择“按平台标题识别”后，在每组语句前单独填写平台名称。标题忽略大小写，末尾可加冒号。ES 也支持单行 JSON。</p><pre>${escapeHtml(BATCH_EXAMPLE)}</pre></details>${batchErrorHtml()}<div class="survey-wizard-actions survey-batch-actions"><button class="button secondary" type="button" data-wizard-cancel>取消</button><button class="button" type="button" data-batch-preview>统一预览校验</button></div>`;
      }
      return `${modeCard}${selectors}${renderConditionRows()}${footer({next:false,save:true})}`;
    }

    function batchErrorHtml() { return `<div class="survey-error" data-batch-error role="alert" ${state.batchError?'':'hidden'}>${escapeHtml(state.batchError)}</div>`; }
    function batchKeywordExtractionHtml(item) {
      const analysis=item.keyword_extraction;
      if(!analysis)return '';
      if(analysis.status==='unsupported')return '<div class="hint">该平台保留原始语句，不提取关键字</div>';
      const labels={title:'Title',body:'Body'};
      const terms=(analysis.terms || []).filter(term=>term.keyword_type==='title'||term.keyword_type==='body').map(term=>`${labels[term.keyword_type]}：${term.keyword}`);
      const excluded=(analysis.excluded_terms || []).map(term=>`${labels[term.keyword_type] || term.keyword_type}：${term.keyword}`);
      const issues=(analysis.issues || []).map(issue=>`第${issue.position}字符：${issue.message}`);
      return `<div class="hint">提取${analysis.complete?'完成':'不完整'}：${terms.map(escapeHtml).join('；') || '无明确的Title/Body关键字'}${excluded.length?`<br>排除词（不存入关键字）：${excluded.map(escapeHtml).join('；')}`:''}${issues.map(message=>`<br>${escapeHtml(message)}`).join('')}</div>`;
    }
    function batchStepTwo() {
      const preview = state.batchPreview;
      const labels = {new:'新增',existing:'已有并复用',existing_imported:'机构库已有导入语句，跳过',duplicate_in_batch:'批内重复并跳过',warning:'提醒',error:'错误'};
      const messages = {blank_query:'语句为空',unbalanced_parentheses:'括号不匹配',unclosed_quote:'引号未闭合',keyword_extraction_incomplete:'关键字提取不完整，请检查解析提醒；原语句未修改'};
      const summary = preview?.summary || {};
      const disabled = state.batchSaving || !preview?.preview_fingerprint || summary.error_count > 0 ? 'disabled' : '';
      return `<div class="survey-step-heading"><h4>预览校验</h4><p>${escapeHtml(state.institutionName)} · ${escapeHtml([...new Set((preview?.items || []).map(item=>PLATFORM_LABELS[item.platform] || item.platform || PLATFORM_LABELS[state.batchPlatform || state.platform]))].join("、"))}。按平台和原始行号检查语句后统一保存；提醒项仍可保存。</p></div><div class="survey-batch-summary">${[['valid_count','有效语句'],['new_count','新增'],['existing_count','机构库已有'],['duplicate_count','批内重复并跳过'],['warning_count','提醒'],['error_count','错误']].map(([key,label])=>`<span>${label} <b>${Number(summary[key] || 0)}</b></span>`).join('')}</div><div class="survey-batch-table-scroll"><table class="survey-batch-preview-table"><thead><tr><th scope="col">平台</th><th scope="col">原始行号</th><th scope="col">完整语句</th><th scope="col">状态</th><th scope="col">说明</th></tr></thead><tbody>${(preview?.items || []).map(item=>`<tr><td>${escapeHtml(PLATFORM_LABELS[item.platform] || item.platform || PLATFORM_LABELS[state.batchPlatform || state.platform])}</td><td>${escapeHtml(item.line_number)}</td><td><pre>${escapeHtml(item.query)}</pre></td><td><span class="survey-batch-status status-${escapeHtml(item.status)}">${labels[item.status] || '错误'}</span></td><td>${[...(item.warnings || []),...(item.errors || [])].map(message=>escapeHtml(messages[message] || message)).join('；') || '—'}${batchKeywordExtractionHtml(item)}</td></tr>`).join('')}</tbody></table></div>${batchErrorHtml()}<div class="survey-wizard-actions survey-batch-actions"><button class="button secondary" type="button" data-wizard-cancel ${state.batchSaving?'disabled':''}>取消</button><button class="button secondary" type="button" data-wizard-back ${state.batchSaving?'disabled':''}>返回上一步</button><div class="survey-batch-save-actions">${saveButtons(disabled)}</div>${state.batchSaving?'<span role="status">正在保存…</span>':''}</div>`;
    }

    function checked(value, list) { return (list || []).map(String).includes(String(value)) ? 'checked' : ''; }
    function sourceSelectable(item, selection) {
      return item.can_select!==false&&(!Array.isArray(item.platforms)||selection.platforms.some(platform=>item.platforms.includes(platform)));
    }
    function exclusionSelectable(type, item, selection) {
      if(!selection.platforms.length||!sourceSelectable(item,selection))return false;
      const capabilities=state.generationOptions?.icp_exclusion_capabilities;
      return type!=='official_icp_names'||!capabilities||selection.platforms.some(platform=>
        capabilities[platform]?.available&&(!Array.isArray(item.platforms)||item.platforms.includes(platform)));
    }
    function customSelectable(item) {
      return (item.sources||[]).some(source=>source.active!==false&&Boolean(source.enabled));
    }
    function autoStepOne() {
      if (!state.institutionId) return `<label class="field"><span>目标机构</span><select class="select" data-institution>${institutionOptions()}</select></label><div class="picker-message">请先选择一个机构。</div>${footer()}`;
      if (state.generationError) return `<div class="survey-error"><b>选项加载失败</b><p>${escapeHtml(state.generationError)}</p><button class="button secondary" type="button" data-auto-options-retry>重试</button></div>${footer()}`;
      if (!state.generationOptions || !state.generationSelection) return `<div class="picker-message">正在加载当前机构的测绘关键字…</div>${footer()}`;
      const selection = state.generationSelection;
      const options=state.generationOptions;
      const stable=Array.isArray(selection.candidate_ids);
      const platformCards=(options.platforms||[]).map(platform=>`<label class="survey-check-card"><input type="checkbox" data-auto-platform="${platform}" ${checked(platform,selection.platforms)}><span>${escapeHtml(PLATFORM_LABELS[platform]||platform)}</span></label>`).join('');
      function row(item, negative=false, type='domain') {
        const id=stable?item.candidate_id:item.survey_keyword_id;
        const list=negative?selection.exclude_domains:stable?selection.candidate_ids:selection.keyword_ids;
        const value=negative?item.value:id;
        const custom=type.startsWith('custom_');
        const readonly=custom?!customSelectable(item):item.can_select===false;
        const platformUnavailable=!custom&&Array.isArray(item.platforms)&&!selection.platforms.some(platform=>item.platforms.includes(platform));
        const unavailable=readonly||platformUnavailable;
        const fresh=item.is_new || selection.platforms.some(platform=>item.usage?.[platform]?.status==='unused');
        const displayValue=item.display_value||item.value;
        const iconSources=['icon','fofa_icon'].includes(type)?(item.sources||[]).filter(source=>source.hash_algorithm&&source.platform):[];
        const algorithmLabel=source=>({md5:'MD5','raw-md5':'MD5',sha256:'SHA256','raw-sha256':'SHA256',mmh3:'MurmurHash3',murmurhash3:'MurmurHash3',murmurhash3_32:'MurmurHash3','base64-76-final-lf-murmur3-x86-32-signed':'MurmurHash3'}[String(source.hash_algorithm).toLowerCase()]||source.hash_algorithm);
        const iconTags=[...new Set(iconSources.map(source=>`${PLATFORM_LABELS[source.platform]||source.platform} · ${algorithmLabel(source)}`))];
        const rowValue=iconSources.length&&String(displayValue).length>24?`${String(displayValue).slice(0,8)}…${String(displayValue).slice(-8)}`:displayValue;
        const iconDetails=iconSources.length?`<p class="hint">指纹值：${escapeHtml(item.value)}</p>${iconSources.map(source=>`<p class="hint">平台与算法：${escapeHtml(PLATFORM_LABELS[source.platform]||source.platform)} · ${escapeHtml(algorithmLabel(source))}${['MD5','SHA256'].includes(algorithmLabel(source))?' · 原始文件字节':String(source.hash_algorithm).startsWith('base64-')?' · Base64 编码后计算':''}</p>${source.query_field?`<p class="hint">平台字段：${escapeHtml(source.query_field)}</p>`:''}${source.algorithm_version?`<p class="hint">算法版本：${escapeHtml(source.algorithm_version)}</p>`:''}${source.content_sha256?`<p class="hint">原始文件 SHA256：${escapeHtml(source.content_sha256)}</p>`:''}${source.match_scope==='http_response'?'<p class="hint">匹配范围：查找加载过相同图标文件的页面</p>':''}`).join('')}`:'';
        const originalValues=[...new Set((item.sources||[]).map(source=>source.original_value).filter(Boolean))];
        const hidden=state.keywordSearch&&!`${displayValue} ${item.value} ${iconTags.join(' ')} ${sourceLabels(item)} ${originalValues.join(' ')}`.toLowerCase().includes(state.keywordSearch.toLowerCase());
        const exclusion=negative||item.role==='exclude';
        const detailKey=`${exclusion?'exclude':'positive'}:${item.candidate_id||`${type}:${id??item.value}`}`;
        const panelId=`survey-source-detail-${encodeURIComponent(detailKey)}`;
        const typeLabel=options.keyword_type_labels?.[type]||KEYWORD_GROUP_LABELS[type]||type;
        const expanded=state.expandedCandidateDetails.includes(detailKey);
        const editable=(item.sources||[]).flatMap(source=>{
          if(source.active===false)return [];
          const kind=source.kind==='survey_keyword'?'survey_core':
            ['ops_keyword','phishing_keyword'].includes(source.kind)?'keyword':
            source.kind==='library_copy'?source.source_kind:'';
          const sourceId=source.survey_keyword_id||source.keyword_id||source.source_id;
          const original=source.value||item.value;
          return kind&&sourceId&&sourceId!=='unknown'?[{kind,id:String(sourceId),value:original}]:[];
        }).filter((source,index,all)=>all.findIndex(row=>row.kind===source.kind&&row.id===source.id)===index);
        const editButton=(source,label)=>'<button type="button" class="button secondary small" data-auto-edit-keyword="'+
          escapeHtml(JSON.stringify(source))+'">'+label+'</button>';
        const primaryEdit=editable.find(source=>source.kind==='survey_core')||editable[0];
        const fromProfile=!primaryEdit&&(item.sources||[]).some(source=>
          source.active!==false&&['institution','profile'].includes(source.kind));
        const editButtons=onEditKeyword?editable.filter(source=>source!==primaryEdit).map(source=>
          editButton(source,source.kind==='survey_core'?'编辑测绘关键词':'编辑来源关键词')).join(''):'';
        return `<div class="survey-source-candidate ${fresh?'is-fresh':''}" data-source-row ${hidden?'hidden':''}><label class="survey-source-choice">${custom?`<input type="checkbox" data-auto-custom-keyword="${escapeHtml(id)}" ${customSelected.has(String(id))?'checked':''} ${readonly?'disabled':''}>`:`<input type="checkbox" ${negative?`data-auto-domain="${escapeHtml(item.value)}" data-domain-candidate="${escapeHtml(item.candidate_id||'')}"`:`data-auto-keyword="${escapeHtml(id)}"`} ${negative&&unavailable?'':checked(value,list)} ${unavailable?'disabled':''}>`}<span class="survey-source-content"><b>${escapeHtml(rowValue)}</b><span class="survey-source-tags">${iconTags.map(tag=>`<span>${escapeHtml(tag)}</span>`).join('')}${item.is_new&&!readonly?'<span class="survey-candidate-new">新增候选</span>':''}${fromProfile?'<span>来自机构档案</span>':''}${item.excluded_by_user?'<span>已记住人工排除</span>':''}${negative?'<span>官网排除</span>':exclusion?'<span>排除关键词</span>':''}${readonly?`<span>${(item.sources||[]).some(source=>source.enabled===false||source.enabled===0)?'已停用':'仅查看'}</span>`:''}${platformUnavailable?`<span>${negative&&(list||[]).includes(item.value)?'已保留选择，当前平台不适用':'所选平台不适用'}</span>`:''}</span></span></label><span class="survey-keyword-group-actions">${onEditKeyword&&primaryEdit?editButton(primaryEdit,'编辑'):''}<button class="button secondary small survey-source-details-button" type="button" data-source-details="${escapeHtml(detailKey)}" aria-expanded="${expanded}" aria-controls="${panelId}" aria-label="查看${escapeHtml(typeLabel)}关键词 ${escapeHtml(displayValue)} 的详细信息">${expanded?'收起详情':'详细信息'}</button></span><div class="survey-source-detail-panel" id="${panelId}" data-source-detail-panel="${escapeHtml(detailKey)}" ${expanded?'':'hidden'}><p class="hint">类型：${escapeHtml(typeLabel)} · ${exclusion?(type==='domain'?'官网排除':'排除关键词'):'正向搜索'}</p>${negative?'<p class="hint">生成方式：只使用清单中的域名，不自动补充子域名；实际匹配范围由平台决定</p>':''}<p class="hint">来源：${escapeHtml(sourceLabels(item))}</p>${iconDetails}${editButtons}${!iconSources.length&&displayValue!==item.value?`<p class="hint">语句使用值：${escapeHtml(item.value)}</p>`:''}${originalValues.map(value=>`<p class="hint">原始资料：${escapeHtml(value)}</p>`).join('')}${readonly&&item.read_only_reason?`<p class="hint">${escapeHtml(item.read_only_reason)}</p>`:''}<ul class="hint">${selection.platforms.map(platform=>`<li>${escapeHtml(usageLabel(item,[platform]))}</li>`).join('')||'<li>请选择平台查看使用情况</li>'}</ul></div></div>`;
      }
      const selectedKeywordIds=new Set((stable?selection.candidate_ids:selection.keyword_ids).map(String));
      const groupLabels={...KEYWORD_GROUP_LABELS};
      for(const type of Object.keys(options.keywords||{}))if((options.keywords[type]||[]).length||type.startsWith('custom_'))groupLabels[type]=options.keyword_type_labels?.[type]||KEYWORD_GROUP_LABELS[type]||type;
      const keywordGroups=Object.entries(groupLabels).map(([type,label])=>{
        const items=[...(options.keywords[type]||[])].sort((a,b)=>Number(Boolean(b.is_new||selection.platforms.some(p=>b.usage?.[p]?.status==='unused')))-Number(Boolean(a.is_new||selection.platforms.some(p=>a.usage?.[p]?.status==='unused'))));
        const itemId=item=>stable?item.candidate_id:item.survey_keyword_id;
        const custom=type.startsWith('custom_');
        const ids=custom?customSelected:selectedKeywordIds;
        const canSelect=items.some(item=>itemId(item)!=null&&
          (custom?customSelectable(item):sourceSelectable(item,selection))&&!ids.has(String(itemId(item))));
        const canClear=items.some(item=>ids.has(String(itemId(item))));
        return `<section class="survey-keyword-group" ${type.startsWith('custom_')?`data-custom-keyword-type="${escapeHtml(type)}"`:''}><div class="survey-keyword-group-title"><div class="survey-keyword-group-heading"><h4>${escapeHtml(label)}${type==='domain'?' 正向搜索词':''}${custom?' · 自定义':''}</h4><span>${items.length}</span></div><div class="survey-keyword-group-actions">${onAddKeyword?`<button type="button" class="button secondary small" data-auto-add-keyword="${escapeHtml(type)}" aria-label="新增 ${escapeHtml(label)} 关键词">新增关键词</button>`:''}<button type="button" class="button secondary small" data-auto-copy="${type}" aria-label="引用其他关键词到 ${escapeHtml(label)}" ${stable&&onCopyKeywords&&(KEYWORD_GROUP_LABELS[type]||custom)?'':'disabled'}>引用其他关键词</button><button type="button" class="button secondary small" data-auto-group-select="${type}" aria-label="全选 ${escapeHtml(label)} 候选" title="选择该类型全部适用候选，包含搜索隐藏项" ${canSelect?'':'disabled'}>全选</button><button type="button" class="button secondary small" data-auto-group-clear="${type}" aria-label="取消 ${escapeHtml(label)} 全部勾选" title="取消该类型全部候选，包含搜索隐藏项" ${canClear?'':'disabled'}>全部取消</button></div></div>${type.startsWith('custom_')?'<p class="hint survey-custom-type-notice">自定义类型尚未适配各平台语法，暂不可自动生成，可手动编辑测绘语句。</p>':''}${items.map(item=>row(item,false,type)).join('')||'<p class="muted">暂无有效候选</p>'}</section>`;
      }).join('');
      const icpCapabilities=options.icp_exclusion_capabilities;
      const icpPlatforms=selection.platforms.filter(platform=>icpCapabilities?.[platform]?.available);
      const icpSupport=icpCapabilities?`<p class="hint">${icpPlatforms.length?`备案过滤适用：${icpPlatforms.map(platform=>PLATFORM_LABELS[platform]||platform).join('、')}`:'当前所选平台未添加备案过滤'}${selection.platforms.includes('quake')&&!icpCapabilities.quake?.available?'。Quake 不支持备案主体过滤，自动生成语句不会追加此条件。':''}</p>`:'';
      function exclusionGroup(type, content) {
        const {key,label}=EXCLUSION_GROUPS[type],items=options[type]||[],selected=new Set(selection[key]||[]);
        const canSelect=items.some(item=>item.value&&exclusionSelectable(type,item,selection)&&!selected.has(item.value));
        const canClear=items.some(item=>selected.has(item.value));
        return `<section class="survey-keyword-group survey-exclusion-group" data-auto-exclusion-group="${type}"><div class="survey-keyword-group-title"><div class="survey-keyword-group-heading"><h4>${label}</h4><span>${items.length}</span></div><div class="survey-keyword-group-actions">${onAddKeyword?`<button type="button" class="button secondary small" data-auto-add-keyword="${type==='official_domains'?'official_domain':'official_icp_name'}">新增</button>`:''}<button type="button" class="button secondary small" data-auto-copy="${type}" aria-label="引用其他关键词到 ${label}" ${stable&&onCopyKeywords?'':'disabled'}>引用其他关键词</button><button type="button" class="button secondary small" data-auto-exclusion-select="${type}" aria-label="全选${label}" title="选择全部适用项，包含搜索隐藏项" ${canSelect?'':'disabled'}>全选</button><button type="button" class="button secondary small" data-auto-exclusion-clear="${type}" aria-label="取消${label}全部勾选" title="取消全部选择，包含搜索隐藏项和当前不适用项" ${canClear?'':'disabled'}>全部取消</button></div></div>${content}</section>`;
      }
      const domainGroup=exclusionGroup('official_domains',(options.official_domains||[]).map(item=>row(item,true)).join('')||'<p class="muted">暂无</p>');
      const icpRows=(options.official_icp_names||[]).map(item=>{
        const selected=selection.official_icp_names.includes(item.value);
        const disabled=!selected&&!exclusionSelectable('official_icp_names',item,selection);
        const edit=item.survey_keyword_id&&onEditKeyword
          ? '<button type="button" class="button secondary small" data-auto-edit-keyword="'+escapeHtml(JSON.stringify({
              kind:'survey_core',id:String(item.survey_keyword_id),value:item.value}))+'">编辑</button>' : '';
        return `<div class="survey-source-candidate"><label class="survey-check-row"><input type="checkbox" data-auto-icp="${escapeHtml(item.value)}" ${checked(item.value,selection.official_icp_names)} ${disabled?'disabled':''}><span><span>${escapeHtml(item.value)}</span><small class="hint">${escapeHtml(item.warning||'未核实备案主体，请确认后勾选')}</small>${item.is_copy?`<small class="hint">来源：${escapeHtml(sourceLabels(item))}</small>`:''}</span></label>${edit}</div>`;
      }).join('')||'<p class="muted">暂无已核实项</p>';
      const icpGroup=exclusionGroup('official_icp_names',icpSupport+icpRows);
      const exclusions=`<section class="survey-exclusions"><h4>官网过滤</h4><p class="hint">自动引用机构档案中的官网域名，也可引用配置库内容作为排除条件；勾选后用于筛除机构自己的站点或指定内容。Domain 正向搜索词用于查找相关站点，两者用途不同。仅按清单中的域名生成排除条件，不自动补充子域名；实际匹配范围由各平台规则决定。复制内容随最终采用的语句保存，不修改机构档案；备案主体请人工核实。新增官方域名后刷新来源，仅影响后续生成。</p><div class="survey-exclusion-grid">${domainGroup}${icpGroup}</div></section>`;
      const selectedDomains=(options.official_domains||[]).filter(item=>(selection.exclude_domains||[]).includes(item.value));
      const applicablePlatforms=selection.platforms.filter(platform=>selectedDomains.some(item=>item.can_select!==false&&(!Array.isArray(item.platforms)||item.platforms.includes(platform))));
      const domainSummary=selectedDomains.length?(applicablePlatforms.length?`官网过滤适用：${applicablePlatforms.map(platform=>PLATFORM_LABELS[platform]||platform).join('、')}`:'当前所选平台未添加官网过滤'):'未选择官网过滤';
      const selectedInputIds=new Set(stable?selection.candidate_ids:selection.keyword_ids);
      const applicableInputCount=Object.values(options.keywords||{}).flat().filter(item=>selectedInputIds.has(stable?item.candidate_id:item.survey_keyword_id)&&item.can_select!==false&&(!Array.isArray(item.platforms)||selection.platforms.some(platform=>item.platforms.includes(platform)))).length;
      const warnings=(options.warnings||[]).map(value=>`<li>${escapeHtml(value)}</li>`).join('');
      return `<label class="field"><span>目标机构</span><select class="select" data-institution>${institutionOptions()}</select></label><section><h4>生成平台</h4><div class="survey-platform-grid">${platformCards}</div><p class="hint">使用情况仅表示已保存完整语句，不代表已加入任务或执行采集；停用语句单独计数。</p>${selection.platforms.includes('es')?'<p class="hint">ES 仅使用 Title，每个完整标题单独生成一条语句。</p>':''}</section><section class="survey-generation-mode"><h4>组合方式</h4><label><input type="radio" name="generation-mode" value="separate" ${selection.generation_mode==='separate'?'checked':''}>按类型分开</label><label><input type="radio" name="generation-mode" value="combined" ${selection.generation_mode==='combined'?'checked':''}>合并生成</label></section>${warnings?`<div class="survey-source-warnings" role="status"><b>候选提示</b><ul>${warnings}</ul></div>`:''}<div class="survey-source-toolbar"><label class="field"><span>搜索关键词及来源</span><input class="input" data-keyword-search value="${escapeHtml(state.keywordSearch)}" placeholder="搜索当前机构候选"></label>${onAddKeyword?'<button class="button secondary" type="button" data-auto-add-type>新增关键词类型</button>':''}${stable?'<button class="button secondary" type="button" data-auto-remember>记住当前选择</button>':''}<button class="button secondary" type="button" data-auto-refresh>刷新来源</button></div><p class="hint">自动识别的关键词已保存到当前机构词库；有效正向候选默认勾选。勾选变更仅在“记住当前选择”或确认保存成功后记住。</p>${state.selectionNotice?`<p class="hint" role="status">${escapeHtml(state.selectionNotice)}</p>`:''}<div class="survey-keyword-groups">${keywordGroups}</div>${exclusions}<div class="survey-selection-summary">已选 ${selection.platforms.length} 个平台 · 已选 ${applicableInputCount} 个正向关键词 · ${escapeHtml(domainSummary)}${(selection.official_icp_names||[]).length?` · 已选 ${selection.official_icp_names.length} 个备案主体`:''}</div>${footer()}`;
    }
    function autoStepTwo() {
      if (state.generationError) return `<div class="survey-error"><b>生成失败</b><p>${escapeHtml(state.generationError)}</p><button class="button secondary" type="button" data-auto-retry>重新生成预览</button></div>${footer()}`;
      const groups = {};
      for (const item of state.generationPreview?.candidates || []) (groups[item.platform] ||= []).push(item);
      return `<div class="survey-step-heading"><h4>预览语句</h4><p>结果由当前选择动态生成，可编辑、取消选择或恢复原文。</p></div>${Object.entries(groups).map(([platform,items])=>`<section class="survey-platform-preview"><h4>${escapeHtml(PLATFORM_LABELS[platform] || platform)}</h4>${items.map(item=>`<article class="survey-candidate"><div class="survey-candidate-heading"><label><input type="checkbox" data-auto-candidate="${item.candidate_id}" ${item.selected===false?'':'checked'}><b>${escapeHtml(KEYWORD_GROUP_LABELS[item.feature_type]||'组合条件')} · 第${item.group_index}组</b></label><span class="survey-status status-${escapeHtml(item.status)}">${escapeHtml(STATUS_LABELS[item.status]||'待核实')}</span></div><textarea class="textarea" rows="4" data-auto-query="${item.candidate_id}">${escapeHtml(item.query)}</textarea><div data-auto-query-details="${escapeHtml(item.candidate_id)}">${candidateQueryDetails(item,state.generationOptions)}</div><button class="button secondary" type="button" data-auto-restore="${item.candidate_id}">恢复自动生成内容</button></article>`).join('')}</section>`).join('')}${footer()}`;
    }
    function autoStepThree() {
      const selected = (state.generationPreview?.candidates || []).filter(item=>item.selected!==false);
      return `<div class="survey-step-heading"><h4>确认保存</h4><p>检查最终语句和内容变化处理方式。确认保存后，实际采用的新候选关键词将按类型及来源进入关键词库；预览不会入库。已有任务及其冻结内容保持。</p></div>${selected.map(item=>`<article class="survey-confirm-candidate">${candidateQueryDetails(item,state.generationOptions)}<h4>${escapeHtml(PLATFORM_LABELS[item.platform] || item.platform)} · ${escapeHtml(KEYWORD_GROUP_LABELS[item.feature_type]||'组合条件')} 第${item.group_index}组</h4>${item.status==='content_changed'?`<div class="survey-old-new"><div><b>旧版</b><pre>${escapeHtml(item.conflict?.old_query||'')}</pre></div><div><b>新版</b><pre>${escapeHtml(item.query)}</pre></div></div><div class="survey-conflict-options"><label><input type="radio" name="conflict-${item.candidate_id}" value="replace" ${state.conflictDecisions[item.candidate_id]==='replace'?'checked':''}>替换旧语句</label><label><input type="radio" name="conflict-${item.candidate_id}" value="keep_both" ${state.conflictDecisions[item.candidate_id]==='keep_both'?'checked':''}>保留旧语句并新增</label><label><input type="radio" name="conflict-${item.candidate_id}" value="skip" ${state.conflictDecisions[item.candidate_id]==='skip'?'checked':''}>本次不保存</label></div>`:`<pre>${escapeHtml(item.query)}</pre>`}</article>`).join('')}${footer({next:false,save:true})}`;
    }

    function render() {
      if(!active())return;
      const body = state.topMode === 'manual' ? (isBatch() && state.step===2 ? batchStepTwo() : manualStepOne()) : state.step===1 ? autoStepOne() : state.step===2 ? autoStepTwo() : autoStepThree();
      root.innerHTML = `${header()}<div class="survey-wizard-body">${!isBatch()&&state.generationError?`<div class="task-row-error" role="alert" data-survey-save-error>${escapeHtml(state.generationError)}</div>`:""}${body}</div>`;
      if (globalThis.UICInstitutionSearch&&!standalone) globalThis.UICInstitutionSearch.bind(root);
      if(standalone)root.querySelectorAll('[data-institution]').forEach(input=>input.disabled=true);
      bind();
      if (state.batchSaving) root.querySelectorAll('button, input, textarea, select').forEach(control=>{control.disabled=true;});
    }
    function updateSelection(mutator) { if(state.batchSaving)return; ++autoRequestId; const next=clone(state.generationSelection); mutator(next); state=reduceState(state,{type:'SET_GENERATION_SELECTION',value:next}); render(); }
    function applyOptions(options,picked=[]) {
      const previousOptions=state.generationOptions;
      state=reduceState(state,{type:'SET_GENERATION_OPTIONS',value:options});
      if(!state.generationSelection)state=reduceState(state,{type:'SET_GENERATION_SELECTION',value:defaultGenerationSelection(options)});
      else {
        const next=clone(state.generationSelection),fresh=defaultGenerationSelection(options);
        const key=Array.isArray(fresh.candidate_ids)?'candidate_ids':'keyword_ids';
        const items=Object.values(options.keywords||{}).flat();
        const all=items.map(item=>key==='candidate_ids'?item.candidate_id:item.survey_keyword_id);
        const previous=Object.values(previousOptions?.keywords||{}).flat().map(item=>key==='candidate_ids'?item.candidate_id:item.survey_keyword_id);
        const matchesCopy=(item,target)=>item.is_copy&&item.can_select!==false&&picked.some(copy=>copy.field_type===target&&(item.sources||[]).some(source=>source.kind==='library_copy'&&source.source_kind===copy.kind&&String(source.source_id)===String(copy.id)));
        const selectedCopies=items.filter(item=>matchesCopy(item,item.field_type)).map(item=>item.candidate_id);
        next[key]=[...new Set([...(next[key]||[]).filter(id=>all.includes(id)),...(fresh[key]||[]).filter(id=>!previous.includes(id)),...selectedCopies])];
        const exclusionCopies=[];
        for(const [target,{key:selectionKey}] of Object.entries(EXCLUSION_GROUPS)){
          const available=options[target]||[],values=available.map(item=>item.value),previousValues=(previousOptions?.[target]||[]).map(item=>item.value);
          const explicit=available.filter(item=>matchesCopy(item,target));
          next[selectionKey]=[...new Set([...(next[selectionKey]||[]).filter(value=>values.includes(value)),...(fresh[selectionKey]||[]).filter(value=>!previousValues.includes(value)),...explicit.map(item=>item.value)])];
          exclusionCopies.push(...explicit.map(item=>item.candidate_id).filter(Boolean));
        }
        const validIds=[...all,...Object.keys(EXCLUSION_GROUPS).flatMap(type=>(options[type]||[]).map(item=>item.candidate_id).filter(Boolean))];
        const explicitCopies=[...selectedCopies,...exclusionCopies];
        if(next.decision_changes)next.decision_changes=next.decision_changes.filter(item=>validIds.includes(item.candidate_id)&&!explicitCopies.includes(item.candidate_id));
        if(next.decision_changes)next.decision_changes.push(...explicitCopies.map(candidate_id=>({candidate_id,excluded:false})));
        if(options.copied_keywords?.length)next.copied_keywords=clone(options.copied_keywords);else delete next.copied_keywords;
        next.source_fingerprint=options.source_fingerprint;state.generationSelection=next;state.generationPreview=null;
      }
    }
    async function copyKeywords(fieldType, targetTypes) {
      if(state.batchSaving||!onCopyKeywords||!state.generationSelection||
         !(KEYWORD_GROUP_LABELS[fieldType]||EXCLUSION_GROUPS[fieldType]||fieldType.startsWith('custom_')))return;
      const {institutionId,step}=state;
      let returnedToSources=false;
      const targetCurrent=()=>active()&&dialog.open&&state.topMode==='auto'&&
        (state.step===step||returnedToSources&&state.step===1)&&state.institutionId===institutionId;
      const returnToSources=()=>{
        if(state.step===1)return;
        returnedToSources=true;
        state=reduceState(state,{type:'SET_STEP',value:1});
      };
      await onCopyKeywords({fieldType,targetTypes,institutionId,isCurrent:targetCurrent,onSaved:edited=>loadOptions(edited),onSelect:async(picked,{isCurrent:pickerCurrent=()=>true,values=[]}={})=>{
        if(!targetCurrent()||!pickerCurrent()||state.batchSaving)return;
        const target=targetTypes?picked[0]?.field_type:fieldType;
        if(!target)return;
        if(target.startsWith('custom_')){
          await api('/api/uic/institutions/'+encodeURIComponent(institutionId)+'/survey-keywords',{
            method:'POST',body:{field_type:target,keywords:[...new Set(values)]}});
          if(targetCurrent()&&pickerCurrent()){
            returnToSources();
            const result=await loadOptions();
            if(!result?.refresh_error){
              state.selectionNotice='已引用到自定义类型，关键词已保存到当前机构词库。';
              render();
            }
          }
          return;
        }
        const selected=picked.map(item=>({...item,field_type:target}));
        const copied=[...(state.generationSelection.copied_keywords||[]),...selected];
        const requestId=++optionsRequestId,generationId=++autoRequestId,selection=JSON.stringify(state.generationSelection);
        const current=()=>targetCurrent()&&pickerCurrent()&&requestId===optionsRequestId&&generationId===autoRequestId&&selection===JSON.stringify(state.generationSelection);
        let result;
        try{result=await api(`/api/uic/institutions/${encodeURIComponent(institutionId)}/survey-query-generation/options`,{method:'POST',body:{copied_keywords:copied}});}
        catch(error){if(current())throw error;return;}
        if(!current())return;
        returnToSources();
        applyOptions(result.options,selected);state.selectionNotice=EXCLUSION_GROUPS[target]?'已加入排除候选，随最终采用的语句保存；机构档案保持不变。':'已加入当前类型候选，实际采用并保存语句后才会进入关键词库。';state.generationPreview=null;render();
      }});
    }
    async function loadOptions(edited=null) {
      if(state.batchSaving)return;
      const requestId = ++optionsRequestId;
      if (closed || !dialog.open || state.topMode !== 'auto') return;
      if (!state.institutionId) return render();
      const snapshot = {institutionId:state.institutionId, topMode:state.topMode, step:state.step};
      const generationId = autoRequestId;
      const current = () => active() && dialog.open && requestId === optionsRequestId && generationId === autoRequestId && Object.entries(snapshot).every(([key,value])=>state[key]===value);
      try {
        const copied=state.generationSelection?.copied_keywords?.map(copy=>{
          if(!edited||copy.kind!==edited.kind||String(copy.id)!==String(edited.id))return copy;
          const {source_version,...reference}=copy;
          return reference;
        });
        const result=await api(`/api/uic/institutions/${encodeURIComponent(snapshot.institutionId)}/survey-query-generation/options`,{
          method:'POST',body:{enroll_detected:true,...(copied?.length?{copied_keywords:copied,discard_stale_copies:true}:{})}});
        if (!current()) return;
        const hadSelection=Boolean(state.generationSelection);applyOptions(result.options);
        if(hadSelection)state.selectionNotice='来源已刷新，保留仍有效候选的当前选择；请重新检查预览。';
        render();
      } catch(error) {
        if (!current()) return;
        state=reduceState(state,{type:'SET_AUTO_ERROR',value:userError(error)}); render();
        return {refresh_error:userError(error)};
      }
    }
    async function previewAuto() {
      if(state.batchSaving || !state.generationSelection)return;
      const requestId=++autoRequestId, institutionId=state.institutionId, selection=JSON.stringify(state.generationSelection);
      const current=()=>active()&&dialog.open&&state.topMode==='auto'&&state.step===2&&requestId===autoRequestId&&state.institutionId===institutionId&&JSON.stringify(state.generationSelection)===selection;
      try {
        if(!state.generationSelection.platforms.length)throw new Error('请至少选择一个生成平台');
        const result=await api(`/api/uic/institutions/${encodeURIComponent(institutionId)}/survey-query-generation/preview`,{method:'POST',body:buildAutoPreviewPayload(state)});
        if(!current())return;
        const value=clone(result.preview);value.candidates=(value.candidates||[]).map(item=>({...item,selected:item.selected!==false}));state=reduceState(state,{type:'SET_AUTO_PREVIEW',value});render();
      } catch(error) {if(!current())return;state=reduceState(state,{type:'SET_AUTO_ERROR',value:userError(error)});render();}
    }
    async function rememberSelection() {
      if(state.batchSaving||closed||!dialog.open)return;
      if(!state.generationSelection?.decision_changes?.length){state.selectionNotice='没有需要记住的选择变更';render();return;}
      ++optionsRequestId;
      const requestId=++rememberRequestId, institutionId=state.institutionId;
      const current=()=>active()&&dialog.open&&requestId===rememberRequestId&&state.institutionId===institutionId;
      const selection=clone(state.generationSelection);
      state.batchSaving=true;render();
      try {
        const result=await api(`/api/uic/institutions/${encodeURIComponent(institutionId)}/survey-query-generation/decisions`,{method:'PUT',body:{changes:selection.decision_changes,source_fingerprint:selection.source_fingerprint,...(selection.copied_keywords?.length?{copied_keywords:selection.copied_keywords}:{})}});
        if(!current())return;
        state.generationOptions=clone(result.options);state.generationSelection={...selection,source_fingerprint:result.options.source_fingerprint,decision_changes:[]};state.generationPreview=null;state.selectionNotice='已记住当前选择，未创建关键词或测绘语句';state.generationError='';
      } catch(error){if(current())state.generationError=userError(error);}
      finally {if(current()){state.batchSaving=false;render();}}
    }
    async function previewBatch() {
      if (!isBatch() || state.batchSaving) return;
      const requestId = ++batchRequestId;
      const snapshot = {institutionId:state.institutionId, platform:state.platform, batchPlatform:state.batchPlatform, batchText:state.batchText, topMode:state.topMode, manualMode:state.manualMode};
      const current = () => active() && requestId === batchRequestId && Object.entries(snapshot).every(([key,value])=>state[key]===value);
      try {
        if (!state.institutionId) throw new Error('请选择目标机构');
        const payload = buildBatchPreviewPayload(state);
        if (!payload.queries.length) throw new Error('请至少输入一条有效的完整语句');
        if (payload.queries.length > 500) throw new Error('单次最多添加 500 条测绘语句');
        const tooLong = payload.queries.find(item=>Array.from(item.query).length > MAX_QUERY_LENGTH);
        if (tooLong) throw new Error(`${PLATFORM_LABELS[tooLong.platform || state.platform]} 第 ${tooLong.line_number} 行超过 ${MAX_QUERY_LENGTH} 个字符`);
        const response = await api(`/api/uic/institutions/${encodeURIComponent(snapshot.institutionId)}/survey-query-batch/preview`, {method:'POST',body:payload});
        if (!current()) return;
        state=reduceState(state,{type:'SET_BATCH_PREVIEW',value:response.preview});
        state=reduceState(state,{type:'SET_STEP',value:2}); render();
      } catch(error) {
        if (!current()) return;
        state=reduceState(state,{type:'SET_BATCH_ERROR',value:userError(error)}); render();
      }
    }
    async function saveBatch(submitMode) {
      if (!active() || state.batchSaving || !isBatch() || state.step!==2 || !state.batchPreview?.preview_fingerprint || state.batchPreview.summary?.error_count > 0) return;
      if(standalone)submitMode='create-only';
      const institutionId = state.institutionId;
      const payload = buildBatchCommitPayload(state,submitMode);
      let refreshErrors=[];
      ++batchRequestId;
      state=reduceState(state,{type:'SET_BATCH_SAVING',value:true});
      state=reduceState(state,{type:'SET_BATCH_ERROR',value:''}); render();
      try {
        const {result} = await api(`/api/uic/institutions/${encodeURIComponent(institutionId)}/survey-query-batch/commit`,{method:'POST',body:payload});
        if(standalone){refreshErrors=await notifySaved({kind:'survey',targetInstitutionId:institutionId});if(!active())return;}
        if (submitMode==='join-task') {
          try { await joinTaskItems({items:result.task_items,onCreated,onCreatedBatch,institutionId}); }
          catch (_) {
            state=reduceState(state,{type:'SET_BATCH_PREVIEW',value:null});
            state=reduceState(state,{type:'SET_BATCH_ERROR',value:'测绘语句已保存，加入任务未完成，请返回重新预览'});
            return;
          }
        }
        if(!standalone&&submitMode!=='join-task'){
          if(onCreatedOnly)await onCreatedOnly({items:result.created||[],targetInstitutionId:institutionId});
          refreshErrors=await notifySaved({kind:'survey',targetInstitutionId:institutionId});
        }
        state=reduceState(state,{type:'MARK_CLEAN'});
        const summary=result.summary || {};
        savedToast(`测绘语句已保存；新增 ${summary.created_count || 0} 条，复用 ${summary.reused_count || 0} 条，跳过 ${summary.skipped_count || 0} 条${submitMode==='join-task'&&result.task_items?.length?'，已加入任务':''}`,refreshErrors);
        dialog.close();
      } catch(error) {
        if(active())state=reduceState(state,{type:'SET_BATCH_ERROR',value:userError(error)});
      } finally {
        state=reduceState(state,{type:'SET_BATCH_SAVING',value:false});
        if (active()) render();
      }
    }
    async function save(submitMode) {
      if (state.batchSaving || !active() || !dialog.open) return;
      if(standalone)submitMode='create-only';
      if(state.topMode==='auto'&&(state.step!==3||!state.generationPreview?.preview_fingerprint))return;
      const institutionId=state.institutionId, requestId=++saveRequestId;
      const current=()=>active()&&dialog.open&&state.institutionId===institutionId&&requestId===saveRequestId;
      let refreshErrors=[];
      if (isBatch()) return saveBatch(submitMode);
      state=reduceState(state,{type:'SET_BATCH_SAVING',value:true});
      state=reduceState(state,{type:'SET_AUTO_ERROR',value:''}); render();
      try {
        if (state.topMode==='manual') {
          const payload=conditionHelpers.buildSurveyPayload({institutionIds:[state.institutionId],platform:state.platform,conditions:state.conditions});
          const institution=findInstitution(state.institutionId);
          const receipt=await conditionHelpers.submitSurveyAuthoring({api,payload,institutionName:institution?.org_name||institution?.name||'',submitMode,onCreated,onSaved,onCreatedOnly});
          refreshErrors=receipt?.refresh_errors||[];
        } else {
          const unresolved=(state.generationPreview?.candidates||[]).filter(item=>item.selected!==false&&item.status==='content_changed'&&!state.conflictDecisions[item.candidate_id]);
          if(unresolved.length) throw new Error('请处理所有内容变化项');
          const result=await api(`/api/uic/institutions/${encodeURIComponent(state.institutionId)}/survey-query-generation/commit`,{method:'POST',body:buildAutoCommitPayload(state,submitMode)});
          if(standalone)refreshErrors=await notifySaved({kind:'survey',targetInstitutionId:institutionId});
          if(!active()||!dialog.open||state.institutionId!==institutionId)return;
          if(submitMode==='join-task') await joinTaskItems({items:result.result.task_items,onCreated,onCreatedBatch,institutionId});
          else if(!standalone){
            if(onCreatedOnly)await onCreatedOnly({items:result.result.created||[],targetInstitutionId:institutionId});
            refreshErrors=await notifySaved({kind:'survey',targetInstitutionId:institutionId});
          }
        }
        if(!current())return;state=reduceState(state,{type:'SET_BATCH_SAVING',value:false});state=reduceState(state,{type:'MARK_CLEAN'}); savedToast(submitMode==='join-task'?'测绘语句已创建并加入任务':'测绘语句已创建',refreshErrors); dialog.close();
      } catch(error) { if(!current())return; state=reduceState(state,{type:'SET_AUTO_ERROR',value:userError(error)}); toast(userError(error),true); }
      finally { if(current()){state=reduceState(state,{type:'SET_BATCH_SAVING',value:false}); render();} }
    }
    function close() { if(state.batchSaving)return; if(state.dirty && typeof globalThis.confirm==='function' && !globalThis.confirm('尚有未保存修改，确定取消吗？')) return; dialog.close(); }
    async function next() {
      if(state.batchSaving)return;
      if(!state.institutionId) return toast('请选择目标机构',true);
      if(state.topMode==='manual') return;
      if(!state.generationSelection) return loadOptions();
      if(state.step===1) { state=reduceState(state,{type:'SET_STEP',value:2}); render(); await previewAuto(); return; }
      if(state.step===2) { if(!state.generationPreview?.preview_fingerprint||state.generationError)return toast('请先完成有效预览',true); state=reduceState(state,{type:'SET_STEP',value:3}); render(); }
    }
    function bind() {
      if(standalone)root.onkeydown=event=>{if(event.key!=='Enter'||['TEXTAREA','BUTTON'].includes(String(event.target?.tagName||'').toUpperCase())||event.isComposing)return;event.preventDefault();if(!active()||state.batchSaving)return;if(isBatch())return state.step===2?save('create-only'):previewBatch();return state.topMode==='manual'||state.step===3?save('create-only'):next();};
      root.querySelectorAll('[data-manual-mode]').forEach(button=>button.onclick=()=>{if(state.batchSaving)return; ++batchRequestId; state=reduceState(state,{type:'SET_MANUAL_MODE',value:button.dataset.manualMode});render();});
      root.querySelectorAll('[data-batch-text]').forEach(input=>input.oninput=()=>{
        if(state.batchSaving)return;
        ++batchRequestId;
        state=reduceState(state,{type:'SET_BATCH_TEXT',value:input.value});
        const parsed=parseBatchInput(input.value,state.batchPlatform);
        const count=root.querySelector('[data-batch-count]'); if(count)count.textContent=`${parsed.queries.length} / 500 条已识别语句`;
        BATCH_PLATFORMS.forEach(platform=>{const count=root.querySelector(`[data-batch-platform-count="${platform}"]`);if(count)count.textContent=`${PLATFORM_LABELS[platform]} ${parsed.queries.filter(item=>item.platform===platform).length} 条`;});
        const error=root.querySelector('[data-batch-error]'); if(error){error.textContent='';error.hidden=true;}
      });
      root.querySelector('[data-batch-preview]')?.addEventListener('click',previewBatch);
      root.querySelectorAll('[data-wizard-cancel]').forEach(button=>button.onclick=close);
      root.querySelectorAll('[data-view-survey-keywords]').forEach(button=>button.onclick=async()=>{
        if(state.batchSaving||!active())return;
        const {institutionId,topMode,manualMode,step,batchPlatform}=state;
        const platform=(isBatch() && batchPlatform) || state.platform;
        if(!institutionId)return toast('请先选择机构',true);
        try {
          if(topMode==='auto'){
            if(!state.generationOptions)return toast('请等待关键词加载完成后引用',true);
            const types={...KEYWORD_GROUP_LABELS};
            for(const [key,label] of Object.entries(state.generationOptions.keyword_type_labels||{})){
              if(key.startsWith('custom_'))types[key]=label;
            }
            return await copyKeywords('title',types);
          }
          const isCurrent=()=>active()&&dialog.open&&!state.batchSaving&&state.institutionId===institutionId&&
            state.topMode===topMode&&state.manualMode===manualMode&&state.step===step&&state.batchPlatform===batchPlatform&&((isBatch() && batchPlatform) || state.platform)===platform;
          await onViewKeywords?.({institutionId,isCurrent,onInsert:values=>{
            if(!isCurrent())return;
            const rows=[...new Set(values)].map(value=>({...conditionHelpers.defaultSurveyCondition(platform),value}));
            if(isBatch()){
              const queries=rows.map(row=>conditionHelpers.composeSurveyExpression(platform,[row]));
              const lines=batchPlatform?queries:[PLATFORM_LABELS[platform],...queries];
              const batchText=[state.batchText.trimEnd(),...lines].filter(Boolean).join('\n');
              if(parseBatchInput(batchText,batchPlatform).queries.length>500)throw Error('引用后超过 500 条语句，请分批添加');
              state=reduceState(state,{type:'SET_BATCH_TEXT',value:batchText});
            }else{
              const conditions=state.conditions.filter(row=>row.value.trim());
              state=reduceState(state,{type:'SET_CONDITIONS',value:[...conditions,...rows]});
            }
            render();
          }});
        }catch(error){if(active())toast(userError(error),true);}
      });
      root.querySelectorAll('[data-top-mode]').forEach(button=>button.onclick=()=>{if(state.batchSaving||button.dataset.topMode===state.topMode)return;if(state.dirty&&typeof globalThis.confirm==='function'&&!globalThis.confirm('切换创建方式将保留已填写内容，确定切换吗？'))return;++batchRequestId;++autoRequestId;++optionsRequestId;state=reduceState(state,{type:'SET_TOP_MODE',value:button.dataset.topMode});render();if(state.topMode==='auto')loadOptions();});
      const institution=root.querySelector('[data-institution]'); if(institution)institution.onchange=()=>{if(state.batchSaving||!active())return;if(standalone){institution.value=state.institutionId;return;}customSelected.clear();++batchRequestId;++autoRequestId;++optionsRequestId;const item=findInstitution(institution.value);state=reduceState(state,{type:'SET_INSTITUTION',value:institution.value,name:item?.org_name||item?.name||''});render();if(state.topMode==='auto')loadOptions();};
      const batchPlatform=root.querySelector('[data-batch-platform]');
      if(batchPlatform)batchPlatform.onchange=()=>{
        if(state.batchSaving)return;
        ++batchRequestId;
        state=reduceState(state,{type:'SET_BATCH_PLATFORM',value:batchPlatform.value});
        render();
      };
      const platform=root.querySelector('[data-platform]'); if(platform)platform.onchange=()=>{if(state.batchSaving)return;++batchRequestId;state=reduceState(state,{type:'SET_PLATFORM',value:platform.value});state=reduceState(state,{type:'SET_CONDITIONS',value:[conditionHelpers.defaultSurveyCondition(platform.value)]});render();};
      root.querySelector('[data-wizard-next]')?.addEventListener('click',next);
      root.querySelector('[data-wizard-back]')?.addEventListener('click',()=>{if(state.batchSaving)return;++batchRequestId;++autoRequestId;state=reduceState(state,{type:'SET_STEP',value:Math.max(1,state.step-1)});render();});
      root.querySelectorAll('[data-wizard-save]').forEach(button=>button.onclick=()=>save(button.dataset.wizardSave));
      root.querySelectorAll('[data-condition-row]').forEach(row=>row.querySelectorAll('[data-condition-key]').forEach(input=>input.oninput=()=>{const conditions=clone(state.conditions);conditions[Number(row.dataset.conditionRow)][input.dataset.conditionKey]=input.value;state=reduceState(state,{type:'SET_CONDITIONS',value:conditions});const preview=root.querySelector('[data-condition-preview]');if(preview)preview.value=conditionPreview();}));
      root.querySelector('[data-condition-add]')?.addEventListener('click',()=>{const conditions=[...state.conditions,conditionHelpers.defaultSurveyCondition(state.platform)];state=reduceState(state,{type:'SET_CONDITIONS',value:conditions});render();});
      root.querySelectorAll('[data-condition-delete]').forEach(button=>button.onclick=()=>{const conditions=state.conditions.filter((_,index)=>index!==Number(button.dataset.conditionDelete));state=reduceState(state,{type:'SET_CONDITIONS',value:conditions});render();});
      root.querySelector('[data-auto-options-retry]')?.addEventListener('click',loadOptions); root.querySelector('[data-auto-retry]')?.addEventListener('click',previewAuto);
      root.querySelectorAll('[data-auto-platform]').forEach(input=>input.onchange=()=>updateSelection(next=>{next.platforms=input.checked?[...new Set([...next.platforms,input.dataset.autoPlatform])]:next.platforms.filter(value=>value!==input.dataset.autoPlatform);}));
      function recordDecision(next,candidateId,selected) {
        if(!candidateId||!Array.isArray(next.candidate_ids))return;
        next.decision_changes=(next.decision_changes||[]).filter(item=>item.candidate_id!==candidateId);
        next.decision_changes.push({candidate_id:candidateId,excluded:!selected});
      }
      function selectGroup(type,selected) {
        if(state.batchSaving)return;
        if(type.startsWith('custom_')){
          for(const item of state.generationOptions.keywords[type]||[]){
            const id=String(item.candidate_id||item.survey_keyword_id);
            if(!selected)customSelected.delete(id);
            else if(customSelectable(item))customSelected.add(id);
          }
          render();
          return;
        }
        if(!KEYWORD_GROUP_LABELS[type])return;
        updateSelection(next=>{
          const stable=Array.isArray(next.candidate_ids),key=stable?'candidate_ids':'keyword_ids';
          const items=(state.generationOptions.keywords[type]||[]).filter(item=>(stable?item.candidate_id:item.survey_keyword_id)!=null&&(!selected||sourceSelectable(item,next)));
          const ids=items.map(item=>stable?item.candidate_id:Number(item.survey_keyword_id));
          const changed=new Set(ids.map(String));
          if(selected){
            const existing=new Set(next[key].map(String));
            for(const id of ids)if(!existing.has(String(id))){next[key].push(id);existing.add(String(id));}
          }else next[key]=next[key].filter(id=>!changed.has(String(id)));
          for(const item of items)if(item.can_select!==false)recordDecision(next,stable?item.candidate_id:null,selected);
        });
        root.querySelector(`[data-auto-group-${selected?'clear':'select'}="${type}"]`)?.focus?.();
      }
      root.querySelectorAll('[data-auto-custom-keyword]').forEach(input=>input.onchange=()=>{
        if(input.disabled||state.batchSaving)return;
        const id=input.dataset.autoCustomKeyword;
        if(input.checked)customSelected.add(id);else customSelected.delete(id);
        render();
      });
      root.querySelectorAll('[data-auto-group-select]').forEach(button=>button.onclick=()=>{if(!button.disabled)selectGroup(button.dataset.autoGroupSelect,true);});
      root.querySelectorAll('[data-auto-add-keyword],[data-auto-add-type]').forEach(button=>button.onclick=async()=>{
        if(state.batchSaving||!onAddKeyword||!active())return;
        const institutionId=state.institutionId;
        const targetCurrent=()=>active()&&dialog.open&&state.topMode==='auto'&&state.step===1&&state.institutionId===institutionId;
        try{await onAddKeyword({fieldType:button.dataset.autoAddKeyword||'custom',institutionId,isCurrent:targetCurrent,onSaved:async()=>{if(targetCurrent())await loadOptions();}});}catch(error){if(targetCurrent())toast(userError(error),true);}
      });
      root.querySelectorAll('[data-auto-copy]').forEach(button=>button.onclick=async()=>{if(button.disabled)return;try{await copyKeywords(button.dataset.autoCopy);}catch(error){if(active())toast(userError(error),true);}});
      root.querySelectorAll('[data-auto-edit-keyword]').forEach(button=>button.onclick=()=>{
        const institutionId=state.institutionId;
        const isCurrent=()=>active()&&dialog.open&&state.topMode==='auto'&&state.step===1&&state.institutionId===institutionId;
        if(!onEditKeyword||!isCurrent()||state.batchSaving)return;
        onEditKeyword({institutionId,edit:JSON.parse(button.dataset.autoEditKeyword),isCurrent,onSaved:edited=>loadOptions(edited)});
      });
      root.querySelectorAll('[data-auto-group-clear]').forEach(button=>button.onclick=()=>{if(!button.disabled)selectGroup(button.dataset.autoGroupClear,false);});
      function selectExclusionGroup(type, selected) {
        if(state.batchSaving||!EXCLUSION_GROUPS[type])return;
        updateSelection(next=>{
          const {key}=EXCLUSION_GROUPS[type];
          const items=(state.generationOptions[type]||[]).filter(item=>item.value&&(!selected||exclusionSelectable(type,item,next)));
          const values=new Set(items.map(item=>item.value));
          next[key]=selected?[...new Set([...(next[key]||[]),...values])]:(next[key]||[]).filter(value=>!values.has(value));
          for(const item of items)if(item.can_select!==false)recordDecision(next,item.candidate_id,selected);
        });
        root.querySelector(`[data-auto-exclusion-${selected?'clear':'select'}="${type}"]`)?.focus?.();
      }
      root.querySelectorAll('[data-auto-exclusion-select]').forEach(button=>button.onclick=()=>{if(!button.disabled)selectExclusionGroup(button.dataset.autoExclusionSelect,true);});
      root.querySelectorAll('[data-auto-exclusion-clear]').forEach(button=>button.onclick=()=>{if(!button.disabled)selectExclusionGroup(button.dataset.autoExclusionClear,false);});
      root.querySelector('[data-auto-remember]')?.addEventListener('click',rememberSelection);
      root.querySelector('[data-auto-refresh]')?.addEventListener('click',()=>{if(state.batchSaving)return;loadOptions();});
      root.querySelectorAll('[data-source-details]').forEach(button=>button.onclick=()=>{
        if(state.batchSaving)return;
        const key=button.dataset.sourceDetails;
        state.expandedCandidateDetails=state.expandedCandidateDetails.includes(key)
          ?state.expandedCandidateDetails.filter(value=>value!==key):[...state.expandedCandidateDetails,key];
        render();
        [...root.querySelectorAll('[data-source-details]')].find(item=>item.dataset.sourceDetails===key)?.focus?.();
      });
      root.querySelectorAll('[data-auto-keyword]').forEach(input=>input.onchange=()=>{if(input.disabled)return;return updateSelection(next=>{const stable=Array.isArray(next.candidate_ids),key=stable?'candidate_ids':'keyword_ids',id=stable?input.dataset.autoKeyword:Number(input.dataset.autoKeyword);next[key]=input.checked?[...new Set([...next[key],id])]:next[key].filter(value=>String(value)!==String(id));recordDecision(next,stable?id:null,input.checked);});});
      root.querySelectorAll('[data-auto-domain]').forEach(input=>input.onchange=()=>{if(input.disabled)return;return updateSelection(next=>{next.exclude_domains=input.checked?[...new Set([...next.exclude_domains,input.dataset.autoDomain])]:next.exclude_domains.filter(value=>value!==input.dataset.autoDomain);recordDecision(next,input.dataset.domainCandidate,input.checked);});});
      root.querySelectorAll('[data-auto-icp]').forEach(input=>input.onchange=()=>{
        if(input.disabled)return;
        return updateSelection(next=>{
          const item=(state.generationOptions.official_icp_names||[]).find(item=>item.value===input.dataset.autoIcp);
          if(!item||(input.checked&&!exclusionSelectable('official_icp_names',item,next)))return;
          next.official_icp_names=input.checked?[...new Set([...next.official_icp_names,input.dataset.autoIcp])]:next.official_icp_names.filter(value=>value!==input.dataset.autoIcp);
          recordDecision(next,item.candidate_id,input.checked);
        });
      });
      root.querySelectorAll('input[name="generation-mode"]').forEach(input=>input.onchange=()=>updateSelection(next=>{next.generation_mode=input.value;}));
      const search=root.querySelector('[data-keyword-search]'); if(search)search.oninput=()=>{state.keywordSearch=search.value;const term=search.value.trim().toLowerCase();root.querySelectorAll('[data-source-row]').forEach(row=>{row.hidden=Boolean(term&&!row.textContent.toLowerCase().includes(term));});};
      root.querySelectorAll('[data-auto-candidate]').forEach(input=>input.onchange=()=>{state=reduceState(state,{type:'TOGGLE_AUTO_CANDIDATE',candidateId:input.dataset.autoCandidate,selected:input.checked});});
      root.querySelectorAll('[data-auto-query]').forEach(input=>input.oninput=()=>{
        state=reduceState(state,{type:'EDIT_AUTO_QUERY',candidateId:input.dataset.autoQuery,query:input.value});
        const item=state.generationPreview.candidates.find(candidate=>candidate.candidate_id===input.dataset.autoQuery);
        const details=[...root.querySelectorAll('[data-auto-query-details]')].find(node=>node.dataset.autoQueryDetails===input.dataset.autoQuery);
        if(details)details.innerHTML=candidateQueryDetails(item,state.generationOptions);
      });
      root.querySelectorAll('[data-auto-restore]').forEach(button=>button.onclick=()=>{state=reduceState(state,{type:'RESTORE_AUTO_QUERY',candidateId:button.dataset.autoRestore});render();});
      root.querySelectorAll('.survey-conflict-options input').forEach(input=>input.onchange=()=>{const candidateId=input.name.replace(/^conflict-/,'');state=reduceState(state,{type:'SET_CONFLICT_DECISION',candidateId,decision:input.value});});
    }
    dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
    dialog.addEventListener('close',()=>{closed=true;++batchRequestId;++autoRequestId;++optionsRequestId;++rememberRequestId;++saveRequestId;dialog.remove();});
    render(); dialog.showModal();
    return {dialog, getState:()=>clone(state)};
  }

  return {platforms, MAX_QUERY_LENGTH, initialState, defaultGenerationSelection, autoPlatforms, reduceState, parseBatchQueryLines, parseBatchInput, createBatchDraft, batchExamples, buildBatchPreviewPayload, buildBatchCommitPayload, buildAutoPreviewPayload, buildAutoCommitPayload, joinTaskItems, openSurveyQueryWizard};
});
