(() => {
  'use strict';

  const { escape, platformName } = globalThis.UICDashboardChartData;
  const number = new Intl.NumberFormat('zh-CN');
  const filterMarkup = (extra = '') => `
    <div class="chart-detail-filters">
      <label>机构名 <input type="search" class="input" maxlength="200" data-org-search placeholder="搜索机构名"></label>
      <label>平台 <select class="select" data-platform-filter><option value="">全部平台</option></select></label>
      ${extra}
      <small data-sort-order></small>
    </div>
    <div data-group-feedback role="status"></div>
    <div data-group-list></div>
    <div data-group-pager></div>`;

  function mount(root, requests, active, renderRecord, recordHeading = '') {
    const find = selector => root.querySelector(selector);
    const list = find('[data-group-list]');
    const feedback = find('[data-group-feedback]');
    const search = find('[data-org-search]');
    const platforms = find('[data-platform-filter]');
    const reasons = find('[data-reason-filter]');
    const pager = find('[data-group-pager]');
    const expanded = new Map();
    let selection, groupRequest, debounce, groupPage = 1, fingerprint = '';

    function close() {
      groupRequest?.abort();
      clearTimeout(debounce);
      requests.clearNext();
      for (const entry of expanded.values()) entry.request?.abort();
      expanded.clear();
      selection = null;
      fingerprint = '';
    }

    function start(next) {
      close();
      list.replaceChildren();
      pager.replaceChildren();
      selection = { ...next, q: '', platform: '' };
      if (reasons) {
        reasons.value = '';
        find('[data-reason-field]').hidden = next.band !== 'unknown';
      }
      groupPage = 1;
      search.value = '';
      platforms.innerHTML = '<option value="">全部平台</option>';
      find('[data-sort-order]').textContent = next.status === 'waiting'
        ? '按计划触发时间，由早到晚' : '按记录时间，由新到旧';
      return loadGroups();
    }

    function setPager(element, pagination, label, go) {
      const controls = globalThis.UICConfigPagination;
      element.innerHTML = controls.renderPager(pagination, label);
      controls.bindPager(element, async page => {
        await go(page);
        element.querySelector('[data-page-jump-input]')?.focus({ preventScroll: true });
      });
    }

    function groupRow(id) {
      return Array.from(list.children).find(row => row.dataset.org === id);
    }

    function showError(target, error, retry) {
      target.innerHTML = `<p role="alert">${escape(error.message || error)} <button type="button" class="button secondary small">重试</button></p>`;
      target.querySelector('button').onclick = retry;
    }

    async function loadRecords(id, page) {
      const entry = expanded.get(id);
      const row = groupRow(id);
      if (!entry || !row || !selection) return;
      entry.request?.abort();
      entry.page = page;
      const request = entry.request = new AbortController();
      const body = row.querySelector('[data-group-body]');
      const status = body.querySelector('[data-record-feedback]');
      const records = body.querySelector('[data-records]');
      const recordPager = body.querySelector('[data-record-pager]');
      body.setAttribute('aria-busy', 'true');
      status.textContent = '正在加载语句明细…';
      try {
        const data = await requests.details({ ...selection, view: 'records', institution_id: id, page }, request.signal, true);
        if (request.signal.aborted || !active()) return;
        entry.page = data.pagination.page;
        const key = JSON.stringify(data);
        if (key !== entry.fingerprint) {
          const open = new Set(Array.from(records.querySelectorAll('details[open]'), node => node.dataset.key));
          records.innerHTML = data.items.map(item => renderRecord(item, open)).join('') || '<p>没有符合条件的记录。</p>';
          setPager(recordPager, data.pagination, '机构内语句明细', target => loadRecords(id, target));
          entry.fingerprint = key;
        }
        status.textContent = '';
      } catch (error) {
        if (active() && !request.signal.aborted) showError(status, error, () => loadRecords(id, page));
      } finally {
        if (entry.request === request) body.removeAttribute('aria-busy');
      }
    }

    function toggle(id) {
      const row = groupRow(id);
      const button = row.querySelector('[data-expand-org]');
      const body = row.querySelector('[data-group-body]');
      if (expanded.has(id)) {
        expanded.get(id).request?.abort();
        expanded.delete(id);
        body.querySelector('[data-records]').replaceChildren();
        body.querySelector('[data-record-pager]').replaceChildren();
        body.hidden = true;
        button.setAttribute('aria-expanded', 'false');
      } else {
        expanded.set(id, { page: 1 });
        body.hidden = false;
        button.setAttribute('aria-expanded', 'true');
        loadRecords(id, 1);
      }
    }

    function renderGroups(data) {
      const visible = new Set(data.items.map(item => String(item.institution_id)));
      for (const row of Array.from(list.children)) {
        if (visible.has(row.dataset.org)) continue;
        expanded.get(row.dataset.org)?.request?.abort();
        expanded.delete(row.dataset.org);
        row.remove();
      }
      const early = selection.status === 'waiting';
      data.items.forEach((item, index) => {
        const id = String(item.institution_id);
        let row = groupRow(id);
        if (!row) {
          row = root.ownerDocument.createElement('section');
          row.className = 'chart-org';
          row.dataset.org = id;
          row.innerHTML = `<button type="button" class="chart-org-toggle" data-expand-org aria-expanded="false"><b></b><span></span><time></time></button>
            <div data-group-body hidden><div data-record-feedback role="status"></div>${recordHeading}<div data-records></div><div data-record-pager></div></div>`;
          row.querySelector('[data-expand-org]').onclick = () => toggle(id);
        }
        const button = row.querySelector('[data-expand-org]');
        button.querySelector('b').textContent = item.institution_name;
        button.querySelector('span').textContent = `${number.format(item.count)} 条`;
        const time = button.querySelector('time');
        time.dateTime = item.display_at || '';
        time.textContent = item.display_at ? `${early ? '最早' : '最近'} ${item.display_at.slice(5, 16).replace('T', ' ')}` : '';
        if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
      });
    }

    async function loadGroups(refresh = false) {
      if (!selection || !active()) return;
      groupRequest?.abort();
      const request = groupRequest = new AbortController();
      feedback.textContent = '正在加载机构明细…';
      list.setAttribute('aria-busy', 'true');
      const params = { ...selection, view: 'groups', page: groupPage };
      try {
        const data = await requests.details(params, request.signal, refresh);
        if (!active() || request.signal.aborted) return;
        groupPage = data.pagination.page;
        const key = JSON.stringify(data);
        if (key !== fingerprint) {
          const options = new Set(data.platforms);
          if (selection.platform) options.add(selection.platform);
          platforms.innerHTML = '<option value="">全部平台</option>' + Array.from(options, value =>
            `<option value="${escape(value)}">${escape(platformName(value))}</option>`).join('');
          platforms.value = selection.platform;
          renderGroups(data);
          setPager(pager, data.pagination, '机构列表', page => { groupPage = page; return loadGroups(); });
          fingerprint = key;
        }
        feedback.textContent = data.record_total
          ? `${number.format(data.pagination.total)} 家机构 · ${number.format(data.record_total)} 条记录`
          : '没有符合条件的明细。';
        requests.prefetch(params, data.pagination);
      } catch (error) {
        if (active() && !request.signal.aborted) showError(feedback, error, () => loadGroups(true));
        return;
      } finally {
        if (groupRequest === request) list.removeAttribute('aria-busy');
      }
      if (refresh && active() && !request.signal.aborted) {
        await Promise.all(Array.from(expanded, ([id, entry]) => loadRecords(id, entry.page)));
      }
    }

    function applyFilters() {
      clearTimeout(debounce);
      if (!selection) return;
      const q = search.value.trim(), platform = platforms.value;
      const reason = selection.band === 'unknown' ? reasons?.value || '' : '';
      if (q === selection.q && platform === selection.platform && reason === (selection.unknown_reason || '')) return;
      selection = { ...selection, q, platform };
      if (reason) selection.unknown_reason = reason;
      else delete selection.unknown_reason;
      resetRows();
      groupPage = 1;
      loadGroups();
    }

    function resetRows() {
      for (const entry of expanded.values()) entry.request?.abort();
      expanded.clear();
      fingerprint = '';
      list.replaceChildren();
      pager.replaceChildren();
    }

    search.oninput = event => {
      clearTimeout(debounce);
      if (!event.isComposing) debounce = setTimeout(applyFilters, 200);
    };
    search.oncompositionend = () => { clearTimeout(debounce); debounce = setTimeout(applyFilters, 200); };
    search.onkeydown = event => { if (event.key === 'Enter' && !event.isComposing) applyFilters(); };
    platforms.onchange = applyFilters;
    if (reasons) reasons.onchange = applyFilters;
    return {
      start,
      close,
      refresh: () => loadGroups(true),
    };
  }

  globalThis.UICDashboardChartGroups = { mount, markup: filterMarkup(), filterMarkup };
})();
