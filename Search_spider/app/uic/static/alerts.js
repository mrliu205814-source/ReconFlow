(() => {
'use strict';
const root = '/api/uic/alerts';
const cats = ['系统资源','系统服务','外部接口','任务执行','审核下发','任务调度'];
const labels = ['严重','警告','提示'];
const states = {active:'持续异常',recovered:'已恢复',handled:'已处理'};
const template = `<div class="panel">
<div class="row between topline"><div class="tabs" id="al-tabs"></div><div class="row"><small class="syncText" id="al-sync"></small><button data-do="refresh" id="al-refresh">刷新</button></div></div>
<div class="filters"><div class="search" id="al-find"><input type="search" id="al-q" placeholder="搜索告警、机构、任务 ID" aria-label="搜索告警、机构、任务 ID"></div>
<select id="al-category" aria-label="告警类别"></select><select id="al-level" aria-label="告警等级"><option value="">全部等级</option><option>严重</option><option>警告</option><option>提示</option></select>
<select id="al-period" aria-label="最近触发时间"><option value="">全部时间</option><option value="1">近24小时</option><option value="7">近7天</option><option value="30">近30天</option></select>
<label class="check"><input type="checkbox" id="al-unread">仅看未读</label>
<button class="link" data-do="reset">重置</button></div>
<div class="tools" id="al-tools"></div>
<div class="scroll"><table><thead><tr><th><input id="al-all" type="checkbox" aria-label="全选本页"></th><th>等级</th><th>告警内容</th><th>类别</th><th>状态</th><th>最近触发 ↓</th><th>操作</th></tr></thead><tbody id="al-rows"></tbody></table></div>
<footer id="al-pager"></footer></div>
<div class="hint row between wrap"><span>每 30 秒自动刷新 · 已恢复、已处理的记录保留 <span id="al-retain">30</span> 天</span><button class="link" data-do="rules">查看监控范围</button></div>
`;
const paths={
bell:'<path d="M18 9a6 6 0 0 0-12 0c0 7-3 6-3 9h18c0-3-3-2-3-9M10 21q2 2 4 0M12 2V1"/>',
refresh:'<path d="M20 10a8 8 0 1 0-1 6M20 4v6h-6"/>',
search:'<circle cx="10.5" cy="10.5" r="7.2"/><path d="m16 16 5 5"/>',
more:'<path d="M5 12h.1m6.9 0h.1m6.9 0h.1" stroke-width="3.5"/>',
close:'<path d="M6 6l12 12M18 6 6 18"/>',
trash:'<path d="M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7"/>',
check:'<path d="m4 12 5 5L20 6"/>',
lv0:'<circle cx="12" cy="12" r="9"/><path d="M12 7v6m0 4v-.2"/>',
lv1:'<path d="M10.4 4a1.8 1.8 0 0 1 3.2 0l8 14a1.7 1.7 0 0 1-1.5 2.5H3.9a1.7 1.7 0 0 1-1.5-2.5zM12 9v4m0 4v-.2"/>',
lv2:'<circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-10v.2"/>'}
const icon=k=>`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[k]}</svg>`

const date = seconds => new Date(seconds*1000).toLocaleString('zh-CN',{hour12:false});
function stamp(seconds, precise=false) {
  const d = new Date(seconds*1000), p = n=>String(n).padStart(2,'0');
  const day = !precise && d.toDateString()===new Date().toDateString()?'今天':p(d.getMonth()+1)+'-'+p(d.getDate());
  return day+' '+p(d.getHours())+':'+p(d.getMinutes())+(precise?':'+p(d.getSeconds()):'');
}
const tag = a=>`<span class="tag lv${a.severity}">${icon('lv'+a.severity)}${labels[a.severity]}</span>`;
const status = a=>`<span class="state st${Object.keys(states).indexOf(a.state)}">${states[a.state]}</span>`;
const title = a=>a.title+(a.rule_id===35 && a.summary.match(/HTTP \d{3}/)?' · '+a.summary.match(/HTTP \d{3}/)[0]:'');
const summary = a=>(a.category===4 && a.hit_count>1?'最近一次 · ':'')+a.summary;
const ref = a=>({alert_id:a.alert_id,version:a.version});
const btn=(op,text,id='',cls='link',disabled=false)=>`<button type="button" class="${cls}" data-do="${op}" data-id="${id}" ${disabled?'disabled':''}>${text}</button>`;

function controller({api,toast,escapeHtml:esc,user,renderPage,openTask}) {
  const host=document.createElement('div'), layer=document.createElement('div');
  host.className=layer.className='uic-alerts';
  host.innerHTML=`<button class="bell" aria-label="告警通知" data-do="bell">${icon('bell')}</button>`;
  document.querySelector('.top-actions').prepend(host);
  layer.innerHTML='<div id="al-pop" class="pop" hidden></div><dialog id="al-info" class="drawer"></dialog><dialog id="al-confirm"></dialog>';
  document.body.append(layer);
  const $=id=>document.getElementById('al-'+id);
  const pop=$('pop'), info=$('info'), confirm=$('confirm'), bell=host.firstChild;
  let main=null,tab='',page=1,list=[],recent=[],menu='',level='',generation=0,popRequest=0,detailRequest=0;
  let alive=true, debounce, pending=null, busy=false, badgeRequest=0, links=[];
  const picked=new Map();
  const actions=(body)=>api(root+'/actions',{method:'POST',body});
  const query=()=>({state:tab,category:$('category').value,level:$('level').selectedIndex?String($('level').selectedIndex-1):'',
    days:$('period').value,unread:$('unread').checked?'1':'',q:$('q').value.trim()});
  async function badge() {
    const version=++badgeRequest;
    try {
      const data=await api(root+'/summary');
      if(!alive||version!==badgeRequest)return;
      bell.innerHTML=icon('bell')+(data.unread?`<span class="badge" style="background:${['#dc3333','#cc6900','#1769d2'][data.top]}">${data.unread>99?'99+':data.unread}</span>`:'');
      bell.title='未读告警 '+data.unread+' 条';
    } catch {
      if(alive)bell.title='告警刷新失败，点击重试';
    }
  }
  function closeMenu() {pop.hidden=true;menu='';popRequest++;}
  async function notifications() {
    const version=++popRequest;
    menu='bell';
    pop.className='pop';pop.style.cssText='';pop.hidden=false;
    const data=await api(root+'?'+new URLSearchParams({size:5,level}));
    if(!alive||popRequest!==version)return;
    recent=data.items;
    pop.innerHTML=`<div class="pophead row between"><h2>告警通知</h2>${btn('bellRead','全部标为已读','','link',!data.unread)}</div>
      <div class="tabs">${['全部',...labels].map((s,i)=>btn('level',s,i===0?'':i-1,level===(i===0?'':String(i-1))?'on':'')).join('')}</div>
      <div class="recent">${recent.map(a=>`<div class="notice ${a.seen<a.version?'new':''}" data-do="detail" data-id="${a.alert_id}">
      <div class="row">${tag(a)}${btn('detail',esc(title(a)),a.alert_id,'title')}<time>${stamp(a.last_at)}</time></div>
      <small>${esc(summary(a))}</small><div class="row between">${status(a)}${a.state==='active'?btn('handle','标为已处理',a.alert_id):''}</div></div>`).join('')||'<div class="empty">暂无通知</div>'}</div>
      ${btn('center','查看全部告警　›','','popfoot')}`;
  }
  function paint(data) {
    page=data.page;
    list=data.items;
    const counts=data.counts, total=data.total, pages=Math.max(1,Math.ceil(total/8));
    $('tabs').innerHTML=Object.entries({'':'全部',...states}).map(([k,label])=>
      btn('tab',label+' <b>'+(k?counts[k]:Object.values(counts).reduce((a,b)=>a+b,0))+'</b>',k,k===tab?'on':'')).join('');
    const n=picked.size, prefix=n?'':'全部';
    $('tools').innerHTML=`<div class="row">${n?'<strong>已选 '+n+' 条</strong>'+btn('clear','取消选择'):
      '<span class="muted">共 '+total+' 条　<span class="dot"></span> 未读 '+data.unread+' 条</span>'}</div>
      <div class="row">${btn('read',prefix+'标为已读','','',!total)}${n?btn('unread','标为未读','',''):''}
      ${btn('handle',icon('check')+prefix+'标为已处理','',n?'primary':'',n?![...picked.values()].some(a=>a.state==='active'):!counts.active||tab&&tab!=='active')}
      ${btn('delete',icon('trash')+(n?'删除所选':'全部删除'),'','danger',!total)}</div>`;
    const selected=list.filter(a=>picked.has(a.alert_id)).length;
    $('all').checked=!!selected&&selected===list.length;
    $('all').indeterminate=!!selected&&selected<list.length;
    $('all').disabled=!total;
    $('rows').innerHTML=list.map(a=>{
      const id=a.alert_id,checked=picked.has(id);
      return `<tr class="${a.seen<a.version?'new':''} ${checked?'selected':''}">
        <td><input type="checkbox" aria-label="选择${esc(a.title)}" data-select="${id}" ${checked?'checked':''}></td>
        <td>${tag(a)}</td><td>${btn('detail',esc(title(a)),id,'title')}<small>${esc(summary(a))}</small></td>
        <td>${cats[a.category]}</td><td>${status(a)}</td>
        <td title="${date(a.last_at)}">${stamp(a.last_at)}<small>触发 ${a.hit_count} 次</small></td>
        <td><div class="actions">${btn('detail','详情',id)}${a.state==='active'?btn('handle','处理',id):a.seen<a.version?btn('read','标已读',id):btn('unread','标未读',id)}
        <button class="bare" aria-label="更多操作 ${esc(a.title)}" data-do="more" data-id="${id}">${icon('more')}</button></div></td></tr>`;
    }).join('')||'<tr><td colspan="7" class="empty">没有符合条件的告警<br>'+btn('reset','清除筛选条件')+'</td></tr>';
    const nums=Array.from({length:Math.min(5,pages)},(_,i)=>Math.max(1,Math.min(pages-4,page-2))+i);
    $('pager').innerHTML=`<span>共 ${total} 条 · 每页 8 条</span><div class="row">${btn('page','上一页',page-1,'',page===1)}
      ${nums.map(x=>btn('page',x,x,x===page?'page':'')).join('')}${btn('page','下一页',page+1,'',page===pages)}</div>`;
    $('sync').textContent='更新于 '+new Date().toTimeString().slice(0,8);
    $('retain').textContent=data.retention_days;
  }
  let current;
  async function load(){
    if(!main)return;
    const seq=++generation;
    try{
      const data=await api(root+'?'+new URLSearchParams({...query(),page}));
      if(!alive||seq!==generation||!main)return;
      current=data;paint(data);
    }catch(e){
      if(seq===generation&&main){$('tools').textContent='告警读取失败，请刷新重试';$('rows').innerHTML='';$('pager').innerHTML='';$('all').disabled=true;}
    }
  }
  function refilter(){clearTimeout(debounce);page=1;picked.clear();closeMenu();return load();}
  function dialog(d,name,html,footer){
    d.innerHTML=`<div class="dhead row between uic-window-heading"><h2>${name}</h2><button class="bare" data-do="close" aria-label="关闭">${icon('close')}</button></div>
      <div class="dbody">${html}</div><div class="row dfoot">${footer}</div>`;
    if(!d.open)d.showModal();
    d.querySelector('.dbody').scrollTop=0;
  }
  let detailItem;
  async function detail(id){
    closeMenu();
    const seq=++detailRequest;
    const a=await api(root+'/'+id);
    if(!alive||seq!==detailRequest)return;
    await actions({action:'read',items:[ref(a)]});
    if(!alive||seq!==detailRequest)return;
    picked.delete(id);detailItem=a;links=a.evidence;
    void badge();void load();
    const institutions=new Set(links.flatMap(e=>(e.institution_id||'').split(',')).filter(Boolean));
    const counts=a.remote_counts;
    const evidence=links.map((item,i)=>{
      const {receipt, resolved, triggered_at, task_id, institution_id, institution_name, ops_tenant_id, ...rest}=item;
      const triggered=Number.isFinite(triggered_at)?stamp(triggered_at,true):'—';
      const identity=ops_tenant_id?{ops_tenant_id}:{institution_id};
      const txt=JSON.stringify({task_id,institution_name,...identity,...rest},null,2);
      return `<div class="detail-entry">
        <p class="entry-heading"><strong>${esc(institution_name||'')}</strong><time title="最近触发时间">${triggered}</time></p>
        ${ops_tenant_id?'<p>OPS ID　'+esc(ops_tenant_id)+'</p>':institution_id?'<p>机构 ID　'+esc(institution_id)+'</p>':''}
        ${task_id?'<p>任务 ID　'+esc(task_id)+'　'+btn('task','查看关联任务 ↗',i)+'</p>':''}
        ${item.错误原因?'<p>错误原因　'+esc(item.错误原因)+'</p>':''}
        ${a.rule_id===25?'<small>'+(resolved?'接口已恢复':a.state==='handled'?'已处理':'持续异常')+'</small>':resolved?'<small>已确认接收</small>':''}
        <details class="box" ${links.length===1?'open':''}><summary>${a.category===4?'审核记录与请求响应':'关联记录'}（已脱敏）</summary>
        <pre>${esc(txt)}</pre>${btn('copy','复制内容',i,'')}</details></div>`;
    }).join('');
    dialog(info,'告警详情',`<div class="row">${tag(a)}${status(a)}<span class="muted">${cats[a.category]} · #${String(a.rule_id).padStart(2,'0')}</span></div>
      <h2>${esc(title(a))}</h2><p>${esc(summary(a))}</p>
      <div class="box kv"><span>首次触发</span><div>${date(a.first_at)}</div><span>最近触发</span><div>${date(a.last_at)}</div>
      <span>累计触发</span><div>${a.hit_count} 次</div>
      ${counts?'<div>关联记录</div><div>'+counts.total+' 条 · '+counts.institutions+' 家机构 · '+(a.state==='handled'?'已处理':(counts.total-counts.recovered)+' 条持续异常')+' · '+counts.recovered+' 条已恢复'+(counts.total>links.length?'（仅显示最近 '+links.length+' 条）':'')+'</div>':''}
      ${a.category===4 && institutions.size?'<span>关联机构</span><div>'+institutions.size+' 家'+(links.length===100?'（仅统计展示记录）':'')+'</div>':''}
      ${a.module_code?'<span>业务模块</span><div>'+esc(a.module_code)+'</div>':''}
      ${a.peak?'<span>峰值</span><div>'+Number(a.peak.toFixed(2))+({1:'%',2:'%',3:'%',5:' GB',7:'%',13:'%',20:' 秒',21:' 秒',22:' 条'}[a.rule_id]||' 次')+'</div>':''}</div>
      ${a.category<2?btn('monitor','查看系统状态 ↗'):''}${evidence}
      <h3>告警记录</h3><div class="timeline">${a.history.map(r=>`<div><i class="dot"></i><time>${stamp(r.created_at)}</time><span>${esc(r.description)}</span></div>`).join('')}</div>`,
      btn('delete',icon('trash')+'删除',id,'danger')+btn('unread','标为未读',id,'')+(a.state==='active'?btn('handle','标为已处理',id,'primary'):btn('close','关闭详情','','')));
  }
  async function mutate(body) {
    const result=await actions(body);
    if(!alive)return;
    confirm.close();info.close();closeMenu();picked.clear();
    toast(({read:'已标为已读',unread:'已标为未读',handle:'已标为已处理',delete:'已从个人列表删除'})[body.action]+' '+result.count+' 条');
    await Promise.all([load(),badge()]);
  }
  async function prepare(op,id){
    if(debounce)clearTimeout(debounce);
    const one=id&&(info.open?detailItem:(menu==='bell'?recent:list).find(x=>x.alert_id===id));
    const all=!id&&!picked.size;
    const targets=all?[]:(id?[one]:[...picked.values()]).filter(a=>a&&(op!=='handle'||a.state==='active'));
    const body=all?{action:op,all:true,query:query()}:{action:op,items:targets.map(ref)};
    closeMenu();
    if(op==='read'||op==='unread')return mutate(body);
    const seq=generation, preview=await actions({...body,preview:true});
    if(!alive||seq!==generation)return;
    if(!preview.count)return toast('没有符合条件的告警');
    const del=op==='delete';
    pending={...body,signature:preview.signature};
    dialog(confirm,del?'删除 '+preview.count+' 条通知？':'将 '+preview.count+' 条告警标为已处理？',
      `<p>${del?'仅从你的通知列表中移除。其他用户仍可查看，后续告警会正常提醒。':'所有有权限的用户都会看到处理结果。不会修改业务数据或重新下发任务。'}</p>
      <div class="box">${all?'当前筛选范围内的所有页面':one?esc(one.title):'已选择的记录'} · ${preview.count} 条
      ${!del?'<small>仅处理持续异常的记录</small>':''}</div>${del?'':'<h3>处理备注（选填）</h3><textarea maxlength="300" rows="3" placeholder="填写处理说明，便于后续追溯"></textarea>'}`,
      btn('close','取消','','')+btn('submit',del?'确认删除':'确认处理','',del?'solid':'primary'));
  }
  async function perform(el) {
    const {do:op,id}=el.dataset;
    switch(op){
      case 'refresh':return Promise.all([load(),badge()]);
      case 'close':el.closest('dialog').close();return;
      case 'tab':tab=id;return refilter();
      case 'page':page=Number(id);window.scrollTo(0,0);return load();
      case 'clear':picked.clear();paint(current);return;
      case 'reset':tab='';for(const k of ['q','category','level','period'])$(k).value='';$('unread').checked=false;return refilter();
      case 'bell':
        if(menu==='bell')return closeMenu();
        pop.textContent='正在加载…';level='';return notifications();
      case 'center':closeMenu();return renderPage('alerts');
      case 'level':level=id;return notifications();
      case 'bellRead':return mutate({action:'read',all:true,query:{level}});
      case 'more':{
        const r=el.getBoundingClientRect(),a=list.find(x=>x.alert_id===id);
        menu='more';pop.className='pop menu';
        pop.innerHTML=(a.seen<a.version?btn('read','标为已读',id,''):btn('unread','标为未读',id,''))+btn('delete',icon('trash')+'删除此条通知',id,'danger');
        pop.hidden=false;pop.style.top=(r.bottom+pop.offsetHeight>innerHeight?r.top-pop.offsetHeight:r.bottom)+'px';
        pop.style.right=Math.max(12,innerWidth-r.right)+'px';return;
      }
      case 'detail':return detail(id);
      case 'monitor':info.close();return renderPage('monitor');
      case 'task':{
        const link=links[Number(id)];
        info.close();
        return openTask(link.schedule_id||link.task_id,!!link.schedule_id||detailItem.category===5||detailItem.rule_id===32||!!link.run_id);
      }
      case 'copy':await navigator.clipboard.writeText(el.parentNode.querySelector('pre').textContent);el.textContent='已复制';return;
      case 'submit':
        if(!pending)return;
        return mutate({...pending,note:confirm.querySelector('textarea')?.value||''});
      case 'rules':{
        const seq=generation;
        const {rules}=await api(root+'/rules');
        if(alive&&main&&generation===seq)dialog(info,'监控范围 · '+rules.length+' 项',cats.map((name,i)=>{
          const rows=rules.filter(x=>x.category===i);
          return rows.length?'<h3>'+name+'　'+rows.length+' 项</h3>'+rows.map(r=>btn('find',String(r.id).padStart(2,'0')+'　'+esc(r.title),r.id)+'<br>').join(''):'';
        }).join(''),btn('close','关闭','',''));
        return;
      }
      case 'find':info.close();$('q').value=el.textContent.slice(3);tab='';$('unread').checked=false;
        for(const k of ['category','level','period'])$(k).value='';return refilter();
      default:return prepare(op,id);
    }
  }
  async function click(e){
    const el=e.target.closest('[data-do]');
    if(!el||busy)return;
    busy=true;
    try{await perform(el);}
    catch(error){
      if(!alive)return;
      closeMenu();confirm.close();info.close();picked.clear();toast(error.message||'操作失败，请重试',true);void load();void badge();
    } finally {busy=false;}
  }
  function outside(e){if(!pop.contains(e.target)&&!host.contains(e.target))closeMenu();}
  function escape(e){if(e.key==='Escape')closeMenu();}
  function scroll(){if(menu==='more')closeMenu();}
  function leave(){
    main=null;generation++;detailRequest++;picked.clear();current=null;pending=null;
    clearTimeout(debounce);closeMenu();info.close();confirm.close();
    info.innerHTML=confirm.innerHTML=pop.innerHTML='';
  }
  host.onclick=layer.onclick=click;
  document.addEventListener('pointerdown',outside);
  document.addEventListener('keydown',escape);
  window.addEventListener('scroll',scroll,true);
  const timer=setInterval(()=>{
    if(!alive||!host.isConnected||busy)return;
    void badge();
    if(menu==='bell')void notifications().catch(closeMenu);
    if(main&&!picked.size&&!menu&&!confirm.open&&!info.open)void load();
  },30000);
  void badge();
  return {
    leave,
    dispose(){
      alive=false;leave();clearInterval(timer);
      document.removeEventListener('pointerdown',outside);
      document.removeEventListener('keydown',escape);
      window.removeEventListener('scroll',scroll,true);
      layer.remove();host.remove();
    },
    render(content){
      page=1;tab='';
      content.innerHTML='<section class="uic-alerts">'+template+'</section>';
      main=content.firstChild;
      $('find').insertAdjacentHTML('afterbegin',icon('search'));
      $('refresh').innerHTML=icon('refresh')+'刷新';
      $('category').innerHTML='<option value="">全部类别</option>'+cats.map((c,i)=>!user.is_superadmin&&i<2?'':`<option value="${i}">${c}</option>`).join('');
      main.onclick=click;
      $('q').oninput=()=>{clearTimeout(debounce);generation++;picked.clear();$('tools').textContent='正在筛选…';$('all').disabled=true;$('rows').innerHTML='';$('pager').innerHTML='';debounce=setTimeout(refilter,250);};
      main.onchange=e=>{
        const el=e.target;
        if(el===$('q'))return;
        if(el===$('all')||el.dataset.select){
          for(const a of list)if(el===$('all')||el.dataset.select===a.alert_id){
            if(el.checked)picked.set(a.alert_id,a);else picked.delete(a.alert_id);
          }
          paint(current);
        }else void refilter();
      };
      $('tools').textContent='正在加载告警…';
      $('all').disabled=true;
      return load();
    }
  };
}
let active;
window.UICAlerts={
  mount(ctx){active?.dispose();active=controller(ctx);},
  leave(){active?.leave();},
  dispose(){active?.dispose();active=null;},
  render(content){return active.render(content);}
};
})();
