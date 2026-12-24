(function (root, factory) {
  'use strict';
  const exports = factory(root || globalThis);
  if (typeof module !== 'undefined' && module.exports) module.exports = exports;
  if (root) root.UICInstitutionOps = exports;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const authorization = root.UICInstitutionListFilters || (typeof require==='function' ? require('./institution_list_filters.js') : null);
  const phaseLabels = new Map([['signed','签约'],['pov_testing','POV'],['testing','测试'],['presales','推广'],['unconfigured','未配置']]);
  const summarizeModuleStates = statuses => {
    const rows = statuses || [];
    const summary = {
      service:{enabled:0, disabled:0},
      engagement:Object.fromEntries([...phaseLabels.keys()].map(status => [status,0])),
    };
    rows.forEach(row => {
      summary.service[row.service_enabled ? 'enabled' : 'disabled'] += 1;
      const status = phaseLabels.has(row.engagement_status)
        ? row.engagement_status : 'unconfigured';
      summary.engagement[status] += 1;
    });
    return summary;
  };
  const engagementLabel = value => phaseLabels.get(value) || '未配置';
  const serviceLabel = value => value ? '启用' : '停用';
  const display = value => String(value ?? '').trim() || '—';
  const fieldValue = (value, escapeHtml) => escapeHtml(display(value));
  const quotaLimit = ops => String(ops?.quota_upper_limit ?? ops?.quota_total ?? '100000').trim() || '100000';
  const quotaUsed = ops => String(ops?.quota_used ?? '0').trim() || '0';
  const quotaRemaining = ops => String(ops?.quota_remaining ?? Math.max(0, Number(quotaLimit(ops)) - Number(quotaUsed(ops))));
  const quotaUsageValue = (ops, escapeHtml) => `${escapeHtml(quotaLimit(ops))}/${escapeHtml(quotaRemaining(ops))}`;
  let activeController = null;
  const phaseOptions = row => [...phaseLabels].map(([value,label]) => `<option value="${value}" ${row.engagement_status === value ? 'selected' : ''}>${label}</option>`).join('');
  const moduleStatusRows = (statuses, canManage, users, escapeHtml) => (statuses || []).map(row => `<div class="ops-inline-module ${row.service_enabled ? '' : 'is-pending-close'}" data-ops-module-row data-module-code="${escapeHtml(row.module_code)}" data-version="${row.row_version}"><label><input type="checkbox" data-ops-module-enabled ${row.service_enabled ? 'checked' : ''} ${canManage ? '' : 'disabled'}><span>${escapeHtml(row.display_name || row.module_code)}</span></label>${canManage ? `<select class="select" data-ops-engagement aria-label="${escapeHtml(row.display_name || row.module_code)}合作阶段">${phaseOptions(row)}</select>` : `<span class="tag">${engagementLabel(row.engagement_status)}</span>`}</div>`).join('');
  function createModuleDraft(statuses) {
    let baseline = (statuses || []).map(row => ({...row}));
    let rows, visible;
    const cancel = () => { rows=baseline.map(row => ({...row})); visible=rows.filter(row=>row.service_enabled).map(row=>row.module_code); };
    cancel();
    return {
      all:()=>rows.map(row=>({...row})),
      rows:()=>rows.filter(row=>visible.includes(row.module_code)), visible:()=>[...visible],
      available:()=>rows.filter(row=>!visible.includes(row.module_code)),
      change(code, values) { const row=rows.find(row=>row.module_code===code); if(row) Object.assign(row,values); },
      add(items) { items.forEach(item=>{ const row=rows.find(row=>row.module_code===item.module_code); if(row){row.service_enabled=true;row.engagement_status=item.engagement_status;if(!visible.includes(row.module_code))visible.push(row.module_code);} }); },
      changes:()=>rows.filter(row=>{const old=baseline.find(item=>item.module_code===row.module_code);return (!old.service_enabled && visible.includes(row.module_code)) || Boolean(old.service_enabled)!==Boolean(row.service_enabled)||old.engagement_status!==row.engagement_status;}).map(row=>({module_code:row.module_code,service_enabled:Boolean(row.service_enabled),engagement_status:row.engagement_status,expected_version:Number(row.row_version || 1)})),
      cancel,
      accept(items) { baseline=baseline.map(row=>({...row,...items.find(item=>item.module_code===row.module_code)}));cancel(); },
    };
  }
  const modulePanel = (rows, canManage, escapeHtml) => `<section class="ops-inline-panel"><div class="ops-inline-heading"><div><h3>机构服务状态</h3><small>关闭模块后，保存修改才会从页面隐藏</small></div>${canManage ? '<div class="button-row"><span class="tag" data-ops-module-count></span><button type="button" class="button secondary small" data-add-ops-modules>＋ 添加模块</button></div>' : '<span class="tag">只读</span>'}</div><div class="ops-inline-grid" data-ops-module-status-body>${moduleStatusRows(rows.filter(row=>row.service_enabled),canManage,[],escapeHtml)||'<div class="empty">暂未开启服务模块</div>'}</div><p class="hint"><span data-ops-selected-count></span> · 负责人按模块默认绑定</p><div class="ops-inline-actions"><span class="hint" role="status" aria-live="polite" data-ops-dirty-summary>暂无未保存修改</span>${canManage ? '<div class="button-row"><button type="button" class="button secondary" data-cancel-ops-modules disabled>取消修改</button><button type="button" class="button" data-save-ops-modules disabled>保存修改</button></div>' : ''}</div></section><dialog id="institutionOpsModuleDialog" class="uic-dialog"><div class="dialog-head"><h2>添加模块</h2><button type="button" class="icon-button" data-close-ops-dialog aria-label="关闭">×</button></div><div class="dialog-body"><label><input type="checkbox" data-ops-select-all> 全选</label><span class="hint" data-ops-picker-count></span><div class="ops-inline-grid" data-ops-picker></div></div><div class="dialog-actions"><button type="button" class="button secondary" data-close-ops-dialog>取消</button><button type="button" class="button" data-confirm-ops-add disabled>添加所选模块</button></div></dialog><dialog id="institutionOpsLeaveDialog" class="uic-dialog"><div class="dialog-head"><h2>有未保存的机构配置</h2></div><div class="dialog-body">离开前可保存当前修改，或放弃本次编辑。</div><div class="dialog-actions"><button type="button" class="button secondary" data-ops-continue>继续编辑</button><button type="button" class="button secondary" data-ops-leave-discard>放弃修改</button><button type="button" class="button" data-ops-leave-save>保存并离开</button></div></dialog>`;

  const renderOps = (ops = {}, user = {}, users = [], escapeHtml = value => String(value ?? ''), institution = {}) => {
    const canManage = Boolean(ops.can_manage && user.is_superadmin);
    const summary = ops.module_summary || summarizeModuleStates(ops.module_statuses);
    const inputs = canManage ? `<form id="institutionOpsForm" class="ops-form"><div class="grid-2">
      <div class="field"><label>企业名称 <span class="required-mark">*</span></label><input class="input" name="enterprise_name" value="${escapeHtml(ops.enterprise_name || '')}" required></div>
      <div class="field"><label>OPS ID</label><input class="input" name="ops_tenant_id" value="${escapeHtml(ops.ops_tenant_id || '')}" placeholder="手工新建时可留空"></div>
      <div class="field"><label>授权状态</label><select class="select" name="authorization_status">${(()=>{const selected=authorization.authorizationValue(ops.authorization_status);const allowed=['',...authorization.AUTHORIZATION_STATUSES];return (selected&&!allowed.includes(selected)?`<option value="${escapeHtml(selected)}" selected>异常原值：${escapeHtml(selected)}（请选择有效状态）</option>`:'')+allowed.map(value=>`<option value="${value}" ${value===selected?'selected':''}>${escapeHtml(authorization.authorizationLabel(value))}</option>`).join('');})()}</select></div>
      <div class="field"><label for="institutionOpsQuotaLimit">配额上限/剩余配额</label><div class="button-row"><input id="institutionOpsQuotaLimit" class="input" name="quota_upper_limit" value="${escapeHtml(quotaLimit(ops))}" placeholder="默认 100000"><span>/ <output aria-label="剩余配额" data-quota-remaining>${escapeHtml(quotaRemaining(ops))}</output></span></div></div>
      <div class="field"><label>服务期开始</label><input class="input" type="date" name="service_start_date" value="${escapeHtml(ops.service_start_date || '')}"></div>
      <div class="field"><label>服务期结束</label><input class="input" type="date" name="service_end_date" value="${escapeHtml(ops.service_end_date || '')}"></div>
      <div class="field"><label>机构重要等级</label><select class="select" name="importance_level">${[1,2,3,4,5].map(level => `<option value="${level}" ${Number(ops.importance_level || 1) === level ? 'selected' : ''}>${level}级${level === 1 ? '（正常）' : ''}</option>`).join('')}</select></div>
      <div class="field"><label>国内/国际客户</label><select class="select" name="customer_scope"><option value="" ${ops.customer_scope ? '' : 'selected'}>暂未设置</option>${['国内客户','国际客户'].map(value => `<option value="${value}" ${ops.customer_scope === value ? 'selected' : ''}>${value}</option>`).join('')}</select></div>
    </div><div class="ops-form-actions"><span class="hint">后续会定时从 OPS 同步；当前手工修改会标记为人工来源。</span><span class="hint" role="status" aria-live="polite" data-ops-save-status></span><button class="button" type="submit">保存 OPS 信息</button></div></form>` : `<div class="ops-readonly-grid">
      <div><span>企业名称</span><strong>${fieldValue(ops.enterprise_name, escapeHtml)}</strong></div><div><span>OPS ID</span><strong>${ops.ops_tenant_id ? escapeHtml(ops.ops_tenant_id) : 'OPS ID 暂未绑定'}</strong></div>
      <div><span>授权状态</span><strong>${fieldValue(authorization.authorizationLabel(ops.authorization_status), escapeHtml)}</strong></div><div><span>配额上限/剩余配额</span><strong>${quotaUsageValue(ops, escapeHtml)}</strong></div>
      <div><span>服务期开始</span><strong>${fieldValue(ops.service_start_date, escapeHtml)}</strong></div><div><span>服务期结束</span><strong>${fieldValue(ops.service_end_date, escapeHtml)}</strong></div>
      <div><span>机构重要等级</span><strong>${Number(ops.importance_level || 1)}级${Number(ops.importance_level || 1) === 1 ? '（正常）' : ''}</strong></div><div><span>国内/国际客户</span><strong>${fieldValue(ops.customer_scope, escapeHtml)}</strong></div>
    </div>`;
    return `<section class="institution-ops" aria-labelledby="institutionOpsTitle"><div class="institution-ops-head"><div><h3 id="institutionOpsTitle">OPS 基础信息</h3><p>${canManage ? '后续会定时从 OPS 同步；当前手工修改会标记为人工来源。' : '仅超级管理员可以修改，所有用户均可查看。'}</p></div><div class="button-row">${canManage ? '<span class="tag blue">超级管理员维护</span>' : '<span class="tag">只读</span>'}</div></div>${inputs}${modulePanel(ops.module_statuses || [],canManage,escapeHtml)}</section>`;
  };

  const opsPayload = (values, versions, {strictAuthorization=true} = {}) => ({
    values:{
      enterprise_name:String(values.enterprise_name || '').trim(),
      ops_tenant_id:String(values.ops_tenant_id || '').trim(),
      authorization_status:authorization.authorizationValue(values.authorization_status,strictAuthorization),
      quota_upper_limit:String(values.quota_upper_limit ?? '100000').trim() || '100000',
      service_start_date:String(values.service_start_date || '').trim(),
      service_end_date:String(values.service_end_date || '').trim(),
      importance_level:Number(values.importance_level || 1),
      customer_scope:String(values.customer_scope || '').trim(),
    },
    expected_profile_version:Number(versions.profile_version || 1),
    expected_institution_version:Number(versions.institution_version || 1),
  });

  const opsSaveErrorMessage = error => {
    const known = {
      OPS_TENANT_ID_EXISTS:'OPS ID 已绑定其他机构，请核对原绑定后重试',
      INSTITUTION_NAME_EXISTS:'企业名称已被其他机构使用，请核对后重试',
      PROFILE_VERSION_CONFLICT:'机构信息已更新，请刷新页面后重试',
      INSTITUTION_VERSION_CONFLICT:'机构信息已更新，请刷新页面后重试',
      STALE_SESSION:'登录状态已变化，请重新登录后再保存',
    };
    if (known[error?.code]) return known[error.code];
    const detail = String(error?.message || '').trim();
    return /[\u3400-\u9fff]/.test(detail) ? detail : 'OPS 信息保存失败，请检查网络后重试';
  };

  async function saveOpsProfile({values, versions, institutionId, api, toast, refresh, reload, button, status, isCurrent = ()=>true}) {
    if (button?.disabled) return;
    if (button) { button.disabled = true; button.textContent = '保存中…'; }
    if (status) { status.textContent = '正在保存…'; status.classList?.remove('warning-text'); }
    let saved = false;
    try {
      const result = await api(`/api/uic/institutions/${encodeURIComponent(institutionId)}/ops`, {
        method:'PUT', body:opsPayload(values, versions),
      });
      if (!isCurrent()) return;
      saved = true;
      if (status) status.textContent = '已保存';
      toast('OPS 基础信息已保存');
      if (refresh) await refresh(result.ops.enterprise_name); else await reload?.();
      return result;
    } catch (error) {
      if (!isCurrent()) return;
      const message = saved ? 'OPS 信息已保存，但页面刷新失败，请刷新页面查看' : opsSaveErrorMessage(error);
      if (status) { status.textContent = message; status.classList?.add('warning-text'); }
      toast(message, true);
    } finally {
      if (isCurrent() && button?.isConnected) { button.disabled = false; button.textContent = '保存 OPS 信息'; }
    }
  }

  async function initialize({host, api, escapeHtml = value=>String(value ?? ''), toast = ()=>{}, institution, user = {}, refresh}) {
    if (!host || !institution?.institution_id) return;
    host._opsController?.dispose();
    let disposed=false, saving=false, loading=true, profileDirty=false, profileBaseline={}, currentOps, draft, picker=[], navigationPrompt=null, errorMessage="";
    const alive=()=>!disposed && host._opsController===controller;
    const controller={hasUnsavedChanges:()=>profileDirty||Boolean(draft?.changes().length), isSaving:()=>saving||loading,
      canNavigate:()=>{
        if(saving||loading)return Promise.resolve(false);
        if(!controller.hasUnsavedChanges())return Promise.resolve(true);
        if(navigationPrompt)return navigationPrompt.promise;
        const dialog=q('#institutionOpsLeaveDialog');
        let resolve;
        const promise=new Promise(done=>resolve=done);
        navigationPrompt={promise,resolve};dialog.showModal();return promise;
      },
      dispose(){disposed=true;if(activeController===controller)activeController=null;navigationPrompt?.resolve(false);navigationPrompt=null;host.querySelector('#institutionOpsModuleDialog')?.close?.();host.querySelector('#institutionOpsLeaveDialog')?.close?.();root.removeEventListener?.('beforeunload',beforeUnload);},
    };
    const beforeUnload=event=>{if(saving||controller.hasUnsavedChanges()){event.preventDefault();event.returnValue='';}};
    host._opsController=controller;activeController=controller;
    root.addEventListener?.('beforeunload',beforeUnload);
    const q=selector=>host.querySelector(selector);
    const qa=selector=>[...host.querySelectorAll(selector)];
    const profileValues = form => Object.fromEntries(Array.from(form?.elements || []).filter(field=>field.name && !field.disabled).map(field=>[field.name,field.value]));
    const normalizedProfile = values => JSON.stringify(opsPayload(values,{}, {strictAuthorization:false}).values);
    const updateProfileDirty = () => {
      const form=q('#institutionOpsForm'), values=profileValues(form);
      profileDirty = normalizedProfile(values) !== normalizedProfile(profileBaseline);
      const output=form?.querySelector('[data-quota-remaining]');
      const limit=quotaLimit(values);
      if(output)output.value=/^\d+$/.test(limit)?quotaRemaining({quota_upper_limit:limit,quota_used:currentOps.quota_used}):'—';
    };
    const restoreProfile = () => {
      Array.from(q('#institutionOpsForm')?.elements || []).forEach(field=>{if(field.name in profileBaseline)field.value=profileBaseline[field.name];});
      updateProfileDirty();
    };
    const canManage=()=>Boolean(currentOps?.can_manage && user.is_superadmin);
    const sync=()=>{
      const n=draft.changes().length;
      if(q('[data-ops-module-count]'))q('[data-ops-module-count]').textContent=`已开启 ${(currentOps.module_statuses||[]).filter(row=>row.service_enabled).length} / ${(currentOps.module_statuses||[]).length}`;
      if(q('[data-ops-selected-count]'))q('[data-ops-selected-count]').textContent=`当前启用 ${draft.all().filter(row=>row.service_enabled).length} 项`;
      const status=q('[data-ops-dirty-summary]');
      if(status)status.textContent=saving?'正在保存…':errorMessage|| (n?`已修改 ${n} 个模块，保存后统一生效`:'暂无未保存修改');
      qa('[data-save-ops-modules],[data-cancel-ops-modules]').forEach(el=>el.disabled=saving||!n);
      qa('[data-add-ops-modules]').forEach(el=>el.disabled=saving||!draft.available().length);
      qa('[data-ops-leave-save],[data-ops-leave-discard],[data-ops-continue]').forEach(el=>el.disabled=saving);
      Array.from(q('#institutionOpsForm')?.elements || []).filter(field=>field.name).forEach(field=>field.disabled=saving);
      qa('[data-ops-module-enabled],[data-ops-engagement]').forEach(el=>el.disabled=saving||!canManage());
      qa('[data-ops-module-row]').forEach(el=>el.classList.toggle('is-pending-close',!draft.rows().find(row=>row.module_code===el.dataset.moduleCode)?.service_enabled));
    };
    const renderRows=()=>{q('[data-ops-module-status-body]').innerHTML=moduleStatusRows(draft.rows(),canManage(),[],escapeHtml)||'<div class="empty">暂未开启服务模块</div>';bindRows();sync();};
    const bindRows=()=>qa('[data-ops-module-row]').forEach(row=>{
      const code=row.dataset.moduleCode;
      const enabled=row.querySelector('[data-ops-module-enabled]');
      if(enabled)enabled.onchange=()=>{if(saving)return;draft.change(code,{service_enabled:enabled.checked});errorMessage='';sync();};
      const phase=row.querySelector('[data-ops-engagement]');
      if(phase)phase.onchange=()=>{if(saving)return;draft.change(code,{engagement_status:phase.value});errorMessage='';sync();};
    });
    const syncPicker=()=>{
      const n=picker.filter(row=>row.selected).length;
      const all=q('[data-ops-select-all]');all.checked=n===picker.length;all.indeterminate=n>0&&n<picker.length;
      q('[data-ops-picker-count]').textContent=`已选择 ${n} / ${picker.length}`;
      q('[data-confirm-ops-add]').disabled=!n;
      qa('[data-ops-add-code]').forEach(el=>el.checked=picker.find(row=>row.module_code===el.dataset.opsAddCode).selected);
    };
    const bind=()=>{
      renderRows();
      const add=q('[data-add-ops-modules]');if(add)add.onclick=()=>{
        if(saving)return;
        picker=draft.available().map(row=>({...row,selected:false}));
        q('[data-ops-picker]').innerHTML=picker.map(row=>`<div class="ops-inline-module"><label><input type="checkbox" data-ops-add-code="${escapeHtml(row.module_code)}"><span>${escapeHtml(row.display_name||row.module_code)}</span></label><select class="select" data-ops-add-phase="${escapeHtml(row.module_code)}" aria-label="新增${escapeHtml(row.display_name||row.module_code)}合作阶段">${phaseOptions(row)}</select></div>`).join('');
        qa('[data-ops-add-code]').forEach(el=>el.onchange=()=>{picker.find(row=>row.module_code===el.dataset.opsAddCode).selected=el.checked;syncPicker();});
        qa('[data-ops-add-phase]').forEach(el=>el.onchange=()=>{Object.assign(picker.find(row=>row.module_code===el.dataset.opsAddPhase),{engagement_status:el.value,selected:true});syncPicker();});
        syncPicker();q('#institutionOpsModuleDialog').showModal();
      };
      q('[data-ops-select-all]').onchange=event=>{picker.forEach(row=>row.selected=event.target.checked);syncPicker();};
      q('[data-confirm-ops-add]').onclick=()=>{draft.add(picker.filter(row=>row.selected));q('#institutionOpsModuleDialog').close();renderRows();};
      qa('[data-close-ops-dialog]').forEach(el=>el.onclick=()=>q('#institutionOpsModuleDialog').close());
      const cancel=q('[data-cancel-ops-modules]');if(cancel)cancel.onclick=()=>{if(saving)return;draft.cancel();errorMessage='';renderRows();};
      const save=q('[data-save-ops-modules]');if(save)save.onclick=async()=>{
        if(saving||!draft.changes().length)return;
        saving=true;errorMessage='';const modules=draft.changes();sync();
        try {
          const result=await api(`/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/module-statuses`,{method:'PUT',body:{modules}});
          if(!alive())return;
          const rows=result.module_statuses;
          if(!Array.isArray(rows)||modules.some(item=>!rows.some(row=>row.module_code===item.module_code)))throw new Error('模块保存响应不完整，请刷新核对；草稿已保留');
          draft.accept(rows);currentOps.module_statuses=rows;saving=false;renderRows();toast('模块配置已保存');return true;
        } catch(error){if(alive()){saving=false;errorMessage=error.message||'保存失败，草稿已保留';sync();toast(errorMessage,true);}}
        finally{if(alive()){saving=false;sync();}}
      };
      const leave=q('#institutionOpsLeaveDialog');
      const settleNavigation=value=>{leave.close();navigationPrompt?.resolve(value);navigationPrompt=null;};
      q('[data-ops-continue]').onclick=()=>settleNavigation(false);
      q('[data-ops-leave-discard]').onclick=()=>{if(saving)return;draft.cancel();restoreProfile();renderRows();settleNavigation(true);};
      q('[data-ops-leave-save]').onclick=async()=>{
        if(saving)return;
        if(profileDirty && !await saveProfile())return;
        if(!alive())return;
        if(draft.changes().length && !await q('[data-save-ops-modules]').onclick())return;
        if(alive())settleNavigation(true);
      };
      leave.oncancel=event=>{event.preventDefault();if(!saving)settleNavigation(false);};
      const form=q('#institutionOpsForm');
      profileBaseline=profileValues(form);
      if(form){
        form.oninput=updateProfileDirty;
        form.onchange=updateProfileDirty;
        form.onsubmit=async event=>{event.preventDefault();return saveProfile();};
      }
      async function saveProfile() {
        if(saving || !form)return false;
        if(form.checkValidity && !form.checkValidity()){
          form.reportValidity?.();
          toast('请填写企业名称等必填项，或选择放弃修改',true);
          return false;
        }
        const values=profileValues(form);
        saving=true;
        sync();
        try {
          const result=await saveOpsProfile({values,versions:currentOps,institutionId:institution.institution_id,
            api,toast,button:form.querySelector('[type="submit"]'),status:form.querySelector('[data-ops-save-status]'),isCurrent:alive});
          if(!alive() || !result?.ops)return false;
          // Only advance the profile baseline. The separate module draft keeps its captured versions.
          currentOps={...currentOps,...result.ops,module_statuses:currentOps.module_statuses};
          profileBaseline={...values};
          profileDirty=false;
          if(!draft.changes().length && !navigationPrompt && refresh){
            saving=false;
            sync();
            try { await refresh(result.ops.enterprise_name); }
            catch(error) { if(alive())toast('OPS 信息已保存，但页面刷新失败，请刷新页面查看',true); }
          }
          return true;
        } finally {
          if(alive()){saving=false;sync();}
        }
      }
    };
    try {
      const result=await api(`/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/ops`);
      if(!alive())return controller;
      currentOps=result.ops;draft=createModuleDraft(currentOps.module_statuses);
      host.innerHTML=renderOps(currentOps,user,[],escapeHtml,institution);
      if(alive()){loading=false;bind();}
      return controller;
    } catch(error){controller.dispose();throw error;}
  }

  return {summarizeModuleStates, engagementLabel, moduleStatusRows, renderOps, opsPayload, saveOpsProfile, quotaLimit, quotaUsed, quotaUsageValue, createModuleDraft, initialize, bindOps:initialize, canLeave:()=>activeController ? activeController.canNavigate() : Promise.resolve(true), disposeActive:()=>activeController?.dispose(), hasUnsavedChanges:()=>Boolean(activeController?.hasUnsavedChanges()), isSaving:()=>Boolean(activeController?.isSaving())};
});
