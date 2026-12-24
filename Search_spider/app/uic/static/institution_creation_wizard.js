(function (root, factory) {
  'use strict';
  const exports = factory(root || globalThis);
  if (typeof module === 'object' && module.exports) module.exports = exports;
  if (root) root.UICInstitutionCreationWizard = exports;
})(typeof globalThis !== 'undefined' ? globalThis : this, function (root) {
  'use strict';

  const STEPS = Object.freeze(['基本信息', '服务模块', '时间设置', '确认创建']);
  const moduleStages = new Map([['signed','签约'],['pov_testing','POV'],['testing','测试'],['presales','推广'],['unconfigured','未配置']]);
  const LIST_FIELDS = new Set(['aliases', 'official_domains', 'official_emails', 'phones']);
  const PROFILE_FIELDS = Object.freeze([
    'chinese_full_name', 'chinese_short_name', 'english_full_name', 'english_short_name',
    'unified_social_credit_code', 'address', 'phones', 'official_domains',
    'official_emails', 'aliases', 'summary', 'authorization_status', 'quota_upper_limit',
    'service_start_date', 'service_end_date',
  ]);

  const cleanText = value => String(value == null ? '' : value).trim();
  const clone = value => value == null ? value : JSON.parse(JSON.stringify(value));
  const defaultEscape = value => String(value == null ? '' : value).replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[char]));
  const lineList = value => Array.from(new Set(String(value == null ? '' : value)
    .split(/\r?\n/).map(item => item.trim()).filter(Boolean)));

  function wizardCanSkip(state) {
    const name = cleanText(state?.profile?.enterprise_name);
    return Boolean(
      name
      && ['valid','duplicate'].includes(state?.nameValidation?.status)
      && cleanText(state.nameValidation.value).toLocaleLowerCase() === name.toLocaleLowerCase()
      && !state?.submitting
    );
  }

  function numberOrNull(value) {
    if (value === null || value === undefined || cleanText(value) === '') return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  function normalizedSchedule(schedule) {
    if (!schedule || !cleanText(schedule.kind) || !cleanText(schedule.first_start_at)) return null;
    const helper = root.UICScheduleFrequency;
    const serialized = helper?.serialize ? helper.serialize(schedule) : {
      kind: schedule.kind,
      interval_minutes: schedule.kind === 'interval' ? numberOrNull(schedule.interval_minutes) : null,
      interval_hours: schedule.kind === 'interval_hours' ? numberOrNull(schedule.interval_hours) : null,
      interval_days: schedule.kind === 'interval_days' ? numberOrNull(schedule.interval_days) : null,
      cron_expression: schedule.kind === 'cron' ? String(schedule.cron_expression || '') : null,
    };
    if (serialized.kind === 'interval' && (!Number.isInteger(serialized.interval_minutes) || serialized.interval_minutes < 5)) return null;
    if (serialized.kind === 'interval_hours' && (!Number.isInteger(serialized.interval_hours) || serialized.interval_hours < 1 || serialized.interval_hours > 8760)) return null;
    if (serialized.kind === 'interval_days' && (!Number.isInteger(serialized.interval_days) || serialized.interval_days < 1 || serialized.interval_days > 365)) return null;
    if (serialized.kind === 'cron' && !cleanText(serialized.cron_expression)) return null;
    return {...serialized, first_start_at: cleanText(schedule.first_start_at)};
  }

  function wizardPayload(state) {
    const profile = {enterprise_name: cleanText(state?.profile?.enterprise_name)};
    PROFILE_FIELDS.forEach(field => {
      const value = state?.profile?.[field];
      if (LIST_FIELDS.has(field)) {
        const values = lineList(value);
        if (values.length) profile[field] = values;
      } else if (cleanText(value)) {
        profile[field] = cleanText(value);
      }
    });
    const seen = new Set();
    const modules = (state?.modules || []).filter(module => {
      const code = cleanText(module?.module_code);
      if (!code || module.enabled === false || !module.selected || seen.has(code)) return false;
      seen.add(code);
      return true;
    }).map(module => ({
      module_code: cleanText(module.module_code),
      engagement_status: moduleStages.has(module.engagement_status)
        ? module.engagement_status : 'unconfigured',
      primary_owner_user_id: module.primary_owner_user_id == null || module.primary_owner_user_id === ''
        ? null : Number(module.primary_owner_user_id),
      schedule: normalizedSchedule(module.schedule),
    }));
    return {
      profile,
      parent_institution_id: cleanText(state?.parent_institution_id) || null,
      importance_level: [1, 2, 3, 4, 5].includes(Number(state?.importance_level)) ? Number(state.importance_level) : 1,
      modules,
    };
  }

  function applyScheduleToAll(state, sourceModuleCode) {
    const next = {...state, modules: (state?.modules || []).map(module => ({...module, schedule: clone(module.schedule)}))};
    const source = next.modules.find(module => module.module_code === sourceModuleCode && module.enabled !== false && module.selected);
    if (!source?.schedule) return next;
    next.modules = next.modules.map(module => module.enabled !== false && module.selected
      ? {...module, schedule: clone(source.schedule)} : module);
    return next;
  }

  function assignedModuleCodes(user) {
    const objectCodes = (user?.modules || []).filter(module => module?.enabled !== false)
      .map(module => typeof module === 'string' ? module : module?.module_code);
    return new Set([...(user?.module_codes || []), ...objectCodes].map(cleanText).filter(Boolean));
  }

  function eligibleOwners(users, moduleCode) {
    return (users || []).filter(user => user?.enabled && assignedModuleCodes(user).has(moduleCode));
  }

  function renderOwnerOptions(users, moduleCode, selectedId, escapeHtml = defaultEscape) {
    return `<option value="" ${selectedId == null || selectedId === '' ? 'selected' : ''}>待分配负责人</option>`
      + eligibleOwners(users, moduleCode).map(user => `<option value="${escapeHtml(user.user_id)}" ${Number(selectedId) === Number(user.user_id) ? 'selected' : ''}>${escapeHtml(user.display_name || user.username)}</option>`).join('');
  }

  function validationText(state, escapeHtml) {
    const validation = state.nameValidation || {};
    if (validation.status === 'checking') return '<span class="wizard-validation pending">正在检查机构名称…</span>';
    if (validation.status === 'valid') return '<span class="wizard-validation valid">机构名称可用</span>';
    if (validation.status === 'duplicate') return '<span class="wizard-validation valid">存在同名机构，将创建独立机构</span>';
    if (validation.status === 'error') return `<span class="wizard-validation error">${escapeHtml(validation.message || '名称检查失败，请重试')}</span>`;
    return '<span class="wizard-validation">填写名称后将检查已有同名机构；同名机构各自独立保存</span>';
  }

  function renderBasicInfo(state, escapeHtml) {
    const profile = state.profile || {};
    const value = field => escapeHtml(profile[field] || '');
    const institutions = state.institutions || [];
    const parentOptions = institutions.filter(item => item?.enabled !== false).map(item => {
      const label = (item.path || []).map(node => node.name).join(' / ') || item.org_name || item.name;
      const identityLabel = `${label} · OPS ID: ${item.ops_tenant_id || '未提供'} · 机构 ID: ${item.institution_id}`;
      return `<option value="${escapeHtml(item.institution_id)}" ${String(state.parent_institution_id || '') === String(item.institution_id) ? 'selected' : ''}>${escapeHtml(identityLabel)}</option>`;
    }).join('');
    return `<section class="wizard-step-panel" aria-labelledby="wizardBasicHeading"><div class="wizard-section-heading"><h3 id="wizardBasicHeading">基本信息</h3><p>机构名称必填，其余公共与 OPS 信息可先保留为空。</p></div>
      <div class="wizard-form-grid">
        <div class="field wizard-field-wide"><label for="wizardEnterpriseName">机构名称 <span class="required-mark">*</span></label><input id="wizardEnterpriseName" class="input" name="enterprise_name" value="${value('enterprise_name')}" autocomplete="off" required aria-describedby="wizardNameValidation"><small id="wizardNameValidation">${validationText(state, escapeHtml)}</small></div>
        <div class="field"><label for="wizardParentInstitution">上级机构</label><select id="wizardParentInstitution" class="select" name="parent_institution_id"><option value="">设为一级主机构</option>${parentOptions}</select></div>
        <div class="field"><label for="wizardImportanceLevel">机构重要等级</label><select id="wizardImportanceLevel" class="select" name="importance_level">${[1,2,3,4,5].map(level => `<option value="${level}" ${Number(state.importance_level || 1) === level ? 'selected' : ''}>${level}级${level === 1 ? '（正常）' : ''}</option>`).join('')}</select></div>
      </div>
      <details class="wizard-optional" open><summary>公共机构档案（可选）</summary><div class="wizard-form-grid">
        <div class="field"><label for="wizardChineseFullName">机构中文全称</label><input id="wizardChineseFullName" class="input" name="chinese_full_name" value="${value('chinese_full_name')}"></div>
        <div class="field"><label for="wizardChineseShortName">机构中文简称</label><input id="wizardChineseShortName" class="input" name="chinese_short_name" value="${value('chinese_short_name')}"></div>
        <div class="field"><label for="wizardEnglishFullName">英文全称</label><input id="wizardEnglishFullName" class="input" name="english_full_name" value="${value('english_full_name')}"></div>
        <div class="field"><label for="wizardEnglishShortName">英文简称</label><input id="wizardEnglishShortName" class="input" name="english_short_name" value="${value('english_short_name')}"></div>
        <div class="field"><label for="wizardCreditCode">统一社会信用代码</label><input id="wizardCreditCode" class="input" name="unified_social_credit_code" value="${value('unified_social_credit_code')}"></div>
        <div class="field"><label for="wizardAddress">地址</label><input id="wizardAddress" class="input" name="address" value="${value('address')}"></div>
        <div class="field"><label for="wizardPhones">机构电话（每行一个）</label><textarea id="wizardPhones" class="textarea compact-textarea" name="phones">${value('phones')}</textarea></div>
        <div class="field"><label for="wizardOfficialDomains">官方域名（每行一个）</label><textarea id="wizardOfficialDomains" class="textarea compact-textarea" name="official_domains">${value('official_domains')}</textarea></div>
        <div class="field"><label for="wizardOfficialEmails">官方邮箱（每行一个）</label><textarea id="wizardOfficialEmails" class="textarea compact-textarea" name="official_emails">${value('official_emails')}</textarea></div>
        <div class="field"><label for="wizardAliases">别名 / 俗名（每行一个）</label><textarea id="wizardAliases" class="textarea compact-textarea" name="aliases">${value('aliases')}</textarea></div>
        <div class="field"><label for="wizardSummary">机构简介</label><textarea id="wizardSummary" class="textarea compact-textarea" name="summary">${value('summary')}</textarea></div>
      </div></details>
      <details class="wizard-optional"><summary>OPS 信息（可选）</summary><div class="wizard-form-grid">
        <div class="field"><label for="wizardAuthorizationStatus">授权状态</label><input id="wizardAuthorizationStatus" class="input" name="authorization_status" value="${value('authorization_status')}"></div>
        <div class="field"><label for="wizardQuotaLimit">配额上限</label><input id="wizardQuotaLimit" class="input" name="quota_upper_limit" value="${value('quota_upper_limit')}"></div>
        <div class="field"><label for="wizardServiceStart">服务期开始</label><input id="wizardServiceStart" class="input" type="date" name="service_start_date" value="${value('service_start_date')}"></div>
        <div class="field"><label for="wizardServiceEnd">服务期结束</label><input id="wizardServiceEnd" class="input" type="date" name="service_end_date" value="${value('service_end_date')}"></div>
      </div></details>
    </section>`;
  }

  function renderModules(state, escapeHtml) {
    const rows = (state.modules || []).filter(module => module.enabled !== false).map(module => `<article class="wizard-module-card ${module.selected ? 'selected' : ''}">
      <label class="wizard-module-toggle"><input type="checkbox" data-wizard-module-select="${escapeHtml(module.module_code)}" ${module.selected ? 'checked' : ''}><span><strong>${escapeHtml(module.display_name || module.module_code)}</strong><small>${escapeHtml(module.description || module.module_code)}</small></span></label>
      <div class="wizard-module-controls">
        <div class="field"><label for="wizardEngagement-${escapeHtml(module.module_code)}">签约状态</label><select id="wizardEngagement-${escapeHtml(module.module_code)}" class="select" data-wizard-engagement="${escapeHtml(module.module_code)}" ${module.selected ? '' : 'disabled'}>${[...moduleStages].map(([value,label])=>`<option value="${value}" ${module.engagement_status === value ? 'selected' : ''}>${label}</option>`).join('')}</select></div>
        <div class="field"><label for="wizardOwner-${escapeHtml(module.module_code)}">主要负责人</label><select id="wizardOwner-${escapeHtml(module.module_code)}" class="select" data-wizard-owner="${escapeHtml(module.module_code)}" ${module.selected ? '' : 'disabled'}>${renderOwnerOptions(state.users, module.module_code, module.primary_owner_user_id, escapeHtml)}</select></div>
      </div></article>`).join('');
    return `<section class="wizard-step-panel" aria-labelledby="wizardModulesHeading"><div class="wizard-section-heading"><h3 id="wizardModulesHeading">服务模块</h3><p>仅列出全局启用模块；未选择的模块不会创建服务或任务。</p></div><div class="wizard-module-list">${rows || '<div class="empty">暂无全局启用的服务模块</div>'}</div></section>`;
  }

  function renderScheduleFields(module, escapeHtml) {
    const schedule = module.schedule || {kind: 'daily', first_start_at: ''};
    const helper = root.UICScheduleFrequency;
    const options = helper?.renderOptions ? helper.renderOptions(schedule.kind || 'daily', escapeHtml) : '<option value="daily">1 天一次</option>';
    const visible = helper?.visibleFields ? helper.visibleFields(schedule.kind) : {};
    const code = escapeHtml(module.module_code);
    return `<article class="wizard-schedule-card"><div class="wizard-schedule-head"><label class="wizard-module-toggle"><input type="checkbox" data-wizard-schedule-enabled="${code}" ${module.schedule ? 'checked' : ''}><span><strong>${escapeHtml(module.display_name || module.module_code)}</strong><small>${module.schedule ? '已配置时间' : '时间未完成，可稍后补充'}</small></span></label>${module.schedule ? `<button type="button" class="button secondary small" data-wizard-apply-all="${code}">应用到全部模块</button>` : ''}</div>
      <div class="wizard-form-grid ${module.schedule ? '' : 'wizard-schedule-disabled'}">
        <div class="field"><label for="wizardScheduleKind-${code}">搜索频率</label><select id="wizardScheduleKind-${code}" class="select" data-wizard-schedule-field="kind" data-module-code="${code}" ${module.schedule ? '' : 'disabled'}>${options}</select></div>
        <div class="field"><label for="wizardScheduleStart-${code}">首次任务开始时间</label><input id="wizardScheduleStart-${code}" class="input" type="datetime-local" data-wizard-schedule-field="first_start_at" data-module-code="${code}" value="${escapeHtml(schedule.first_start_at || '')}" ${module.schedule ? 'required' : 'disabled'}></div>
        <div class="field" ${visible.minutes ? '' : 'hidden'}><label for="wizardScheduleMinutes-${code}">间隔分钟数（至少 5 分钟）</label><input id="wizardScheduleMinutes-${code}" class="input" type="number" min="5" step="1" data-wizard-schedule-field="interval_minutes" data-module-code="${code}" value="${escapeHtml(schedule.interval_minutes || '')}" ${module.schedule && visible.minutes ? 'required' : 'disabled'}></div>
        <div class="field" ${visible.hours ? '' : 'hidden'}><label for="wizardScheduleHours-${code}">间隔小时数（1～8760）</label><input id="wizardScheduleHours-${code}" class="input" type="number" min="1" max="8760" step="1" data-wizard-schedule-field="interval_hours" data-module-code="${code}" value="${escapeHtml(schedule.interval_hours || '')}" ${module.schedule && visible.hours ? 'required' : 'disabled'}></div>
        <div class="field" ${visible.days ? '' : 'hidden'}><label for="wizardScheduleDays-${code}">间隔天数（1～365）</label><input id="wizardScheduleDays-${code}" class="input" type="number" min="1" max="365" step="1" data-wizard-schedule-field="interval_days" data-module-code="${code}" value="${escapeHtml(schedule.interval_days || '')}" ${module.schedule && visible.days ? 'required' : 'disabled'}></div>
        <div class="field" ${visible.cron ? '' : 'hidden'}><label for="wizardScheduleCron-${code}">5 段 Cron 表达式</label><input id="wizardScheduleCron-${code}" class="input" data-wizard-schedule-field="cron_expression" data-module-code="${code}" value="${escapeHtml(schedule.cron_expression || '')}" placeholder="0 * * * *" ${module.schedule && visible.cron ? 'required' : 'disabled'}></div>
      </div></article>`;
  }

  function renderTiming(state, escapeHtml) {
    const selected = (state.modules || []).filter(module => module.enabled !== false && module.selected);
    return `<section class="wizard-step-panel" aria-labelledby="wizardTimingHeading"><div class="wizard-section-heading"><h3 id="wizardTimingHeading">时间设置</h3><p>各模块时间互相独立；未配置的模块将显示为时间未完成。</p></div><div class="wizard-schedule-list">${selected.map(module => renderScheduleFields(module, escapeHtml)).join('') || '<div class="empty">尚未选择服务模块，可直接继续确认。</div>'}</div></section>`;
  }

  function renderConfirmation(state, escapeHtml) {
    const payload = wizardPayload(state);
    const moduleNames = new Map((state.modules || []).map(module => [module.module_code, module.display_name || module.module_code]));
    const ownerNames = new Map((state.users || []).map(user => [Number(user.user_id), user.display_name || user.username]));
    const parent = (state.institutions || []).find(item => String(item.institution_id) === String(payload.parent_institution_id));
    const parentName = parent ? ((parent.path || []).map(node => node.name).join(' / ') || parent.org_name || parent.name) : payload.parent_institution_id;
    const rows = payload.modules.map(module => `<tr><td>${escapeHtml(moduleNames.get(module.module_code) || module.module_code)}</td><td>${escapeHtml(moduleStages.get(module.engagement_status))}</td><td>${module.primary_owner_user_id == null ? '待分配负责人' : escapeHtml(ownerNames.get(Number(module.primary_owner_user_id)) || `用户 #${module.primary_owner_user_id}`)}</td><td>${module.schedule ? '时间已配置' : '<span class="warning-text">时间未完成</span>'}</td></tr>`).join('');
    return `<section class="wizard-step-panel" aria-labelledby="wizardConfirmHeading"><div class="wizard-section-heading"><h3 id="wizardConfirmHeading">确认创建</h3><p>创建后会预创建所选模块任务；未完成的任务可在机构详情继续补充。</p></div>
      <dl class="wizard-confirm-summary"><div><dt>机构名称</dt><dd>${escapeHtml(payload.profile.enterprise_name)}</dd></div><div><dt>上级机构</dt><dd>${payload.parent_institution_id ? escapeHtml(parentName) : '一级主机构'}</dd></div><div><dt>重要等级</dt><dd>${payload.importance_level}级</dd></div><div><dt>所选模块</dt><dd>${payload.modules.length} 个</dd></div></dl>
      <div class="table-wrap"><table class="table"><thead><tr><th>服务模块</th><th>签约状态</th><th>负责人</th><th>预创建准备度</th></tr></thead><tbody>${rows || '<tr><td colspan="4" class="empty">未选择模块，将只创建机构基本信息</td></tr>'}</tbody></table></div></section>`;
  }

  function renderWizardMarkup(state, escapeHtml = defaultEscape) {
    const step = Math.min(4, Math.max(1, Number(state?.step) || 1));
    const body = [renderBasicInfo, renderModules, renderTiming, renderConfirmation][step - 1](state, escapeHtml);
    return `<div class="wizard-content" aria-labelledby="institutionWizardTitle"><div class="dialog-head"><div><h2 id="institutionWizardTitle">创建机构</h2><p>按步骤完成机构、服务与预创建任务配置。</p></div><button type="button" class="icon-button" data-wizard-close aria-label="关闭创建机构向导" ${state.submitting ? 'disabled' : ''}>×</button></div>
      <ol class="wizard-progress" aria-label="创建机构进度">${STEPS.map((label, index) => `<li data-wizard-step="${index + 1}" class="${step === index + 1 ? 'active' : ''} ${step > index + 1 ? 'complete' : ''}" ${step === index + 1 ? 'aria-current="step"' : ''}><span>${index + 1}</span><strong>${label}</strong></li>`).join('')}</ol>
      <div class="dialog-body wizard-dialog-body">${state.error ? `<div class="task-mode-warning" role="alert">${escapeHtml(state.error)}</div>` : ''}${body}</div>
      <div class="dialog-actions wizard-actions"><button type="button" class="button secondary wizard-cancel" data-wizard-close ${state.submitting ? 'disabled' : ''}>取消</button><span class="wizard-action-spacer"></span><button type="button" class="button secondary" data-wizard-back ${step === 1 || state.submitting ? 'disabled' : ''}>上一步</button>${step < 4 ? `<button type="button" class="button" data-wizard-next ${step === 1 && !wizardCanSkip(state) || state.submitting ? 'disabled' : ''}>下一步</button>` : `<button type="button" class="button" data-wizard-submit ${!wizardCanSkip(state) ? 'disabled' : ''}>确认创建</button>`}<button type="button" class="button secondary wizard-skip" data-wizard-skip ${!wizardCanSkip(state) ? 'disabled' : ''}>跳过并创建</button></div></div>`;
  }

  function failingStep(code) {
    if (['REQUIRED_FIELD', 'INVALID_PROFILE', 'INVALID_IMPORTANCE_LEVEL', 'INSTITUTION_NAME_EXISTS', 'INSTITUTION_NOT_FOUND'].includes(code)) return 1;
    if (['INVALID_MODULES', 'INVALID_MODULE', 'DUPLICATE_MODULE_CODE', 'SERVICE_MODULE_INVALID', 'INVALID_ENGAGEMENT_STATUS', 'SCHEDULED_TASK_PRIMARY_OWNER_INVALID'].includes(code)) return 2;
    if (String(code || '').includes('SCHEDULE') || String(code || '').includes('TIMING') || String(code || '').includes('PRECREATED_TASK')) return 3;
    return 4;
  }

  function initialState(options) {
    const provided = options.initialState ? clone(options.initialState) : null;
    if (provided) return {...provided, submitting: false};
    return {
      step: 1,
      profile: {enterprise_name: options.initialName || ''},
      parent_institution_id: options.parentInstitutionId || '',
      importance_level: 1,
      nameValidation: {status: 'idle', value: ''},
      institutions: clone(options.institutions || []),
      modules: clone((options.modules || []).map(module => ({
        ...module, selected: false, engagement_status: 'unconfigured', primary_owner_user_id: null, schedule: null,
      }))),
      users: clone(options.users || []),
      submitting: false,
      error: '',
    };
  }

  function createController(options = {}) {
    const api = options.api || (async () => { throw new Error('缺少 API 客户端'); });
    const toast = options.toast || (() => {});
    const escapeHtml = options.escapeHtml || defaultEscape;
    const documentRef = options.document === undefined ? root.document : options.document;
    let state = initialState(options);
    let dialog = null;
    let submitPromise = null;
    let validationTimer = null;
    let validationSequence = 0;

    const moduleByCode = code => state.modules.find(module => module.module_code === code);
    const close = force => {
      if (state.submitting && force !== true) return false;
      if (!dialog) return true;
      dialog.close(); dialog.remove(); dialog = null;
      return true;
    };
    const handleDialogCancel = event => { event?.preventDefault?.(); return close(); };

    const refreshNameStatus = () => {
      if (!dialog) return;
      const status = dialog.querySelector('#wizardNameValidation');
      if (status) status.innerHTML = validationText(state, escapeHtml);
      dialog.querySelectorAll('[data-wizard-skip],[data-wizard-submit]').forEach(button => { button.disabled = !wizardCanSkip(state); });
      const next = dialog.querySelector('[data-wizard-next]');
      if (next && state.step === 1) next.disabled = !wizardCanSkip(state);
    };

    const validateName = async () => {
      const name = cleanText(state.profile.enterprise_name);
      const sequence = ++validationSequence;
      if (!name) { state.nameValidation = {status: 'idle', value: ''}; refreshNameStatus(); return false; }
      state.nameValidation = {status: 'checking', value: name}; refreshNameStatus();
      try {
        const result = await api(`/api/uic/institutions?q=${encodeURIComponent(name)}`);
        if (sequence !== validationSequence || cleanText(state.profile.enterprise_name) !== name) return false;
        const duplicate = (result.institutions || []).some(item => cleanText(item.org_name || item.name).toLocaleLowerCase() === name.toLocaleLowerCase());
        state.nameValidation = {status: duplicate ? 'duplicate' : 'valid', value: name};
        refreshNameStatus(); return true;
      } catch (error) {
        if (sequence !== validationSequence) return false;
        state.nameValidation = {status: 'error', value: name, message: error.message};
        refreshNameStatus(); return false;
      }
    };

    const bind = () => {
      if (!dialog) return;
      dialog.querySelectorAll('[data-wizard-close]').forEach(button => { button.onclick = close; });
      dialog.querySelector('[data-wizard-back]')?.addEventListener('click', () => { state.step = Math.max(1, state.step - 1); state.error = ''; render(); });
      dialog.querySelector('[data-wizard-next]')?.addEventListener('click', () => { if (state.step === 1 && !wizardCanSkip(state)) return; state.step = Math.min(4, state.step + 1); state.error = ''; render(); });
      dialog.querySelectorAll('[data-wizard-submit],[data-wizard-skip]').forEach(button => { button.onclick = () => submit().catch(() => {}); });
      const nameInput = dialog.querySelector('[name="enterprise_name"]');
      if (nameInput) nameInput.addEventListener('input', event => {
        state.profile.enterprise_name = event.currentTarget.value;
        state.nameValidation = {status: 'idle', value: ''}; state.error = '';
        clearTimeout(validationTimer); refreshNameStatus();
        validationTimer = setTimeout(validateName, 250);
      });
      PROFILE_FIELDS.forEach(field => dialog.querySelector(`[name="${field}"]`)?.addEventListener('input', event => { state.profile[field] = event.currentTarget.value; }));
      dialog.querySelector('[name="parent_institution_id"]')?.addEventListener('change', event => { state.parent_institution_id = event.currentTarget.value; });
      dialog.querySelector('[name="importance_level"]')?.addEventListener('change', event => { state.importance_level = Number(event.currentTarget.value); });
      dialog.querySelectorAll('[data-wizard-module-select]').forEach(input => { input.onchange = event => { const module = moduleByCode(event.currentTarget.dataset.wizardModuleSelect); if (module) module.selected = event.currentTarget.checked; render(); }; });
      dialog.querySelectorAll('[data-wizard-engagement]').forEach(select => { select.onchange = event => { const module = moduleByCode(event.currentTarget.dataset.wizardEngagement); if (module) module.engagement_status = event.currentTarget.value; }; });
      dialog.querySelectorAll('[data-wizard-owner]').forEach(select => { select.onchange = event => { const module = moduleByCode(event.currentTarget.dataset.wizardOwner); if (module) module.primary_owner_user_id = event.currentTarget.value ? Number(event.currentTarget.value) : null; }; });
      dialog.querySelectorAll('[data-wizard-schedule-enabled]').forEach(input => { input.onchange = event => { const module = moduleByCode(event.currentTarget.dataset.wizardScheduleEnabled); if (module) module.schedule = event.currentTarget.checked ? {kind: 'daily', first_start_at: ''} : null; render(); }; });
      dialog.querySelectorAll('[data-wizard-schedule-field]').forEach(input => { input.onchange = input.oninput = event => { const module = moduleByCode(event.currentTarget.dataset.moduleCode); if (!module?.schedule) return; module.schedule[event.currentTarget.dataset.wizardScheduleField] = event.currentTarget.value; if (event.currentTarget.dataset.wizardScheduleField === 'kind') render(); }; });
      dialog.querySelectorAll('[data-wizard-apply-all]').forEach(button => { button.onclick = () => { const source = moduleByCode(button.dataset.wizardApplyAll); if (!normalizedSchedule(source?.schedule)) return toast('请先完整填写当前模块的频率与开始时间', true); state = applyScheduleToAll(state, button.dataset.wizardApplyAll); render(); }; });
    };

    function render() {
      if (!dialog) return;
      dialog.innerHTML = renderWizardMarkup(state, escapeHtml); bind();
      dialog.querySelector('.wizard-dialog-body input:not([disabled]),.wizard-dialog-body select:not([disabled]),.wizard-dialog-body button:not([disabled])')?.focus();
    }

    function submit() {
      if (submitPromise) return submitPromise;
      if (!wizardCanSkip(state)) return Promise.reject(new Error('请先填写并验证机构名称'));
      state.submitting = true; state.error = ''; render();
      submitPromise = (async () => {
        let result;
        try {
          result = await api('/api/uic/institution-wizard', {method: 'POST', body: wizardPayload(state)});
        } catch (error) {
          state.step = failingStep(error.code); state.error = error.message || '机构创建失败';
          if (error.code === 'INSTITUTION_NAME_EXISTS') state.nameValidation = {status: 'duplicate', value: cleanText(state.profile.enterprise_name)};
          toast(state.error, true); throw error;
        }
        close(true); toast('机构已创建');
        state = initialState({...options, initialState: null, initialName: '', parentInstitutionId: ''});
        if (options.onCreated) {
          try { await options.onCreated(result); }
          catch (_) { toast('机构已创建但刷新失败', true); }
        }
        return result;
      })().finally(() => {
        state.submitting = false; submitPromise = null; render();
      });
      return submitPromise;
    }

    const openDialog = () => {
      if (!options.user?.is_superadmin) { toast('仅超级管理员可以创建机构', true); return null; }
      if (!documentRef) return controller;
      documentRef.querySelector('#institutionCreationWizardDialog')?.remove();
      dialog = documentRef.createElement('dialog');
      dialog.id = 'institutionCreationWizardDialog';
      dialog.className = 'uic-dialog institution-creation-wizard';
      dialog.setAttribute('aria-labelledby', 'institutionWizardTitle');
      dialog.addEventListener('cancel', handleDialogCancel);
      documentRef.body.appendChild(dialog); render(); dialog.showModal();
      if (cleanText(state.profile.enterprise_name)) validateName();
      return controller;
    };

    const controller = {open: openDialog, submit, validateName, getState: () => state, close, handleDialogCancel};
    return controller;
  }

  async function open(options = {}) {
    if (!options.user?.is_superadmin) { (options.toast || (() => {}))('仅超级管理员可以创建机构', true); return null; }
    const users = options.users || (await options.api('/api/uic/users')).users || [];
    const controller = createController({...options, users});
    return controller.open();
  }

  return Object.freeze({
    wizardCanSkip, wizardPayload, applyScheduleToAll, eligibleOwners, renderOwnerOptions,
    renderWizardMarkup, createController, open,
  });
});
