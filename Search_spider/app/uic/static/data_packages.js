(function(root,factory){'use strict';const api=factory();if(typeof module!=='undefined'&&module.exports)module.exports=api;if(root)root.UICDataPackages=api;})(typeof window!=='undefined'?window:globalThis,function(){
  'use strict';
  const pagination=globalThis.UICConfigPagination || (typeof require==='function' ? require('./config_pagination.js') : null);
  const PREVIEW_PAGE_SIZE=300;
  const formatOptions=selected=>[['xlsx','XLSX 工作簿'],['csv','CSV 文件'],['json','JSON 数据包'],['zip','ZIP 数据包']].map(([value,label])=>`<option value="${value}" ${value===selected?'selected':''}>${label}</option>`).join('');
  const templateFormatOptions=selected=>[['wide','宽表模板'],['json','JSON 模板']].map(([value,label])=>`<option value="${value}" ${value===selected?'selected':''}>${label}</option>`).join('');
  const packageCategories=[['institution','机构基础信息'],['ops','OPS 信息'],['keyword','关键词'],['survey_query','测绘语句'],['module_status','模块状态'],['list_entry','白名单'],['service_record','自有资产']];
  const countItems=[['create','新建'],['update','更新'],['duplicate','重复'],['unauthorized','无权限'],['invalid','无效'],['conflict','冲突'],['delete','删除']];
  const canConfirm=preview=>Number(preview?.counts?.create||0)+Number(preview?.counts?.update||0)+Number(preview?.counts?.delete||0)>0;
  const sourceText=source=>{if(!source)return '—';const location=source.sheet?` / ${source.sheet}`:source.json_path?` / ${source.json_path}`:'';return `${source.file||'上传文件'}${location}${source.row?` / 第 ${source.row} 行`:''}`;};
  const csvEscape=value=>{const text=String(value??'');return /[",\r\n]/.test(text)?`"${text.replace(/"/g,'""')}"`:text;};
  const templateHeaders=template=>(Array.isArray(template?.headers)&&template.headers.length?template.headers:['类别','OPS ID','机构ID','机构名称','服务模块编码','数据JSON','来源JSON']);
  const templateCsv=template=>{const headers=templateHeaders(template),rows=[headers];if(template?.example)rows.push(headers.map(header=>template.example[header]??''));return '\ufeff'+rows.map(row=>row.map(csvEscape).join(',')).join('\n')+'\n';};
  const templateFilename=(template,format)=>String(template?.filename||'ReconFlow标准导入模板.csv').replace(/\.[^.]+$/,'')+'.'+format;
  const templateJson=template=>JSON.stringify(template?.json||{version:2,scope:{},institutions:[{ops_tenant_id:'OPS-001',institution_id:'ORG-001',name:'示例机构',profile:{enterprise_name:'示例机构'}}]},null,2);
  const zipPreview=template=>[
    'manifest.json',
    `${template?.sheetName||'机构档案'}.csv`,
    '数据包.json',
    'assets/logos/ORG-001-logo.png',
    'assets/icons/ORG-001-icon.png'
  ].join('\n');
  const standardPreviewHtml=(template=null,esc=value=>String(value))=>{const csv=templateCsv(template),json=templateJson(template),zip=zipPreview(template);return `<section class="standard-package-preview" data-standard-package-preview><div class="standard-preview-info"><strong>${esc(template?.title||'标准版预览')}</strong><p>${esc(template?.description||'展示标准模板的一行示例结构；含图片时使用 ZIP，图片列填写包内路径或图片 URL。')}</p><div class="standard-preview-tabs"><button class="button secondary small active" type="button" data-standard-preview-tab="csv">宽表 CSV/XLSX</button><button class="button secondary small" type="button" data-standard-preview-tab="json">JSON</button><button class="button secondary small" type="button" data-standard-preview-tab="zip">ZIP结构</button></div></div><pre class="standard-preview-copy" data-standard-preview-copy data-preview-csv="${esc(csv)}" data-preview-json="${esc(json)}" data-preview-zip="${esc(zip)}">${esc(csv)}</pre></section>`;};
  const bindPreviewTabs=dialog=>dialog.querySelectorAll('[data-standard-preview-tab]').forEach(button=>button.onclick=()=>{const box=dialog.querySelector('[data-standard-preview-copy]');if(!box)return;dialog.querySelectorAll('[data-standard-preview-tab]').forEach(item=>item.classList.toggle('active',item===button));box.textContent=box.dataset[`preview${button.dataset.standardPreviewTab[0].toUpperCase()}${button.dataset.standardPreviewTab.slice(1)}`]||'';});
  const categoryChecks=(selected=null)=>packageCategories.map(([value,label])=>`<label class="check"><input type="checkbox" name="category" value="${value}" ${(selected==null||selected.includes(value))?'checked':''}> ${label}</label>`).join('');
  const scopeSelectorHtml=(options={},esc=value=>String(value))=>{const selector=options.scopeSelector;if(!selector)return '';const current=selector.currentInstitution||null,defaultScope=selector.defaultScope==='current'&&current?'current':'global',action=options.scopeAction||'';const currentName=current?.org_name||current?.name||'当前机构';const currentIdentity=[current?.ops_tenant_id?`OPS ID：${current.ops_tenant_id}`:'',current?.institution_id?`机构 ID：${current.institution_id}`:''].filter(Boolean);return `<fieldset class="transfer-scope-selector" data-transfer-scope-selector><legend class="data-package-sr-only">操作范围</legend><div class="data-package-scope-grid"><label class="transfer-scope-option"><input type="radio" name="transfer_scope" value="global" ${defaultScope==='global'?'checked':''}><span class="transfer-scope-control"></span><span class="transfer-scope-copy"><span class="transfer-scope-title"><strong>全局${esc(action)}</strong><em>默认</em></span><small>根据文件中的 OPS ID、机构 ID 和机构名称自动匹配；未匹配机构可新建。</small></span></label><label class="transfer-scope-option"><input type="radio" name="transfer_scope" value="current" ${defaultScope==='current'?'checked':''} ${current?'':'disabled'}><span class="transfer-scope-control"></span><span class="transfer-scope-copy"><span class="transfer-scope-title"><strong>仅当前机构</strong></span><small class="transfer-current-name">${current?esc(currentName):'暂无可选机构'}</small>${currentIdentity.map(item=>`<small>${esc(item)}</small>`).join('')}</span></label></div></fieldset>`;};
  const packageTemplateFormats=[['xlsx','XLSX','标准工作簿'],['csv','CSV','标准宽表'],['json','JSON','结构化数据包'],['zip','ZIP','完整数据包（含图片目录）']];
  const tableTemplateFormats=[['xlsx','Excel (.xlsx)'],['json','JSON']];
  const templateDownloadMenuHtml=(formats=packageTemplateFormats)=>`<div class="package-template-menu"><button type="button" class="button secondary" data-package-template-toggle aria-haspopup="menu" aria-expanded="false">⇩&nbsp; 下载模板&nbsp;⌄</button><div class="data-package-template-popover" data-package-template-menu role="menu" hidden>${formats.map(([format,label,description])=>`<button type="button" role="menuitem" data-package-template-format="${format}"><strong>${label}</strong>${description?`<span>${description}</span>`:''}</button>`).join('')}</div></div>`;
  const renderResolution=(row,esc,resolutions)=>{
    const resolution=row.resolution;
    if(!resolution)return '';
    const options=(resolution.options||[]).map(option=>{
      const selected=resolutions[resolution.key]===option.value;
      return `<button type="button" class="button secondary small${selected?' active':''}" aria-pressed="${selected}" data-resolution-key="${esc(resolution.key)}" data-resolution-value="${esc(option.value)}">${esc(option.label)}</button>`;
    }).join('');
    return `<div class="resolution-box" data-resolution="${esc(resolution.key)}"><strong>${esc(resolution.message||'请选择处理方式')}</strong><div class="button-row">${options}</div><label class="check small"><input type="checkbox" data-resolution-apply-all="${esc(resolution.key)}"> 将本次选择应用到本批次所有相同问题</label></div>`;
  };
  const previewValueHtml=(row,esc)=>{const value=row.original_value;if(value&&typeof value==='object'&&!Array.isArray(value)&&Object.values(value).some(item=>item&&typeof item==='object'&&('current'in item||'incoming'in item))){return Object.entries(value).map(([field,change])=>`<small><strong>${esc(field)}</strong> · 旧值：${esc(change?.current==null?'—':change.current)} · 新值：${esc(change?.incoming==null?'—':change.incoming)}</small>`).join('');}return `<small>${esc(value==null?'—':typeof value==='object'?JSON.stringify(value):value)}</small>`;};
  const previewResultHtml=(row,esc)=>{
    if(row.status!=='invalid')return esc(row.message||row.status);
    return `<strong>无效</strong>${row.message?`<small>${esc(row.message)}</small>`:''}`;
  };
  const renderPreview=(preview={},esc=value=>String(value),{page=1,resolutions={}}={})=>{
    const rows=preview.rows||[];
    const orderedRows=rows.filter(row=>row.status==='invalid').concat(rows.filter(row=>row.status!=='invalid'));
    const pages=Math.max(1,Math.ceil(orderedRows.length/PREVIEW_PAGE_SIZE));
    const currentPage=Math.max(1,Math.min(page,pages));
    const start=(currentPage-1)*PREVIEW_PAGE_SIZE;
    const rowsHtml=orderedRows.slice(start,start+PREVIEW_PAGE_SIZE).map(row=>`<tr class="preview-${esc(row.status)}">
      <td>${esc(sourceText(row.source))}</td>
      <td>${esc(row.institution_name||'—')}<small>${esc(row.ops_tenant_id?`OPS ${row.ops_tenant_id}`:row.institution_id||'—')} / ${esc(row.module_code||'—')}</small></td>
      <td>${esc(row.field||'—')}${previewValueHtml(row,esc)}</td>
      <td>${previewResultHtml(row,esc)}</td>
      <td>${renderResolution(row,esc,resolutions)||esc(row.suggestion||'—')}</td></tr>`).join('');
    const summary=countItems.map(([key,label])=>`<span><strong>${Number(preview.counts?.[key]||0)}</strong>${label}</span>`).join('');
    const controls=pagination?.renderPager({page:currentPage,pages},'导入预检')||'';
    return `<div class="transfer-summary">${summary}</div>${controls}<div class="table-wrap data-package-preview"><table class="table"><thead><tr><th>来源</th><th>机构 / 模块</th><th>字段与原值</th><th>预检结果</th><th>处理</th></tr></thead><tbody>${rowsHtml||'<tr><td colspan="5" class="empty">文件中没有可识别的数据行</td></tr>'}</tbody></table></div>`;
  };
  const moduleSelect=(modules=[],current='')=>modules.length?`<div class="field"><label>服务模块</label><select class="select" name="module_code" data-package-module><option value="">按文件识别</option>${modules.map(item=>`<option value="${item.module_code}" ${item.module_code===current?'selected':''}>${item.display_name||item.module_code}</option>`).join('')}</select></div>`:'';
  const importDialogHtml=(template=null,esc=value=>String(value),options={})=>`<form method="dialog" class="dialog-card data-package-dialog-card" data-package-import-form><div class="dialog-head"><div><h2>导入 ReconFlow 数据包</h2><p>系统会自动识别文件格式、服务模块和机构归属。上传后先生成预览，确认无误再写入。</p></div><button type="button" class="icon-button" data-package-close aria-label="关闭导入窗口">×</button></div><div class="dialog-body"><section class="data-package-step" data-package-step="scope"><div class="data-package-step-heading"><span>1</span><h3>选择导入范围</h3></div>${scopeSelectorHtml({...options,scopeAction:'导入'},esc)}</section><section class="data-package-step" data-package-step="upload"><div class="data-package-step-heading data-package-upload-heading"><div><span>2</span><h3>上传数据文件</h3></div>${templateDownloadMenuHtml()}</div><label class="data-package-upload-zone"><input class="data-package-file-input" type="file" name="file" accept=".xlsx,.csv,.json,.zip" required><span class="data-package-upload-icon" aria-hidden="true">⇧</span><span class="data-package-upload-copy"><strong>拖拽文件到这里，或 <u>点击选择文件</u></strong><small>支持 XLSX、CSV、JSON、ZIP，单个文件最大 25 MiB</small></span><span class="data-package-file-name" data-package-file-name hidden></span></label></section><div data-package-progress></div><div data-package-preview></div></div><div class="dialog-actions"><button type="button" class="button secondary" data-package-close>取消</button><button type="submit" class="button">生成导入预览</button><button type="button" class="button" data-package-confirm hidden>确认导入</button></div></form>`;
  const exportDialogHtml=(selected='xlsx',esc=value=>String(value),options={})=>{const scoped=Boolean(options.scopeSelector),templateControl=scoped?templateDownloadMenuHtml():`<div class="field"><label>模板格式</label><select class="select" name="template_format">${templateFormatOptions('wide')}</select></div><button type="button" class="button secondary" data-package-template>下载模板</button>`;const relatives=scoped?`<label class="check" data-package-relatives hidden><input type="checkbox" name="include_relatives" ${options.includeRelativesByDefault?'checked':''}> 包含全部上级和下级机构</label>`:options.allowDescendants?`<label class="check"><input type="checkbox" name="include_descendants"> 同时导出全部下级机构</label>`:'';return `<form method="dialog" class="dialog-card data-package-dialog-card" data-package-export-form><div class="dialog-head"><div><h2>导出 ReconFlow 数据</h2><p>默认导出全部信息；可按类别生成模板并导出对应数据。</p></div><button type="button" class="icon-button" data-package-close>×</button></div><div class="dialog-body">${scopeSelectorHtml(options,esc)}<div class="data-package-controls"><div class="field"><label>文件格式</label><select class="select" name="format">${formatOptions(selected)}</select></div>${moduleSelect(options.modules||[],options.module_code||'')}${templateControl}</div>${relatives}<fieldset class="transfer-category-grid"><legend>导出类别</legend>${categoryChecks(options.categories||null)}</fieldset><div class="task-mode-warning" data-export-image-hint hidden>导出内容包含 Logo/Icon 图片，已自动切换为 ZIP，以便包含图片文件。</div>${scoped?'':standardPreviewHtml(options.template||null,esc)}</div><div class="dialog-actions"><button type="button" class="button secondary" data-package-close>取消</button><button class="button" type="submit">开始导出</button></div></form>`;};
  const mount=html=>{document.querySelector('#dataPackageDialog')?.remove();const dialog=document.createElement('dialog');dialog.id='dataPackageDialog';dialog.className='uic-dialog wide data-package-dialog';dialog.innerHTML=html;document.body.appendChild(dialog);dialog.querySelectorAll('[data-package-close]').forEach(button=>button.onclick=()=>{dialog.close();dialog.remove();});dialog.showModal();bindPreviewTabs(dialog);return dialog;};
  const downloadBlob=(blob,name)=>{const url=URL.createObjectURL(blob),anchor=document.createElement('a');anchor.href=url;anchor.download=name;document.body.appendChild(anchor);anchor.click();anchor.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);};
  const downloadFile=async(api,endpoint,name)=>downloadBlob(await api(endpoint,{responseType:'blob'}),name);
  const tableFormats='<option value="xlsx">Excel (.xlsx)</option><option value="json">JSON</option>';
  const sectionScopeHtml=(section,esc)=>'<p class="hint">范围　<strong>'+[section.institution,section.module,section.label].map(esc).join(' / ')+'</strong></p>';
  const sectionFieldsHtml=(fields,esc)=>'<p class="hint">字段　'+fields.map(field=>esc(field.field_name)+(field.required?' *':'')).join('、')+'</p>';
  const sectionImportDialog=(section,esc)=>{
    const fields=section.fields.filter(field=>!field.read_only);
    return `<form method="dialog" class="dialog-card data-package-dialog-card data-package-section-import" data-package-import-form>
    <div class="dialog-head"><h2>导入${esc(section.label)}</h2><button type="button" class="icon-button" data-package-close aria-label="关闭">×</button></div>
    <div class="dialog-body">${sectionScopeHtml(section,esc)}
    <section class="data-package-step" data-package-step="upload"><div class="data-package-step-heading data-package-upload-heading"><h3>上传数据文件</h3>${fields.length?templateDownloadMenuHtml(tableTemplateFormats):''}</div>
    ${fields.length?`<label class="data-package-upload-zone"><input class="data-package-file-input" type="file" name="file" accept=".xlsx,.json" required><span class="data-package-upload-copy"><strong>拖拽文件到这里，或 <u>点击选择文件</u></strong><small>支持 XLSX、JSON，单个文件最大 25 MiB</small></span><span class="data-package-file-name" data-package-file-name hidden></span></label>
    <div class="data-package-template-fields" role="group" aria-label="模板字段"><p class="hint">模板字段</p><ul>${fields.map(field=>`<li>${esc(field.field_name)}${field.required?' *':''}</li>`).join('')}</ul></div>`
      :'<p class="hint" role="status">暂未配置字段，请联系管理员</p>'}</section>
    <div data-package-progress role="status"></div><div data-package-preview></div></div>
    <div class="dialog-actions"><button type="button" class="button secondary" data-package-close>取消</button><button type="submit" class="button" disabled>生成导入预览</button><button type="button" class="button" data-package-confirm hidden>确认导入</button></div></form>`;
  };
  const openTableExport=({api,endpoint,title,filename,escapeHtml=String,toast=()=>{},filters={},modules=[],moduleCode='',section=null,scope={}})=>{
    const moduleField=modules.length?'<label class="field">服务模块<select class="select" name="module_code" required>'
      +'<option value="">请选择服务模块</option>'+modules.map(item=>`<option value="${escapeHtml(item.module_code)}" ${item.module_code===moduleCode?'selected':''}>${escapeHtml(item.display_name||item.module_code)}</option>`).join('')+'</select></label>':'';
    const hasFilters=section&&Object.values(filters).some(Boolean);
    const range=hasFilters?'<label class="field">导出范围<select class="select" name="export_range"><option value="filtered">当前筛选结果</option><option value="all">当前板块全部</option></select></label>':'';
    const formatField='<label class="field">文件格式<select class="select" name="format">'+tableFormats+'</select></label>';
    const controls=section?sectionScopeHtml(section,escapeHtml)+'<div class="data-package-controls">'+formatField+range+'</div>':moduleField+formatField;
    const dialog=mount(`<form class="dialog-card"><div class="dialog-head"><h2>${escapeHtml(title)}</h2><button type="button" class="icon-button" data-package-close aria-label="关闭">×</button></div>
      <div class="dialog-body">${controls}
      ${section?'<div aria-live="polite" data-section-export-preview></div>':''}<p role="alert" data-export-error></p></div>
      <div class="dialog-actions">${section?'<button type="button" class="button secondary" data-package-close>取消</button>':''}<button type="submit" class="button">导出</button></div></form>`);
    if(section)dialog.setAttribute('aria-label',title);
    const form=dialog.querySelector('form'),submit=form.querySelector('[type="submit"]'),error=dialog.querySelector('[data-export-error]');
    const exportFilters=()=>form.elements?.export_range?.value==='all'?{}:filters;
    let previewVersion=0;
    const showPreview=async()=>{
      const version=++previewVersion;
      const preview=dialog.querySelector('[data-section-export-preview]');
      preview.textContent='正在加载导出预览…';
      submit.disabled=true;
      error.textContent='';
      try{
        const query=new URLSearchParams({...scope,...exportFilters()});
        const result=await api(section.endpoint+'/preview?'+query);
        if(!dialog.open||version!==previewVersion)return;
        const fields=section.fields, rows=result.items||[];
        const cells=row=>fields.map(field=>'<td>'+escapeHtml(row[field.field_code]??'—')+'</td>').join('');
        const table=rows.length?'<div class="table-wrap"><table class="table"><thead><tr>'+fields.map(field=>'<th scope="col">'+escapeHtml(field.field_name)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(row=>'<tr>'+cells(row)+'</tr>').join('')+'</tbody></table></div>':'';
        preview.innerHTML='<h3>导出预览 · '+Number(result.total||0)+' 条</h3>'+sectionFieldsHtml(fields,escapeHtml)+table;
        submit.disabled=!result.total;
      }catch(caught){
        if(!dialog.open||version!==previewVersion)return;
        preview.textContent='';
        error.textContent=caught.message;
      }
    };
    if(section){form.elements.export_range?.addEventListener('change',showPreview);showPreview();}
    form.onsubmit=async event=>{
      event.preventDefault();
      if(submit.disabled)return;
      const values=Object.fromEntries(new FormData(form));
      delete values.export_range;
      const query=new URLSearchParams({...scope,...exportFilters(),...values});
      error.textContent='';submit.disabled=true;
      try{
        await downloadFile(api,`${endpoint}?${query}`,`${filename}.${values.format}`);
        dialog.close();dialog.remove();toast('导出文件已生成');
      }catch(caught){error.textContent=caught.message;}
      finally{submit.disabled=false;}
    };
    return dialog;
  };
  const responseFilename=(response,fallback)=>{const value=response.headers.get('Content-Disposition')||'';const utf=value.match(/filename\*=UTF-8''([^;]+)/i);if(utf)try{return decodeURIComponent(utf[1]);}catch(_){return fallback;}return value.match(/filename="([^"]+)"/)?.[1]||fallback;};
  const selectedCategories=form=>Array.from(form.querySelectorAll('input[name="category"]:checked')).map(item=>item.value);
  const bindScopeVisibility=(form)=>{const relatives=form.querySelector?.('[data-package-relatives]');const update=()=>{if(relatives)relatives.hidden=form.transfer_scope?.value!=='current';};form.querySelectorAll?.('input[name="transfer_scope"]')?.forEach(input=>input.addEventListener('change',update));update();};
  const bindTemplateMenu=(dialog,{token='',toast=()=>{},scope={},template=null,download}={})=>{
    const toggle=dialog.querySelector('[data-package-template-toggle]'),menu=dialog.querySelector('[data-package-template-menu]');
    if(!toggle||!menu)return;
    const setOpen=open=>{menu.hidden=!open;toggle.setAttribute('aria-expanded',String(open));};
    const close=()=>{setOpen(false);toggle.focus?.();};
    toggle.onclick=()=>setOpen(menu.hidden);
    toggle.onkeydown=menu.onkeydown=event=>{if(event.key==='Escape'&&!menu.hidden){event.preventDefault();event.stopPropagation();close();}};
    const downloadTemplate=download|| (async format=>{
      const query=new URLSearchParams({format});
      if(scope.list_scope)for(const key of ['module_code','list_scope','institution_id'])if(scope[key])query.set(key,scope[key]);
      const response=await fetch(`/api/uic/imports/template?${query}`,{headers:token?{Authorization:`Bearer ${token}`}:{}});
      if(!response.ok)throw new Error('模板下载失败');
      downloadBlob(await response.blob(),scope.list_scope?templateFilename(template,format):responseFilename(response,`ReconFlow标准导入模板.${format}`));
    });
    menu.querySelectorAll('[data-package-template-format]').forEach(button=>button.onclick=async()=>{
      close();
      try{await downloadTemplate(button.dataset.packageTemplateFormat);}catch(error){toast(error.message,true);}
    });
  };
  const bindImportFilePicker=(form,previewButton)=>{const input=form.querySelector('[data-package-step="upload"] input[type="file"]'),name=form.querySelector('[data-package-file-name]'),zone=form.querySelector('.data-package-upload-zone');if(!input||!name||!zone)return;const update=()=>{const file=input.files?.[0]||null;name.hidden=!file;name.textContent=file?file.name:'';zone.classList.toggle('has-file',Boolean(file));if(previewButton)previewButton.disabled=!file;};input.addEventListener('change',update);update();};
  const openExport=({endpoint,globalEndpoint,currentEndpoint,filters={},token='',defaultName='uic-export',toast=()=>{},escapeHtml=value=>String(value),modules=[],module_code='',template=null,categories=null,allowDescendants=false,scopeSelector=null,includeRelativesByDefault=false}={})=>{const dialog=mount(exportDialogHtml('xlsx',escapeHtml,{modules,module_code,template,categories,allowDescendants,scopeSelector,includeRelativesByDefault}));const form=dialog.querySelector('[data-package-export-form]');bindScopeVisibility(form);if(scopeSelector)bindTemplateMenu(dialog,{token,toast});else dialog.querySelector('[data-package-template]').onclick=()=>{const useJson=form.template_format.value==='json';downloadBlob(new Blob([useJson?templateJson(template):templateCsv(template)],{type:useJson?'application/json':'text/csv'}),templateFilename(template,useJson?'json':'csv'));};form.onsubmit=async event=>{event.preventDefault();const cats=selectedCategories(form);if(!cats.length)return toast('请至少选择一个导出类别',true);let format=form.format.value;if(format!=='zip'&&cats.includes('institution')){format='zip';form.format.value='zip';const hint=dialog.querySelector('[data-export-image-hint]');if(hint)hint.hidden=false;}const query=new URLSearchParams({...filters,format});const selectedScope=form.transfer_scope?.value||'';if(selectedScope==='current'&&form.include_relatives?.checked){query.set('include_ancestors','1');query.set('include_descendants','1');}else if(form.include_descendants?.checked)query.set('include_descendants','1');cats.forEach(category=>query.append('category',category));if(form.module_code?.value)query.set('module_code',form.module_code.value);const targetEndpoint=selectedScope==='global'?(globalEndpoint||endpoint):(currentEndpoint||endpoint);try{const response=await fetch(`${targetEndpoint}?${query}`,{headers:token?{Authorization:`Bearer ${token}`}:{}});if(!response.ok){let body={};try{body=await response.json();}catch(_){}throw new Error(body.message||'导出失败');}downloadBlob(await response.blob(),responseFilename(response,`${defaultName}.${format}`));dialog.close();dialog.remove();toast('导出文件已生成');}catch(error){toast(error.message,true);}};return dialog;};
  const renderImportResult=(result,esc)=>{
    const {counts,failures=[]}=result;
    const reasons=new Map();
    for(const {reason} of failures){
      if(reason)reasons.set(reason,(reasons.get(reason)||0)+1);
    }
    const details=reasons.size
      ?`<ul>${Array.from(reasons,([reason,count])=>`<li>${esc(reason)}（${count} 条）</li>`).join('')}</ul>`:'';
    const download=failures.length?'<button type="button" class="button secondary small" data-package-failures>下载失败明细</button>':'';
    return `<div class="transfer-result">导入完成：新建 ${counts.created}，更新 ${counts.updated}，重复 ${counts.duplicate}，失败 ${counts.failed+counts.unauthorized}${details}${download}</div>`;
  };
  const openImport=({api,token='',scope={},scopeSelector=null,template=null,section=null,onComplete,toast=()=>{},escapeHtml=value=>String(value),modules=[],module_code=''}={})=>{const dialog=mount(section?sectionImportDialog(section,escapeHtml):importDialogHtml(template,escapeHtml,{modules,module_code,scopeSelector}));const form=dialog.querySelector('[data-package-import-form]'),previewHost=dialog.querySelector('[data-package-preview]'),progress=dialog.querySelector('[data-package-progress]'),confirm=dialog.querySelector('[data-package-confirm]');let preview=null,resolutions={};bindScopeVisibility(form);
    if(section)dialog.setAttribute('aria-label','导入'+section.label);
    const download=section?format=>downloadFile(api,section.endpoint+'/template?'+new URLSearchParams({...scope,format}),section.filename+'模板.'+format):undefined;
    bindTemplateMenu(dialog,{token,toast,scope,template,download});
    bindImportFilePicker(form,section?form.querySelector('[type="submit"]'):null);
    const renderPage=page=>{
      previewHost.innerHTML=renderPreview(preview,escapeHtml,{page,resolutions});
      pagination?.bindPager(previewHost,renderPage);
    };
    previewHost.addEventListener('click',event=>{const button=event.target.closest('[data-resolution-key]');if(!button)return;const key=button.dataset.resolutionKey,value=button.dataset.resolutionValue;resolutions[key]=value;previewHost.querySelectorAll(`[data-resolution-key="${CSS.escape(key)}"]`).forEach(item=>{item.classList.toggle('active',item===button);item.setAttribute('aria-pressed',String(item===button));});const applyAll=previewHost.querySelector(`[data-resolution-apply-all="${CSS.escape(key)}"]`);if(applyAll?.checked)toast('后续相同问题将自动沿用本次选择');confirm.hidden=!canConfirm(preview);});
    form.onsubmit=async event=>{event.preventDefault();const file=form.file?.files?.[0];if(!file)return;progress.innerHTML='<div class="boot"><span class="spinner"></span><span>正在上传并解析…</span></div>';confirm.hidden=true;resolutions={};try{const body=new FormData();const selectedScope=form.transfer_scope?.value;const nextScope=selectedScope==='global'?{}:selectedScope==='current'?{institution_id:scopeSelector?.currentInstitution?.institution_id}:{...(scope||{})};body.append('file',file);body.append('scope',JSON.stringify(nextScope));const result=await api('/api/uic/imports/preview',{method:'POST',body});preview=result.preview;renderPage(1);progress.innerHTML=`<p class="hint">预检完成：${(preview.rows||[]).length} 行。冲突行需选择处理方式；无效行不会写入，其余有效行可继续导入。</p>`;confirm.hidden=!canConfirm(preview);}catch(error){progress.innerHTML=`<div class="task-mode-warning">${escapeHtml(error.message)}</div>`;}};
    confirm.onclick=async()=>{if(!preview||confirm.disabled)return;if((preview.rows||[]).some(row=>row.resolution&&!resolutions[row.resolution.key]))return toast('请先处理全部需要选择的冲突项',true);confirm.disabled=true;progress.textContent='正在写入有效数据…';try{const result=await api(`/api/uic/imports/${encodeURIComponent(preview.import_id)}/confirm`,{method:'POST',body:{replace_confirmation_token:preview.replace_confirmation_token||null,resolutions}});progress.innerHTML=renderImportResult(result.result,escapeHtml);dialog.querySelector('[data-package-failures]')?.addEventListener('click',async()=>{const response=await fetch(`/api/uic/imports/${encodeURIComponent(preview.import_id)}/failures`,{headers:token?{Authorization:`Bearer ${token}`}:{}});if(response.ok)downloadBlob(await response.blob(),`uic-import-${preview.import_id}-failures.csv`);});toast('导入已完成');await onComplete?.(result.result);}catch(error){confirm.disabled=false;progress.innerHTML=`<div class="task-mode-warning">${escapeHtml(error.message)}</div>`;}};return dialog;};
  return {formatOptions,templateFormatOptions,packageCategories,canConfirm,sourceText,csvEscape,templateHeaders,templateCsv,templateJson,standardPreviewHtml,renderPreview,renderImportResult,scopeSelectorHtml,templateDownloadMenuHtml,importDialogHtml,exportDialogHtml,openImport,openExport,downloadBlob,downloadFile,openTableExport};
});
