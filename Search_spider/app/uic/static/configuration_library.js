(function (root, factory) {
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.UICConfigurationLibrary = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});

  const pageJump = () => globalThis.UICConfigPagination || (typeof window !== 'undefined' && window.UICConfigPagination) || (typeof require === 'function' ? require('./config_pagination.js') : null);

  const PAGE_SIZE = 20;
  const escapeHtml = value => String(value ?? '').replace(/[&<>"]/g, character => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[character]));
  const CHANGE_TYPE_OPTIONS = [
    ['created', '新增'],
    ['updated', '更新'],
    ['enabled', '新启用'],
    ['disabled', '新停用'],
  ];
  const formatUnreadBreakdown = (unread, noun = '配置') => [
    ...CHANGE_TYPE_OPTIONS,
  ].filter(([key]) => Number(unread?.[key] || 0) > 0)
    .map(([key, label]) => `${label} ${Number(unread[key])} 个${noun}`).join(' · ');
  const unreadBadgeText = (unread, noun = '配置') => Number(unread?.total || 0) > 0 ? formatUnreadBreakdown(unread, noun) : '';
  const formatLibraryUnreadSummary = unread => [
    formatUnreadBreakdown(unread?.keyword, '关键字'),
    formatUnreadBreakdown(unread?.survey, '测绘语句'),
  ].filter(Boolean).join('；');
  const formatChangeTypeOptionLabel = (value, unread = {}) => {
    const option = CHANGE_TYPE_OPTIONS.find(([key]) => key === value);
    if (!option) return '全部变更';
    const count = Number(unread?.[value] || 0);
    return count > 0 ? `● ${option[1]}（${count}）` : option[1];
  };
  const updateChangeTypeOptions = (select, unread = {}) => {
    if (!select) return;
    [...select.options].forEach(option => {
      if (option.value) option.textContent = formatChangeTypeOptionLabel(option.value, unread);
    });
  };
  const createLibraryState = () => ({
    activeKind: 'keyword',
    activeView: 'core',
    pages: {keyword:{core:1,complete:1}, survey:{core:1,complete:1}},
    unread: {keyword: {total: 0}, survey: {total: 0}},
  });
  const createPendingReadState = () => ({keyword: 0, survey: 0});
  const queuePendingRead = (pendingReads, kind, throughEventId) => {
    if (!pendingReads || !['keyword', 'survey'].includes(kind)) return;
    pendingReads[kind] = Math.max(Number(pendingReads[kind] || 0), Number(throughEventId || 0));
  };
  const buildLibraryPostBody = ({view = 'core', page = 1, currentInstitutionIds = [], allCurrentInstitutions = false, filters = {}} = {}) => ({
    view,
    page:Number(page),
    page_size:PAGE_SIZE,
    ...(allCurrentInstitutions ? {all_current_institutions:true} : {current_institution_ids:[...new Set((currentInstitutionIds || []).map(String).map(value => value.trim()).filter(Boolean))]}),
    filters:Object.fromEntries(Object.entries(filters || {}).map(([key,value])=>[key,String(value??'').trim()]).filter(([_key,value])=>value)),
  });
  const expandSelectableItems = (kind, view, items = []) => (items || []).flatMap(item => {
    if (view === 'complete') {
      if ((item.task_available ?? item.enabled) === false) return [];
      return kind === 'keyword' ? [{...item,combinations:[item]}] : [item];
    }
    const children = kind === 'keyword' ? (item.combinations || []) : (item.queries || []);
    return children.filter(child => (child.task_available ?? child.enabled) !== false).map(child => ({
      ...child,
      institution_id:item.institution_id,
      institution_name:item.institution_name,
      module_code:item.module_code,
      module_name:item.module_name,
      keyword_kind:child.keyword_kind || item.keyword_kind,
      ...(kind === 'keyword' ? {combinations:[child]} : {}),
    }));
  });
  const resolveSelectionTarget = (currentInstitutionIds, requested, sourceInstitutionId = '') => {
    const ids = [...new Set((currentInstitutionIds || []).map(String).map(value => value.trim()).filter(Boolean))];
    const selected = String(requested || '').trim();
    const source = String(sourceInstitutionId || '').trim();
    if (!source) throw new Error('配置缺少所属机构，无法加入任务');
    if (!ids.length) throw new Error('请先在当前任务中选择该配置所属机构');
    if (!ids.includes(source)) throw new Error('只能加入当前任务已选择机构自己的配置');
    if (selected && selected !== source) throw new Error('目标机构必须与配置所属机构一致');
    return source;
  };
  const displayThenMarkRead = async ({kind, response, render, markRead}) => {
    await render(response);
    await markRead(kind, Number(response.through_event_id || 0));
    return response;
  };
  const formatBeijingTime = value => {
    if (!value) return '—';
    const text = String(value);
    const normalized = /(?:Z|[+-]\d\d:?\d\d)$/.test(text) ? text : `${text.replace(' ', 'T')}Z`;
    const date = new Date(normalized);
    if (Number.isNaN(date.getTime())) return text.replace('T', ' ').slice(0, 19);
    return date.toLocaleString('zh-CN', {timeZone:'Asia/Shanghai', hour12:false});
  };
  const formatTime = formatBeijingTime;
  const changeTypeLabel = value => ({created:'新增',updated:'更新',enabled:'新启用',disabled:'新停用'}[value] || '—');
  const groupToggleActions = status => status === 'partial'
    ? [{label:'全部启用', enabled:true}, {label:'全部停用', enabled:false}]
    : [{label:status === 'disabled' ? '启用' : '停用', enabled:status === 'disabled'}];
  const normalizeFilterStatus = (_kind, status) => status === 'partial' ? '' : String(status || '');
  const configurationStatusText = (enabledCount, totalCount) => `${Number(enabledCount || 0)}/${Number(totalCount || 0)}`;
  const configurationStatusLabel = ({rawEnabled}) => rawEnabled ? '启用' : '停用';
  const configurationStatusClass = ({rawEnabled}) => rawEnabled ? 'enabled' : '';
  const libraryLoadErrorMessage = error => {
    const message = String(error?.message || error || '').trim();
    if (error?.name === 'AbortError' || /timeout|超时/i.test(message)) return '请求超时，请重试；如持续失败请检查后端服务状态。';
    if (Number(error?.status) === 401 || /AUTH_REQUIRED|登录|认证/.test(message)) return '登录已失效，请重新登录后重试。';
    if (/Failed to fetch|NetworkError|网络/.test(message)) return '网络连接失败，请检查当前网络或网关后重试。';
    return message || '配置库加载失败，请重试。';
  };
  const surveyEditConditions = item => {
    const conditions = Array.isArray(item?.generated_from?.conditions) ? item.generated_from.conditions : [];
    if (conditions.length) return conditions.map(condition => ({
      field:condition.field || condition.field_type || '',
      operator:condition.operator || '=',
      value:Array.isArray(condition.values) ? condition.values.join(',') : String(condition.value || ''),
      connector:condition.connector || '',
    }));
    return [{field:item?.platform === 'es' ? 'raw' : 'title', operator:item?.platform === 'es' ? '' : '=', value:'', connector:''}];
  };
  const prepareSelectionBatch = ({kind, items = [], currentInstitutionIds = [], selectedTarget = '', validate = () => {}} = {}) =>
    (items || []).map(item => {
      const detail = {
        kind,
        item,
        targetInstitutionId:resolveSelectionTarget(currentInstitutionIds, selectedTarget, item.institution_id),
      };
      validate(detail);
      return detail;
    });
  const applySelectionItems = async ({kind, view, items = [], currentInstitutionIds = [], callback = () => {}, validate = () => {}} = {}) => {
    const selectable = expandSelectableItems(kind, view, (items || []).filter(Boolean));
    const plan = prepareSelectionBatch({kind, items:selectable, currentInstitutionIds, selectedTarget:'', validate});
    for (const detail of plan) await callback(detail);
  };

  function createController({api, pageDocument = document, toast = () => {}, getCurrentInstitutionIds = () => [], areAllCurrentInstitutionsSelected = () => false, getInstitutionLabel = id => id, getInstitutions = () => [], getServiceModules = () => [], validateSelection = () => {}, onSelect = () => {}, onDeselect = () => {}}) {
    const shared=globalThis.UICSharedConfiguration;
    const state = createLibraryState();
    const pendingReads = createPendingReadState();
    let dialog = null;
    let latest = {keyword:{core:null,complete:null}, survey:{core:null,complete:null}};
    let requestGeneration = 0;
    const button = pageDocument.querySelector('[data-open-configuration-library]');
    if (!button) return null;

    const currentIds = () => [...new Set((getCurrentInstitutionIds() || []).map(String).filter(Boolean))];
    const renderBadges = () => {
      const main = button.querySelector('[data-library-main-badge]');
      const mainText = formatLibraryUnreadSummary(state.unread);
      main.textContent = mainText;
      main.title = mainText;
      main.hidden = !mainText;
      if (!dialog) return;
      for (const kind of ['keyword', 'survey']) {
        const badge = dialog.querySelector(`[data-library-tab-badge="${kind}"]`);
        const text = unreadBadgeText(state.unread[kind], kind === 'keyword' ? '关键字' : '测绘语句');
        badge.textContent = text;
        badge.title = text;
        badge.hidden = !text;
      }
      const detail = dialog.querySelector('[data-library-unread-detail]');
      if (detail) {
        detail.textContent = unreadBadgeText(state.unread[state.activeKind], state.activeKind === 'keyword' ? '关键字' : '测绘语句');
        detail.hidden = !detail.textContent;
      }
      updateChangeTypeOptions(dialog.querySelector('[name="change_type"]'), state.unread[state.activeKind]);
    };
    const refreshUnread = async () => {
      const unread = await api('/api/uic/configuration-unread');
      state.unread.keyword = unread.keyword || {total:0};
      state.unread.survey = unread.survey || {total:0};
      renderBadges();
    };
    const ensureDialog = () => {
      if (dialog) return dialog;
      dialog = pageDocument.createElement('dialog');
      dialog.className = 'dialog configuration-library-dialog';
      dialog.setAttribute('aria-labelledby', 'configurationLibraryTitle');
      dialog.innerHTML = `<section class="dialog-card configuration-library-card">
        <header class="config-title"><div><h3 id="configurationLibraryTitle">配置库</h3><p class="hint">查看所有机构的关键字与测绘语句；当前任务涉及的机构优先显示。</p></div><button class="icon-button" type="button" data-library-close aria-label="关闭">×</button></header>
        <div class="task-center-tabs configuration-library-tabs" role="tablist">
          <button class="tab active" type="button" data-library-tab="keyword">关键字 <span class="unread-badge" data-library-tab-badge="keyword" hidden></span></button>
          <button class="tab" type="button" data-library-tab="survey">测绘语句 <span class="unread-badge" data-library-tab-badge="survey" hidden></span></button>
        </div>
        <div class="task-center-tabs configuration-library-view-tabs" role="tablist" aria-label="配置层级">
          <button class="tab active" type="button" data-library-view="core">核心</button>
          <button class="tab" type="button" data-library-view="complete">完整</button>
        </div>
        <div class="configuration-library-notice" data-library-unread-detail></div>
        <form class="configuration-library-filters" data-library-filters>
          <input class="input" name="query" placeholder="搜索机构或配置内容">
          <select class="select" name="module_code" data-library-keyword-filter><option value="">全部服务模块</option>${getServiceModules().map(item => `<option value="${escapeHtml(item.module_code)}">${escapeHtml(item.display_name || item.module_code)}</option>`).join('')}</select>
          <select class="select" name="platform" data-library-survey-filter hidden><option value="">全部平台</option>${Object.entries(surveyPlatforms.labels).map(([value,label]) => `<option value="${value}">${label}</option>`).join('')}</select>
          <select class="select" name="status"><option value="">全部状态</option><option value="enabled">启用</option><option value="disabled">停用</option></select>
          <select class="select" name="change_type"><option value="">全部变更</option><option value="created">新增</option><option value="updated">更新</option><option value="enabled">新启用</option><option value="disabled">新停用</option></select>
          <button class="button secondary" type="submit">筛选</button>
        </form>
        <div data-library-content></div>
        <footer class="configuration-library-footer"><span data-library-page-summary></span><span data-library-jump></span><div class="button-row"><button class="button secondary small" type="button" data-library-prev>上一页</button><button class="button secondary small" type="button" data-library-next>下一页</button></div></footer>
      </section>`;
      pageDocument.body.appendChild(dialog);
      dialog.querySelector('[data-library-close]').onclick = () => dialog.close();
      dialog.addEventListener('close', async () => {
        for (const kind of ['keyword', 'survey']) {
          const throughEventId = Number(pendingReads[kind] || 0);
          if (throughEventId > 0) {
            pendingReads[kind] = 0;
            try { await markRead(kind, throughEventId); }
            catch (error) {
              if (error?.code === 'CONFIGURATION_FULL_REFRESH_REQUIRED') {
                await refreshUnread();
                state.activeKind = kind;
                dialog.querySelectorAll('[data-library-tab]').forEach(tab=>tab.classList.toggle('active',tab.dataset.libraryTab===kind));
                dialog.showModal();
                toast('配置记录已过期，正在重新读取最新内容。', true);
                await loadActive();
                return;
              } else { toast(error?.message || '配置阅读状态保存失败，请重试。', true); }
            }
          }
        }
      });
      dialog.querySelectorAll('[data-library-tab]').forEach(tab => tab.onclick = async () => {
        state.activeKind = tab.dataset.libraryTab;
        dialog.querySelectorAll('[data-library-tab]').forEach(item => item.classList.toggle('active', item === tab));
        dialog.querySelector('[data-library-keyword-filter]').hidden = state.activeKind !== 'keyword';
        dialog.querySelector('[data-library-survey-filter]').hidden = state.activeKind !== 'survey';
        const status = dialog.querySelector('[data-library-filters]').status;
        status.value = normalizeFilterStatus(state.activeKind, status.value);
        await loadActive();
      });
      dialog.querySelectorAll('[data-library-view]').forEach(tab => tab.onclick = async () => {
        state.activeView = tab.dataset.libraryView;
        dialog.querySelectorAll('[data-library-view]').forEach(item => item.classList.toggle('active', item === tab));
        await loadActive();
      });
      dialog.querySelector('[data-library-filters]').onsubmit = async event => {
        event.preventDefault();
        state.pages[state.activeKind][state.activeView] = 1;
        await loadActive();
      };
      dialog.querySelector('[data-library-prev]').onclick = async () => {
        state.pages[state.activeKind][state.activeView] = Math.max(1, state.pages[state.activeKind][state.activeView] - 1);
        await loadActive();
      };
      dialog.querySelector('[data-library-next]').onclick = async () => {
        state.pages[state.activeKind][state.activeView] += 1;
        await loadActive();
      };
      renderBadges();
      return dialog;
    };
    const filters = () => {
      const form = dialog.querySelector('[data-library-filters]');
      return {
        query:form.query.value,
        module_code:state.activeKind === 'keyword' ? form.module_code.value : '',
        platform:state.activeKind === 'survey' ? form.platform.value : '',
        status:normalizeFilterStatus(state.activeKind, form.status.value),
        change_type:form.change_type.value,
      };
    };
    const renderPage = async (kind, response) => {
      latest[kind][state.activeView] = response;
      const content = dialog.querySelector('[data-library-content]');
      const isKeyword = kind === 'keyword';
      const isCore = state.activeView === 'core';
      const rows = (response.items || []).map(item => {
        const pin = item.is_current_institution ? '<span class="tag blue">当前任务机构</span>' : '';
        if (isKeyword && isCore) {
          const details = (item.combinations || []).map(row => `<li><code>${escapeHtml(row.keyword)}</code><span>${escapeHtml(row.source_label||'—')}</span><span class="status ${configurationStatusClass({rawEnabled:row.raw_enabled})}">${configurationStatusLabel({rawEnabled:row.raw_enabled,effectiveEnabled:row.enabled})}</span>${item.can_write?`<button class="button secondary small" type="button" data-library-toggle-combination="${row.keyword_id}" data-target-enabled="${!row.raw_enabled}">${row.raw_enabled?'停用':'启用'}</button>`:''}</li>`).join('');
          const rawStatus = item.raw_enabled_count === 0 ? 'disabled' : item.raw_enabled_count === item.combination_count ? 'enabled' : 'partial';
          const groupActions = item.can_write ? groupToggleActions(rawStatus).map(action => `<button class="button secondary small" type="button" data-library-toggle="${escapeHtml(item.keyword_group_id)}" data-target-enabled="${action.enabled}">${action.label}</button>`).join('') : '';
          return `<tr><td>${pin}<strong>${escapeHtml(item.institution_name)}</strong></td><td>${escapeHtml(item.module_name)}</td><td><strong>${escapeHtml(item.core_text)}</strong><details><summary>${item.combination_count} 个完整组合</summary><ul class="configuration-combinations">${details}</ul></details></td><td>${escapeHtml(item.source_label||'—')}</td><td>${item.enabled_count}/${item.combination_count}</td><td data-library-updated-at>${escapeHtml(formatTime(item.updated_at))}</td><td><div class="button-row"><button class="button secondary small" type="button" data-library-select="${escapeHtml(item.keyword_group_id)}" ${item.task_available_count?'':'disabled'}>选择启用项</button>${item.can_write?`<button class="button secondary small" type="button" data-library-edit="${escapeHtml(item.keyword_group_id)}">编辑</button>`:''}${groupActions}</div></td></tr>`;
        }
        if (isKeyword) {
          const keywordActions = item.can_write?`<button class="button secondary small" type="button" data-library-toggle="${item.keyword_id}" data-target-enabled="${!item.raw_enabled}">${item.raw_enabled?'停用':'启用'}</button>`:'';
          return `<tr><td>${pin}<strong>${escapeHtml(item.institution_name)}</strong></td><td>${escapeHtml(item.module_name)}</td><td><code>${escapeHtml(item.keyword)}</code></td><td>${escapeHtml(item.source_label||'—')}</td><td><span class="status ${configurationStatusClass({rawEnabled:item.raw_enabled})}">${configurationStatusLabel({rawEnabled:item.raw_enabled,effectiveEnabled:item.enabled})}</span></td><td data-library-updated-at>${escapeHtml(formatTime(item.updated_at))}</td><td><div class="button-row"><button class="button secondary small" type="button" data-library-select="${item.keyword_id}" ${item.task_available?'':'disabled'}>选择</button>${keywordActions}</div></td></tr>`;
        }
        if (isCore) {
          const details = (item.queries || []).map(row=>`<li><code>${escapeHtml(surveyPlatforms.label(row.platform))} · ${escapeHtml(row.query)}</code><span>${escapeHtml(row.source_label||'—')}</span><span class="status ${configurationStatusClass({rawEnabled:row.raw_enabled})}">${configurationStatusLabel({rawEnabled:row.raw_enabled,effectiveEnabled:row.enabled})}</span>${item.can_write?`<button class="button secondary small" type="button" data-library-toggle="${row.survey_query_id}" data-target-enabled="${!row.raw_enabled}">${row.raw_enabled?'停用':'启用'}</button>`:''}</li>`).join('');
          return `<tr><td>${pin}<strong>${escapeHtml(item.institution_name)}</strong></td><td>${escapeHtml(item.field_type_label||item.field_type)}${item.custom_type?`<small class="cell-subtitle">自定义 · ${escapeHtml(item.read_only_reason)}</small>`:''}</td><td><strong>${escapeHtml(item.keyword)}</strong><details><summary>${item.association_count} 条完整语句</summary><ul class="configuration-combinations">${details}</ul></details></td><td>${escapeHtml(item.source_label||'—')}</td><td><span class="status ${configurationStatusClass({rawEnabled:item.raw_enabled})}">${configurationStatusLabel({rawEnabled:item.raw_enabled,effectiveEnabled:item.enabled})}</span></td><td data-library-updated-at>${escapeHtml(formatTime(item.updated_at))}</td><td><button class="button secondary small" type="button" data-library-select="${item.survey_keyword_id}" ${item.task_available?'':'disabled'}>选择启用项</button></td></tr>`;
        }
        return `<tr><td>${pin}<strong>${escapeHtml(item.institution_name)}</strong></td><td>${escapeHtml(surveyPlatforms.label(item.platform))}</td><td><code>${escapeHtml(item.query)}</code></td><td>${escapeHtml(item.source_label||'—')}</td><td><span class="status ${configurationStatusClass({rawEnabled:item.raw_enabled})}">${configurationStatusText(Number(item.raw_enabled), 1)}</span></td><td data-library-updated-at>${escapeHtml(formatTime(item.updated_at))}</td><td><div class="button-row"><button class="button secondary small" type="button" data-library-select="${item.survey_query_id}" ${item.task_available?'':'disabled'}>选择</button>${item.can_write?`<button class="button secondary small" type="button" data-library-edit-survey="${item.survey_query_id}">编辑</button>`:''}${item.can_write?`<button class="button secondary small" type="button" data-library-toggle="${item.survey_query_id}" data-target-enabled="${!item.raw_enabled}">${item.raw_enabled?'停用':'启用'}</button>`:''}</div></td></tr>`;
      }).map((html,index)=>{
        const item=response.items[index];if(!item.can_write)return html;
        const kind=isKeyword?(isCore?'keyword_group':'keyword'):(isCore?'survey_core':'survey_query');
        const id=item[isKeyword?(isCore?'keyword_group_id':'keyword_id'):(isCore?'survey_keyword_id':'survey_query_id')];
        const edit=(!isKeyword&&isCore)||(isKeyword&&!isCore)?`<button class="button secondary small" type="button" data-library-manage="${escapeHtml(id)}" data-kind="${kind}">编辑</button>`:'';
        return html.replace('</td></tr>',`${edit}<button class="button danger small" type="button" data-library-manage="${escapeHtml(id)}" data-kind="${kind}" data-action="delete">删除</button></td></tr>`);
      }).map((html,index)=>html.replaceAll('<button ',`<button data-library-row="${index}" `)).join('');
      const typeHeading = isKeyword ? '服务模块' : (isCore ? '字段类型' : '平台');
      const valueHeading = isKeyword ? (isCore ? '核心关键字' : '完整关键字') : (isCore ? '核心测绘关键字' : '完整语句');
      const tableClass = !isKeyword && !isCore ? ' configuration-library-table-survey-complete' : '';
      content.innerHTML = `<div class="table-wrap"><table class="table${tableClass}"><thead><tr><th>机构</th><th>${typeHeading}</th><th>${valueHeading}</th><th>来源</th><th>状态 <span class="status-help" tabindex="0" data-status-help>!</span><span class="status-help-popover" role="tooltip">状态示例：1/1 表示 1 个完整组合中 1 个启用；0/1 表示 1 个完整组合全部停用；2/3 表示 3 个完整组合中 2 个启用。停用配置不能加入任务。</span></th><th>更新时间</th><th>操作</th></tr></thead><tbody>${rows || '<tr><td colspan="7" class="empty">暂无符合条件的配置</td></tr>'}</tbody></table></div>`;
      content.querySelectorAll('[data-library-select]').forEach(select => select.onclick = async () => {
        try {
          const rowIndex=select.dataset.libraryRow;
          const item = rowIndex!==undefined?(response.items||[])[Number(rowIndex)]:(response.items || []).find(candidate => String(candidate.keyword_group_id || candidate.keyword_id || candidate.survey_keyword_id || candidate.survey_query_id) === select.dataset.librarySelect);
          await applySelectionItems({kind:state.activeKind,view:state.activeView,items:[item],currentInstitutionIds:currentIds(),callback:onSelect,validate:validateSelection});
          toast('已加入当前任务的启用配置');
        } catch (error) { toast(error.message, true); }
      });
      const coreKind=isKeyword?'keyword_group':'survey_core',completeKind=isKeyword?'keyword':'survey_query';
      const items=response.items||[];
      const findItem=(id,kind,rowIndex)=>{
        const key={keyword_group:'keyword_group_id',keyword:'keyword_id',survey_core:'survey_keyword_id',survey_query:'survey_query_id'}[kind];
        const parents=rowIndex!==undefined?[items[Number(rowIndex)]].filter(Boolean):items;
        const all=[...parents,...parents.flatMap(item=>item.combinations||item.queries||[])];
        return all.find(item=>String(item[key])===String(id));
      };
      const edit=(kind,id,action='update',values,rowIndex)=>{const item=findItem(id,kind,rowIndex);if(item)shared.open({api,pageDocument,toast,kind,item,action,values,coreOnly:true});};
      content.querySelectorAll('[data-library-toggle]').forEach(button=>button.onclick=()=>edit(isKeyword&&isCore?coreKind:completeKind,button.dataset.libraryToggle,'update',{enabled:button.dataset.targetEnabled==='true'},button.dataset.libraryRow));
      content.querySelectorAll('[data-library-toggle-combination]').forEach(button=>button.onclick=()=>edit('keyword',button.dataset.libraryToggleCombination,'update',{enabled:button.dataset.targetEnabled==='true'},button.dataset.libraryRow));
      content.querySelectorAll('[data-library-edit]').forEach(button=>button.onclick=()=>edit(coreKind,button.dataset.libraryEdit,'update',undefined,button.dataset.libraryRow));
      content.querySelectorAll('[data-library-edit-survey]').forEach(button=>button.onclick=()=>edit('survey_query',button.dataset.libraryEditSurvey,'update',undefined,button.dataset.libraryRow));
      content.querySelectorAll('[data-library-manage]').forEach(button=>button.onclick=()=>edit(button.dataset.kind,button.dataset.libraryManage,button.dataset.action||'update',undefined,button.dataset.libraryRow));
      dialog.querySelector('[data-library-page-summary]').textContent = `共 ${response.total} 条，第 ${response.page} / ${response.total_pages} 页`;
      const jumpHost=dialog.querySelector('[data-library-jump]');
      jumpHost.innerHTML=pageJump().renderJump({page:response.page,pages:response.total_pages,label:'配置库'});
      pageJump().bindJump(jumpHost,{onJump:async number=>{state.pages[state.activeKind][state.activeView]=number;await loadActive();},onError:error=>toast(error.message,true)});
      dialog.querySelector('[data-library-prev]').disabled = Number(response.page) <= 1;
      dialog.querySelector('[data-library-next]').disabled = Number(response.page) >= Number(response.total_pages);
      const unreadDetail = dialog.querySelector('[data-library-unread-detail]');
      unreadDetail.textContent = unreadBadgeText(state.unread[kind], kind === 'keyword' ? '关键字' : '测绘语句');
      unreadDetail.hidden = !unreadDetail.textContent;
    };
    const markRead = async (kind, throughEventId) => {
      await api(`/api/uic/configuration-unread/${kind}/read`, {method:'POST', body:{through_event_id:throughEventId}});
      await refreshUnread();
    };
    const loadActive = async () => {
      const kind = state.activeKind;
      const view = state.activeView;
      const generation = ++requestGeneration, mutationGeneration=shared?.generation();
      const endpoint = kind === 'keyword' ? 'keywords' : 'surveys';
      const body = buildLibraryPostBody({view,page:state.pages[kind][view],currentInstitutionIds:currentIds(),allCurrentInstitutions:areAllCurrentInstitutionsSelected(),filters:filters()});
      const content = dialog.querySelector('[data-library-content]');
      content.innerHTML = '<div class="empty">正在加载配置库…</div>';
      try {
        const response = await api(`/api/uic/configuration-library/${endpoint}`,{method:'POST',body});
        if (generation !== requestGeneration || mutationGeneration!==shared?.generation() || !button.isConnected || kind !== state.activeKind || view !== state.activeView) return;
        await renderPage(kind, response);
        queuePendingRead(pendingReads, kind, Number(response.through_event_id || 0));
      } catch (error) {
        if (generation !== requestGeneration || mutationGeneration!==shared?.generation() || !button.isConnected || kind !== state.activeKind || view !== state.activeView) return;
        content.innerHTML = `<div class="task-mode-warning">加载失败：${escapeHtml(libraryLoadErrorMessage(error))} <button class="button secondary small" type="button" data-library-retry>重试</button></div>`;
        content.querySelector('[data-library-retry]').onclick = loadActive;return {refresh_error:error.message};
      }
    };
    button.onclick = async () => {
      ensureDialog();
      dialog.showModal();
      await loadActive();
    };
    shared?.subscribe('configuration-library',async()=>{++requestGeneration;latest={keyword:{core:null,complete:null},survey:{core:null,complete:null}};if(button.isConnected&&dialog?.open)return loadActive();});
    refreshUnread().catch(error => toast(error.message, true));
    return {state, refreshUnread, open:button.onclick, loadActive};
  }

  return {PAGE_SIZE, formatUnreadBreakdown, unreadBadgeText, formatLibraryUnreadSummary, formatChangeTypeOptionLabel, updateChangeTypeOptions, formatBeijingTime, createLibraryState, createPendingReadState, queuePendingRead, buildLibraryPostBody, expandSelectableItems, resolveSelectionTarget, displayThenMarkRead, groupToggleActions, normalizeFilterStatus, configurationStatusText, configurationStatusLabel, configurationStatusClass, libraryLoadErrorMessage, surveyEditConditions, prepareSelectionBatch, applySelectionItems, createController};
});
