(function (root, factory) {
  'use strict';
  const exports = factory();
  if (typeof module === 'object' && module.exports) module.exports = exports;
  else if (root.UICLayoutSwitch && typeof state !== 'undefined') {
    exports.install(root, root.document, {
      state: () => state,
      taskBusy: () => (typeof taskEditorController !== 'undefined' && Boolean(taskEditorController?.isBusy?.())) || (typeof isOpsReviewProcessingBusy === 'function' && isOpsReviewProcessingBusy()),
      taskDirty: () => (typeof taskEditorDirty !== 'undefined' && taskEditorDirty) || (typeof taskEditorController !== 'undefined' && Boolean(taskEditorController?.isDirty?.())),
      replaceApi: wrapper => { api = wrapper(api); },
      replaceMount: wrapper => { mountShell = wrapper(mountShell); },
      replaceShell: wrapper => { renderShell = wrapper(renderShell); }
    });
  }
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';
  function createPendingGuard({isBusinessWrite,isBlocked,blockedMessage = () => '旧版布局保留期限已结束，请进入新版后继续操作。',onChange = () => {},onSaved = () => {}}) {
    let pending = 0;
    function wrap(original) {
      return async function (path, options = {}) {
        const writing = isBusinessWrite(path,options);
        if (writing && isBlocked()) throw new Error(blockedMessage());
        if (writing) { pending++; onChange(); }
        try {
          const result = await original.apply(this,arguments);
          if (writing) onSaved(result);
          return result;
        } finally { if (writing) { pending--; onChange(); } }
      };
    }
    return {wrap,isBusy:()=>pending > 0};
  }
  function install(view,doc,hooks) {
    const toolkit = view.UICLayoutSwitch;
    const legacy = new URLSearchParams(view.location.search).get('layout') === 'legacy';
    const currentLayout = legacy ? 'legacy' : 'new', tracker = toolkit.createDirtyTracker();
    const buttonBaseline = new WeakMap();
    const inertBeforeBlock = new Map();
    let initializedAccount = null, control = null, overlay = null, blocked = false, deadlineTimer = null, pendingMonitorTab = null, pendingMonitorReady = false, activeSubmit = null;
    function forms() { return Array.from(doc.querySelectorAll('form')); }
    function account() { const user = hooks.state().user; return user?.user_id ?? user?.id ?? null; }
    function syncAccount() {
      if(account()!=null)return true;
      if(overlay)releaseBlocker();else blocked=false;
      initializedAccount=null;pendingMonitorTab=null;pendingMonitorReady=false;activeSubmit=null;
      if(control){control.remove();control=null;}
      view.clearTimeout(deadlineTimer);deadlineTimer=null;
      const auth=legacy&&doc.querySelector('#authForm');
      if(auth&&!auth.querySelector('[data-layout-auth-new]')){
        const link=doc.createElement('a');link.href='/uic/?layout=new';link.className='button secondary';link.dataset.layoutAuthNew='';link.textContent='使用新版布局登录';
        link.addEventListener('click',event=>{event.preventDefault();void change('new');});
        const status=doc.createElement('span');status.dataset.layoutAuthResult='';status.className='uic-layout-result';status.setAttribute('role','status');auth.append(link,status);
      }
      return false;
    }
    function correctOpsExplanation(){
      const note=doc.querySelector('#opsSyncDialog .modal-head p');
    }
    function capture() {
      for (const form of forms()) {
        tracker.capture(form);
        for (const button of form.querySelectorAll('button[type="submit"],input[type="submit"],button:not([type])')) if (!buttonBaseline.has(button)) buttonBaseline.set(button,Boolean(button.disabled));
      }
    }
    function busy() {
      if (guard.isBusy() || hooks.taskBusy() || view.UICInstitutionReviewMaterials?.isSaving?.()) return true;
      return forms().some(form => Array.from(form.querySelectorAll('button[type="submit"],input[type="submit"],button:not([type])')).some(button => button.disabled && buttonBaseline.get(button) === false));
    }
    function getContext() {
      const current = hooks.state(), result = {...current};
      if (current.page === 'monitor') {
        if(legacy)result.monitorTab=view.UICObservability?.currentMonitorTab?.() || doc.querySelector('[data-monitor-tab].active')?.dataset.monitorTab || 'scheduled';
        else {result.page='system';result.systemTab=view.UICObservability?.currentSystemTab?.() || current.systemTab || 'status';delete result.monitorTab;}
      } else if(current.page!=='system')delete result.systemTab;
      return toolkit.normalizeContext(result);
    }
    function restoreMonitorContext(){
      if(!pendingMonitorTab||!pendingMonitorReady||blocked||!controller.status().legacyAvailable||busy()||account()!==initializedAccount||hooks.state().page!=='monitor')return;
      const target=doc.querySelector(`[data-monitor-tab="${pendingMonitorTab}"]`);
      // The preserved legacy renderer owns its tab in a closure. Wait until its
      // actual handler exists, then use that handler through the normal click path.
      if(!target||typeof target.onclick!=='function')return;
      target.click();
      if(target.classList.contains('active')){pendingMonitorTab=null;pendingMonitorReady=false;}
    }
    function report(result) {
      const messages = {busy:'正在提交，请等待真实结果返回后再切换。',unavailable:'无法确认旧版可用，请稍后重试。',pending:'正在处理布局切换。','account-changed':'账号已变化，请重新选择布局。'};
      if (messages[result]) {
        const host = overlay?.querySelector('[data-layout-result]') || control?.querySelector('[data-layout-result]') || doc.querySelector('[data-layout-auth-result]');
        if (host) host.textContent = messages[result];
      }
    }
    async function change(layout) { const result = await controller.switchTo(layout); report(result); if (control?.isConnected) control.querySelector('select').value = currentLayout; }
    function makeControl() {
      const host = doc.querySelector('.top-actions'); if (!host || account() == null) return;
      if (control?.isConnected && host.contains(control)) return;
      control = doc.createElement('div'); control.className = 'uic-layout-switch';
      const label = doc.createElement('label'); label.className = 'uic-layout-switch-label'; label.textContent = '页面布局';
      const select = doc.createElement('select'); select.className = 'uic-layout-select'; select.setAttribute('aria-label','选择页面布局');
      select.addEventListener('change',()=>{void change(select.value);});label.appendChild(select);
      const note = doc.createElement('small'); note.className = 'uic-layout-note'; note.dataset.layoutNote = '';
      const result = doc.createElement('span'); result.className = 'uic-layout-result'; result.dataset.layoutResult = ''; result.setAttribute('role','status');
      control.append(label,note,result); host.appendChild(control); renderControl(controller.status());
    }
    function renderControl(policy) {
      if(!syncAccount())return;
      if(legacy && account()!=null){
        if(!policy.legacyAvailable && !policy.loading)expiry(policy);
        else if(overlay&&!policy.expired)releaseBlocker();
      }
      if (control?.isConnected) {
        const select = control.querySelector('select'), prior = select.value;
        const options = [['new','新版布局']]; if (policy.legacyAvailable || legacy) options.push(['legacy','旧版布局']);
        if (select.options.length !== options.length || !select.options.length) {
          select.replaceChildren(); for (const [value,label] of options) { const option = doc.createElement('option');option.value = value;option.textContent = label;select.appendChild(option); }
        }
        const old = Array.from(select.options).find(option=>option.value==='legacy'); if(old) old.disabled = !policy.legacyAvailable;
        select.value = currentLayout;select.disabled = busy() || policy.loading;
        if (prior !== select.value) control.querySelector('[data-layout-result]').textContent = '';
        const note = control.querySelector('[data-layout-note]');
        note.textContent = policy.loading ? '正在确认旧版可用状态…' : policy.preview && policy.legacyAvailable ? '本地审阅 · 保留期限尚未开始' : policy.legacyAvailable && policy.expiresAt ? `旧版保留至 ${new Date(policy.expiresAt).toLocaleString('zh-CN',{hour12:false})}` : policy.expired ? '旧版保留期限已结束' : '旧版可用状态查询失败，请重试';
        control.hidden = !legacy && policy.expired;
      }
      if (overlay) {
        overlay.querySelector('h2').textContent=policy.expired?'旧版布局保留期限已结束':'旧版可用状态查询失败';
        overlay.querySelector('[data-layout-description]').textContent=policy.expired?'当前页面已停止新的操作。未保存输入仍保留在页面内存中，可先查看并复制非敏感内容，再确认进入新版。':'未能完成旧版可用状态查询，当前页面暂停新的操作。输入仍保留在内存中，可重试确认后继续，也可复制非敏感内容并进入新版。';
        overlay.querySelector('[data-layout-retry]').hidden=policy.expired;
        const button = overlay.querySelector('[data-layout-enter]'); button.disabled = busy();
        overlay.querySelector('[data-layout-pending]').textContent = busy() ? '正在等待已有提交的真实结果，请勿重复提交。' : '已有提交已结束。确认后进入新版继续操作。';
      }
      view.clearTimeout(deadlineTimer);deadlineTimer = null;
      if (!policy.preview && policy.remainingMs > 0) deadlineTimer = view.setTimeout(()=>controller.tick(),Math.min(policy.remainingMs,2147483647));
      restoreMonitorContext();
    }
    function lockBackground() {
      const background=[doc.querySelector('#app'),...doc.querySelectorAll('dialog[open]')];
      for(const node of background)if(node&&node!==overlay){if(!inertBeforeBlock.has(node))inertBeforeBlock.set(node,node.inert);node.inert=true;}
    }
    function releaseBlocker(){
      blocked=false;
      for(const [node,prior]of inertBeforeBlock)node.inert=prior;inertBeforeBlock.clear();
      const blocker=overlay;overlay=null;if(blocker.open)blocker.close?.();blocker.remove();
    }
    function expiry(policy=controller.status()) {
      if(account()==null)return;
      if (overlay) return;
      blocked = true;
      overlay = doc.createElement('dialog');overlay.className = 'uic-layout-expiry';overlay.setAttribute('aria-labelledby','uicLayoutExpiryTitle');overlay.setAttribute('aria-modal','true');
      const panel=doc.createElement('section');panel.className='uic-layout-expiry-panel';
      const heading=doc.createElement('h2');heading.id='uicLayoutExpiryTitle';heading.textContent='旧版布局保留期限已结束';
      const description=doc.createElement('p');description.dataset.layoutDescription='';
      const pending=doc.createElement('p');pending.dataset.layoutPending='';pending.setAttribute('role','status');
      const details=doc.createElement('details'),summary=doc.createElement('summary');summary.textContent='查看可复制的未保存输入';details.appendChild(summary);
      const draft=doc.createElement('textarea');draft.readOnly=true;draft.className='uic-layout-draft';draft.setAttribute('aria-label','可复制的非敏感输入');
      const updateDraft=()=>{draft.value=tracker.draft(forms()).map(item=>`${item.name}: ${item.value}`).join('\n') || '当前没有可复制的非敏感表单内容。';};
      details.addEventListener('toggle',()=>{if(details.open)updateDraft();});updateDraft();details.appendChild(draft);
      const button=doc.createElement('button');button.type='button';button.className='button';button.dataset.layoutEnter='';button.textContent='确认进入新版';button.addEventListener('click',()=>{void change('new');});
      const retry=doc.createElement('button');retry.type='button';retry.className='button secondary';retry.dataset.layoutRetry='';retry.textContent='重试确认旧版可用状态';retry.addEventListener('click',()=>{void controller.refresh();});
      const result=doc.createElement('p');result.dataset.layoutResult='';result.setAttribute('role','status');panel.append(heading,description,pending,details,button,retry,result);overlay.appendChild(panel);doc.body.appendChild(overlay);
      overlay.addEventListener('cancel',event=>event.preventDefault());
      lockBackground();
      if (typeof overlay.showModal === 'function') { try { overlay.showModal(); } catch (_) { overlay.setAttribute('open','');overlay.classList.add('uic-layout-expiry-fallback'); } }
      else {overlay.setAttribute('open','');overlay.classList.add('uic-layout-expiry-fallback');}
      heading.textContent=policy.expired?'旧版布局保留期限已结束':'旧版可用状态查询失败';button.focus();
    }
    const guard = createPendingGuard({isBusinessWrite:toolkit.isBusinessWrite,isBlocked:()=>{controller.tick();return legacy&&account()!=null&&!controller.status().legacyAvailable;},blockedMessage:()=>controller.status().expired?'旧版布局保留期限已结束，请进入新版后继续操作。':'旧版布局可用状态尚未确认，请重试确认后继续操作。',onChange:()=>controller.tick()});
    const controller = toolkit.createController({now:()=>Date.now(),account,currentLayout,
      localStorage:view.localStorage,sessionStorage:view.sessionStorage,getContext,getBusy:busy,canLeave:()=>view.UICInstitutionReviewMaterials?.canLeave?.()??true,getDirty:()=>hooks.taskDirty() || tracker.isDirty(forms().filter(form=>!form.closest?.('[data-review-content]'))),confirm:message=>view.confirm(message),navigate:url=>view.location.assign(url),onPolicy:renderControl,onExpired:expiry,
      readPolicy:async()=>{
        const headers = {},token = hooks.state().token;if(token)headers.Authorization=`Bearer ${token}`;
        const response=await view.fetch('/api/uic/layout-policy',{method:'GET',cache:'no-store',credentials:'same-origin',headers});
        if(!response.ok)throw Error('layout policy unavailable');const result=await response.json();if(result.success===false)throw Error('layout policy unavailable');return result.data;
      }
    });
    hooks.replaceApi(original=>{
      const wrapped=guard.wrap(original);
      return async function(path,options={}) {
        // Only a real form submission can acknowledge that form. Focused auxiliary
        // actions (password reset, toggle, etc.) must retain unrelated dirty inputs.
        const form=activeSubmit;
        let submitted=null,body=options.body;
        if(form&&toolkit.isBusinessWrite(path,options)){
          if(typeof body==='string'){try{body=JSON.parse(body);}catch(_){body=null;}}
          const hasField=name=>body && (typeof body.has==='function'?body.has(name):Object.hasOwn(body,name));
          submitted=new Map(Array.from(tracker.snapshot(form)).filter(([field])=>field.name && hasField(field.name)));
        }
        try{
          const result=await wrapped.apply(this,arguments);
          if(submitted && form?.isConnected) tracker.commit(form,submitted);
          return result;
        }finally{syncAccount();}
      };
    });
    function mounted() { if(account()==null)return;makeControl();capture();void controller.refresh(); }
    hooks.replaceMount(original=>function(){const result=original.apply(this,arguments);mounted();return result;});
    hooks.replaceShell(original=>function(page){
      const id=account();let restore=null;
      if(id!=null&&initializedAccount!==id){
        initializedAccount=id;restore=controller.consumeContext();
        if(restore){Object.assign(hooks.state(),restore);page=restore.page==='system'?'monitor':restore.page;hooks.state().page=page;pendingMonitorTab=legacy?restore.monitorTab:null;pendingMonitorReady=false;
          if(page==='institutions'&&restore.currentOrg&&restore.institutionView!=='list')view.history.replaceState(null,'',`#institutions/${encodeURIComponent(restore.currentOrg)}/${restore.orgTab||'profile'}`);
          if(!legacy&&page==='monitor')view.history.replaceState(null,'',`#monitor/${restore.systemTab||'status'}`);
        }
        let priorAccount=null;
        try{priorAccount=view.sessionStorage.getItem('uic_layout_route_account');view.sessionStorage.setItem('uic_layout_route_account',String(id));}catch(_){}
        const accountChanged=priorAccount!==null&&priorAccount!==String(id);
        if(accountChanged&&!restore){
          Object.assign(hooks.state(),{page:'dashboard',currentOrg:'',orgTab:'profile',institutionView:'list',taskTab:'scheduled',taskCenterTab:'list',systemTab:'status'});
          page='dashboard';view.history.replaceState(null,'','#dashboard');
        }
        const explicit=accountChanged?null:new URLSearchParams(view.location.search).get('layout');
        void controller.refresh().then(policy=>{
          if(id!==account())return;
          if(explicit==='new'||explicit==='legacy'){if(explicit==='new'||policy.legacyAvailable)controller.remember(explicit);}
          else if(controller.preference()!==currentLayout){void change(controller.preference());}
        });
      }
      const result=original.call(this,page);
      Promise.resolve(result).then(()=>{
        if(pendingMonitorTab&&hooks.state().page==='monitor'){pendingMonitorReady=true;restoreMonitorContext();}
        capture();
      }).catch(()=>{});
      return result;
    });
    doc.addEventListener('submit',event=>{activeSubmit=event.target;view.queueMicrotask(()=>{activeSubmit=null;});},true);
    doc.addEventListener('reset',event=>{view.setTimeout(()=>tracker.capture(event.target,undefined,true),0);},true);
    for(const name of ['click','submit','keydown','input','change'])doc.addEventListener(name,event=>{
      syncAccount();
      if(blocked && !overlay?.contains(event.target)){event.preventDefault();event.stopImmediatePropagation();}
    },true);
    const observer=new view.MutationObserver(()=>{
      syncAccount();
      correctOpsExplanation();
      capture();
      if(account()!=null&&(!control?.isConnected||!doc.querySelector('.top-actions')?.contains(control)))mounted();
      if(blocked)lockBackground();
      restoreMonitorContext();
    });observer.observe(doc.body,{childList:true,subtree:true});
    doc.addEventListener('visibilitychange',()=>{if(doc.visibilityState==='visible'&&account()!=null)void controller.refresh();});
    view.addEventListener('pageshow',()=>{if(account()!=null)void controller.refresh();});
    const poll=view.setInterval(()=>{if(doc.visibilityState!=='hidden'&&account()!=null)void controller.refresh();},30000);
    const heartbeat=view.setInterval(()=>{if(syncAccount())controller.tick();},1000);
    view.addEventListener('pagehide',event=>{if(event.persisted)return;view.clearInterval(poll);view.clearInterval(heartbeat);view.clearTimeout(deadlineTimer);observer.disconnect();});
    toolkit.bridge={controller,getContext,getBusy:busy,getDirty:()=>hooks.taskDirty()||Boolean(view.UICInstitutionReviewMaterials?.hasUnsavedChanges?.())||tracker.isDirty(forms())};
    correctOpsExplanation();
    if(account()!=null)mounted();
    return toolkit.bridge;
  }
  return {createPendingGuard,install};
});
