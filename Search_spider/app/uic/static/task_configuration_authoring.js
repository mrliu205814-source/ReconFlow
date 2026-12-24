(function (root, factory) {
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.UICTaskConfigurationAuthoring = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});

  const pageJump = () => globalThis.UICConfigPagination || (typeof window !== 'undefined' && window.UICConfigPagination) || (typeof require === 'function' ? require('./config_pagination.js') : null);
  const PLATFORMS = ['fofa', 'hunter', 'quake', 'urlscan', 'community_search', 'es'];
  const SURVEY_PLATFORM_RULES = {
    fofa:{fields:['title','body','header','server','port','protocol','domain','ip','country','city','os','app','cert','url'], connectors:['&&','||'], operators:['=','==','!=','*='], prefixes:['','(','(('], suffixes:['',')','))']},
    hunter:{fields:['web.title','web.body','ip','port','domain','host','header','protocol','country','city','region','app','os','cert','isp','status_code','ip.port'], connectors:['AND','OR','NOT','&&','||'], operators:['=','==','!=','!=='], prefixes:['','(','(('], suffixes:['',')','))']},
    quake:{fields:['title','body','header','ip','port','domain','service','protocol','country','city','location','asn','org','os','app','cert','response','time'], connectors:['AND','OR','NOT'], operators:[':'], prefixes:['','(','(('], suffixes:['',')','))']},
    urlscan:{fields:['domain','ip','asn','country','server','page.domain','page.url','page.title','page.ip','page.status','page.server','page.country','page.asn','page.apexDomain','page.domainAgeDays','task.url','task.domain','task.tags','task.source','task.method','task.visibility','filename','hash','date'], connectors:['AND','OR','NOT'], operators:[':',':>',':<',':>=',':<='], prefixes:['','(','(('], suffixes:['',')','))']},
    community_search:{fields:['title','body','domain','ip','url','hash','email','tag','type','score','time'], connectors:['AND','OR','NOT'], operators:[':','=','==','!='], prefixes:['','(','(('], suffixes:['',')','))']},
    es:{fields:['raw'], connectors:[''], operators:[''], prefixes:[''], suffixes:['']},
  };
  const ruleFor = platform => SURVEY_PLATFORM_RULES[String(platform || '').trim().toLowerCase()] || SURVEY_PLATFORM_RULES.fofa;
  const fieldOptions = platform => [...ruleFor(platform).fields];
  const connectorOptions = platform => [...ruleFor(platform).connectors].filter(Boolean);
  const operatorOptions = platform => [...ruleFor(platform).operators].filter(Boolean);
  const prefixOptions = platform => [...ruleFor(platform).prefixes];
  const suffixOptions = platform => [...ruleFor(platform).suffixes];
  const defaultConnector = platform => connectorOptions(platform)[0] || '';
  const defaultOperator = platform => operatorOptions(platform)[0] || '';
  const defaultSurveyCondition = platform => ({field:fieldOptions(platform)[0] || 'title', operator:defaultOperator(platform), value:'', connector:'', prefix:'', suffix:''});
  const normalizeLines = value => {
    const result = [];
    (Array.isArray(value) ? value : String(value || '').split(/\r?\n/)).forEach(item => {
      const clean = String(item || '').trim();
      if (clean && !result.includes(clean)) result.push(clean);
    });
    return result;
  };
  const csvLines = text => String(text || '').split(/\r?\n/).flatMap(line => line.split(',')).map(item => item.trim()).filter(Boolean);
  const parseKeywordImport = (content, format = 'json') => {
    const cleanFormat = String(format || 'json').toLowerCase();
    if (cleanFormat === 'json') {
      const data = JSON.parse(String(content || '{}'));
      const values = Array.isArray(data) ? {cores:data} : data;
      return {
        prefixes: normalizeLines(values.prefixes || values.prefix || []),
        cores: normalizeLines(values.cores || values.core || values.keywords || values.keyword || []),
        suffixes: normalizeLines(values.suffixes || values.suffix || []),
      };
    }
    return {prefixes:[], cores:normalizeLines(csvLines(content)), suffixes:[]};
  };
  const generateCombinations = (prefixes, cores, suffixes) => {
    const prefixValues = normalizeLines(prefixes); if (!prefixValues.length) prefixValues.push('');
    const coreValues = normalizeLines(cores);
    const suffixValues = normalizeLines(suffixes); if (!suffixValues.length) suffixValues.push('');
    if (!coreValues.length) throw new Error('请至少填写一个核心关键字');
    const count = prefixValues.length * coreValues.length * suffixValues.length;
    if (count > 500) throw new Error('组合结果不能超过 500 条');
    return prefixValues.flatMap(prefix => coreValues.flatMap(core => suffixValues.map(suffix => [prefix, core, suffix].filter(Boolean).join(' '))));
  };
  const KEYWORD_SYNC_MODULE_GROUPS = [
    ['fraud_official_account', 'fraud_social_media'],
    ['asset_leak_source_code', 'asset_leak_cloud_drive', 'asset_leak_document_library', 'dark_web_threat'],
  ];
  const SOCIAL_SYNC_MODULES = new Set(KEYWORD_SYNC_MODULE_GROUPS[0]);
  const resolveMirroredModuleCodes = moduleCode => {
    const cleanModuleCode = String(moduleCode || '').trim();
    const group = KEYWORD_SYNC_MODULE_GROUPS.find(items => items.includes(cleanModuleCode));
    return group ? [cleanModuleCode, ...group.filter(item => item !== cleanModuleCode)] : [cleanModuleCode];
  };
  const keywordSyncNotice = moduleCode => {
    const cleanModuleCode = String(moduleCode || '').trim();
    if (SOCIAL_SYNC_MODULES.has(cleanModuleCode)) {
      const counterpart = cleanModuleCode === 'fraud_official_account' ? '欺诈社交媒体' : '欺诈公众号';
      return `当前模块与${counterpart}双向同步，创建监控词或排除词时会同时写入两个模块，但各自任务和后续配置分别维护。`;
    }
    if (KEYWORD_SYNC_MODULE_GROUPS[1].includes(cleanModuleCode)) {
      return '数字资产泄露－源代码、数字资产泄露－网盘、数字资产泄露－文库与暗网威胁属于同步模块组，创建监控词或排除词时会同时写入四个模块，但各自任务和后续配置分别维护。';
    }
    return '';
  };
  const shouldShowKeywordSyncNotice = moduleCode => Boolean(keywordSyncNotice(moduleCode));
  const pickTaskJoinGroup = ({activeModuleCode, groups = []} = {}) => (groups || []).find(
    group => group && group.module_code === activeModuleCode,
  ) || null;
  const groupWithCreatedCombinations = (group = null, keywords = []) => {
    if (!group) return group;
    const groupId = String(group.keyword_group_id || '');
    return {
      ...group,
      combinations:(keywords || []).filter(item => String(item?.keyword_group_id || '') === groupId),
    };
  };
  const keywordSubmitSuccessMessage = ({submitMode = 'join-task', keywordKind = 'monitor'} = {}) => {
    if (submitMode === 'join-task') return '组合关键字已创建并加入任务';
    return String(keywordKind || 'monitor') === 'exclude' ? '排除词已创建' : '组合关键字已创建';
  };
  const canJoinKeywordTask = institution => Boolean(institution) && institution.enabled !== false;
  const keywordJoinDisabledReason = institution => {
    if (!institution) return '';
    return canJoinKeywordTask(institution) ? '' : '当前机构已停用，关键字创建后会保持停用，不能直接加入任务';
  };
  const readAfterSave = async (callback,detail) => {
    try {const result=await callback(detail);return result?.refresh_errors||(result?.refresh_error?[result.refresh_error]:[]);}
    catch(error){return [error.message||'页面刷新失败'];}
  };
  const submitKeywordAuthoring = async ({
    api,
    payload,
    submitMode = 'join-task',
    activeModuleCode = '',
    onCreated = () => {},
    onSaved = () => {},
  }) => {
    const result = await api(`/api/uic/institutions/${encodeURIComponent(payload.institution_id)}/keyword-groups`, {method:'POST', body:payload});
    let message=keywordSubmitSuccessMessage({submitMode, keywordKind:payload.keyword_kind});
    if (submitMode === 'join-task') {
      const taskGroup = result.task_group || pickTaskJoinGroup({activeModuleCode, groups:result.groups}) || result.group || result;
      const item=groupWithCreatedCombinations(taskGroup,result.keywords);
      item.combinations=item.combinations.filter(keyword=>keyword.enabled!==false);
      if(item.combinations.length){
        await onCreated({kind:'keyword',item,targetInstitutionId:payload.institution_id});
      }else{
        message='关键词已保存；当前模块关键词处于停用状态，未加入任务';
      }
    }
    const refresh_errors=submitMode !== 'join-task'?await readAfterSave(onSaved,{kind:'keyword',targetInstitutionId:payload.institution_id}):[];
    if(result.reused_count){
      message=message.replace('已创建','已保存')+`；新增 ${Number(result.created_count)||0} 条，复用 ${Number(result.reused_count)||0} 条`;
    }
    return {result,message,refresh_errors};
  };
  const oneInstitution = ids => {
    const values = [...new Set((ids || []).map(String).map(value => value.trim()).filter(Boolean))];
    if (values.length !== 1) throw new Error('创建配置时必须选择一个目标机构');
    return values[0];
  };
  const SURVEY_KEYWORD_TYPES = {title:'Title',body:'Body',mapping:'Mapping',domain:'Domain',ip:'IP',host:'Host',port:'Port',server:'Server',certificate:'Certificate',protocol:'Protocol',header:'Header',service:'Service',app:'App',icon:'icon',fofa_icon:'FOFA icon',icp_keywords:'备案关键词',url:'URL'};
  const CUSTOM_TYPE_NOTICE = '自定义类型尚未适配各平台语法，暂不可自动生成，可手动编辑测绘语句。';
  const ORDINARY_SEARCH_NOTICE = '普通关键词用于百度、Bing 等搜索引擎。Title、Body 等测绘类型可在生成完整测绘语句时选择。';
  const buildSurveyKeywordPayload = ({institutionIds,fieldType,customTypeName,prefixes='',cores='',suffixes=''}) => {
    const institution_id=oneInstitution(institutionIds);
    if(!fieldType||fieldType==='ordinary')throw new Error('请选择测绘关键词类型');
    const payload={institution_id,field_type:fieldType,keywords:generateCombinations(prefixes,cores,suffixes)};
    if(fieldType==='custom'){
      if(!String(customTypeName||'').trim())throw new Error('请填写自定义类型名称');
      payload.custom_type_name=String(customTypeName).trim();
    }
    return payload;
  };
  const submitSurveyKeywordAuthoring = async ({api,payload,onSaved=()=>{}}) => {
    const {institution_id,...body}=payload;
    const result=await api(`/api/uic/institutions/${encodeURIComponent(institution_id)}/survey-keywords`,{method:'POST',body});
    const refresh_errors=await readAfterSave(onSaved,{kind:'survey',targetInstitutionId:institution_id});
    return {result,message:`测绘关键词已保存；新增 ${Number(result.created_count)||0} 条，复用 ${Number(result.reused_count)||0} 条`,refresh_errors};
  };
  const buildKeywordPayload = ({institutionIds, moduleCode, keywordKind = 'monitor', prefixes = '', cores = '', suffixes = ''}) => {
    const institution_id = oneInstitution(institutionIds);
    const module_code = String(moduleCode || '').trim();
    if (!module_code) throw new Error('请选择服务模块');
    const coreValues = normalizeLines(cores);
    if (!coreValues.length) throw new Error('请至少填写一个核心关键字');
    generateCombinations(prefixes, coreValues, suffixes);
    return {institution_id, module_code, keyword_kind:String(keywordKind || 'monitor'), prefixes:normalizeLines(prefixes), cores:coreValues, suffixes:normalizeLines(suffixes)};
  };
  const quote = value => `"${String(value || '').replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
  const formatPrefix = value => {
    const clean = String(value || '');
    return clean && /^[A-Za-z]+$/.test(clean) ? `${clean} ` : clean;
  };
  const composeSurveyExpression = (platform, conditions) => {
    const cleanPlatform = String(platform || '').trim().toLowerCase();
    const rows = (conditions || []).filter(item => String(item?.value || '').trim());
    if (!rows.length) throw new Error('请至少填写一个测绘条件');
    if (cleanPlatform === 'es') {
      if (rows.length !== 1) throw new Error('ES 一次只能保存一条原始查询内容');
      return String(rows[0].value).trim();
    }
    return rows.map((row, index) => {
      const field = String(row.field || '').trim();
      const operator = String(row.operator || '').trim();
      if (!field || !operator) throw new Error('测绘条件缺少字段或运算符');
      const prefix = formatPrefix(row.prefix);
      const suffix = String(row.suffix || '');
      const values = row.literal ? [String(row.value).trim()] : String(row.value).split(/[,，]/).map(value => value.trim()).filter(Boolean);
      const terms = values.map(value => {
        if (operator.toUpperCase() === 'NOT') return `NOT ${field}:${quote(value)}`;
        if (/^:[<>]=?$/.test(operator)) return `${field}${operator}${String(value).trim()}`;
        if (operator === ':') return `${field}:${quote(value)}`;
        return `${field}${operator}${quote(value)}`;
      });
      const body = terms.length === 1 ? terms[0] : `(${terms.join(['quake', 'urlscan'].includes(cleanPlatform) ? ' OR ' : ' || ')})`;
      const connector = index < rows.length - 1 ? String(row.connector || defaultConnector(cleanPlatform)) : '';
      return `${prefix}${body}${suffix}${connector ? ` ${connector}` : ''}`;
    }).join(' ');
  };
  const buildSurveyPayload = ({institutionIds, platform, conditions}) => ({
    institution_id:oneInstitution(institutionIds),
    platform:String(platform || '').trim().toLowerCase(),
    conditions:(conditions || []).map((row, index, rows) => ({...row, prefix:row.prefix || '', suffix:row.suffix || '', connector:index < rows.length - 1 ? (row.connector || defaultConnector(platform)) : ''})),
  });
  const submitSurveyAuthoring = async ({
    api,
    payload,
    institutionName = '',
    submitMode = 'join-task',
    onCreated = () => {},
    onSaved = () => {},
    onCreatedOnly,
  }) => {
    const institutionTarget = payload.institution_id;
    const result = await api(`/api/uic/institutions/${encodeURIComponent(institutionTarget)}/survey-query-builder`, {
      method:'POST',
      body:{platform:payload.platform, conditions:payload.conditions},
    });
    let refresh_errors=[];
    if (submitMode === 'join-task') {
      await onCreated({kind:'survey', item:result.query, targetInstitutionId:payload.institution_id});
    } else {
      if(onCreatedOnly)await onCreatedOnly({items:[result.query].filter(Boolean),targetInstitutionId:institutionTarget});
      refresh_errors=await readAfterSave(onSaved,{kind:'survey',targetInstitutionId:institutionTarget});
    }
    return {result, refresh_errors, message:submitMode === 'join-task' ? '测绘语句已创建并加入任务' : '测绘语句已创建'};
  };
  const filterSurveyKeywordRows = (rows, query) => {
    const terms = String(query || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) return rows;
    return rows.filter(row => {
      const haystack = [
        row.institution_name, row.institution_id, row.platform, row.keyword, row.field_type,
        row.enabled ? '启用 enabled' : '停用 disabled',
      ].map(value => String(value || '').toLowerCase()).join(' ');
      return terms.every(term => haystack.includes(term));
    });
  };
  const initialSurveyKeywordSearch = (scope, institutionName) =>
    scope === 'current' ? String(institutionName || '').trim() : '';
  const escapeHtml = value => String(value ?? '').replace(/[&<>"]/g, character => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[character]));
  const taskInstitutionOptionLabel = item => globalThis.UICTaskPage?.taskInstitutionLabel?.(item)
    || String(item?.org_name || item?.name || item?.institution_name || '机构').trim();

  function createController({api, pageDocument = document, entryHost = pageDocument, standalone = false, surveyForTask = false, onSurveyCreatedOnly, writableModules = [], getKeywordModuleCode = () => activeModuleCode, isCurrent = () => true, toast = () => {}, getInstitutions = () => [], getSelectedInstitutionIds = () => [], activeModuleCode = '', activeModuleName = '', onCreated = () => {}, onCreatedBatch, onSaved = () => {}}) {
    const keywordButton = entryHost?.querySelector('[data-create-keyword-group]');
    const surveyButton = entryHost?.querySelector('[data-create-survey-query]');
    const surveyKeywordButton = entryHost?.querySelector('[data-create-survey-keyword]');
    if (entryHost && !keywordButton && !surveyButton && !surveyKeywordButton) return null;
    const ownerToken = globalThis.sessionStorage?.getItem('uic_token');
    const route = () => {const location=pageDocument.defaultView?.location;return location?`${location.pathname||''}${location.search||''}${location.hash||''}`:null;};
    const ownerRoute=route();
    const current=()=>isCurrent()&&ownerToken===globalThis.sessionStorage?.getItem('uic_token')&&ownerRoute===route();
    const requireCurrent=()=>{if(!current())throw new Error('登录或页面已变化，请重新打开创建窗口');};
    const saved = standalone ? async detail => {
      const shared=globalThis.UICSharedConfiguration;
      const outcomes=shared?await shared.publish({saved:true,changes:[{kind:detail.kind==='keyword'?'keyword_group':'survey_query',after:{institution_id:detail.targetInstitutionId}}]}):[];
      const errors=outcomes.flatMap(outcome=>outcome.status==='rejected'?[outcome.reason?.message||'页面刷新失败']:outcome.value?.refresh_error?[outcome.value.refresh_error]:[]);
      const local = await onSaved(detail);
      return {refresh_errors:[...errors,...(local?.refresh_errors || (local?.refresh_error?[local.refresh_error]:[]))]};
    } : onSaved;
    const selectedKeywordModule = () => standalone ? (writableModules.find(m=>m.module_code===getKeywordModuleCode())||writableModules[0])?.module_code||'' : activeModuleCode;
    const formModule = form => standalone ? String(form.module_code?.value||selectedKeywordModule()) : activeModuleCode;
    const institutionOptions = extraId => {
      const selected = new Set([...getSelectedInstitutionIds().map(String),String(extraId||'')]);
      return getInstitutions().filter(item => selected.has(String(item.institution_id))).map(item => `<option data-institution-name="${escapeHtml(item.org_name || item.name || '')}" value="${escapeHtml(item.institution_id)}">${escapeHtml(taskInstitutionOptionLabel(item))}</option>`).join('');
    };
    const institutionById = institutionId => getInstitutions().find(item => String(item.institution_id) === String(institutionId)) || null;
    const preferredId = () => getSelectedInstitutionIds().length === 1 ? getSelectedInstitutionIds()[0] : '';
    const dialogShell = (title, body, actions = '') => {
      const dialog = pageDocument.createElement('dialog'); dialog.className = 'dialog configuration-authoring-dialog';
      dialog.innerHTML = `<form method="dialog" class="dialog-card"><div class="config-title"><div><h3>${title}</h3><p class="hint">每次创建必须明确选择一个目标机构。</p></div><div class="button-row">${actions}<button class="icon-button" type="button" data-authoring-close>×</button></div></div>${body}</form>`;
      pageDocument.body.appendChild(dialog);
      dialog.querySelectorAll('[data-authoring-close]').forEach(button => button.onclick = () => dialog.close());
      dialog.addEventListener('close', () => dialog.remove());
      return dialog;
    };
    const readImportFile = async input => {
      const file = input.files?.[0];
      if (!file) return null;
      const extension = (file.name.split('.').pop() || 'json').toLowerCase();
      return {format:extension === 'csv' ? 'csv' : extension === 'txt' ? 'txt' : 'json', text:await file.text()};
    };
    const appendLines = (textarea, values) => {
      textarea.value = normalizeLines(`${textarea.value}\n${normalizeLines(values).join('\n')}`).join('\n');
      textarea.dispatchEvent(new Event('input', {bubbles:true}));
    };
    const libraryPostBody = ({view, form, scope, page = 1, filters = {}}) => ({
      view,page,page_size:20,
      current_institution_ids:form.institution_id.value ? [form.institution_id.value] : [],
      filters:{...(scope === 'current' && form.institution_id.value ? {institution_id:form.institution_id.value} : {}),...filters},
    });
    const canOperateViewerRow = (row, institutionId, moduleCode = activeModuleCode) => Boolean(
      current() && institutionId && row.institution_id === institutionId && row.module_code === moduleCode && row.can_write
    );
    const keywordViewerStatus = row => ({enabled:'启用',disabled:'停用',partial:'部分启用'}[row.status] || (row.enabled ? '启用' : '停用'));
    const canPickKeywordRow = (row, institutionId) => Boolean(current() && institutionId && (row.institution_enabled ?? true)
      && (row.status ? row.status !== 'disabled' : Boolean(row.raw_enabled ?? row.enabled)));
    const canPickSurveyRow = (row, institutionId) => canOperateViewerRow(row,institutionId)
      && row.enabled && row.supports_survey_tasks !== false;
    const viewerPager = data => `<div class="button-row"><span class="hint">共 ${Number(data.total)||0} 条，第 ${Number(data.page)||1} / ${Number(data.total_pages)||1} 页</span><button class="button secondary small" type="button" data-view-page-prev ${(Number(data.page)||1)<=1?'disabled':''}>上一页</button><button class="button secondary small" type="button" data-view-page-next ${(Number(data.page)||1)>=(Number(data.total_pages)||1)?'disabled':''}>下一页</button>${pageJump().renderJump({page:Number(data.page)||1,pages:Number(data.total_pages)||1,label:'配置查看'})}</div>`;
    const bindViewerPager = (host,data,load,onError) => {
      pageJump().bindJump(host,{onJump:load,onError:error=>toast(error.message,true)});
      host.querySelector('[data-view-page-prev]').onclick=()=>load(Math.max(1,(Number(data.page)||1)-1)).catch(onError);
      host.querySelector('[data-view-page-next]').onclick=()=>load(Math.min(Number(data.total_pages)||1,(Number(data.page)||1)+1)).catch(onError);
    };
    const openSurveyViewer = async ({form, scope}) => {
      if(!current())return;
      const institutionId=String(form.institution_id.value||'');
      const dialog = pageDocument.createElement('dialog'); dialog.className = 'dialog configuration-authoring-dialog';
      dialog.innerHTML = `<section class="dialog-card"><div class="config-title"><div><h3>${scope==='current'?'查看当前机构测绘语句':'查看所有测绘语句'}</h3><p class="hint">当前机构、当前服务模块优先展示；其他机构或模块的记录只读。</p></div><button class="icon-button" type="button" data-survey-view-close>×</button></div><div class="button-row"><input class="input" data-survey-view-search placeholder="搜索语句或机构"><button class="button secondary" type="button" data-survey-view-query>查询</button></div><div data-survey-view-body class="table-wrap"><div class="picker-message">正在加载…</div></div><div class="button-row dialog-actions"><button class="button" type="button" data-add-survey-query>加入任务</button></div></section>`;
      pageDocument.body.appendChild(dialog);
      const body=dialog.querySelector('[data-survey-view-body]');
      let rows=[], loadVersion=0;
      const onError=error=>{if(!current())return;body.innerHTML='<div class="picker-message">查询失败，请重试</div>';toast(error.message,true);};
      const load=async(page=1)=>{
        const version=++loadVersion;
        const requestBody=libraryPostBody({view:'complete',form,scope,page,filters:{preferred_module_code:activeModuleCode,query:dialog.querySelector('[data-survey-view-search]').value.trim()}});
        const data=await api('/api/uic/configuration-library/surveys',{method:'POST',body:requestBody});
        if(version!==loadVersion||!current())return;
        rows=data.items||[];
        body.innerHTML=`<table class="table"><thead><tr><th></th><th>机构</th><th>服务模块</th><th>平台</th><th>完整语句</th><th>来源</th><th>状态</th><th>操作</th></tr></thead><tbody>${rows.length?rows.map(row=>`<tr><td><input type="checkbox" data-survey-view-pick data-query-id="${escapeHtml(row.survey_query_id)}" ${canPickSurveyRow(row,institutionId)?'':'disabled'}></td><td>${escapeHtml(row.institution_name||row.institution_id||'—')}</td><td>${escapeHtml(row.module_name||row.module_code||'—')}</td><td>${escapeHtml(surveyPlatforms.label(row.platform)||'—')}</td><td>${escapeHtml(row.query||'—')}</td><td>${escapeHtml(row.source_label||'—')}</td><td>${row.enabled?'启用':'停用'}</td><td>${canOperateViewerRow(row,institutionId)?`<button class="button secondary small" type="button" data-toggle-survey="${escapeHtml(row.survey_query_id)}" data-next-enabled="${row.enabled?'false':'true'}">${row.enabled?'停用':'启用'}</button>`:'<span class="muted">只读</span>'}</td></tr>`).join(''):'<tr><td colspan="8" class="empty">暂无测绘语句</td></tr>'}</tbody></table>${viewerPager(data)}`;
        body.querySelectorAll('[data-toggle-survey]').forEach(button=>button.onclick=async()=>{
          const row=rows.find(item=>String(item.survey_query_id)===button.dataset.toggleSurvey);
          if(!row||!canOperateViewerRow(row,institutionId))return toast('其他机构或模块的记录只读',true);
          try { await api(`/api/uic/survey-queries/${encodeURIComponent(row.survey_query_id)}`,{method:'PATCH',body:{enabled:!row.enabled}});await load(data.page||1); } catch(error) {onError(error);}
        });
        bindViewerPager(body,data,load,onError);
      };
      dialog.querySelector('[data-survey-view-close]').onclick=()=>dialog.close();
      dialog.querySelector('[data-survey-view-query]').onclick=()=>load().catch(onError);
      dialog.querySelector('[data-survey-view-search]').onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();load().catch(onError);}};
      dialog.querySelector('[data-add-survey-query]').onclick=()=>{
        const picks=Array.from(dialog.querySelectorAll('[data-survey-view-pick]:checked')).map(input=>rows.find(row=>String(row.survey_query_id)===input.dataset.queryId)).filter(row=>row&&canPickSurveyRow(row,institutionId));
        if(!picks.length)return toast('请先选择当前机构、当前模块的启用测绘语句',true);
        picks.forEach(row=>onCreated({kind:'survey',item:row,targetInstitutionId:institutionId}));dialog.close();
      };
      dialog.addEventListener('close',()=>dialog.remove());
      dialog.showModal();await load().catch(onError);
    };
    const openKeywordViewer = async ({form, scope, copyField='', targetTypes, onCopy, onEdited, onInsert, isTargetCurrent=()=>true}) => {
      if(!current())return;
      const institutionId=String(form.institution_id.value||''),moduleCode=formModule(form);
      const reference=Boolean(copyField||onInsert);
      const labels={...SURVEY_KEYWORD_TYPES,official_domains:'官方域名',official_icp_names:'备案主体',...targetTypes};
      const copyLabel=labels[copyField]||copyField;
      const destination=targetTypes?'<label>引用到 <select class="select" data-keyword-copy-target>'+
        Object.entries(targetTypes).map(([code,label])=>'<option value="'+escapeHtml(code)+'">'+escapeHtml(label)+'</option>').join('')+'</select></label>':'';
      const dialog=pageDocument.createElement('dialog');dialog.className='dialog configuration-authoring-dialog';
      dialog.innerHTML=`<section class="dialog-card"><div class="config-title"><div><h3>${reference?(targetTypes||onInsert?'查看当前机构关键字':`引用其他关键词 · ${escapeHtml(copyLabel)}`):scope==='current'?'查看当前机构关键词':'查看所有关键词'}</h3><p class="hint">${reference?'选择当前机构的启用关键词进行引用。':'当前机构、当前模块优先展示；其他机构和模块的启用词也可复制使用。'}</p></div><button class="icon-button" type="button" data-keyword-view-close aria-label="关闭关键词库">×</button></div><p class="keyword-picker-error" role="alert" data-keyword-picker-error hidden></p><div class="button-row">${destination}${reference?'':`<label>\u6765\u6e90\u6a21\u5757 <select class="select" data-keyword-source-module><option value="">\u5168\u90e8\u6a21\u5757</option></select></label><label>\u6765\u6e90\u5b57\u6bb5\u7c7b\u578b <select class="select" data-keyword-source-type></select></label>`}<input class="input" data-keyword-view-search placeholder="${reference?'搜索当前机构关键词':'搜索关键词或机构'}"><button class="button secondary" type="button" data-keyword-view-query>查询</button></div><div data-keyword-view-body class="table-wrap"><div class="picker-message">正在加载…</div></div><div class="button-row dialog-actions">${reference?`<button class="button" type="button" data-copy-keyword-confirm>${targetTypes||onInsert?'引用所选关键词':'引用到 '+escapeHtml(copyLabel)}</button>`:'<button class="button secondary" type="button" data-add-keyword-target="prefixes">加入前缀</button><button class="button" type="button" data-add-keyword-target="cores">加入核心</button><button class="button secondary" type="button" data-add-keyword-target="suffixes">加入后缀</button>'}</div></section>`;
      pageDocument.body.appendChild(dialog);
      const body=dialog.querySelector('[data-keyword-view-body]');
      const errorBox=dialog.querySelector('[data-keyword-picker-error]');
      const setError=message=>{
        errorBox.textContent=message;
        errorBox.hidden=!message;
        if(message)errorBox.scrollIntoView?.({block:'nearest'});
      };
      let rows=[],loadVersion=0,closed=false,saving=false,rendered=false;
      const viewerCurrent=()=>!closed&&current()&&isTargetCurrent()&&(!form.copy_target_current||form.copy_target_current())&&String(form.institution_id.value||'')===institutionId&&formModule(form)===moduleCode;
      const checkedRows=new Map();
      const eligible=row=>(!reference||row.institution_id===institutionId)&&canPickKeywordRow(row,institutionId);
      const editable=row=>reference&&row.institution_id===institutionId&&row.can_write;
      const editSource=row=>({kind:row._copy_kind,id:row._copy_source_id,value:row.core_text||row.keyword,
        coreKey:row.core_key,revision:row.revision});
      const onError=error=>{
        if(!viewerCurrent())return;
        if(!rendered)body.innerHTML='<div class="picker-message">加载失败，请点击“查询”重试。</div>';
        setError(error.message||'操作失败，请重试');
      };
      const targetSelect=dialog.querySelector('[data-keyword-copy-target]');
      if(targetSelect)targetSelect.value=copyField;
      const moduleSelect=dialog.querySelector('[data-keyword-source-module]'),typeSelect=dialog.querySelector('[data-keyword-source-type]');
      let typeLabels={...SURVEY_KEYWORD_TYPES};
      const syncSourceTypes=()=>{
        const selected=typeSelect.value;
        const applicable=!moduleSelect.disabled&&(!moduleSelect.value||moduleSelect.value==='phishing_website');
        const labels={ordinary:'普通关键词'};
        typeSelect.innerHTML='<option value="">\u5168\u90e8\u7c7b\u578b</option>'+Object.entries(labels).map(([code,label])=>`<option value="${escapeHtml(code)}">${escapeHtml(label)}</option>`).join('');
        typeSelect.disabled=!applicable;typeSelect.value=applicable&&Object.hasOwn(labels,selected)?selected:'';
      };
      if(!reference)syncSourceTypes();
      const load=async(page=1)=>{
        if(!viewerCurrent()||saving)return;
        setError('');
        const version=++loadVersion;
        const query=dialog.querySelector('[data-keyword-view-search]').value.trim();
        let data;
        try {
          if (reference) {
            data=await api('/api/uic/institutions/'+encodeURIComponent(institutionId)+'/keyword-reference',
              {method:'POST',body:{query,page}});
          } else {
            const requestBody=libraryPostBody({view:'core',form,scope,page,filters:{
              preferred_module_code:moduleCode,module_code:moduleSelect.value,field_type:typeSelect.value,query}});
            data=await api('/api/uic/configuration-library/keywords',{method:'POST',body:requestBody});
          }
        } catch(error){if(version===loadVersion&&viewerCurrent())throw error;return;}
        if(version!==loadVersion||!viewerCurrent())return;
        rows=(data.items||[]).filter(row=>!reference||row.institution_id===institutionId).map(row=>{
          if(reference)return {...row,_copy_kind:row.reference_kind,_copy_source_id:String(row.reference_id),
            _copy_id:row.reference_kind+':'+row.reference_id};
          return {...row,_copy_id:String(row.keyword_group_id)};
        });
        if(reference)for(const row of rows){
          if(checkedRows.has(row._copy_id)){
            if(eligible(row))checkedRows.set(row._copy_id,row);
            else checkedRows.delete(row._copy_id);
          }
        }
        body.innerHTML=`<table class="table"><thead><tr><th></th><th>关键词</th>${reference?'':'<th>机构</th><th>服务模块</th>'}<th>类型</th><th>状态</th><th>操作</th></tr></thead><tbody>${rows.length?rows.map(row=>`<tr><td><input type="checkbox" data-keyword-view-pick data-group-id="${escapeHtml(row._copy_id)}" ${checkedRows.has(row._copy_id)?'checked':''} ${eligible(row)?'':'disabled'}></td><td>${escapeHtml(row.core_text||row.keyword||'—')}</td>${reference?'':`<td>${escapeHtml(row.institution_name||row.institution_id||'—')}</td><td>${escapeHtml(row.module_name||row.module_code||'钓鱼网站')}</td>`}<td>${escapeHtml(row.field_type_label||typeLabels[row.field_type]||row.field_type||(row.keyword_kind==='exclude'?'排除词':'监控词'))}</td><td>${keywordViewerStatus(row)}</td><td>${editable(row)?`<button class="button secondary small" type="button" data-edit-copy-keyword="${escapeHtml(row._copy_id)}">编辑</button>`:row.can_write?'可维护':`<span class="muted">${eligible(row)?'可使用 · ':''}原词只读</span>`}</td></tr>`).join(''):`<tr><td colspan="${reference?5:7}" class="empty">暂无关键词</td></tr>`}</tbody></table>${viewerPager(data)}`;
        body.querySelectorAll('[data-edit-copy-keyword]').forEach(button=>button.onclick=()=>{
          const row=rows.find(item=>item._copy_id===button.dataset.editCopyKeyword);
          if(!row||!editable(row)||!viewerCurrent())return;
          openSharedKeywordAuthoring(institutionId,{edit:editSource(row),isTargetCurrent:viewerCurrent,afterSaved:async edited=>{
            const result=await onEdited?.(edited);
            try {await load(data.page||1);} catch(error){onError(error);}
            return result;
          }});
        });
        body.querySelectorAll('[data-keyword-view-pick]').forEach(input=>input.onchange=()=>{
          setError('');
          if(!reference)return;
          const row=rows.find(item=>item._copy_id===input.dataset.groupId);
          if(input.checked&&row&&eligible(row))checkedRows.set(row._copy_id,row);
          else checkedRows.delete(input.dataset.groupId);
        });
        bindViewerPager(body,data,load,onError);
        rendered=true;
      };
      const picks=()=>reference?[...checkedRows.values()]:Array.from(dialog.querySelectorAll('[data-keyword-view-pick]:checked')).map(input=>rows.find(row=>row._copy_id===input.dataset.groupId)).filter(row=>row&&eligible(row));
      dialog.querySelector('[data-keyword-view-close]').onclick=()=>dialog.close();
      dialog.querySelector('[data-keyword-view-query]').onclick=()=>load().catch(onError);
      dialog.querySelector('[data-keyword-view-search]').onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();load().catch(onError);}};
      const filterChanged=()=>{if(!viewerCurrent()||saving)return;++loadVersion;rows=[];rendered=false;body.innerHTML='<div class="picker-message">\u6b63\u5728\u52a0\u8f7d\u2026</div>';return load().catch(onError);};
      if(!reference){
        moduleSelect.onchange=()=>{syncSourceTypes();return filterChanged();};
        typeSelect.onchange=filterChanged;
      }
      if(reference)dialog.querySelector('[data-copy-keyword-confirm]').onclick=async()=>{
        if(!viewerCurrent()||saving)return;
        const selected=picks();
        if(!selected.length){setError('请先勾选要引用的启用关键词');return;}
        setError('');
        saving=true;const button=dialog.querySelector('[data-copy-keyword-confirm]');button.disabled=true;
        try{
          const values=selected.map(row=>row.core_text||row.keyword);
          if(onInsert){
            await onInsert(values);
            if(!closed)dialog.close();
          }else{
            const fieldType=targetSelect?.value||copyField;
            await onCopy(selected.map(row=>({kind:row._copy_kind,id:row._copy_source_id,field_type:fieldType})),{isCurrent:viewerCurrent,values});
          }
          if(viewerCurrent())dialog.close();
        }
        catch(error){onError(error);}finally{saving=false;if(viewerCurrent())button.disabled=false;}
      };
      else ['prefixes','cores','suffixes'].forEach(target=>dialog.querySelector(`[data-add-keyword-target="${target}"]`).onclick=()=>{
        if(!viewerCurrent())return;
        const values=picks().map(row=>row.core_text||row.keyword);
        if(!values.length){setError('请先勾选要引用的启用关键词');return;}
        form.copy_mode=true;form.on_keyword_copy?.();
        appendLines(form[target],values);dialog.close();
      });
      dialog.addEventListener('close',()=>{closed=true;++loadVersion;dialog.remove();});
      dialog.showModal();
      if(reference){await load().catch(onError);return;}
      const catalogs=Promise.allSettled([api('/api/uic/service-definitions'),api('/api/uic/survey-keyword-types')]).then(results=>{
        if(!viewerCurrent())return;
        const [modules,types]=results;
        if(modules.status==='fulfilled'){
          const selected=moduleSelect.value;
          moduleSelect.innerHTML='<option value="">\u5168\u90e8\u6a21\u5757</option>'+(modules.value.modules||[]).map(row=>`<option value="${escapeHtml(row.module_code)}">${escapeHtml(row.display_name||row.module_code)}</option>`).join('');moduleSelect.value=selected;
        }
        if(types.status==='fulfilled')typeLabels={...typeLabels,...Object.fromEntries((types.value.types||[]).filter(row=>row.code&&row.label).map(row=>[row.code,row.label]))};
        syncSourceTypes();return filterChanged();
      });
      await load().catch(onError);await catalogs;
    };
    const openSharedKeywordAuthoring = (institutionId, {fieldType, edit, afterSaved, isTargetCurrent=()=>true}={}) => {
      const ordinaryTask = !edit && !fieldType && surveyForTask && activeModuleCode==='phishing_website';
      const title = edit ? '编辑关键词' : fieldType ? '新增测绘关键词' : ordinaryTask ? '新增普通关键词' : '新增机构核心关键字';
      const types = {...SURVEY_KEYWORD_TYPES};
      if(fieldType?.startsWith('custom_'))types[fieldType]=fieldType;
      Object.assign(types,{official_domain:'官方域名（排除）',official_icp_name:'备案主体（排除）'});
      const typeOptions = () => Object.entries(types).map(([code,label])=>
        '<option value="'+escapeHtml(code)+'">'+escapeHtml(label)+'</option>').join('')+
        '<option value="custom">＋ 自定义类型</option>';
      const typeSelect = fieldType && !edit
        ? '<label class="field"><span>关键词类型</span><select class="select" name="survey_field_type">'+typeOptions()+'</select></label>'+
          '<label class="field" data-custom-type-name hidden><span>自定义类型名称</span><input class="input" name="custom_type_name" maxlength="64"></label>'
        : '';
      const wordInput = edit
        ? '<label class="field"><span>关键词</span><input class="input" name="cores" maxlength="480" required value="'+escapeHtml(edit.value)+'"></label>'
        : '<label class="field"><span>关键词（每行一个）</span><textarea class="input" name="cores" rows="6" required></textarea></label>';
      const dialog = dialogShell(title, (ordinaryTask?'<p class="hint">'+ORDINARY_SEARCH_NOTICE+'</p>':'')+typeSelect+wordInput+'<p role="alert" data-authoring-error></p><div class="button-row"><button type="button" class="button secondary" data-authoring-close>取消</button><button type="submit" class="button">保存</button></div>');
      dialog.querySelector('.config-title .hint').textContent = '所属机构：'+(institutionById(institutionId)?.name||institutionById(institutionId)?.org_name||institutionId);
      const form = dialog.querySelector('form');
      const submit = form.querySelector('[type="submit"]');
      const message = dialog.querySelector('[data-authoring-error]');
      const closeButtons = dialog.querySelectorAll('[data-authoring-close]');
      const typeInput = form.elements.namedItem('survey_field_type');
      const active = () => current() && isTargetCurrent() && dialog.open;
      const customName=form.elements.namedItem('custom_type_name');
      if(typeInput){
        const syncCustom=()=>{customName.required=typeInput.value==='custom';customName.closest('label').hidden=!customName.required;};
        typeInput.value=fieldType;typeInput.onchange=syncCustom;syncCustom();
        void api('/api/uic/survey-keyword-types').then(data=>{
          if(!active())return;
          const selected=typeInput.value;
          (data.types||[]).forEach(row=>{types[row.code]=row.label;});
          typeInput.innerHTML=typeOptions();typeInput.value=selected;syncCustom();
        }).catch(error=>{if(active())message.textContent=error.message;});
      }
      dialog.addEventListener('cancel', event => { if (submit.disabled) event.preventDefault(); });
      dialog.showModal();
      form.onsubmit = async event => {
        event.preventDefault();
        if (submit.disabled || !active()) return;
        const keywords = normalizeLines(form.elements.namedItem('cores').value);
        if (!keywords.length) {message.textContent='请输入关键词';return;}
        submit.disabled = true;
        closeButtons.forEach(button => { button.disabled = true; });
        message.textContent = '';
        try {
          const base = '/api/uic/institutions/'+encodeURIComponent(institutionId);
          let result;
          if (edit?.kind === 'institution_core') {
            result = await api(base+'/core-keywords/'+encodeURIComponent(edit.coreKey),{method:'PATCH',body:{keyword:keywords[0],revision:edit.revision}});
          } else if (edit) {
            const session = globalThis.UICSharedConfiguration.createSession({api,isCurrent:active});
            session.setDraft({operations:[{kind:edit.kind,action:'update',id:edit.id,institution_id:institutionId,
              values:edit.kind==='keyword_group'?{core:keywords[0]}:{keyword:keywords[0]}}]});
            result = await session.save();
          } else if (fieldType) {
            const type=typeInput.value;
            result = await api(base+'/survey-keywords',{method:'POST',body:{field_type:type,keywords,
              ...(type==='custom'?{custom_type_name:customName.value.trim()}:{})}});
          } else {
            result = await api(base+'/core-keywords',{method:'POST',body:{keywords}});
          }
          if (active()) {
            dialog.close();
            const refreshed = afterSaved ? await afterSaved(edit) : await onSaved?.();
            const refreshError = refreshed?.refresh_error || result?.refresh_errors?.[0];
            toast(refreshError ? '已保存，刷新失败：'+refreshError : '关键词已保存',Boolean(refreshError));
          }
        } catch (error) {
          message.textContent = error.message;
        } finally {
          submit.disabled = false;
          closeButtons.forEach(button => { button.disabled = false; });
        }
      };
      return dialog;
    };
    const openKeywordAuthoring = ({fieldType='ordinary',institutionId,afterSaved,isTargetCurrent=()=>true,sharedCoreKeywords=false}={}) => {
      if(!current()||!isTargetCurrent())return;
      if (sharedCoreKeywords) return openSharedKeywordAuthoring(institutionId);
      const moduleCode=fieldType==='ordinary'?selectedKeywordModule():'phishing_website';
      const syncNoticeText = keywordSyncNotice(moduleCode);
      const syncNotice = `<div class="picker-message" data-keyword-sync-notice ${syncNoticeText?'':'hidden'}>${escapeHtml(syncNoticeText)}</div>`;
      const dialog = dialogShell('创建组合关键字', `<div class="grid-2"><label class="field"><span>目标机构</span><select class="select" name="institution_id" required><option value="">请选择</option>${institutionOptions(institutionId)}</select></label><label class="field"><span>服务模块</span><select class="select" name="module_code" ${standalone?'':'disabled'}>${(standalone?writableModules:[{module_code:activeModuleCode,display_name:activeModuleName}]).map(m=>`<option value="${escapeHtml(m.module_code)}">${escapeHtml(m.display_name||m.module_code)}</option>`).join('')}</select></label><label class="field"><span>关键字类型</span><select class="select" name="keyword_kind"><option value="monitor">监控词</option><option value="exclude">排除词</option></select></label><label class="field" data-survey-type-field><span>测绘关键词类型</span><select class="select" name="survey_field_type"><option value="ordinary">普通关键词</option>${Object.entries(SURVEY_KEYWORD_TYPES).map(([code,label])=>`<option value="${code}">${label}</option>`).join('')}<option value="custom">＋ 自定义（新增关键词类型）</option></select></label></div><div class="survey-keyword-type-extra" data-survey-custom-field hidden><label class="field"><span>自定义类型名称</span><input class="input" name="custom_type_name" maxlength="64" placeholder="例如：品牌标识"></label><p class="hint">类型所有机构共用，关键词内容仅归当前目标机构。</p></div><div class="task-row-error" data-survey-types-error role="alert" hidden></div><button class="button secondary small" type="button" data-survey-types-retry hidden>重新加载类型</button><p class="hint" data-survey-type-notice hidden></p>${syncNotice}<div class="grid-3"><label class="field"><span>前缀（可选，一行一个）</span><textarea class="textarea" name="prefixes" rows="6"></textarea></label><label class="field"><span>核心（必填，一行一个）</span><textarea class="textarea" name="cores" rows="6" required></textarea></label><label class="field"><span>后缀（可选，一行一个）</span><textarea class="textarea" name="suffixes" rows="6"></textarea></label></div><input type="file" accept=".json,.txt,.csv,application/json,text/plain,text/csv" data-keyword-import-file hidden><div class="button-row"><button class="button secondary small" type="button" data-import-keywords="json">导入 JSON</button><button class="button secondary small" type="button" data-import-keywords="text">导入 TXT/CSV</button><button class="button secondary small" type="button" data-clear-keyword-parts>清空</button><span class="hint">JSON 优先：支持 prefixes / cores / suffixes。</span></div><label class="field"><span>组合预览</span><textarea class="textarea" name="preview" rows="5" readonly></textarea></label><div class="button-row dialog-actions"><button class="button secondary" type="button" data-authoring-close>取消</button>${standalone?'<button class="button" type="submit" data-keyword-submit-mode="create-only">保存配置</button>':'<button class="button secondary" type="button" data-keyword-submit-mode="create-only">创建但不加入任务</button><button class="button" type="submit" data-keyword-submit-mode="join-task">创建并加入任务</button>'}</div>`, `<button class="button secondary small" type="button" data-view-keywords="current">查看当前机构关键词</button><button class="button secondary small" type="button" data-view-keywords="all">查看所有关键词</button>`);
      const form = dialog.querySelector('form'); form.institution_id.value = institutionId||preferredId();
      const targetInstitutionId=String(institutionId||preferredId());let busy=false,catalogError='',catalogRequest=0;
      const active=()=>current()&&isTargetCurrent()&&dialog.isConnected!==false&&dialog.open!==false;
      form.copy_target_current=active;
      form.on_keyword_copy=()=>{const notice=dialog.querySelector('[data-keyword-sync-notice]');notice.textContent='已复制已有关键词，本次只在当前目标机构和模块保存，来源词保持独立。';notice.hidden=false;};
      if(standalone){form.module_code.value=moduleCode;}
      form.institution_id.disabled=standalone||Boolean(institutionId);
      const institutionSelect = form.institution_id;
      if(!standalone)institutionSelect.dataset.institution = '';
      if (globalThis.UICInstitutionSearch) globalThis.UICInstitutionSearch.bind(dialog);
      const joinButton = dialog.querySelector('[data-keyword-submit-mode="join-task"]');
      const updateJoinButton = () => {
        const reason = form.institution_id.value ? keywordJoinDisabledReason(institutionById(form.institution_id.value)) : '';
        if(joinButton){joinButton.disabled = busy||Boolean(reason);joinButton.title = reason;}
      };
      const typeSelect=form.survey_field_type;
      const typed=()=>formModule(form)==='phishing_website'&&typeSelect.value!=='ordinary';
      const syncType=()=>{
        const phishing=formModule(form)==='phishing_website';
        dialog.querySelector('[data-survey-type-field]').hidden=!phishing;
        if(!phishing)typeSelect.value='ordinary';
        const isTyped=typed(),custom=typeSelect.value==='custom'||typeSelect.value.startsWith('custom_');
        dialog.querySelector('[data-survey-custom-field]').hidden=!isTyped||typeSelect.value!=='custom';
        form.custom_type_name.required=isTyped&&typeSelect.value==='custom';
        form.keyword_kind.disabled=isTyped||busy;
        const ordinaryTask=phishing&&!isTyped&&surveyForTask;
        const notice=dialog.querySelector('[data-survey-type-notice]');notice.hidden=!isTyped&&!ordinaryTask;notice.textContent=ordinaryTask?ORDINARY_SEARCH_NOTICE:custom?CUSTOM_TYPE_NOTICE:'测绘关键词按当前类型保存；生成语句时按各平台能力选择，完整语句仍可手动编辑。';
        if(joinButton)joinButton.hidden=isTyped;
        const save=dialog.querySelector('[data-keyword-submit-mode="create-only"]');
        save.textContent=isTyped?'保存测绘关键词':standalone?'保存配置':'创建但不加入任务';
        save.classList?.toggle('secondary',!isTyped&&!standalone);
        dialog.querySelector('h3').textContent=isTyped?'新增测绘关键词':ordinaryTask?'新增普通关键词':'创建组合关键字';
      };
      if(fieldType.startsWith('custom_'))typeSelect.innerHTML+=`<option value="${escapeHtml(fieldType)}">正在加载自定义类型…</option>`;
      typeSelect.value=fieldType;syncType();
      typeSelect.onchange=()=>{syncType();updateJoinButton();};
      const loadTypes=async()=>{
        if(formModule(form)!=='phishing_website')return;const request=++catalogRequest;
        const errorBox=dialog.querySelector('[data-survey-types-error]'),retry=dialog.querySelector('[data-survey-types-retry]');
        try{const result=await api('/api/uic/survey-keyword-types');if(!active()||request!==catalogRequest)return;
          const selected=typeSelect.value,rows=Array.isArray(result.types)?result.types:[];
          typeSelect.innerHTML='<option value="ordinary">普通关键词</option>'+Object.entries(SURVEY_KEYWORD_TYPES).map(([code,label])=>`<option value="${code}">${label}</option>`).join('')+rows.filter(row=>row.custom).map(row=>`<option value="${escapeHtml(row.code)}">${escapeHtml(row.label)}（自定义）</option>`).join('')+'<option value="custom">＋ 自定义（新增关键词类型）</option>';
          typeSelect.value=selected;catalogError='';errorBox.hidden=true;retry.hidden=true;syncType();
        }catch(error){if(!active()||request!==catalogRequest)return;catalogError=error.message||'类型加载失败';errorBox.textContent='类型目录加载失败，请重试；已填写内容保留。';errorBox.hidden=false;retry.hidden=false;}
      };
      dialog.querySelector('[data-survey-types-retry]').onclick=loadTypes;
      const updatePreview = () => { try { form.preview.value = generateCombinations(form.prefixes.value, form.cores.value, form.suffixes.value).join('\n'); } catch (_) { form.preview.value = ''; } };
      form.querySelectorAll('textarea:not([readonly])').forEach(input => input.oninput = updatePreview);
      form.institution_id.onchange = updateJoinButton;
      if(standalone)form.module_code.onchange=()=>{++catalogRequest;syncType();if(formModule(form)==='phishing_website')void loadTypes();if(form.copy_mode)return form.on_keyword_copy();const text=keywordSyncNotice(formModule(form)),notice=dialog.querySelector('[data-keyword-sync-notice]');notice.innerHTML=escapeHtml(text);notice.hidden=!text;};
      dialog.querySelectorAll('[data-view-keywords]').forEach(button=>button.onclick=()=>openKeywordViewer({form, scope:button.dataset.viewKeywords}).catch(error=>toast(error.message,true)));
      dialog.querySelector('[data-clear-keyword-parts]').onclick=()=>{form.prefixes.value='';form.cores.value='';form.suffixes.value='';updatePreview();};
      dialog.querySelectorAll('[data-import-keywords]').forEach(button=>button.onclick=()=>{const input=dialog.querySelector('[data-keyword-import-file]');input.dataset.importMode=button.dataset.importKeywords;input.click();});
      dialog.querySelector('[data-keyword-import-file]').onchange=async event=>{const input=event.currentTarget,importMode=input.dataset.importMode;try{const fileData=await readImportFile(input);if(!fileData||!active())return;const parsed=parseKeywordImport(fileData.text,importMode==='json'?'json':fileData.format);appendLines(form.prefixes,parsed.prefixes);appendLines(form.cores,parsed.cores);appendLines(form.suffixes,parsed.suffixes);toast('关键字已导入');}catch(error){if(active())toast(`导入失败：${error.message}`,true);}finally{input.value='';}};
      const submitWithMode = async submitMode => {
        if(busy||!active())return;
        requireCurrent();
        if(institutionId&&String(form.institution_id.value)!==String(institutionId))throw new Error('目标机构已变化，请重新打开创建窗口');
        if(standalone){submitMode='create-only';if(String(form.institution_id.value)!==targetInstitutionId)throw new Error('目标机构已变化，请重新打开创建窗口');if(!writableModules.some(m=>m.module_code===formModule(form)))throw new Error('请选择可维护的服务模块');}
        if(typed())submitMode='create-only';
        if (submitMode === 'join-task') {
          const reason = keywordJoinDisabledReason(institutionById(form.institution_id.value));
          if (reason) throw new Error(reason);
        }
        const selectedModule=formModule(form);
        if(typed()&&catalogError)throw new Error('请先重新加载类型目录；已填写内容保留');
        const payload = typed()?buildSurveyKeywordPayload({institutionIds:[form.institution_id.value],fieldType:typeSelect.value,customTypeName:form.custom_type_name.value,prefixes:form.prefixes.value,cores:form.cores.value,suffixes:form.suffixes.value}):buildKeywordPayload({institutionIds:[form.institution_id.value], moduleCode:selectedModule, keywordKind:form.keyword_kind.value, prefixes:form.prefixes.value, cores:form.cores.value, suffixes:form.suffixes.value});
        if(form.copy_mode&&!typed())payload.copy_mode=true;
        const isTyped=typed();
        busy=true;form.querySelectorAll('button,input,textarea,select').forEach(input=>input.disabled=true);
        try {
          const guardedApi=(...args)=>{if(!active())throw new Error('登录或页面已变化，请重新打开创建窗口');return api(...args);};
          const notify=async detail=>{if(!standalone&&!active())return {refresh_errors:[]};return saved(detail);};
          const {message,refresh_errors} = isTyped?await submitSurveyKeywordAuthoring({api:guardedApi,payload,onSaved:notify}):await submitKeywordAuthoring({api:guardedApi, payload, submitMode, activeModuleCode:selectedModule, onCreated, onSaved:notify});
          if(active()&&afterSaved)refresh_errors.push(...await readAfterSave(afterSaved,{institutionId:payload.institution_id}));
          if(active()){toast(refresh_errors.length?message+'；部分页面未能刷新，请在错误提示处重新读取。':message,Boolean(refresh_errors.length));dialog.close();}
        } finally {
          busy=false;if(active()){form.querySelectorAll('button,input,textarea,select').forEach(input=>input.disabled=false);form.module_code.disabled=!standalone;form.institution_id.disabled=standalone||Boolean(institutionId);syncType();updateJoinButton();}
        }
      };
      if(!standalone)dialog.querySelector('[data-keyword-submit-mode="create-only"]').onclick = async () => {
        try { await submitWithMode('create-only'); } catch (error) { if(active())toast(error.message, true); }
      };
      form.onsubmit = async event => { event.preventDefault(); try {
        await submitWithMode(standalone?'create-only':'join-task');
      } catch (error) { if(active())toast(error.message, true); } };
      updateJoinButton();
      dialog.showModal();
      void loadTypes();
      return {dialog,form};
    };
    if(keywordButton)keywordButton.onclick=()=>openKeywordAuthoring();
    if(surveyKeywordButton)surveyKeywordButton.onclick=()=>openKeywordAuthoring({fieldType:'title'});
    const openSurveyAuthoring = ({allowedPlatforms,initialPlatform,onDraftQueries}={}) => {
      if(!current())return;
      if (activeModuleCode && activeModuleCode !== 'phishing_website') return toast('只有钓鱼网站支持测绘语句', true);
      if (globalThis.UICSurveyBatchEditor) {
        return globalThis.UICSurveyBatchEditor.open({
          api,pageDocument,toast,institutions:getInstitutions(),selectedInstitutionIds:getSelectedInstitutionIds(),
          allowedPlatforms,initialPlatform,onDraftQueries,standalone:standalone&&!surveyForTask,
          onCreated,onCreatedBatch,onCreatedOnly:onSurveyCreatedOnly,onSaved:saved,isCurrent:current,
          conditionHelpers:{composeSurveyExpression,fieldOptions,operatorOptions,connectorOptions,prefixOptions,suffixOptions,defaultSurveyCondition},
        });
      }
      const wizard = globalThis.UICSurveyQueryWizard;
      if (!wizard) return toast('测绘语句创建组件尚未加载，请刷新页面', true);
      wizard.openSurveyQueryWizard({
        api, pageDocument, toast,
        institutions:getInstitutions(),
        selectedInstitutionIds:getSelectedInstitutionIds(),
         conditionHelpers:{
          buildSurveyPayload, composeSurveyExpression, submitSurveyAuthoring,
          fieldOptions, connectorOptions, operatorOptions,
          prefixOptions, suffixOptions, defaultSurveyCondition,
         },
         onViewKeywords:({institutionId,onInsert,isCurrent:targetCurrent})=>openKeywordViewer({
           form:{institution_id:{value:institutionId},module_code:{value:'phishing_website'}},
           scope:'current',onInsert,isTargetCurrent:targetCurrent}),
         onCopyKeywords:({fieldType,targetTypes,institutionId,onSelect,onSaved,isCurrent:targetCurrent})=>openKeywordViewer({
           form:{institution_id:{value:institutionId},module_code:{value:'phishing_website'}},
           scope:'current',copyField:fieldType,targetTypes,onCopy:onSelect,onEdited:onSaved,isTargetCurrent:targetCurrent}),
         onAddKeyword:({fieldType,institutionId,onSaved,isCurrent})=>
           openSharedKeywordAuthoring(institutionId,{fieldType,afterSaved:onSaved,isTargetCurrent:isCurrent}),
         onEditKeyword:async({edit,institutionId,onSaved,isCurrent})=>{
           try {
             if (edit.kind==='institution_core') {
               const data=await api('/api/uic/institutions/'+encodeURIComponent(institutionId)+'/core-keywords');
               if(!isCurrent())return;
               const row=(data.items||[]).find(item=>item.binding_key===edit.id);
               if(!row||!data.can_write)throw new Error('词库记录不可编辑，请刷新来源后重试');
               edit={...edit,value:row.core_text,coreKey:row.core_key,revision:row.revision};
             }
             return openSharedKeywordAuthoring(institutionId,{edit,afterSaved:onSaved,isTargetCurrent:isCurrent});
           } catch(error) {if(isCurrent())toast(error.message,true);}
         },
         onCreated,onCreatedBatch,onCreatedOnly:onSurveyCreatedOnly,onSaved:saved,standalone:standalone&&!surveyForTask,autoJoin:surveyForTask,isCurrent:current,
      });
    };
    if(surveyButton)surveyButton.onclick=openSurveyAuthoring;
    return {keywordButton, surveyButton, surveyKeywordButton, openKeywordAuthoring, openKeywordViewer, openSurveyAuthoring, openSurveyViewer};
  }
  return {SURVEY_KEYWORD_TYPES, CUSTOM_TYPE_NOTICE, buildSurveyKeywordPayload, submitSurveyKeywordAuthoring, normalizeLines, parseKeywordImport, generateCombinations, buildKeywordPayload, KEYWORD_SYNC_MODULE_GROUPS, SOCIAL_SYNC_MODULES, resolveMirroredModuleCodes, keywordSyncNotice, shouldShowKeywordSyncNotice, pickTaskJoinGroup, groupWithCreatedCombinations, keywordSubmitSuccessMessage, canJoinKeywordTask, keywordJoinDisabledReason, submitKeywordAuthoring, SURVEY_PLATFORM_RULES, fieldOptions, connectorOptions, operatorOptions, prefixOptions, suffixOptions, defaultSurveyCondition, composeSurveyExpression, buildSurveyPayload, submitSurveyAuthoring, filterSurveyKeywordRows, initialSurveyKeywordSearch, taskInstitutionOptionLabel, createController};
});
