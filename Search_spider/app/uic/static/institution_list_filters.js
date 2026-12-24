(function(root,factory){const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;if(root)root.UICInstitutionListFilters=api;})(typeof globalThis!=='undefined'?globalThis:this,function(){
  'use strict';
  const FREQUENCIES=[['','全部检测频率'],['once','仅执行一次'],['hourly','每小时'],['daily','每天'],['weekly','每周'],['monthly','每月'],['interval','间隔执行…'],['cron','自定义（Cron）…'],['unconfigured','未配置']];
  const UNITS=[['1','分钟'],['60','小时'],['1440','天'],['10080','周']];
  const escapeDefault=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;');
  function intervalMinutes(value,unit){
    const raw=String(value??'').trim();if(!raw)return '';
    const number=Number(raw),multiplier=Number(unit),minutes=number*multiplier;
    if(!/^\d+$/.test(raw)||!Number.isSafeInteger(number)||number<1||!UNITS.some(([value])=>Number(value)===multiplier)||!Number.isSafeInteger(minutes)||minutes>2147483647)throw new Error('请输入有效的正整数间隔，或留空筛选全部间隔。');
    return String(minutes);
  }
  function intervalDisplay(minutes){
    const value=Number(minutes);if(!Number.isSafeInteger(value)||value<1)return {value:'',unit:'1'};
    const unit=[10080,1440,60,1].find(multiplier=>value%multiplier===0);
    return {value:String(value/unit),unit:String(unit)};
  }
  const AUTHORIZATION_STATUSES=Object.freeze(['Internal','Paid','POV','Test']);
  const authorizationAliases=new Map([['签约','Paid'],['测试','Test']]);
  function authorizationValue(value,strict=false){
    const clean=String(value??'').trim();
    if(!clean)return '';
    const canonical=authorizationAliases.get(clean)??AUTHORIZATION_STATUSES.find(status=>status.toLowerCase()===clean.toLowerCase());
    if(canonical)return canonical;
    if(strict)throw new Error('授权状态只能选择推广、签约、POV、测试或未配置');
    return clean;
  }
  const authorizationLabels=new Map([['Internal','推广'],['Paid','签约'],['Test','测试'],['','未配置']]);
  function authorizationLabel(value){
    const canonical=authorizationValue(value);
    return authorizationLabels.get(canonical)??canonical;
  }
  function authorizationOptions(_statuses=[],filters={},escapeHtml=escapeDefault){
    const selected=authorizationValue(filters.authorizationStatus);
    return `<option value="">全部授权状态</option>${AUTHORIZATION_STATUSES.map(value=>`<option value="${escapeHtml('status:'+value)}" ${!filters.authorizationMissing&&selected===value?'selected':''}>${escapeHtml(authorizationLabel(value))}</option>`).join('')}<option value="missing" ${filters.authorizationMissing?'selected':''}>未配置</option>`;
  }
  function frequencyControl(filters={},escapeHtml=escapeDefault){
    const kind=filters.frequencyKind||'',display=intervalDisplay(filters.frequencyMinutes);
    return `<div id="institutionFrequencyFilter" class="institution-frequency-filter"><label for="orgFrequencyFilter">检测频率</label><select id="orgFrequencyFilter" class="select" aria-controls="orgFrequencyDetails" aria-expanded="false">${FREQUENCIES.map(([value,label])=>`<option value="${value}" ${value===kind?'selected':''}>${escapeHtml(value==='interval'&&display.value?'每 '+display.value+' '+UNITS.find(([unit])=>unit===display.unit)[1]:value==='cron'&&filters.frequencyCron?'Cron：'+filters.frequencyCron:label)}</option>`).join('')}</select><section id="orgFrequencyDetails" class="institution-frequency-details" aria-label="详细检测频率筛选" hidden><div id="orgFrequencyIntervalFields" class="institution-frequency-inputs"><label>间隔数值（选填）<input id="orgFrequencyValue" class="input" type="number" min="1" max="2147483647" step="1" value="${escapeHtml(display.value)}" placeholder="全部间隔"></label><label>单位<select id="orgFrequencyUnit" class="select">${UNITS.map(([value,label])=>`<option value="${value}" ${value===display.unit?'selected':''}>${label}</option>`).join('')}</select></label></div><label id="orgFrequencyCronFields" hidden>Cron 表达式（选填）<input id="orgFrequencyCron" class="input" value="${escapeHtml(filters.frequencyCron||'')}" placeholder="留空筛选全部 Cron"></label><p class="hint" id="orgFrequencyDetailHint">7 小时与 420 分钟匹配相同固定间隔。</p><p class="task-row-error" id="orgFrequencyError" role="alert" hidden></p><div class="button-row dialog-actions"><button class="button secondary small" id="orgFrequencyClose" type="button">收起</button><button class="button small" id="orgFrequencyApply" type="button">应用筛选</button></div></section></div>`;
  }
  function bindFrequency(host,{filters,onChange,isCurrent=()=>true}={}){
    if(!host)return;
    const get=id=>host.querySelector('#'+id),select=get('orgFrequencyFilter'),panel=get('orgFrequencyDetails'),value=get('orgFrequencyValue'),unit=get('orgFrequencyUnit'),cron=get('orgFrequencyCron'),error=get('orgFrequencyError');
    if(!select||!panel)return;
    const close=()=>{panel.hidden=true;select.setAttribute?.('aria-expanded','false');};
    const open=()=>{
      if(!isCurrent()||!['interval','cron'].includes(select.value))return;
      panel.hidden=false;select.setAttribute?.('aria-expanded','true');get('orgFrequencyIntervalFields').hidden=select.value!=='interval';get('orgFrequencyCronFields').hidden=select.value!=='cron';get('orgFrequencyDetailHint').hidden=select.value!=='interval';error.hidden=true;
    };
    const labelSelection=()=>{
      if(!select.options)return;
      const interval=Array.from(select.options).find(option=>option.value==='interval'),custom=Array.from(select.options).find(option=>option.value==='cron');
      interval.textContent=filters.frequencyKind==='interval'&&filters.frequencyMinutes?`每 ${value.value} ${UNITS.find(([key])=>key===unit.value)?.[1]||'分钟'}`:'间隔执行…';custom.textContent=filters.frequencyKind==='cron'&&filters.frequencyCron?'Cron：'+filters.frequencyCron:'自定义（Cron）…';
    };
    select.onchange=()=>{
      if(!isCurrent())return;
      filters.frequencyKind=select.value;filters.frequencyMinutes='';filters.frequencyCron='';value.value='';unit.value='1';cron.value='';labelSelection();close();open();onChange();
    };
    select.addEventListener('focus',open);
    get('orgFrequencyApply').onclick=()=>{
      if(!isCurrent())return;
      try{
        const kind=select.value;
        const minutes=kind==='interval'?intervalMinutes(value.value,unit.value):'';
        const expression=kind==='cron'?String(cron.value||'').trim().replace(/\s+/g,' ').toUpperCase():'';
        filters.frequencyKind=kind;filters.frequencyMinutes=minutes;filters.frequencyCron=expression;labelSelection();close();onChange();
      }catch(failure){error.textContent=failure.message;error.hidden=false;}
    };
    get('orgFrequencyClose').onclick=close;
    panel.addEventListener('keydown',event=>{if(event.key==='Escape'){event.preventDefault();close();}else if(event.key==='Enter'&&event.target?.tagName!=='BUTTON'){event.preventDefault();get('orgFrequencyApply').onclick();}});
    return {close};
  }
  return {AUTHORIZATION_STATUSES,authorizationValue,authorizationLabel,intervalMinutes,authorizationOptions,frequencyControl,bindFrequency};
});
