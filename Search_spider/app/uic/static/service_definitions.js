(function (root, factory) {
  'use strict';
  const exports = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = exports;
  if (root) {
    root.UICServiceDefinitions = exports;
    root.initializeServiceDefinitionsPage = exports.initializeServiceDefinitionsPage;
  }
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const TYPE_LABELS = {
    text:'单行文本', textarea:'多行文本', number:'数字', boolean:'是/否', url:'URL',
    domain:'域名', ip:'IP', email:'邮箱', phone:'电话', image:'图片/Icon', hash:'哈希值',
    system_id:'系统编号', institution_ref:'机构引用',
  };
  const CATEGORIES = {assets:'自有资产',white:'白名单',gray:'灰名单'};
  const VIEW_ACTIONS = {assets:'openOwnedAssets',white:'openWhitelist',gray:'openGraylist'};
  const LIST_TYPES = new Set(['text','textarea','domain','ip','url']);

  const activeFieldCount = fields => (fields || []).filter(field => field.enabled).length;
  const ownershipLabel = field => ({public:'公共档案引用', system:'系统生成', module:'模块专属'}[field?.ownership || 'module'] || '模块专属');
  const requiredLabel = field => field?.required ? '必填' : '选填';
  const canManageRequired = user => Boolean(user?.is_superadmin);
  const filterFields = (fields, activeOnly) => (fields || []).filter(field => !activeOnly || field.enabled);

  async function initializeServiceDefinitionsPage({api, escapeHtml, toast, user, token}) {
    const host = document.querySelector('#serviceDefinitionApp');
    if (!host) return;
    globalThis.UICServiceDefinitionLists?.initialize?.({api, escapeHtml, toast, user, download:({kind,module,state}) => {
      const base = `/api/uic/service-definitions/${encodeURIComponent(module.module_code)}`;
      if (kind === 'assets' || kind === 'gray') {
        const label = CATEGORIES[kind];
        const path = kind === 'assets' ? 'owned-assets' : 'lists/gray';
        return globalThis.UICDataPackages?.openTableExport?.({api,escapeHtml,toast,title:`导出${label}`,
          filename:`${module.display_name}-${label}`,endpoint:`${base}/${path}/export`,
          filters:Object.fromEntries(Object.entries(state).filter(([key])=>key==='q'||key.startsWith('field_')))});
      }
      const keywords = kind === 'keywords';
      return globalThis.UICDataPackages?.openExport?.({
        endpoint:`${base}/${keywords ? 'keywords' : 'lists/white'}/export`,
        filters:keywords ? state : {...state,view:'module_whitelist'},categories:[keywords ? 'keyword' : 'list_entry'],
        token, toast, defaultName:`${module.display_name}-${keywords ? '关键字' : '白名单'}`,
      });
    }});
    const moduleFields = fields => (fields || []).filter(field => (field.ownership || 'module') === 'module');
    let modules = [], currentCode = '', activeOnly = false, category = 'assets';

    const load = async preferredCode => {
      const data = await api('/api/uic/service-definitions?include_default_owner=1');
      modules = data.modules || [];
      currentCode = modules.some(module => module.module_code === preferredCode)
        ? preferredCode
        : (modules.some(module => module.module_code === currentCode) ? currentCode : modules[0]?.module_code || '');
      render();
    };

    const fieldTypeOptions = assetFields => Object.entries(TYPE_LABELS).filter(([value]) => assetFields || LIST_TYPES.has(value)).map(([value, label]) =>
      `<option value="${value}">${escapeHtml(label)}</option>`
    ).join('');

    const fieldButton = (label, classes, attributes, reason) => {
      const button = `<button type="button" class="${classes}" ${attributes} ${reason ? 'disabled' : ''}>${label}</button>`;
      return reason ? `<span class="service-field-permission" tabindex="0" aria-label="${label}，${reason}">${button}<span role="tooltip" class="service-field-permission-hint">${reason}</span></span>` : button;
    };
    const rowActions = (field, reason) => {
      const key = escapeHtml(field.field_id ?? field.field_code);
      return `<div class="button-row service-field-actions">
        ${fieldButton('编辑', 'button secondary small', `data-edit-service-field="${key}"`, reason)}
        ${fieldButton('删除', 'button danger small', `data-delete-service-field="${key}"`, reason)}
      </div>`;
    };
    const fieldStatus = enabled => `<span class="status ${enabled ? 'enabled' : ''}">${enabled ? '启用' : '已停用'}</span>`;
    const renderAssetFields = (fields, reason) => `
      <div class="table-wrap service-field-table"><table class="table">
        <thead><tr><th>字段名称</th><th>数据归属</th><th>数据类型</th><th>必填状态</th><th>填写说明 / 备注</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>${fields.length ? fields.map(field => `<tr class="${field.enabled ? '' : 'service-field-disabled'}" data-service-field-row="${field.field_id}">
          <td><strong>${escapeHtml(field.field_name)}</strong>${field.public_field_code ? `<small class="field-code">${escapeHtml(field.public_field_code)}</small>` : ''}</td>
          <td><span class="tag">${ownershipLabel(field)}</span></td>
          <td>${escapeHtml(TYPE_LABELS[field.data_type] || field.data_type)}</td>
          <td>${fieldButton(requiredLabel(field), `required-chip ${field.required ? 'required' : ''}`, `data-toggle-required="${field.field_id}" data-required="${field.required}"`, reason)}</td>
          <td>${escapeHtml(field.help_text || '—')}</td><td>${fieldStatus(field.enabled)}</td>
          <td>${rowActions(field, reason)}</td>
        </tr>`).join('') : '<tr><td colspan="7" class="empty">当前筛选下没有字段</td></tr>'}</tbody>
      </table></div>`;

    const renderListFields = (fields, definition, reason) => {
      const rows = fields.map(field => {
        const note = field.help_text || (field.field_code === 'note' ? '记录原因或补充说明' : '—');
        const key = escapeHtml(field.field_code);
        const toggle = fieldButton(requiredLabel(field), `required-chip ${field.required ? 'required' : ''}`,
          `data-toggle-required="${key}" data-required="${Boolean(field.required)}"`, reason);
        return `<tr><td><strong>${escapeHtml(field.field_name)}</strong></td>
          <td>${escapeHtml(TYPE_LABELS[field.data_type] || field.data_type)}</td><td>${toggle}</td>
          <td>${escapeHtml(note)}</td><td>${fieldStatus(definition?.enabled && field.enabled !== false)}</td>
          <td>${rowActions(field, reason)}</td></tr>`;
      });
      return `<div class="table-wrap service-field-table"><table class="table">
        <thead><tr><th>字段名称</th><th>数据类型</th><th>必填状态</th><th>填写说明 / 备注</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>${rows.join('') || '<tr><td colspan="6" class="empty">当前模块未配置字段</td></tr>'}</tbody>
      </table></div>`;
    };

    const render = () => {
      const current = modules.find(module => module.module_code === currentCode);
      if (!current) { host.innerHTML = '<div class="empty">暂无服务模块</div>'; return; }
      const definitions = new Map((current.list_definitions || []).map(item => [item.list_kind, item]));
      const categories = Object.keys(CATEGORIES).filter(kind => kind !== 'gray' || definitions.get(kind)?.configured);
      if (!categories.includes(category)) category = 'assets';
      const assetFields = category === 'assets';
      const fields = assetFields ? filterFields(moduleFields(current.fields), activeOnly) :
        (definitions.get(category)?.fields || []).filter(field => !(field.read_only && field.field_code === 'updated_at'));
      const isAdmin = canManageRequired(user);
      const reason = !isAdmin ? '需要管理员权限' : !current.enabled ? '当前模块已停用' : '';
      const owner = current.default_owner;
      const ownerName = owner?.status === 'unconfigured' ? '未配置' : owner?.display_name || '不可用';
      const tabLabel = CATEGORIES[category];
      host.innerHTML = `<div class="service-definition-layout">
        <aside class="panel service-module-panel">
          <div class="panel-head"><div><h2>服务模块</h2><p>共 ${modules.length} 个模块</p></div>${isAdmin ? '<button type="button" class="button secondary small" data-add-service-module>新增</button>' : ''}</div>
          <div class="service-module-list">${modules.map(module => `<button type="button" class="service-module-button ${module.module_code === currentCode ? 'active' : ''} ${module.enabled ? '' : 'disabled'}" data-service-module="${escapeHtml(module.module_code)}"><span>${escapeHtml(module.display_name)}</span><small>${activeFieldCount(moduleFields(module.fields))} 个启用字段 · ${module.enabled ? '启用' : '已停用'}</small></button>`).join('')}</div>
        </aside>
        <section class="panel service-field-panel">
          <div class="panel-head service-field-heading"><div><div class="heading-line"><h2>${escapeHtml(current.display_name)}</h2>${fieldStatus(current.enabled)}</div><p data-service-default-owner>默认负责人：<strong>${escapeHtml(ownerName)}</strong></p><p>${escapeHtml(current.description)}</p></div>${isAdmin ? `<button type="button" class="button ${current.enabled ? 'danger' : 'secondary'}" data-toggle-service-module data-enabled="${current.enabled}">${current.enabled ? '停用模块' : '启用模块'}</button>` : ''}</div>
          <div class="tabs service-field-tabs" role="tablist" aria-label="服务字段分类">${categories.map(kind => `<button type="button" role="tab" class="tab ${kind === category ? 'active' : ''}" id="service-field-tab-${kind}" aria-selected="${kind === category}" tabindex="${kind === category ? 0 : -1}" aria-controls="service-field-category" data-service-field-category="${kind}">${CATEGORIES[kind]}</button>`).join('')}</div>
          <section id="service-field-category" role="tabpanel" aria-labelledby="service-field-tab-${category}">
            <div class="panel-body service-field-toolbar"><div class="service-field-toolbar-label"><h3>${tabLabel}字段</h3>${assetFields ? `<label class="service-active-filter"><input type="checkbox" data-active-service-fields ${activeOnly ? 'checked' : ''}> 仅看启用字段</label>` : ''}</div>
              <div class="button-row">${fieldButton('新增字段', 'button', 'data-add-service-field', reason)}<button type="button" class="button secondary service-field-view" data-view-service-records>查看${tabLabel}</button></div>
            </div>
            ${assetFields ? renderAssetFields(fields, reason) : renderListFields(fields, definitions.get(category), reason)}
          </section>
        </section>
      </div>
      <dialog id="serviceFieldDialog" class="uic-dialog" aria-labelledby="serviceFieldDialogTitle"><form method="dialog" id="serviceFieldForm">
        <div class="dialog-head"><h2 id="serviceFieldDialogTitle">新增字段</h2><button type="button" class="icon-button" data-close-service-field aria-label="关闭">×</button></div>
        <div class="dialog-body">
          <label class="field">字段名称<input class="input" name="field_name" maxlength="191" required></label>
          <label class="field">数据类型<select class="select" name="data_type">${fieldTypeOptions(assetFields)}</select></label>
          <label class="check"><input type="checkbox" name="required"> 设为必填字段</label>
          <label class="field">填写说明<textarea class="textarea" name="help_text" rows="3"></textarea></label>
          <div class="task-mode-warning" role="alert" data-field-error hidden></div>
        </div>
        <div class="dialog-actions"><button type="button" class="button secondary" data-close-service-field>取消</button><button type="submit" class="button">保存</button></div>
      </form></dialog>
      ${isAdmin ? '<dialog id="serviceModuleDialog" class="uic-dialog"><form method="dialog" id="serviceModuleForm"><div class="dialog-head"><div><h2>新增服务模块</h2><p>创建后会自动生成模块编辑权限和白、黑、灰名单占位。</p></div><button type="button" class="icon-button" data-close-service-module aria-label="关闭">×</button></div><div class="dialog-body"><div class="field"><label>模块名称</label><input class="input" name="display_name" required></div><div class="field"><label>模块说明</label><textarea class="textarea" name="description" rows="3"></textarea></div></div><div class="dialog-actions"><button type="button" class="button secondary" data-close-service-module>取消</button><button type="submit" class="button">创建模块</button></div></form></dialog>' : ''}`;
      bind(current, fields, assetFields, !reason);
    };

    const bind = (current, fields, assetFields, editable) => {
      host.querySelectorAll('[data-service-module]').forEach(button => button.onclick = () => { currentCode = button.dataset.serviceModule; render(); });
      host.querySelector('[data-active-service-fields]')?.addEventListener('change', event => {
        activeOnly = event.currentTarget.checked;
        render();
        host.querySelector('[data-active-service-fields]')?.focus();
      });
      const tabs = [...host.querySelectorAll('[data-service-field-category]')];
      tabs.forEach((tab, index) => {
        tab.onclick = () => {
          category = tab.dataset.serviceFieldCategory;
          render();
          host.querySelector('#service-field-tab-' + category)?.focus();
        };
        tab.onkeydown = event => {
          const positions = {ArrowLeft:(index + tabs.length - 1) % tabs.length,
                             ArrowRight:(index + 1) % tabs.length, Home:0, End:tabs.length - 1};
          if (!Object.hasOwn(positions, event.key)) return;
          event.preventDefault();
          tabs[positions[event.key]].click();
        };
      });
      host.querySelector('[data-view-service-records]').onclick = () => {
        globalThis.UICServiceDefinitionLists?.[VIEW_ACTIONS[category]]?.(current);
      };
      const dialog = host.querySelector('#serviceFieldDialog');
      const form = host.querySelector('#serviceFieldForm');
      const errorNode = form.querySelector('[data-field-error]');
      const submit = form.querySelector('button[type="submit"]');
      const fieldKey = field => String(field.field_id ?? field.field_code);
      const findField = key => fields.find(field => fieldKey(field) === key);
      const base = `/api/uic/service-definitions/${encodeURIComponent(current.module_code)}`;
      const collection = `${base}/${assetFields ? 'fields' : `lists/${category}/fields`}`;
      const endpoint = key => assetFields ? `/api/uic/service-fields/${key}` : `${collection}/${encodeURIComponent(key)}`;
      const close = () => { if (!submit.disabled) dialog.close(); };
      dialog.oncancel = event => { if (submit.disabled) event.preventDefault(); };
      host.querySelectorAll('[data-close-service-field]').forEach(button => button.onclick = close);
      const open = field => {
        if (!editable) return;
        form.reset(); delete form.dataset.fieldKey;
        errorNode.hidden = true;
        host.querySelector('#serviceFieldDialogTitle').textContent = `${field ? '编辑' : '新增'}${CATEGORIES[category]}字段`;
        if (field) {
          form.dataset.fieldKey = fieldKey(field);
          form.elements.field_name.value = field.field_name;
          form.elements.data_type.value = field.data_type;
          form.elements.help_text.value = field.help_text || '';
          form.elements.required.checked = Boolean(field.required);
        }
        dialog.showModal(); form.elements.field_name.focus();
      };
      host.querySelector('[data-add-service-field]')?.addEventListener('click', () => open(null));
      host.querySelectorAll('[data-edit-service-field]').forEach(button => button.onclick = () => open(findField(button.dataset.editServiceField)));
      form.onsubmit = async event => {
        event.preventDefault();
        if (!editable || submit.disabled) return;
        const body = Object.fromEntries(new FormData(form));
        body.required = form.elements.required.checked;
        const key = form.dataset.fieldKey;
        submit.disabled = true;
        errorNode.hidden = true;
        try {
          await api(key ? endpoint(key) : collection, {method:key ? 'PATCH' : 'POST', body});
        } catch (error) {
          errorNode.textContent = error.message;
          errorNode.hidden = false;
          return;
        } finally { submit.disabled = false; }
        dialog.close(); toast(key ? '字段已更新' : '字段已新增'); await load(current.module_code);
      };
      host.querySelectorAll('[data-delete-service-field]').forEach(button => button.onclick = async () => {
        const field = findField(button.dataset.deleteServiceField);
        if (!editable || !field || !window.confirm(`确定删除「${field.field_name}」字段吗？历史记录中的值会保留。`)) return;
        button.disabled = true;
        try {
          await api(endpoint(fieldKey(field)), {method:'DELETE'});
          toast('字段已删除'); await load(current.module_code);
        } catch (error) { toast(error.message, true); }
        finally { button.disabled = false; }
      });
      host.querySelectorAll('[data-toggle-required]').forEach(button => button.onclick = async () => {
        if (!editable) return;
        const required = button.dataset.required === 'true';
        const fieldUrl = endpoint(button.dataset.toggleRequired);
        button.disabled = true;
        try {
          await api(assetFields ? fieldUrl + '/required' : fieldUrl, {
            method: assetFields ? 'POST' : 'PATCH', body: {required: !required},
          });
          toast(required ? '已改为选填' : '已改为必填；历史数据保持不变');
          await load(current.module_code);
        } catch (error) { toast(error.message, true); }
        finally { button.disabled = false; }
      });
      host.querySelector('[data-toggle-service-module]')?.addEventListener('click', async event => {
        const enabled = event.currentTarget.dataset.enabled === 'true';
        if (enabled && !window.confirm('确定停用该服务模块吗？已有定义与历史数据会保留。')) return;
        await api(`/api/uic/service-modules/${encodeURIComponent(current.module_code)}/status`, {method:'POST', body:{enabled:!enabled}});
        toast(enabled ? '服务模块已停用' : '服务模块已启用'); await load(current.module_code);
      });
      const moduleDialog = host.querySelector('#serviceModuleDialog');
      host.querySelector('[data-add-service-module]')?.addEventListener('click', () => moduleDialog.showModal());
      host.querySelectorAll('[data-close-service-module]').forEach(button => button.onclick = () => moduleDialog.close());
      host.querySelector('#serviceModuleForm')?.addEventListener('submit', async event => {
        event.preventDefault();
        const data = Object.fromEntries(new FormData(event.currentTarget));
        const result = await api('/api/uic/service-definitions/modules', {method:'POST', body:data});
        moduleDialog.close(); toast('服务模块已新增'); await load(result.module.module_code);
      });
    };

    await load('counterfeit_app');
  }

  return {TYPE_LABELS, activeFieldCount, ownershipLabel, requiredLabel, canManageRequired, filterFields, initializeServiceDefinitionsPage};
});
