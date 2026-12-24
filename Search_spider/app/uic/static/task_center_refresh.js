(function (root, factory) {
  'use strict';
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.UICTaskCenterRefresh = api;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';
  const ACTIONS = new Set(['enter','mode_switch','filter','page_prev','page_next','page_jump_click','page_jump_enter','refresh_manual','refresh_auto','detail','runs']);
  const now = () => Date.now();
  const frame = callback => typeof globalThis.requestAnimationFrame === 'function' ? globalThis.requestAnimationFrame(callback) : globalThis.setTimeout(callback, 0);
  const browserTimer = {setTimeout:(fn,ms)=>globalThis.setTimeout(fn,ms),clearTimeout:id=>globalThis.clearTimeout(id),now};
  const baseKeys = ['task_kind','platform','execution_history','frequency_kind','frequency_minutes','frequency_cron','q','org_name','module_code','status','creator','created_from','created_to','next_from','next_to','priority','expired','recovery'];
  function params(snapshot, {stats=false, count=false}={}) {
    const query = new URLSearchParams({page_size:String(snapshot.pageSize)});
    if (!stats && !count) { query.set('page', String(snapshot.page)); query.set('view','summary'); query.set('include_counts','0'); }
    for (const key of baseKeys) if (snapshot.filters[key] !== '' && snapshot.filters[key] != null) query.set(key,String(snapshot.filters[key]));
    if (!stats && snapshot.filters.quick_view) query.set('quick_view',snapshot.filters.quick_view);
    if (stats || count) query.set('kind',snapshot.kind);
    if (snapshot.kind !== 'scheduled' && !stats && !count && snapshot.submissionPage) query.set('submission_page',String(snapshot.submissionPage));
    return query;
  }
  const listPath=kind=>kind==='unified'?'/api/uic/task-center/tasks?':kind==='scheduled'?'/api/uic/scheduled-tasks?':'/api/uic/realtime/tasks?';
  function snapshotOf(kind,state) {
    return {kind,page:Math.max(1,Number(state.page)||1),pageSize:kind==='realtime'?10:20,submissionPage:Number(state.submission_page)||1,filters:Object.fromEntries([...baseKeys,'quick_view'].map(key=>[key,state[key]??'']))};
  }
  let serial=0;
  function requestTrace({action,part,s,generation,navigationId,telemetry,now}) {
    const actionId=typeof crypto!=='undefined'&&crypto.randomUUID?crypto.randomUUID():String(now())+'-'+String(++serial);
    const start=now();let requestId;
    const trace=(stage,extra={})=>telemetry({action,stage,part,navigation_id:navigationId,action_id:actionId,request_id:requestId,generation,cache:'miss',page:s.page,page_size:s.pageSize,duration_ms:now()-start,...extra});
    trace.options={onRequest:info=>{requestId=info.requestId;trace('start');}};
    let ended=false;trace.end=data=>{if(!ended){ended=true;trace('request_end',{request_ms:now()-start,summary_version:data?.summary_version});}};
    return trace;
  }
  function prefetch({kind,state,api,account,action='enter',navigationId='',telemetry=()=>{},now:clock=now}) {
    const s=snapshotOf(kind,state),owner=String(account()),trace=requestTrace({action,part:'list',s,generation:1,navigationId,telemetry,now:clock});
    const path=listPath(kind);
    const promise=api(path+params(s),trace.options);promise.then(data=>trace.end(data),()=>trace.end());
    return {snapshot:s,owner,promise,trace};
  }
  // Preserve semantic controls before replacing any rows, pager or receipt panel.
  function preserveDom(root) {
    const doc=root.ownerDocument||document,focused=doc.activeElement;
    const controls=()=>Array.from(root.querySelectorAll('input,textarea,select,button,summary,details'));
    const identity=node=>{
      let scope=node.parentElement||node.parentNode,anchor='';
      while(scope&&scope!==root){const data=scope.dataset||{};if(data.detailIdentity){anchor='detail:'+data.detailIdentity;break;}if(scope.id){anchor='#'+scope.id;break;}const k=['scheduleDetailRow','taskDetailRow'].find(k=>data[k]!=null);if(k){anchor=k+':'+data[k];break;}scope=scope.parentElement||scope.parentNode;}
      return JSON.stringify([anchor,node.id||'',node.tagName.toLowerCase(),node.name||'',node.tagName.toLowerCase()==='summary'?node.textContent:node.tagName.toLowerCase()==='details'?(node.querySelector('summary')?.textContent||''):'',Object.entries(node.dataset||{}).filter(([k])=>!['page','pages','pageSize'].includes(k))]);
    };
    const before=controls(),values=new Map(),focusKey=focused&&before.includes(focused)?identity(focused):null;
    for(const node of before)if(['input','textarea','select','details'].includes(node.tagName.toLowerCase()))values.set(identity(node),{value:node.value,open:node.open,start:node.selectionStart,end:node.selectionEnd});
    return ()=>{for(const node of controls()){const key=identity(node),saved=values.get(key);if(saved){if(node.tagName.toLowerCase()==='details')node.open=saved.open;else node.value=saved.value;if(saved.start!=null)try{node.setSelectionRange(saved.start,saved.end);}catch(_){}}if(key===focusKey)node.focus?.({preventScroll:true});}};
  }
  function create({kind,state,api,account,active,visible=()=>!document.hidden,onRows,onCount,onStats,onStatsScope=()=>{},onError=()=>{},onManualState=()=>{},telemetry=()=>{},navigationId='',initialList=null,timer=browserTimer,renderFrame=frame,statsInterval=1000}) {
    let disposed=false,generation=0,listDue=0,statsDue=0,listTimer=null,statsTimer=null,listFlight=null,statsFlight=null,lastRows=null,lastStats=null,lastStatsKey=null,lastCount=null,countRetryTimer=null,statsEpoch=0;
    let manualFlight=null,manualEpoch=0,syncUntil=0,visibilityEpoch=0,scopeEpoch=0,lastListScope=null;
    const listInterval=()=>timer.now()<syncUntil?2000:(lastRows?.items||lastRows?.tasks||lastRows?.scheduled_tasks||[]).some(row=>row.has_active_run||['queued','running'].includes(row.task_center?.collection_status||row.status))?15000:60000;
    function cancelManual(){if(manualFlight){manualEpoch++;manualFlight=null;onManualState('cancelled');}}
    const flights=new Map(),snapshot=()=>snapshotOf(kind,state),owner=()=>String(account());
    const key=s=>JSON.stringify([owner(),s]),statsKey=s=>key({...s,page:1,submissionPage:1,filters:{...s.filters,quick_view:''}});
    const current=(g,s,k)=>!disposed&&active()&&g===generation&&k===key(snapshot());
    const canRun=()=>!disposed&&active()&&visible();
    const clear=()=>{if(listTimer!==null)timer.clearTimeout(listTimer);if(statsTimer!==null)timer.clearTimeout(statsTimer);listTimer=statsTimer=null;};
    const schedule=()=>{clear();if(!canRun())return;if(Number.isFinite(listDue))listTimer=timer.setTimeout(()=>void load('refresh_auto'),Math.max(0,listDue-timer.now()));if(Number.isFinite(statsDue))statsTimer=timer.setTimeout(()=>void statistics('refresh_auto'),Math.max(0,statsDue-timer.now()));};
    let autoStatsOwner=null,autoStatsTraces=0;
    const trace=(action,part,s=snapshot(),g=generation)=>{
      const traceOwner=owner();if(traceOwner!==autoStatsOwner){autoStatsOwner=traceOwner;autoStatsTraces=0;}
      // Decide once per action so all of its phases are either kept or dropped.
      const keep=action!=='refresh_auto'||part!=='stats'||(++autoStatsTraces%5===0);
      return requestTrace({action,part,s,generation:g,navigationId,telemetry:keep?telemetry:()=>{},now:()=>timer.now()});
    };
    function network(part,path,s,g,action,requestKey) {
      const id=part+'|'+requestKey;if(flights.has(id))return flights.get(id);
      let record;
      if(part==='list'&&initialList&&initialList.owner===owner()&&JSON.stringify(initialList.snapshot)===JSON.stringify(s)){record=initialList;initialList=null;}
      else {const t=trace(action,part,s,g);record={trace:t,promise:api(path,t.options)};}
      record.promise.then(data=>record.trace.end(data),()=>record.trace.end());
      flights.set(id,record);record.promise.then(()=>{if(flights.get(id)===record)flights.delete(id);},()=>{if(flights.get(id)===record)flights.delete(id);});return record;
    }
    async function count(s,g,action,k,version,countKey) {
      const r=network('count','/api/uic/task-center/count?'+params(s,{count:true}),s,g,action,k);
      try {const data=await r.promise;r.trace.end(data);if(!current(g,s,k)){r.trace('stale');return;}
        if(data.summary_version!==version||data.count_key!==countKey){r.trace('stale');
          // One delayed coherent list+count read resolves a normal projector race.
          // No recursive count retries and no waiting for the 60-second list timer.
          countRetryTimer=timer.setTimeout(()=>{countRetryTimer=null;if(current(g,s,k))void load(action,true);},150);return;}
        lastCount=data;onCount(data,s);r.trace('rows_applied');r.trace('controls_ready');renderFrame(()=>renderFrame(()=>{if(current(g,s,k))r.trace('rendered');}));
        const pages=Math.max(1,Number(data.pages)||1);if(s.page>pages){state.page=pages;void change('page_jump_click');}
      }catch(error){if(current(g,s,k))onError('count',error);}
    }
    async function load(action='refresh_manual',coherent=false) {
      if(!canRun())return {status:'cancelled'};const s=snapshot(),k=key(s);
      if(lastListScope!==k){lastListScope=k;scopeEpoch++;flights.clear();}
      if(listFlight?.key===k&&listFlight.g===generation)return listFlight.promise;
      if(action!=='refresh_manual')cancelManual();
      if(countRetryTimer!==null){timer.clearTimeout(countRetryTimer);countRetryTimer=null;}
      const g=++generation;listDue=Infinity;
      if(initialList&&(initialList.owner!==owner()||JSON.stringify(initialList.snapshot)!==JSON.stringify(s))){const old=initialList;initialList=null;old.promise.then(()=>old.trace('stale'),()=>old.trace('stale'));}
      const path=listPath(kind);
      const query=params(s);if(coherent)query.set('include_counts','1');
      const r=network('list',path+query,s,g,action,k+(coherent?'|coherent':''));let acceptedKey=k;
      const promise=(async()=>{try{const data=await r.promise;r.trace.end(data);if(!current(g,s,k)){r.trace('stale');return {status:'cancelled'};}
        // An accepted coherent response may clamp a deleted last page. Adopt its
        // validated page for both renderers before normalizing this snapshot.
        const returnedPage=data.pagination?.page,returnedPages=data.pagination?.pages;
        if(Number.isInteger(returnedPage)&&returnedPage>0&&Number.isInteger(returnedPages)&&returnedPage<=returnedPages)state.page=returnedPage;
        lastRows=data;lastCount=null;onRows(data,s);
        // The existing receipt renderer clamps only its independent page. Adopt that
        // normalization in this accepted snapshot without invalidating the task count.
        const after=snapshot();if(JSON.stringify({...after,submissionPage:s.submissionPage,page:s.page})===JSON.stringify(s)){s.submissionPage=after.submissionPage;s.page=after.page;acceptedKey=key(s);lastListScope=acceptedKey;}
        r.trace('rows_applied',{summary_version:data.summary_version});r.trace('controls_ready');renderFrame(()=>renderFrame(()=>r.trace(current(g,s,acceptedKey)?'rendered':'stale')));
        if(data.pagination?.count_pending||data.pagination?.total==null){if(coherent)onError('count',new Error('coherent count unavailable'));else void count(s,g,action,acceptedKey,data.summary_version,data.count_key);}else{lastCount=data.pagination;onCount(data.pagination,s);}
        return {status:'applied'};
      }catch(error){if(current(g,s,acceptedKey)){onError('list',error);return {status:'error'};}r.trace('stale');return {status:'cancelled'};}
      finally{if(!disposed&&active()&&g===generation){listDue=timer.now()+listInterval();schedule();}}})();
      listFlight={key:k,g,promise,trace:r.trace};schedule();try{return await promise;}finally{if(listFlight?.promise===promise)listFlight=null;}
    }
    async function statistics(action='refresh_auto') {
      if(!canRun())return;const s=snapshot(),k=statsKey(s);if(statsFlight?.key===k)return statsFlight.promise;
      const epoch=++statsEpoch,g=generation,r=network('stats','/api/uic/task-center/stats?'+params(s,{stats:true}),s,g,action,k);statsDue=Infinity;
      const valid=()=>!disposed&&active()&&k===statsKey(snapshot())&&epoch===statsEpoch;
      const promise=(async()=>{try{const data=await r.promise;r.trace.end(data);if(!valid()){r.trace('stale');return;}lastStats=data;lastStatsKey=k;onStats(data,s);r.trace('rows_applied');r.trace('controls_ready');renderFrame(()=>renderFrame(()=>{if(valid())r.trace('rendered');}));}
      catch(error){if(valid())onError('stats',error);}finally{if(valid()){statsDue=timer.now()+statsInterval;schedule();}}})();
      statsFlight={key:k,promise,trace:r.trace};schedule();try{return await promise;}finally{if(statsFlight?.promise===promise)statsFlight=null;}
    }
    function change(action='filter'){if(!ACTIONS.has(action))return Promise.resolve();syncUntil=0;if(lastStatsKey!==statsKey(snapshot())){lastStats=null;lastStatsKey=null;onStatsScope(snapshot());}return Promise.all([load(action),statistics(action)]);}
    async function refreshAfterMutation(){
      const list=listFlight?.promise, stats=statsFlight?.promise;
      await Promise.allSettled([list,stats]);
      return change('refresh_manual');
    }
    function manual(){
      if(!canRun())return Promise.resolve({status:'cancelled'});
      if(manualFlight)return manualFlight;
      const epoch=++manualEpoch;onManualState('loading');
      const promise=load('refresh_manual').then(result=>{
        if(epoch===manualEpoch)onManualState(result.status);
        return result;
      }).finally(()=>{if(manualFlight===promise)manualFlight=null;});
      manualFlight=promise;return promise;
    }
    function remoteSync(){if(!canRun())return;syncUntil=timer.now()+15000;listDue=Math.min(listDue,timer.now()+2000);schedule();}
    const syncScope=()=>JSON.stringify([owner(),snapshot(),scopeEpoch,visibilityEpoch]);
    function pause(){visibilityEpoch++;syncUntil=0;cancelManual();clear();generation++;statsEpoch++;flights.clear();if(countRetryTimer!==null){timer.clearTimeout(countRetryTimer);countRetryTimer=null;}if(listFlight){listFlight.trace('cancelled');listDue=timer.now();}if(statsFlight){statsFlight.trace('cancelled');statsDue=timer.now();}listFlight=statsFlight=null;}
    function resume(){if(!canRun())return;if(timer.now()>=listDue)void load('refresh_auto');if(timer.now()>=statsDue)void statistics('refresh_auto');schedule();}
    function dispose(){disposed=true;pause();}
    return {start:(action='enter')=>change(action),change,trace,manual,refreshAfterMutation,remoteSync,syncScope,load,statistics,pause,resume,dispose,snapshot,get lastRows(){return lastRows;},get lastStats(){return lastStatsKey===statsKey(snapshot())?lastStats:null;},get lastCount(){return lastCount;}};
  }
  return {create,params,ACTIONS,snapshotOf,prefetch,preserveDom};
});
