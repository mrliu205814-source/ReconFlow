(() => {
  const instances = new Set();
  const closeAll = except => {
    instances.forEach(instance => { if (instance !== except) instance.close(); });
    document.querySelectorAll('details.multi-picker[open]').forEach(details => { if (details !== except) details.removeAttribute('open'); });
  };

  class SearchPicker {
    constructor(input, options = {}) {
      this.input = input; this.options = options; this.multiple = Boolean(options.multiple);
      this.selected = new Map(); this.items = []; this.scopeItems = []; this.query = ''; this.requestVersion = 0; this.destroyed = false;
      this.renderBatchSize = Math.max(1, Number(options.renderBatchSize) || Number.MAX_SAFE_INTEGER); this.renderedItemCount = 0;
      this.root = document.createElement('div'); this.root.className = 'search-picker';
      this.menu = document.createElement('div'); this.menu.className = `search-picker-menu ${options.menuClass || ''}`.trim();
      input.parentNode.insertBefore(this.root, input); this.root.append(input, this.menu);
      input.autocomplete = 'off'; input.setAttribute('aria-expanded', 'false');
      this.handleFocus = () => this.open();
      this.handleClick = event => { event.stopPropagation(); this.open(); };
      this.handleInput = () => { this.query = input.value; this.load(); };
      this.handleMenuMouseDown = event => event.preventDefault();
      this.handleMenuScroll = () => {
        if (this.destroyed || this.renderedItemCount >= this.items.length) return;
        if (this.menu.scrollTop + this.menu.clientHeight < this.menu.scrollHeight - 80) return;
        const scrollTop = this.menu.scrollTop;
        this.renderedItemCount = Math.min(this.items.length, this.renderedItemCount + this.renderBatchSize);
        this.render(); this.menu.scrollTop = scrollTop;
      };
      input.addEventListener('focus', this.handleFocus);
      input.addEventListener('click', this.handleClick);
      input.addEventListener('input', this.handleInput);
      this.menu.addEventListener('mousedown', this.handleMenuMouseDown);
      this.menu.addEventListener('scroll', this.handleMenuScroll);
      instances.add(this); this.syncDisplay();
    }
    key(item) { return String(item[this.options.idField || 'id']); }
    label(item) { return String(item[this.options.labelField || 'label'] ?? item.value ?? ''); }
    disabledLabel(item) { return this.options.disabledItemLabel?.(item) || ''; }
    getSelected() { return [...this.selected.values()]; }
    selectionState() {
      const scopeKeys = new Set(this.scopeItems.map(item => this.key(item)));
      const count = scopeKeys.size ? [...this.selected.keys()].filter(key => scopeKeys.has(key)).length : this.selected.size;
      const total = scopeKeys.size, all = total > 0 && count === total;
      return {all, partial:count > 0 && !all, count, total};
    }
    setSelected(items, notify = false) {
      if (this.destroyed) return;
      this.selected.clear();
      (items || []).filter(item => !this.disabledLabel(item)).forEach(item => this.selected.set(this.key(item), item));
      this.syncDisplay(); this.render(); if (notify) this.options.onChange?.(this.getSelected());
    }
    clear(notify = true) { this.setSelected([], notify); }
    syncDisplay() {
      if (this.destroyed) return;
      if (this.root.classList.contains('open')) {
        this.input.value = this.query;
        return;
      }
      const labels = this.getSelected().map(item => this.label(item));
      const state = this.selectionState();
      this.input.value = this.multiple && this.options.summaryFormatter ? this.options.summaryFormatter(state) : labels.join(', '); this.input.title = labels.join('\n');
      this.input.classList.toggle('has-selection', labels.length > 0);
    }
    async open() {
      if (this.destroyed || this.input.disabled || this.options.disabled) return;
      closeAll(this); this.root.classList.add('open'); this.input.setAttribute('aria-expanded', 'true');
      this.query = ''; this.input.value = ''; await this.load();
    }
    close() {
      if (this.destroyed) return;
      if (!this.root.classList.contains('open')) return;
      this.root.classList.remove('open'); this.input.setAttribute('aria-expanded', 'false');
      this.query = ''; this.syncDisplay();
    }
    async load() {
      if (this.destroyed) return;
      const version = ++this.requestVersion; this.menu.innerHTML = '<div class="picker-message">正在加载…</div>';
      try {
        const scope=this.options.explicitBatchActions?await this.options.load(''):null;
        const items = scope&&!this.query?scope:await this.options.load(this.query);
        if (this.destroyed || version !== this.requestVersion) return;
        this.items = Array.isArray(items) ? items : [];
        this.renderedItemCount = Math.min(this.items.length, this.renderBatchSize);
        if (scope || !this.query) this.scopeItems = (scope || this.items).filter(item => !this.disabledLabel(item));
        this.syncDisplay(); this.render();
      } catch (error) {
        if (this.destroyed || version !== this.requestVersion) return;
        this.menu.innerHTML = `<div class="picker-message error">${this.options.escape?.(error.message) || error.message}</div>`;
      }
    }
    render() {
      if (this.destroyed) return;
      if (!this.root.classList.contains('open')) return;
      if (!this.items.length && !this.options.explicitBatchActions) {
        const message = this.options.emptyMessage || '没有匹配数据，请先前往机构中心创建并启用相关信息';
        const action = this.options.onEmptyAction ? `<button type="button" class="button secondary small picker-empty-action">${this.options.escape?.(this.options.emptyActionLabel || '前往机构中心创建') || '前往机构中心创建'}</button>` : '';
        this.menu.innerHTML = `<div class="picker-message">${this.options.escape?.(message) || message}${action}</div>`;
        const actionButton = this.menu.querySelector('.picker-empty-action');
        if (actionButton) actionButton.onclick = event => { if (this.destroyed) return; event.stopPropagation(); this.options.onEmptyAction(); };
        return;
      }
      const esc = this.options.escape || (value => value), state = this.selectionState();
      const explicitBatch=this.multiple&&this.options.explicitBatchActions;
      const selectAll = explicitBatch?`<div class="picker-batch-actions"><span>已选 ${state.count} 家 · 全部可选机构</span><button type="button" class="text-btn" data-picker-all>全选</button><button type="button" class="text-btn" data-picker-clear>取消全选</button></div>`:this.multiple && this.options.selectAllLabel && !this.query
        ? `<button type="button" class="search-picker-option search-picker-select-all ${state.all ? 'selected' : ''} ${state.partial ? 'partial' : ''}" data-picker-select-all role="checkbox" aria-checked="${state.partial ? 'mixed' : String(state.all)}"><span class="picker-check">${state.all ? '✓' : (state.partial ? '−' : '')}</span><span>${esc(this.options.selectAllLabel)}</span></button>`
        : '';
      this.menu.innerHTML = selectAll + this.items.slice(0, this.renderedItemCount).map(item => {
        const key = this.key(item), label = this.label(item), disabled = this.disabledLabel(item);
        const checked = !disabled && this.selected.has(key);
        const status = disabled ? `<small class="tag picker-option-status">${esc(disabled)}</small>` : '';
        return `<button type="button" class="search-picker-option ${checked ? 'selected' : ''}" data-picker-key="${esc(key)}" title="${esc(disabled ? `${label} · ${disabled}` : label)}"${disabled ? ' disabled' : ''}><span class="picker-check">${this.multiple ? (checked ? '✓' : '') : (checked ? '●' : '')}</span><span>${esc(label)}${status}</span></button>`;
      }).join('');
      if(explicitBatch){
        if(!this.items.length){const empty=document.createElement('div');empty.className='picker-message';empty.textContent='没有匹配机构';this.menu.appendChild(empty);}
        this.menu.querySelector('[data-picker-all]').onclick=event=>{event.stopPropagation();this.scopeItems.forEach(item=>this.selected.set(this.key(item),item));this.options.onChange?.(this.getSelected());this.syncDisplay();this.render();};
        this.menu.querySelector('[data-picker-clear]').onclick=event=>{event.stopPropagation();this.scopeItems.forEach(item=>this.selected.delete(this.key(item)));this.options.onChange?.(this.getSelected());this.syncDisplay();this.render();};
      }
      const selectAllButton = this.menu.querySelector('[data-picker-select-all]');
      if (selectAllButton) selectAllButton.onclick = event => {
        if (this.destroyed) return;
        event.stopPropagation();
        if (this.selectionState().all) this.scopeItems.forEach(item => this.selected.delete(this.key(item)));
        else this.scopeItems.forEach(item => this.selected.set(this.key(item), item));
        this.options.onChange?.(this.getSelected()); this.syncDisplay(); this.render();
      };
      this.menu.querySelectorAll('[data-picker-key]').forEach(button => {
        button.onclick = event => {
          if (this.destroyed) return;
          event.stopPropagation();
          const item = this.items.find(candidate => this.key(candidate) === button.dataset.pickerKey);
          if (!item || this.disabledLabel(item)) return;
          if (this.multiple) { if (this.selected.has(this.key(item))) this.selected.delete(this.key(item)); else this.selected.set(this.key(item), item); }
          else { this.selected.clear(); this.selected.set(this.key(item), item); }
          this.options.onChange?.(this.getSelected()); this.syncDisplay(); this.render(); if (!this.multiple) this.close();
        };
      });
    }
    destroy() {
      if (this.destroyed) return;
      this.destroyed = true; this.requestVersion++; instances.delete(this);
      this.input.removeEventListener('focus', this.handleFocus);
      this.input.removeEventListener('click', this.handleClick);
      this.input.removeEventListener('input', this.handleInput);
      this.menu.removeEventListener('mousedown', this.handleMenuMouseDown);
      this.menu.removeEventListener('scroll', this.handleMenuScroll);
      this.root.replaceWith(this.input);
    }
  }
  document.addEventListener('click', event => {
    const details = event.target.closest?.('details.multi-picker');
    if (details) { closeAll(details); return; }
    if (![...instances].some(instance => instance.root.contains(event.target))) closeAll();
  });
  document.addEventListener('keydown', event => { if (event.key === 'Escape') closeAll(); });
  const mountStatic = (input, options = {}) => {
    const items = Array.isArray(options.items) ? options.items : [];
    const byValue = new Map(items.map(item => [String(item.value), item]));
    const picker = new SearchPicker(input, {
      ...options,
      multiple:true,
      idField:'value',
      labelField:'label',
      summaryFormatter:options.summaryFormatter || (state => state.all ? `已选择全部 ${state.total} 项` : (state.count ? `已选择 ${state.count} 项` : '请选择')),
      load:async query => {
        const needle=String(query || '').trim().toLocaleLowerCase();
        return needle ? items.filter(item=>String(item.label || item.value || '').toLocaleLowerCase().includes(needle)) : items;
      },
      onChange:selected => options.onChange?.(selected.map(item=>item.value)),
    });
    picker.setSelected((options.selectedValues || []).map(value=>byValue.get(String(value))).filter(Boolean), false);
    return picker;
  };
  window.UICSearchPicker = { mount: (input, options) => new SearchPicker(input, options), mountStatic, closeAll };
})();
