(function (root) {
  'use strict';

  const endpoint = '/api/uic/institution-reminders';
  const pageSize = 20;
  const tabLabels = {pending:'即将到期', delivery:'交付日期与授权状态'};
  const actionLabels = {grace:'设置宽限天数', metadata:'配置状态与日期'};
  const batchLabels = {grace:'批量设置宽限天数', metadata:'批量设置'};
  const selectionKey = item => item.reminder_id || item.institution_id;
  const uniqueInstitutions = items => [...new Map(items.map(item=>[item.institution_id,item])).values()];
  function supportsAction(item, action) {
    if (action === 'grace') return canSetGrace(item);
    return Boolean(item.institution_enabled) && item.kind === 'delivery';
  }
  const beijingTime = new Intl.DateTimeFormat('zh-CN', {
    timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit',
    hour:'2-digit', minute:'2-digit', hourCycle:'h23'
  });
  const canSetGrace = item => item.kind === 'service_expiring' && item.current_expiry && !item.auto_disabled && item.institution_enabled !== 0 && item.institution_enabled !== false;
  let disposeActive = null;

  function mount({button, api, escapeHtml, formatTime, isCurrent, onMetadataSaved}) {
    disposeActive?.();
    if (!button) return;
    const doc = button.ownerDocument;
    const safe = value => escapeHtml(String(value ?? ''));
    let disposed = false, dialog = null, editor = null, listRequest = 0, badgeRequest = 0;
    let readWrite = null;
    let unreadCounts = {};
    const pendingReads = new Map();
    const current = () => !disposed && button.isConnected && isCurrent();

    function paintDialogBadges(target) {
      const active = target.querySelector('[data-reminder-tab].active');
      const badge = target.querySelector('[data-reminder-new-count]');
      const count = unreadCounts[active?.dataset.reminderTab];
      badge.hidden = !count;
      badge.textContent = count ? '新增提醒 '+count+' 条' : '';
      target.querySelectorAll('[data-reminder-tab]').forEach(tab => {
        const key = tab.dataset.reminderTab, tabCount = unreadCounts[key];
        tab.textContent = tabLabels[key] + (Number.isInteger(tabCount) ? ' '+tabCount : '');
      });
    }

    function refreshBadge(result) {
      unreadCounts = {pending:Number(result.pending_count) || 0, delivery:Number(result.delivery_count) || 0};
      const count = unreadCounts.pending + unreadCounts.delivery;
      button.innerHTML = '机构到期提醒' + (count ? '<span>'+count+'</span>' : '');
      button.classList.toggle('alert', Boolean(count));
      button.setAttribute('aria-label', count ? '机构到期提醒，'+count+' 条需要关注' : '机构到期提醒');
    }
    const badgeUrl = endpoint+'?view=expiry_inbox&summary=1';
    async function fetchBadge(target = null) {
      if (!current() || doc.hidden || (!target && dialog?.open)) return;
      const request = ++badgeRequest;
      try {
        const result = await api(badgeUrl);
        if (!current() || request !== badgeRequest) return;
        refreshBadge(result);
        if (target === dialog && target?.open) paintDialogBadges(target);
      } catch (_) {
        // The inbox can still load items if the count request fails.
      }
    }

    function saveReads() {
      if (!current() || !pendingReads.size) return Promise.resolve();
      if (!readWrite) {
        const tabs = Object.fromEntries(pendingReads);
        readWrite = api(endpoint+'/read', {method:'POST', body:{tabs}})
          .then(() => {
            for (const [tab, snapshot] of Object.entries(tabs)) {
              if (pendingReads.get(tab) === snapshot) pendingReads.delete(tab);
            }
          }, () => {})
          .finally(() => { readWrite = null; });
      }
      return readWrite;
    }

    function refreshVisibleBadge() {
      void fetchBadge();
    }

    function open() {
      if (!current() || dialog) return;
      if (readWrite) { void readWrite.then(open); return; }
      const node = doc.createElement('dialog');
      dialog = node;
      node.className = 'uic-dialog institution-reminder-dialog';
      node.setAttribute('aria-label', '机构到期提醒');
      node.innerHTML = '<div class="institution-reminder-layout"><header class="modal-head">'
        +'<h2>机构到期提醒</h2><div class="institution-reminder-header-actions">'
        +'<span class="institution-reminder-new" data-reminder-new-count aria-live="polite" hidden></span>'
        +'<button class="icon-button" type="button" data-reminder-close aria-label="关闭">×</button></div></header>'
        +'<div class="ops-sync-tabs"><button class="tab active" type="button" data-reminder-tab="pending">即将到期</button>'
        +'<button class="tab" type="button" data-reminder-tab="delivery">交付日期与授权状态</button></div>'
        +'<form class="institution-reminder-search" role="search" aria-label="搜索到期提醒">'
        +'<input class="input" type="search" name="q" aria-label="机构名称或 OPS ID" placeholder="搜索机构名称或 OPS ID">'
        +'<select class="input" aria-label="资料筛选" data-reminder-missing hidden><option value="">待补齐</option>'
        +'<option value="status">无状态</option><option value="date">无日期</option><option value="both">两项均缺</option>'
        +'</select>'
        +'<button class="button small" type="submit">查询</button>'
        +'<button class="button secondary small" type="reset">重置</button></form>'
        +'<div class="institution-reminder-body" data-reminder-content aria-live="polite"></div></div>';
      doc.body.appendChild(node);
      const content = node.querySelector('[data-reminder-content]');
      const search = node.querySelector('form');
      const tabs = [...node.querySelectorAll('[data-reminder-tab]')];
      const missing = node.querySelector('[data-reminder-missing]');
      let status = 'pending', query = '', offset = 0, processing = false, loading = false, hasMore = false;
      let displayedItems = [];
      const viewedTabs = new Map();
      const selection = new Map();
      const collapsed = new Set();
      let updateSelection = () => {};
      const openCurrent = () => current() && dialog === node && node.open;

      function recordSeen() {
        if (!current()) return;
        viewedTabs.forEach((snapshot, tab) => pendingReads.set(tab, snapshot));
        void saveReads().then(refreshVisibleBadge);
      }

      function showError(message, retry) {
        content.querySelector('[data-reminder-error]')?.remove();
        const notice = doc.createElement('p');
        notice.className = 'task-row-error';
        notice.dataset.reminderError = '';
        notice.setAttribute('role', 'alert');
        notice.textContent = message;
        if (retry) {
          const button = doc.createElement('button');
          button.type = 'button';
          button.className = 'button secondary small';
          button.textContent = '重试';
          button.onclick = retry;
          notice.append(' ', button);
        }
        content.prepend(notice);
      }

      async function process(ids, {url, body, onError, onSuccess}) {
        if (!openCurrent() || processing || !ids.length) return;
        processing = true;
        const controls = [...tabs, ...search.elements, ...content.querySelectorAll('button, input')];
        const previouslyDisabled = controls.map(control => control.disabled);
        controls.forEach(control => { control.disabled = true; });
        content.querySelector('[data-reminder-error]')?.remove();
        try {
          const result = await api(url, {method:'POST', body});
          const message = onSuccess?.(result);
          selection.clear();
          if (openCurrent()) {
            offset = 0;
            await load({preserve:true, refreshCounts:true});
            if (message && openCurrent()) {
              const notice = doc.createElement('p');
              notice.className = 'hint';
              notice.setAttribute('role','status');
              notice.textContent = message;
              content.prepend(notice);
            }
          }
        } catch (error) {
          if (openCurrent()) (onError || showError)(error.message || '保存失败，请重试。');
        } finally {
          processing = false;
          if (openCurrent()) {
            controls.forEach((control, index) => { if (control.isConnected) control.disabled = previouslyDisabled[index]; });
            updateSelection();
          }
        }
      }

      function openEditor(action, items, batch = false) {
        if (processing || editor || !items.length) return;
        const grace = action === 'grace';
        const title = (batch ? '批量' : '') + actionLabels[action];
        const formDialog = doc.createElement('dialog');
        editor = formDialog;
        formDialog.className = 'uic-dialog institution-reminder-editor';
        formDialog.setAttribute('aria-label', title);
        const authorizationOptions = !grace
          ? root.UICInstitutionListFilters.AUTHORIZATION_STATUSES.map(value =>
              '<option value="'+safe(value)+'">'+safe(root.UICInstitutionListFilters.authorizationLabel(value))+'</option>').join('')
          : '';
        const inputMarkup = grace
          ? '<label class="field">宽限天数<input class="input" name="grace_days" type="number" min="0" step="1" value="1" required></label>'
          : '<label class="field">授权状态<select class="input" name="authorization_status"><option value="">保持不变</option>'
            +authorizationOptions+'</select></label>'
            +'<label class="field">交付日期<input class="input" name="service_end_date" type="date"></label>'
            +'<p class="hint">留空的字段保留原值。</p>';
        const policyMarkup = !grace && batch
          ? '<label class="field">写入范围<select class="input" name="policy"><option value="empty">仅补空白</option>'
            +'<option value="replace">覆盖已选机构</option></select></label>' : '';
        formDialog.innerHTML = '<form><div class="dialog-head"><h2>'+safe(title)+'</h2></div>'
          +'<div class="dialog-body"><p class="hint">'+(batch?'已选 '+items.length+' 家机构':safe(items[0].display_name))+'</p>'
          +inputMarkup+policyMarkup
          +'<p class="hint" data-preview aria-live="polite"></p><p class="task-row-error" data-error role="alert" hidden></p></div>'
          +'<div class="dialog-actions"><button class="button secondary" type="button" data-cancel>取消</button>'
          +'<button class="button" type="submit">确认保存</button></div></form>';
        const form = formDialog.querySelector('form');
        const {grace_days: daysInput, authorization_status: statusInput, service_end_date: dateInput, policy} = form.elements;
        const inputs = grace ? [daysInput] : [statusInput, dateInput];
        const preview = form.querySelector('[data-preview]');
        const error = form.querySelector('[data-error]');
        const cancel = form.querySelector('[data-cancel]');
        const submit = form.querySelector('[type="submit"]');
        const currentValue = (item, field) =>
          String((field === 'authorization_status' ? item.authorization_status : item.delivery_date) || '');
        if (!batch && !grace) {
          statusInput.value = currentValue(items[0], 'authorization_status');
          if (!statusInput.value) statusInput.value = '';
          dateInput.value = currentValue(items[0], 'service_end_date');
        }
        const willChange = (item, input) => {
          const value = currentValue(item, input.name);
          return input.value && input.value !== value && (policy?.value !== 'empty' || !value);
        };
        const deliveryTimes = grace ? items.map(item=>Date.parse(item.service_end_date)).sort((a,b)=>a-b) : [];
        function updatePreview() {
          if (!grace) {
            const applicable = items.filter(item => inputs.some(input => willChange(item, input)));
            preview.textContent = '写入 '+applicable.length+' 家，跳过 '+(items.length-applicable.length)+' 家。';
            submit.disabled = inputs.some(input => !input.validity.valid) || !applicable.length;
            return;
          }
          const days = daysInput.valueAsNumber;
          const deadline = time => time + (1 + days) * 86400000 - 8 * 3600000;
          const earliest = deadline(deliveryTimes[0]), latest = deadline(deliveryTimes.at(-1));
          const valid = daysInput.validity.valid && Number.isFinite(new Date(earliest).getTime())
            && Number.isFinite(new Date(latest).getTime()) && new Date(latest).getUTCFullYear() <= 9999;
          submit.disabled = !valid || earliest <= Date.now();
          const range = valid ? beijingTime.format(earliest) + (earliest === latest ? '' : ' 至 '+beijingTime.format(latest)) : '';
          preview.textContent = !valid ? '请输入有效的宽限天数。'
            : (earliest <= Date.now() ? '部分或全部停用时间已过，请增加宽限天数。'
              : '预计自动停用时间（北京时间）'+range);
        }
        inputs.forEach(input => input.addEventListener('input', updatePreview));
        if (policy) policy.onchange = updatePreview;
        cancel.onclick = () => formDialog.close();
        formDialog.addEventListener('cancel', event => { if (processing) event.preventDefault(); });
        formDialog.addEventListener('close', () => { formDialog.remove(); if (editor === formDialog) editor = null; });
        form.onsubmit = async event => {
          event.preventDefault();
          if (processing || submit.disabled) return;
          const body = grace ? {reminder_ids:items.map(item=>item.reminder_id), grace_days:daysInput.valueAsNumber}
            : {institutions:items.map(item=>({institution_id:item.institution_id,profile_version:item.profile_version})),
              values:Object.fromEntries(inputs.filter(input=>items.some(item=>willChange(item,input)))
                .map(input=>[input.name,input.value])), policy:policy?.value || 'replace'};
          error.hidden = true;
          inputs.forEach(input => { input.disabled = true; });
          cancel.disabled = submit.disabled = true;
          if (policy) policy.disabled = true;
          try {
            await process(items.map(selectionKey), {
              url:endpoint+'/'+action, body, onSuccess:result=>{
                formDialog.close();
                if (!grace) onMetadataSaved?.();
                return '已保存 '+(Number(result.updated_count)||0)+' 家'
                  +(grace?'':'，跳过 '+(Number(result.skipped_count)||0)+' 家')+'。';
              },
              onError:message=>{ error.textContent = message; error.hidden = false; }
            });
          } finally {
            if (formDialog.open) {
              inputs.forEach(input => { input.disabled = false; });
              cancel.disabled = false;
              if (policy) policy.disabled = false;
              updatePreview();
            }
          }
        };
        doc.body.appendChild(formDialog);
        formDialog.showModal();
        updatePreview();
      }

      function renderRows(result, append) {
        const delivery = status === 'delivery';
        const canProcess = result.can_process === true;
        const loaded = new Set(append ? displayedItems.map(item => item.institution_id) : []);
        const pageItems = result.items.filter(item => !loaded.has(item.institution_id));
        displayedItems = append ? [...displayedItems, ...pageItems] : pageItems;
        const details = delivery ? ['机构','授权状态','交付日期'] : ['提醒','提醒时间'];
        const columns = details.length + (canProcess ? 2 : 0);
        const groups = new Map();
        const chooseable = item => Object.keys(batchLabels).some(action=>supportsAction(item,action));
        const actions = (item, index) => Object.keys(batchLabels).filter(action=>supportsAction(item,action)).map(action =>
          '<button class="button secondary small" type="button" data-reminder-process="'+index+'" data-action="'+action+'">'
          +actionLabels[action]+'</button>'
        ).join(' ');
        const checks = (item, index) => canProcess ? '<td class="institution-reminder-select">'+(chooseable(item)
          ? '<input type="checkbox" data-reminder-select="'+index+'" aria-label="选择 '+safe(item.display_name)+'">'
          : '')+'</td>' : '';
        const opsId = item => '<small class="cell-subtitle">OPS ID：'+safe(item.ops_tenant_id || '未配置')
          +(!item.ops_tenant_id ? ' · 机构 ID：'+safe(item.institution_id) : '')+'</small>';
        const authorization = item => {
          const filters = root.UICInstitutionListFilters;
          const status = filters.authorizationValue(item.authorization_status);
          if (!status) return '无状态';
          return filters.AUTHORIZATION_STATUSES.includes(status)
            ? filters.authorizationLabel(status) : '待核实（原值：'+status+'）';
        };
        function rowMarkup(item, index, hidden) {
          const badge = item.unread ? '<span class="institution-reminder-new">新增提醒</span>' : '';
          const title = delivery ? '<strong>'+safe(item.display_name)+'</strong>' : '<span>服务期到期提醒</span>';
          const heading = '<td><div class="institution-reminder-row-title">'+title+badge+'</div>';
          const parts = delivery
            ? heading+opsId(item)+'</td><td>'+safe(authorization(item))
              +'</td><td>'+safe(item.delivery_date || '无日期')+'</td>'
            : heading+'<small class="cell-subtitle">交付日期：'+safe(item.service_end_date || '无日期')
              +(item.disable_at ? ' · 宽限截止（北京时间）：'+safe(beijingTime.format(new Date(item.disable_at))) : '')
              +'</small></td><td>'+safe(formatTime(item.created_at))+'</td>';
          return '<tr data-reminder-row="'+index+'"'+(item.unread?' class="institution-reminder-unread"':'')+(hidden?' hidden':'')+'>'
            +checks(item,index)+parts+(canProcess?'<td><div class="button-row">'+actions(item,index)+'</div></td>':'')+'</tr>';
        }
        let rows;
        if (delivery) {
          rows = '<tbody>'+displayedItems.map((item,index)=>rowMarkup(item,index,false)).join('')+'</tbody>';
        } else {
          displayedItems.forEach((item,index)=>{
            if (!groups.has(item.institution_id)) groups.set(item.institution_id,[]);
            groups.get(item.institution_id).push([item,index]);
          });
          rows = [...groups].map(([id, group]) => {
            const [institution] = group[0], hidden = collapsed.has(id);
            const header = '<strong>'+safe(institution.display_name)+'</strong>'+opsId(institution);
            const label = group.length>1 ? '<button type="button" class="institution-reminder-group-toggle" aria-expanded="'+!hidden+'">'
              +'<span>'+header+'</span><span class="hint">'+group.length+' 条提醒 ▾</span></button>' : header;
            return '<tbody data-reminder-group="'+safe(id)+'"><tr class="institution-reminder-group-header"><th scope="rowgroup" colspan="'+columns+'">'
              +label+'</th></tr>'+group.map(([item,index])=>rowMarkup(item,index,hidden)).join('')+'</tbody>';
          }).join('');
        }
        const toolbar = canProcess ? '<div class="institution-reminder-batch button-row"><span class="hint" data-reminder-selected role="status"></span>'
          +Object.entries(batchLabels).map(([action,label])=>'<button class="button secondary small" type="button" data-reminder-batch="'+action+'" disabled>'+label+'</button>').join('')
          +'<button class="button secondary small" type="button" data-reminder-clear hidden>清空选择</button></div>' : '';
        content.innerHTML = displayedItems.length ? toolbar+'<div class="table-wrap"><table class="table"><thead><tr>'
          +(canProcess ? '<th scope="col" class="institution-reminder-select"><input type="checkbox" data-reminder-select-page aria-label="全选已加载可操作记录"></th>' : '')
          +details.map(label=>'<th scope="col">'+label+'</th>').join('')
          +(canProcess?'<th scope="col">操作</th>':'')+'</tr></thead>'+rows+'</table></div>'
          +'<div class="config-readonly-pager" data-reminder-footer><button class="button secondary small" type="button" data-reminder-more>加载更多</button></div>'
          : '<p class="hint">没有符合条件的'+(delivery?'机构':'提醒')+'。</p>';
        updateSelection = () => {};
        if (!displayedItems.length) return;
        const footer = content.querySelector('[data-reminder-footer]');
        footer.style.display = hasMore ? '' : 'none';
        footer.querySelector('[data-reminder-more]').onclick = () => void load({append:true});
        content.querySelectorAll('.institution-reminder-group-toggle').forEach(toggle => {
          toggle.onclick = () => {
            const group = toggle.closest('[data-reminder-group]'), id = group.dataset.reminderGroup;
            const hide = !collapsed.has(id);
            if (hide) collapsed.add(id);
            else collapsed.delete(id);
            toggle.setAttribute('aria-expanded', String(!hide));
            group.querySelectorAll('[data-reminder-row]').forEach(row=>{ row.hidden = hide; });
          };
        });
        content.querySelectorAll('[data-reminder-process]').forEach(control => control.onclick = () =>
          openEditor(control.dataset.action,[displayedItems[Number(control.dataset.reminderProcess)]]));
        if (!canProcess) return;
        const boxes = [...content.querySelectorAll('[data-reminder-select]')];
        const pageBox = content.querySelector('[data-reminder-select-page]');
        const batches = [...content.querySelectorAll('[data-reminder-batch]')];
        const clear = content.querySelector('[data-reminder-clear]');
        const caption = content.querySelector('[data-reminder-selected]');
        const ofBox = box => displayedItems[Number(box.dataset.reminderSelect)];
        const eligible = action => uniqueInstitutions([...selection.values()].filter(item=>supportsAction(item,action)));
        const paintSelection = () => {
          let checked = 0;
          for (const box of boxes) {
            box.checked = selection.has(selectionKey(ofBox(box)));
            checked += Number(box.checked);
          }
          pageBox.checked = boxes.length > 0 && checked === boxes.length;
          pageBox.indeterminate = checked > 0 && checked < boxes.length;
          pageBox.disabled = processing || !boxes.length;
          for (const button of batches) {
            const action = button.dataset.reminderBatch;
            button.hidden = !displayedItems.some(item=>supportsAction(item,action));
            button.disabled = processing || !eligible(action).length;
          }
          clear.hidden = !selection.size;
          caption.textContent = '已选 '+uniqueInstitutions([...selection.values()]).length+' 家';
        };
        const choose = (item, checked) => checked ? selection.set(selectionKey(item), item) : selection.delete(selectionKey(item));
        boxes.forEach(box=>box.onchange=()=>{choose(ofBox(box),box.checked);paintSelection();});
        pageBox.onchange=()=>{boxes.forEach(box=>choose(ofBox(box),pageBox.checked));paintSelection();};
        batches.forEach(button=>button.onclick=()=>openEditor(button.dataset.reminderBatch,eligible(button.dataset.reminderBatch),true));
        clear.onclick=()=>{selection.clear();paintSelection();};
        updateSelection = paintSelection;
        paintSelection();
      }

      async function load({append = false, preserve = false, refreshCounts = false} = {}) {
        if (append && (loading || processing || !hasMore)) return;
        const request = ++listRequest;
        loading = true;
        const next = append ? offset + pageSize : 0;
        const more = content.querySelector('[data-reminder-more]');
        if (more) more.disabled = true;
        if (!append && !preserve) content.innerHTML = '<p class="hint">正在读取提醒…</p>';
        content.setAttribute('aria-busy', 'true');
        try {
          const params = new URLSearchParams({view:'expiry_inbox', include_read:'1', status, limit:pageSize, offset:next, q:query});
          if (status === 'delivery' && missing.value) params.set('missing', missing.value);
          const result = await api(endpoint+'?'+params);
          if (!openCurrent() || request !== listRequest) return;
          const top = content.scrollTop;
          offset = next;
          hasMore = result.has_more;
          renderRows(result, append);
          content.scrollTop = append || preserve ? top : 0;
          if (result.snapshot_at) viewedTabs.set(status, result.snapshot_at);
          if (refreshCounts) void fetchBadge(node);
          if (pendingReads.size && !readWrite) {
            showError('有提醒的已读状态尚未保存。', async () => {
              await saveReads();
              if (openCurrent()) restartList({refreshCounts:true});
            });
          }
        } catch (error) {
          if (!openCurrent() || request !== listRequest) return;
          if (!append && !preserve) content.replaceChildren();
          showError(error.message || '读取提醒失败', () => void load({append, preserve, refreshCounts}));
        } finally {
          if (openCurrent() && request === listRequest) {
            content.removeAttribute('aria-busy');
            loading = false;
            const button = content.querySelector('[data-reminder-more]');
            if (button) button.disabled = false;
          }
        }
      }

      function restartList(options) {
        selection.clear();
        collapsed.clear();
        offset = 0;
        hasMore = false;
        void load(options);
      }
      content.onscroll = () => {
        if (content.scrollTop + content.clientHeight >= content.scrollHeight - 80) {
          void load({append:true});
        }
      };
      search.onsubmit = event => {
        event.preventDefault();
        const term = search.elements.q.value.trim();
        if (processing) return;
        query = term;
        restartList();
      };
      search.onreset = () => {
        if (processing) return;
        query = '';
        missing.value = '';
        restartList();
      };
      missing.onchange = () => restartList();
      tabs.forEach(tab=>tab.onclick=()=>{
        if (processing || tab.dataset.reminderTab === status) return;
        status = tab.dataset.reminderTab;
        missing.hidden = status !== 'delivery';
        tabs.forEach(item=>item.classList.toggle('active', item===tab));
        paintDialogBadges(node);
        restartList();
      });
      node.querySelector('[data-reminder-close]').onclick = () => node.close();
      node.addEventListener('close', ()=>{
        if (dialog === node) {
          dialog = null;
          recordSeen();
        }
        node.remove();
      });
      node.showModal();
      paintDialogBadges(node);
      void load({refreshCounts:true});
    }

    button.onclick = open;
    const timer = root.setInterval(refreshVisibleBadge, 60000);
    doc.addEventListener('visibilitychange', refreshVisibleBadge);
    disposeActive = () => {
      disposed = true;
      root.clearInterval(timer);
      doc.removeEventListener('visibilitychange', refreshVisibleBadge);
      dialog?.remove();
      editor?.remove();
      dialog = null;
      button.onclick = null;
      disposeActive = null;
    };
    refreshVisibleBadge();
  }

  root.UICInstitutionReminders = {mount, dispose:()=>disposeActive?.()};
})(window);
