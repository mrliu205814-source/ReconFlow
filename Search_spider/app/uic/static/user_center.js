(function (root, factory) {
  'use strict';
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.UICUserCenter = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';
  let active = null;
  const current = ctx => !ctx.isCurrent || ctx.isCurrent();
  const canManage = ctx => Boolean(ctx.getUser()?.is_superadmin);

  function filterUsers(users, filters = {}) {
    const search = String(filters.search || '').trim().toLocaleLowerCase();
    return (users || []).filter(user => {
      if (search && ![user.user_id, user.username, user.display_name].some(value => String(value ?? '').toLocaleLowerCase().includes(search))) return false;
      if (filters.status === 'enabled' && !user.enabled) return false;
      if (filters.status === 'disabled' && user.enabled) return false;
      return !filters.module || user.is_superadmin || (user.modules || []).some(module => module.module_code === filters.module);
    });
  }
  function moduleOptions(users) {
    const modules = new Map();
    users.forEach(user => (user.modules || []).forEach(module => modules.set(module.module_code, module.display_name || module.module_code)));
    return [...modules].sort((a, b) => a[1].localeCompare(b[1]));
  }
  function userModules(ctx, user) {
    return user.is_superadmin ? '<span class="tag blue">全部服务模块</span>' : (user.modules || []).map(module => `<span class="tag">${ctx.escapeHtml(module.display_name || module.module_code)}</span>`).join('') || '<span class="warning-text">未分配</span>';
  }
  function userRows(ctx, users, filters, blocked = false) {
    const escape = ctx.escapeHtml;
    return filterUsers(users, filters).map(user => `<tr><td>#${escape(user.user_id)}</td><td><button type="button" class="button secondary small" data-user-detail="${escape(user.user_id)}">${escape(user.username)}</button><small class="cell-subtitle">${escape(user.is_superadmin ? '超级管理员' : user.display_name || user.username)}</small></td><td>${userModules(ctx, user)}</td><td><span class="status ${user.enabled ? 'enabled' : ''}">${user.enabled ? '启用' : '停用'}</span></td><td>${ctx.formatTime(user.last_login_at)}</td><td><div class="button-row"><button type="button" class="button secondary small" data-user-detail="${escape(user.user_id)}" ${blocked ? 'disabled' : ''}>详情</button>${canManage(ctx) ? `<button type="button" class="button secondary small" data-reset-user="${escape(user.user_id)}" ${blocked ? 'disabled' : ''}>重置密码</button>${user.is_superadmin ? '' : `<button type="button" class="button secondary small" data-toggle-user="${escape(user.user_id)}" ${blocked ? 'disabled' : ''}>${user.enabled ? '停用' : '启用'}</button><button type="button" class="button danger small" data-delete-user="${escape(user.user_id)}" ${blocked ? 'disabled' : ''}>删除用户</button>`}` : ''}</div></td></tr>`).join('') || '<tr><td colspan="6" class="empty">暂无符合条件的用户</td></tr>';
  }


  const sendingHandoffs = new Set();
  function handoffRequestId() {
    if (root.crypto.randomUUID) return root.crypto.randomUUID();
    const bytes = root.crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
  }
  function handoffJobs(ctx, content, refresh, users) {
    const storageKey = 'uic:user-handoff:' + ctx.getUser().user_id;
    const live = () => current(ctx) && canManage(ctx);
    const activeJob = job => ['pending', 'running'].includes(job.status);
    const labels = {pending: '已排队', running: '执行中', succeeded: '已完成', failed: '失败'};
    let drafts = {}, items = [], listError = '', loaded = false, timer, revision = 0, polls = 0;
    const seenCompleted = new Set();

    function readDrafts() {
      try { drafts = JSON.parse(root.sessionStorage.getItem(storageKey) || '{}') || {}; } catch (_) {}
      return Object.values(drafts);
    }
    function saveDraft(id, value) {
      readDrafts();
      if (value) drafts[id] = value;
      else delete drafts[id];
      try { root.sessionStorage.setItem(storageKey, JSON.stringify(drafts)); } catch (_) {}
    }
    function show() {
      if (!live()) return;
      const host = content.querySelector('[data-handoff-jobs]');
      if (!host) return;
      const escape = ctx.escapeHtml;
      const records = readDrafts().filter(draft => !items.some(job => job.job_id === draft.body.request_id));
      const rows = [...records.map(draft => {
        const id = draft.body.request_id, sending = sendingHandoffs.has(id);
        const status = draft.job ? labels[draft.job.status] : sending ? '正在提交' : draft.rejected ? '提交失败' : '尚未确认受理';
        const retry = !draft.job && !sending && !draft.rejected ? `<button type="button" class="button secondary small" data-handoff-resend="${escape(id)}">重试提交</button>` : '';
        return {source: draft.source_name, target: draft.successor_name, status, detail: draft.job?.message || draft.error, retry};
      }), ...items.map(job => ({
        source: job.source_name || '#' + job.user_id, target: job.successor_name || '#' + job.successor_user_id,
        status: labels[job.status] || job.status, detail: [job.message, ...(job.blocking_reasons || []).map(reason => reason.message)].filter((message, i, all) => message && all.indexOf(message) === i).join('；'),
      }))];
      const empty = listError ? '' : `<p class="muted">${loaded ? '暂无交接记录' : '正在读取交接状态…'}</p>`;
      host.innerHTML = `<div class="panel-head"><h2>最近的用户交接</h2><button type="button" class="button secondary small" data-handoff-jobs-refresh>刷新状态</button></div><div class="panel-body">${listError ? `<p class="field-error" role="alert">${escape(listError)}</p>` : ''}${rows.length ? `<ul>${rows.map(row => `<li><strong>${escape(row.source)} → ${escape(row.target)}</strong> · ${escape(row.status)}${row.detail ? ' · ' + escape(row.detail) : ''} ${row.retry || ''}</li>`).join('')}</ul>` : empty}</div>`;
      host.querySelector('[data-handoff-jobs-refresh]').onclick = () => {polls = 0; return load();};
      host.querySelectorAll('[data-handoff-resend]').forEach(button => {button.onclick = () => {
        const draft = readDrafts().find(item => item.body.request_id === button.dataset.handoffResend);
        if (live() && draft && root.confirm(`重新提交“${draft.source_name}”交接给“${draft.successor_name}”并删除原账号的请求吗？`)) return send(draft);
      };});
    }
    function poll() {
      root.clearTimeout(timer);
      const outstanding = items.some(activeJob) || readDrafts().some(draft => sendingHandoffs.has(draft.body.request_id) || draft.job && activeJob(draft.job));
      if (!live() || polls >= 60 || !(outstanding || listError)) return;
      timer = root.setTimeout(() => {if (live()) {polls++; void load();}}, Math.min(15000, 2000 + polls * 1000));
    }
    async function refreshCompleted(jobs) {
      const completed = jobs.filter(job => job.status === 'succeeded' && !seenCompleted.has(job.job_id) && users().some(user => Number(user.user_id) === Number(job.user_id)));
      if (!completed.length) return;
      completed.forEach(job => seenCompleted.add(job.job_id));
      await refresh('用户交接删除');
    }
    async function load() {
      if (!live()) return;
      const request = ++revision;
      root.clearTimeout(timer);
      try {
        const response = await ctx.api('/api/uic/user-handoff-jobs');
        if (!live() || request !== revision) return;
        const recent = response.items || [];
        const tracked = new Set(items.filter(activeJob).map(job => job.job_id));
        for (const draft of readDrafts()) {
          if (!draft.rejected && !sendingHandoffs.has(draft.body.request_id)) tracked.add(draft.body.request_id);
        }
        for (const job of recent) tracked.delete(job.job_id);
        // A busy account can have more jobs than the recent list includes.
        const extra = await Promise.all([...tracked].map(async id => {
          try {return (await ctx.api('/api/uic/user-handoff-jobs/' + encodeURIComponent(id))).job;}
          catch (error) {if (error.status === 404) return null; throw error;}
        }));
        if (!live() || request !== revision) return;
        items = [...recent, ...extra.filter(Boolean)];
        loaded = true; listError = '';
        for (const draft of readDrafts()) {
          const job = items.find(item => item.job_id === draft.body.request_id);
          if (job) saveDraft(job.job_id, activeJob(job) ? {...draft, job} : null);
        }
        show();
        await refreshCompleted(items);
      } catch (error) {
        if (!live() || request !== revision) return;
        listError = '交接状态刷新失败。' + error.message;
        show();
      } finally { if (live() && request === revision) poll(); }
    }
    async function send(draft) {
      const id = draft.body.request_id;
      if (!live() || sendingHandoffs.has(id)) return;
      sendingHandoffs.add(id);
      saveDraft(id, draft);
      show();
      polls = 0;
      poll();
      const controller = new AbortController();
      const timeout = root.setTimeout(() => controller.abort(), 30000);
      try {
        const result = await ctx.api(`/api/uic/users/${draft.user_id}/handoff-jobs`, {method: 'POST', keepalive: true, signal: controller.signal, body: draft.body});
        if (result.job?.job_id !== id || !labels[result.job.status]) throw new Error('未收到有效交接回执');
        // A status read can finish before the POST response arrives.
        const job = items.find(item => item.job_id === id && !activeJob(item)) || result.job;
        if (readDrafts().some(item => item.body.request_id === id)) saveDraft(id, {...draft, job});
        if (!live()) return;
        revision++;
        items = [job, ...items.filter(item => item.job_id !== job.job_id)];
        show();
        ctx.toast(`交接${labels[job.status]}：${draft.source_name} → ${draft.successor_name}`);
        await refreshCompleted([job]);
      } catch (error) {
        const rejected = error.status >= 400 && error.status < 500 && ![408, 429].includes(error.status);
        if (readDrafts().some(item => item.body.request_id === id)) saveDraft(id, {...draft, rejected, error: controller.signal.aborted ? '等待提交回执超时' : error.message});
      } finally {
        root.clearTimeout(timeout);
        sendingHandoffs.delete(id);
        if (live()) {show(); void load();}
      }
    }
    function submit(user, target, fingerprint) {
      const id = Number(user.user_id);
      const existing = readDrafts().find(draft => draft.user_id === id);
      if (items.some(job => Number(job.user_id) === id && activeJob(job)) || existing?.job && activeJob(existing.job) || existing && sendingHandoffs.has(existing.body.request_id)) {
        ctx.toast('该账号已有交接正在处理，请查看最近的用户交接。'); return;
      }
      if (existing && !existing.rejected && !existing.job) {
        ctx.toast('上次提交尚未确认受理，请在最近的用户交接中刷新状态或重试提交。'); return;
      }
      if (existing) saveDraft(existing.body.request_id, null);
      const body = {successor_user_id: Number(target.user_id), request_id: handoffRequestId()};
      if (fingerprint) body.expected_fingerprint = fingerprint;
      return send({user_id: id, source_name: user.username, successor_name: target.username, body});
    }
    return {show, load, submit};
  }

  async function render(ctx) {
    const content = root.document.querySelector('#content');
    ctx.setCrumb('用户管理');
    const state = {users: [], filters: {search: '', status: '', module: ''}, scrollTop: 0, request: 0, listError: '', completedMessage: '', busy: false, actionError: ''};
    const jobs = canManage(ctx) ? handoffJobs(ctx, content, refresh, () => state.users) : null;
    async function refresh(completedMessage = '') {
      const request = ++state.request;
      if (completedMessage) state.completedMessage = completedMessage;
      let result;
      try {result = await ctx.api('/api/uic/users');}
      catch (error) {
        if (!current(ctx) || request !== state.request) return false;
        const completion = state.completedMessage ? `${state.completedMessage}已完成，` : '';
        state.listError = `${completion}列表刷新失败。当前列表可能已过期，请重试列表加载；无需重复提交账号操作。${error.message ? `（${error.message}）` : ''}`;
        draw();
        return false;
      }
      if (!current(ctx) || request !== state.request) return false;
      state.users = result.users || [];
      state.listError = ''; state.completedMessage = '';
      draw();
      return true;
    }
    function draw() {
      if (!current(ctx)) return;
      const escape = ctx.escapeHtml, admin = canManage(ctx);
      const rows = userRows(ctx, state.users, state.filters, state.busy || Boolean(state.listError && state.completedMessage));
      const listErrorHtml = state.listError ? `<div class="field-error" role="alert" data-user-list-error>${escape(state.listError)}<div class="button-row"><button class="button secondary small" type="button" data-user-list-retry>重试列表加载</button></div></div>` : '';
      content.innerHTML = `${ctx.pageTitle('用户管理', '查看全部账号和直属服务模块，点击详情查看账号信息。')}${admin ? '<section class="panel" data-handoff-jobs aria-label="最近的用户交接"></section>' : ''}<section class="panel"><div class="panel-head"><h2>用户列表</h2>${admin ? '<button id="createUser" type="button" class="button">创建用户</button>' : '<span class="muted">只读</span>'}</div><div class="panel-body">${listErrorHtml}${state.actionError ? `<div class="field-error" role="alert">${escape(state.actionError)}</div>` : ''}<div class="grid-3 user-center-filters"><div class="field"><label for="userSearch">搜索用户</label><input id="userSearch" class="input" type="search" placeholder="用户名、显示名称或 ID" value="${escape(state.filters.search)}"></div><div class="field"><label for="userStatusFilter">账号状态</label><select id="userStatusFilter" class="select"><option value="">全部状态</option><option value="enabled">启用</option><option value="disabled">停用</option></select></div><div class="field"><label for="userModuleFilter">直属服务模块</label><select id="userModuleFilter" class="select"><option value="">全部模块</option>${moduleOptions(state.users).map(([code, name]) => `<option value="${escape(code)}">${escape(name)}</option>`).join('')}</select></div></div></div><div class="table-wrap" data-user-list-scroll><table class="table user-list-table" aria-busy="${state.busy}"><thead><tr><th>ID</th><th>用户名</th><th>直属服务模块</th><th>状态</th><th>最近登录</th><th>操作</th></tr></thead><tbody>${rows || '<tr><td colspan="6" class="empty">暂无符合条件的用户</td></tr>'}</tbody></table></div></section>`;
      jobs?.show();
      const search = content.querySelector('#userSearch'), status = content.querySelector('#userStatusFilter'), module = content.querySelector('#userModuleFilter');
      status.value = state.filters.status; module.value = state.filters.module;
      const scroller = content.querySelector('[data-user-list-scroll]'); scroller.scrollTop = state.scrollTop;
      const retry = content.querySelector('[data-user-list-retry]');
      if (retry) retry.onclick = async () => {
        if (!current(ctx) || state.busy) return;
        state.scrollTop = scroller.scrollTop;
        state.busy = true; retry.disabled = true;
        try {await refresh();} finally {state.busy = false; draw();}
      };
      // Updating only table rows keeps the search input and its cursor stable.
      function applyFilters() {
        if (!current(ctx)) return;
        state.filters = {search: search.value, status: status.value, module: module.value};
        state.scrollTop = scroller.scrollTop;
        content.querySelector('tbody').innerHTML = userRows(ctx, state.users, state.filters, state.busy || Boolean(state.listError && state.completedMessage));
        bindDetails();
      }
      search.oninput = applyFilters; status.onchange = applyFilters; module.onchange = applyFilters;
      function bindDetails() {
        content.querySelectorAll('[data-user-detail]').forEach(button => {button.onclick = () => {
          if (!current(ctx) || state.busy || (state.listError && state.completedMessage)) return;
          state.scrollTop = scroller.scrollTop;
          return openUserDialog(ctx, state.users.find(user => String(user.user_id) === button.dataset.userDetail), button, refresh, jobs);
        };});
        ['reset', 'toggle', 'delete'].forEach(kind => content.querySelectorAll(`[data-${kind}-user]`).forEach(button => {
          button.onclick = async () => {
            if (!current(ctx) || !canManage(ctx) || state.busy || (state.listError && state.completedMessage)) return;
            const user = state.users.find(item => String(item.user_id) === button.dataset[`${kind}User`]);
            if (!user || (user.is_superadmin && kind !== 'reset')) return;
            if (active && !active.close('replace')) return;
            state.scrollTop = scroller.scrollTop;
            if (kind === 'delete') return openUserDialog(ctx, user, button, refresh, jobs, true);
            let operation;
            try {operation = accountOperation(user, kind);} catch (error) {state.actionError = error.message; draw(); return;}
            if (!operation) return;
            state.busy = true; state.actionError = ''; draw();
            try {
              await ctx.api(`/api/uic/users/${user.user_id}`, operation.options);
              if (!current(ctx)) return;
              ctx.toast(operation.message);
              await refresh(operation.completedMessage || '密码重置');
            } catch (error) {if (current(ctx)) state.actionError = error.message;}
            finally {state.busy = false; if (current(ctx)) draw();}
          };
        }));
      }
      bindDetails();
      const create = content.querySelector('#createUser');
      if (create) create.onclick = () => {
        if (!current(ctx) || !canManage(ctx) || state.busy || (state.listError && state.completedMessage)) return;
        state.scrollTop = scroller.scrollTop;
        return openUserDialog(ctx, null, create, refresh, jobs);
      };
    }
    await refresh();
    if (current(ctx)) void jobs?.load();
  }

  function accountOperation(user, kind) {
    if (kind === 'reset') {
      const password = root.prompt('请输入新的初始密码（至少 6 位）');
      if (!password) return null;
      if (password.length < 6) throw new Error('新密码至少需要 6 位');
      return root.confirm('确定重置该用户密码吗？') ? {options: {method: 'PATCH', body: {password}}, message: '密码已重置'} : null;
    }
    if (user.is_superadmin) return null;
    return root.confirm(`确定${user.enabled ? '停用' : '启用'}用户“${user.username}”吗？`) ? {options: {method: 'PATCH', body: {enabled: !user.enabled}}, message: '账号状态已更新', completedMessage: '账号状态更新', refresh: true} : null;
  }

  async function openUserDialog(ctx, user, trigger, refresh, jobs, handoffOnly = false) {
    if (!current(ctx) || (!user && !canManage(ctx))) return;
    if (active && !active.close('replace')) return;
    const escape = ctx.escapeHtml;
    let busy = false, form = null, baseline = '', dialog, formError;
    const live = () => current(ctx) && active === dialog && dialog.isOpen();
    function fingerprint() {
      if (!form) return '';
      return JSON.stringify([form.querySelector('[name="username"]').value, ...Array.from(form.querySelectorAll('[name="module_codes"]')).map(input => [input.value, input.checked])]);
    }
    const isDirty = () => Boolean(form && (fingerprint() !== baseline || form.querySelector('[name="password"]').value));
    const detailHtml = user ? `<div class="user-center-detail"><dl class="detail-grid"><dt>ID</dt><dd>#${escape(user.user_id)}</dd><dt>用户名</dt><dd>${escape(user.username)}</dd><dt>显示名称</dt><dd>${escape(user.display_name || '—')}</dd><dt>权限</dt><dd>${user.is_superadmin ? '超级管理员' : '普通用户'}</dd><dt>直属服务模块</dt><dd>${userModules(ctx, user)}</dd><dt>账号状态</dt><dd>${user.enabled ? '启用' : '停用'}</dd><dt>最近登录</dt><dd>${ctx.formatTime(user.last_login_at)}</dd></dl>${canManage(ctx) ? `<div class="button-row"><button type="button" class="button" data-edit-user="${escape(user.user_id)}">编辑用户</button></div>` : '<p class="muted">只读账号详情</p>'}</div>` : '<p class="muted">正在加载账号配置…</p>';
    dialog = root.UICLayoutDialog.open({title: user ? `用户详情：${user.username}` : '创建用户', bodyHtml: detailHtml, trigger,
      isDirty,
      isBusy: () => busy,
      onClose: () => {
        if (form) {form.querySelector('[name="password"]').value = ''; form.onsubmit = null;}
        if (active === dialog) active = null;
      }});
    active = dialog;
    if (handoffOnly && user && !user.is_superadmin && canManage(ctx)) {
      dialog.setTitle(`交接并删除用户：${user.username}`);
      dialog.body.innerHTML = '<small class="field-error" role="alert" data-handoff-error hidden></small><button type="button" class="button secondary small" data-handoff-retry hidden>重试加载交接</button><div data-handoff-panel></div>';
      dialog.body.querySelector('[data-handoff-retry]').onclick = startHandoff;
      formError = dialog.body.querySelector('[data-handoff-error]');
      await startHandoff();
    } else if (user) {
      const edit = dialog.body.querySelector('[data-edit-user]');
      if (edit) edit.onclick = editUser;
    } else await editUser();

    async function startHandoff() {
      const retry = dialog.body.querySelector('[data-handoff-retry]');
      const helpers = root.UICUserForm;
      if (!live() || busy || !canManage(ctx) || user.is_superadmin) return;
      busy = true; formError.hidden = true;
      if (retry) retry.hidden = true;
      try {
        const directory = await ctx.api('/api/uic/users');
        if (!live()) return;
        // Eligibility depends on the assignments actually transferred, not
        // every module once granted to the source. Preview is authoritative.
        const candidates = (directory.users || []).filter(item => item.enabled && !item.deleted && Number(item.user_id) !== Number(user.user_id));
        const panel = dialog.body.querySelector('[data-handoff-panel]');
        panel.innerHTML = `<div class="user-handoff"><p>将当前职责交接给接收人，再删除账号。历史提交人、请求和已执行记录会保留。</p><div class="field"><label for="userHandoffSuccessor">接收人（启用账号，交接时校验实际执行权限）</label><select id="userHandoffSuccessor" class="select" data-handoff-successor><option value="">请选择接收人</option>${candidates.map(item => `<option value="${escape(item.user_id)}">${escape(item.display_name || item.username)}（${escape(item.username)}）</option>`).join('')}</select></div><div class="button-row"><button type="button" class="button secondary" data-handoff-preview>预览交接影响</button><button type="button" class="button danger" data-handoff-apply hidden>确认交接并删除</button></div><p class="muted" data-handoff-impact role="status">选择接收人后可直接确认交接，也可先查看影响。${candidates.length ? '' : '暂无可选的启用账号。'}</p></div>`;
        const successor = panel.querySelector('[data-handoff-successor]'), preview = panel.querySelector('[data-handoff-preview]'), apply = panel.querySelector('[data-handoff-apply]'), impact = panel.querySelector('[data-handoff-impact]');
        let plan = null, planFor = null;
        const selectedUser = () => candidates.find(item => Number(item.user_id) === Number(successor.value));
        function updateActions() {
          const selected = selectedUser();
          preview.disabled = busy || !selected;
          apply.hidden = !selected;
          apply.disabled = busy || !selected || (planFor === Number(successor.value) && !plan?.can_apply);
        }
        successor.onchange = () => {
          plan = null; planFor = null;
          formError.hidden = true;
          impact.textContent = selectedUser() ? '可直接确认交接并删除，或先预览交接影响。' : '请选择接收人。';
          updateActions();
        };
        async function loadPlan(id) {
          const result = await ctx.api(`/api/uic/users/${user.user_id}/handoff-preview`, {method: 'POST', body: {successor_user_id: id}});
          if (!live() || Number(successor.value) !== id || !canManage(ctx)) return null;
          plan = result.handoff;
          planFor = id;
          const counts = plan.counts || {};
          impact.textContent = `交接 ${plan.source?.username || user.username} → ${plan.successor?.username || selectedUser()?.username}：机构模块负责人 ${counts.module_owners || 0} 项，排期 ${counts.schedules || 0} 条（执行人 ${counts.schedule_executors || 0}、业务负责人 ${counts.schedule_primary_owners || 0}），当前任务 ${counts.current_tasks || 0} 条，提交记录 ${counts.submissions || 0} 条。` + (plan.blocking_reasons || []).map(item => item.message).join('；');
          return plan;
        }
        async function handoff(deleting) {
          const target = selectedUser();
          if (!live() || busy || !target || !canManage(ctx) || user.is_superadmin) return;
          const id = Number(target.user_id);
          if (deleting) {
            if (planFor === id && !plan?.can_apply) return;
            if (isDirty() && !root.confirm('当前有未保存的用户名、服务模块或新密码修改。交接将丢弃这些修改，确定继续吗？')) return;
            if (!root.confirm(`确定将“${user.username}”的当前职责交接给“${target.username}”并删除原账号吗？可在用户管理中查看后台处理结果。`)) return;
            dialog.close('submitted', true);
            return jobs.submit(user, target, planFor === id ? plan?.fingerprint : null);
          }
          busy = true; successor.disabled = true; formError.hidden = true;
          helpers.setSubmitState(preview, true, '正在预览');
          updateActions();
          try {
            await loadPlan(id);
          } catch (error) {
            plan = null; planFor = null;
            if (live()) {
              impact.textContent = '可以重新确认交接，或预览最新影响。';
              helpers.showInlineError({errorNode: formError, field: form || dialog.body, message: error.message});
            }
          } finally {
            busy = false; successor.disabled = false;
            helpers.setSubmitState(preview, false); updateActions();
          }
        }
        preview.disabled = true;
        preview.onclick = () => handoff(false);
        apply.onclick = () => handoff(true);
      } catch (error) {if (live()) {if (retry) retry.hidden = false; helpers.showInlineError({errorNode: formError, field: form || dialog.body, message: error.message});}}
      finally {busy = false;}
    }

    async function editUser() {
      if (!live() || busy || !canManage(ctx)) return;
      busy = true;
      try {
        const definitionData = await ctx.cachedApi('service-definitions', '/api/uic/service-definitions', 120000);
        if (!live() || !canManage(ctx)) return;
        const modules = (definitionData.modules || []).filter(module => module.enabled);
        const allModuleCodes = modules.map(module => module.module_code), protectedAdmin = Boolean(user?.is_superadmin);
        dialog.setTitle(user ? `编辑用户：${user.username}` : '创建用户');
        dialog.body.innerHTML = `<form id="userForm"><div class="grid-2"><div class="field"><label for="userDialogUsername">用户名</label><input id="userDialogUsername" class="input" name="username" value="${escape(user?.username || '')}" required autocomplete="off"></div><div class="field"><label for="userDialogPassword">${user ? '新密码（留空不修改）' : '初始密码'}</label><input id="userDialogPassword" class="input" name="password" type="password" minlength="6" ${user ? '' : 'required'} autocomplete="new-password"></div></div><div class="field user-module-field" data-user-module-field tabindex="-1"><div class="field-label-row"><label>直属服务模块（至少一个，可多选）</label><button type="button" class="button secondary small" data-select-all-modules ${protectedAdmin ? 'disabled' : ''}>${protectedAdmin ? '已全选' : '全选'}</button></div><div class="checkbox-grid">${modules.map(module => `<label class="check"><input type="checkbox" name="module_codes" value="${escape(module.module_code)}" ${protectedAdmin || (user?.modules || []).some(item => item.module_code === module.module_code) ? 'checked' : ''} ${protectedAdmin ? 'disabled' : ''}>${escape(module.display_name)}</label>`).join('')}</div><small class="field-hint">${protectedAdmin ? '超级管理员拥有全部服务模块，不能在此降级或取消全选。' : user ? '全选并保存会将普通用户升级为超级管理员；保存前需要确认。' : '全选为新用户分配当前全部服务模块；新建用户不会创建为超级管理员。'}</small><small id="userModuleError" class="field-error" hidden>请至少选择一个服务模块</small></div><small id="userFormError" class="field-error" role="alert" hidden></small><div class="button-row form-actions"><button id="userSubmit" class="button" type="submit">${user ? '保存修改' : '创建用户'}</button><button type="button" class="button secondary" data-uic-dialog-cancel>取消</button></div>${user ? `<div class="user-center-danger-zone"><h3>账号操作</h3><p class="muted">重置密码、切换账号状态和提交后台交接均需确认。</p><div class="button-row"><button type="button" class="button secondary" data-reset-user="${escape(user.user_id)}">重置密码</button>${protectedAdmin ? '' : `<button type="button" class="button ${user.enabled ? 'danger' : 'secondary'}" data-toggle-user="${escape(user.user_id)}">${user.enabled ? '停用' : '启用'}</button><button type="button" class="button danger" data-delete-user="${escape(user.user_id)}">交接并删除</button>`}</div><div data-handoff-panel></div></div>` : ''}</form>`;
        form = dialog.body.querySelector('#userForm');
        form.querySelector('[name="password"]').required = !user;
        const helpers = root.UICUserForm, submit = form.querySelector('#userSubmit'), moduleField = form.querySelector('[data-user-module-field]');
        const moduleError = form.querySelector('#userModuleError'), selectAll = form.querySelector('[data-select-all-modules]');
        formError = form.querySelector('#userFormError');
        function clearErrors() {moduleError.hidden = true; formError.hidden = true;}
        selectAll.onclick = () => {
          if (!live() || busy || protectedAdmin) return;
          const inputs = Array.from(form.querySelectorAll('[name="module_codes"]')), select = !inputs.every(input => input.checked);
          inputs.forEach(input => {input.checked = select;});
          selectAll.textContent = select ? (user ? '取消全选（将升级为超级管理员）' : '取消全选（分配全部服务模块）') : '全选';
          clearErrors();
        };
        form.querySelectorAll('input').forEach(input => {input.oninput = () => {formError.hidden = true;}; input.onchange = clearErrors;});
        baseline = fingerprint();
        form.onsubmit = async event => {
          event.preventDefault();
          if (!live() || busy || !canManage(ctx)) return;
          const data = new root.FormData(form), moduleCodes = data.getAll('module_codes');
          const promote = helpers.shouldPromoteUser({userId: user?.user_id, currentIsSuperadmin: protectedAdmin, moduleCodes, availableModuleCodes: allModuleCodes});
          if (!helpers.validateModuleSelection({moduleCodes, editingSuperadmin: protectedAdmin || promote, field: moduleField, errorNode: moduleError, firstCheckbox: moduleField.querySelector('[name="module_codes"]')}) || !form.reportValidity()) return;
          if (promote && !root.confirm(`保存后将升级为超级管理员：“${data.get('username')}”将拥有全部服务模块权限。确定继续吗？`)) return;
          const body = helpers.buildUserUpdatePayload({username: data.get('username'), password: data.get('password'), moduleCodes, promoteToSuperadmin: promote, includeModuleCodes: !protectedAdmin});
          busy = true; formError.hidden = true; helpers.setSubmitState(submit, true, user ? '正在保存' : '正在创建');
          try {
            const result = await ctx.api(user ? `/api/uic/users/${user.user_id}` : '/api/uic/users', {method: user ? 'PATCH' : 'POST', body});
            if (!live()) return;
            if (user && Number(user.user_id) === Number(ctx.getUser()?.user_id) && result.user) ctx.updateUser({...ctx.getUser(), ...result.user});
            ctx.toast(user ? '用户已更新' : '用户已创建');
            dialog.close('saved', true);
            if (current(ctx)) await refresh(user ? '用户保存' : '用户创建');
          } catch (error) {
            if (live()) helpers.showInlineError({errorNode: formError, field: form, message: error.message});
          } finally {busy = false; helpers.setSubmitState(submit, false);}
        };
        function bindAction(selector, action) {
          const button = form.querySelector(selector);
          if (!button) return;
          button.onclick = async () => {
            if (!live() || busy || !canManage(ctx)) return;
            let operation;
            try {operation = action();} catch (error) {helpers.showInlineError({errorNode: formError, field: form, message: error.message}); return;}
            if (!operation) return;
            if (operation.refresh && isDirty() && !root.confirm('当前有未保存的用户名、服务模块或新密码修改。继续账号操作将丢弃这些修改并关闭编辑器，确定继续吗？')) return;
            busy = true; formError.hidden = true;
            helpers.setSubmitState(button, true, '正在处理');
            try {
              await ctx.api(`/api/uic/users/${user.user_id}`, operation.options);
              if (!live()) return;
              ctx.toast(operation.message);
              if (operation.refresh) {dialog.close('saved', true); if (current(ctx)) await refresh(operation.completedMessage);}
            } catch (error) {if (live()) helpers.showInlineError({errorNode: formError, field: form, message: error.message});}
            finally {busy = false; helpers.setSubmitState(button, false);}
          };
        }
        bindAction('[data-reset-user]', () => accountOperation(user, 'reset'));
        if (!protectedAdmin && user) {
          bindAction('[data-toggle-user]', () => accountOperation(user, 'toggle'));
          const deleteButton = form.querySelector('[data-delete-user]');
          deleteButton.onclick = startHandoff;
        }
        form.querySelector('[name="username"]').focus();
      } catch (error) {
        if (live()) {
          ctx.toast(error.message || '账号配置加载失败');
          if (!user) dialog.close('load-error', true);
        }
      } finally {busy = false;}
    }
  }
  return {render, filterUsers, activeDialog: () => active};
});
