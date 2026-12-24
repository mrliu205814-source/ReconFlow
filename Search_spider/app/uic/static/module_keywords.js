(function(root,factory){
  const ui=factory();
  if(typeof module!=='undefined'&&module.exports)module.exports=ui;
  root.UICModuleKeywords=ui;
})(typeof window!=='undefined'?window:globalThis,function(){
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});

  const clone=value=>JSON.parse(JSON.stringify(value));
  const unknown='历史配置（来源未记录）';
  const esc=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[char]);
  function selection(initial=false){
    let all=initial;
    const exceptions=new Set();
    return {
      has:key=>all!==exceptions.has(key),
      toggle(key,checked){if(checked===all)exceptions.delete(key);else exceptions.add(key);},
      reset(checked){all=checked;exceptions.clear();},
      count:total=>all?Math.max(0,total-exceptions.size):exceptions.size,
      payload:()=>all?{all,excluded:[...exceptions]}:{all,included:[...exceptions]},
    };
  }
  // Python str.strip includes NEL and the four information separators, and preserves BOM.
  const trimAffix=value=>String(value).replace(/^[\p{White_Space}\u001c-\u001f]+|[\p{White_Space}\u001c-\u001f]+$/gu,'');
  function affixExample(prefix,suffix,core='app'){
    const left=trimAffix(prefix),right=trimAffix(suffix);
    const quoted=['"',"'"].some(quote=>left.endsWith(quote)&&right.startsWith(quote));
    return quoted?left+core+right:(left?left+' ':'')+core+(right?' '+right:'');
  }
  function keywordDraft(initial,binding){
    let catalog=initial;
    const id=catalog.institution_id, edits=new Map();
    const refs=new Map((binding.references||[]).filter(r=>r.institution_id===id).map(r=>['ref:'+r.reference_id,clone(r)]));
    const excluded=new Set((binding.excluded_keywords||[]).filter(r=>r.institution_id===id).map(r=>r.keyword_key));
    const ownSearch=row=>row.institution_id===id&&row.source_kind==='search';
    const statementIds=new Set((binding.excluded_entries||[]).filter(ownSearch).map(row=>row.entry_id));
    const indexEntries=data=>new Map([...(data.editor_search_entries||data.search_entries||[]),...(data.removed_entries||[])].map(entry=>[entry.entry_id,entry]));
    let entries=indexEntries(initial);
    const find=key=>(catalog.cores||[]).find(row=>row.keyword_key===key);
    function record(key){
      const ref=refs.get(key),core=find(key);
      if(ref)return {...core,keyword_key:key,reference:true,module_code:ref.origin_module_code,module_name:ref.origin_module_name,
        core_text:ref.core_text,origin_text:ref.origin_text,source_label:ref.source_label,can_write:true};
      const removed=(catalog.removed_entries||[]).find(row=>row.keyword_key===key);
      return {...removed,...core,keyword_key:key,origin_text:core?.origin_text??core?.core_text??removed?.core_text,core_text:edits.get(key)?.core_text??core?.core_text??removed?.core_text??removed?.parts?.find(part=>part.core)?.value??removed?.value??'原关键词已删除或当前不可用'};
    }
    function statement(entry,core){
      const parts=entry.parts?.length?entry.parts:[{core:entry.keyword_key}];
      return {parts,value:parts.map(part=>part.core?core.core_text:part.text||'').join('')};
    }
    return {
      record,
      edit(key,text){
        const ref=refs.get(key);
        if(ref){ref.core_text=text;return;}
        const core=find(key);
        if(!core?.can_write||!core.module_code)throw Error('当前关键词只读');
        if(text===core.core_text)edits.delete(key);
        else edits.set(key,{core_key:core.core_key,binding_key:core.binding_key,core_text:text,revision:core.revision});
      },
      reference(ref){
        if(ref.institution_id!==id)throw Error('引用关键词机构不匹配');
        if(![...refs.values()].some(r=>r.origin_keyword_key===ref.origin_keyword_key))refs.set('ref:'+ref.reference_id,clone(ref));
      },
      exclude:key=>excluded.add(key), restore:key=>excluded.delete(key),
      excludeEntry:entryId=>statementIds.add(entryId),
      restoreEntry:entryId=>statementIds.delete(entryId),
      removed:()=>[
        ...Array.from(excluded,key=>({...record(key),scope:'keyword'})),
        ...Array.from(statementIds,entryId=>{
          const entry=entries.get(entryId);
          const value=entry?statement(entry,record(entry.keyword_key)).value:'原语句的关键词或拼接规则已删除或当前不可用';
          return {scope:'statement',entry_id:entryId,value,module_name:entry?.module_name};
        }),
      ],
      includesOrigin:key=>[...refs.values()].some(r=>r.origin_keyword_key===key),
      updates:()=>[...edits.values()].map(clone),
      binding:(excludedEntries=binding.excluded_entries||[])=>({...clone(binding),
        references:[...(binding.references||[]).filter(r=>r.institution_id!==id),...Array.from(refs.values(),clone)],
        excluded_entries:[...excludedEntries.filter(row=>!ownSearch(row)),...Array.from(statementIds,entry_id=>({institution_id:id,source_kind:'search',entry_id}))],
        excluded_keywords:[...(binding.excluded_keywords||[]).filter(r=>r.institution_id!==id),...Array.from(excluded,keyword_key=>({institution_id:id,keyword_key}))]}),
      refresh(next){
        for(const [key,update] of edits)if(!(next.cores||[]).some(row=>row.keyword_key===key&&row.revision===update.revision&&row.can_write))throw Error('机构内容已变化，当前草稿已保留，请重新打开后检查。');
        catalog=next;
        entries=indexEntries(next);
      },
      forget:key=>edits.delete(key),
      page(query,source,pageNumber){
        const items=[],fallbackKeys=new Set();
        const needle=query.trim().normalize('NFKC').toLocaleLowerCase();
        for(const entry of entries.values()){
          const key=entry.keyword_key;
          if(!key||entry.inactive||excluded.has(key)||statementIds.has(entry.entry_id))continue;
          const core=record(key),kind=core.reference?'reference':core.module_code?'own':'fallback';
          if(kind==='fallback')fallbackKeys.add(key);
          if(source&&kind!==source)continue;
          const {parts,value}=statement(entry,core);
          if(![value,core.core_text].some(v=>String(v).normalize('NFKC').toLocaleLowerCase().includes(needle)))continue;
          items.push({...entry,parts,core,value,kind});
        }
        const pages=Math.max(1,Math.ceil(items.length/8)),page=Math.min(pages,Math.max(1,pageNumber));
        return {items:items.slice((page-1)*8,page*8),total:items.length,page,pages,fallbackCount:fallbackKeys.size};
      },
    };
  }
  const fallbackNotice=(catalog,institutionId='')=>catalog?.keyword_fallback?'<p class="task-mode-warning module-fallback" role="status">当前模块暂无可用关键词，正在使用 '+Number(catalog.keyword_fallback_count||0)+' 条未归属模块的旧词。本模块添加关键词后将自动切换。'+(institutionId?'<button class="text-btn" type="button" data-edit-core="'+esc(institutionId)+'">查看使用的关键词</button>':'')+'</p>':'';
  const moduleOptions=(modules,{all=true,unassigned=true,except=''}={})=>(all?'<option value="">全部模块</option>':'')+
    modules.filter(m=>m.module_code&&m.module_code!==except).map(m=>'<option value="'+esc(m.module_code)+'">'+esc(m.module_name||m.display_name||m.module_code)+'</option>').join('')+
    (unassigned?'<option value="unassigned">未归属模块</option>':'');
  function modal(doc,title,content,live){
    const box=doc.createElement('dialog');
    box.className='uic-dialog task-core-dialog module-keyword-dialog';
    box.setAttribute('aria-label',title);
    box.innerHTML='<section class="dialog-card"><header class="config-title"><h3>'+esc(title)+'</h3><button type="button" class="icon-button" data-close aria-label="关闭">×</button></header>'+content+
      '<p class="task-row-error" role="alert" data-message></p></section>';
    const q=selector=>box.querySelector(selector);
    let busy=false;
    const active=()=>box.open&&live();
    const close=()=>{if(!busy)box.close();};
    box.querySelectorAll('[data-close]').forEach(b=>b.onclick=close);
    box.addEventListener('cancel',e=>{if(busy)e.preventDefault();});
    box.addEventListener('close',()=>box.remove());
    doc.body.appendChild(box);box.showModal();
    const run=async(action,finish)=>{
      if(!active()||busy)return;
      busy=true;const controls=[...box.querySelectorAll('button,input,select,textarea')].filter(x=>!x.disabled);
      controls.forEach(x=>x.disabled=true);q('[data-message]').textContent='';
      try{const result=await action();if(active())await finish(result);}
      catch(error){if(active())q('[data-message]').textContent=error.message;}
      finally{busy=false;controls.forEach(x=>{if(x.isConnected)x.disabled=false;});}
    };
    return {box,q,active,run};
  }
  function pager(page,totalPages){
    return '<div class="config-readonly-pager"><button type="button" class="text-btn" data-prev '+(page<=1?'disabled':'')+'>上一页</button><span>第 '+page+' / '+Math.max(totalPages,1)+' 页</span><button type="button" class="text-btn" data-next '+(page>=totalPages?'disabled':'')+'>下一页</button></div>';
  }
  function bindPager(container,page,load){
    container.querySelector('[data-prev]').onclick=()=>load(page-1);
    container.querySelector('[data-next]').onclick=()=>load(page+1);
  }
  const syncModuleLabels = {
    fraud_official_account:'欺诈公众号', fraud_social_media:'欺诈社交媒体',
    asset_leak_source_code:'源代码', asset_leak_cloud_drive:'网盘',
    asset_leak_document_library:'文库', dark_web_threat:'暗网威胁'
  };
  function creationHint(moduleCode,enabledModuleCodes){
    const group=globalThis.UICTaskConfigurationAuthoring?.resolveMirroredModuleCodes(moduleCode) || [moduleCode];
    if(group.length<2)return '同模块内重复词自动跳过。';
    const targets=Array.isArray(enabledModuleCodes)?group.filter(code=>enabledModuleCodes.includes(code)):group;
    if(!targets.length)return '该机构尚未开启此服务模块。';
    const targetNames=targets.map(code=>syncModuleLabels[code] || code).join('、');
    const note=targets.length>1?'同时保存到'+targetNames:'仅保存到'+targetNames;
    return note+'。'+(targets.length<group.length?'同组未开启的模块不会写入。':'')+'同模块内重复词自动跳过。';
  }
  function surveySyncFields(){
    return `<section class="keyword-sync" aria-label="测绘同步设置" hidden>
      <div class="keyword-sync-bar">
        <button type="button" role="switch" aria-checked="true"><span aria-hidden="true"></span>自动同步测绘类型并生成语句</button>
        <button type="button" aria-expanded="true" data-sync-help>同步规则</button>
      </div>
      <div class="keyword-sync-options">
        <label><input type="checkbox" value="title" checked>Title</label>
        <label><input type="checkbox" value="body" checked>Body</label>
        <label><input type="checkbox" value="domain" checked>Domain</label>
      </div>
      <small data-sync-off hidden>只保存普通关键词，不同步测绘类型，也不生成语句。</small>
      <div class="keyword-sync-rules">
        <b>Title</b><span>保留完整关键词。</span>
        <b>Body</b><span>保留完整关键词，跳过与机构中文、繁体或英文简称相同的词。</span>
        <b>Domain</b><span>接受 1～63 位英文字母、数字或两者组合。有效域名只取核心词。</span>
        <p>例如输入 example.org，Title 和 Body 保留原词，Domain 取 example。</p>
      </div>
    </section>`;
  }

  function bindSurveySync(root){
    const panel=root.querySelector('.keyword-sync');
    const toggle=panel.querySelector('[role=switch]'), help=panel.querySelector('[data-sync-help]');
    const choices=panel.querySelector('.keyword-sync-options'), rules=panel.querySelector('.keyword-sync-rules');
    const boxes=[...choices.querySelectorAll('input')];
    let on=true;
    const selected=()=>on?boxes.filter(box=>box.checked).map(box=>box.value):[];
    function render(){
      toggle.setAttribute('aria-checked',String(on));
      choices.hidden=!on;
      panel.querySelector('[data-sync-off]').hidden=selected().length>0;
    }
    toggle.onclick=()=>{
      on=!on;
      if(on&&!selected().length)boxes.forEach(box=>box.checked=true);
      render();
    };
    choices.onchange=render;
    help.onclick=()=>{
      rules.hidden=!rules.hidden;
      help.setAttribute('aria-expanded',String(!rules.hidden));
    };
    return {
      setModule(code){panel.hidden=code!=='phishing_website';},
      payload(){
        const types=selected();
        return panel.hidden||types.length===boxes.length?{}:{survey_sync_types:types};
      }
    };
  }

  function openAdd({doc,live,api,base,moduleCode,moduleName,enabledModuleCodes,done}){
    const phishing=moduleCode==='phishing_website', label=phishing?'普通关键词':'关键词';
    const {box,q,run}=modal(doc,'新增'+label,'<p>所属模块 · '+esc(moduleName)+'</p>'+
      (phishing?surveySyncFields():'')+
      '<label class="field">'+label+'（每行一个）<textarea class="textarea" data-words rows="6"></textarea></label>'+
      '<p class="hint">'+esc(creationHint(moduleCode,enabledModuleCodes))+'</p>'+
      '<div class="dialog-actions"><button class="button" type="button" data-save>保存到机构库</button></div>',live);
    const sync=phishing?bindSurveySync(box):null;
    sync?.setModule(moduleCode);
    q('[data-save]').onclick=()=>run(()=>{
      const keywords=q('[data-words]').value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
      if(!keywords.length)throw Error('请至少输入一个关键词');
      return api(base+'/module-keywords',{method:'POST',body:{module_code:moduleCode,keywords,...sync?.payload()}});
    },async result=>{box.close();await done(result);});
  }
  const engineNames={baidu:'百度',bing:'Bing',google:'Google',cloud_google:'Google',so360:'360搜索',sogou:'搜狗'};
  const searchReferenceUse=engines=>'作为普通关键词，交给 '+[...new Set(engines.map(e=>engineNames[e]||e))].join('、')+' 搜索';
  function openReferences({doc,live,api,base,moduleCode,modules,draft,done,engines=[],taskLabel='当前任务草稿'}){
    const checked=new Map(), use=searchReferenceUse(engines);
    const {q,box,active,run}=modal(doc,'引用其他关键词',
      '<div class="task-mode-warning" aria-live="polite"><strong>本任务用途 · 仅限 '+esc(taskLabel)+'</strong><div data-purpose></div></div>'+
      '<div class="module-keyword-filters"><input class="input" type="search" data-search aria-label="搜索关键词" placeholder="搜索机构所有关键词"><select class="select" data-module aria-label="来源模块">'+moduleOptions(modules)+'</select><select class="select" data-role aria-label="来源类型"><option value="">全部类型</option></select></div>'+
      '<div data-results></div><div class="button-row dialog-actions"><span data-count aria-live="polite"></span><button type="button" class="button secondary" data-close>取消</button><button type="button" class="button" data-save>加入本任务搜索词</button></div>',live);
    let seq=0;
    function count(){
      const subject=checked.size===1?'「'+checked.values().next().value+'」将':checked.size?'选中的 '+checked.size+' 个词将分别':'选中的词将';
      q('[data-purpose]').textContent=subject+use+'。';
      const overLimit=checked.size>500;
      q('[data-count]').textContent='已选择 '+checked.size+' 条'+(overLimit?'，单次最多引用 500 条':'');
      q('[data-save]').disabled=!checked.size||overLimit;
    }
    function draw(root,rows,page=1){
      const pageSize=10,totalPages=Math.max(1,Math.ceil(rows.length/pageSize));
      const selectable=rows.filter(row=>!row.exists&&row.roles.some(role=>role.enabled!==false));
      const visible=rows.slice((page-1)*pageSize,page*pageSize);
      root.innerHTML='<label class="keyword-reference-select-all"><input type="checkbox" data-select-filtered>全选当前筛选结果</label>'
        +'<table class="table"><thead><tr><th>选择</th><th>关键词</th><th>所属模块与类型</th></tr></thead><tbody>'+visible.map(({row,roles,exists})=>{
          const key=row.keyword_key;
          const labels=roles.map(role=>'<span class="tag">'+esc(role.module_name||'未归属模块')+'（'+esc(role.field_type_label)+'）</span>').join(' ');
          return '<tr><td><input type="checkbox" aria-label="'+esc(row.core_text)+'" data-pick="'+esc(key)+'" '+(exists||checked.has(key)?'checked':'')+' '+(exists||!roles.some(role=>role.enabled!==false)?'disabled':'')+'></td><td>'+esc(row.core_text)+(exists?' · 已引用':'')+'</td><td>'+labels+'</td></tr>';
        }).join('')+'</tbody></table>'+(!rows.length?'<p class="hint">没有匹配关键词。</p>':'')+pager(page,totalPages);
      const selectAll=root.querySelector('[data-select-filtered]');
      const rowInputs=root.querySelectorAll('[data-pick]');
      function syncSelection(){
        const selectedMatches=selectable.filter(({row})=>checked.has(row.keyword_key)).length;
        selectAll.disabled=!selectable.length;
        selectAll.checked=selectable.length>0&&selectedMatches===selectable.length;
        selectAll.indeterminate=selectedMatches>0&&selectedMatches<selectable.length;
        count();
      }
      selectAll.onchange=()=>{
        for(const {row} of selectable){
          if(selectAll.checked)checked.set(row.keyword_key,row.core_text);else checked.delete(row.keyword_key);
        }
        rowInputs.forEach(input=>{if(!input.disabled)input.checked=checked.has(input.dataset.pick);});
        syncSelection();
      };
      rowInputs.forEach(input=>input.onchange=()=>{
        if(input.checked)checked.set(input.dataset.pick,input.getAttribute('aria-label'));else checked.delete(input.dataset.pick);
        syncSelection();
      });
      bindPager(root,page,next=>draw(root,rows,next));
      syncSelection();
    }
    async function load(){
      const mine=++seq,root=q('[data-results]');
      root.textContent='正在读取关键词…';
      try{
        const field=q('[data-role]'),selectedRole=field.value;
        const filters={q:q('[data-search]').value,module_code:q('[data-module]').value,field_type:selectedRole};
        const rows=new Map(),pageSize=500;
        for(let page=1;;page++){
          const result=await api(base+'/keyword-library?'+new URLSearchParams({...filters,page,page_size:pageSize}));
          if(!active()||mine!==seq)return;
          if(page===1){
            field.innerHTML='<option value="">全部类型</option>'+(result.field_types||[]).map(type=>'<option value="'+esc(type.code)+'">'+esc(type.label)+'</option>').join('');
            field.value=selectedRole;
          }
          for(const row of result.items)rows.set(row.keyword_key,row);
          if(!result.items.length||page>=(result.total_pages||Math.ceil(result.total/pageSize)))break;
        }
        draw(root,[...rows.values()].map(row=>{
          const roles=row.roles||[];
          const exists=draft.includesOrigin('library:'+row.keyword_key)||roles.some(role=>role.module_keyword_key&&draft.includesOrigin(role.module_keyword_key));
          return {row,roles,exists};
        }));
      }catch(error){if(active()&&mine===seq)root.textContent=error.message;}
    }
    q('[data-search]').oninput=q('[data-module]').onchange=q('[data-role]').onchange=()=>load();
    q('[data-save]').onclick=()=>run(()=>api(base+'/task-keyword-references',{method:'POST',body:{module_code:moduleCode,keyword_keys:[...checked.keys()].map(key=>'library:'+key)}}),async result=>{await done(result.references);box.close();});
    count();void load();
  }
  function openExport({doc,live,api,base,institution,modules,moduleCode='',query=''}){
    const picks={keywords:selection(true),surveys:selection(true)};
    const filters={module_code:moduleCode,query,survey_query:'',platform:'',page:1,survey_page:1,page_size:10};
    let kind='keywords',seq=0,data=null,downloading=false;
    const {box,q,active,run}=modal(doc,'导出机构关键词与测绘语句','<h4>'+esc(institution.name||institution.org_name)+'</h4><p class="hint" data-identity></p><div class="module-keyword-filters"><label>导出格式 <select class="select" data-format><option value="xlsx">Excel (.xlsx)</option><option value="txt">TXT</option><option value="json">JSON</option></select></label><label>所属模块 <select class="select" data-module>'+moduleOptions(modules)+'</select></label></div><div class="button-row"><button type="button" class="button secondary" data-tab="keywords">关键词</button><button type="button" class="button secondary" data-tab="surveys">测绘语句</button></div><div class="module-keyword-filters"><input type="search" class="input" data-search aria-label="筛选导出内容"><select class="select" data-platform aria-label="测绘平台"></select></div><div data-results aria-live="polite"></div><div class="button-row dialog-actions"><span data-count></span><button class="button secondary" type="button" data-close>取消</button><button class="button" type="button" data-save disabled>导出</button></div>',live);
    q('[data-module]').value=moduleCode;
    function canSurvey(){return !filters.module_code||filters.module_code==='phishing_website';}
    function controls(){
      if(!canSurvey())kind='keywords';
      box.querySelectorAll('[data-tab]').forEach(button=>{button.hidden=button.dataset.tab==='surveys'&&!canSurvey();button.setAttribute('aria-pressed',String(button.dataset.tab===kind));});
      const search=q('[data-search]');
      search.placeholder=kind==='keywords'?'搜索关键词':'搜索完整测绘语句';
      search.value=kind==='keywords'?filters.query:filters.survey_query;q('[data-platform]').hidden=kind==='keywords';
    }
    function draw(){
      if(!data||!active())return;
      const result=data[kind],survey=kind==='surveys',pick=picks[kind],root=q('[data-results]');
      const count={keywords:picks.keywords.count(data.keywords.total),surveys:canSurvey()?picks.surveys.count(data.surveys.total):0};
      q('[data-count]').textContent='已选 '+count.keywords+' 条关键词、'+count.surveys+' 条测绘语句';
      q('[data-save]').disabled=downloading||!count.keywords&&!count.surveys;
      root.innerHTML='<label><input type="checkbox" data-all> 全选本类筛选结果（'+result.total+' 条，包含所有分页）</label><div class="table-wrap"><table class="table"><thead><tr><th>选择</th><th>'+(survey?'平台':'所属模块')+'</th><th>'+(survey?'完整测绘语句':'关键词')+'</th><th>来源</th></tr></thead><tbody>'+result.items.map(row=>{
        const key=survey?row.statement_key:row.keyword_key,value=survey?row.query_text:row.core_text;
        return '<tr><td><input type="checkbox" aria-label="'+esc(value)+'" data-key="'+esc(key)+'" '+(pick.has(key)?'checked':'')+'></td><td>'+esc(survey?surveyPlatforms.label(row.platform || row.platform_label,row.platform_label):row.module_name||'未归属模块')+'</td><td class="module-export-value">'+esc(value)+'</td><td>'+esc(row.source_label||unknown)+'</td></tr>';
      }).join('')+'</tbody></table></div>'+(!result.total?'<p class="hint">没有匹配内容。</p>':'')+pager(result.page,result.total_pages);
      const all=q('[data-all]');all.checked=result.total>0&&count[kind]===result.total;all.indeterminate=count[kind]>0&&!all.checked;
      all.onchange=()=>{pick.reset(all.checked);draw();};
      root.querySelectorAll('[data-key]').forEach(input=>input.onchange=()=>{pick.toggle(input.dataset.key,input.checked);draw();});
      bindPager(root,result.page,page=>{filters[survey?'survey_page':'page']=page;void load();});
    }
    async function load(){
      controls();const mine=++seq;data=null;q('[data-save]').disabled=true;q('[data-results]').textContent='正在读取导出范围…';
      try{
        const result=await api(base+'/module-keywords/export-preview',{method:'POST',body:{...filters}});
        if(!active()||mine!==seq)return;
        data=result;
        q('[data-platform]').innerHTML='<option value="">全部平台</option>'+(result.platforms||[]).map(p=>'<option value="'+esc(p)+'">'+esc(surveyPlatforms.label(p))+'</option>').join('');
        q('[data-platform]').value=filters.platform;
        q('[data-identity]').textContent='机构ID · '+String(result.export_id??institution.ops_tenant_id??institution.institution_id)+' · '+(result.id_note||(institution.ops_tenant_id?'OPS ID':'内部机构 ID（无OPS ID）'));
        draw();
      }catch(error){if(active()&&mine===seq)q('[data-results]').textContent=error.message;}
    }
    q('[data-search]').oninput=e=>{
      const word=kind==='keywords';filters[word?'query':'survey_query']=e.target.value;filters[word?'page':'survey_page']=1;
      picks[kind].reset(true);void load();
    };
    q('[data-module]').onchange=e=>{filters.module_code=e.target.value;filters.page=filters.survey_page=1;picks.keywords.reset(true);picks.surveys.reset(true);void load();};
    q('[data-platform]').onchange=e=>{filters.platform=e.target.value;filters.survey_page=1;picks.surveys.reset(true);void load();};
    box.querySelectorAll('[data-tab]').forEach(button=>button.onclick=()=>{kind=button.dataset.tab;controls();draw();});
    q('[data-save]').onclick=()=>run(async()=>{
      if(!data)throw Error('请等待导出范围读取完成');
      downloading=true;
      try{
        const format=q('[data-format]').value;
        const blob=await api(base+'/module-keywords/export',{method:'POST',responseType:'blob',body:{...filters,format,keywords:picks.keywords.payload(),surveys:canSurvey()?picks.surveys.payload():{all:false,included:[]}}});
        if(!active())return;
        const url=URL.createObjectURL(blob),link=doc.createElement('a');
        link.href=url;link.download=(institution.name||institution.org_name||'机构')+'-关键词与测绘语句.'+format;
        doc.body.appendChild(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
      }finally{downloading=false;}
    },()=>box.close());
    void load();
  }
  function drawCards(root,result,{editable,draft,remove,erase,onEdit,engines=[]}){
    root.innerHTML=result.items.map((entry,index)=>{
      const core=entry.core,own=entry.kind==='own',ref=entry.kind==='reference',writable=editable&&core.can_write&&(own||ref);
      const statement=entry.parts.map(part=>part.core?'<span class="module-inline-input"><span aria-hidden="true">'+esc(core.core_text)+' </span><textarea rows="1" class="input" aria-label="关键词" data-word="'+esc(core.keyword_key)+'" '+(writable?'':'readonly')+'>'+esc(core.core_text)+'</textarea></span>':'<span>'+esc(part.text)+'</span>').join('');
      return '<article class="module-keyword-card"><div class="module-keyword-statement">'+statement+'</div><div class="module-keyword-meta"><span class="tag">'+(ref?'本任务引用 · ':own?'本模块 · ':'兜底 · ')+esc(core.module_name||'未归属模块')+'</span><small>'+(ref?esc(searchReferenceUse(engines)):own?'同步机构库':'旧词只读')+'</small><details><summary>详情</summary><div>原词 · '+esc(core.origin_text||core.original_text||core.core_text)+'<br>来源 · '+esc(core.source_label||unknown)+'</div></details><div class="button-row">'+(editable?'<button type="button" class="button secondary small" data-remove="'+index+'">从本次任务移除</button>':'')+(writable&&own?'<button type="button" class="button danger small" title="删除整个基础词及全部拼接语句" data-erase="'+index+'">从数据库移除</button>':'')+'</div></div></article>';
    }).join('')||'<p class="hint">没有匹配内容。</p>';
    root.querySelectorAll('[data-word]').forEach(input=>input.oninput=()=>{
      draft.edit(input.dataset.word,input.value);
      for(const node of root.querySelectorAll('[data-word]'))if(node.dataset.word===input.dataset.word){node.value=input.value;node.previousElementSibling.textContent=input.value+' ';}
      onEdit?.();
    });
    root.querySelectorAll('[data-remove]').forEach(b=>b.onclick=()=>remove(result.items[Number(b.dataset.remove)]));
    root.querySelectorAll('[data-erase]').forEach(b=>b.onclick=()=>erase(result.items[Number(b.dataset.erase)]));
  }
  function drawRemoved(root,draft,editable,redraw){
    const rows=draft.removed(),expanded=root.querySelector('details')?.open;
    root.innerHTML='<details '+(expanded?'open':'')+'><summary>已移除内容（'+rows.length+'）</summary>'+rows.map((row,i)=>{
      const label=row.scope==='statement'?row.value:'整个关键词 · '+row.core_text;
      return '<div class="module-removed-row"><span>'+esc(label)+(row.module_name?' · '+esc(row.module_name):'')+'</span><button type="button" class="text-btn" data-restore="'+i+'" '+(editable?'':'disabled')+'>恢复</button></div>';
    }).join('')+'</details>';
    root.querySelectorAll('[data-restore]').forEach(b=>b.onclick=()=>{
      const row=rows[Number(b.dataset.restore)];
      if(row.scope==='statement')draft.restoreEntry(row.entry_id);
      else draft.restore(row.keyword_key);
      redraw();
    });
  }
  return {selection,trimAffix,affixExample,keywordDraft,fallbackNotice,moduleOptions,creationHint,surveySyncFields,bindSurveySync,searchReferenceUse,openAdd,openReferences,openExport,drawCards,drawRemoved};
});
