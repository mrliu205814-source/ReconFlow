(function (root, factory) {
  'use strict';
  const exports = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = exports;
  if (root) root.UICInstitutionSkills = exports;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const rowsFor = skills => [
    {kind:'dedicated', label:'机构专属 Skill', ...skills.dedicated,
      scope:skills.dedicated.inherited ? `继承自 ${skills.dedicated.source_institution_name}` : (skills.dedicated.present ? '本机构维护' : '未设置')},
  ];

  async function initialize({host:explicitHost, api, escapeHtml, toast, institution, isCurrent: isInstitutionCurrent = () => true}) {
    const host = explicitHost || document.querySelector('#orgTabBody');
    if (!host) return;
    let disposed=false,editor=null,editorBaseline='',savingSkill=false;
    const isCurrent = () => !disposed && isInstitutionCurrent() && host.isConnected!==false && (Boolean(explicitHost) || document.querySelector('#orgTabBody') === host);
    const path = `/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/skills`;
    const settingsPath = `/api/uic/institutions/${encodeURIComponent(institution.institution_id)}/phishing-review-settings`;
    const [result, settingsResult] = await Promise.all([api(path), api(settingsPath)]);
    if (!isCurrent()) return {canLeave:async()=>true,dispose(){disposed=true;}};
    let skills = result.skills;
    let settings = settingsResult.settings;
    let draftAutoUploadEnabled = settings.auto_upload_enabled;
    let savingSettings = false;
    const safe = value => escapeHtml(String(value ?? ''));
    const editorValue=()=>editor?JSON.stringify([editor.querySelector('[name="filename"]').value,editor.querySelector('[name="content_md"]').value]):'';
    const dirty=()=>Boolean(draftAutoUploadEnabled!==settings.auto_upload_enabled||(editor&&editorValue()!==editorBaseline));
    const confirmLeave=()=>!savingSettings&&!savingSkill&&(!dirty()||globalThis.confirm?.('有未保存的钓鱼审核材料，确定放弃这些修改吗？')===true);
    const controller={hasUnsavedChanges:dirty,isSaving:()=>savingSettings||savingSkill,canLeave:async()=>confirmLeave(),dispose(){disposed=true;editor?.close();editor?.remove();editor=null;}};

    const render = () => {
      if (!isCurrent()) return;
      const currentCheckbox = host.querySelector('[data-phishing-auto-upload]');
      if (currentCheckbox && !savingSettings) draftAutoUploadEnabled = currentCheckbox.checked;
      host.innerHTML = `<section class="skill-section"><div class="config-title"><div><h3>钓鱼网站审核材料</h3></div></div>
        <div class="phishing-settings-card"><label class="phishing-settings-toggle"><input type="checkbox" data-phishing-auto-upload ${draftAutoUploadEnabled ? 'checked' : ''} ${settings.can_edit && !savingSettings ? '' : 'disabled'}><span>自动上传至 OPS 平台</span></label>
          <p class="hint">此设置随钓鱼网站审核任务下发，审核服务器据此控制是否自动上传至 OPS 平台。</p><p class="hint">此设置仅属于当前机构，与上级机构及共用材料独立。</p>
          <button type="button" class="button" data-phishing-settings-save ${settings.can_edit && !savingSettings ? '' : 'disabled'}>${savingSettings ? '保存中…' : '保存设置'}</button></div>
        <div class="skill-file-list">${rowsFor(skills).map(row => `<button type="button" class="skill-file-row" data-skill-kind="${row.kind}">
          <span class="skill-file-icon" aria-hidden="true">MD</span><span class="skill-file-info"><strong>${safe(row.filename || '机构专属Skill.md')}</strong><small>${safe(row.label)} · ${safe(row.scope)}</small></span>
          <span class="skill-file-state">${row.present ? '查看' : (skills.can_edit ? '添加' : '暂无文件')}</span></button>`).join('')}</div>
        <p class="skill-footnote">审核任务只附带本机构自建或明确继承的专属 Skill。未设置时直接提交其他审核材料。</p></section>`;
      host.querySelectorAll('[data-skill-kind]').forEach(button => button.onclick = openEditor);
      const checkbox = host.querySelector('[data-phishing-auto-upload]');
      const saveButton = host.querySelector('[data-phishing-settings-save]');
      checkbox.onchange = () => { draftAutoUploadEnabled = checkbox.checked; };
      saveButton.onclick = async () => {
        if (!isCurrent() || !settings.can_edit || savingSettings) return;
        draftAutoUploadEnabled = checkbox.checked;
        savingSettings = true;
        checkbox.disabled = true;
        saveButton.disabled = true;
        saveButton.textContent = '保存中…';
        try {
          const saved = await api(settingsPath, {method:'PUT', body:{auto_upload_enabled:draftAutoUploadEnabled, expected_revision:settings.revision}});
          if (!isCurrent()) return;
          settings = saved.settings;
          draftAutoUploadEnabled = settings.auto_upload_enabled;
          if (isCurrent()) toast('审核设置已保存');
        } catch (error) {
          if (isCurrent()) toast(error.message || '保存失败，请刷新后重试', true);
        } finally {
          savingSettings = false;
          if(isCurrent()){
            checkbox.disabled = !settings.can_edit;
            saveButton.disabled = !settings.can_edit;
            saveButton.textContent = '保存设置';
            render();
          }
        }
      };
    };

    function openEditor() {
      if(!isCurrent()||editor)return;
      const row = skills.dedicated;
      const impact = row.inherited ? `此文件继承自 ${row.source_institution_name}。保存后来源机构和引用机构都会使用新版本。`
        : '修改将在本机构及已继承此文件的子机构下次生成审核包时生效。';
      const affected = row.affected_institutions?.length > 1
        ? `<div class="skill-affected">当前共用：${row.affected_institutions.map(item => safe(item.name)).join('、')}</div>` : '';
      const dialog = document.createElement('dialog');
      dialog.className = 'uic-dialog skill-dialog';
      dialog.innerHTML = `<form method="dialog" class="skill-dialog-card"><div class="dialog-head"><div><h2>机构专属 Skill</h2><p>${safe(impact)}</p></div><button type="button" class="icon-button" data-skill-close aria-label="关闭">×</button></div>
        <div class="dialog-body"><label class="field"><span>文件名</span><input class="input" name="filename" maxlength="150" ${skills.can_edit ? '' : 'readonly'}></label>
        <label class="field"><span>Markdown 内容</span><textarea class="input skill-content" name="content_md" ${skills.can_edit ? '' : 'readonly'}></textarea></label>${affected}
        <div class="skill-version">${row.present ? `版本 ${Number(row.version)} · 更新于 ${safe(row.updated_at || '—')}` : '尚未添加文件'}</div></div>
        <div class="dialog-actions"><button type="button" class="button secondary" data-skill-close>关闭</button>${skills.can_edit ? '<button type="submit" class="button">保存 Skill</button>' : ''}</div></form>`;
      document.body.appendChild(dialog);
      editor=dialog;
      dialog.querySelector('[name="filename"]').value = row.filename || '机构专属Skill.md';
      dialog.querySelector('[name="content_md"]').value = row.content_md || '';
      editorBaseline=editorValue();
      const close = () => {if(savingSkill)return;if(editorValue()!==editorBaseline&&globalThis.confirm?.('有未保存的 Skill 修改，确定放弃吗？')!==true)return;dialog.close();};
      dialog.querySelectorAll('[data-skill-close]').forEach(button => button.onclick = close);
      dialog.addEventListener('close', () => {dialog.remove();if(editor===dialog)editor=null;}, {once:true});
      dialog.oncancel=event=>{event.preventDefault();close();};
      dialog.querySelector('form').onsubmit = async event => {
        event.preventDefault();
        if (!isCurrent() || !skills.can_edit || savingSkill) return;
        const filename = dialog.querySelector('[name="filename"]').value.trim();
        const content_md = dialog.querySelector('[name="content_md"]').value;
        savingSkill=true;
        const submit=dialog.querySelector('[type="submit"]');if(submit)submit.disabled=true;
        try {
          const saved = await api(`${path}/dedicated`, {method:'PUT', body:{filename, content_md, expected_version:row.version}});
          if(!isCurrent())return;
          skills = saved.skills;
          dialog.close();
          render();
          toast('Skill 已保存');
        } catch (error) { if(isCurrent())toast(error.message || '保存失败，请刷新后重试', true); }
        finally{savingSkill=false;if(isCurrent()&&submit)submit.disabled=false;}
      };
      dialog.showModal();
    }
    render();
    return controller;
  }

  return {rowsFor, initialize};
});
