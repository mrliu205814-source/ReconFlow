/* Value-free timing only. Integration passes fixed labels, never URLs/content. */
(function (global) {
  'use strict';
  const labels = new Set(['home', 'institutions', 'institution_detail', 'realtime', 'scheduled',
    'task_detail', 'task_preview', 'documents', 'calendar', 'system', 'unknown',
    'bootstrap', 'reference', 'session', 'tasks', 'task_candidates', 'preview_status',
    'document_library', 'other']);
  const endpoint = '/api/uic/performance/telemetry';
  const maxQueue = 64;
  const maxBatch = 32;
  const queue = [];
  let getToken = () => '';
  let timer = null;
  let sending = false;
  let current = null;
  let serial = 0;
  const now = () => global.performance.now();
  const safeLabel = value => labels.has(value) ? value : 'unknown';
  const id = () => {
    if (global.crypto && global.crypto.randomUUID) return global.crypto.randomUUID();
    serial += 1;
    return 'timing-' + Date.now().toString(36) + '-' + serial.toString(36);
  };
  const duration = start => Math.round(Math.max(0, Math.min(now() - start, 3600000)) * 1000) / 1000;
  function schedule() {
    if (timer !== null || !queue.length) return;
    timer = global.setTimeout(() => { timer = null; void flush(); }, 4000);
  }
  function enqueue(row) {
    if (queue.length >= maxQueue) queue.shift();
    queue.push(row);
    schedule();
  }
  function configure(options) {
    getToken = options && typeof options.getToken === 'function' ? options.getToken : () => '';
  }
  function navigate(label) {
    current = { id: id(), label: safeLabel(label), start: now(), terminal: false, interactive: false };
    enqueue({ kind: 'navigation_start', navigation_id: current.id, label: current.label, duration_ms: 0 });
    return current;
  }
  function mark(kind, navigation) {
    const nav = navigation || current;
    if (!nav || nav.terminal || (kind === 'interactive' && nav.interactive)) return;
    if (kind === 'interactive') nav.interactive = true;
    if (kind === 'complete' || kind === 'error') nav.terminal = true;
    enqueue({ kind, navigation_id: nav.id, label: nav.label, duration_ms: duration(nav.start) });
  }
  function apiStart(label, navigation) {
    const nav = navigation || current;
    const requestId = id();
    const start = now();
    let done = false;
    function finish(status) {
      if (done) return;
      done = true;
      if (!nav) return;
      enqueue({ kind: 'api', navigation_id: nav.id, client_request_id: requestId,
        label: safeLabel(label), duration_ms: duration(start),
        status: Number.isInteger(status) && status >= 0 && status <= 599 ? status : 0 });
    }
    return { requestId, finish, fail: () => finish(0) };
  }
  const taskActions = new Set(['enter','mode_switch','filter','page_prev','page_next','page_jump_click','page_jump_enter','refresh_manual','refresh_auto','detail','runs']);
  const taskStages = new Set(['start','request_end','rows_applied','controls_ready','rendered','stale','cancelled']);
  const taskParts = new Set(['list','count','stats','detail','runs','rendered']);
  function taskCenter(sample) {
    if (!sample || !taskActions.has(sample.action) || !taskStages.has(sample.stage) || !taskParts.has(sample.part)) return;
    const safeId = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(value) ? value : undefined;
    const safeNumber = value => Number.isFinite(value) && value >= 0 && value <= 3600000 ? value : undefined;
    const navigationId = safeId(sample.navigation_id) || current?.id;
    const actionId = safeId(sample.action_id), requestId = safeId(sample.request_id);
    if (!navigationId || !actionId || !requestId) return;
    const row = {kind:'task_center', navigation_id:navigationId, label:'tasks', action:sample.action,
      stage:sample.stage, part:sample.part, action_id:actionId, client_request_id:requestId,
      generation:safeNumber(sample.generation) ?? 0, duration_ms:safeNumber(sample.duration_ms) ?? 0,
      cache:sample.cache === 'hit' ? 'hit' : 'miss'};
    for (const key of ['page','page_size','request_ms','summary_version']) {
      const value = safeNumber(sample[key]);if(value !== undefined)row[key]=value;
    }
    enqueue(row);
  }
  async function flush() {
    if (timer !== null) { global.clearTimeout(timer); timer = null; }
    if (sending || !queue.length) return;
    // Bound automatic delivery to at most one POST every four seconds. Explicit
    // flush is useful for pagehide/tests; server enforces the absolute limit.
    let token = '';
    try { token = getToken(); } catch (_) { queue.length = 0; return; }
    if (typeof token !== 'string' || !token) { queue.length = 0; return; }
    const batch = queue.splice(0, maxBatch);
    sending = true;
    try {
      await global.fetch(endpoint, { method: 'POST', credentials: 'same-origin', keepalive: true,
        headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token },
        body: JSON.stringify({ events: batch }) });
    } catch (_) {
      // Samples are disposable. Never retry or affect a business request.
    } finally {
      sending = false;
      schedule();
    }
  }
  global.UICPerformance = Object.freeze({ configure, navigate, apiStart,
    interactive: nav => mark('interactive', nav), complete: nav => mark('complete', nav),
    error: nav => mark('error', nav), taskCenter, currentNavigationId:()=>current?.id||'', flush });
  if (global.addEventListener) global.addEventListener('pagehide', () => { void flush(); });
})(window);
