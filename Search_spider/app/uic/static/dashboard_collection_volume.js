(() => {
  'use strict';

  const endpoint = '/api/uic/overview/collection-volume';
  const bands = [
    ['zero', '零采集', '0 条'],
    ['normal', '正常', '1–199 条'],
    ['elevated', '偏高', '200–499 条'],
    ['watch', '需关注', '500–999 条'],
    ['abnormal', '异常', '≥ 1,000 条'],
    ['unknown', '数量未知', '记录数'],
  ];
  const statusLabels = { succeeded: '采集完成', partial: '部分完成', failed: '采集失败' };
  const reasons = new Map([
    ['quota_exhausted', '平台无积分'], ['execution_error', '执行报错'], ['no_count', '正常执行但无数量'],
    ['limit_reached', '达到上限跳过'], ['disabled', '平台禁用'], ['not_executed', '其他未执行'],
    ['partial', '部分完成未报数量'], ['missing_receipt', '缺少回执'], ['unconfirmed', '执行情况不明'],
    ['platform_only', '仅平台回执'],
  ]);
  const reasonFilter = `<label data-reason-field hidden>原因
    <select class="select" data-reason-filter><option value="">全部原因</option>
      ${Array.from(reasons, ([code, label]) => `<option value="${code}">${label}</option>`).join('')}
    </select></label>`;
  const countReasons = new Map([
    ['field_absent', '回执未提供去重前采集量'],
    ['field_null', '回执中的去重前采集量为空（null）'],
    ['invalid_count', '回执中的去重前采集量不是有效的非负整数'],
  ]);
  const format = new Intl.NumberFormat('zh-CN');
  const escape = value => String(value ?? '').replace(/[&<>"']/g, char =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
  const shortDate = date => date.slice(5).replace('-', '/');

  function mount(root, api, { isActive = () => root.isConnected } = {}) {
    let range = 3;
    const requests = globalThis.UICDashboardChartData.create(endpoint, api);
    let summary, selection, origin;
    let disposed = false;
    const active = () => !disposed && isActive();
    root.innerHTML = `
      <div class="panel-head collection-head">
        <div><h2>采集数量</h2><p>定时测绘语句 · 去重前采集量 · 按计划触发日统计 · 北京时间</p></div>
        <div class="collection-controls" role="group" aria-label="采集数量统计范围">
          ${[3, 5, 7].map(days => `<button type="button" class="button secondary small" data-range="${days}" aria-pressed="${days === range}">近 ${days} 天</button>`).join('')}
        </div>
      </div>
      <div class="panel-body">
        ${globalThis.UICDashboardChartData.refreshMarkup('采集数量')}
        <div data-notice role="status"></div>
        <div data-chart aria-label="各日采集数量分档记录数"></div>
        <section data-inspection aria-labelledby="collectionVolumeDetailTitle" hidden>
          <div class="collection-head"><div><h3 id="collectionVolumeDetailTitle"></h3><p data-caption></p></div>
            <button type="button" class="button secondary small" data-close>关闭明细</button></div>
          ${globalThis.UICDashboardChartGroups.filterMarkup(reasonFilter)}
        </section>
      </div>`;
    const chart = root.querySelector('[data-chart]');
    const notice = root.querySelector('[data-notice]');
    const inspection = root.querySelector('[data-inspection]');
    const groups = globalThis.UICDashboardChartGroups.mount(root, requests, active, renderRecord,
      '<div class="collection-record-grid collection-record-head" aria-hidden="true"><span>时间</span><span>机构 · 平台</span><span class="collection-reason">原因</span><span>去重前采集量</span><span>执行结果</span></div>');

    function renderChart() {
      const days = summary.days.slice(0, range);
      const maximum = Math.max(1, ...days.flatMap(day => bands.slice(0, -1).map(([key]) => day[key] || 0)));
      chart.innerHTML = `<div class="collection-grid collection-column-head" aria-hidden="true"><span>触发日期</span>
        ${bands.map(([, label, bounds]) => `<span><b>${label}</b>${bounds}</span>`).join('')}</div>` +
        days.map(day => `<div class="collection-grid collection-day">
          <div class="collection-date">${shortDate(day.date)}${day.date === summary.today ? '<small>今天</small>' : ''}</div>
          ${bands.map(([key, label]) => {
            const legacy = key === 'unknown' ? (day.legacy_platform_gaps || 0) : 0;
            const count = (day[key] || 0) + legacy;
            const selected = selection?.date === day.date && selection.band === key;
            return `<button type="button" class="collection-cell ${key}" data-date="${escape(day.date)}" data-band="${key}"
              aria-pressed="${selected}" ${count ? '' : 'disabled'}
              aria-label="${shortDate(day.date)} ${label} ${format.format(count)} ${key === 'unknown' ? '条' : '次'}">
              <span class="collection-mobile-label">${label}</span><strong>${format.format(count)}</strong>
              ${key === 'unknown' ? '' : `<span class="collection-track" aria-hidden="true"><i style="width:${100 * count / maximum}%"></i></span>`}
            </button>`;
          }).join('')}</div>`).join('') +
        '<p class="collection-scale">五档短条共用刻度 · 数量未知包含已结束但没有可靠数量的记录</p>';
    }

    function renderInspection() {
      const [key, label, bounds] = bands.find(([key]) => key === selection.band);
      inspection.querySelector('h3').textContent = `${shortDate(selection.date)} · ${label}`;
      inspection.classList.toggle('show-reason', key === 'unknown');
      const day = summary.days.find(item => item.date === selection.date);
      const missing = [
        day?.unknown ? `${format.format(day.unknown)} 条语句记录缺少数量` : '',
        day?.legacy_platform_gaps ? `${format.format(day.legacy_platform_gaps)} 个平台轮次仅有平台级回执` : '',
      ].filter(Boolean).join(' · ');
      inspection.querySelector('[data-caption]').textContent = key === 'unknown' ? missing : `${bounds} · 共 ${format.format(day?.[key] || 0)} 次语句执行`;
    }

    function renderRecord(item, open) {
      const key = selection.band;
      const { platformName, recordTime, recordWindows } = globalThis.UICDashboardChartData;
      const moment = recordTime(item);
      const windows = recordWindows(item);
      const legacy = item.query_id === null;
      const missingReason = legacy
        ? '仅有平台汇总，无法确定每条语句的采集量'
        : (item.missing_count_reasons || []).map(reason => countReasons.get(reason)).filter(Boolean).join('；')
          || '现有记录无法确认缺少数量的具体原因';
      const id = JSON.stringify([item.run_id, item.platform, item.query_id]);
      return `<details data-key="${escape(id)}"${open.has(id) ? ' open' : ''}>
        <summary><span class="collection-record-grid">
          <time datetime="${escape(moment.value)}">${escape(moment.text)} <small>${moment.label}</small></time>
          <span>${escape(item.institution_name)} · ${escape(platformName(item.platform))}</span>
          <span class="collection-reason">${reasons.get(item.unknown_reason) || (legacy ? '仅平台回执' : '—')}</span>
          <span><strong class="${key}">${item.quantity === null ? '数量未知' : `${format.format(item.quantity)} 条`}</strong>
            ${item.quantity === null && !item.unknown_reason ? `<small class="collection-missing-reason">${missingReason}</small>` : ''}</span>
          <span>${legacy ? '仅有平台级回执' : (statusLabels[item.status] || '状态待确认')}${item.retried ? ' · 有重试' : ''}</span>
        </span></summary>
        <div class="collection-record-body">${item.query ? `<span>${item.ds_input_type==='expression'?'DS 搜索语句':item.ds_input_type==='official_domain'?'DS 官方域名':'测绘语句'}</span><code>${escape(item.query)}</code>` : ''}
          ${windows.length ? `<p>采集范围　${escape(windows.join('；'))}</p>` : ''}
          ${item.quantity === null && item.unknown_reason ? `<p>${missingReason}</p>` : ''}
          ${item.detail ? `<p>${escape(item.detail)}</p>` : ''}
        </div></details>`;
    }

    function publish(data) {
      const changed = JSON.stringify(data) !== JSON.stringify(summary);
      summary = data;
      notice.textContent = '';
      if (selection && !visibleSelection()) closeInspection();
      if (changed) renderChart();
      if (selection) renderInspection();
    }

    const visibleSelection = () => summary?.days.slice(0, range).some(day => day.date === selection?.date);
    function closeInspection() {
      selection = null;
      groups.close();
      inspection.hidden = true;
      chart.querySelector('[aria-pressed="true"]')?.setAttribute('aria-pressed', 'false');
    }

    function click(event) {
      const button = event.target.closest('button');
      if (!button || !active() || button.disabled) return;
      const action = button.dataset;
      if (action.range) {
        range = Number(action.range);
        root.querySelectorAll('[data-range]').forEach(option => option.setAttribute('aria-pressed', option === button));
        if (selection && !visibleSelection()) closeInspection();
        if (summary) renderChart();
      } else if (action.date) {
        origin = button;
        selection = { date: action.date, band: action.band };
        chart.querySelector('[aria-pressed="true"]')?.setAttribute('aria-pressed', 'false');
        button.setAttribute('aria-pressed', 'true');
        inspection.hidden = false;
        renderInspection();
        groups.start(selection);
        inspection.scrollIntoView({ block: 'nearest' });
      } else if ('close' in action) {
        const trigger = origin?.isConnected ? origin :
          chart.querySelector(`[data-date="${origin?.dataset.date}"][data-band="${origin?.dataset.band}"]`);
        closeInspection();
        (trigger || root.querySelector('[data-range][aria-pressed="true"]')).focus();
      } else if ('refresh' in action) {
        monitor.refresh();
      }
    }

    root.addEventListener('click', click);
    const monitor = globalThis.UICDashboardChartData.monitor(root, requests, active, publish, groups.refresh);
    return { dispose() {
      disposed = true;
      monitor.dispose();
      groups.close();
      root.removeEventListener('click', click);
    } };
  }

  globalThis.UICDashboardCollectionVolume = { mount };
})();
