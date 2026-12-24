(function(){
  'use strict';
const options={
    region:['北区','东区','南区','西区','行业部','海外','其他'],contract_status:['签署中','已完成','提前交付','生效中'],sales_form:['直销','渠道'],contract_type:['框架合同','销售合同','框架下销售合同（PO）'],sign_type:['新签','续费','增购','框架'],customer_level:['CA','EA','LKA','MKA','GKA'],sale_tier:['A','B','C','D','单例','非标'],project_status:['完单','待启动','续约','已延期','丢单','续约过渡','进行中'],project_stage:['提前交付','完单','待启动','召开启动会','开通服务中','最终验收','服务中','异常','实施中','交付中'],record_type:['报告','定制化','丢单原因','其他']}
  ;
const groups={
institutions:[['基础档案',[['name','机构名称','text',true],['location','所在地'],['main_industry','主行业'],['secondary_industry','次行业'],['customer_level','客户分级','select'],['sale_tier','售卖档位','select']]],['人员信息',[['sales_name','销售'],['pre_sales','售前'],['customer_success','客户成功经理']]],['服务与备注',[['service_content','服务说明','textarea'],['remark','备注','textarea']]]],
contracts:[['基本信息',[['contract_no','合同编号','text',true],['csp_no','CSP 编号','text',true],['contract_name','合同名称'],['contract_status','合同状态','select'],['sign_date','签约日期','date']]],['金额与分类',[['amount','合同金额（元）','money'],['region','合同区域','select'],['sales_form','销售形式','select'],['contract_type','合同类型','select'],['sign_type','签约类型','select'],['customer_level','客户分级','select'],['sale_tier','售卖档位','select']]],['人员信息',[['sales_name','销售'],['pre_sales','售前'],['customer_success','客户成功经理']]],['服务说明',[['service_content','服务内容说明','textarea']]]],
projects:[['基本信息',[['name','项目名称','text',true],['region','项目区域','select'],['service_start','服务开始时间','date'],['service_end','服务截止时间','date']]],['项目档案',[['amount','项目金额（元）','money'],['project_status','项目状态','select'],['project_stage','项目阶段','select'],['main_industry','一级行业'],['secondary_industry','二级行业'],['service_content','服务内容说明','textarea']]],['交付材料',[['service_letter','已提供服务开通函','bool'],['acceptance_form','已提供验收单','bool'],['delivery_ticket','已提供正式交付工单','bool']]]],
orders:[['基本信息',[['order_no','订单编号','text',true],['name','订单名称','text',true],['amount','订单金额（元）','money',true],['order_date','下单日期','date',true]]],['购买与服务',[['quantity','购买数量','number',true],['service_days','服务时长（天）','number'],['service_content','服务内容说明','textarea'],['contract_info','合同补充信息','textarea']]]]
}
  ;

groups.institutions[0][1].push(['sales_region','销售区域']);
groups.institutions[0][1]=groups.institutions[0][1].filter(f=>f[0]!=='name');
groups.projects.push(['交付与历史资料',[['delivery_date','实际交付日期','date'],['deadline_date','交付截止','date'],['history_project_id','历史关联项目'],['renewal_project_id','续约关联项目'],['implementation_record','旧实施记录原文','textarea'],['related_order_info','原关联订单说明','textarea'],['related_contract_info','原关联合同说明','textarea']]]);
const projectCreate=[['name','项目名称','text',true],['region','区域','select'],['service_start','服务开始','date'],['service_end','服务截止','date'],['amount','项目金额（元）','money']];
const today=(value=new Date())=>new Intl.DateTimeFormat('sv-SE',{
    timeZone:'Asia/Shanghai'}
  ).format(new Date(value));
function cents(v){
    if(v==null||v==='')return null;
    const s=String(v);
    if(!/^\d+(\.\d{1,2})?$/.test(s))throw Error('金额须为非负数，最多两位小数');
    const [a,b='']=s.split('.');
    const n=Number(a)*100+Number(b.padEnd(2,'0'));
    if(!Number.isSafeInteger(n))throw Error('金额过大');
    return n;
    }
const sum=rows=>(rows.reduce((n,r)=>n+(cents(r.amount)||0),0)/100).toFixed(2);
const period=(r,p)=>({
    start:(r.period_mode==='custom'?r.service_start:p?.service_start)||'',end:(r.period_mode==='custom'?r.service_end:p?.service_end)||''}
  );
function expiry(p,date=today()){
    if(!p.end)return {
      text:'截止日期未填写',days:null}
    ;
    const days=Math.round((Date.parse(p.end+'T00:00:00+08:00')-Date.parse(date+'T00:00:00+08:00'))/86400000);
    return {
      days,text:days<0?'已到期':p.start&&p.start>date?'未开始':days===0?'今日到期':days<=30?'即将到期':'服务中'}
    ;
    }
const mounts=new WeakMap(),base='/api/uic/business-archives',labels={
    contracts:'合同',projects:'项目',orders:'服务订单'}
  ;
const eq=(a,b)=>String(a)===String(b),copy=o=>JSON.parse(JSON.stringify(o));
function blank(kind){
    const r={
      }
    ;
    for(const [,fs]of groups[kind])for(const [k,,t]of fs)r[k]=t==='bool'?false:t==='money'||t==='number'?null:'';
    if(kind==='orders')Object.assign(r,{
      quantity:1,period_mode:'project',module_codes:[],order_date:today()}
    );
    if(kind==='projects')Object.assign(r,{
      materials:['监测调研表','授权书','商标注册证明','软件著作权'].map(material_type=>({material_type,missing:null,remark:''})),records:[]}
    );
    return r;
    }
function payload(k,r){
    const keys=groups[k].flatMap(x=>x[1].map(f=>f[0]));
    if(k==='projects')keys.push('materials','records');
    if(k==='orders')keys.push('module_codes','period_mode','service_start','service_end');
    return Object.fromEntries([...new Set(keys)].map(key=>[key,r[key]??null]));
    }
function normalizeInstitution(i){
    return i?{
      ...i,id:i.institution_id||i.id,name:i.org_name||i.name}
    :i;
    }
function mount(o,mode){
    o={
      ...o,institution:normalizeInstitution(o.institution),institutions:(o.institutions||[]).map(normalizeInstitution)}
    ;
    destroy(o.host);
    const s={
      ...o,mode,db:{
        contracts:[],projects:[],orders:[]}
      ,kind:o.kind||'contracts',filter:{
        q:'',institution:'',expiry:''}
      ,basic:{},loaded:false,stack:[],busy:false,dirty:false}
    ;
    mounts.set(o.host,s);
    s.current=()=>mounts.get(o.host)===s&&(!o.hostIsCurrent||o.hostIsCurrent());
    s.e=o.escapeHtml|| (v=>String(v??'').replace(/[&<>"']/g,c=>({
      '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}
    [c])));
    s.admin=!!o.user?.is_superadmin;
    s.request=async(path,method='GET',body)=>o.api(path,{
      method,...(body===undefined?{
        }
      :{
        body}
      )}
    );
    s.host.classList.add('business-archives');
    s.host.classList.toggle('ba-basic',mode==='basic');
    s.click=e=>{
      const b=e.target.closest('[data-ba]');
      if(b&&s.host.contains(b)){
        e.preventDefault();
        action(s,b.dataset.ba,b.dataset);
        }
      }
    ;
    s.host.addEventListener('click',s.click);
    s.change=e=>change(s,e);
    s.host.addEventListener('change',s.change);
    s.input=e=>{
      if(e.target.matches('[data-field],[data-json]')){
        s.dirty=true;
        read(s,e.target);
        }
      }
    ;
    s.host.addEventListener('input',s.input);
    s.before=e=>{
      if(s.dirty){
        e.preventDefault();
        e.returnValue='';
        }
      }
    ;
    window.addEventListener('beforeunload',s.before);
    load(s);
    return {
      destroy:()=>destroy(o.host),canLeave:()=>leave(s)}
    ;
    }
function closeDrawer(s) {
  const drawer=s.drawer;
  s.drawer=null;
  if(!drawer)return;
  if(drawer.open)drawer.close();
  drawer.remove();
}
function transition(s) {
  closeDrawer(s);
  s.newOrder=false;
  s.edit=false;
  s.dirty=false;
}
function destroy(host){
    const s=mounts.get(host);
    if(!s)return;
    host.removeEventListener('click',s.click);
    host.removeEventListener('change',s.change);
    host.removeEventListener('input',s.input);
    window.removeEventListener('beforeunload',s.before);
    closeDrawer(s);
    mounts.delete(host);
    }
function leave(s){if(s.busy){s.toast?.('正在保存，请稍候');return false;}if(!s.dirty)return true;if(window.confirm('未保存的修改将被放弃，确认离开？')){s.dirty=false;return true;}return false;}
async function load(s){
    s.host.innerHTML='<p role="status">正在加载业务档案…</p>';
    try{
      const data=await s.request(s.mode==='basic'?`${base}/institutions/${encodeURIComponent(s.institution.id)}/basic`:base);
  if(!s.current())return;
  if(s.mode==='basic')s.basic=data.basic||{
    }
  ;
  else s.db=data;
  s.error='';
  s.loaded=true;
  render(s);
  }
catch(e){
  if(s.current()){
    s.error=e.message;
    render(s);
    }
  }
}
function by(s,k,id){
  return(s.db[k]||[]).find(r=>eq(r.id,id));
  }
function proj(s,k,r){
  return k==='projects'?r:k==='orders'?by(s,'projects',r.project_id):(s.db.projects||[]).find(p=>eq(p.contract_id,r.id));
  }
function org(s,k,r){
  const c=k==='contracts'?r:by(s,'contracts',proj(s,k,r)?.contract_id);
  return(s.institutions||[]).find(i=>eq(i.id,c?.institution_id||r.institution_id));
  }
function dates(s,k,r){
  return period(k==='orders'?r:{
    period_mode:'project'}
  ,proj(s,k,r));
  }
function title(k,r){
  return k==='contracts'?r.contract_name||r.contract_no:r.name||r.order_no;
  }
const button=(s,a,t,d='')=>`<button type="button" class="button ${['detail','institution','preview'].includes(a)?'ba-link':''}" data-ba="${a}" ${d}${s.busy?'disabled':''}>${t}</button>`;
function link(s,k,r){
  return button(s,'detail',s.e(title(k,r)),`data-kind="${k}" data-id="${s.e(r.id)}"`);
}
function projectChoices(s,record) {
  const owner=record.institution_id||org(s,'projects',record)?.id;
  return (s.db.projects||[]).filter(p=>!eq(p.id,record.id)&&owner&&eq(p.institution_id||org(s,'projects',p)?.id,owner));
}
function fields(s,fs,r,edit,scope){
  return `<div class="ba-fields">${fs.map(([k,l,t='text',required])=>{
    const v=r[k]??'',attrs=`data-field="${k}" data-scope="${scope}" ${required?'required':''}`;
let c=s.e(t==='bool'?(v?'是':'否'):v===''?'未填写':v);
if(['history_project_id','renewal_project_id'].includes(k)){const choices=projectChoices(s,r);const target=by(s,'projects',v);c=edit?`<select class="select" ${attrs}><option value="">无关联项目</option>${choices.map(p=>`<option value="${s.e(p.id)}" ${eq(p.id,v)?'selected':''}>${s.e(p.name||'未命名项目')}</option>`).join('')}</select>`:s.e(target?.name||'未填写');}
else if(edit){
  if(t==='textarea')c=`<textarea class="input" ${attrs}>${s.e(v)}</textarea>`;
else if(t==='select')c=`<select class="select" ${attrs}><option value="">请选择</option>${[...new Set([...(options[k]||[]),...(v?[v]:[])])].map(x=>`<option ${x===v?'selected':''}>${s.e(x)}</option>`).join('')}</select>`;
else if(t==='bool')c=`<input type="checkbox" ${attrs} ${v?'checked':''}>`;
else c=`<input class="input" ${attrs} value="${s.e(v)}" type="${t==='money'||t==='number'?'number':t}" ${t==='money'?'min="0" step="0.01"':t==='number'?'min="0" step="1"':''}>`;
}
return `<label class="ba-field ${t==='textarea'?'ba-wide':''}"><span>${s.e(l)}${required?' *':''}</span>${edit?c:`<div>${c}</div>`}</label>`;
}
).join('')}</div>`;
}
function grouped(s,k,r,edit,scope){
  return groups[k].map(([name,fs])=>`<section class="panel ba-section"><div class="panel-head"><h3>${name}</h3></div>${fields(s,fs,r,edit,scope)}</section>`).join('');
}
function moduleList(s){
  return(s.modules||[]).map(m=>typeof m==='string'?{
    code:m,name:m}
  :{
    code:m.code||m.module_code||m.id,name:m.display_name||m.name||m.module_code||m.code,enabled:m.enabled!==false&&m.enabled!==0}
  );
  }
function orderExtra(s,r,edit,scope,p){
  const d=period(r,p);
  return `<section class="panel ba-section"><h3>服务期限与模块</h3><label>服务期限方式 ${edit?`<select class="select" data-field="period_mode" data-scope="${scope}"><option value="project" ${r.period_mode!=='custom'?'selected':''}>跟随项目</option><option value="custom" ${r.period_mode==='custom'?'selected':''}>自定义期限</option></select>`:r.period_mode==='custom'?'自定义期限':'跟随项目'}</label>${fields(s,[['service_start','服务开始','date'],['service_end','服务截止','date']],{
  service_start:d.start,service_end:d.end}
,edit&&r.period_mode==='custom',scope)}<div class="ba-modules">${moduleList(s).map(m=>`<label><input type="checkbox" data-module="${s.e(m.code)}" data-scope="${scope}" ${(r.module_codes||[]).includes(m.code)?'checked':''} ${edit&&m.enabled!==false?'':'disabled'}> ${s.e(m.name)}${m.enabled===false?'（停用）':''}</label>`).join('')}</div></section>`;
}
function extra(s,r,edit,scope){
  const mats=r.materials||[],records=r.records||[];
  return `<section class="panel ba-section"><h3>项目材料清单</h3>${mats.map((m,i)=>`<div class="ba-material">${fields(s,[['material_type','材料名称'],['remark','备注']],{
    ...m,material_type:m.material_type||m.name}
  ,edit,scope+'.materials.'+i)}<label>缺失情况 <select class="select" data-material="${i}" data-scope="${scope}" ${edit?'':'disabled'}>${[['','待核对'],['false','已齐备'],['true','缺失']].map(([v,l])=>`<option value="${v}" ${(m.missing===null||m.missing===undefined?'':String(m.missing))===v?'selected':''}>${l}</option>`).join('')}</select></label></div>`).join('')||'<p>尚未登记材料</p>'}${edit?button(s,'material','添加材料',`data-scope="${scope}"`):''}</section><section class="panel ba-section"><h3>项目实施记录</h3><label>记录类型 <select class="select" data-record-filter><option value="">全部类型</option>${options.record_type.map(t=>`<option ${s.recordFilter===t?'selected':''}>${s.e(t)}</option>`).join('')}</select></label>${records.filter(x=>!s.recordFilter||(x.type||x.record_type||'其他')===s.recordFilter).map(x=>`<article class="ba-record"><small>${s.e(x.type||x.record_type||'其他')}· ${s.e(x.date||x.created_at||'')}· ${s.e(x.actor||x.actor_name||'')}</small><p>${s.e(x.text||x.content||'')}</p></article>`).join('')||'<p>暂无实施记录</p>'}${edit?`<select class="select" data-new-record-type>${options.record_type.map(t=>`<option>${t}</option>`).join('')}</select><textarea class="input" data-new-record-text placeholder="填写本次实施内容"></textarea>${button(s,'record','添加到本次修改')}`:''}</section>`;
}
function related(s,k,r){
  let ps=[],os=[];
  if(k==='contracts')ps=s.db.projects.filter(p=>eq(p.contract_id,r.id));
  if(k==='projects')ps=[r];
  if(k!=='orders')os=s.db.orders.filter(o=>ps.some(p=>eq(p.id,o.project_id)));
  let html='';
  const parent=org(s,k,r);
  if(parent)html+=button(s,'institution',s.e(parent.name),`data-id="${s.e(parent.id)}"`);
if(k!=='contracts'){
  const p=proj(s,k,r),c=by(s,'contracts',p?.contract_id);
  if(c)html+=link(s,'contracts',c);
  if(k==='orders'&&p)html+=link(s,'projects',p);
  }
if(k==='contracts')html+=ps.map(p=>`<article class="ba-relation"><strong>项目</strong>${link(s,'projects',p)}<small>${s.e(p.region||'区域未填写')}· ${s.e(p.service_start||'未填写')}至 ${s.e(p.service_end||'未填写')}· ${s.e(p.project_status||'状态未填写')}</small>${button(s,'preview','项目预览',`data-kind="projects" data-id="${s.e(p.id)}"`)}${s.admin?button(s,'add-order','追加服务订单',`data-id="${s.e(p.id)}"`):''}</article>`).join('');
if(k==='projects'&&s.admin)html+=button(s,'add-order','追加服务订单',`data-id="${s.e(r.id)}"`);
html+=os.map(o=>`<article class="ba-relation">服务订单 ${link(s,'orders',o)}<span>¥ ${s.e(o.amount??'未填写')}</span><small>${s.e(o.period_mode==='custom'?'自定义期限':'随项目期限')}· ${s.e(dates(s,'orders',o).start||'未填写')}至 ${s.e(dates(s,'orders',o).end||'未填写')}· ${s.e((o.module_codes||[]).map(code=>moduleList(s).find(m=>m.code===code)?.name||code).join('、'))}</small>${button(s,'preview','订单预览',`data-kind="orders" data-id="${s.e(o.id)}"`)}</article>`).join('');
if(k==='projects'){
  const institution=org(s,k,r);
  html+=s.db.projects.filter(p=>!eq(p.id,r.id)&&(eq(p.id,r.history_project_id)||eq(p.id,r.renewal_project_id))).map(p=>`<article class="ba-relation">历史与后续项目 ${link(s,'projects',p)}</article>`).join('');
}
return `<section class="panel ba-section"><h3>关联档案</h3>${html||'<p>暂无关联档案</p>'}</section>`;
}
function summary(s,k,r){
  const d=dates(s,k,r),x=expiry(d),ps=k==='contracts'?s.db.projects.filter(p=>eq(p.contract_id,r.id)):[r],orders=s.db.orders.filter(o=>ps.some(p=>eq(o.project_id,p.id)));
  let a=`<p class="ba-summary">服务期：${s.e(d.start||'未填写')}至 ${s.e(d.end||'未填写')}· 履约状态：${x.text}· 剩余天数：${x.days==null?'未填写':Math.max(0,x.days)}</p>`;
if(k!=='orders'){
  const total=sum(orders),diff=cents(r.amount)==null?null:(cents(r.amount)-cents(total))/100;
  a+=`<div class="ba-summary">档案金额：${s.e(r.amount??'未填写')}元 · 订单合计：${total}元 · 差额：${diff==null?'待填写金额':diff.toFixed(2)+' 元'}${diff?'（独立记录，不影响保存）':''}</div>`;
}
return a;
}
function detailBody(s,k,r,edit=false){
  return summary(s,k,r)+grouped(s,k,r,edit,'detail')+(k==='orders'?orderExtra(s,r,edit,'detail',proj(s,k,r)):'')+(k==='projects'?extra(s,r,edit,'detail'):'')+related(s,k,r);
  }
function render(s){
  if(!s.current())return;
  const e=s.e;
  let html='';
  if(s.error)html+=`<p role="alert" class="ba-error">${e(s.error)}</p>`;
if(s.mode==='basic'&&!s.loaded){s.host.innerHTML=html+button(s,'retry','重新加载基础档案');return;}
if(s.mode==='basic'){
  html+=`<div class="ba-heading"><h3>机构基础档案</h3><div>${s.admin?button(s,s.edit?'save-basic':'edit-basic',s.edit?'保存基础档案':'编辑基础档案'):''}${s.edit?button(s,'cancel','取消'):''}</div></div>${grouped(s,'institutions',s.edit?s.draft:s.basic,s.edit,'detail')}`;
}
else if(s.wizard)html+=wizard(s);
else if(s.detail){
  const {
    kind:k,id}
  =s.detail,r=s.edit?s.draft:by(s,k,id);
  html+=`<div class="ba-heading"><h2>${e(title(k,r))}</h2><div>${s.admin?button(s,s.edit?'save-detail':'edit',s.edit?'保存修改':'编辑'+labels[k]):''}${s.edit?button(s,'cancel','取消修改'):''}${button(s,'back','返回')}</div></div>${detailBody(s,k,r,s.edit)}`;
}
else if(s.mode==='institution'){
  html+=`<div class="ba-heading"><h3>合同、项目与服务订单</h3>${s.admin?button(s,'new','＋ 新建合同'):''}</div>`;
const cs=s.db.contracts.filter(c=>eq(c.institution_id,s.institution.id));
html+=cs.map(c=>`<article class="panel ba-section"><h3>${link(s,'contracts',c)}· ${e(c.contract_no)}</h3><p>CSP ${e(c.csp_no||'未填写')}· 签约 ${e(c.sign_date||'未填写')}· ${e(c.contract_status||'状态未填写')}· ${e(c.sales_form||'销售形式未填写')}· ${e(c.contract_type||'合同类型未填写')}· ${e(c.sign_type||'签约类型未填写')}</p>${button(s,'preview','合同预览',`data-kind="contracts" data-id="${e(c.id)}"`)}${summary(s,'contracts',c)}${related(s,'contracts',c)}</article>`).join('')||'<p>暂无合同、项目与服务订单。</p>';
}
else{
  const k=s.kind,f=s.filter;
  let rows=s.db[k].filter(r=>(!f.q||[title(k,r),r.contract_no,r.csp_no,r.order_no,org(s,k,r)?.name].join(' ').toLowerCase().includes(f.q.toLowerCase()))&&(!f.institution||eq(org(s,k,r)?.id,f.institution))&&(!f.expiry||expiry(dates(s,k,r)).text===f.expiry));
  html+=`<div class="ba-heading"><h2>${labels[k]}档案</h2>${s.admin?button(s,'new','＋ 新建合同'):''}</div><div class="ba-filters"><input class="input" data-filter="q" value="${e(f.q)}" placeholder="机构名称、档案名称或编号"><select class="select" data-filter="institution"><option value="">全部机构</option>${(s.institutions||[]).map(i=>`<option value="${e(i.id)}" ${eq(i.id,f.institution)?'selected':''}>${e(i.name)}</option>`).join('')}</select><select class="select" data-filter="expiry"><option value="">全部履约状态</option>${['服务中','未开始','即将到期','今日到期','已到期','截止日期未填写'].map(x=>`<option ${f.expiry===x?'selected':''}>${x}</option>`).join('')}</select>${button(s,'reset','重置')}</div><p>共 ${rows.length}条</p><div class="table-wrap"><table class="data-table"><thead><tr><th>名称 / 编号</th><th>所属机构</th><th>金额（元）</th><th>服务期 / 履约状态</th><th>操作</th></tr></thead><tbody>${rows.map(r=>{
  const d=dates(s,k,r);
  return `<tr><td>${link(s,k,r)}<small>${e(r.contract_no||r.order_no||'')}</small></td><td>${e(org(s,k,r)?.name||'未填写')}</td><td>${e(r.amount??'未填写')}</td><td>${e(d.start||'未填写')}至 ${e(d.end||'未填写')}<small>${expiry(d).text}</small></td><td>${button(s,'preview','快速预览',`data-kind="${k}" data-id="${e(r.id)}"`)}</td></tr>`;
}
).join('')||'<tr><td colspan="5">暂无匹配档案</td></tr>'}</tbody></table></div>`;
}
s.host.innerHTML=html;
s.host.querySelectorAll('input,select,textarea').forEach(n=>{
  if(s.busy)n.disabled=true;
  }
);
}
function wizard(s){
  const w=s.wizard;
  let body='';
  if(w.step===0)body=`<label>所属机构 *<select class="select" data-institution><option value="">请选择机构</option>${(s.institutions||[]).map(i=>`<option value="${s.e(i.id)}" ${eq(i.id,w.institution_id)?'selected':''}>${s.e(i.name)}</option>`).join('')}</select></label>${grouped(s,'contracts',w.contract,true,'contract')}`;
if(w.step===1)body=fields(s,projectCreate,w.project,true,'project');
if(w.step===2)body=w.orders.map((o,i)=>`<section class="panel ba-section"><h3>订单 ${i+1}</h3>${w.orders.length>1?button(s,'remove-order','移除此订单',`data-index="${i}"`):''}${grouped(s,'orders',o,true,'order.'+i)}${orderExtra(s,o,true,'order.'+i,w.project)}</section>`).join('')+button(s,'draft-order','＋ 添加订单');
if(w.step===3)body=`<p>核对：1 份合同 · 1 个项目 · ${w.orders.length}张订单</p><p>合同 ${s.e(w.contract.contract_no)}· 项目 ${s.e(w.project.name)}</p><p>合同金额 ${s.e(w.contract.amount??'未填写')}元 · 项目金额 ${s.e(w.project.amount??'未填写')}元 · 订单合计 ${sum(w.orders)}元</p><p>金额独立记录，存在差额不影响保存。</p>${w.orders.map(o=>`<p>${s.e(o.order_no)}· ${s.e(o.name)}· ${s.e(o.amount)}元 · ${s.e(period(o,w.project).start||'未填写')}至 ${s.e(period(o,w.project).end||'未填写')}</p>`).join('')}`;
return `<h2>联合新建合同、项目与订单</h2><div class="ba-steps">${['合同信息','关联项目','首批订单','核对保存'].map((x,i)=>`<span ${w.step===i?'aria-current="step"':''}>${i+1}. ${x}</span>`).join('')}</div>${body}<div class="ba-actions">${button(s,'cancel','取消')}${w.step?button(s,'prev','上一步'):''}${button(s,'next',w.step===3?'确认并联合保存':'下一步')}</div>`;
}
function scope(s,key){
  if(key==='detail')return s.draft;
  if(key==='contract'||key==='project')return s.wizard[key];
  if(key.includes('.materials.')){
    const parts=key.split('.materials.');
    return scope(s,parts[0]).materials[Number(parts[1])];
    }
  if(key.startsWith('order.'))return s.wizard.orders[Number(key.split('.')[1])];
  throw Error('未知字段范围');
  }
function read(s,n){
  if(!n.dataset.field)return;
  const r=scope(s,n.dataset.scope),f=n.dataset.field;
  if(s.wizard&&n.dataset.scope==='contract')(s.wizard.manual||(s.wizard.manual={
    }
  ))[f]=true;
  r[f]=n.type==='checkbox'?n.checked:n.value===''?null:n.value;
  }
function change(s,e){if(e.target.hasAttribute('data-record-filter')){s.recordFilter=e.target.value;render(s);return;}
  const n=e.target;
  if(n.dataset.filter){
    s.filter[n.dataset.filter]=n.value;
    render(s);
    return;
    }
  if(n.dataset.field){
    read(s,n);
    s.dirty=true;
    if(n.dataset.field==='period_mode')render(s);
    }
  if(n.dataset.module){
    const r=scope(s,n.dataset.scope);
    r.module_codes=Array.from(s.host.querySelectorAll('[data-module]')).filter(x=>x.dataset.scope===n.dataset.scope&&x.checked).map(x=>x.dataset.module);
    s.dirty=true;
    }
  if(n.dataset.material){
    scope(s,n.dataset.scope).materials[Number(n.dataset.material)].missing=n.value===''?null:n.value==='true';
    s.dirty=true;
    }
  if(n.hasAttribute('data-institution'))defaults(s,n.value);
  }
async function defaults(s,id){
  const w=s.wizard;
  w.institution_id=id;
  const token=w;
  try{
    const data=await s.request(`${base}/institutions/${encodeURIComponent(id)}/basic`);
if(!s.current()||s.wizard!==token||!eq(w.institution_id,id))return;
for(const k of ['sales_name','pre_sales','customer_success','customer_level','sale_tier'])if(!w.manual?.[k])w.contract[k]=data.basic?.[k]||'';
if(!w.project.name)w.project.name=(s.institutions.find(i=>eq(i.id,id))?.name||'')+'监测项目';
s.dirty=true;
render(s);
}
catch(e){
  if(s.current()){
    s.error=e.message;
    render(s);
    }
  }
}
function validate(k,r){
  for(const [key,label,type,req]of groups[k].flatMap(x=>x[1])){
    if(req&&(r[key]==null||r[key]===''))throw Error('请填写'+label);
    if(type==='money')cents(r[key]);
    if(type==='number'&&r[key]!=null&&(!Number.isInteger(Number(r[key]))||Number(r[key])<(key==='quantity'?1:0)))throw Error(label+'填写不正确');
    }
  if(k==='orders'&&!r.module_codes?.length)throw Error('请至少选择一个服务模块');
  if(r.service_start&&r.service_end&&r.service_end<r.service_start&&(k==='projects'||r.period_mode==='custom'))throw Error('服务截止不能早于开始');
  }
async function save(s,path,method,payload,done){
  if(!s.admin||s.busy)return;
  s.busy=true;
  s.error='';
  render(s);
  try{
    await s.request(path,method,payload);
    if(!s.current())return;
    s.dirty=false;
    s.busy=false;
    done();
    s.toast?.('业务档案已保存');
    await load(s);
    }
  catch(e){
    if(s.current()){
      s.busy=false;
      s.error=e.message;
      render(s);
      }
    }
  }
async function action(s,a,d){
  try{
    if(s.busy)return;
if(a==='retry'){await load(s);return;}
    if(a==='reset'){
      s.filter={
        q:'',institution:'',expiry:''}
      ;
      render(s);
      return;
      }
    if(a==='institution'){
      if(leave(s))s.onInstitution?.(d.id);
      return;
      }
    if(a==='preview'){
      preview(s,d.kind,d.id);
      return;
      }
    if(a==='detail'){
      if(!leave(s))return;
      const temporary=s.newOrder;
      transition(s);
      if(!temporary)s.stack.push(s.detail);
      s.detail={
        kind:d.kind,id:d.id}
      ;
      s.edit=false;
      s.dirty=false;
      render(s);
      return;
      }
    if(a==='back'){
      if(!leave(s))return;
      transition(s);
      s.detail=s.stack.pop()||null;
      s.edit=false;
      s.dirty=false;
      render(s);
      return;
      }
    if(a==='cancel'){
      if(!leave(s))return;
      s.edit=false;
      s.wizard=null;
      s.dirty=false;
      if(s.newOrder){
        s.detail=s.stack.pop()||null;
        s.newOrder=false;
        }
      render(s);
      return;
      }
    if(!s.admin)return;
    if(a==='edit-basic'||a==='edit'){
      s.edit=true;
      s.draft=copy(a==='edit-basic'?s.basic:by(s,s.detail.kind,s.detail.id));
      render(s);
      return;
      }
    if(a==='save-basic'){
      await save(s,`${base}/institutions/${encodeURIComponent(s.institution.id)}/basic`,'PUT',{
    ...payload('institutions',s.draft),expected_version:s.draft.row_version}
  ,()=>s.edit=false);
  return;
  }
if(a==='save-detail'){
  validate(s.detail.kind,s.draft);
  if(s.newOrder){
    await save(s,`${base}/orders`,'POST',{
    ...payload('orders',s.draft),project_id:s.draft.project_id}
  ,()=>{
    s.detail=s.stack.pop()||null;
    s.edit=false;
    s.newOrder=false;
    }
  );
  return;
  }
if(s.detail.kind==='projects'){
  const old=by(s,'projects',s.detail.id);
  if(old.service_start!==s.draft.service_start||old.service_end!==s.draft.service_end){
    const affected=s.db.orders.filter(o=>eq(o.project_id,old.id)&&o.period_mode!=='custom');
    if(!window.confirm(`本次服务期调整影响 ${affected.length}张跟随项目的订单；自定义期限订单不变。确认保存？`))return;
  }
}
await save(s,`${base}/${s.detail.kind}/${encodeURIComponent(s.detail.id)}`,'PUT',{
  ...payload(s.detail.kind,s.draft),expected_version:s.draft.row_version}
,()=>s.edit=false);
return;
}
if(a==='new'){
  if(!leave(s))return;
  transition(s);
  s.wizard={
    step:0,institution_id:s.institution?.id||'',contract:{
      ...blank('contracts'),contract_status:'签署中'}
    ,project:blank('projects'),orders:[blank('orders')]}
  ;
  s.dirty=false;
  if(s.institution)defaults(s,s.institution.id);
  render(s);
  return;
  }
if(a==='add-order'){
  if(!leave(s))return;
  transition(s);
  s.stack.push(s.detail);
  s.newOrder=true;
  s.detail={
    kind:'orders',id:'new'}
  ;
  s.draft={
    ...blank('orders'),project_id:d.id}
  ;
  s.edit=true;
  s.dirty=false;
  render(s);
  return;
  }
if(a==='draft-order'){
  s.wizard.orders.push(blank('orders'));
  s.dirty=true;
  render(s);
  return;
  }
if(a==='remove-order'){
  s.wizard.orders.splice(Number(d.index),1);
  s.dirty=true;
  render(s);
  return;
  }
if(a==='prev'){
  s.wizard.step--;
  render(s);
  return;
  }
if(a==='next'){
  const w=s.wizard;
  if(w.step===0){
    if(!w.institution_id)throw Error('请选择所属机构');
    validate('contracts',w.contract);
    }
  if(w.step===1)validate('projects',w.project);
  if(w.step===2)w.orders.forEach(o=>validate('orders',o));
  if(w.step<3){
    w.step++;
    render(s);
    }
  else await save(s,`${base}/bundle`,'POST',{
  institution_id:w.institution_id,contract:w.contract,project:w.project,orders:w.orders}
,()=>s.wizard=null);
return;
}
if(a==='material'){
  scope(s,d.scope).materials.push({
    material_type:'',missing:null,remark:''}
  );
  s.dirty=true;
  render(s);
  return;
  }
if(a==='record'){
  const text=s.host.querySelector('[data-new-record-text]').value.trim();
  if(!text)throw Error('请填写实施记录');
  s.draft.records.push({
    type:s.host.querySelector('[data-new-record-type]').value,text,date:today(),actor:s.user.display_name||s.user.username}
  );
  s.dirty=true;
  render(s);
  }
}
catch(e){
  s.error=e.message;
  render(s);
  }
}
// The quick preview follows the reference description table; editing keeps its panels.
function previewRows(s,kind,record) {
  const d=dates(s,kind,record),status=expiry(d);
  const data={...record,service_start:d.start,service_end:d.end,
    effective_service_end:d.end,expiry_level:status.text,
    remaining_service_days:status.days==null?null:Math.max(0,status.days),
    module_names:(record.module_codes||[]).map(code=>moduleList(s).find(m=>m.code===code)?.name||code),
    period_mode:record.period_mode==='custom'?'自定义服务期':'跟随项目服务期'};
  const derived=kind==='contracts'?[['effective_service_end','项目服务截止']]:
    kind==='orders'?[['service_start','服务开始'],['service_end','服务截止'],['period_mode','服务期限方式'],['module_names','服务模块']]:[];
  derived.push(['expiry_level','履约状态'],['remaining_service_days','剩余服务天数']);
  const seen=new Set();
  return [...groups[kind].flatMap(group=>group[1]),...derived]
    .filter(([key])=>!seen.has(key)&&seen.add(key))
    .map(([key,label,type])=>({key,label,value:data[key],type}));
}
function previewTable(s,kind,record) {
  return `<table class="ba-description"><tbody>${previewRows(s,kind,record).map(row=>{
    let value=row.value;
    if(['history_project_id','renewal_project_id'].includes(row.key))value=by(s,'projects',value)?.name||null;
    if(value==null||value==='')value='未填写';
    else if(row.type==='bool')value=value?'是':'否';
    else if(Array.isArray(value))value=value.length?value.join('、'):'未填写';
    return `<tr data-preview-field="${row.key}"><th scope="row">${s.e(row.label)}</th><td>${s.e(value)}</td></tr>`;
  }).join('')}</tbody></table>`;
}
function previewProjectExtras(s,record) {
  return `<section class="ba-section"><h3>项目材料清单</h3><table class="ba-description"><thead><tr><th>材料名称</th><th>缺失情况</th><th>备注</th></tr></thead><tbody>${(record.materials||[]).map(m=>`<tr><td>${s.e(m.material_type||m.name||'未填写')}</td><td>${m.missing==null?'待核对':m.missing?'缺失':'已齐备'}</td><td>${s.e(m.remark||'未填写')}</td></tr>`).join('')||'<tr><td colspan="3">尚未登记材料</td></tr>'}</tbody></table></section><section class="ba-section"><h3>项目实施记录</h3>${(record.records||[]).map(r=>`<article class="ba-record"><small>${s.e(r.record_type||r.type||'其他')} · ${s.e(r.created_at||r.date||'')} · ${s.e(r.actor_name||r.actor||'')}</small><p>${s.e(r.content||r.text||'')}</p></article>`).join('')||'<p>暂无实施记录</p>'}</section>`;
}
function preview(s,k,id){
  const r=by(s,k,id);
  if(!r)return;
  closeDrawer(s);
  const dialog=document.createElement('dialog');
  dialog.className='business-archives ba-drawer';
  dialog.setAttribute('aria-label',labels[k]+'预览');
  dialog.innerHTML=`<div class="ba-heading"><h2>${s.e(title(k,r))}</h2><button class="button" data-close>关闭预览</button></div>${previewTable(s,k,r)}${k==='projects'?previewProjectExtras(s,r):''}${related(s,k,r)}<button class="button primary" data-full>查看完整详情${s.admin?' / 编辑':''}</button>`;
document.body.append(dialog);
s.drawer=dialog;
dialog.querySelector('[data-close]').onclick=()=>dialog.close();
dialog.querySelector('[data-full]').onclick=()=>action(s,'detail',{
  kind:k,id}
);
dialog.addEventListener('click',e=>{
  const b=e.target.closest('[data-ba]');
  if(b)action(s,b.dataset.ba,b.dataset);
  }
);
dialog.addEventListener('close',()=>{
  dialog.remove();
  if(s.drawer===dialog)s.drawer=null;
  }
);
dialog.showModal();
}
window.UICBusinessArchives={
  initialize:o=>mount(o,'list'),renderInstitution:o=>mount(o,'institution'),renderBasic:o=>mount(o,'basic'),destroy,canLeave:host=>{
    const s=mounts.get(host);
    return !s||leave(s);
    }
  ,helpers:{
    projectChoices,previewRows,previewTable,load,moduleList,orderExtra,closeDrawer,transition,action,normalizeInstitution,payload,today,cents,sum,period,expiry,validate,projectCreate,groups}
  }
;
}
)();
