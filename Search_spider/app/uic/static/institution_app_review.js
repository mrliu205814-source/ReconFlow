(function(root,factory){'use strict';const exports=factory();if(typeof module!=='undefined'&&module.exports)module.exports=exports;if(root)root.UICInstitutionAppReview=exports;})(typeof window!=='undefined'?window:globalThis,function(){
  'use strict';
  const policyValue=settings=>({close_undownloadable:settings?.upload_policy?.close_undownloadable===true,close_non_counterfeit:settings?.upload_policy?.close_non_counterfeit===true});
  const readonlyReasons={
    INSTITUTION_SERVICE_NOT_ENABLED:'当前机构未启用仿冒应用服务，暂不可编辑。',
    INSTITUTION_DISABLED:'当前机构已停用，暂不可编辑。',
    SERVICE_MODULE_DISABLED:'仿冒应用服务模块已停用，暂不可编辑。',
    PERMISSION_DENIED:'当前账号没有编辑仿冒应用审核策略的权限。'
  };
  function createPolicyDraft(initial){
    let settings=initial,draft=policyValue(initial),saving=false;
    return {
      value:()=>({...draft}),revision:()=>settings.revision,canEdit:()=>Boolean(settings.can_edit),reason:()=>settings.readonly_reason||'',isSaving:()=>saving,
      set(key,value){if(Object.hasOwn(draft,key)&&settings.can_edit&&!saving)draft[key]=value===true;},
      dirty:()=>JSON.stringify(draft)!==JSON.stringify(policyValue(settings)),
      async save(api,path){
        if(!settings.can_edit||saving)return;
        saving=true;
        try{const result=await api(path,{method:'PUT',body:{upload_policy:{...draft},expected_revision:settings.revision}});settings=result.settings;draft=policyValue(settings);return result;}
        finally{saving=false;}
      }
    };
  }
  async function initialize({host,api,escapeHtml,toast,institution,isCurrent=()=>true,onController}){
    if(!host)return;
    const safe=value=>escapeHtml(String(value??''));
    const settingsPath=`/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/counterfeit-review-settings`;
    let disposed=false,policy=null,generation=0;
    const valid=()=>!disposed&&isCurrent()&&host.isConnected!==false;
    const controller={
      hasUnsavedChanges:()=>Boolean(policy?.dirty()),isSaving:()=>Boolean(policy?.isSaving()),
      canLeave:async()=>!policy?.isSaving()&&(!policy?.dirty()||globalThis.confirm?.('有未保存的审核策略，确定放弃这些修改吗？')===true),
      dispose(){disposed=true;generation++;}
    };
    onController?.(controller);
    host.innerHTML='<div class="app-review-materials"><header><h3>仿冒应用审核材料</h3></header><section class="app-review-section" aria-label="审核策略" data-app-policy></section></div>';
    const policyHost=host.querySelector('[data-app-policy]');
    function renderPolicy(){
      if(!valid()||!policy)return;
      const value=policy.value(),disabled=!policy.canEdit()||policy.isSaving();
      policyHost.innerHTML=[['close_undownloadable','关闭无法下载的数据'],['close_non_counterfeit','仅保留仿冒应用数据']].map(([key,label])=>'<label class="app-policy-toggle"><input type="checkbox" data-app-policy-key="'+key+'" '+(value[key]?'checked':'')+' '+(disabled?'disabled':'')+'><span>'+label+'</span></label>').join('')+
        (!policy.canEdit()?'<p class="readonly-note">'+safe(readonlyReasons[policy.reason()]||'当前账号或服务状态下只读，暂不可编辑。')+'</p>':'')+
        '<div class="button-row"><button type="button" class="button" data-app-policy-save '+(disabled?'disabled':'')+'>'+(policy.isSaving()?'保存中…':'保存审核策略')+'</button><span class="hint" role="status" data-app-policy-status></span></div>';
      policyHost.querySelectorAll('[data-app-policy-key]').forEach(control=>control.onchange=()=>{
        if(!valid())return;
        policy.set(control.dataset.appPolicyKey,control.checked);
        policyHost.querySelector('[data-app-policy-status]').textContent=policy.dirty()?'尚未保存':'';
      });
      policyHost.querySelector('[data-app-policy-save]').onclick=async()=>{
        if(!valid()||!policy.canEdit()||policy.isSaving())return;
        policyHost.querySelectorAll('[data-app-policy-key]').forEach(control=>policy.set(control.dataset.appPolicyKey,control.checked));
        const pending=policy.save(api,settingsPath);renderPolicy();
        try{await pending;if(valid()){renderPolicy();toast('审核策略已保存');}}
        catch(error){
          if(valid()){
            renderPolicy();
            const message=error.status===409||error.statusCode===409?'配置已被修改，草稿已保留。请重新加载后核对。':'保存失败，草稿已保留，请稍后重试。';
            policyHost.querySelector('[data-app-policy-status]').textContent=message;toast(message,true);
          }
        }
      };
    }
    async function loadPolicy(){
      if(!valid())return;
      const version=++generation;
      policyHost.innerHTML='<p class="hint" role="status">正在加载审核策略…</p>';
      try{
        const result=await api(settingsPath);
        if(!valid()||version!==generation)return;
        policy=createPolicyDraft(result.settings);renderPolicy();
      }catch(error){
        if(valid()&&version===generation){
          policyHost.innerHTML='<div class="task-mode-warning" role="alert">审核策略加载失败，请重试。</div><button type="button" class="button secondary" data-app-retry>重试</button>';
          policyHost.querySelector('[data-app-retry]').onclick=loadPolicy;
        }
      }
    }
    await loadPolicy();
    return controller;
  }
  return {initialize,createPolicyDraft};
});
