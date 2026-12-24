const app = document.querySelector('#app');
const toastNode = document.querySelector('#toast');
const state = { token: sessionStorage.getItem('uic_token') || '', user: null, page: 'dashboard', systemTab: 'status', institutions: [], serviceModules: [], currentOrg: '', institutionSelectionError: '', orgTab: 'basic', institutionCenterTab:'institutions', taskTab: 'scheduled', opsSyncSummary: {pending:0,approved:0,rejected:0}, opsSyncTab: 'pending', opsSyncFilters:{query:'',sortBy:'tab_entry_time',sortDir:'desc'}, opsSyncPage:{limit:20,offset:0,total:0,has_more:false,loading:false}, opsSyncSelectedAll:false, opsSyncSelected:new Set(), opsSyncSelectedGroups:new Set(), opsSyncExcludedReviewIds:new Set(), opsSyncExpandedGroups:new Set(), opsSyncReviewsById:new Map(), opsSyncGroupsByKey:new Map(), opsSyncGroupDetails:new Map(), opsSyncRequestGeneration:0, opsSyncReviewActionsPending:new Set(), opsSyncBatchActionLocks:new Set(), profileUsernameSuccess: '' };
let activePerformanceNavigation = null;
window.UICSharedConfiguration?.subscribe('application-caches',()=>{
  pageResourceCache.invalidate(['institutions','institution-detail:','configuration-library:','task-candidates:organization']);
  taskHistoryCache.invalidate('scheduled');
});
try { window.UICPerformance?.configure({getToken:()=>state.token}); } catch (_) {}
let taskRenderGeneration = 0, pageRenderGeneration = 0, institutionRenderGeneration = 0, institutionDetailGeneration = 0, scheduleEditActionRecovery = '';
let dashboardCalendarController = null;
let dashboardCursorProgressController = null;
let dashboardCollectionVolumeController = null;
function disposeDashboardCharts() {
  dashboardCursorProgressController?.dispose();dashboardCursorProgressController=null;
  dashboardCollectionVolumeController?.dispose();dashboardCollectionVolumeController=null;
}
function disposeDashboardCalendar() {
  dashboardCalendarController?.dispose();dashboardCalendarController=null;
  disposeDashboardCharts();
  document.querySelector('.layout')?.classList.remove('calendar-task-workspace');
}
let opsSyncSuggestionTimer = null;
let opsSyncSummaryRequestSequence = 0, opsSyncMutationEpoch = 0;
let opsSyncOuterAppliedRanges = [];
let opsLifecycle = 0, opsBatchController = null, opsBatchLock = null, opsSuggestionSequence = 0;
const opsGroupSelectionPending=new Map(),opsGroupSelectionErrors=new Set();
let opsBatchApplicationMessages = [], opsBatchRefreshError = '', opsBatchRefreshOwner = null, opsBatchRefreshing = false, opsSelectionLoading = false, opsSelectionVersion = 0, opsBatchAffectedGroups = [], opsBatchGeneration = 0;
function captureOpsOwner(dialog=document.querySelector('#opsSyncDialog')) {
  const session=sessionIdentity.capture(), lifecycle=opsLifecycle, node=dialog;
  return {isCurrent:()=>lifecycle===opsLifecycle&&sessionIdentity.matches(session,state.token)&&(!node||document.querySelector('#'+node.id)===node&&!node.hidden)};
}
function isOpsReviewProcessingBusy(){return state.opsSyncReviewActionsPending.size>0||state.opsSyncBatchActionLocks.size>0||Boolean(opsBatchController?.isBusy());}
function disposeOpsDialogs({resetSummary=false}={}){
  ++opsLifecycle;++state.opsSyncRequestGeneration;++opsSyncSummaryRequestSequence;++opsSuggestionSequence;
  clearTimeout(opsSyncSuggestionTimer);opsSyncSuggestionTimer=null;
  opsBatchController?.dispose();opsBatchController=null;opsBatchLock=null;opsBatchRefreshOwner=null;opsBatchAffectedGroups=[];opsBatchApplicationMessages=[];++opsSelectionVersion;opsBatchRefreshError='';opsBatchRefreshing=false;opsSelectionLoading=false;opsGroupSelectionPending.clear();opsGroupSelectionErrors.clear();
  for(const id of ['opsSyncDialog','opsSyncDetailDialog','opsBatchReviewDialog','opsReviewEditorDialog']){const node=document.querySelector('#'+id);if(node){for(const child of [node,...node.querySelectorAll('*')])for(const event of ['onscroll','onclick','onchange','oninput','onsubmit','onkeydown'])child[event]=null;node.remove();}}
  for(const key of ['opsSyncSelected','opsSyncSelectedGroups','opsSyncExcludedReviewIds','opsSyncExpandedGroups','opsSyncReviewActionsPending','opsSyncBatchActionLocks'])state[key]=new Set();
  for(const key of ['opsSyncReviewsById','opsSyncGroupsByKey','opsSyncGroupDetails','opsSyncDetailValues','opsSyncExcludedGroupsById'])state[key]=new Map();
  state.opsSyncSelectedAll=false;opsSyncOuterAppliedRanges=[];state.opsSyncPage={limit:20,offset:0,total:0,review_total:0,has_more:false,loading:false};
  if(resetSummary){state.opsSyncSummary={pending:0,approved:0,rejected:0};state.opsSyncTab='pending';state.opsSyncFilters={query:'',sortBy:'tab_entry_time',sortDir:'desc'};}
}
function invalidateOpsReviewResources(){pageResourceCache.invalidate(['institutions','institution-detail:','configuration-library:','task-candidates:organization','service-definitions']);}
function opsBatchSelection(){return {all:Boolean(state.opsSyncSelectedAll),review_ids:[...state.opsSyncSelected],group_keys:[...state.opsSyncSelectedGroups],excluded_review_ids:[...state.opsSyncExcludedReviewIds],status:state.opsSyncTab,q:state.opsSyncFilters.query.trim()};}
async function changeOpsGroupSelection(input){
  if(!mayChangeOpsSelection({allowGroupResolution:true}))return;
  const key=input.value,owner=captureOpsOwner(),generation=state.opsSyncRequestGeneration,selectionVersion=opsSelectionVersion;
  if(state.opsSyncSelectedAll){
    if(input.checked){
      opsGroupSelectionPending.delete(key);opsGroupSelectionErrors.delete(key);
      for(const id of state.opsSyncExcludedReviewIds)if((state.opsSyncReviewsById.get(id)?.group_key||state.opsSyncExcludedGroupsById?.get(id))===key)state.opsSyncExcludedReviewIds.delete(id);
      opsSelectionLoading=opsGroupSelectionPending.size>0;syncOpsSelectionUi();return;
    }
    const entry={};opsGroupSelectionPending.set(key,entry);opsGroupSelectionErrors.delete(key);opsSelectionLoading=true;syncOpsSelectionUi();
    const isCurrent=()=>owner.isCurrent()&&generation===state.opsSyncRequestGeneration&&selectionVersion===opsSelectionVersion&&opsGroupSelectionPending.get(key)===entry&&state.opsSyncSelectedAll;
    try{
      let offset=0,more=true;const ids=[];
      while(more&&isCurrent()){
        const data=await api(`/api/uic/ops-sync/review-groups/${encodePath(key)}/reviews?status=${encodeURIComponent(state.opsSyncTab)}&limit=20&offset=${offset}&q=${encodeURIComponent(state.opsSyncFilters.query.trim())}&sort_by=${encodeURIComponent(state.opsSyncFilters.sortBy)}&sort_dir=${encodeURIComponent(state.opsSyncFilters.sortDir)}`);
        if(!isCurrent())return;
        const rows=data.reviews||[];ids.push(...rows.map(row=>String(row.review_id)));offset+=rows.length;more=Boolean(data.page?.has_more);if(more&&!rows.length)throw new Error('机构分组返回空页，请重试');
      }
      if(!isCurrent())return;
      state.opsSyncExcludedGroupsById??=new Map();ids.forEach(id=>{state.opsSyncExcludedReviewIds.add(id);state.opsSyncExcludedGroupsById.set(id,key);});
    }catch(error){if(isCurrent()){opsGroupSelectionErrors.add(key);toast(`机构组排除读取失败：${error.message}。请重试取消选择，或重新勾选该组。`,true);}}
    finally{if(owner.isCurrent()&&opsGroupSelectionPending.get(key)===entry){opsGroupSelectionPending.delete(key);opsSelectionLoading=opsGroupSelectionPending.size>0;syncOpsSelectionUi();}}
    return;
  }
  if(input.checked)state.opsSyncSelectedGroups.add(key);else state.opsSyncSelectedGroups.delete(key);
  for(const [id,review] of state.opsSyncReviewsById)if(review.group_key===key){state.opsSyncExcludedReviewIds.delete(id);state.opsSyncSelected.delete(id);}
  syncOpsSelectionUi();
}
async function approveOpsSyncReview(reviewId){
  const owner=captureOpsOwner(),refreshOwner=createOpsInstitutionRefreshOwner(),groupKey=state.opsSyncReviewsById.get(String(reviewId))?.group_key,generation=state.opsSyncRequestGeneration;
  try{
    const result=await mutateOpsSyncReview(`/api/uic/ops-sync/reviews/${encodePath(reviewId)}/approve`,{method:'POST'});
    if(!owner.isCurrent())return;
    toast('OPS 同步信息已通过并更新 ReconFlow'+opsApplicationMessageText(result));state.opsSyncSelected.delete(String(reviewId));state.opsSyncExcludedReviewIds.delete(String(reviewId));
    const results=await Promise.allSettled([refreshOpsSyncAffectedGroup(groupKey,generation,refreshOwner),refreshVisibleInstitutionAfterOpsUpdate(refreshOwner)]);
    if(owner.isCurrent()&&refreshOwner.isCurrent()&&results.some(result=>result.status==='rejected'))toast('通过并更新已成功，页面刷新失败；请仅刷新页面数据',true);
  }catch(error){
    if(!owner.isCurrent())return;toast(error.message,true,error.code==='OPS_SYNC_IDENTITY_CHANGED'?15000:2600);
    if(error.code==='OPS_SYNC_CURRENT_VALUE_CHANGED')await refreshOpsSyncAffectedGroup(groupKey,generation).catch(()=>{});
  }
}
function invalidateOpsBatchPlan(){if(opsBatchController&&!opsBatchController.isBusy()){opsBatchController.dispose();opsBatchController=null;opsBatchApplicationMessages=[];document.querySelector('#opsBatchReviewDialog')?.remove();opsBatchRefreshError='';}}
function mayChangeOpsSelection({allowGroupResolution=false}={}){if(opsSelectionLoading&&!allowGroupResolution){toast('正在确认机构组排除范围，请稍候',true);syncOpsSelectionUi();return false;}if(opsBatchController?.isBusy()){toast('OPS 审核正在处理，请等待本次结果',true);syncOpsSelectionUi();return false;}if(!allowGroupResolution)++opsSelectionVersion;invalidateOpsBatchPlan();return true;}
function syncOpsBatchToolbar(){
  const unresolved=opsSelectionLoading||opsGroupSelectionErrors.size>0,button=document.querySelector('[data-ops-sync-batch-approve]'),deletion=document.querySelector('[data-ops-sync-delete-selected]'),status=document.querySelector('[data-ops-sync-selection-status]');
  if(button){button.hidden=!state.user?.is_superadmin||state.opsSyncTab!=='pending';button.disabled=unresolved||isOpsReviewProcessingBusy()||opsSyncSelectionCount()===0;button.textContent=`批量通过并更新（${opsSyncSelectionCount()}）`;}
  if(deletion)deletion.disabled=unresolved||!state.user?.is_superadmin||opsSyncSelectionCount()===0;
  if(status)status.textContent=opsSelectionLoading?'正在确认机构组排除范围，请稍候':opsGroupSelectionErrors.size?'机构组排除读取失败，请重试取消选择或重新勾选该组；暂不可提交':'';
}
async function refreshOpsBatchReadOnly(){
  if(opsBatchRefreshing||!opsBatchController)return;const controller=opsBatchController,owner=captureOpsOwner(document.querySelector('#opsBatchReviewDialog'));opsBatchRefreshing=true;
  const outcomes=await Promise.allSettled([refreshOpsSyncAffectedGroup(opsBatchAffectedGroups,opsBatchGeneration,owner),refreshOpsSyncSummary(),refreshVisibleInstitutionAfterOpsUpdate(opsBatchRefreshOwner)]);
  if(!owner.isCurrent()||controller!==opsBatchController)return;
  opsBatchRefreshing=false;opsBatchRefreshError=outcomes.filter(result=>result.status==='rejected').map(result=>result.reason.message||'读取失败').join('；');renderOpsBatchReview(controller.snapshot());
}
function renderOpsBatchReview(snapshot){
  const dialog=document.querySelector('#opsBatchReviewDialog');if(!dialog)return;const busy=opsBatchController?.isBusy();
  if(busy&&!opsBatchLock){opsBatchLock={generation:state.opsSyncRequestGeneration,status:'pending',query:'',all:false,reviewIds:new Set(snapshot.plan.review_ids||snapshot.plan.eligible_review_ids),groupKeys:new Set(),excludedReviewIds:new Set()};state.opsSyncBatchActionLocks.add(opsBatchLock);}
  if(!busy&&opsBatchLock){state.opsSyncBatchActionLocks.delete(opsBatchLock);opsBatchLock=null;}
  const phaseText={previewing:'正在预检，尚未执行写入',ready:'请核对固定清单后确认',executing:'正在通过并更新',uncertain:'本段执行状态未知；请重试相同段以确认结果',completed:'本次审核已完成',partial:'本次审核部分失败，请逐条核对','plan-invalid':'本计划已停止，请重新预检',idle:'请重新预检'};
  const plan=snapshot.plan,rows=snapshot.results.length?snapshot.results:plan?.items||[];
  dialog.querySelector('[data-ops-batch-body]').innerHTML=`<p role="status">${escapeHtml(phaseText[snapshot.phase]||snapshot.phase)}</p>${plan?`<p>目标 ${plan.target_count} 条 · 可执行 ${plan.eligible_count} 条 · 阻塞 ${plan.blocked_count} 条</p><p>已确认 ${snapshot.processed_count} / ${plan.eligible_review_ids.length} 条 · 成功 ${snapshot.results.filter(row=>row.status==='applied').length} · 已处理 ${snapshot.results.filter(row=>row.status==='already_processed').length} · 失败 ${snapshot.results.filter(row=>row.status==='failed').length}</p>`:''}${opsBatchApplicationMessages.length?`<p>${escapeHtml(opsApplicationMessageText({application_messages:opsBatchApplicationMessages}))}</p>`:''}${snapshot.error?`<p class="warning-text">${escapeHtml(snapshot.error.code)} ${escapeHtml(snapshot.error.message)}</p>`:''}<div class="ops-batch-results">${rows.map(row=>`<article><strong>${escapeHtml(row.institution_name||row.review_id)}</strong><span>${escapeHtml(row.review_id)} · ${escapeHtml(({ready:'可执行',blocked:'阻塞',applied:'已通过并更新',already_processed:'已处理',failed:'失败'})[row.status]||row.status)}</span><p>${escapeHtml(row.code||'')} ${escapeHtml(row.message||'')}${escapeHtml(opsApplicationMessageText(row))}</p></article>`).join('')}</div>`;
  const confirmButton=dialog.querySelector('[data-ops-batch-confirm]');confirmButton.hidden=snapshot.phase!=='ready';confirmButton.disabled=!plan?.eligible_review_ids.length;
  dialog.querySelector('[data-ops-batch-retry]').hidden=snapshot.phase!=='uncertain';dialog.querySelector('[data-ops-batch-close]').disabled=Boolean(busy);
  dialog.querySelector('[data-ops-batch-preview]').hidden=!['idle','plan-invalid'].includes(snapshot.phase);
  dialog.querySelector('[data-ops-batch-refresh]').hidden=!['completed','partial','plan-invalid'].includes(snapshot.phase);dialog.querySelector('[data-ops-batch-refresh]').disabled=opsBatchRefreshing;
  dialog.querySelector('[data-ops-batch-refresh-note]').textContent=opsBatchRefreshError?`审核结果已保留，列表刷新失败：${opsBatchRefreshError}。可仅刷新页面数据。`:'';
  syncOpsReviewActionButtons();syncOpsBatchToolbar();
}
async function openOpsBatchReviewDialog(){
  if(!state.user?.is_superadmin||state.opsSyncTab!=='pending'||!opsSyncSelectionCount()||opsSelectionLoading||opsGroupSelectionErrors.size||isOpsReviewProcessingBusy())return;
  if(opsBatchController?.snapshot().phase==='previewing')return;
  invalidateOpsBatchPlan();
  document.body.insertAdjacentHTML('beforeend','<div id="opsBatchReviewDialog" class="modal ops-sync-modal ops-batch-modal"><div class="modal-card ops-sync-card"><div class="modal-head"><div><h2>批量通过并更新 ReconFlow</h2><p>预检为只读。确认后仅执行此次固定清单，每段 20 条。</p></div><button class="icon-button" data-ops-batch-close type="button">×</button></div><div class="ops-sync-body" data-ops-batch-body></div><p class="warning-text" data-ops-batch-refresh-note></p><div class="button-row"><button class="button" data-ops-batch-confirm type="button" hidden>确认通过并更新</button><button class="button" data-ops-batch-retry type="button" hidden>重试相同段</button><button class="button secondary" data-ops-batch-preview type="button" hidden>重新预检</button><button class="button secondary" data-ops-batch-refresh type="button" hidden>仅刷新页面数据</button></div></div></div>');
  const dialog=document.querySelector('#opsBatchReviewDialog'),owner=captureOpsOwner(dialog);opsBatchRefreshOwner=createOpsInstitutionRefreshOwner();opsBatchGeneration=state.opsSyncRequestGeneration;opsBatchAffectedGroups=[...new Set([...state.opsSyncSelectedGroups,...[...state.opsSyncSelected].map(id=>state.opsSyncReviewsById.get(id)?.group_key).filter(Boolean),...(state.opsSyncSelectedAll?[...state.opsSyncExpandedGroups]:[])])];opsBatchRefreshError='';
  opsBatchApplicationMessages=[];
  opsBatchController=window.UICOpsBatchReview.createController({request:api,captureOwner:()=>owner,isOwnerCurrent:entry=>entry.isCurrent(),onChange:renderOpsBatchReview,onSegment:data=>{opsBatchApplicationMessages.push(...(data.application_messages||[]));++opsSyncMutationEpoch;invalidateOpsReviewResources();}});
  const controller=opsBatchController;
  dialog.querySelector('[data-ops-batch-close]').onclick=()=>{if(!isOpsReviewProcessingBusy())invalidateOpsBatchPlan();};
  const execute=async(retry=false)=>{if(controller!==opsBatchController||!owner.isCurrent()||!state.user?.is_superadmin||state.opsSyncTab!=='pending')return;
    if(!retry&&isOpsReviewProcessingBusy())return;await (retry?controller.retrySegment():controller.confirm(opsBatchSelection()));
    if(owner.isCurrent()&&controller===opsBatchController&&['completed','partial','plan-invalid'].includes(controller.snapshot().phase))await refreshOpsBatchReadOnly();};
  dialog.querySelector('[data-ops-batch-confirm]').onclick=()=>execute();dialog.querySelector('[data-ops-batch-retry]').onclick=()=>execute(true);
  dialog.querySelector('[data-ops-batch-preview]').onclick=()=>openOpsBatchReviewDialog();dialog.querySelector('[data-ops-batch-refresh]').onclick=()=>refreshOpsBatchReadOnly();
  await controller.preview(opsBatchSelection());
}

let highVolumePrefetchScheduled = false;
let taskEditorDialog = null;
let taskEditorController = null;
let taskEditorOpen = false;
let taskEditorDirty = false;
let taskEditorOrigin = null;
let taskListRenderGeneration = 0;
let restoringNavigation = false;
const pageResourceCache = window.UICRuntime.createResourceCache({defaultTtlMs:30000});
const taskHistoryCache = window.UICRuntime.createTaskHistoryCache({resourceCache:pageResourceCache,ttlMs:30000});
const sessionIdentity = window.UICRuntime.createSessionIdentity(state.token);
const LEGACY_SCHEDULE_EDIT_KEY = 'uic_schedule_edit_intent';

async function loadTaskReferenceData({reuse=false} = {}) {
  const session=sessionIdentity.capture();
  const [orgData, definitionData] = await Promise.all([
    cachedApi('institutions','/api/uic/institutions?view=catalog'),
    cachedApi('service-definitions','/api/uic/service-definitions',120000),
  ]);
  if(!sessionIdentity.matches(session,state.token))throw new Error('登录状态已变化，请重新打开任务编辑器');
  state.institutions = orgData.institutions || [];
  state.serviceModules = definitionData.modules || [];
  return {institutions:state.institutions, modules:state.serviceModules};
}

const cachedApi = (key, path, ttlMs=30000) => pageResourceCache.get(`${key}:session:${sessionIdentity.capture().epoch}:range:${path}`, () => api(path), ttlMs);

function clearSessionCaches() {
  window.UICAlerts?.dispose();
  window.UICApiDocuments?.dispose();
  for(const timer of institutionDeletionPolls.values())clearTimeout(timer);
  institutionDeletionPolls.clear();
  institutionDeletionRequests.clear();
  window.UICInstitutionReviewMaterials?.disposeActive?.();
  window.UICInstitutionOps?.disposeActive?.();
  state.institutionPageLoader?.dispose();
  pageResourceCache.clear();
  highVolumePrefetchScheduled=false;
}

const institutionDeletionPolls=new Map();
const institutionDeletionRequests=new Map();
async function submitInstitutionDeletion({institutionId,name,includeDescendants}){
  if(!state.user)return;
  const session=sessionIdentity.capture();
  const current=()=>sessionIdentity.matches(session,state.token);
  const existing=institutionDeletionRequests.get(institutionId);
  if(existing?.sending||existing?.accepted){
    toast('「'+name+'」的删除请求正在处理');
    return;
  }
  if(existing && existing.includeDescendants!==includeDescendants){
    toast('「'+name+'」的上一次删除提交尚未确认，请使用相同的下级机构选项重试',true,8000);
    return;
  }
  const request=existing||{job_id:globalThis.crypto.randomUUID(),includeDescendants};
  request.sending=true;
  institutionDeletionRequests.set(institutionId,request);
  toast('正在后台提交删除「'+name+'」');
  const controller=new AbortController();
  const timeout=setTimeout(()=>controller.abort(),30000);
  try{
    const result=await api('/api/uic/institutions/'+encodeURIComponent(institutionId)+'/deletion-jobs',
      {method:'POST',signal:controller.signal,body:{job_id:request.job_id,include_descendants:includeDescendants}});
    if(!current())return;
    if(result.job?.job_id!==request.job_id)throw new Error('未收到删除回执');
    request.accepted=true;
    if(['pending','running'].includes(result.job.status))toast('已提交删除「'+name+'」，后台处理中');
    watchInstitutionDeletion(result.job);
  }catch(error){
    if(!current())return;
    if(error.status>=400&&error.status<500&&![408,429].includes(error.status)){
      institutionDeletionRequests.delete(institutionId);
      toast('删除「'+name+'」提交失败。'+error.message,true,8000);
    }else{
      const reason=controller.signal.aborted?'等待提交回执超时':error.message;
      toast('「'+name+'」的删除提交尚未确认。'+reason+'，请使用相同的下级机构选项重试。',true,10000);
    }
  }finally{
    clearTimeout(timeout);
    request.sending=false;
  }
}

function forgetInstitutionDeletionRequest(job){
  if(institutionDeletionRequests.get(job.target_id)?.job_id===job.job_id){
    institutionDeletionRequests.delete(job.target_id);
  }
}

function watchInstitutionDeletion(job){
  if(!job?.job_id||!state.user||institutionDeletionPolls.has(job.job_id))return;
  const session=sessionIdentity.capture(),key='uic_institution_deletions:'+state.user.user_id;
  const current=()=>sessionIdentity.matches(session,state.token);
  const read=()=>{try{const ids=JSON.parse(localStorage.getItem(key)||'[]');return Array.isArray(ids)?ids:[];}catch(_){return [];}};
  const save=ids=>{try{localStorage.setItem(key,JSON.stringify(ids));}catch(_){}};
  save([...new Set([...read(),job.job_id])]);
  const poll=async()=>{
    if(!current())return;
    try{
      const {job:result}=await api('/api/uic/institution-deletion-jobs/'+encodeURIComponent(job.job_id));
      if(!current())return;
      if(!['succeeded','failed'].includes(result.status)){
        institutionDeletionPolls.set(job.job_id,setTimeout(poll,2000));return;
      }
      institutionDeletionPolls.delete(job.job_id);
      forgetInstitutionDeletionRequest(job);
      save(read().filter(id=>id!==job.job_id));
      if(result.status==='failed'){
        toast('删除「'+result.target_name+'」失败。'+result.message,true,12000);return;
      }
      toast('已删除「'+result.target_name+'」'+(result.deleted_ids.length>1?'及其下级，共 '+result.deleted_ids.length+' 家机构':''),false,6000);
      pageResourceCache.invalidate(['institutions','institution-detail:','configuration-library:','task-candidates:organization']);
      taskHistoryCache.invalidate('realtime');taskHistoryCache.invalidate('scheduled');
      if(state.page==='institutions'&&result.deleted_ids.includes(state.currentOrg)){
        window.UICInstitutionOps?.disposeActive?.();
        state.currentOrg='';state.institutionView='list';syncInstitutionLocation('');
        void renderInstitutions();
      }else if(state.page==='institutions'&&state.institutionView==='list')void renderInstitutions();
    }catch(error){
      if(!current())return;
      if(error.status===404){
        institutionDeletionPolls.delete(job.job_id);forgetInstitutionDeletionRequest(job);save(read().filter(id=>id!==job.job_id));
        toast('暂时无法确认删除结果，请刷新机构列表核对',true,8000);
      }else institutionDeletionPolls.set(job.job_id,setTimeout(poll,5000));
    }
  };
  institutionDeletionPolls.set(job.job_id,setTimeout(poll,0));
}

function resumeInstitutionDeletions(){
  if(!state.user)return;
  let ids;
  try{ids=JSON.parse(localStorage.getItem('uic_institution_deletions:'+state.user.user_id)||'[]');}
  catch(_){return;}
  if(Array.isArray(ids))for(const job_id of ids)watchInstitutionDeletion({job_id});
}

function prefetchHighVolumePages(session=sessionIdentity.capture()) {
  if (!state.token || !state.user || !sessionIdentity.matches(session,state.token)) return Promise.resolve([]);
  return Promise.allSettled([
    cachedApi('institutions','/api/uic/institutions?view=catalog'),
    cachedApi('service-definitions','/api/uic/service-definitions',120000),
    cachedApi('task-candidates:organization','/api/uic/task-candidates?kind=organization'),
  ]);
}

function scheduleHighVolumePrefetch() {
  if (highVolumePrefetchScheduled || !state.token || !state.user) return;
  highVolumePrefetchScheduled = true;
  const session=sessionIdentity.capture();
  const run = () => {
    if (!state.token || !state.user || !sessionIdentity.matches(session,state.token)) return;
    if (state.page === 'institutions') { highVolumePrefetchScheduled=false; return; }
    void prefetchHighVolumePages(session);
  };
  if (typeof globalThis.requestIdleCallback === 'function') globalThis.requestIdleCallback(run, {timeout:1000});
  else setTimeout(run, 0);
}

function markPageInteractive(page, navigation, generation, isCurrent=()=>true) {
  try {
    const capturedNavigation = navigation === undefined ? activePerformanceNavigation : navigation;
    const capturedGeneration = generation === undefined ? pageRenderGeneration : generation;
    const painted = () => {
      if(capturedGeneration !== pageRenderGeneration || !isCurrent()) return;
      try {
        const metrics = globalThis.performance;
        const interactiveMark = `uic-${page}-interactive`;
        if (typeof metrics?.mark === 'function') metrics.mark(interactiveMark);
        if (typeof metrics?.measure === 'function') metrics.measure(`uic-${page}-nav-to-interactive`, 'uic-nav-feedback', interactiveMark);
        window.UICPerformance?.interactive(capturedNavigation);
      } catch (_) {}
    };
    if(typeof requestAnimationFrame === 'function') requestAnimationFrame(painted); else painted();
  } catch (_) {}
}

const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const encodePath = value => encodeURIComponent(String(value || ''));
const can = permission => Boolean(state.user?.is_superadmin || state.user?.permissions?.includes('*') || state.user?.permissions?.includes(permission));
const formatTime = value => value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '—';
const statusText = value => ({queued:'排队中',running:'执行中',finished:'已完成',partial:'部分成功',failed:'失败'}[value] || value || '未知');
function scheduleFrequencyText(task) {
  return globalThis.UICScheduleFrequency?.label(task) || task?.schedule_kind || '未配置';
}
function scheduledModuleText(moduleCodes, modules) {
  const names = new Map((modules || []).map(item => [item.module_code, item.display_name]));
  return (moduleCodes || []).map(code => names.get(code) || code).join('、') || '—';
}
const DOCUMENT_LIBRARY_MODULE_CODE = 'asset_leak_document_library';
function executionModuleCodes(item) {
  const summary = item?.summary || item?.result_summary || {}, taskSummary = summary.task_summary || {};
  return [
    item?.module_code,
    ...(Array.isArray(item?.module_codes) ? item.module_codes : []),
    summary.module_code,
    ...(Array.isArray(summary.module_codes) ? summary.module_codes : []),
    ...(Array.isArray(summary.executed_modules) ? summary.executed_modules : []),
    taskSummary.module_code,
    ...(Array.isArray(taskSummary.module_codes) ? taskSummary.module_codes : []),
  ].map(value => String(value || '').trim()).filter(Boolean);
}
function isDocumentLibraryExecution(item) {
  const summary = item?.summary || item?.result_summary || {}, taskSummary = summary.task_summary || {};
  return Boolean(
    item?.module_direct_submission ||
    summary.module_direct_submission ||
    taskSummary.module_direct_submission ||
    executionModuleCodes(item).includes(DOCUMENT_LIBRARY_MODULE_CODE)
  );
}
function renderExecutionCopyButton(value) {
  return value ? `<button class="copy-button" type="button" data-copy-value="${escapeHtml(value)}">复制</button>` : '';
}
function renderExecutionIdentifierLines(item) {
  const taskId = item?.task_id || '', viewId = item?.view_id || '';
  if (isDocumentLibraryExecution(item)) {
    const requestId = taskId || viewId;
    return `<div class="id-line"><span>Request ID：</span><code title="${escapeHtml(requestId)}">${escapeHtml(requestId || '—')}</code>${renderExecutionCopyButton(requestId)}</div>`;
  }
  return `<div class="id-line"><span>任务 ID：</span><code title="${escapeHtml(taskId)}">${escapeHtml(taskId || '—')}</code>${renderExecutionCopyButton(taskId)}</div><div class="id-line"><span>视图 ID：</span><code title="${escapeHtml(viewId)}">${escapeHtml(viewId || '—')}</code>${renderExecutionCopyButton(viewId)}</div>`;
}
const splitValues = value => String(value || '').split(/[\n,，]/).map(item => item.trim()).filter((item, index, all) => item && all.indexOf(item) === index);
const auditActionNames = {'auth.login':'登录','auth.logout':'退出登录','auth.login_failed':'登录失败','user.create':'创建用户','user.update':'更新用户','user.password.change':'修改本人密码','tenant.create':'创建租户','tenant.update':'更新租户','role.create':'创建角色','role.update':'更新角色','institution.profile.update':'更新机构档案','institution.keyword.create':'添加关键字','institution.keyword.delete':'删除关键字','institution.survey.update':'更新测绘配置','realtime.task.create':'发起实时查询'};
const auditTargetNames = {user:'用户',tenant:'租户',role:'角色',institution:'机构',keyword:'关键字',realtime_task:'实时任务',session:'登录会话'};
const auditFieldNames = {name:'名称',display_name:'用户名',enabled:'状态',password:'密码',tenant_ids:'所属租户',role_ids:'分配角色',permissions:'权限'};
const tenantTypeText = value => ({enterprise:'企业',department:'部门',team:'团队',group:'小组'}[value] || value);
const auditDetailText = detail => { const value=detail||{}; if(Array.isArray(value.fields)) return `变更字段：${value.fields.map(item=>auditFieldNames[item]||item).join('、')||'无'}`; return Object.keys(value).length ? Object.entries(value).map(([key,item])=>`${auditFieldNames[key]||key}：${typeof item==='object'?JSON.stringify(item):item}`).join('；') : '—'; };

function toast(message, isError = false, duration = 2600) {
  clearTimeout(toast.timer);
  const dialog = isError && (document.activeElement?.closest?.('dialog:modal') || Array.from(document.querySelectorAll('dialog:modal')).at(-1));
  const host = dialog || document.body;
  if (toastNode.parentElement !== host) host.appendChild(toastNode);
  toastNode.textContent = message;
  toastNode.className = `toast show${isError ? ' error' : ''}`;
  toast.timer = setTimeout(() => {
    toastNode.className = 'toast';
    if (toastNode.parentElement !== document.body) document.body.appendChild(toastNode);
  }, duration);
}

function performancePageLabel(page) {
  const labels={dashboard:'home',institutions:'institutions',tasks:state.taskTab==='realtime'?'realtime':'scheduled',services:'system','syntax-rules':'system',users:'system',tenants:'system',audit:'system',monitor:'system',alerts:'system','api-documents':'system',profile:'session'};
  return labels[page] || 'unknown';
}

function performanceApiLabel(path) {
  // Only fixed labels leave this caller; paths, query values and IDs never do.
  const route=String(path).split('?')[0];
  if(route==='/api/uic/setup/status')return 'bootstrap';
  if(route.startsWith('/api/uic/auth/'))return 'session';
  if(route==='/api/uic/overview')return 'home';
  if(route.startsWith('/api/uic/calendar/'))return 'calendar';
  if(route==='/api/uic/institutions')return 'institutions';
  if(route.startsWith('/api/uic/institutions/'))return 'institution_detail';
  if(route.startsWith('/api/uic/task-candidates'))return 'task_candidates';
  if(route.includes('/preview'))return 'task_preview';
  if(route==='/api/uic/task-center/tasks')return 'tasks';
  if(route.startsWith('/api/uic/realtime/tasks')||route.startsWith('/api/uic/tasks')||route.startsWith('/api/uic/query-tasks'))return 'tasks';
  if(route.startsWith('/api/uic/scheduled-tasks'))return 'scheduled';
  if(route.startsWith('/api/uic/document'))return 'documents';
  if(route.startsWith('/api/uic/service-definitions'))return 'reference';
  return 'other';
}

async function api(path, options = {}) {
  const method = String(options.method || 'GET').toUpperCase();
  const headers = {...(options.headers || {})};
  const requestSession=sessionIdentity.capture(), requestToken=state.token;
  if (requestToken) headers.Authorization = `Bearer ${requestToken}`;
  if (options.body && typeof options.body !== 'string' && !(typeof FormData !== 'undefined' && options.body instanceof FormData)) { headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(options.body); }
  let response, timing;
  try { timing=window.UICPerformance?.apiStart(performanceApiLabel(path));if(timing?.requestId){for(const key of Object.keys(headers))if(key.toLowerCase()==='x-request-id')delete headers[key];headers['X-Request-ID']=timing.requestId;} } catch (_) {}
  const {onRequest,responseType,...fetchOptions}=options;
  try { onRequest?.({requestId:headers['X-Request-ID']}); } catch (_) {}
  try { response = await fetch(path, {...fetchOptions, headers}); }
  catch (cause) { try { timing?.fail(); } catch (_) {} if (cause?.name==='AbortError') throw cause; const error=new Error('暂时无法连接业务服务，请检查网络后重试');error.availabilityCode='UIC_NETWORK_UNAVAILABLE';throw error; }
  if(response.ok&&responseType==='blob'){
    const blob=await response.blob();
    try{timing?.finish(response.status);}catch(_){}
    if(!sessionIdentity.matches(requestSession,state.token))throw new Error('登录状态已变化，请重新操作');
    return blob;
  }
  let body = {};
  try { body = await response.json(); } catch (cause) {
    if(cause?.name!=='SyntaxError'){
      try { timing?.fail(); } catch (_) {}
      if(cause?.name==='AbortError')throw cause;
      const error=new Error('暂时无法读取业务服务响应，请检查网络后重试');error.availabilityCode='UIC_NETWORK_UNAVAILABLE';throw error;
    }
    body = {message: `服务返回了无法解析的内容：${method} ${path}（HTTP ${response.status}）`};
  }
  try { timing?.finish(response.status); } catch (_) {}
  if (!response.ok) {
    if (response.status === 401 && !path.includes('/auth/login') && sessionIdentity.matches(requestSession,state.token)) renderAuth(true);
    const availabilityCode=['UIC_API_UNAVAILABLE','UIC_API_TIMEOUT','UIC_API_BUSY'].includes(body.error_code)?body.error_code:undefined;
    const error = new Error(body.message || '请求失败'); error.code = availabilityCode?undefined:body.error_code; error.availabilityCode = availabilityCode||(response.status===504?'UIC_API_TIMEOUT':[502,503].includes(response.status)?'UIC_API_UNAVAILABLE':undefined); error.detail = body.detail; error.status=response.status; throw error;
  }
  if(!sessionIdentity.matches(requestSession,state.token)){const error=new Error('登录状态已变化，请重新操作');error.code='STALE_SESSION';throw error;}
  const invalidationKeys = window.UICRuntime.invalidationKeysForMutation(method, path);
  if (invalidationKeys.length && sessionIdentity.matches(requestSession,state.token)) pageResourceCache.invalidate(invalidationKeys);
  return body.data || {};
}

async function boot() {
  try {
    const setup = await api('/api/uic/setup/status');
    if (!setup.initialized) return renderAuth(false);
    const rulesLink=window.location?.hash?.split('/')[0]==='#syntax-rules';
    // A new rules tab authenticates through the same-origin HttpOnly ReconFlow session cookie.
    if (!state.token && !rulesLink) return renderAuth(true);
    const session=sessionIdentity.capture(), me = await api('/api/uic/auth/me');if(!sessionIdentity.matches(session,state.token))return;state.user = me.user;
    resumeInstitutionDeletions();
    const previewResume=window.UICTaskPage?.readTaskPreviewNavigation(sessionStorage,state.user?.user_id);
    if(previewResume && !rulesLink){state.taskTab=previewResume.mode;state.previewResume=previewResume;renderShell('tasks');}
    else renderInitialLocation();
  } catch (error) { if(error.code==='STALE_SESSION')return;if(['UIC_API_UNAVAILABLE','UIC_API_TIMEOUT','UIC_API_BUSY','UIC_NETWORK_UNAVAILABLE','TASK_CENTER_BUSY'].includes(error.availabilityCode||error.code)||error.status>=500){renderServiceUnavailable(error);return;}renderAuth(true); if (error.message) toast(error.message, true); }
}

function renderServiceUnavailable(error) {
  app.innerHTML = `<main class="auth-page"><section class="auth-panel"><div class="auth-box" role="status"><h2>ReconFlow 页面已打开</h2><p>${escapeHtml(error?.message || '业务服务暂不可用，请稍后重试')}</p><p>恢复连接后可继续访问机构和任务资料。</p><button class="button" id="retryServiceConnection" type="button">重新连接</button></div></section></main>`;
  document.querySelector('#retryServiceConnection')?.addEventListener('click',()=>void boot());
}

function renderAuth(initialized) {
  disposeDashboardCalendar();
  window.UICInstitutionReminders?.dispose();
  window.UICProfileSync?.dispose();
  disposeOpsDialogs({resetSummary:true});sessionIdentity.transition('');state.token='';state.user=null;state.page='auth';
  ++pageRenderGeneration;++taskRenderGeneration;++taskListRenderGeneration;++institutionRenderGeneration;++institutionDetailGeneration;
  taskEditorDialog?.close('auth',true);
  window.UICUserCenter?.activeDialog?.()?.close('auth',true);
  state.institutions=[];state.serviceModules=[];state.currentOrg='';state.previewResume=null;state.profileUsernameSuccess='';
  scheduleEditActionRecovery='';clearSessionCaches();sessionStorage.removeItem('uic_token');
  const accountKeys=[];
  for(let index=0;index<sessionStorage.length;index++){const key=sessionStorage.key(index);if(/^uic_(task_draft_v4:|schedule_edit_v2:|precreated_content_edit_|realtime_task_draft_v3$|schedule_create_context$|schedule_edit_intent$|open_institution$|recent_task_institutions_v1$|last_task_institution_selection_v1$)/.test(key||''))accountKeys.push(key);}
  accountKeys.forEach(key=>sessionStorage.removeItem(key));
  app.innerHTML = `<main class="auth-page">
    <section class="auth-brand"><div class="brand-mark">ReconFlow</div><div><h1>统一管理身份、机构配置与查询任务</h1><p>机构公共信息全局共享，业务权限直接绑定服务模块；ReconFlow 记录任务的实际操作者与执行状态。</p></div><div class="auth-points"><span>超级管理员统一创建用户并分配服务模块</span><span>普通用户可同时负责一个或多个服务模块</span><span>实时任务与定时任务在任务中心统一管理</span></div></section>
    <section class="auth-panel"><form id="authForm" class="auth-box"><h2>${initialized ? '登录 ReconFlow' : '初始化 ReconFlow'}</h2><p>${initialized ? '使用超级管理员或业务账号登录。' : '首次使用请创建本地超级管理员，账号密码不会写入源码。'}</p>
      <div class="field"><label>用户名</label><input class="input" name="username" autocomplete="username" required autofocus></div>
      <div class="field"><label>密码</label><input class="input" name="password" type="password" minlength="${initialized ? 1 : 6}" autocomplete="current-password" required></div>
      <button class="button auth-submit" type="submit">${initialized ? '登录' : '创建超级管理员'}</button>
    </form></section></main>`;
  document.querySelector('#authForm').addEventListener('submit', async event => {
    event.preventDefault(); const form = new FormData(event.currentTarget); const button = event.currentTarget.querySelector('button'); button.disabled = true;
    try {
      if (!initialized) { await api('/api/uic/setup', {method:'POST', body:Object.fromEntries(form)}); toast('初始化成功，请登录'); return renderAuth(true); }
      const loginSession=sessionIdentity.capture(),data = await api('/api/uic/auth/login', {method:'POST', body:Object.fromEntries(form)});if(!sessionIdentity.matches(loginSession,state.token))return;disposeOpsDialogs({resetSummary:true});clearSessionCaches();state.token = data.access_token; state.user = data.user;sessionIdentity.transition(state.token);sessionStorage.setItem('uic_token', state.token); resumeInstitutionDeletions(); if(['#syntax-rules','#api-documents'].includes(window.location?.hash?.split('/')[0]))renderInitialLocation();else renderShell('dashboard');
    } catch (error) { toast(error.message, true); button.disabled = false; }
  });
}

const navGroups = [
  {label:'业务工作',items:[['dashboard','概览','DB'],['institutions','机构中心','JG'],['tasks','任务中心','RW']]},
  {label:'系统管理',items:[['services','服务定义','FW'],['syntax-rules','语法限制','YF'],['users','用户管理','YH']]},
  {label:'系统观察',items:[['audit','审计日志','SJ'],['monitor','系统状态','JK'],['alerts','告警中心','GJ']]},
  {label:'开发者服务',items:[['api-documents','API 文档','WD']]}
];

function mountShell() {
  if (app.querySelector('.layout')) {
    const profileButton=app.querySelector('.side-user-profile');
    if(profileButton){profileButton.querySelector('.avatar').textContent=(state.user.display_name||state.user.username).slice(0,1);profileButton.querySelector('.meta strong').textContent=state.user.display_name;profileButton.querySelector('.meta small').textContent=state.user.is_superadmin?'超级管理员':state.user.username;}
    const roleTag=app.querySelector('.role-tag');if(roleTag)roleTag.textContent=state.user.is_superadmin?'超级管理员':'业务用户';
    return;
  }
  const nav = navGroups.map(group=>`<div class="nav-group"><div class="nav-group-label">${group.label}</div>${group.items.map(item=>`<button data-page="${item[0]}" title="${item[1]}" aria-label="${item[1]}"><span class="nav-icon" aria-hidden="true">${item[2]}</span><span class="side-nav-label">${item[1]}</span></button>`).join('')}</div>`).join('');
  app.innerHTML = `<div class="layout"><aside class="sidebar"><div class="side-logo"><div class="logo">R</div><div><strong>ReconFlow</strong><small>机构与任务管理</small></div></div><nav class="nav">${nav}</nav><div class="side-user"><button class="side-user-profile" data-page="profile" title="进入个人中心"><span class="avatar">${escapeHtml((state.user.display_name || state.user.username).slice(0,1))}</span><span class="meta"><strong>${escapeHtml(state.user.display_name)}</strong><small>${state.user.is_superadmin ? '超级管理员' : escapeHtml(state.user.username)}</small></span></button><button id="logout" class="icon-button" title="退出">↪</button></div></aside><section class="main"><header class="topbar"><div class="button-row"><button id="mobileMenu" class="icon-button mobile-menu">☰</button><div class="crumb"><strong id="crumbTitle">ReconFlow</strong><span>统一身份与任务管理工作台</span></div></div><div class="top-actions"><span class="role-tag">${state.user.is_superadmin ? '超级管理员' : '业务用户'}</span></div></header><div id="content" class="content"></div></section></div>`;
  document.querySelectorAll('[data-page]').forEach(button => button.addEventListener('click', () => renderPage(button.dataset.page)));
  window.UICAlerts?.mount({
    api, toast, escapeHtml, renderPage, user:state.user,
    openTask(id,scheduled) {
      state.taskTab=scheduled?'scheduled':'realtime';
      state.taskCenterTab='list';
      Object.assign(unifiedTaskState,unifiedTaskDefaults,{task_kind:state.taskTab,q:id,more_open:true});
      Object.assign(scheduled?scheduledTaskState:taskRecordState,{page:1,q:id});
      if(scheduled)pendingCalendarScheduleId=id;
      renderPage('tasks');
    }
  });
  document.querySelector('#logout').addEventListener('click', logout);
  document.querySelector('#mobileMenu').addEventListener('click', () => document.querySelector('.layout').classList.toggle('menu-open'));
}

function renderShell(page) { mountShell(); scheduleHighVolumePrefetch(); return renderPage(page); }

async function renderPage(page) {
  const restoringDocument = page === 'api-documents' && restoringNavigation;
  if(page==='roles')page='users';
  if(isOpsReviewProcessingBusy()){syncNavigationToCurrentView();toast('OPS 审核正在处理，请等待本次结果',true);return;}
  if(window.UICInstitutionOps?.canLeave&&!await window.UICInstitutionOps.canLeave()){syncNavigationToCurrentView();return;}
  if(window.UICInstitutionReviewMaterials?.canLeave){if(!await window.UICInstitutionReviewMaterials.canLeave()){syncNavigationToCurrentView();return;}window.UICInstitutionReviewMaterials.disposeActive();}
  if(document.querySelector('#opsSyncDialog'))disposeOpsDialogs();
  if(taskEditorDialog?.isOpen()&&page!==taskEditorOrigin?.page&&!taskEditorDialog.close('navigate'))return;
  const activeUserDialog=window.UICUserCenter?.activeDialog?.();
  if(activeUserDialog?.isOpen()&&page!=='users'&&!activeUserDialog.close('navigate'))return;
  if(!canLeaveBusinessArchive())return;
  window.UICInstitutionReminders?.dispose();
  window.UICProfileSync?.dispose();
  disposeBusinessArchive();
  const previousPage=state.page;
  window.UICAlerts?.leave();
  window.UICInstitutionOps?.disposeActive?.();
  state.institutionPageLoader?.dispose();
  disposeDashboardCalendar();
  if(page==='institutions'&&previousPage!=='institutions'&&!restoringNavigation){state.institutionView='list';state.institutionCenterTab='institutions';}
  if(state.page==='tasks' && page!=='tasks'){taskCenterRefreshController?.dispose();taskCenterRefreshController=null;disposeTaskStatistics();window.UICTaskPage?.clearTaskPreviewNavigation(sessionStorage,state.user?.user_id);}
  if (previousPage === 'api-documents') {
    window.UICApiDocuments?.dispose();
    if (page === previousPage && !restoringDocument && window.location.hash !== '#api-documents') {
      window.history.pushState({page}, '', '#api-documents');
    }
  }
  mountShell(); state.page = page;
  const openingRuleLink=page==='syntax-rules'&&window.location?.hash?.startsWith('#syntax-rules/');
  if(window.location&&previousPage!==page&&!restoringNavigation&&!restoringDocument&&!openingRuleLink)window.history.pushState({page},'',page==='monitor'?`#monitor/${state.systemTab||'status'}`:`#${page}`);
  document.querySelectorAll('[data-page]').forEach(button => button.classList.toggle('active', button.dataset.page === page));
  document.querySelector('.layout')?.classList.remove('menu-open');
  loading();
  try{if (globalThis.performance?.mark) performance.mark('uic-nav-feedback');}catch(_){}
  const generation = ++pageRenderGeneration;
  let navigation=null;
  try { navigation=window.UICPerformance?.navigate(performancePageLabel(page)); } catch (_) {}
  activePerformanceNavigation=navigation;
  try {
    const outcome=await loadPage(page);
    if (generation !== pageRenderGeneration || outcome?.navigationHandled || outcome?.status==='cancelled' || (outcome?.isCurrent&&!outcome.isCurrent())) return;
    if(outcome?.status==='error'){try{window.UICPerformance?.error(navigation);}catch(_){}return;}
    markPageInteractive(page,navigation,generation);
    const painted=()=>{if(generation!==pageRenderGeneration||(outcome?.isCurrent&&!outcome.isCurrent()))return;try{window.UICPerformance?.complete(navigation);}catch(_){}
      try{if (globalThis.performance?.mark) { performance.mark('uic-first-content'); performance.mark('uic-content-complete'); }}catch(_){} };
    if(typeof requestAnimationFrame==='function')requestAnimationFrame(painted);else painted();
  } catch (error) {
    if (generation === pageRenderGeneration) {try{window.UICPerformance?.error(navigation);}catch(_){}toast(error.message, true);}
  }
}

function renderInitialLocation(){
  if(window.UICInstitutionReviewMaterials?.hasUnsavedChanges?.()||window.UICInstitutionReviewMaterials?.isSaving?.()){return window.UICInstitutionReviewMaterials.canLeave().then(allowed=>{if(allowed){window.UICInstitutionReviewMaterials.disposeActive();return renderInitialLocation();}syncNavigationToCurrentView();});}
  if(typeof isOpsReviewProcessingBusy==='function'&&isOpsReviewProcessingBusy()){syncNavigationToCurrentView();return;}
  if(window.UICInstitutionOps?.hasUnsavedChanges?.()||window.UICInstitutionOps?.isSaving?.()){
    return window.UICInstitutionOps.canLeave().then(allowed=>{if(allowed)return renderInitialLocation();syncNavigationToCurrentView();});
  }
  const parts=(window.location?.hash||'').replace(/^#/,'').split('/');
  const page=parts[0]==='roles'?'users':parts[0]==='system'?'monitor':['dashboard','institutions','tasks','services','syntax-rules','users','audit','monitor','profile','alerts','api-documents'].includes(parts[0])?parts[0]:'dashboard';
  const activeDialog=taskEditorDialog?.isOpen()?taskEditorDialog:window.UICUserCenter?.activeDialog?.();
  if(activeDialog?.isOpen()&&!activeDialog.close('navigate')){syncNavigationToCurrentView();return;}
  if(!canLeaveBusinessArchive()){syncNavigationToCurrentView();return;}
  if(page==='institutions'&&parts[1]==='archives'&&['contracts','projects','orders'].includes(parts[2])){state.institutionCenterTab=parts[2];state.institutionView='list';sessionStorage.removeItem('uic_open_institution');}
  else if(page==='institutions'&&!parts[1]){state.institutionView='list';state.institutionCenterTab='institutions';sessionStorage.removeItem('uic_open_institution');}
  if(page==='institutions'&&parts[1]&&parts[1]!=='archives'){state.institutionCenterTab='institutions';try{sessionStorage.setItem('uic_open_institution',JSON.stringify({institution_id:decodeURIComponent(parts[1]),tab:decodeURIComponent(parts[2]||'basic')}));}catch(_){}}
  if(page==='tasks'){
    const view=parts[1];
    state.taskCenterTab=['exceptions','statistics'].includes(view)?view:'list';
    if(['realtime','scheduled'].includes(view))state.taskTab=view;
    Object.assign(unifiedTaskState,{task_kind:['realtime','scheduled'].includes(view)?view:'',page:1});
    if(view==='realtime')unifiedTaskState.execution_history='';
  }
  if(page==='monitor'&&['status','exceptions'].includes(parts[1]))state.systemTab=parts[1];
  restoringNavigation=true;
  try{return renderShell(page);}finally{restoringNavigation=false;}
}
function syncNavigationToCurrentView(){
  let hash=`#${state.page}`;
  if(state.page==='tasks'&&['exceptions','statistics'].includes(state.taskCenterTab))hash+=`/${state.taskCenterTab}`;
  else if(state.page==='tasks'&&['scheduled','realtime'].includes(unifiedTaskState.task_kind))hash+=`/${unifiedTaskState.task_kind}`;
  if(state.page==='monitor')hash+=`/${state.systemTab||'status'}`;
  if(state.page==='institutions'&&state.institutionView==='detail')hash+=`/${encodeURIComponent(state.currentOrg)}/${encodeURIComponent(state.orgTab||'basic')}`;
  if(state.page==='institutions'&&state.institutionView!=='detail'&&state.institutionCenterTab&&state.institutionCenterTab!=='institutions')hash+=`/archives/${state.institutionCenterTab}`;
  window.history.pushState({page:state.page},'',hash);
}
window.addEventListener?.('beforeunload',event=>{if(isOpsReviewProcessingBusy()||window.UICInstitutionOps?.hasUnsavedChanges?.()||window.UICInstitutionOps?.isSaving?.()||window.UICInstitutionReviewMaterials?.hasUnsavedChanges?.()||window.UICInstitutionReviewMaterials?.isSaving?.()){event.preventDefault();event.returnValue='';}});
window.addEventListener?.('popstate',()=>{if(state.user)void renderInitialLocation();});

async function logout() { const logoutSession=sessionIdentity.capture();try { await api('/api/uic/auth/logout', {method:'POST'}); } catch (_) {}if(!sessionIdentity.matches(logoutSession,state.token))return;clearSessionCaches();renderAuth(true); }
function setCrumb(title) { document.querySelector('#crumbTitle').textContent = title; }
function pageTitle(title, description, actions = '') { return `<div class="page-title"><div><h1>${escapeHtml(title)}</h1><p>${escapeHtml(description)}</p></div><div class="button-row">${actions}</div></div>`; }
function loading() { document.querySelector('#content').innerHTML = '<div class="boot" style="min-height:360px"><span class="spinner"></span><span>正在加载…</span></div>'; }

async function loadPage(page) {
  if (page === 'alerts') {
    setCrumb('告警中心');
    return window.UICAlerts.render(document.querySelector('#content'));
  }
  if (page === 'api-documents') {
    const generation = pageRenderGeneration;
    setCrumb('API 文档');
    return window.UICApiDocuments.render({
      root: document.querySelector('#content'), api, toast, escapeHtml, navigate:renderInitialLocation,
      isCurrent: () => state.page === page && generation === pageRenderGeneration,
    });
  }
  const pages = {dashboard:renderDashboard,institutions:renderInstitutions,tasks:renderTasks,services:renderServices,'syntax-rules':renderSyntaxRules,users:renderUsers,tenants:renderTenants,audit:renderAudit,monitor:renderMonitor,profile:renderProfile};
  return await (pages[page] || renderDashboard)();
}

async function renderDashboard() {
  const renderGeneration=pageRenderGeneration,token=state.token;
  setCrumb('工作台概览'); const data = await api('/api/uic/overview'); const counts = data.counts;
  if(renderGeneration!==pageRenderGeneration||state.page!=='dashboard')return;
  state.dashboardTab ||= 'arrangements';
  document.querySelector('#content').innerHTML = `${pageTitle('工作台概览','集中查看 ReconFlow 配置与任务安排。','<button class="button" data-go="tasks">+ 发起实时查询</button>')}
    <div class="dashboard-workspace-tabs" role="group" aria-label="概览分区"><button type="button" data-dashboard-tab="configuration">配置概况</button><button type="button" data-dashboard-tab="arrangements">任务安排</button></div>
    <div id="dashboardConfiguration">
    <div class="stats">${[
      ['机构总数',counts.institutions?.total||0,`启用 ${counts.institutions?.enabled||0} · 停用 ${counts.institutions?.disabled||0}`],
      ['服务模块',counts.service_modules?.total||0,`已启用 ${counts.service_modules?.enabled||0}`],
      ['用户总数',counts.users?.total||0,`已启用 ${counts.users?.enabled||0}`],
      ['实时任务记录',counts.realtime_tasks||0,'历史记录保留'],
    ].map(([name,value,hint])=>`<div class="stat"><span>${name}</span><strong>${value}</strong><small>${hint}</small></div>`).join('')}</div>
    <section class="panel"><div class="panel-head"><div><h2>配置与服务概况</h2><p>仅展示全局数量，不展开具体机构或任务。</p></div></div><div class="panel-body service-grid dashboard-service-grid"><div class="service-item"><strong>启用机构 ${counts.institutions?.enabled||0}</strong><p>停用机构 ${counts.institutions?.disabled||0}</p></div><div class="service-item"><strong>定时任务 ${counts.scheduled_tasks?.total||0}</strong><p>启用 ${counts.scheduled_tasks?.enabled||0} · 停用 ${counts.scheduled_tasks?.disabled||0}</p></div><div class="service-item"><strong>引擎关键字 ${counts.keywords||0}</strong><p>全部机构配置总数</p></div><div class="service-item"><strong>测绘语句 ${counts.survey_queries||0}</strong><p>全部平台配置总数</p></div></div></section>
    <section class="panel" id="dashboardCursorProgress"></section>
    <section class="panel" id="dashboardCollectionVolume"></section>
    </div><section class="dashboard-calendar-panel" id="dashboardCalendar"></section>`;
  document.querySelector('[data-go="tasks"]').onclick = () => renderShell('tasks');
  const navigateCalendar = (page, scheduleId, action) => {
    if (page === 'tasks') {
      state.taskTab = 'scheduled';
      Object.assign(scheduledTaskState, {page:1,q:scheduleId||'',org_name:'',module_code:'',status:'',creator:'',next_from:'',next_to:''});
      Object.assign(unifiedTaskState,unifiedTaskDefaults,{task_kind:'scheduled',q:scheduleId||'',more_open:true});
      state.taskCenterTab='list';
      pendingCalendarScheduleId = scheduleId || '';
      pendingCalendarEditScheduleId = action === 'edit' ? scheduleId || '' : '';
    }
    renderShell(page);
  };
  let firstCalendarRead=null;
  const calendarApi=(path,options)=>{const pending=api(path,options);if(!firstCalendarRead)firstCalendarRead=pending;return pending;};
  let navigation=activePerformanceNavigation,navigationFailed=false,calendarReady=null;
  const selectDashboardTab = tab => {
    dashboardCalendarController?.dispose();dashboardCalendarController=null;
    disposeDashboardCharts();
    state.dashboardTab=tab;
    const arrangements=tab==='arrangements';
    document.querySelector('.layout')?.classList.toggle('calendar-task-workspace',arrangements);
    document.querySelector('#dashboardConfiguration').hidden=arrangements;
    const root=document.querySelector('#dashboardCalendar');root.hidden=!arrangements;
    document.querySelectorAll('[data-dashboard-tab]').forEach(button=>{const active=button.dataset.dashboardTab===tab;button.classList.toggle('active',active);button.setAttribute('aria-pressed',String(active));});
    if(arrangements){
      const active=()=>renderGeneration===pageRenderGeneration&&state.page==='dashboard'&&state.dashboardTab==='arrangements'&&token===state.token&&document.querySelector('#dashboardCalendar')===root;
      dashboardCalendarController=globalThis.UICDashboardCalendar.mount(root,calendarApi,navigateCalendar,{
        isActive:active,
        onLoading:()=>{if(active()&&navigationFailed){try{navigation=window.UICPerformance?.navigate('dashboard');activePerformanceNavigation=navigation;}catch(_){}navigationFailed=false;}},
        onOutcome:outcome=>{
          const isCurrent=()=>active()&&outcome.isCurrent();
          if(!isCurrent()||outcome.status==='cancelled')return;
          if(outcome.status==='error'){navigationFailed=true;try{window.UICPerformance?.error(navigation);}catch(_){}return;}
          const owner=navigation;
          requestAnimationFrame(()=>{if(!isCurrent())return;markPageInteractive('dashboard',owner,renderGeneration,isCurrent);try{window.UICPerformance?.complete(owner);if(globalThis.performance?.mark){performance.mark('uic-first-content');performance.mark('uic-content-complete');}}catch(_){} });
        },
      });
      calendarReady=dashboardCalendarController.ready;
    }else{
      const chartRoot=document.querySelector('#dashboardCursorProgress');
      const collectionRoot=document.querySelector('#dashboardCollectionVolume');
      const chartActive=()=>renderGeneration===pageRenderGeneration&&state.page==='dashboard'&&state.dashboardTab==='configuration'&&token===state.token&&chartRoot.isConnected;
      dashboardCursorProgressController=globalThis.UICDashboardCursorProgress.mount(chartRoot,api,{isActive:chartActive});
      dashboardCollectionVolumeController=globalThis.UICDashboardCollectionVolume.mount(collectionRoot,api,{isActive:chartActive});
    }
  };
  document.querySelectorAll('[data-dashboard-tab]').forEach(button=>button.onclick=()=>selectDashboardTab(button.dataset.dashboardTab));
  selectDashboardTab(state.dashboardTab);
  markPageInteractive('dashboard');
  if(calendarReady){await calendarReady;return {navigationHandled:true};}
  if(firstCalendarRead)await firstCalendarRead;
}

function institutionCenterTabs() {
  return `<div class="tabs institution-center-tabs" role="tablist" aria-label="机构中心分类">${[['institutions','机构管理'],['contracts','合同档案'],['projects','项目档案'],['orders','服务订单']].map(([key,label])=>`<button type="button" role="tab" aria-selected="${(state.institutionCenterTab||'institutions')===key}" class="tab ${(state.institutionCenterTab||'institutions')===key?'active':''}" data-institution-center-tab="${key}">${label}</button>`).join('')}</div>`;
}
function canLeaveBusinessArchive() {
  const host=document.querySelector('[data-business-archive-host]');
  return !host||!window.UICBusinessArchives?.canLeave||window.UICBusinessArchives.canLeave(host);
}
function disposeBusinessArchive() {
  const host=document.querySelector('[data-business-archive-host]');
  if(host)window.UICBusinessArchives?.destroy?.(host);
}
function bindInstitutionCenterTabs() {
  document.querySelectorAll('[data-institution-center-tab]').forEach(button=>button.onclick=async()=>{
    if(window.UICInstitutionOps?.canLeave&&!await window.UICInstitutionOps.canLeave())return;if(window.UICInstitutionReviewMaterials?.canLeave){if(!await window.UICInstitutionReviewMaterials.canLeave())return;window.UICInstitutionReviewMaterials.disposeActive();}
    if(!canLeaveBusinessArchive())return;
    disposeBusinessArchive();
    state.institutionCenterTab=button.dataset.institutionCenterTab;state.institutionView='list';
    if(state.institutionCenterTab==='institutions')syncInstitutionLocation('');
    else history.pushState({page:'institutions'},'',`#institutions/archives/${state.institutionCenterTab}`);
    void renderInstitutions();
  });
}

async function renderInstitutions() {
  if(window.UICInstitutionOps?.canLeave&&!await window.UICInstitutionOps.canLeave())return;if(window.UICInstitutionReviewMaterials?.canLeave){if(!await window.UICInstitutionReviewMaterials.canLeave())return;window.UICInstitutionReviewMaterials.disposeActive();}
  if(!canLeaveBusinessArchive())return;
  window.UICInstitutionOps?.disposeActive?.();
  disposeBusinessArchive();
  state.institutionPageLoader?.dispose();
  window.UICInstitutionReminders?.dispose();
  window.UICProfileSync?.dispose();
  const renderGeneration=pageRenderGeneration, institutionGeneration=++institutionRenderGeneration;
  let navigation=activePerformanceNavigation,navigationFailed=false;
  state.institutionList ||= {query:'',status:'',scope:'',scroll:0,page:1};
  const session=sessionIdentity.capture();
  state.institutionView ||= 'list';
  let openInstitutionTarget=null;
  try { openInstitutionTarget=JSON.parse(sessionStorage.getItem('uic_open_institution')||'null'); } catch (_) {}
  sessionStorage.removeItem('uic_open_institution');
  setCrumb('机构中心');
  state.institutionCenterTab ||= 'institutions';
  const isViewCurrent=()=>sessionIdentity.matches(session,state.token)&&renderGeneration===pageRenderGeneration&&institutionGeneration===institutionRenderGeneration&&state.page==='institutions';
  const loadReferences=async()=>{
    const [data,definitions]=await Promise.all([cachedApi('institutions','/api/uic/institutions?view=catalog'),cachedApi('service-definitions','/api/uic/service-definitions',120000)]);
    if(!isViewCurrent())return false;
    state.institutions=data.institutions||[];
    state.serviceModules=definitions.modules||[];
    return true;
  };
  if(((openInstitutionTarget&&!openInstitutionTarget.institution_id)||state.institutionCenterTab!=='institutions')&&!await loadReferences())return;
  if(openInstitutionTarget){
    state.institutionCenterTab='institutions';
    const resolved=openInstitutionTarget.institution_id ? {institutionId:String(openInstitutionTarget.institution_id),tab:openInstitutionTarget.tab||'basic'} : window.UICTaskPage.resolveInstitutionReturnTarget(openInstitutionTarget,state.institutions);
    state.currentOrg=resolved.institutionId;state.orgTab=resolved.tab;
    state.institutionSelectionError=resolved.institutionId ? '' : '目标机构不存在、无权访问或名称不唯一，请返回机构列表重新选择。';
    state.institutionView=resolved.institutionId?'detail':'list';
  }
  const hasSelectedInstitution=Boolean(state.currentOrg);
  if(hasSelectedInstitution)state.institutionSelectionError='';
  else if(state.institutionView==='detail'){state.currentOrg='';state.institutionView='list';}
  if(state.institutionCenterTab!=='institutions'){
    document.querySelector('#content').innerHTML=`${pageTitle('机构中心','统一查看机构档案、合同、项目与服务订单。')}${institutionCenterTabs()}<div data-business-archive-host></div>`;
    bindInstitutionCenterTabs();
    const host=document.querySelector('[data-business-archive-host]');
    if(!window.UICBusinessArchives)throw new Error('业务档案组件未加载');
    const isCurrent=()=>sessionIdentity.matches(session,state.token)&&renderGeneration===pageRenderGeneration&&institutionGeneration===institutionRenderGeneration&&state.page==='institutions'&&host.isConnected!==false&&document.querySelector('[data-business-archive-host]')===host;
    await window.UICBusinessArchives.initialize({host,api,escapeHtml,toast,user:state.user,institutions:state.institutions,modules:state.serviceModules,kind:state.institutionCenterTab,hostIsCurrent:isCurrent,onInstitution:id=>{if(!canLeaveBusinessArchive())return;state.institutionCenterTab='institutions';state.currentOrg=id;state.institutionView='detail';state.orgTab='basic';syncInstitutionLocation(id);void renderInstitutions();}});
    if(isCurrent())markPageInteractive('institutions',navigation,renderGeneration,isCurrent);
    return {status:isCurrent()?'applied':'cancelled',isCurrent};
  }
  if(state.institutionView==='detail'&&hasSelectedInstitution){
    const current=state.institutions.find(item=>item.institution_id===state.currentOrg);
    document.querySelector('#content').innerHTML=`${pageTitle(current?.org_name||'机构详情','机构中心 · 机构详情','<button id="backToInstitutionList" class="button secondary" type="button">← 返回机构列表</button>')}<div id="orgDetail"><section class="panel"><div class="boot" style="min-height:320px"><span class="spinner"></span><span>正在加载机构详情…</span></div></section></div>`;
    document.querySelector('#backToInstitutionList').onclick=async()=>{if(window.UICInstitutionOps?.canLeave&&!await window.UICInstitutionOps.canLeave())return;if(window.UICInstitutionReviewMaterials?.canLeave){if(!await window.UICInstitutionReviewMaterials.canLeave())return;window.UICInstitutionReviewMaterials.disposeActive();}if(!canLeaveBusinessArchive())return;disposeBusinessArchive();state.institutionView='list';syncInstitutionLocation('');void renderInstitutions();};
    markPageInteractive('institutions');
    return await loadCurrentInstitutionDetail(state.currentOrg,renderGeneration,institutionGeneration,++institutionDetailGeneration);
  }
  document.querySelector('#content').innerHTML=`${pageTitle('机构中心','浏览机构列表，点击机构查看完整档案与配置。')}${institutionCenterTabs()}${state.institutionSelectionError?`<div class="task-mode-warning">${escapeHtml(state.institutionSelectionError)}</div>`:''}<section class="panel institution-list-panel"><div class="panel-head"><div><h2>机构列表</h2><p></p></div><div class="button-row"><button id="opsSyncButton" class="ops-sync-button" type="button" disabled>OPS同步信息加载中…</button><button id="profileSyncButton" class="ops-sync-button" type="button">机构信息同步</button><button id="institutionRemindersButton" class="ops-sync-button" type="button">机构到期提醒</button>${state.user?.is_superadmin?'<button id="quickCreateInstitution" class="button" type="button">＋ 新建机构</button>':''}<div id="institutionTransferActions" class="button-row"></div></div></div><div class="panel-body institution-list-filters"><label>机构名称或 OPS ID<input id="orgSearch" class="input" type="search" value="${escapeHtml(state.institutionList.query)}" placeholder="搜索机构名称或 OPS ID"></label><label>状态<select id="orgStatusFilter" class="select"><option value="">全部状态</option><option value="enabled" ${state.institutionList.status==='enabled'?'selected':''}>启用</option><option value="disabled" ${state.institutionList.status==='disabled'?'selected':''}>停用</option></select></label><label>客户范围<select id="orgScopeFilter" class="select"><option value="">全部客户范围</option><option value="domestic" ${state.institutionList.scope==='domestic'?'selected':''}>国内客户</option><option value="international" ${state.institutionList.scope==='international'?'selected':''}>国际客户</option></select></label>${window.UICInstitutionListFilters.frequencyControl(state.institutionList,escapeHtml)}<label>授权状态<select id="orgAuthorizationFilter" class="select">${window.UICInstitutionListFilters.authorizationOptions([],state.institutionList,escapeHtml)}</select></label></div><div class="table-wrap institution-list-scroll" id="institutionListScroll"><table class="table institution-list-table"><thead><tr><th>机构名称</th><th>主 / 子机构关系</th><th>状态</th><th>授权状态</th><th>检测频率</th><th>交付日期</th><th>开启模块数量</th><th>操作</th></tr></thead><tbody id="orgList"></tbody></table></div><div id="institutionPager" class="panel-body button-row" aria-live="polite"></div></section>`;
  bindInstitutionCenterTabs();
  const orgSearch=document.querySelector('#orgSearch'),quickCreate=document.querySelector('#quickCreateInstitution');
  const scroll=document.querySelector('#institutionListScroll'),list=document.querySelector('#orgList'),pager=document.querySelector('#institutionPager');
  const active=()=>sessionIdentity.matches(session,state.token)&&renderGeneration===pageRenderGeneration&&institutionGeneration===institutionRenderGeneration&&state.page==='institutions'&&state.institutionView==='list'&&document.querySelector('#orgList')===list;
  const paintPager=pagination=>{
    pager.innerHTML=`<span>共 ${pagination.total} 条，第 ${pagination.page} / ${pagination.pages} 页</span><div class="button-row"><button class="button secondary small" type="button" data-institution-page="${pagination.page-1}" ${pagination.page<=1?'disabled':''}>上一页</button><button class="button secondary small" type="button" data-institution-page="${pagination.page+1}" ${pagination.page>=pagination.pages?'disabled':''}>下一页</button>${window.UICConfigPagination.renderJump({...pagination,label:'机构列表'})}</div>`;
    window.UICConfigPagination.bindJump(pager,{onJump:async number=>{if(!active())return;state.institutionList.page=number;state.institutionList.scroll=0;await loader.load(state.institutionList);},onError:error=>toast(error.message,true)});
    pager.querySelectorAll('[data-institution-page]').forEach(button=>button.onclick=()=>{if(button.disabled)return;state.institutionList.page=Number(button.dataset.institutionPage);state.institutionList.scroll=0;void loader.load(state.institutionList);});
  };
  const loader=window.UICInstitutionSearch.createPageLoader({
    request:path=>cachedApi('institutions:page',path),isActive:active,
    onLoading:()=>{if(navigationFailed){try{navigation=window.UICPerformance?.navigate('institutions');activePerformanceNavigation=navigation;}catch(_){}navigationFailed=false;}state.institutionList.loading=true;list.innerHTML='<tr><td colspan="8" class="empty" role="status">正在加载机构列表…</td></tr>';pager.querySelectorAll('button').forEach(button=>button.disabled=true);},
    onData:(result,isCurrent)=>{state.institutionList.page=result.pagination.page;document.querySelector('#orgAuthorizationFilter').innerHTML=window.UICInstitutionListFilters.authorizationOptions(result.filter_options?.authorization_statuses||[],state.institutionList,escapeHtml);drawOrgList(result.institutions||[]);paintPager(result.pagination);const count=document.querySelector('.institution-list-panel .panel-head p');if(count)count.textContent=`${result.pagination.total} 家机构`;
      requestAnimationFrame(()=>{
        if(!isCurrent())return;
        scroll.scrollTop=state.institutionList.scroll;state.institutionList.loading=false;
        markPageInteractive('institutions',navigation,renderGeneration,isCurrent);
        requestAnimationFrame(()=>{if(!isCurrent())return;try{window.UICPerformance?.complete(navigation);if(globalThis.performance?.mark){performance.mark('uic-first-content');performance.mark('uic-content-complete');}}catch(_){}});
      });},
    onError:error=>{state.institutionList.loading=false;list.innerHTML=`<tr><td colspan="8" class="empty" role="alert">机构列表加载失败：${escapeHtml(error.message)}</td></tr>`;pager.innerHTML='<button class="button secondary small" type="button" data-institution-retry>重新加载</button>';pager.querySelector('[data-institution-retry]').onclick=()=>loader.load(state.institutionList);navigationFailed=true;try{window.UICPerformance?.error(navigation);}catch(_){}},
  });
  const changed=debounce=>{state.institutionList.page=1;state.institutionList.scroll=0;return debounce?loader.debounce(state.institutionList):loader.load(state.institutionList);};
  orgSearch.addEventListener('input',event=>{const raw=event.target.value.trim();state.institutionList.query=raw;changed(true);});
  document.querySelector('#orgStatusFilter').onchange=event=>{state.institutionList.status=event.target.value;void changed(false);};
  document.querySelector('#orgScopeFilter').onchange=event=>{state.institutionList.scope=event.target.value;void changed(false);};
  document.querySelector('#orgAuthorizationFilter').onchange=event=>{const value=event.target.value;state.institutionList.authorizationMissing=value==='missing';state.institutionList.authorizationStatus=value.startsWith('status:')?value.slice(7):'';void changed(false);};
  window.UICInstitutionListFilters.bindFrequency(document.querySelector('#institutionFrequencyFilter'),{filters:state.institutionList,onChange:()=>void changed(false),isCurrent:active});
  scroll.addEventListener('scroll',()=>{if(active()&&!state.institutionList.loading)state.institutionList.scroll=scroll.scrollTop;});
  state.institutionPageLoader=loader;
  void loader.load(state.institutionList);
  if(quickCreate)quickCreate.onclick=async()=>{
    try {
      if(!window.UICInstitutionCreationWizard)return toast('机构创建向导未加载',true);
      if(!await loadReferences()||!active())return;
      const initialName=window.UICInstitutionServiceRecords.institutionCreateInitialName(orgSearch.value.trim(),state.institutions);
      await window.UICInstitutionCreationWizard.open({api,toast,escapeHtml,user:state.user,initialName,institutions:state.institutions,modules:state.serviceModules,onCreated:async result=>{state.currentOrg=result.institution.institution_id;state.institutionView='detail';state.orgTab='basic';syncInstitutionLocation(state.currentOrg,state.orgTab);await renderInstitutions();}});
    } catch(error) {
      if(active())toast(error.message,true);
    }
  };
  document.querySelector('#opsSyncButton').onclick=()=>openOpsSyncDialog();
  window.UICProfileSync?.mount({button:document.querySelector('#profileSyncButton'),api,
    formatTime:window.UICInstitutionConfig.formatTime,isCurrent:active,canManage:Boolean(state.user?.is_superadmin),
    onApproved:()=>{
      pageResourceCache.invalidate(['institutions','institution-detail:','configuration-library:','task-candidates:organization']);
      if(active())void loader.load(state.institutionList);
    }});
  window.UICInstitutionReminders?.mount({button:document.querySelector('#institutionRemindersButton'),
    api, escapeHtml, formatTime:window.UICInstitutionConfig.formatTime, isCurrent:active,
    onMetadataSaved:()=>{
      pageResourceCache.invalidate(['institutions:page','institution-detail:']);
      if(active())void loader.load(state.institutionList);
    }});
  const outcome=await loader.ready;
  if(active()){
    void loadInstitutionOpsSummary(renderGeneration,institutionGeneration);
    if(window.initializeInstitutionTransfer){
      void window.initializeInstitutionTransfer({host:document.querySelector('#institutionTransferActions'),api,escapeHtml,toast,institution:null,
        loadModules:async()=> (await cachedApi('service-definitions','/api/uic/service-definitions',120000)).modules||[],
        token:state.token,refreshInstitution:()=>renderInstitutions(),user:state.user,isCurrent:active
      }).catch(error=>{if(active())toast(error.message,true);});
    }
  }
  return {...outcome,navigationHandled:true};
}

function filteredInstitutionRows(){
  const {query='',status='',scope=''}=state.institutionList||{},q=query.toLowerCase();
  return state.institutions.filter(item=>window.UICInstitutionSearch.matchesInstitutionRecord(item,q)&&(!status||(status==='disabled'?(item.enabled===false):(item.enabled!==false)))&&(!scope||(item.customer_scope||item.profile?.customer_scope)===scope));
}

function syncInstitutionLocation(id,tab=state.orgTab){
  const hash=id?`#institutions/${encodeURIComponent(id)}/${encodeURIComponent(tab||'basic')}`:'#institutions';
  if(window.location&&window.location.hash!==hash)window.history.pushState({page:'institutions'},'',hash);
}

async function loadInstitutionOpsSummary(renderGeneration,institutionGeneration) {
  const request=++opsSyncSummaryRequestSequence,generation=state.opsSyncRequestGeneration;
  try {
    const data=await api('/api/uic/ops-sync/summary');
    if(renderGeneration!==pageRenderGeneration||institutionGeneration!==institutionRenderGeneration||state.page!=='institutions')return;
    if(!applyOpsSyncSummary(data.summary,request,generation))return;
    const button=document.querySelector('#opsSyncButton');
    if(button)button.disabled=false;
  } catch(error) {
    if(renderGeneration!==pageRenderGeneration||institutionGeneration!==institutionRenderGeneration||state.page!=='institutions'||request!==opsSyncSummaryRequestSequence||generation!==state.opsSyncRequestGeneration)return;
    const button=document.querySelector('#opsSyncButton');if(button){button.disabled=true;button.classList.remove('alert');button.textContent='OPS同步信息加载失败';button.title=error.message||'加载失败';}
  }
}

async function loadCurrentInstitutionDetail(institutionId,renderGeneration,institutionGeneration,detailGeneration,options={}) {
  const detail=document.querySelector('#orgDetail'),token=state.token;
  const isCurrent=()=>!(renderGeneration!==pageRenderGeneration||institutionGeneration!==institutionRenderGeneration||state.page!=='institutions'||detailGeneration!==institutionDetailGeneration||token!==state.token||document.querySelector('#orgDetail')!==detail);
  if(!isCurrent())return {status:'cancelled'};
  const heading=document.querySelector('#content .page-title h1'),current=state.institutions.find(item=>item.institution_id===institutionId);
  if(heading)heading.textContent=current?.org_name||current?.name||'机构详情';
  try {
    await drawInstitutionDetail(institutionId,{...options,renderGeneration,institutionGeneration,detailGeneration});
    return {status:isCurrent()?'applied':'cancelled',isCurrent};
  } catch(error) {
    if(!isCurrent()||error?.name==='AbortError')return {status:'cancelled'};
    const errorHost=document.querySelector(options.tabOnly?'#orgTabBody':'#orgDetail');
    if(errorHost){errorHost.innerHTML=`<section class="panel"><div class="empty">机构详情加载失败：${escapeHtml(error.message)} <button class="button secondary small" type="button" data-retry-institution-detail>重试</button></div></section>`;errorHost.querySelector('[data-retry-institution-detail]').onclick=()=>{if(isCurrent())return options.tabOnly?loadCurrentInstitutionDetail(institutionId,renderGeneration,institutionGeneration,detailGeneration,options):renderPage('institutions');};}
    return {status:'error',isCurrent};
  }
}

function institutionScopeText(item = {}) {
  const scope=String(item.customer_scope || item.profile?.customer_scope || '').trim();
  return ({domestic:'国内客户',international:'国际客户'})[scope] || scope;
}

function institutionIdentityText(item = {}) {
  const scopeLabel=institutionScopeText(item) || '客户范围未提供';
  const opsId=item.ops_tenant_id || (item.ops_ids?.length===1 ? item.ops_ids[0] : '');
  return `${scopeLabel} · OPS ID: ${opsId || '未提供'} · 机构 ID: ${item.institution_id || '未提供'}`;
}

function institutionOpsIdText(item = {}) {
  const opsId=String(item.ops_tenant_id || '').trim();
  return opsId ? `OPS ID：${opsId}` : '未提供 OPS ID';
}

function institutionScheduleText(schedule={}) {
  if(['once','monthly'].includes(schedule.schedule_kind))return window.UICTaskCenter.frequency(schedule);
  const cron=String(schedule.cron||schedule.cron_expression||'').trim();
  const zone=String(schedule.timezone||'').trim();
  let label='';
  if(['interval','interval_hours','interval_days'].includes(schedule.schedule_kind)&&Number(schedule.interval_minutes)>0){
    const minutes=Number(schedule.interval_minutes);
    label=minutes%1440===0?`每 ${minutes/1440} 天`:minutes%60===0?`每 ${minutes/60} 小时`:`每 ${minutes} 分钟`;
  }else if(['hourly','daily','weekly'].includes(schedule.schedule_kind)){
    label=({hourly:'每小时',daily:'每天',weekly:'每周一次'})[schedule.schedule_kind];
    const start=String(schedule.first_start_at||'');
    if(start&&zone&&/(?:Z|[+-]\d{2}:?\d{2})$/.test(start)){
      try{
        const parts=new Intl.DateTimeFormat('zh-CN',{timeZone:zone,hour:'2-digit',minute:'2-digit',weekday:'long',hourCycle:'h23'}).formatToParts(new Date(start));
        const field=name=>parts.find(part=>part.type===name)?.value||'';
        if(schedule.schedule_kind==='daily')label=`每天 ${field('hour')}:${field('minute')}`;
        else if(schedule.schedule_kind==='weekly')label=`每周${field('weekday').slice(-1)} ${field('hour')}:${field('minute')}`;
        else label=`每小时 ${field('minute')} 分`;
      }catch(_){label+=`（首次 ${start}）`;}
    }else if(start)label+=`（首次 ${start}）`;
  }else{
    const parts=cron.split(/\s+/),[minute,hour,day,month,weekday]=parts;
    if(parts.length===5&&/^\d+$/.test(minute)&&/^\d+$/.test(hour)&&Number(minute)<60&&Number(hour)<24&&day==='*'&&month==='*'){
      const time=`${hour.padStart(2,'0')}:${minute.padStart(2,'0')}`;
      if(weekday==='*')label=`每天 ${time}`;
      else if(/^[0-7]$/.test(weekday))label=`每周${['日','一','二','三','四','五','六','日'][Number(weekday)]} ${time}`;
    }
    if(!label&&cron){
      const description=window.UICTaskCenter.frequency({...schedule,cron_expression:cron});
      label=description==='频率未配置'?`Cron ${cron}`:description;
    }
    if(!label)label='时间未配置';
  }
  return `${label}${zone&&zone!=='Asia/Shanghai'?`（${zone}）`:zone?'':'（时区未提供）'}`;
}

function institutionScheduleCell(item={}) {
  const schedules=Array.isArray(item.detection_schedules)?item.detection_schedules:[];
  if(!schedules.length)return '<span class="muted">未配置启用排期</span>';
  const line=schedule=>{
    const cron=schedule.cron||schedule.cron_expression;
    const title=cron?` title="${escapeHtml(cron)}"`:'';
    return `<div${title}>${escapeHtml(schedule.module_name||schedule.module_code||'任务')}：${escapeHtml(institutionScheduleText(schedule))}${schedule.exhausted?' <span class="muted">（已达执行上限）</span>':''}</div>`;
  };
  return schedules.slice(0,2).map(line).join('')+(schedules.length>2?`<details><summary>另 ${schedules.length-2} 项</summary>${schedules.slice(2).map(line).join('')}</details>`:'');
}

function drawOrgList(rows) {
  document.querySelector('#orgList').innerHTML=rows.length?rows.map(item=>{
    const parent=(item.path||[]).slice(0,-1).map(node=>node.org_name||node.name||'').filter(Boolean).join(' / ');
    const child=Boolean(item.parent_institution_id||parent),count=Number.isFinite(Number(item.enabled_module_count))?Number(item.enabled_module_count):0,total=Number.isFinite(Number(item.module_count))?Number(item.module_count):state.serviceModules?.length||0;
    return `<tr data-org="${escapeHtml(item.institution_id)}" tabindex="0"><td><strong>${escapeHtml(item.org_name)}</strong><small class="cell-subtitle">${escapeHtml('客户范围：'+(institutionScopeText(item)||'未提供')+' · '+institutionOpsIdText(item))}</small></td><td>${escapeHtml(child?(parent?`子机构 · ${parent}`:'子机构'):'主机构')}</td><td><span class="status ${item.enabled===false?'':'enabled'}">${item.enabled===false?'停用':'启用'}</span></td><td>${escapeHtml(window.UICInstitutionListFilters.authorizationLabel(item.authorization_status??item.profile?.authorization_status))}</td><td>${institutionScheduleCell(item)}</td><td>${escapeHtml(item.delivery_date||'—')}</td><td>${count} / ${total}</td><td><button class="button secondary small" type="button">查看详情 →</button></td></tr>`;
  }).join(''):'<tr><td colspan="8" class="empty">未找到符合条件的机构</td></tr>';
  document.querySelectorAll('[data-org]').forEach(row=>{const open=()=>{state.currentOrg=row.dataset.org;state.institutionView='detail';state.orgTab='basic';state.institutionSelectionError='';syncInstitutionLocation(state.currentOrg);void renderInstitutions();};row.onclick=event=>{if(event?.target?.closest?.('details'))return;open();};row.onkeydown=event=>{if(event.target?.closest?.('details'))return;if(event.key==='Enter'||event.key===' '){event.preventDefault();open();}};});
}

async function refreshInstitutionListAfterOpsUpdate() {
  const list=document.querySelector('#orgList'),renderGeneration=pageRenderGeneration,institutionGeneration=institutionRenderGeneration,session=sessionIdentity.capture();
  const isCurrent=()=>sessionIdentity.matches(session,state.token)&&state.page==='institutions'&&renderGeneration===pageRenderGeneration&&institutionGeneration===institutionRenderGeneration&&document.querySelector('#orgList')===list;
  if(!list||!isCurrent())return;
  pageResourceCache.invalidate('institutions');
  const outcome=await state.institutionPageLoader?.load(state.institutionList);
  if(!isCurrent())return;
  if(outcome?.status==='error')throw outcome.error;
  const data=await cachedApi('institutions','/api/uic/institutions?view=catalog');
  if(isCurrent())state.institutions=data.institutions||[];
}

function createOpsInstitutionRefreshOwner() {
  const owner={page:state.page,renderGeneration:pageRenderGeneration,institutionGeneration:institutionRenderGeneration,detailGeneration:institutionDetailGeneration,institutionId:state.currentOrg,detail:document.querySelector('#orgDetail'),token:state.token};
  owner.isCurrent=()=>state.page===owner.page&&pageRenderGeneration===owner.renderGeneration&&institutionRenderGeneration===owner.institutionGeneration&&institutionDetailGeneration===owner.detailGeneration&&state.currentOrg===owner.institutionId&&document.querySelector('#orgDetail')===owner.detail&&state.token===owner.token;
  return owner;
}

async function refreshVisibleInstitutionAfterOpsUpdate(owner=createOpsInstitutionRefreshOwner()) {
  if(state.page!=='institutions'||!owner.isCurrent())return;
  await refreshInstitutionListAfterOpsUpdate();
  if(owner.isCurrent()&&owner.detail&&owner.institutionId){
    owner.detailGeneration=++institutionDetailGeneration;
    await drawInstitutionDetail(owner.institutionId,{renderGeneration:owner.renderGeneration,institutionGeneration:owner.institutionGeneration,detailGeneration:owner.detailGeneration});
  }
}

function applyOpsSyncSummary(summary,request,generation){
  if(generation!==state.opsSyncRequestGeneration||request!==opsSyncSummaryRequestSequence)return false;
  state.opsSyncSummary=summary||state.opsSyncSummary;
  const button = document.querySelector('#opsSyncButton');
  if(button){button.classList.toggle('alert', Boolean(state.opsSyncSummary.pending));button.innerHTML=`OPS同步信息${state.opsSyncSummary.pending?`<span>${state.opsSyncSummary.pending}</span>`:''}`;}
  document.querySelectorAll('[data-ops-sync-tab]').forEach(tab=>{const status=tab.dataset.opsSyncTab,count=state.opsSyncSummary[status]||0;tab.textContent=`${{pending:'待审核',approved:'已通过',rejected:'未通过'}[status]}${count?` ${count}`:''}`;});
  return true;
}

async function refreshOpsSyncSummary(generation=state.opsSyncRequestGeneration) {
  const request=++opsSyncSummaryRequestSequence;
  const data = await api('/api/uic/ops-sync/summary');
  applyOpsSyncSummary(data.summary,request,generation);
}

async function openOpsSyncDialog() {
  let dialog=document.querySelector('#opsSyncDialog');
  if(!dialog){
    document.body.insertAdjacentHTML('beforeend','<div id="opsSyncDialog" class="modal ops-sync-modal" hidden><div class="modal-card ops-sync-card"><div class="modal-head"><div><h2>OPS同步信息</h2><p>新机构收到 OPS 推送后直接建档；已有机构可先修改业务内容，再审核更新。审核通过后写入 ReconFlow，缺少的资产字段自动创建，字段内容按原文保存。</p></div><button class="icon-button" data-close-ops-sync type="button">×</button></div><div class="ops-sync-toolbar"><label class="ops-sync-select-all"><input type="checkbox" data-ops-sync-select-current-tab> 全选当前标签页全部数据</label><button class="button small" data-ops-sync-batch-approve type="button" hidden>批量通过并更新</button><button class="button danger small" data-ops-sync-delete-selected type="button">删除选中</button><span class="warning-text" data-ops-sync-selection-status role="status"></span></div><form class="ops-sync-filters" data-ops-sync-filters><input class="input" name="q" data-ops-sync-filter-query list="opsSyncSearchSuggestions" placeholder="搜索机构名 / OPS ID / 审核ID"><datalist id="opsSyncSearchSuggestions" data-ops-sync-search-suggestions></datalist><select class="select" name="sort_by" data-ops-sync-sort-by><option value="tab_entry_time">数据进入当前页时间</option><option value="ops_received_at">OPS传入时间</option><option value="institution_name">机构名</option><option value="ops_tenant_id">OPS ID</option></select><select class="select" name="sort_dir" data-ops-sync-sort-dir><option value="desc">降序</option><option value="asc">升序</option></select><button class="button small" type="submit">查询</button><button class="button secondary small" data-ops-sync-filter-reset type="button">重置</button></form><div class="ops-sync-tabs"><button class="tab active" data-ops-sync-tab="pending" type="button">待审核</button><button class="tab" data-ops-sync-tab="approved" type="button">已通过</button><button class="tab" data-ops-sync-tab="rejected" type="button">未通过</button></div><div id="opsSyncBody" class="ops-sync-body"></div><div data-ops-sync-pager></div></div></div>');
    dialog=document.querySelector('#opsSyncDialog');
    dialog.querySelector('[data-close-ops-sync]').onclick=()=>{if(!isOpsReviewProcessingBusy())disposeOpsDialogs();else toast('OPS 审核正在处理，请等待本次结果',true);};
    dialog.querySelectorAll('[data-ops-sync-tab]').forEach(button=>button.onclick=async()=>{
      if(!mayChangeOpsSelection())return;state.opsSyncTab=button.dataset.opsSyncTab;
      dialog.querySelectorAll('[data-ops-sync-tab]').forEach(tab=>tab.classList.toggle('active',tab.dataset.opsSyncTab===state.opsSyncTab));
      await renderOpsSyncReviews();
    });
    const runOpsSyncFilter=async form=>{if(!mayChangeOpsSelection())return;state.opsSyncFilters={query:String(form.q.value||''),sortBy:String(form.sort_by.value||'tab_entry_time'),sortDir:String(form.sort_dir.value||'desc')};await renderOpsSyncReviews();};
    dialog.querySelector('[data-ops-sync-filters]').onsubmit=async event=>{event.preventDefault();if(opsSyncSuggestionTimer){clearTimeout(opsSyncSuggestionTimer);opsSyncSuggestionTimer=null;}await runOpsSyncFilter(event.currentTarget);};
    dialog.querySelector('[data-ops-sync-filter-query]').oninput=event=>{if(!mayChangeOpsSelection())return;const input=event.currentTarget;if(opsSyncSuggestionTimer)clearTimeout(opsSyncSuggestionTimer);opsSyncSuggestionTimer=setTimeout(()=>{opsSyncSuggestionTimer=null;refreshOpsSyncSearchSuggestions(input);},250);};
    dialog.querySelector('[data-ops-sync-filter-reset]').onclick=async()=>{if(!mayChangeOpsSelection())return;const form=dialog.querySelector('[data-ops-sync-filters]');state.opsSyncFilters={query:'',sortBy:'tab_entry_time',sortDir:'desc'};if(form){form.q.value='';form.sort_by.value='tab_entry_time';form.sort_dir.value='desc';}await renderOpsSyncReviews();};
    dialog.querySelector('[data-ops-sync-select-current-tab]').onchange=event=>{if(!mayChangeOpsSelection())return;state.opsSyncSelectedAll=event.target.checked;opsGroupSelectionErrors.clear();state.opsSyncSelected.clear();state.opsSyncSelectedGroups.clear();state.opsSyncExcludedReviewIds.clear();syncOpsSelectionUi();};
    dialog.querySelector('[data-ops-sync-delete-selected]').onclick=()=>deleteSelectedOpsReviews();
    const batchButton=dialog.querySelector('[data-ops-sync-batch-approve]');if(batchButton)batchButton.onclick=()=>openOpsBatchReviewDialog();
  }
  const filterForm=dialog.querySelector('[data-ops-sync-filters]');
  if(filterForm){filterForm.q.value=state.opsSyncFilters.query;filterForm.sort_by.value=state.opsSyncFilters.sortBy;filterForm.sort_dir.value=state.opsSyncFilters.sortDir;}
  dialog.hidden=false;
  await renderOpsSyncReviews();
}

async function refreshOpsSyncSearchSuggestions(input) {
  const query=String(input?.value||'').trim(), datalist=document.querySelector('[data-ops-sync-search-suggestions]');
  const owner=captureOpsOwner(),request=++opsSuggestionSequence;if(!datalist)return;
  if(!query){datalist.innerHTML='';return;}
  try {
    const data=await api(`/api/uic/ops-sync/reviews?status=${encodeURIComponent(state.opsSyncTab)}&limit=8&offset=0&q=${encodeURIComponent(query)}&sort_by=tab_entry_time&sort_dir=desc`);
    if(!owner.isCurrent()||request!==opsSuggestionSequence||String(input?.value||'').trim()!==query)return;
    const options=[], seen=new Set();
    (data.reviews||[]).forEach(review=>{
      [review.institution_name, review.ops_tenant_id].forEach(value=>{
        const text=String(value||'').trim();
        if(text&&!seen.has(text)){seen.add(text);options.push(text);}
      });
    });
    datalist.innerHTML=options.map(value=>`<option value="${escapeHtml(value)}"></option>`).join('');
  } catch(_error) {
    if(owner.isCurrent()&&request===opsSuggestionSequence)datalist.innerHTML='';
  }
}

function opsSyncValue(value, empty = '—') {
  if(value===undefined||value===null||value==='')return empty;
  if(Array.isArray(value)||typeof value==='object')return JSON.stringify(value, null, 2);
  return String(value);
}

function isOpsSyncStructuredValue(value) {
  return value !== null && typeof value === 'object';
}

function opsSyncStructuredSummary(value, empty = '—') {
  if(value===undefined||value===null||value==='')return empty;
  if(Array.isArray(value)) {
    if(!value.length)return empty;
    const objectItems=value.filter(item=>item&&typeof item==='object'&&!Array.isArray(item));
    if(objectItems.length) {
      const keys=[];
      objectItems.forEach(item=>Object.keys(item).forEach(key=>{if(!keys.includes(key))keys.push(key);}));
      const fields=keys.slice(0,4).join('、');
      return `${value.length} 条对象${fields?`，字段：${fields}${keys.length>4?' 等':''}`:''}`;
    }
    return `${value.length} 项`;
  }
  if(typeof value==='object') {
    const keys=Object.keys(value);
    return keys.length?`对象，字段：${keys.slice(0,4).join('、')}${keys.length>4?' 等':''}`:'空对象';
  }
  return String(value);
}

function registerOpsSyncDetailValue(key, label, value) {
  if(!state.opsSyncDetailValues)state.opsSyncDetailValues=new Map();
  state.opsSyncDetailValues.set(key,{label,value});
}

function opsSyncValueMarkup(value, options = {}) {
  const empty=options.empty || '—';
  if(value===undefined||value===null||value==='')return `<span class="muted">${escapeHtml(empty)}</span>`;
  if(isOpsSyncStructuredValue(value)) {
    registerOpsSyncDetailValue(options.detailKey, options.label || '具体数值', value);
    return `<div class="ops-sync-cell-value"><span class="ops-sync-value-summary">${escapeHtml(opsSyncStructuredSummary(value, empty))}</span><button class="button ghost small ops-sync-detail-button" data-ops-sync-detail="${escapeHtml(options.detailKey)}" type="button">查看具体数值</button></div>`;
  }
  return `<code>${escapeHtml(opsSyncValue(value, empty))}</code>`;
}

function opsSyncDetailMarkup(value) {
  if(Array.isArray(value)&&value.length&&value.every(item=>item&&typeof item==='object'&&!Array.isArray(item))) {
    const keys=[];
    value.forEach(item=>Object.keys(item).forEach(key=>{if(!keys.includes(key))keys.push(key);}));
    if(keys.length&&keys.length<=12) {
      return `<div class="ops-sync-detail-count">共 ${escapeHtml(String(value.length))} 条</div><div class="ops-sync-detail-table-wrap"><table class="ops-sync-detail-table"><thead><tr><th>#</th>${keys.map(key=>`<th>${escapeHtml(key)}</th>`).join('')}</tr></thead><tbody>${value.map((item,index)=>`<tr><td>${index+1}</td>${keys.map(key=>`<td>${escapeHtml(opsSyncValue(item[key], ''))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
    }
  }
  return `<pre class="ops-sync-json"><code>${escapeHtml(opsSyncValue(value, ''))}</code></pre>`;
}

function normalizeOpsReviewDiff(diff = {}) {
  const next = {...diff};
  if (next.field_label === '机构信息 / 匹配状态' && next.incoming === 'unmatched') {
    next.incoming = '未匹配到现有机构';
  }
  const groupNote = '自动更新 ReconFlow 将同步更新源代码、文库、网盘三个模块';
  const legacyNotes = ['自动更新 ReconFlow 将默认更新源代码子模块', 'OPS 未具体区分数字资产泄露具体模块，请负责人自主区分'];
  if (next.field_label === '数字资产泄露－源代码 / 监控状态' && (next.note === groupNote || legacyNotes.includes(next.note))) {
    next.field_label = '数字资产泄露 / 监控状态';
    next.module_code = '';
    next.module_name = '数字资产泄露';
  }
  if (next.field_label === '数字资产泄露 / 监控状态') {
    if (!next.note || legacyNotes.includes(next.note)) {
      next.note = groupNote;
    }
  }
  return next;
}

function opsReviewStatusText(review) {
  const reviewText = {pending:'待审核', approved:'已通过', rejected:'未通过'}[review?.review_status] || '未知状态';
  const applyText = {pending:'待更新', applied_auto:'已更新', applied_manual:'已处理', current_changed:'待更新'}[review?.apply_status];
  return review?.review_status === 'approved' && applyText ? `${reviewText} · ${applyText}` : reviewText;
}

function opsReviewSummaryMarkup(review) {
  const processed = review?.review_status === 'approved' && review?.apply_status !== 'pending';
  const processedText = review?.apply_status === 'current_changed'
    ? '等待重新更新 ReconFlow'
    : `${review?.apply_status === 'applied_manual' ? '已处理' : '已更新'} · ${formatTime(review?.applied_at)}`;
  return `<div class="ops-sync-summary"><div><span>机构名</span><strong>${escapeHtml(review?.institution_name || '未匹配机构')}</strong></div><div><span>传入时间</span><strong>${escapeHtml(formatTime(review?.created_at))}</strong></div><div><span>OPS ID</span><strong>${escapeHtml(review?.ops_tenant_id || '未提供')}</strong></div><div><span>状态</span><strong>${escapeHtml(opsReviewStatusText(review))}</strong></div>${review?.has_edits?`<div class="ops-sync-processed"><span>已人工修改</span><strong>${escapeHtml(review.edited_by_name||'管理员')} · ${escapeHtml(formatTime(review.edited_at))}</strong></div>`:''}${processed ? `<div class="ops-sync-processed"><span>处理信息</span><strong>${escapeHtml(processedText)}</strong></div>` : ''}</div>`;
}

function opsReviewRowsMarkup(review) {
  const diffs = (review?.diffs || []).map(normalizeOpsReviewDiff);
  if (!diffs.length) return '<div class="empty">没有字段差异</div>';
  return `<div class="ops-sync-table-wrap"><table class="ops-sync-table"><thead><tr><th>类型</th><th>字段名</th><th>本次待写入值</th></tr></thead><tbody>${diffs.map((diff,index) => { const fieldName=diff.field_label || diff.field_key || ''; const fieldKey=diff.field_key || index; const incomingKey=`${review?.review_id || 'review'}:${fieldKey}:incoming:${index}`; return `<tr><td>${escapeHtml(diff.operation || '')}</td><td><strong>${escapeHtml(fieldName)}</strong>${diff.note ? `<small class="cell-subtitle warning-text">${escapeHtml(diff.note)}</small>` : ''}</td><td><div class="ops-sync-new-value">${opsSyncValueMarkup(diff.incoming,{detailKey:incomingKey,label:`${fieldName} / 本次待写入值`,empty:''})}${review?.review_status === 'approved' ? `<button class="button ghost small" data-ops-sync-copy="${escapeHtml(review.review_id)}" data-ops-sync-copy-field="${escapeHtml(fieldKey)}" type="button">复制</button>` : ''}</div></td></tr>`; }).join('')}</tbody></table></div>`;
}

function isOpsReviewActionDisabled(action,reviewId){
  return !state.user?.is_superadmin||state.opsSyncReviewActionsPending.has(String(reviewId))||[...state.opsSyncBatchActionLocks].some(lock=>opsSyncBatchActionLockCoversReview(lock,reviewId));
}

function createOpsSyncBatchActionLock(selected){
  return {
    generation:state.opsSyncRequestGeneration,
    status:state.opsSyncTab,
    query:state.opsSyncFilters.query.trim(),
    all:Boolean(state.opsSyncSelectedAll),
    reviewIds:new Set(selected.map(String)),
    groupKeys:new Set(state.opsSyncSelectedGroups),
    excludedReviewIds:new Set(state.opsSyncExcludedReviewIds),
  };
}

function opsSyncBatchActionLockCoversReview(lock,reviewId){
  const id=String(reviewId),review=state.opsSyncReviewsById.get(id);
  if(lock.excludedReviewIds.has(id))return false;
  if(lock.reviewIds.has(id))return true;
  if(!review||String(review.review_status||'')!==lock.status||!opsSyncReviewMatchesBatchQuery(review,lock.query))return false;
  return lock.all||lock.groupKeys.has(String(review.group_key||''));
}

function opsSyncReviewMatchesBatchQuery(review,query){
  const needle=opsSyncAsciiCaseFold(String(query||'').trim());
  if(!needle)return true;
  return ['institution_name','ops_tenant_id','review_id','sync_id'].some(field=>opsSyncAsciiCaseFold(review?.[field]).includes(needle));
}

function opsSyncAsciiCaseFold(value){
  const source=String(value||'');
  let folded='';
  for(let index=0;index<source.length;index++){
    const code=source.charCodeAt(index);
    folded+=code>=65&&code<=90?String.fromCharCode(code+32):source[index];
  }
  return folded;
}

function opsSyncBatchActionLocksOverlap(left,right){
  const candidates=new Set([...left.reviewIds,...right.reviewIds,...state.opsSyncReviewsById.keys()]);
  for(const id of candidates)if(opsSyncBatchActionLockCoversReview(left,id)&&opsSyncBatchActionLockCoversReview(right,id))return true;
  if(left.status!==right.status)return false;
  if(left.all&&(right.all||right.groupKeys.size))return true;
  if(right.all&&(left.all||left.groupKeys.size))return true;
  for(const key of left.groupKeys)if(right.groupKeys.has(key))return true;
  return false;
}

function syncOpsReviewActionButtons(){
  const body=document.querySelector('#opsSyncBody');if(!body)return;
  ['approve','reject','auto-update','mark','delete','edit','restore'].forEach(action=>{
    body.querySelectorAll(`[data-ops-sync-${action}]`).forEach(button=>{
      button.disabled=isOpsReviewActionDisabled(action,button.getAttribute(`data-ops-sync-${action}`));
    });
  });
}

async function runOpsReviewAction(action,reviewId,operation){
  if(isOpsReviewActionDisabled(action,reviewId))return;
  const key=String(reviewId);
  // Keep this lock across listing resets and DOM replacements until the operation settles.
  const owner=captureOpsOwner();state.opsSyncReviewActionsPending.add(key);
  syncOpsReviewActionButtons();
  try { return await operation(); }
  finally { if(owner.isCurrent()){state.opsSyncReviewActionsPending.delete(key);syncOpsReviewActionButtons();syncOpsBatchToolbar();} }
}

function opsReviewActionsMarkup(review) {
  const superadmin=Boolean(state.user?.is_superadmin);
  const disabled=action=>isOpsReviewActionDisabled(action,review.review_id)?' disabled':'';
  const originalButton=review?.has_edits?`<button class="button ghost small" data-ops-sync-original="${escapeHtml(review.review_id)}" type="button">查看原始业务内容</button>`:'';
  const deleteTitle=superadmin?'删除该 OPS 审核数据':'仅超级管理员可删除 OPS 审核数据';
  const deleteButton=`<button class="button danger small" data-ops-sync-delete="${escapeHtml(review.review_id)}" title="${escapeHtml(deleteTitle)}" type="button"${disabled('delete')}>删除</button>`;
  if(review?.review_status === 'rejected') return `<div class="button-row ops-sync-actions"><span class="readonly-note">未通过原因：${escapeHtml(review.reject_reason || '未填写')}</span>${originalButton}${deleteButton}</div>`;
  if(review?.review_status === 'approved') {
    const copyAll=`<button class="button ghost small" data-ops-sync-copy-all="${escapeHtml(review.review_id)}" type="button">复制全部新值</button>${originalButton}`;
    if(!['pending','current_changed'].includes(review.apply_status)) return `<div class="button-row ops-sync-actions">${copyAll}<span class="readonly-note">${escapeHtml(review.apply_status === 'applied_manual' ? '已处理' : '已更新')}：${escapeHtml(formatTime(review.applied_at))}</span>${deleteButton}</div>`;
    const updateTitle=superadmin?'自动更新 ReconFlow':'仅超级管理员可自动更新 ReconFlow';
    return `<div class="button-row ops-sync-actions">${copyAll}<button class="button small" data-ops-sync-auto-update="${escapeHtml(review.review_id)}" title="${escapeHtml(updateTitle)}" type="button"${disabled('auto-update')}>自动更新ReconFlow</button><button class="button small" data-ops-sync-mark="${escapeHtml(review.review_id)}" type="button"${disabled('mark')}>标记为已处理</button>${deleteButton}</div>`;
  }
  return `<div class="button-row ops-sync-actions"><button class="button secondary small" data-ops-sync-edit="${escapeHtml(review.review_id)}" type="button"${disabled('edit')}>编辑数据</button>${originalButton}${review.has_edits?`<button class="button ghost small" data-ops-sync-restore="${escapeHtml(review.review_id)}" type="button"${disabled('restore')}>恢复原始内容</button>`:''}<button class="button small" data-ops-sync-approve="${escapeHtml(review.review_id)}" type="button"${disabled('approve')}>通过并更新</button><button class="button danger small" data-ops-sync-reject="${escapeHtml(review.review_id)}" type="button"${disabled('reject')}>未通过审核</button>${deleteButton}</div>`;
}

function opsApplicationMessageText(result={}) {
  const messages=[...(result.application_messages||[]),...(result.review?.application_messages||[])].map(row=>typeof row==='string'?row:row.message).filter(Boolean);
  return messages.length?' · '+[...new Set(messages)].join('；'):'';
}
function opsEditorFormMarkup(review,{original=false}={}) {
  const payload=original?review.original_payload:review.payload;
  const fields=window.UICOpsReviewEditor.fields(payload||{});
  return fields.map((field,index)=>{
    const readonly=original||field.readonly,value=field.value===null?'':String(field.value),id=`ops-editor-field-${index}`;
    const display=field.path[0]==='institution_name'&&field.readonly&&!value?(review.institution_name||'未提供'):value;
    const label=`<label for="${id}">${escapeHtml(field.label)}${field.readonly?'（只读）':''}</label>`;
    if(field.type==='boolean'&&!readonly)return `<div class="ops-editor-field">${label}<select id="${id}" data-ops-editor-field="${index}"><option value="true" ${field.value?'selected':''}>启用 / 是</option><option value="false" ${!field.value?'selected':''}>停用 / 否</option></select></div>`;
    // Initialize multiline values through the DOM to preserve a leading newline.
    if(/[\r\n]/.test(display))return `<div class="ops-editor-field">${label}<textarea id="${id}" rows="3" data-ops-editor-field="${index}" ${readonly?'readonly':''}></textarea></div>`;
    return `<div class="ops-editor-field">${label}<input id="${id}" type="text" data-ops-editor-field="${index}" value="${escapeHtml(display)}" ${readonly?'readonly':''} ${field.type==='number'?'inputmode="decimal"':''}></div>`;
  }).join('')||'<div class="empty">没有业务内容</div>';
}
function collectOpsEditorChanges(review,form) {
  return window.UICOpsReviewEditor.fields(review.payload||{}).flatMap((field,index)=>{
    if(field.readonly)return [];
    const input=form.querySelector(`[data-ops-editor-field="${index}"]`);if(!input)return [];
    const old=form.opsEditorInitialValues?.get(index)??(field.value===null?'':String(field.value));if(input.value===old)return [];
    let value=field.type==='boolean'?input.value==='true':input.value;
    if(field.type==='number'){
      value=Number(input.value);
      if(!input.value.trim()||!Number.isFinite(value))throw new Error(`${field.label}必须填写有效数字`);
      if(['quota_total','quota_used'].includes(field.path.at(-1))&&(!Number.isSafeInteger(value)||value<0))throw new Error(`${field.label}必须填写非负整数`);
    }
    return [{path:field.path,value}];
  });
}
function openOpsReviewEditor(reviewId,{original=false,restore=false}={}) {
  const review=state.opsSyncReviewsById.get(String(reviewId));
  if(!review||isOpsReviewProcessingBusy()||(!original&&isOpsReviewActionDisabled('edit',reviewId))||(!original&&review.review_status!=='pending'))return;
  const prior=document.querySelector('#opsReviewEditorDialog');prior?.remove();
  invalidateOpsBatchPlan();
  document.body.insertAdjacentHTML('beforeend',`<div id="opsReviewEditorDialog" class="modal ops-review-editor-modal" role="dialog" aria-modal="true" aria-labelledby="opsEditorTitle"><div class="modal-card ops-review-editor-card"><div class="modal-head"><div><h2 id="opsEditorTitle">${original?'原始业务内容':'编辑 OPS 数据'}</h2><p>${original?'原 OPS 推送保留不变。':'保存后仍待审核；通过后才更新 ReconFlow。机构名称与 OPS ID 沿用原推送。'}</p></div><button class="icon-button" data-ops-editor-cancel type="button" aria-label="关闭">×</button></div><form data-ops-editor-form novalidate><div class="ops-editor-fields">${opsEditorFormMarkup(review,{original})}</div><p class="warning-text" data-ops-editor-error role="alert"></p><div class="button-row">${original?'':`<button class="button" data-ops-editor-save type="submit">保存待审核内容</button>`}<button class="button secondary" data-ops-editor-back type="button">${original?'关闭':'取消'}</button></div></form></div></div>`);
  const dialog=document.querySelector('#opsReviewEditorDialog'),form=dialog.querySelector('[data-ops-editor-form]'),owner=captureOpsOwner(dialog),sessionOwner=captureOpsOwner(null),generation=state.opsSyncRequestGeneration;
  form.opsEditorInitialValues=new Map();
  window.UICOpsReviewEditor.fields((original?review.original_payload:review.payload)||{}).forEach((field,index)=>{
    const control=form.querySelector(`[data-ops-editor-field="${index}"]`);if(!control)return;
    if(control.tagName==='TEXTAREA'||control.tagName==='SELECT')control.value=field.value===null?'':String(field.value);
    // textarea.value normalizes CRLF to LF; an untouched control keeps the raw payload.
    form.opsEditorInitialValues.set(index,control.value);
  });
  const controller=window.UICOpsReviewEditor.createController({review,request:api,isCurrent:()=>owner.isCurrent()&&state.user?.is_superadmin});
  const close=()=>{if(controller.isBusy())return;controller.cancel();dialog.remove();};
  dialog.querySelector('[data-ops-editor-cancel]').onclick=close;dialog.querySelector('[data-ops-editor-back]').onclick=close;
  dialog.onkeydown=event=>{if(event.key==='Escape'){event.preventDefault();close();}if(event.key==='Tab'){const nodes=[...dialog.querySelectorAll('button,input,select,textarea')].filter(n=>!n.disabled);const first=nodes[0],last=nodes.at(-1);if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus?.();}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus?.();}}};
  dialog.querySelector('input,textarea,button')?.focus?.();
  const save=async restoring=>{
    if(!owner.isCurrent()||controller.isBusy()||isOpsReviewActionDisabled('edit',reviewId))return;
    const key=String(reviewId);let changes;
    try{changes=restoring?[]:collectOpsEditorChanges(review,form);}catch(error){form.querySelector('[data-ops-editor-error]').textContent=error.message;return;}
    state.opsSyncReviewActionsPending.add(key);syncOpsReviewActionButtons();syncOpsBatchToolbar();dialog.querySelectorAll('button,input,select,textarea').forEach(n=>n.disabled=true);
    try{const updated=await (restoring?controller.restore():controller.save(changes));if(!owner.isCurrent()||!updated)return;
      state.opsSyncReviewsById.set(key,{...updated,group_key:review.group_key});++opsSyncMutationEpoch;invalidateOpsBatchPlan();
      toast(restoring?'已恢复原始内容，仍待审核':'编辑已保存，仍待审核');dialog.remove();
      // Refresh failures never resubmit the draft; the returned effective review stays available.
      try{await refreshOpsSyncAffectedGroup(review.group_key,generation);}catch(error){if(sessionOwner.isCurrent())toast('编辑已保存，列表刷新失败，请刷新页面',true);}
    }catch(error){if(owner.isCurrent())form.querySelector('[data-ops-editor-error]').textContent=error.message;}
    finally{if(sessionOwner.isCurrent()){state.opsSyncReviewActionsPending.delete(key);syncOpsReviewActionButtons();syncOpsBatchToolbar();if(owner.isCurrent())dialog.querySelectorAll('button,input,select,textarea').forEach(n=>n.disabled=false);}}
  };
  form.onsubmit=event=>{event.preventDefault();if(!original)return save(false);};
  if(restore&&confirm('恢复 OPS 原始业务内容？保存后仍待审核。'))return save(true);
}

function opsCopyPayload(review, fieldKey = '') {
  const rows = (review?.diffs || []).map((diff,index)=>({diff:normalizeOpsReviewDiff(diff),index})).filter(({diff,index}) => !fieldKey || diff.field_key === fieldKey || String(diff.field_key || index) === String(fieldKey));
  return rows.map(({diff}) => `${diff.field_label || diff.field_key || ''}：${opsSyncValue(diff.incoming, '')}`).join('\n');
}

async function copyOpsReviewPayload(review, fieldKey = '') {
  const owner=captureOpsOwner();const text = opsCopyPayload(review, fieldKey);
  if(!text) return toast('没有可复制的新传入值', true);
  await copyTextToClipboard(text);
  if(owner.isCurrent())toast('已复制到剪贴板');
}

async function copyTextToClipboard(text) {
  if(navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
  else { const area=document.createElement('textarea');area.value=text;area.style.position='fixed';area.style.opacity='0';document.body.appendChild(area);area.select();document.execCommand('copy');area.remove(); }
}

function openOpsSyncDetailDialog(detailKey) {
  const entry=state.opsSyncDetailValues?.get(detailKey);
  if(!entry)return toast('没有找到具体数值', true);
  let dialog=document.querySelector('#opsSyncDetailDialog');
  if(!dialog){document.body.insertAdjacentHTML('beforeend','<div id="opsSyncDetailDialog" class="modal ops-sync-detail-modal" hidden><div class="modal-card ops-sync-detail-card"><div class="modal-head"><div><h2 data-ops-sync-detail-title>具体数值</h2><p>OPS 传入的对象和数组会在这里完整展开。</p></div><button class="icon-button" data-close-ops-sync-detail type="button">×</button></div><div class="ops-sync-detail-body" data-ops-sync-detail-body></div></div></div>');dialog=document.querySelector('#opsSyncDetailDialog');dialog.querySelector('[data-close-ops-sync-detail]').onclick=()=>{dialog.hidden=true;};}
  dialog.querySelector('[data-ops-sync-detail-title]').textContent=entry.label || '具体数值';
  dialog.querySelector('[data-ops-sync-detail-body]').innerHTML=opsSyncDetailMarkup(entry.value);
  dialog.hidden=false;
}

function isOpsReviewSelected(review) {
  const id=String(review?.review_id||''),groupKey=String(review?.group_key||'');
  if(state.opsSyncSelectedAll)return !state.opsSyncExcludedReviewIds.has(String(review.review_id));
  if(state.opsSyncSelectedGroups.has(groupKey))return !state.opsSyncExcludedReviewIds.has(id);
  return state.opsSyncSelected.has(id);
}

function opsSyncGroupSelectedCount(groupKey){
  const total=Number(state.opsSyncGroupsByKey.get(groupKey)?.review_count||0);
  let count=0;
  if(state.opsSyncSelectedAll)return Math.max(0,total-[...state.opsSyncExcludedReviewIds].filter(id=>(state.opsSyncReviewsById.get(id)?.group_key||state.opsSyncExcludedGroupsById?.get(id))===groupKey).length);
  for(const [id,review] of state.opsSyncReviewsById){
    if(review.group_key===groupKey&&(state.opsSyncSelectedGroups.has(groupKey)?state.opsSyncExcludedReviewIds.has(id):state.opsSyncSelected.has(id)))count++;
  }
  return state.opsSyncSelectedGroups.has(groupKey)?Math.max(0,total-count):count;
}

function opsSyncSelectionCount(){
  if(state.opsSyncSelectedAll)return Math.max(0,Number(state.opsSyncPage.review_total||0)-state.opsSyncExcludedReviewIds.size);
  let count=0;
  for(const key of state.opsSyncSelectedGroups)count+=opsSyncGroupSelectedCount(key);
  for(const id of state.opsSyncSelected)if(!state.opsSyncExcludedReviewIds.has(id)&&!state.opsSyncSelectedGroups.has(state.opsSyncReviewsById.get(id)?.group_key))count++;
  return count;
}

function syncOpsSelectionUi() {
  syncOpsBatchToolbar();
  const dialog=document.querySelector('#opsSyncDialog');if(!dialog)return;
  const all=dialog.querySelector('[data-ops-sync-select-current-tab]');if(all)all.checked=Boolean(state.opsSyncSelectedAll);
  dialog.querySelectorAll('[data-ops-sync-row-select]').forEach(input=>{input.checked=isOpsReviewSelected(state.opsSyncReviewsById.get(input.value));});
  dialog.querySelectorAll('[data-ops-sync-group]').forEach(group=>{
    const input=group.querySelector('[data-ops-sync-group-select]');
    if(input){const total=Number(state.opsSyncGroupsByKey.get(input.value)?.review_count||0),count=opsSyncGroupSelectedCount(input.value);input.checked=Boolean(total&&count===total);input.indeterminate=count>0&&count<total;if(opsGroupSelectionPending.has(input.value)||opsGroupSelectionErrors.has(input.value)){input.checked=false;input.indeterminate=true;input.title=opsGroupSelectionErrors.has(input.value)?'排除读取失败，请重试取消选择或重新勾选':'正在确认排除范围';}}
  });
}

function opsReviewCardMarkup(review) {
  return `<article class="ops-sync-review"><div class="ops-sync-card-select"><input type="checkbox" value="${escapeHtml(review.review_id)}" data-ops-sync-row-select></div><div class="ops-sync-card-content">${opsReviewSummaryMarkup(review)}${opsReviewRowsMarkup(review)}${opsReviewActionsMarkup(review)}</div></article>`;
}

function opsReviewGroupOpsIdText(group) {
  const summary = String(group?.ops_id_summary || '').trim();
  if (summary) return summary;
  const count = Number(group?.ops_id_count || 0);
  const missing = Number(group?.missing_ops_id_count || 0);
  const parts = [];
  if (count === 1) parts.push('1 个 OPS ID');
  else if (count > 1) parts.push(`${count} 个不同 OPS ID`);
  if (missing) parts.push(`${missing} 条未传 OPS ID`);
  if (!parts.length) return '未传 OPS ID';
  return parts.join('，');
}

function opsReviewGroupIdentityText(group = {}) {
  const scope=institutionScopeText(group);
  const opsId=group.ops_tenant_id || (group.ops_ids?.length===1 ? group.ops_ids[0] : '');
  return [scope,`OPS ID: ${opsId || '未提供'}`].filter(Boolean).join(' · ');
}

function createOpsSyncGroupDetailState(){
  return {reviews:[],page:{limit:20,offset:0,total:0,has_more:false},loading:false,error:'',loaded:false};
}

function resetOpsSyncListingState(){
  opsGroupSelectionPending.clear();opsGroupSelectionErrors.clear();opsSelectionLoading=false;++opsSelectionVersion;
  state.opsSyncRequestGeneration++;
  opsSyncOuterAppliedRanges=[];
  state.opsSyncPage={limit:20,offset:0,total:0,review_total:0,has_more:false,loading:false};
  state.opsSyncGroupsByKey.clear();
  state.opsSyncGroupDetails.clear();
  state.opsSyncExpandedGroups.clear();
  state.opsSyncReviewsById.clear();
  state.opsSyncDetailValues=new Map();
  state.opsSyncSelectedAll=false;
  state.opsSyncSelected.clear();
  state.opsSyncSelectedGroups.clear();
  state.opsSyncExcludedReviewIds.clear();
}

function opsSyncLastPage(page={}){
  return Math.max(1,Math.ceil((Number(page.total)||0)/(Number(page.limit)||20)));
}

function renderOpsSyncGroupDetail(groupKey,detailState){
  const reviews=detailState?.reviews||[], page=detailState?.page||{};
  const cards=reviews.map(opsReviewCardMarkup).join('');
  const more=detailState?.error
    ? `<div class="empty">追加加载失败：${escapeHtml(detailState.error)} <button class="button secondary small" data-ops-sync-group-retry="${escapeHtml(groupKey)}" data-ops-sync-group-retry-append="${Boolean(detailState.retryAppend)}" data-ops-sync-group-retry-page="${detailState.retryNumber||''}" type="button">重新加载</button></div>`
    : page.has_more && !detailState.number
    ? `<button class="button secondary small" data-ops-sync-group-load-more="${escapeHtml(groupKey)}" type="button" ${detailState.loading?'disabled':''}>${detailState.loading?'加载中…':'加载更多'}</button>`
    : detailState?.number ? '' : `<div class="readonly-note">已加载全部 ${escapeHtml(String(page.total||reviews.length))} 条</div>`;
  const pager=window.UICConfigPagination?.renderPager?.({page:detailState?.number||1,pages:opsSyncLastPage(page)},'机构审核明细')||'';
  const navigation=pager?`<div data-ops-sync-group-pager="${escapeHtml(groupKey)}">${pager}</div>`:'';
  return `${cards||'<div class="empty">暂无同步信息</div>'}<div class="ops-sync-group-more">${more}</div>${navigation}`;
}

function opsReviewGroupMarkup(group) {
  const groupKey = String(group?.group_key || '');
  if(!groupKey)throw new Error('OPS 同步分组缺少组键，请重新加载');
  const detailState = state.opsSyncGroupDetails.get(groupKey);
  const reviews = detailState?.reviews || [];
  const expanded = state.opsSyncExpandedGroups?.has(groupKey);
  const statusLabel = {pending:'待审核',approved:'已通过',rejected:'未通过'}[state.opsSyncTab] || '审核';
  const identityText=opsReviewGroupIdentityText(group);
  const allSelected = Number(group.review_count)>0 && opsSyncGroupSelectedCount(groupKey)===Number(group.review_count);
  const detailHtml=!expanded?'':detailState?.loading&&!detailState?.loaded
    ? '<div class="boot"><span class="spinner"></span><span>正在加载机构明细…</span></div>'
    : detailState?.error&&!detailState?.loaded
      ? `<div class="empty">机构明细加载失败：${escapeHtml(detailState.error)} <button class="button secondary small" data-ops-sync-group-retry="${escapeHtml(groupKey)}" type="button">重新加载</button></div>`
      : renderOpsSyncGroupDetail(groupKey,detailState);
  return `<section class="ops-sync-group" data-ops-sync-group="${escapeHtml(groupKey)}"><div class="ops-sync-group-head"><label class="ops-sync-group-select"><input type="checkbox" data-ops-sync-group-select value="${escapeHtml(groupKey)}" ${allSelected?'checked':''}> <span class="ops-sync-group-name">${escapeHtml(group?.institution_name || '未匹配机构')}</span><span class="ops-sync-group-id-count">${escapeHtml(opsReviewGroupOpsIdText(group))}</span></label><div class="ops-sync-group-count">${escapeHtml(statusLabel)} ${escapeHtml(String(group?.review_count || reviews.length))} 条</div></div><div class="ops-sync-group-summary"><div class="ops-sync-group-identity" title="${escapeHtml(identityText)}"><span>${escapeHtml(identityText)}</span></div><div><span>最新 OPS 数据传入时间: ${escapeHtml(formatTime(group?.latest_ops_received_at))}</span></div><div><span>字段差异: ${escapeHtml(String(group?.diff_count || 0))} 项</span></div><button class="button secondary small" data-ops-sync-group-toggle="${escapeHtml(groupKey)}" type="button">${expanded?'收起详情':'查看详情'}</button></div><div class="ops-sync-group-detail" data-ops-sync-group-detail="${escapeHtml(groupKey)}" ${expanded?'':'hidden'}>${detailHtml}</div></section>`;
}

function renderOpsSyncGroup(groupKey){
  const body=document.querySelector('#opsSyncBody'), group=state.opsSyncGroupsByKey.get(groupKey);
  if(!body||!group)return;
  const existing=body.querySelector(`[data-ops-sync-group="${CSS.escape(groupKey)}"]`);
  if(!existing)return;
  existing.outerHTML=opsReviewGroupMarkup(group);
  bindOpsReviewBodyEvents();
  syncOpsSelectionUi();
}

async function loadOpsSyncGroupReviews(groupKey,{append=false,number=null,generation=state.opsSyncRequestGeneration,refreshOwner=null}={}){
  const isCurrent=()=>generation===state.opsSyncRequestGeneration&&(!refreshOwner||refreshOwner.isCurrent());
  const current=state.opsSyncGroupDetails.get(groupKey)||createOpsSyncGroupDetailState();
  if(current.loading||!isCurrent())return;
  const requested=number??current.number;
  let offset=append?Number(current.page.offset||0):((requested||1)-1)*20;
  current.loading=true;current.error='';current.retryNumber=requested;current.retryAppend=append;state.opsSyncGroupDetails.set(groupKey,current);
  renderOpsSyncGroup(groupKey);
  try {
    const fetchPage=offset=>api(`/api/uic/ops-sync/review-groups/${encodePath(groupKey)}/reviews?status=${encodeURIComponent(state.opsSyncTab)}&limit=20&offset=${offset}&q=${encodeURIComponent(state.opsSyncFilters.query.trim())}&sort_by=${encodeURIComponent(state.opsSyncFilters.sortBy)}&sort_dir=${encodeURIComponent(state.opsSyncFilters.sortDir)}`);
    const ownsResult=()=>isCurrent()&&state.opsSyncGroupDetails.get(groupKey)===current;
    let data=await fetchPage(offset);
    if(!ownsResult())return;
    const last=opsSyncLastPage(data.page);
    const displayed=requested?Math.min(requested,last):null;
    if(displayed&&displayed!==requested){
      offset=(displayed-1)*20;
      data=await fetchPage(offset);
      if(!ownsResult())return;
    }
    if(displayed)current.number=displayed;
    const reviews=data.reviews||[], page=data.page||{};
    const annotated=reviews.map(review=>({...review,group_key:groupKey}));
    current.reviews=append?[...current.reviews,...annotated]:annotated;
    current.page={...page,offset:Number(page.offset||0)+reviews.length};
    current.loaded=true;
    // Counts and group metadata belong to the outer summary snapshot only.
    reviews.forEach(review=>state.opsSyncReviewsById.set(String(review.review_id),{...review,group_key:groupKey}));
  } catch(error) {
    if(isCurrent()&&state.opsSyncGroupDetails.get(groupKey)===current)current.error=error.message||'加载失败';
  } finally {
    current.loading=false;
    if(isCurrent()&&state.opsSyncGroupDetails.get(groupKey)===current)renderOpsSyncGroup(groupKey);
  }
  return current;
}

async function refreshOpsSyncAffectedGroup(groupKey,generation=state.opsSyncRequestGeneration,refreshOwner=null){
  const isCurrent=()=>generation===state.opsSyncRequestGeneration&&(!refreshOwner||refreshOwner.isCurrent());
  if(!isCurrent())return;
  let outerLoaded=false;
  try {
    const updated=await renderOpsSyncReviews({preserveDetails:true,refreshOwner});
    if(!updated||!isCurrent())return;
    outerLoaded=true;
    let failed=false;
    for(const key of Array.isArray(groupKey)?groupKey:[groupKey]){
      if(!key)continue;
      if(!state.opsSyncGroupsByKey.has(key)){
        state.opsSyncGroupDetails.delete(key);state.opsSyncExpandedGroups.delete(key);state.opsSyncSelectedGroups.delete(key);
        for(const [id,review] of state.opsSyncReviewsById)if(review.group_key===key){state.opsSyncReviewsById.delete(id);state.opsSyncSelected.delete(id);state.opsSyncExcludedReviewIds.delete(id);}
        continue;
      }
      if(!state.opsSyncGroupDetails.has(key)&&!state.opsSyncExpandedGroups.has(key))continue;
      const number=state.opsSyncGroupDetails.get(key)?.number;
      state.opsSyncGroupDetails.delete(key);
      const refreshed=await loadOpsSyncGroupReviews(key,{number,generation,refreshOwner});
      if(!isCurrent())return;
      const detail=state.opsSyncGroupDetails.get(key);
      if(refreshed!==detail)continue;
      if(!detail?.loaded||detail.error)failed=true;
    }
    if(failed)throw new Error('机构明细加载失败');
    syncOpsSelectionUi();
  }catch(error){
    if(!isCurrent())return;
    if(!refreshOwner||outerLoaded)await renderOpsSyncReviews({preserveDetails:true,refreshOwner});
    if(refreshOwner&&isCurrent())throw error;
  }
}

async function mutateOpsSyncReview(path,options){
  const owner=captureOpsOwner();
  try {
    const result=await api(path,options);
    if(!owner.isCurrent())return result;
    opsSyncMutationEpoch++;invalidateOpsReviewResources();
    return result;
  }catch(error){
    // This conflict response also persists the review's current-changed status.
    if(owner.isCurrent()&&error.code==='OPS_SYNC_CURRENT_VALUE_CHANGED')opsSyncMutationEpoch++;
    throw error;
  }
}

async function autoUpdateOpsReview(reviewId, button, createMissing=false,context={groupKey:state.opsSyncReviewsById.get(String(reviewId))?.group_key,generation:state.opsSyncRequestGeneration}) {
  const {groupKey,generation}=context;const owner=captureOpsOwner();
  const refreshOwner=createOpsInstitutionRefreshOwner();
  try {
    const result=await mutateOpsSyncReview(`/api/uic/ops-sync/reviews/${encodePath(reviewId)}/auto-update`,{method:'POST',body:{create_missing:createMissing}});
    if(!owner.isCurrent())return;const applied=Number(result.applied_count||0), pending=Number(result.pending_review_count||0);
    toast(`已自动更新 ReconFlow，共更新 ${applied} 项`+opsApplicationMessageText(result));
    try {
      await refreshOpsSyncAffectedGroup(groupKey,generation,refreshOwner);
      await refreshVisibleInstitutionAfterOpsUpdate(refreshOwner);
    } catch(error) {
      if(refreshOwner.isCurrent())toast(`自动更新已成功，页面刷新失败：${error.message||'请手动刷新页面'}`,true);
    }
  } catch(error) {
    if(!owner.isCurrent())return;
    if(error.code==='OPS_SYNC_INSTITUTION_NOT_FOUND'&&confirm('未匹配到现有机构，是否根据 OPS 推送数据自动创建机构？'))return autoUpdateOpsReview(reviewId,button,true,context);
    if(error.code==='OPS_SYNC_CURRENT_VALUE_CHANGED'){toast(error.message,true);await refreshOpsSyncAffectedGroup(groupKey,generation);return;}
    toast(error.message,true,error.code==='OPS_SYNC_IDENTITY_CHANGED'?15000:2600);
  }
}

async function deleteSelectedOpsReviews(reviewIds=null) {
  if(opsSelectionLoading||opsGroupSelectionErrors.size)return toast('机构组排除范围尚未确认，请先完成选择',true);
  const owner=captureOpsOwner();
  if(reviewIds&&reviewIds.some(id=>[...state.opsSyncBatchActionLocks].some(lock=>opsSyncBatchActionLockCoversReview(lock,id))))return toast('所选数据正在处理',true);
  if(!state.user?.is_superadmin)return toast('仅超级管理员可删除 OPS 审核数据',true);
  const selected=reviewIds||Array.from(state.opsSyncSelected), all=state.opsSyncSelectedAll&&!reviewIds, count=reviewIds?selected.length:opsSyncSelectionCount();
  const batchLock=reviewIds?null:createOpsSyncBatchActionLock(selected);
  const groupKey=reviewIds?.length===1?state.opsSyncReviewsById.get(String(reviewIds[0]))?.group_key:null,generation=state.opsSyncRequestGeneration;
  const affectedGroups=all?Array.from(state.opsSyncGroupsByKey.keys()):Array.from(new Set([...state.opsSyncSelectedGroups,...selected.map(id=>state.opsSyncReviewsById.get(String(id))?.group_key).filter(Boolean)]));
  const labels={pending:'待审核',approved:'已通过',rejected:'未通过'};
  if(!count)return toast('请选择要删除的 OPS 同步数据',true);
  if(batchLock&&([...state.opsSyncReviewActionsPending].some(id=>opsSyncBatchActionLockCoversReview(batchLock,id))||[...state.opsSyncBatchActionLocks].some(lock=>opsSyncBatchActionLocksOverlap(batchLock,lock))))return toast('所选数据中有正在处理的审核记录，请稍后再试',true);
  const message=all?`确认删除当前标签页全部 ${count} 条${labels[state.opsSyncTab]} OPS 同步数据？`:`确认删除选中的 ${count} 条 OPS 同步数据？`;
  if(!confirm(message))return;
  if(batchLock){state.opsSyncBatchActionLocks.add(batchLock);syncOpsReviewActionButtons();}
  try {
    await mutateOpsSyncReview('/api/uic/ops-sync/reviews/delete',{method:'POST',body:all?{status:batchLock.status,q:batchLock.query,excluded_review_ids:Array.from(batchLock.excludedReviewIds)}:{review_ids:selected,group_keys:reviewIds?[]:Array.from(batchLock?.groupKeys||[]),excluded_review_ids:reviewIds?[]:Array.from(batchLock?.excludedReviewIds||[]),status:batchLock?.status||state.opsSyncTab,q:batchLock?.query||state.opsSyncFilters.query.trim()}});
    if(!owner.isCurrent())return;toast('OPS 同步信息已删除');
    if(generation!==state.opsSyncRequestGeneration)return;
    if(reviewIds?.length===1){state.opsSyncSelected.delete(String(reviewIds[0]));state.opsSyncExcludedReviewIds.delete(String(reviewIds[0]));await refreshOpsSyncAffectedGroup(groupKey,generation);}
    else {state.opsSyncSelectedAll=false;state.opsSyncSelected.clear();state.opsSyncSelectedGroups.clear();state.opsSyncExcludedReviewIds.clear();await refreshOpsSyncAffectedGroup(affectedGroups,generation);}
  } catch(error) { if(owner.isCurrent())toast(error.message,true); }
  finally {if(batchLock&&owner.isCurrent()){state.opsSyncBatchActionLocks.delete(batchLock);syncOpsReviewActionButtons();}}
}

function bindOpsReviewBodyEvents() {
  const body=document.querySelector('#opsSyncBody');if(!body)return;
  body.querySelectorAll('[data-ops-sync-detail]').forEach(button=>button.onclick=()=>openOpsSyncDetailDialog(button.dataset.opsSyncDetail));
  body.querySelectorAll('[data-ops-sync-edit]').forEach(button=>button.onclick=()=>openOpsReviewEditor(button.dataset.opsSyncEdit));
  body.querySelectorAll('[data-ops-sync-original]').forEach(button=>button.onclick=()=>openOpsReviewEditor(button.dataset.opsSyncOriginal,{original:true}));
  body.querySelectorAll('[data-ops-sync-restore]').forEach(button=>button.onclick=()=>openOpsReviewEditor(button.dataset.opsSyncRestore,{restore:true}));
  body.querySelectorAll('[data-ops-sync-approve]').forEach(button=>button.onclick=()=>runOpsReviewAction('approve',button.dataset.opsSyncApprove,()=>approveOpsSyncReview(button.dataset.opsSyncApprove)));
  body.querySelectorAll('[data-ops-sync-reject]').forEach(button=>button.onclick=()=>runOpsReviewAction('reject',button.dataset.opsSyncReject,async()=>{const owner=captureOpsOwner();const groupKey=state.opsSyncReviewsById.get(button.dataset.opsSyncReject)?.group_key,generation=state.opsSyncRequestGeneration,reason=prompt('请输入未通过原因（可留空）')||'';try{await mutateOpsSyncReview(`/api/uic/ops-sync/reviews/${encodePath(button.dataset.opsSyncReject)}/reject`,{method:'POST',body:{reason}});if(!owner.isCurrent())return;toast('OPS 同步信息已归档为未通过');if(generation===state.opsSyncRequestGeneration){state.opsSyncSelected.delete(button.dataset.opsSyncReject);state.opsSyncExcludedReviewIds.delete(button.dataset.opsSyncReject);}await refreshOpsSyncAffectedGroup(groupKey,generation);}catch(error){if(owner.isCurrent())toast(error.message,true);}}));
  body.querySelectorAll('[data-ops-sync-copy]').forEach(button=>button.onclick=async()=>{const owner=captureOpsOwner();const review=state.opsSyncReviewsById.get(String(button.dataset.opsSyncCopy));if(review)try{await copyOpsReviewPayload(review,button.dataset.opsSyncCopyField);}catch(error){if(owner.isCurrent())toast(error.message,true);}});
  body.querySelectorAll('[data-ops-sync-copy-all]').forEach(button=>button.onclick=async()=>{const owner=captureOpsOwner();const review=state.opsSyncReviewsById.get(String(button.dataset.opsSyncCopyAll));if(review)try{await copyOpsReviewPayload(review);}catch(error){if(owner.isCurrent())toast(error.message,true);}});
  body.querySelectorAll('[data-ops-sync-mark]').forEach(button=>button.onclick=()=>runOpsReviewAction('mark',button.dataset.opsSyncMark,async()=>{const owner=captureOpsOwner();const groupKey=state.opsSyncReviewsById.get(button.dataset.opsSyncMark)?.group_key,generation=state.opsSyncRequestGeneration;try{await mutateOpsSyncReview(`/api/uic/ops-sync/reviews/${encodePath(button.dataset.opsSyncMark)}/mark-processed`,{method:'POST'});if(!owner.isCurrent())return;toast('OPS 同步信息已标记为人工处理');await refreshOpsSyncAffectedGroup(groupKey,generation);}catch(error){if(owner.isCurrent())toast(error.message,true);}}));
  body.querySelectorAll('[data-ops-sync-auto-update]').forEach(button=>button.onclick=()=>runOpsReviewAction('auto-update',button.dataset.opsSyncAutoUpdate,()=>autoUpdateOpsReview(button.dataset.opsSyncAutoUpdate,button)));
  body.querySelectorAll('[data-ops-sync-delete]').forEach(button=>button.onclick=()=>runOpsReviewAction('delete',button.dataset.opsSyncDelete,()=>deleteSelectedOpsReviews([button.dataset.opsSyncDelete])));
  body.querySelectorAll('[data-ops-sync-row-select]').forEach(input=>input.onchange=()=>{if(!mayChangeOpsSelection())return;const key=state.opsSyncReviewsById.get(input.value)?.group_key;if(state.opsSyncSelectedAll||state.opsSyncSelectedGroups.has(key)){if(input.checked)state.opsSyncExcludedReviewIds.delete(input.value);else state.opsSyncExcludedReviewIds.add(input.value);state.opsSyncSelected.delete(input.value);}else if(input.checked)state.opsSyncSelected.add(input.value);else state.opsSyncSelected.delete(input.value);syncOpsSelectionUi();});
  body.querySelectorAll('[data-ops-sync-group-toggle]').forEach(button=>button.onclick=async()=>{const key=button.dataset.opsSyncGroupToggle;if(state.opsSyncExpandedGroups.has(key)){state.opsSyncExpandedGroups.delete(key);renderOpsSyncGroup(key);return;}state.opsSyncExpandedGroups.add(key);renderOpsSyncGroup(key);if(!state.opsSyncGroupDetails.get(key)?.loaded)await loadOpsSyncGroupReviews(key);});
  body.querySelectorAll('[data-ops-sync-group-load-more]').forEach(button=>button.onclick=()=>loadOpsSyncGroupReviews(button.dataset.opsSyncGroupLoadMore,{append:true}));
  body.querySelectorAll('[data-ops-sync-group-retry]').forEach(button=>button.onclick=()=>loadOpsSyncGroupReviews(button.dataset.opsSyncGroupRetry,{append:button.dataset.opsSyncGroupRetryAppend==='true',number:Number(button.dataset.opsSyncGroupRetryPage)||null}));
  body.querySelectorAll('[data-ops-sync-group-select]').forEach(input=>input.onchange=()=>changeOpsGroupSelection(input));
  body.querySelectorAll('[data-ops-sync-group-pager]').forEach(pager=>{
    window.UICConfigPagination.bindPager(pager,number=>loadOpsSyncGroupReviews(pager.dataset.opsSyncGroupPager,{number}));
  });
}

async function loadOpsSyncOuterPage(offset,generation){
  // Bound retries: continued mutations leave the existing page usable for a later scroll retry.
  for(let attempt=0;attempt<2;attempt++){
    const epoch=opsSyncMutationEpoch,summaryRequest=++opsSyncSummaryRequestSequence;
    const data=await api(`/api/uic/ops-sync/reviews?status=${encodeURIComponent(state.opsSyncTab)}&limit=20&offset=${offset}&q=${encodeURIComponent(state.opsSyncFilters.query.trim())}&sort_by=${encodeURIComponent(state.opsSyncFilters.sortBy)}&sort_dir=${encodeURIComponent(state.opsSyncFilters.sortDir)}&group_by=institution`);
    if(generation!==state.opsSyncRequestGeneration)return null;
    if(epoch===opsSyncMutationEpoch)return {data,epoch,summaryRequest};
  }
  return null;
}

async function renderOpsSyncReviews({append=false,preserveDetails=false,refreshOwner=null,number=null} = {}) {
  const body=document.querySelector('#opsSyncBody');if(!body)return;
  const pager=document.querySelector('[data-ops-sync-pager]');
  const explicitPage=number??(preserveDetails?state.opsSyncPage.number:null);
  const ownerIsCurrent=()=>!refreshOwner||(refreshOwner.isCurrent()&&document.querySelector('#opsSyncBody')===body);
  if(!ownerIsCurrent())return;
  if((append||number)&&state.opsSyncPage.loading)return;
  if(!append&&!preserveDetails&&!number){if(pager)pager.innerHTML='';resetOpsSyncListingState();body.innerHTML='<div class="boot" style="min-height:220px"><span class="spinner"></span><span>正在加载同步信息…</span></div>';syncOpsSelectionUi();}
  const generation=state.opsSyncRequestGeneration;
  state.opsSyncPage.loading=true;
  try {
    let offset=append?state.opsSyncPage.offset:((explicitPage||1)-1)*20;
    let response=await loadOpsSyncOuterPage(offset,generation);
    if(!response||!ownerIsCurrent())return;
    const displayed=explicitPage?Math.min(explicitPage,opsSyncLastPage(response.data.page)):null;
    if(displayed&&displayed!==explicitPage){
      offset=(displayed-1)*20;
      response=await loadOpsSyncOuterPage(offset,generation);
      if(!response||!ownerIsCurrent())return;
    }
    const {data,epoch}=response;
    let summaryRequest=response.summaryRequest;
    let requestedEnd=offset+Number(data.page?.limit||20);
    const groups=data.groups||[];
    // Refresh the loaded summary range without downloading or discarding cached details.
    if(preserveDetails&&!explicitPage){
      const loaded=state.opsSyncPage.offset;
      let page=data.page;
      while(page?.has_more&&groups.length<Math.max(loaded,state.opsSyncPage.offset)){
        const nextResponse=await loadOpsSyncOuterPage(groups.length,generation);
        if(!nextResponse||nextResponse.epoch!==epoch||!ownerIsCurrent())return;
        const next=nextResponse.data;summaryRequest=nextResponse.summaryRequest;
        requestedEnd=groups.length+Number(next.page?.limit||20);
        data.summary=next.summary;
        if(!next.groups?.length)break;
        groups.push(...next.groups);page=next.page;
      }
      data.page={...page,offset:0};
    }
    if(generation!==state.opsSyncRequestGeneration||epoch!==opsSyncMutationEpoch||!ownerIsCurrent())return;
    // A newer tail page cannot replace an older refresh covering the loaded prefix.
    if(opsSyncOuterAppliedRanges.some(range=>range.sequence>summaryRequest&&range.start<=offset&&range.end>=requestedEnd))return true;
    const coveredEnd=data.page?.has_more?requestedEnd:Infinity;
    opsSyncOuterAppliedRanges=opsSyncOuterAppliedRanges.filter(range=>!(summaryRequest>range.sequence&&offset<=range.start&&coveredEnd>=range.end));
    opsSyncOuterAppliedRanges.push({start:offset,end:coveredEnd,sequence:summaryRequest});
    if(preserveDetails&&!explicitPage)state.opsSyncGroupsByKey.clear();
    applyOpsSyncSummary(data.summary,summaryRequest,generation);
    const page=data.page||{limit:20,offset,total:groups.length,has_more:false};
    state.opsSyncPage={...page,offset:Number(page.offset||0)+groups.length,loading:false,...(displayed?{number:displayed}:{})};
    const newGroups=append?groups.filter(group=>!state.opsSyncGroupsByKey.has(String(group.group_key))):groups;
    const existingGroups=append?groups.filter(group=>state.opsSyncGroupsByKey.has(String(group.group_key))):[];
    groups.forEach(group=>state.opsSyncGroupsByKey.set(String(group.group_key),group));
    const html=newGroups.map(opsReviewGroupMarkup).join('');
    if(append)body.insertAdjacentHTML('beforeend',html);else { const scrollTop=body.scrollTop;body.innerHTML=html||'<div class="empty">暂无同步信息</div>';body.scrollTop=preserveDetails?scrollTop:0; }
    existingGroups.forEach(group=>renderOpsSyncGroup(String(group.group_key)));
    bindOpsReviewBodyEvents();syncOpsSelectionUi();
    body.onscroll=displayed?null:()=>{if(state.opsSyncPage.has_more&&!state.opsSyncPage.loading&&body.scrollTop+body.clientHeight>=body.scrollHeight-80)renderOpsSyncReviews({append:true});};
    if(pager){
      pager.innerHTML=window.UICConfigPagination?.renderPager?.({page:displayed||1,pages:opsSyncLastPage(page)},'审核机构列表')||'';
      window.UICConfigPagination?.bindPager?.(pager,value=>renderOpsSyncReviews({number:value}));
    }
    return true;
  } catch(error) { if(generation!==state.opsSyncRequestGeneration||!ownerIsCurrent())return;if(refreshOwner)throw error;if(!append&&!preserveDetails&&!number)body.innerHTML=`<div class="empty">同步信息加载失败：${escapeHtml(error.message)}</div>`; else toast(error.message,true); }
  finally { if(generation===state.opsSyncRequestGeneration)state.opsSyncPage.loading=false; }
}

function institutionPathLabel(row = {}) {
  return (row.path || []).map(node => node.name).filter(Boolean).join(' / ') || row.org_name || row.name || '';
}

function parentInstitutionCandidates(institutions = [], current = {}) {
  return (institutions || []).filter(row => row.institution_id !== current.institution_id && !(row.path || []).some(node => node.institution_id === current.institution_id));
}

function filterParentInstitutionCandidates(candidates = [], query = '') {
  return (candidates || []).filter(row=>window.UICInstitutionSearch.matchesInstitutionRecord(row,query));
}

function renderParentInstitutionPicker({candidates = [], currentParentId = '', disabled = false, escapeHtml: esc = value => String(value)} = {}) {
  const current = (candidates || []).find(row => row.institution_id === currentParentId);
  const currentLabel = current ? institutionPathLabel(current) : '设为一级主机构';
  return `<div class="parent-institution-picker" data-parent-picker><div class="parent-picker-control"><input class="input" type="search" data-parent-search placeholder="输入机构名称模糊搜索" value="${esc(currentLabel)}" autocomplete="off" ${disabled?'disabled':''}><input type="hidden" data-parent-institution value="${esc(currentParentId || '')}"></div><div class="parent-picker-options" data-parent-options hidden></div></div>`;
}

function renderParentInstitutionOptions(candidates = [], escapeHtmlFn = value => String(value), query = '') {
  const rows = filterParentInstitutionCandidates(candidates, query).slice(0, 50);
  const primary = `<button type="button" class="parent-picker-option" data-parent-value="" data-parent-label="设为一级主机构"><strong>设为一级主机构</strong><small>不隶属于其他机构</small></button>`;
  const options = rows.map(row => {
    const label = institutionPathLabel(row);
    return `<button type="button" class="parent-picker-option" data-parent-value="${escapeHtmlFn(row.institution_id)}" data-parent-label="${escapeHtmlFn(label)}"><strong>${escapeHtmlFn(row.org_name || row.name)}</strong><small>${escapeHtmlFn(label)} · ${escapeHtmlFn(institutionIdentityText(row))}</small></button>`;
  }).join('');
  return primary + (options || '<div class="parent-picker-empty">未找到匹配机构</div>');
}

function bindParentInstitutionPicker({root, candidates, item, canEdit, api, toast, renderInstitutions, encodePath, escapeHtml: esc}) {
  if (!canEdit || !root) return;
  const input = root.querySelector('[data-parent-search]'), hidden = root.querySelector('[data-parent-institution]'), options = root.querySelector('[data-parent-options]');
  const open = () => { options.innerHTML = renderParentInstitutionOptions(candidates, esc, input.value); options.hidden = false; };
  const close = () => { options.hidden = true; };
  input.addEventListener('focus', open);
  input.addEventListener('input', open);
  input.addEventListener('keydown', event => { if (event.key === 'Escape') close(); });
  root.addEventListener('focusout', () => setTimeout(() => { if (!root.contains(document.activeElement)) close(); }, 0));
  options.addEventListener('mousedown', event => event.preventDefault());
  options.addEventListener('click', async event => {
    const button = event.target.closest('[data-parent-value]');
    if (!button) return;
    const nextValue = button.dataset.parentValue || '';
    const previousValue = hidden.value || '';
    input.value = button.dataset.parentLabel || '设为一级主机构';
    hidden.value = nextValue;
    close();
    if (nextValue === previousValue) return;
    if(!canLeaveBusinessArchive()){hidden.value=previousValue;const previous=candidates.find(row=>row.institution_id===previousValue);input.value=previous?institutionPathLabel(previous):'设为一级主机构';return;}
    if (item.descendant_count && !window.confirm(`当前机构包含 ${item.descendant_count} 个下级机构。变更后这些下级会随当前机构一起移动，是否继续？`)) {
      hidden.value = previousValue;
      const previous = candidates.find(row => row.institution_id === previousValue);
      input.value = previous ? institutionPathLabel(previous) : '设为一级主机构';
      return;
    }
    await api(`/api/uic/institutions/${encodePath(item.institution_id)}/parent`, {method:'PATCH', body:{parent_institution_id:nextValue || null}});
    toast('机构层级已更新');
    await renderInstitutions();
  });
}

async function drawInstitutionDetail(institutionId,renderContext={}) {
  if(window.UICInstitutionOps?.canLeave&&!await window.UICInstitutionOps.canLeave())return;if(window.UICInstitutionReviewMaterials?.canLeave){if(!await window.UICInstitutionReviewMaterials.canLeave())return;window.UICInstitutionReviewMaterials.disposeActive();}
  if(!canLeaveBusinessArchive())return;
  window.UICInstitutionOps?.disposeActive?.();
  disposeBusinessArchive();
  const detail=document.querySelector('#orgDetail');if(!detail)return;
  const token=state.token;
  const renderGeneration=renderContext.renderGeneration??pageRenderGeneration,institutionGeneration=renderContext.institutionGeneration??institutionRenderGeneration,detailGeneration=renderContext.detailGeneration??++institutionDetailGeneration;
  const isCurrent=()=>renderGeneration===pageRenderGeneration&&institutionGeneration===institutionRenderGeneration&&state.page==='institutions'&&detailGeneration===institutionDetailGeneration&&token===state.token&&document.querySelector('#orgDetail')===detail;
  if(!isCurrent())return;
  const tabBody=document.querySelector('#orgTabBody');
  const tabOnly=Boolean(renderContext.tabOnly&&detail.dataset?.institutionId===String(institutionId)&&tabBody);
  if(tabOnly){
    // Keep the shell and its tab nodes mounted. Holding viewport space avoids
    // scroll clamping when a short loading state replaces the previous panel.
    tabBody.style.minHeight=Math.max(0,window.innerHeight-tabBody.getBoundingClientRect().top)+'px';
    tabBody.innerHTML='<div class="boot" role="status"><span class="spinner"></span><span>正在加载…</span></div>';
  }else detail.innerHTML = '<section class="panel"><div class="boot" style="min-height:320px"><span class="spinner"></span></div></section>';
  const reference=institutionId;
  const detailPath=`/api/uic/institutions/${encodePath(reference)}`;
  const sharedGeneration=window.UICSharedConfiguration.generation();
  const data = await cachedApi(`institution-detail:${reference}`,detailPath);if(!isCurrent())return;if(sharedGeneration!==window.UICSharedConfiguration.generation())return drawInstitutionDetail(institutionId); const item = data.institution; const orgName=item.org_name || item.name || ''; const profile = item.profile || {}; const editable = Boolean(state.user);
  const heading=document.querySelector('#content .page-title h1');if(heading)heading.textContent=orgName;
  const tabs = `<div class="tabs" role="tablist" aria-label="机构详情分类"><button class="tab ${state.orgTab==='basic'?'active':''}" data-org-tab="basic">基础档案</button><button class="tab ${state.orgTab==='hierarchy'?'active':''}" data-org-tab="hierarchy">上下级机构</button><button class="tab ${state.orgTab==='profile'?'active':''}" data-org-tab="profile">公共信息</button><button class="tab ${state.orgTab==='config'?'active':''}" data-org-tab="config">关键字与测绘语句</button><button class="tab ${state.orgTab==='service'?'active':''}" data-org-tab="service">客户自有资产</button><button class="tab ${state.orgTab==='skills'?'active':''}" data-org-tab="skills">审核材料</button><button class="tab ${state.orgTab==='schedule'?'active':''}" data-org-tab="schedule">搜索频率</button><button class="tab ${state.orgTab==='business'?'active':''}" data-org-tab="business">合同、项目与订单</button></div>`;
  const breadcrumb=(item.path || [{institution_id:item.institution_id,name:orgName}]).map((node,index,all)=>`<button type="button" data-hierarchy-org="${escapeHtml(node.institution_id)}">${escapeHtml(node.name)}</button>${index < all.length-1 ? '<span>›</span>' : ''}`).join('');
  const readModules=async()=> (await cachedApi('service-definitions','/api/uic/service-definitions',120000)).modules||[];
  const readCatalog=async()=> (await cachedApi('institutions','/api/uic/institutions?view=catalog')).institutions||[];
  if(['hierarchy','config','business'].includes(state.orgTab)){
    const [catalog,modules]=await Promise.all([state.orgTab==='config'?null:readCatalog(),readModules()]);
    if(!isCurrent())return;
    if(catalog)state.institutions=catalog;
    state.serviceModules=modules;
  }
  const children=state.institutions.filter(row=>row.parent_institution_id===item.institution_id);
  const childList=window.UICInstitutionServiceRecords.renderDirectChildList(children,escapeHtml);
  const parentCandidates=parentInstitutionCandidates(state.institutions,item);
  const parentPicker=renderParentInstitutionPicker({candidates:parentCandidates,currentParentId:item.parent_institution_id||'',disabled:!state.user?.is_superadmin,escapeHtml});
  const hierarchy=`<div class="institution-hierarchy"><div class="institution-hierarchy-toolbar"><div class="field"><label>上级机构</label>${parentPicker}</div><div class="hierarchy-summary"><strong>${item.direct_child_count || 0}</strong><span>直属子机构</span><strong>${item.descendant_count || 0}</strong><span>全部下级</span>${state.user?.is_superadmin?'<button type="button" class="button secondary small" data-create-child>新建子机构</button>':''}</div></div><section class="direct-child-section"><div class="direct-child-heading"><div><h3>下级机构</h3><p>选择一个直属子机构继续进入</p></div><span>${children.length} 个直属下级</span></div>${childList}</section></div>`;
  const disabled = item.enabled === false;
  if(!tabOnly || detail.dataset?.institutionDisabled !== String(disabled)){
    detail.innerHTML = `<section class="panel"><div class="panel-head${disabled?' institution-disabled-head':''}">
      <div><div class="institution-breadcrumb">${breadcrumb}</div><h2>${escapeHtml(item.org_name || orgName)}</h2></div>
      <div class="institution-disabled-notice" role="status"${disabled?'':' hidden'}><strong>当前机构已停用</strong><span>启用后可创建定时任务。</span></div>
      <div class="button-row">${editable?`<button class="button" type="button" data-create-institution-task${disabled?' hidden disabled':''}>＋ 创建任务</button>`:''}
      <div id="institutionTransferActions" class="button-row"><span class="tag blue">${editable?'公共信息可编辑':'只读'}</span></div></div>
      </div>${tabs}<div id="orgTabBody" class="panel-body"></div></section>`;
    if(detail.dataset){
      detail.dataset.institutionId=String(institutionId);
      detail.dataset.institutionDisabled=String(disabled);
    }
  }
  const createTask=detail.querySelector('[data-create-institution-task]');
  if(createTask){
    const scheduled=state.orgTab==='schedule';
    createTask.textContent=scheduled?'＋ 创建定时任务':'＋ 创建任务';
    createTask.onclick=event=>{
      if(createTask.disabled)return;
      return openTaskEditor(event.currentTarget,{institutionId:item.institution_id,
        onSaved:scheduled?()=>drawInstitutionDetail(institutionId,{tabOnly:true}):undefined});
    };
  }
  document.querySelectorAll('[data-org-tab]').forEach(button=>{button.classList.toggle('active',button.dataset.orgTab===state.orgTab);button.setAttribute('aria-selected',String(button.dataset.orgTab===state.orgTab));});
  const archiveOptions={api,escapeHtml,toast,institution:item,user:state.user,institutions:state.institutions,modules:state.serviceModules,hostIsCurrent:isCurrent,onInstitution:id=>{if(!canLeaveBusinessArchive())return;state.currentOrg=id;state.orgTab='basic';syncInstitutionLocation(id);void renderInstitutions();}};
  if(state.orgTab==='hierarchy'){
    document.querySelector('#orgTabBody').innerHTML=hierarchy;
  }else if(state.orgTab==='basic'){
    document.querySelector('#orgTabBody').innerHTML='<div id="institutionOps"></div><div data-business-archive-host></div>';
    if(!window.UICInstitutionOps)throw new Error('OPS 基础信息组件未加载');
    if(!window.UICBusinessArchives)throw new Error('业务档案组件未加载');
    await Promise.all([
      window.UICInstitutionOps.initialize({host:document.querySelector('#institutionOps'),api,escapeHtml,toast,institution:item,user:state.user,refresh:async()=>{state.currentOrg=item.institution_id;await renderInstitutions();}}),
      window.UICBusinessArchives.renderBasic({...archiveOptions,host:document.querySelector('[data-business-archive-host]')}),
    ]);
    if(!isCurrent())return;
  }else if(state.orgTab==='business'){
    document.querySelector('#orgTabBody').innerHTML='<div data-business-archive-host></div>';
    if(!window.UICBusinessArchives)throw new Error('业务档案组件未加载');
    await window.UICBusinessArchives.renderInstitution({...archiveOptions,host:document.querySelector('[data-business-archive-host]')});if(!isCurrent())return;
  }
  const childSearchInput=document.querySelector('[data-child-search]');
  if(childSearchInput)childSearchInput.oninput=event=>{const matches=new Set(window.UICInstitutionServiceRecords.filterDirectChildren(children,event.currentTarget.value).map(child=>child.institution_id));const list=document.querySelector('.direct-child-list');document.querySelectorAll('.direct-child-row').forEach(button=>button.hidden=!matches.has(button.dataset.hierarchyOrg));if(list)list.scrollTop=0;const empty=document.querySelector('[data-child-no-results]');if(empty)empty.hidden=matches.size>0;};
  bindParentInstitutionPicker({root:document.querySelector('[data-parent-picker]'),candidates:parentCandidates,item,canEdit:Boolean(state.user?.is_superadmin),api,toast,renderInstitutions,encodePath,escapeHtml});
  if(state.user?.is_superadmin&&state.orgTab==='hierarchy'){document.querySelector('[data-create-child]').onclick=()=>{if(!canLeaveBusinessArchive())return;return window.UICInstitutionCreationWizard.open({api,toast,escapeHtml,user:state.user,parentInstitutionId:item.institution_id,institutions:state.institutions,modules:state.serviceModules,onCreated:async result=>{state.currentOrg=result.institution.institution_id;state.institutionView='detail';state.orgTab='basic';syncInstitutionLocation(state.currentOrg,state.orgTab);await renderInstitutions();}}).catch(error=>toast(error.message,true));};}
  document.querySelectorAll('[data-hierarchy-org]').forEach(button=>button.onclick=async()=>{if(window.UICInstitutionOps?.canLeave&&!await window.UICInstitutionOps.canLeave())return;if(window.UICInstitutionReviewMaterials?.canLeave){if(!await window.UICInstitutionReviewMaterials.canLeave())return;window.UICInstitutionReviewMaterials.disposeActive();}if(!canLeaveBusinessArchive())return;disposeBusinessArchive();state.currentOrg=button.dataset.hierarchyOrg;state.institutionView='detail';state.orgTab='basic';syncInstitutionLocation(state.currentOrg,state.orgTab);void loadCurrentInstitutionDetail(state.currentOrg,pageRenderGeneration,institutionRenderGeneration,++institutionDetailGeneration);});
  document.querySelectorAll('[data-org-tab]').forEach(button => button.onclick = async() => { if(window.UICInstitutionOps?.canLeave&&!await window.UICInstitutionOps.canLeave())return;if(window.UICInstitutionReviewMaterials?.canLeave){if(!await window.UICInstitutionReviewMaterials.canLeave())return;window.UICInstitutionReviewMaterials.disposeActive();}if(!canLeaveBusinessArchive())return;disposeBusinessArchive();state.orgTab=button.dataset.orgTab;syncInstitutionLocation(item.institution_id,state.orgTab);void loadCurrentInstitutionDetail(item.institution_id,pageRenderGeneration,institutionRenderGeneration,++institutionDetailGeneration,{tabOnly:true}); });
  if (['basic','business','hierarchy'].includes(state.orgTab)) {}
  else if (state.orgTab === 'profile') drawProfileForm(item.institution_id, item, editable);
  else if(state.orgTab === 'config') {if(!window.initializeInstitutionConfig||!window.UICModuleKeywords)throw new Error('机构配置组件未加载，请刷新页面');await window.initializeInstitutionConfig({api,escapeHtml,toast,institution:item,modules:state.serviceModules,moduleKeywords:window.UICModuleKeywords,user:state.user,refreshInstitution:()=>drawInstitutionDetail(institutionId)});if(!isCurrent())return;}
  else if(state.orgTab === 'schedule') {if(!window.initializeInstitutionSchedules)throw new Error('搜索频率组件未加载');await window.initializeInstitutionSchedules({api,escapeHtml,toast,institution:item,renderRealtimeDetail:renderTaskBasicInfo,refreshInstitution:()=>drawInstitutionDetail(institutionId),renderShell,user:state.user,isCurrent});if(!isCurrent())return;}
  else if(state.orgTab === 'skills') {if(!window.UICInstitutionReviewMaterials)throw new Error('审核材料组件未加载');await window.UICInstitutionReviewMaterials.initialize({host:document.querySelector('#orgTabBody'),api,escapeHtml,toast,institution:item,user:state.user,isCurrent});if(!isCurrent())return;}
  else {document.querySelector('#orgTabBody').innerHTML='<div id="institutionServiceRecords"><div class="boot"><span class="spinner"></span><span>正在加载客户自有资产…</span></div></div>';if(!window.initializeInstitutionServiceRecords)throw new Error('机构自有资产组件未加载');await window.initializeInstitutionServiceRecords({api,escapeHtml,toast,institution:item,user:state.user,token:state.token,refreshInstitution:()=>drawInstitutionDetail(institutionId)});if(!isCurrent())return;}
  if(window.initializeInstitutionTransfer){
    const session=sessionIdentity.capture();
    const institutionReferences=new Set([institutionId,item.institution_id,state.currentOrg].filter(Boolean).map(String));
    const sameInstitutionView=()=>sessionIdentity.matches(session,state.token)&&state.page==='institutions'
      &&institutionReferences.has(String(state.currentOrg));
    const activeDetail=()=>{
      const host=sameInstitutionView()?document.querySelector('#orgDetail'):null;
      return institutionReferences.has(host?.dataset.institutionId)?host:null;
    };
    const refreshTransfer = ({statusChanged=false, enabled}={}) => {
      if(statusChanged){
        if(!sameInstitutionView())return;
        const host=activeDetail();
        if(host){
          const disabledNow=enabled===false;
          host.dataset.institutionDisabled=String(disabledNow);
          host.querySelector('.panel-head').classList.toggle('institution-disabled-head',disabledNow);
          host.querySelector('.institution-disabled-notice').hidden=!disabledNow;
          const taskButton=host.querySelector('[data-create-institution-task]');
          if(taskButton){
            taskButton.hidden=disabledNow;
            taskButton.disabled=disabledNow;
          }
          if(state.orgTab==='config'&&host.querySelector('[data-survey-library-add]')){
            // Keep the configuration panel and its open authoring dialogs mounted.
            return window.UICSharedConfiguration.publish({institutionStatus:{institutionId:String(item.institution_id),enabled}});
          }
        }
      }
      return renderInstitutions();
    };
    await window.initializeInstitutionTransfer({api,escapeHtml,toast,institution:item,institutions:state.institutions,
      modules:state.serviceModules,loadModules:readModules,loadInstitutions:readCatalog,token:state.token,
      refreshInstitution:refreshTransfer,onDeletionRequested:submitInstitutionDeletion,user:state.user,
      resolveStatusHost:()=>activeDetail()?.querySelector('#institutionTransferActions'),
      isCurrent:()=>isCurrent()&&sessionIdentity.matches(session,state.token)});
  }
}

function drawProfileForm(institutionId, institution, editable) {
  const p=institution.profile||{}, disabled=editable?'':'disabled';
  const badge=code=>window.UICSharedConfiguration.sourceBadge(code);
  const lines=key=>escapeHtml(Array.isArray(p[key])?p[key].join('\n'):(p[key]||''));
  const summary=institution.monitoring_summary||{},enabledModules=summary.service_modules||[];
  const media=institution.media||{logo:[],icon:[]};
  if(!window.UICInstitutionMedia)throw new Error('机构图片组件未加载');
  const logoSection=window.UICInstitutionMedia.renderSection({kind:'logo',items:media.logo||[],editable,escapeHtml});
  const iconSection=window.UICInstitutionMedia.renderSection({kind:'icon',items:media.icon||[],editable,escapeHtml});
  document.querySelector('#orgTabBody').innerHTML=`<form id="profileForm" class="public-profile-form">${window.UICSharedConfiguration.sourceLegend()}
    <div class="config-section"><div class="config-title"><div><h3>公共联系与品牌信息</h3><div class="hint">多值字段每行填写一个。</div></div><div class="button-row"><button class="button secondary" type="button" data-export-public-profile>导出公共信息</button>${editable?'<button class="button secondary" type="button" data-open-profile-import>导入公共信息</button>':''}</div></div>${editable?'<p class="hint">支持机构导出 ZIP，或同时上传采集信息.json、Logo 和 Icon。</p>':''}<div class="grid-2">
      <div class="field"><label>机构中文全称 ${badge('T')}</label><textarea class="textarea compact-textarea" name="chinese_full_name" ${disabled}>${lines('chinese_full_name')}</textarea></div><div class="field"><label>机构中文简称 ${badge('T')}</label><textarea class="textarea compact-textarea" name="chinese_short_name" ${disabled}>${lines('chinese_short_name')}</textarea></div>
      <div class="field"><label>机构繁体全称 ${badge('T')}</label><textarea class="textarea compact-textarea" name="traditional_full_name" ${disabled}>${lines('traditional_full_name')}</textarea></div><div class="field"><label>机构繁体简称 ${badge('T')}</label><textarea class="textarea compact-textarea" name="traditional_short_name" ${disabled}>${lines('traditional_short_name')}</textarea></div>
      <div class="field"><label>英文全称 ${badge('T')}</label><textarea class="textarea compact-textarea" name="english_full_name" ${disabled}>${lines('english_full_name')}</textarea></div><div class="field"><label>英文简称 ${badge('T')}</label><textarea class="textarea compact-textarea" name="english_short_name" ${disabled}>${lines('english_short_name')}</textarea></div>
      <div class="field"><label>统一社会信用代码</label><textarea class="textarea compact-textarea" name="unified_social_credit_code" ${disabled}>${lines('unified_social_credit_code')}</textarea></div><div class="field"><label>地址</label><textarea class="textarea compact-textarea" name="address" ${disabled}>${lines('address')}</textarea></div>
      <div class="field"><label>机构电话（每行一个） ${badge('B')}</label><textarea class="textarea compact-textarea" name="phones" ${disabled}>${lines('phones')}</textarea></div><div class="field"><label>官方域名（每行一个） ${badge('D')}</label><textarea class="textarea compact-textarea" name="official_domains" ${disabled}>${lines('official_domains')}</textarea></div>
      <div class="field"><label>官方邮箱（每行一个） ${badge('B')}</label><textarea class="textarea compact-textarea" name="official_emails" ${disabled}>${lines('official_emails')}</textarea></div><div class="field"><label>别名 / 俗名（每行一个） ${badge('T')}</label><textarea class="textarea compact-textarea" name="aliases" ${disabled}>${lines('aliases')}</textarea></div>
      <div class="field"><label>机构简介</label><textarea class="textarea compact-textarea" name="summary" ${disabled}>${lines('summary')}</textarea></div>
    </div></div>
    <div class="config-section institution-media-wrapper">${logoSection}</div>
    <div class="config-section institution-media-wrapper">${iconSection}</div>
    <div class="config-section"><div class="config-title"><div><h3>监控信息</h3><div class="hint">监控对象对应已开启的服务模块；监控关键词和排除词由“关键字与测绘语句”统一维护。</div></div></div><div class="profile-summary-grid"><div><span>监控对象</span><strong>${enabledModules.length?enabledModules.map(item=>escapeHtml(item.display_name)).join('、'):'暂无'}</strong></div><div><span>监控关键词</span><strong>${summary.monitor_keyword_count||0} 条</strong></div><div><span>排除词</span><strong>${summary.exclusion_keyword_count||0} 条</strong></div></div></div>
    ${editable?'<div class="button-row profile-save-row"><button class="button" type="submit">保存公共信息</button></div>':''}</form>`;
  const form=document.querySelector('#profileForm');
  const exportButton=form.querySelector('[data-export-public-profile]');
  exportButton.onclick=async()=>{
    exportButton.disabled=true;
    try{
      await window.UICDataPackages.downloadFile(api,`/api/uic/institutions/${encodePath(institutionId)}/public-profile/export`,`${institution.org_name||'机构'}-公共信息.zip`);
    }catch(error){toast(error.message,true);}
    finally{exportButton.disabled=false;}
  };
  if(!editable)return;
  const profileSnapshot=()=>JSON.stringify([...new FormData(form)]);
  const originalProfile=profileSnapshot();
  const importButton=form.querySelector('[data-open-profile-import]');
  importButton.onclick=()=>{
    if(profileSnapshot()!==originalProfile)return toast('请先保存当前公共信息，再导入文件',true);
    openPublicProfileImport(institution, async result=>{
      if(!form.isConnected)return;
      const configuration=result.configuration;
      if(configuration?.created_keywords || configuration?.created_statements){
        const after={institution_id:institution.institution_id};
        void window.UICSharedConfiguration.publish({changes:[
          ...(configuration.created_keywords?[{kind:'keyword',after}]:[]),
          ...(configuration.created_statements?[{kind:'survey_query',after}]:[]),
        ]});
      }
      const synchronized=configuration?`。新增关键词 ${configuration.created_keywords} 条、测绘语句 ${configuration.created_statements} 条，跳过重复 ${configuration.duplicate_keywords+configuration.duplicate_statements} 条${configuration.invalid_statements?`，跳过违规语句 ${configuration.invalid_statements} 条`:''}`:'';
      toast(`导入完成，更新 ${result.profile_fields_updated} 个字段，追加 ${result.images_added} 张图片，跳过 ${result.images_skipped} 张重复图片${synchronized}`);
      try{await renderInstitutions();}
      catch(error){if(form.isConnected)toast('已导入，刷新页面后可查看最新结果。',true);}
    });
  };
  form.onsubmit=async event=>{event.preventDefault();const body=Object.fromEntries(new FormData(form));['aliases','official_domains','official_emails','phones'].forEach(key=>body[key]=splitKeywordLinesForProfile(body[key]));body.expected_version=institution.profile_version||1;await api(`/api/uic/institutions/${encodePath(institution.institution_id)}/profile`,{method:'PUT',body});toast('公共信息已保存');state.currentOrg=institution.institution_id;await renderInstitutions();};
  const mediaRefreshSequence={logo:0,icon:0};
  const bindProfileMedia=kind=>{
    const section=form.querySelector(`[data-institution-media-kind="${kind}"]`);
    const wrapper=section.parentElement;
    window.UICInstitutionMedia.bindSection({
      section,
      institutionId:institution.institution_id,
      kind,
      currentCount:(media[kind]||[]).length,
      api,
      toast,
      onChanged:async()=>{
        const sequence=++mediaRefreshSequence[kind];
        try {
          const result=await api(`/api/uic/institutions/${encodePath(institution.institution_id)}/media/${kind}`);
          if(!form.isConnected||!wrapper.isConnected||sequence!==mediaRefreshSequence[kind])return;
          if(!Array.isArray(result.media))throw new Error('图片列表响应无效');
          media[kind]=result.media;
          // Refresh only this media section; keep unsaved profile fields and their version guard.
          wrapper.innerHTML=window.UICInstitutionMedia.renderSection({kind,items:media[kind],editable,escapeHtml});
          bindProfileMedia(kind);
        } catch(error) {
          if(form.isConnected&&wrapper.isConnected&&sequence===mediaRefreshSequence[kind])toast(`图片已更新，但列表刷新失败：${error.message||'请稍后重试'}`,true);
        }
      },
    });
  };
  ['logo','icon'].forEach(bindProfileMedia);
}

function openPublicProfileImport(institution, onImported) {
  const dialog=document.createElement('dialog');
  dialog.className='uic-dialog';
  dialog.setAttribute('aria-label','导入公共信息');
  dialog.innerHTML=`<form class="dialog-card">
    <h3>导入公共信息</h3>
    <p class="hint">导入到 ${escapeHtml(institution.org_name || institution.name || institution.institution_id)}。已有内容保留，新内容去重追加。</p>
    <label class="field">选择文件<input class="input" type="file" multiple required accept=".json,.zip,.png,.jpg,.jpeg,.webp,.ico,.svg" data-profile-import-files></label>
    <p class="hint">选择一份采集信息.json 和多张图片，逐张指定 Logo 或 Icon。每类最多 20 张，单张最多 5 MiB，合计最多 12 MiB。</p>
    <p class="hint">也可以选择一个 ZIP。图片与采集信息.json 放在同一目录，例如 logo_官网.png、logo_官网_2.png、icon_官网_1.ico。</p>
    <div data-profile-import-images></div>
    <label><input type="checkbox" name="sync_configuration" checked> 同时同步关键词和测绘语句</label>
    <section data-profile-import-preview aria-live="polite"></section>
    <p class="task-row-error" role="alert" data-profile-import-error></p>
    <div class="button-row"><button class="button secondary" type="button" data-profile-import-cancel>取消</button><button class="button" type="submit">预览导入</button></div>
  </form>`;
  const form=dialog.querySelector('form'), input=form.querySelector('[data-profile-import-files]');
  const imageRoles=form.querySelector('[data-profile-import-images]');
  const error=form.querySelector('[data-profile-import-error]');
  const previewBox=form.querySelector('[data-profile-import-preview]');
  const sync=form.elements.namedItem('sync_configuration');
  const cancel=form.querySelector('[data-profile-import-cancel]'), submit=form.querySelector('[type="submit"]');
  let uploading=false, selectedDocument=null, images=[], configurationPreview=null;
  const path=`/api/uic/institutions/${encodePath(institution.institution_id)}/profile/import`;
  const clearPreview=()=>{
    configurationPreview=null;
    previewBox.replaceChildren();
    submit.textContent=sync.checked?'预览导入':'导入';
  };
  sync.onchange=()=>{clearPreview();error.textContent='';};
  const preferredKind=file=>/icon|图标|\.ico$/i.test(file.name)?'icon':/logo|标志|\.svg$/i.test(file.name)?'logo':'';
  const perKindLimit=window.UICInstitutionMedia.MAX_ACTIVE_MEDIA_PER_KIND;
  input.onchange=()=>{
    clearPreview();
    const files=[...input.files];
    const documents=files.filter(file=>/\.(json|zip)$/i.test(file.name));
    images=files.filter(file=>!documents.includes(file));
    selectedDocument=documents.length===1?documents[0]:null;
    const valid=selectedDocument && images.every(file=>/\.(png|jpe?g|webp|ico|svg)$/i.test(file.name))
      && (!/\.zip$/i.test(selectedDocument.name)||!images.length);
    let message='';
    if(files.length&&!valid)message='请选择一份 ZIP，或一份 JSON 和支持格式的图片。';
    else if(images.length>2*perKindLimit)message='Logo 和 Icon 每类最多导入 20 张。';
    else if(files.reduce((bytes,file)=>bytes+file.size,0)>12*1024*1024)message='导入文件总计不能超过 12 MiB。';
    error.textContent=message;
    submit.disabled=!valid||Boolean(message);
    imageRoles.innerHTML=valid?images.map(file=>{
      const kind=preferredKind(file);
      return `<label class="field">${escapeHtml(file.name)}<select class="select" required data-profile-image-role>
        <option value="">请选择图片用途</option>
        <option value="logo" ${kind==='logo'?'selected':''}>Logo</option>
        <option value="icon" ${kind==='icon'?'selected':''}>Icon</option>
      </select></label>`;
    }).join(''):'';
  };
  cancel.onclick=()=>dialog.close();
  dialog.addEventListener('cancel',event=>{if(uploading)event.preventDefault();});
  dialog.addEventListener('close',()=>dialog.remove(),{once:true});
  form.onsubmit=async event=>{
    event.preventDefault();
    if(uploading||!selectedDocument||submit.disabled)return;
    const roles=[...imageRoles.querySelectorAll('select')].map(select=>select.value);
    for(const kind of ['logo','icon']){
      const group=images.filter((_,index)=>roles[index]===kind);
      const {rejected}=window.UICInstitutionMedia.validateFiles(group,0,kind);
      if(rejected.length){
        error.textContent=rejected[0].file.name+'：'+rejected[0].message;
        return;
      }
    }
    const body=new FormData();
    body.append('file',selectedDocument);
    body.append('sync_configuration',String(sync.checked));
    uploading=true;
    const controls=[...form.querySelectorAll('input,select,button')];
    controls.forEach(control=>control.disabled=true);
    error.textContent='';
    try{
      if(sync.checked&&!configurationPreview){
        const {configuration}=await api(path+'/preview',{method:'POST',body});
        if(!dialog.open)return;
        if(configuration?.institution_id!==institution.institution_id||!configuration.fingerprint){
          throw Error('导入预览归属无效，请重新预览');
        }
        previewBox.innerHTML=window.UICInstitutionConfig.collectionImportPreviewMarkup(configuration,escapeHtml);
        configurationPreview=configuration;
        submit.textContent='确认导入';
        return;
      }
      for(const [index,file] of images.entries()){
        const kind=roles[index];
        body.append(kind,await window.UICInstitutionMedia.prepareUploadFile(file,kind));
      }
      const headers=configurationPreview?{'X-UIC-Import-Preview':configurationPreview.fingerprint}:{};
      const result=await api(path,{method:'POST',body,headers});
      dialog.close();
      await onImported(result);
    }catch(reason){
      if(dialog.open){
        if(reason.code==='COLLECTION_PREVIEW_CHANGED')clearPreview();
        error.textContent=reason.message||'导入失败';
      }
    }finally{
      uploading=false;
      controls.forEach(control=>control.disabled=false);
    }
  };
  document.body.appendChild(dialog);
  dialog.showModal();
}

function splitKeywordLinesForProfile(value){return String(value||'').split(/\r?\n/).map(item=>item.trim()).filter((item,index,all)=>item&&all.indexOf(item)===index);}

const surveyBuilderRules = {
  fofa:{style:'equals',operators:['=','==','!=','*='],fields:{body:'body',title:'title',domain:'domain',icon:'favicon',fofa_icon:'icon_hash'}},
  hunter:{style:'equals',operators:['=','==','!=','!=='],fields:{body:'web.body',title:'web.title',domain:'domain',icon:'web.icon',fofa_icon:'web.icon'}},
  quake:{style:'colon',operators:[':','NOT'],fields:{body:'body',title:'title',domain:'domain',icon:'favicon',fofa_icon:'favicon'}},
  urlscan:{style:'colon',operators:[':','NOT'],fields:{body:'response.body',title:'page.title',domain:'page.domain',icon:'hash',fofa_icon:'hash'}},
  community_search:{style:'equals',operators:['=','==','!='],fields:{body:'body',title:'title',domain:'domain',icon:'icon_hash',fofa_icon:'icon_hash'}},
  es:{style:'raw',operators:['原样'],fields:{raw:''}}
};
const surveyFieldTypes=[['body','Body'],['title','Title'],['domain','域名'],['icon','通用 Icon'],['fofa_icon','FOFA 独立 Icon']];
const surveyConnectors=['OR','||','AND','&&','结束'];
const surveyRule=platform=>surveyBuilderRules[platform]||surveyBuilderRules.fofa;
const quoteSurveyValue=value=>`"${String(value||'').replace(/\\/g,'\\\\').replace(/"/g,'\\"')}"`;

function composeSurveyConditionPreview(platform, rows) {
  if(platform==='es')return splitValues(rows[0]?.value||'')[0]||'';
  const rule=surveyRule(platform);
  return rows.map((row,index)=>{
    const values=splitValues(row.value),field=row.field||rule.fields[row.field_type],operator=row.operator||rule.operators[0];
    const terms=values.map(value=>rule.style==='colon'?`${operator==='NOT'?'NOT ':''}${field}:${quoteSurveyValue(value)}`:`${field}${operator}${quoteSurveyValue(value)}`);
    const term=terms.length>1?`(${terms.join(rule.style==='equals'?' || ':' OR ')})`:(terms[0]||'');
    const connector=index<rows.length-1?(row.connector||''):'';
    return `${row.prefix||''}${term}${row.suffix||''}${connector?` ${connector}`:''}`;
  }).join(' ');
}

const configurationListState = new Map();

function drawConfigPanel(institutionId, item) {
  const keywords=item.keywords||[],survey=item.survey_config||{keyword_rows:[],queries:[]};
  const listState=configurationListState.get(institutionId)||{keywords:{page:1,query:''},queries:{page:1,query:''}};
  configurationListState.set(institutionId,listState);
  const keywordPage=window.UICConfigPagination.paginateRows(keywords,{page:listState.keywords.page,size:5,query:listState.keywords.query,fields:['keyword_type','keyword']});
  const surveyQueryPage=window.UICConfigPagination.paginateRows(survey.queries||[],{page:listState.queries.page,size:5,query:listState.queries.query,fields:['platform','query']});
  listState.keywords.page=keywordPage.page;listState.queries.page=surveyQueryPage.page;
  const keywordTypes=(state.serviceModules || []).filter(module=>module.enabled).map(module=>[module.module_code,module.display_name]);
  const platforms=['fofa','hunter','quake','urlscan','community_search','es'];
  const hasAnyModulePermission=()=>keywordTypes.some(([type])=>can(`service.${type}.write`));
  const businessEditable=()=>false;
  const canAnyKeyword=false;
  const surveyEditable=false;
  const actionButtons=(kind,id,enabled,editable)=>editable?`<div class="button-row"><button class="button secondary small" data-edit-${kind}="${id}">编辑</button><button class="button secondary small" data-toggle-${kind}="${id}" data-enabled="${enabled}">${enabled?'停用':'启用'}</button><button class="button danger small" data-delete-${kind}="${id}">删除</button></div>`:'<span class="muted">只读</span>';
  const moduleName=code=>state.serviceModules.find(module=>module.module_code===code)?.display_name||code;
  const businessRows=keywords.map(row=>`<tr data-config-keyword-row="${row.keyword_id}"><td>${escapeHtml(row.keyword)}</td><td><span class="tag">${escapeHtml(row.classification_status==='pending' ? `${row.legacy_type || row.keyword_type}（待分类）` : moduleName(row.module_code || row.keyword_type))}</span></td><td><span class="status ${row.enabled?'enabled':''}">${row.enabled?'启用':'停用'}</span></td><td>${row.classification_status==='pending'&&businessEditable(row)?`<button class="button secondary small" data-edit-keyword="${row.keyword_id}">选择服务模块</button>`:actionButtons('keyword',row.keyword_id,row.enabled,businessEditable(row))}</td></tr>`).join('')+'<tr data-config-keyword-empty hidden><td class="empty" colspan="4">暂无匹配的业务关键字</td></tr>';
  const queryRows=(survey.queries||[]).map(row=>`<tr data-config-query-row="${row.survey_query_id}"><td><span class="tag">${escapeHtml(globalThis.UICSurveyPlatforms.label(row.platform))}</span></td><td class="query-cell"><code>${escapeHtml(row.query)}</code></td><td>${escapeHtml(row.source_type||'原文')}</td><td><span class="status ${row.enabled?'enabled':''}">${row.enabled?'启用':'停用'}</span></td><td>${actionButtons('survey-query',row.survey_query_id,row.enabled,surveyEditable)}</td></tr>`).join('')+'<tr data-config-query-empty hidden><td class="empty" colspan="5">暂无匹配的完整测绘语句</td></tr>';
  document.querySelector('#orgTabBody').innerHTML=`<div class="config-section"><div class="config-title"><div><h3>机构关键字</h3><div class="hint">关键字类型直接使用已启用的服务模块；历史类型保留为“待分类”，编辑时选择目标模块。</div></div></div>${canAnyKeyword?`<form id="keywordForm" class="row-editor"><input type="hidden" name="keyword_id"><div class="row-editor-head"><span>具体关键字</span><span>服务模块</span><span>操作</span></div><div class="row-editor-line"><input class="input" name="keyword" placeholder="多个值请分别添加" required><select class="select" name="keyword_type">${keywordTypes.filter(([type])=>can(`service.${type}.write`)).map(([type,label])=>`<option value="${type}">${label}</option>`).join('')}</select><div class="button-row"><button id="keywordSubmit" class="button" type="submit">添加</button><button id="keywordCancel" class="button secondary" type="button" hidden>取消</button></div></div></form>`:'<div class="readonly-note">当前角色只能查看机构关键字。</div>'}<div class="table-wrap"><table class="table"><thead><tr><th>字段关键字</th><th>服务模块</th><th>状态</th><th>操作</th></tr></thead><tbody>${businessRows}</tbody></table></div></div>
  <div class="config-section"><div class="config-title"><div><h3>测绘语句</h3><div class="hint">批量添加时一行一条完整语句；也可切换到条件生成模式。</div></div><span class="tag ${surveyEditable?'blue':''}">${surveyEditable?'可编辑':'只读'}</span></div>${surveyEditable?`<div class="config-mode-tabs"><button id="surveyBatchTab" class="button small" type="button">批量添加</button><button id="surveyBuilderTab" class="button secondary small" type="button">条件生成</button></div><form id="surveyBatchForm" class="survey-builder"><div class="field survey-platform-single"><label>测绘平台（单选）</label><select class="select" name="survey_batch_platform">${platforms.map(value=>`<option value="${value}">${globalThis.UICSurveyPlatforms.label(value)}</option>`).join('')}</select></div><div class="field"><label>完整测绘语句（一行一条）</label><textarea class="textarea" name="survey_batch_queries" rows="8" maxlength="2000500" placeholder="title=&quot;1&quot;&#10;title=&quot;3&quot;&#10;title=&quot;2&quot;" required></textarea><small class="hint">最多500条，空行忽略；同一机构和平台下的重复语句会自动跳过。</small></div><div class="button-row builder-submit"><button id="surveyBatchSubmit" class="button" type="submit">批量添加</button><button id="surveyBatchCancel" class="button secondary" type="button" hidden>取消编辑</button></div></form><form id="surveyConditionForm" class="survey-builder" hidden><div class="field survey-platform-single"><label>测绘平台（单选）</label><select class="select" name="survey_builder_platform">${platforms.map(value=>`<option value="${value}">${globalThis.UICSurveyPlatforms.label(value)}</option>`).join('')}</select></div><div class="table-wrap"><table class="table editor-table"><thead><tr><th>字段类型</th><th>运算符</th><th>具体值（逗号分隔）</th><th>连接符</th><th>操作</th></tr></thead><tbody id="surveyConditionRows"></tbody></table></div><div class="builder-actions"><button id="addSurveyCondition" class="button secondary small" type="button">+ 增加条件</button></div><div class="field"><label>完整语句预览</label><textarea id="surveyQueryPreview" class="textarea compact-textarea" readonly placeholder="填写条件后自动预览"></textarea><textarea id="surveyRawQueryEdit" class="textarea compact-textarea" hidden placeholder="无法解析的原始完整语句可在此直接编辑"></textarea></div><div class="button-row builder-submit"><button id="surveyConditionSubmit" class="button" type="submit">生成并添加</button><button id="surveyConditionCancel" class="button secondary" type="button" hidden>取消编辑</button></div></form>`:'<div class="readonly-note">当前角色只能查看测绘配置。</div>'}</div>
  <div class="config-section"><div class="config-title"><div><h3>完整测绘语句</h3><div class="hint">生成的新语句会立即显示在此处；Kafka 输入内容原样保存。</div></div></div><div class="table-wrap"><table class="table"><thead><tr><th>平台</th><th>完整语句</th><th>来源</th><th>状态</th><th>操作</th></tr></thead><tbody>${queryRows}</tbody></table></div></div>`;
  const sections=document.querySelectorAll('#orgTabBody > .config-section'),keywordSection=sections[0],querySection=sections[2];
  const pager=(kind,page)=>`<div class="config-list-pager"><span>共 ${page.total} 条，第 ${page.page} / ${page.pages} 页</span><div class="button-row"><button class="button secondary small" type="button" data-config-page="${kind}" data-page="${page.page-1}" ${page.page<=1?'disabled':''}>上一页</button><button class="button secondary small" type="button" data-config-page="${kind}" data-page="${page.page+1}" ${page.page>=page.pages?'disabled':''}>下一页</button>${window.UICConfigPagination.renderJump({...page,label:kind==='keywords'?'机构关键字':'完整测绘语句'})}</div></div>`;
  keywordSection.querySelector('.table-wrap').insertAdjacentHTML('beforebegin',`<div class="config-list-filter"><input id="engineKeywordFilter" class="input" value="${escapeHtml(listState.keywords.query)}" placeholder="按关键字类型或内容筛选"></div>`);
  keywordSection.querySelector('.table-wrap').insertAdjacentHTML('afterend',pager('keywords',keywordPage));
  querySection.querySelector('.table-wrap').insertAdjacentHTML('beforebegin',`<div class="config-list-filter"><input id="completeSurveyQueryFilter" class="input" value="${escapeHtml(listState.queries.query)}" placeholder="按平台或完整语句筛选"></div>`);
  querySection.querySelector('.table-wrap').insertAdjacentHTML('afterend',pager('queries',surveyQueryPage));
  const updateConfigList=(section,kind,page,rowSelector,itemIdKey,datasetKey,emptySelector,render)=>{
    const visibleIds=new Set(page.items.map(row=>String(row[itemIdKey])));
    section.querySelectorAll(rowSelector).forEach(row=>{row.hidden=!visibleIds.has(row.dataset[datasetKey]);});
    section.querySelector(emptySelector).hidden=page.total>0;
    section.querySelector('.config-list-pager').outerHTML=pager(kind,page);
    window.UICConfigPagination.bindJump(section,{onJump:number=>{listState[kind].page=number;render();}});
    section.querySelectorAll(`[data-config-page="${kind}"]`).forEach(button=>button.onclick=()=>{if(button.disabled)return;listState[kind].page=Number(button.dataset.page);render();});
  };
  const renderKeywordConfigList=()=>{
    const page=window.UICConfigPagination.paginateRows(keywords,{page:listState.keywords.page,size:5,query:listState.keywords.query,fields:['keyword_type','keyword']});
    listState.keywords.page=page.page;
    updateConfigList(keywordSection,'keywords',page,'[data-config-keyword-row]','keyword_id','configKeywordRow','[data-config-keyword-empty]',renderKeywordConfigList);
  };
  const renderSurveyQueryConfigList=()=>{
    const page=window.UICConfigPagination.paginateRows(survey.queries||[],{page:listState.queries.page,size:5,query:listState.queries.query,fields:['platform','query']});
    listState.queries.page=page.page;
    updateConfigList(querySection,'queries',page,'[data-config-query-row]','survey_query_id','configQueryRow','[data-config-query-empty]',renderSurveyQueryConfigList);
  };
  const engineKeywordFilter=document.querySelector('#engineKeywordFilter');
  const completeSurveyQueryFilter=document.querySelector('#completeSurveyQueryFilter');
  engineKeywordFilter.oninput=()=>{listState.keywords.query=engineKeywordFilter.value;listState.keywords.page=1;renderKeywordConfigList();};
  completeSurveyQueryFilter.oninput=()=>{listState.queries.query=completeSurveyQueryFilter.value;listState.queries.page=1;renderSurveyQueryConfigList();};
  renderKeywordConfigList();
  renderSurveyQueryConfigList();
  const refresh=async()=>drawInstitutionDetail(institutionId);
  if(canAnyKeyword){const form=document.querySelector('#keywordForm'),cancel=document.querySelector('#keywordCancel');const reset=()=>{form.reset();form.keyword_id.value='';document.querySelector('#keywordSubmit').textContent='添加';cancel.hidden=true;};form.onsubmit=async event=>{event.preventDefault();const body=Object.fromEntries(new FormData(form)),id=body.keyword_id;delete body.keyword_id;await api(id?`/api/uic/keywords/${id}`:`/api/uic/institutions/${encodePath(institutionId)}/keywords`,{method:id?'PATCH':'POST',body});toast(id?'业务关键字已更新':'业务关键字已添加');await refresh();};cancel.onclick=reset;document.querySelectorAll('[data-edit-keyword]').forEach(button=>button.onclick=()=>{const row=keywords.find(item=>item.keyword_id===Number(button.dataset.editKeyword));form.keyword_id.value=row.keyword_id;form.keyword.value=row.keyword;form.keyword_type.value=row.keyword_type;document.querySelector('#keywordSubmit').textContent='保存';cancel.hidden=false;form.scrollIntoView({behavior:'smooth',block:'center'});});}
  document.querySelectorAll('[data-toggle-keyword]').forEach(button=>button.onclick=async()=>{await api(`/api/uic/keywords/${button.dataset.toggleKeyword}`,{method:'PATCH',body:{enabled:button.dataset.enabled!=='true'}});await refresh();});
  document.querySelectorAll('[data-delete-keyword]').forEach(button=>button.onclick=async()=>{if(!window.confirm('确定永久删除这条业务关键字吗？此操作不可恢复。'))return;await api(`/api/uic/keywords/${button.dataset.deleteKeyword}`,{method:'DELETE'});await refresh();});
  const surveyQueries=survey.queries||[];
  if(surveyEditable){
    const batchForm=document.querySelector('#surveyBatchForm'),batchTab=document.querySelector('#surveyBatchTab'),builderTab=document.querySelector('#surveyBuilderTab'),batchSubmit=document.querySelector('#surveyBatchSubmit'),batchCancel=document.querySelector('#surveyBatchCancel');
    const setSurveyMode=mode=>{const batch=mode==='batch';batchForm.hidden=!batch;document.querySelector('#surveyConditionForm').hidden=batch;batchTab.classList.toggle('secondary',!batch);builderTab.classList.toggle('secondary',batch);};
    batchTab.onclick=()=>setSurveyMode('batch');builderTab.onclick=()=>setSurveyMode('builder');setSurveyMode('batch');
    const resetBatchEditor=()=>{batchForm.reset();delete batchForm.dataset.editQueryId;batchSubmit.textContent='批量添加';batchCancel.hidden=true;};
    batchCancel.onclick=resetBatchEditor;
    batchForm.onsubmit=async event=>{event.preventDefault();const raw=batchForm.survey_batch_queries.value;const lines=raw.split(/\r?\n/).map(value=>value.trim()).filter(Boolean);const id=batchForm.dataset.editQueryId;if(id&&lines.length!==1)return toast('编辑时请只保留一条测绘语句',true);if(lines.length>500)return toast('单次最多添加500条测绘语句',true);const result=await api(id?`/api/uic/survey-queries/${id}`:`/api/uic/institutions/${encodePath(institutionId)}/survey-queries/batch`,{method:id?'PATCH':'POST',body:id?{platform:batchForm.survey_batch_platform.value,query:lines[0]}:{platform:batchForm.survey_batch_platform.value,queries:lines}});if(id){toast('完整测绘语句已更新');}else{const batch=result.batch||{};toast(`成功添加 ${batch.created_count||0} 条，跳过重复 ${batch.skipped_count||0} 条`);}await refresh();};
    const form=document.querySelector('#surveyConditionForm'),platformSelect=form.survey_builder_platform,rowsBox=document.querySelector('#surveyConditionRows'),submit=document.querySelector('#surveyConditionSubmit'),cancel=document.querySelector('#surveyConditionCancel'),rawEdit=document.querySelector('#surveyRawQueryEdit');
    let conditionRows=[];
    const defaultRow=()=>{const rule=surveyRule(platformSelect.value),fieldType=platformSelect.value==='es'?'raw':'title';return{field_type:fieldType,field:rule.fields[fieldType]||'',operator:rule.operators[0],value:'',connector:'结束',prefix:'',suffix:''};};
    const collect=()=>Array.from(rowsBox.querySelectorAll('[data-survey-condition-row]')).map(row=>({field_type:row.querySelector('.survey-condition-field-type').value,field:row.dataset.field||'',operator:row.querySelector('.survey-condition-operator').value,value:row.querySelector('.survey-condition-value').value,connector:row.querySelector('.survey-condition-connector').value,prefix:row.querySelector('.survey-condition-prefix').value,suffix:row.querySelector('.survey-condition-suffix').value}));
    const updatePreview=()=>{if(rawEdit.hidden)document.querySelector('#surveyQueryPreview').value=composeSurveyConditionPreview(platformSelect.value,collect());};
    const renderRows=rows=>{const rule=surveyRule(platformSelect.value),isRaw=rule.style==='raw';conditionRows=(rows?.length?rows:[defaultRow()]).map((row,index,all)=>({...row,connector:index===all.length-1?'结束':(row.connector||'&&')}));rowsBox.innerHTML=conditionRows.map((row,index)=>`<tr data-survey-condition-row="${index}" data-field="${escapeHtml(row.field||rule.fields[row.field_type]||'')}"><td><select class="select survey-condition-field-type" ${isRaw?'disabled':''}>${(isRaw?[['raw','原始内容']]:surveyFieldTypes).map(([value,label])=>`<option value="${value}" ${value===row.field_type?'selected':''}>${label}</option>`).join('')}</select><small class="platform-field">${escapeHtml(row.field||rule.fields[row.field_type]||'原样输入')}</small></td><td><select class="select survey-condition-operator" ${isRaw?'disabled':''}>${rule.operators.map(value=>`<option value="${value}" ${value===row.operator?'selected':''}>${value}</option>`).join('')}</select></td><td><input class="input survey-condition-value" value="${escapeHtml(Array.isArray(row.values)?row.values.join('，'):(row.value||''))}" placeholder="${isRaw?'输入什么就查询什么':'多个值用逗号隔开'}" required></td><td><select class="select survey-condition-connector" ${index===conditionRows.length-1||isRaw?'disabled':''}>${surveyConnectors.map(value=>`<option value="${value}" ${value===conditionRows[index].connector?'selected':''}>${value}</option>`).join('')}</select></td><td><div class="button-row"><details class="row-advanced"><summary>括号</summary><div><select class="select survey-condition-prefix"><option value="">前：无</option>${['(','((','((('].map(value=>`<option value="${value}" ${value===(row.prefix||'')?'selected':''}>前：${value}</option>`).join('')}</select><select class="select survey-condition-suffix"><option value="">后：无</option>${[')', '))', ')))'].map(value=>`<option value="${value}" ${value===(row.suffix||'')?'selected':''}>后：${value}</option>`).join('')}</select></div></details><button class="button danger small" type="button" data-remove-condition="${index}" ${conditionRows.length===1?'disabled':''}>删除</button></div></td></tr>`).join('');rowsBox.querySelectorAll('input,select').forEach(control=>control.oninput=()=>{const row=control.closest('[data-survey-condition-row]');if(control.classList.contains('survey-condition-field-type')){const platformField=surveyRule(platformSelect.value).fields[control.value]||'';row.dataset.field=platformField;row.querySelector('.platform-field').textContent=platformField||'原样输入';}updatePreview();});rowsBox.querySelectorAll('[data-remove-condition]').forEach(button=>button.onclick=()=>{const rows=collect();rows.splice(Number(button.dataset.removeCondition),1);renderRows(rows);});updatePreview();};
    const resetBuilder=()=>{delete form.dataset.editKeywordId;delete form.dataset.editQueryId;rawEdit.hidden=true;rawEdit.value='';platformSelect.disabled=false;submit.textContent='生成并添加';cancel.hidden=true;renderRows([defaultRow()]);};
    platformSelect.onchange=()=>renderRows([defaultRow()]);
    document.querySelector('#addSurveyCondition').onclick=()=>{const rows=collect();if(platformSelect.value==='es')return toast('ES 一次保存一条原始查询内容',true);if(rows.length)rows[rows.length-1].connector='&&';rows.push(defaultRow());renderRows(rows);};
    form.onsubmit=async event=>{event.preventDefault();if(form.dataset.editQueryId){const query=rawEdit.hidden?composeSurveyConditionPreview(platformSelect.value,collect()):rawEdit.value.trim();await api(`/api/uic/survey-queries/${form.dataset.editQueryId}`,{method:'PATCH',body:{platform:platformSelect.value,query,generated_from:rawEdit.hidden?{conditions:collect()}:null}});toast('完整测绘语句已更新');return refresh();}const conditions=collect();if(!composeSurveyConditionPreview(platformSelect.value,conditions))return toast('请填写有效的测绘条件',true);await api(`/api/uic/institutions/${encodePath(institutionId)}/survey-query-builder`,{method:'POST',body:{platform:platformSelect.value,conditions}});toast('测绘关键字与完整语句已添加');await refresh();};
    cancel.onclick=resetBuilder;
    document.querySelectorAll('[data-edit-survey-query]').forEach(button=>button.onclick=()=>{const row=surveyQueries.find(item=>item.survey_query_id===Number(button.dataset.editSurveyQuery));setSurveyMode('batch');batchForm.dataset.editQueryId=row.survey_query_id;batchForm.survey_batch_platform.value=row.platform;batchForm.survey_batch_queries.value=row.query;batchSubmit.textContent='保存';batchCancel.hidden=false;batchForm.scrollIntoView({behavior:'smooth',block:'center'});});
    renderRows([defaultRow()]);
  }
  document.querySelectorAll('[data-toggle-survey-query]').forEach(button=>button.onclick=async()=>{await api(`/api/uic/survey-queries/${button.dataset.toggleSurveyQuery}`,{method:'PATCH',body:{enabled:button.dataset.enabled!=='true'}});await refresh();});
  document.querySelectorAll('[data-delete-survey-query]').forEach(button=>button.onclick=async()=>{if(!window.confirm('确定永久删除这条完整测绘语句吗？此操作不可恢复。'))return;await api(`/api/uic/survey-queries/${button.dataset.deleteSurveyQuery}`,{method:'DELETE'});await refresh();});
}

function createLegacyTaskRequestIdentity({storage,owner}={}) {
  if(window.UICTaskPage?.createTaskRequestIdentity)return window.UICTaskPage.createTaskRequestIdentity({storage,owner,moduleCode:'legacy',taskMode:'realtime'});
  const key=`uic_pending_submission:legacy:${String(owner??'')}`;
  let configuration='',requestId='';
  // This fallback runs when task_page.js has not loaded. Keep only a compact
  // configuration checksum in browser storage, never the original form values.
  const checksum=text=>{
    let a=1779033703,b=3144134277,c=1013904242,d=2773480762;
    for(let index=0;index<text.length;index++){const value=text.charCodeAt(index);a=b^Math.imul(a^value,597399067);b=c^Math.imul(b^value,2869860233);c=d^Math.imul(c^value,951274213);d=a^Math.imul(d^value,2716044179);}
    return `${text.length}:${[a,b,c,d].map(value=>(value>>>0).toString(16).padStart(8,'0')).join('')}`;
  };
  return {async prepare(intent){
    const text=JSON.stringify(intent),digest=checksum(text);let previous;
    try{previous=JSON.parse(storage?.getItem(key)||'null');}catch(_){}
    if(configuration!==text||!requestId){configuration=text;requestId=previous?.digest===digest&&previous?.owner===String(owner??'')&&typeof previous?.client_request_id==='string'?previous.client_request_id:(globalThis.crypto?.randomUUID?.()||`uic-${Date.now()}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`);}
    try{storage?.setItem(key,JSON.stringify({owner:String(owner??''),digest,client_request_id:requestId}));}catch(_){}
    return requestId;
  },acknowledge(){configuration='';requestId='';try{storage?.removeItem(key);}catch(_){}}};
}

async function renderTasksLegacy() {
  setCrumb('实时查询任务');
  const [tasksData,tenantsData,usersData,orgData]=await Promise.all([api('/api/uic/realtime/tasks?view=summary'),api('/api/uic/tenants'),api('/api/uic/users'),api('/api/uic/institutions?view=catalog')]);
  const tasks=tasksData.tasks||[],activeTenants=(tenantsData.tenants||[]).filter(item=>item.enabled),users=usersData.users||[],orgs=orgData.institutions||[];
  const engines=['baidu','so360','bing','google','sogou'],keywordTypes=[['app','APP'],['web','WEB']],platforms=['fofa','hunter','quake','urlscan','community_search','es'];
  const now=new Date(),yesterday=new Date(now.getTime()-24*60*60*1000),pad=value=>String(value).padStart(2,'0');
  const localDateTime=value=>`${value.getFullYear()}-${pad(value.getMonth()+1)}-${pad(value.getDate())}T${pad(value.getHours())}:${pad(value.getMinutes())}`;
  const multiPicker=(id,title,name,items)=>`<details id="${id}" class="multi-picker"><summary>${title}<span data-picker-summary>未选择</span></summary><div class="multi-picker-menu">${items.map(([value,label])=>`<label class="check"><input type="checkbox" name="${name}" value="${value}">${label}</label>`).join('')}</div></details>`;
  document.querySelector('#content').innerHTML=`${pageTitle('实时查询任务','ReconFlow 设置归属与优先级，实时 API 只负责执行。')}
    <section class="panel"><div class="panel-head"><div><h2>创建即时任务</h2><p>一个主任务可包含多引擎、多关键字、多平台和多条测绘语句；不指定机构时按数据库归属自动拆分多个机构子任务。</p></div></div><form id="taskForm" class="panel-body"><datalist id="taskOrgOptions">${orgs.map(item=>`<option value="${escapeHtml(item.org_name)}"></option>`).join('')}</datalist><div class="grid-3"><div class="field"><label>归属租户</label><select class="select" name="attribution_tenant_id"><option value="">不指定</option>${activeTenants.map(item=>`<option value="${item.tenant_id}">${escapeHtml(item.name)}</option>`).join('')}</select></div><div class="field"><label>归属用户</label><select class="select" name="attribution_user_id"><option value="">不指定</option>${users.map(item=>`<option value="${item.user_id}" data-tenants="${item.tenants.map(t=>t.tenant_id).join(',')}">${escapeHtml(item.username)}</option>`).join('')}</select></div><div class="field"><label>机构</label><input class="input" name="org_name" list="taskOrgOptions" autocomplete="off" placeholder="留空表示按已选数据归属或全库范围查询"></div><div class="field"><label>优先级 Priority</label><select class="select" name="priority">${[1,2,3,4,5].map(value=>`<option ${value===1?'selected':''}>${value}</option>`).join('')}</select><div class="hint">1 为正常，数字越大优先级越高</div></div><div class="field"><label>每机构最大结果数</label><input class="input" name="max_results" type="number" min="1" placeholder="不填写则输出全部去重结果"></div></div>
      <div class="config-section task-parameter-section"><div class="config-title"><div><h3>搜索引擎参数</h3><div class="hint">旧版条件编辑区（已停用）。</div></div></div><div class="task-picker-grid">${multiPicker('obsoleteEngineControl','搜索引擎','search_engine_choices',engines.map(value=>[value,value]))}${multiPicker('obsoleteTypeControl','关键字类型','keyword_type_choices',keywordTypes)}</div><div class="table-wrap task-editor-table"><table class="table"><thead><tr><th>搜索引擎</th><th>关键字类型</th><th>具体关键字（逗号分隔）</th></tr></thead><tbody id="searchTaskRows"><tr><td colspan="3" class="empty">请先选择搜索引擎和关键字类型</td></tr></tbody></table></div></div>
      <div class="config-section task-parameter-section"><div class="config-title"><div><h3>测绘语句参数</h3><div class="hint">旧版条件编辑区（已停用）；ES 原始语句输入。</div></div></div><div class="task-picker-grid one-column">${multiPicker('obsoletePlatformControl','测绘平台','survey_platform_choices',platforms.map(value=>[value,globalThis.UICSurveyPlatforms.label(value)]))}</div><div class="table-wrap task-editor-table"><table class="table"><thead><tr><th>平台</th><th>具体测绘语句（逗号分隔）</th><th>查询时间</th></tr></thead><tbody id="surveyTaskRows"><tr><td colspan="3" class="empty">请先选择测绘平台</td></tr></tbody></table></div></div>
      <details class="config-section">
        <summary><strong>查看任务请求预览</strong></summary>
        <div class="button-row"><span id="taskPreviewStatus" class="hint" role="status" aria-live="polite">正在检查预览范围</span><button id="generateTaskPreview" class="button secondary small" type="button">生成完整预览</button></div><div id="taskPreviewSummary"></div>
        <details class="task-preview-technical" data-task-preview-technical>
          <summary><strong>查看技术详情</strong></summary>
          <pre id="taskPayloadPreview" class="json-preview">填写执行参数后将在此显示</pre>
        </details>
      </details><div class="button-row" style="justify-content:flex-end"><button id="submitTask" class="button" type="submit">提交实时查询</button></div></form></section>
    <section class="panel"><div class="panel-head"><div><h2>实时任务列表</h2><p>过期后保留记录，不自动删除。</p></div><button id="refreshTasks" class="button secondary small">刷新状态</button></div><div class="table-wrap"><table class="table"><thead><tr><th>机构 ID</th><th>执行标识</th><th>机构</th><th>状态</th><th>优先级</th><th>实际操作者</th><th>归属租户 / 用户</th><th>创建时间</th><th>过期时间</th><th>是否已过期</th></tr></thead><tbody>${tasks.length?tasks.map(item=>`<tr><td><code>#${item.uic_task_id}</code><small class="cell-subtitle">${escapeHtml(window.UICTaskCenter.taskName(item))}</small></td><td><div class="id-line"><span>任务 ID：</span><code title="${escapeHtml(item.task_id)}">${escapeHtml(item.task_id)}</code><button class="copy-button" type="button" data-copy-value="${escapeHtml(item.task_id)}">复制</button></div><div class="id-line"><span>视图 ID：</span><code title="${escapeHtml(item.view_id||'')}">${escapeHtml(item.view_id||'—')}</code>${item.view_id?`<button class="copy-button" type="button" data-copy-value="${escapeHtml(item.view_id)}">复制</button>`:''}</div></td><td>${escapeHtml(item.org_name||'—')}</td><td><span class="status ${escapeHtml(item.status)}">${statusText(item.status)}</span></td><td>${item.priority}</td><td>${escapeHtml(item.actual_operator_name||('#'+item.actual_operator_user_id))}</td><td>${escapeHtml(item.attribution_tenant_name||'—')} / ${escapeHtml(item.attribution_user_name||'—')}</td><td>${formatTime(item.created_at)}</td><td>${formatTime(item.expires_at)}</td><td><span class="status ${item.is_expired?'':'enabled'}">${item.is_expired?'已过期':'未过期'}</span></td></tr>`).join(''):'<tr><td colspan="10" class="empty">暂无任务</td></tr>'}</tbody></table></div></section>`;

  if(window.initializeTaskCreationPage)return window.initializeTaskCreationPage({api,escapeHtml,toast,renderTasks,renderShell,tasks,orgs,localDateTime,now,yesterday});
  const taskForm=document.querySelector('#taskForm'),searchValues=new Map(),surveyValues=new Map();
  let keywordSuggestions={app:[],web:[]},surveySuggestions={};
  const lines=value=>[...new Set(String(value||'').split(/[\r\n,，;；]+/).map(item=>item.trim()).filter(Boolean))];
  const selected=name=>[...taskForm.querySelectorAll(`[name="${name}"]:checked`)].map(input=>input.value);
  const obsoletePairKey=(engine,keywordType)=>`${engine}:${keywordType}`;
  const updatePickerSummary=id=>{const picker=document.querySelector(`#${id}`),values=[...picker.querySelectorAll('input:checked')].map(input=>input.parentElement.textContent.trim());picker.querySelector('[data-picker-summary]').textContent=values.length?values.join('、'):'未选择';};
  const rememberSearchRows=()=>document.querySelectorAll('[data-search-row-key]').forEach(input=>searchValues.set(input.dataset.searchRowKey,input.value));
  const rememberSurveyRows=()=>document.querySelectorAll('[data-survey-task-platform]').forEach(input=>{const platform=input.dataset.surveyTaskPlatform;surveyValues.set(platform,{queries:input.value,start_time:document.querySelector(`[data-survey-start="${platform}"]`).value,end_time:document.querySelector(`[data-survey-end="${platform}"]`).value});});
  const renderSearchTaskRows=()=>{rememberSearchRows();const combinations=selected('search_engine_choices').flatMap(engine=>selected('keyword_type_choices').map(keywordType=>({engine,keywordType,key:obsoletePairKey(engine,keywordType)})));document.querySelector('#searchTaskRows').innerHTML=combinations.length?combinations.map(row=>`<tr><td><strong>${row.engine}</strong></td><td><span class="tag">${row.keywordType.toUpperCase()}</span></td><td><input class="input" data-search-row-key="${row.key}" list="keywordSuggestions-${row.key}" value="${escapeHtml(searchValues.get(row.key)||'')}" placeholder="选择已有关键字或直接输入，多个值用逗号分隔"><datalist id="keywordSuggestions-${row.key}">${(keywordSuggestions[row.keywordType]||[]).map(value=>`<option value="${escapeHtml(value)}"></option>`).join('')}</datalist></td></tr>`).join(''):'<tr><td colspan="3" class="empty">请先选择搜索引擎和关键字类型</td></tr>';document.querySelectorAll('[data-search-row-key]').forEach(input=>input.oninput=()=>{searchValues.set(input.dataset.searchRowKey,input.value);updatePreview();});};
  const renderSurveyTaskRows=()=>{rememberSurveyRows();const chosen=selected('survey_platform_choices');document.querySelector('#surveyTaskRows').innerHTML=chosen.length?chosen.map(platform=>{const value=surveyValues.get(platform)||{queries:'',start_time:localDateTime(yesterday),end_time:localDateTime(now)};const suggestions=surveySuggestions[platform]||[];return `<tr><td><strong>${globalThis.UICSurveyPlatforms.label(platform)}</strong><div class="hint">${platform==='es'?'ES 原始语句输入':'完整测绘语句'}</div></td><td><input class="input" data-survey-task-platform="${platform}" list="surveySuggestions-${platform}" value="${escapeHtml(value.queries)}" placeholder="${platform==='es'?'输入什么就查询什么':'选择已有语句或直接输入，多个值用逗号分隔'}"><datalist id="surveySuggestions-${platform}">${suggestions.map(query=>`<option value="${escapeHtml(query)}"></option>`).join('')}</datalist></td><td><div class="task-time-range"><label>开始<input class="input compact" type="datetime-local" data-survey-start="${platform}" value="${escapeHtml(value.start_time)}"></label><label>结束<input class="input compact" type="datetime-local" data-survey-end="${platform}" value="${escapeHtml(value.end_time)}"></label></div></td></tr>`;}).join(''):'<tr><td colspan="3" class="empty">请先选择测绘平台</td></tr>';document.querySelectorAll('[data-survey-task-platform],[data-survey-start],[data-survey-end]').forEach(input=>input.oninput=()=>{rememberSurveyRows();updatePreview();});};
  const buildPayload=()=>{rememberSearchRows();rememberSurveyRows();const form=new FormData(taskForm),keywordTypeValues=selected('keyword_type_choices');const searchTasks=selected('search_engine_choices').flatMap(engine=>keywordTypeValues.map(keywordType=>({engine,keywords:lines(searchValues.get(obsoletePairKey(engine,keywordType)))})));const surveyTasks=selected('survey_platform_choices').map(platform=>{const value=surveyValues.get(platform)||{};return {platform,queries:lines(value.queries),time:{start_time:value.start_time||'',end_time:value.end_time||''}};});return {attribution_tenant_id:form.get('attribution_tenant_id')||null,attribution_user_id:form.get('attribution_user_id')||null,org_name:form.get('org_name'),priority:Number(form.get('priority')),max_results:form.get('max_results')?Number(form.get('max_results')):null,keyword_types:keywordTypeValues,search_tasks:searchTasks,survey_tasks:surveyTasks};};
  const updatePreview=()=>{document.querySelector('#taskPayloadPreview').textContent=JSON.stringify(buildPayload(),null,2);};
  const loadInstitutionSuggestions=async()=>{const orgName=taskForm.org_name.value.trim();if(!orgName||!orgs.some(item=>item.org_name===orgName)){keywordSuggestions={app:[],web:[]};surveySuggestions={};renderSearchTaskRows();renderSurveyTaskRows();updatePreview();return;}try{const item=(await api(`/api/uic/institutions/${encodePath(orgName)}`)).institution||{};keywordSuggestions={app:[],web:[]};(item.keywords||[]).filter(row=>row.enabled).forEach(row=>{if(keywordSuggestions[row.keyword_type])keywordSuggestions[row.keyword_type].push(row.keyword);});surveySuggestions={};(item.survey_queries||[]).filter(row=>row.enabled).forEach(row=>(surveySuggestions[row.platform]??=[]).push(row.query));renderSearchTaskRows();renderSurveyTaskRows();updatePreview();}catch(error){toast(error.message,true);}};

  taskForm.attribution_tenant_id.onchange=()=>{const tenant=taskForm.attribution_tenant_id.value;[...taskForm.attribution_user_id.options].forEach((option,index)=>{if(index)option.hidden=Boolean(tenant&&!option.dataset.tenants.split(',').includes(tenant));});if(taskForm.attribution_user_id.selectedOptions[0]?.hidden)taskForm.attribution_user_id.value='';updatePreview();};
  [['obsoleteEngineControl','search_engine_choices',renderSearchTaskRows],['obsoleteTypeControl','keyword_type_choices',renderSearchTaskRows],['obsoletePlatformControl','survey_platform_choices',renderSurveyTaskRows]].forEach(([id,name,render])=>{taskForm.querySelectorAll(`[name="${name}"]`).forEach(input=>input.onchange=()=>{render();updatePickerSummary(id);updatePreview();});updatePickerSummary(id);});
  taskForm.org_name.onchange=loadInstitutionSuggestions;taskForm.org_name.onblur=loadInstitutionSuggestions;
  taskForm.addEventListener('input',event=>{if(!event.target.matches('[data-search-row-key],[data-survey-task-platform],[data-survey-start],[data-survey-end]'))updatePreview();});
  renderSearchTaskRows();renderSurveyTaskRows();updatePreview();
  const legacyRequestIdentity=createLegacyTaskRequestIdentity({storage:sessionStorage,owner:state.user?.user_id});
  const legacyToken=state.token,legacyPageGeneration=pageRenderGeneration;
  const legacyIsActive=()=>state.token===legacyToken&&pageRenderGeneration===legacyPageGeneration&&state.page==='tasks'&&document.querySelector('#taskForm')===taskForm;
  let legacySubmitting=false;
  taskForm.onsubmit=async event=>{
    event.preventDefault();if(legacySubmitting||!legacyIsActive())return;
    const body=buildPayload();
    if(!body.search_tasks.length&&!body.survey_tasks.length)return toast('请至少配置一组搜索或测绘任务',true);
    if(body.search_tasks.some(item=>!item.keywords.length))return toast('每个搜索组合都需要填写具体关键字',true);
    if(body.survey_tasks.some(item=>!item.queries.length))return toast('每个测绘平台都需要填写具体测绘语句',true);
    if(body.survey_tasks.some(item=>!item.time.start_time||!item.time.end_time||new Date(item.time.start_time)>=new Date(item.time.end_time)))return toast('请为每个测绘平台设置有效的查询时间',true);
    if(!window.confirm(`将提交 1 个主任务：${body.search_tasks.length} 组搜索、${body.survey_tasks.length} 组测绘。是否继续？`))return;
    const button=document.querySelector('#submitTask');button.disabled=true;legacySubmitting=true;
    try{
      const clientRequestId=await legacyRequestIdentity.prepare(body);if(!legacyIsActive())return;
      if(JSON.stringify(body)!==JSON.stringify(buildPayload()))return toast('配置已变化，请重新确认后提交',true);
      const result=await api('/api/uic/realtime/tasks',{method:'POST',body:{...body,client_request_id:clientRequestId}});
      if(!legacyIsActive())return;
      const submission=result.submission,task=submission?(submission.state==='confirmed'?result.task||submission.task:null):result.task;
      if(!task&&!submission?.submission_id)throw new Error('未取得提交确认记录，请使用原配置重试核对');
      legacyRequestIdentity.acknowledge();
      if(JSON.stringify(body)!==JSON.stringify(buildPayload()))return;
      if(task)toast(`任务已提交：${task.task_id}`);
      else {const label=({pending:'提交处理中',dispatching:'提交处理中',needs_attention:'需要处理（接收结果待确认）',rejected:'提交失败',confirmed:'接收已确认'})[submission.state]||'接收结果待确认';toast(`${label}${submission.message?'：'+submission.message:''}`,submission.state==='rejected');}
      await renderTasks();
    }finally{legacySubmitting=false;button.disabled=false;}
  };
  document.querySelector('#refreshTasks').onclick=async()=>{taskHistoryCache.invalidate('realtime');await queueTaskRender();toast('任务状态已刷新');};document.querySelectorAll('[data-copy-value]').forEach(button=>button.onclick=async()=>{try{await navigator.clipboard.writeText(button.dataset.copyValue);toast('执行标识已复制');}catch(error){toast('复制失败，请手动复制',true);}});
}

const taskRecordState = {platform:'',page:1, submission_page:1, q:'', org_name:'', status:'', creator:'', created_from:'', created_to:'', priority:'', expired:'', module_code:'', quick_view:'all', recovery:'unresolved'};
const scheduledTaskState = {platform:'',execution_history:'',frequency_kind:'',frequency_minutes:'',frequency_cron:'',page:1,q:'',org_name:'',module_code:'',status:'',creator:'',next_from:'',next_to:'',created_from:'',created_to:'',priority:'',quick_view:'all',recovery:'unresolved'};
const unifiedTaskDefaults={...scheduledTaskState,expired:'',task_kind:'',submission_page:1};
const unifiedTaskState={...unifiedTaskDefaults};
let pendingCalendarScheduleId = '';
let pendingCalendarEditScheduleId = '';

function taskListUrl() {
  const query = new URLSearchParams({page:String(taskRecordState.page), page_size:'10',view:'summary'});
  Object.entries(taskRecordState).forEach(([key,value]) => { if (!['page','more_open'].includes(key) && value !== '') query.set(key, value); });
  return `/api/uic/realtime/tasks?${query}`;
}

function renderTaskBasicInfo(item) { return window.UICTaskCenter.realtimeDetail(item,escapeHtml,renderExecutionIdentifierLines); }

function taskStatusFreshness(item) {
  const value=item.status_freshness;
  if(!value)return '';
  const latest=value.last_success_at?`上次同步 ${formatTime(value.last_success_at)}`:'尚未完成远端同步';
  const state=value.delayed||['busy','closing','unavailable'].includes(value.admission)?'更新延迟，保留最后有效状态':value.refreshing?'后台更新中':'本地保存状态';
  return `<small class="hint">${escapeHtml(state)}<br>${escapeHtml(latest)}${value.last_attempt_at?`<br>上次尝试 ${escapeHtml(formatTime(value.last_attempt_at))}`:''}</small>`;
}

function bindTaskStatusRefresh(root, reload, isActive=()=>true, {scheduled=false,mixed=false,onRequested=()=>{},scope=()=>'',follow=false}={}) {
  let button=root.querySelector(scheduled?'#syncScheduledTaskStatus':'#refreshTasks');
  if(!button&&scheduled){const list=root.querySelector('#refreshScheduledTasks');if(list){button=document.createElement('button');button.id='syncScheduledTaskStatus';button.type='button';button.className='button secondary small';button.textContent='同步远端状态';list.before(button);}}
  if(!button)return;
  button.onclick=async()=>{
    if(button.disabled)return;
    button.disabled=true;
    const selectedScope=scope(),current=()=>isActive()&&!document.hidden&&scope()===selectedScope;
    try{
      const selector=mixed?'[data-schedule-detail],[data-task-detail]':scheduled?'[data-schedule-detail]':'[data-task-detail]';
      const targets=[...root.querySelectorAll(selector)].slice(0,scheduled||mixed?20:10);
      const outcomes=await Promise.allSettled(targets.map(node=>{
        const plan=node.dataset.scheduleDetail,id=plan||node.dataset.taskDetail;
        return api(`/api/uic/${plan?'scheduled-tasks':'realtime/tasks'}/${encodeURIComponent(id)}/refresh`,{method:'POST'});
      }));
      if(!current())return;
      await reload();
      if(!current())return;
      const accepted=outcomes.some(row=>row.status==='fulfilled'&&['queued','merged'].includes(row.value.refresh));
      if(accepted)onRequested();
      const delayed=outcomes.some(row=>row.status==='rejected'||!['queued','merged','idle'].includes(row.value.refresh));
      toast(delayed?'部分同步请求延迟，保留最后有效状态':accepted?(follow?'已请求同步，将自动跟进状态':'已请求后台同步，当前显示最后有效状态'):'本页暂无可同步的已提交任务',delayed);
    }catch(error){if(current())toast(error.message,true);}
    finally{if(button.isConnected)button.disabled=false;}
  };
}

function taskBatchCheckbox(item){
  const entry=window.UICTaskCenter.taskDeleteCandidate(item,state.user?.is_superadmin);
  if(!entry)return '';
  return '<input type="checkbox" class="task-batch-checkbox" data-task-batch-row="'+
    escapeHtml(entry.kind+':'+entry.id)+'" aria-label="选择任务 '+escapeHtml(entry.label)+'">';
}

function renderTaskRecordRows(tasks,{unified=false}={}) {
  const ui=window.UICTaskCenter;
  if(!tasks.length)return '<tr><td colspan="9" class="empty">暂无符合条件的任务</td></tr>';
  return tasks.map(item=>{
    const deleteButton=state.user?.is_superadmin?`<button class="button danger small" type="button" data-delete-task="${item.uic_task_id}" ${item.status==='running'?'disabled title="执行中任务不能删除"':''}>删除</button>`:'';
    return `<tr><td>${unified?taskBatchCheckbox({...item,kind:'realtime'}):''}<code>#${item.uic_task_id}</code><small class="cell-subtitle">${escapeHtml(window.UICTaskCenter.taskName(item))}</small></td><td>${ui.cell((item.org_names||[]).join('、')||item.org_name||'—',escapeHtml)}</td><td>${ui.cell(ui.moduleText(item),escapeHtml)}</td><td>${ui.cell(ui.platformPreview(ui.platforms(item)),escapeHtml)}</td><td>${ui.status(item,'collection',escapeHtml)}</td><td>${ui.status(item,'audit',escapeHtml)}</td>${unified?ui.realtimeFrequencyCell(item,escapeHtml):`<td>${ui.cell(item.actual_operator_username||item.actual_operator_name||('#'+item.actual_operator_user_id),escapeHtml)}</td>`}<td>${ui.cell(formatTime(item.created_at),escapeHtml)}</td>${unified?`<td>${ui.cell('—',escapeHtml)}</td>`:''}<td><div class="button-row"><button class="button secondary small" type="button" data-task-detail="${item.uic_task_id}">详情</button>${deleteButton}</div></td></tr><tr class="task-detail-row" data-task-detail-row="${item.uic_task_id}" hidden><td colspan="${unified?10:9}">${item.projection==='summary'?'<div class="empty">展开后加载完整配置</div>':renderTaskBasicInfo(item)}</td></tr>`;
  }).join('');
}

function renderTaskRecordPager(pagination) {
  return `<span>共 ${pagination.total} 条，第 ${pagination.page} / ${pagination.pages} 页</span><div class="button-row"><button class="button secondary small" type="button" data-task-page="${pagination.page - 1}" ${pagination.page <= 1 ? 'disabled' : ''}>上一页</button><button class="button secondary small" type="button" data-task-page="${pagination.page + 1}" ${pagination.page >= pagination.pages ? 'disabled' : ''}>下一页</button>${window.UICConfigPagination.renderJump({...pagination,label:'实时任务记录'})}</div>`;
}

function loadTaskPageData(cacheKey,isScheduled) {
  const requestUrl=isScheduled?`${window.UICRuntime.buildScheduledTaskListUrl(scheduledTaskState)}&view=summary`:taskListUrl();
  return taskHistoryCache.get(cacheKey,requestUrl,()=>window.UICRuntime.loadTaskHistoryForMode({
    mode:cacheKey,realtimeUrl:isScheduled?'':requestUrl,scheduledUrl:isScheduled?requestUrl:'',request:api,
  }));
}

function queueTaskRender(options) {
  return window.UICRuntime.runAsyncSafely(
    () => renderTasks(options),
    error => { if(state.page==='tasks')toast(error?.message||'任务中心加载失败',true); },
  );
}

function renderScheduledTaskHistory(root,scheduledData,orgs,definitionData,taskModuleContext,{optimized=false,mixedItems=null}={}) {
  const allScheduled=scheduledData.scheduled_tasks||[];
  if(!optimized)updateTaskCenterSummary(scheduledData);
  const scheduledOrganizations=new Map(allScheduled.map(task=>[task.schedule_id,window.UICTaskPage.resolveTaskOrganization(task,orgs)]));
  const scheduledTasks=allScheduled;
  const pagination=scheduledData.pagination||{page:1,page_size:20,total:scheduledTasks.length,pages:1};
  if(!mixedItems)scheduledTaskState.page=pagination.page||1;
  const ui=window.UICTaskCenter;
  const rows=scheduledTasks.map(task=>{
    const organization=scheduledOrganizations.get(task.schedule_id);const manageDisabled=task.can_manage?'':'disabled title="无权管理该服务模块的定时任务"';const editDisabled=task.can_manage?'':'disabled title="无权编辑该服务模块的定时任务"';
    const toggleButton=`<button class="button ${task.enabled?'danger':'secondary'} small" data-schedule-toggle="${task.schedule_id}" ${manageDisabled}>${task.enabled?'停用':'启用'}</button>`;
    const editButton=`<button class="button secondary small" data-schedule-edit="${task.schedule_id}" ${editDisabled}>编辑</button>`;
    const deleteButton=task.can_manage?`<button class="button danger small" data-schedule-delete="${task.schedule_id}">删除</button>`:'';
    const detail=optimized?'':`<div class="task-detail-card scheduled-task-detail-scroll task-center-detail">${ui.scheduleBasic(task,escapeHtml,{institutionName:organization.label,moduleText:ui.moduleText(task,definitionData.modules),frequencyInList:true})}${ui.auditDetail(task,escapeHtml)}${task.paused_reason_detail?ui.fold('暂停原因',`<p>${escapeHtml(task.paused_reason_detail)}</p>`,escapeHtml):''}<div data-schedule-configuration="${task.schedule_id}">展开后加载具体关键字和测绘语句</div><details class="task-center-fold"><summary>运行记录</summary><div data-schedule-runs="${task.schedule_id}">展开后加载运行记录</div></details></div>`;
    return `<tr><td>${mixedItems?taskBatchCheckbox({...task,kind:'scheduled'}):''}<code>${escapeHtml(task.uic_id||`S#${task.uic_schedule_id||0}`)}</code><small class="cell-subtitle">${escapeHtml(ui.taskName(task))}</small></td><td>${ui.cell(organization.label,escapeHtml)}</td><td>${ui.cell(ui.moduleText(task,definitionData.modules),escapeHtml)}</td><td>${ui.cell(ui.platformPreview(ui.platforms(task)),escapeHtml)}</td><td>${ui.status(task,'collection',escapeHtml)}</td><td>${ui.status(task,'audit',escapeHtml)}</td><td title="${escapeHtml(ui.frequency(task))}">${ui.cell(ui.frequency(task),escapeHtml)}<small class="cell-subtitle">${escapeHtml(ui.runProgress(task))}</small></td><td>${ui.cell(formatTime(task.created_at),escapeHtml)}</td><td>${ui.cell(formatTime(ui.nextRun(task)),escapeHtml)}</td><td><div class="button-row"><button class="button secondary small" data-schedule-detail="${task.schedule_id}">详情</button>${toggleButton}${editButton}${deleteButton}</div></td></tr><tr class="task-detail-row" data-schedule-detail-row="${task.schedule_id}" hidden><td colspan="10">${detail}</td></tr>`;
  });
  let planIndex=0;
  const markup=mixedItems?mixedItems.map(item=>item.kind==='scheduled'?rows[planIndex++]:renderTaskRecordRows([item],{unified:true})).join(''):rows.join('');
  root.querySelector('#scheduledTaskRows').innerHTML=markup||'<tr><td colspan="10" class="empty">暂无符合条件的任务</td></tr>';
  if(!optimized)root.querySelector('#scheduledTaskPager').innerHTML=`<span>共 ${pagination.total||0} 条，第 ${pagination.page||1} / ${pagination.pages||1} 页</span><div class="button-row"><button class="button secondary small" type="button" data-scheduled-task-page="${(pagination.page||1)-1}" ${(pagination.page||1)<=1?'disabled':''}>上一页</button><button class="button secondary small" type="button" data-scheduled-task-page="${(pagination.page||1)+1}" ${(pagination.page||1)>=(pagination.pages||1)?'disabled':''}>下一页</button>${window.UICConfigPagination.renderJump({...pagination,label:'定时任务'})}</div>`;
  root.querySelectorAll('[data-task-history-controls] input,[data-task-history-controls] select,[data-task-history-controls] button,[data-task-history-control]').forEach(control=>{control.disabled=false;});
  root.querySelector('#refreshScheduledTasks').onclick=async()=>{taskHistoryCache.invalidate('scheduled');await queueTaskRender();toast('任务状态已刷新');};
  if(!optimized)bindTaskStatusRefresh(root,async()=>{taskHistoryCache.invalidate('scheduled');await queueTaskRender();},()=>root.isConnected,{scheduled:true});
  root.querySelectorAll('[data-schedule-edit]').forEach(button=>button.addEventListener('click',()=>root.querySelector('#taskForm')?.saveTaskDraft?.(),{capture:true}));
  window.UICTaskCenter.bindFilters(root,'scheduled',scheduledTaskState,()=>queueTaskRender({reuseData:true}));
  window.UICConfigPagination.bindJump(root.querySelector('#scheduledTaskPager'),{onJump:async number=>{scheduledTaskState.page=number;await queueTaskRender({reuseData:true});},onError:error=>toast(error.message,true)});
  root.querySelectorAll('[data-scheduled-task-page]').forEach(button=>button.onclick=()=>{scheduledTaskState.page=Number(button.dataset.scheduledTaskPage)||1;void queueTaskRender({reuseData:true});});
  const loadLegacyConfiguration=async box=>{
    const row=box.closest('[data-schedule-detail-row]'),epoch=window.UICSharedConfiguration.generation(),generation=Number(box.dataset.readGeneration||0)+1;box.dataset.readGeneration=String(generation);
    const current=()=>root.isConnected&&box.isConnected&&!row.hidden&&Number(box.dataset.readGeneration)===generation&&epoch===window.UICSharedConfiguration.generation();
    delete box.dataset.loaded;box.innerHTML='<div class="picker-message">正在读取最新具体参数…</div>';
    try{const response=await api(`/api/uic/scheduled-tasks/${box.dataset.scheduleConfiguration}/configuration-detail`);if(!current())return;const detail=response.configuration_detail||response;box.innerHTML=window.UICScheduledTaskDetail.renderScheduledTaskConfigurationDetail(detail,escapeHtml);window.UICSharedConfiguration.bindScheduled(box,detail,{api,toast});box.dataset.loaded='1';}
    catch(error){if(current()){box.innerHTML=`<div class="task-mode-warning" role="alert">具体参数尚未刷新：${escapeHtml(error.message)} <button class="button secondary small" type="button" data-legacy-detail-retry>重新读取</button></div>`;box.querySelector('[data-legacy-detail-retry]').onclick=()=>void loadLegacyConfiguration(box);return {refresh_error:error.message};}}
  };
  root.querySelectorAll('[data-schedule-detail]').forEach(button=>button.onclick=async()=>{
    const row=root.querySelector(`[data-schedule-detail-row="${button.dataset.scheduleDetail}"]`);
    row.hidden=!row.hidden;button.textContent=row.hidden?'详情':'收起';
    if(row.hidden)return;
    const configBox=row.querySelector('[data-schedule-configuration]');
    if(configBox&&!configBox.dataset.loaded)await loadLegacyConfiguration(configBox);
    const box=row.querySelector('[data-schedule-runs]'),id=button.dataset.scheduleDetail,ui=window.UICTaskCenter;
    const load=async(page=1)=>{
      try{
        const data=await api(`/api/uic/scheduled-tasks/${encodeURIComponent(id)}/runs?page=${page}&page_size=20`);
        if(!root.contains(box))return;
        box.innerHTML=`<h5>运行记录</h5>${ui.runHistoryMarkup(data.runs||[])}${window.UICConfigPagination.renderPager(data.pagination)}`;
        box.querySelectorAll('[data-copy-value]').forEach(copy=>copy.onclick=async()=>{try{await navigator.clipboard.writeText(copy.dataset.copyValue);toast('执行标识已复制');}catch(_){toast('复制失败，请手动复制',true);}});
        window.UICConfigPagination.bindPager(box,load);
        ui.bindQueryHistory(box,id,api);
        box.dataset.loaded='1';
      }catch(error){
        if(!box.dataset.loaded)box.innerHTML=`<div class="task-mode-warning">运行记录加载失败：${escapeHtml(error.message)}</div>`;
        else toast(error.message,true);
      }
    };
    if(!box.dataset.loaded)await load();
  });
  if(!optimized)window.UICSharedConfiguration.subscribe('legacy-scheduled-details',async()=>{
    if(!root.isConnected)return;
    const results=await Promise.all([...root.querySelectorAll('[data-schedule-configuration]')].map(box=>{delete box.dataset.loaded;const row=box.closest('[data-schedule-detail-row]');if(row&&!row.hidden)return loadLegacyConfiguration(box);}));
    const errors=results.flatMap(result=>result?.refresh_error?[result.refresh_error]:[]);if(errors.length)return {refresh_error:errors.join('；')};
  });
  root.querySelectorAll('[data-schedule-toggle]').forEach(button=>button.onclick=async()=>{if(button.disabled)return;const task=allScheduled.find(item=>item.schedule_id===button.dataset.scheduleToggle);const enabled=!task.enabled,action=enabled?'启用':'停用';if(enabled&&task.exhausted&&task.schedule_kind==='once'&&new Date(task.first_start_at)<=new Date()){toast('该单次任务已达执行上限，请先编辑为未来开始时间，再明确启用。',true);return;}if(!window.confirm(`确定${action}此定时任务吗？${enabled?'系统会从设定时间起自动执行。':'已有运行中的任务不会被中止。'}`))return;button.disabled=true;try{const saved=await api(`/api/uic/scheduled-tasks/${button.dataset.scheduleToggle}/status`,{method:'POST',body:{enabled,expected_version:task.row_version}});toast(`定时任务已${action}`+(window.UICInstitutionSchedules?.archivedNotice(saved.scheduled_task)||''));}catch(error){if(error?.code==='SCHEDULED_TASK_CONFLICT'){taskHistoryCache.invalidate('scheduled');const latestData=await api(`/api/uic/scheduled-tasks/${button.dataset.scheduleToggle}`);const outcome=window.UICRuntime.scheduleStatusConflictOutcome(enabled,latestData.scheduled_task||latestData.task||latestData);toast(outcome.message,outcome.isError);}else{toast(error?.message||`定时任务${action}失败`,true);}}finally{await queueTaskRender();}});
  root.querySelectorAll('[data-schedule-edit]').forEach(button=>button.onclick=async()=>{if(button.disabled)return;const task=allScheduled.find(item=>item.schedule_id===button.dataset.scheduleEdit);if(task?.enabled&&!button.dataset.calendarDirectEdit&&!window.confirm('该计划已启用，修改只会影响下一次调度，当前运行任务不受影响。是否继续？'))return;const data=await api(`/api/uic/scheduled-tasks/${button.dataset.scheduleEdit}/edit-intent`);const context={intent:data.intent||data,uic_id:data.uic_id||task?.uic_id,institution_id:data.institution_id||task?.institution_id,module_code:data.module_code||task?.module_code,module_codes:data.module_codes||task?.module_codes||[],schedule_kind:data.schedule?.kind||data.schedule_kind||task?.schedule_kind,max_runs:data.schedule?.max_runs??data.max_runs??task?.max_runs,interval_minutes:data.schedule?.interval_minutes??data.interval_minutes??task?.interval_minutes,interval_hours:data.schedule?.interval_hours??data.interval_hours,interval_days:data.schedule?.interval_days??data.interval_days,cron_expression:data.schedule?.cron_expression||data.cron_expression||task?.cron_expression,first_start_at:data.schedule?.first_start_at||data.first_start_at||task?.first_start_at};const resolution=window.UICTaskModuleContext.resolveScheduleEditModule(context),scheduleEditModule=resolution.moduleCode;if(resolution.blockedReason||!scheduleEditModule||!taskModuleContext.select(scheduleEditModule)){scheduleEditActionRecovery=resolution.blockedReason==='multiple_modules'?'该定时任务包含多个服务模块，不能在单模块编辑器中修改。':scheduleEditModule?'定时任务所属服务模块当前不可见。':'定时任务编辑数据缺少服务模块。';toast(scheduleEditActionRecovery,true);await queueTaskRender({reuseData:true});return;}scheduleEditActionRecovery='';const normalized=window.UICTaskPage.normalizeScheduleEditContext(context,orgs);sessionStorage.setItem(window.UICTaskPage.scheduleEditKey(scheduleEditModule),JSON.stringify(normalized));await queueTaskRender({reuseData:true});});
  root.querySelectorAll('[data-schedule-delete]').forEach(button=>button.onclick=async()=>{const task=allScheduled.find(item=>item.schedule_id===button.dataset.scheduleDelete);if(!window.confirm('确定删除此定时任务吗？历史运行记录和审计日志将保留。'))return;await api(`/api/uic/scheduled-tasks/${button.dataset.scheduleDelete}`,{method:'DELETE',body:{expected_version:task.row_version}});toast('定时任务已删除，历史记录已保留');await queueTaskRender();});
  if(pendingCalendarScheduleId){
    const detailButton=Array.from(root.querySelectorAll('[data-schedule-detail]')).find(button=>button.dataset.scheduleDetail===pendingCalendarScheduleId);
    const editRequested=pendingCalendarEditScheduleId===pendingCalendarScheduleId;
    pendingCalendarScheduleId='';
    pendingCalendarEditScheduleId='';
    if(detailButton){const row=detailButton.closest('tr');row?.classList.add('calendar-task-target-row');const editButton=row?.querySelector('[data-schedule-edit]:not(:disabled)');if(editRequested){if(editButton){editButton.dataset.calendarDirectEdit='1';editButton.click();}else toast('当前账号无权编辑该任务',true);}else (editButton||detailButton).focus();}
    else if(editRequested)toast('未找到要编辑的定时任务，请在任务中心搜索',true);
  }
}

async function loadTaskHistory({renderGeneration,pageGeneration,isScheduled,historyPromise,renderRealtime,renderScheduled,historyRoot,isCurrent}) {
  const isStale=()=>isCurrent?!isCurrent():renderGeneration!==taskRenderGeneration||pageGeneration!==pageRenderGeneration||state.page!=='tasks';
  try {
    if(isScheduled){const data=await historyPromise;if(isStale())return {status:'cancelled'};renderScheduled(data.scheduledData||{scheduled_tasks:[]});}
    else {const data=await historyPromise;if(isStale())return {status:'cancelled'};renderRealtime(data.tasksData||{tasks:[],pagination:{page:1,pages:1,total:0,page_size:10}});historyRoot.querySelectorAll('[data-task-history-controls] input,[data-task-history-controls] select,[data-task-history-controls] button,[data-task-history-control]').forEach(control=>{control.disabled=false;});}
    return {status:'applied',isCurrent:()=>!isStale()};
  } catch(error) {
    if(isStale()||error?.name==='AbortError')return {status:'cancelled'};
    const rows=historyRoot.querySelector(isScheduled?'#scheduledTaskRows':'#taskRecordRows');
    if(rows){rows.innerHTML=`<tr><td colspan="${isScheduled?9:10}" class="empty">任务记录加载失败：${escapeHtml(error.message)} <button class="button secondary small" type="button" data-retry-task-history>重试</button></td></tr>`;rows.querySelector('[data-retry-task-history]').onclick=()=>{if(!isStale())return renderPage('tasks');};}
    return {status:'error',isCurrent:()=>!isStale()};
  }
}

function renderTaskLoadingShell({errorMessage='',host}={}) {
  const content=host||document.querySelector('#content');
  if(!content)return;
  const status=errorMessage
    ? `<div class="task-mode-warning">任务配置加载失败：${escapeHtml(errorMessage)} <button class="button secondary small" type="button" data-retry-task-reference>重试加载</button></div>`
    : '<div class="boot" data-task-reference-loading><span class="spinner"></span><span>正在加载机构与任务配置…</span></div>';
  content.innerHTML=`<div data-task-loading-shell>
    <section class="panel">
      <div class="panel-head task-editor-heading"><h2>创建任务</h2><div class="task-editor-heading-controls"><label class="field task-module-select"><span>服务模块</span><select id="taskModuleSelect" class="select" disabled><option>加载中…</option></select></label></div></div>
      <div class="panel-body">${status}</div>
    </section></div>`;
  const retry=content.querySelector('[data-retry-task-reference]');
  if(retry)retry.onclick=()=>{retry.disabled=true;void queueTaskRender();};
}

function updateTaskCenterSummary(data={}) {
  const host=document.querySelector('#taskMonitorSummary');if(!host)return;
  const filter=state.taskTab==='realtime'?taskRecordState:scheduledTaskState;
  host.innerHTML=window.UICTaskCenter.summary(data.task_center_counts||{},escapeHtml);
  host.querySelectorAll('[data-task-quick]').forEach(button=>button.onclick=()=>{filter.quick_view=button.dataset.taskQuick;filter.page=1;filter.recovery='unresolved';state.taskCenterTab=filter.quick_view==='error'?'exceptions':'list';void queueTaskRender({reuseData:true});});
}

let taskCenterRefreshController = null;
let taskStatisticsController = null;

function disposeTaskStatistics(){
  taskStatisticsController?.dispose();
  taskStatisticsController=null;
}
let taskCenterNextAction = 'enter';
async function mountOptimizedTaskCenter({body,content,active,isScheduled,orgs,definitionData,taskModuleContext,initialList,listController,unified=false,statsInterval=1000}) {
  const kind=unified?'unified':isScheduled?'scheduled':'realtime';
  const filter=unified?unifiedTaskState:isScheduled?scheduledTaskState:taskRecordState;
  const rowId=isScheduled?'scheduledTaskRows':'taskRecordRows', pagerId=isScheduled?'scheduledTaskPager':'taskRecordPager';
  const details=new Map(), detailHost=document.createElement('div');detailHost.className='task-center-independent-detail';body.appendChild(detailHost);
  const status=document.createElement('p');status.className='hint';status.setAttribute('role','status');body.prepend(status);
  let lastSuccessAt='',lastStatsSuccessAt='',lastStatsData=null,selectedDetail=null,manualPhase='idle';
  const showStatus=(message='',failed=false)=>{status.textContent=failed&&lastSuccessAt?`${message} 上次成功：${lastSuccessAt}`:message;status.classList.toggle('task-mode-warning',failed);};
  const label=unified?'任务':isScheduled?'定时任务':'实时任务';
  let controller;
  const batch = unified ? {
    selected:new Map(), rows:new Map(), scope:null, busy:false,
    all:body.querySelector('[data-task-batch-all]'),
    statuses:[true,false].map(enabled=>({enabled,button:body.querySelector(enabled?'[data-task-batch-enable]':'[data-task-batch-disable]')})),
    remove:body.querySelector('[data-task-batch-delete]'),
    clear:body.querySelector('[data-task-batch-clear]'),
    result:body.querySelector('[data-task-batch-result]'),
  } : null;
  const batchKey=entry=>entry.kind+':'+entry.id;
  const paintBatch=()=>{
    if(!batch)return;
    const current=body.querySelectorAll('[data-task-batch-row]');
    let checked=0;
    for(const checkbox of current){
      checkbox.checked=batch.selected.has(checkbox.dataset.taskBatchRow);
      checkbox.disabled=batch.busy||!batch.rows.has(checkbox.dataset.taskBatchRow);
      checked+=Number(checkbox.checked);
    }
    batch.all.checked=current.length>0&&checked===current.length;
    batch.all.indeterminate=checked>0&&checked<current.length;
    batch.all.disabled=batch.busy||!batch.rows.size;
    batch.remove.disabled=batch.busy||!batch.selected.size;
    batch.remove.textContent=batch.busy==='delete'?'正在删除…':'批量删除（'+batch.selected.size+'）';
    for(const {button,enabled} of batch.statuses){
      const action=enabled?'启用':'停用';
      const count=window.UICTaskCenter.taskStatusCandidates([...batch.selected.values()],enabled).length;
      button.disabled=Boolean(batch.busy)||!count;
      button.textContent=batch.busy===action?'正在'+action+'…':'批量'+action+'（'+count+'）';
    }
    batch.clear.disabled=batch.busy||!batch.selected.size;
  };
  const syncBatchScope=()=>{
    if(!batch)return;
    const scope=JSON.stringify(controller.snapshot().filters);
    if(scope===batch.scope)return;
    batch.scope=scope;
    batch.result.textContent='';
    batch.rows.clear();
    batch.selected.clear();
    paintBatch();
  };
  const changeTaskFilters=()=>{
    syncBatchScope();
    return controller.change('filter');
  };
  const bindBatch=items=>{
    if(!batch)return;
    syncBatchScope();
    const candidates=items.map(item=>window.UICTaskCenter.taskDeleteCandidate(item,state.user?.is_superadmin)).filter(Boolean);
    batch.rows=new Map(candidates.map(entry=>[batchKey(entry),entry]));
    const select=(key,checked)=>{
      if(!checked)batch.selected.delete(key);
      else if(!batch.selected.has(key))batch.selected.set(key,batch.rows.get(key));
    };
    for(const checkbox of body.querySelectorAll('[data-task-batch-row]')){
      checkbox.onchange=()=>{
        if(batch.busy||!batch.rows.has(checkbox.dataset.taskBatchRow))return;
        select(checkbox.dataset.taskBatchRow,checkbox.checked);
        paintBatch();
      };
    }
    batch.all.onchange=()=>{
      if(batch.busy)return;
      for(const key of batch.rows.keys())select(key,batch.all.checked);
      paintBatch();
    };
    batch.clear.onclick=()=>{batch.selected.clear();paintBatch();};
    for(const {button,enabled} of batch.statuses)button.onclick=async()=>{
      syncBatchScope();
      const ui=window.UICTaskCenter;
      const entries=ui.taskStatusCandidates([...batch.selected.values()],enabled);
      if(batch.busy||!entries.length||!window.confirm(ui.taskStatusConfirmation(entries,enabled)))return;
      const session=sessionIdentity.capture();
      const sameAccount=()=>sessionIdentity.matches(session,state.token);
      batch.busy=enabled?'启用':'停用';
      batch.result.textContent='';
      paintBatch();
      try{
        const result=await ui.changeTaskBatchStatus(entries,enabled,{api,isCurrent:sameAccount});
        if(!sameAccount())return;
        batch.selected.clear();
        const message=ui.taskStatusResult(result,enabled);
        toast(message.split('\n')[0],result.failed.length>0);
        if(active()){
          batch.result.textContent=message;
          await controller.refreshAfterMutation();
        }
      }finally{
        batch.busy=false;
        if(active())paintBatch();
      }
    };
    batch.remove.onclick=async()=>{
      syncBatchScope();
      if(batch.busy||!batch.selected.size)return;
      const entries=[...batch.selected.values()];
      const session=sessionIdentity.capture();
      const sameAccount=()=>sessionIdentity.matches(session,state.token);
      if(!window.confirm(window.UICTaskCenter.taskDeleteConfirmation(entries)))return;
      batch.busy='delete';
      batch.result.textContent='';
      paintBatch();
      try {
        const {deleted,failed}=await window.UICTaskCenter.deleteTaskBatch(entries,{api,isCurrent:sameAccount});
        if(!sameAccount())return;
        for(const entry of entries)batch.selected.delete(batchKey(entry));
        const result='已删除 '+deleted.length+' 项，失败 '+failed.length+' 项。';
        if(active()){
          batch.result.textContent=result+failed.map(item=>'\n'+item.entry.label+' '+item.message).join('');
          await controller.refreshAfterMutation();
        }
        toast(result,failed.length>0);
      } finally {
        batch.busy=false;
        if(active())paintBatch();
      }
    };
    paintBatch();
  };
  const pager=source=>{
    const box=body.querySelector('#'+pagerId);if(!box)return;
    const restore=window.UICTaskCenterRefresh.preserveDom(box);
    const oldPages=Number(box.querySelector('[data-page-jump]')?.dataset.pages)||1;
    const page=Number(filter.page)||1,known=source&&source.total!=null;
    const pages=known?Math.max(1,Number(source.pages)||1):null;
    const more=known?page<pages:Boolean(source?.has_more);
    box.innerHTML=`<span>${known?`共 ${Number(source.total)} 条，第 ${page} / ${pages} 页`:`总数计算中 · 第 ${page} 页`}</span><div class="button-row"><button class="button secondary small" type="button" data-task-center-prev ${page<=1?'disabled':''}>上一页</button><button class="button secondary small" type="button" data-task-center-next ${more?'':'disabled'}>下一页</button>${window.UICConfigPagination.renderJump({page,pages:pages||Math.max(page,oldPages),label})}</div>`;
    const navigate=(number,action)=>{if(!active()||!known)return;filter.page=number;controller.change(action);};
    box.querySelector('[data-task-center-prev]').onclick=()=>navigate(page-1,'page_prev');
    box.querySelector('[data-task-center-next]').onclick=()=>navigate(page+1,'page_next');
    window.UICConfigPagination.bindJump(box,{onJump:(number,event)=>navigate(number,event?.type==='keydown'?'page_jump_enter':'page_jump_click'),onError:error=>toast(error.message,true)});
    if(!known){const jump=box.querySelector('[data-page-jump-button]');if(jump)jump.disabled=true;}
    restore();
  };
  const detailKey=(id,plan)=>(plan?'scheduled':'realtime')+':'+id;
  const detailMarkup=(item,plan)=>{
    if(!item)return '<div class="empty">正在加载基础信息…</div>';
    if(!plan)return renderTaskBasicInfo(item);
    const org=window.UICTaskPage.resolveTaskOrganization(item,orgs);
    const ui=window.UICTaskCenter;
    return ui.scheduleBasic(item,escapeHtml,{institutionName:org.label,moduleText:ui.moduleText(item,definitionData.modules),frequencyInList:true})+ui.auditDetail(item,escapeHtml);
  };
  const runsMarkup=data=>{
    const p=data.pagination||{};
    return `<h5>运行记录</h5><p class="hint">按轮次查看实际采集范围、执行结果与推进情况 · 北京时间</p>${window.UICTaskCenter.runHistoryMarkup(data.runs||[])}${window.UICConfigPagination.renderPager(p)}`;
  };
  const showDetail=entry=>{
    if(!active())return;
    const id=entry.id,isScheduled=entry.plan,selector=isScheduled?'data-schedule-detail-row':'data-task-detail-row';
    const row=body.querySelector(`[${selector}="${CSS.escape(String(id))}"]`);
    const target=row?.querySelector('td')||detailHost;
    if(row)row.hidden=!entry.open;
    if(entry.button)entry.button.textContent=entry.open?'收起':'详情';
    if(!entry.open||selectedDetail!==entry)return;
    const restore=window.UICTaskCenterRefresh.preserveDom(target);
    if(target.querySelector('.shared-platform-fold'))entry.openPlatforms=[...target.querySelectorAll('.shared-platform-fold[open]')].map(node=>node.dataset.sharedPlatform);
    if(row)detailHost.innerHTML='';
    const failure=part=>`<div class="task-mode-warning" role="alert">${part==='base'?'基础信息':'具体参数'}读取失败：${escapeHtml(entry[part+'Error'])} <button class="button secondary small" type="button" data-detail-read-retry="${part}">重新读取</button></div>`;
    const config=isScheduled?(entry.configError?failure('config'):entry.config?window.UICScheduledTaskDetail.renderScheduledTaskConfigurationDetail(entry.config.configuration_detail||entry.config,escapeHtml):'<div class="empty">正在加载具体参数…</div>'):'';
    const basic=entry.baseError?failure('base'):detailMarkup(!isScheduled&&entry.config?{...entry.base,...(entry.config.configuration_detail||entry.config)}:entry.base,isScheduled);
    target.innerHTML=`<div data-detail-identity="${escapeHtml(detailKey(id,isScheduled))}" class="task-detail-card scheduled-task-detail-scroll task-center-detail">${basic}<div class="task-center-configuration">${config}</div>${isScheduled?`<details class="task-center-fold" data-detail-runs-fold ${entry.runsOpen?'open':''}><summary>运行记录</summary><div data-detail-runs>${entry.runs?runsMarkup(entry.runs):'展开后加载运行记录'}</div></details>`:''}</div>`;
    target.querySelectorAll('[data-detail-read-retry]').forEach(button=>button.onclick=()=>{const part=button.dataset.detailReadRetry,basePath=`/api/uic/${isScheduled?'scheduled-tasks':'realtime/tasks'}/${encodeURIComponent(entry.id)}`;void loadDetailPart(entry,part,basePath+(part==='base'?'?view=base':'/configuration-detail'));});
    if(isScheduled){
      if(entry.config){window.UICSharedConfiguration.bindScheduled(target,entry.config.configuration_detail||entry.config,{api,toast});target.querySelectorAll('.shared-platform-fold').forEach(node=>node.open=(entry.openPlatforms||[]).includes(node.dataset.sharedPlatform));}
      const fold=target.querySelector('[data-detail-runs-fold]');fold.ontoggle=()=>{entry.runsOpen=fold.open;if(fold.open&&!entry.runs)void loadRuns(entry,1);};
      window.UICConfigPagination.bindPager(target.querySelector('[data-detail-runs]'),number=>loadRuns(entry,number));
      window.UICTaskCenter.bindQueryHistory(target,entry.id,api);
    }
    target.querySelectorAll('[data-copy-value]').forEach(copy=>copy.onclick=async()=>{try{await navigator.clipboard.writeText(copy.dataset.copyValue);toast('执行标识已复制');}catch(_){toast('复制失败，请手动复制',true);}});
    body.querySelectorAll(isScheduled?'[data-schedule-detail]':'[data-task-detail]').forEach(button=>{if(String(isScheduled?button.dataset.scheduleDetail:button.dataset.taskDetail)===String(id))button.textContent='收起';});
    restore();
  };
  const loadRuns=async(entry,page)=>{
    if(!active()||page<1)return;
    const version=++entry.runsGeneration,trace=controller.trace('runs','runs');
    try{const data=await api(`/api/uic/scheduled-tasks/${encodeURIComponent(entry.id)}/runs?page=${page}&page_size=20`,trace.options);trace.end(data);if(!active()||!entry.open||selectedDetail!==entry||version!==entry.runsGeneration){trace('stale');return;}entry.runs=data;showDetail(entry);trace('rows_applied');trace('controls_ready');requestAnimationFrame(()=>requestAnimationFrame(()=>trace(active()&&entry.open&&selectedDetail===entry&&version===entry.runsGeneration?'rendered':'stale')));}
    catch(error){if(active())toast(error.message,true);}
  };
  const loadDetailPart=(entry,part,path)=>{
    if(entry[part]||entry[part+'Flight'])return entry[part+'Flight'];
    const trace=controller.trace('detail','detail'),epoch=window.UICSharedConfiguration.generation();
    entry[part+'Error']='';showDetail(entry);
    const current=()=>active()&&entry.open&&selectedDetail===entry&&(part!=='config'||epoch===window.UICSharedConfiguration.generation());
    const request=api(path,trace.options).then(data=>{
      trace.end(data);if(!current()){trace('stale');return;}
      entry[part]=part==='base'?(data.scheduled_task||data.task||data):data;showDetail(entry);trace('rows_applied');trace('controls_ready');
      requestAnimationFrame(()=>requestAnimationFrame(()=>trace(current()?'rendered':'stale')));
    }).catch(error=>{if(current()){entry[part+'Error']=error.message;showDetail(entry);return {refresh_error:error.message};}}).finally(()=>{if(entry[part+'Flight']===request)entry[part+'Flight']=null;});
    entry[part+'Flight']=request;return request;
  };
  const bindDetail=()=>{
    const selector=unified?'[data-schedule-detail],[data-task-detail]':isScheduled?'[data-schedule-detail]':'[data-task-detail]';
    body.querySelectorAll(selector).forEach(button=>{
      const plan=Boolean(button.dataset.scheduleDetail),id=plan?button.dataset.scheduleDetail:button.dataset.taskDetail,key=detailKey(id,plan);
      const previous=details.get(key);if(previous)previous.button=button;
      button.onclick=async()=>{
      let entry=details.get(key);if(!entry){entry={id,plan,button,open:false,base:null,config:null,runs:null,runsGeneration:0,runsOpen:false};details.set(key,entry);}
      for(const other of details.values())if(other!==entry){other.open=false;showDetail(other);}
      entry.open=!entry.open;selectedDetail=entry.open?entry:null;if(!entry.open)detailHost.innerHTML='';button.textContent=entry.open?'收起':'详情';showDetail(entry);
      if(!entry.open)return;
      const basePath=plan?`/api/uic/scheduled-tasks/${encodeURIComponent(id)}`:`/api/uic/realtime/tasks/${encodeURIComponent(id)}`;
      loadDetailPart(entry,'base',basePath+'?view=base');loadDetailPart(entry,'config',basePath+'/configuration-detail');
      };
    });
    for(const entry of details.values())if(entry.open)showDetail(entry);
  };
  window.UICSharedConfiguration.subscribe('modern-scheduled-details',async()=>{
    if(!active()||(!isScheduled&&!unified))return;
    for(const entry of details.values())if(entry.plan){entry.config=null;entry.configFlight=null;}
    const entry=selectedDetail;if(!entry?.open||!entry.plan)return;
    entry.configError='';showDetail(entry);
    return loadDetailPart(entry,'config',`/api/uic/scheduled-tasks/${encodeURIComponent(entry.id)}/configuration-detail`);
  });
  const paintManualButton=()=>{
    const button=body.querySelector(isScheduled?'#refreshScheduledTasks':'#refreshTaskList');
    if(button){const busy=manualPhase==='loading';button.disabled=busy;button.textContent=busy?'刷新中…':'刷新列表';button.setAttribute('aria-busy',String(busy));}
  };
  const bindControls=()=>{
    window.UICTaskCenter.bindFilters(body,kind,filter,changeTaskFilters);
    pager(controller.lastCount||controller.lastRows?.pagination);
    bindDetail();
    const refresh=body.querySelector(isScheduled?'#refreshScheduledTasks':'#refreshTasks');
    if(refresh){refresh.textContent=isScheduled?'刷新列表':'同步远端状态';if(isScheduled)refresh.onclick=()=>controller.manual();}
    if(unified)bindTaskStatusRefresh(body,()=>controller.load('refresh_manual'),active,{mixed:true,onRequested:()=>controller.remoteSync(),scope:()=>controller.syncScope(),follow:true});
    else if(isScheduled)bindTaskStatusRefresh(body,()=>controller.load('refresh_manual'),active,{scheduled:true,onRequested:()=>controller.remoteSync(),scope:()=>controller.syncScope(),follow:true});
    if(!isScheduled){
      let manual=body.querySelector('#refreshTaskList');
      if(!manual){manual=document.createElement('button');manual.id='refreshTaskList';manual.type='button';manual.className='button secondary small';manual.textContent='刷新列表';refresh?.after(manual);}
      manual.onclick=()=>listController.refreshTaskRecords({force:true,action:'refresh_manual'});
      bindTaskStatusRefresh(body,()=>listController.refreshTaskRecords({force:true}),active,{onRequested:()=>controller.remoteSync(),scope:()=>controller.syncScope(),follow:true});
    }
    paintManualButton();
  };
  const paintStats=(data,error=false)=>{
    const host=content.querySelector('#taskMonitorSummary');
    const view=window.UICTaskCenter.statisticsStatus(data,{lastSuccessAt:lastStatsSuccessAt,failed:error,formatTime});
    if(!host.querySelector('[data-task-stats-freshness]'))host.innerHTML='<div class="task-stats-meta"><p class="hint" role="status" data-task-stats-freshness></p><details class="task-stats-details"><summary>同步详情</summary><p class="hint" data-task-stats-details></p></details></div><div data-task-stats-cards></div>';
    const message=host.querySelector('[data-task-stats-freshness]');
    message.textContent=view.message;message.classList.toggle('task-mode-warning',view.warning);
    host.querySelector('[data-task-stats-details]').textContent=view.details;
    const cards=host.querySelector('[data-task-stats-cards]'),markup=window.UICTaskCenter.summary(data||{},escapeHtml);
    if(cards.innerHTML!==markup){
      const restore=window.UICTaskCenterRefresh.preserveDom(cards);cards.innerHTML=markup;restore();
      cards.querySelectorAll('[data-task-quick]').forEach(button=>button.onclick=()=>{filter.quick_view=button.dataset.taskQuick;filter.page=1;filter.recovery='unresolved';state.taskCenterTab=filter.quick_view==='error'?'exceptions':'list';window.UICTaskCenter.syncRecovery(body,kind,filter,()=>controller.change('filter'));if(unified)paintUnifiedView(content);changeTaskFilters();});
    }
  };
  controller=window.UICTaskCenterRefresh.create({kind,state:filter,api,account:()=>sessionIdentity.capture().epoch,active,
    initialList,statsInterval,navigationId:window.UICPerformance?.currentNavigationId?.()||'',
    telemetry:row=>window.UICPerformance?.taskCenter?.(row),
    onManualState:phase=>{
      manualPhase=phase;if(!active())return;paintManualButton();
      if(phase==='loading')showStatus('正在刷新列表…');
      else if(phase==='applied'){showStatus('列表已刷新 · 最近刷新 '+lastSuccessAt);toast('列表已刷新');}
      else if(phase==='error')toast('列表刷新失败，已保留原列表',true);
      else if(phase==='cancelled')showStatus(lastSuccessAt?'上次列表更新：'+lastSuccessAt:'');
    },
    onRows:data=>{const restore=window.UICTaskCenterRefresh.preserveDom(body);
      const items=data.items||[], plans=unified?items.filter(item=>item.kind==='scheduled'):data.scheduled_tasks||[];
      if(isScheduled)for(const task of plans){
        if(task.institution_id&&task.institution_name){
          const row=orgs.find(item=>String(item.institution_id)===String(task.institution_id));
          if(row)row.org_name=task.institution_name;
          else orgs.push({institution_id:task.institution_id,org_name:task.institution_name});
        }
      }
      if(unified){
        renderScheduledTaskHistory(body,{scheduled_tasks:plans,pagination:data.pagination},orgs,definitionData,taskModuleContext,{optimized:true,mixedItems:items});
        if(filter.task_kind==='scheduled'||filter.execution_history)body.querySelector('#taskSubmissionList').hidden=true;
        else listController?.renderSubmissions?.(data.submissions||[],data.submission_pagination);
        listController?.bindTaskRecordActions();
        bindBatch(items);
      }
      if(!unified&&isScheduled)renderScheduledTaskHistory(body,data,orgs,definitionData,taskModuleContext,{optimized:true});
      else if(!unified){body.querySelector('#taskRecordRows').innerHTML=renderTaskRecordRows(data.tasks||[]);listController?.renderSubmissions?.(data.submissions||[],data.submission_pagination);listController?.bindTaskRecordActions();}
      lastSuccessAt=new Date().toLocaleTimeString('zh-CN');showStatus(`上次列表更新：${lastSuccessAt}`);bindControls();restore();
    },
    onCount:data=>pager(data),
    onStats:data=>{lastStatsSuccessAt=new Date().toLocaleTimeString('zh-CN');lastStatsData=data;paintStats(data);},
    onStatsScope:()=>{lastStatsSuccessAt='';lastStatsData=null;paintStats(null);},
    onError:(part,error)=>{if(part==='stats'){paintStats(lastStatsData,true);return;}showStatus(`${part==='list'?'列表':part==='stats'?'统计':'总数'}更新失败，保留上次结果。`,true);if(part==='list'||part==='count'){if(part==='list'&&!controller.lastRows){const rows=body.querySelector('#'+rowId);if(rows)rows.innerHTML=`<tr><td colspan="${isScheduled?10:9}" class="empty">任务列表加载失败，可重试。</td></tr>`;}const retry=document.createElement('button');retry.type='button';retry.className='button secondary small';retry.textContent='重试';retry.onclick=()=>controller.manual();status.appendChild(retry);}}
  });
  taskCenterRefreshController=controller;
  const visibility=()=>{if(document.hidden)controller.pause();else controller.resume();};
  document.addEventListener('visibilitychange',visibility);
  const originalDispose=controller.dispose;controller.dispose=()=>{document.removeEventListener('visibilitychange',visibility);originalDispose();listController?.dispose?.();};
  const initialAction=taskCenterNextAction;taskCenterNextAction='enter';
  controller.start(initialAction);
  await controller.load(initialAction);
  return {status:active()?'applied':'cancelled',isCurrent:active};
}

function activeTaskCenterCapability(value){return !value?.read_enabled||(value.summary_ready&&value.stats_enabled&&value.base_details&&value.configuration_details&&value.run_pagination);}


function paintUnifiedView(content){
  const view=['exceptions','statistics'].includes(state.taskCenterTab)?state.taskCenterTab:'list';
  content.querySelectorAll('[data-unified-view]').forEach(button=>{
    const selected=button.dataset.unifiedView===view;
    button.classList.toggle('active',selected);
    button.setAttribute('aria-pressed',String(selected));
  });
}

function taskCenterViews(canViewExceptions){
  return `<div class="task-center-tabs layout-center-tabs" role="group" aria-label="任务中心视图">
    <button class="tab" type="button" data-unified-view="list">任务列表</button>
    ${canViewExceptions?'<button class="tab" type="button" data-unified-view="exceptions">异常记录</button>':''}
    <button class="tab" type="button" data-unified-view="statistics">任务统计</button></div>`;
}

function openTaskStatistics(){
  state.taskCenterTab='statistics';
  window.history.pushState({page:'tasks'},'','#tasks/statistics');
  return queueTaskRender({reuseData:true});
}

function renderTaskStatisticsView(content, isActive){
  content.innerHTML=`<div class="task-center-page">${pageTitle('任务中心','查看任务记录与运行情况，按需创建或编辑任务。','<button id="createTask" class="button" type="button">＋ 创建任务</button>')}
    ${taskCenterViews(can('monitor.read'))}<div id="taskCollectionStatistics"></div></div>`;
  content.querySelector('#createTask').onclick=event=>openTaskEditor(event.currentTarget);
  for(const el of content.querySelectorAll('[data-unified-view]:not([data-unified-view="statistics"])')){
    el.onclick=()=>{
      state.taskCenterTab=el.dataset.unifiedView;
      window.history.pushState({page:'tasks'},'',state.taskCenterTab==='exceptions'?'#tasks/exceptions':'#tasks');
      void queueTaskRender({reuseData:true});
    };
  }
  paintUnifiedView(content);
  const root=content.querySelector('#taskCollectionStatistics');
  taskStatisticsController=window.UICTaskStatistics.mount(root,{api,escape:escapeHtml,isActive});
  markPageInteractive('tasks');
  return {status:'success',isCurrent:isActive};
}

async function renderUnifiedTaskCenter({content,renderGeneration,pageGeneration,token,readEnabled}){
  const filter=unifiedTaskState,ui=window.UICTaskCenter;
  const canViewExceptions=can('monitor.read'),exceptions=canViewExceptions&&state.taskCenterTab==='exceptions';
  if(exceptions){filter.quick_view='error';filter.more_open=true;}
  else if(filter.quick_view==='error')filter.quick_view='all';
  content.innerHTML=`<div class="task-center-page">${pageTitle('任务中心','查看任务记录与运行情况，按需创建或编辑任务。','<button id="createTask" class="button" type="button">＋ 创建任务</button>')}
    <div id="taskMonitorSummary"></div>
    ${taskCenterViews(canViewExceptions)}
    <div id="taskListBody"><div class="boot"><span class="spinner"></span><span>正在加载任务列表…</span></div></div></div>`;
  const body=content.querySelector('#taskListBody');
  const active=()=>renderGeneration===taskListRenderGeneration&&pageGeneration===pageRenderGeneration&&
    state.page==='tasks'&&token===state.token&&document.querySelector('#content')===content&&content.querySelector('#taskListBody')===body;
  const create=content.querySelector('#createTask');
  create.onclick=event=>openTaskEditor(event.currentTarget);
  content.querySelector('[data-unified-view="statistics"]').onclick=()=>{if(active())void openTaskStatistics();};
  paintUnifiedView(content);
  markPageInteractive('tasks');
  const initialList=window.UICTaskCenterRefresh.prefetch({kind:'unified',state:filter,api,account:()=>sessionIdentity.capture().epoch,
    action:taskCenterNextAction,navigationId:window.UICPerformance?.currentNavigationId?.()||'',telemetry:row=>window.UICPerformance?.taskCenter?.(row)});
  // Definition loading and the list request run independently.
  initialList.promise.catch(()=>{});
  try{
    const definitionData=await cachedApi('service-definitions','/api/uic/service-definitions',120000);
    if(!active())return {status:'cancelled'};
    const modules=definitionData.modules||[];
    const taskModuleContext=window.UICTaskModuleContext.createTaskModuleContext({user:state.user||{},modules,storage:window.localStorage});
    body.innerHTML=`<section class="panel"><div class="panel-head"><h2>任务列表</h2><div class="button-row"><button id="refreshTasks" class="button secondary small" type="button">同步远端状态</button><button id="refreshScheduledTasks" class="button secondary small" type="button">刷新列表</button></div></div>
      ${ui.filters('unified',filter,modules,escapeHtml)}
      <div class="panel-body task-batch-actions"><div class="button-row"><button type="button" class="button secondary small" data-task-batch-enable disabled>批量启用（0）</button><button type="button" class="button secondary small" data-task-batch-disable disabled>批量停用（0）</button><button type="button" class="button danger small" data-task-batch-delete disabled>批量删除（0）</button><button type="button" class="button secondary small" data-task-batch-clear disabled>清除勾选</button></div><div class="hint task-batch-result" role="status" data-task-batch-result></div></div>
      <div class="table-wrap task-record-table"><table class="table task-center-table task-center-scheduled-table task-batch-table"><thead><tr><th><input type="checkbox" class="task-batch-checkbox" data-task-batch-all aria-label="全选本页可操作任务" disabled>机构 ID</th><th>机构</th><th>所属模块</th><th>涉及平台</th><th>采集状态</th><th>审核状态</th><th>频率</th><th>创建时间</th><th>下次执行时间</th><th>操作</th></tr></thead><tbody id="scheduledTaskRows"><tr><td colspan="10" class="empty">正在加载任务记录…</td></tr></tbody></table></div><div id="scheduledTaskPager" class="record-pager"></div></section>
      <section id="taskSubmissionList" class="panel" hidden aria-live="polite"></section>`;
    const listController=window.UICTaskPage.initializeTaskHistory({document:body,api,toast,taskRecordState:filter,
      renderTaskBasicInfo,isActive:active,owner:state.user?.user_id,moduleCode:taskModuleContext.activeModuleCode,filterMode:'unified',
      optimizedRefresh:({action='filter'}={})=>action==='refresh_manual'?taskCenterRefreshController?.manual():taskCenterRefreshController?.change(action)});
    content.querySelectorAll('[data-unified-view]:not([data-unified-view="statistics"])').forEach(button=>button.onclick=()=>{
      if(!active())return;
      state.taskCenterTab=button.dataset.unifiedView;
      const error=state.taskCenterTab==='exceptions';
      Object.assign(filter,{page:1,quick_view:error?'error':'all',recovery:'unresolved'});
      paintUnifiedView(content);
      ui.syncRecovery(body,'unified',filter,()=>taskCenterRefreshController?.change('filter'));
      if(window.location)window.history.pushState({page:'tasks'},'',error?'#tasks/exceptions':'#tasks');
      void taskCenterRefreshController?.change('filter');
    });
    const mounted=mountOptimizedTaskCenter({body,content,active,isScheduled:true,orgs:[],definitionData,taskModuleContext,initialList,listController,unified:true,statsInterval:readEnabled?1000:60000});
    if(taskEditorNavigationPending(taskModuleContext.activeModuleCode))void openTaskEditor(create);
    return await mounted;
  }catch(error){
    if(!active()||error?.name==='AbortError')return {status:'cancelled'};
    body.innerHTML=`<div class="empty">任务列表加载失败：${escapeHtml(error.message)} <button class="button secondary small" type="button" data-unified-retry>重试</button></div>`;
    body.querySelector('[data-unified-retry]').onclick=()=>active()&&renderPage('tasks');
    return {status:'error',isCurrent:active};
  }
}

async function renderTasks() {
  if(taskEditorOpen)return renderTaskEditor(arguments[0]||{});
  taskCenterRefreshController?.dispose();taskCenterRefreshController=null;
  disposeTaskStatistics();
  const renderGeneration=++taskListRenderGeneration,pageGeneration=pageRenderGeneration,token=state.token;
  const isScheduled=state.taskTab!=='realtime',exceptions=state.taskCenterTab==='exceptions'&&can('monitor.read');
  setCrumb('任务中心');
  const content=document.querySelector('#content');
  if(state.taskCenterTab==='statistics')return renderTaskStatisticsView(content,()=>renderGeneration===taskListRenderGeneration&&
    pageGeneration===pageRenderGeneration&&state.page==='tasks'&&token===state.token);
  let taskCenterCapabilities=null;try{taskCenterCapabilities=await api('/api/uic/task-center/capabilities');}catch(_){}
  if(renderGeneration!==taskListRenderGeneration||pageGeneration!==pageRenderGeneration||state.page!=='tasks')return {status:'cancelled'};
  if(!activeTaskCenterCapability(taskCenterCapabilities)){content.innerHTML='<div class="task-mode-warning">任务中心摘要尚未就绪，请稍后重试。</div>';return {status:'error'};}
  if(taskCenterCapabilities?.unified_list)return renderUnifiedTaskCenter({content,renderGeneration,pageGeneration,token,readEnabled:taskCenterCapabilities.read_enabled});
  const optimized=Boolean(taskCenterCapabilities?.read_enabled&&taskCenterCapabilities?.stats_enabled&&taskCenterCapabilities?.summary_ready);
  content.innerHTML=`<div class="task-center-page">${pageTitle('任务中心','查看任务记录与运行情况，按需创建或编辑任务。','<button id="createTask" class="button" type="button">＋ 创建任务</button>')}<div id="taskMonitorSummary"></div><div class="task-center-tabs layout-center-tabs" role="tablist"><button class="tab ${!exceptions&&!isScheduled?'active':''}" type="button" data-task-mode="realtime">实时任务</button><button class="tab ${!exceptions&&isScheduled?'active':''}" type="button" data-task-mode="scheduled">定时任务</button>${can('monitor.read')?`<button class="tab ${exceptions?'active':''}" type="button" id="taskExceptionsTab">异常记录</button>`:''}</div><div id="taskListBody"><div class="boot"><span class="spinner"></span><span>正在加载任务列表…</span></div></div></div>`;
  const body=content.querySelector('#taskListBody');
  const active=()=>renderGeneration===taskListRenderGeneration&&pageGeneration===pageRenderGeneration&&state.page==='tasks'&&token===state.token&&document.querySelector('#content')===content&&content.querySelector('#taskListBody')===body;
  if(exceptions)(isScheduled?scheduledTaskState:taskRecordState).quick_view='error';
  const optimizedInitial=optimized?window.UICTaskCenterRefresh.prefetch({kind:isScheduled?'scheduled':'realtime',state:isScheduled?scheduledTaskState:taskRecordState,api,account:()=>sessionIdentity.capture().epoch,action:taskCenterNextAction,navigationId:window.UICPerformance?.currentNavigationId?.()||'',telemetry:row=>window.UICPerformance?.taskCenter?.(row)}):null;
  content.querySelector('#createTask').onclick=event=>openTaskEditor(event.currentTarget);
  content.querySelectorAll('[data-task-mode]').forEach(button=>button.onclick=()=>{taskCenterNextAction='mode_switch';state.taskTab=button.dataset.taskMode;state.taskCenterTab='list';(state.taskTab==='scheduled'?scheduledTaskState:taskRecordState).quick_view='all';if(window.location)window.history.pushState({page:'tasks'},'',`#tasks/${state.taskTab}`);void queueTaskRender({reuseData:true});});
  const exceptionTab=content.querySelector('#taskExceptionsTab');if(exceptionTab)exceptionTab.onclick=()=>{state.taskCenterTab='exceptions';if(window.location)window.history.pushState({page:'tasks'},'','#tasks/exceptions');void queueTaskRender({reuseData:true});};
  markPageInteractive('tasks');
  updateTaskCenterSummary({});
  const summaryLoad=Promise.resolve();
  try{
    const [orgData,definitionData]=await Promise.all([(optimized?Promise.resolve({institutions:[]}):cachedApi('institutions','/api/uic/institutions?view=catalog')),cachedApi('service-definitions','/api/uic/service-definitions',120000)]);
    if(!active())return {status:'cancelled'};
    const orgs=orgData.institutions||[];
    const taskModuleContext=window.UICTaskModuleContext.createTaskModuleContext({user:state.user||{},modules:definitionData.modules||[],storage:window.localStorage});
    body.innerHTML=`${isScheduled?`<section class="panel"><div class="panel-head"><div><h2>定时任务列表</h2><p>所有已登录用户可查看；任务管理限超级管理员或任务涉及模块负责人。共享语句与范围由管理员及对应模块成员维护。</p></div><button id="refreshScheduledTasks" class="button secondary small" type="button" data-task-history-control disabled>刷新状态</button></div>${window.UICTaskCenter.filters('scheduled',scheduledTaskState,definitionData.modules||[],escapeHtml)}<div class="table-wrap task-record-table"><table class="table task-center-table task-center-scheduled-table"><thead><tr><th>机构 ID</th><th>机构</th><th>所属模块</th><th>涉及平台</th><th>采集状态</th><th>审核状态</th><th>频率</th><th>创建时间</th><th>下次执行时间</th><th>操作</th></tr></thead><tbody id="scheduledTaskRows"><tr><td colspan="10" class="empty">正在加载定时任务记录…</td></tr></tbody></table></div><div id="scheduledTaskPager" class="record-pager"></div></section>`:''}
    <section id="taskSubmissionList" class="panel" hidden aria-live="polite"></section>
    <section class="panel" ${isScheduled?'hidden':''}><div class="panel-head"><div><h2>实时任务列表</h2><p>详情可查看完整任务参数；任务结果仍由查询接口返回。</p></div><button id="refreshTasks" class="button secondary small" data-task-history-control>刷新状态</button></div>${window.UICTaskCenter.filters('realtime',taskRecordState,definitionData.modules||[],escapeHtml)}<div class="table-wrap task-record-table"><table class="table task-center-table task-center-realtime-table"><thead><tr><th>机构 ID</th><th>机构</th><th>所属模块</th><th>涉及平台</th><th>采集状态</th><th>审核状态</th><th>实际操作者</th><th>创建时间</th><th>操作</th></tr></thead><tbody id="taskRecordRows"><tr><td colspan="9" class="empty">正在加载实时任务记录…</td></tr></tbody></table></div><div id="taskRecordPager" class="record-pager"></div></section>`;
    const historyPromise=optimized?null:loadTaskPageData(isScheduled?'scheduled':'realtime',isScheduled);
    let listController=null;
    if(!isScheduled){
      const loadTaskRecords=async({force=false}={})=>{if(force)taskHistoryCache.invalidate('realtime');return loadTaskPageData('realtime',false);};
      listController=window.UICTaskPage.initializeTaskHistory({document:body,api,toast,taskRecordState,loadTaskRecords,renderTaskRecordRows,renderTaskBasicInfo,renderTaskRecordPager,onTaskData:updateTaskCenterSummary,isActive:active,owner:state.user?.user_id,moduleCode:taskModuleContext.activeModuleCode,optimizedRefresh:optimized?({action='filter'}={})=>action==='refresh_manual'?taskCenterRefreshController?.manual():taskCenterRefreshController?.change(action):null});
      bindTaskStatusRefresh(body,()=>listController.refreshTaskRecords(),active);
    }
    const historyLoad=optimized?mountOptimizedTaskCenter({body,content,active,isScheduled,orgs,definitionData,taskModuleContext,initialList:optimizedInitial,listController}):loadTaskHistory({renderGeneration,pageGeneration,isScheduled,historyPromise,historyRoot:body,isCurrent:active,renderScheduled:data=>renderScheduledTaskHistory(body,data,orgs,definitionData,taskModuleContext),renderRealtime:realtimeData=>{updateTaskCenterSummary(realtimeData);taskRecordState.page=realtimeData.pagination?.page||1;body.querySelector('#taskRecordRows').innerHTML=renderTaskRecordRows(realtimeData.tasks||[]);body.querySelector('#taskRecordPager').innerHTML=renderTaskRecordPager(realtimeData.pagination||{page:1,pages:1,total:0,page_size:10});listController?.renderSubmissions?.(realtimeData.submissions||[],realtimeData.submission_pagination);listController?.bindTaskRecordActions();}});
    if(taskEditorNavigationPending(taskModuleContext.activeModuleCode))void openTaskEditor(content.querySelector('#createTask'));
    const [,outcome]=await Promise.all([summaryLoad,historyLoad]);return outcome;
  }catch(error){if(!active()||error?.name==='AbortError')return {status:'cancelled'};body.innerHTML=`<div class="empty">任务列表加载失败：${escapeHtml(error.message)} <button class="button secondary small" id="retryTaskList">重试</button></div>`;body.querySelector('#retryTaskList').onclick=()=>{if(active())return renderPage('tasks');};return {status:'error',isCurrent:active};}
}

function taskEditorNavigationPending(moduleCode){
  return Boolean(state.previewResume||sessionStorage.getItem('uic_schedule_create_context')||sessionStorage.getItem(LEGACY_SCHEDULE_EDIT_KEY)||sessionStorage.getItem(window.UICTaskPage.precreatedContentEditRouteKey())||sessionStorage.getItem(window.UICTaskPage.scheduleEditKey(moduleCode)));
}

async function openTaskEditor(trigger,{institutionId,onSaved}={}){
  if(taskEditorDialog?.isOpen())return;
  const resumeRealtimeModule=!institutionId&&state.previewResume?.mode==='realtime'?state.previewResume.module:null;
  taskEditorOrigin={page:state.page,taskTab:state.taskTab,taskCenterTab:state.taskCenterTab,institutionId,onSaved,resumeRealtimeModule};
  if(institutionId||!state.previewResume)window.UICTaskPage.clearTaskDrafts(sessionStorage);
  taskEditorOpen=true;
  taskEditorDirty=false;
  taskEditorDialog=window.UICLayoutDialog.open({title:'创建任务',wide:true,trigger,bodyHtml:'<div class="boot"><span class="spinner"></span><span>正在加载任务配置…</span></div>',isDirty:()=>taskEditorDirty||Boolean(taskEditorController?.isDirty()),isBusy:()=>Boolean(taskEditorController?.isBusy()),onClose:reason=>{
    const controller=taskEditorController,originView=taskEditorOrigin;taskEditorController=null;taskEditorDialog=null;taskEditorOpen=false;taskEditorDirty=false;taskEditorOrigin=null;
    const origin=reason==='saved'||reason==='auth'?null:controller?.cancelTaskEditorState?.();
    controller?.disposeTaskEditor?.();++taskRenderGeneration;
    window.UICTaskPage.clearTaskDrafts(sessionStorage);
    if(originView?.institutionId){
      const savedSchedule=reason==='saved'&&originView.savedMode==='scheduled';
      state.taskTab=originView.taskTab;state.taskCenterTab=originView.taskCenterTab;
      if(savedSchedule&&state.page===originView.page){
        state.orgTab='schedule';
        syncInstitutionLocation(originView.institutionId);
        return window.UICRuntime.runAsyncSafely(
          originView.onSaved||(()=>drawInstitutionDetail(originView.institutionId,{tabOnly:true})),
          error=>toast('定时任务已保存，搜索频率加载失败：'+error.message,true),
        );
      }
      if(reason==='saved'&&state.page===originView.page&&originView.onSaved)return originView.onSaved();
      return;
    }
    if(origin){sessionStorage.setItem('uic_open_institution',JSON.stringify(origin));void renderPage('institutions');}
    else if(reason==='saved'&&state.page==='tasks')void queueTaskRender({reuseData:true});
    else if(reason!=='navigate'&&reason!=='auth'&&originView){state.taskTab=originView.taskTab;state.taskCenterTab=originView.taskCenterTab;}
  }});
  try{await renderTaskEditor({reuseData:true});}
  catch(error){showTaskEditorError(error);}
}

function showTaskEditorError(error){
  if(!taskEditorDialog?.isOpen())return;
  let message=taskEditorDialog.body.querySelector('#taskEditorError');
  if(!message){message=document.createElement('div');message.id='taskEditorError';message.className='form-error';message.setAttribute('role','alert');taskEditorDialog.body.prepend(message);}
  message.textContent=error?.message||'任务操作失败，请重试';
  toast(message.textContent,true);
}

async function finishTaskEditor(result,mode='scheduled'){
  if(taskEditorOrigin)taskEditorOrigin.savedMode=mode;
  taskHistoryCache.invalidate(mode==='realtime'?'realtime':'scheduled');
  if(mode==='scheduled')pageResourceCache.invalidate('institutions:page');
  taskEditorDirty=false;
  taskEditorDialog?.close('saved',true);
  return result;
}

async function renderTaskEditor() {
  const {reuseData=false} = arguments[0] || {};
  if(!taskEditorDialog?.isOpen())return;
  if(taskEditorController?.isBusy())return;
  taskEditorDirty=taskEditorDirty||Boolean(taskEditorController?.isDirty());
  taskEditorController?.disposeTaskEditor?.();
  taskEditorController=null;
  const editorDialog=taskEditorDialog;
  const document=window.UICRuntime.createScopedDocument(editorDialog.body);
  const originPage=taskEditorOrigin?.page||'tasks',institutionId=taskEditorOrigin?.institutionId;
  const resumeRealtimeModule=taskEditorOrigin?.resumeRealtimeModule;
  const taskMode='scheduled';
  const previewResume=institutionId?null:state.previewResume;
  const renderGeneration = ++taskRenderGeneration, pageGeneration=pageRenderGeneration;
  const editorCurrent=()=>renderGeneration===taskRenderGeneration&&pageGeneration===pageRenderGeneration&&state.page===originPage&&taskEditorDialog===editorDialog&&editorDialog.isOpen();
  let createContext=null,scheduleEditContext=null,precreatedContentEditContext=null,scheduleEditRecovery=scheduleEditActionRecovery,scheduleEditRecoveryKey='',hasScopedEditRaw=false,precreatedRecoveryState=null;
  if(institutionId){createContext={institution_id:institutionId};scheduleEditRecovery='';}
  else try{createContext=JSON.parse(sessionStorage.getItem('uic_schedule_create_context')||'null');}catch(_){}
  if(resumeRealtimeModule){createContext=null;scheduleEditRecovery='';}
  const storedPrecreatedState=institutionId||resumeRealtimeModule?{route:null,context:null,error:''}:window.UICTaskPage.readPrecreatedContentEditState(sessionStorage);
  const precreatedState=previewResume && (previewResume.mode!=='scheduled' || storedPrecreatedState.route?.module_code!==previewResume.module)?{route:null,context:null,error:''}:storedPrecreatedState;
  if(precreatedState.error)precreatedRecoveryState=precreatedState;
  const legacyScheduleEdit=previewResume||institutionId||resumeRealtimeModule?null:sessionStorage.getItem(LEGACY_SCHEDULE_EDIT_KEY);
  const legacyScheduleEditResult=window.UICTaskPage.parseLegacyScheduleEditContext(legacyScheduleEdit,window.UICTaskModuleContext.resolveScheduleEditModule);
  if(legacyScheduleEditResult.error){
    scheduleEditRecovery={malformed:'历史定时任务编辑数据无法解析。',missing_module:'历史定时任务编辑数据缺少服务模块。',multiple_modules:'历史多模块定时任务不能在单模块编辑器中修改。'}[legacyScheduleEditResult.error]||'历史定时任务编辑数据无法恢复。';
  }
  if(originPage==='tasks')setCrumb('任务中心');
  renderTaskLoadingShell({host:taskEditorDialog.body});
  let referenceData;
  try{referenceData=await loadTaskReferenceData({reuse:reuseData});}
  catch(error){
    if(!editorCurrent())return;
    renderTaskLoadingShell({errorMessage:error.message,host:taskEditorDialog.body});return;
  }
  if(!editorCurrent())return;
  const orgData={institutions:referenceData.institutions},definitionData={modules:referenceData.modules};
  const tasks = [], pagination = {page:1, pages:1, total:0, page_size:10};
  const orgs = orgData.institutions || [];
  const taskModuleContext = window.UICTaskModuleContext.createTaskModuleContext({
    user: state.user || {}, modules: definitionData.modules || [], storage: window.localStorage,
  });
  if(previewResume){taskModuleContext.select(previewResume.module);state.previewResume=null;}
  if(precreatedState.route&&!precreatedState.error){
    const navigation=window.UICTaskPage.consumePrecreatedContentEditNavigation(precreatedState,taskMode,moduleCode=>taskModuleContext.select(moduleCode),sessionStorage);
    if(navigation.active){scheduleEditRecovery='';precreatedContentEditContext=precreatedState.context;}
    else{precreatedRecoveryState={...precreatedState,error:navigation.error};}
  }
  if(!institutionId&&!resumeRealtimeModule&&!precreatedContentEditContext&&!precreatedRecoveryState){
    const scopedPrecreated=window.UICTaskPage.readPrecreatedContentEditContext(taskModuleContext.activeModuleCode,sessionStorage);
    if(scopedPrecreated.error)precreatedRecoveryState={module_code:taskModuleContext.activeModuleCode,context:scopedPrecreated.context,error:scopedPrecreated.error};
    else precreatedContentEditContext=scopedPrecreated.context;
  }
  if(!precreatedContentEditContext&&legacyScheduleEditResult.context&&!legacyScheduleEditResult.error){
    const legacyNavigation=window.UICTaskPage.resolveLegacyScheduleEditNavigation(legacyScheduleEditResult,taskMode,moduleCode=>taskModuleContext.select(moduleCode));
    if(legacyNavigation.migrate){
      scheduleEditContext=window.UICTaskPage.normalizeScheduleEditContext(legacyScheduleEditResult.context,orgs);
      sessionStorage.setItem(window.UICTaskPage.scheduleEditKey(legacyScheduleEditResult.moduleCode),JSON.stringify(scheduleEditContext));
      sessionStorage.removeItem(LEGACY_SCHEDULE_EDIT_KEY);scheduleEditActionRecovery='';
    }else{
      scheduleEditRecovery=legacyNavigation.error==='module_unavailable'?'定时任务所属服务模块当前不可见。':'历史定时任务编辑数据无法恢复。';
    }
  }
  if (!institutionId && !resumeRealtimeModule && !precreatedContentEditContext && !legacyScheduleEdit) {
    const scopedEditKey=window.UICTaskPage.scheduleEditKey(taskModuleContext.activeModuleCode);
    const scopedEditRaw=sessionStorage.getItem(scopedEditKey);
    if(scopedEditRaw){
      scheduleEditRecoveryKey=scopedEditKey;hasScopedEditRaw=true;
      try { scheduleEditContext=JSON.parse(scopedEditRaw); } catch (_) { scheduleEditContext=null;scheduleEditRecovery='当前模块的定时任务编辑数据已损坏，无法安全恢复。';scheduleEditRecoveryKey=scopedEditKey; }
      if(!scheduleEditRecovery&&(!scheduleEditContext||typeof scheduleEditContext!=='object'||Array.isArray(scheduleEditContext)||!scheduleEditContext.intent||!scheduleEditContext.intent.source_schedule_id)){
        scheduleEditContext=null;scheduleEditRecovery='当前模块的定时任务编辑数据缺少必要字段，无法安全恢复。';scheduleEditRecoveryKey=scopedEditKey;
      }
    }
  }
  const scheduleEditResolution = scheduleEditRecovery ? {moduleCode:'',blockedReason:''} : window.UICTaskModuleContext.resolveScheduleEditModule(scheduleEditContext);
  const scheduleEditModule = scheduleEditResolution.moduleCode;
  if(!scheduleEditRecovery&&hasScopedEditRaw&&!scheduleEditModule){scheduleEditRecovery='当前模块的定时任务编辑数据缺少服务模块，无法安全恢复。';}
  if (scheduleEditResolution.blockedReason === 'multiple_modules') {
    scheduleEditRecovery='该定时任务包含多个服务模块，为避免重写历史模块配置，本页面仅支持查看，不能直接编辑。';
  }
  if (!scheduleEditRecovery && scheduleEditModule && scheduleEditModule !== taskModuleContext.activeModuleCode) {
    scheduleEditRecovery='当前模块的定时任务编辑数据不匹配，未修改任何任务内容。';
  }
  if (!scheduleEditRecovery && scheduleEditModule) {
    scheduleEditContext = window.UICTaskPage.normalizeScheduleEditContext(scheduleEditContext,orgs);
    if(scheduleEditContext.organization_resolution?.matched === false){
      scheduleEditRecovery='当前机构已删除或无权访问，无法安全恢复编辑内容。';scheduleEditRecoveryKey=window.UICTaskPage.scheduleEditKey(scheduleEditModule);
    }else{
      sessionStorage.setItem(window.UICTaskPage.scheduleEditKey(scheduleEditModule),JSON.stringify(scheduleEditContext));
      sessionStorage.removeItem(LEGACY_SCHEDULE_EDIT_KEY);
    }
  }
  const activeModuleCode = taskModuleContext.activeModuleCode;
  const activeModule = (definitionData.modules || []).find(item => item.module_code === activeModuleCode) || {};
  const canManageActiveModule = taskModuleContext.canManage(activeModuleCode);
  const activeProfile = taskModuleContext.profile(activeModuleCode);
  const precreatedLock=window.UICTaskPage.precreatedEditorLock(precreatedContentEditContext,{taskMode,activeModuleCode});
  const hasScheduledEdit = Boolean(!scheduleEditRecovery && scheduleEditContext?.intent?.source_schedule_id && scheduleEditModule === activeModuleCode);
  const hasPrecreatedEdit = Boolean(!scheduleEditRecovery && precreatedLock.active);
  const editContext = hasPrecreatedEdit ? precreatedContentEditContext : hasScheduledEdit ? scheduleEditContext : null;
  const coreMode = window.UICTaskPage.usesCoreTaskEditor(activeModuleCode, editContext);
  const moduleMode=window.UICTaskPage.usesModuleTaskEditor(editContext);
  if(moduleMode&&!window.UICModuleKeywords)throw new Error('模块关键词组件未加载，请刷新页面');
  const activeProfileMarkup = moduleMode?'<p class="task-profile-note">本模块关键词随机构库自动更新，可引用其他模块关键词的副本。'+(activeModuleCode==='asset_leak_source_code'?'源代码搜索使用 Google。':'')+'</p>':coreMode?'<p class="task-profile-note">默认使用机构全部核心词。'+(activeModuleCode==='counterfeit_app'?'搜索内容包含“核心词 下载”和“核心词 download”。':activeModuleCode==='asset_leak_source_code'?'搜索内容覆盖 GitHub、Gitee、GitLab、GitCode 和 CSDN 五站。':'关键词用于全部所选引擎。')+' 可在机构标题旁编辑完整内容。'+(activeModuleCode==='phishing_website'?'测绘语句按平台切换。':'')+'</p>':window.UICTaskPage?.profileMarkup(activeProfile, activeModuleCode) || '';
  const activeProfileSections = window.UICTaskPage?.profileSections(activeProfile) || {search:true,survey:true,showGenericControls:true,searchLabel:'搜索引擎参数',surveyLabel:'测绘语句参数'};
  const activeTaskOptions = window.UICTaskPage?.taskModuleTaskOptions(activeModuleCode,{coreMode,moduleMode}) || {...activeProfileSections,optionLabel:'搜索引擎',survey:false};
  const now = new Date(), yesterday = new Date(now.getTime() - 24 * 60 * 60 * 1000), pad = value => String(value).padStart(2, '0');
  const localDateTime = value => `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}T${pad(value.getHours())}:${pad(value.getMinutes())}`;
  taskEditorDialog.body.innerHTML = `<div data-task-render-root="${renderGeneration}">
    ${precreatedRecoveryState?`<div class="task-mode-warning">${escapeHtml({malformed_route:'预创任务路由数据已损坏。',invalid_route:'预创任务路由缺少必要字段。',missing_context:'预创任务编辑上下文已缺失。',malformed_context:'预创任务编辑上下文已损坏。',invalid_context:'预创任务编辑上下文无效。',module_mismatch:'预创任务路由与模块上下文不一致。',schedule_mismatch:'预创任务路由与任务上下文不一致。',module_unavailable:'预创任务所属服务模块当前不可见。'}[precreatedRecoveryState.error]||'预创任务编辑上下文无法恢复。')} 未修改任何任务内容。 <button class="button secondary small" type="button" data-cancel-precreated-edit>退出预创编辑</button></div>`:''}
    ${scheduleEditRecovery?`<div class="task-mode-warning">${escapeHtml(scheduleEditRecovery)} 未修改任何任务内容。 <button class="button secondary small" type="button" data-cancel-schedule-edit>取消旧编辑上下文</button></div>`:''}
    <section class="panel" data-task-profile="${escapeHtml(activeProfile)}">
      <div class="panel-head task-editor-heading">
        <div><h2>${hasPrecreatedEdit?'编辑预创任务内容':'创建任务'}</h2><p>${hasPrecreatedEdit?'机构和服务模块已锁定；保存内容后，时间配置也就绪时将沿用同一任务 ID 自动转为正式任务。':'可选择多个机构，配置后立即执行或创建定时任务。'}</p></div>
        <div class="task-editor-heading-controls">
          <div class="button-row task-configuration-actions" ${coreMode?'hidden':''}><button class="button secondary" type="button" data-open-configuration-library>配置库 <span class="unread-badge" data-library-main-badge hidden></span></button></div>
          <label class="field task-module-select"><span>服务模块</span><select id="taskModuleSelect" class="select" ${precreatedLock.lockModule?'disabled':''}>${taskModuleContext.options.map(item=>`<option value="${escapeHtml(item.module_code)}" ${item.module_code===activeModuleCode?'selected':''}>${escapeHtml(item.display_name)}</option>`).join('')}</select></label>
        </div>
      </div>
      <div class="task-module-description">${activeProfileMarkup}</div>${canManageActiveModule?'':`<div class="readonly-note">仅查看，无此模块操作权限：${escapeHtml(activeModule.display_name||activeModuleCode||'当前模块')}</div>`}
      <form id="taskForm" class="panel-body" data-task-layout>
        ${activeModuleCode==='phishing_website'?'<div class="task-mode-warning" data-task-dispatch-pause role="status" aria-live="polite" hidden></div>':''}
        <div class="task-institution-grid">
          <div class="field" data-task-institution-picker><label>任务机构（可多选）</label><input class="input" name="org_names" autocomplete="off" placeholder="请选择一个或多个机构" ${createContext?'disabled':''}></div>
        </div>
        <div class="config-section task-parameter-section ${activeProfile==='social_phone'?'task-profile-primary':''}" id="searchTaskSection" data-task-profile-search="${escapeHtml(activeProfile)}">
          <div class="config-title"><h3>${escapeHtml(activeTaskOptions.searchLabel)}</h3><span class="task-missing-summary" data-keyword-missing-summary hidden></span></div>
          <div id="searchTaskRows" class="task-layout-rows"></div>
        </div>
        ${activeTaskOptions.survey?`<div class="config-section task-parameter-section" id="surveyTaskSection" data-task-profile-survey="${escapeHtml(activeProfile)}">
          <div class="config-title"><h3>${escapeHtml(activeProfileSections.surveyLabel)}</h3><span class="task-missing-summary" data-survey-missing-summary hidden></span></div>
          <div id="surveyTaskRows" class="task-layout-rows"></div>
        </div>`:''}
        ${!hasPrecreatedEdit?'<details class="config-section task-schedule-settings" id="taskScheduleSettings"></details>':''}
        <details class="config-section task-advanced-settings" id="taskAdvancedSettings">
          <summary><strong>高级设置</strong><span class="hint" id="taskAdvancedSummary">优先级：正常 · 结果数：不限</span></summary>
          <div class="task-advanced-fields">
            <div class="field"><label>任务名称（可选）</label><input class="input" name="task_name" placeholder="留空使用自动名称"><div class="hint">最多 200 个字符；拆分后的任务沿用此名称。</div></div>
            <div class="field"><label>优先级 Priority</label><select class="select" name="priority">${[1,2,3,4,5].map(value => `<option ${value === 1 ? 'selected' : ''}>${value}</option>`).join('')}</select><div class="hint">1 为正常，数字越大优先级越高</div></div>
            <div class="field"><label>每机构最大结果数</label><input class="input" name="max_results" type="number" min="1" placeholder="不填写则输出全部去重结果"></div>
          </div>
        </details>
        <details class="config-section" id="taskPreviewPanel">
          <summary><strong>查看执行预览</strong></summary>
          <div class="button-row"><span id="taskPreviewStatus" class="hint" role="status" aria-live="polite">正在检查预览范围</span><button id="generateTaskPreview" class="button secondary small" type="button">生成完整预览</button></div><div id="taskPreviewSummary"></div>
          <details class="task-preview-technical" data-task-preview-technical>
            <summary><strong>查看技术详情</strong></summary>
            <pre id="taskPayloadPreview" class="json-preview">填写执行参数后将在此显示</pre>
          </details>
        </details>
        <div class="button-row form-actions" style="justify-content:flex-end"><button id="cancelTaskEdit" class="button secondary" type="button" data-cancel-task-edit>${hasPrecreatedEdit?'返回机构中心':'取消编辑'}</button>${!hasPrecreatedEdit&&!hasScheduledEdit&&canManageActiveModule?'<button id="submitImmediateTask" class="button secondary" type="button" disabled>立即执行</button>':''}<button id="saveScheduledTask" class="button" type="button">${hasPrecreatedEdit?'保存预创任务内容':hasScheduledEdit?'保存定时任务修改':'创建定时任务'}</button></div>
      </form>
    </section>
</div>`;
  if (!window.initializeTaskCreationPage) {
    document.querySelector('#taskPayloadPreview').textContent = '任务编辑模块加载失败，请刷新页面后重试。';
    return;
  }
  const taskRoot=document.querySelector(`[data-task-render-root="${renderGeneration}"]`);
  if(!taskRoot||!editorCurrent())return;
  if(hasScheduledEdit){
    const heading=taskRoot.querySelector('[data-task-profile] .panel-head h2');
    if(heading)heading.textContent='编辑定时任务';
    const description=taskRoot.querySelector('[data-task-profile] .panel-head p');
    if(description)description.textContent='已载入所选任务；保存修改只影响后续调度，当前运行任务不受影响。';
  }
  const taskDocument=window.UICRuntime.createScopedDocument(taskRoot);
  taskRoot.querySelectorAll('[data-task-history-controls] input,[data-task-history-controls] select,[data-task-history-controls] button,[data-task-history-control]').forEach(control=>{control.disabled=true;});
  const cancelScheduleRecovery=taskRoot.querySelector('.task-mode-warning [data-cancel-schedule-edit]');if(cancelScheduleRecovery)cancelScheduleRecovery.onclick=()=>{scheduleEditActionRecovery='';if(scheduleEditRecoveryKey)window.UICTaskPage.clearTaskEditorState(activeModuleCode,'scheduled',sessionStorage);sessionStorage.removeItem(LEGACY_SCHEDULE_EDIT_KEY);if(scheduleEditRecoveryKey)sessionStorage.removeItem(scheduleEditRecoveryKey);void queueTaskRender({reuseData:true});};
  const cancelPrecreatedRecovery=taskRoot.querySelector('[data-cancel-precreated-edit]');if(cancelPrecreatedRecovery)cancelPrecreatedRecovery.onclick=()=>{window.UICTaskPage.recoverPrecreatedContentEdit(precreatedRecoveryState,sessionStorage);void queueTaskRender({reuseData:true});};
  taskRoot.querySelector('#taskModuleSelect').onchange = event => { if(!preserveTaskEditorDraft(taskRoot)){event.target.value=taskModuleContext.activeModuleCode;return;}if (taskModuleContext.select(event.target.value)) void queueTaskRender({reuseData:true}); };
  let initialHistoryPromise=null;
  const loadTaskRecords = async ({force=false}={}) => {if(force)taskHistoryCache.invalidate('realtime');const result=!force&&initialHistoryPromise?await initialHistoryPromise:null;initialHistoryPromise=null;const data=result?.tasksData||await loadTaskPageData('realtime',false);if(!editorCurrent())return {tasks:[],pagination:{page:1,pages:1,total:0,page_size:10}};taskRecordState.page=data.pagination?.page||1;return data;};
  const previewSession=sessionIdentity.capture();
  taskEditorDialog.setTitle(hasPrecreatedEdit?'编辑预创任务内容':hasScheduledEdit?'编辑定时任务':'创建任务');
  const taskPageDeps={editorOnly:true,freshCreation:Boolean(institutionId)||Boolean(resumeRealtimeModule),resumeRealtime:resumeRealtimeModule===activeModuleCode,isActive:()=>editorCurrent()&&sessionIdentity.matches(previewSession,state.token)&&taskRoot.isConnected,document:taskDocument,onSubmitted:(task,mode)=>{if(taskPageDeps.isActive())return finishTaskEditor(task,mode);},onCancel:()=>{if(taskPageDeps.isActive())return editorDialog.close('cancel');},onError:error=>{if(taskPageDeps.isActive())showTaskEditorError(error);},onPrecreatedPromoted:async task=>{if(!taskPageDeps.isActive())return;Object.assign(scheduledTaskState,{page:1,q:task.uic_id||task.schedule_id,org_name:'',module_code:'',status:'',creator:'',next_from:'',next_to:''});taskHistoryCache.invalidate('scheduled');await finishTaskEditor(task);}};
  taskEditorController=window.initializeTaskCreationPage({api, escapeHtml, toast, renderTasks:queueTaskRender, renderShell, tasks, orgs, serviceModules:definitionData.modules||[], user:state.user, taskModuleContext, activeModuleCode, canManageActiveModule, localDateTime, now, yesterday, taskRecordState, loadTaskRecords, renderTaskRecordRows, renderTaskBasicInfo, renderTaskRecordPager, taskMode, scheduleCreateContext:createContext, precreatedContentEditContext, deps:taskPageDeps});
  if(editorCurrent()&&originPage==='tasks')markPageInteractive('tasks');
}

function preserveTaskEditorDraft(taskRoot){
  if(taskEditorController?.isBusy())return false;
  taskEditorDirty=taskEditorDirty||Boolean(taskEditorController?.isDirty());
  taskRoot.querySelector('#taskForm')?.saveTaskDraft?.();
  return true;
}

async function renderTenants() {
  setCrumb('租户管理'); const data=await api('/api/uic/tenants'); const rows=data.tenants||[];
  document.querySelector('#content').innerHTML=`${pageTitle('租户管理','以企业、部门、团队、小组建立层级，内部标识由系统自动生成。')}<section class="panel"><div class="panel-head"><h2 id="tenantFormTitle">新增租户</h2></div><form id="tenantForm" class="panel-body grid-3"><div class="field"><label>租户名称</label><input class="input" name="name" required></div><div class="field"><label>类型</label><select class="select" name="tenant_type"><option value="enterprise">企业</option><option value="department">部门</option><option value="team">团队</option><option value="group">小组</option></select></div><div class="field"><label>上级租户</label><select class="select" name="parent_id"><option value="">无</option>${rows.map(t=>`<option value="${t.tenant_id}">${escapeHtml(t.name)}</option>`).join('')}</select></div><div class="field"><label>状态</label><select class="select" name="enabled"><option value="true">启用</option><option value="false">停用</option></select></div><div class="button-row"><button id="tenantSubmit" class="button" type="submit">创建租户</button><button id="cancelTenantEdit" class="button secondary" type="button" hidden>取消编辑</button></div></form></section><section class="panel"><div class="panel-head"><h2>租户列表</h2></div><div class="table-wrap"><table class="table"><thead><tr><th>ID</th><th>名称</th><th>类型</th><th>上级</th><th>状态</th><th>操作</th></tr></thead><tbody>${rows.length?rows.map(t=>`<tr><td>#${t.tenant_id}</td><td>${escapeHtml(t.name)}</td><td>${escapeHtml(tenantTypeText(t.tenant_type))}</td><td>${t.parent_id?'#'+t.parent_id:'—'}</td><td><span class="status ${t.enabled?'enabled':''}">${t.enabled?'启用':'停用'}</span></td><td><button class="button secondary small" data-edit-tenant="${t.tenant_id}">编辑</button></td></tr>`).join(''):'<tr><td colspan="6" class="empty">暂无租户</td></tr>'}</tbody></table></div></section>`;
  const form=document.querySelector('#tenantForm'),nameInput=form.name,cancel=document.querySelector('#cancelTenantEdit');const resetEdit=()=>{form.reset();delete form.dataset.tenantId;document.querySelector('#tenantFormTitle').textContent='新增租户';document.querySelector('#tenantSubmit').textContent='创建租户';cancel.hidden=true;[...form.parent_id.options].forEach(option=>option.hidden=false);};nameInput.addEventListener('input',()=>{const duplicate=rows.some(t=>t.tenant_id!==Number(form.dataset.tenantId||0)&&t.name.trim().toLowerCase()===nameInput.value.trim().toLowerCase());nameInput.setCustomValidity(duplicate?'租户名称已存在':'');});
  form.onsubmit=async event=>{event.preventDefault();if(!form.reportValidity())return;const body=Object.fromEntries(new FormData(form));body.parent_id=body.parent_id?Number(body.parent_id):null;body.enabled=body.enabled==='true';const id=form.dataset.tenantId;await api(id?`/api/uic/tenants/${id}`:'/api/uic/tenants',{method:id?'PATCH':'POST',body});toast(id?'租户已更新':'租户已创建');await renderTenants();};cancel.onclick=resetEdit;document.querySelectorAll('[data-edit-tenant]').forEach(button=>button.onclick=()=>{const tenant=rows.find(item=>item.tenant_id===Number(button.dataset.editTenant));if(!tenant)return;form.dataset.tenantId=tenant.tenant_id;form.name.value=tenant.name;form.tenant_type.value=tenant.tenant_type;form.parent_id.value=tenant.parent_id||'';form.enabled.value=tenant.enabled?'true':'false';[...form.parent_id.options].forEach(option=>option.hidden=Number(option.value)===tenant.tenant_id);document.querySelector('#tenantFormTitle').textContent='编辑租户';document.querySelector('#tenantSubmit').textContent='保存修改';cancel.hidden=false;form.name.focus();});
  document.querySelectorAll('[data-edit-tenant]').forEach(button=>button.insertAdjacentHTML('afterend',` <button class="button danger small" data-delete-tenant="${button.dataset.editTenant}">删除</button>`));
  document.querySelectorAll('[data-delete-tenant]').forEach(button=>button.onclick=async()=>{const tenant=rows.find(item=>item.tenant_id===Number(button.dataset.deleteTenant));if(!window.confirm(`确定永久删除租户“${tenant?.name||''}”吗？存在下级租户或用户归属时系统会拒绝删除。`))return;await api(`/api/uic/tenants/${button.dataset.deleteTenant}`,{method:'DELETE'});toast('租户已删除');await renderTenants();});
}

async function renderUsers() {
  const generation=pageRenderGeneration,session=sessionIdentity.capture();
  const isCurrent=()=>state.page==='users'&&generation===pageRenderGeneration&&sessionIdentity.matches(session,state.token);
  await window.UICUserCenter.render({api,escapeHtml,formatTime,pageTitle,setCrumb,toast,cachedApi,
    getUser:()=>state.user,updateUser:user=>{if(isCurrent()){state.user={...state.user,...user};mountShell();}},
    isCurrent});
}

async function renderSyntaxRules() {
  setCrumb('语法限制');
  const host=document.querySelector('#content');
  host.innerHTML=pageTitle('语法限制','维护各平台用于机构信息审核和 ReconFlow 语句生成的限制。')+'<div id="syntaxRuleApp"></div>';
  const platform=(window.location.hash || '').split('/')[1] || '';
  return await window.UICSyntaxRules.render({host:host.querySelector('#syntaxRuleApp'),api,platform,
    canManage:Boolean(state.user?.is_superadmin)});
}

async function renderServices() { setCrumb('服务定义');document.querySelector('#content').innerHTML=`${pageTitle('服务定义','维护各服务模块的字段定义，查看并导出机构记录。')}<div id="serviceDefinitionApp"><div class="boot" style="min-height:360px"><span class="spinner"></span><span>正在加载服务字段…</span></div></div>`;if(!window.initializeServiceDefinitionsPage)throw new Error('服务定义页面依赖未加载');await window.initializeServiceDefinitionsPage({api,escapeHtml,toast,user:state.user,token:state.token}); }

const observabilityContext = () => ({api,escapeHtml,formatTime,pageTitle,setCrumb,toast,statusText,can,
  getSystemTab:()=>state.systemTab,
  setSystemTab:tab=>{if(!['status','exceptions'].includes(tab))return;state.systemTab=tab;const hash=`#monitor/${tab}`;if(state.page==='monitor'&&window.location&&window.location.hash!==hash&&!restoringNavigation)window.history.pushState({page:'monitor'},'',hash);}
});
async function renderAudit() { return window.UICObservability.renderAudit(observabilityContext()); }
async function renderMonitor() {
  const generation=pageRenderGeneration;
  return window.UICObservability.renderSystemStatus(observabilityContext(),{isCurrent:()=>state.page==='monitor'&&generation===pageRenderGeneration});
}
 function renderProfile() { setCrumb('个人中心');const modules=state.user.modules||[],profileUsernameSuccess=state.profileUsernameSuccess||'';state.profileUsernameSuccess='';document.querySelector('#content').innerHTML=`${pageTitle('个人中心','当前登录账号、直属服务模块及密码维护。')}<section class="panel"><div class="panel-body"><div style="display:flex;align-items:center;gap:16px;margin-bottom:22px"><div class="avatar" style="width:52px;height:52px">${escapeHtml(state.user.username.slice(0,1))}</div><div><h2 style="margin:0 0 5px">${escapeHtml(state.user.username)}</h2><span class="muted">${state.user.is_superadmin?'超级管理员':'登录用户'}</span></div></div><div class="grid-2"><div><strong>账号类型</strong><p>${state.user.is_superadmin?'<span class="tag blue">超级管理员</span>':'<span class="tag">业务用户</span>'}</p></div><div><strong>直属服务模块</strong><p>${state.user.is_superadmin?'<span class="tag blue">全部服务模块</span>':modules.map(item=>`<span class="tag">${escapeHtml(item.display_name||item.module_name||item.module_code)}</span>`).join('')||'未分配'}</p></div></div><hr><div class="panel-head"><div><h2>修改登录用户名</h2><p>超级管理员可以在用户管理中修改任何用户；当前账号可在此修改自己的登录用户名。</p></div></div><form id="changeUsernameForm" class="panel-body grid-2"><div class="field"><label>当前密码</label><input class="input" name="current_password" type="password" required></div><div class="field"><label>新用户名</label><input class="input" name="new_username" value="${escapeHtml(state.user.username)}" required></div><div class="button-row"><button class="button" type="submit">修改用户名</button></div><div id="changeUsernameSuccess" class="form-success" role="status" aria-live="polite" ${profileUsernameSuccess?'':'hidden'}>${escapeHtml(profileUsernameSuccess)}</div><div id="changeUsernameError" class="form-error" role="alert" hidden></div></form></div></section><section class="panel"><div class="panel-head"><div><h2>修改我的密码</h2><p>普通用户和超级管理员都可以修改自己的密码。</p></div></div><form id="changePasswordForm" class="panel-body grid-3"><div class="field"><label>当前密码</label><input class="input" name="current_password" type="password" required></div><div class="field"><label>新密码</label><input class="input" name="new_password" type="password" minlength="8" required></div><div class="field"><label>确认新密码</label><input class="input" name="confirm_password" type="password" minlength="8" required></div><div class="button-row"><button class="button" type="submit">修改密码</button></div><div id="changePasswordSuccess" class="form-success" role="status" aria-live="polite" hidden>密码修改成功</div><div id="changePasswordError" class="form-error" role="alert" hidden></div></form></section>`;document.querySelector('#changeUsernameForm').onsubmit=async event=>{event.preventDefault();const usernameForm=event.currentTarget,form=new FormData(usernameForm),usernameSuccess=document.querySelector('#changeUsernameSuccess'),usernameError=document.querySelector('#changeUsernameError'),usernameSubmit=usernameForm.querySelector('button[type="submit"]');usernameSuccess.hidden=true;usernameError.hidden=true;usernameSubmit.disabled=true;try{const result=await api('/api/uic/auth/change-username',{method:'POST',body:{current_password:form.get('current_password'),new_username:form.get('new_username')}});state.user=result.user;state.profileUsernameSuccess=`用户名修改成功，当前登录用户名：${result.user.username}`;renderShell('profile');toast('用户名已修改');}catch (submitError) {usernameError.textContent=submitError.message||'用户名修改失败，请检查当前密码和新用户名后重试';usernameError.hidden=false;toast(usernameError.textContent,true);}finally{usernameSubmit.disabled=false;}};document.querySelector('#changePasswordForm').onsubmit=async event=>{event.preventDefault();const passwordForm=event.currentTarget,form=new FormData(passwordForm),current_password=form.get('current_password'),new_password=form.get('new_password'),success=document.querySelector('#changePasswordSuccess'),error=document.querySelector('#changePasswordError'),submit=passwordForm.querySelector('button[type="submit"]');success.hidden=true;error.hidden=true;if(new_password!==form.get('confirm_password'))return toast('两次输入的新密码不一致',true);submit.disabled=true;try{await api('/api/uic/auth/change-password',{method:'POST',body:{current_password,new_password}});passwordForm.reset();success.hidden=false;toast('密码修改成功');}catch (submitError) {error.textContent=submitError.message||'密码修改失败，请检查当前密码后重试';error.hidden=false;toast(error.textContent,true);}finally{submit.disabled=false;}}; }

boot();
