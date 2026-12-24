(function(root,factory){const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;root.UICTaskCenter=api;})(typeof globalThis!=='undefined'?globalThis:this,function(){
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});

  const pageJump=()=>globalThis.UICConfigPagination||(typeof require==='function'?require('./config_pagination.js'):null);
  const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const platformName=value=>({bing:'Bing',baidu:'百度',google:'Google',sogou:'搜狗',so:'360搜索',so360:'360搜索',shenma:'神马',csdn:'CSDN',kupdf:'KUPDF',oalib:'OALib',ofweek:'OFweek','h3c文档':'H3C文档','wdfxw文档分享网':'WDFXW文档分享网'}[String(value).toLowerCase()]||surveyPlatforms.label(value));
  const unique=values=>[...new Set((values||[]).filter(Boolean).map(platformName))];
  function platforms(item={}){
    if(Array.isArray(item.task_center?.platforms))return unique(item.task_center.platforms);
    if(Array.isArray(item.platforms))return unique(item.platforms);
    return unique((item.parameters?.organization_tasks||[]).flatMap(org=>[...(org.search_tasks||[]).map(task=>task.engine),...(org.survey_tasks||[]).map(task=>task.platform)]));
  }
  function platformPreview(values){const names=unique(values);return names.length?names[0]+(names.length>1?'…':''):'—';}
  const cell=(value,esc=escape)=>`<span class="task-cell-ellipsis">${esc(String(value??'—'))}</span>`;
  const moduleText=(item={},definitions=[])=>{
    const values=item.task_center?.modules||item.module_codes||[item.module_code].filter(Boolean);
    return values.map(value=>typeof value==='object'?(value.display_name||value.module_code):definitions.find(m=>m.module_code===value)?.display_name||value).join('、')||'—';
  };
  function taskName(task={}){return String(task.task_name || task.parameters?.task_name || task.content_snapshot?.intent?.task_name || task.name || '').trim();}
  function runProgress(task={}){return task.max_runs == null ? '' : `已执行 ${task.executed_runs ?? 0} / ${task.max_runs} 次${task.exhausted?' · 已达执行上限':''}`;}
  function nextRun(task={}){return task.enabled===false||task.paused_reason_code?null:task.next_run_at||null;}
  function ownerUsername(task={},users=[]){const id=task.owner_user_id??task.primary_owner_user_id;const snapshot=task.owner_snapshot||task.primary_owner_snapshot||{};return snapshot.username||users.find(user=>Number(user.user_id)===Number(id))?.username||task.owner_username||(id==null?'待分配负责人':`用户 #${id}`);}
  function frequency(task={}){
    const kind=task.schedule_kind||task.kind,minutes=Number(task.interval_minutes);
    const rawTime=String(task.first_start_at||task.next_run_at||''),clock=rawTime.match(/[T ](\d{2}):(\d{2})/);
    const parsed=new Date(rawTime),zoned=/(?:Z|[+-]\d{2}:?\d{2})$/i.test(rawTime);
    const localClock=zoned&&!Number.isNaN(parsed.getTime())?parsed.toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hour12:false}):clock?`${clock[1]}:${clock[2]}`:'';
    const suffix=localClock?' · '+localClock:'';
    if(kind==='once')return '仅执行一次'+suffix;
    if(kind==='cron'){
      const parts=String(task.cron_expression||'').trim().split(/\s+/),[minute,hour,day,month,week]=parts;
      const fixed=/^\d+$/.test(minute)&&/^\d+$/.test(hour)&&Number(minute)<60&&Number(hour)<24;
      const at=fixed?` · ${hour.padStart(2,'0')}:${minute.padStart(2,'0')}`:'';
      if(parts.length===5&&day==='*'&&month==='*'){
        if(fixed&&week==='*')return '每天一次'+at;
        if(fixed&&week==='1-5')return '每个工作日一次'+at;
        if(fixed&&/^[0-7]$/.test(week))return `每周${['日','一','二','三','四','五','六','日'][Number(week)]}一次`+at;
        if(/^\d+$/.test(minute)&&hour==='*'&&week==='*')return `每小时一次 · 第 ${Number(minute)} 分钟`;
      }
      if(parts.length===5){
        if(fixed&&month==='*'&&week==='*'&&day==='L')return '每月最后一天一次'+at;
        if(fixed&&month==='*'&&week==='*'&&/^\d+$/.test(day))return `每月 ${Number(day)} 日一次`+at;
        if(day==='*'&&month==='*'&&week==='*'){
          if(/^\d+$/.test(minute)&&/^\*\/[1-9]\d*$/.test(hour)&&24%Number(hour.slice(2))===0)return `每 ${Number(hour.slice(2))} 小时一次 · 第 ${Number(minute)} 分钟`;
          if(hour==='*'&&/^\*\/[1-9]\d*$/.test(minute)&&60%Number(minute.slice(2))===0)return `每 ${Number(minute.slice(2))} 分钟一次`;
          if(hour==='*'&&minute==='*')return '每分钟一次';
        }
        if(fixed&&day==='*'&&month==='*'&&/^[0-7](?:,[0-7])+$/.test(week))return '每周'+[...new Set(week.split(',').map(n=>['日','一','二','三','四','五','六','日'][Number(n)]))].join('、')+'一次'+at;
        const weekdays={SUN:'日',MON:'一',TUE:'二',WED:'三',THU:'四',FRI:'五',SAT:'六'};
        const field=(value,label)=>{
          const token=part=>label==='星期'?('周'+(weekdays[part.toUpperCase()]||['日','一','二','三','四','五','六','日'][Number(part)]||part)):part;
          const describe=part=>{
            const [base,step]=part.split('/');
            let phrase=base==='*'?'不限':base==='L'?'最后一天':base.split('-').map(token).join('至');
            if(step)phrase=(base==='*'?(label==='日期'||label==='月份'?'从1开始':'从0开始'):phrase)+`每隔${step}${label==='分钟'?'分钟':label==='小时'?'小时':'个单位'}`+(label==='分钟'?'（每小时重新计数）':label==='小时'?'（每天重新计数）':'');
            return phrase;
          };
          return `${label}：${value.split(',').map(describe).join('、')}`;
        };
        const calendar=day!=='*'&&week!=='*'?'；日期或星期任一满足时执行':'';
        return '按指定时间执行（'+[field(minute,'分钟'),field(hour,'小时'),field(day,'日期'),field(month,'月份'),field(week,'星期')].join('；')+calendar+'）';
      }
      return '频率未配置';
    }
    if(kind==='daily')return '每天一次'+suffix;
    if(kind==='weekly')return '每周一次'+suffix;
    if(kind==='monthly'){
      const day=task.first_start_at&&(zoned&&!Number.isNaN(parsed.getTime())
        ? parsed.toLocaleDateString('en-GB',{timeZone:'Asia/Shanghai',day:'numeric'})
        : rawTime.match(/^\d{4}-\d{2}-(\d{2})/)?.[1]);
      return (day?`每月 ${Number(day)} 日一次`:'每月一次')+suffix;
    }
    if(kind==='hourly')return '每小时一次';
    if(kind==='interval_hours')return Number.isFinite(minutes)&&minutes>0?`每 ${minutes/60} 小时一次`:'自定义小时数';
    if(kind==='interval_days')return Number.isFinite(minutes)&&minutes>0?`每 ${minutes/1440} 天一次`:'自定义天数';
    if(kind==='interval')return Number.isFinite(minutes)&&minutes>0?`每 ${minutes} 分钟一次`:'固定间隔';
    return '未配置';
  }
  function realtimeFrequencyCell(task, esc=escape) {
    const savedStart = String(task.summary?.started_at ?? '').trim().replace(' ', 'T');
    // Persisted offsets are authoritative. Legacy timestamps without one are UTC.
    const zonedStart = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(savedStart) ? savedStart : savedStart+'Z';
    const timestamp = /T\d{2}:\d{2}/.test(savedStart) ? Date.parse(zonedStart) : NaN;
    const startedAt = Number.isFinite(timestamp) ? new Date(timestamp).toISOString() : null;
    const status = task.task_center?.collection_status || task.status;
    const executed = Boolean(startedAt) || (!task.summary?.mock_submission && ['running','finished','partial'].includes(status));
    const once = {schedule_kind:'once', first_start_at:startedAt, max_runs:1, executed_runs:Number(executed), exhausted:executed};
    const label = frequency(once);
    return '<td title="'+esc(label)+'">'+cell(label,esc)+'<small class="cell-subtitle">'+esc(runProgress(once))+'</small></td>';
  }
  function status(item,kind,esc=escape){const center=item.task_center||{};let label=center[kind+'_label']||'待确认',code=center[kind+'_status']||'unknown';if(kind==='collection'&&center.collection_status_source!=='remote'){if(item.has_active_run){label='执行中';code='running';}else if(item.exhausted){label='已达执行上限';code='exhausted';}else if(item.paused_reason_code==='scheduled_delivery_needs_attention'){label='需要核对原请求';code='paused';}else if(item.paused_reason_code==='run_limit_reached'){label='已达到执行次数上限';code='exhausted';}}return `<span class="status ${esc(code)} task-stage-status">${esc(label)}</span>`;}
  const fold=(title,body,esc=escape,open=false)=>`<details class="task-center-fold"${open?' open':''}><summary>${esc(title)}</summary><div class="task-center-fold-body">${body}</div></details>`;
  const basic=(fields,esc=escape,identifiers='')=>fold('任务基础参数',`<div class="task-detail-summary">${fields.filter(([,value])=>value!==undefined).map(([label,value])=>`<span>${esc(label)} <strong>${esc(String(value??'—'))}</strong></span>`).join('')}</div>${identifiers}`,esc,true);
  function auditDetail(item={},esc=escape){const c=item.task_center||{};return fold('审核信息',`<div class="task-detail-summary"><span>审核状态 <strong>${esc(c.audit_label||'待确认')}</strong></span><span>HTTP 状态 <strong>${esc(c.audit_http_status==null?'未返回 HTTP 状态':String(c.audit_http_status))}</strong></span><span>恢复情况 <strong>${esc({recovered:'已恢复',unresolved:'未恢复',none:'—'}[c.recovery_status]||'—')}</strong></span></div><p>${esc(c.audit_reason||'暂无审核回执信息')}</p>`,esc);}
  const sharedConfig=()=>globalThis.UICSharedConfiguration||(typeof require==='function'?require('./shared_configuration_editor.js'):null);
  function dsLabel(platform, query){
    if(platform!=='ds')return '';
    return query?.ds_input_type==='expression'?' · 搜索语句':' · 官方域名';
  }
  function scheduledSurveyActions(row,esc){
    const edit=row.survey_text_edit?.id
      ? `<button type="button" class="button secondary small" data-scheduled-survey-edit="${esc(row.survey_text_edit.id)}" data-query-platform="${esc(row.platform)}">编辑语句</button>`
      : row.survey_query_id?`<button type="button" class="button secondary small" data-shared-query-edit="${esc(row.survey_query_id)}">编辑语句</button>`:'';
    const range=row.survey_query_id||row.range_editable
      ? `<button type="button" class="button secondary small" data-shared-range-edit="${esc(row.survey_query_id||row.range_query_id)}" data-query-platform="${esc(row.platform)}" ${row.range_editable?'':`disabled title="${esc(row.range_edit_reason||row.reason_detail||'范围待确认')}"`}>修改采集范围</button>`:'';
    return edit||range?`<div class="button-row">${edit}${range}</div>`:'';
  }
  function organizationInputs(org,esc=escape){
    const groups=new Map();
    const add=(key,label,items,time,timeLabel,skipped,platform)=>{if(!groups.has(key))groups.set(key,{label,rows:[],platform});for(const input of items||[])groups.get(key).rows.push({...typeof input==='object'?input:{},text:input?.value||input?.keyword||input?.query||String(input),time:input?.time||time,timeLabel,skipped,platform});};
    for(const task of org.search_tasks||[]){const batches=task.keyword_groups||[{keywords:task.keywords||[]}];for(const group of batches)add('search:'+task.engine,'搜索引擎 · '+platformName(task.engine||'未指定'),group.keywords);}
    for(const task of org.survey_tasks||[]){for(const batch of task.query_batches||[{queries:task.queries||[],time:task.time}])add('survey:'+task.platform,'测绘平台 · '+platformName(task.platform||'未指定'),batch.queries,batch.time,task.time_label,task.skipped,task.platform);}
    return [...groups.values()].map(group=>{
      const editable=org.schedule_id&&org.can_edit_survey,scheduled=Boolean(org.schedule_id),summary=sharedConfig().rangeSummary(group.rows);
      const eligible=row=>Boolean(row.range_editable);
      const body=group.rows.map(row=>`<div class="task-center-input"><code>${esc(row.text)}</code>${row.platform?`<small>平台：${esc(platformName(row.platform))}${dsLabel(row.platform,row)}</small>`:''}${row.time?.time_mode==='completed_calendar_days'?'<small>首次查询范围：按首次触发时间和频率自动计算</small>':row.skipped?'<small>下次查询范围：本次暂无新增查询区间，等待后续计划触发</small>':row.time?.start_time&&row.time?.end_time?`<small>${row.timeLabel?esc(row.timeLabel)+'：':''}${esc((sharedConfig().surveyRangeInput(row,'start_time')||row.time.start_time).replace('T',' '))} 至 ${esc((sharedConfig().surveyRangeInput(row,'end_time')||row.time.end_time).replace('T',' '))}（北京时间）</small>`:row.platform&&scheduled?`<small class="warning-text">范围待确认：${esc(row.range_edit_reason||row.reason_detail||row.reason_code||'暂无可执行区间')}</small>`:''}${editable?scheduledSurveyActions(row,esc):''}</div>`).join('')||'<p class="hint">无可用的具体输入</p>';
      if(!scheduled||!group.platform)return fold(group.label,body,esc);
      const canBulk=editable&&group.rows.length&&group.rows.every(eligible);
      return `<details class="task-center-fold shared-platform-fold" data-shared-platform="${esc(group.platform)}"><summary><span><span class="shared-disclosure" aria-hidden="true">▸</span>${esc(group.label)}</span><button type="button" class="shared-next-range" data-shared-range-edit="platform" data-range-platform="${esc(group.platform)}" ${canBulk?'':`disabled title="${editable?'存在暂不支持调整的语句':'仅对应模块成员可修改'}"`}><small>下次采集范围（北京时间）</small><span>${esc(summary.label)}</span>${summary.status==='mixed'?summary.intervals.map(interval=>`<small>${esc(interval)}</small>`).join(''):''}</button></summary><div class="task-center-fold-body">${body}</div></details>`;
    }).join('');
  }
  function realtimeDetail(item={},esc=escape,renderIdentifiers=()=> ''){
    const orgs=item.parameters?.organization_tasks||[],names=orgs.map(org=>org.org_name||org.institution_name||'未知机构');
    const fields=[['任务编号',item.uic_task_id],['任务名称',taskName(item)||'—'],['机构名称',names.join('、')||item.org_names?.join('、')||item.org_name||'—'],['所属模块',moduleText(item)],['涉及平台',platforms(item).join('、')||'—'],['优先级',item.priority],['机构最大输出数',item.max_results??'全部'],['实际操作者',item.actual_operator_username||item.actual_operator_name||item.actual_operator_user_id],['当前负责人',item.current_manager?.username||item.current_manager?.display_name||item.current_manager_user_id||'—'],['创建时间',item.created_at],['过期时间',item.expires_at]];
    const inputs=orgs.map(org=>orgs.length>1?fold('机构 · '+(org.org_name||org.institution_name||'未知机构'),organizationInputs(org,esc),esc):organizationInputs(org,esc)).join('')||'<p class="hint">该历史任务无可用的参数明细</p>';
    const mock=item.summary?.mock_submission&&!item.summary?.simulated_collection?`<div class="task-mode-warning">${esc(item.summary.result_hint||'测试任务，未实际下发')}</div>`:'';
    return `<div class="task-center-detail">${mock}${basic(fields,esc,renderIdentifiers(item))}${inputs}${auditDetail(item,esc)}</div>`;
  }
  function scheduleBasic(task={},esc=escape,options={}){return basic([['任务编号',task.uic_id||task.schedule_id],['任务名称',taskName(task)||'—'],['执行进度',runProgress(task)||'不限次数'],['机构名称',options.institutionName||task.institution_name||task.org_name||'—'],['所属模块',options.moduleText||moduleText(task)],['涉及平台',platforms(task).join('、')||'—'],options.frequencyInList?['创建者',task.creator_username||task.creator_name||'—']:['频率',frequency(task)],['优先级',task.priority??1],['机构最大输出数',task.max_results??'全部'],['负责人',ownerUsername(task,options.users||[])],['创建时间',task.created_at],['下次执行时间',nextRun(task)||'—']],esc);}
  function scheduledConfiguration(detail={},esc=escape){
    const next=detail.next_run||{},single=detail.institution?.institution_name||detail.institution?.org_name||'';
    const grouped=(data,timeLabel)=>{
      const orgs=new Map();
      const target=item=>{const name=item.institution_name||item.org_name||single,key=item.institution_id||name;if(!orgs.has(key))orgs.set(key,{org_name:name,search_tasks:[],survey_tasks:[],...(data===next?{schedule_id:detail.schedule_id,can_edit_survey:detail.can_edit_survey}:{})});return orgs.get(key);};
      for(const item of data.search||[]){if(item.in_policy===false)continue;for(const engine of item.engines||[item.engine].filter(Boolean))target(item).search_tasks.push({engine,keywords:[item.keyword||`关键字 #${item.keyword_id}`]});}
      for(const item of data.survey||[]){if(item.in_policy===false)continue;target(item).survey_tasks.push({platform:item.platform,queries:[{...item,query:item.query||`测绘语句 #${item.survey_query_id}`}],time:item.time,time_label:timeLabel,skipped:item.execution_status==='skipped'&&item.reason_code==='no_incremental_window'});}
      return [...orgs.values()].map(org=>orgs.size>1?fold('机构 · '+(org.org_name||'未知机构'),organizationInputs(org,esc),esc):organizationInputs(org,esc)).join('');
    };
    const inputs=grouped(next,'下次查询范围'),saved=grouped(detail.saved||{},'首次查询范围');
    const selected=(next.survey||[]).filter(item=>item.in_policy!==false),calendarPlatforms=selected.some(item=>['ds','hunter'].includes(String(item.platform).toLowerCase()));
    const hint=selected.length?`<p class="hint" data-scheduled-incremental-hint>手动设置的范围用于首次查询。已消费的范围按语句推进（成功或实际执行的部分结果均可推进），失败后保留范围继续补采。通过“修改采集范围”设置的新范围替换当前待采范围；旧采集继续运行，旧结果不会覆盖新范围。新范围被实际消费后从新终点继续；编辑语句保留进度。${calendarPlatforms?' DS 和 Hunter 自动采集北京时间的完整自然日，最晚采到计划触发的前一天。':''}</p>`:'';
    const capability=detail.query_receipt_capability;
    const capabilityText=capability?({verified:'最近检查支持逐语句回执；发送前仍会重新核验',unavailable:'最近检查暂不可用，等待恢复后发送',unobserved:'尚未检查，将在发送前核验'}[capability.status]||'尚未检查，将在发送前核验'):'';
    const capabilityHint=capabilityText?`<p class="hint" data-query-capability>${esc(capabilityText)}${capability.observed_at?' · '+esc(capability.observed_at):''}</p>`:'';
    const changes=Object.entries({added:'新增',disabled:'停用',deleted:'已删除'}).flatMap(([key,label])=>(detail.changes?.[key]||[]).map(item=>`<p>${label}：${esc(item.keyword||item.query||'—')}</p>`)).join('');
    return `<div class="task-center-configuration">${hint}${capabilityHint}${detail.current_resolution_error?`<div class="task-mode-warning">下次执行配置解析失败：${esc(detail.current_resolution_error.message)}</div>`:''}${inputs||'<p class="hint">无可用的执行输入</p>'}${saved?fold('保存时选择（历史快照）',saved,esc):''}${changes?fold('配置变更',changes,esc):''}${fold('内部标识',`<pre class="json-preview">${esc(JSON.stringify(detail.technical||{},null,2))}</pre>`,esc)}</div>`;
  }
  const bindingFields=mode=>mode==='unified'?[...bindingFields('scheduled'),['Expired','expired'],['Kind','task_kind']]:mode==='scheduled'?[['Query','q'],['Org','org_name'],['Module','module_code'],['Platform','platform'],['Status','status'],['Creator','creator'],['CreatedFrom','created_from'],['CreatedTo','created_to'],['NextFrom','next_from'],['NextTo','next_to'],['ExecutionHistory','execution_history'],['Priority','priority'],['Recovery','recovery']]:[['Query','q'],['Org','org_name'],['Module','module_code'],['Platform','platform'],['Status','status'],['Creator','creator'],['CreatedFrom','created_from'],['CreatedTo','created_to'],['Priority','priority'],['Expired','expired'],['Recovery','recovery']];
  function filters(mode,state={},modules=[],esc=escape){
    const prefix=mode==='scheduled'?'schedule':'task',id=name=>prefix+'Filter'+name;
    const scheduled=mode!=='realtime',unified=mode==='unified';
    const input=(name,label,key,type='text',placeholder='')=>`<label class="field"><span>${label}</span><input class="input" id="${id(name)}" type="${type}" value="${esc(String(state[key]||''))}" placeholder="${esc(placeholder)}"></label>`;
    const select=(name,label,key,options)=>`<label class="field"><span>${label}</span><select class="select" id="${id(name)}">${options.map(([v,t])=>`<option value="${esc(String(v))}" ${String(state[key]||'')===String(v)?'selected':''}>${esc(t)}</option>`).join('')}</select></label>`;
    const planStatuses=[['enabled','已启用'],['disabled','未启用']];
    const realtimeStatuses=[['queued','排队中'],['running','执行中'],['finished','已完成'],['partial','部分完成'],['failed','失败']];
    const statuses=[['','全部状态'],...(unified?[...planStatuses,...realtimeStatuses]:scheduled?planStatuses:realtimeStatuses)];
    const typeFilter=unified?select('Kind','任务类型','task_kind',[['','全部'],['realtime','实时任务'],['scheduled','定时任务']]):'';
    const platformOptions=groups=>groups.map(([label,values])=>`<optgroup label="${label}">${values.map(value=>`<option value="${value}" ${state.platform===value?'selected':''}>${esc(platformName(value))}</option>`).join('')}</optgroup>`).join('');
    const platform=`<label class="field"><span>引擎/平台</span><select class="select" id="${id('Platform')}"><option value="">全部引擎/平台</option>${platformOptions([['搜索引擎',['baidu','so360','bing','google','sogou']],['测绘平台',['fofa','hunter','quake','urlscan','community_search','es','ds']]])}</select></label>`;
    const minutes=Number(state.frequency_minutes)||'',units=[['minutes','分钟'],['hours','小时'],['days','天'],['weeks','周']];
    const frequencyFields=scheduled?`${select('FrequencyKind','频率','frequency_kind',[['','全部频率'],['once','单次'],['hourly','每小时'],['daily','每天'],['weekly','每周'],['monthly','每月'],['interval','间隔'],['cron','Cron']])}`:'';
    const frequencyDetails=scheduled?`<div class="task-center-frequency-details"><div class="task-center-frequency-detail" id="${prefix}FrequencyInterval" ${state.frequency_kind==='interval'?'':'hidden'}><label class="field"><span>间隔数值（可选）</span><input class="input" id="${id('FrequencyValue')}" type="number" min="1" step="1" value="${minutes}"></label>${select('FrequencyUnit','间隔单位','unused',units)}</div><div id="${prefix}FrequencyCron" ${state.frequency_kind==='cron'?'':'hidden'}>${input('FrequencyCron','Cron 表达式（可选）','frequency_cron','text','精确匹配表达式')}</div></div>`:'';
    const main=input('Query','任务 ID / 视图 ID','q','search','输入 ID')+input('Org','机构','org_name','text','机构名称')+select('Module','服务模块','module_code',[['','全部服务模块'],...modules.map(m=>[m.module_code,m.display_name])])+platform+frequencyFields+select('Status','状态','status',statuses);
    const historyFilter=scheduled?select('ExecutionHistory','执行记录','execution_history',[['','全部'],['never','从未执行']]):'';
    const extras=typeFilter+historyFilter+input('Creator','用户名','creator','text','具体用户名')+input('CreatedFrom','创建时间起','created_from','datetime-local')+input('CreatedTo','创建时间止','created_to','datetime-local')+(scheduled?input('NextFrom','下次执行起','next_from','datetime-local')+input('NextTo','下次执行止','next_to','datetime-local'):'')+select('Priority','优先级','priority',[['','全部优先级'],...[1,2,3,4,5].map(v=>[v,String(v)])])+(mode!=='scheduled'?select('Expired','过期状态','expired',[['','全部过期状态'],['false','未过期'],['true','已过期']]):'')+`<div data-task-recovery-control>${recoveryControl(mode,state,esc)}</div>`;
    return `<div class="panel-body task-center-filters" data-task-history-controls><div class="task-center-filter-line ${scheduled?'task-center-filter-scheduled':''}">${main}<div class="button-row task-center-filter-actions"><button class="button secondary" id="${prefix}MoreToggle" type="button" aria-expanded="${!!state.more_open}">更多筛选</button><button class="button" id="${id('Search')}" type="button">查询</button><button class="button secondary" id="${id('Reset')}" type="button">重置</button></div></div>${frequencyDetails}<div class="task-center-more" id="${prefix}MoreFields" ${state.more_open?'':'hidden'}>${extras}</div></div>`;
  }
  function recoveryControl(mode,state,esc=escape){
    if(state.quick_view!=='error')return '';
    const prefix=mode==='scheduled'?'schedule':'task';
    return `<label class="field"><span>异常恢复状态</span><select class="select" id="${prefix}FilterRecovery">${[['unresolved','未恢复'],['recovered','已恢复'],['all','全部异常']].map(([v,t])=>`<option value="${v}" ${(state.recovery||'unresolved')===v?'selected':''}>${esc(t)}</option>`).join('')}</select></label>`;
  }
  function syncRecovery(doc,mode,state,onQuery){
    const host=doc.querySelector('[data-task-recovery-control]');if(!host)return;
    host.innerHTML=recoveryControl(mode,state);
    const prefix=mode==='scheduled'?'schedule':'task',control=doc.querySelector('#'+prefix+'FilterRecovery');
    if(control){control.value=state.recovery||'unresolved';control.onchange=()=>{state.recovery=control.value;state.page=1;onQuery();};
      state.more_open=true;const more=doc.querySelector('#'+prefix+'MoreFields');if(more)more.hidden=false;
      doc.querySelector('#'+prefix+'MoreToggle')?.setAttribute('aria-expanded','true');}
  }
  function bindFilters(doc,mode,state,onQuery){
    const prefix=mode==='scheduled'?'schedule':'task',fields=bindingFields(mode),find=s=>doc.querySelector(s);
    const search=find('#'+prefix+'FilterSearch'),reset=find('#'+prefix+'FilterReset'),toggle=find('#'+prefix+'MoreToggle'),more=find('#'+prefix+'MoreFields');
    const kind=find('#'+prefix+'FilterFrequencyKind'),value=find('#'+prefix+'FilterFrequencyValue'),unit=find('#'+prefix+'FilterFrequencyUnit'),cron=find('#'+prefix+'FilterFrequencyCron');
    const taskType=find('#'+prefix+'FilterKind');
    const status=find('#'+prefix+'FilterStatus');
    const syncFrequency=()=>{
      const interval=find('#'+prefix+'FrequencyInterval'),expression=find('#'+prefix+'FrequencyCron');
      if(interval)interval.hidden=kind?.disabled||kind?.value!=='interval';
      if(expression)expression.hidden=kind?.disabled||kind?.value!=='cron';
    };
    const syncType=()=>{
      if(!taskType)return;
      const realtime=taskType.value==='realtime',scheduled=taskType.value==='scheduled';
      for(const suffix of ['FrequencyKind','NextFrom','NextTo','ExecutionHistory']){
        const field=find('#'+prefix+'Filter'+suffix);if(field)field.disabled=realtime;
      }
      const expired=find('#'+prefix+'FilterExpired');if(expired)expired.disabled=scheduled;
      if(status?.options)for(const option of status.options){
        const plan=['enabled','disabled'].includes(option.value);
        option.disabled=Boolean(option.value)&&((realtime&&plan)||(scheduled&&!plan));
      }
      if(status?.selectedOptions?.[0]?.disabled)status.value='';
      syncFrequency();
    };
    if(taskType){taskType.onchange=syncType;syncType();}
    if(kind)kind.onchange=()=>{if(value){value.value='';value.setCustomValidity?.('');}if(cron)cron.value='';syncFrequency();};
    if(value)value.oninput=()=>value.setCustomValidity?.('');
    if(search)search.onclick=()=>{let minutes='';if(!kind?.disabled&&kind?.value==='interval'&&value?.value.trim()){minutes=Number(value.value)*({minutes:1,hours:60,days:1440,weeks:10080}[unit?.value]||1);if(!Number.isSafeInteger(minutes)||minutes<=0){value.setCustomValidity?.('请输入可换算为正整数分钟的间隔');value.reportValidity?.();return;}value.setCustomValidity?.('');}if(kind){state.frequency_kind=kind.disabled?'':kind.value;state.frequency_minutes=minutes;state.frequency_cron=!kind.disabled&&kind.value==='cron'?(cron?.value||'').trim():'';}for(const [suffix,key]of fields){const control=find('#'+prefix+'Filter'+suffix);if(control)state[key]=control.disabled?'':control.value.trim();}state.recovery=state.recovery||'unresolved';state.page=1;if(mode!=='scheduled')state.submission_page=1;return onQuery();};
    const identifier=find('#'+prefix+'FilterQuery');
    if(identifier)identifier.onkeydown=event=>{
      if(event.key==='Enter'&&!event.isComposing){event.preventDefault();search?.onclick();}
    };
    if(reset)reset.onclick=()=>{if(kind){kind.value='';state.frequency_kind='';state.frequency_minutes='';state.frequency_cron='';if(value){value.value='';value.setCustomValidity?.('');}if(unit)unit.value='minutes';if(cron)cron.value='';syncFrequency();}for(const [suffix,key]of fields){state[key]=key==='recovery'?'unresolved':'';const control=find('#'+prefix+'Filter'+suffix);if(control)control.value=state[key];}state.page=1;if(mode!=='scheduled')state.submission_page=1;syncType();return onQuery();};
    if(toggle&&more)toggle.onclick=()=>{state.more_open=!state.more_open;more.hidden=!state.more_open;toggle.setAttribute('aria-expanded',String(state.more_open));};
  }
  function summary(counts={},esc=escape){
    const stat=(label,key,danger='')=>`<button type="button" class="stat task-center-stat" data-task-quick="${key}"><span>${label}</span><strong class="${danger}">${esc(String(counts[key]??'—'))}</strong><small>任务</small></button>`;
    const average=counts.average_duration_seconds==null?'暂无有效耗时数据':`${esc(String(counts.average_duration_seconds))} 秒`;
    return `<div class="stats obs-monitor-stats">${stat('当前排队','queued')}${stat('当前执行','running')}${stat('今日完成','done')}${stat('今日异常','error','obs-danger-text')}<div class="stat"><span>今日成功率</span><strong>${counts.success_rate==null?'—':esc(String(counts.success_rate))+'%'}</strong><small><button class="task-center-all" type="button" data-task-quick="all">全部任务</button></small></div><div class="stat"><span>平均耗时</span><strong>${average}</strong><small>有效样本 ${esc(String(counts.duration_sample_count||0))} 个</small></div></div>`;
  }
  function statisticsStatus(data,{lastSuccessAt='',failed=false,formatTime=String}={}){
    const f=data?.freshness||{},pending=Math.max(0,Number(f.pending)||0);
    const lag=f.lag_seconds==null?null:Number(f.lag_seconds);
    const backendError=Boolean(f.last_error_code),delayed=pending>0&&Number.isFinite(lag)&&lag>5;
    const unknown=Boolean(data&&(f.ready===false||((data.stale||f.stale)&&!pending&&!backendError)));
    let label=failed?'统计更新失败，暂时保留上次结果':!data?'当前筛选统计更新中…':backendError?'后台统计更新异常，暂时保留上次结果':delayed?'统计同步较慢，部分变化尚未计入':unknown?'统计同步状态待确认，暂时保留上次结果':pending?'正在同步最新变化':'统计已同步';
    if(lastSuccessAt)label+=' · '+(failed?'上次成功刷新 ':'最近刷新 ')+lastSuccessAt;
    const at=data?.projected_at;
    const details=[at?'最近一次计入统计的任务变化：'+formatTime(at)+'。没有新变化时，此时间不会推进；它不是计算耗时。':'尚无后台处理时间。'];
    details.push(pending?'待同步：'+pending+' 条任务变化记录，同一个任务可能产生多条记录。':'当前没有待同步的任务变化。');
    if(pending&&Number.isFinite(lag))details.push('最早一条待同步记录已等待约 '+Math.max(0,Math.round(lag))+' 秒，不是单条计算耗时。');
    if(pending&&!Number.isFinite(lag))details.push('等待时长暂不可用。');
    if(backendError)details.push('后台统计更新出现异常，请稍后重试。');
    return {message:label,warning:failed||backendError||delayed||unknown,details:details.join(' ')};
  }
  const runStatus=value=>({succeeded:'成功',finished:'成功',partial:'部分完成',failed:'失败',running:'采集中',queued:'待执行',skipped:'未执行',paused:'已暂停'})[value]||value||'当时未记录';
  function runHistoryMarkup(runs){
    if(!runs?.length)return '<div class="empty">尚无运行记录</div>';
    const time=value=>{if(!value)return '当时未记录';const d=new Date(value);return Number.isNaN(d.getTime())?String(value):d.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});};
    const identifier=(label,value)=>`<div class="task-history-id"><span>${label}：</span><code>${escape(value||'当时未记录')}</code>${value?`<button class="copy-button" type="button" data-copy-value="${escape(value)}" aria-label="复制${label}">复制</button>`:''}</div>`;
    const identifiers=run=>{const summary=run.result_summary||{},nested=summary.task_summary||{};const modules=[summary.module_code,nested.module_code,...(Array.isArray(summary.executed_modules)?summary.executed_modules:[]),...(Array.isArray(summary.module_codes)?summary.module_codes:[]),...(Array.isArray(nested.module_codes)?nested.module_codes:[])];return summary.module_direct_submission||nested.module_direct_submission||modules.includes('asset_leak_document_library')?identifier('Request ID',run.execution_task_id||run.execution_view_id):identifier('任务 ID',run.execution_task_id)+identifier('视图 ID',run.execution_view_id);};
    return runs.map(run=>`<article class="task-history-run"><div class="task-history-run-header"><strong>${escape(time(run.planned_at))}</strong><span>${escape(runStatus(run.status))}</span></div><div class="task-history-identifiers">${identifiers(run)}</div><div class="task-history-meta"><div><span>开始时间：</span>${escape(time(run.started_at))}</div><div><span>结束时间：</span>${escape(time(run.finished_at))}</div><div><span>提交方式：</span>${escape(run.submission_label||'当时未记录')}</div></div>${run.reason_detail?`<p class="task-history-reason">结果 / 原因：${escape(run.reason_detail)}</p>`:''}${identifier('运行编号',run.run_id)}<details class="task-history-queries" data-query-history-run="${escape(run.run_id)}"><summary>逐语句详情</summary><div class="task-history-run-body" data-query-history-body>展开后加载</div></details></article>`).join('');
  }
  function queryHistoryMarkup(data){
    const rows=data?.items||[], p=data?.pagination||{};
    if(!rows.length){
      const message=data?.availability==='schema_unavailable'?'当前环境的逐语句历史功能尚未就绪，暂时无法读取逐语句详情。':data?.availability==='not_recorded'?'本轮没有留存的逐语句明细。':'本轮未返回逐语句明细，无法确认是否曾记录。';
      return `<p class="hint task-history-empty">${message}上方仍可查看任务标识与运行概要。</p>`;
    }
    const text=value=>escape(value==null||value===''?'当时未记录':String(value));
    const fmt=value=>{if(!value)return '当时未记录';const date=new Date(value);return Number.isNaN(date.getTime())?String(value):date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});};
    const status=value=>({succeeded:'成功',partial:'部分完成',failed:'失败',running:'采集中',pending:'待处理',skipped:'未执行',needs_review:'待核查',deferred:'等待旧轮次'})[value]||value;
    const cards=rows.map(item=>{const w=item.window||{},e=item.effect;
      const calendar=['hunter','ds'].includes(item.platform);
      const displayRange=(start,end)=>{
        const row={platform:item.platform,time:{start_time:start,end_time:end}};
        const from=calendar?sharedConfig().surveyRangeInput(row,'start_time'):fmt(start);
        const to=calendar?sharedConfig().surveyRangeInput(row,'end_time'):fmt(end);
        return text(from)+' 至 '+text(to);
      };
      const cursor=value=>text(calendar?sharedConfig().beijingInput(value,'date'):value);
      const executionReason=[item.completion_reason,item.error_code,item.error_type,item.remote_input_state,...(item.stop_reasons||[]).flatMap(stop=>[stop.code,stop.kind,stop.reason,stop.message])].filter(Boolean);
      const reasonText=code=>({calendar_day_open:'触发当天已查询，该自然日结束后补查整天。',continuity_evidence_missing:'缺少连续性证据，请在旧采集结束后手动设置当前范围。',old_membership_generation:'成员已变更，当轮结果未用于推进当前范围。',old_range_generation:'范围已变更，当轮结果未用于推进当前范围。',previous_query_in_flight:'上轮语句仍在执行，本轮未派发。',previous_source_in_flight:'上轮来源仍在执行，本轮未派发。'})[code]||code;
      const explanation=[...new Set(executionReason.map(reasonText))].join(' · ');
      const reason=reasonText(e?.reason);
      return `<article class="task-query-history"><strong>${text(platformName(item.platform))}${dsLabel(item.platform,item.query)} · ${text(item.query?.value||item.query?.query)}</strong><div>采集范围：${item.status==='deferred'?'本轮未派发':displayRange(w.start_time||w.start,w.end_time||w.end)}</div><div>执行结果：${text(status(item.status))}</div><div>推进情况：${item.status==='deferred'?'未推进（本轮未派发）':e?`${e.advanced?'已推进':'未推进'} · ${cursor(e.before)} → ${cursor(e.after)}`:'当时未记录'}</div><div>执行原因：${text(explanation)}${item.truncated===true?' · 结果已截断':''}</div><div>推进原因：${text(reason)}</div>${item.previous_run_id?`<div class="hint">等待轮次：${text(item.previous_run_id)}</div>`:''}${item.pending_range?`<div class="hint">已设待采范围：${displayRange(item.pending_range.start_time,item.pending_range.end_time)}</div>`:''}<div class="hint">任务 ${text(item.task_id)} · 视图 ${text(item.view_id)} · 输入 ${text(item.input_id)}</div></article>`;
    }).join('');
    return cards+pageJump().renderPager(p,'逐语句详情');
  }
  function bindQueryHistory(root,scheduleId,api){
    root.querySelectorAll('[data-query-history-run]').forEach(fold=>{
      let generation=0;
      const load=async(page,reveal=false)=>{
        const mine=++generation,box=fold.querySelector('[data-query-history-body]');
        box.textContent='正在读取当轮详情…';
        try{const data=await api(`/api/uic/scheduled-tasks/${encodeURIComponent(scheduleId)}/runs/${encodeURIComponent(fold.dataset.queryHistoryRun)}/queries?page=${page}&page_size=20`);
          if(mine!==generation||!fold.open||!fold.isConnected)return;
          box.innerHTML=queryHistoryMarkup(data);
          pageJump().bindPager(box,number=>load(number,true));
          if(reveal)box.scrollIntoView({block:'start',inline:'nearest'});
        }catch(error){if(mine===generation&&fold.open&&fold.isConnected)box.innerHTML=`<p role="alert">读取失败：${escape(error.message)} <button class="button secondary small" type="button" data-retry-history>重试</button></p>`,box.querySelector('[data-retry-history]').onclick=()=>void load(page);}
      };
      fold.ontoggle=()=>{if(fold.open)void load(1);else generation++;};
    });
  }
  function taskDeleteCandidate(item, isSuperadmin) {
    if (item.kind==='scheduled') {
      if (!item.can_manage) return null;
      return {kind:item.kind, id:String(item.schedule_id), label:item.uic_id||item.schedule_id, version:item.row_version,
        enabled:item.lifecycle_stage==='precreated'||item.archived_at||item.deleted_at?null:item.enabled,
        expiredOnce:item.schedule_kind==='once'&&item.exhausted&&new Date(item.first_start_at)<=new Date()};
    }
    if (item.kind!=='realtime'||!isSuperadmin||item.status==='running') return null;
    return {kind:item.kind, id:String(item.uic_task_id), label:'#'+item.uic_task_id};
  }

  function taskDeleteConfirmation(entries) {
    const scheduled=entries.filter(entry=>entry.kind==='scheduled').length;
    const realtime=entries.length-scheduled;
    const lines=['确定删除选中的 '+entries.length+' 项任务吗？'];
    if(scheduled)lines.push(scheduled+' 条定时计划将停止后续调度，已有运行记录和采集结果会保留。');
    if(realtime)lines.push(realtime+' 条实时任务及其采集数据将永久删除。');
    return lines.join('\n');
  }

  async function deleteTaskBatch(entries, {api,isCurrent=()=>true}) {
    const deleted=[], failed=[];
    for (const entry of entries) {
      if (!isCurrent()) break;
      const scheduled=entry.kind==='scheduled';
      const resource=scheduled?'scheduled-tasks':'realtime/tasks';
      const options=scheduled?{method:'DELETE',body:{expected_version:entry.version}}:{method:'DELETE'};
      try {
        await api('/api/uic/'+resource+'/'+encodeURIComponent(entry.id),options);
        deleted.push(entry);
      } catch (error) {
        failed.push({entry,message:error.message||'删除失败'});
      }
    }
    return {deleted,failed};
  }

  function taskStatusCandidates(entries, enabled) {
    return entries.filter(entry=>entry.kind==='scheduled' && entry.enabled===!enabled);
  }
  function taskStatusConfirmation(entries,enabled) {
    const action=enabled?'启用':'停用';
    return '确定'+action+' '+entries.length+' 条定时任务吗？\n'+entries.slice(0,10).map(e=>e.label).join('、')+
      (entries.length>10?' 等':'')+'\n'+(enabled?'系统会按计划自动执行。':'已有运行中的任务不会被中止。');
  }
  async function changeTaskBatchStatus(entries,enabled,{api,isCurrent=()=>true}) {
    const changed=[],failed=[];
    for (const entry of taskStatusCandidates(entries,enabled)) {
      if (!isCurrent()) break;
      try {
        if (enabled&&entry.expiredOnce) throw Error('该单次任务已达执行上限，请先设置未来的开始时间。');
        if (entry.version==null) throw Error('缺少任务版本，请刷新后重试。');
        await api('/api/uic/scheduled-tasks/'+encodeURIComponent(entry.id)+'/status',
          {method:'POST',body:{enabled,expected_version:entry.version}});
        changed.push(entry);
      } catch(error) {
        failed.push({entry,message:error.message||'更新状态失败'});
      }
    }
    return {changed,failed};
  }
  function taskStatusResult({changed,failed},enabled) {
    return '已'+(enabled?'启用':'停用')+' '+changed.length+' 项，失败 '+failed.length+' 项。'+
      failed.map(item=>'\n'+item.entry.label+' '+item.message).join('');
  }

  return {taskStatusCandidates,taskStatusConfirmation,changeTaskBatchStatus,taskStatusResult,
    taskDeleteCandidate,taskDeleteConfirmation,deleteTaskBatch,runStatus,runHistoryMarkup,queryHistoryMarkup,bindQueryHistory,taskName,runProgress,statisticsStatus,platformName,platforms,platformPreview,cell,moduleText,nextRun,ownerUsername,frequency,realtimeFrequencyCell,status,fold,basic,auditDetail,organizationInputs,realtimeDetail,scheduleBasic,scheduledConfiguration,filters,bindFilters,syncRecovery,summary};
});
