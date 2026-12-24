(function(root) {
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});

  const endpoint = '/api/uic/syntax-rules';
  const platformLabels = surveyPlatforms.labels;
  const fieldValueKind = 'forbidden_field_value';
  const kinds = {max_connectors:'连接符总数上限',max_or_connectors:'OR 与 || 合计上限',max_connector_count:'指定连接符数量上限',forbidden_field:'禁用字段',forbidden_field_value:'禁用字段值',forbidden_connector:'禁用连接符',sha256_field:'SHA-256 字段',max_length:'语句长度上限'};

  const textKinds=new Set(['forbidden_field','sha256_field','forbidden_connector',fieldValueKind]);

  function displayValue(rule) {
    if (rule.kind === 'max_connector_count') return `${rule.value.connector} ≤ ${rule.value.limit}`;
    if (rule.kind === fieldValueKind) return `${rule.value.field} = ${JSON.stringify(rule.value.value)}`;
    return String(rule.value);
  }

  function element(tag,text,className) {
    const el=document.createElement(tag);
    if (text != null) el.textContent=text;
    if (className) el.className=className;
    return el;
  }
  function button(label,action,style='button secondary small') {
    const el=element('button',label,style); el.type='button'; el.onclick=action; return el;
  }
  async function render({host, api, platform, canManage, platformOnly=false}) {
    // Detaching this root invalidates callbacks when the page, user, or navigation changes.
    const wrapper=element('section',null,'panel syntax-rules-panel');
    host.replaceChildren(wrapper);
    let snapshot, busy=false, editor=null, focusPlatform=platformOnly ? null : platform;
    async function load() {
      wrapper.replaceChildren(element('p','正在加载规则…','panel-body'));
      try {
        snapshot=await api(endpoint);
        if (!wrapper.isConnected) return;
        draw();
      } catch (err) {
        if (!wrapper.isConnected) return;
        const feedback=element('p',err.message,'task-row-error'); feedback.setAttribute('role','alert');
        wrapper.replaceChildren(feedback,button('重试',load));
      }
    }
    function draw() {
      editor=null;
      const editable=canManage && snapshot.can_manage !== false;
      const content=element('div',null,'panel-body syntax-rule-platforms'), notice=element('div');
      notice.setAttribute('aria-live','polite');
      wrapper.replaceChildren(notice,content);
      if (snapshot.max_query_length) content.append(element('p',`可编辑测绘语句的长度上限为 ${snapshot.max_query_length} 个字符。`,'muted'));
      const platforms = platformOnly ? [platform] : snapshot.platforms;
      for (const key of platforms) {
        const group = element('section',null,'syntax-rule-platform');
        group.dataset.rulePlatform = key;
        const head = element('div',null,'syntax-rule-platform-head');
        head.append(element('h3',platformLabels[key] || key));
        const body = element('div');
        const fixedInputs = snapshot.fixed_platform_inputs?.[key];
        const configurable = !fixedInputs || snapshot.kinds_by_platform?.[key]?.length;
        if (editable && configurable) head.append(button('添加规则',()=>edit(key,body,null)));
        group.append(head,body);
        content.append(group);
        if (fixedInputs) {
          const list = element('ul',null,'muted');
          for (const description of fixedInputs) list.append(element('li',description));
          body.append(list);
          if (!configurable) continue;
        }
        const rules = snapshot.items.filter(rule=>rule.platform===key);
        if (!rules.length) {
          body.append(element('p','暂无单独配置的规则','muted syntax-rule-empty'));
          continue;
        }
        const wrap=element('div',null,'table-wrap'), table=element('table',null,'table');
        table.setAttribute('aria-label',(platformLabels[key] || key)+' 语法限制');
        const header=table.createTHead().insertRow();
        for (const title of ['规则类型','规则值','备注','更新时间']) header.append(element('th',title));
        if (editable) header.append(element('th','操作'));
        const tbody=table.createTBody();
        for (const rule of rules) {
          const row=tbody.insertRow();
          row.insertCell().textContent=kinds[rule.kind] || rule.kind;
          row.insertCell().textContent=displayValue(rule);
          const noteCell=row.insertCell();
          noteCell.className='syntax-rule-note';
          noteCell.textContent=rule.note || '—';
          row.insertCell().textContent=rule.updated_at ? root.UICInstitutionConfig.formatTime(rule.updated_at) : '—';
          if (editable) {
            const actions=element('div',null,'button-row');
            actions.append(button('编辑',()=>edit(key,body,rule)),button('删除',()=>remove(rule),'button danger small'));
            row.insertCell().append(actions);
          }
        }
        wrap.append(table); body.append(wrap);
      }
      if (focusPlatform) {
        const group = [...content.querySelectorAll('[data-rule-platform]')].find(item=>item.dataset.rulePlatform===focusPlatform);
        group?.scrollIntoView({block:'nearest'});
        focusPlatform = null;
      }
      function showError(message,target=notice) {
        const warning=element('p',message,'task-row-error'); warning.setAttribute('role','alert');
        target.replaceChildren(warning);
      }
      async function save(url,options,errorTarget) {
        if (busy || !wrapper.isConnected) return;
        busy=true;
        const controls=[...wrapper.querySelectorAll('button,input,select')];
        const previous=controls.map(control=>control.disabled);
        controls.forEach(control=>{control.disabled=true;});
        try {
          await api(url,options);
          if (wrapper.isConnected) await load();
        } catch (err) {
          if (wrapper.isConnected) showError(err.message,errorTarget);
        } finally {
          busy=false; controls.forEach((control,i)=>{if(control.isConnected)control.disabled=previous[i];});
        }
      }
      function remove(rule) {
        if (busy || !root.confirm(`删除 ${platformLabels[rule.platform] || rule.platform} 的「${kinds[rule.kind] || rule.kind}：${displayValue(rule)}」规则？`)) return;
        void save(`${endpoint}/${encodeURIComponent(rule.rule_id)}`,{method:'DELETE'},notice);
      }
      function edit(selected,body,rule) {
        if (busy) return;
        editor?.remove(); notice.replaceChildren();
        const form=element('form',null,'syntax-rule-editor');
        editor=form;
        form.append(element('h3',rule?'编辑规则':'添加规则'));
        const kindField=element('label','规则类型','field'), selectKind=element('select',null,'select');
        selectKind.setAttribute('aria-label','规则类型');
        const choices=snapshot.kinds_by_platform?.[selected] ||
          (selected==='es'?['max_length','forbidden_field']:Object.keys(kinds).filter(kind=>kind!==fieldValueKind));
        for (const kind of choices) selectKind.append(new Option(kinds[kind] || kind,kind));
        selectKind.value=rule?.kind || choices[0]; kindField.append(selectKind); form.append(kindField);
        const valueField=element('label',null,'field'), value=element('input',null,'input');
        const nameField=element('label','字段名','field'), fieldName=element('input',null,'input');
        fieldName.required=true; fieldName.placeholder=selected==='ds'?'domain':'product'; nameField.append(fieldName);
        const connectorField=element('label','连接符','field'), connector=element('select',null,'select');
        connector.setAttribute('aria-label','连接符');
        const symbols=snapshot.connectors_by_platform?.[selected] || ['AND','OR','&&','||'];
        for (const symbol of symbols) connector.append(new Option(symbol,symbol));
        connectorField.append(connector);
        value.required=true;
        if (rule?.kind==='max_connector_count') {
          connector.value=rule.value.connector;
          value.value=rule.value.limit;
        } else if (rule?.kind===fieldValueKind) {
          fieldName.value=rule.value.field;
          value.value=rule.value.value;
        } else {
          value.value=rule?.value ?? '';
        }
        function updateField() {
          const kind=selectKind.value;
          if (kind==='max_connector_count') kindField.after(connectorField);
          else connectorField.remove();
          if (kind===fieldValueKind) kindField.after(nameField);
          else nameField.remove();
          const numeric=!textKinds.has(kind);
          value.type=numeric?'number':'text';
          if (numeric) { value.step='1'; value.min=kind==='max_length'?'1':'0'; }
          else { value.removeAttribute('min'); value.removeAttribute('step'); }
          value.placeholder=kind===fieldValueKind?(selected==='ds'?'example':'WordPress'):
            selected==='ds'&&kind==='forbidden_field'?'domain_body':'';
          const labels={forbidden_connector:'连接符',[fieldValueKind]:'禁用值'};
          valueField.replaceChildren(numeric?'上限':labels[kind]||'字段名',value);
        }
        updateField();
        selectKind.onchange=()=>{value.value='';updateField();};
        const actions=element('div',null,'button-row'), submit=element('button','保存规则','button');
        submit.type='submit';
        actions.append(submit,button('取消',()=>{form.remove();editor=null;}));
        const feedback=element('div'); feedback.setAttribute('aria-live','polite');
        const noteLabel=element('label','备注','field'), note=element('textarea',null,'input');
        note.rows=3; note.maxLength=500; note.value=rule?.note || '';
        noteLabel.append(note);
        form.append(valueField,noteLabel,feedback,actions);
        form.onsubmit=e=>{
          e.preventDefault();
          const input=value.value.trim();
          if (!input || !form.reportValidity()) return;
          const kind=selectKind.value;
          let ruleValue=textKinds.has(kind)?input:Number(input);
          if (kind==='max_connector_count') ruleValue={connector:connector.value,limit:Number(input)};
          if (kind===fieldValueKind) ruleValue={field:fieldName.value.trim(),value:value.value};
          const payload={platform:selected,kind,value:ruleValue,note:note.value.trim()};
          void save(rule?`${endpoint}/${encodeURIComponent(rule.rule_id)}`:endpoint,{method:rule?'PATCH':'POST',body:payload},feedback);
        };
        body.prepend(form); selectKind.focus();
      }
    }
    await load();
  }
  root.UICSyntaxRules={render};
})(window);
