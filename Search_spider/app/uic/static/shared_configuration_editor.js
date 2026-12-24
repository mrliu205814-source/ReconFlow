(function(root,factory){const api=factory();if(typeof module!=='undefined'&&module.exports)module.exports=api;if(root)root.UICSharedConfiguration=api;})(typeof globalThis!=='undefined'?globalThis:this,function(){
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});

  const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const clone=value=>JSON.parse(JSON.stringify(value));
  let revision=0;
  const listeners=new Map();
  function subscribe(key,callback){listeners.set(key,callback);return()=>{if(listeners.get(key)===callback)listeners.delete(key);};}
  async function publish(detail){revision++;const outcomes=await Promise.allSettled([...listeners.values()].map(fn=>Promise.resolve().then(()=>fn(detail))));return outcomes;}
  function canWrite(user,moduleCode){if(!user||user.enabled===false||user.deleted_at)return false;const permissions=user.permissions||[];return Boolean(user.is_superadmin||permissions.includes('*')||permissions.includes(`service.${moduleCode}.write`)||(user.modules||[]).some(m=>typeof m==='string'?m===moduleCode:m.enabled!==false&&m.module_code===moduleCode));}
  function createSession({api,base='/api/uic/configuration-mutations',range=false,direct=false,scheduleId,isCurrent=()=>true}){
    const state={draft:null,preview:null,busy:false};let version=0,previewRequest=0,previewDraft=null;
    const current=()=>{if(!isCurrent())throw new Error('登录或页面已变化，请重新打开编辑器');};
    const clearPreview=()=>{state.preview=null;previewDraft=null;};
    async function preview(){
      if(state.busy||direct)return null;
      const mine=version,request=++previewRequest,body=clone(state.draft),serialized=JSON.stringify(body);current();clearPreview();
      const response=await api(base+'/preview',{method:'POST',body});
      if(request!==previewRequest||mine!==version||serialized!==JSON.stringify(state.draft)||!isCurrent())return null;
      state.preview=range?response.preview:response;previewDraft=serialized;return state.preview;
    }
    async function saved(result,body,schedule_id){
      clearPreview();
      const outcomes=await publish({...result,operations:body.operations||[],schedule_id,range});
      const refresh_errors=outcomes.flatMap(outcome=>outcome.status==='rejected'?[outcome.reason?.message||'页面刷新失败']:outcome.value?.refresh_error?[outcome.value.refresh_error]:[]);
      return {...result,refresh_errors};
    }
    async function write(automaticPreview){
      if(state.busy)return null;
      current();const mine=version,body=clone(state.draft),serialized=JSON.stringify(body);
      if(!direct&&!automaticPreview&&(!state.preview?.fingerprint||previewDraft!==serialized))throw new Error('请先重新预览影响');
      state.busy=true;++previewRequest;
      try{
        if(direct)return await saved(await api(base,{method:'PATCH',body}),body,scheduleId);
        let prepared=previewDraft===serialized?state.preview:null;
        if(!prepared?.fingerprint){
          clearPreview();const response=await api(base+'/preview',{method:'POST',body:clone(body)});prepared=range?response.preview:response;
        }
        current();if(mine!==version||serialized!==JSON.stringify(state.draft))throw new Error('草稿已变化，请重新预览或保存');
        if(!prepared?.fingerprint)throw new Error('请先重新预览影响');
        const result=await api(base+'/commit',{method:'POST',body:{...body,expected_fingerprint:prepared.fingerprint}});
        return await saved(result,body,prepared.schedule_id);
      }finally{clearPreview();state.busy=false;}
    }
    return {state,setDraft(draft){state.draft=clone(draft);clearPreview();version++;++previewRequest;},preview,commit:()=>write(false),save:()=>write(true)};
  }
  function keywordTargets(item){
    let members=item.keyword_group_members;
    if(members===undefined){
      const ids=item.keyword_group_ids??[item.keyword_group_id??item.id];
      if(!Array.isArray(ids)||!ids.length)throw new Error('配置标识缺失，请重新读取');
      members=ids.map(id=>({kind:item.keyword_source_kind||(/^KG-\S+$/.test(String(id))?'keyword_group':'keyword'),id}));
    }
    if(!Array.isArray(members)||!members.length)throw new Error('配置标识缺失，请重新读取');
    return members.map(member=>{
      if(member?.kind==='keyword_group'&&String(member.id??'').trim())return {kind:'keyword_group',id:String(member.id)};
      if(member?.kind==='keyword'&&/^[1-9]\d*$/.test(String(member.id))&&Number.isSafeInteger(Number(member.id)))return {kind:'keyword',id:Number(member.id)};
      throw new Error('配置类型或标识无效，请重新读取');
    }).filter((target,index,all)=>all.findIndex(other=>other.kind===target.kind&&other.id===target.id)===index);
  }
  async function setEnabled({api,kind,item,enabled,isCurrent=()=>true}){
    const numeric=value=>{if(!/^[1-9]\d*$/.test(String(value))||!Number.isSafeInteger(Number(value)))throw new Error('配置标识无效，请重新读取');return Number(value);};
    let ids;
    if(kind==='keyword_group')ids=keywordTargets(item);
    else if(kind==='survey_core')ids=item.survey_keyword_ids??[item.survey_keyword_id??item.id];
    else if(kind==='keyword'||kind==='survey_query')ids=[item[kind==='keyword'?'keyword_id':'survey_query_id']??item.id];
    else throw new Error('不支持的配置类型');
    if(!Array.isArray(ids)||!ids.length)throw new Error('配置标识缺失，请重新读取');
    const operations=ids.map(value=>{
      const target=kind==='keyword_group'?value:{kind,id:numeric(value)};
      return {...target,action:'update',values:{enabled:Boolean(enabled)}};
    }).filter((operation,index,all)=>all.findIndex(other=>other.kind===operation.kind&&other.id===operation.id)===index);
    // Backend core/group enabled updates cascade to their current linked/live children;
    // supplying only enabled never regenerates previously removed combinations.
    const session=createSession({api,isCurrent});session.setDraft({operations});return session.save();
  }
  function beijingInput(value,precision='timestamp'){
    if(!value)return '';const text=String(value).trim();
    if(/^\d{4}-\d{2}-\d{2}$/.test(text))return precision==='date'?text:text+'T00:00:00';
    const normalized=/(Z|[+-]\d\d:?\d\d)$/.test(text)?text:text.replace(' ','T')+'+08:00';
    const date=new Date(normalized);if(Number.isNaN(date.getTime()))return '';
    return new Date(date.getTime()+8*3600000).toISOString().slice(0,precision==='date'?10:19);
  }
  const rangeValue=(value,precision)=>precision==='date'?value:value+'+08:00';
  const shiftDate=(value,days)=>new Date(Date.parse(value+'T00:00:00Z')+days*86400000).toISOString().slice(0,10);
  function surveyRangeInput(row,key,precision=row.precision||(row.platform==='hunter'?'date':'timestamp')){
    const value=beijingInput(row.time?.[key],row.platform==='ds'?'timestamp':precision);
    if(row.platform!=='ds'||!value)return value;
    const date=value.slice(0,10);
    return key==='end_time'&&value.endsWith('T00:00:00')?shiftDate(date,-1):date;
  }
  function rangeSummary(rows=[]){
    const confirmed=r=>r.execution_status!=='needs_review'||r.range_preview_ready===true;
    const intervals=[...new Set(rows.filter(r=>confirmed(r)&&r.time?.start_time&&r.time?.end_time).map(r=>`${surveyRangeInput(r,'start_time').replace('T',' ')} 至 ${surveyRangeInput(r,'end_time').replace('T',' ')}`))];
    const blocked=!rows.length||rows.some(r=>!confirmed(r)||!r.time?.start_time||!r.time?.end_time);
    const status=blocked?'needs_review':intervals.length>1?'mixed':'equal';
    return {status,intervals,label:blocked?'范围待确认':intervals.length>1?`范围不同（${intervals.length} 组）`:intervals[0]};
  }
  function reconcileSelection(selected,catalog,idKey){const byId=new Map(catalog.map(row=>[Number(row[idKey]??row.id),row]));return selected.flatMap(row=>{const id=Number(row[idKey]??row.id);if(!Number.isInteger(id)||id<=0)return [row];const current=byId.get(id);if(!current||current.enabled===false||current.task_available===false)return [];const value=current.value??current.query??current.keyword;return [{...row,...current,value,label:value}];});}
  const labels={survey_query:'完整测绘语句',survey_core:'核心测绘关键字',keyword:'完整关键字',keyword_group:'核心关键字组合',survey_field_ref:'字段关联',survey_generation_source:'候选来源关联',survey_link:'语句与核心关联'};
  function effectsMarkup(preview,range){
    const names={query:'完整语句',platform:'平台',keyword:'关键字',field_type:'标准类型',core_text:'核心',prefix_text:'前缀',suffix_text:'后缀',prefixes_json:'前缀',suffixes_json:'后缀',module_code:'服务模块',keyword_kind:'关键词类型',enabled:'启用',survey_query_id:'语句',survey_keyword_id:'核心',platform_field_id:'字段关联',candidate_id:'来源候选',keyword_value:'关联核心值',start_time:'开始',end_time:'结束'};
    const describe=value=>{if(value==null)return '删除';if(typeof value!=='object')return String(value);return Object.entries(value).filter(([key])=>Object.hasOwn(names,key)).map(([key,text])=>`${names[key]}：${key==='enabled'?(text?'是':'否'):(key==='platform'?surveyPlatforms.label(text):String(text??'—'))}`).join('\n')||'关联记录';};
    const rangeDisplay=(change,time)=>range&&change.platform==='ds'&&time?.start_time&&time?.end_time
      ? {start_time:surveyRangeInput({platform:'ds',time},'start_time'),end_time:surveyRangeInput({platform:'ds',time},'end_time')} : time;
    const changes=(preview.changes||[]).map(change=>`<details class="shared-effect" open><summary>${escape(range?`${surveyPlatforms.label(change.platform)} · ${change.query}`:`${labels[change.kind]||change.kind} #${change.id}`)}</summary><div class="shared-comparison"><div><strong>修改前</strong><pre>${escape(describe(rangeDisplay(change,change.before)))}</pre></div><div><strong>修改后</strong><pre>${escape(describe(rangeDisplay(change,change.after)))}</pre></div></div></details>`).join('');
    return `<p>${range?'仅调整当前任务所选语句的持续采集范围。':'修改会同步到三处入口及关联配置；已有采集进度与历史记录保留。'}</p><p>影响 ${preview.changes?.length||0} 项${range?'':` · 关联定时任务 ${(preview.affected_schedule_ids||[]).length} 个`}</p>${!range&&preview.affected_schedule_ids?.length?`<p>关联任务：${escape(preview.affected_schedule_ids.join('、'))}</p>`:''}${changes||'<p>内容没有变化。</p>'}`;
  }
  function mount({api,pageDocument=globalThis.document,title,fields,readDraft,base,range=false,previewFirst=false,direct=false,scheduleId,notice,toast=()=>{}}){
    const dialog=pageDocument.createElement('dialog');dialog.className='dialog shared-configuration-dialog';dialog.setAttribute('aria-label',title);
    const owner=globalThis.sessionStorage?.getItem('uic_token');
    const route=()=>{const location=pageDocument.defaultView?.location??globalThis.location;return location?`${location.pathname||''}${location.search||''}${location.hash||''}`:null;};
    const ownerRoute=route(),content=pageDocument.querySelector?.('#content'),ownerPage=content?.firstElementChild;
    let busy=false,closed=false,expired=false;
    const active=()=>{
      if(closed||expired)return false;
      const current=dialog.isConnected&&owner===globalThis.sessionStorage?.getItem('uic_token')&&ownerRoute===route()&&(!content||(content.isConnected!==false&&pageDocument.querySelector('#content')===content&&content.firstElementChild===ownerPage&&ownerPage?.isConnected!==false));
      if(!current)expired=true;return current;
    };
    const session=createSession({api,base,range,direct,scheduleId,isCurrent:active});
    const hint=notice??(range?'北京时间（Asia/Shanghai）；可直接保存，也可先预览影响。成功后从新终点继续，失败保留待补区间。':previewFirst?'请先预览全部删除影响，再确认保存。':'核心值改变会同步关联完整内容。可直接保存，也可先预览全部差异。');
    const previewControl=direct?'':`<button class="button secondary" type="${previewFirst?'submit':'button'}" data-shared-preview-button>预览影响</button>`;
    dialog.innerHTML=`<form class="dialog-card" data-shared-form><header class="config-title"><h3>${escape(title)}</h3><button type="button" class="button secondary small" data-shared-close>关闭</button></header><p class="hint">${escape(hint)}</p><div data-shared-fields>${fields}</div><div role="alert" data-shared-error></div><section data-shared-preview aria-live="polite"></section><div class="button-row">${previewControl}<button class="button" type="${previewFirst?'button':'submit'}" data-shared-commit${previewFirst?' disabled':''}>${previewFirst?'确认保存':'保存'}</button></div></form>`;
    pageDocument.body.appendChild(dialog);const form=dialog.querySelector('form'),commit=dialog.querySelector('[data-shared-commit]'),previewButton=dialog.querySelector('[data-shared-preview-button]'),previewBox=dialog.querySelector('[data-shared-preview]'),errorBox=dialog.querySelector('[data-shared-error]');
    const sync=()=>{const blocked=busy||!active();commit.disabled=blocked||(previewFirst&&!session.state.preview?.fingerprint);if(previewButton)previewButton.disabled=blocked;form.querySelectorAll('input,textarea,select').forEach(input=>input.disabled=blocked);};
    const reset=()=>{if(busy||!active())return;session.setDraft(readDraft(form));previewBox.innerHTML='';errorBox.textContent='';sync();};
    const fail=error=>{if(!active())return;errorBox.textContent=(error.message||String(error))+(Number(error.status)===409?(direct?'。草稿已保留，刷新任务详情后可重新编辑。':previewFirst?'。草稿已保留，请重新预览。':'。草稿已保留，请重新预览或保存。'):'');};
    form.addEventListener('input',reset);form.addEventListener('change',reset);
    const close=()=>{closed=true;sync();dialog.close();dialog.remove();};dialog.querySelector('[data-shared-close]').onclick=close;dialog.addEventListener('cancel',close);
    const showPreview=async event=>{event?.preventDefault();if(busy||!active())return;reset();busy=true;sync();try{const preview=await session.preview();if(preview&&active())previewBox.innerHTML=effectsMarkup(preview,range);}catch(error){fail(error);}finally{busy=false;sync();}};
    const save=async event=>{event?.preventDefault();if(busy||!active())return;if(!previewFirst&&!session.state.draft)reset();busy=true;sync();try{const result=await (previewFirst?session.commit():session.save());if(result){close();const savedLabel=direct?'测绘语句':'共享配置';toast(result.refresh_errors.length?`${savedLabel}已保存，部分页面未能刷新。`:`已保存${savedLabel}`,Boolean(result.refresh_errors.length));}}catch(error){fail(error);}finally{busy=false;sync();}};
    if(previewButton)previewButton.onclick=showPreview;form.onsubmit=previewFirst?showPreview:save;commit.onclick=save;
    reset();dialog.showModal();return {dialog,session};
  }
  const field=(name,label,value='',type='textarea',options=[])=>`<label class="field"><span>${escape(label)}</span>${type==='select'?`<select class="select" name="${name}">${options.map(([v,l])=>`<option value="${escape(v)}" ${String(value)===String(v)?'selected':''}>${escape(l)}</option>`).join('')}</select>`:type==='textarea'?`<textarea class="textarea" name="${name}" rows="4">${escape(value)}</textarea>`:`<input class="input" type="${type}" name="${name}" value="${escape(value)}" required>`}</label>`;
  function open({api,pageDocument,toast,kind,item={},action='update',institutionId,modules=[],values,coreOnly=false}){
    const id=item.survey_query_id??item.survey_keyword_id??(kind==='keyword_group'?item.keyword_group_id:item.keyword_id)??item.id;
    let fields='';const keys=[];const add=(key,label,value,type,options)=>{keys.push(key);fields+=field(key,label,value,type,options);};
    if(action==='delete')fields=`<p>删除 ${escape(item.query||item.keyword||item.core_text||'所选配置')}？预览将列出所有受影响的完整记录。</p>`;
    else if(values)fields=`<p>${values.enabled?'启用':'停用'}所选共享配置。请检查影响。</p>`;
    else{
      if(action==='create'){
        if(kind==='survey_query')add('platform','平台',item.platform||'fofa','select',Object.entries(surveyPlatforms.labels));
        if(kind==='survey_core')add('field_type','标准类型','title','select',['title','body','mapping','domain','ip','host','port','server','certificate','protocol','header','service','app','icon','fofa_icon','icp_keywords','url'].map(value=>[value,{title:'Title',body:'Body',domain:'Domain',fofa_icon:'FOFA icon'}[value]||value]));
        if(kind==='keyword'||kind==='keyword_group')add('module_code','服务模块',item.module_code||modules[0]?.module_code,'select',modules.map(m=>[m.module_code,m.display_name||m.module_code]));
        if(kind==='keyword_group')add('keyword_kind','关键词类型','monitor','select',[['monitor','监控关键词'],['exclude','排除关键词']]);
      }
      if(kind==='keyword_group'&&coreOnly&&action==='update')add('core','核心关键字',item.core_text||'');
      else if(kind==='keyword_group'){
        const affix=key=>[...new Set((item.combinations||[]).map(row=>row[key]||''))].join('\n');
        add('prefixes','前缀（每行一个，可留空）',affix('prefix_text'));add(action==='create'?'cores':'core','核心关键字',item.core_text||'');add('suffixes','后缀（每行一个，可留空）',affix('suffix_text'));
      }else add(kind==='survey_query'?'query':'keyword',labels[kind],item.query||item.keyword||'');
    }
    if(kind==='survey_core'&&item.custom_type)fields=`<p class="hint">${escape(item.field_type_label||item.field_type)} · ${escape(item.read_only_reason||'自定义类型尚未适配各平台语法，暂不可自动生成，可手动编辑测绘语句。')}</p>`+fields;
    return mount({api,pageDocument,toast,previewFirst:action==='delete',title:`${action==='create'?'新增':action==='delete'?'删除':'编辑'}${labels[kind]}`,fields,readDraft:form=>{
      const entered=values?clone(values):Object.fromEntries(keys.map(key=>[key,form.elements.namedItem(key).value]));
      if(action==='create')entered.institution_id=institutionId||item.institution_id;
      if(kind==='keyword_group'&&!coreOnly&&!values&&action==='update'){
        // Unchanged affixes must not regenerate deliberately removed combinations.
        for(const key of ['prefixes','suffixes']){const original=[...new Set((item.combinations||[]).map(row=>row[key==='prefixes'?'prefix_text':'suffix_text']||''))].join('\n');if(entered[key]===original)delete entered[key];}
        if(item.row_version)entered.expected_version=item.row_version;
      }
      if(kind==='keyword_group'&&action!=='create'){
        const members=keywordTargets(item);
        const targets=action==='delete'||values?members:[members.find(target=>target.kind==='keyword_group')||members[0]];
        return {operations:targets.map(target=>({...target,action,values:target.kind==='keyword'&&entered.core!==undefined?{keyword:entered.core}:entered}))};
      }
      if(kind==='survey_core'&&action==='delete')return {operations:(item.survey_keyword_ids||[id]).map(target=>({kind,action,id:target,values:{}}))};
      return {operations:[{kind,action,...(action!=='create'?{id}:{}),values:entered}]};
    }});
  }
  function openRange({api,pageDocument,toast,detail,rows,platform}){
    const targets = new Map();
    for (const row of rows) {
      if (!row.survey_query_id) {
        const target = {platform: row.platform, query_id: row.range_query_id};
        targets.set(JSON.stringify(target), target);
      }
    }
    const selection = {survey_query_ids: [...new Set(rows.filter(row => row.survey_query_id).map(row => Number(row.survey_query_id)))]};
    if (targets.size) selection.range_targets = [...targets.values()];
    const first=rows[0]||{},ds=rows.length>0&&rows.every(row=>row.platform==='ds');
    const precision=ds||rows.every(row=>row.precision==='date')?'date':'timestamp',type=precision==='date'?'date':'datetime-local';
    return mount({api,pageDocument,toast,title:platform?`${surveyPlatforms.label(platform)} · 批量修改采集范围`:'修改采集范围',range:true,base:`/api/uic/scheduled-tasks/${encodeURIComponent(detail.schedule_id)}/survey-ranges`,fields:`<p>${platform?'该平台全部已选语句':'当前所选语句'}（${rows.length} 条）</p><div class="shared-range-fields">${field('start_time','开始（北京时间）',surveyRangeInput(first,'start_time',precision),type)}${field('end_time','结束（北京时间）',surveyRangeInput(first,'end_time',precision),type)}</div>`,readDraft:form=>{
      const start=form.elements.namedItem('start_time').value,end=form.elements.namedItem('end_time').value;
      return {...(platform?{platform,...selection}:selection),
        start_time:ds&&start?start+'T00:00:00+08:00':rangeValue(start,precision),
        end_time:ds&&end?shiftDate(end,1)+'T00:00:00+08:00':rangeValue(end,precision)};
    }});
  }
  function bindScheduled(host,detail,{api,toast,pageDocument}={}){
    const rows=(detail.next_run?.survey||[]).filter(row=>row.in_policy!==false);
    host.querySelectorAll('[data-shared-query-edit]').forEach(button=>button.onclick=()=>{const row=rows.find(r=>String(r.survey_query_id)===button.dataset.sharedQueryEdit);if(row&&detail.can_edit_survey)open({api,toast,pageDocument,kind:'survey_query',item:row});});
    host.querySelectorAll('[data-scheduled-survey-edit]').forEach(button=>button.onclick=()=>{
      if(!detail.can_edit_survey)return;
      const row=rows.find(r=>r.platform===button.dataset.queryPlatform&&r.survey_text_edit?.id===button.dataset.scheduledSurveyEdit);
      if(!row)return;
      const target=row.survey_text_edit, sharedImport=target.source==='imported';
      const url=sharedImport
        ? `/api/uic/institutions/${encodeURIComponent(detail.institution.institution_id)}/library-items/imported/${encodeURIComponent(target.id)}`
        : `/api/uic/scheduled-tasks/${encodeURIComponent(detail.schedule_id)}/survey-text/${encodeURIComponent(target.id)}`;
      mount({api,toast,pageDocument,title:'编辑测绘语句',base:url,direct:true,scheduleId:detail.schedule_id,
        notice:sharedImport?'保存到机构词库，引用此语句的任务会读取更新后的内容。':'修改仅应用于此定时任务的后续轮次。',
        fields:field('query','完整测绘语句',row.query),readDraft:form=>({query:form.elements.namedItem('query').value,revision:target.revision})});
    });
    host.querySelectorAll('[data-shared-range-edit]').forEach(button=>button.onclick=event=>{event.preventDefault();event.stopPropagation();if(button.disabled)return;const platform=button.dataset.rangePlatform;const selected=platform?rows.filter(r=>r.platform===platform):rows.filter(r=>String(r.survey_query_id||r.range_query_id)===button.dataset.sharedRangeEdit&&(!button.dataset.queryPlatform||r.platform===button.dataset.queryPlatform));if(detail.can_edit_survey&&selected.length)openRange({api,toast,pageDocument,detail,rows:selected,platform});});
  }
  function sourceBadge(code){return `<span class="shared-source-badge" title="测绘候选来源：${escape(code)}" aria-label="测绘候选来源 ${escape(code)}">${escape(code)}</span>`;}
  function sourceLegend(){return '<details class="shared-source-legend"><summary>字段标记说明</summary><p>T：名称、简称和别名生成 Title 候选；B：电话、邮箱生成 Body 候选；D：官网生成 Domain 候选并用于域名排除清单；icon / FOFA icon：原始 favicon 指纹候选。标记仅说明来源，不会自动保存关键词或创建任务。</p></details>';}
  return {generation:()=>revision,subscribe,publish,canWrite,createSession,setEnabled,beijingInput,rangeValue,surveyRangeInput,rangeSummary,reconcileSelection,open,openRange,bindScheduled,sourceBadge,sourceLegend};
});
