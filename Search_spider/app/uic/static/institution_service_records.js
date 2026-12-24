(function (root, factory) {
  'use strict';
  const exports = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = exports;
  if (root) {
    root.UICInstitutionServiceRecords = exports;
    root.initializeInstitutionServiceRecords = exports.initializeInstitutionServiceRecords;
    root.openQuickInstitutionDialog = exports.openQuickInstitutionDialog;
  }
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const controlTypeForField = field => {
    if (field?.field_code === 'title_filter_keywords') return 'textarea';
    if (field?.data_type === 'boolean') return 'select';
    if (field?.data_type === 'textarea') return 'textarea';
    return ({email:'email', number:'number', url:'url', phone:'tel'}[field?.data_type] || 'text');
  };
  const normalizeFormValue = (field, value) => {
    if (field.data_type === 'boolean') return value === '' ? undefined : value === 'true';
    if (field.data_type === 'number') return value === '' ? undefined : Number(value);
    if (field.field_code === 'title_filter_keywords') return keywordLines(value);
    const clean = String(value ?? '').trim();
    return clean === '' ? undefined : clean;
  };
  const keywordLines = value => {
    const rows=Array.isArray(value)?value:String(value??'').split(/\r\n?|\n/);
    if(rows.some(row=>typeof row!=='string'))throw Error('标题排除词必须全部为字符串');
    return [...new Set(rows.map(row=>row.trim()).filter(Boolean))];
  };
  const fieldInputValue = (field,value) => field.field_code==='title_filter_keywords'?keywordLines(value).join('\n'):String(value??'');
  const buildRecordPayload = (fields, formValues) => Object.fromEntries(
    (fields || []).map(field => [field.field_code, normalizeFormValue(field, formValues[field.field_code])])
      .filter(([, value]) => value !== undefined)
  );
  const visibleFields = fields => (fields || []).filter(field => field.enabled && (field.ownership || 'module') === 'module');
  const PRIMARY_CERTIFICATE_FIELDS = ['certificate_sha256', 'certificate_md5'];
  const ALTERNATE_CERTIFICATE_FIELDS = ['certificate_sha256_alt', 'certificate_md5_alt'];
  const APK_FIELD_CODES = ['software_name', 'apk_name', 'package_name', 'version', ...PRIMARY_CERTIFICATE_FIELDS, 'file_sha256', 'file_md5'];
  const CLEARABLE_APP_FIELDS = new Set([...APK_FIELD_CODES, ...ALTERNATE_CERTIFICATE_FIELDS]);
  const shouldShowApkUpload = ({moduleCode, writable, record}) => moduleCode === 'counterfeit_app' && Boolean(writable) && !record;
  const applyApkPreviewValues = (form, parsed = {}) => {
    APK_FIELD_CODES.forEach(fieldCode => {
      const control = form?.elements?.[fieldCode];
      if (control && parsed[fieldCode] !== undefined && parsed[fieldCode] !== null) control.value = String(parsed[fieldCode]);
    });
    return parsed;
  };
  const previewApk = async ({api, institutionId, file, form, FormDataCtor = globalThis.FormData}) => {
    const body = new FormDataCtor();
    body.append('file', file);
    const result = await api(`/api/uic/institutions/${encodeURIComponent(institutionId)}/counterfeit-app/apk-preview`, {method:'POST', body});
    applyApkPreviewValues(form, result.parsed || {});
    return result;
  };
  const engagementStatusLabel = status => ({unconfigured:'未配置', presales:'推广', signed:'签约', pov_testing:'POV', testing:'测试'}[status] || '未配置');
  const renderServiceActivationControl = (moduleStatus = {}, definition = {}) => {
    if (!definition.enabled) return '<span class="tag">模块已停用</span>';
    return `<span class="tag ${moduleStatus.service_enabled ? 'green' : ''}">${moduleStatus.service_enabled ? '服务已启用' : '服务已停用'}</span>`;
  };
  const serviceModuleSummary = (definition = {}, moduleStatus = {}) => {
    const fieldCount = Number(definition.active_field_count || 0);
    if (!definition.enabled) return `模块已停用 · 历史只读 · ${fieldCount} 个定义字段`;
    const activation = moduleStatus.service_enabled ? '已开启' : '未开启';
    return `${activation} · ${engagementStatusLabel(moduleStatus.engagement_status)} · ${fieldCount} 个定义字段`;
  };

  const buildInstitutionCreateRequest = (name, parentInstitutionId = '') => ({
    path:'/api/uic/institutions',
    method:'POST',
    body:{
      name:String(name || '').trim(),
      parent_institution_id:String(parentInstitutionId || '').trim() || null,
    },
  });
  const institutionCreateInitialName = (searchValue, institutions = []) => {
    const clean = String(searchValue || '').trim();
    if (!clean) return '';
    return clean;
  };
  const institutionSearch=typeof require==='function'&&typeof module!=='undefined'&&module.exports?require('./institution_search.js'):globalThis.UICInstitutionSearch;
  const filterDirectChildren = (children, query = '') => {
    const cleanQuery = String(query || '').trim().toLowerCase();
    if (!cleanQuery) return children || [];
    return (children || []).filter(child => institutionSearch.matchesInstitutionRecord(child,cleanQuery));
  };
  const renderDirectChildList = (children, escapeHtml) => {
    const rows = children || [];
    if (!rows.length) return '<div class="direct-child-empty">暂无直属子机构</div>';
    return `<div class="direct-child-search"><input class="input" type="search" data-child-search placeholder="搜索下级机构" aria-label="搜索下级机构"></div><div class="direct-child-list">${rows.map(child => `<button type="button" class="direct-child-row" data-hierarchy-org="${escapeHtml(child.institution_id)}"><span><strong>${escapeHtml(child.org_name)}</strong><small>${escapeHtml(child.institution_id)} · OPS ID: ${escapeHtml(child.ops_tenant_id || '未提供')} · ${child.direct_child_count ? `${child.direct_child_count} 个直属下级` : '暂无直属下级'}</small></span><span class="direct-child-enter">进入 <b aria-hidden="true">›</b></span></button>`).join('')}</div><div class="direct-child-no-results" data-child-no-results hidden>未找到匹配的下级机构</div>`;
  };

  const displayValue = value => {
    if (value === true) return '是';
    if (value === false) return '否';
    if (value === null || value === undefined || value === '') return '—';
    return Array.isArray(value) ? value.join('\n') : typeof value === 'object' ? JSON.stringify(value, null, 2) : String(value);
  };
  function controlHtml(field, value, escapeHtml) {
    const type = controlTypeForField(field);
    const safeValue = escapeHtml(fieldInputValue(field,value));
    const required = field.required ? 'required' : '';
    if (type === 'textarea') return `<textarea class="textarea" name="${escapeHtml(field.field_code)}" rows="3" ${required}>${safeValue}</textarea>`;
    if (type === 'select') return `<select class="select" name="${escapeHtml(field.field_code)}" ${required}><option value="">${field.required ? '请选择' : '暂不填写'}</option><option value="true" ${value === true ? 'selected' : ''}>是</option><option value="false" ${value === false ? 'selected' : ''}>否</option></select>`;
    return `<input class="input" type="${type}" name="${escapeHtml(field.field_code)}" value="${safeValue}" ${required}>`;
  }

  function recordFieldsHtml(fields, values, moduleCode, escapeHtml) {
    const render = field => {
      const label = escapeHtml(field.field_name || field.field_code);
      const value = values[field.field_code] ?? (field.data_type === 'boolean' ? false : '');
      return '<label class="field"><span>'+label+(field.required?' *':'')+'</span>'+
        controlHtml(field,value,escapeHtml)+'<small class="hint">'+escapeHtml(field.help_text||'')+'</small></label>';
    };
    if(moduleCode!=='counterfeit_app')return fields.map(render).join('');
    const primary = fields.filter(field=>PRIMARY_CERTIFICATE_FIELDS.includes(field.field_code));
    const alternate = fields.filter(field=>ALTERNATE_CERTIFICATE_FIELDS.includes(field.field_code));
    const hasAlternate = alternate.some(field=>String(values[field.field_code]??'').trim());
    const groups = '<div class="app-certificate-fields">'+
      (primary.length?'<fieldset class="app-certificate-group" data-certificate-primary><legend>签名证书 1</legend>'+
        primary.map(render).join('')+'</fieldset>':'')+
      (alternate.length?'<fieldset class="app-certificate-group" data-certificate-alternate'+(hasAlternate?'':' hidden')+
        '><legend>签名证书 2</legend>'+alternate.map(render).join('')+
        '<button type="button" class="button secondary small" data-certificate-remove>移除第二套</button></fieldset>'+
        '<button type="button" class="button secondary small" data-certificate-add'+(hasAlternate?' hidden':'')+'>新增一套签名证书</button>':'')+
      '<p class="hint">审核以证书 SHA256 匹配签名。仅填写 MD5 也可以保存。</p></div>';
    let rendered = false;
    return fields.map(field=>{
      const code = field.field_code;
      if(!PRIMARY_CERTIFICATE_FIELDS.includes(code)&&!ALTERNATE_CERTIFICATE_FIELDS.includes(code))return render(field);
      if(rendered)return '';
      rendered = true;
      return groups;
    }).join('');
  }

  // Both the owned-assets view and review-materials view edit the same record.
  function createRecordEditor({api,escapeHtml,toast,institution,moduleCode,fields,writable,isCurrent=()=>true,onSaved=async()=>{}}){
    const hasFields=fields.length>0;
    let dialog=null,baseline='',saving=false,disposed=false,parsing=false;
    const valid=()=>!disposed&&isCurrent();
    const raw=()=>dialog?Object.fromEntries(new FormData(dialog.querySelector('form'))):{};
    const dirty=()=>Boolean(dialog)&&JSON.stringify(raw())!==baseline;
    const confirmLeave=()=>!saving&&!parsing&&(!dirty()||globalThis.confirm?.('有未保存的应用资料，确定放弃这些修改吗？')===true);
    const close=()=>{dialog?.close();dialog?.remove();dialog=null;};
    const controller={hasUnsavedChanges:dirty,isSaving:()=>saving||parsing,canLeave:async()=>confirmLeave(),dispose(){disposed=true;close();},open(record=null){
      if(!valid()||!writable||!confirmLeave())return;
      close();dialog=document.createElement('dialog');dialog.className='uic-dialog';
      const apkUpload=hasFields&&shouldShowApkUpload({moduleCode,writable,record})?'<section class="field" data-apk-upload-section><label>APK 自动解析</label><input class="input" type="file" accept=".apk,application/vnd.android.package-archive" data-editor-apk><button type="button" class="button secondary" data-editor-parse>解析 APK</button><small class="hint">解析只回填表单，不会自动保存；请确认字段后保存。</small></section>':'';
      dialog.innerHTML=`<form class="dialog-card"><div class="dialog-head"><h2>${record?'编辑自有资产':'新增自有资产'}</h2><button type="button" class="icon-button" data-editor-close aria-label="关闭">×</button></div><div class="dialog-body service-record-form-fields">${apkUpload}${recordFieldsHtml(fields,record?.values||{},moduleCode,escapeHtml)}<p class="hint" role="status" data-editor-status>${hasFields?'':'暂未配置字段，请联系管理员'}</p></div><div class="dialog-actions"><button type="button" class="button secondary" data-editor-close>取消</button><button type="submit" class="button" ${hasFields?'':'disabled'}>保存</button></div></form>`;
      document.body.appendChild(dialog);
      const currentDialog=dialog,form=dialog.querySelector('form'),status=dialog.querySelector('[data-editor-status]');
      const current=()=>valid()&&dialog===currentDialog;
      baseline=JSON.stringify(raw());
      dialog.querySelectorAll('[data-editor-close]').forEach(button=>button.onclick=()=>{if(confirmLeave())close();});
      dialog.oncancel=event=>{event.preventDefault();if(confirmLeave())close();};
      const alternate=form.querySelector('[data-certificate-alternate]');
      if(alternate){
        const add=form.querySelector('[data-certificate-add]');
        const inputs=Array.from(alternate.querySelectorAll('input'));
        add.onclick=()=>{
          alternate.hidden=false;add.hidden=true;inputs[0]?.focus();
        };
        alternate.querySelector('[data-certificate-remove]').onclick=()=>{
          inputs.forEach(input=>{input.value='';});
          alternate.hidden=true;add.hidden=false;add.focus();
        };
      }
      const parse=dialog.querySelector('[data-editor-parse]');
      if(parse)parse.onclick=async()=>{
        if(!current()||saving||parsing)return;
        const file=form.querySelector('[data-editor-apk]')?.files?.[0];if(!file){status.textContent='请先选择 APK 文件';return;}
        parsing=true;parse.disabled=true;status.textContent='正在解析 APK…';
        try{const body=new FormData();body.append('file',file);const result=await api(`/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/counterfeit-app/apk-preview`,{method:'POST',body});if(current()){applyApkPreviewValues(form,result.parsed||{});status.textContent=(result.parsed?.warnings||[]).join('；')||'解析完成，请确认字段后保存';}}
        catch(error){if(current())status.textContent='解析失败：'+error.message;}
        finally{parsing=false;if(current())parse.disabled=false;}
      };
      form.onsubmit=async event=>{
        event.preventDefault();if(!hasFields||!current()||saving||parsing)return;
        let values;try{
          const formValues=raw();values=buildRecordPayload(fields,formValues);
          if(record&&moduleCode==='counterfeit_app')fields.forEach(field=>{
            const code=field.field_code;
            if(CLEARABLE_APP_FIELDS.has(code)&&typeof record.values?.[code]==='string'&&record.values[code].trim()&&Object.hasOwn(formValues,code)&&!String(formValues[code]??'').trim())values[code]=null;
          });
        }catch(error){status.textContent=error.message;return;}
        saving=true;const submit=form.querySelector('[type="submit"]');submit.disabled=true;
        try{await api(record?`/api/uic/service-records/${record.record_id}`:`/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/service-records`,{method:record?'PATCH':'POST',body:record?{values}:{module_code:moduleCode,values}});if(!current())return;baseline=JSON.stringify(raw());close();toast(record?'自有资产已更新':'自有资产已新增');await onSaved();}
        catch(error){if(current())status.textContent='保存失败：'+error.message;else if(valid())toast('资料已保存，列表刷新失败：'+error.message,true);}
        finally{saving=false;if(current())submit.disabled=false;}
      };
      dialog.showModal();form.querySelector('input,textarea,select')?.focus();
    }};
    return controller;
  }

  const collectionPagination=()=>globalThis.UICConfigPagination||(typeof require==='function'?require('./config_pagination.js'):null);
  let activeRecordsController=null;
  async function initializeInstitutionServiceRecords({api, escapeHtml, toast, institution, user, token, refreshInstitution}) {
    const host=document.querySelector('#institutionServiceRecords');if(!host)return;
    activeRecordsController?.dispose();
    let disposed=false,viewGeneration=0,recordsVersion=0,listController=null,recordEditor=null,currentCode='',currentData=null,selectedCategory='assets';
    const deletingRecords = new Set();
    const states=new Map(),moduleCategories=new Map(),pages=collectionPagination();
    const valid=()=>!disposed&&host.isConnected!==false;
    const stateFor=(category=selectedCategory)=>{const key=currentCode+':'+category;if(!states.has(key))states.set(key,pages.createCollectionState());return states.get(key);};
    const remember=()=>pages.rememberCollectionDraft(host,stateFor());
    const invalidate=()=>{viewGeneration++;recordsVersion++;listController?.dispose();listController=null;recordEditor?.dispose();recordEditor=null;};
    const controller={canLeave:async()=>!recordEditor||await recordEditor.canLeave(),hasUnsavedChanges:()=>Boolean(recordEditor?.hasUnsavedChanges()),isSaving:()=>Boolean(recordEditor?.isSaving()),dispose(){disposed=true;invalidate();},reload:()=>loadRecords(),states};
    activeRecordsController=controller;
    const definitions=await api('/api/uic/service-definitions');if(!valid())return controller;
    const modules=definitions.modules||[],statuses=Object.fromEntries((institution.module_statuses||[]).map(item=>[item.module_code,item]));
    currentCode=modules.find(item=>item.enabled)?.module_code||modules[0]?.module_code||'';
    const categoryOptions=()=>{
      const options=[['assets','自有资产']];
      if(currentCode==='counterfeit_app')options.push(['domain','白名单'],['title_filter_keywords','标题过滤关键词']);
      else options.push(['white','白名单']);
      const definition=modules.find(item=>item.module_code===currentCode);
      if(definition?.list_definitions?.some(item=>item.list_kind==='gray'&&item.configured))options.push(['gray','灰名单']);
      return options;
    };
    const categoryLabel=()=>categoryOptions().find(([code])=>code===selectedCategory)?.[1]||'自有资产';
    const transferOptions=({module,category,label,fields=[],listKind='',listScope=''})=>({
      api,token,toast,escapeHtml,
      scope:{section_transfer:true,institution_id:institution.institution_id,module_code:module.module_code,category,
        ...(listKind?{list_kind:listKind}:{}),...(listScope?{list_scope:listScope}:{})},
      section:{institution:institution.org_name,module:module.display_name,label,fields,
        endpoint:`/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/service-transfer`,
        filename:`${institution.org_name}-${module.display_name}-${label}`},
    });
    const openSectionImport=(config,onComplete)=>globalThis.UICDataPackages?.openImport?.({...transferOptions(config),onComplete});
    const openSectionExport=(config,filters)=>{
      const options=transferOptions(config), section=options.section;
      return globalThis.UICDataPackages?.openTableExport?.({...options,filters,title:'导出'+section.label,
        endpoint:section.endpoint+'/export',filename:section.filename});
    };
    const errorStatus=error=>{if(!valid())return;const message=host.querySelector('[data-owned-load-status]');if(message)message.textContent='自有资产加载失败，保留上次结果。';toast('自有资产加载失败：'+error.message,true);};
    const loadRecords=async(candidate=stateFor('assets'))=>{
      if(!currentCode||!valid())return;
      const version=++recordsVersion,generation=viewGeneration,owner=currentCode,category=selectedCategory,requestState={...candidate};
      const message=host.querySelector('[data-owned-load-status]');if(message)message.textContent='正在加载自有资产…';
      try{
        const result=await api('/api/uic/institutions/'+encodeURIComponent(institution.institution_id)+'/service-records?module_code='+encodeURIComponent(owner)+'&'+pages.collectionParams(requestState));
        if(!valid()||version!==recordsVersion||generation!==viewGeneration||owner!==currentCode||category!==selectedCategory)return;
        currentData=result;
        Object.assign(stateFor('assets'),{page:Number(result.pagination?.page)||requestState.page,q:requestState.q||'',field:requestState.field||'',field_value:requestState.field_value||''});
        await render();
      }catch(error){
        if(!valid()||version!==recordsVersion||generation!==viewGeneration||owner!==currentCode||category!==selectedCategory)return;
        errorStatus(error);
        if(!currentData){host.innerHTML='<div class="task-mode-warning">自有资产加载失败。<button class="button secondary" type="button" data-record-retry>重试</button></div>';host.querySelector('[data-record-retry]').onclick=()=>loadRecords();}
      }
    };

    const render = () => {
      if (!currentData) { host.innerHTML = '<div class="empty">暂无服务模块</div>'; return; }
      const module = currentData.module;
      const definition = modules.find(item => item.module_code === module.module_code) || {};
      const moduleStatus = statuses[module.module_code] || {engagement_status:'unconfigured', service_enabled:module.service_enabled, can_write:Boolean(user?.is_superadmin || module.can_write)};
      const writable = Boolean(module.can_write && definition.enabled);
      const fields = currentData.fields || [];
      const activeFields = visibleFields(fields);
      const fieldByCode = Object.fromEntries(fields.map(field => [field.field_code, field]));
      const recordCards = (currentData.records || []).map((record, index) => {
        const activeRows = activeFields.map(field => `<div class="service-value-row"><dt>${escapeHtml(field.field_name)}</dt><dd>${escapeHtml(displayValue(record.values?.[field.field_code]))}</dd></div>`).join('');
        const inactiveRows = Object.entries(record.inactive_values || {}).map(([code, value]) => `<div class="service-value-row inactive"><dt>${escapeHtml(fieldByCode[code]?.field_name || code)} <span class="tag">${fieldByCode[code]?.deleted_at ? '字段已删除' : '字段已停用'}</span></dt><dd>${escapeHtml(displayValue(value))}</dd></div>`).join('');
        return `<article class="institution-service-record"><div class="record-card-head"><div><span class="tag blue">自有资产 ${(Number(currentData.pagination?.page||1)-1)*20+index+1}</span><small>编号 #${record.record_id}</small></div>${writable ? `<div class="button-row"><button type="button" class="button secondary small" data-edit-service-record="${record.record_id}">编辑自有资产</button><button type="button" class="button danger small" data-delete-service-record="${record.record_id}">删除自有资产</button></div>` : `<span class="muted">${module.service_enabled ? '只读' : '服务未开启'}</span>`}</div><dl>${activeRows}${inactiveRows}</dl></article>`;
      }).join('') || '<div class="empty">该机构在当前模块下暂无自有资产</div>';
      const collectionState=stateFor('assets'),pagination=currentData.pagination||{page:1,pages:1,total:(currentData.records||[]).length,page_size:20};
      const categories=categoryOptions().map(([code,label])=>'<button class="tab '+(code===selectedCategory?'active':'')+'" type="button" role="tab" id="institution-record-tab-'+code+'" aria-controls="institution-record-category" aria-selected="'+(code===selectedCategory)+'" data-record-category="'+code+'">'+label+'</button>').join('');
      const pager='<div class="record-pager institution-collection-pager"><span class="hint" aria-live="polite">共 '+Number(pagination.total||0)+' 条 · 第 '+Number(pagination.page||1)+' / '+Number(pagination.pages||1)+' 页 · 每页 20 条</span><div class="button-row"><button class="button secondary small" type="button" data-record-page="'+(Number(pagination.page||1)-1)+'" '+(Number(pagination.page||1)<=1?'disabled':'')+'>上一页</button><button class="button secondary small" type="button" data-record-page="'+(Number(pagination.page||1)+1)+'" '+(Number(pagination.page||1)>=Number(pagination.pages||1)?'disabled':'')+'>下一页</button>'+pages.renderJump({...pagination,label:'自有资产'})+'</div></div>';
      const assetActions='<button class="button secondary" type="button" data-export-service-records>导出</button>'+(writable?'<button class="button secondary" type="button" data-import-service-records>导入</button><button class="button" type="button" data-add-service-record>新增自有资产</button>':'');
      const categoryBody=selectedCategory==='assets'?'<div data-owned-assets><div class="config-title"><h3>自有资产</h3><div class="button-row">'+assetActions+'</div></div>'+pages.collectionSearch(activeFields,collectionState,{label:'自有资产',escapeHtml})+'<p class="hint" role="status" data-owned-load-status></p><div class="institution-service-records">'+recordCards+'</div>'+pager+'</div>':'<div data-institution-whitelist><div class="boot"><span class="spinner"></span><span>正在加载'+categoryLabel()+'…</span></div></div>';
      host.innerHTML='<div class="institution-service-layout"><nav class="institution-service-modules" aria-label="服务模块">'+modules.map(item=>'<button type="button" class="service-module-button '+(item.module_code===currentCode?'active':'')+' '+(item.enabled?'':'disabled')+'" data-record-module="'+escapeHtml(item.module_code)+'"><span>'+escapeHtml(item.display_name)+'</span><small>'+escapeHtml(serviceModuleSummary(item,statuses[item.module_code]))+'</small></button>').join('')+'</nav><div class="institution-service-content"><div class="config-title service-record-title"><div><h3>'+escapeHtml(module.display_name)+'</h3><div class="hint">'+(!definition.enabled?'该服务模块已停用，历史自有资产保留为只读。':!module.service_enabled?'该机构尚未开启此服务；开启后可新增和编辑自有资产。服务状态请在上方 OPS 基础信息中维护。':'这里只录入当前服务模块下的自有资产字段；机构名称、域名等公共信息仍在“公共机构档案”维护。')+'</div></div><div class="button-row"><span class="tag">'+engagementStatusLabel(moduleStatus.engagement_status)+'</span>'+renderServiceActivationControl(moduleStatus,definition)+'</div></div><div class="tabs institution-service-category-tabs" role="tablist" aria-label="资产栏目">'+categories+'</div><section id="institution-record-category" role="tabpanel" aria-labelledby="institution-record-tab-'+selectedCategory+'">'+categoryBody+'</section></div></div>';
      bind(module, activeFields, writable);
      if(selectedCategory==='assets')return;
      const generation=viewGeneration,owner=currentCode,category=selectedCategory;
      return globalThis.UICInstitutionLists?.initialize?.({
        host:host.querySelector('[data-institution-whitelist]'),api,institution,module:definition,state:stateFor(),
        listKind:category==='gray'?'gray':'white',listScope:category==='white'||category==='gray'?'':category,
        label:categoryLabel(),isCurrent:()=>valid()&&generation===viewGeneration&&owner===currentCode&&category===selectedCategory,
        escapeHtml, toast,
        openImport:({fields,listScope,label,onComplete}) => openSectionImport(
          {module,category:'list_entry',listKind:category==='gray'?'gray':'white',fields,listScope,label},
          typeof onComplete==='function'?onComplete:loadRecords),
        openExport:({fields,listScope,label,filters}) => openSectionExport(
          {module,category:'list_entry',listKind:category==='gray'?'gray':'white',fields,listScope,label},filters),
      }).then(result=>{if(valid()&&generation===viewGeneration&&owner===currentCode&&category===selectedCategory)listController=result;else result?.dispose?.();}).catch(error => {if(valid()&&generation===viewGeneration)toast(`${categoryLabel()}加载失败：${error.message}`, true);});
    };

    const bind = (module, activeFields, writable) => {
      host.querySelectorAll('[data-record-module]').forEach(button=>button.onclick=async()=>{
        if(!valid()||button.dataset.recordModule===currentCode||!await controller.canLeave())return;
        remember();invalidate();currentCode=button.dataset.recordModule;selectedCategory=moduleCategories.get(currentCode)||'assets';currentData=null;
        host.innerHTML='<div class="boot"><span class="spinner"></span><span>正在加载自有资产…</span></div>';await loadRecords();
      });
      host.querySelectorAll('[data-record-category]').forEach(button=>button.onclick=async()=>{
        if(!valid()||button.dataset.recordCategory===selectedCategory||!await controller.canLeave())return;
        remember();invalidate();selectedCategory=button.dataset.recordCategory;moduleCategories.set(currentCode,selectedCategory);await render();
      });
      const assetHost=host.querySelector('[data-owned-assets]');
      if(assetHost){
        const collectionState=stateFor('assets');
        pages.bindCollectionSearch(assetHost,activeFields,collectionState,candidate=>loadRecords(candidate));
        pages.bindJump(assetHost,{onJump:number=>{remember();return loadRecords({...collectionState,page:number});},onError:errorStatus});
        assetHost.querySelectorAll('[data-record-page]').forEach(button=>button.onclick=()=>{if(button.disabled||!valid())return;remember();return loadRecords({...collectionState,page:Number(button.dataset.recordPage)});});
      }
      recordEditor?.dispose();
      recordEditor=createRecordEditor({api,escapeHtml,toast,institution,moduleCode:module.module_code,fields:activeFields,writable,isCurrent:valid,onSaved:loadRecords});
      const open=record=>recordEditor.open(record);
      host.querySelector('[data-add-service-record]')?.addEventListener('click', () => open(null));
      const assetTransfer={module,category:'service_record',label:'自有资产',fields:activeFields};
      host.querySelector('[data-import-service-records]')?.addEventListener('click', () => openSectionImport(assetTransfer,loadRecords) || toast('导入组件尚未加载', true));
      host.querySelector('[data-export-service-records]')?.addEventListener('click', () => {
        const state=stateFor('assets'),filters={q:state.q||''};
        if(state.field&&state.field_value)filters['field_'+state.field]=state.field_value;
        return openSectionExport(assetTransfer,filters)||toast('导出组件尚未加载', true);
      });
      host.querySelectorAll('[data-edit-service-record]').forEach(button => button.onclick = () => open((currentData.records || []).find(record => record.record_id === Number(button.dataset.editServiceRecord))));
      host.querySelectorAll('[data-delete-service-record]').forEach(button => {
        button.onclick = async () => {
          if (!valid() || button.disabled || !writable) return;
          const id = button.dataset.deleteServiceRecord;
          if (deletingRecords.has(id)) return;
          if (!globalThis.confirm('确定删除自有资产 #'+id+' 吗？')) return;
          const generation = viewGeneration;
          const current = () => valid() && generation === viewGeneration;
          deletingRecords.add(id);
          button.disabled = true;
          try {
            await api('/api/uic/service-records/'+encodeURIComponent(id),{method:'DELETE'});
            if (current()) {
              toast('自有资产已删除');
              await loadRecords();
            }
          } catch (error) {
            if (current()) toast('删除自有资产失败：'+error.message,true);
          } finally {
            deletingRecords.delete(id);
            if (button.isConnected) button.disabled = false;
          }
        };
      });

    };

    host.innerHTML = '<div class="boot"><span class="spinner"></span><span>正在加载自有资产…</span></div>';
    await loadRecords();
    return controller;
  }

  function openQuickInstitutionDialog({api, toast, initialName = '', parentInstitutionId = '', parentName = '', onCreated}) {
    document.querySelector('#quickInstitutionDialog')?.remove();
    const dialog = document.createElement('dialog');
    dialog.id = 'quickInstitutionDialog'; dialog.className = 'uic-dialog';
    dialog.innerHTML = `<form method="dialog" id="quickInstitutionForm"><div class="dialog-head"><div><h2>${parentInstitutionId ? '新建子机构' : '新建机构'}</h2><p>先填写机构名称，其余公共信息可以稍后补充。</p></div><button type="button" class="icon-button" data-close-quick-institution aria-label="关闭">×</button></div><div class="dialog-body">${parentInstitutionId ? `<div class="readonly-note">上级机构：${String(parentName || parentInstitutionId).replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]))}</div>` : ''}<div class="field"><label>机构名称</label><input class="input" name="org_name" value="" required></div></div><div class="dialog-actions"><button type="button" class="button secondary" data-close-quick-institution>取消</button><button type="submit" class="button">创建并继续</button></div></form>`;
    document.body.appendChild(dialog);
    const form = dialog.querySelector('form'); form.elements.org_name.value = initialName;
    const close = () => { dialog.close(); dialog.remove(); };
    dialog.querySelectorAll('[data-close-quick-institution]').forEach(button => button.onclick = close);
    form.onsubmit = async event => {
      event.preventDefault(); const name = form.elements.org_name.value.trim();
      if (!name) return toast('机构名称不能为空', true);
      const request = buildInstitutionCreateRequest(name, parentInstitutionId);
      await api(request.path, {method:request.method, body:request.body});
      dialog.close(); dialog.remove(); toast('机构已创建'); await onCreated(name);
    };
    dialog.showModal(); form.elements.org_name.focus();
  }

  return {canLeave:async()=>!activeRecordsController||await activeRecordsController.canLeave(),hasUnsavedChanges:()=>Boolean(activeRecordsController?.hasUnsavedChanges()),isSaving:()=>Boolean(activeRecordsController?.isSaving()),disposeActive(){activeRecordsController?.dispose();activeRecordsController=null;},createRecordEditor,keywordLines,fieldInputValue,controlHtml,displayValue,controlTypeForField, normalizeFormValue, buildRecordPayload, visibleFields, APK_FIELD_CODES, shouldShowApkUpload, applyApkPreviewValues, previewApk, engagementStatusLabel, renderServiceActivationControl, serviceModuleSummary, buildInstitutionCreateRequest, institutionCreateInitialName, filterDirectChildren, renderDirectChildList, initializeInstitutionServiceRecords, openQuickInstitutionDialog};
});
