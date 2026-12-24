(function (root, factory) {
  'use strict';
  const exports = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = exports;
  if (root) {
    root.UICInstitutionConfig = exports;
    root.initializeInstitutionConfig = exports.initializeInstitutionConfig;
  }
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});

  function collectionImportPreviewMarkup(preview, escapeHtml) {
    const summary = preview.summary;
    const errors = preview.statement_errors || [];
    const originalPlatform = row => surveyPlatforms.label(row.platform, row.platform_label);
    return `<p>关键词：${Number(summary.keyword_count)} 条，可导入 ${Number(summary.new_keywords)} 条，重复跳过 ${Number(summary.duplicate_keywords)} 条</p>
      <p>测绘语句：${Number(summary.statement_count)} 条，可导入 ${Number(summary.new_statements)} 条，重复跳过 ${Number(summary.duplicate_statements)} 条，违规跳过 ${errors.length} 条</p>`
      + (errors.length ? `<details class="collection-import-errors" open><summary>查看违规语句和原因</summary><ol>${errors.map(row =>
        `<li><strong>${escapeHtml(originalPlatform(row))}</strong><pre>${escapeHtml(row.query)}</pre>
          <p class="task-row-error">${row.violations.map(violation => escapeHtml(violation.message)).join('。')}</p></li>`).join('')}</ol></details>` : '');
  }

  const pageJump = () => globalThis.UICConfigPagination || (typeof window !== 'undefined' && window.UICConfigPagination) || (typeof require === 'function' ? require('./config_pagination.js') : null);

  const PAGE_SIZE = 5;
  const visibleRefreshListeners = new WeakMap();
  const createIndependentPaginationState = () => ({keywords: 1, queries: 1});

  function paginateConfigRows(rows, page, pageSize = PAGE_SIZE) {
    const items = Array.isArray(rows) ? rows : [];
    const pages = Math.max(1, Math.ceil(items.length / pageSize));
    const current = Math.min(Math.max(1, Number(page) || 1), pages);
    return {
      page: current,
      pages,
      total: items.length,
      items: items.slice((current - 1) * pageSize, current * pageSize),
    };
  }

  function groupStatus(combinationCount, enabledCount) {
    if (!combinationCount || !enabledCount) return {code:'disabled', label:'全部停用'};
    if (enabledCount >= combinationCount) return {code:'enabled', label:'全部启用'};
    return {code:'partial', label:`部分启用（${enabledCount}/${combinationCount}）`};
  }

  function parseTime(text) {
    const withMilliseconds = text.replace(/(\.\d{3})\d+(?=[+-]\d\d:?\d\d|Z$)/, '$1');
    const normalized = /(?:Z|[+-]\d\d:?\d\d)$/.test(withMilliseconds)
      ? withMilliseconds
      : `${withMilliseconds.replace(' ', 'T')}Z`;
    return new Date(normalized);
  }

  function formatTime(value) {
    if (!value) return '—';
    const text = String(value).trim();
    const date = parseTime(text);
    if (Number.isNaN(date.getTime())) return text.replace('T', ' ').slice(0, 19);
    return date.toLocaleString('zh-CN', {timeZone:'Asia/Shanghai', hour12:false});
  }

  const updatedTimeFormatter = new Intl.DateTimeFormat('zh-CN', {
    timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit',
    hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23',
  });
  const sourceHeader = '<th scope="col" class="institution-core-source">来源</th>';
  const updatedTimeHeader = '<th scope="col" class="institution-library-updated-at">更新时间</th>';

  function updatedTimeCell(values) {
    let latest = null;
    for (const value of values) {
      const text = String(value ?? '').trim();
      if (!/^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d/.test(text)) continue;
      const date = parseTime(text);
      if (Number.isFinite(date.getTime()) && (latest === null || date > latest)) latest = date;
    }
    if (latest === null) return '<td class="institution-library-updated-at missing">—</td>';
    return '<td class="institution-library-updated-at"><time datetime="'+latest.toISOString()+'">'
      +updatedTimeFormatter.format(latest)+'</time></td>';
  }

  function normalizeCoreGroups(institution = {}) {
    if (Array.isArray(institution.keyword_groups) && institution.keyword_groups.length) {
      return institution.keyword_groups.map(group => {
        const combinationCount = Number(group.combination_count) || 0;
        const enabledCount = Number(group.enabled_count) || 0;
        return {
          keyword_group_id: group.keyword_group_id,
          core_text: String(group.core_text || '').trim(),
          module_code: group.module_code || '',
          keyword_kind: group.keyword_kind || 'monitor',
          source_code: group.source_code || '',
          source_label: group.source_label || '',
          combination_count: combinationCount,
          enabled_count: enabledCount,
          updated_at: group.updated_at || '',
          status: groupStatus(combinationCount, enabledCount),
        };
      });
    }
    const groups = new Map();
    (institution.keywords || []).forEach(row => {
      const core = String(row.core_text || row.keyword || '').trim();
      const moduleCode = row.module_code || row.keyword_type || '';
      const keywordKind = row.keyword_kind || 'monitor';
      const key = `${moduleCode}\u0000${keywordKind}\u0000${core}`;
      const group = groups.get(key) || {
        keyword_group_id: row.keyword_group_id || key,
        core_text: core,
        module_code: moduleCode,
        keyword_kind: keywordKind,
        source_code: row.source_code || '',
        source_label: row.source_label || '',
        combination_count: 0,
        enabled_count: 0,
        updated_at: '',
      };
      group.combination_count += 1;
      group.enabled_count += row.enabled ? 1 : 0;
      if (String(row.updated_at || '') > String(group.updated_at || '')) group.updated_at = row.updated_at;
      groups.set(key, group);
    });
    return Array.from(groups.values()).map(group => ({
      ...group,
      status: groupStatus(group.combination_count, group.enabled_count),
    }));
  }

  function normalizeSurveyCores(institution = {}) {
    return (institution.survey_core_keywords || []).map(row => {
      const associationCount = Number(row.association_count ?? row.linked_query_count) || 0;
      const enabledCount = Number(row.enabled_count) || 0;
      return {
        survey_keyword_id: row.survey_keyword_id,
        field_type: row.field_type || '',
        field_type_label: row.field_type_label || row.field_type || '',
        custom_type: Boolean(row.custom_type),
        read_only_reason: row.read_only_reason || '',
        keyword: String(row.keyword || '').trim(),
        association_count: associationCount,
        enabled_count: enabledCount,
        source_code: row.source_code || '',
        source_label: row.source_label || '',
        updated_at: row.updated_at || '',
        status: groupStatus(associationCount, enabledCount),
      };
    });
  }

  function filterConfigRows(rows, query='', moduleCode='') {
    const needle=query.trim().toLocaleLowerCase();
    return rows.filter(row=>(!moduleCode||(row.module_code||'phishing_website')===moduleCode)&&(!needle||[row.core_text,row.keyword,row.query,...(row.combinations||[]).map(r=>r.keyword),...(row.queries||[]).map(r=>r.query)].some(value=>String(value||'').toLocaleLowerCase().includes(needle))));
  }
  function keywordRowsByModule(words) {
    return words.flatMap(word=>{
      const groups=new Map();
      for(const role of word.roles){
        if(!groups.has(role.module_code))groups.set(role.module_code,[]);
        groups.get(role.module_code).push(role);
      }
      return [...groups].map(([module_code,roles])=>({...word,module_code,roles,
        module_name:roles[0].module_name,can_write:roles.some(role=>role.can_write)}));
    });
  }

  function keywordDeletionItems(rows) {
    const words=new Map();
    for(const row of rows){
      const {keyword_key,revision}=row;
      if(!words.has(keyword_key))words.set(keyword_key,{keyword_key,revision,role_keys:[]});
      words.get(keyword_key).role_keys.push(...row.roles.filter(role=>role.can_write).map(role=>role.role_key));
    }
    return [...words.values()];
  }

  function initializeInstitutionConfig({api,escapeHtml,institution,user,modules=[],moduleKeywords,toast=()=>{}}) {
    const host=document.querySelector('#orgTabBody');
    if(!host)return;
    const shared=globalThis.UICSharedConfiguration||(typeof require==='function'?require('./shared_configuration_editor.js'):null);
    const pageDocument=host.ownerDocument||document;
    const institutionId=String(institution.institution_id||'');
    const institutionName=institution.name||institution.org_name||'当前机构';
    const endpoint='/api/uic/institutions/'+encodeURIComponent(institutionId);
    const token=globalThis.sessionStorage?.getItem('uic_token'),owner={};
    const route=()=>{const location=pageDocument.defaultView?.location;return location?String(location.pathname||'')+String(location.search||'')+String(location.hash||''):null;};
    const ownerRoute=route();host.sharedConfigurationOwner=owner;
    const live=()=>host.isConnected!==false&&host.sharedConfigurationOwner===owner
      &&token===globalThis.sessionStorage?.getItem('uic_token')&&ownerRoute===route()
      &&institutionId===String(institution.institution_id||'');
    const safe=value=>escapeHtml(String(value??''));
    const keywordPath=moduleKeywords?'/keyword-library':'/core-keywords';
    let moduleFilter='',typeFilter='',writableModules=[],enabledModuleCodes=null,fieldTypes=[];
    const canCreateInModule=code=>writableModules.some(module=>module.module_code===code)
      &&(!Array.isArray(enabledModuleCodes)||enabledModuleCodes.includes(code));
    function creationModuleOptions(selected=''){
      const known=new Map(writableModules.map(module=>[module.module_code,module]));
      (modules||[]).forEach(module=>known.set(module.module_code,module));
      const enabled=new Set(Array.isArray(enabledModuleCodes)?enabledModuleCodes:writableModules.map(module=>module.module_code));
      const active=[],inactive=[];
      known.forEach(module=>{
        const code=module.module_code;
        if(!code)return;
        const opened=enabled.has(code);
        const selectable=opened&&canCreateInModule(code);
        const suffix=!opened?'（未开启）':selectable?'':'（无新增权限）';
        const label=module.display_name||module.module_name||code;
        (opened?active:inactive).push('<option value="'+safe(code)+'"'+(selectable?'':' disabled')+(code===selected?' selected':'')+'>'+safe(label+suffix)+'</option>');
      });
      return active.concat(inactive).join('');
    }
    let rows=[],page=1,query='',canWrite=false,status='loading',error='',generation=0;
    host.innerHTML='<section class="config-section institution-core-section">'
      +'<div class="institution-core-heading"><h3>'+ (moduleKeywords?'机构词库':'核心关键字') +' <small data-core-count></small></h3><div class="button-row">'
      +'<button type="button" class="button secondary" data-core-import disabled>导入</button>'
      +(moduleKeywords?'<button type="button" class="button secondary" data-core-export>导出</button>':'')
      +'<button type="button" class="button" data-core-create disabled>'+(moduleKeywords?'新增普通关键词':'新增关键词')+'</button>'
      +(moduleKeywords?'<button class="button" type="button" data-survey-library-add disabled>新增测绘语句</button>':'')+'</div></div>'
      +(moduleKeywords?'<div class="button-row institution-word-tabs" aria-label="词库内容"><button class="button small" type="button" data-library-tab="words" aria-pressed="true">关键词</button><button class="button secondary small" type="button" data-library-tab="surveys" aria-pressed="false">测绘语句</button></div>':'')
      +'<div data-word-panel><div class="institution-core-search"><input class="input" type="search" data-config-search="keywords" aria-label="搜索核心关键字" placeholder="搜索关键词">'
      +(moduleKeywords?'<select class="select" data-module-filter aria-label="所属模块">'+moduleKeywords.moduleOptions(modules)+'</select><select class="select" data-type-filter aria-label="关键词类型"><option value="">全部类型</option></select>':'')
      +'<button type="button" class="button secondary" data-core-query>查询</button></div>'
      +(moduleKeywords?'<p class="hint" data-module-rights></p>':'')+'<div data-readonly-keywords></div></div></section>'
      +'<section class="config-section institution-core-section" data-survey-library '+(moduleKeywords?'hidden':'')+'><div class="institution-core-heading"><h3>测绘语句 <small data-survey-library-count></small></h3>'+(moduleKeywords?'':'<button class="button" type="button" data-survey-library-add disabled>新增测绘语句</button>')+'</div>'
      +'<div class="institution-core-search institution-survey-search"><select class="select" aria-label="测绘平台" data-survey-library-platform><option value="">全部平台</option></select><input class="input" type="search" aria-label="搜索测绘语句" placeholder="搜索完整语句" data-survey-library-search></div><div data-survey-library-rows></div></section>';
    const target=host.querySelector('[data-readonly-keywords]');
    const selectedKeywords=new Map(),selectedStatements=new Map();
    const coreKey=row=>row.keyword_key||row.core_key,statementKey=row=>row.source+':'+row.id;
    const keywordRowKey=row=>moduleKeywords?JSON.stringify([row.keyword_key,row.module_code]):coreKey(row);
    const retainCurrent=(selection,rows,key)=>{
      const revisions=new Map(rows.map(row=>[key(row),row.revision]));
      for(const [id,row] of selection)if(revisions.get(id)!==row.revision)selection.delete(id);
    };
    const batchToolbar=(rows,selection,selectionLabel='全选筛选结果')=>'<div class="button-row">'
      +'<label class="ops-sync-select-all"><input type="checkbox" data-library-select-all '+(rows.length?'':'disabled')+'> '+selectionLabel+'（'+rows.length+' 条）</label>'
      +'<button type="button" class="button danger small" data-library-batch-delete '+(selection.size?'':'disabled')+'>批量删除（'+selection.size+'）</button></div>';
    const rowCheckbox=(row,index,selection,key,label,allowed=true)=>'<td>'
      +(allowed?'<input type="checkbox" data-library-select-row="'+index+'" aria-label="选择'+safe(label)+'" '+(selection.has(key(row))?'checked':'')+'>':'')+'</td>';
    function bindBatch({container,matched,visible,selection,key,renderRows,label,path,fields,prepareItems,allowed}){
      const selectAll=container.querySelector('[data-library-select-all]');
      if(!selectAll)return;
      const selectedCount=matched.filter(row=>selection.has(key(row))).length;
      selectAll.checked=matched.length>0&&selectedCount===matched.length;
      selectAll.indeterminate=selectedCount>0&&!selectAll.checked;
      selectAll.onchange=()=>{
        selection.clear();
        if(selectAll.checked)matched.forEach(row=>selection.set(key(row),row));
        renderRows();
        container.querySelector('[data-library-select-all]')?.focus();
      };
      container.querySelectorAll('[data-library-select-row]').forEach(box=>box.onchange=()=>{
        const row=visible[Number(box.dataset.librarySelectRow)];
        if(box.checked)selection.set(key(row),row);
        else selection.delete(key(row));
        renderRows();
        container.querySelector('[data-library-select-row="'+box.dataset.librarySelectRow+'"]')?.focus();
      });
      container.querySelector('[data-library-batch-delete]').onclick=()=>{
        const selected=[...selection.values()];
        const items=prepareItems?prepareItems(selected):selected.map(row=>Object.fromEntries(fields.map(field=>[field,row[field]])));
        if(!items.length)return;
        const editor=mount('批量删除'+label,'<p>确认删除已选中的 '+selected.length+' 条'+safe(label)+'？</p>','确认删除',allowed);
        if(!editor)return;
        editor.form.querySelector('[data-core-save]').classList.add('danger');
        editor.form.onsubmit=event=>{
          event.preventDefault();
          return editor.run(()=>api(endpoint+path,{method:'POST',body:{items}}),result=>{
            selection.clear();
            return saved(editor,'已删除 '+(prepareItems?selected.length:Number(result.deleted_count))+' 条'+label);
          });
        };
      };
    }
    function render(){
      if(!live())return;
      const create=host.querySelector('[data-core-create]');
      create.disabled=!canWrite||status!=='ready';
      host.querySelector('[data-core-import]').disabled=!canWrite||status!=='ready'||Boolean(moduleKeywords&&!writableModules.some(m=>m.module_code==='phishing_website'));
      host.querySelector('[data-core-count]').textContent=rows.length+' 条';
      if(moduleKeywords)host.querySelector('[data-module-rights]').textContent=status==='ready'?(user?.is_superadmin?'管理员可维护全部模块及未归属关键词。':writableModules.length?'当前可维护模块 · '+writableModules.map(m=>m.module_name||m.module_code).join('、')+'。其他关键词可查看、引用和导出。':'可查看、引用及导出机构关键词。'):'';
      if(status!=='ready'){
        target.innerHTML=status==='error'?'<div role="alert" class="task-mode-warning">关键字未能刷新：'+safe(error)+' <button type="button" class="button secondary small" data-core-retry>重新读取</button></div>':'<p class="hint">正在读取核心关键字…</p>';
        const retry=target.querySelector('[data-core-retry]');if(retry)retry.onclick=load;
        return;
      }
      const filtered=rows.filter(row=>(!moduleKeywords||row.roles.some(role=>
        (!moduleFilter||(role.module_code||'unassigned')===moduleFilter)&&(!typeFilter||role.field_type===typeFilter)))&&
        String(row.core_text).toLocaleLowerCase().includes(query.toLocaleLowerCase()));
      const writable=row=>canWrite&&(!moduleKeywords||row.can_write===true),eligible=filtered.filter(writable);
      const current=paginateConfigRows(filtered,page);page=current.page;
      const content=current.items.map((row,index)=>'<tr>'
        +(canWrite?rowCheckbox(row,index,selectedKeywords,keywordRowKey,
          moduleKeywords?row.core_text+'（'+row.module_name+'）':row.core_text,writable(row)):'')
        +'<td>'+safe(row.core_text)+'</td>'+(moduleKeywords?'<td><div class="institution-word-roles">'+row.roles.map(roleWithFields).join('')+'</div></td>':'')
        +'<td class="institution-core-source">'+(moduleKeywords?row.roles.map(role=>'<div>'+(row.roles.length>1?'<small>'+safe(roleText(role))+'</small> · ':'')+safe(role.source_labels.join('、'))+'</div>').join(''):safe(row.source_label||'已有配置'))+'</td>'
        +updatedTimeCell(moduleKeywords?row.roles.map(role=>role.updated_at):[row.updated_at||row.created_at])+'<td>'
        +(writable(row)?'<div class="button-row"><button type="button" class="button secondary small" data-core-edit="'+index+'">编辑</button><button type="button" class="button danger small" data-core-delete="'+index+'">删除</button></div>':'<span class="muted">只读</span>')+'</td></tr>').join('');
      target.innerHTML=(canWrite?batchToolbar(eligible,selectedKeywords,moduleKeywords?'全选可维护项':'全选筛选结果'):'')
        +'<div class="table-wrap" tabindex="0" aria-label="关键词列表"><table class="table institution-library-table institution-core-table '+(moduleKeywords?'module-keyword-table':'')+'"><thead><tr>'
        +(canWrite?'<th scope="col" class="institution-core-select">选择</th>':'')+'<th>关键词</th>'+(moduleKeywords?'<th>所属模块与类型</th>':'')+sourceHeader+updatedTimeHeader+'<th>操作</th></tr></thead><tbody>'
        +(content||'<tr><td colspan="'+(4+Number(canWrite)+Number(Boolean(moduleKeywords)))+'" class="empty">暂无匹配的核心关键字</td></tr>')+'</tbody></table></div>'
        +'<div class="config-readonly-pager"><span>共 '+current.total+' 条，第 '+page+' / '+current.pages+' 页</span><div class="button-row">'
        +'<button type="button" class="button secondary small" data-core-page="'+(page-1)+'" '+(page<=1?'disabled':'')+'>上一页</button>'
        +'<button type="button" class="button secondary small" data-core-page="'+(page+1)+'" '+(page>=current.pages?'disabled':'')+'>下一页</button>'+pageJump().renderJump({page,pages:current.pages,label:'核心关键字'})+'</div></div>';
      bindBatch({container:target,matched:eligible,visible:current.items,selection:selectedKeywords,key:keywordRowKey,
        renderRows:render,label:moduleKeywords?'机构关键词':'核心关键字',path:keywordPath+'/batch-delete',
        fields:['core_key','revision'],prepareItems:moduleKeywords?keywordDeletionItems:undefined,
        allowed:()=>canWrite&&status==='ready'});
      target.querySelectorAll('[data-core-page]').forEach(button=>button.onclick=()=>{page=Number(button.dataset.corePage);render();});
      pageJump().bindJump(target,{onJump:value=>{page=value;render();}});
      target.querySelectorAll('[data-core-edit]').forEach(button=>button.onclick=()=>openWord(current.items[Number(button.dataset.coreEdit)],false));
      target.querySelectorAll('[data-core-delete]').forEach(button=>button.onclick=async()=>{
        const row=current.items[Number(button.dataset.coreDelete)];
        if(moduleKeywords)return openIdentityEditor(row,true);
        button.disabled=true;
        try{
          await api(endpoint+keywordPath+'/'+encodeURIComponent(coreKey(row)),{method:'DELETE',body:{revision:row.revision}});
          if(live()){await Promise.all([load(),refreshSurveys()]);if(live())toast('核心关键字已删除');}
        }catch(error){if(live()){button.disabled=false;toast(error.message,true);}}
      });
    }
    async function load(){
      if(!api||!live())return false;
      const mine=++generation;status='loading';render();
      try{
        const response=await api(endpoint+keywordPath+(moduleKeywords?'?page=1&page_size=500':''));
        if(moduleKeywords){
          for(let n=2;n<=response.total_pages;n++){
            if(!live()||mine!==generation)return false;
            const next=await api(endpoint+keywordPath+'?page='+n+'&page_size=500');
            if(next.institution_id!==institutionId)throw Error('机构归属已变化');
            response.items.push(...next.items);
          }
        }
        if(!live()||mine!==generation)return false;
        if(response.institution_id!==institutionId||!Array.isArray(response.items))throw Error('机构归属或关键字响应无效，请重新打开页面');
        rows=moduleKeywords?keywordRowsByModule(response.items):response.items;
        writableModules=response.writable_modules||[];enabledModuleCodes=response.enabled_module_codes;canWrite=moduleKeywords?Boolean(writableModules.length||rows.some(r=>r.can_write)):response.can_write===true;status='ready';error='';
        if(moduleKeywords){
          fieldTypes=response.field_types||[];
          const filter=host.querySelector('[data-type-filter]');
          filter.innerHTML='<option value="">全部类型</option>'+fieldTypes.map(t=>option(t.code,t.label,t.code===typeFilter)).join('');
          filter.value=typeFilter;
        }
        retainCurrent(selectedKeywords,canWrite?rows.filter(r=>!moduleKeywords||r.can_write):[],keywordRowKey);render();
        if(response.storage_ready===false)target.insertAdjacentHTML?.('afterbegin','<p class="hint">关键字维护暂未启用，请联系管理员。</p>');
        return true;
      }catch(caught){if(live()&&mine===generation){status='error';error=caught.message;canWrite=false;render();return {refresh_error:error};}return false;}
    }
    function mount(title,fields,submitLabel,allowed=()=>canWrite&&status==='ready'){
      if(!live()||!allowed())return null;
      const dialog=pageDocument.createElement('dialog');dialog.className='uic-dialog institution-core-dialog';dialog.setAttribute('aria-label',title);
      dialog.innerHTML='<form class="dialog-card" data-core-form><header class="config-title"><h3>'+safe(title)+'</h3><button type="button" class="button secondary uic-layout-dialog__close" data-core-close aria-label="关闭弹窗">×</button></header>'
        +'<p class="hint">所属机构：'+safe(institutionName)+'</p>'+fields+'<p class="task-row-error" role="alert" data-core-error></p>'
        +'<div class="button-row dialog-actions"><button type="button" class="button secondary" data-core-close>取消</button>'
        +(submitLabel?'<button type="submit" class="button" data-core-save>'+safe(submitLabel)+'</button>':'<button type="button" class="button" data-core-confirm-import disabled>确认导入</button>')+'</div></form>';
      pageDocument.body.appendChild(dialog);
      const form=dialog.querySelector('form'),errorBox=dialog.querySelector('[data-core-error]');
      let busy=false,closed=false;
      const active=()=>!closed&&dialog.isConnected!==false&&live();
      const close=()=>{if(busy)return;closed=true;dialog.close();dialog.remove();};
      let disabledBefore=[];
      const disable=value=>{
        busy=value;
        if(value){
          disabledBefore=Array.from(dialog.querySelectorAll('button,input,textarea,select'),node=>[node,node.disabled]);
          disabledBefore.forEach(([node])=>{node.disabled=true;});
        }else disabledBefore.forEach(([node,previous])=>{node.disabled=previous;});
      };
      const showError=caught=>{if(active())errorBox.textContent=caught.message||String(caught);};
      const run=async(operation,after)=>{
        if(busy||!active())return;
        errorBox.textContent='';disable(true);
        try{const result=await operation();if(active())await after(result);}
        catch(caught){showError(caught);}
        finally{disable(false);}
      };
      dialog.querySelectorAll('[data-core-close]').forEach(button=>button.onclick=close);
      dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
      dialog.showModal();
      return {dialog,form,active,run,showError,close:()=>{busy=false;close();}};
    }
    async function saved(editor,message){
      editor.close();
      const [refreshed]=await Promise.all([load(),refreshSurveys()]);
      if(live())toast(refreshed===true?message:message+'；刷新失败，请重新读取。',refreshed!==true);
    }
    function option(code,label,selected=false){
      return '<option value="'+safe(code)+'"'+(selected?' selected':'')+'>'+safe(label)+'</option>';
    }
    function roleText(role){return role.module_name+'（'+role.field_type_label+'）';}
    function roleTag(role){
      const sources=(role.source_labels||[]).join('、');
      return '<span class="tag" title="'+safe([roleText(role),sources].filter(Boolean).join(' · '))+'">'+safe(roleText(role))+'</span>';
    }
    function roleWithFields(role){
      const fields=fieldTypes.find(type=>type.code===role.field_type)?.platform_fields||[];
      const usage=surveyPlatforms.describeKeywordField?.(role.field_type_label,fields);
      if(!usage?.fields.length)return roleTag(role);
      const badge=roleTag({...role,field_type_label:usage.label});
      const list=usage.fields.map(field=>'<li>'+safe(field.platformLabel)+' <code>'+safe(field.field)
        +'</code>'+(field.disabled?'（ReconFlow 已禁用）':'')+'</li>').join('');
      return '<details class="institution-word-fields"><summary>'+badge+'</summary><ul>'+list+'</ul></details>';
    }
    function openIdentityEditor(row,deleting){
      const editable=row.roles.filter(role=>role.can_write);
      if(!editable.length)return;
      const all=editable.length>1&&option('all',editable.length===row.roles.length?'全部类型':'全部可编辑类型',true);
      const controls=(deleting?'<p class="word">'+safe(row.core_text)+'</p>':
        '<label class="field">关键词文字<input class="input" name="keyword" maxlength="480" required value="'+safe(row.core_text)+'"></label>')
        +(editable.length>1?'<label class="field">'+(deleting?'本次删除的类型':'本次编辑的类型')+'<select class="select" data-role-scope>'
          +(all||'')+editable.map(role=>option(role.role_key,roleText(role))).join('')+'</select></label>':
          '<div class="institution-word-roles">'+roleTag(editable[0])+'</div>')
        +(deleting?'<p class="hint">删除选中的类型后，机构已保存的完整测绘语句继续保留。</p>':
          '<div data-identity-settings></div><details class="institution-word-types"><summary>归属到类型</summary><p class="hint">可保留现有类型，同时新增其他类型。测绘类型归属钓鱼网站。</p><div class="institution-word-roles" data-identity-types></div><div data-new-ordinary-module></div></details>')
        +'<div class="institution-word-preview" data-identity-preview aria-live="polite"></div>';
      const editor=mount((deleting?'删除':'编辑')+'机构关键词',controls,deleting?'确认删除':'保存修改');
      if(!editor)return;
      const {form}=editor,scope=form.querySelector('[data-role-scope]'),input=form.querySelector('[name="keyword"]');
      const targets=()=>!scope?editable:scope.value==='all'?editable:editable.filter(role=>role.role_key===scope.value);
      const enabledModules=writableModules.filter(m=>!Array.isArray(enabledModuleCodes)||enabledModuleCodes.includes(m.module_code));
      const phish='phishing_website',ordinary='ordinary',added=new Set();
      let newModule=null,newType=null,extraModule=phish;
      const labelModule=code=>(modules.find(r=>r.module_code===code)?.display_name||writableModules.find(r=>r.module_code===code)?.module_name||code||'未归属模块');
      const labelType=code=>fieldTypes.find(t=>t.code===code)?.label||code;
      const moduleOptions=selected=>[...new Set([selected,...enabledModules.map(m=>m.module_code)])].map(code=>
        option(code||'',labelModule(code),code===selected)).join('');
      function plan(includeAdditions=true){
        const selected=new Set(targets().map(r=>r.role_key)),groups=new Map();
        const value=input?input.value.trim():row.core_text;
        function add(text,module,kind){
          if(!text)return;
          if(!groups.has(text))groups.set(text,new Map());
          groups.get(text).set(JSON.stringify([module,kind]),{module_code:module,module_name:labelModule(module),field_type:kind,field_type_label:labelType(kind)});
        }
        row.roles.forEach(role=>{
          if(!selected.has(role.role_key))return add(row.core_text,role.module_code,role.field_type);
          if(!deleting)add(value,role.field_type===ordinary&&newModule!==null?newModule:role.module_code,newType||role.field_type);
        });
        if(includeAdditions)added.forEach(kind=>add(value,kind===ordinary?extraModule:phish,kind));
        return groups;
      }
      function preview(){
        const groups=plan(),box=form.querySelector('[data-identity-preview]');
        box.innerHTML='<small>保存后</small>'+([...groups].map(([word,roles])=>'<div><strong>'+safe(word)+'</strong><div class="institution-word-roles">'+[...roles.values()].map(roleTag).join('')+'</div></div>').join('')||'<p>此词条的类型将全部移除。</p>');
      }
      function displayTypes(){
        const box=form.querySelector('[data-identity-types]');
        if(!box)return;
        const held=plan(false).get(input.value.trim())||new Map();
        box.innerHTML=fieldTypes.map(type=>{
          const module=type.code===ordinary?extraModule:phish;
          const exists=held.has(JSON.stringify([module,type.code]));
          if(exists)added.delete(type.code);
          const allowed=type.code===ordinary&&user?.is_superadmin?enabledModules.length:canCreateInModule(module);
          return '<label><input type="checkbox" data-add-type="'+safe(type.code)+'" '+(exists||added.has(type.code)?'checked ':'')+
            (exists||!allowed?'disabled':'')+'> '+safe(type.label)+'</label>';
        }).join('');
        box.querySelectorAll('[data-add-type]').forEach(checkbox=>checkbox.onchange=()=>{
          if(checkbox.checked)added.add(checkbox.dataset.addType);else added.delete(checkbox.dataset.addType);
          displayOrdinaryChoice();preview();
        });
        displayOrdinaryChoice();preview();
      }
      function displayOrdinaryChoice(){
        const box=form.querySelector('[data-new-ordinary-module]');
        box.innerHTML=user?.is_superadmin&&added.has(ordinary)?'<label class="field">新增普通关键词的所属模块<select class="select" data-extra-ordinary>'+enabledModules.map(m=>option(m.module_code,labelModule(m.module_code),m.module_code===extraModule)).join('')+'</select></label>':'';
        const field=box.querySelector('[data-extra-ordinary]');
        if(field)field.onchange=()=>{extraModule=field.value;displayTypes();};
      }
      function settings(){
        if(deleting){preview();return;}
        const box=form.querySelector('[data-identity-settings]'),current=targets(),ordinaryRoles=current.filter(r=>r.field_type===ordinary);
        if(user?.is_superadmin&&ordinaryRoles.length===1){
          const module=ordinaryRoles[0].module_code;
          box.innerHTML='<label class="field">普通关键词所属模块<select class="select" data-ordinary-module>'+moduleOptions(module)+'</select><small class="hint">此项只调整普通关键词。</small></label>';
          const select=box.querySelector('[data-ordinary-module]');
          select.onchange=()=>{newModule=select.value===(module||'')?null:select.value;displayTypes();};
        }else if(current.length===1&&!ordinaryRoles.length){
          const role=current[0];
          box.innerHTML='<label class="field">测绘类型<select class="select" data-survey-word-type>'+fieldTypes.filter(t=>t.code!==ordinary).map(t=>option(t.code,t.label,t.code===role.field_type)).join('')+'</select></label>';
          const select=box.querySelector('[data-survey-word-type]');
          select.onchange=()=>{newType=select.value===role.field_type?null:select.value;displayTypes();};
        }else box.innerHTML=ordinaryRoles.length>1&&user?.is_superadmin?'<p class="hint">选择一个模块的普通关键词类型即可调整归属。</p>':'';
        displayTypes();
      }
      if(scope)scope.onchange=()=>{newModule=null;newType=null;settings();};
      if(input)input.oninput=displayTypes;
      if(!canCreateInModule(extraModule)&&enabledModules.length&&user?.is_superadmin)extraModule=enabledModules[0].module_code;
      settings();
      form.onsubmit=event=>{
        event.preventDefault();
        const body={revision:row.revision,role_keys:targets().map(role=>role.role_key)};
        if(!deleting){
          body.keyword=input.value.trim();
          if(!body.keyword){editor.showError(Error('请输入关键词。'));return;}
          if(newModule!==null)body.module_code=newModule;
          if(newType!==null)body.field_type=newType;
          if(added.size)body.additions=[...added].map(kind=>({module_code:kind===ordinary?extraModule:phish,field_type:kind}));
        }
        return editor.run(()=>api(endpoint+keywordPath+'/'+encodeURIComponent(row.keyword_key),{method:deleting?'DELETE':'PATCH',body}),
          ()=>saved(editor,deleting?'选中类型已删除':'机构关键词已保存'));
      };
      return editor;
    }
    function openWord(row){
      if(row&&moduleKeywords)return openIdentityEditor(row,false);
      const creating=!row;
      const label=moduleKeywords?'普通关键词':'核心关键字';
      const fields=(moduleKeywords?'<label class="field">所属模块<select class="select" name="module_code" required><option value="">请选择所属模块</option>'+creationModuleOptions()+'</select><small class="hint">仅可选择该机构已开启且你有新增权限的模块。</small></label>'+moduleKeywords.surveySyncFields():'')
        +'<label class="field"><span>'+label+'</span>'+(creating?'<textarea class="textarea" name="keywords" rows="6" required placeholder="每行一个'+label+'"></textarea>':
        '<input class="input" name="keyword" maxlength="480" required value="'+safe(row.core_text)+'">')+'</label>'
        +(creating?'<p class="hint" data-core-create-hint>每行一个，重复内容自动跳过。</p>':'');
      const editor=mount((creating?'新增':'编辑')+label,fields,moduleKeywords?'保存到机构库':'保存');
      if(!editor)return;
      const moduleSelect=creating&&moduleKeywords?editor.form.elements.namedItem('module_code'):null;
      const sync=moduleSelect?moduleKeywords.bindSurveySync(editor.form):null;
      if(moduleSelect){
        const hint=editor.form.querySelector('[data-core-create-hint]');
        const updateSelection=()=>{
          const code=moduleSelect.value;
          sync.setModule(code);
          editor.form.querySelector('[data-core-save]').disabled=!canCreateInModule(code);
          hint.textContent=code&&moduleKeywords.creationHint?'每行一个。'+moduleKeywords.creationHint(code,enabledModuleCodes):'每行一个，重复内容自动跳过。';
        };
        moduleSelect.addEventListener('change',updateSelection);
        updateSelection();
      }
      editor.form.onsubmit=event=>{
        event.preventDefault();
        if(moduleSelect&&!canCreateInModule(moduleSelect.value)){
          editor.showError(Error('请选择该机构已开启且你有新增权限的服务模块'));
          return;
        }
        return editor.run(async()=>{
          if(creating){
            const values=editor.form.elements.namedItem('keywords').value.split(/\r?\n/).map(value=>value.trim()).filter(Boolean);
            if(!values.length)throw Error('请输入至少一个核心关键字');
            return api(endpoint+keywordPath,{method:'POST',body:{keywords:values,...(moduleKeywords?{module_code:editor.form.elements.namedItem('module_code').value,field_type:'ordinary',...sync.payload()}:{})}});
          }
          const body={revision:row.revision,keyword:editor.form.elements.namedItem('keyword').value.trim()};
          return api(endpoint+keywordPath+'/'+encodeURIComponent(coreKey(row)),{method:'PATCH',body});
        },result=>saved(editor,creating?'已保存 '+Number(result.created_count||0)+' 条核心关键字':'核心关键字已保存'));
      };
      return editor;
    }
    function openImport(){
      const editor=mount('导入采集信息','<label class="field"><span>采集信息 JSON 文件</span><input class="input" type="file" accept=".json,application/json" data-core-file></label>'
        +'<div class="button-row"><button type="button" class="button secondary" data-core-identify disabled>识别文件</button></div>'
        +'<section data-core-preview aria-live="polite"></section>',null);
      if(!editor)return;
      const {dialog}=editor,input=dialog.querySelector('[data-core-file]'),identify=dialog.querySelector('[data-core-identify]'),confirm=dialog.querySelector('[data-core-confirm-import]'),previewBox=dialog.querySelector('[data-core-preview]');
      let documentValue=null,preview=null,fileGeneration=0,requestGeneration=0;
      const sync=()=>{
        identify.disabled=!documentValue;
        confirm.disabled=!preview||Boolean(preview.statement_errors?.length&&!preview.summary.new_keywords&&!preview.summary.new_statements);
      };
      input.onchange=async event=>{
        const file=(event.currentTarget||event.target).files?.[0],mine=++fileGeneration;++requestGeneration;
        documentValue=null;preview=null;previewBox.innerHTML='';dialog.querySelector('[data-core-error]').textContent='';sync();
        if(!file||!editor.active())return;
        try{
          if(file.size>2*1024*1024)throw Error('文件不能超过 2 MiB');
          const text=await file.text();
          if(!editor.active()||mine!==fileGeneration)return;
          const parsed=JSON.parse(text.replace(/^\uFEFF/,''));
          if(!parsed||Array.isArray(parsed)||typeof parsed!=='object')throw Error('请选择有效的采集信息 JSON 对象');
          documentValue=parsed;
        }catch(caught){if(editor.active()&&mine===fileGeneration)editor.showError(caught instanceof SyntaxError?Error('JSON 文件格式无效，请检查后重新选择'):caught);}
        finally{if(editor.active()&&mine===fileGeneration)sync();}
      };
      identify.onclick=async()=>{
        if(!documentValue||!editor.active())return;
        const body=documentValue,mine=++requestGeneration,fileVersion=fileGeneration;
        preview=null;sync();
        await editor.run(()=>api(endpoint+'/collection-info/preview',{method:'POST',body:{document:body}}),result=>{
          if(mine!==requestGeneration||fileVersion!==fileGeneration)return;
          if(result.institution_id!==institutionId)throw Error('导入预览归属无效，请重新打开');
          preview=result;
          previewBox.innerHTML=collectionImportPreviewMarkup(result,escapeHtml)
            +'<ul class="institution-core-import-words">'+(result.keywords||[]).slice(0,10).map(word=>'<li>'+safe(word.core_text)+'</li>').join('')+'</ul>'
            +((result.keywords||[]).length>10?'<p class="hint">其余 '+(result.keywords.length-10)+' 条核心关键字将一并导入。</p>':'')
            +'<p class="hint">关键词和测绘语句均归属当前机构。</p>'
            +(result.warnings||[]).map(warning=>'<p class="hint">'+safe(warning)+'</p>').join('');
        });
        if(editor.active())sync();
      };
      confirm.onclick=async()=>{
        if(confirm.disabled||!preview||!documentValue||!editor.active())return;
        const body={document:documentValue,fingerprint:preview.fingerprint};
        await editor.run(()=>api(endpoint+'/collection-info/commit',{method:'POST',body}),result=>saved(editor,
          '已保存 '+Number(result.created_keywords)+' 条核心关键字和 '+Number(result.created_statements)+' 条测绘语句'
          +(result.invalid_statements?'，跳过违规语句 '+Number(result.invalid_statements)+' 条':'')));
        if(editor.active()){preview=null;sync();}
      };
      editor.form.onsubmit=event=>{event.preventDefault();};
      return editor;
    }
    const surveyEndpoint=endpoint+'/survey-statements';
    const surveyHost=host.querySelector('[data-survey-library]');
    const surveyRows=surveyHost.querySelector('[data-survey-library-rows]');
    const surveyPlatform=surveyHost.querySelector('[data-survey-library-platform]');
    const surveySearch=surveyHost.querySelector('[data-survey-library-search]');
    const surveyAdd=(moduleKeywords?host:surveyHost).querySelector('[data-survey-library-add]');
    let statements=[],surveyPage=1,surveyGeneration=0,surveyReady=false,surveyWritable=false;
    const platformLabel=row=>surveyPlatforms.label(row.platform || row.platform_label,row.platform_label);
    const statementUrl=row=>endpoint+'/library-items/'+encodeURIComponent(row.source)+'/'+encodeURIComponent(row.id);
    const refreshSurveys=async()=>{
      const mine=++surveyGeneration;
      surveyReady=false;surveyAdd.disabled=true;
      surveyRows.innerHTML='<p class="hint">正在读取测绘语句…</p>';
      try{
        const result=await api(surveyEndpoint,{cache:'no-store'});
        if(!live()||mine!==surveyGeneration)return;
        if(result.institution_id!==institutionId||!Array.isArray(result.items))throw Error('机构归属或测绘语句响应无效，请重新打开页面');
        statements=result.items;surveyWritable=result.can_write===true;surveyReady=true;
        retainCurrent(selectedStatements,statements.filter(row=>row.can_write),statementKey);
        const selected=surveyPlatform.value;
        const platforms=new Map(statements.map(row=>[row.platform,platformLabel(row)]));
        surveyPlatform.innerHTML='<option value="">全部平台</option>'+[...platforms].map(([code,label])=>'<option value="'+safe(code)+'">'+safe(label)+'</option>').join('');
        if(platforms.has(selected))surveyPlatform.value=selected;
        drawSurveys();
      }catch(error){
        if(!live()||mine!==surveyGeneration)return;
        surveyRows.innerHTML='<p class="task-row-error" role="alert">'+safe(error.message)+' <button class="text-btn" type="button" data-survey-retry>重新读取</button></p>';
        surveyRows.querySelector('[data-survey-retry]').onclick=refreshSurveys;
        return {refresh_error:error.message};
      }
    };
    const changeStatement=async(row,method,query)=>{
      await api(statementUrl(row),{method,body:{revision:row.revision,...(method==='PATCH'?{query}:{})}});
      if(live())await Promise.all([refreshSurveys(),load()]);
    };
    function drawSurveys(){
      if(!live()||!surveyReady)return;
      const selected=surveyPlatform.value,needle=surveySearch.value.trim().toLocaleLowerCase();
      const filtered=statements.filter(row=>(!selected||row.platform===selected)&&
        (!needle||[row.query,row.description].some(value=>String(value||'').toLocaleLowerCase().includes(needle))));
      const current=paginateConfigRows(filtered,surveyPage);surveyPage=current.page;
      surveyAdd.disabled=!surveyWritable||!globalThis.UICTaskConfigurationAuthoring;
      surveyHost.querySelector('[data-survey-library-count]').textContent=statements.length+' 条';
      surveyRows.innerHTML=filtered.length?
        (surveyWritable?batchToolbar(filtered.filter(row=>row.can_write),selectedStatements):'')
        +'<div class="table-wrap" tabindex="0" aria-label="测绘语句列表"><table class="table institution-library-table"><thead><tr>'
        +(surveyWritable?'<th scope="col">选择</th>':'')+'<th>平台</th><th>完整测绘语句</th>'+sourceHeader+updatedTimeHeader+'<th>操作</th></tr></thead><tbody>'
        +current.items.map((row,i)=>'<tr>'
          +(surveyWritable?rowCheckbox(row,i,selectedStatements,statementKey,platformLabel(row)+'测绘语句 '+(i+1),row.can_write):'')+'<td>'+safe(platformLabel(row))+'</td><td><code class="institution-survey-query">'+safe(row.query)+'</code>'+
          (row.description?'<small class="cell-subtitle">'+safe(row.description)+'</small>':'')+'</td><td class="institution-core-source">'+safe(row.source_label||'历史配置（来源未记录）')+'</td>'+updatedTimeCell([row.updated_at])+'<td>'+
          (row.can_write?'<div class="button-row"><button class="button secondary small" type="button" data-survey-edit="'+i+'">编辑</button><button class="button danger small" type="button" data-survey-delete="'+i+'">删除</button></div>':'<span class="muted">只读</span>')+'</td></tr>').join('')+
        '</tbody></table></div><div class="config-readonly-pager"><span>共 '+current.total+' 条，第 '+current.page+' / '+current.pages+' 页</span><div class="button-row">'
        +'<button class="button secondary small" type="button" data-survey-prev '+(current.page<=1?'disabled':'')+'>上一页</button>'
        +'<button class="button secondary small" type="button" data-survey-next '+(current.page>=current.pages?'disabled':'')+'>下一页</button>'
        +pageJump().renderJump({page:current.page,pages:current.pages,label:'测绘语句'})+'</div></div>':
        '<p class="hint">没有匹配的测绘语句。</p>';
      bindBatch({container:surveyRows,matched:filtered.filter(row=>row.can_write),visible:current.items,
        selection:selectedStatements,key:statementKey,renderRows:drawSurveys,label:'测绘语句',path:'/survey-statements/batch-delete',
        fields:['source','id','revision'],allowed:()=>surveyWritable&&surveyReady});
      surveyRows.querySelectorAll('[data-survey-edit]').forEach(button=>button.onclick=()=>{
        const row=current.items[Number(button.dataset.surveyEdit)];
        const editor=mount('编辑测绘语句','<label class="field"><span>'+safe(platformLabel(row))+' · 完整测绘语句</span><textarea class="textarea institution-survey-query" name="query" rows="6" required>'+safe(row.query)+'</textarea></label>','保存',()=>surveyWritable&&surveyReady);
        if(!editor)return;
        editor.form.onsubmit=event=>{
          event.preventDefault();
          return editor.run(()=>changeStatement(row,'PATCH',editor.form.elements.namedItem('query').value),()=>{
            editor.close();toast('测绘语句已保存');
          });
        };
      });
      surveyRows.querySelectorAll('[data-survey-delete]').forEach(button=>button.onclick=async()=>{
        const row=current.items[Number(button.dataset.surveyDelete)];
        button.disabled=true;
        try{await changeStatement(row,'DELETE');if(live())toast('测绘语句已删除');}
        catch(error){if(live()){button.disabled=false;toast(error.message,true);}}
      });
      const prev=surveyRows.querySelector('[data-survey-prev]'),next=surveyRows.querySelector('[data-survey-next]');
      if(prev)prev.onclick=()=>{surveyPage--;drawSurveys();};
      if(next)next.onclick=()=>{surveyPage++;drawSurveys();};
      pageJump().bindJump(surveyRows,{onJump:value=>{surveyPage=value;drawSurveys();}});
    }
    surveyPlatform.onchange=surveySearch.oninput=()=>{selectedStatements.clear();surveyPage=1;drawSurveys();};
    surveyAdd.onclick=()=>{
      if(!live()||!surveyWritable)return;
      globalThis.UICTaskConfigurationAuthoring.createController({
        api,pageDocument,entryHost:null,standalone:true,toast,activeModuleCode:'phishing_website',
        getInstitutions:()=>[institution],getSelectedInstitutionIds:()=>[institutionId],
        isCurrent:live,
      }).openSurveyAuthoring();
    };
    if(moduleKeywords){
      const wordsPanel=host.querySelector('[data-word-panel]');
      host.querySelectorAll('[data-library-tab]').forEach(button=>button.onclick=()=>{
        const words=button.dataset.libraryTab==='words';
        wordsPanel.hidden=!words;surveyHost.hidden=words;
        host.querySelectorAll('[data-library-tab]').forEach(tab=>{
          tab.setAttribute('aria-pressed',String(tab===button));
          tab.className='button small'+(tab===button?'':' secondary');
        });
      });
      host.querySelector('[data-module-filter]').onchange=e=>{moduleFilter=e.target.value;page=1;selectedKeywords.clear();render();};
      host.querySelector('[data-type-filter]').onchange=e=>{typeFilter=e.target.value;page=1;selectedKeywords.clear();render();};
      host.querySelector('[data-core-export]').onclick=()=>moduleKeywords.openExport({doc:pageDocument,live,api,base:endpoint,institution,modules,moduleCode:moduleFilter,query});
    }
    host.querySelector('[data-core-create]').onclick=()=>openWord();
    host.querySelector('[data-core-import]').onclick=openImport;
    const search=host.querySelector('[data-config-search]');
    const applySearch=()=>{
      const next=search.value.trim();
      if(query!==next)selectedKeywords.clear();
      query=next;page=1;render();
    };
    host.querySelector('[data-core-query]').onclick=applySearch;
    search.oninput=applySearch;search.onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();applySearch();}};
    const refreshConfiguration=async()=>{
      if(!live())return;
      const results=await Promise.all([load(),refreshSurveys()]);
      const errors=results.map(result=>result?.refresh_error).filter(Boolean);
      if(errors.length)return {refresh_error:errors.join('；')};
    };
    shared?.subscribe('institution-config',refreshConfiguration);
    const previousVisibleRefresh=visibleRefreshListeners.get(pageDocument);
    if(previousVisibleRefresh)pageDocument.removeEventListener('visibilitychange',previousVisibleRefresh);
    const refreshOnVisible=()=>{
      if(!live()){
        pageDocument.removeEventListener('visibilitychange',refreshOnVisible);
        visibleRefreshListeners.delete(pageDocument);
        return;
      }
      if(pageDocument.visibilityState==='visible')void refreshConfiguration();
    };
    if(pageDocument.addEventListener){
      visibleRefreshListeners.set(pageDocument,refreshOnVisible);
      pageDocument.addEventListener('visibilitychange',refreshOnVisible);
    }
    render();void load();void refreshSurveys();
    return {load,openImport,openWord};
  }

  return {
    collectionImportPreviewMarkup,
    filterConfigRows,
    PAGE_SIZE,
    createIndependentPaginationState,
    paginateConfigRows,
    groupStatus,
    formatTime,
    normalizeCoreGroups,
    normalizeSurveyCores,
    initializeInstitutionConfig,
  };
});
