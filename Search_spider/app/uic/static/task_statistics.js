(() => {
  'use strict';

  const endpoint = '/api/uic/task-center/collection-statistics';
  const periods = { day: '日', week: '周', month: '月', year: '年' };
  const labels = { all: '全部状态', finished: '完成', partial: '部分完成', failed: '失败', pending: '处理中', unknown: '状态待确认' };
  const states = ['finished', 'partial', 'failed', 'pending', 'unknown'];
  const sources = { actual: '平台回执', simulated: '模拟回执' };
  const allDetails = () => ({ platform: '', status: 'all', source: '', page: 1 });
  const format = new Intl.NumberFormat('zh-CN');
  const number = value => format.format(value);
  const button = 'button secondary small';
  const previousDay = text => new Date(Date.parse(text + 'T00:00:00Z') - 86400000).toISOString().slice(0, 10);
  const dateLabel = date => date.replaceAll('-', '/');

  function intervalLabel(data) {
    if (data.period === 'year') return `${data.start.slice(0, 4)} 年`;
    if (data.period === 'month') return dateLabel(data.start.slice(0, 7));
    if (data.period === 'week') return `${dateLabel(data.start)} – ${dateLabel(previousDay(data.end))}`;
    return dateLabel(data.start);
  }

  function mount(root, { api, escape, isActive }) {
    const platformName = window.UICTaskCenter.platformName;
    const pager = window.UICConfigPagination;
    root.innerHTML = `<section class="panel task-statistics" aria-labelledby="taskStatisticsHeading">
      <div class="task-statistics-head"><h2 id="taskStatisticsHeading">采集平台任务统计</h2>
        <div class="task-statistics-controls"><div class="button-row" role="group" aria-label="统计周期">
          ${Object.entries(periods).map(([key, label]) => `<button type="button" class="${button}" data-stat-period="${key}">${label}</button>`).join('')}
        </div><label class="task-statistics-module">模块 <select class="select" data-stat-module><option value="">全部</option></select></label>
        <div class="button-row" role="group" aria-label="统计日期">
          <button type="button" class="${button}" data-stat-shift="previous" aria-label="上一周期" disabled>‹</button>
          <span data-stat-date aria-live="polite"></span>
          <button type="button" class="${button}" data-stat-shift="next" aria-label="下一周期" disabled>›</button>
        </div></div>
      </div>
      <div class="task-statistics-head task-statistics-totals"><span data-stat-total aria-live="polite"></span><span class="hint" data-stat-published>后台汇总 · 北京时间</span></div>
      <p class="hint" data-stat-forecast hidden></p>
      <div class="task-statistics-key" aria-label="平台任务状态">
        ${states.map(key => `<span><i class="stat-${key}" aria-hidden="true"></i>${labels[key]}</span>`).join('')}
        <span class="hint task-statistics-inspect" data-stat-inspect aria-live="polite"></span>
      </div>
      <div class="task-statistics-chart" data-stat-chart aria-label="各平台接收量及状态分布" aria-live="polite"></div>
    </section><section class="panel task-statistics" aria-labelledby="taskStatisticsDetailsHeading">
      <div class="task-statistics-head"><div><h2 id="taskStatisticsDetailsHeading">对应任务</h2><span class="hint" data-stat-filter aria-live="polite"></span></div>
        <button type="button" class="${button}" data-stat-clear hidden>查看全部平台</button></div>
      <div class="table-wrap task-statistics-table"><table class="table"><thead><tr><th>ReconFlow 任务 / 机构</th><th>所属模块</th><th>采集平台</th><th>接收时间</th><th>平台状态</th><th>实际拉回量</th></tr></thead>
        <tbody data-stat-rows aria-live="polite"></tbody></table></div>
      <div data-stat-pager></div>
    </section>`;
    const one = key => root.querySelector(`[data-stat-${key}]`);
    const chart = one('chart'), rows = one('rows'), pagination = one('pager');
    let chosen = { period: 'day', date: '', module: '' };
    let selected = allDetails();
    let data = null, summaryRequest, detailRequest, timer, disposed = false;
    const current = () => !disposed && root.isConnected && isActive();
    const url = (suffix, args) => `${endpoint}${suffix}?${new URLSearchParams(args)}`;

    function paintControls() {
      root.querySelectorAll('[data-stat-period]').forEach(el => {
        const active = el.dataset.statPeriod === chosen.period;
        el.classList.toggle('active', active);
        el.setAttribute('aria-pressed', String(active));
      });
      one('date').textContent = data ? intervalLabel(data) : '';
      root.querySelector('[data-stat-shift="previous"]').disabled = !data || data.start <= '1900-01-01';
      root.querySelector('[data-stat-shift="next"]').disabled = !data ||
        (data.forecast ? data.end >= data.forecast.end : data.end > data.today);
    }

    function chartRow(row, max, source) {
      const name = platformName(row.platform);
      const checked = state => String(row.platform === selected.platform && state === selected.status && source === selected.source);
      const attrs = (state, count) => {
        const label = `${name} · ${sources[source]} · ${state === 'all' ? '接收' : labels[state]} ${number(count)} 个任务`;
        return `data-stat-platform="${escape(row.platform)}" data-stat-source="${source}" data-stat-status="${state}" aria-pressed="${checked(state)}" aria-label="${escape(label)}" title="${escape(label)}"`;
      };
      return `<div class="task-statistics-platform">
        <button type="button" class="task-statistics-platform-total" ${attrs('all', row.received)}><span>${escape(name)}</span>
          <span class="task-statistics-received">${number(row.received)}</span>
          ${row.planned != null ? `<span class="hint task-statistics-planned">预计 ${number(row.planned)}</span>` : ''}
        </button><div class="task-statistics-track" role="group" aria-label="${escape(name)}状态分布">
          ${states.filter(state => row[state] > 0).map(state => `<button type="button" class="task-statistics-segment stat-${state}" ${attrs(state, row[state])} style="width:${100 * row[state] / max}%"><span aria-hidden="true">${number(row[state])}</span></button>`).join('')}
        </div></div>`;
    }

    function chartGroup(platforms, source) {
      if (!platforms.length) return '';
      const max = Math.max(1, ...platforms.map(row => row.received));
      return `<div class="task-statistics-chart-group" role="group" aria-label="${sources[source]}">
        <div class="task-statistics-platform task-statistics-captions"><span>平台 · 接收</span><span>${sources[source]}（任务数）</span></div>
        ${platforms.map(row => chartRow(row, max, source)).join('')}
      </div>`;
    }

    function paintSummary() {
      paintControls();
      one('inspect').textContent = '';
      const publishedAt = data?.published_at ? new Date(data.published_at) : null;
      one('published').textContent = publishedAt && Number.isFinite(publishedAt.getTime())
        ? '后台汇总 · '+publishedAt.toLocaleString('zh-CN', {timeZone:'Asia/Shanghai',hour12:false})+'（北京时间）'
        : '后台汇总 · 北京时间';
      if (!data) {
        one('total').textContent = '';
        one('forecast').hidden = true;
        chart.innerHTML = '<div class="empty">正在读取后台汇总…</div>';
        return;
      }
      const module = one('module');
      module.innerHTML = '<option value="">全部</option>' + (data.modules || []).map(item =>
        '<option value="'+escape(item.module_code)+'">'+escape(item.display_name || item.module_code)+'</option>'
      ).join('');
      module.value = chosen.module;
      const simulated = data.simulated_tasks ? ' · 模拟任务 '+number(data.simulated_tasks)+' 个' : '';
      one('total').innerHTML = `<strong>${number(data.tasks)}</strong> 个已记录 ReconFlow 任务 <span class="hint">· 平台共接收 ${number(data.received)} 次${simulated}</span>`;
      const estimatedPeriod = ['month', 'year'].includes(data.period);
      const forecast = one('forecast');
      forecast.hidden = !estimatedPeriod;
      if (estimatedPeriod) {
        const value = data.forecast ? `预计 ${number(data.forecast.tasks)} 次定时触发（按当前启用计划频率）` : '该周期暂无定时计划预计值';
        forecast.textContent = `${value}。ReconFlow 实时任务日志生命周期为 7 天。`;
      }
      chart.innerHTML = (chartGroup(data.platforms, 'actual') +
        chartGroup(data.simulated_platforms || [], 'simulated')) || '<div class="empty">该周期暂无平台回执</div>';
    }

    const messageRow = message => `<tr><td colspan="6" class="empty">${escape(message)}</td></tr>`;
    function paintSelection() {
      const { platform, status, source } = selected;
      chart.querySelectorAll('[data-stat-platform]').forEach(el => el.setAttribute('aria-pressed', String(
        el.dataset.statPlatform === platform && el.dataset.statStatus === status && el.dataset.statSource === source)));
      one('filter').textContent = `${platform ? platformName(platform) : '全部平台'}${source ? ' · ' + sources[source] : ''} · ${labels[status]}`;
      one('clear').hidden = !platform;
    }

    async function loadDetails({ quiet = false } = {}) {
      if (!data) return;
      detailRequest?.abort();
      const request = detailRequest = new AbortController();
      paintSelection();
      if (!quiet) {
        rows.innerHTML = messageRow('正在加载对应任务…');
        pagination.replaceChildren();
      }
      try {
        const source = data.include_simulated && selected.source === 'actual' ? '' : selected.source;
        const result = await api(url('/details', { ...chosen, date: data.start, ...selected, source }), { signal: request.signal });
        if (!current() || request.signal.aborted) return;
        selected.page = result.pagination.page;
        const modules = new Map((data.modules || []).map(module => [module.module_code, module.display_name]));
        rows.innerHTML = result.items.map(item => {
          const status = item.status === 'pending' && !item.status_known ? labels.unknown : labels[item.status];
          const showSimulated = item.simulated && !data.include_simulated;
          const quantity = item.raw_result_count == null
            ? item.status === 'pending' && item.status_known ? '待回执' : '缺少数量'
            : `${showSimulated ? '模拟 ' : ''}${number(item.raw_result_count)} 条`;
          const orgs = escape((item.organizations || []).join('、'));
          const received = escape(item.received_at.slice(0, 16).replace('T', ' '));
          const kind = showSimulated ? '模拟任务' : (item.task_kind === 'scheduled' ? '定时' : '实时');
          return `<tr><td><strong>T#${escape(item.uic_task_id)}</strong> <span class="hint">${kind}</span>${orgs ? `<div class="hint">${orgs}</div>` : ''}</td>
            <td>${escape(modules.get(item.module_code) || item.module_code || '—')}</td>
            <td>${escape(platformName(item.platform))}</td><td>${received}</td><td>${status}</td><td>${quantity}</td></tr>`;
        }).join('') || messageRow('该周期没有符合条件的任务');
        one('filter').textContent += ` · ${number(result.pagination.total)} 条`;
        pagination.innerHTML = pager.renderPager(result.pagination, '对应任务');
        pager.bindPager(pagination, page => { selected.page = page; void loadDetails(); });
        if (result.version > data.version) schedule(250);
      } catch (error) {
        if (!current() || request.signal.aborted) return;
        rows.innerHTML = messageRow(error.message || '任务明细加载失败');
      }
    }

    function schedule(delay) {
      clearTimeout(timer);
      if (current()) timer = setTimeout(() => { if (current()) void loadSummary(true); }, delay);
    }

    async function loadSummary(quiet = false) {
      clearTimeout(timer);
      summaryRequest?.abort();
      const request = summaryRequest = new AbortController();
      if (!quiet) {
        detailRequest?.abort();
        data = null;
        paintSummary();
        paintSelection();
        rows.innerHTML = messageRow('正在读取后台汇总…');
        pagination.replaceChildren();
      }
      let delay = 30000;
      try {
        const result = await api(url('', chosen), { signal: request.signal });
        if (!current() || request.signal.aborted) return;
        const changed = data?.version !== result.version || data?.start !== result.start || data?.today !== result.today || data?.published_at !== result.published_at;
        data = result;
        if (changed) {
          paintSummary();
          void loadDetails({ quiet });
        }
      } catch (error) {
        if (!current() || request.signal.aborted) return;
        if (!data) {
          chart.innerHTML = `<div class="empty">${escape(error.message || '任务统计加载失败')}
            <button class="${button}" data-stat-retry type="button">重试</button></div>`;
          rows.innerHTML = messageRow('任务明细将在后台汇总就绪后显示');
        }
        if (error.code === 'TASK_STATISTICS_PREPARING') delay = 2000;
      } finally {
        if (!request.signal.aborted) schedule(delay);
      }
    }

    function onClick(event) {
      const el = event.target.closest('button');
      if (!el || el.disabled || !current()) return;
      const action = el.dataset;
      if (action.statPeriod && action.statPeriod !== chosen.period) {
        chosen = { ...chosen, period: action.statPeriod };
        if (['day', 'week'].includes(chosen.period) && data && chosen.date > data.today) chosen.date = '';
        selected.page = 1;
        void loadSummary();
      } else if (action.statShift && data) {
        chosen.date = action.statShift === 'previous' ? previousDay(data.start) : data.end;
        selected.page = 1;
        void loadSummary();
      } else if (action.statPlatform !== undefined) {
        selected = { platform: action.statPlatform, status: action.statStatus, source: action.statSource, page: 1 };
        void loadDetails();
      } else if (action.statClear !== undefined) {
        selected = allDetails();
        void loadDetails();
      } else if (action.statRetry !== undefined) {
        void loadSummary();
      }
    }

    function inspect(event) {
      const el = event.target.closest('[data-stat-platform]');
      if (el) one('inspect').textContent = el.getAttribute('aria-label');
    }

    function clearInspect(event) {
      const next = event.relatedTarget?.closest?.('[data-stat-platform]');
      if (!next) one('inspect').textContent = '';
    }

    function onModuleChange(event) {
      if (event.target !== one('module') || !current()) return;
      chosen.module = event.target.value;
      selected = allDetails();
      void loadSummary();
    }

    root.addEventListener('change', onModuleChange);
    root.addEventListener('click', onClick);
    chart.addEventListener('mouseover', inspect);
    chart.addEventListener('focusin', inspect);
    chart.addEventListener('mouseout', clearInspect);
    chart.addEventListener('focusout', clearInspect);
    void loadSummary();
    return { dispose() {
      disposed = true;
      summaryRequest?.abort();
      detailRequest?.abort();
      clearTimeout(timer);
      root.removeEventListener('change', onModuleChange);
      root.removeEventListener('click', onClick);
      chart.removeEventListener('mouseover', inspect);
      chart.removeEventListener('focusin', inspect);
      chart.removeEventListener('mouseout', clearInspect);
      chart.removeEventListener('focusout', clearInspect);
    } };
  }

  window.UICTaskStatistics = { mount };
})();
