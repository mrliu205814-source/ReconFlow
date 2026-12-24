(() => {
  'use strict';
  if(typeof module!=='undefined'&&module.exports&&typeof require==='function'&&!globalThis.UICTaskCenter)globalThis.UICTaskCenter=require('./task_center.js');

  const scheduleFrequency = () => {
    const helper = globalThis.UICScheduleFrequency;
    if (!helper) throw new Error('定时频率依赖未加载');
    return helper;
  };
  const taskPage = () => globalThis.UICTaskPage || (typeof require === 'function' ? require('./task_page.js') : null);
  const localInputValue = value => taskPage().scheduleStartInput(value instanceof Date ? value.toISOString() : value);
  const preservedStart = (task, values) => task.first_start_at && values.first_start_at === localInputValue(task.first_start_at) ? task.first_start_at : values.first_start_at;
  const serializeSchedule = source => scheduleFrequency().serialize(source);
  const buildSchedulePatchPayload = (task, values) => {
    const schedule = serializeSchedule(values);
    schedule.first_start_at = preservedStart(task, values);
    const name=String(values.name ?? '').trim();if([...name].length>200)throw new Error('任务名称最多 200 个字符');
    return {name, schedule, first_start_at: schedule.first_start_at, expected_version: task.row_version};
  };
  const buildPrecreatedTimingPayload = (task, values) => {
    const schedule = serializeSchedule(values);
    schedule.first_start_at = preservedStart(task, values);
    return {schedule, first_start_at:schedule.first_start_at, expected_version:task.row_version};
  };
  const scheduleStatus = task => {
    if (task?.has_active_run) return {code: 'running', label: '执行中'};
    if (task?.exhausted) return {code: 'exhausted', label: '已达执行上限'};
    if (task?.paused_reason_code) return {code: 'paused', label: '已暂停'};
    if (task?.waiting_for_service) return {code: 'waiting', label: '等待服务开启'};
    if (task?.enabled) return {code: 'enabled', label: '等待执行'};
    return {code: 'disabled', label: '未启用'};
  };
  const DOCUMENT_LIBRARY_MODULE_CODE = 'asset_leak_document_library';
  const executionModuleCodes = run => {
    const summary = run?.result_summary || {}, taskSummary = summary.task_summary || {};
    return [
      ...(Array.isArray(summary.executed_modules) ? summary.executed_modules : []),
      summary.module_code,
      ...(Array.isArray(summary.module_codes) ? summary.module_codes : []),
      taskSummary.module_code,
      ...(Array.isArray(taskSummary.module_codes) ? taskSummary.module_codes : []),
    ].map(value => String(value || '').trim()).filter(Boolean);
  };
  const renderExecutionIdentifierLines = (run, escapeHtml) => {
    const taskId = run?.execution_task_id || '', viewId = run?.execution_view_id || '';
    const summary = run?.result_summary || {}, taskSummary = summary.task_summary || {};
    const isDocumentLibrary = summary.module_direct_submission || taskSummary.module_direct_submission || executionModuleCodes(run).includes(DOCUMENT_LIBRARY_MODULE_CODE);
    return isDocumentLibrary
      ? `<div class="id-line"><span>Request ID：</span><code>${escapeHtml(taskId || viewId || '—')}</code></div>`
      : `<div class="id-line"><span>任务 ID：</span><code>${escapeHtml(taskId || '—')}</code></div><div class="id-line"><span>视图 ID：</span><code>${escapeHtml(viewId || '—')}</code></div>`;
  };
  const requiresDeleteConfirmation = name => `确定删除定时计划“${name}”吗？删除后不再调度，且不可恢复。已产生的运行记录和采集结果保留，已发出的本轮任务继续完成。`;
  const deleteScheduledTask = async ({task, api, toast, refreshInstitution, isCurrent=()=>true}) => {
    await api(`/api/uic/scheduled-tasks/${encodeURIComponent(task.schedule_id)}`, {method: 'DELETE', body: {expected_version: task.row_version}});
    if(!isCurrent())return {deleted:true,stale:true};
    toast('定时计划已删除，运行记录和采集结果已保留');
    try { await refreshInstitution(); return {deleted:true}; }
    catch (error) { toast(`定时计划已删除，列表刷新失败：${error.message}。请重新读取列表。`,true); return {deleted:true,refresh_error:error.message}; }
  };
  const scheduleLabel = task => globalThis.UICTaskCenter.frequency(task);
  const pauseLabel = code => ({module_disabled: '服务模块已关闭', owner_invalid: '负责人失效', reference_invalid: '任务内容已变更', exclusion_hit: '命中排除词', run_limit_reached:'已达到执行次数上限', scheduled_delivery_needs_attention:'需要核对原请求'}[code] || code || '');
  const formatTime = value => {
    if (!value) return '—';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('zh-CN', {hour12: false});
  };
  function renderDuplicateContent(task, plansById, escapeHtml) {
    const ranges = plan => plan.duplicate_content?.survey_ranges || [];
    const platformName = code => globalThis.UICTaskCenter.platformName(code);
    const formatRangeTime = value => /^\d{4}-\d{2}-\d{2}$/.test(value || '') ? value :
      value ? (globalThis.UICSharedConfiguration?.beijingInput(value,'timestamp') || value).replace('T',' ') : '未设置';
    const rangeText = plan => ranges(plan).map(range => {
      const window = range.time_mode === 'hunter_today_local_date' ? '执行当日' :
        `${formatRangeTime(range.start_time)} 至 ${formatRangeTime(range.end_time)}`;
      return `${platformName(range.platform)} ${window}${range.queries?.length ? '（'+range.queries.join('、')+'）' : ''}`;
    }).join('；');
    const scheduleText = plan => [scheduleLabel(plan),
      plan.first_start_at ? '首次执行 '+new Date(plan.first_start_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}) : '',
      plan.max_runs != null ? `最多 ${plan.max_runs} 次` : '持续执行'].filter(Boolean).join(' · ');
    return (task.duplicate_content?.peers || []).map(match => {
      const plan = plansById.get(match.schedule_id);
      if (!plan) return '';
      const rangePlatforms = match.range_platforms || [...new Set([...ranges(task),...ranges(plan)].map(r=>r.platform))]
        .filter(code=>JSON.stringify(ranges(task).filter(r=>r.platform===code)) !== JSON.stringify(ranges(plan).filter(r=>r.platform===code)));
      const summary = match.summary || `与 ${plan.uic_id || plan.schedule_id} 内容相同 · ${match.timing_differs?'排期不同':'排期相同'} · ${match.range_differs?rangePlatforms.map(platformName).join('、')+' 首次采集范围不同':'采集范围相同'}`;
      const describe = (label, item) => `<div><strong>${escapeHtml(item.uic_id || item.schedule_id)}</strong> ${escapeHtml(item.name || '')}
        <div>${label}排期　${escapeHtml(scheduleText(item))}</div>${ranges(item).length?`<div>首次采集范围　${escapeHtml(rangeText(item))}</div>`:''}</div>`;
      return `<details class="schedule-duplicate-content"><summary>${escapeHtml(summary)}</summary>${describe('本条',task)}${describe('对方',plan)}</details>`;
    }).join('');
  }

  function archivedNotice(task) {
    const archived = task?.save_receipt?.archived || [];
    return archived.length ? '，完全重复的 '+archived.map(peer=>peer.uic_id).join('、')+' 已归档' : '';
  }

  function frequencyDuplicateText(check) {
    const lines = ['将保存到原任务 '+(check.keeper?.uic_id || '')];
    if (check.archive?.length) lines.push('完全重复的 '+check.archive.map(row=>row.uic_id).join('、')+' 将归档，保留历史记录。');
    for (const peer of check.peers || []) {
      if (peer.timing_differs || peer.range_differs) lines.push(peer.summary+'，两条任务分别保留。');
    }
    return lines.join('　');
  }

  async function saveFrequencyOnce(form, save) {
    const submit = form.querySelector('button[type="submit"]');
    if (submit.disabled) return;
    const label = submit.textContent;
    submit.disabled = true;
    submit.textContent = '保存中…';
    try {
      await save();
    } finally {
      submit.textContent = label;
      submit.disabled = false;
    }
  }

  function bindFrequencyDuplicateCheck(form, task, api, isCurrent) {
    const field = form.querySelector('.button-row');
    field.insertAdjacentHTML('beforebegin','<div class="hint" role="status" aria-live="polite" data-frequency-duplicate-check></div>');
    const output = form.querySelector('[data-frequency-duplicate-check]');
    let revision = 0, timer;
    function refresh() {
      const current = ++revision;
      clearTimeout(timer);
      output.textContent = '';
      if (!form.checkValidity()) return;
      timer = setTimeout(async () => {
        if (!form.isConnected || !isCurrent() || current!==revision) return;
        const values = Object.fromEntries(new FormData(form));
        try {
          const body = {...buildSchedulePatchPayload(task,values),schedule_id:task.schedule_id};
          const result = await api('/api/uic/scheduled-tasks/duplicate-check',{method:'POST',body});
          const check = result.duplicate_check?.plans?.[0];
          if (check && form.isConnected && isCurrent() && current===revision) output.textContent = frequencyDuplicateText(check);
        } catch (error) {
          if (form.isConnected && isCurrent() && current===revision) output.textContent = '保存前查重暂未完成，'+error.message;
        }
      },250);
    }
    form.addEventListener('input',refresh);
    form.addEventListener('change',refresh);
    refresh();
  }

  const renderInstitutionScheduleDetail = (task = {}, detail = {}, escapeHtml = value => String(value ?? '')) => {
    const ui=globalThis.UICTaskCenter;
    const moduleText=(task.module_states||[]).map(module=>module.display_name).filter(Boolean).join('、')||task.module_code||detail.module_code||'—';
    return `<div class="task-detail-card schedule-formal-detail task-center-detail">${ui.scheduleBasic(task,escapeHtml,{institutionName:detail.institution?.institution_name||task.institution_name,moduleText})}${ui.scheduledConfiguration(detail,escapeHtml)}${ui.auditDetail(task,escapeHtml)}</div>`;
  };
  const precreatedPermissions = (task = {}, user = {}) => ({
    canEditTiming:task.can_edit_timing === undefined ? Boolean(task.can_manage) : Boolean(task.can_edit_timing),
    canEditContent:task.can_edit_content === undefined ? Boolean(task.can_manage) : Boolean(task.can_edit_content),
    canAssignOwner:Boolean(user?.is_superadmin),
  });
  const ownerName = (task = {}, users = []) => {
    if (task.primary_owner_user_id === null || task.primary_owner_user_id === undefined) return '待分配负责人';
    const snapshot = task.primary_owner_snapshot || {};
    const owner = users.find(item => Number(item.user_id) === Number(task.primary_owner_user_id));
    return snapshot.display_name || snapshot.username || owner?.display_name || owner?.username || `用户 #${task.primary_owner_user_id}`;
  };
  const eligibleOwners = (task = {}, users = []) => users.filter(candidate => candidate.enabled && !candidate.is_superadmin && (candidate.modules || []).some(module => module.module_code === task.module_code && module.enabled !== false));
  const renderPrecreatedTaskCard = (task, {escapeHtml = value => String(value ?? ''), users = [], user = {}} = {}) => {
    const permissions = precreatedPermissions(task, user);
    const missing = [!task.timing_ready && '时间配置', !task.content_ready && '任务内容'].filter(Boolean);
    const owner = ownerName(task, users);
    const ownerOptions = eligibleOwners(task, users).map(candidate => `<option value="${candidate.user_id}" ${Number(candidate.user_id)===Number(task.primary_owner_user_id)?'selected':''}>${escapeHtml(candidate.display_name||candidate.username)}</option>`).join('');
    return `<article class="task-detail-card" data-precreated-card="${escapeHtml(task.schedule_id)}"><div class="config-title"><div><h4>${escapeHtml(task.uic_id||task.schedule_id)} <span class="tag blue">预创任务</span></h4><div class="hint precreated-module-name">${escapeHtml((task.module_states||[]).map(item=>item.display_name).join('、')||task.module_code)}</div></div><div class="button-row">${permissions.canEditTiming?`<button class="button secondary small" type="button" data-configure-precreated="${escapeHtml(task.schedule_id)}">设置时间</button>`:''}${permissions.canEditContent?`<button class="button small" type="button" data-edit-precreated-content="${escapeHtml(task.schedule_id)}">编辑任务内容</button>`:''}</div></div><div class="task-detail-summary"><span>时间配置 <strong>${task.timing_ready?'已就绪':'未就绪'}</strong></span><span>任务内容 <strong>${task.content_ready?'已就绪':'未就绪'}</strong></span><span>主负责人 <strong>${escapeHtml(owner)}</strong></span></div><p class="${missing.length?'warning-text':'muted'}">${missing.length?`待补充：${missing.join('、')}`:'已具备转为正式任务所需配置'}</p>${task.primary_owner_user_id===null||task.primary_owner_user_id===undefined?'<small class="cell-subtitle">负责人未分配不影响任务就绪、推广或执行。</small>':''}${permissions.canAssignOwner?`<form class="row-editor" data-assign-precreated-owner="${escapeHtml(task.schedule_id)}"><div class="field"><label>主负责人（可选）</label><select class="select" name="primary_owner_user_id"><option value="">待分配负责人</option>${ownerOptions}</select></div><button class="button secondary small" type="submit">保存负责人</button></form>`:''}<div data-precreated-editor="${escapeHtml(task.schedule_id)}" hidden><div class="schedule-inline-panel"></div></div></article>`;
  };


  function initializeInstitutionHistory(root, {api, escapeHtml, toast, institution, hostIsCurrent, renderRealtimeDetail}) {
    const ui=globalThis.UICTaskCenter;
    const pagination=globalThis.UICConfigPagination;
    const endpoint='/api/uic/institutions/'+encodeURIComponent(institution.institution_id)+'/task-history';
    root.insertAdjacentHTML('beforeend',`<section class="config-section institution-task-history"><div class="config-title"><h3>历史任务记录</h3></div>
      <div data-institution-history-body role="status">正在加载历史任务记录…</div></section>`);
    const host=root.querySelector('[data-institution-history-body]');
    let generation=0;
    const active=()=>host.isConnected&&hostIsCurrent();
    const table=(items=[])=>`<div class="table-wrap"><table class="table task-center-table task-center-institution-table institution-history-table"><thead><tr><th>机构 ID</th><th>所属模块</th><th>涉及平台</th><th>采集状态</th><th>审核状态</th><th>任务时间</th><th>操作</th></tr></thead>
      <tbody>${items.map((item,index)=>{
        const task=item.task||{},isRun=item.kind==='run';
        const auditTask=item.run_audit?{task_center:item.run_audit}:task;
        const title=isRun?[item.plan_name,item.plan_number?'S#'+item.plan_number:item.schedule_id,item.run_id].filter(Boolean).join(' · '):[ui.taskName(task),'实时任务'].filter(Boolean).join(' · ');
        const id=item.uic_task_id?'#'+item.uic_task_id:'未生成';
        const date=new Date(item.event_at);
        const time=item.event_at&&!Number.isNaN(date.getTime())?date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'—';
        const modules=ui.moduleText(task);
        return `<tr><td><code>${escapeHtml(id)}</code><small class="cell-subtitle">${escapeHtml(title)}</small></td>
          <td>${ui.cell(modules==='—'?item.module_name||'—':modules,escapeHtml)}</td>
          <td>${ui.cell(ui.platforms(task).join('、')||'—',escapeHtml)}</td>
          <td>${isRun?ui.cell(ui.runStatus(item.run_status),escapeHtml):ui.status(task,'collection',escapeHtml)}</td>
          <td>${auditTask.task_center?.audit_status?ui.status(auditTask,'audit',escapeHtml):'—'}</td>
          <td><time class="institution-history-time">${escapeHtml(time)}</time><small class="cell-subtitle">${isRun?'计划触发时间':'创建时间'}</small></td>
          <td><button class="button secondary small" type="button" data-institution-history-detail="${index}" aria-expanded="false">${isRun?'运行记录':'详情'}</button></td></tr>
          <tr data-institution-history-row="${index}" hidden><td colspan="7"></td></tr>`;
      }).join('')}</tbody></table></div>`;
    const copy=panel=>panel.querySelectorAll('[data-copy-value]').forEach(button=>button.onclick=async()=>{
      try{await navigator.clipboard.writeText(button.dataset.copyValue);toast('执行标识已复制');}
      catch(_){toast('复制失败，请手动复制',true);}
    });
    const load=async page=>{
      const request=++generation;
      host.textContent='正在加载历史任务记录…';
      try{
        const data=await api(endpoint+'?page='+page+'&page_size=20');
        if(!active()||request!==generation)return;
        const items=data.items||[],p=data.pagination||{page:1,pages:1,total:0};
        if(!items.length){host.innerHTML='<p class="hint">暂无历史任务记录。</p>';return;}
        host.innerHTML=table(items)+`<div class="record-pager"><span>共 ${p.total} 条，第 ${p.page} / ${p.pages} 页</span><div class="button-row">
          <button class="button secondary small" type="button" data-history-page="${p.page-1}" ${p.page<=1?'disabled':''}>上一页</button>
          <button class="button secondary small" type="button" data-history-page="${p.page+1}" ${p.page>=p.pages?'disabled':''}>下一页</button>
          ${pagination?.renderJump({...p,label:'机构历史任务'})||''}</div></div>`;
        pagination?.bindJump(host,{onJump:load,onError:error=>toast(error.message,true)});
        host.querySelectorAll('[data-history-page]').forEach(button=>button.onclick=()=>void load(Number(button.dataset.historyPage)));
        let selected=null, detailGeneration=0;
        const close=()=>{
          detailGeneration++;
          if(!selected)return;
          selected.row.hidden=true;
          selected.button.setAttribute('aria-expanded','false');
          selected=null;
        };
        host.querySelectorAll('[data-institution-history-detail]').forEach(button=>button.onclick=async()=>{
          const wasOpen=selected?.button===button;close();if(wasOpen)return;
          const index=button.dataset.institutionHistoryDetail,item=items[Number(index)];
          const row=host.querySelector('[data-institution-history-row="'+index+'"]');
          const panel=row.querySelector('td'), isRun=item.kind==='run';
          selected={row,button};row.hidden=false;button.setAttribute('aria-expanded','true');
          const read=++detailGeneration;
          const current=()=>active()&&request===generation&&read===detailGeneration;
          panel.textContent='正在加载详情…';
          try{
            if(isRun){
              const result=await api('/api/uic/scheduled-tasks/'+encodeURIComponent(item.schedule_id)+'/runs?run_id='+encodeURIComponent(item.run_id));
              if(!current())return;
              panel.innerHTML=ui.runHistoryMarkup(result.runs||[]);
              ui.bindQueryHistory(panel,item.schedule_id,api);
            }else{
              const path='/api/uic/realtime/tasks/'+encodeURIComponent(item.uic_task_id);
              const [base,config]=await Promise.all([api(path+'?view=base'),api(path+'/configuration-detail')]);
              if(!current())return;
              const detail={...base.task,...config.configuration_detail};
              panel.innerHTML=renderRealtimeDetail?renderRealtimeDetail(detail):ui.realtimeDetail(detail,escapeHtml);
            }
            copy(panel);
          }catch(error){if(current())panel.textContent='详情读取失败：'+error.message;}
        });
      }catch(error){
        if(!active()||request!==generation)return;
        host.innerHTML=`<p role="alert">历史任务记录读取失败：${escapeHtml(error.message)} <button class="button secondary small" type="button" data-history-retry>重试</button></p>`;
        host.querySelector('[data-history-retry]').onclick=()=>void load(page);
      }
    };
    void load(1);
  }

  async function initializeInstitutionSchedules({api, escapeHtml, toast, institution, refreshInstitution, renderShell, renderRealtimeDetail, user = {}, isCurrent:hostIsCurrent=()=>true}) {
    const root = document.querySelector('#orgTabBody'); if (!root) return;
    const [data, usersData] = await Promise.all([
      api(`/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/scheduled-tasks?view=summary&duplicate_content=1&include_archived=1`),
      api('/api/uic/users'),
    ]);
    if(root.isConnected===false||!hostIsCurrent())return;
    const tasks = data.scheduled_tasks || [];
    const users = usersData.users || [];
    const precreatedTasks = tasks.filter(task => task.lifecycle_stage === 'precreated' && !task.archived_at);
    const formalTasks = tasks.filter(task => task.lifecycle_stage !== 'precreated' && !task.deleted_at && !task.archived_at && task.enabled);
    const precreatedCards = precreatedTasks.map(task => renderPrecreatedTaskCard(task, {escapeHtml,users,user})).join('');
    const plansById = new Map(formalTasks.map(task => [task.schedule_id, task]));
    const manageable=formalTasks.filter(task=>task.can_manage);
    const batchBar=manageable.length?'<div class="button-row"><button type="button" class="button secondary small" data-org-batch-disable disabled>批量停用（0）</button><button type="button" class="button secondary small" data-org-batch-clear disabled>清除勾选</button></div>':'';
    const rows = formalTasks.length ? formalTasks.map(task => {
      const taskStatus = scheduleStatus(task);
      const owner = globalThis.UICTaskCenter.ownerUsername(task,users);
      const moduleStates=(task.module_states||[]).map(module=>`<span class="tag ${module.service_enabled?'blue':''}">${escapeHtml(module.display_name)} · ${module.service_enabled?'开启':'停用'}</span>`).join('');
      return `<tr data-schedule-row="${escapeHtml(task.schedule_id)}"><td>${task.can_manage?'<input type="checkbox" class="task-batch-checkbox" data-org-batch-row="'+escapeHtml(task.schedule_id)+'" aria-label="选择任务 '+escapeHtml(task.uic_id||task.schedule_id)+'">':''}<strong>${escapeHtml(task.uic_id || `S#${task.uic_schedule_id || 0}`)}</strong><small class="cell-subtitle">${escapeHtml(task.name)}</small>${renderDuplicateContent(task,plansById,escapeHtml)}</td><td>${moduleStates||escapeHtml(task.module_code)}</td><td>${escapeHtml(globalThis.UICTaskCenter.platformPreview(globalThis.UICTaskCenter.platforms(task)))}</td><td>${escapeHtml(scheduleLabel(task))}<small class="cell-subtitle">${escapeHtml(globalThis.UICTaskCenter.runProgress(task))}</small></td><td>${escapeHtml(globalThis.UICTaskCenter.nextRun(task) ? new Date(globalThis.UICTaskCenter.nextRun(task)).toLocaleString('zh-CN', {hour12: false}) : '—')}</td><td><span class="status ${['enabled','running'].includes(taskStatus.code) ? 'enabled' : ''}">${taskStatus.label}</span>${task.paused_reason_code ? `<small class="cell-subtitle warning-text">${escapeHtml(pauseLabel(task.paused_reason_code))}</small>` : ''}</td><td>${escapeHtml(owner)}</td><td>${task.can_manage ? `<div class="button-row"><button class="button secondary small" data-detail-schedule="${task.schedule_id}">详情</button><button class="button secondary small" data-configure-schedule="${task.schedule_id}">设置频率</button><button class="button secondary small" data-edit-schedule="${task.schedule_id}">编辑任务内容</button><button class="button ${task.enabled ? 'danger' : 'secondary'} small" data-toggle-schedule="${task.schedule_id}">${task.enabled ? '停用' : '启用'}</button><button class="button secondary small" data-runs-schedule="${task.schedule_id}">运行记录</button><button class="button danger small" data-delete-schedule="${task.schedule_id}">删除</button></div>` : `<div class="button-row"><button class="button secondary small" data-detail-schedule="${task.schedule_id}">详情</button><span class="muted">只读</span></div>`}</td></tr><tr data-schedule-editor="${task.schedule_id}" hidden><td colspan="8"><div class="schedule-inline-panel"></div></td></tr>`;
    }).join('') : '<tr><td colspan="8" class="empty">暂无启用的正式定时任务。<button class="button secondary small" type="button" id="goTaskCenterEmpty">前往任务中心</button></td></tr>';
    root.innerHTML = `<div class="config-section"><div class="config-title"><div><h3>搜索频率</h3><div class="hint">预创任务分别完成时间和内容配置后，会沿用同一任务 ID 自动转为正式任务；负责人可稍后分配。</div></div>${batchBar}</div>${precreatedCards?`<details class="config-section"><summary>预创任务（${precreatedTasks.length}）</summary><div class="task-detail-organizations">${precreatedCards}</div></details>`:''}<div class="table-wrap schedule-table"><table class="table task-center-table task-center-institution-table"><thead><tr><th>${manageable.length?'<input type="checkbox" class="task-batch-checkbox" data-org-batch-all aria-label="全选可停用任务">':''}任务</th><th>服务模块状态</th><th>涉及平台</th><th>频率</th><th>下次运行</th><th>状态</th><th>负责人</th><th>操作</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
    if(manageable.length){
      const ui=globalThis.UICTaskCenter;
      const all=root.querySelector('[data-org-batch-all]'),clear=root.querySelector('[data-org-batch-clear]');
      const disable=root.querySelector('[data-org-batch-disable]');
      const boxes=Array.from(root.querySelectorAll('[data-org-batch-row]'));
      const selected=()=>boxes.filter(box=>box.checked);
      const current=()=>hostIsCurrent()&&disable.isConnected;
      const paint=()=>{
        const count=selected().length;
        all.checked=count===boxes.length;
        all.indeterminate=count>0&&!all.checked;
        clear.disabled=disable.disabled=!count;
        disable.textContent='批量停用（'+count+'）';
      };
      const selectAll=checked=>{boxes.forEach(box=>{box.checked=checked;});paint();};
      all.onchange=()=>selectAll(all.checked);
      clear.onclick=()=>selectAll(false);
      boxes.forEach(box=>{box.onchange=paint;});
      disable.onclick=async()=>{
        const entries=selected().map(box=>ui.taskDeleteCandidate({...plansById.get(box.dataset.orgBatchRow),kind:'scheduled'}));
        if(disable.disabled||!current()||!confirm(ui.taskStatusConfirmation(entries,false)))return;
        const section=disable.closest('.config-section');
        section.inert=true;
        disable.disabled=true;
        disable.textContent='正在停用…';
        try{
          const result=await ui.changeTaskBatchStatus(entries,false,{api,isCurrent:current});
          if(!current())return;
          toast(ui.taskStatusResult(result,false),result.failed.length>0);
          selectAll(false);
          await refreshInstitution();
        }catch(error){
          if(current())toast('请刷新确认任务状态 · '+error.message,true);
        }finally{
          section.inert=false;
          if(current())paint();
        }
      };
    }
    const archived = tasks.filter(task => task.archived_at && task.paused_reason_code === 'duplicate_merged');
    if (archived.length) {
      const history = archived.map(task => `<tr><td>${escapeHtml(task.uic_id)}　${escapeHtml(task.task_name || '')}</td>
        <td>归并至 ${escapeHtml(task.paused_reason_detail)} · 历史记录保留</td><td><button class="button secondary small" type="button" data-runs-schedule="${escapeHtml(task.schedule_id)}">运行记录</button></td></tr>
        <tr data-schedule-editor="${escapeHtml(task.schedule_id)}" hidden><td colspan="3"><div class="schedule-inline-panel"></div></td></tr>`).join('');
      root.insertAdjacentHTML('beforeend',`<details class="config-section"><summary>已归档的重复计划（${archived.length}）</summary><table class="table"><tbody>${history}</tbody></table></details>`);
    }
    const emptyTaskCenterButton = root.querySelector('#goTaskCenterEmpty');
    if (emptyTaskCenterButton) emptyTaskCenterButton.onclick = () => renderShell('tasks');
    const byId = id => tasks.find(task => task.schedule_id === id);
    const editorFor = id => root.querySelector(`[data-schedule-editor="${id}"]`);
    const precreatedEditorFor = id => root.querySelector(`[data-precreated-editor="${id}"]`);
    let detailGeneration=0,activeDetail=null;
    const closeEditors = () => {
      ++detailGeneration;activeDetail=null;
      root.querySelectorAll('[data-detail-schedule]').forEach(button => { button.textContent = '详情'; });
      root.querySelectorAll('[data-schedule-editor],[data-precreated-editor]').forEach(row => { row.hidden = true; row.querySelector('.schedule-inline-panel').innerHTML = ''; });
    };
    root.querySelectorAll('[data-configure-precreated]').forEach(button => button.onclick = () => {
      const task = byId(button.dataset.configurePrecreated); closeEditors(); const row = precreatedEditorFor(task.schedule_id); row.hidden = false;
      const defaultStart = localInputValue(task.first_start_at || new Date(Date.now() + 5 * 60 * 1000));
      row.querySelector('.schedule-inline-panel').innerHTML = `<form class="schedule-form"><div class="grid-3"><div class="field"><label>搜索频率</label><select class="select" name="kind">${scheduleFrequency().renderOptions(task.schedule_kind,escapeHtml)}</select></div>${scheduleFrequency().limitField(task.max_runs,escapeHtml)}<div class="field"><label>首次任务开始时间</label><input class="input" type="datetime-local" step="any" name="first_start_at" value="${escapeHtml(defaultStart)}" required></div><div class="field" data-interval-field hidden><label>间隔分钟数（至少 5 分钟）</label><input class="input" type="number" name="interval_minutes" min="5" value="${escapeHtml(scheduleFrequency().editValue(task,'interval')??60)}"></div><div class="field" data-hours-field hidden><label>间隔小时数（1～8760）</label><input class="input" type="number" name="interval_hours" min="1" max="8760" step="1" placeholder="请输入正整数，例如 6" value="${escapeHtml(scheduleFrequency().editValue(task,'interval_hours')??'')}"></div><div class="field" data-days-field hidden><label>间隔天数（1～365）</label><input class="input" type="number" name="interval_days" min="1" max="365" step="1" placeholder="请输入正整数，例如 3" value="${escapeHtml(scheduleFrequency().editValue(task,'interval_days')??'')}"></div><div class="field" data-cron-field hidden><label>5 段 Cron 表达式</label><input class="input" name="cron_expression" value="${escapeHtml(task.cron_expression || '0 * * * *')}" placeholder="0 * * * *"></div></div><div class="button-row"><button class="button" type="submit">保存时间配置</button><button class="button secondary" type="button" data-close-editor>取消</button></div></form>`;
      const form = row.querySelector('form');
      const toggleLimit=scheduleFrequency().bindLimit(form,form.kind,task.schedule_kind);
      const toggleFields = () => {toggleLimit(); const fields=scheduleFrequency().visibleFields(form.kind.value);[['[data-interval-field]','interval_minutes','minutes'],['[data-hours-field]','interval_hours','hours'],['[data-days-field]','interval_days','days'],['[data-cron-field]','cron_expression','cron']].forEach(([selector,name,key])=>{const field=row.querySelector(selector),input=form.elements.namedItem(name);field.hidden=!fields[key];input.required=fields[key];}); };
      form.kind.onchange=toggleFields;toggleFields();form.querySelector('[data-close-editor]').onclick=closeEditors;
      form.onsubmit=async event=>{event.preventDefault();if(!form.reportValidity())return;const values={...Object.fromEntries(new FormData(form)),max_runs:form.max_runs.value};const result=await api(`/api/uic/scheduled-tasks/${task.schedule_id}/timing`,{method:'PATCH',body:buildPrecreatedTimingPayload(task,values)});toast('预创任务时间配置已保存'+archivedNotice(result.scheduled_task));await refreshInstitution();};
    });
    root.querySelectorAll('[data-edit-precreated-content]').forEach(button => button.onclick = async () => {
      const task = byId(button.dataset.editPrecreatedContent);
      const result = await api(`/api/uic/scheduled-tasks/${task.schedule_id}/content-edit-intent`);
      const currentTask = result.scheduled_task || task;
      const context = window.UICTaskPage.buildPrecreatedContentEditContext({task:currentTask,intent:result.intent||{},institution});
      sessionStorage.setItem(window.UICTaskPage.precreatedContentEditKey(context.module_code),JSON.stringify(context));
      sessionStorage.setItem(window.UICTaskPage.precreatedContentEditRouteKey(),JSON.stringify({module_code:context.module_code,schedule_id:context.schedule_id}));
      toast('已载入预创任务内容，机构与服务模块已锁定');
      renderShell('tasks');
    });
    root.querySelectorAll('[data-assign-precreated-owner]').forEach(form => form.onsubmit = async event => {
      event.preventDefault(); const task=byId(form.dataset.assignPrecreatedOwner); const raw=new FormData(form).get('primary_owner_user_id');
      await api(`/api/uic/scheduled-tasks/${task.schedule_id}/primary-owner`,{method:'PATCH',body:{primary_owner_user_id:raw?Number(raw):null,expected_version:task.row_version}});
      toast('主负责人已更新'); await refreshInstitution();
    });
    root.querySelectorAll('[data-configure-schedule]').forEach(button => button.onclick = () => {
      const task = byId(button.dataset.configureSchedule); closeEditors(); const row = editorFor(task.schedule_id); row.hidden = false;
      const defaultStart = localInputValue(task.first_start_at || new Date(Date.now() + 5 * 60 * 1000));
      row.querySelector('.schedule-inline-panel').innerHTML = `<form class="schedule-form"><div class="grid-3"><div class="field"><label>任务名称</label><input class="input" name="name" value="${escapeHtml(task.task_name ?? task.content_snapshot?.intent?.task_name ?? '')}" placeholder="留空使用自动名称"></div><div class="field"><label>搜索频率</label><select class="select" name="kind">${scheduleFrequency().renderOptions(task.schedule_kind,escapeHtml)}</select></div>${scheduleFrequency().limitField(task.max_runs,escapeHtml)}<div class="field"><label>首次任务开始时间</label><input class="input" type="datetime-local" step="any" name="first_start_at" value="${escapeHtml(defaultStart)}" required></div><div class="field" data-interval-field hidden><label>间隔分钟数（至少 5 分钟）</label><input class="input" type="number" name="interval_minutes" min="5" value="${escapeHtml(scheduleFrequency().editValue(task,'interval')??60)}"></div><div class="field" data-hours-field hidden><label>间隔小时数（1～8760）</label><input class="input" type="number" name="interval_hours" min="1" max="8760" step="1" placeholder="请输入正整数，例如 6" value="${escapeHtml(scheduleFrequency().editValue(task,'interval_hours')??'')}"></div><div class="field" data-days-field hidden><label>间隔天数（1～365）</label><input class="input" type="number" name="interval_days" min="1" max="365" step="1" placeholder="请输入正整数，例如 3" value="${escapeHtml(scheduleFrequency().editValue(task,'interval_days')??'')}"></div><div class="field" data-cron-field hidden><label>5 段 Cron 表达式</label><input class="input" name="cron_expression" value="${escapeHtml(task.cron_expression || '0 * * * *')}" placeholder="0 * * * *"></div></div><div class="button-row"><button class="button" type="submit">保存频率</button><button class="button secondary" type="button" data-close-editor>取消</button></div></form>`;
      const form = row.querySelector('form'); const toggleLimit=scheduleFrequency().bindLimit(form,form.kind,task.schedule_kind);
      const toggleFields = () => {toggleLimit(); const fields=scheduleFrequency().visibleFields(form.kind.value);[['[data-interval-field]','interval_minutes','minutes'],['[data-hours-field]','interval_hours','hours'],['[data-days-field]','interval_days','days'],['[data-cron-field]','cron_expression','cron']].forEach(([selector,name,key])=>{const field=row.querySelector(selector),input=form.elements.namedItem(name);field.hidden=!fields[key];input.required=fields[key];}); }; form.kind.onchange = toggleFields; toggleFields();
      if(form.elements.namedItem('name'))form.name.oninput=()=>form.name.setCustomValidity([...form.name.value.trim()].length>200?'任务名称最多 200 个字符':'');
      form.querySelector('[data-close-editor]').onclick = closeEditors;
      bindFrequencyDuplicateCheck(form,task,api,()=>hostIsCurrent()&&!row.hidden);
      form.onsubmit = async event => {
        event.preventDefault();
        if (!form.reportValidity()) return;
        const values = {...Object.fromEntries(new FormData(form)),max_runs:form.max_runs.value};
        await saveFrequencyOnce(form, async () => {
          let result;
          try {
            result = await api(`/api/uic/scheduled-tasks/${task.schedule_id}`,{method:'PATCH',body:buildSchedulePatchPayload(task,values)});
          } catch (error) {
            if (hostIsCurrent()) toast(error.availabilityCode || error.status >= 500
              ? '保存结果暂时无法确认，请刷新核对排期后再操作' : error.message, true);
            return;
          }
          if (!hostIsCurrent()) return;
          toast(`搜索频率已保存到原任务 ${task.uic_id}${archivedNotice(result.scheduled_task)}`);
          await refreshInstitution();
        });
      };
    });
    root.querySelectorAll('[data-toggle-schedule]').forEach(button => button.onclick = async () => { const task = byId(button.dataset.toggleSchedule); const enabled = !task.enabled; if(enabled&&task.exhausted&&task.schedule_kind==='once'&&new Date(task.first_start_at)<=new Date()){toast('该单次任务已达执行上限，请先设置未来的开始时间，再明确启用。',true);root.querySelector(`[data-configure-schedule="${task.schedule_id}"]`)?.click();return;} if (enabled && !confirm(`确定启用定时任务“${task.name}”吗？系统会从设定时间起自动执行。`)) return; if (!enabled && !confirm(`确定停用定时任务“${task.name}”吗？已有运行中的任务不会被中止。`)) return; const result=await api(`/api/uic/scheduled-tasks/${task.schedule_id}/status`, {method: 'POST', body: {enabled, expected_version: task.row_version}}); toast((enabled ? '定时任务已启用' : '定时任务已停用')+archivedNotice(result.scheduled_task)); await refreshInstitution(); });
    root.querySelectorAll('[data-edit-schedule]').forEach(button => button.onclick = async () => { const task = byId(button.dataset.editSchedule); const result = await api(`/api/uic/scheduled-tasks/${task.schedule_id}/edit-intent`); globalThis.UICTaskPage.clearTaskEditorState(task.module_code, 'scheduled', sessionStorage); sessionStorage.setItem('uic_schedule_edit_intent', JSON.stringify({intent: result.intent, uic_id:task.uic_id, name: task.name, module_code: task.module_code, module_codes:task.module_codes, schedule_kind:task.schedule_kind, max_runs:task.max_runs, interval_minutes:task.interval_minutes, cron_expression:task.cron_expression, first_start_at:task.first_start_at})); toast('已载入定时任务内容，请修改后再次保存为定时任务'); renderShell('tasks'); });
    const loadDetail=async(task,row,panel)=>{
      const mine=++detailGeneration,epoch=globalThis.UICSharedConfiguration.generation();activeDetail={task,row,panel};
      panel.innerHTML='<div class="picker-message">正在加载任务详情…</div>';
      try{const result=await api(`/api/uic/scheduled-tasks/${task.schedule_id}/configuration-detail`);
        if(!hostIsCurrent()||!panel.isConnected||row.hidden||mine!==detailGeneration||epoch!==globalThis.UICSharedConfiguration.generation())return;
        const detail=result.configuration_detail||result;panel.innerHTML=renderInstitutionScheduleDetail(task,detail,escapeHtml);globalThis.UICSharedConfiguration.bindScheduled(panel,detail,{api,toast});
      }catch(error){if(hostIsCurrent()&&panel.isConnected&&!row.hidden&&mine===detailGeneration){panel.innerHTML=`<div class="task-mode-warning" role="alert">任务详情尚未刷新：${escapeHtml(error.message)} <button class="button secondary small" type="button" data-shared-detail-retry>重新读取</button></div>`;panel.querySelector('[data-shared-detail-retry]').onclick=()=>void loadDetail(task,row,panel);return {refresh_error:error.message};}}
    };
    globalThis.UICSharedConfiguration.subscribe('institution-scheduled-details',()=>{
      const entry=activeDetail;if(hostIsCurrent()&&entry?.panel.isConnected&&!entry.row.hidden)return loadDetail(entry.task,entry.row,entry.panel);
    });
    root.querySelectorAll('[data-detail-schedule]').forEach(button=>button.onclick=async()=>{
      const task=byId(button.dataset.detailSchedule),row=editorFor(task.schedule_id),opening=row.hidden;
      closeEditors();if(!opening)return;
      row.hidden=false;button.textContent='收起';await loadDetail(task,row,row.querySelector('.schedule-inline-panel'));
    });
    root.querySelectorAll('[data-runs-schedule]').forEach(button => button.onclick = async () => {
      const task=byId(button.dataset.runsSchedule);closeEditors();const row=editorFor(task.schedule_id), panel=row.querySelector('.schedule-inline-panel');row.hidden=false;
      const owner=detailGeneration;let generation=0;
      const load=async page=>{
        if(owner!==detailGeneration||row.hidden||!panel.isConnected||!hostIsCurrent())return;const mine=++generation;panel.innerHTML='<div class="empty">正在加载运行记录…</div>';
        try {
          const result=await api(`/api/uic/scheduled-tasks/${encodeURIComponent(task.schedule_id)}/runs?page=${page}&page_size=20`);
          if(owner!==detailGeneration||mine!==generation||row.hidden||!panel.isConnected||!hostIsCurrent())return;
          const runs=result.runs||[], p=result.pagination||{page:1,pages:1};
          panel.innerHTML=`<div class="config-title"><div><h4>运行记录</h4><div class="hint">按轮次查看实际采集范围、执行结果与推进情况 · 北京时间</div></div><button class="button secondary small" data-close-editor>关闭</button></div>${globalThis.UICTaskCenter.runHistoryMarkup(runs)}${globalThis.UICConfigPagination.renderPager(p)}`;
          globalThis.UICTaskCenter.bindQueryHistory(row,task.schedule_id,api);
          panel.querySelector('[data-close-editor]').onclick=()=>{generation++;closeEditors();};
          globalThis.UICConfigPagination.bindPager(panel,load);
        }catch(error){if(owner===detailGeneration&&mine===generation&&!row.hidden&&panel.isConnected&&hostIsCurrent()){panel.innerHTML=`<div role="alert">运行记录读取失败：${escapeHtml(error.message)} <button class="button secondary small" data-runs-retry>重试</button></div>`;panel.querySelector('[data-runs-retry]').onclick=()=>void load(page);}}
      };
      await load(1);
    });
    root.querySelectorAll('[data-delete-schedule]').forEach(button => button.onclick = async () => {
      if (button.disabled || !hostIsCurrent()) return;
      const task=byId(button.dataset.deleteSchedule);
      if (!confirm(requiresDeleteConfirmation(task.task_name || task.name))) return;
      const row=root.querySelector(`[data-schedule-row="${task.schedule_id}"]`);
      const controls=Array.from(row.querySelectorAll('button'));
      const previous=controls.map(control=>control.disabled);
      controls.forEach(control=>{control.disabled=true;});
      button.textContent='删除中…';
      try {
        const result=await deleteScheduledTask({task,api,toast,refreshInstitution,isCurrent:()=>hostIsCurrent()&&root.isConnected});
        if(result.refresh_error && hostIsCurrent() && row.isConnected){
          closeEditors();
          row.innerHTML='<td colspan="8"><div role="status">定时计划已删除，列表尚未刷新。运行记录和采集结果已保留。 <button class="button secondary small" type="button" data-retry-schedule-list>重新读取列表</button></div></td>';
          const retry=row.querySelector('[data-retry-schedule-list]');
          retry.onclick=async()=>{if(retry.disabled||!hostIsCurrent()||!root.isConnected)return;retry.disabled=true;try{await refreshInstitution();}catch(error){if(hostIsCurrent())toast(`列表刷新失败：${error.message}`,true);}finally{if(retry.isConnected)retry.disabled=false;}};
        }
      } catch(error) {
        if(hostIsCurrent())toast(error.message,true);
        controls.forEach((control,index)=>{if(control.isConnected)control.disabled=previous[index];});
        if(button.isConnected)button.textContent='删除';
      }
    });
    initializeInstitutionHistory(root,{api,escapeHtml,toast,institution,hostIsCurrent,renderRealtimeDetail});
  }

  const exported = {archivedNotice, serializeSchedule, buildSchedulePatchPayload, buildPrecreatedTimingPayload, precreatedPermissions, renderPrecreatedTaskCard, renderInstitutionScheduleDetail, renderDuplicateContent, scheduleLabel, scheduleStatus, requiresDeleteConfirmation, deleteScheduledTask, initializeInstitutionSchedules};
  if (typeof module !== 'undefined' && module.exports) module.exports = {...exported, saveFrequencyOnce};
  if (typeof window !== 'undefined') Object.assign(window, {UICInstitutionSchedules: exported, initializeInstitutionSchedules});
})();
