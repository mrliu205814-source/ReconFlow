(function(root) {
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});

  const inbox = '/api/uic/profile-sync';
  const endpoint = inbox+'/batches';
  const labels = {pending:'待审核', rejected:'未通过', approved:'已通过'};
  const mediaLabels = {add:'新增图片',replace:'替换图片',delete:'删除图片'};
  const fieldLabels = {
    chinese_full_name:'机构全称',chinese_short_name:'简称',traditional_full_name:'繁体全称',
    traditional_short_name:'繁体简称',english_full_name:'英文全称',english_short_name:'英文简称',
    aliases:'俗称与曾用名',official_domains:'官方域名',official_emails:'官方邮箱',phones:'机构电话',
    unified_social_credit_code:'统一社会信用代码',address:'地址',summary:'机构简介'
  };
  let disposeCurrent = null;

  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (className) el.className = className;
    return el;
  }
  function button(label, action, style='button secondary small') {
    const el = node('button', label, style);
    el.type = 'button';
    el.onclick = action;
    return el;
  }
  function mount({button:trigger, api, formatTime, isCurrent, canManage=false, onApproved}) {
    disposeCurrent?.();
    if (!trigger) return;
    let dialog = null, sequence = 0, tab = 'pending', page = 1, submitting = false;
    const imageUrls = new Map();
    let disposed=false, badgeRequest=0;
    let tabCounts = {};
    function updateTabCounts() {
      for (const control of dialog?.querySelectorAll('[data-tab]') || []) {
        const key = control.dataset.tab, value = tabCounts[key+'_count'];
        control.textContent = Number.isSafeInteger(value) ? labels[key]+' '+value : labels[key];
      }
    }
    async function refreshBadge() {
      if (disposed || !isCurrent() || document.hidden) return;
      const request=++badgeRequest;
      try {
        const data=await api(inbox+'/summary');
        if (disposed || request!==badgeRequest || !isCurrent() || !trigger.isConnected) return;
        tabCounts = data;
        updateTabCounts();
        const count=data.pending_count;
        if (!Number.isSafeInteger(count) || count<0) return;
        trigger.replaceChildren('机构信息同步');
        trigger.classList.toggle('alert',count>0);
        if (count>0) trigger.append(node('span',count));
        trigger.title=count ? `待审核 ${count} 批` : '当前没有待审核批次';
        trigger.setAttribute('aria-label',count ? `机构信息同步，待审核 ${count} 批` : '机构信息同步');
      } catch (_) {
        if (!disposed && request===badgeRequest && isCurrent()) trigger.title='待审核数量暂未更新';
      }
    }
    const badgeTimer=root.setInterval(refreshBadge,60000);
    document.addEventListener('visibilitychange',refreshBadge);
    void refreshBadge();
    function clearImages(container = dialog) {
      for (const [url, preview] of imageUrls) {
        if (container?.contains(preview)) {
          URL.revokeObjectURL(url);
          imageUrls.delete(url);
        }
      }
    }
    function close() {
      sequence++;
      clearImages();
      dialog?.remove();
      dialog = null;
      submitting = false;
    }
    function open() {
      if (dialog || !isCurrent()) return;
      tab = 'pending';
      page = 1;
      dialog = node('dialog', null, 'uic-dialog profile-sync-dialog');
      dialog.setAttribute('aria-label','机构信息同步');
      dialog.innerHTML = `<div class="modal-head"><h2>机构信息同步</h2><button class="icon-button" type="button" aria-label="关闭">×</button></div>
        <div class="ops-sync-tabs"></div><div class="profile-sync-result" role="status" hidden></div><div class="profile-sync-content" aria-live="polite"></div>`;
      dialog.querySelector('.icon-button').onclick = () => { if (!submitting) close(); };
      dialog.oncancel = event => { event.preventDefault(); if (!submitting) close(); };
      const tabs = dialog.querySelector('.ops-sync-tabs'), body = dialog.querySelector('.profile-sync-content');
      const resultNotice = dialog.querySelector('.profile-sync-result');
      function current(request) { return sequence === request && dialog?.isConnected && isCurrent(); }
      const expanded = new Map();
      const filters=node('form',null,'profile-sync-filters');
      filters.setAttribute('role','search');
      const search=node('input',null,'input');
      search.type='search'; search.maxLength=512;
      search.setAttribute('aria-label','机构名称');
      search.placeholder='机构名称';
      const submitSearch=node('button','搜索','button small');
      submitSearch.type='submit';
      filters.append(search,submitSearch,button('重置',()=>{ search.value=''; applySearch(); }),
        button('刷新',()=>{ if (!submitting) { void refreshBadge(); void loadList(); } }));
      tabs.after(filters);
      const selected = new Map();
      const pageGroups = new Map();
      let selecting = false;
      const toolbar = node('div',null,'profile-sync-selection button-row');
      const count = node('span',null,'muted');
      count.setAttribute('aria-live','polite');
      const selectAll = button('全选本页批次',()=>selectGroups([...pageGroups.keys()]));
      const clear = button('取消选择',()=>{
        selected.clear();
        updateSelection();
      });
      const bulkReason = node('input',null,'input');
      bulkReason.type='text';
      bulkReason.maxLength=2000;
      bulkReason.setAttribute('aria-label','批量驳回原因（选填）');
      bulkReason.placeholder='批量驳回原因（选填）';
      const approve = button('批量通过',()=>decide([...selected.values()],'approve'),'button small');
      const reject = button('批量驳回',()=>decide([...selected.values()],'reject',bulkReason.value.trim()),'button danger small');
      const remove = button('批量删除',()=>removeEntries([...selected.values()]),'button danger small');
      toolbar.append(count,selectAll,clear,bulkReason,approve,reject,remove);
      function removeEntries(entries) {
        if (!canManage || submitting || selecting || !entries.length) return;
        const message = tab === 'pending'
          ? '确定删除所选 '+entries.length+' 批待审核记录？这些批次将退出审核，资料不会写入机构库。'
          : '从「'+labels[tab]+'」删除 '+entries.length+' 批同步记录？已写入的机构资料会保留。';
        if (root.confirm(message)) {
          void decide(entries,'delete');
        }
      }
      if (canManage) filters.after(toolbar);
      function updateSelection() {
        if (!canManage) return;
        const history = tab !== 'pending';
        approve.hidden = reject.hidden = bulkReason.hidden = history;
        count.textContent = '已选 '+selected.size+' 批';
        const locked = selecting || submitting;
        const groupCounts = new Map();
        for (const {detail} of selected.values()) {
          const id = detail.institution_id;
          groupCounts.set(id,(groupCounts.get(id) || 0)+1);
        }
        let allSelected = pageGroups.size > 0;
        for (const [id, {group, checkbox}] of pageGroups) {
          const count = groupCounts.get(id) || 0;
          const complete = count >= group.batch_count;
          allSelected &&= complete;
          checkbox.disabled = locked;
          if (!selecting) {
            checkbox.checked = complete;
            checkbox.indeterminate = count > 0 && !complete;
          }
        }
        for (const checkbox of body.querySelectorAll('.profile-sync-batch-select input')) {
          checkbox.checked = selected.has(checkbox.dataset.batch);
          checkbox.disabled = locked;
        }
        selectAll.disabled = locked || !pageGroups.size || allSelected;
        approve.disabled = reject.disabled = remove.disabled = clear.disabled = locked || !selected.size;
        bulkReason.disabled = locked || !selected.size;
      }
      async function selectGroups(ids) {
        if (!canManage || selecting || submitting || !ids.length) return;
        const request = sequence;
        selecting = true;
        updateSelection();
        const params = new URLSearchParams({q:query,status:tab});
        for (const id of ids) params.append('institution_id',id);
        try {
          const data = await api(inbox+'/selection?'+params);
          if (!current(request)) return;
          const targets = new Set(ids);
          for (const [id,{detail}] of selected) {
            if (targets.has(detail.institution_id)) selected.delete(id);
          }
          for (const detail of data.items) selected.set(detail.batch_id,{detail});
        } catch (err) {
          if (current(request)) {
            resultNotice.textContent = '选择批次失败。'+err.message;
            resultNotice.hidden = false;
          }
        } finally {
          if (current(request)) {
            selecting = false;
            updateSelection();
          }
        }
      }
      let query='';
      function applySearch() {
        if (submitting) return;
        query=search.value.trim(); page=1;
        expanded.clear(); resultNotice.hidden=true;
        void loadList();
      }
      filters.onsubmit=event=>{ event.preventDefault(); applySearch(); };
      for (const [key,label] of Object.entries(labels)) {
        const control=button(label,()=>{
          if (submitting) return;
          resultNotice.hidden=true; tab=key; page=1;
          expanded.clear(); void loadList();
        },'tab');
        control.dataset.tab=key;
        tabs.append(control);
      }
      updateTabCounts();
      function error(message,retry,target=body) {
        const notice=node('p',message,'task-row-error');
        notice.setAttribute('role','alert');
        if (retry) notice.append(' ',button('重试',retry));
        target.append(notice);
      }
      function params(number, size=20) {
        const result=new URLSearchParams({status:tab,page:String(number),page_size:String(size)});
        if (query) result.set('q',query);
        return result;
      }
      function pageControl(number,data,unit,go) {
        const pages=Math.max(1,Math.ceil(data.total/data.page_size));
        const pager=node('div',null,'button-row profile-sync-pager');
        const prev=button('上一页',()=>go(number-1)), next=button('下一页',()=>go(number+1));
        prev.disabled=number<=1; next.disabled=number>=pages;
        pager.append(prev,node('span',`第 ${number} / ${pages} 页，共 ${data.total} ${unit}`),next);
        return pager;
      }
      function renderGroup(group,request) {
        const id=group.institution_id, section=node('section',null,'profile-sync-group');
        section.dataset.profileGroup=id;
        const header=node('div',null,'profile-sync-group-head'), identity=node('div',null,'profile-sync-group-identity');
        const title = node('div');
        title.append(node('h3',group.institution_name));
        const actions = Object.entries(mediaLabels)
          .filter(([key]) => group.media_actions?.[key] > 0)
          .map(([key,label]) => label+' '+group.media_actions[key]+' 批');
        if (actions.length) title.append(node('small',actions.join(' · ')));
        identity.append(title);
        const summary=node('div',null,'profile-sync-group-meta');
        summary.append(node('strong',group.batch_count+' 批'));
        if (group.last_received_at) summary.append(node('small','最近接收 '+formatTime(group.last_received_at)));
        const batches=node('div',null,'profile-sync-group-batches');
        const toggle=button('展开批次',()=>{
          if (expanded.has(id)) expanded.delete(id);
          else expanded.set(id,{page:1});
          update();
        });
        if (canManage) {
          const checkbox = node('input');
          checkbox.type = 'checkbox';
          checkbox.setAttribute('aria-label','选择'+group.institution_name+'的全部'+labels[tab]+'批次');
          checkbox.onchange = () => {
            if (checkbox.checked) void selectGroups([id]);
            else {
              for (const [batchId,{detail}] of selected) {
                if (detail.institution_id === id) selected.delete(batchId);
              }
              updateSelection();
            }
          };
          identity.prepend(checkbox);
          pageGroups.set(id,{group,checkbox});
        }
        header.append(identity,summary,toggle); section.append(header,batches); body.append(section);
        let childRequest=0;
        function update() {
          const entry=expanded.get(id);
          toggle.textContent=entry?'收起批次':'展开批次';
          toggle.setAttribute('aria-expanded',String(Boolean(entry)));
          batches.hidden=!entry;
          if (entry) void loadBatches(entry);
          else {
            clearImages(batches);
            batches.replaceChildren();
            updateSelection();
          }
        }
        async function loadBatches(entry) {
          const localRequest=++childRequest;
          const active=()=>current(request) && batches.isConnected && expanded.get(id)===entry && localRequest===childRequest;
          const searchParams=params(entry.page,5);
          searchParams.set('institution_id',id);
          clearImages(batches);
          batches.replaceChildren(node('p','正在加载批次…','muted'));
          updateSelection();
          try {
            const data=await api(`${endpoint}?${searchParams}`);
            if (!active()) return;
            const last=Math.max(1,Math.ceil(data.total/data.page_size));
            if (!data.items.length && entry.page>last) { entry.page=last; return loadBatches(entry); }
            batches.replaceChildren();
            if (!data.items.length) { batches.append(node('p','暂无匹配的批次。','empty')); return; }
            for (const item of data.items) {
              const card=node('article',null,'profile-sync-batch');
              batches.append(card);
              void loadDetail(item,card,active);
            }
            if (last>1) batches.append(pageControl(entry.page,data,'批',next=>{entry.page=next;void loadBatches(entry);}));
          } catch (err) {
            if (active()) { batches.replaceChildren(); error(err.message,()=>loadBatches(entry),batches); }
          }
        }
        update();
      }
      async function loadList() {
        clearImages(body);
        pageGroups.clear();
        selected.clear();
        selecting = false;
        const request=++sequence;
        for (const control of tabs.children) {
          const active=control.dataset.tab===tab;
          control.classList.toggle('active',active);
          control.setAttribute('aria-pressed',String(active));
        }
        body.replaceChildren(node('p','正在加载…','muted'));
        updateSelection();
        try {
          const data=await api(`${inbox}/groups?${params(page)}`);
          if (!current(request)) return;
          const last=Math.max(1,Math.ceil(data.total/data.page_size));
          if (!data.items.length && page>last) { page=last; return loadList(); }
          body.replaceChildren();
          if (!data.items.length) {
            body.append(node('p',query?'没有匹配的机构或批次。':`暂无${labels[tab]}记录`,'empty'));
            return;
          }
          for (const group of data.items) renderGroup(group,request);
          updateSelection();
          const pager=pageControl(page,data,'家机构',next=>{page=next;expanded.clear();void loadList();});
          pager.dataset.groupPager=''; body.append(pager);
        } catch (err) {
          if (current(request)) { body.replaceChildren(); error(err.message,loadList); }
        }
      }
      function mediaAction(detail) {
        return detail.media_change?.action || detail.media_action;
      }
      async function decide(entries, decision, reason='') {
        if (!canManage || submitting || selecting || !entries.length) return;
        if (decision === 'approve') {
          const actions = entries.map(({detail}) => mediaAction(detail));
          const changes = actions.filter(action => action === 'replace').length;
          const deletions = actions.filter(action => action === 'delete').length;
          if ((changes || deletions) && !root.confirm(
            `通过后将替换 ${changes} 张、删除 ${deletions} 张机构图片。确认通过所选 ${entries.length} 批资料？`
          )) return;
        }
        const request = sequence;
        submitting = true;
        body.inert = filters.inert = tabs.inert = true;
        updateSelection();
        resultNotice.textContent = '正在处理 '+entries.length+' 批…';
        resultNotice.hidden = false;
        let approved = 0, rejected = 0, invalid = 0, removed = 0;
        const issues = [];
        try {
          for (const {detail} of entries) {
            if (!current(request)) return;
            try {
              const path = endpoint+'/'+encodeURIComponent(detail.batch_id);
              if (decision === 'delete') {
                await api(path+'/visibility?status='+encodeURIComponent(tab),{method:'DELETE'});
                removed++;
                continue;
              }
              const data = {decision,reason};
              if (decision === 'approve' && mediaAction(detail)) data.media_action = mediaAction(detail);
              const result = await api(path+'/decision',{method:'POST',body:data});
              if (result.status === 'approved') approved++;
              else if (decision === 'reject') rejected++;
              else {
                invalid++;
                issues.push(result.reason || '重新校验后，本批未通过');
              }
            } catch (err) {
              const label = [detail.institution_name,detail.created_at && formatTime(detail.created_at)].filter(Boolean).join(' · ');
              issues.push(label+'：'+err.message);
            }
          }
          if (!current(request)) return;
          if (approved) onApproved?.();
          const failed = entries.length - approved - rejected - invalid - removed;
          const summary = [];
          if (removed) summary.push('已删除 '+removed+' 批');
          if (approved) summary.push('已通过 '+approved+' 批');
          if (rejected) summary.push('已驳回 '+rejected+' 批');
          if (invalid) summary.push('重新校验未通过 '+invalid+' 批');
          if (failed) summary.push('处理失败 '+failed+' 批');
          resultNotice.replaceChildren(node('span',summary.join('，')+'。'));
          if (issues.length) {
            const details = node('details');
            details.append(node('summary','查看处理原因'));
            const list = node('ul');
            for (const issue of issues) list.append(node('li',issue));
            details.append(list);
            resultNotice.append(details);
          }
          if (entries.length === 1 && invalid) { tab='rejected'; page=1; expanded.clear(); }
          bulkReason.value = '';
          void refreshBadge();
          await loadList();
        } finally {
          if (body.isConnected) {
            submitting = false;
            body.inert = filters.inert = tabs.inert = false;
            updateSelection();
          }
        }
      }
      function openRules(platform) {
        const preview = node('dialog',null,'uic-dialog profile-sync-rules-dialog');
        preview.setAttribute('aria-label','语法限制');
        const head = node('div',null,'modal-head');
        const closeButton = button('×',()=>preview.close(),'icon-button');
        closeButton.setAttribute('aria-label','关闭语法限制');
        head.append(node('h2','语法限制'),closeButton);
        const host = node('div',null,'profile-sync-rules-content');
        preview.append(head,host);
        preview.onclose = () => preview.remove();
        dialog.append(preview);
        preview.showModal();
        void root.UICSyntaxRules.render({host,api,platform,canManage:false,platformOnly:true});
      }
      async function loadDetail(item, card, active) {
        const base = endpoint+'/'+encodeURIComponent(item.batch_id);
        card.replaceChildren(node('p','正在加载资料…','muted'));
        try {
          const detail = await api(base);
          if (!active()) return;
          card.replaceChildren();
          const reviewable = canManage && tab === 'pending' && detail.status === 'pending' && detail.can_review;
          const stamp = [];
          if (item.created_at) stamp.push('接收 '+formatTime(item.created_at));
          stamp.push('批次'+labels[detail.status]);
          if (detail.reviewed_at) stamp.push('审核 '+formatTime(detail.reviewed_at));
          if (detail.reviewer_id) stamp.push('人工审核');
          else if (detail.status === 'rejected') stamp.push('审核人 系统');
          if (tab === 'rejected' && detail.status !== 'rejected') stamp.push('语句审核人 系统');
          const header = node('div',null,'profile-sync-batch-head');
          if (canManage && (reviewable || tab !== 'pending')) {
            const label = node('label',null,'profile-sync-batch-select');
            const checkbox = node('input');
            checkbox.type = 'checkbox';
            checkbox.dataset.batch = detail.batch_id;
            checkbox.onchange = () => {
              if (checkbox.checked) selected.set(detail.batch_id,{detail});
              else selected.delete(detail.batch_id);
              updateSelection();
            };
            label.append(checkbox,'选择此批');
            header.append(label);
          }
          header.append(node('small',stamp.join(' · '),'muted'));
          if (canManage && detail.download) {
            const snapshot = detail.download.kind === 'snapshot';
            if (snapshot) header.append(node('small','原文件未留存','muted'));
            const download = button(snapshot ? '下载审核快照' : '下载源文件', async () => {
              download.disabled = true;
              try {
                const blob = await api(base+'/download', {responseType:'blob'});
                if (!active()) return;
                const url = URL.createObjectURL(blob), link = node('a');
                link.href = url;
                link.download = detail.download.filename;
                document.body.append(link);
                try { link.click(); } finally {
                  link.remove();
                  root.setTimeout(()=>URL.revokeObjectURL(url), 1000);
                }
              } catch (err) {
                if (active()) error('下载失败。'+err.message, undefined, card);
              } finally {
                if (active()) download.disabled = false;
              }
            });
            header.append(download);
          }
          card.append(header);
          updateSelection();
          if (detail.reason) card.append(node('p','原因：'+detail.reason));
          function section(title) {
            const box = node('section',null,'profile-sync-section');
            box.append(node('h4',title)); card.append(box); return box;
          }
          const onlyInvalid = tab === 'rejected' && detail.status !== 'rejected';
          if (!onlyInvalid) {
            const fields = Object.entries(detail.profile_fields || {});
            if (fields.length) {
              const box = section('公共资料'), dl = node('dl');
              for (const [key,values] of fields) {
                dl.append(node('dt',fieldLabels[key] || key),node('dd',Array.isArray(values)?values.join('\n'):values));
              }
              box.append(dl);
            }
            if (detail.keywords?.length) section('钓鱼普通关键词').append(node('p',detail.keywords.join('\n')));
            if (detail.images?.length) {
              const change = detail.media_change;
              const box = section(mediaLabels[change?.action] || (detail.status === 'pending' ? '新增图片' : '图片'));
              for (const img of detail.images) {
                let role = '';
                if (change?.before_image_id === img.image_id) {
                  role = change.action === 'delete' ? '待删除 · ' : '原图 · ';
                } else if (change?.after_image_id === img.image_id) {
                  role = '新图 · ';
                }
                const figure = node('figure'), caption = node('figcaption',`${role}${img.kind === 'logo' ? 'Logo' : 'Icon'} · ${img.filename}`);
                const view = button('查看图片', async () => {
                  view.disabled = true;
                  try {
                    const blob = await api(`${base}/images/${encodeURIComponent(img.image_id)}`, {responseType:'blob'});
                    if (!active()) return;
                    const url = URL.createObjectURL(blob), preview = node('img');
                    imageUrls.set(url,preview); preview.src = url; preview.alt = img.filename;
                    figure.append(preview); view.remove();
                  } catch (err) { if (active()) { view.disabled = false; error(err.message,undefined,figure); } }
                });
                figure.append(caption,view); box.append(figure);
              }
            }
          }
          function querySection(title, queries, rejected) {
            if (!queries?.length) return;
            const box = section(title);
            for (const query of queries) {
              const item = node('article',null,'profile-sync-query');
              item.append(node('strong',surveyPlatforms.label(query.platform || query.platform_label,query.platform_label)),node('pre',query.query_text));
              if (query.description) item.append(node('p',query.description,'muted'));
              if (rejected) {
                const reasons = node('ul');
                for (const violation of query.violations || []) reasons.append(node('li',violation.message));
                item.append(reasons);
                if ((query.violations || []).some(reason=>reason.kind==='unsupported_platform')) {
                  box.append(item);
                  continue;
                }
                item.append(button('查看语法限制',()=>openRules(query.platform)));
              }
              box.append(item);
            }
          }
          if (!onlyInvalid) querySection('合规测绘语句',detail.accepted_queries,false);
          querySection('系统未通过的语句',detail.rejected_queries,true);
          if (reviewable) {
            const box = section('整批审核');
            const note = node('label','驳回原因（选填）','field'), input = node('textarea',null,'input');
            input.maxLength=2000;
            note.append(input); box.append(note);
            const actions = node('div',null,'button-row');
            actions.append(
              button('整批通过',()=>decide([{detail}],'approve'),'button small'),
              button('整批驳回',()=>decide([{detail}],'reject',input.value.trim()),'button danger small'),
              button('删除此批',()=>removeEntries([{detail}]),'button danger small')
            );
            box.append(actions);
          } else if (canManage && tab !== 'pending') {
            card.append(button('删除此批',()=>removeEntries([{detail}]),'button danger small'));
          }
        } catch (err) {
          if (active()) { card.replaceChildren(); error(err.message,()=>loadDetail(item,card,active),card); }
        }
      }
      document.body.append(dialog);
      dialog.showModal();
      void refreshBadge();
      void loadList();
    }
    trigger.onclick = open;
    disposeCurrent = () => {
      disposed=true;
      root.clearInterval(badgeTimer);
      document.removeEventListener('visibilitychange',refreshBadge);
      trigger.onclick=null;
      close();
      disposeCurrent=null;
    };
  }
  root.UICProfileSync = {mount,dispose:()=>disposeCurrent?.()};
})(window);
