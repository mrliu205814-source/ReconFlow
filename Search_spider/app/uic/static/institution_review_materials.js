(function(root,factory){'use strict';const exports=factory();if(typeof module!=='undefined'&&module.exports)module.exports=exports;if(root)root.UICInstitutionReviewMaterials=exports;})(typeof window!=='undefined'?window:globalThis,function(){
  'use strict';
  const modules=[['phishing','钓鱼网站'],['counterfeit_app','仿冒应用']];
  const selections=new Map();
  let active=null;
  async function initialize(options){
    const {host,institution,isCurrent=()=>true}=options;
    if(!host)return;
    active?.dispose();
    let disposed=false,generation=0,child=null,switching=false;
    let selected=selections.get(institution.institution_id)||'phishing';
    const valid=()=>!disposed&&isCurrent()&&host.isConnected!==false;
    const controller={canLeave:async()=>!child?.canLeave||await child.canLeave(),hasUnsavedChanges:()=>Boolean(child?.hasUnsavedChanges?.()),isSaving:()=>Boolean(child?.isSaving?.()),dispose(){disposed=true;generation++;child?.dispose?.();child=null;if(active===controller)active=null;}};
    active=controller;
    host.innerHTML='<div class="institution-service-layout review-materials-layout"><nav class="institution-service-modules" aria-label="审核材料服务模块">'+modules.map(([code,label])=>'<button type="button" class="service-module-button" data-review-module="'+code+'"><span>'+label+'</span><small>审核资料与配置</small></button>').join('')+'</nav><div class="institution-service-content" data-review-content></div></div>';
    const content=host.querySelector('[data-review-content]');
    const mount=async(code)=>{
      if(!valid())return;
      const version=++generation;
      selected=code;selections.set(institution.institution_id,code);
      child?.dispose?.();child=null;
      host.querySelectorAll('[data-review-module]').forEach(button=>{button.classList.toggle('active',button.dataset.reviewModule===code);button.setAttribute('aria-pressed',String(button.dataset.reviewModule===code));});
      content.innerHTML='<div class="boot" role="status">正在加载审核材料…</div>';
      const current=()=>valid()&&version===generation&&selected===code;
      try{
        const component=code==='phishing'?globalThis.UICInstitutionSkills:globalThis.UICInstitutionAppReview;
        if(!component?.initialize)throw Error('审核材料组件未加载');
        const result=await component.initialize({...options,host:content,isCurrent:current,onController:result=>{if(current())child=result;else result?.dispose?.();}});
        if(current())child=result;else result?.dispose?.();
      }catch(error){if(current()){content.innerHTML='<div class="task-mode-warning" role="alert">审核材料加载失败，请重新选择模块重试。</div>';options.toast?.(error.message,true);}}
    };
    host.querySelectorAll('[data-review-module]').forEach(button=>button.onclick=async()=>{
      if(!valid()||switching)return;
      if(button.dataset.reviewModule===selected&&child)return;
      if(child?.canLeave&&!await child.canLeave())return;
      switching=true;try{await mount(button.dataset.reviewModule);}finally{switching=false;}
    });
    await mount(selected);
    return controller;
  }
  const assetController=()=>globalThis.UICInstitutionServiceRecords;
  return {initialize,canLeave:async()=>active?await active.canLeave():await assetController()?.canLeave?.()??true,hasUnsavedChanges:()=>Boolean(active?.hasUnsavedChanges()||assetController()?.hasUnsavedChanges?.()),isSaving:()=>Boolean(active?.isSaving()||assetController()?.isSaving?.()),disposeActive(){active?.dispose();assetController()?.disposeActive?.();}};
});
