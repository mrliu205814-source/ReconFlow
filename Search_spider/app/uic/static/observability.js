(function () {
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});

  const pageJump = () => globalThis.UICConfigPagination || (typeof window !== 'undefined' && window.UICConfigPagination) || (typeof require === 'function' ? require('./config_pagination.js') : null);

  const eventNames = {
    'auth.login':'登录','auth.logout':'退出登录','auth.login_failed':'登录失败','superadmin.initialize':'初始化超级管理员',
    'user.create':'创建用户','user.update':'更新用户','user.delete':'删除用户','user.password.change':'修改密码',
    'tenant.create':'创建租户','tenant.update':'更新租户','tenant.delete':'删除租户','role.create':'创建角色','role.update':'更新角色','role.delete':'删除角色',
    'institution.create':'创建机构','institution.profile.update':'更新机构公共信息','institution.parent.update':'调整上下级机构',
    'institution.capability_status.update':'更新机构搜索/测绘能力','institution.module_governance.update':'更新机构服务治理',
    'institution.import.confirm':'导入机构数据','institution.descendant_copy.apply':'复制配置到下级机构',
    'institution.icon.create':'上传机构图片','institution.icon.delete':'删除机构图片',
    'institution.media.create':'上传机构媒体','institution.media.delete':'删除机构媒体',
    'institution.migration_delete':'删除迁移机构数据','institution.ops.update':'更新机构 OPS 信息',
    'institution.service.update':'更新机构服务配置','institution.status.update':'更新机构状态',
    'institution.keyword.create':'添加关键字','institution.keyword.batch_create':'批量添加关键字','institution.keyword.update':'更新关键字','institution.keyword.delete':'删除关键字',
    'institution.list_entry.create':'新增名单条目','institution.list_entry.update':'更新名单条目','institution.list_entry.delete':'删除名单条目','institution.list_entry.restore':'恢复名单条目',
    'institution.survey_keyword.create':'添加测绘关键字','institution.survey_keyword.update':'更新测绘关键字','institution.survey_keyword.delete':'删除测绘关键字',
    'institution.survey_query.create':'添加测绘语句','institution.survey_query.batch_create':'批量添加测绘语句','institution.survey_query.update':'更新测绘语句','institution.survey_query.delete':'删除测绘语句',
    'institution.survey.preview':'预览测绘配置','institution.survey.update':'更新测绘配置','institution.survey_query.auto_generate':'自动生成测绘语句',
    'institution.wizard.create':'向导创建机构',
    'institution.module_status.update':'更新机构服务状态','institution.service_record.create':'新增服务数据','institution.service_record.update':'更新服务数据',
    'institution.module_activation.enable':'开启机构服务','institution.module_activation.disable':'停用机构服务',
    'institution.service_record.delete':'删除服务数据','institution.service_record.restore':'恢复服务数据',
    'service.module.create':'新增服务模块','service.field.create':'新增服务字段','service.field.update':'更新服务字段',
    'service.field.required':'更新字段必填状态','service.field.move':'移动服务字段','service.field.reorder':'调整服务字段顺序',
    'survey.platform_field.create':'新增平台字段','survey.platform_field.update':'更新平台字段','survey.platform_field.status':'更新平台字段状态','survey.platform_field.delete':'删除平台字段',
    'realtime.task.create':'创建实时任务','realtime.task.created':'创建实时任务','realtime.task.queued':'实时任务排队中','realtime.task.running':'实时任务执行中','realtime.task.finished':'实时任务执行完成','realtime.task.partial':'实时任务部分完成','realtime.task.failed':'实时任务执行失败','realtime.task.submitted':'定时任务已提交实时执行','realtime.task.delete':'删除实时任务','realtime.task.deleted':'删除实时任务','realtime.task.reconcile_failed':'实时任务状态同步失败',
    'scheduled_task.create':'创建定时任务','scheduled_task.precreated':'预创建定时任务','scheduled_task.update':'更新定时任务','scheduled_task.timing_updated':'更新预创建任务时间','scheduled_task.content_updated':'更新预创建任务内容','scheduled_task.primary_owner_assigned':'分配预创建任务负责人','scheduled_task.promoted':'提升预创建任务为定时任务','scheduled.task.created':'创建定时任务','scheduled.task.updated':'更新定时任务','scheduled.task.enabled':'开启定时任务','scheduled.task.disabled':'停用定时任务',
    'scheduled.task.owner_reassigned':'更换定时任务负责人','scheduled.task.archived':'归档定时任务','scheduled.task.deleted':'删除定时计划',
    'scheduled.run.submitted':'定时任务开始执行','scheduled.run.succeeded':'定时任务执行成功','scheduled.run.failed':'定时任务执行失败','scheduled.run.partial':'定时任务部分完成',
    'scheduled.run.skipped':'定时任务本次跳过','scheduled.run.paused':'定时任务暂停',
    'health.inference.checked':'每小时任务状态推断','health.inference.changed':'平台状态发生变化','health.manual.checked':'人工状态检测',
    'scheduler.loop.failed':'调度循环异常','scheduler.reconcile.failed':'定时任务状态同步异常',
    'ops_sync.receive':'接收 OPS 同步数据','ops_sync.approve':'批准 OPS 同步审核','ops_sync.reject':'驳回 OPS 同步审核','ops_sync.mark_processed':'标记 OPS 同步已处理',
    'service.data.export':'导出服务数据','user.username.change':'修改用户名','system.audit.retention_cleanup':'清理过期审计日志',
    'scheduled.run.queued':'定时任务等待派发','scheduled.run.claimed_late':'定时任务延迟认领',
    'scheduled.run.claim_recovered':'恢复过期的定时任务认领','scheduled.wecom.batch.notify':'发送企微批次通知',
    'institution.survey_statement.update':'编辑机构测绘语句','institution.survey_statement.delete':'删除机构测绘语句',
    'institution.module_keywords.create':'新增机构关键词','institution.module_keywords.update':'编辑机构关键词',
    'institution.module_keywords.delete':'删除机构关键词','institution.module_keywords.batch_delete':'批量删除机构关键词',
    'ops_sync.auto_create':'OPS 自动创建机构','ops_sync.auto_apply':'应用 OPS 同步数据',
    'ops_sync.current_changed':'OPS 同步数据与当前资料冲突','ops_sync.bind_identity':'关联 OPS 机构身份'
  };
  const statusNames = {healthy:'正常',degraded:'波动',unhealthy:'异常',insufficient:'样本不足',no_data:'暂无数据',unknown:'无法检测',unconfigured:'未配置',cooldown:'冷却中'};
  const resultNames = {success:'成功',partial:'部分完成',failed:'失败',skipped:'已跳过',info:'信息'};
  const sourceNames = {hourly_inference:'每小时任务推断',manual_detection:'人工检测'};
  const passiveWindowHint = '近12小时业务状态，最多50次';
  const unassociatedInstitutionName = '系统及未关联机构异常';
  const targetGroups = {
    core: {title:'核心组件', items:{uic_api:'ReconFlow 接口',scheduler:'定时调度器',realtime_api:'实时任务接口',database:'数据库连接'}},
    search_engine: {title:'搜索引擎', items:{baidu:'百度',so360:'360搜索',bing:'Bing',google:'Google',sogou:'搜狗'}},
    survey_platform: {title:'测绘平台', items:surveyPlatforms.labels}
  };
  const moduleNames = {
    phishing_website:'钓鱼网站',
    counterfeit_app:'仿冒应用',
    fraud_official_account:'欺诈公众号',
    fraud_social_media:'欺诈社交媒体',
    fraud_phone:'欺诈电话传播',
    asset_leak_source_code:'数字资产泄露－源代码',
    asset_leak_cloud_drive:'数字资产泄露－网盘',
    asset_leak_document_library:'数字资产泄露－文库',
    dark_web_threat:'暗网威胁',
    credential_leak:'凭证泄露',
    website_security:'网站安全',
  };
  const local = {auditCategory:'', auditPage:1, auditFilters:{}, monitorTab:'scheduled', systemTab:'status', scheduledPage:1, realtimePage:1, realtimeQuery:'', realtimeStatus:'', exceptionPage:1, taskExceptionPage:1, systemExceptionPage:1, expandedGroups:new Set(), touchedGroups:new Set(), monitorDetails:[], rulesKeyHandler:null, rulesClickHandler:null};

  const text = (value, fallback='—') => value === undefined || value === null || value === '' ? fallback : String(value);
  const tag = (label, kind='') => `<span class="obs-tag ${kind}">${label}</span>`;
  const statusTag = status => tag(statusNames[status] || text(status, '未知'), `health-${status || 'unknown'}`);
  const resultTag = result => tag(resultNames[result] || text(result), `result-${result || 'info'}`);
  const taskStatusTag = status => {
    const labels={queued:'排队中',running:'执行中',finished:'已完成',partial:'部分完成',failed:'失败'};
    const kinds={queued:'health-unknown',running:'health-degraded',finished:'health-healthy',partial:'result-partial',failed:'result-failed'};
    return tag(labels[status]||text(status,'未知'),kinds[status]||'health-unknown');
  };
  const moduleDisplayName = code => moduleNames[String(code || '').trim()] || code;
  const modulesText = modules => (modules || []).map(item => `<span class="tag blue">${moduleDisplayName(item)}</span>`).join('') || '—';
  const groupRowsByInstitution = (rows = [], options = {}) => {
    const grouped = new Map();
    const statusOf = row => options.statusOf ? options.statusOf(row) : (row.latest_run?.status || row.status || (row.enabled ? 'queued' : 'disabled'));
    const refsOf = row => options.refsOf ? options.refsOf(row) : [{id:row.institution_id, name:row.institution_name}];
    rows.forEach(row => {
      const refs = refsOf(row).filter(ref => text(ref.id || ref.name, '').trim());
      (refs.length ? refs : [{id:'__unknown__', name:'未知机构'}]).forEach(ref => {
        const institutionId = text(ref.id || `__institution_name__:${ref.name}`, '__unknown__');
        const institutionName = text(ref.name || ref.id, '未知机构');
        if (!grouped.has(institutionId)) grouped.set(institutionId, {institution_id:institutionId, institution_name:institutionName, items:[]});
        grouped.get(institutionId).items.push(refs.length > 1 ? {...row, multi_institution:true, multi_institution_count:refs.length} : row);
      });
    });
    return Array.from(grouped.values()).map(group => {
      const summary = {executing:0, queued:0, completed:0, partial:0, failed_exception:0, total:0};
      group.items.forEach(row => {
        const status = text(statusOf(row), '').toLowerCase(); summary.total += 1;
        if (['running','claimed'].includes(status)) summary.executing += 1;
        else if (['queued','pending','waiting_for_configuration'].includes(status)) summary.queued += 1;
        else if (['finished','succeeded','success'].includes(status)) summary.completed += 1;
        else if (status === 'partial') summary.partial += 1;
        else if (['failed','error','paused'].includes(status)) summary.failed_exception += 1;
      });
      const attention = summary.executing > 0 || summary.partial > 0 || summary.failed_exception > 0;
      return {...group, summary, attention_required:attention, default_expanded:attention};
    });
  };
  const groupSummaryText = summary => `共 ${Number(summary?.total || 0)} 条 · 执行中 ${Number(summary?.executing || 0)} · 排队 ${Number(summary?.queued || 0)} · 异常 ${Number(summary?.failed_exception || 0)}`;
  const groupOpen = group => local.touchedGroups.has(group.institution_id) ? local.expandedGroups.has(group.institution_id) : Boolean(group.default_expanded);
  const renderInstitutionGroups = (ctx, groups = [], renderItem, emptyText) => groups.length ? groups.map(group => {
    const open = groupOpen(group);
    const safeId = ctx.escapeHtml(group.institution_id);
    return `<section class="obs-institution-group" data-obs-group="${safeId}">
      <button class="obs-group-toggle" type="button" data-obs-toggle="${safeId}" aria-expanded="${open?'true':'false'}">
        <span><strong>${ctx.escapeHtml(group.institution_name || unassociatedInstitutionName)}</strong>${group.attention_required?'<small class="obs-danger-text">需要关注</small>':''}</span>
        <span>${ctx.escapeHtml(groupSummaryText(group.summary))}</span>
      </button>
      <div class="obs-group-panel" ${open?'':'hidden'}>${(group.items||[]).map(item => renderItem(item, group)).join('') || `<div class="empty">${emptyText}</div>`}</div>
    </section>`;
  }).join('') : `<div class="empty">${emptyText}</div>`;

  const auditTargetTypes = {
    user:'用户', session:'登录会话', institution:'机构', service_module:'服务模块', service_field:'服务字段', scheduler:'调度器',
    scheduled_task:'定时计划', scheduled_run:'定时任务轮次', realtime_task:'实时任务', ops_sync:'OPS 同步批次',
    scheduled_notification_batch:'企微通知批次', institution_survey_statement:'测绘语句',
  };
  const auditReasons = {
    previous_run_still_active:'上一轮仍在运行，本轮已跳过',
    scheduler_claim_expired:'本轮认领已过期，确认尚未派发，等待下一次正常排期',
    submission_confirmation_required:'采集端是否接收尚待确认',
    submission_failed:'提交采集任务失败',
    waiting_for_configuration:'暂无可执行的关键词或测绘语句，等待配置恢复',
    waiting_for_service:'机构服务尚未开启，等待服务恢复',
    scheduled_task_deleted:'定时计划已删除，本轮未提交',
    scheduled_delivery_needs_attention:'派发需要人工核实',
    scheduled_source_outcome_unavailable:'平台结果待核实',
    task_not_found:'采集端找不到任务',
    task_expired:'采集端任务已过期',
    invalid_credentials:'用户名或密码错误',
  };
  const auditStateNames = {
    ...statusNames, ...resultNames, queued:'排队中', running:'执行中', claimed:'已认领',
    enabled:'启用', disabled:'停用', finished:'已完成', succeeded:'成功', paused:'已暂停',
    pending:'待处理', accepted:'已接收', expired:'已过期', cancelled:'已取消',
    applied_auto:'已自动应用', applied_manual:'已人工处理', approved:'已审核', rejected:'已驳回',
  };
  const auditCountLabels = {
    received_count:'接收机构数', pending_count:'待审核数', created_count:'新增数', deleted_count:'删除数',
    updated_count:'更新数', applied_count:'应用数', missed_count:'错过次数',
    accepted:'已接收', failed:'失败', pending:'处理中', skipped:'跳过',
    success_count:'成功数', failed_count:'失败数', skipped_count:'跳过数', total_count:'总数',
  };
  const auditFrequencyNames = {
    once:'仅执行一次', hourly:'每小时', daily:'每日', weekly:'每周', monthly:'每月',
    cron:'自定义排期', interval:'固定间隔',
  };
  const ownLabel = (labels, key) => Object.hasOwn(labels, key) ? labels[key] : '';
  const hasCount = value => typeof value === 'number' && Number.isFinite(value) && value >= 0;
  const auditEventName = event => ownLabel(eventNames, event.event_code)
    || ownLabel({manual:'其他人工操作',task:'其他任务事件',system:'其他系统事件'}, event.category) || '其他事件';
  const auditTargetName = event => {
    const name = event.target_name_snapshot;
    if (event.target_type === 'survey_platform') return surveyPlatforms.label(event.target_id, name);
    if (name && name !== event.target_id) return name;
    if (event.target_type === 'institution' && event.institution_name_display) return event.institution_name_display;
    return ownLabel(auditTargetTypes, event.target_type) || (event.target_id ? '对象名称未记录' : '—');
  };
  const auditSourceName = event => event.source_name || event.actor_name_snapshot || '—';
  const auditReason = detail => {
    for (const value of [detail.reason_code, detail.reason, detail.error_code, detail.message]) {
      if (typeof value !== 'string') continue;
      const label = ownLabel(auditReasons, value.toLowerCase());
      if (label) return label;
    }
    return [detail.reason_detail, detail.reason, detail.message].find(value =>
      typeof value === 'string' && /\p{Script=Han}/u.test(value)) || '';
  };
  function keywordAudit(event) {
    const detail = event.detail || {};
    const action = ownLabel({
      'institution.module_keywords.create':'新增', 'institution.module_keywords.update':'编辑',
      'institution.module_keywords.delete':'删除', 'institution.module_keywords.batch_delete':'删除',
    }, event.event_code);
    if (!action) return null;
    const moduleName = code => ownLabel(moduleNames, code) || (code ? '其他服务模块' : '未归属模块');
    const modules = detail.created_by_module
      ? Object.entries(detail.created_by_module).filter(([, count]) => hasCount(count) && count > 0)
      : [[detail.module_code || event.module_codes?.[0], null]];
    const scope = modules.map(([code, count]) => moduleName(code)+(count === null ? '' : ' '+count+' 条')).join('、');
    const changes = Array.isArray(detail.keyword_changes) ? detail.keyword_changes.filter(item => typeof item?.text === 'string') : [];
    const short = value => value.length > 60 ? value.slice(0, 60)+'…' : value;
    if (action === '编辑' && typeof detail.before === 'string' && typeof detail.after === 'string') {
      return {summary:'在'+scope+'把「'+short(detail.before)+'」改为「'+short(detail.after)+'」',
        rows:[['修改前',detail.before],['修改后',detail.after],['涉及模块',scope]]};
    }
    if (changes.length && action === '新增') {
      const first = '「'+short(changes[0].text)+'」'+(changes.length > 1 ? '等 '+changes.length+' 个关键词' : '');
      return {summary:'新增'+first+'，写入'+scope,
        rows:[['新增关键词',changes.map(item => item.text+' · '+(Array.isArray(item.module_codes) ? item.module_codes : []).map(moduleName).join('、')).join('\n')],
          ['写入结果',scope]]};
    }
    const deletedWord = detail.keyword_text || event.keyword_text_recovered;
    if (action === '删除' && typeof deletedWord === 'string') {
      const rows = [['删除的关键词',deletedWord],['涉及模块',scope]];
      if (!detail.keyword_text) rows.push(['内容来源','按原关键词编号匹配到删除保留记录']);
      return {summary:'从'+scope+'删除「'+short(deletedWord)+'」',rows};
    }
    const count = action === '新增' ? detail.created_count : detail.deleted_count;
    return {summary:action+(hasCount(count) ? ' '+count+' 条关键词' : '关键词')+(scope ? ' · '+scope : ''),
      rows:[['涉及模块',scope],['关键词内容','原日志未记录关键词内容']]};
  }

  function auditSummary(event) {
    const keyword = keywordAudit(event);
    if (keyword) return keyword.summary;
    const detail = event.detail || {};
    const reason = auditReason(detail);
    if (reason) return reason;
    if (event.event_code === 'ops_sync.receive' && hasCount(detail.received_count)) {
      const items = ['接收 '+detail.received_count+' 家机构'];
      if (hasCount(detail.created_count)) items.push('新建 '+detail.created_count+' 家');
      if (hasCount(detail.pending_count)) items.push(detail.pending_count+' 家待审核');
      return items.join('，');
    }
    if (event.event_code === 'scheduled.run.claimed_late' && hasCount(detail.delay_seconds)) {
      return '比计划晚 '+detail.delay_seconds+' 秒认领';
    }
    if (event.event_code === 'scheduled.wecom.batch.notify') {
      const phase = detail.phase === 'final' ? '最终汇总' : detail.phase === 'stage' ? '阶段汇总' : '批次汇总';
      return phase + (detail.success === true ? '已发送' : detail.success === false ? '发送失败' : '');
    }
    if (event.event_code === 'service.field.required' && typeof detail.required === 'boolean') {
      return detail.required ? '字段改为必填' : '字段改为选填';
    }
    if (event.event_code === 'scheduled.task.updated') {
      if (detail.content_updated === true) return '定时计划的采集内容已更新';
      if (detail.next_run_at) return '定时计划的执行时间已更新';
    }
    if (hasCount(detail.deleted_count)) return '删除 '+detail.deleted_count+' 条';
    if (hasCount(detail.updated_count)) return '更新 '+detail.updated_count+' 条';
    if (hasCount(detail.created_count)) return '新增 '+detail.created_count+' 条';
    return ownLabel({
      'scheduled.run.queued':'已进入派发队列，等待提交采集',
      'realtime.task.queued':'已排队，等待采集端执行',
      'realtime.task.running':'采集任务正在执行',
      'realtime.task.finished':'采集任务已完成',
      'scheduled.run.partial':'本轮只有部分采集项完成',
      'realtime.task.partial':'只有部分采集项完成',
      'scheduled.run.succeeded':'本轮执行完成',
    }, event.event_code) || '';
  }

  function auditDetailRows(ctx, event) {
    const detail = event.detail || {};
    const row = (label, value) => value === undefined || value === null || value === '' ? ''
      : '<div class="obs-detail-row"><dt>'+ctx.escapeHtml(label)+'</dt><dd>'+ctx.escapeHtml(String(value))+'</dd></div>';
    const countRows = counts => Object.entries(counts || {}).map(([key,value]) => {
      const label = ownLabel(auditCountLabels,key);
      return label && hasCount(value) ? row(label,value) : '';
    }).join('');
    const name = detail.field_name || detail.display_name || detail.module_name;
    const status = value => typeof value === 'boolean' ? (value ? '启用' : '停用') : ownLabel(auditStateNames,value);
    const before = status(detail.old_status ?? detail.previous_status ?? detail.before?.enabled ?? detail.before?.status);
    const after = status(detail.new_status ?? detail.status ?? detail.after?.enabled ?? detail.after?.status ?? detail.enabled ?? detail.realtime_status);
    const change = before && after && before !== after ? before+' → '+after : after;
    const moduleNamesText = [...new Set([...(event.module_codes || []), detail.module_code]
      .map(code => ownLabel(moduleNames,code)).filter(Boolean))].join('、');
    const actor = event.actor_name_snapshot && event.actor_name_snapshot !== auditSourceName(event) ? event.actor_name_snapshot : '';
    const platform = ownLabel(targetGroups.survey_platform.items,detail.platform);
    const engines = Array.isArray(detail.search_engines)
      ? detail.search_engines.map(code => ownLabel(targetGroups.search_engine.items,code)).filter(Boolean).join('、') : '';
    const keyword = keywordAudit(event);
    return row('摘要',keyword?.summary || auditSummary(event)) + row('操作人',actor)
      + (keyword ? keyword.rows.map(([label,value]) => row(label,value)).join('') : row('服务模块',moduleNamesText))
      + row('名称',typeof name === 'string' ? name : '') + row('状态',change)
      + row('测绘平台',platform) + row('搜索引擎',engines) + row('执行频率',ownLabel(auditFrequencyNames,detail.schedule_kind))
      + row('下次执行时间',detail.next_run_at ? ctx.formatTime(detail.next_run_at) : '')
      + row('计划触发时间',detail.planned_at ? ctx.formatTime(detail.planned_at) : '')
      + row('记录时间',detail.recorded_at ? ctx.formatTime(detail.recorded_at) : '')
      + countRows(detail) + countRows(detail.counts);
  }

  function auditTechnicalInfo(ctx, event) {
    const identifiers = Object.fromEntries(Object.entries({
      event_code:event.event_code, original_event_code:event.original_event_code, target_type:event.target_type,
      target_id:event.target_id, institution_id:event.institution_id, module_codes:event.module_codes,
      schedule_id:event.schedule_id, run_id:event.run_id, realtime_task_id:event.realtime_task_id,
      uic_task_id:event.uic_task_id, detail:event.detail,
    }).filter(([, value]) => value !== null && value !== undefined && value !== ''));
    return '<details><summary class="muted">技术信息</summary><dl class="obs-detail-list"><div class="obs-detail-row">'
      +'<dt>原始字段</dt><dd><code>'+ctx.escapeHtml(JSON.stringify(identifiers,null,2))+'</code></dd></div></dl></details>';
  }

  function showDrawer(ctx, event, root=document) {
    const drawer = root.querySelector('#obsDrawer');
    if (!drawer) return;
    drawer.innerHTML = `<div class="obs-drawer-card" role="dialog" aria-modal="true" aria-label="事件详情">
      <div class="obs-drawer-head"><div><h2>事件详情</h2><p>${ctx.escapeHtml(auditEventName(event))}</p></div><button class="icon-button" id="obsDrawerClose" aria-label="关闭">×</button></div>
      <dl class="obs-detail-list">
        <div class="obs-detail-row"><dt>事件编号</dt><dd>EVT-${ctx.escapeHtml(String(event.event_id))}</dd></div>
        <div class="obs-detail-row"><dt>发生时间</dt><dd>${ctx.escapeHtml(ctx.formatTime(event.created_at))}</dd></div>
        <div class="obs-detail-row"><dt>触发来源</dt><dd>${ctx.escapeHtml(auditSourceName(event))}</dd></div>
        <div class="obs-detail-row"><dt>任务负责人</dt><dd>${ctx.escapeHtml(text(event.owner_name_snapshot))}</dd></div>
        <div class="obs-detail-row"><dt>操作对象</dt><dd>${ctx.escapeHtml(auditTargetName(event))}</dd></div>
        <div class="obs-detail-row"><dt>所属机构</dt><dd>${ctx.escapeHtml(text(event.institution_name_display || event.institution_name_snapshot))}</dd></div>
        <div class="obs-detail-row"><dt>结果</dt><dd>${ctx.escapeHtml(ownLabel(resultNames,event.result) || '—')}</dd></div>
        ${auditDetailRows(ctx,event)}
      </dl>${auditTechnicalInfo(ctx,event)}</div>`;
    drawer.classList.add('open');
    drawer.querySelector('#obsDrawerClose').onclick = () => drawer.classList.remove('open');
    drawer.onclick = event => { if (event.target === drawer) drawer.classList.remove('open'); };
  }

  const detailValues = (ctx, rows, emptyText) => {
    const values = (rows || []).map(row => ctx.escapeHtml(row)).filter(Boolean);
    if (!values.length) return ctx.escapeHtml(emptyText);
    const visible = values.slice(0, 8).map(value => `<span class="tag blue">${value}</span>`).join('');
    return `${visible}${values.length > 8 ? `<small class="cell-subtitle">另 ${values.length - 8} 条</small>` : ''}`;
  };

  function showMonitorTaskDetail(ctx, kind, row, root=document) {
    const drawer = root.querySelector('#obsDrawer');
    if (!drawer) return;
    const latest = row.latest_run || {};
    const summary = row.configuration_summary || {};
    const taskId = kind === 'scheduled' ? latest.realtime_task_id : row.task_id;
    const viewId = kind === 'scheduled' ? latest.realtime_view_id : row.view_id;
    const uicTaskId = kind === 'scheduled' ? latest.realtime_uic_task_id : row.uic_task_id;
    const keywords = (summary.keywords || []).map(item => `${item.value}${item.engine ? ` / ${item.engine}` : ''}${item.keyword_type ? ` / ${item.keyword_type}` : ''}`);
    const surveys = (summary.survey_queries || []).map(item => `${item.value}${item.platform ? ` / ${item.platform}` : ''}`);
    drawer.innerHTML = `<div class="obs-drawer-card" role="dialog" aria-modal="true" aria-label="任务详情">
      <div class="obs-drawer-head"><div><h2>任务详情</h2><p>${ctx.escapeHtml(kind === 'scheduled' ? row.name : `实时任务 ${text(row.uic_task_id)}`)}</p></div><button class="icon-button" id="obsDrawerClose" aria-label="关闭">×</button></div>
      <dl class="obs-detail-list">
        <div class="obs-detail-row"><dt>任务ID</dt><dd>${ctx.escapeHtml(text(taskId))}</dd></div>
        <div class="obs-detail-row"><dt>视图ID</dt><dd>${ctx.escapeHtml(text(viewId))}</dd></div>
        <div class="obs-detail-row"><dt>ReconFlow任务ID</dt><dd>${ctx.escapeHtml(text(uicTaskId || row.uic_task_id || row.schedule_id))}</dd></div>
        <div class="obs-detail-row"><dt>定时任务ID</dt><dd>${ctx.escapeHtml(text(row.schedule_id))}</dd></div>
        <div class="obs-detail-row"><dt>机构</dt><dd>${ctx.escapeHtml(text(row.institution_name || row.org_name || (row.org_names || []).join('、')))}</dd></div>
        <div class="obs-detail-row"><dt>服务模块</dt><dd>${modulesText(row.module_codes)}</dd></div>
        <div class="obs-detail-row"><dt>创建者</dt><dd>${ctx.escapeHtml(text(row.creator_name || row.actual_operator_name_snapshot))}</dd></div>
        <div class="obs-detail-row"><dt>创建时间</dt><dd>${ctx.escapeHtml(ctx.formatTime(row.created_at || row.first_start_at))}</dd></div>
        <div class="obs-detail-row"><dt>上次执行时间</dt><dd>${ctx.escapeHtml(ctx.formatTime(latest.started_at || latest.planned_at || row.last_run_at || row.updated_at))}</dd></div>
        <div class="obs-detail-row"><dt>下次执行时间</dt><dd>${kind === 'scheduled' ? ctx.escapeHtml(ctx.formatTime(row.next_run_at)) : '—'}</dd></div>
        <div class="obs-detail-row"><dt>涉及关键词</dt><dd>${detailValues(ctx, keywords, '暂无关键词')}</dd></div>
        <div class="obs-detail-row"><dt>测绘语句（钓鱼网站专属）</dt><dd>${detailValues(ctx, surveys, '暂无测绘语句')}</dd></div>
        <div class="obs-detail-row"><dt>任务具体结果</dt><dd>根据任务ID和视图ID去实时API后台查询。</dd></div>
      </dl></div>`;
    drawer.classList.add('open');
    drawer.querySelector('#obsDrawerClose').onclick = () => drawer.classList.remove('open');
    drawer.onclick = event => { if (event.target === drawer) drawer.classList.remove('open'); };
  }

  const monitorDetailButton = (kind, row) => {
    const index = local.monitorDetails.push({kind, row}) - 1;
    return `<button class="button secondary small" type="button" data-monitor-task-detail="${index}">详情</button>`;
  };

  async function renderAudit(ctx) {
    ctx.setCrumb('审计日志');
    const params = new URLSearchParams({page:String(local.auditPage),page_size:'20'});
    Object.entries(local.auditFilters).forEach(([key,value])=>{if(value)params.set(key,value);});
    if (local.auditCategory) params.set('category', local.auditCategory);
    const data = await ctx.api(`/api/uic/observability/events?${params}`);
    const rows = data.events || []; const summary = data.summary || {}; const pagination = data.pagination || {page:1,pages:1,total:0};
    document.querySelector('#content').innerHTML = `${ctx.pageTitle('审计日志','集中查看人工操作、任务生命周期与系统自动事件。')}
      <div class="stats obs-stats"><div class="stat"><span>今日事件</span><strong>${summary.today || 0}</strong><small>条</small></div><div class="stat"><span>人工操作</span><strong>${summary.manual || 0}</strong><small>条</small></div><div class="stat"><span>任务事件</span><strong>${summary.task || 0}</strong><small>条</small></div><div class="stat"><span>异常事件</span><strong class="obs-danger-text">${summary.exception || 0}</strong><small>条</small></div></div>
      <section class="panel"><div class="tabs obs-tabs">${[['','全部事件'],['manual','人工操作'],['task','任务事件'],['system','系统事件']].map(([value,label])=>`<button class="tab ${local.auditCategory===value?'active':''}" data-audit-category="${value}">${label}</button>`).join('')}</div>
      <div class="panel-body"><div class="obs-filter-grid" id="obsAuditFilters"><input class="input" id="obsAuditQuery" placeholder="事件、对象或操作者"><input class="input" id="obsAuditInstitution" placeholder="机构ID"><input class="input" id="obsAuditModule" placeholder="服务模块"><input class="input" id="obsAuditTask" placeholder="任务ID"><input class="input" id="obsAuditFrom" type="datetime-local" aria-label="开始时间"><input class="input" id="obsAuditTo" type="datetime-local" aria-label="结束时间"><select class="select" id="obsAuditResult"><option value="">全部结果</option><option value="success">成功</option><option value="partial">部分完成</option><option value="failed">失败</option><option value="skipped">已跳过</option><option value="info">信息</option></select><button class="button primary" id="obsAuditSearch">查询</button></div></div>
      <div class="table-wrap"><table class="table obs-table"><thead><tr><th>时间</th><th>来源</th><th>事件</th><th>操作对象</th><th>结果</th><th>摘要</th><th>操作</th></tr></thead><tbody>${rows.length?rows.map((row,index)=>`<tr><td>${ctx.escapeHtml(ctx.formatTime(row.created_at))}</td><td>${ctx.escapeHtml(auditSourceName(row))}${row.owner_name_snapshot?`<small>负责人：${ctx.escapeHtml(row.owner_name_snapshot)}</small>`:''}</td><td>${ctx.escapeHtml(auditEventName(row))}</td><td>${ctx.escapeHtml(auditTargetName(row))}</td><td>${resultTag(row.result)}</td><td>${ctx.escapeHtml(text(auditSummary(row)))}</td><td><button class="link-button" data-event-detail="${index}">详情</button></td></tr>`).join(''):'<tr><td colspan="7" class="empty">暂无审计事件</td></tr>'}</tbody></table></div>
      <div class="obs-pagination"><span>共 ${pagination.total || 0} 条，每页20条</span><div><button class="button secondary" id="obsAuditPrev" ${pagination.page<=1?'disabled':''}>上一页</button><span>${pagination.page} / ${pagination.pages}</span><button class="button secondary" type="button" id="obsAuditNext" ${pagination.page>=pagination.pages?'disabled':''}>下一页</button><span data-obs-jump="Audit">${pageJump().renderJump({...pagination,label:'审计日志'})}</span></div></div></section><div class="obs-drawer" id="obsDrawer"></div>`;
    for (const [key, selector] of [['q','#obsAuditQuery'],['result','#obsAuditResult'],['institution_id','#obsAuditInstitution'],['module_code','#obsAuditModule'],['task_id','#obsAuditTask'],['created_from','#obsAuditFrom'],['created_to','#obsAuditTo']]) {
      const field=document.querySelector(selector); if(field) field.value=local.auditFilters[key]||'';
    }
    document.querySelectorAll('[data-audit-category]').forEach(button => button.onclick = () => { local.auditCategory = button.dataset.auditCategory; local.auditPage=1; renderAudit(ctx); });
    document.querySelector('#obsAuditSearch').onclick = () => {
      local.auditFilters={
        q:document.querySelector('#obsAuditQuery').value.trim(),
        result:document.querySelector('#obsAuditResult').value.trim(),
        institution_id:document.querySelector('#obsAuditInstitution').value.trim(),
        module_code:document.querySelector('#obsAuditModule').value.trim(),
        task_id:document.querySelector('#obsAuditTask').value.trim(),
        created_from:document.querySelector('#obsAuditFrom').value.trim(),
        created_to:document.querySelector('#obsAuditTo').value.trim(),
      };
      local.auditPage=1; renderAudit(ctx);
    };
    pageJump().bindJump(document.querySelector('[data-obs-jump="Audit"]'),{onJump:async number=>{local.auditPage=number;await renderAudit(ctx);},onError:error=>ctx.toast(error.message,true)});
    document.querySelector('#obsAuditPrev').onclick = () => { local.auditPage--; renderAudit(ctx); };
    document.querySelector('#obsAuditNext').onclick = () => { local.auditPage++; renderAudit(ctx); };
    document.querySelectorAll('[data-event-detail]').forEach(button => button.onclick = () => showDrawer(ctx, rows[Number(button.dataset.eventDetail)]));
  }

  function monitorTabs() {
    return `<div class="tabs obs-tabs">${[['scheduled','定时任务'],['realtime','实时任务'],['exceptions','异常记录'],['system','系统状态']].map(([value,label])=>`<button class="tab ${local.monitorTab===value?'active':''}" data-monitor-tab="${value}">${label}</button>`).join('')}</div>`;
  }

  const exceptionPageKey = scope => scope === 'task' ? 'taskExceptionPage' : scope === 'system' ? 'systemExceptionPage' : 'exceptionPage';
  async function monitorBody(ctx, tab=local.monitorTab, exceptionScope='all', isCurrent=()=>true) {
    if (tab === 'realtime') {
      local.monitorDetails = [];
      const params=new URLSearchParams({page:String(local.realtimePage),page_size:'20'});if(local.realtimeQuery)params.set('q',local.realtimeQuery);if(local.realtimeStatus)params.set('status',local.realtimeStatus);
      const data = await ctx.api(`/api/uic/observability/realtime?${params}`); const groups=data.groups||groupRowsByInstitution(data.tasks||data.items||[], {refsOf:row=>(row.org_names&&row.org_names.length?row.org_names:[row.org_name]).filter(Boolean).map(name=>({id:`__institution_name__:${name}`,name}))}),pagination=data.pagination||{page:1,pages:1,total:0};
      const body = renderInstitutionGroups(ctx, groups, row => `<div class="obs-task-ref"><div>${taskStatusTag(row.status)} <strong>${ctx.escapeHtml(String(row.uic_task_id))}</strong><small>${ctx.escapeHtml(row.task_id)}</small>${row.multi_institution?`<span class="tag blue">多机构 ${ctx.escapeHtml(row.multi_institution_count)}</span>`:''}</div><div>${modulesText(row.module_codes)}<small>来源：${ctx.escapeHtml((row.summary?.source_outcomes||[]).map(item=>surveyPlatforms.label(item.source)).join('、')||'—')}</small></div><div>${ctx.escapeHtml(ctx.formatTime(row.created_at))}<small>${ctx.escapeHtml(text(row.actual_operator_name_snapshot))}</small><div class="button-row">${monitorDetailButton('realtime', row)}</div></div></div>`, '暂无实时任务');
      return `<div class="panel-body obs-monitor-filter"><input class="input" id="obsRealtimeQuery" placeholder="任务ID、机构或发起人" value="${ctx.escapeHtml(local.realtimeQuery)}"><select class="select" id="obsRealtimeStatus"><option value="">全部状态</option>${[['queued','排队中'],['running','执行中'],['finished','已完成'],['partial','部分成功'],['failed','失败']].map(([value,label])=>`<option value="${value}" ${local.realtimeStatus===value?'selected':''}>${label}</option>`).join('')}</select><button class="button primary" id="obsRealtimeSearch">查询</button></div><div class="obs-group-list">${body}</div><div class="obs-pagination"><span>共 ${pagination.total} 条</span><div><button class="button secondary" id="obsRealtimePrev" ${pagination.page<=1?'disabled':''}>上一页</button><span>${pagination.page} / ${pagination.pages}</span><button class="button secondary" type="button" id="obsRealtimeNext" ${pagination.page>=pagination.pages?'disabled':''}>下一页</button><span data-obs-jump="Realtime">${pageJump().renderJump({...pagination,label:'实时任务监控'})}</span></div></div>`;
    }
    if (tab === 'scheduled') {
      local.monitorDetails = [];
      const params=new URLSearchParams({page:String(local.scheduledPage),page_size:'20'});
      const data=await ctx.api(`/api/uic/observability/scheduled?${params}`); const groups=data.groups||groupRowsByInstitution(data.tasks||[]),pagination=data.pagination||{page:1,pages:1,total:0};
      return `<div class="obs-group-list">${renderInstitutionGroups(ctx, groups, row=>{const summary=row.latest_run?.result_summary||{};return `<div class="obs-task-ref"><div><strong>${ctx.escapeHtml(row.name)}</strong><small>${ctx.escapeHtml(row.schedule_id)}</small></div><div>${row.enabled?tag('已启用','health-healthy'):tag('已停用','health-unknown')} ${modulesText(row.module_codes)}</div><div>下次：${ctx.escapeHtml(ctx.formatTime(row.next_run_at))}<small>${row.latest_run?`最近：${ctx.escapeHtml(row.latest_run.status)}`:'暂无运行'}；执行：${ctx.escapeHtml((summary.executed_modules||[]).join('、')||'—')}</small><div class="button-row">${monitorDetailButton('scheduled', row)}</div></div></div>`;}, '暂无定时任务')}</div><div class="obs-pagination"><span>共 ${pagination.total||0} 条</span><div><button class="button secondary" id="obsScheduledPrev" ${pagination.page<=1?'disabled':''}>上一页</button><span>${pagination.page} / ${pagination.pages}</span><button class="button secondary" type="button" id="obsScheduledNext" ${pagination.page>=pagination.pages?'disabled':''}>下一页</button><span data-obs-jump="Scheduled">${pageJump().renderJump({...pagination,label:'定时任务监控'})}</span></div></div>`;
    }
    if (tab === 'exceptions') {
      const pageKey=exceptionPageKey(exceptionScope),page=local[pageKey];
      const data=await ctx.api(`/api/uic/observability/exceptions?page=${page}&page_size=20&scope=${exceptionScope}`);
      if(!isCurrent())return '';
      const unassociated=exceptionScope==='task'?'未关联机构的任务异常':unassociatedInstitutionName;
      const groups=data.groups||groupRowsByInstitution(data.events||data.items||[], {statusOf:row=>row.result, refsOf:row=>[{id:row.institution_id||'__unassociated__', name:row.institution_name_snapshot||row.institution_id||unassociated}]}),pagination=data.pagination||{page:1,pages:1,total:0};
      local[pageKey]=Math.max(1,Number(pagination.page)||1);
      local.exceptionDetails=[];
      const body = renderInstitutionGroups(ctx, groups, row=>{const index=local.exceptionDetails.push(row)-1;return `<div class="obs-task-ref"><div>${resultTag(row.result)} <strong>${ctx.escapeHtml(eventNames[row.event_code]||row.event_code)}</strong>${row.severity==='recovery'?'<small>已恢复</small>':''}</div><div>${ctx.escapeHtml(text(row.target_type==='survey_platform'?surveyPlatforms.label(row.target_id,row.target_name_snapshot):row.target_name_snapshot||row.target_id))}<small>${ctx.escapeHtml(text(row.detail?.reason||row.detail?.message))}</small></div><div>${ctx.escapeHtml(ctx.formatTime(row.created_at))}<small>${ctx.escapeHtml(row.source_name)}</small><button class="link-button" data-monitor-event-detail="${index}">详情</button></div></div>`;}, '暂无异常记录');
      return `<div class="obs-group-list">${body}</div><div class="obs-pagination"><span>共 ${pagination.total} 条</span><div><button class="button secondary" id="obsExceptionPrev" ${pagination.page<=1?'disabled':''}>上一页</button><span>${pagination.page} / ${pagination.pages}</span><button class="button secondary" type="button" id="obsExceptionNext" ${pagination.page>=pagination.pages?'disabled':''}>下一页</button><span data-obs-jump="Exception">${pageJump().renderJump({...pagination,label:'异常记录'})}</span></div></div>`;
    }
    const data=await ctx.api('/api/uic/observability/status'); const saved=new Map((data.statuses||[]).map(item=>[`${item.target_kind}:${item.target_code}`,item]));
    const batchConcurrency=Number(data.batch_concurrency||4);
    return `<div class="obs-status-head"><div><strong>最新状态</strong><button class="obs-help" id="obsRules" aria-label="查看状态判断规则">?</button></div><span id="obsDetectProgress" class="muted">真实业务最小探测（example.com / 1页 / 最多1条）；检测全部并发上限 ${batchConcurrency} 路</span></div>
      <div class="obs-rules" id="obsRulesPanel"><strong>状态判断规则</strong><button class="icon-button" id="obsRulesClose" aria-label="关闭">×</button><ul><li>正常：成功率≥90%</li><li>波动：成功率60%～89%</li><li>异常：成功率＜60%，或最近连续3次失败</li><li>样本不足：有效任务少于3次</li><li>暂无数据：最近12小时没有相关任务</li></ul></div>
      ${Object.entries(targetGroups).map(([kind,group])=>`<section class="obs-status-group"><div class="obs-group-title"><h2>${group.title}</h2><span>${kind==='core'?'核心服务状态':'主动接口与近12小时业务状态分别判断'}</span></div><div class="obs-status-list">${Object.entries(group.items).map(([code,name])=>{const item=saved.get(`${kind}:${code}`)||{},active=item.active||null,passive=item.passive||null;return `<div class="obs-status-row"><div><strong>${name}</strong><small>接口：${ctx.escapeHtml(text(active?.detail?.reason,'尚未检测'))}<br>业务：${ctx.escapeHtml(text(passive?.detail?.reason,'最近12小时暂无判断'))}</small></div><div><small>接口健康</small>${statusTag(active?.status||'unknown')}</div><div><small>业务状态</small>${statusTag(passive?.status||'no_data')}</div><div>${ctx.escapeHtml(ctx.formatTime(active?.checked_at))}<small>业务：${ctx.escapeHtml(ctx.formatTime(passive?.checked_at))}</small></div><div>${ctx.escapeHtml(active?.metrics?.duration_ms!==undefined?`${active.metrics.duration_ms}ms`:'—')}<small>${passive?.metrics?.sample_count!==undefined?`${passive.metrics.sample_count}个业务样本`:'—'}</small></div><button class="link-button" data-detect-kind="${kind}" data-detect-code="${code}">检测接口</button></div>`;}).join('')}</div></section>`).join('')}`;
  }

  const monitorScopes = new WeakMap();
  const monitorAllowed = ctx => typeof ctx.can === 'function' && ctx.can('monitor.read');
  const loadingMonitor = '<div class="boot"><span class="spinner"></span><span>正在加载监控数据…</span></div>';
  function createMonitorScope(ctx, host, isCurrent, legacy=false) {
    const previous=monitorScopes.get(host); if(previous)previous.dispose();
    const controls=[];let observer;
    const clear=([node,key,handler])=>{if(node[key]===handler)node[key]=null;};
    const scope={disposed:false,anchor:null,capture(){this.anchor=host.firstElementChild;},
      prune(){for(let i=controls.length-1;i>=0;i--)if(controls[i][0].isConnected===false)clear(controls.splice(i,1)[0]);},
      dispose(){this.disposed=true;observer?.disconnect();controls.splice(0).forEach(clear);},
      alive:()=>!scope.disposed && monitorScopes.get(host)===scope && host.isConnected!==false && (!scope.anchor || host.contains(scope.anchor)) && isCurrent() && (legacy ? !ctx.can || ctx.can('monitor.read') : monitorAllowed(ctx)),
      bind(node,key,handler){if(!node)return;const guarded=event=>{if(scope.alive() && node.isConnected!==false)return handler(event);};node[key]=guarded;controls.push([node,key,guarded]);}};
    monitorScopes.set(host,scope);
    if(typeof MutationObserver!=='undefined'){observer=new MutationObserver(()=>{scope.prune();if(!scope.alive())scope.dispose();});observer.observe(host,{childList:true,subtree:true});}
    return scope;
  }
  function summaryMarkup(ctx, summary) {
    const averageDuration=summary.today_average_duration_seconds==null?'暂无有效耗时数据':`${ctx.escapeHtml(summary.today_average_duration_seconds)} 秒`;
    const stat=(label,value,suffix,kind='')=>`<div class="stat"><span>${label}</span><strong class="${kind}">${ctx.escapeHtml(value)}</strong><small>${suffix}</small></div>`;
    return `<div class="stats obs-monitor-stats">${stat('当前排队',summary.queued||0,'任务')}${stat('当前执行',summary.running||0,'任务')}${stat('今日完成',summary.today_completed||0,'任务')}${stat('今日异常',summary.today_failed||0,'任务','obs-danger-text')}${stat('今日成功率',summary.today_success_rate==null?'—':`${summary.today_success_rate}%`,'全部任务')}<div class="stat"><span>平均耗时</span><strong>${averageDuration}</strong><small>有效样本 ${ctx.escapeHtml(summary.today_duration_sample_count||0)} 个</small></div></div>`;
  }
  async function renderTaskSummary(ctx, {host,isCurrent=()=>true}) {
    if(!host || !monitorAllowed(ctx) || !isCurrent())return;
    const scope=createMonitorScope(ctx,host,isCurrent);
    const load=async()=>{
      if(!scope.alive())return; host.innerHTML=loadingMonitor;scope.capture();scope.prune();
      try{const data=await ctx.api('/api/uic/observability/summary');if(scope.alive()){host.innerHTML=summaryMarkup(ctx,data.summary||{});scope.capture();}}
      catch(error){if(!scope.alive())return;host.innerHTML=`<div class="empty">任务概况加载失败：${ctx.escapeHtml(error.message||'请稍后重试')} <button class="button secondary small" data-summary-retry>重试</button></div>`;scope.capture();scope.bind(host.querySelector('[data-summary-retry]'),'onclick',load);}
    };
    await load(); return ()=>scope.dispose();
  }
  function currentMonitorTab(){return local.monitorTab;}
  function currentSystemTab(){return local.systemTab;}

  // A request captures its tab and generation. Late replies never write into a new tab.
  function bodyLoader(ctx,host,scope,tabOf,exceptionScope='all') {
    let generation=0;
    return async function load(){
      if(!scope.alive())return;const body=host.querySelector('#obsMonitorBody');if(!body)return;
      const request=++generation,tab=tabOf();body.innerHTML=loadingMonitor;scope.prune();
      const active=()=>scope.alive() && generation===request && tabOf()===tab && host.querySelector('#obsMonitorBody')===body;
      let succeeded=true;
      try{const html=await monitorBody(ctx,tab,exceptionScope,active);if(!active())return false;body.innerHTML=html;}
      catch(error){if(!active())return false;succeeded=false;body.innerHTML=`<div class="empty">监控数据加载失败：${ctx.escapeHtml(error.message||'请稍后重试')} <button class="button secondary small" id="obsMonitorRetry">重试</button></div>`;}
      bindMonitor(ctx,{host,scope,refreshBody:load,isCurrent:active,exceptionScope});
      return succeeded;
    };
  }
  async function renderTaskExceptions(ctx,{host,isCurrent=()=>true}) {
    if(!host || !monitorAllowed(ctx) || !isCurrent())return;
    local.monitorTab='exceptions';const scope=createMonitorScope(ctx,host,isCurrent);
    host.innerHTML='<section class="panel"><div id="obsMonitorBody"></div></section><div class="obs-drawer" id="obsDrawer"></div>';
    scope.capture();
    await bodyLoader(ctx,host,scope,()=> 'exceptions','task')(); return ()=>scope.dispose();
  }
  async function renderSystemStatus(ctx,{isCurrent=()=>true}={}) {
    if(!monitorAllowed(ctx) || !isCurrent())return;const host=document.querySelector('#content');if(!host)return;
    local.monitorTab='system';local.systemTab=ctx.getSystemTab?.()==='exceptions'?'exceptions':'status';
    const scope=createMonitorScope(ctx,host,isCurrent);ctx.setCrumb('系统状态');
    host.innerHTML=`${ctx.pageTitle('系统状态','查看接口与业务状态，以及登录、资料维护等系统异常。','<button id="obsRefresh" class="button secondary">刷新</button><button id="obsDetectAll" class="button primary">检测全部接口健康状态</button>')}<section class="panel"><div class="tabs obs-tabs" role="tablist">${[['status','接口与业务状态'],['exceptions','异常记录']].map(([value,label])=>`<button class="tab ${local.systemTab===value?'active':''}" type="button" data-system-tab="${value}" role="tab" aria-selected="${local.systemTab===value}">${label}</button>`).join('')}</div><div id="obsMonitorBody"></div></section><div class="obs-drawer" id="obsDrawer"></div>`;
    scope.capture();
    const load=bodyLoader(ctx,host,scope,()=>local.systemTab==='exceptions'?'exceptions':'system','system');
    let tabGeneration=0;
    const syncTabs=()=>{
      host.querySelectorAll('[data-system-tab]').forEach(button=>{const selected=button.dataset.systemTab===local.systemTab;button.classList.toggle('active',selected);button.setAttribute('aria-selected',String(selected));});
      host.querySelector('#obsDetectAll').hidden=local.systemTab!=='status';
    };
    host.querySelectorAll('[data-system-tab]').forEach(button=>scope.bind(button,'onclick',async()=>{tabGeneration++;local.systemTab=button.dataset.systemTab;ctx.setSystemTab?.(local.systemTab);syncTabs();await load();}));
    syncTabs();bindSystemActions(ctx,host,scope,load,undefined,()=>local.systemTab==='status',()=>tabGeneration);await load();return ()=>scope.dispose();
  }
  function bindSystemActions(ctx,host,scope,refresh,activateSystem,canDetect=()=>true,detectionContext=()=>0) {
    scope.bind(host.querySelector('#obsRefresh'),'onclick',async()=>{const succeeded=await refresh();if(scope.alive() && succeeded!==false)ctx.toast('页面状态已刷新');});
    const button=host.querySelector('#obsDetectAll');
    scope.bind(button,'onclick',async()=>{
      if(!canDetect())return;
      const context=detectionContext(),active=()=>scope.alive()&&canDetect()&&detectionContext()===context;
      button.disabled=true;button.textContent='检测中…';
      try{const result=await ctx.api('/api/uic/observability/status/detect-all',{method:'POST'});if(!active())return;const summary=result.summary||{};ctx.toast(`检测完成：${summary.healthy||0}项正常，${summary.degraded||0}项降级，${summary.failed||0}项异常，${summary.unavailable||0}项不可检测，${summary.skipped||0}项跳过（并发上限${result.batch_concurrency||4}路）`,Boolean(summary.failed));if(activateSystem)activateSystem();await refresh();}
      catch(error){if(active())ctx.toast(error.message||'检测失败',true);}
      finally{if(scope.alive()){button.disabled=false;button.textContent='检测全部接口健康状态';}}
    });
  }
  async function renderMonitor(ctx,{preserveTab=false,isCurrent=()=>true}={}) {
    if((ctx.can && !ctx.can('monitor.read')) || !isCurrent())return;
    if(!preserveTab)local.monitorTab='scheduled';const host=document.querySelector('#content');if(!host)return;
    const scope=createMonitorScope(ctx,host,isCurrent,true);ctx.setCrumb('运行监控');
    host.innerHTML=`${ctx.pageTitle('运行监控','查看任务执行、异常记录与系统组件最新状态。','<button id="obsRefresh" class="button secondary">刷新</button><button id="obsDetectAll" class="button primary">检测全部接口健康状态</button>')}<div id="obsLegacySummary"></div><section class="panel">${monitorTabs()}<div id="obsMonitorBody"></div></section><div class="obs-drawer" id="obsDrawer"></div>`;
    scope.capture();
    const summaryHost=host.querySelector('#obsLegacySummary');
    const loadSummary=async()=>{if(!scope.alive())return;try{const data=await ctx.api('/api/uic/observability/summary');if(scope.alive())summaryHost.innerHTML=summaryMarkup(ctx,data.summary||{});}catch(error){if(scope.alive()){summaryHost.innerHTML=`<div class="empty">任务概况加载失败：${ctx.escapeHtml(error.message)} <button class="button secondary" data-summary-retry>重试</button></div>`;scope.bind(summaryHost.querySelector('[data-summary-retry]'),'onclick',loadSummary);}}};
    const load=bodyLoader(ctx,host,scope,()=>local.monitorTab);
    const activateSystem=()=>{local.monitorTab='system';host.querySelectorAll('[data-monitor-tab]').forEach(item=>item.classList.toggle('active',item.dataset.monitorTab==='system'));};
    host.querySelectorAll('[data-monitor-tab]').forEach(button=>scope.bind(button,'onclick',async()=>{local.monitorTab=button.dataset.monitorTab;host.querySelectorAll('[data-monitor-tab]').forEach(item=>item.classList.toggle('active',item===button));await load();}));
    bindSystemActions(ctx,host,scope,async()=>{const result=await Promise.all([loadSummary(),load()]);return result[1];},activateSystem);
    await Promise.all([loadSummary(),load()]);return ()=>scope.dispose();
  }
  function bindMonitor(ctx,{host,scope,refreshBody,isCurrent,exceptionScope='all'}) {
    const bind=(node,handler)=>scope.bind(node,'onclick',event=>{if(isCurrent())return handler(event);});
    for(const [kind,key] of [['Scheduled','scheduledPage'],['Realtime','realtimePage'],['Exception',exceptionPageKey(exceptionScope)]])pageJump().bindJump(host.querySelector(`[data-obs-jump="${kind}"]`),{onJump:async number=>{if(!isCurrent())return;local[key]=number;await refreshBody();},onError:error=>ctx.toast(error.message,true)});
    const rules=host.querySelector('#obsRulesPanel'),help=host.querySelector('#obsRules');
    const hideRules=()=>rules?.classList.remove('open');
    bind(help,event=>{event.stopPropagation();rules.classList.add('open');const box=help.getBoundingClientRect(),width=Math.min(440,window.innerWidth-32);rules.style.left=`${Math.max(16,Math.min(box.left,window.innerWidth-width-16))}px`;rules.style.top=`${Math.max(16,Math.min(box.bottom+8,window.innerHeight-rules.offsetHeight-16))}px`;rules.setAttribute('tabindex','-1');rules.focus?.();});
    bind(host.querySelector('#obsRulesClose'),hideRules);
    // Rules listeners live on their own nodes, so removing the page removes the scope.
    scope.bind(rules,'onkeydown',event=>{if(event.key==='Escape')hideRules();});
    scope.bind(rules,'onfocusout',event=>{if(!rules.contains?.(event.relatedTarget))hideRules();});
    bind(host.querySelector('#obsRealtimeSearch'),async()=>{local.realtimeQuery=host.querySelector('#obsRealtimeQuery').value.trim();local.realtimeStatus=host.querySelector('#obsRealtimeStatus').value;local.realtimePage=1;await refreshBody();});
    for(const [id,key,delta] of [['obsScheduledPrev','scheduledPage',-1],['obsScheduledNext','scheduledPage',1],['obsRealtimePrev','realtimePage',-1],['obsRealtimeNext','realtimePage',1],['obsExceptionPrev',exceptionPageKey(exceptionScope),-1],['obsExceptionNext',exceptionPageKey(exceptionScope),1]])bind(host.querySelector(`#${id}`),async()=>{local[key]=Math.max(1,local[key]+delta);await refreshBody();});
    bind(host.querySelector('#obsMonitorRetry'),refreshBody);
    host.querySelectorAll('[data-obs-toggle]').forEach(button=>bind(button,()=>{const id=button.dataset.obsToggle;local.touchedGroups.add(id);const next=button.getAttribute('aria-expanded')!=='true';if(next)local.expandedGroups.add(id);else local.expandedGroups.delete(id);const panel=button.closest('[data-obs-group]')?.querySelector('.obs-group-panel');button.setAttribute('aria-expanded',next?'true':'false');if(panel)panel.hidden=!next;}));
    const details=local.monitorDetails.slice(),events=(local.exceptionDetails||[]).slice();
    host.querySelectorAll('[data-monitor-task-detail]').forEach(button=>bind(button,()=>{const detail=details[Number(button.dataset.monitorTaskDetail)];if(detail)showMonitorTaskDetail(ctx,detail.kind,detail.row,host);}));
    host.querySelectorAll('[data-monitor-event-detail]').forEach(button=>bind(button,()=>{const event=events[Number(button.dataset.monitorEventDetail)];if(event)showDrawer(ctx,event,host);}));
    host.querySelectorAll('[data-detect-kind]').forEach(button=>bind(button,async()=>{button.disabled=true;button.textContent='检测中…';try{await ctx.api('/api/uic/observability/status/detect',{method:'POST',body:{target_kind:button.dataset.detectKind,target_code:button.dataset.detectCode}});if(!scope.alive() || !isCurrent())return;ctx.toast('检测完成');await refreshBody();}catch(error){if(scope.alive() && isCurrent())ctx.toast(error.message||'检测失败',true);}finally{if(scope.alive() && isCurrent() && button.isConnected!==false){button.disabled=false;button.textContent='检测接口';}}}));
  }

  window.UICObservability = {renderAudit, renderMonitor, renderTaskSummary, renderTaskExceptions, renderSystemStatus, currentMonitorTab, currentSystemTab};
})();
