(function (global) {
  'use strict';

  const endpoint = '/api/uic/overview/cursor-progress';
  const states = [
    ['advanced', '已推进'],
    ['waiting', '未推进'],
    ['failed', '推进失败'],
  ];
  const number = new Intl.NumberFormat('zh-CN');
  const escape = value => String(value ?? '').replace(/[&<>"']/g, char =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
  const dateLabel = date => date.slice(5).replace('-', '/');

  const reviewReasons = new Map([
    ['historical query coverage requires original evidence', '需要核对原始采集记录，才能确认这条语句过去已采集的范围。'],
    ['existing query has no confirmed cursor or frozen interval', '已有语句缺少已确认的游标或已保存的采集区间。'],
    ['query history has no confirmed cursor or frozen interval', '历史记录中缺少已确认的游标或已保存的采集区间。'],
    ['new query version requires explicit_interval', '语句版本已变更，需要指定采集起止时间。'],
    ['pending_intervals must contain explicit ranges', '待补采区间缺少明确的起止时间。'],
    ['pending query requires planned_at', '待补采语句缺少计划触发时间。'],
    ['incremental query requires planned_at', '增量采集缺少计划触发时间。'],
    ['operational continuation requires anchor and planned_at', '接续游标需要上次进度位置和计划触发时间。'],
    ['late-added initialization requires planned_at', '初始化后加入的语句缺少计划触发时间。'],
    ['failed manual range requires planned_at', '重试失败的手动采集区间时缺少计划触发时间。'],
  ]);

  function cursorDetail(detail) {
    if (!detail) return '';
    const raw = detail.trim();
    if (raw.startsWith('needs_review:')) {
      const reason = raw.slice('needs_review:'.length).trim();
      const label = reviewReasons.get(reason);
      if (label) return label;
      if (reason.endsWith(' requires an explicit start and end')) return '采集区间缺少明确的起止时间，需要核对。';
      return `需要核对游标记录。原始说明：${reason}`;
    }
    if (/[\u3400-\u9fff]/u.test(raw)) return raw;
    return `游标记录的具体原因待核实。原始说明：${raw}`;
  }

  function scale(days) {
    const peak = Math.max(0, ...days.map(day => day.expected));
    if (!peak) return 3;
    const order = 10 ** Math.floor(Math.log10(Math.max(1, peak / 3)));
    return 3 * Math.ceil(peak / (3 * order)) * order;
  }

  function mount(root, api, { isActive = () => root.isConnected } = {}) {
    let range = 3;
    const requests = global.UICDashboardChartData.create(endpoint, api);
    let summary, selection, origin;
    let disposed = false;
    const active = () => !disposed && isActive();
    root.innerHTML = `
      <div class="panel-head cursor-progress-header">
        <div><h2>游标推进</h2><p>定时测绘语句 · 按计划触发日统计 · 北京时间</p></div>
        <div class="cursor-progress-ranges" role="group" aria-label="统计范围">
          ${[3, 5, 7].map(days => `<button class="button secondary small" type="button" data-days="${days}" aria-pressed="${days === range}">近 ${days} 天</button>`).join('')}
        </div>
      </div>
      <div class="panel-body">
        ${global.UICDashboardChartData.refreshMarkup('游标推进')}
        <div class="cursor-progress-legend">${states.map(([state, label]) =>
          `<span><i class="cursor-progress-${state}" aria-hidden="true"></i>${label}</span>`).join('')}</div>
        <p class="cursor-progress-notice" role="status"></p>
        <div data-chart aria-label="各日游标推进次数"></div>
        <section data-inspection aria-label="语句推进明细" hidden>
          <header class="cursor-progress-inspection-head"><h3></h3><button type="button" class="button secondary small" data-close>关闭明细</button></header>
          <div data-status-tabs role="group" aria-label="明细状态"></div>
          ${global.UICDashboardChartGroups.markup}
        </section>
      </div>`;
    const chart = root.querySelector('[data-chart]');
    const notice = root.querySelector('.cursor-progress-notice');
    const inspector = root.querySelector('[data-inspection]');
    const statusTabs = root.querySelector('[data-status-tabs]');
    const groups = global.UICDashboardChartGroups.mount(root, requests, active, renderRecord);

    function renderChart() {
      const days = summary.days.slice(0, range);
      const maximum = scale(days);
      const axis = [0, 1, 2, 3].map(tick => `<span>${number.format(tick * maximum / 3)}${tick === 3 ? ' 次' : ''}</span>`).join('');
      chart.innerHTML = `<div class="cursor-progress-line cursor-progress-axis" aria-hidden="true">
        <span>计划日期</span><div>${axis}</div><span>预计推进</span><span>推进失败</span></div>` +
        days.map(day => {
          const date = escape(day.date);
          const label = dateLabel(day.date);
          const title = states.map(([key, name]) => `${name} ${number.format(day[key])}`).join(' · ');
          const segments = states.map(([key, name]) => {
            const count = day[key];
            if (!count) return '';
            const width = 100 * count / maximum;
            const formatted = number.format(count);
            return `<button type="button" class="cursor-progress-mark cursor-progress-${key}" style="--portion:${width}%"
              data-date="${date}" data-status="${key}" title="${escape(name)} ${formatted}"
              aria-label="${label} ${name} ${formatted} 次" aria-controls="cursorProgressInspection">
              ${width >= 9 ? `<span>${formatted}</span>` : ''}</button>`;
          }).join('');
          const failed = number.format(day.failed);
          return `<div class="cursor-progress-day" data-row="${date}">
            <div class="cursor-progress-line">
              <div class="cursor-progress-date">${label}${day.date === summary.today ? '<small>今天</small>' : ''}</div>
              <div class="cursor-progress-track" title="预计推进 ${number.format(day.expected)} · ${title}">${segments}</div>
              <strong>${number.format(day.expected)}</strong>
              <span>${day.failed ? `<button type="button" class="cursor-progress-failure-count" data-date="${date}" data-status="failed"
                aria-controls="cursorProgressInspection" aria-label="${label} 查看推进失败 ${failed} 条">${failed}</button>` : '0'}</span>
            </div>
            ${day.missing_inventory ? `<p class="cursor-progress-missing">另有 ${number.format(day.missing_inventory)} 轮缺少当轮语句清单</p>` : ''}
            ${day.unverified ? `<p class="cursor-progress-missing">另有 ${number.format(day.unverified)} 条缺少游标结算记录</p>` : ''}
          </div>`;
        }).join('');
      markSelection();
    }

    function markSelection() {
      chart.querySelectorAll('[data-row]').forEach(row => row.classList.toggle('selected', row.dataset.row === selection?.date));
    }

    function renderInspection() {
      const day = summary?.days.find(item => item.date === selection?.date);
      if (!day) return;
      inspector.hidden = false;
      inspector.querySelector('h3').textContent = `${dateLabel(day.date)} · 语句明细`;
      statusTabs.innerHTML = states.map(([key, label]) => `<button class="button secondary small" type="button" data-inspect="${key}"
        aria-pressed="${selection.status === key}">${label} ${number.format(day[key])}</button>`).join('');
      markSelection();
    }

    function renderRecord(item, expanded) {
      const { platformName, recordTime, recordWindows } = global.UICDashboardChartData;
      const waiting = selection.status === 'waiting';
      const moment = recordTime(item, waiting);
      const windows = recordWindows(item);
      const key = JSON.stringify([item.schedule_id, item.planned_at, item.kind, item.platform, item.input_id, item.query]);
      return `<details data-key="${escape(key)}"${expanded.has(key) ? ' open' : ''}>
        <summary><time datetime="${escape(moment.value)}">${escape(moment.text)} <small>${moment.label}</small></time>
          <span>${escape(item.institution_name)} · ${escape(platformName(item.platform))}</span>
          <strong>${escape(item.reason === '未到触发时间' ? '待执行' : item.reason)}</strong></summary>
        <div class="cursor-progress-record"><div>测绘语句</div><code>${escape(item.query)}</code>
          ${waiting && item.started_at ? `<p>实际开始　${escape(item.started_at.slice(0, 19).replace('T', ' '))}</p>` : ''}
          ${windows.length ? `<p>采集范围　${escape(windows.join('；'))}</p>` : ''}
          ${item.detail ? `<p>${escape(cursorDetail(item.detail))}</p>` : ''}
        </div>
      </details>`;
    }

    function publish(data) {
      const previousDay = summary?.days.find(day => day.date === selection?.date);
      const changed = JSON.stringify(summary) !== JSON.stringify(data);
      summary = data;
      showRangeNotice();
      if (selection && !visibleSelection()) closeInspection();
      if (changed) renderChart();
      if (selection && JSON.stringify(previousDay) !== JSON.stringify(data.days.find(day => day.date === selection.date))) renderInspection();
    }

    const visibleSelection = () => summary?.days.slice(0, range).some(day => day.date === selection?.date);
    function showRangeNotice() {
      if (!summary) return;
      notice.textContent = summary.evidence_available ? '' : '统计记录存储尚未启用，部分历史轮次可能缺失。';
    }

    function closeInspection() {
      selection = null;
      groups.close();
      inspector.hidden = true;
      markSelection();
    }

    function click(event) {
      const button = event.target.closest('button');
      if (!button || !active()) return;
      const action = button.dataset;
      if (action.days) {
        range = Number(action.days);
        root.querySelectorAll('[data-days]').forEach(option => option.setAttribute('aria-pressed', option === button));
        if (selection && !visibleSelection()) closeInspection();
        if (summary) renderChart();
        showRangeNotice();
      } else if (action.date) {
        origin = button;
        selection = { date: action.date, status: action.status };
        renderInspection();
        statusTabs.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
        inspector.scrollIntoView({ block: 'nearest' });
        groups.start(selection);
      } else if ('close' in action) {
        const trigger = origin?.isConnected ? origin :
          chart.querySelector(`[data-date="${origin?.dataset.date}"][data-status="${origin?.dataset.status}"]`);
        closeInspection();
        (trigger || root.querySelector('[data-days][aria-pressed="true"]')).focus();
      } else if (action.inspect && action.inspect !== selection?.status) {
        selection = { ...selection, status: action.inspect };
        renderInspection();
        statusTabs.querySelector('[aria-pressed="true"]').focus();
        groups.start(selection);
      } else if ('refresh' in action) {
        monitor.refresh();
      }
    }

    inspector.id = 'cursorProgressInspection';
    root.addEventListener('click', click);
    const monitor = global.UICDashboardChartData.monitor(root, requests, active, publish, groups.refresh);
    return {
      dispose() {
        disposed = true;
        monitor.dispose();
        groups.close();
        root.removeEventListener('click', click);
      },
    };
  }

  global.UICDashboardCursorProgress = { mount };
})(globalThis);
