(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
  root.UICScheduleFrequency = api;
}(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const OPTIONS = Object.freeze([
    ['once', '仅执行一次'],
    ['hourly', '1 小时一次'],
    ['daily', '1 天一次'],
    ['weekly', '1 周一次'],
    ['monthly', '1 月一次'],
    ['interval', '自定义分钟数'],
    ['interval_hours', '自定义小时数'],
    ['interval_days', '自定义天数'],
    ['cron', 'Cron 表达式'],
  ]);

  function numberOrNull(value) {
    if (value === null || value === undefined || String(value).trim() === '') return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  function parseMaxRuns(value) {
    if (value === null || value === undefined || String(value).trim() === '') return null;
    const number = Number(value);
    if (!/^\d+$/.test(String(value).trim()) || !Number.isInteger(number) || number < 1 || number > 2147483647) throw new Error('执行次数须为 1～2147483647 的整数，留空表示持续执行');
    return number;
  }

  function limitField(value, escapeHtml = String) {
    return `<div class="field"><label>执行次数上限（选填）</label><input class="input" type="number" name="max_runs" min="1" max="2147483647" step="1" value="${escapeHtml(String(value ?? ''))}" placeholder="留空表示持续执行"><div class="hint" data-run-limit-hint>留空持续执行，达到上限自动停用。首次实际发起计一次，重试不重复计数。</div></div>`;
  }

  function bindLimit(form, kindControl, initialKind) {
    const input = form.elements.namedItem('max_runs');
    let repeatValue = initialKind === 'once' ? (input.dataset.repeatMaxRuns || '') : input.value, previousKind = initialKind;
    const validate = () => {try {parseMaxRuns(input.value);input.setCustomValidity('');} catch(error) {input.setCustomValidity(error.message);}};
    const update = () => {
      const once = kindControl.value === 'once';
      if (once && previousKind !== 'once') repeatValue = input.value;
      if (!once && previousKind === 'once') input.value = repeatValue;
      if (once) input.value = '1';
      // Disabling a focused control can synchronously dispatch change again.
      // Publish the transition before that event can re-enter this handler.
      input.dataset.repeatMaxRuns = repeatValue;previousKind = kindControl.value;input.disabled = once;validate();
    };
    input.addEventListener('input', () => {if(!input.disabled){repeatValue=input.value;input.dataset.repeatMaxRuns=repeatValue;}validate();});update();return update;
  }

  function persistedUnitValue(minutesValue, unitMinutes, maximumUnits) {
    const minutes = numberOrNull(minutesValue);
    if (minutes === null || !Number.isInteger(minutes)) return null;
    if (minutes < unitMinutes || minutes > unitMinutes * maximumUnits || minutes % unitMinutes !== 0) return null;
    return minutes / unitMinutes;
  }

  function renderOptions(selectedKind, escapeHtml) {
    const escape = typeof escapeHtml === 'function' ? escapeHtml : String;
    return OPTIONS.map(function ([kind, text]) {
      return `<option value="${escape(kind)}" ${selectedKind === kind ? 'selected' : ''}>${escape(text)}</option>`;
    }).join('');
  }

  function serialize(source) {
    const value = source || {};
    const kind = value.kind;
    return {
      kind: kind,
      ...(kind === 'once' ? {max_runs:1} : Object.prototype.hasOwnProperty.call(value, 'max_runs') ? {max_runs:parseMaxRuns(value.max_runs)} : {}),
      interval_minutes: kind === 'interval' ? numberOrNull(value.interval_minutes) : null,
      interval_hours: kind === 'interval_hours' ? numberOrNull(value.interval_hours) : null,
      interval_days: kind === 'interval_days' ? numberOrNull(value.interval_days) : null,
      cron_expression: kind === 'cron' ? (value.cron_expression == null ? '' : String(value.cron_expression)) : null,
    };
  }

  function editValue(task, kind) {
    const value = task || {};
    if (value.schedule_kind !== kind) return null;
    const minutes = numberOrNull(value.interval_minutes);
    if (minutes === null) return null;
    if (kind === 'interval_hours') return persistedUnitValue(minutes, 60, 8760);
    if (kind === 'interval_days') return persistedUnitValue(minutes, 1440, 365);
    return minutes;
  }

  function visibleFields(kind) {
    return {
      minutes: kind === 'interval',
      hours: kind === 'interval_hours',
      days: kind === 'interval_days',
      cron: kind === 'cron',
    };
  }

  function validateCron(expression) {
    const clean=String(expression || '').trim().replace(/\s+/g,' '),parts=clean.toUpperCase().split(' ');
    const invalid=()=>{throw new Error('Cron 表达式必须是合法的 5 段格式');};
    const tooFrequent=()=>{throw new Error('Cron 的触发间隔不能少于 5 分钟');};
    if(parts.length!==5)invalid();
    let deferWrappedCadence=false;
    const bounds=[[0,59],[0,23],[1,31],[1,12],[0,6]];
    const months=Object.fromEntries('JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split(' ').map((name,index)=>[name,index+1]));
    const weekdays=Object.fromEntries('SUN MON TUE WED THU FRI SAT'.split(' ').map((name,index)=>[name,index]));
    const fields=parts.map((part,index)=>{
      const [min,max]=bounds[index],values=new Set(),nthValues=new Set(),plainValues=new Set();let special=false,random=false;
      const number=raw=>{
        let value=/^\d+$/.test(raw)?Number(raw):(index===3?months:index===4?weekdays:{})[raw];
        if(index===4&&value===7)value=0;
        if(!Number.isInteger(value)||value<min||value>max)invalid();return value;
      };
      const rangeValues=(range,step=1,stepped=false)=>{
        if(!Number.isSafeInteger(step)||step<1)invalid();
        if(range==='*')return Array.from({length:max-min+1},(_,offset)=>min+offset).filter((_,offset)=>offset%step===0);
        const bands=range.split('-');if(bands.length>2)invalid();
        const low=number(bands[0]),high=bands.length===2?(index===2&&bands[1]==='L'?31:number(bands[1])):stepped?max:low;
        if(bands.length===2&&low>high&&stepped)deferWrappedCadence=true;
        if(bands.length===1&&!stepped)return [low];
        const length=low===high?max-min+1:low<high?high-low+1:max-low+1+high-min+1;
        return Array.from({length},(_,offset)=>low===high?min+offset:min+(low-min+offset)%(max-min+1)).filter((_,offset)=>offset%step===0);
      };
      if(part.includes('?')){if(part!=='?'||![2,4].includes(index))invalid();part='*';}
      const randomMatch=/^R(?:\((\d+)-(\d+)\))?(?:\/(\d+))?$/.exec(part);
      if(randomMatch){if(randomMatch[1]&&(number(randomMatch[1])>=number(randomMatch[2])))invalid();if(randomMatch[3]&&Number(randomMatch[3])<1)invalid();return {values:[],wildcard:false,special:true,random:true};}
      for(const term of part.split(',')){
        if(index===2&&term==='L'){special=true;continue;}
        const nearest=index===2?/^(?:(\d+)W|W(\d+))$/.exec(term):null;
        if(nearest){if(part!==term)invalid();number(nearest[1]||nearest[2]);special=true;continue;}
        let range=term,nth=false;
        if(index===4&&/^L\d+$/.test(term)){number(term.slice(1));special=true;continue;}
        if(term.includes('#')){
          const pieces=term.split('#');if(index!==4||pieces.length!==2||!/^\d+$/.test(pieces[1])||Number(pieces[1])<1||Number(pieces[1])>5)invalid();
          range=pieces[0];nth=true;special=true;
        }
        const [base,step,...extra]=range.split('/');if(extra.length||step!==undefined&&!/^\d+$/.test(step))invalid();
        const expanded=rangeValues(base,step===undefined?1:Number(step),step!==undefined);
        expanded.forEach(value=>{values.add(value);(nth?nthValues:plainValues).add(value);});
      }
      if(nthValues.size&&values.size!==7&&[...plainValues].some(value=>!nthValues.has(value)))invalid();
      return {values:[...values].sort((a,b)=>a-b),wildcard:part==='*',special,random};
    });
    // Numeric and named calendars use the server's first-20 rule from local 2026-01-01.
    // Extended L/W/# calendars and random expansion remain croniter's final authority.
    // croniter's stepped wrap alignment is authoritative; do not infer its cadence here.
    if(deferWrappedCadence||fields[0].random||fields[1].random)return clean;
    const slots=fields[1].values.flatMap(hour=>fields[0].values.map(minute=>hour*60+minute));
    if(!slots.length)invalid();
    if(fields.some(field=>field.special)){
      const first=slots.slice(0,20);if(first.some((point,index)=>index&&point-first[index-1]<5))tooFrequent();return clean;
    }
    const start=Date.UTC(2026,0,1),dayMinutes=1440;let previous=null,count=0;
    for(let day=0;day<366*200&&count<20;day++){
      const date=new Date(start+day*86400000);if(!fields[3].values.includes(date.getUTCMonth()+1))continue;
      const dom=fields[2].values.includes(date.getUTCDate()),dow=fields[4].values.includes(date.getUTCDay());
      const matches=fields[2].wildcard?dow:fields[4].wildcard?dom:dom||dow;if(!matches)continue;
      for(const slot of slots){const point=day*dayMinutes+slot;if(point===0)continue;if(previous!==null&&point-previous<5)tooFrequent();previous=point;if(++count===20)break;}
    }
    if(count<20)invalid();return clean;
  }

  function label(task) {
    const value = task || {};
    const kind = value.schedule_kind;
    const minutes = numberOrNull(value.interval_minutes);
    if (kind === 'once') return '仅执行一次';
    if (kind === 'hourly') return '每小时';
    if (kind === 'daily') return '每天';
    if (kind === 'weekly') return '每周一次';
    if (kind === 'monthly') return '每月一次';
    if (kind === 'interval') return minutes === null ? '固定间隔' : `每 ${minutes} 分钟`;
    if (kind === 'interval_hours') {
      const hours = persistedUnitValue(minutes, 60, 8760);
      return hours === null ? '自定义小时数' : `每 ${hours} 小时`;
    }
    if (kind === 'interval_days') {
      const days = persistedUnitValue(minutes, 1440, 365);
      return days === null ? '自定义天数' : `每 ${days} 天`;
    }
    if (kind === 'cron') return 'Cron 表达式';
    return kind || '未配置';
  }

  return Object.freeze({renderOptions, serialize, editValue, visibleFields, label, parseMaxRuns, limitField, bindLimit, validateCron});
}));
