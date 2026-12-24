(() => {
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});


  const checks = new WeakMap();
  function checkVersion(api) {
    const existing = checks.get(api);
    if (existing) return existing;
    // Both charts poll the same published version and share the in-flight read.
    const request = api('/api/uic/overview/chart-version');
    checks.set(api, request);
    const release = () => setTimeout(() => checks.delete(api), 250);
    request.then(release, release);
    return request;
  }

  function create(endpoint, api) {
    let summaryRequest;
    let version;
    let next;

    async function loadSummary(publish, force = false) {
      if (summaryRequest && !force) return false;
      summaryRequest?.abort();
      const controller = summaryRequest = new AbortController();
      try {
        if (!force && version != null && (await checkVersion(api)).version === version) {
          return !controller.signal.aborted;
        }
        if (controller.signal.aborted) return;
        const full = await api(`${endpoint}?days=7`, { signal: controller.signal });
        if (!controller.signal.aborted) {
          version = full.version;
          publish(full);
          return true;
        }
      } catch (error) {
        if (!controller.signal.aborted) throw error;
      } finally {
        if (summaryRequest === controller) summaryRequest = null;
      }
    }

    function clearNext() {
      next?.controller.abort();
      next = null;
    }

    const detailUrl = selection => `${endpoint}/details?${new URLSearchParams(selection)}`;

    function details(selection, signal, refresh) {
      const url = detailUrl(selection);
      if (!refresh && next?.url === url) {
        const entry = next;
        next = null;
        signal.addEventListener('abort', () => entry.controller.abort(), { once: true });
        return entry.result.then(data => data ?? (signal.aborted ? null : api(url, { signal })));
      }
      clearNext();
      return api(url, { signal });
    }

    function prefetch(selection, pagination) {
      clearNext();
      if (pagination.page >= pagination.pages) return;
      const url = detailUrl({ ...selection, page: pagination.page + 1 });
      const controller = new AbortController();
      const result = new Promise(resolve => setTimeout(resolve, 0)).then(() =>
        controller.signal.aborted ? null : api(url, { signal: controller.signal })).catch(() => null);
      next = { url, controller, result };
    }

    return { loadSummary, details, prefetch, clearNext, dispose() {
      summaryRequest?.abort();
      clearNext();
    } };
  }

  const escape = value => String(value ?? '').replace(/[&<>"']/g, char =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
  const clock = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  });

  function refreshMarkup(label) {
    return `<div class="chart-refresh"><small>页面可见时每 30 秒检查${label}更新 · 上次成功检查 <time data-last-check>—</time>（北京时间）</small>
      <button type="button" class="button secondary small" data-refresh>立即刷新</button>
      <span data-refresh-status role="status"></span></div>`;
  }

  function monitor(root, requests, active, publish, refreshDetails) {
    const status = root.querySelector('[data-refresh-status]');
    const checked = root.querySelector('[data-last-check]');
    let current = 0;
    let busy = false;
    async function check(force = false) {
      if (!active() || (busy && !force)) return;
      const attempt = ++current;
      busy = true;
      if (force) status.textContent = '正在刷新…';
      try {
        let receivedSummary = false;
        const ok = await requests.loadSummary(data => {
          if (!active() || attempt !== current) return;
          publish(data);
          receivedSummary = true;
        }, force);
        if (!ok || !active() || attempt !== current) return;
        const now = new Date();
        checked.dateTime = now.toISOString();
        checked.textContent = clock.format(now);
        // Every full summary read (including manual refresh) precedes the detail reads.
        if (receivedSummary) await refreshDetails();
        if (active() && attempt === current) status.textContent = '';
      } catch (error) {
        if (active() && attempt === current) status.textContent = `检查失败：${error.message || error}`;
      } finally {
        if (attempt === current) busy = false;
      }
    }
    const timer = setInterval(() => {
      if (active() && !document.hidden) check();
    }, 30_000);
    status.textContent = '正在读取图表…';
    check();
    return { refresh: () => check(true), dispose() { clearInterval(timer); requests.dispose(); } };
  }

  const platformNames = surveyPlatforms.labels;
  const dateText = value => value.slice(5, 10).replace('-', '/');
  const platformName = value => platformNames[value] || String(value || '');
  const stamp = value => value.length > 10
    ? `${dateText(value)} ${value.slice(11, 16)}` : dateText(value);

  function recordTime(item, usePlanned = false) {
    const actual = !usePlanned && item.started_at;
    const value = actual || item.planned_at;
    return { value, label: actual ? '实际开始' : '计划触发',
      text: value.slice(0, 10) === item.planned_at.slice(0, 10) ? value.slice(11, 16) : stamp(value) };
  }

  function recordWindows(item) {
    return (item.windows || []).map(({ start, end }) => `${stamp(start)} 至 ${stamp(end)}`);
  }

  globalThis.UICDashboardChartData = { create, escape, refreshMarkup, monitor, platformName, recordTime, recordWindows };
})();
