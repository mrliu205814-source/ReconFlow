(function (root, factory) {
  'use strict';
  const exports = factory();
  if (typeof module === 'object' && module.exports) module.exports = exports;
  else root.UICLayoutSwitch = exports;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';
  const preferenceKey = id => `uic_layout_preference:${encodeURIComponent(String(id))}`;
  const contextKey = id => `uic_layout_context:${encodeURIComponent(String(id))}`;
  function read(storage, key) { try { return storage?.getItem(key); } catch (_) { return null; } }
  function write(storage, key, value) { try { storage?.setItem(key, value); } catch (_) {} }
  function normalizeContext(value) {
    const source = value || {}, result = {};
    const choices = {page:['dashboard','institutions','tasks','services','users','tenants','audit','monitor','profile','system'], institutionView:['list','detail'], orgTab:['profile','config','service','skills','schedule'], taskTab:['realtime','scheduled'],taskCenterTab:['list','exceptions'],monitorTab:['realtime','scheduled','exceptions','system'],systemTab:['status','exceptions']};
    for (const [key, allowed] of Object.entries(choices)) if (allowed.includes(source[key])) result[key] = source[key];
    if (typeof source.currentOrg === 'string' && source.currentOrg.length <= 256) result.currentOrg = source.currentOrg;
    if (source.page === 'roles') result.page = 'users';
    if (!result.page) result.page = 'dashboard';
    return result;
  }
  function mapContext(value, layout) {
    const result = normalizeContext(value);
    if(layout==='new' && result.page==='institutions' && result.currentOrg && !result.institutionView)result.institutionView='detail';
    if (layout === 'new' && result.page === 'monitor') {
      const tab = result.monitorTab || 'scheduled'; delete result.monitorTab;
      if (tab === 'system' || (tab === 'exceptions' && result.systemTab === 'exceptions')) result.page = 'system';
      else { result.page = 'tasks'; delete result.systemTab; result.taskCenterTab = tab === 'exceptions' ? 'exceptions' : 'list'; if (tab !== 'exceptions') result.taskTab = tab; }
    } else if (layout === 'legacy' && (result.page === 'system' || (result.page === 'tasks' && result.taskCenterTab === 'exceptions'))) {
      if(result.page==='tasks')delete result.systemTab;
      result.monitorTab = result.page === 'system' ? 'system' : 'exceptions'; result.page = 'monitor'; delete result.taskCenterTab;
    }
    return result;
  }
  function isBusinessWrite(path, options = {}) {
    if (['GET','HEAD','OPTIONS'].includes(String(options.method || 'GET').toUpperCase())) return false;
    const pathname = String(path).split('?')[0];
    return !/(?:^|\/)(?:preview(?:-[a-z-]+)?|preflight|task-candidates|layout-policy|validate|resolve)(?:\/|$)/.test(pathname);
  }
  function createDirtyTracker() {
    const baselines = new WeakMap();
    const fieldsOf = form => Array.from(form.fields || form.elements || []).filter(field => ['INPUT','TEXTAREA','SELECT'].includes(field.tagName) || !field.tagName);
    const valueOf = field => field.type === 'checkbox' || field.type === 'radio' ? Boolean(field.checked) : field.multiple && field.selectedOptions ? Array.from(field.selectedOptions,option=>option.value).join('\u0000') : String(field.value || '');
    const savable = form => form.savable !== undefined ? form.savable : Boolean(form.querySelector('button[type="submit"],input[type="submit"],button:not([type])')) && form.id !== 'authForm';
    function capture(form, fields = fieldsOf(form), replace = false) {
      if (!savable(form)) return;
      let baseline = baselines.get(form); if (!baseline || replace) { baseline = new Map(); baselines.set(form,baseline); }
      for (const field of Array.from(fields)) if (!baseline.has(field)) baseline.set(field,valueOf(field));
    }
    function isDirty(forms) {
      return Array.from(forms).some(form => {
        if (!savable(form)) return false;
        const baseline = baselines.get(form); if (!baseline) return false;
        return fieldsOf(form).some(field => !['button','submit','hidden'].includes(field.type) && baseline.has(field) && valueOf(field) !== baseline.get(field));
      });
    }
    function draft(forms) {
      return Array.from(forms).filter(savable).flatMap(fieldsOf).filter(field => !['password','hidden','button','submit','file'].includes(field.type) && !/(password|token|secret|credential)/i.test(field.name || '') && (!['checkbox','radio'].includes(field.type) || field.checked)).map(field => ({name:String(field.name || field.getAttribute?.('aria-label') || field.id || '输入'), value:valueOf(field)}));
    }
    const snapshot = form => new Map(fieldsOf(form).map(field=>[field,valueOf(field)]));
    const commit = (form,values) => {
      if(!savable(form))return;
      const baseline=baselines.get(form)||new Map();for(const [field,value]of values)baseline.set(field,value);baselines.set(form,baseline);
    };
    return {capture,isDirty,draft,snapshot,commit};
  }
  function createController(deps) {
    const monotonic = deps.monotonic || (typeof globalThis.performance?.now === 'function' ? ()=>globalThis.performance.now() : null);
    let policy = null, serverAnchor = null, monotonicAnchor = 0, lastServerNow = null, failure = false, inFlight = null, switching = false, expired = false;
    const account = () => deps.account?.();
    function serverNow() {
      if(serverAnchor===null||!monotonic)return null;
      const predicted=serverAnchor+Math.max(0,monotonic()-monotonicAnchor);
      lastServerNow=Math.max(lastServerNow??predicted,predicted);
      return lastServerNow;
    }
    function status() {
      const expiresAt = policy?.expires_at && Number.isFinite(Date.parse(policy.expires_at)) ? Date.parse(policy.expires_at) : null;
      const preview = Boolean(policy?.preview);
      const currentServerTime=serverNow();
      const remainingMs = expiresAt === null || currentServerTime===null ? null : Math.max(0,expiresAt-currentServerTime);
      const timedValid = preview || (expiresAt !== null && Number.isFinite(Date.parse(policy?.server_time)) && remainingMs > 0);
      return {legacyAvailable:!expired && !failure && Boolean(policy?.legacy_available) && timedValid,preview,expiresAt,remainingMs,loading:!policy && !failure,unavailable:failure,expired:expired || Boolean(policy && !preview && (policy.legacy_available === false || remainingMs === 0))};
    }
    function tick() {
      const next = status();
      if (deps.currentLayout === 'legacy' && next.expired && !expired) { expired = true; deps.onExpired?.(next); }
      deps.onPolicy?.(status());
      return status();
    }
    async function refresh() {
      if (inFlight) return inFlight;
      inFlight = (async () => {
        try {
          const next = await deps.readPolicy();
          if (!next || typeof next.legacy_available !== 'boolean') throw new Error('invalid layout policy');
          policy = next; failure = false;
          if (monotonic && Number.isFinite(Date.parse(next.server_time))) {
            serverAnchor=Math.max(Date.parse(next.server_time),serverNow()??Date.parse(next.server_time));
            monotonicAnchor=monotonic();lastServerNow=serverAnchor;
          }
        } catch (_) { failure = true; }
        return tick();
      })();
      try { return await inFlight; } finally { inFlight = null; }
    }
    function preference() { const id = account(); return id != null && read(deps.localStorage,preferenceKey(id)) === 'legacy' ? 'legacy' : 'new'; }
    function remember(layout) { const id = account(); if (id != null && ['new','legacy'].includes(layout)) write(deps.localStorage,preferenceKey(id),layout); }
    function consumeContext() {
      const id = account(); if (id == null) return null;
      const key = contextKey(id), raw = read(deps.sessionStorage,key);
      try { deps.sessionStorage?.removeItem(key); } catch (_) {}
      if (!raw) return null;
      try { return mapContext(JSON.parse(raw),deps.currentLayout); } catch (_) { return null; }
    }
    async function switchTo(layout) {
      if (!['new','legacy'].includes(layout)) return 'unavailable';
      if (switching) return 'pending';
      if (deps.getBusy?.()) return 'busy';
      const id = account();
      if (id == null) {
        if(layout!=='new')return 'account-changed';
        if(deps.currentLayout==='new')return 'unchanged';
        // This explicit navigation carries neither a previous account's preference
        // nor its authenticated page context into the unauthenticated destination.
        deps.navigate('/uic/?layout=new');return 'switched';
      }
      switching = true;
      try {
        await refresh();
        if (id !== account()) return 'account-changed';
        if (deps.getBusy?.()) return 'busy';
        if (layout === 'legacy' && !status().legacyAvailable) return 'unavailable';
        if (deps.canLeave && !await deps.canLeave()) return 'cancelled';
        if (id !== account()) return 'account-changed';
        if (deps.getDirty?.() && !deps.confirm('有未保存的修改，切换布局将放弃这些修改。确定继续吗？')) return 'cancelled';
        if (deps.getBusy?.()) return 'busy';
        remember(layout);
        if (layout === deps.currentLayout) return 'unchanged';
        write(deps.sessionStorage,contextKey(id),JSON.stringify(normalizeContext(deps.getContext?.())));
        deps.navigate(`/uic/?layout=${layout}`);
        return 'switched';
      } finally { switching = false; }
    }
    return {refresh,tick,status,preference,remember,consumeContext,switchTo};
  }
  return {createController,normalizeContext,mapContext,isBusinessWrite,createDirtyTracker};
});
