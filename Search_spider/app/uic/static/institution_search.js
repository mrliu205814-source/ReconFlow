(function (root, factory) {
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.UICInstitutionSearch = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  let nextId = 0;
  function createPageLoader({request,isActive=()=>true,onData,onError,onLoading=()=>{},schedule=setTimeout,cancel=clearTimeout}) {
    let generation=0,timer=null,disposed=false,pending=null,resolveReady;
    // Initial content follows replacements, rather than the first transport settling.
    const ready=new Promise(resolve=>{resolveReady=resolve;});
    const current=id=>!disposed&&id===generation&&isActive();
    const finish=(id,outcome)=>{
      if(pending?.id!==id)return;
      pending.resolve(outcome);pending=null;
      if(outcome.status!=='superseded')resolveReady(outcome);
    };
    const execute=async(filters,id)=>{
      if(!current(id)){finish(id,{status:'cancelled'});return;}
      const query=new URLSearchParams({view:'page',page:String(filters.page||1),page_size:'20',q:filters.query||'',enabled:filters.status||'',customer_scope:filters.scope||''});
      if(filters.frequencyKind)query.set('frequency_kind',filters.frequencyKind);
      if(filters.frequencyKind==='interval'&&filters.frequencyMinutes)query.set('frequency_minutes',String(filters.frequencyMinutes));
      if(filters.frequencyKind==='cron'&&filters.frequencyCron)query.set('frequency_cron',filters.frequencyCron);
      if(filters.authorizationMissing)query.set('authorization_missing','1');
      else if(filters.authorizationStatus)query.set('authorization_status',filters.authorizationStatus);
      try {
        const data=await request(`/api/uic/institutions?${query}`);
        if(!current(id)){finish(id,{status:'cancelled'});return;}
        onData(data,()=>current(id));finish(id,{status:'applied'});
      } catch(error) {
        if(!current(id)){finish(id,{status:'cancelled'});return;}
        try {onError(error);} finally {finish(id,{status:'error',error});}
      }
    };
    const begin=(filters,debounced)=>{
      cancel(timer);
      if(pending)finish(pending.id,{status:'superseded'});
      const id=++generation;
      const promise=new Promise(resolve=>{pending={id,resolve};});
      if(!current(id)){finish(id,{status:'cancelled'});return promise;}
      onLoading();
      if(debounced)timer=schedule(()=>execute({...filters},id),250);
      else void execute({...filters},id);
      return promise;
    };
    return {
      ready,
      load(filters){return begin({...filters},false);},
      debounce(filters){return begin({...filters},true);},
      dispose(){disposed=true;++generation;cancel(timer);if(pending)finish(pending.id,{status:'cancelled'});resolveReady({status:'cancelled'});},
    };
  }
  const normalize = value => String(value || '').normalize('NFKC').trim().toLocaleLowerCase();
  const getInstitutionName = record => String(typeof record==='string'?record:(record?.org_name || record?.name || '')).trim();
  const matches = (label, query) => normalize(label).includes(normalize(query));
  const matchesInstitutionRecord = (record,query) => matches(getInstitutionName(record),query);
  const filterOptions = (options, query) => {
    const cleanQuery = normalize(query);
    return (options || []).filter(option => !option.disabled && (!cleanQuery
      ? true
      : String(option.value ?? '') !== '' && matches(option.searchText ?? option.label, cleanQuery)));
  };

  function bind(root) {
    if (!root?.querySelectorAll) return;
    root.querySelectorAll('[data-institution]').forEach(select => {
      if (select.dataset.institutionComboboxReady === 'true') return;
      const document = select.ownerDocument;
      const placeholder = Array.from(select.options || []).find(option => option.value === '');
      const wrap = document.createElement('div');
      const control = document.createElement('div');
      const input = document.createElement('input');
      const toggle = document.createElement('button');
      const chevron = document.createElement('span');
      const list = document.createElement('div');
      const id = `uic-institution-combobox-${++nextId}`;

      wrap.className = 'institution-combobox';
      control.className = 'institution-combobox-control';
      input.className = 'institution-combobox-input';
      input.type = 'text';
      input.autocomplete = 'off';
      input.placeholder = '请选择机构';
      input.setAttribute('role', 'combobox');
      input.setAttribute('aria-autocomplete', 'list');
      input.setAttribute('aria-expanded', 'false');
      input.setAttribute('aria-controls', `${id}-options`);
      input.setAttribute('aria-activedescendant', '');
      input.setAttribute('aria-label', '目标机构');
      input.required = Boolean(select.required);
      toggle.className = 'institution-combobox-toggle';
      toggle.type = 'button';
      toggle.setAttribute('aria-label', '展开机构列表');
      toggle.setAttribute('aria-expanded', 'false');
      toggle.setAttribute('aria-controls', `${id}-options`);
      chevron.className = 'institution-combobox-chevron';
      chevron.setAttribute('aria-hidden', 'true');
      toggle.appendChild(chevron);
      list.className = 'institution-combobox-options';
      list.id = `${id}-options`;
      list.setAttribute('role', 'listbox');
      list.setAttribute('aria-label', '机构列表');
      list.hidden = true;

      control.append(input, toggle);
      wrap.append(control, list);
      select.parentNode.insertBefore(wrap, select);
      select.hidden = true;
      select.required = false;
      select.tabIndex = -1;
      select.dataset.institutionComboboxReady = 'true';

      const options = () => Array.from(select.options || []).map(option => ({
        value: option.value,
        label: String(option.textContent || '').trim(),
        searchText:option.dataset?.institutionName,
        disabled: option.disabled,
      }));
      const selectedLabel = () => options().find(option => option.value === select.value)?.label || '';
      let activeIndex = -1;
      let shown = [];

      const setOpen = open => {
        wrap.classList.toggle('is-open', open);
        list.hidden = !open;
        input.setAttribute('aria-expanded', String(open));
        toggle.setAttribute('aria-expanded', String(open));
        toggle.setAttribute('aria-label', open ? '收起机构列表' : '展开机构列表');
        if (!open) {
          activeIndex = -1;
          input.setAttribute('aria-activedescendant', '');
        }
      };
      const paintActive = () => {
        const nodes = Array.from(list.querySelectorAll('[role="option"]'));
        nodes.forEach((node, index) => {
          node.classList.toggle('is-active', index === activeIndex);
          node.setAttribute('aria-selected', String(node.dataset.value === select.value));
        });
        const active = nodes[activeIndex];
        input.setAttribute('aria-activedescendant', active?.id || '');
        active?.scrollIntoView?.({block: 'nearest'});
      };
      const renderOptions = query => {
        shown = filterOptions(options(), query);
        activeIndex = -1;
        list.replaceChildren();
        if (!shown.length) {
          const empty = document.createElement('div');
          empty.className = 'institution-combobox-empty';
          empty.setAttribute('role', 'status');
          empty.textContent = '没有找到匹配的机构';
          list.appendChild(empty);
        } else {
          shown.forEach((option, index) => {
            const item = document.createElement('button');
            item.type = 'button';
            item.className = 'institution-combobox-option';
            item.id = `${id}-option-${index}`;
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', String(option.value === select.value));
            item.dataset.value = option.value;
            item.textContent = option.label;
            item.addEventListener('mousedown', event => event.preventDefault());
            item.addEventListener('click', () => {
              const changed = select.value !== option.value;
              select.value = option.value;
              input.value = selectedLabel();
              setOpen(false);
              if (changed) {
                const ChangeEvent = document.defaultView?.Event || Event;
                select.dispatchEvent(new ChangeEvent('change', {bubbles: true}));
              }
            });
            list.appendChild(item);
          });
        }
        setOpen(true);
      };

      input.value = selectedLabel();
      input.addEventListener('focus', () => {
        if (input.value && input.value === selectedLabel()) input.select();
        renderOptions(input.value === selectedLabel() ? '' : input.value);
      });
      input.addEventListener('input', () => renderOptions(input.value));
      input.addEventListener('blur', () => {
        document.defaultView?.setTimeout(() => {
          if (document.activeElement !== toggle && !wrap.contains(document.activeElement)) {
            input.value = selectedLabel();
            setOpen(false);
          }
        }, 0);
      });
      input.addEventListener('keydown', event => {
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault();
          if (list.hidden) renderOptions(input.value === selectedLabel() ? '' : input.value);
          if (!shown.length) return;
          const step = event.key === 'ArrowDown' ? 1 : -1;
          activeIndex = activeIndex < 0
            ? (step === 1 ? 0 : shown.length - 1)
            : (activeIndex + step + shown.length) % shown.length;
          paintActive();
        } else if (event.key === 'Enter' && !list.hidden) {
          if (activeIndex >= 0) {
            event.preventDefault();
            list.querySelectorAll('[role="option"]')[activeIndex]?.click();
          } else if (shown.length === 1) {
            event.preventDefault();
            list.querySelector('[role="option"]')?.click();
          } else {
            event.preventDefault();
          }
        } else if (event.key === 'Escape' && !list.hidden) {
          event.preventDefault();
          input.value = selectedLabel();
          setOpen(false);
        }
      });
      toggle.addEventListener('mousedown', event => event.preventDefault());
      toggle.addEventListener('click', () => {
        if (!list.hidden) {
          setOpen(false);
          input.focus();
          return;
        }
        input.focus();
        renderOptions(input.value === selectedLabel() ? '' : input.value);
      });
    });
  }

  return {getInstitutionName,matchesInstitutionRecord,matches, filterOptions, bind, createPageLoader};
});
