(function (root, factory) {
  'use strict';
  const exports = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = exports;
  if (root) { root.UICInstitutionTransfer = exports; root.initializeInstitutionTransfer = exports.initializeInstitutionTransfer; }
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const statusViews = new WeakMap();

  const buildExportQuery = options => {
    const query = new URLSearchParams();
    query.set('format', options.format || 'xlsx');
    query.set('include_descendants', options.include_descendants ? '1' : '0');
    if (options.module_code) query.set('module_code', options.module_code);
    if (options.category) query.set('category', options.category);
    return query.toString();
  };
  const validateCopySelection = selection => {
    const count = ['keyword_ids','module_status_codes','service_record_ids','list_entry_ids'].reduce((sum, key) => sum + (selection?.[key]?.length || 0), 0);
    return {ok:count > 0, message:count ? '' : '请至少选择一项要复制的数据'};
  };
  const previewSummary = preview => [
    ['create','新建'],['update','更新'],['duplicate','重复跳过'],['unauthorized','无权限'],['invalid','无效'],['conflict','冲突'],
  ].map(([status,label]) => ({status,label,count:Number(preview?.counts?.[status] || 0)}));
  const enabledStatusLabel = institution => institution?.enabled === false ? '停用' : '启用';
  const enabledStatusHelp = institution => institution?.enabled === false ? '机构已停用，不能创建新任务。' : '机构已启用，可按服务模块配置创建任务。';
  const renderDeletionPreview=(preview={},escapeHtml=value=>String(value??''))=>{
    const labels={uic_institutions:'机构',uic_institution_profiles:'公共档案',uic_institution_ops:'OPS 基础信息',uic_keyword_configs:'关键字',uic_survey_queries:'测绘语句',uic_scheduled_tasks:'任务排期',uic_query_tasks:'历史任务',uic_task_runs:'执行记录',uic_institution_module_status:'服务模块',uic_institution_media:'机构图片',uic_institution_icons:'机构图片',uic_institution_service_records:'客户自有资产',uic_list_entries:'白名单',uic_delivery_outbox:'投递及回执'};
    const counts=new Map();
    Object.entries(preview.affected_counts||{}).forEach(([key,count])=>{const label=labels[key]||'其他关联记录';counts.set(label,(counts.get(label)||0)+Number(count||0));});
    const scope=preview.scope||[],scopeIds=new Set(scope.map(row=>row.institution_id)),children=(preview.children||[]).filter(row=>scopeIds.has(row.parent_institution_id));
    return `<div class="institution-deletion-summary"><h3>涉及机构（${scope.length}）</h3><ul>${scope.map(row=>`<li>${escapeHtml(row.name||row.org_name||row.institution_id)}</li>`).join('')}</ul>${children.length&&!preview.include_descendants?`<p>保留的直属下级将成为独立机构：${children.map(row=>escapeHtml(row.name||row.org_name||row.institution_id)).join('、')}</p>`:''}<h3>关联数据范围</h3><ul>${[...counts].filter(([,count])=>count>0).map(([label,count])=>`<li>${escapeHtml(label)}：${count}</li>`).join('')||'<li>无其他关联记录</li>'}</ul>${preview.blocked?`<p class="task-mode-warning" role="alert">${escapeHtml(preview.reason||'当前存在执行中的任务，请任务结束后重试。')}</p>`:''}<p class="hint">仅删除 ReconFlow 中所选机构及其关联数据；保留其他机构仍使用的共享内容。此操作不可撤销。</p></div>`;
  };
  const downloadBlob = (blob, filename) => { const url=URL.createObjectURL(blob),anchor=document.createElement('a');anchor.href=url;anchor.download=filename;document.body.appendChild(anchor);anchor.click();anchor.remove();setTimeout(()=>URL.revokeObjectURL(url),1000); };
  const institutionImportTemplate = {
    title:'机构数据导入模板',
    description:'机构中心支持基础信息、OPS 信息、关键词、测绘语句、模块状态、白名单和自有资产。Logo图片、Icon图片可填写多个 ZIP 包内路径或图片 URL，表格中每行一个，JSON 中使用数组。',
    sheetName:'机构档案',
    headers:['类别','OPS ID','机构ID','机构名称','服务模块编码','服务模块名称','企业名称','配额上限','已用配额','Logo图片','Icon图片'],
    example:{'类别':'机构基础信息','OPS ID':'OPS-001','机构ID':'ORG-001','机构名称':'示例机构','企业名称':'示例机构','配额上限':'100000','已用配额':'0','Logo图片':'assets/logos/ORG-001-logo.png','Icon图片':'https://example.com/icon.png'}
  };

  async function initializeInstitutionTransfer({host:providedHost, api, escapeHtml, toast, institution=null, institutions=[], modules=[], loadModules, loadInstitutions, token, refreshInstitution, resolveStatusHost, onDeletionRequested, user, isCurrent=()=>true}) {
    const host = providedHost || document.querySelector('#institutionTransferActions'); if (!host) return;
    const getDescendants = rows => institution ? rows.filter(item => (item.path || []).some(node => node.institution_id === institution.institution_id) && item.institution_id !== institution.institution_id) : [];
    const activeModules = async () => (loadModules ? await loadModules() : modules).filter(item=>item.enabled);
    const openWithReferences = action => async () => {
      try {
        await action();
      } catch(error) {
        if(isCurrent())toast(error.message,true);
      }
    };
    const statusTag = institution ? `<span class="tag ${institution.enabled === false ? '' : 'green'}" data-institution-enabled-state title="${escapeHtml(enabledStatusHelp(institution))}">${escapeHtml(enabledStatusLabel(institution))}</span>` : '';
    const statusControl = institution ? (user?.is_superadmin ? `${statusTag}<button class="button secondary small" data-institution-enabled-toggle>${institution.enabled === false ? '启用机构' : '停用机构'}</button><button class="button danger small" type="button" data-institution-delete>删除机构</button>` : statusTag) : '';
    host.innerHTML = `${statusControl}<button class="button secondary small" data-transfer-import>导入</button><button class="button secondary small" data-transfer-export>导出</button>${(institution?.descendant_count||getDescendants(institutions).length) ? '<button class="button secondary small" data-transfer-copy>复制到下级</button>' : ''}`;
    const mount = html => { document.querySelector('#institutionTransferDialog')?.remove(); const dialog=document.createElement('dialog');dialog.id='institutionTransferDialog';dialog.className='uic-dialog transfer-dialog';dialog.innerHTML=html;document.body.appendChild(dialog);dialog.querySelectorAll('[data-transfer-close]').forEach(button=>button.onclick=()=>{dialog.close();dialog.remove();});dialog.showModal();return dialog; };

    const enabledToggle = host.querySelector('[data-institution-enabled-toggle]');
    statusViews.delete(host);
    if(enabledToggle)statusViews.set(host, changes => {
      Object.assign(institution, changes);
      const status = host.querySelector('[data-institution-enabled-state]');
      status.textContent = enabledStatusLabel(institution);
      status.title = enabledStatusHelp(institution);
      status.classList.toggle('green', institution.enabled !== false);
      enabledToggle.textContent = institution.enabled === false ? '启用机构' : '停用机构';
    });
    if (enabledToggle) enabledToggle.onclick = async event => {
      const button = event.currentTarget;
      if(globalThis.UICInstitutionOps?.canLeave&&!await globalThis.UICInstitutionOps.canLeave())return;
      if(!isCurrent() || button.disabled)return;
      const nextEnabled = institution.enabled === false;
      button.disabled = true;
      try {
        const result = await api(`/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/status`, {method:'PATCH', body:{enabled:nextEnabled, cascade_descendants:false, expected_version:institution.row_version}});
        const changes = {enabled:nextEnabled, ...(result.lifecycle?.institution || result.institution)};
        const activeHost = resolveStatusHost ? resolveStatusHost() : isCurrent() ? host : null;
        if(activeHost){
          statusViews.get(activeHost)?.(changes);
          toast(`机构已${changes.enabled === false ? '停用' : '启用'}`);
        }
        if (refreshInstitution && (activeHost || resolveStatusHost)) {
          await refreshInstitution({statusChanged:true, enabled:changes.enabled});
        }
      } catch (error) {
        toast(error.message || '机构启停状态更新失败', true);
      } finally {
        button.disabled = false;
      }
    };

    const deleteButton=host.querySelector('[data-institution-delete]');
    if(deleteButton&&onDeletionRequested)deleteButton.onclick=async()=>{
      if(globalThis.UICInstitutionOps?.canLeave&&!await globalThis.UICInstitutionOps.canLeave())return;
      const dialog=mount('<div class="dialog-head"><div><h2>删除机构</h2><p>'+escapeHtml(institution.org_name||institution.name||'')+'</p></div></div><div class="dialog-body"><label class="check"><input type="checkbox" data-delete-descendants>同时删除全部下级机构</label><p data-delete-help class="hint">直属下级会保留并成为独立机构。删除后无法撤销。</p></div><div class="dialog-actions"><button type="button" class="button secondary" data-transfer-close>取消</button><button type="button" class="button danger" data-delete-confirm>确认删除</button></div>');
      const checkbox=dialog.querySelector('[data-delete-descendants]');
      const help=dialog.querySelector('[data-delete-help]');
      checkbox.onchange=()=>{
        help.textContent=checkbox.checked?'所有层级的下级机构都会一并删除。删除后无法撤销。':'直属下级会保留并成为独立机构。删除后无法撤销。';
      };
      dialog.querySelector('[data-delete-confirm]').onclick=()=>{
        if(!isCurrent()||!dialog.isConnected)return;
        const request={institutionId:institution.institution_id,name:institution.org_name||institution.name,
          includeDescendants:checkbox.checked};
        dialog.close();
        dialog.remove();
        onDeletionRequested(request);
      };
    };

    host.querySelector('[data-transfer-export]').onclick = openWithReferences(async () => {
      const packages=globalThis.UICDataPackages;
      if (!packages?.openExport) return toast('统一导出组件尚未加载，请刷新页面后重试', true);
      const enabledModules=await activeModules();
      if(!isCurrent())return;
      packages.openExport({
        globalEndpoint:'/api/uic/exports/institutions',
        currentEndpoint:institution?`/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/export`:null,
        token, toast, escapeHtml,
        modules:enabledModules,
        scopeSelector:{defaultScope:'global',currentInstitution:institution},
        includeRelativesByDefault:true,
        defaultName:institution?`${institution.org_name||institution.name||institution.institution_id}-机构数据`:'全部机构数据',
        template:{
          title:'机构数据模板',
          description:'根据已勾选类别生成对应宽表字段；导入优先按 OPS ID 匹配机构，其次按 ReconFlow 机构ID。',
          sheetName:'机构档案',
          headers:['类别','OPS ID','机构ID','机构名称','服务模块编码','服务模块名称','企业名称','配额上限','已用配额','Logo图片','Icon图片'],
          example:{'类别':'机构基础信息','OPS ID':'OPS-001','机构ID':'ORG-001','机构名称':'示例机构','企业名称':'示例机构','配额上限':'100000','已用配额':'0','Logo图片':'assets/logos/ORG-001-logo.png','Icon图片':'https://example.com/icon.png'}
        }
      });
    });

    host.querySelector('[data-transfer-import]').onclick = openWithReferences(async () => {
      const packages=globalThis.UICDataPackages;
      if (!packages?.openImport) return toast('统一导入组件尚未加载，请刷新页面后重试', true);
      const enabledModules=await activeModules();
      if(!isCurrent())return;
      packages.openImport({
        api, token, toast, escapeHtml,
        scopeSelector:{defaultScope:'global',currentInstitution:institution},
        modules:enabledModules,
        template:institutionImportTemplate,
        onComplete:async()=>{toast('导入已完成，请刷新机构列表');if(refreshInstitution)await refreshInstitution();},
      });
    });

    host.querySelector('[data-transfer-copy]')?.addEventListener('click', openWithReferences(async () => {
      const [enabledModules,catalog]=await Promise.all([activeModules(),loadInstitutions?loadInstitutions():institutions]);
      const descendants=getDescendants(catalog);
      if(!isCurrent())return;
      const recordGroups=await Promise.all(enabledModules.map(async module=>({module,records:(await api(`/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/service-records?module_code=${encodeURIComponent(module.module_code)}`)).records||[]})));
      if(!isCurrent())return;
      const dialog=mount(`<form method="dialog" data-copy-form><div class="dialog-head"><div><h2>复制配置到下级机构</h2><p>复制后各机构数据相互独立；公共机构档案不会被复制。</p></div><button type="button" class="icon-button" data-transfer-close>×</button></div><div class="dialog-body transfer-copy-body"><fieldset><legend>目标下级机构</legend>${descendants.map(item=>`<label class="check"><input type="checkbox" name="target_ids" value="${escapeHtml(item.institution_id)}">${escapeHtml((item.path||[]).map(node=>node.name).join(' / '))}</label>`).join('')}</fieldset><fieldset><legend>机构关键字</legend>${(institution.keywords||[]).map(row=>`<label class="check"><input type="checkbox" name="keyword_ids" value="${row.keyword_id}">${escapeHtml(row.keyword)} · ${escapeHtml(row.keyword_type)}</label>`).join('')||'<span class="muted">暂无关键字</span>'}</fieldset><fieldset><legend>服务类型（默认不选）</legend>${(institution.module_statuses||[]).filter(row=>row.engagement_status!=='unconfigured').map(row=>`<label class="check"><input type="checkbox" name="module_status_codes" value="${escapeHtml(row.module_code)}">${escapeHtml(row.display_name)} · ${escapeHtml(row.engagement_status)}</label>`).join('')||'<span class="muted">暂无已配置状态</span>'}</fieldset><fieldset><legend>自有资产</legend>${recordGroups.flatMap(group=>group.records.map(record=>`<label class="check"><input type="checkbox" name="service_record_ids" value="${record.record_id}">${escapeHtml(group.module.display_name)} · 自有资产 #${record.record_id}</label>`)).join('')||'<span class="muted">暂无自有资产</span>'}</fieldset><div data-copy-preview></div></div><div class="dialog-actions"><button type="button" class="button secondary" data-transfer-close>取消</button><button class="button" type="submit">预览复制</button><button class="button" type="button" data-copy-apply hidden>确认复制</button></div></form>`);
      const form=dialog.querySelector('[data-copy-form]'),previewHost=dialog.querySelector('[data-copy-preview]'),apply=dialog.querySelector('[data-copy-apply]');let copyId='';
      form.onsubmit=async event=>{event.preventDefault();const data=new FormData(form),selection={keyword_ids:data.getAll('keyword_ids').map(Number),module_status_codes:data.getAll('module_status_codes'),service_record_ids:data.getAll('service_record_ids').map(Number),list_entry_ids:[]},valid=validateCopySelection(selection);if(!valid.ok)return toast(valid.message,true);const targets=data.getAll('target_ids');if(!targets.length)return toast('请选择至少一个下级机构',true);const result=await api(`/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/descendant-copy/preview`,{method:'POST',body:{target_ids:targets,selection}});copyId=result.preview.copy_id;previewHost.innerHTML=`<div class="transfer-summary">${previewSummary(result.preview).map(item=>`<span><strong>${item.count}</strong>${item.label}</span>`).join('')}</div>`;apply.hidden=false;};
      apply.onclick=async()=>{const data=await api(`/api/uic/descendant-copies/${encodeURIComponent(copyId)}/apply`,{method:'POST'});previewHost.insertAdjacentHTML('beforeend',`<div class="transfer-result">已创建 ${data.result.created} 项，跳过重复 ${data.result.duplicates} 项。</div>`);apply.disabled=true;toast('已复制到下级机构');};
    }));
  }

  return {buildExportQuery, validateCopySelection, previewSummary, renderDeletionPreview, initializeInstitutionTransfer};
});
