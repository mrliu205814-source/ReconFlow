(function(root,factory){'use strict';const api=factory();if(typeof module!=='undefined'&&module.exports)module.exports=api;if(root)root.UICInstitutionLists=api;})(typeof window!=='undefined'?window:globalThis,function(){
  'use strict';
  const sessions=new WeakMap();
  const pageJump = () => globalThis.UICConfigPagination || (typeof window !== 'undefined' && window.UICConfigPagination) || (typeof require === 'function' ? require('./config_pagination.js') : null);
  const validateValues=(fields,values)=>{const errors=[];(fields||[]).forEach(field=>{const value=String(values?.[field.field_code]||'').trim();if(field.required&&!value)errors.push(`${field.field_name}为必填项`);if(value&&field.data_type==='url'&&!/^https?:\/\/[^\s]+$/i.test(value))errors.push(`${field.field_name}必须是有效的 HTTP/HTTPS 链接`);if(value&&field.data_type==='ip'&&!/^(?:\d{1,3}\.){3}\d{1,3}$|:/.test(value))errors.push(`${field.field_name}必须是有效 IP`);});return errors;};
  const fieldValue=(entry,field)=>{
    if(!field.read_only)return entry.values?.[field.field_code];
    const value=entry[field.field_code];
    const date=new Date(value);
    return value&&!Number.isNaN(date.getTime())?date.toLocaleString('zh-CN',{hour12:false,timeZone:'Asia/Shanghai'}):value;
  };
  const editableFields=fields=>fields.filter(field=>!field.read_only);
  const renderInstitutionList=(data={},esc=value=>String(value),institution={}, {label='白名单',state=null,selected=new Set(),canImport=true}={})=>{
    const fields=(data.fields||[]).filter(field=>!(field.read_only&&field.field_code==='updated_at'));
    const entries=data.entries||[],name=data.institution?.institution_name||institution.org_name||'';
    if(!data.configured)return `<section class="institution-white-list"><div class="config-title"><div><h3>${esc(label)}</h3><p class="hint">${esc(name)}${name?' · ':''}暂未配置字段，请联系管理员</p></div>${data.can_write?`<button class="button" type="button" data-add-list>新增${esc(label)}</button>`:''}</div></section>`;
    const pagination=data.pagination;
    const pager=pagination?`<div class="button-row" style="margin-top:16px" aria-label="${esc(label)}分页"><span class="hint" aria-live="polite">共 ${pagination.total} 条 · 第 ${pagination.page} / ${pagination.pages} 页</span><button class="button secondary small" type="button" data-list-page="${pagination.page-1}" ${pagination.page<=1?'disabled':''}>上一页</button><button class="button secondary small" type="button" data-list-page="${pagination.page+1}" ${pagination.page>=pagination.pages?'disabled':''}>下一页</button>${pageJump().renderJump({...pagination,label})}</div>`:'';
    return `<section class="institution-white-list"><div class="config-title"><div><h3>${esc(label)}</h3><p class="hint">所属机构：${esc(name)}（自动关联，不可修改）</p></div><div class="button-row"><button class="button secondary" type="button" data-list-export>导出</button>${data.can_write?`${canImport?'<button class="button secondary" type="button" data-list-import>导入</button>':''}<button class="button" type="button" data-add-list>新增${esc(label)}</button>`:''}</div></div>${state?pageJump().collectionSearch(editableFields(fields),state,{label,escapeHtml:esc}):''}${data.can_write?`<div class="button-row" aria-label="${esc(label)}批量操作"><span class="hint" aria-live="polite" data-list-selected-count>已选 ${selected.size} 条</span><button class="button secondary small" type="button" data-list-select-all>全选筛选结果</button><button class="button secondary small" type="button" data-list-select-none>全部取消</button><button class="button danger small" type="button" data-list-batch-delete>批量删除</button></div>`:''}<p class="hint" role="status" data-list-load-status></p><div class="table-wrap"><table class="table"><thead><tr>${data.can_write?`<th><input type="checkbox" data-list-select-page aria-label="选择当前页"></th>`:''}${fields.map(field=>`<th>${esc(field.field_name)}${field.required?' *':''}</th>`).join('')}<th>操作</th></tr></thead><tbody>${entries.length?entries.map(entry=>`<tr class="${entry.deleted_at?'deleted':''}">${data.can_write?`<td>${entry.deleted_at?'':`<input type="checkbox" data-list-select-id="${entry.list_entry_id}" aria-label="选择记录 ${entry.list_entry_id}" ${selected.has(Number(entry.list_entry_id))?'checked':''}>`}</td>`:''}${fields.map(field=>`<td>${esc(fieldValue(entry,field)||'—')}</td>`).join('')}<td>${entry.deleted_at?'已删除':(data.can_write?`<button class="button secondary small" data-edit-list="${entry.list_entry_id}">编辑</button><button class="button danger small" data-delete-list="${entry.list_entry_id}">删除</button>`:'只读')}</td></tr>`).join(''):`<tr><td colspan="${fields.length+1+(data.can_write?1:0)}" class="empty">暂无${esc(label)}记录</td></tr>`}</tbody></table></div>${pager}</section>`;
  };
  const initialize=async({host,api,institution,module,escapeHtml,toast,openImport,openExport,listScope='',listKind='white',label='白名单',state:collectionState=null,isCurrent=()=>true})=>{
    if(!host)return;
    const session={};sessions.set(host,session);
    let disposed=false;
    const valid=()=>!disposed&&sessions.get(host)===session&&isCurrent()&&host.isConnected!==false;
    const scopes=[{code:'domain',label:'白名单'},{code:'title_filter_keywords',label:'标题过滤关键词'}];
    const splitWhitelist=listKind==='white'&&module.module_code==='counterfeit_app';
    const scoped=splitWhitelist&&scopes.some(scope=>scope.code===listScope);
    if(splitWhitelist&&!scoped){
      host.innerHTML=`<div style="display:grid;gap:24px">${scopes.map(scope=>`<div data-list-scope="${scope.code}"></div>`).join('')}</div>`;
      const children=await Promise.all(scopes.map(scope=>initialize({host:host.querySelector(`[data-list-scope="${scope.code}"]`),api,institution,module,escapeHtml,toast,openImport,openExport,listScope:scope.code,label:scope.label,isCurrent:valid})));
      return {reload:()=>Promise.all(children.map(child=>child?.reload())),dispose(){disposed=true;children.forEach(child=>child?.dispose());}};
    }
    if(!scoped){listScope='';label=listKind==='gray'?'灰名单':'白名单';}
    else if(label==='白名单')label=scopes.find(scope=>scope.code===listScope).label;
    const state=collectionState||pageJump().createCollectionState();
    let data,paging=false,loadVersion=0,selectionVersion=0,selecting=false,deleting=false,loading=false;
    const selected=new Set();
    const base='/api/uic/institutions/'+encodeURIComponent(institution.institution_id)+'/lists/'+listKind;
    const filterKey=value=>JSON.stringify([value.q||'',value.field_value?value.field||'':'',value.field_value||'']);
    const notify=error=>{if(!valid())return;const status=host.querySelector('[data-list-load-status]');if(status)status.textContent=label+'加载失败，保留上次结果。';toast(label+'加载失败：'+error.message,true);};
    const load=async(requestedPage=state.page,candidate=state)=>{
      if(!valid())return;
      const version=++loadVersion,requestState={...candidate,page:requestedPage};
      const changing=filterKey(requestState)!==filterKey(state);
      if(changing){selectionVersion++;selecting=false;selected.clear();}
      loading=true;updateSelection();
      const status=host.querySelector('[data-list-load-status]');if(status)status.textContent='正在加载'+label+'…';
      let result;
      try{result=await api(base+'?module_code='+encodeURIComponent(module.module_code)+(scoped?'&list_scope='+encodeURIComponent(listScope):'')+'&'+pageJump().collectionParams(requestState))}catch(error){if(!valid()||version!==loadVersion)return;throw error;}finally{if(valid()&&version===loadVersion){loading=false;updateSelection();}}
      if(!valid()||version!==loadVersion)return;
      if(result.pagination&&requestedPage>result.pagination.pages&&result.pagination.page>result.pagination.pages)return load(Math.max(1,result.pagination.pages),candidate);
      data=result;Object.assign(state,{page:Number(data.pagination?.page)||requestedPage,q:requestState.q||'',field:requestState.field||'',field_value:requestState.field_value||''});
      host.innerHTML=renderInstitutionList(data,escapeHtml,institution,{label,state,selected,canImport:listKind==='white'||Boolean(openImport)});
      bind();
    };
    const updateSelection=()=>{
      if(!valid())return;
      const busy=selecting||deleting||loading;
      const count=host.querySelector('[data-list-selected-count]');if(count)count.textContent=`已选 ${selected.size} 条`;
      const pageIds=(data?.entries||[]).filter(entry=>!entry.deleted_at).map(entry=>Number(entry.list_entry_id));
      const header=host.querySelector('[data-list-select-page]');
      if(header){const n=pageIds.filter(id=>selected.has(id)).length;header.checked=pageIds.length>0&&n===pageIds.length;header.indeterminate=n>0&&n<pageIds.length;header.disabled=busy||!pageIds.length;}
      host.querySelectorAll('[data-list-select-id]').forEach(box=>{box.checked=selected.has(Number(box.dataset.listSelectId));box.disabled=busy;});
      const all=host.querySelector('[data-list-select-all]');if(all)all.disabled=busy;
      const none=host.querySelector('[data-list-select-none]');if(none)none.disabled=busy||!selected.size;
      const remove=host.querySelector('[data-list-batch-delete]');if(remove)remove.disabled=busy||!selected.size;
      // Mutation/selection controls share the same busy boundary. Filters may still
      // change during selection; their generation invalidates a late response.
      host.querySelectorAll('[data-add-list],[data-list-import],[data-edit-list],[data-delete-list]').forEach(button=>{button.disabled=busy;});
    };
    const bind=()=>{
      pageJump().bindCollectionSearch(host,editableFields(data.fields||[]),state,async candidate=>{if(deleting)return;try{await load(1,candidate);}catch(error){notify(error);}});
      host.querySelectorAll('[data-list-select-id]').forEach(box=>box.onchange=()=>{if(!valid()||selecting||deleting||loading)return;const id=Number(box.dataset.listSelectId);if(box.checked)selected.add(id);else selected.delete(id);selectionVersion++;updateSelection();});
      const header=host.querySelector('[data-list-select-page]');if(header)header.onchange=()=>{if(!valid()||selecting||deleting||loading)return;(data.entries||[]).filter(entry=>!entry.deleted_at).forEach(entry=>{if(header.checked)selected.add(Number(entry.list_entry_id));else selected.delete(Number(entry.list_entry_id));});selectionVersion++;updateSelection();};
      const none=host.querySelector('[data-list-select-none]');if(none)none.onclick=()=>{if(!valid()||selecting||deleting||loading)return;selectionVersion++;selected.clear();updateSelection();};
      const all=host.querySelector('[data-list-select-all]');if(all)all.onclick=async()=>{
        if(!valid()||selecting||deleting||loading)return;
        const version=++selectionVersion,key=filterKey(state);selecting=true;updateSelection();
        try{
          const result=await api(base+'/selection?module_code='+encodeURIComponent(module.module_code)+(scoped?'&list_scope='+encodeURIComponent(listScope):'')+'&'+pageJump().collectionParams(state));
          if(!valid()||version!==selectionVersion||key!==filterKey(state))return;
          selected.clear();result.ids.forEach(id=>selected.add(Number(id)));
        }catch(error){if(valid()&&version===selectionVersion)toast('全选失败：'+error.message,true);}
        finally{if(valid()&&version===selectionVersion){selecting=false;updateSelection();}}
      };
      const remove=host.querySelector('[data-list-batch-delete]');if(remove)remove.onclick=async()=>{
        if(!valid()||selecting||deleting||loading||!selected.size)return;
        const ids=Array.from(selected).sort((a,b)=>a-b),version=++selectionVersion,body={module_code:module.module_code,list_scope:listScope,ids};
        deleting=true;updateSelection();
        try{
          const preview=await api(base+'/batch-delete/preview',{method:'POST',body});
          if(!valid()||version!==selectionVersion)return;
          if(!window.confirm(`确定删除已选的 ${preview.count} 条${label}记录吗？`))return;
          await api(base+'/batch-delete/commit',{method:'POST',body:{...body,expected_fingerprint:preview.fingerprint}});
          if(!valid()||version!==selectionVersion)return;
          selected.clear();toast(`已删除 ${preview.count} 条${label}记录`);
          try{await load();}catch(error){if(valid())toast(`删除已完成，列表刷新失败：${error.message}`,true);}
        }catch(error){if(valid()&&version===selectionVersion)toast((Number(error.status)===409||error.code==='LIST_SELECTION_CHANGED'?'选择记录已变化，请重新读取后再删除：':'批量删除失败：')+error.message,true);}
        finally{if(valid()&&version===selectionVersion){deleting=false;updateSelection();}}
      };
      updateSelection();
      pageJump().bindJump(host,{onJump:async number=>{if(paging)return;pageJump().rememberCollectionDraft(host,state);paging=true;try{await load(number);}finally{paging=false;}},onError:notify});
      host.querySelectorAll('[data-list-page]').forEach(button=>button.addEventListener('click',async()=>{
        if(paging||button.disabled)return;
        pageJump().rememberCollectionDraft(host,state);paging=true;
        const buttons=host.querySelectorAll('[data-list-page]');
        const states=Array.from(buttons,item=>item.disabled);
        buttons.forEach(item=>{item.disabled=true;});
        try{await load(Number(button.dataset.listPage));}catch(error){notify(error);}
        finally{paging=false;buttons.forEach((item,index)=>{item.disabled=states[index];});}
      }));
      const filters={q:state.q||''};
      if(state.field&&state.field_value)filters['field_'+state.field]=state.field_value;
      const callbackContext={institution,module,fields:data.fields||[],listScope,label,filters,onComplete:()=>load()};
      host.querySelector('[data-list-export]')?.addEventListener('click',()=>openExport?.(callbackContext)||toast('统一数据包导出尚未加载'));
      host.querySelector('[data-list-import]')?.addEventListener('click',()=>openImport?.(callbackContext)||toast('统一数据包导入尚未加载'));
      host.querySelector('[data-add-list]')?.addEventListener('click',()=>openForm(null));
      host.querySelectorAll('[data-edit-list]').forEach(button=>button.onclick=()=>openForm(data.entries.find(item=>item.list_entry_id===Number(button.dataset.editList))));
      host.querySelectorAll('[data-delete-list]').forEach(button=>button.onclick=async()=>{
        if(!valid()||selecting||deleting||loading)return;
        if(!window.confirm(`确定删除该${label}记录吗？`))return;
        deleting=true;updateSelection();
        try{
          await api(`/api/uic/list-entries/${button.dataset.deleteList}`,{method:'DELETE'});
          if(!valid())return;
          selectionVersion++;selected.delete(Number(button.dataset.deleteList));updateSelection();
          toast(`${label}已删除`);
          try{await load();}catch(error){if(valid())toast(`删除已完成，列表刷新失败：${error.message}`,true);}
        }catch(error){if(valid())toast(`删除失败：${error.message}`,true);}
        finally{if(valid()){deleting=false;updateSelection();}}
      });
    };
    const openForm=entry=>{
      const fields=editableFields(data.fields||[]);
      const domainFields=fields.filter(field=>field.data_type==='domain');
      const domainField=!entry&&(domainFields.find(field=>field.field_code==='domain')||(domainFields.length===1?domainFields[0]:null));
      const gray=listKind==='gray';
      const placeholder=gray?'example.com&#10;https://example.org/path':'example.com&#10;example.org';
      const batchHint=gray?'每行填写一条灰名单内容，格式不限。空行会忽略，内容相同的记录会跳过。每次最多 1000 条。'
        :'支持批量添加，一行一个域名；空行会忽略，重复记录自动跳过。每次最多 1000 个。';
      const dialog=document.createElement('dialog');
      dialog.className='uic-dialog';
      dialog.innerHTML=`<form method="dialog" class="dialog-card"><div class="dialog-head"><h2>${entry?'编辑':'新增'}${escapeHtml(label)}</h2></div><div class="readonly-note">所属机构：${escapeHtml(data.institution.institution_name)}</div><div class="dialog-body">${fields.map(field=>{
        const code=escapeHtml(field.field_code),id=(listKind==='gray'?'graylist-field-':'whitelist-field-')+(listScope?listScope+'-':'')+code;
        const control=field===domainField
          ?`<textarea class="input" id="${id}" name="${code}" rows="6" style="min-height:144px;resize:vertical" placeholder="${placeholder}" aria-describedby="${id}-hint"></textarea><p class="hint" id="${id}-hint">${batchHint}</p>`
          :scoped&&field.field_code==='title_filter_keywords'
          ?`<textarea class="input" id="${id}" name="${code}" rows="3" aria-describedby="${id}-hint">${escapeHtml(entry?.values?.[field.field_code]||'')}</textarea><p class="hint" id="${id}-hint">支持一个或多个关键词，多个关键词用逗号或换行分隔。</p>`
          :field.data_type==='textarea'
          ?`<textarea class="input" id="${id}" name="${code}" rows="3">${escapeHtml(entry?.values?.[field.field_code]||'')}</textarea>`
          :`<input class="input" id="${id}" name="${code}" value="${escapeHtml(entry?.values?.[field.field_code]||'')}">`;
        return `<div class="field"><label for="${id}">${escapeHtml(field.field_name)}${field.required?' *':''}</label>${control}</div>`;
      }).join('')}${domainField&&fields.length>1?`<p class="hint">其他已填写字段将应用于本次新增的每${gray?'条记录':'个域名'}。</p>`:''}${fields.length?'':'<p class="hint" role="status">暂未配置字段，请联系管理员</p>'}<div class="task-mode-warning" data-list-errors role="alert" hidden></div></div><div class="dialog-actions"><button class="button secondary" type="button" data-cancel>取消</button><button class="button" type="submit" ${fields.length?'':'disabled'}>保存</button></div></form>`;
      document.body.appendChild(dialog);
      const form=dialog.querySelector('form');
      const submit=dialog.querySelector('[type="submit"]'),cancel=dialog.querySelector('[data-cancel]'),box=dialog.querySelector('[data-list-errors]');
      let saving=false;
      cancel.onclick=()=>{if(!saving){dialog.close();dialog.remove();}};
      dialog.oncancel=event=>{if(saving)event.preventDefault();else dialog.remove();};
      form.onsubmit=async event=>{
        event.preventDefault();
        if(!fields.length||saving||!valid()||selecting||deleting||loading)return;
        const raw=Object.fromEntries(new FormData(form));
        const values=scoped?Object.fromEntries(data.fields.map(field=>[field.field_code,raw[field.field_code]||''])):raw;
        const domains=domainField?String(values[domainField.field_code]||'').split(/\r\n?|\n/).map(value=>value.trim()).filter(Boolean):[];
        const rows=domains.length?domains.map(domain=>({...values,[domainField.field_code]:domain})):[values];
        const errors=rows.flatMap((row,index)=>validateValues(fields,row).map(message=>domains.length?`第 ${index+1} 行：${message}`:message));
        if(errors.length){box.hidden=false;box.textContent=errors.join('；');return;}
        const batch=domains.length>0;
        let body=entry?{values}:{module_code:module.module_code,values};
        if(batch){
          const common={...values};
          delete common[domainField.field_code];
          body={module_code:module.module_code,domains,values:common};
        }
        if(scoped)body.list_scope=listScope;
        box.hidden=true;
        saving=true;deleting=true;updateSelection();submit.disabled=true;cancel.disabled=true;submit.textContent='保存中…';
        let result;
        try{
          result=await api(entry?`/api/uic/list-entries/${entry.list_entry_id}`:base,{method:entry?'PATCH':'POST',body});
        }catch(error){
          box.hidden=false;box.textContent=error.message||'保存失败，请稍后重试';
          return;
        }finally{
          saving=false;deleting=false;updateSelection();submit.disabled=false;cancel.disabled=false;submit.textContent='保存';
        }
        dialog.close();dialog.remove();
        if(!valid())return;
        if(entry){selectionVersion++;selected.clear();updateSelection();}
        toast(entry?`${label}已更新`:batch?`新增 ${result.created_count} 条，跳过重复 ${result.skipped_count} 条`:`${label}已新增`);
        try{await load();}catch(error){toast(`${label}已保存，列表刷新失败：${error.message}`);}
      };
      dialog.showModal();
    };
    await load();
    return {state,reload:load,dispose(){disposed=true;loadVersion++;selectionVersion++;}};
  };
  return {validateValues,fieldValue,renderInstitutionList,initialize};
});
