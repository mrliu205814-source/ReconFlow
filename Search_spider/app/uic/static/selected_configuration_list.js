(function (root, factory) {
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.UICSelectedConfigurationList = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';
  const surveyPlatforms = globalThis.UICSurveyPlatforms || (typeof require === 'function' ? require('./survey_query_wizard.js').platforms : {});

  const pageJump = () => globalThis.UICConfigPagination || (typeof window !== 'undefined' && window.UICConfigPagination) || (typeof require === 'function' ? require('./config_pagination.js') : null);
  const defaultKey = item => item.id ?? item.keyword_id ?? item.survey_query_id;
  const createState = ({pageSize = 5} = {}) => {
    let values = [];
    return {
      setItems(items) { values = [...(items || [])]; },
      items() { return [...values]; },
      page(pageNumber = 1) {
        const pages = Math.max(1, Math.ceil(values.length / pageSize));
        const page = Math.min(pages, Math.max(1, Number(pageNumber) || 1));
        return {items:values.slice((page - 1) * pageSize, page * pageSize), page, pages, total:values.length, pageSize};
      },
      removePage(pageNumber = 1) {
        const page = this.page(pageNumber);
        const keys = new Set(page.items.map(defaultKey));
        values = values.filter(item => !keys.has(defaultKey(item)));
      },
      clear() { values = []; },
    };
  };
  const createSelectionState = ({key = defaultKey} = {}) => {
    let candidates = [], selected = new Set();
    const pageItems = (page, pageSize) => candidates.slice((page - 1) * pageSize, page * pageSize);
    return {
      setCandidates(items) { candidates = [...(items || [])]; },
      selectPage(page, pageSize) { pageItems(page, pageSize).forEach(item => selected.add(key(item))); },
      cancelPage(page, pageSize) { pageItems(page, pageSize).forEach(item => selected.delete(key(item))); },
      selectAllFiltered(items) { (items || []).forEach(item => selected.add(key(item))); },
      cancelAllFiltered(items) { (items || []).forEach(item => selected.delete(key(item))); },
      selectedKeys() { return [...selected].sort((a, b) => Number(a) - Number(b)); },
    };
  };
  const escapeHtml = value => String(value ?? '').replace(/[&<>"]/g, character => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[character]));
  const createRenderer = ({root, getKeywordItems, getSurveyItems, onRemove}) => {
    if (!root) return null;
    const state = {keyword:createState(), survey:createState(), pages:{keyword:1, survey:1}};
    const renderKind = kind => {
      const source = kind === 'keyword' ? getKeywordItems() : getSurveyItems();
      state[kind].setItems(source);
      const page = state[kind].page(state.pages[kind]);
      state.pages[kind] = page.page;
      const label = kind === 'keyword' ? '关键字' : '测绘语句';
      const rows = page.items.map(item => `<tr><td>${escapeHtml(item.org_name || item.institution_name || '—')}</td><td><code>${escapeHtml(item.value || item.keyword || item.query)}</code></td><td>${escapeHtml(item.module_code || surveyPlatforms.label(item.platform) || '—')}</td><td>${escapeHtml(item.source_label || '—')}</td><td><button class="button danger small" type="button" data-selected-remove="${escapeHtml(item.selection_key)}">移除</button></td></tr>`).join('');
      return `<section class="selected-configuration-panel" data-selected-kind="${kind}"><div class="config-title"><div><h3>已选择${label}：${page.total} 条</h3><p class="hint">每页最多展示 5 条；翻页不会改变另一类配置。</p></div></div><div class="table-wrap"><table class="table"><thead><tr><th>机构</th><th>${label}</th><th>${kind==='keyword'?'模块':'平台'}</th><th>来源</th><th>操作</th></tr></thead><tbody>${rows || '<tr><td colspan="5" class="empty">暂未选择</td></tr>'}</tbody></table></div><div class="configuration-library-footer"><span>第 ${page.page} / ${page.pages} 页</span><div class="button-row"><button class="button secondary small" type="button" data-selected-page="prev" ${page.page<=1?'disabled':''}>上一页</button><button class="button secondary small" type="button" data-selected-page="next" ${page.page>=page.pages?'disabled':''}>下一页</button>${pageJump().renderJump({...page,label:'已选择'+label})}<button class="button secondary small" type="button" data-selected-remove-page ${page.total?'':'disabled'}>取消本页</button><button class="button danger small" type="button" data-selected-clear ${page.total?'':'disabled'}>取消全部筛选结果</button></div></div></section>`;
    };
    const refresh = () => {
      root.innerHTML = `<div class="selected-configuration-grid">${renderKind('keyword')}${renderKind('survey')}</div>`;
      root.querySelectorAll('[data-selected-kind]').forEach(section => {
        const kind = section.dataset.selectedKind;
        pageJump().bindJump(section,{onJump:number=>{state.pages[kind]=number;refresh();}});
        section.querySelectorAll('[data-selected-page]').forEach(button => button.onclick = () => {
          state.pages[kind] += button.dataset.selectedPage === 'next' ? 1 : -1;
          refresh();
        });
        section.querySelectorAll('[data-selected-remove]').forEach(button => button.onclick = () => onRemove(kind, [button.dataset.selectedRemove]));
        section.querySelector('[data-selected-remove-page]').onclick = () => onRemove(kind, state[kind].page(state.pages[kind]).items.map(item => item.selection_key));
        section.querySelector('[data-selected-clear]').onclick = () => onRemove(kind, state[kind].items().map(item => item.selection_key));
      });
    };
    refresh();
    return {state, refresh};
  };
  return {createState, createSelectionState, createRenderer};
});
