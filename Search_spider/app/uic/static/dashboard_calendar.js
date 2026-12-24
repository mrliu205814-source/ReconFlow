(function () {
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});


  const categories = [
    ['signed', '签约'],
    ['pov_testing', 'POV'],
    ['testing', '测试'],
    ['presales', '推广'],
    ['unconfigured', '未配置'],
  ];
  const weekdays = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
  const preferences = {anchor: '', scale: 'month', view: 'calendar', count: 'tasks', showEmpty: false, filters: {q:'',module_code:'',engagement_status:'',owner_user_id:''}};
  const platformNames = surveyPlatforms.labels;

  function ownerKey(row) {
    return row.owner_user_id == null ? `name:${row.owner_name || '—'}` : `id:${row.owner_user_id}`;
  }

  function institutionKey(row) {
    return row.institution_id == null ? `name:${row.institution_name}` : `id:${row.institution_id}`;
  }

  function platformLabel(value) {
    const [kind, code] = value.split(':', 2);
    return `${kind === 'search' ? '搜索' : '测绘'} · ${platformNames[code] || code.toUpperCase()}`;
  }

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, character => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    })[character]);
  }

  function shanghaiToday() {
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    }).formatToParts(new Date());
    return Object.fromEntries(parts.filter(part => part.type !== 'literal').map(part => [part.type, Number(part.value)]));
  }

  function dateKey(year, month, day) {
    return `${year}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
  }

  function formatShanghai(value) {
    if (!value) return '—';
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) return String(value).replace('T', ' ').slice(0, 16);
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    }).format(parsed);
  }

  function frequencyLabel(task) {
    const minutes = Number(task.interval_minutes || 0);
    return ({once:'仅执行一次',hourly: '每小时', daily: '每天', weekly: '每周',
      interval_hours: `每 ${minutes / 60} 小时`, interval_days: `每 ${minutes / 1440} 天`,
      interval: `每 ${minutes} 分钟`, cron: `Cron：${task.cron_expression || '—'}`})[task.schedule_kind] || '—';
  }

  function configurationGroup(title, rows, kind) {
    if (!rows.length) return `<div class="calendar-task-config-zero">${title}<strong>0 条</strong></div>`;
    const platformCount = kind === 'survey' ? new Set(rows.map(item => item.platform).filter(Boolean)).size : 0;
    const count = `${rows.length} 条${platformCount ? ` · ${platformCount} 个平台` : ''}`;
    return `<details class="calendar-task-config-group"><summary><span>${title}</span><strong>${count}</strong><span class="calendar-task-expand">展开</span></summary><div class="calendar-task-config-list">${rows.map(item => kind === 'survey'
      ? `<div class="calendar-task-config-item"><b>${escapeHtml(platformNames[String(item.platform || '').toLowerCase()] || item.platform || '未指定平台')}</b><code>${escapeHtml(item.query || `测绘语句 #${item.survey_query_id}`)}</code></div>`
      : `<div class="calendar-task-config-item"><b>${escapeHtml(item.engine || (item.engines || []).join('、') || '搜索关键词')}</b><code>${escapeHtml(item.keyword || `关键词 #${item.keyword_id}`)}</code></div>`).join('')}</div></details>`;
  }

  function taskDetailMarkup(task, configuration, occurrence, configurationError) {
    const owner = task.owner_snapshot?.display_name || task.owner_snapshot?.username || task.creator_name || '—';
    const modules = (task.module_states || []).map(item => item.display_name || item.module_code).join('、') || occurrence.module_name;
    const saved = configuration?.saved || {};
    const keywords = saved.search || [];
    const surveys = saved.survey || [];
    const fields = [
      ['负责人', owner], ['状态', task.has_active_run ? '执行中' : task.exhausted ? '已达执行上限' : task.enabled ? '已启用' : '已停用'],
      ['执行进度',task.max_runs == null ? '不限次数' : `已执行 ${task.executed_runs ?? 0} / ${task.max_runs} 次`],
      ['所属机构', occurrence.institution_name], ['服务模块', modules],
      ['执行频率', frequencyLabel(task)], ['当天计划', formatShanghai(occurrence.planned_at)],
      ['当前下次执行', formatShanghai(task.next_run_at)],
    ];
    return `<button class="calendar-task-back" type="button" data-calendar-back>← 返回当天计划</button>
      <div class="calendar-task-heading"><strong>${escapeHtml(task.name || occurrence.task_name)}</strong><small>任务编号 ${escapeHtml(task.uic_id || task.schedule_id)}</small></div>
      <div class="calendar-task-fields">${fields.map(([label, value]) => `<div><span>${label}</span><strong>${escapeHtml(value)}</strong></div>`).join('')}</div>
      <div class="calendar-task-config-heading">任务内容 <small>保存时选择，点击数量查看具体内容</small></div>
      ${configurationError
        ? `<div class="calendar-detail-empty">任务内容加载失败：${escapeHtml(configurationError.message || '请重试')} <button type="button" data-calendar-task-retry>重试</button></div>`
        : `${configurationGroup('搜索关键词', keywords, 'search')}${configurationGroup('测绘语句', surveys, 'survey')}`}
      <div class="calendar-task-footer"><p>此处仅供查看；点击“跳转编辑”将在任务中心打开该任务的编辑表单。</p><button type="button" data-calendar-go-task ${task.can_manage === false ? 'disabled title="当前账号无权编辑该任务"' : ''}>跳转编辑</button></div>`;
  }

  function iso(date) { return date.toISOString().slice(0, 10); }
  function parseDate(value) { return new Date(`${value}T00:00:00Z`); }
  function validDate(value) {
    return /^\d{4}-\d{2}-\d{2}$/.test(value || '') && value >= '1900-01-01' && value <= '2100-12-31'
      && !Number.isNaN(parseDate(value).getTime()) && iso(parseDate(value)) === value;
  }
  function clampDate(value) { return value < '1900-01-01' ? '1900-01-01' : value > '2100-12-31' ? '2100-12-31' : value; }
  function addDays(value, count) { const date = parseDate(value); date.setUTCDate(date.getUTCDate() + count); return iso(date); }
  function dateRange(anchor, scale) {
    const date = parseDate(anchor);
    if (scale === 'week') {
      const monday = addDays(anchor, -((date.getUTCDay() + 6) % 7));
      return {start:clampDate(monday), end:clampDate(addDays(monday, 6))};
    }
    return {start:dateKey(date.getUTCFullYear(),date.getUTCMonth()+1,1),end:iso(new Date(Date.UTC(date.getUTCFullYear(),date.getUTCMonth()+1,0)))};
  }
  function shiftDate(anchor, unit, count) {
    if (unit === 'week') return clampDate(addDays(anchor, count * 7));
    const date = parseDate(anchor);
    const target = new Date(Date.UTC(date.getUTCFullYear() + (unit === 'year' ? count : 0),date.getUTCMonth() + (unit === 'month' ? count : 0),1));
    const last = new Date(Date.UTC(target.getUTCFullYear(),target.getUTCMonth()+1,0)).getUTCDate();
    target.setUTCDate(Math.min(date.getUTCDate(),last));
    return clampDate(iso(target));
  }
  function rangeDates(range) {
    const dates = [];
    for (let date = range.start; date <= range.end; date = addDays(date, 1)) dates.push(date);
    return dates;
  }
  function requestParams(filters, scope) {
    const params = new URLSearchParams();
    for (const [key,value] of Object.entries({...filters,...scope})) if (value !== '' && value != null) params.set(key, String(value).trim());
    return params;
  }
  function countNumber(value) { return Math.max(0, Number(value) || 0); }
  function countButtons(date, summary, state, moduleCode = '') {
    const institutionMode = state.count === 'institutions';
    const counts = summary?.[institutionMode ? 'institutions_by_status' : 'task_by_status'] || {};
    return categories.map(([key,label]) => {
      const number = countNumber(counts[key]);
      return `<button type="button" class="calendar-count calendar-status-${key}" data-calendar-day="${date}" data-module="${escapeHtml(moduleCode)}" data-status="${key}" ${number ? '' : 'disabled'} aria-label="${escapeHtml(`${date}，${label} ${number}${institutionMode ? ' 家机构' : ' 次计划执行'}`)}"><span>${label}</span><b>${number}</b></button>`;
    }).join('');
  }
  function dayMarkup(date, summary, state, inRange, today) {
    const institutions = state.count === 'institutions';
    const total = countNumber(summary?.[institutions ? 'institution_total' : 'task_total']);
    return `<div class="calendar-day${inRange ? '' : ' calendar-day-outside'}${date === today ? ' is-today' : ''}"><div class="calendar-day-top"><strong>${Number(date.slice(8))}</strong>${inRange ? `<button type="button" class="calendar-day-total" data-calendar-total data-calendar-day="${date}" ${total ? '' : 'disabled'} title="${institutions ? '当天机构总数跨模块、跨分类去重，各类不可相加' : '当天计划执行次数合计'}">${total} ${institutions ? '家机构' : '次计划'}</button>` : ''}</div>${inRange ? countButtons(date,summary,state) : ''}</div>`;
  }
  function calendarMarkup(state, data) {
    const range = dateRange(state.anchor,state.scale);
    let dates = rangeDates(range);
    if (state.scale === 'month') {
      const offset = (parseDate(range.start).getUTCDay()+6)%7;
      dates = Array.from({length:Math.ceil((offset+dates.length)/7)*7},(_,index)=>addDays(range.start,index-offset));
    }
    const today = shanghaiToday(); const todayText = dateKey(today.year,today.month,today.day);
    return `<div class="calendar-scroll" data-calendar-scroll><div class="calendar-weekdays">${weekdays.map(label=>`<span>${label}</span>`).join('')}</div><div class="calendar-grid">${dates.map(date=>dayMarkup(date,data.days?.[date],state,date>=range.start&&date<=range.end,todayText)).join('')}</div></div>`;
  }
  function ganttMarkup(state, data) {
    const dates = rangeDates(dateRange(state.anchor,state.scale));
    const today = shanghaiToday(); const todayText = dateKey(today.year,today.month,today.day);
    const summaries = new Map((data.module_summaries || []).map(module=>[module.module_code,module]));
    const definitions = new Map((data.modules || []).map(module=>[module.module_code,module.display_name]));
    summaries.forEach((module,key)=>{if(!definitions.has(key))definitions.set(key,module.module_name);});
    const modules = [...definitions].filter(([code])=>(!state.filters.module_code||state.filters.module_code===code)&&(state.showEmpty||countNumber(summaries.get(code)?.task_total)>0));
    const dateClass = date => `${[0,6].includes(parseDate(date).getUTCDay()) ? 'weekend' : ''}${date===todayText ? ' is-today' : ''}`;
    return `<div class="calendar-gantt-scroll" data-calendar-scroll><table class="calendar-gantt" aria-label="按服务模块的每日${state.count==='tasks'?'任务数':'机构数'}"><thead><tr><th class="calendar-module-col" scope="col">服务模块 / 每日${state.count==='tasks'?'任务数':'机构数'}</th>${dates.map(date=>`<th scope="col" class="${dateClass(date)}">${date.slice(5)}<span>${weekdays[(parseDate(date).getUTCDay()+6)%7]}${date===todayText?' · 今天':''}</span></th>`).join('')}</tr></thead><tbody>${modules.map(([code,name])=>{
      const summary = summaries.get(code) || {};
      return `<tr><th scope="row" class="calendar-module-col"><strong>${escapeHtml(name)}</strong><p>${countNumber(summary.institution_total)} 家机构 · ${countNumber(summary.task_total)} 次计划执行</p></th>${dates.map(date=>`<td class="${dateClass(date)}">${countButtons(date,summary.days?.[date],state,code)}</td>`).join('')}</tr>`;
    }).join('') || `<tr><td colspan="${dates.length+1}">当前筛选范围没有计划模块，可打开“显示无计划模块”。</td></tr>`}</tbody></table></div>`;
  }
  function groupOccurrences(rows) {
    const institutions = new Map();
    for (const row of rows) {
      const key = institutionKey(row);
      if (!institutions.has(key)) institutions.set(key,{key,name:row.institution_name,count:0,taskMap:new Map()});
      const institution = institutions.get(key); institution.count++;
      const scheduleKey = String(row.schedule_id);
      if (!institution.taskMap.has(scheduleKey)) institution.taskMap.set(scheduleKey,{row,count:0,times:[],modules:[],moduleStatuses:[]});
      const task = institution.taskMap.get(scheduleKey);task.count++;
      const time = String(row.planned_at || '').slice(11,16);
      if (!task.times.includes(time)) task.times.push(time);
      if (!task.modules.includes(row.module_name || row.module_code)) task.modules.push(row.module_name || row.module_code);
      if (!task.moduleStatuses.some(pair=>pair.module_code===row.module_code && pair.status===(row.engagement_status || 'unconfigured'))) {
        task.moduleStatuses.push({module_code:row.module_code,module_name:row.module_name || row.module_code,status:row.engagement_status || 'unconfigured'});
      }
    }
    return [...institutions.values()].map(group=>({...group,tasks:[...group.taskMap.values()].map(task=>({...task,times:task.times.sort()}))})).sort((a,b)=>String(a.name).localeCompare(String(b.name),'zh-CN'));
  }
  function groupMarkup(groups, expanded = new Set()) {
    let index = 0;
    return groups.map((group,groupIndex)=>`<details class="calendar-org-group" data-calendar-org="${escapeHtml(group.key)}" ${expanded.has(group.key) || !expanded.size && groupIndex===0 ? 'open' : ''}><summary class="calendar-org-title">${escapeHtml(group.name)}<small>${group.tasks.length} 条定时任务 · ${group.count} 次当日计划</small></summary><div class="calendar-org-items">${group.tasks.map(task=>{
      const row = task.row; const taskIndex = index++;
      const moduleStatuses=task.moduleStatuses.map(pair=>`<span class="calendar-status-${escapeHtml(pair.status)}">${escapeHtml(pair.module_name)} · ${escapeHtml(Object.fromEntries(categories)[pair.status] || '未配置')}</span>`).join('');
      return `<article class="calendar-grouped-task"><div class="calendar-grouped-title"><strong>${escapeHtml(row.task_name)}</strong></div><div class="calendar-task-module-statuses">${moduleStatuses}</div><p>负责人 ${escapeHtml(row.owner_name || '—')} · ${escapeHtml(frequencyLabel(row))}</p><details class="calendar-task-times"><summary>当天计划 ${task.count} 次 · ${escapeHtml(task.times[0] || '—')}${task.times.length>1 ? ` 等 ${task.times.length} 个时间` : ''}</summary><p>${task.times.map(escapeHtml).join('、')}</p></details><button type="button" class="calendar-detail-task-action" data-calendar-task-index="${taskIndex}">查看任务详情</button></article>`;
    }).join('')}</div></details>`).join('');
  }

  function mount(root, api, navigate, lifecycle={}) {
    root._uicCalendar?.dispose();
    if (!preferences.anchor) {const today=shanghaiToday();preferences.anchor=dateKey(today.year,today.month,today.day);}
    const state = preferences;
    let disposed = false, request = 0, drawerRequest = 0, data = null, searchTimer = null;
    let loadState = 'loading', loadError = '', chartScroll = {left:0,top:0}, composing = false;
    let closeDrawer = () => {};
    const attached=()=>!disposed&&root.isConnected&&(lifecycle.isActive?.()??true);
    const alive = ticket => attached() && ticket === request;
    let settleReady;
    const ready=new Promise(resolve=>{settleReady=resolve;});
    const notify=(name,value)=>{try{lifecycle[name]?.(value);}catch(_){}};
    const outcome=(status,ticket)=>{
      const result={status,isCurrent:()=>alive(ticket)};
      notify('onOutcome',result);settleReady(result);
    };
    function resetFilters() {
      if(composing)return;
      clearTimeout(searchTimer);Object.keys(state.filters).forEach(key=>state.filters[key]='');state.showEmpty=false;void reload();
    }
    function bindChart() {
      root.querySelectorAll('[data-calendar-reset]').forEach(button=>button.onclick=resetFilters);
      root.querySelectorAll('[data-calendar-day]:not(:disabled)').forEach(button=>button.onclick=()=>openDay(button));
      const retry=root.querySelector('[data-calendar-retry]');if(retry)retry.onclick=()=>void reload('q');
    }
    function syncFilterOptions() {
      if(loadState!=='ready'||!data||composing)return;
      const controls=new Map([...root.querySelectorAll('[data-calendar-filter]')].map(input=>[input.dataset.calendarFilter,input]));
      const definitions=[
        ['module_code','全部服务模块',(data.modules||[]).map(module=>[module.module_code,module.display_name])],
        ['owner_user_id','全部任务负责人',(data.owners||[]).map(owner=>[owner.user_id,owner.display_name])],
      ];
      for(const [key,label,items] of definitions){
        const select=controls.get(key);if(!select)continue;
        const selected=String(state.filters[key]||'');
        const options=`<option value="">${label}</option>${items.map(([value,text])=>`<option value="${escapeHtml(value)}" ${String(value)===selected?'selected':''}>${escapeHtml(text)}</option>`).join('')}`;
        if(select.innerHTML!==options)select.innerHTML=options;
        select.value=selected;
      }
    }
    function paintChart() {
      if(disposed||!root.isConnected)return;
      syncFilterOptions();
      closeDrawer();
      const previous=root.querySelector('[data-calendar-scroll]');
      if(previous)chartScroll={left:previous.scrollLeft,top:previous.scrollTop};
      const chart=root.querySelector('[data-calendar-chart]');if(!chart)return;
      const total=data?.task_total??Object.values(data?.days||{}).reduce((sum,day)=>sum+countNumber(day.task_total),0);
      chart.setAttribute('aria-busy',String(loadState==='loading'));
      chart.innerHTML=loadState==='ready'&&data
        ? `${!total?'<div class="calendar-empty-scope">当前范围暂无计划，可调整日期或<button type="button" data-calendar-reset>重置筛选</button>。</div>':''}${state.view==='calendar'?calendarMarkup(state,data):ganttMarkup(state,data)}`
        : loadState==='error'
          ? `<div class="calendar-load-error" role="alert">任务安排加载失败：${escapeHtml(loadError)} <button type="button" data-calendar-retry>重试</button></div>`
          : '<div class="calendar-loading" role="status">正在加载任务安排…</div>';
      const current=root.querySelector('[data-calendar-scroll]');if(current){current.scrollLeft=chartScroll.left;current.scrollTop=chartScroll.top;}
      const range=dateRange(state.anchor,state.scale),summary=root.querySelector('.calendar-workspace-note > span');
      if(summary)summary.textContent=`${range.start} 至 ${range.end}${loadState==='ready'&&data?` · ${data.institution_total==null?'':`${countNumber(data.institution_total)} 家机构 · `}${countNumber(total)} 次计划执行`:''}`;
      bindChart();
    }
    const segment = (key,items,label) => `<div class="calendar-segment" role="group" aria-label="${label}">${items.map(([value,text])=>`<button type="button" data-calendar-${key}="${value}" aria-pressed="${state[key]===value}" class="${state[key]===value?'active':''}">${text}</button>`).join('')}</div>`;
    const draw = (focusKey = '') => {
      if (disposed || !root.isConnected || composing) return;
      const previous = root.querySelector('[data-calendar-scroll]');
      if(previous)chartScroll={left:previous.scrollLeft,top:previous.scrollTop};
      closeDrawer();
      const range = dateRange(state.anchor,state.scale);
      const select = (key,label,items) => `<label><span>${label}</span><select name="${key}" data-calendar-filter="${key}"><option value="">全部${label}</option>${items.map(([value,text])=>`<option value="${escapeHtml(value)}" ${String(state.filters[key])===String(value)?'selected':''}>${escapeHtml(text)}</option>`).join('')}</select></label>`;
      const total = data?.task_total ?? Object.values(data?.days||{}).reduce((sum,day)=>sum+countNumber(day.task_total),0);
      const unavailableMarkup = loadState==='error'
        ? `<div class="calendar-load-error" role="alert">任务安排加载失败：${escapeHtml(loadError)} <button type="button" data-calendar-retry>重试</button></div>`
        : '<div class="calendar-loading" role="status">正在加载任务安排…</div>';
      root.innerHTML = `<div class="calendar-workspace"><div class="calendar-workspace-head"><div><h2>任务安排</h2><p>按当前配置推算计划 · 北京时间</p></div>${segment('view',[['calendar','日历'],['gantt','甘特图']],'图表视图')}</div><div class="calendar-controls"><div class="calendar-range-tools"><button type="button" data-calendar-nav="prev-year" aria-label="上一年" ${state.anchor.startsWith('1900')?'disabled':''}>&lt;&lt;</button><button type="button" data-calendar-nav="prev-period" aria-label="${state.scale==='month'?'上个月':'上一周'}" ${state.anchor==='1900-01-01'?'disabled':''}>&lt;</button><strong>${state.scale==='month'?`${range.start.slice(0,4)} 年 ${Number(range.start.slice(5,7))} 月`:`${range.start} — ${range.end}`}</strong><button type="button" data-calendar-nav="next-period" aria-label="${state.scale==='month'?'下个月':'下一周'}" ${state.anchor==='2100-12-31'?'disabled':''}>&gt;</button><button type="button" data-calendar-nav="next-year" aria-label="下一年" ${state.anchor.startsWith('2100')?'disabled':''}>&gt;&gt;</button><button type="button" data-calendar-nav="today">今天</button><label class="calendar-date-picker"><span class="calendar-visually-hidden">选择日期</span><input type="date" min="1900-01-01" max="2100-12-31" value="${state.anchor}" data-calendar-date></label></div><div class="calendar-right-tools">${segment('count',[['tasks','按任务数'],['institutions','按机构数']],'统计口径')}${segment('scale',[['month','月'],['week','周']],'时间范围')}</div></div><form class="calendar-filters" data-calendar-form><label class="calendar-search"><span>机构或任务名称</span><input type="search" name="q" data-calendar-filter="q" value="${escapeHtml(state.filters.q)}" placeholder="搜索机构或任务名称"></label>${select('module_code','服务模块',(data?.modules||[]).map(module=>[module.module_code,module.display_name]))}${select('engagement_status','业务分类',categories)}${select('owner_user_id','任务负责人',(data?.owners||[]).map(owner=>[owner.user_id,owner.display_name]))}<button type="button" data-calendar-reset>重置</button><button type="submit" hidden>筛选</button></form><div class="calendar-caption"><div class="calendar-legend">${categories.map(([key,label])=>`<span class="calendar-status-${key}"><i></i>${label}</span>`).join('')}</div>${state.view==='gantt'?`<label class="calendar-show-empty"><input type="checkbox" data-calendar-empty ${state.showEmpty?'checked':''}> 显示无计划模块</label>`:''}</div><div data-calendar-chart aria-live="polite" aria-busy="${loadState==='loading'}">${loadState==='ready' && data ? `${!total?'<div class="calendar-empty-scope">当前范围暂无计划，可调整日期或<button type="button" data-calendar-reset>重置筛选</button>。</div>':''}${state.view==='calendar'?calendarMarkup(state,data):ganttMarkup(state,data)}`:unavailableMarkup}</div><p class="calendar-workspace-note"><span>${range.start} 至 ${range.end}${loadState==='ready' && data?` · ${data.institution_total == null?'':`${countNumber(data.institution_total)} 家机构 · `}${countNumber(total)} 次计划执行`:''}</span><span>${state.count==='institutions'?'每日机构总数整体去重，各类分别去重，不直接相加。':'任务数按计划执行次数、机构和服务模块统计。'} 计划不代表实际完成。</span></p><div class="calendar-drawer" data-calendar-drawer hidden><div class="calendar-drawer-backdrop" data-calendar-close></div><aside class="calendar-drawer-card" role="dialog" aria-modal="true" aria-labelledby="calendarDrawerTitle"><div class="calendar-drawer-head"><div><span data-calendar-drawer-eyebrow>当日计划</span><h2 id="calendarDrawerTitle"></h2></div><button type="button" data-calendar-close aria-label="关闭明细">×</button></div><div class="calendar-drawer-body" data-calendar-detail></div></aside></div></div>`;
      const currentScroll = root.querySelector('[data-calendar-scroll]');
      if(currentScroll){currentScroll.scrollLeft=chartScroll.left;currentScroll.scrollTop=chartScroll.top;}
      root.querySelectorAll('[data-calendar-nav]').forEach(button=>button.onclick=()=>{
        if(composing)return;
        const action=button.dataset.calendarNav;
        if(action==='today'){const today=shanghaiToday();state.anchor=dateKey(today.year,today.month,today.day);}
        else state.anchor=shiftDate(state.anchor,action.includes('year')?'year':state.scale,action.startsWith('prev')?-1:1);
        void reload();
      });
      root.querySelector('[data-calendar-date]').onchange=event=>{if(composing)return;if(validDate(event.target.value)){state.anchor=event.target.value;void reload();}else event.target.value=state.anchor;};
      for(const key of ['view','count','scale'])root.querySelectorAll(`[data-calendar-${key}]`).forEach(button=>button.onclick=()=>{if(composing)return;state[key]=button.dataset[`calendar${key[0].toUpperCase()+key.slice(1)}`];if(key==='scale')void reload();else draw(`data-calendar-${key}="${state[key]}"`);});
      const applyFilters=()=>{if(composing)return;clearTimeout(searchTimer);root.querySelectorAll('[data-calendar-filter]').forEach(input=>state.filters[input.dataset.calendarFilter]=input.value);void reload('q');};
      root.querySelector('[data-calendar-form]').onsubmit=event=>{event.preventDefault();applyFilters();};
      root.querySelectorAll('[data-calendar-filter]').forEach(input=>{
        if(input.dataset.calendarFilter==='q'){
          const invalidateSearch=()=>{state.filters.q=input.value;clearTimeout(searchTimer);++request;notify('onLoading');loadState='loading';loadError='';paintChart();};
          input.oncompositionstart=()=>{composing=true;invalidateSearch();};
          input.oncompositionend=()=>{composing=false;invalidateSearch();searchTimer=setTimeout(applyFilters,350);};
          input.oninput=event=>{if(event?.isComposing)composing=true;invalidateSearch();if(!composing)searchTimer=setTimeout(applyFilters,350);};
        }
        else input.onchange=applyFilters;
      });
      const emptyToggle=root.querySelector('[data-calendar-empty]');if(emptyToggle)emptyToggle.onchange=()=>{if(composing)return;state.showEmpty=emptyToggle.checked;draw('data-calendar-empty');};
      bindChart();
      if(focusKey)root.querySelector(focusKey==='q'?'[data-calendar-filter="q"]':`[${focusKey}]`)?.focus({preventScroll:true});
    };
    const reload = async (focusKey='') => {
      if(composing||disposed)return;
      clearTimeout(searchTimer);
      const ticket=++request;loadState='loading';loadError='';closeDrawer();
      notify('onLoading');
      const range=dateRange(state.anchor,state.scale);
      const refresh=()=>focusKey==='q'?paintChart():draw(focusKey);
      refresh();
      try {
        const url=`/api/uic/calendar?${requestParams(state.filters,range)}`;
        for(let attempt=0;alive(ticket);attempt++){
          try {
            const result=await api(url);
            if(!alive(ticket)){if(!attached())outcome('cancelled',ticket);return;}
            data=result;loadState='ready';refresh();outcome('applied',ticket);return;
          }catch(error){
            if(error?.code!=='CALENDAR_PREPARING'||attempt>=12)throw error;
            if(!alive(ticket))return;
            await new Promise(resolve=>setTimeout(resolve,1000));
          }
        }
      }catch(error){
        if(!alive(ticket)){if(!attached())outcome('cancelled',ticket);return;}
        if(error?.name==='AbortError'){outcome('cancelled',ticket);return;}
        loadState='error';loadError=error.message || '请重试';refresh();
        outcome('error',ticket);
      }
    };
    function openDay(opener) {
      if(loadState!=='ready')return;
      closeDrawer();
      const drawer=root.querySelector('[data-calendar-drawer]'),body=root.querySelector('[data-calendar-detail]');
      const date=opener.dataset.calendarDay;
      const filters={...state.filters};
      if(opener.dataset.module)filters.module_code=opener.dataset.module;
      if(opener.dataset.status)filters.engagement_status=opener.dataset.status;
      const title=root.querySelector('#calendarDrawerTitle'),eyebrow=root.querySelector('[data-calendar-drawer-eyebrow]');
      const statusName=Object.fromEntries(categories)[filters.engagement_status] || '全部业务分类';
      const parentRequest=request;let rows=null,groups=[],dayScroll=0,taskIndex=null;
      const expanded=new Set();
      drawer.hidden=false;
      const valid=ticket=>!disposed&&root.isConnected&&!drawer.hidden&&ticket===drawerRequest&&parentRequest===request;
      const keydown=event=>{
        if(event.key==='Escape'){event.preventDefault();closeDrawer();}
        if(event.key==='Tab'){
          const focusable=[...drawer.querySelectorAll('button:not(:disabled),summary,input,select,a[href]')].filter(node=>node.getClientRects().length);
          const first=focusable[0],last=focusable.at(-1);
          if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus();}
          else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus();}
        }
      };
      closeDrawer=()=>{drawer.hidden=true;++drawerRequest;document.removeEventListener('keydown',keydown);drawer.onclick=null;if(!disposed&&opener.isConnected)opener.focus({preventScroll:true});closeDrawer=()=>{};};
      document.addEventListener('keydown',keydown);
      drawer.onclick=event=>{if(event.target.closest('[data-calendar-close]'))closeDrawer();};
      drawer.querySelector('.calendar-drawer-head button').focus({preventScroll:true});
      const showDay=async()=>{
        const ticket=++drawerRequest;title.textContent=date;eyebrow.textContent=`当日计划 · ${statusName}`;
        body.innerHTML='<div class="calendar-detail-loading">正在加载当天计划…</div>';
        if(!rows){try{const result=await api(`/api/uic/calendar/day?${requestParams(filters,{date})}`);if(!valid(ticket))return;rows=result.occurrences||[];groups=groupOccurrences(rows);}catch(error){if(valid(ticket)){body.innerHTML=`<div class="calendar-detail-empty" role="alert">${escapeHtml(error.message||'当天计划加载失败')} <button type="button" data-calendar-day-retry>重试</button></div>`;body.querySelector('button').onclick=()=>void showDay();}return;}}
        if(!valid(ticket))return;
        body.innerHTML=`<div class="calendar-drawer-summary"><div><strong>${groups.length}</strong><span>家去重机构</span></div><div><strong>${rows.length}</strong><span>次计划执行</span></div></div>${groups.length?groupMarkup(groups,expanded):'<div class="calendar-detail-empty">当前筛选下这一天没有计划。</div>'}`;
        body.querySelectorAll('[data-calendar-org]').forEach(details=>details.ontoggle=()=>{if(details.open)expanded.add(details.dataset.calendarOrg);else expanded.delete(details.dataset.calendarOrg);});
        const tasks=groups.flatMap(group=>group.tasks);
        body.querySelectorAll('[data-calendar-task-index]').forEach(button=>button.onclick=()=>{taskIndex=Number(button.dataset.calendarTaskIndex);dayScroll=body.scrollTop;void showTask(tasks[taskIndex].row);});
        body.scrollTop=dayScroll;
        if(taskIndex!==null)body.querySelector(`[data-calendar-task-index="${taskIndex}"]`)?.focus({preventScroll:true});
      };
      const showTask=async row=>{
        const ticket=++drawerRequest;eyebrow.textContent=`${date} · ${statusName}`;title.textContent='任务详情';body.scrollTop=0;
        body.innerHTML='<button type="button" class="calendar-task-back" data-calendar-back>← 返回当天计划</button><div class="calendar-detail-loading">正在加载任务详情…</div>';
        body.querySelector('[data-calendar-back]').onclick=()=>void showDay();
        const [taskResult,configurationResult]=await Promise.allSettled([api(`/api/uic/scheduled-tasks/${encodeURIComponent(row.schedule_id)}`),api(`/api/uic/scheduled-tasks/${encodeURIComponent(row.schedule_id)}/configuration-detail`)]);
        if(!valid(ticket))return;
        if(taskResult.status==='rejected')body.innerHTML=`<button type="button" class="calendar-task-back" data-calendar-back>← 返回当天计划</button><div class="calendar-detail-empty" role="alert">${escapeHtml(taskResult.reason?.message||'任务详情加载失败')} <button type="button" data-calendar-task-retry>重试</button></div>`;
        else {
          const task=taskResult.value.scheduled_task || taskResult.value;
          const configuration=configurationResult.status==='fulfilled'?(configurationResult.value.configuration_detail || configurationResult.value):null;
          body.innerHTML=taskDetailMarkup(task,configuration,row,configurationResult.status==='rejected'?configurationResult.reason:null);
          const edit=body.querySelector('[data-calendar-go-task]');
          if(edit)edit.onclick=()=>{if(task.can_manage===false)return;closeDrawer();navigate('tasks',row.schedule_id,'edit');};
        }
        body.querySelector('[data-calendar-back]').onclick=()=>void showDay();
        body.querySelector('[data-calendar-task-retry]')?.addEventListener('click',()=>void showTask(row));
        body.querySelector('[data-calendar-back]').focus({preventScroll:true});
      };
      void showDay();
    }
    const controller={ready,dispose(){if(disposed)return;disposed=true;++request;++drawerRequest;clearTimeout(searchTimer);closeDrawer();outcome('cancelled',request);if(root._uicCalendar===controller)delete root._uicCalendar;},reload};
    root._uicCalendar=controller;
    void reload();
    return controller;
  }

  const exported = {frequencyLabel,taskDetailMarkup,mount,dateRange,shiftDate,validDate,dayMarkup,ganttMarkup,groupOccurrences,groupMarkup,requestParams,escapeHtml};
  globalThis.UICDashboardCalendar = exported;
  if(typeof module==='object'&&module.exports)module.exports=exported;
})();
