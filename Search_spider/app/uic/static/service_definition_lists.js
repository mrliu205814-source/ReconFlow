(function(root,factory){'use strict';const api=factory();if(typeof module!=='undefined'&&module.exports)module.exports=api;if(root)root.UICServiceDefinitionLists=api;})(typeof window!=='undefined'?window:globalThis,function(){
  'use strict';
  const pageJump = () => globalThis.UICConfigPagination || (typeof window !== 'undefined' && window.UICConfigPagination) || (typeof require === 'function' ? require('./config_pagination.js') : null);
  let deps={};
  const filterField=(label,control)=>`<label class="service-list-field"><span>${label}</span>${control}</label>`;
  const keywordFilters=()=>filterField('状态','<select class="select" data-list-enabled><option value="">全部状态</option><option value="true">已启用</option><option value="false">已停用</option></select>')+
    filterField('类型','<select class="select" data-list-keyword-type><option value="">全部类型</option></select>');
  const listLabel=kind=>({keywords:'关键字',assets:'自有资产',white:'白名单',gray:'灰名单'}[kind]);
  const dialogShell=(title,body,kind)=>`
    <form method="dialog" class="dialog-card service-list-dialog-card">
      <div class="dialog-head">
        <div><h2 id="serviceListTitle">${title}</h2><p>所有登录用户均可查看、搜索和导出。</p></div>
        <button type="button" class="icon-button" aria-label="关闭弹窗" data-close-list>×</button>
      </div>
      <div class="service-list-filters">
        <div class="service-list-search-row ${kind==='keywords'?'':'service-list-summary-search'}">
          ${filterField('搜索','<input type="search" class="input" data-list-query placeholder="机构名或内容">')}
          <div class="service-list-actions">
            <button class="button" type="submit" data-list-search>查询</button>
            <button class="button secondary" type="button" data-list-reset>重置</button>
          </div>
          ${kind==='keywords'?'':'<p class="service-list-edit-note">此处仅汇总展示和导出。如需编辑，请前往机构中心。</p>'}
          <button class="button secondary service-list-export" type="button" data-list-export>导出筛选结果</button>
        </div>
        <div class="service-list-field-grid" data-list-dynamic>${kind==='keywords'?keywordFilters():''}</div>
      </div>
      <div class="service-list-results" data-list-body aria-live="polite">${body}</div>
      <div class="dialog-actions"><button class="button secondary" type="button" data-close-list>关闭</button></div>
    </form>`;
  const renderPager=p=>`<div class="record-pager"><span>共 ${Number(p?.total||0)} 条</span><span>第 ${Number(p?.page||1)} / ${Number(p?.pages||1)} 页</span><button class="button secondary small" type="button" data-service-list-prev ${Number(p?.page||1)<=1?'disabled':''}>上一页</button><button class="button secondary small" type="button" data-service-list-next ${Number(p?.page||1)>=Number(p?.pages||1)?'disabled':''}>下一页</button>${pageJump().renderJump({page:p?.page||1,pages:p?.pages||1,label:'服务模块清单'})}</div>`;
  const renderKeywordTypeOptions=(types=[],selected='',esc=value=>String(value))=>`<option value="">全部类型</option>${types.map(value=>`<option value="${esc(value)}" ${value===selected?'selected':''}>${esc(value)}</option>`).join('')}`;
  function renderTable(labels, rows, empty, esc, assets=false) {
    const headings=labels.map(label=>`<th scope="col">${esc(label)}</th>`).join('');
    const contents=rows.length?rows.map(row=>`<tr>${row.map((value,index)=>
      `<td data-label="${esc(labels[index])}"><span>${esc(value==null||value===''?'—':value)}</span></td>`).join('')}</tr>`).join(''):
      `<tr><td colspan="${labels.length}" class="empty">${empty}</td></tr>`;
    return `<div class="table-wrap service-list-table-wrap${assets?' service-asset-table-wrap':''}"${assets?' tabindex="0" role="region" aria-label="自有资产记录"':''}><table class="table service-list-table"${assets?` style="--service-asset-columns:${labels.length}"`:''}>
      <thead><tr>${headings}</tr></thead><tbody>${contents}</tbody></table></div>`;
  }
  const renderKeywordResults=(data={},esc=String)=>renderTable(['机构','关键字','类型','状态'],
    (data.entries||[]).map(item=>[item.institution_name,item.keyword,item.keyword_type,item.enabled?'启用':'停用']),
    '暂无匹配关键字',esc)+renderPager(data.pagination);
  const updatedAtFormat=new Intl.DateTimeFormat('sv-SE',{
    timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23',
  });
  const updatedAt=value=>{
    const date=new Date(value);
    return value&&!Number.isNaN(date.getTime())?updatedAtFormat.format(date):value;
  };
  function renderWhitelistResults(data={},esc=String,kind='white') {
    const label=listLabel(kind);
    if(kind!=='assets'&&!data.configured)return `<div class="empty">当前模块未配置${label}</div>`;
    const fields=(data.fields||[]).filter(field=>!(field.read_only&&field.field_code==='updated_at'));
    const assetValue=globalThis.UICInstitutionServiceRecords?.displayValue;
    const value=(item,field)=>kind==='assets'&&assetValue
      ? assetValue(item.values?.[field.field_code])
      : (globalThis.UICInstitutionLists?.fieldValue?.(item,field) ?? item.values?.[field.field_code]);
    return renderTable(['机构',...fields.map(field=>field.field_name),'更新时间'],
      (data.entries||[]).map(item=>[item.institution_name,...fields.map(field=>value(item,field)),updatedAt(item.updated_at)]),
      `暂无匹配${label}`,esc,kind==='assets')+renderPager(data.pagination);
  }
  const open=async(module,kind)=>{
    document.querySelector('#serviceListDialog')?.remove();
    const dialog=document.createElement('dialog');
    dialog.id='serviceListDialog';
    dialog.className='uic-dialog wide';
    dialog.setAttribute('aria-labelledby','serviceListTitle');
    const title=`${deps.escapeHtml(module.display_name)} · 查看${listLabel(kind)}`;
    dialog.innerHTML=dialogShell(title,'<div class="picker-message">正在加载…</div>',kind);
    document.body.appendChild(dialog);
    const body=dialog.querySelector('[data-list-body]');
    const enabled=dialog.querySelector('[data-list-enabled]'),keywordType=dialog.querySelector('[data-list-keyword-type]');
    let state={q:'',enabled:'',keyword_type:'',page:1},fieldsMounted=false;
    let loadVersion=0,lastPage=1;
    const load=async(requestedPage=state.page)=>{
      const version=++loadVersion;
      try{
        const query=new URLSearchParams({...state,page:String(requestedPage),page_size:'20'});
        const collection={keywords:'keywords',assets:'owned-assets',white:'lists/white',gray:'lists/gray'}[kind];
        const path=`/api/uic/service-definitions/${encodeURIComponent(module.module_code)}/${collection}?${query}`;
        const data=await deps.api(path);
        if(version!==loadVersion)return;
        if(keywordType)keywordType.innerHTML=renderKeywordTypeOptions(data.keyword_types,state.keyword_type,deps.escapeHtml);
        if((kind==='white'||kind==='gray')&&!fieldsMounted){
          dialog.querySelector('[data-list-dynamic]').innerHTML=(data.fields||[]).filter(field=>!field.read_only).map(field=>
            filterField(deps.escapeHtml(field.field_name),`<input class="input" data-list-field="${deps.escapeHtml(field.field_code)}">`)).join('');
          fieldsMounted=true;
        }
        state.page=Number(data.pagination?.page)||requestedPage;lastPage=state.page;
        body.innerHTML=kind==='keywords'?renderKeywordResults(data,deps.escapeHtml):renderWhitelistResults(data,deps.escapeHtml,kind);
        bindPager();
      }catch(error){if(version!==loadVersion)return;state.page=lastPage;if(body.querySelector('[data-page-jump]')){deps.toast?.(`加载失败：${error.message}`,true);}else body.innerHTML=`<div class="task-mode-warning">加载失败：${deps.escapeHtml(error.message)}</div>`;}
    };
    const bindPager=()=>{
      pageJump().bindJump(body,{onJump:load,onError:error=>deps.toast?.(error.message,true)});
      const previous=body.querySelector('[data-service-list-prev]'),next=body.querySelector('[data-service-list-next]');
      if(previous)previous.onclick=()=>load(Math.max(1,state.page-1));
      if(next)next.onclick=()=>load(state.page+1);
    };
    dialog.querySelectorAll('[data-close-list]').forEach(button=>button.onclick=()=>dialog.close());
    dialog.addEventListener('close',()=>dialog.remove());
    const search=event=>{
      event?.preventDefault();
      state.q=dialog.querySelector('[data-list-query]').value.trim();
      state.enabled=enabled?.value||'';
      state.keyword_type=keywordType?.value||'';
      dialog.querySelectorAll('[data-list-field]').forEach(input=>{state[`field_${input.dataset.listField}`]=input.value.trim();});
      return load(1);
    };
    dialog.querySelector('form').onsubmit=search;
    dialog.querySelector('[data-list-search]').onclick=search;
    dialog.querySelector('[data-list-reset]').onclick=()=>{
      state={q:'',enabled:'',keyword_type:'',page:1};
      dialog.querySelectorAll('[data-list-query],[data-list-field]').forEach(input=>input.value='');
      if(enabled)enabled.value='';
      if(keywordType)keywordType.value='';
      return load();
    };
    const exportButton=dialog.querySelector('[data-list-export]');
    if(exportButton)exportButton.onclick=()=>deps.download?.({kind,module,state})||deps.toast?.('统一数据包导出将在导入导出组件中打开');
    dialog.showModal();
    await load();
  };
  const initialize=options=>{deps=options||{};};
  return {initialize,openKeywords:module=>open(module,'keywords'),openOwnedAssets:module=>open(module,'assets'),openWhitelist:module=>open(module,'white'),openGraylist:module=>open(module,'gray'),dialogShell,renderKeywordResults,renderKeywordTypeOptions,renderWhitelistResults};
});
