(function (root, factory) {
  'use strict';
  const exports = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = exports;
  if (root) root.UICRuntime = exports;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  function createResourceCache({now = () => Date.now(), defaultTtlMs = 30000} = {}) {
    const entries = new Map();

    async function get(key, loader, ttlMs = defaultTtlMs) {
      const cacheKey = String(key);
      const current = entries.get(cacheKey);
      const timestamp = now();
      if (current?.value !== undefined && current.expiresAt > timestamp) return current.value;
      if (current?.promise) return current.promise;
      const promise = Promise.resolve().then(loader).then(value => {
        if (entries.get(cacheKey)?.promise === promise) {
          entries.set(cacheKey, {value, expiresAt: now() + Math.max(0, Number(ttlMs) || 0)});
        }
        return value;
      }).catch(error => {
        if (entries.get(cacheKey)?.promise === promise) entries.delete(cacheKey);
        throw error;
      });
      entries.set(cacheKey, {promise, expiresAt: 0});
      return promise;
    }

    function invalidate(prefixes) {
      const values = (Array.isArray(prefixes) ? prefixes : [prefixes]).map(String);
      for (const key of entries.keys()) {
        if (values.some(prefix => key === prefix || key.startsWith(prefix))) entries.delete(key);
      }
    }

    return {get, invalidate, clear: () => entries.clear(), has: key => entries.has(String(key))};
  }

  function invalidationKeysForMutation(method, path) {
    const verb = String(method || 'GET').toUpperCase();
    const cleanPath = String(path || '').split('?')[0];
    if (verb === 'GET') return [];
    if (/\/(?:preview|preflight)$/.test(cleanPath)) return [];
    const configurationKeys = ['institution-detail:', 'configuration-library:', 'task-candidates:organization'];
    const institutionAndConfigurationKeys = ['institutions', ...configurationKeys];
    if (/\/api\/uic\/institution-wizard$/.test(cleanPath)) {
      return ['institutions', 'institution-detail:', 'task-candidates:organization', 'task-lists:scheduled'];
    }
    if (/\/api\/uic\/descendant-copies\/[^/]+\/apply$/.test(cleanPath)) return configurationKeys;
    if (/\/api\/uic\/imports\/[^/]+\/confirm$/.test(cleanPath)) return institutionAndConfigurationKeys;
    if (/\/api\/uic\/configuration-library\/(?:keywords|surveys)$/.test(cleanPath)) return [];
    if (/\/api\/uic\/institutions\/[^/]+\/survey-query-generation\/options$/.test(cleanPath)) return [];
    if (/\/api\/uic\/ops-sync\/reviews(?:\/[^/]+\/(?:auto-update|mark-processed)|\/delete)$/.test(cleanPath)) {
      return ['institutions', 'institution-detail:', 'configuration-library:', 'task-candidates:organization'];
    }
    if (/\/api\/uic\/institutions\/[^/]+\/status$/.test(cleanPath)) {
      return ['institutions', 'institution-detail:', 'configuration-library:', 'task-candidates:organization', 'task-lists:scheduled'];
    }
    if (/\/api\/uic\/institutions\/[^/]+\/parent$/.test(cleanPath)) return ['institutions', 'institution-detail:'];
    if (/\/api\/uic\/institutions\/[^/]+\/(?:module-statuses|service-configs)\/[^/]+$/.test(cleanPath)) {
      return ['institution-detail:'];
    }
    if (/\/api\/uic\/(?:institution-media|institution-icons)\/[^/]+(?:\/restore)?$/.test(cleanPath)
      || /\/api\/uic\/institutions\/[^/]+\/(?:media|icons)(?:\/|$)/.test(cleanPath)
      || /\/api\/uic\/(?:service-records|list-entries)\/[^/]+(?:\/restore)?$/.test(cleanPath)
      || /\/api\/uic\/institutions\/[^/]+\/(?:service-records|lists)(?:\/|$)/.test(cleanPath)) {
      return ['institution-detail:'];
    }
    if (/\/api\/uic\/institutions\/[^/]+\/module-activations\/[^/]+$/.test(cleanPath)) {
      return ['institution-detail:', 'configuration-library:', 'task-candidates:organization', 'task-lists:scheduled'];
    }
    if (/\/api\/uic\/institutions\/[^/]+\/ops\/modules\/[^/]+$/.test(cleanPath)) {
      return ['institution-detail:'];
    }
    if (/\/api\/uic\/(?:keywords|keyword-groups|keyword-combinations|survey-queries)(?:\/|$)|\/api\/uic\/institutions\/[^/]+\/(?:keywords|keyword-groups|survey)/.test(cleanPath)) {
      return configurationKeys;
    }
    if (/\/api\/uic\/institutions(?:\/|$)/.test(cleanPath)) {
      return ['institutions', 'institution-detail:', 'task-candidates:organization'];
    }
    if (/\/api\/uic\/realtime\/tasks(?:\/|$)/.test(cleanPath)) return ['task-lists:realtime'];
    if (/\/api\/uic\/scheduled-tasks(?:\/|$)/.test(cleanPath)) return ['task-lists:scheduled'];
    if (/\/api\/uic\/service-definitions\/modules$/.test(cleanPath)
      || /\/api\/uic\/service-modules\/[^/]+\/status$/.test(cleanPath)) {
      return ['service-definitions', 'institution-detail:'];
    }
    if (/\/api\/uic\/(?:service-definitions|service-modules|service-fields)(?:\/|$)/.test(cleanPath)) {
      return ['service-definitions'];
    }
    return [];
  }

  function createTaskHistoryCache({resourceCache = createResourceCache(), ttlMs = 30000} = {}) {
    const prefix = mode => `task-lists:${String(mode)}`;
    const key = (mode, requestKey) => `${prefix(mode)}:${String(requestKey || '')}`;
    return {
      get: (mode, requestKey, loader) => resourceCache.get(key(mode, requestKey), loader, ttlMs),
      invalidate: mode => resourceCache.invalidate(prefix(mode)),
    };
  }

  async function loadTaskHistoryForMode({mode, realtimeUrl, scheduledUrl, request}) {
    const scheduled = String(mode) === 'scheduled';
    const response = await request(scheduled ? scheduledUrl : realtimeUrl);
    return scheduled ? {scheduledData:response} : {tasksData:response};
  }

  function buildScheduledTaskListUrl(state = {}) {
    const params = new URLSearchParams({
      page: String(Math.max(1, Number(state.page) || 1)),
      page_size: '20',
    });
    for (const key of ['q', 'org_name', 'module_code', 'status', 'creator', 'next_from', 'next_to', 'created_from', 'created_to', 'priority', 'execution_history', 'quick_view', 'recovery']) {
      const value = String(state[key] || '').trim();
      if (value) params.set(key, value);
    }
    return `/api/uic/scheduled-tasks?${params}`;
  }

  function createSessionIdentity(initialToken = '') {
    let epoch = 0, currentToken = String(initialToken || '');
    const capture = () => Object.freeze({epoch, token:currentToken});
    return {
      capture,
      transition(nextToken = '') { epoch += 1; currentToken=String(nextToken || ''); return capture(); },
      matches(snapshot, activeToken = currentToken) {
        return Boolean(snapshot) && snapshot.epoch === epoch && snapshot.token === currentToken
          && currentToken === String(activeToken || '');
      },
      token:() => currentToken,
    };
  }

  function createScopedDocument(root, {documentRef = root?.ownerDocument} = {}) {
    if (!root || typeof root.querySelector !== 'function' || typeof root.querySelectorAll !== 'function') {
      throw new TypeError('a mounted task root is required');
    }
    return {
      body:root,
      createElement:(...args) => documentRef.createElement(...args),
      querySelector:selector => root.querySelector(selector),
      querySelectorAll:selector => root.querySelectorAll(selector),
    };
  }

  function runAsyncSafely(operation, onError = () => {}) {
    return Promise.resolve().then(operation).catch(error => { onError(error); });
  }

  function scheduleStatusConflictOutcome(desiredEnabled, latestTask = {}) {
    const latestEnabled = Boolean(latestTask.enabled);
    if (latestEnabled === Boolean(desiredEnabled)) {
      if (!latestEnabled && latestTask.paused_reason_detail) {
        return {satisfied:true, isError:false, message:`任务已自动停用：${latestTask.paused_reason_detail}`};
      }
      return {satisfied:true, isError:false, message:latestEnabled ? '任务已启用' : '任务已停用'};
    }
    return {
      satisfied:false,
      isError:true,
      message:`任务状态已变化，请基于最新状态重新确认${desiredEnabled ? '启用' : '停用'}。`,
    };
  }

  function scheduledSubmissionLabel(run = {}) {
    if (run.submission_label) return String(run.submission_label);
    return ({reused:'复用未过期任务', created:'新建远端任务', mock:'测试任务'})[run.submission_hit_type] || '—';
  }

  return {createResourceCache, invalidationKeysForMutation, createTaskHistoryCache, loadTaskHistoryForMode, buildScheduledTaskListUrl, createSessionIdentity, createScopedDocument, runAsyncSafely, scheduleStatusConflictOutcome, scheduledSubmissionLabel};
});
