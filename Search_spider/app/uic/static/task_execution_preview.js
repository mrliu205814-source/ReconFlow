(() => {
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});

  const pageJump = () => globalThis.UICConfigPagination || (typeof window !== 'undefined' && window.UICConfigPagination) || (typeof require === 'function' ? require('./config_pagination.js') : null);
  const list = value => Array.isArray(value) ? value : [];
  const text = value => String(value ?? '');
  const count = value => typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
  const metricFields = [
    ['selectedInstitutionCount', '已选机构', null],
    ['organizationCount', '实际执行机构', 'organization_count'],
    ['keywordCount', '关键字数（去重）', 'unique_keyword_count'],
    ['keywordExecutionCount', '关键字执行输入', 'keyword_execution_count'],
    ['surveyQueryCount', '测绘语句数（去重）', 'unique_survey_query_count'],
    ['surveyExecutionCount', '测绘执行输入', 'survey_query_execution_count'],
    ['primaryTaskCount', '一级子任务', 'primary_task_count'],
    ['secondaryTaskCount', '二级子任务', 'secondary_task_count'],
  ];
  const stateMessages = {
    idle: '等待生成执行预览',
    loading: '正在生成执行预览…',
    stale: '配置已变更，需更新执行预览',
    error: '执行预览生成失败，请重新生成',
    ready: '当前配置的执行概览',
  };
  const channelNames = {baidu:'百度', so360:'360 搜索', bing:'必应', google:'Google', sogou:'搜狗', ...surveyPlatforms.labels};
  function projectExecutionPreview({preview, selectedInstitutionCount, state = 'idle'} = {}) {
    const actualState = Object.hasOwn(stateMessages, state) ? state : 'idle';
    const summary = preview?.summary || {};
    return {
      state: actualState,
      metrics: actualState === 'ready' ? Object.fromEntries(metricFields.map(([name,, field]) => [name, count(field ? summary[field] : selectedInstitutionCount)])) : null,
      organizations: actualState === 'ready' ? list(preview?.resolved_request?.organization_tasks) : [],
      warnings: list(preview?.warnings).map(warning => typeof warning === 'string' ? warning : text(warning?.message || warning?.detail)).filter(Boolean),
    };
  }
  function renderExecutionPreview(container, options = {}) {
    if (!container?.ownerDocument) throw new Error('Execution preview requires a container with ownerDocument');
    const document = container.ownerDocument;
    const model = projectExecutionPreview(options);
    const make = (tag, className, value) => {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (value !== undefined) node.textContent = text(value);
      return node;
    };
    const add = (parent, tag, className, value) => parent.appendChild(make(tag, className, value));
    const button = (parent, title, action) => {
      const node = add(parent, 'button', 'button secondary small', title);
      node.type = 'button';
      node.addEventListener('click', action);
      return node;
    };
    const lazy = (details, fill) => {
      let mounted = false;
      details.addEventListener('toggle', () => {
        if (details.open && !mounted) { mounted = true; fill(); }
      });
    };
    const paginate = (parent, values, pageSize, renderItem, kind) => {
      let page = 0;
      const body = add(parent, 'div', `task-execution-${kind}-page`);
      const toolbar = add(parent, 'div', 'task-execution-toolbar');
      const previous = button(toolbar, `上一页${kind === 'orgs' ? '机构' : '输入'}`, () => { if (page > 0) { page--; draw(); } });
      const range = add(toolbar, 'span', 'task-execution-range');
      const next = button(toolbar, `下一页${kind === 'orgs' ? '机构' : '输入'}`, () => { if ((page + 1) * pageSize < values.length) { page++; draw(); } });
      const jump = pageJump().mountJump(toolbar,{page:1,pages:Math.max(1,Math.ceil(values.length/pageSize)),label:kind==='orgs'?'执行预览机构':'执行预览输入',onJump:number=>{page=number-1;draw();}});
      function draw() {
        jump.control.dataset.page=String(page+1);jump.input.value=String(page+1);
        body.replaceChildren();
        values.slice(page * pageSize, (page + 1) * pageSize).forEach(value => renderItem(body, value));
        range.textContent = values.length ? `${page * pageSize + 1}–${Math.min((page + 1) * pageSize, values.length)} / ${values.length}` : '0 / 0';
        previous.disabled = page === 0;
        next.disabled = (page + 1) * pageSize >= values.length;
        toolbar.hidden = values.length <= pageSize;
      }
      draw();
    };
    function inputs(parent, rows) {
      const details = add(parent, 'details', 'task-execution-inputs');
      add(details, 'summary', '', `查看完整输入（${rows.length} 条）`);
      lazy(details, () => {
        if (!rows.length) { add(details, 'p', 'muted', '没有执行输入'); return; }
        paginate(details, rows, 50, (page, row) => {
          let ul = page.children[0];
          if (!ul) ul = add(page, 'ul', 'task-execution-input-list');
          add(ul, 'li', '', row?.value ?? '');
        }, 'inputs');
      });
    }
    function renderOrg(parent, organization) {
      const details = add(parent, 'details', 'task-execution-org');
      const searches = list(organization?.search_tasks), surveys = list(organization?.survey_tasks);
      const summary = add(details, 'summary', 'task-execution-org-heading');
      add(summary, 'span', '', organization?.org_name || '未命名机构');
      add(summary, 'span', 'muted', `搜索 ${searches.length} 渠道 · 测绘 ${surveys.length} 平台`);
      lazy(details, () => {
        const institutionId = text(organization?.institution_id);
        function locate(kind, title) {
          if (typeof options.onLocate === 'function' && institutionId) {
            const toolbar = add(details, 'div', 'task-execution-toolbar');
            button(toolbar, title, () => options.onLocate({institutionId, kind}));
          }
        }
        if (!searches.length && !surveys.length) add(details, 'p', 'muted', '该机构没有可执行内容');
        if (searches.length) locate('search', '定位搜索配置');
        searches.forEach(task => {
          const section = add(details, 'section', 'task-execution-channel');
          add(section, 'h5', '', `搜索 · ${channelNames[task.engine] || text(task.engine) || '未命名渠道'}`);
          list(task.keyword_groups).forEach(group => inputs(section, list(group.keywords)));
        });
        if (surveys.length) locate('survey', '定位测绘配置');
        surveys.forEach(task => {
          const section = add(details, 'section', 'task-execution-channel');
          add(section, 'h5', '', `测绘 · ${channelNames[task.platform] || text(task.platform) || '未命名平台'}`);
          if (task.platform === 'hunter') add(section, 'p', 'muted', 'Hunter 实际查询日期以后台解析结果为准');
          list(task.query_batches).forEach((batch, index) => {
            const part = add(section, 'div', 'task-execution-batch');
            add(part, 'p', 'task-execution-time', `时间批次 ${index + 1}：${text(batch.time?.start_time) || '未提供'} → ${text(batch.time?.end_time) || '未提供'}`);
            inputs(part, list(batch.queries));
          });
        });
      });
    }
    container.replaceChildren();
    const root = add(container, 'section', 'task-execution-preview');
    root.dataset.state = model.state;
    const status = add(root, 'p', 'task-execution-status', stateMessages[model.state]);
    status.setAttribute('role', model.state === 'error' ? 'alert' : 'status');
    if (model.warnings.length) {
      const warnings = add(root, 'ul', 'task-execution-warnings');
      model.warnings.forEach(warning => add(warnings, 'li', '', warning));
    }
    if (model.state !== 'ready') return model;
    const metrics = add(root, 'dl', 'task-execution-metrics');
    metricFields.forEach(([name, label]) => {
      const item = add(metrics, 'div', 'task-execution-metric');
      item.dataset.metric = name;
      add(item, 'dt', '', label);
      add(item, 'dd', '', model.metrics[name] === null ? '—' : model.metrics[name]);
    });
    add(root, 'p', 'task-execution-note muted', '执行输入不等于最终结果或 HTTP 请求次数；此预览仅对应本次配置，不预测定时计划累计执行次数。');
    if (model.metrics.organizationCount !== null && model.metrics.selectedInstitutionCount !== null && model.metrics.organizationCount < model.metrics.selectedInstitutionCount) {
      add(root, 'p', 'task-execution-coverage muted', '部分已选机构未纳入实际执行，可能已移除条件或没有有效内容；请核对机构配置。');
    }
    if (model.metrics.organizationCount === 0 || (model.metrics.primaryTaskCount === 0 && model.metrics.secondaryTaskCount === 0)) {
      add(root, 'p', 'task-execution-empty', '当前配置没有可执行内容，请添加有效搜索或测绘条件。');
    }
    const toolbar = add(root, 'div', 'task-execution-toolbar');
    const label = add(toolbar, 'label', '', '检索执行机构');
    const filter = add(label, 'input', 'task-execution-search');
    filter.type = 'search'; filter.placeholder = '输入机构名称';
    const result = add(toolbar, 'span', 'task-execution-result-count');
    result.setAttribute('role', 'status');
    const orgs = add(root, 'div', 'task-execution-orgs');
    function drawOrganizations() {
      const needle = text(filter.value).trim().toLocaleLowerCase();
      const matched = model.organizations.filter(org => text(org?.org_name).toLocaleLowerCase().includes(needle));
      result.textContent = `显示 ${matched.length} / ${model.organizations.length} 家，概览总数不受筛选影响`;
      orgs.replaceChildren();
      if (!matched.length) { add(orgs, 'p', 'muted', needle ? '没有匹配机构' : '没有可展示的机构执行明细'); return; }
      paginate(orgs, matched, 40, renderOrg, 'orgs');
    }
    filter.addEventListener('input', drawOrganizations);
    drawOrganizations();
    return model;
  }
  const api = {projectExecutionPreview, renderExecutionPreview};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window !== 'undefined') window.UICTaskExecutionPreview = api;
})();
