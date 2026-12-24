(function(root,factory){const exports=factory();if(typeof module==='object'&&module.exports)module.exports=exports;else root.UICOpsBatchReview=exports;})(typeof window!=='undefined'?window:globalThis,function(){
  'use strict';
  const copy=value=>JSON.parse(JSON.stringify(value));
  function normalizeSelection(value={}){const list=key=>[...new Set((value[key]||[]).map(String))].sort();return {all:value.all===true,review_ids:list('review_ids'),group_keys:list('group_keys'),excluded_review_ids:list('excluded_review_ids'),status:value.status||'pending',q:String(value.q||'').trim()};}
  function createController({request,captureOwner=()=>null,isOwnerCurrent=()=>true,onChange=()=>{},onSegment=()=>{}}){
    let phase='idle',plan=null,selection=null,owner=null,version=0,index=0,inflight=false,error=null,segment=null;
    const results=new Map();
    const current=v=>v===version&&phase!=='disposed'&&isOwnerCurrent(owner);
    const snapshot=()=>copy({phase,plan,selection,results:[...results.values()],error,segment,processed_count:results.size});
    const emit=()=>onChange(snapshot());
    const isBusy=()=>phase==='executing'||phase==='uncertain';
    function dispose(){++version;phase='disposed';plan=null;selection=null;owner=null;segment=null;error=null;results.clear();inflight=false;}
    async function preview(value){
      if(inflight||isBusy()||phase==='disposed')return;
      const v=++version;owner=captureOwner();selection=normalizeSelection(value);results.clear();plan=null;error=null;index=0;phase='previewing';inflight=true;emit();
      try{const data=await request('/api/uic/ops-sync/reviews/batch-approve/preview',{method:'POST',body:copy(selection)});if(!current(v))return;
        if(!data.plan_token||!data.fingerprint||!Array.isArray(data.eligible_review_ids))throw new Error('预检结果不完整，请重新预检');
        plan=copy(data);plan.eligible_review_ids=[...new Set(data.eligible_review_ids.map(String))];phase='ready';
      }catch(e){if(current(v)){phase='idle';error={code:e.code||'',message:e.message||'预检失败'};}}
      finally{if(current(v)){inflight=false;emit();}}
    }
    async function execute(){
      const v=version;if(inflight||!current(v))return;inflight=true;phase='executing';error=null;emit();
      try{while(index<plan.eligible_review_ids.length&&current(v)){
        segment=segment||{plan_token:plan.plan_token,fingerprint:plan.fingerprint,review_ids:plan.eligible_review_ids.slice(index,index+20)};
        const data=await request('/api/uic/ops-sync/reviews/batch-approve/execute',{method:'POST',body:copy(segment)});if(!current(v))return;
        const rows=data.results;
        if(!Array.isArray(rows)||rows.length!==segment.review_ids.length||new Set(rows.map(row=>row.review_id)).size!==rows.length||rows.some(row=>!segment.review_ids.includes(row.review_id)||!['applied','already_processed','failed'].includes(row.status)))throw new Error('本段返回结果不完整，执行状态未知');
        rows.forEach(row=>results.set(row.review_id,copy(row)));onSegment(copy(data));index+=segment.review_ids.length;segment=null;emit();
      }
      if(current(v))phase=[...results.values()].some(row=>row.status==='failed')?'partial':'completed';
      }catch(e){if(current(v)){error={code:e.code||'',message:e.message||'执行状态未知'};phase=e.code?'plan-invalid':'uncertain';}}
      finally{if(current(v)){inflight=false;emit();}}
    }
    async function confirm(value){if(phase!=='ready'||inflight||!isOwnerCurrent(owner))return;if(JSON.stringify(normalizeSelection(value))!==JSON.stringify(selection)){phase='idle';plan=null;error={message:'选择范围已变化，请重新预检'};emit();return;}if(!plan.eligible_review_ids.length)return;return execute();}
    async function retrySegment(){if(phase==='uncertain'&&!inflight&&isOwnerCurrent(owner))return execute();}
    return {preview,confirm,retrySegment,dispose,snapshot,isBusy};
  }
  return {normalizeSelection,createController};
});
