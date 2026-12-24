(() => {
  'use strict';
  const path = '/api/uic/api-documents';
  const icon = k => '<svg aria-hidden="true" viewBox="0 0 24 24">'+({doc:'<path d="M5 2h9l5 5v15H5z M14 2v6h5M9 12h6M9 16h6"/>',find:'<circle cx="10" cy="10" r="7"/><path d="M15 15l6 6"/>',info:'<circle cx="12" cy="12" r="10"/><path d="M12 11v6M12 7v1"/>',chev:'<path d="M5 9l7 7 7-7"/>',dl:'<path d="M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5"/>',copy:'<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M15 5V3H3v12h2"/>'})[k]+'</svg>';
  const hint = '<div class="notice">' + icon('info') +
    '<div><strong>仅提供 ReconFlow 对外开放的 API 调用文档，不包含 ReconFlow 内部接口文档。</strong> 文档已脱敏，调用前请替换占位符。需要鉴权的接口请使用对应的授权 Token。</div></div>';
  let lifecycle;
  function dispose() {
    lifecycle?.abort();
    lifecycle = undefined;
  }

  function split(slug) {
    return `<div class="split" data-slug="${slug}">
      <button data-download="md" title="下载 Markdown（.md）">${icon('dl')}下载</button>
      <button data-more aria-expanded="false" aria-label="选择下载格式">${icon('chev')}</button>
    </div>`;
  }

  function bindDownloads(ctx, docs, signal) {
    const {root, api, toast, isCurrent} = ctx;
    const menu = root.querySelector('.formats');
    const bySlug = new Map(docs.map(doc => [doc.slug,doc]));
    let owner;
    function close() {
      menu.hidden = true;
      owner?.setAttribute('aria-expanded','false');
    }
    document.addEventListener('click', event => {
      if (!menu.contains(event.target) && !event.target.closest('[data-more]')) close();
    }, {signal});
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !menu.hidden) { close(); owner.focus(); }
    }, {signal});
    window.addEventListener('scroll', close, {signal, capture:true});
    window.addEventListener('resize', close, {signal});
    root.querySelector('.api-docs').addEventListener('click', async event => {
      const more = event.target.closest('[data-more]');
      if (more) {
        const toggleOff = more === owner && !menu.hidden;
        close();
        if (toggleOff) return;
        owner = more;
        owner.setAttribute('aria-expanded','true');
        menu.dataset.slug = owner.parentElement.dataset.slug;
        menu.hidden = false;
        const box = owner.getBoundingClientRect();
        menu.style.left = Math.max(6, box.right - menu.offsetWidth) + 'px';
        menu.style.top = (innerHeight - box.bottom > menu.offsetHeight + 10 ?
          box.bottom + 6 : box.top - menu.offsetHeight - 6) + 'px';
        menu.firstElementChild.focus({preventScroll:true});
        return;
      }
      const button = event.target.closest('[data-download]');
      if (!button) return;
      const doc = bySlug.get(button.closest('[data-slug]').dataset.slug);
      const format = button.dataset.download;
      close();
      button.disabled = true;
      try {
        const url = path + '/' + encodeURIComponent(doc.slug) + '/download?format=' + format;
        const blob = await api(url,{responseType:'blob'});
        if (isCurrent() && !signal.aborted) {
          const a = document.createElement('a');
          a.href = URL.createObjectURL(blob);
          a.download = 'UIC_' + doc.title + '.' + format;
          document.body.append(a);
          a.click();
          a.remove();
          setTimeout(() => URL.revokeObjectURL(a.href), 30000);
        }
      } catch (e) { if (isCurrent()) toast(e.message,true); }
      finally { button.disabled = false; }
    }, {signal});
  }

  function list(ctx, docs, container) {
    const {escapeHtml: esc} = ctx;
    container.insertAdjacentHTML('afterbegin', hint + `<div class="panel">
      <div class="bar"><h1>API 文档<span data-count aria-live="polite"></span></h1>
      <label class="search">${icon('find')}<input type="search" aria-label="搜索文档名称" placeholder="搜索文档名称"></label></div>
      <table><thead><tr><th>文档名称</th><th>文档简介</th><th>版本</th><th>更新时间</th><th>操作</th></tr></thead><tbody></tbody></table>
      <div class="empty" hidden>${docs.length ? '未找到匹配的文档<button>清空搜索</button>' : '暂无已发布文档'}</div>
    </div>`);
    const input = container.querySelector('input');
    input.value = history.state?.documentQuery || '';
    function filter() {
      const q = input.value.trim().toLowerCase();
      const rows = docs.filter(d => d.title.toLowerCase().includes(q));
      container.querySelector('[data-count]').textContent = '共 ' + rows.length + ' 份';
      container.querySelector('.empty').hidden = !!rows.length;
      container.querySelector('tbody').innerHTML = rows.map(d => {
        const slug = encodeURIComponent(d.slug);
        const href = '#api-documents/' + slug;
        return `<tr><td><a class="name" href="${href}">${icon('doc')}${esc(d.title)}</a></td>
          <td>${esc(d.summary)}</td><td>${esc(d.version_label)}</td><td>${esc(d.updated_at.slice(0,10))}</td>
          <td><div class="act"><a href="${href}">查看</a>${split(slug)}</div></td></tr>`;
      }).join('');
    }
    input.oninput = filter;
    const clear = container.querySelector('.empty button');
    if (clear) clear.onclick = () => { input.value=''; filter(); input.focus(); };
    container.querySelector('tbody').addEventListener('click', event => {
      const link = event.target.closest('a');
      if (link && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
        event.preventDefault();
        history.replaceState({...history.state, documentQuery:input.value, documentTop:window.scrollY}, '');
        history.pushState({page:'api-documents',fromDocumentList:true}, '', link.hash);
        ctx.navigate();
      }
    });
    filter();
    window.scrollTo(0,history.state?.documentTop || 0);
  }

  function detail(ctx, doc, container, signal) {
    const {escapeHtml: esc, toast} = ctx;
    container.insertAdjacentHTML('afterbegin', `<a href="#api-documents" data-back>← 返回列表</a>
      <div class="heading"><div><h1>${esc(doc.title)} API 调用说明</h1>
      <p>${esc(doc.version_label)}　更新于 ${esc(doc.updated_at.slice(0,10))}</p></div>${split(encodeURIComponent(doc.slug))}</div>
      <div class="reading"><article class="panel"></article><div class="toc"><b>本页目录</b></div></div>`);
    const article = container.querySelector('article');
    // Only server-rendered Markdown with HTML, links and embeds disabled.
    article.innerHTML = doc.html;
    for (const table of article.querySelectorAll('table')) {
      const wrap = document.createElement('div');
      wrap.className = 'table-wrap';
      table.before(wrap);
      wrap.append(table);
    }
    const toc = container.querySelector('.toc');
    const headings = [...article.querySelectorAll('h1,h2')];
    const buttons = headings.map(h => {
      const b = document.createElement('button');
      b.textContent = h.textContent;
      b.onclick = () => { h.scrollIntoView(); highlight(h); };
      toc.append(b);
      return b;
    });
    let jumpedTo;
    function highlight(target) {
      if (target) jumpedTo = {target, offset:window.scrollY};
      if (jumpedTo && Math.abs(window.scrollY - jumpedTo.offset) < 1) target = jumpedTo.target;
      else jumpedTo = null;
      const active = target || headings.filter(h => h.getBoundingClientRect().top <= 35).pop() || headings[0];
      buttons.forEach((b,i) => b.classList.toggle('on', headings[i] === active));
    }
    toc.insertAdjacentHTML('beforeend','<button class="return">↑ 回到顶部</button>');
    toc.querySelector('.return').onclick = () => window.scrollTo(0,0);
    window.addEventListener('scroll', () => highlight(), {signal,passive:true});
    for (const pre of article.querySelectorAll('pre')) {
      const code = pre.querySelector('code');
      const block = document.createElement('div');
      block.className = 'code';
      block.innerHTML = '<div class="codehead"><span></span><button>' + icon('copy') + '复制代码</button></div>';
      block.querySelector('span').textContent = code.className.replace(/^language-/,'') || 'text';
      block.querySelector('button').onclick = async () => {
        try { await navigator.clipboard.writeText(code.textContent); toast('代码已复制'); }
        catch { window.getSelection().selectAllChildren(code); toast('已选中代码，请按 Ctrl+C 复制'); }
      };
      pre.before(block);
      block.append(pre);
    }
    window.scrollTo(0,0);
    highlight();
  }

  async function render(ctx) {
    dispose();
    lifecycle = new AbortController();
    const {signal} = lifecycle;
    const {root,api,isCurrent,escapeHtml} = ctx;
    const slug = location.hash.split('/')[1];
    const current = () => !signal.aborted && isCurrent() && root.isConnected;
    try {
      const data = await api(path + (slug ? '/' + encodeURIComponent(slug) : ''), {signal});
      if (!current()) return {status:'cancelled'};
      root.innerHTML = `<div class="api-docs"><div class="formats" hidden>
        <button data-download="md">Markdown (.md)<small>默认</small></button>
        <button data-download="docx">Word (.docx)</button></div></div>`;
      const container = root.firstElementChild;
      if (slug) detail(ctx,data,container,signal);
      else list(ctx,data.documents,container);
      bindDownloads(ctx,slug ? [data] : data.documents,signal);
      if (slug && history.state?.fromDocumentList) {
        container.querySelector('[data-back]').onclick = event => { event.preventDefault(); history.back(); };
      }
    } catch (error) {
      if (!current()) return {status:'cancelled'};
      root.innerHTML = '<div class="panel panel-body">' + escapeHtml(error.message) +
        '　' + (slug ? '<a href="#api-documents">返回列表</a>' : '<button class="button secondary">重新加载</button>') + '</div>';
      const retry = root.querySelector('button');
      if (retry) retry.onclick = () => render(ctx);
      return {status:'error'};
    }
  }
  window.UICApiDocuments = {render, dispose};
})();
