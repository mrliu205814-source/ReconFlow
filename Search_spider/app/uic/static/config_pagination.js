(() => {
  'use strict';

  const normalizeSearchText = value => String(value ?? '')
    .toLowerCase()
    .replace(/['’‘＇]/g, '')
    .trim();

  const paginateRows = (rows, {page = 1, size = 5, query = '', fields = []} = {}) => {
    const needle = normalizeSearchText(query);
    const filtered = needle ? (rows || []).filter(row => fields.some(field => normalizeSearchText(row?.[field]).includes(needle))) : [...(rows || [])];
    const cleanSize = Math.max(1, Math.min(Number(size) || 5, 5));
    const pages = Math.max(1, Math.ceil(filtered.length / cleanSize));
    const cleanPage = Math.max(1, Math.min(Number(page) || 1, pages));
    const start = (cleanPage - 1) * cleanSize;
    return {items: filtered.slice(start, start + cleanSize), page: cleanPage, size: cleanSize, total: filtered.length, pages};
  };

  const escapeAttribute = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  // An explicit empty form owner keeps page validation out of enclosing business forms.
  const renderJump = ({page = 1, pages = 1, label = '列表'} = {}) => {
    const current = Math.max(1, Number(page) || 1), last = Math.max(1, Number(pages) || 1);
    return `<span class="uic-page-jump" data-page-jump data-page="${current}" data-pages="${last}"><label>跳至 <input class="input" type="text" form="" inputmode="numeric" pattern="[0-9]+" autocomplete="off" data-page-jump-input aria-label="${escapeAttribute(label)}跳转页码（1 至 ${last}）" value="${current}" size="4"> 页</label> <button class="button secondary small" type="button" data-page-jump-button>跳转</button></span>`;
  };
  const bindControl = (control, input, button, {onJump, onError = () => {}} = {}) => {
    if (!input || !button) return;
    let busy = false;
    const jump = async event => {
      event?.preventDefault();
      if (busy) return;
      const raw = String(input.value), page = Number(raw), pages = Number(control.dataset.pages);
      if (!/^[0-9]+$/.test(raw) || !Number.isSafeInteger(page) || page < 1 || page > pages) {
        input.setCustomValidity(`请输入 1 至 ${pages} 之间的整数页码`); input.reportValidity(); return;
      }
      input.setCustomValidity('');
      if (page === Number(control.dataset.page)) return;
      busy = true; input.disabled = true; button.disabled = true; control.setAttribute('aria-busy', 'true');
      try { await onJump(page,event); }
      catch (error) { onError(error); }
      finally { busy = false; input.disabled = false; button.disabled = false; control.removeAttribute?.('aria-busy'); }
    };
    input.oninput = () => input.setCustomValidity('');
    input.onkeydown = event => { if (event.key === 'Enter') { event.stopPropagation?.(); return jump(event); } };
    button.onclick = jump;
  };
  const bindJump = (root, options) => {
    root?.querySelectorAll?.('[data-page-jump]').forEach(control => {
      bindControl(control, control.querySelector('[data-page-jump-input]'), control.querySelector('[data-page-jump-button]'), options);
    });
  };
  function renderPager({page=1,pages=1}={},label='运行记录'){
    if(pages<=1)return '';
    return `<div class="record-pager"><button type="button" class="button secondary small" data-history-target="${page-1}" ${page<=1?'disabled':''}>上一页</button><span aria-live="polite">第 ${page} / ${pages} 页</span><button type="button" class="button secondary small" data-history-target="${page+1}" ${page>=pages?'disabled':''}>下一页</button>${renderJump({page,pages,label})}</div>`;
  }
  function bindPager(root,load){
    root.querySelectorAll('[data-history-target]').forEach(button=>button.onclick=()=>load(Number(button.dataset.historyTarget)));
    bindJump(root,{onJump:load});
  }

  const mountJump = (parent, {page=1,pages=1,label='列表',onJump,onError}={}) => {
    const document=parent.ownerDocument,control=document.createElement('span');control.className='uic-page-jump';
    control.dataset.page=String(page);control.dataset.pages=String(pages);control.setAttribute('data-page-jump','');
    const caption=document.createElement('label');caption.textContent='跳至 ';
    const input=document.createElement('input');input.className='input';input.type='text';input.inputMode='numeric';input.value=String(page);input.size=4;
    input.setAttribute('form','');input.setAttribute('data-page-jump-input','');input.setAttribute('aria-label',`${label}跳转页码（1 至 ${pages}）`);caption.appendChild(input);
    const suffix=document.createElement('span');suffix.textContent=' 页';caption.appendChild(suffix);control.appendChild(caption);
    const button=document.createElement('button');button.className='button secondary small';button.type='button';button.textContent='跳转';button.setAttribute('data-page-jump-button','');control.appendChild(button);parent.appendChild(control);
    bindControl(control,input,button,{onJump,onError});
    return {control,input,button};
  };

  const createCollectionState = () => ({page:1,q:'',field:'',field_value:'',draft_q:'',draft_field:'',draft_value:'',more_open:false});
  const collectionParams = state => {
    const params=new URLSearchParams({page:String(Math.max(1,Number(state.page)||1)),page_size:'20',q:String(state.q||'')});
    if(state.field&&String(state.field_value||'').trim())params.set('field_'+state.field,String(state.field_value).trim());
    return params;
  };
  const collectionSearch = (fields,state,{label='记录',escapeHtml=escapeAttribute}={}) => {
    const esc=escapeHtml,selected=state.draft_field||state.field||fields[0]?.field_code||'';
    return '<div class="institution-collection-search"><div class="institution-collection-search-line"><label class="field institution-collection-query"><span>搜索'+esc(label)+'</span><input class="input" type="search" form="" maxlength="200" data-collection-query aria-label="搜索'+esc(label)+'全部记录" placeholder="搜索当前栏目全部记录" value="'+esc(state.draft_q??state.q??'')+'"></label><button class="button" type="button" data-collection-search>查询</button><button class="button secondary" type="button" data-collection-reset>重置</button>'+(fields.length>1?'<button class="button secondary" type="button" data-collection-more aria-expanded="'+Boolean(state.more_open)+'">更多筛选</button>':'')+'</div><div class="institution-collection-more" data-collection-more-fields '+(state.more_open&&fields.length>1?'':'hidden')+'><label class="field"><span>筛选字段</span><select class="select" data-collection-field aria-label="筛选字段">'+fields.map(field=>'<option value="'+esc(field.field_code)+'" '+(selected===field.field_code?'selected':'')+'>'+esc(field.field_name)+'</option>').join('')+'</select></label><label class="field"><span>字段内容包含</span><input class="input" type="search" form="" maxlength="200" data-collection-value aria-label="字段内容包含" value="'+esc(state.draft_value??state.field_value??'')+'"></label></div>'+(state.field&&state.field_value?'<p class="hint">已应用字段筛选：'+esc(fields.find(field=>field.field_code===state.field)?.field_name||state.field)+' 包含 '+esc(state.field_value)+'</p>':'')+'</div>';
  };
  const rememberCollectionDraft = (root,state) => {
    const query=root.querySelector('[data-collection-query]'),field=root.querySelector('[data-collection-field]'),value=root.querySelector('[data-collection-value]');
    if(query)state.draft_q=query.value;if(field)state.draft_field=field.value;if(value)state.draft_value=value.value;
  };
  const bindCollectionSearch = (root,fields,state,onSearch) => {
    const query=root.querySelector('[data-collection-query]'),field=root.querySelector('[data-collection-field]'),value=root.querySelector('[data-collection-value]');
    if(field)field.value=state.draft_field||state.field||fields[0]?.field_code||'';
    const apply=()=>{rememberCollectionDraft(root,state);return onSearch({...state,page:1,q:String(state.draft_q||'').trim(),field:state.draft_field||'',field_value:String(state.draft_value||'').trim()});};
    const button=root.querySelector('[data-collection-search]'),reset=root.querySelector('[data-collection-reset]'),more=root.querySelector('[data-collection-more]');
    if(button)button.onclick=apply;
    if(reset)reset.onclick=()=>{state.draft_q='';state.draft_field=fields[0]?.field_code||'';state.draft_value='';state.more_open=false;if(query)query.value='';if(field)field.value=state.draft_field;if(value)value.value='';return onSearch({...state,page:1,q:'',field:'',field_value:''});};
    if(more)more.onclick=()=>{state.more_open=!state.more_open;root.querySelector('[data-collection-more-fields]').hidden=!state.more_open;more.setAttribute('aria-expanded',String(state.more_open));};
    for(const control of [query,value])if(control){control.oninput=()=>rememberCollectionDraft(root,state);control.onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();event.stopPropagation?.();return apply();}};}
    if(field)field.onchange=()=>rememberCollectionDraft(root,state);
  };

  const api = {createCollectionState,collectionParams,collectionSearch,rememberCollectionDraft,bindCollectionSearch,normalizeSearchText, paginateRows, renderJump, bindJump, renderPager, bindPager, mountJump};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window !== 'undefined') window.UICConfigPagination = api;
})();
