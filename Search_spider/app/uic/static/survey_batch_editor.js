(function(root) {
  'use strict';
  const wizard = root.UICSurveyQueryWizard;
  const fields = {
    hunter:{title:'web.title',body:'web.body',domain:'domain',icon:'web.icon'},
    fofa:{title:'title',body:'body',domain:'domain',fofa_icon:'icon_hash'},
    quake:{title:'title',body:'body',domain:'domain',icon:'favicon'},
    urlscan:{title:'page.title',domain:'page.domain',icon:'hash'},
    community_search:{title:'title',body:'body',domain:'domain',icon:'icon_hash'},
    es:{title:'phrase',es_keyword:'phrase'},
  };
  const labels = {title:'Title',body:'Body',domain:'Domain',icon:'Icon',fofa_icon:'FOFA Icon',
    es_keyword:'ES 原词',official_domains:'官网域名（排除）',official_icp_names:'备案主体（排除）'};
  const unique = values => [...new Set(values)];
  const searchKey = value => String(value||'').normalize('NFKC').trim().toLowerCase();
  const lines = text => unique(text.split(/\r?\n/).map(s=>s.trim()).filter(Boolean));
  const refKey = ref => JSON.stringify([ref.keyword_key,ref.role_key,ref.as_type]);
  const platformLabel = platform => wizard.platforms.label(platform);
  const typeLabel = field => labels[field] || field;
  const fieldTypes = types => types.filter(type=>type!=='es_keyword');
  const preferenceKey = institutionId => 'uic.survey.batch.preferences.v1.'+institutionId;
  const skippedDuplicate = row => row.status === 'duplicate_in_batch' || row.status === 'existing_imported' ||
    (row.platform==='ds' && row.status==='existing');

  function preferredSelection(options, institutionId) {
    const defaults=wizard.defaultGenerationSelection(options);
    let prefs={};
    try{prefs=JSON.parse(root.localStorage.getItem(preferenceKey(institutionId))||'{}')||{};}catch{}
    return {...defaults,generation_mode:prefs.mode==='combined'?'combined':'separate',
      exclude_domains:unique([...defaults.exclude_domains.filter(value=>!(prefs.omitDomains||[]).includes(value)),...(prefs.extraDomains||[])]),
      official_icp_names:prefs.icp||defaults.official_icp_names};
  }

  async function previewDefaultQueries({api,institutionId,platforms,isCurrent}) {
    const path='/api/uic/institutions/'+encodeURIComponent(institutionId)+'/survey-query-generation';
    const {options}=await api(path+'/options');
    if(!isCurrent())return [];
    const selection=preferredSelection(options,institutionId);
    selection.platforms=platforms.filter(platform=>selection.platforms.includes(platform));
    if(!selection.platforms.length)return [];
    if(selection.candidate_ids)selection.editor_inputs={references:[]};
    const {preview}=await api(path+'/preview',{method:'POST',body:{selection}});
    return preview.candidates||[];
  }

  function open({api,pageDocument:doc,toast=()=>{},institutions,selectedInstitutionIds,allowedPlatforms,initialPlatform,
    onDraftQueries,onCreated,onCreatedBatch,onCreatedOnly,onSaved=()=>{},standalone=false,isCurrent=()=>true,conditionHelpers}) {
    const allowed = unique(allowedPlatforms || [...wizard.autoPlatforms(),'ds']).filter(p=>fields[p]||p==='ds');
    if (!allowed.length) return toast('请先选择任务的测绘平台',true);
    const selected = new Set((selectedInstitutionIds||[]).map(String));
    const choices = institutions.filter(org=>selected.has(String(org.institution_id)));
    let institution = choices.length===1 ? String(choices[0].institution_id) : '';
    let platform = allowed.includes(initialPlatform) ? initialPlatform : allowed.length===1 ? allowed[0] : '';
    let draft = wizard.createBatchDraft(allowed);
    let dsText='', domainMode=false, dsOptions=null;
    const dsSources=new Map();
    const expressions=()=>platform==='ds'&&!domainMode;
    let dsRows=[];
    const mixedDs=()=>!platform&&allowed.includes('ds');
    const isDomain=row=>row.platform==='ds'&&row.ds_input_type!=='expression';
    const currentText=()=>expressions()?dsText:draft.text(platform,lines(dsText));
    let options, loader, words, wordRequest, selection, refs=[], latest=new Map(), previewRequest, revision=0;
    let dirty=false, saving=false, generating=false, generationId=0, previewId=0;
    const claimed=new Set(),pending=new Set();
    const make = (tag, cls, text) => {
      const el=doc.createElement(tag);
      if(cls)el.className=cls;
      if(text!=null)el.textContent=text;
      return el;
    };
    const box=(cls,...children)=>{const el=make('div',cls);el.append(...children);return el;};
    const button=(label,run,style='secondary')=>{
      const el=make('button','button '+style,label);el.type='button';
      el.onclick=()=>{if(isCurrent()&&modal.el.open)return run();};return el;
    };
    const select=(name,entries,value)=>{
      const el=make('select','select');el.setAttribute('aria-label',name);
      for(const [key,label] of entries){const option=make('option','',label);option.value=key;el.append(option);}
      el.value=value;return el;
    };
    const field=(label,control)=>{const el=make('label','field');el.append(make('span','',label),control);return el;};
    const errorBox=()=>{const el=make('p','task-row-error');el.setAttribute('role','alert');return el;};
    const textBox=(name,rows=2)=>{
      const el=make('textarea','textarea');el.rows=rows;el.spellcheck=false;el.setAttribute('aria-label',name);return el;
    };
    const newDialog=(title,parent)=>{
      const el=make('dialog','dialog configuration-authoring-dialog survey-batch-dialog');
      const card=make('div','dialog-card survey-wizard-card');
      const heading=make('h3','',title), body=make('div','survey-editor-body'), foot=make('div','button-row dialog-actions');
      card.append(heading,body,foot);el.setAttribute('aria-label',title);el.append(card);doc.body.append(el);
      el.addEventListener('close',()=>el.remove(),{once:true});
      if(parent) parent.addEventListener('close',()=>{if(el.open)el.close();},{once:true});
      return {el,body,foot,show:()=>el.showModal(),close:()=>el.close()};
    };
    const modal=newDialog('新增测绘语句');
    const live=()=>modal.el.open&&isCurrent();
    const inputScope=()=>platform?[platform]:allowed;
    const scope=()=>inputScope().filter(source=>fields[source]);
    const scopedRows=(sources=inputScope())=>{
      const rows=expressions()?[]:draft.rows().filter(row=>sources.includes(row.platform));
      if(expressions()||mixedDs())rows.push(...dsRows.map(row=>({...row,ds_input_type:'expression',
        validate_syntax:true,ds_sources:dsSources.get(row.query)?.hosts})));
      return rows;
    };
    const scopedPending=()=>scope().filter(source=>pending.has(source));
    const base=()=>'/api/uic/institutions/'+encodeURIComponent(institution);
    const targets=()=>unique(scope().flatMap(p=>Object.keys(fields[p])));
    const labelFor=org=>org.org_name||org.name||org.institution_name||org.institution_id;
    const orgSelect=select('目标机构',choices.length===1?[[institution,labelFor(choices[0])]]:
      [['','请选择目标机构'],...choices.map(org=>[String(org.institution_id),labelFor(org)])],institution);
    const picker=select('录入平台',allowed.length===1?[[allowed[0],platformLabel(allowed[0])]]:
      [['',standalone?'全部平台（按标题分组）':'全部已选平台（按标题分组）'],...allowed.map(p=>[p,platformLabel(p)])],platform);
    const input=textBox('完整测绘语句',9),hint=make('p','hint'),status=make('div','hint'),err=errorBox();
    let disabledWarning=null;
    function fail(node,error){
      if(!live())return;
      node.textContent=error?.message||String(error);
      if(node===err)disabledWarning=error?.code==='INSTITUTION_DISABLED'?{text:node.textContent}:null;
    }
    function clearDisabledWarning(){
      if(disabledWarning?.text===err.textContent)err.textContent='';
      disabledWarning=null;
    }
    async function refreshDisabledWarning(){
      const warning=disabledWarning,target=institution;
      if(!live()||!warning||warning.text!==err.textContent)return;
      try{
        const {institution:current}=await api(base(),{cache:'no-store'});
        if(live()&&institution===target&&disabledWarning===warning&&current?.enabled===true)clearDisabledWarning();
      }catch{/* Keep the server's last validation message until status can be read. */}
    }
    const unsubscribeStatus=root.UICSharedConfiguration?.subscribe(Symbol(),({institutionStatus}={})=>{
      if(live()&&institutionStatus?.institutionId===institution&&institutionStatus.enabled)clearDisabledWarning();
    });
    const onVisible=()=>{if(!doc.hidden)void refreshDisabledWarning();};
    doc.addEventListener?.('visibilitychange',onVisible);
    modal.el.addEventListener('close',()=>{
      unsubscribeStatus?.();doc.removeEventListener?.('visibilitychange',onVisible);
    },{once:true});
    input.classList.add('survey-batch-input');input.dataset.batchText='';
    status.setAttribute('aria-live','polite');
    const details=make('details','survey-batch-help'),tools=make('details','survey-batch-help');
    const examples=make('details','survey-batch-help');
    const examplesTitle=make('summary',''),examplesText=make('pre','');
    examples.append(examplesTitle,examplesText);
    const mode=select('组合方式',[['separate','同类型拼接'],['combined','跨类型拼接']],'separate');
    const domains=textBox('排除官网域名'),icp=textBox('排除备案主体'),example=make('div','survey-editor-preview');
    const modeField=field('组合方式',mode), domainField=field('排除官网域名（每行一个）',domains);
    const icpField=field('排除备案主体（每行一个）',icp), rulesHint=make('p','hint');
    let debounce;
    function capture(){
      if(expressions()){
        dsText=input.value;
        dsRows=wizard.parseBatchQueryLines(dsText,'ds');
      }else if(mixedDs()){
        // Preserve explicit DS entries across platform switches. Bare hosts use the legacy domain path.
        const known=new Set(lines(dsText));
        dsRows=draft.capture(input.value,'',q=>known.has(q)||(!/^https?:\/\//i.test(q)&&
          (/[=()<>!&|\s"]/.test(q)||/^(domain(?:_body)?|label[1-6]|label_other|tld)\*?:/i.test(q))));
        dsText=dsRows.map(row=>row.query).join('\n');
      }else draft.capture(input.value,platform);
    }
    function instructions(){
      const current=scope(),onlyEs=current.every(p=>p==='es'),onlyDs=!current.length;
      hint.textContent=onlyDs?'每行一个官方域名，保存到机构公共信息。':
        (platform==='es'?'每行一个 ES 关键词或一条完整查询。':platform?
          '每行填写一条完整的 '+platformLabel(platform)+' 语句。':'平台名称单独一行，下一行开始填写该平台的内容。')+
        (!platform&&allowed.includes('ds')?' DS 每行一条搜索语句，自动生成只使用 domain=核心词。单独填写的完整域名会保存到机构资料。':'')+' 空行只用于分隔。';
      input.setAttribute('aria-label',onlyDs?'官方域名（每行一个）':'完整测绘语句');
      entryHeading.textContent=onlyDs?'官方域名':'完整测绘语句';
      input.placeholder=onlyDs?'www.example.com\napi.example.com':platform==='es'?'每行一个 ES 关键词或一条完整查询':platform?'每行一条完整语句':wizard.batchExamples(inputScope());
      for(const control of generationActions)control.hidden=onlyDs;
      details.hidden=tools.hidden=onlyDs;
      reviewDomains.hidden=toggleDs.hidden=!onlyDs;
      chooseDs.hidden=!(expressions()||mixedDs());
      toggleDs.textContent=expressions()?'录入官方域名':'返回搜索语句';
      dsList.hidden=true;dsNote.textContent='';
      if(expressions()){
        generateButton.hidden=false;
        hint.textContent='每行一条 DS 搜索语句。自动生成默认从全部官方域名提取核心词，只生成 domain=核心词。保存语句不会更改官方域名。';
        input.placeholder='domain=example';
        input.setAttribute('aria-label','完整测绘语句');
        entryHeading.textContent='DS 搜索语句';
      }
      examples.hidden=Boolean(platform);
      examplesTitle.textContent='查看 '+inputScope().length+' 个平台的输入示例';
      examplesText.textContent=platform?'':input.placeholder;
      modeField.hidden=domainField.hidden=excludeButton.hidden=onlyEs;
      icpField.hidden=!current.some(p=>['hunter','community_search'].includes(p));
      rulesHint.textContent=onlyEs?'ES 每个短语单独生成一条。':mode.value==='combined'?
        'Title、Body 和适用的图标可跨类型拼接，Domain 独立生成。各平台按已配置的语法限制拆分。':
        '同类型关键词用 OR 拼接。各平台按已配置的连接符和长度限制拆分。';
    }
    function count(){
      try{capture();const rows=scopedRows();status.textContent=rows.length?inputScope().map(p=>[p,rows.filter(r=>r.platform===p).length])
        .filter(([,n])=>n).map(([p,n])=>platformLabel(p)+' '+n+' 条').join(' · '):'0 条待确认';
        const hasDomains=rows.some(isDomain);
        const onlyDomains=rows.length?rows.every(isDomain):platform==='ds'&&!expressions();
        saveOnly.textContent=onlyDomains?'保存官方域名':hasDomains?'保存到机构资料和测绘语句库':standalone?'确认保存到机构库':'仅保存到机构库';
        saveOnly.classList.toggle('secondary',!standalone&&!onlyDomains);
        if(join)join.hidden=onlyDomains||expressions();
        if(draftOnly){
          draftOnly.hidden=onlyDomains||expressions();
          draftOnly.textContent=hasDomains?'保存 DS 域名并加入本次任务草稿':'仅加入本次任务草稿';
        }
        if(saveHint)saveHint.textContent=expressions()?'保存后，选择了 DS 的任务会读取机构语句库。':onlyDomains?'DS 域名保存到机构公共信息。':hasDomains?'DS 域名保存到机构公共信息。选择「保存 DS 域名并加入本次任务草稿」时，其他平台语句仅用于本次任务。':
          '两种加入方式都需要在任务页保存任务。保存到机构库会立即生效，语句可供后续任务复用。';
        err.textContent='';}
      catch(error){status.textContent='';fail(err,error);}
    }
    function checkInstitution(){if(!institution)throw Error('请选择目标机构');}
    async function loadOptions(){
      checkInstitution();
      if(options)return options;
      if(!loader){
        const target=institution,path=base()+'/survey-query-generation/options';
        const loading=api(path).then(response=>{
          if(!live()||institution!==target||loader!==loading)throw Error('当前机构已变化');
          const old=selection,fresh=preferredSelection(response.options,target);
          const previousIds=new Set(old?.availableIds||[]);
          options=response.options;
          const all=Object.values(options.keywords||{}).flat().filter(c=>c.can_select&&c.candidate_id);
          const ids=all.map(c=>c.candidate_id);
          selection={...fresh,availableIds:ids,candidate_ids:old?
            unique([...old.candidate_ids.filter(id=>ids.includes(id)),...fresh.candidate_ids.filter(id=>!previousIds.has(id))]):fresh.candidate_ids||[]};
          if(!old){
            mode.value=fresh.generation_mode;
            domains.value=fresh.exclude_domains.join('\n');
            icp.value=fresh.official_icp_names.join('\n');
          }
          instructions();return options;
        }).finally(()=>{if(loader===loading)loader=null;});
        loader=loading;
      }
      return loader;
    }
    async function loadWords(){
      checkInstitution();
      if(words)return words;
      if(!wordRequest){
        const id=institution;
        const promise=(async()=>{
          const rows=[],descriptions=new Map(),pageSize=200;
          for(let page=1;;page++){
            const response=await api(base()+'/keyword-library?page='+page+'&page_size='+pageSize);
            if(!live()||institution!==id||wordRequest!==promise)throw Error('当前机构已变化');
            if(page===1){
              for(const type of response.field_types||[]){
                descriptions.set(type.code,wizard.platforms.describeKeywordField(type.label,type.platform_fields));
              }
            }
            rows.push(...(response.items||[]));
            if(!response.items?.length||rows.length>=Number(response.total??rows.length))break;
          }
          words={items:rows,descriptions};return words;
        })().finally(()=>{if(wordRequest===promise)wordRequest=null;});
        wordRequest=promise;
      }
      return wordRequest;
    }
    function buildSelection(platforms){
      return {candidate_ids:selection.candidate_ids,source_fingerprint:selection.source_fingerprint,platforms,
        generation_mode:mode.value,exclude_domains:lines(domains.value),official_icp_names:lines(icp.value),
        editor_inputs:{references:refs.filter(r=>r.active!==false).map(({keyword_key,role_key,revision,as_type})=>
          ({keyword_key,role_key,revision,as_type}))}};
    }
    async function results(platforms){
      await loadOptions();
      const body={selection:buildSelection(platforms)},key=JSON.stringify(body);
      if(previewRequest?.key===key)return previewRequest.promise;
      const promise=api(base()+'/survey-query-generation/preview',{method:'POST',body})
        .then(r=>r.preview.candidates||[]).catch(error=>{if(previewRequest?.promise===promise)previewRequest=null;throw error;});
      previewRequest={key,promise};return promise;
    }
    async function showExample(){
      if(!details.open||!live()||!scope().length)return;
      const token=++previewId;example.textContent='正在预览…';
      try{
        const ps=scope(),candidates=await results(ps);
        if(token!==previewId||!details.open||!live())return;
        example.replaceChildren();
        for(const p of ps){
          const queries=unique(candidates.filter(row=>row.platform===p).map(row=>row.query)),section=make('section','');
          section.append(make('strong','',platformLabel(p)+' · '+queries.length+' 条'));
          for(const query of queries)section.append(make('pre','survey-query-text',query));
          example.append(section);
        }
      }catch(error){if(token===previewId&&details.open)fail(example,error);}
    }
    async function generate(ps=scope(),includeDs=false){
      ps=ps.filter(source=>fields[source]);
      if(!ps.length&&!includeDs)return;
      const token=++generationId,version=revision;generating=true;generateButton.disabled=true;err.textContent='';
      try{
        capture();
        const [candidates,groups]=await Promise.all([ps.length?results(ps):[],includeDs?loadDs():null]);
        if(!live()||token!==generationId||version!==revision)return;
        capture();
        const added=draft.reconcile(ps,candidates)+(groups?applyDs(groups):0);
        for(const p of ps){claimed.add(p);pending.delete(p);latest.set(p,candidates.filter(row=>row.platform===p));}
        dirty=true;input.value=currentText();count();
        status.textContent+=' · 本次追加 '+added+' 条';
      }catch(error){if(token===generationId)fail(err,error);}
      finally{if(token===generationId){generating=false;generateButton.disabled=false;}}
    }
    function changed(){
      dirty=true;revision++;previewRequest=null;clearTimeout(debounce);
      for(const source of claimed)pending.add(source);
      debounce=setTimeout(()=>{
        if(!live())return;
        void showExample();
        const targets=scopedPending();
        if(targets.length)void generate(targets);
      },200);
    }
    const dsNote=make('p','hint'),dsList=make('div','button-row');
    const toggleDs=button('录入官方域名',()=>{
      capture();domainMode=!domainMode;generationId++;generating=false;generateButton.disabled=false;
      input.value=currentText();instructions();count();
    });
    const chooseDs=button('选择官方域名',async()=>{
      if(!dsList.hidden){dsList.hidden=true;return;}
      try{err.textContent='';if(await loadDs())dsList.hidden=false;}catch(error){fail(err,error);}
    });
    async function loadDs(){
      checkInstitution();
      if(dsOptions)return dsOptions;
      const id=institution,version=generationId;
      const data=await api(base()+'/profile/official-domains?generate=1');
      if(!live()||id!==institution||version!==generationId||!(expressions()||mixedDs()))return;
      if(dsOptions)return dsOptions;
      dsList.replaceChildren();
      for(const host of data.domains||[]){
        const label=make('label',''),check=make('input','');
        check.type='checkbox';check.checked=true;check.value=host;
        label.append(check,' '+host);dsList.append(label);
      }
      dsOptions=data.generation||[];
      if(!dsOptions.length)dsList.textContent='暂无官方域名，可直接粘贴搜索语句。';
      return dsOptions;
    }
    function applyDs(groups){
      const hosts=new Set([...dsList.querySelectorAll('input:checked')].map(c=>c.value));
      const lines=dsText.split(/\r?\n/).filter(v=>!dsSources.has(v.trim()));
      const seen=new Set(lines.map(v=>v.trim())),warnings=[];
      const fresh=new Map();
      for(const group of groups){
        const selected=group.domains.filter(host=>hosts.has(host));if(!selected.length)continue;
        for(const item of group.items){
          if(!seen.has(item.query)){
            lines.push(item.query);seen.add(item.query);
            fresh.set(item.query,{label:item.label+' · '+selected.join('、'),hosts:selected});
          }
        }
        warnings.push(...group.errors.map(error=>group.term+' · '+error));
      }
      dsSources.clear();fresh.forEach((info,q)=>dsSources.set(q,info));
      dsText=lines.join('\n').trim();
      dsNote.textContent=[fresh.size?'DS 已生成 '+fresh.size+' 条，点击预览校验查看来源。':'本次无可生成的 DS 语句，可手动录入。',...warnings].join(' ');
      return fresh.size;
    }
    const generateButton=button('自动生成',()=>generate(scope(),expressions()||mixedDs()));
    function cancel(){
      if(saving)return;
      if(dirty&&typeof root.confirm==='function'&&!root.confirm('放弃尚未保存的测绘语句？'))return;
      modal.close();
    }
    async function remember(){
      try{
        await loadOptions();
        const selected=new Set(selection.candidate_ids),changes=Object.values(options.keywords||{}).flat()
          .filter(c=>c.can_select&&Boolean(c.selected)!==selected.has(c.candidate_id))
          .map(c=>({candidate_id:c.candidate_id,excluded:!selected.has(c.candidate_id)}));
        if(changes.length){
          const response=await api(base()+'/survey-query-generation/decisions',{method:'PUT',
            body:{changes,source_fingerprint:selection.source_fingerprint}});
          if(!live())return;options=response.options;selection.source_fingerprint=options.source_fingerprint;
        }
        const profileDomains=wizard.defaultGenerationSelection(options).exclude_domains, exclusions=lines(domains.value);
        root.localStorage.setItem(preferenceKey(institution),JSON.stringify({mode:mode.value,
          omitDomains:profileDomains.filter(v=>!exclusions.includes(v)),
          extraDomains:exclusions.filter(v=>!profileDomains.includes(v)),icp:lines(icp.value)}));
        toast('已记住生成用词选择，组合与排除设置已保存到当前浏览器');
      }catch(error){fail(err,error);}
    }
    const excludeButton=button('引用排除关键词',()=>pickReference(icpField.hidden?['official_domains']:['official_domains','official_icp_names'],chosen=>{
        for(const r of chosen){const target=r.as_type==='official_domains'?domains:icp;
          target.value=unique([...lines(target.value),r.text]).join('\n');}
        addRefs(chosen);
      }));
    details.append(make('summary','','组合与排除'),modeField,rulesHint,box('grid-2',domainField,icpField),
      excludeButton,box('config-title',make('h4','','生成预览'),button('记住当前选择',remember,'secondary small')),example);
    details.ontoggle=showExample;
    mode.onchange=()=>{instructions();changed();};domains.oninput=icp.oninput=changed;
    input.oninput=()=>{dirty=true;count();};
    picker.onchange=()=>{
      try{capture();}catch(error){picker.value=platform;fail(err,error);return;}
      platform=picker.value;domainMode=false;revision++;generationId++;previewId++;
      generating=false;generateButton.disabled=false;
      input.value=currentText();instructions();count();void showExample();
    };
    orgSelect.onchange=()=>{
      if(saving||(dirty&&!root.confirm('更换机构会清空本次输入，继续吗？'))){orgSelect.value=institution;return;}
      institution=orgSelect.value;options=selection=words=wordRequest=loader=previewRequest=null;refs=[];latest.clear();claimed.clear();pending.clear();
      revision++;generationId++;generating=dirty=false;generateButton.disabled=false;
      dsOptions=null;dsSources.clear();dsText='';dsRows=[];dsList.hidden=true;dsList.replaceChildren();dsNote.textContent='';
      draft=wizard.createBatchDraft(allowed);input.value=domains.value=icp.value='';count();void showExample();
    };
    const generationActions=[generateButton,button('引用其他关键词',()=>pickReference(targets(),addRefs)),
      button('查看参与生成的关键词',showUsed)];
    const reviewDomains=button('预览校验',reviewBatch);
    const actions=box('button-row',...generationActions,chooseDs,reviewDomains,toggleDs),entryHeading=make('h4','','完整测绘语句');
    tools.append(make('summary','','更多生成工具'),box('button-row',button('条件拼装',openConditions),
      button('预览校验',reviewBatch)));
    modal.body.append(choices.length===1?make('p','hint',(standalone?'机构词库 · ':'当前任务 · ')+labelFor(choices[0])):
      field('目标机构',orgSelect),field('测绘平台',picker),box('config-title',entryHeading,actions),
      hint,dsList,input,dsNote,status,err,examples,details,tools);
    modal.foot.append(button('取消',cancel));
    const saveOnly=button('',()=>save('create-only'),standalone?'':'secondary');
    const join=standalone?null:button(onDraftQueries?'保存到机构库并加入草稿':'保存到机构库并加入',()=>save('join-task'),onDraftQueries?'secondary':'');
    const draftOnly=onDraftQueries?button('仅加入本次任务草稿',()=>save('draft'),''):null;
    const saveHint=onDraftQueries?make('p','hint survey-batch-save-hint'):null;
    modal.foot.append(saveOnly);
    if(join)modal.foot.append(join);
    if(draftOnly){
      modal.foot.prepend(saveHint);
      modal.foot.append(draftOnly);
    }
    modal.el.addEventListener('cancel',e=>{e.preventDefault();cancel();});
    modal.el.addEventListener('close',()=>{clearTimeout(debounce);revision++;previewId++;generationId++;});
    instructions();count();modal.show();

    function addRefs(chosen){
      const map=new Map(refs.map(ref=>[refKey(ref),ref]));
      for(const ref of chosen)map.set(refKey(ref),ref);
      refs=[...map.values()];changed();
    }
    function normalizeRows(sources){
      checkInstitution();capture();const rows=scopedRows(sources);
      if(!rows.length)throw Error(platform==='ds'&&!expressions()?'请先填写至少一个官方域名':'请先填写或生成至少一条完整测绘语句');
      if(rows.length>500)throw Error('每批最多 500 条完整语句');
      return rows;
    }
    async function batchPreview(rows){
      const {preview}=await api(base()+'/survey-query-batch/preview',{method:'POST',body:{queries:rows}});
      return preview;
    }
    async function save(mode){
      if(saving)return;
      if(generating){err.textContent='请等生成结束后核对语句。';return;}
      const pendingSources=scopedPending();
      if(pendingSources.length){await generate(pendingSources);if(!scopedPending().length)err.textContent='生成结果已更新，请核对后再次确认。';return;}
      clearDisabledWarning();
      const sources=inputScope();
      let savedDomains=false;
      try{
        const rows=normalizeRows(sources);saving=true;modal.body.inert=modal.foot.inert=true;
        const preview=await batchPreview(rows);
        if(!live())return;
        const invalid=preview.items.find(row=>row.status==='error');
        if(invalid)throw Error(platformLabel(invalid.platform)+' 第 '+invalid.line_number+' 行 · '+invalid.errors.join('、'));
        if(mode!=='draft'&&newDsCount(preview)&&!root.confirm(impactText(preview)+'\n确认保存到机构语句库？'))return;
        if(mode==='draft'){
          const domains=preview.items.filter(row=>isDomain(row)&&row.status!=='duplicate_in_batch');
          if(domains.length){
            await api(base()+'/profile/official-domains',{method:'PATCH',body:{action:'add',
              values:domains.map(row=>row.query),expected_version:preview.ds_profile_version}});
            savedDomains=true;dsOptions=null;dsList.replaceChildren();dsList.hidden=true;
            if(!live())return;
            const refreshed=await onSaved({kind:'official_domains',targetInstitutionId:institution});
            const refreshError=(refreshed?.refresh_errors||[refreshed?.refresh_error]).filter(Boolean).join('、');
            if(refreshError)throw Error(refreshError);
            if(!live())return;
          }
          const items=preview.items.filter(row=>!isDomain(row)&&!skippedDuplicate(row)).map(({platform,query,generated_from})=>({platform,query,
            ...(platform==='es'&&generated_from?.es_query_param==='phrase'?{es_query_param:'phrase'}:{})}));
          await onDraftQueries({items,targetInstitutionId:institution});
          const message=items.length?'已将 '+items.length+' 条完整语句加入本次任务草稿':'语句已在机构库，已跳过重复项';
          if(live())toast((savedDomains?'DS 官方域名已保存到机构资料；':'')+message);
        }else{
          const {result}=await api(base()+'/survey-query-batch/commit',{method:'POST',
            body:{queries:rows,preview_fingerprint:preview.preview_fingerprint,submit_mode:mode}});
          if(!live())return;
          let refreshMessage='';
          try{
            if(mode==='join-task'&&result.task_items?.length)await wizard.joinTaskItems({items:result.task_items,onCreated,onCreatedBatch,institutionId:institution});
            if(mode!=='join-task'&&result.created?.length){
              await onCreatedOnly?.({items:result.created||[],targetInstitutionId:institution});
            }
            if(mode!=='join-task'||result.official_domains){
              const refreshed=await onSaved({kind:result.official_domains?'official_domains':'survey',targetInstitutionId:institution});
              refreshMessage=(refreshed?.refresh_errors||[refreshed?.refresh_error]).filter(Boolean).join('、');
            }
          }catch(error){refreshMessage=error.message||'页面更新失败';}
          if(mode==='join-task'&&refreshMessage){
            err.textContent='测绘语句已保存到机构库，加入任务未完成。请重试 · '+refreshMessage;
            return;
          }
          const surveyMessage=rows.some(row=>row.platform!=='ds'||row.ds_input_type)?'机构库新增 '+(result.summary?.created_count||0)+' 条，复用 '+(result.summary?.reused_count||0)+' 条'+
            (result.summary?.skipped_count?'，跳过重复 '+result.summary.skipped_count+' 条':''):'';
          if(result.official_domains){dsOptions=null;dsList.replaceChildren();dsList.hidden=true;}
          const dsMessage=result.official_domains?'机构官方域名新增 '+result.official_domains.created_count+' 个，跳过重复 '+result.official_domains.skipped_count+' 个':'';
          if(live())toast([surveyMessage,dsMessage,expressions()&&!preview.summary.ds_schedules?.length?'尚无 DS 定时任务':''].filter(Boolean).join('；')+
            (refreshMessage?'。刷新未完成 · '+refreshMessage:mode==='join-task'&&result.task_items?.length?'，已加入任务':''),Boolean(refreshMessage));
        }
        for(const source of sources){
          claimed.delete(source);pending.delete(source);latest.delete(source);
          if(source==='ds'&&!domainMode){dsText='';dsRows=[];dsSources.clear();}
          if(!expressions())draft.capture('',source);
        }
        dirty=Boolean(dsText.trim())||draft.rows().length>0;
        if(live()&&dirty){
          input.value=currentText();count();
          status.textContent+=' · 其他平台草稿已保留';
        }else if(live())modal.close();
      }catch(error){
        if(savedDomains)err.textContent='DS 官方域名已保存，请重试加入草稿 · '+error.message;
        else fail(err,error);
        if(error?.code==='INSTITUTION_DISABLED')void refreshDisabledWarning();
      }
      finally{saving=false;modal.body.inert=modal.foot.inert=false;}
    }

    function table(headers,rows){
      const t=make('table','table'),head=t.createTHead().insertRow(),body=t.createTBody();
      for(const label of headers)head.append(make('th','',label));
      for(const cells of rows){
        const row=body.insertRow();
        for(const value of cells){const cell=row.insertCell();cell.append(value??'');}
      }
      return box('configuration-library-table-wrap',t);
    }
    const searchInput=name=>{const el=make('input','input');el.type='search';el.placeholder=name;el.setAttribute('aria-label',name);return el;};
    function filters(options,caption){return [['',caption],...options];}
    function pagination(items,page,refresh){
      const pages=Math.max(1,Math.ceil(items.length/20)), index=Math.max(1,Math.min(page,pages));
      const prev=button('上一页',()=>refresh(index-1),'secondary small'),next=button('下一页',()=>refresh(index+1),'secondary small');
      prev.disabled=index===1;next.disabled=index===pages;
      return {rows:items.slice((index-1)*20,index*20),el:box('button-row',prev,make('span','hint',
        '第 '+index+' / '+pages+' 页 · '+items.length+' 项'),next)};
    }
    async function pickReference(types,apply,parent=modal.el){
      try{checkInstitution();}catch(error){fail(err,error);return;}
      const m=newDialog('引用其他关键词',parent),message=errorBox(),body=make('div','');
      const choices=fieldTypes(types);
      const search=searchInput('搜索机构关键词'),target=select('本次用途',choices.map(t=>[t,typeLabel(t)]),choices[0]);
      target.disabled=choices.length===1;
      const selected=new Map(),moduleFilter=select('来源模块',[['','全部模块']],''),
        roleFilter=select('来源类型',[['','全部类型']],'');
      const selectAll=make('input',''),selectedCount=make('span','hint','已选 0 条');
      selectAll.type='checkbox';selectAll.disabled=true;selectedCount.setAttribute('aria-live','polite');
      const selectLabel=make('label','keyword-reference-select-all');selectLabel.append(selectAll,'全选当前筛选结果');
      const confirm=button('引用到本次输入',()=>{
        if(!selected.size){message.textContent='请先选择关键词';return;}
        apply([...selected.values()].map(({word,role})=>({keyword_key:word.keyword_key,role_key:role.role_key,
          revision:word.revision,as_type:target.value,text:word.core_text,active:true})));
        m.close();
      },'');
      m.body.append(field('本次用途',target),box('grid-3',search,moduleFilter,roleFilter),selectLabel,body,message);
      m.foot.append(selectedCount,button('取消',m.close),confirm);m.show();confirm.disabled=true;body.textContent='正在读取机构词库…';
      try{
        const {items,descriptions}=await loadWords();
        if(!m.el.open||!live())return;
        const all=items.flatMap(word=>word.roles.filter(role=>role.enabled!==false).map(role=>({word,role})));
        const describe=role=>descriptions.get(role.field_type)||
          {label:role.field_type_label||typeLabel(role.field_type),fields:[]};
        function addFilters(el,pairs){for(const [key,label] of new Map(pairs))el.add(new Option(label,key));}
        addFilters(moduleFilter,all.map(({role})=>[role.module_code||'__unassigned__',role.module_name||'未归属模块']));
        addFilters(roleFilter,all.map(({role})=>[role.field_type,describe(role).label]));
        const keyFor=({word,role})=>JSON.stringify([word.keyword_key,role.role_key]);
        function setSelected(row,include){
          const key=keyFor(row);
          if(include)selected.set(key,row);else selected.delete(key);
        }
        function draw(page=1){
          const q=searchKey(search.value);
          const filtered=all.filter(({word,role})=>(!moduleFilter.value||moduleFilter.value===(role.module_code||'__unassigned__'))&&
            (!roleFilter.value||roleFilter.value===role.field_type)&&searchKey(word.core_text).includes(q));
          const shown=pagination(filtered,page,draw);
          const rows=shown.rows.map(row=>{
            const {word,role}=row;
            const usage=describe(role),type=make('span','',usage.label);
            if(usage.fields.length)type.title=usage.fields.map(field=>field.platformLabel+' '+field.field+
              (field.disabled?'（ReconFlow 已禁用）':'')).join('、');
            const check=make('input','');check.type='checkbox';check.checked=selected.has(keyFor(row));check.setAttribute('aria-label','引用 '+word.core_text+' '+usage.label);
            check.onchange=()=>{setSelected(row,check.checked);syncSelection();};
            return [check,word.core_text,role.module_name||'未归属模块',type];
          });
          function syncSelection(){
            const selectedMatches=filtered.filter(row=>selected.has(keyFor(row))).length;
            selectAll.disabled=!filtered.length;
            selectAll.checked=filtered.length>0&&selectedMatches===filtered.length;
            selectAll.indeterminate=selectedMatches>0&&selectedMatches<filtered.length;
            const overLimit=selected.size>500;
            selectedCount.textContent='已选 '+selected.size+' 条'+(overLimit?'，单次最多引用 500 条':'');
            confirm.disabled=!selected.size||overLimit;
          }
          selectAll.onchange=()=>{
            for(const row of filtered)setSelected(row,selectAll.checked);
            rows.forEach(([check],index)=>{check.checked=selected.has(keyFor(shown.rows[index]));});
            syncSelection();
          };
          body.replaceChildren(rows.length?table(['选择','关键词','模块','类型'],rows):make('p','hint','没有匹配的关键词。'),shown.el);
          syncSelection();
        }
        search.oninput=moduleFilter.onchange=roleFilter.onchange=()=>draw();draw();
      }catch(error){body.textContent='';fail(message,error);}
    }
    async function refreshSources(){
      options=words=loader=wordRequest=previewRequest=null;
      await Promise.all([loadOptions(),loadWords()]);
      const current=new Map(words.items.map(word=>[word.keyword_key,word]));
      refs=refs.filter(ref=>current.get(ref.keyword_key)?.roles.some(role=>role.role_key===ref.role_key))
        .map(ref=>({...ref,revision:current.get(ref.keyword_key).revision,text:current.get(ref.keyword_key).core_text}));
      changed();
    }
    async function showUsed(){
      try{checkInstitution();}catch(error){fail(err,error);return;}
      const m=newDialog('参与生成的关键词',modal.el),body=make('div',''),message=errorBox(),snapshot=make('details','survey-batch-help');
      const platformOptions=scope().map(p=>[p,platformLabel(p)]);
      const search=searchInput('搜索生成关键词'), pf=select('生成词平台',filters(platformOptions,'全部适用平台'),'');
      const types=fieldTypes(targets());
      const type=select('生成词类型',filters(types.map(t=>[t,typeLabel(t)]),'全部类型'),'');
      const more=button('引用其他关键词',()=>pickReference(targets(),chosen=>{addRefs(chosen);draw();},m.el));
      const add=button('新增关键词',()=>termForm(null),''),refresh=button('刷新来源',async()=>{
        try{await refreshSources();if(m.el.open)draw();}catch(error){fail(message,error);}
      });
      m.body.append(make('p','hint','当前录入范围为 '+platformOptions.map(([,label])=>label).join('、')+
        '。每行显示该关键词在此范围内的适用平台。'),
        box('config-title',box('button-row',more,add),pf),box('grid-2',search,type),
        make('p','hint','勾选项用于本次生成。编辑和删除会同步机构词库。'),body,snapshot,message);
      m.foot.append(refresh,button('返回输入框',m.close,''));body.textContent='正在读取生成用词…';m.show();
      function candidates(){
        const index=new Map((words?.items||[]).flatMap(word=>word.roles.filter(role=>role.module_code==='phishing_website')
          .map(role=>[JSON.stringify([role.field_type,searchKey(word.core_text)]),{word,role}])));
        const rows=[];
        for(const items of Object.values(options?.keywords||{})){
          for(const item of items){
            const field=item.field_type;
            if(!item.can_select||item.role!=='positive'||!targets().includes(field))continue;
            const ps=(item.platforms||[]).filter(p=>scope().includes(p));if(!ps.length)continue;
            const own=index.get(JSON.stringify([field,searchKey(item.value)]));
            rows.push({field,text:item.value,platforms:ps,id:item.candidate_id,own,
              checked:selection.candidate_ids.includes(item.candidate_id)});
          }
        }
        for(const ref of refs.filter(r=>targets().includes(r.as_type))){
          const ps=scope().filter(p=>fields[p][ref.as_type]);
          rows.push({field:ref.as_type,text:ref.text,platforms:ps,ref,checked:ref.active!==false});
        }
        return rows;
      }
      function draw(page=1){
        if(!m.el.open||!options||!words)return;
        message.textContent='';
        const rows=candidates().filter(r=>(!pf.value||r.platforms.includes(pf.value))&&
          (!type.value||r.field===type.value)&&searchKey(r.text).includes(searchKey(search.value)));
        const shown=pagination(rows,page,draw);
        const cells=shown.rows.map(r=>{
          const check=make('input','');check.type='checkbox';check.checked=r.checked;
          check.setAttribute('aria-label','参与生成 '+typeLabel(r.field)+' '+r.text);
          check.onchange=()=>{
            if(r.ref)r.ref.active=check.checked;
            else selection.candidate_ids=check.checked?unique([...selection.candidate_ids,r.id]):
              selection.candidate_ids.filter(id=>id!==r.id);
            changed();
          };
          const edit=button('编辑',()=>termForm(r),'secondary small');
          const remove=button(r.ref?'移除引用':'删除',()=>removeTerm(r),'secondary small');
          if(r.own?.role.can_write===false)edit.disabled=remove.disabled=true;
          const label=r.field==='es_keyword'?'—':typeLabel(r.field);
          return [check,r.text+(r.ref?'（本次引用）':''),label,r.platforms.map(platformLabel).join('、'),box('button-row',edit,remove)];
        });
        body.replaceChildren(cells.length?table(['参与','关键词','类型','适用平台','操作'],cells):make('p','hint','没有匹配的生成关键词。'),shown.el);
        snapshot.replaceChildren(make('summary','','最近生成实际使用的关键词'));snapshot.hidden=!latest.size;
        for(const [p,items] of latest){
          const values=unique(items.flatMap(item=>(item.input_terms||[]).map(t=>typeLabel(t.field_type)+' · '+t.value)));
          if(scope().includes(p))snapshot.append(make('p','',platformLabel(p)+' · '+(values.join('、')||'—')));
        }
      }
      async function resolveRole(row){
        if(row.own)return row.own;
        await api(base()+'/survey-query-generation/options',{method:'POST',body:{enroll_detected:true}});
        if(!m.el.open||!live())throw Error('窗口已关闭');
        await refreshSources();
        const found=candidates().find(r=>r.id===row.id)?.own;
        if(!found)throw Error('未找到可维护的关键词类型，请刷新来源');
        return found;
      }
      function termForm(row){
        const f=newDialog(row?'编辑生成关键词':'新增生成关键词',m.el),problem=errorBox();
        const value=make('input','input');value.value=row?.text||'';value.setAttribute('aria-label','关键词文字');
        const fieldType=row?.field==='es_keyword'?null:
          select('字段类型',types.map(t=>[t,typeLabel(t)]),row?.field||type.value||types[0]);
        const save=button(row?.ref?'归属到类型并保存':'保存',async()=>{
          if(!value.value.trim()){problem.textContent='请填写关键词';return;}
          save.disabled=true;
          try{
            const destination=fieldType?fieldType.value:row.field;
            if(row&&!row.ref){
              const {word,role}=await resolveRole(row);
              if(!f.el.open)return;
              await api(base()+'/keyword-library/'+encodeURIComponent(word.keyword_key),{method:'PATCH',body:{
                revision:word.revision,role_keys:[role.role_key],keyword:value.value.trim(),field_type:destination}});
            }else{
              await api(base()+'/keyword-library',{method:'POST',body:{module_code:'phishing_website',
                field_type:destination,keywords:[value.value.trim()]}});
              if(row?.ref)refs=refs.filter(ref=>refKey(ref)!==refKey(row.ref));
            }
            if(!f.el.open||!live())return;
            await refreshSources();f.close();draw();toast('已保存机构关键词类型');
          }catch(error){fail(problem,error);}
          finally{save.disabled=false;}
        },'');
        f.body.append(field('关键词文字',value),
          fieldType?field('字段类型',fieldType):make('p','hint','适用平台 · ES'),problem);
        if(row?.ref)f.body.prepend(make('p','hint','这是本次引用的副本。确认归属后，机构词库会建立所选的测绘类型。'));
        f.foot.append(button('取消',f.close),save);f.show();value.focus();
      }
      function removeTerm(row){
        const f=newDialog(row.ref?'移除本次引用':'删除生成关键词',m.el),problem=errorBox();
        const confirm=button(row.ref?'移除引用':'确认删除',async()=>{
          confirm.disabled=true;
          try{
            if(row.ref){refs=refs.filter(ref=>refKey(ref)!==refKey(row.ref));changed();}
            else{
              const {word,role}=await resolveRole(row);
              if(!f.el.open)return;
              await api(base()+'/keyword-library/'+encodeURIComponent(word.keyword_key),{method:'DELETE',
                body:{revision:word.revision,role_keys:[role.role_key]}});
              if(!f.el.open||!live())return;await refreshSources();
            }
            f.close();draw();
          }catch(error){fail(problem,error);}
          finally{confirm.disabled=false;}
        },'');
        f.body.append(make('p','',row.ref?'将移除本次生成中引用的「'+row.text+'」。':
          '将从机构词库移除「'+row.text+'」的 '+typeLabel(row.field)+' 类型。'),problem);
        f.foot.append(button('取消',f.close),confirm);f.show();
      }
      search.oninput=pf.onchange=type.onchange=()=>draw();
      try{await Promise.all([loadOptions(),loadWords()]);draw();}catch(error){body.textContent='';fail(message,error);}
    }

    function openConditions(){
      const m=newDialog('条件拼装',modal.el),ps=scope(),source=select('拼装平台',ps.map(p=>[p,platformLabel(p)]),ps[0]);
      let p=source.value,rows=[];
      const list=make('div',''),view=make('pre','survey-query-text'),message=errorBox();
      function blank(){return {...conditionHelpers.defaultSurveyCondition(p),field:Object.values(fields[p])[0]};}
      function preview(){
        try{view.textContent=conditionHelpers.composeSurveyExpression(p,rows);message.textContent='';}
        catch(error){view.textContent='';message.textContent=rows.some(r=>r.value)?error.message:'';}
      }
      function draw(){
        list.replaceChildren();
        for(const [index,row] of rows.entries()){
          const controls=make('div','survey-condition-grid');
          function choice(key,label,values){
            if(!values.length)return;
            if(!values.includes(row[key]))row[key]=values[0];
            const control=select(label,values.map(v=>[v,v||'无']),row[key]);
            control.onchange=()=>{row[key]=control.value;preview();};controls.append(field(label,control));
          }
          if(p!=='es'){
            choice('prefix','前置括号',conditionHelpers.prefixOptions(p));
            choice('field','字段',unique([...Object.values(fields[p]),...conditionHelpers.fieldOptions(p)]));
            choice('operator','运算符',conditionHelpers.operatorOptions(p));
          }
          const value=make('input','input');value.value=row.value;value.oninput=()=>{row.value=value.value;preview();};
          controls.append(field('条件值',value));
          if(p!=='es'){
            choice('suffix','后置括号',conditionHelpers.suffixOptions(p));
            if(index<rows.length-1)choice('connector','连接符',conditionHelpers.connectorOptions(p));
          }
          const remove=button('删除条件',()=>{rows.splice(index,1);if(!rows.length)rows.push(blank());draw();},'secondary small');
          const ref=button('从词库填入',()=>pickReference(Object.keys(fields[p]),chosen=>{
            if(p==='es'&&chosen.length>1){message.textContent='ES 每次拼装一个短语。';return;}
            const entries=chosen.map((r,i)=>({...row,value:r.text,literal:true,field:fields[p][r.as_type],
              prefix:i?'':row.prefix,suffix:i===chosen.length-1?row.suffix:'',
              connector:i===chosen.length-1?row.connector:conditionHelpers.connectorOptions(p).find(c=>c==='||'||c==='OR')}));
            rows.splice(index,1,...entries);draw();
          },m.el),'secondary small');
          list.append(controls,box('button-row',ref,remove));
        }
        add.hidden=p==='es';preview();
      }
      const add=button('添加条件',()=>{rows.push(blank());draw();});
      const insert=button('填入批量输入框',()=>{
        try{
          const query=conditionHelpers.composeSurveyExpression(p,rows);capture();draft.append(p,query);
          input.value=currentText();dirty=true;count();m.close();
        }catch(error){fail(message,error);}
      },'');
      m.body.append(field('拼装平台',source),list,add,make('h4','','完整语句预览'),view,message);
      m.foot.append(button('取消',m.close),insert);
      source.onchange=()=>{p=source.value;rows=[blank()];draw();};source.onchange();m.show();
    }
    const newDsCount=preview=>preview.items.filter(row=>row.ds_input_type==='expression'&&row.status==='new').length;
    function impactText(preview){
      const schedules=preview.summary.ds_schedules||[];
      return ['新增 '+newDsCount(preview)+' 条 DS 语句。'+(schedules.length?'已有 DS 排期将在后续计划中读取，新增语句独立计算首轮范围。':'尚无 DS 定时任务。'),
        ...schedules.map(s=>s.schedule_id+' · '+(s.enabled?'下次 '+(s.next_run_at||'待定'):'已停用')+
          (s.time.start_time?' · 计划起始 '+s.time.start_time:''))].join('\n');
    }
    async function reviewBatch(){
      let rows;try{rows=normalizeRows();}catch(error){fail(err,error);return;}
      const reviewScope=inputScope();
      const m=newDialog('预览校验',modal.el),body=make('div',''),message=errorBox();
      const changedRows=rows.map(row=>({...row,selected:true}));
      const hasDomains=rows.some(isDomain);
      const accept=button(hasDomains?'采用勾选内容':'采用勾选语句',async()=>{
        const chosen=changedRows.filter(row=>row.selected);
        try{
          accept.disabled=true;
          let accepted=[];
          if(chosen.length){
            const preview=await batchPreview(chosen);
            if(!m.el.open||!live())return;
            const invalid=preview.items.find(item=>item.status==='error');
            if(invalid){message.textContent=invalid.errors.join('、');return;}
            accepted=preview.items.filter(item=>!skippedDuplicate(item));
          }
          if(expressions()||mixedDs())dsText=accepted.filter(row=>row.ds_input_type==='expression').map(row=>row.query).join('\n');
          if(!expressions())for(const p of reviewScope)draft.capture(accepted.filter(row=>row.platform===p&&!row.ds_input_type).map(row=>row.query).join('\n'),p);
          input.value=currentText();dirty=true;count();m.close();
        }catch(error){fail(message,error);}finally{accept.disabled=false;}
      },'');
      m.body.append(body,message);m.foot.append(button('取消',m.close),accept);accept.disabled=true;m.show();
      try{
        const preview=await batchPreview(rows);
        if(!m.el.open||!live())return;
        const cells=preview.items.map((item,i)=>{
          const row=changedRows[i],check=make('input','');check.type='checkbox';
          row.selected=item.status!=='error'&&!skippedDuplicate(item);check.checked=row.selected;
          check.setAttribute('aria-label','采用第 '+(i+1)+' 条');check.onchange=()=>{row.selected=check.checked;};
          const edit=textBox('第 '+(i+1)+' 条'+(isDomain(row)?'官方域名':'完整语句'));edit.value=row.query;
          edit.oninput=()=>{row.query=edit.value.trim();if(row.query!==item.query){delete row.generation_origin;delete row.ds_sources;}};
          const state={new:'新增',existing:'已有可复用',existing_imported:'机构库已有导入语句',duplicate_in_batch:'批次内重复',warning:'可保存',error:'需修改'}[item.status]||'';
          const extraction=item.keyword_extraction?.terms||[];
          return [check,platformLabel(row.platform),edit,[state,...(row.ds_input_type==='expression'?[dsSources.get(item.query)?.label||'手动语句']:[]),...item.errors||[],
            ...(extraction.length?['识别 '+extraction.map(t=>typeLabel(t.keyword_type)+' · '+t.keyword).join('、')]:[])].join(' · ')];
        });
        body.replaceChildren(table(['采用','平台',hasDomains?'录入内容':'完整语句','校验结果'],cells));
        if(preview.summary.ds_schedules)body.prepend(make('p','hint',impactText(preview)));
        accept.disabled=false;
      }catch(error){fail(message,error);}
    }
    return {dialog:modal.el};
  }
  root.UICSurveyBatchEditor={open,previewDefaultQueries};
  if(typeof module!=='undefined'&&module.exports)module.exports=root.UICSurveyBatchEditor;
})(typeof globalThis!=='undefined'?globalThis:this);
