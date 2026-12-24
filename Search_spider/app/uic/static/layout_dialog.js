(function (root, factory) {
  'use strict';
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.UICLayoutDialog = api;
})(typeof window !== 'undefined' ? window : null, function () {
  'use strict';
  let nextId = 0;
  const scrollLocks = new WeakMap();
  const focusSelector = 'a[href],button,input:not([type="hidden"]),select,textarea,summary,[tabindex],[contenteditable="true"]';

  function open(options = {}) {
    const {title = '', wide = false, bodyHtml = '', footerHtml = '', trigger,
      isDirty = () => false, isBusy = () => false, onClose = () => {}} = options;
    const doc = typeof document !== 'undefined' ? document : null;
    if (!doc?.body) throw new Error('UICLayoutDialog requires a document body');
    const view = doc.defaultView || window;
    const previousFocus = trigger || doc.activeElement;
    const element = doc.createElement('dialog');
    element.className = 'uic-layout-dialog' + (wide ? ' uic-layout-dialog--wide' : '');
    element.setAttribute('role', 'dialog');
    element.setAttribute('aria-modal', 'true');
    element.setAttribute('tabindex', '-1');
    const heading = doc.createElement('h2');
    heading.id = 'uic-layout-dialog-title-' + (++nextId);
    heading.textContent = title;
    element.setAttribute('aria-labelledby', heading.id);
    const header = doc.createElement('div'); header.className = 'uic-layout-dialog__header';
    const closeButton = doc.createElement('button');
    closeButton.className = 'button secondary uic-layout-dialog__close';
    closeButton.setAttribute('type', 'button');
    closeButton.setAttribute('data-uic-dialog-close', '');
    closeButton.setAttribute('aria-label', '关闭弹窗');
    closeButton.textContent = '×';
    header.appendChild(heading); header.appendChild(closeButton);
    const body = doc.createElement('div'); body.className = 'uic-layout-dialog__body'; body.innerHTML = bodyHtml;
    const footer = doc.createElement('div'); footer.className = 'uic-layout-dialog__footer'; footer.innerHTML = footerHtml;
    footer.hidden = !String(footerHtml).trim();
    element.appendChild(header); element.appendChild(body); element.appendChild(footer);

    let opened = true, native = false, overlay = null;
    const listeners = [], background = [];
    function listen(target, event, handler) { target.addEventListener(event, handler); listeners.push([target, event, handler]); }
    function report(error) { view.console?.error('ReconFlow 弹窗关闭回调失败', error); }
    function focusable(container = element) {
      return Array.from(container.querySelectorAll(focusSelector)).filter(node => {
        if (node.tabIndex < 0 || node.disabled || node.matches(':disabled') || node.closest('[hidden],[inert],[aria-hidden="true"]')) return false;
        const style = view.getComputedStyle?.(node);
        return style?.display !== 'none' && style?.visibility !== 'hidden' && node.getClientRects().length > 0;
      });
    }
    function enterFocus() {
      const controls = focusable(body).concat(focusable(footer));
      const autofocus = controls.find(node => node.hasAttribute('autofocus'));
      (autofocus || controls[0] || closeButton).focus();
    }
    // A child native dialog (such as the existing Cron editor) owns focus while open.
    function isTopDialog() {
      const dialogs = Array.from(doc.querySelectorAll('dialog[open]'));
      return !dialogs.length || dialogs[dialogs.length - 1] === element;
    }
    function unlockScroll() {
      const lock = scrollLocks.get(doc);
      if (lock && --lock.count === 0) { doc.body.style.overflow = lock.overflow; scrollLocks.delete(doc); }
    }
    function finish(reason) {
      if (!opened) return false;
      opened = false;
      listeners.forEach(([target, event, handler]) => target.removeEventListener(event, handler));
      background.forEach(([node, inert]) => { node.inert = inert; });
      if (native && element.open) element.close(reason);
      (overlay || element).remove();
      unlockScroll();
      if (previousFocus?.isConnected && typeof previousFocus.focus === 'function') previousFocus.focus();
      try {
        const result = onClose(reason);
        // Cleanup is synchronous. Business work returned by the caller remains independent.
        if (result && typeof result.then === 'function') Promise.resolve(result).catch(report);
      } catch (error) { report(error); }
      return true;
    }
    function close(reason = 'cancel', force = false) {
      if (!opened) return false;
      if (!force) {
        if (isBusy()) return false;
        if (isDirty() && !view.confirm('有未保存的修改，确定关闭并放弃修改吗？')) return false;
      }
      return finish(reason);
    }
    function keydown(event) {
      if (!opened || !isTopDialog()) return;
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close('escape'); return; }
      if (event.key !== 'Tab') return;
      const controls = focusable(), first = controls[0] || element, last = controls[controls.length - 1] || element;
      const active = doc.activeElement;
      if (!controls.length || !element.contains(active) || (event.shiftKey ? active === first : active === last)) {
        event.preventDefault(); (event.shiftKey ? last : first).focus();
      }
    }
    function click(event) {
      const action = event.target?.closest?.('[data-uic-dialog-close],[data-uic-dialog-cancel]');
      if (action && element.contains(action)) { event.preventDefault(); close('cancel'); return; }
      if (event.target === element) {
        // Native backdrop clicks target the dialog; interior padding is not a dismissal.
        if (typeof event.clientX === 'number' && element.getBoundingClientRect) {
          const rect = element.getBoundingClientRect();
          if (event.clientX >= rect.left && event.clientX <= rect.right && event.clientY >= rect.top && event.clientY <= rect.bottom) return;
        }
        close('backdrop');
      }
    }
    listen(element, 'keydown', keydown);
    listen(element, 'click', click);
    listen(element, 'cancel', event => { event.preventDefault(); close('escape'); });
    listen(element, 'close', () => finish(element.returnValue || 'cancel'));
    doc.body.appendChild(element);
    if (typeof element.showModal === 'function') {
      try { element.showModal(); native = true; } catch (_) { /* Fall back when native modal opening is unavailable. */ }
    }
    if (!native) {
      overlay = doc.createElement('div'); overlay.className = 'uic-layout-dialog-overlay';
      element.remove(); overlay.appendChild(element); doc.body.appendChild(overlay);
      element.setAttribute('open', '');
      // Setting the property also supports older dialog implementations.
      element.open = true;
      for (const sibling of Array.from(doc.body.children)) {
        if (sibling !== overlay) { background.push([sibling, sibling.inert]); sibling.inert = true; }
      }
      listen(overlay, 'click', event => { if (event.target === overlay) close('backdrop'); });
      listen(doc, 'keydown', event => { if (!element.contains(event.target)) keydown(event); });
      listen(doc, 'focusin', event => { if (opened && isTopDialog() && !element.contains(event.target)) enterFocus(); });
    }
    let lock = scrollLocks.get(doc);
    if (!lock) { lock = {count: 0, overflow: doc.body.style.overflow}; scrollLocks.set(doc, lock); }
    lock.count++; doc.body.style.overflow = 'hidden';
    enterFocus();
    return {element, body, footer, close, setTitle: value => { heading.textContent = value; }, isOpen: () => opened};
  }
  // ReconFlow uses both native dialogs and older overlay cards. Move only the panel,
  // leaving the backdrop and any parent editor in place.
  function installWindowControls(doc) {
    const view = doc.defaultView;
    const selector = 'dialog[open],.modal:not([hidden])';
    const offsets = new WeakMap();
    const panelFor = box => box.matches('dialog') ? box : box.querySelector('.modal-card');
    function reset(panel) {
      if (panel && offsets.delete(panel)) panel.style.removeProperty('translate');
    }
    function position(panel, left, top) {
      const rect = panel.getBoundingClientRect();
      const last = offsets.get(panel) || {x:0,y:0};
      const clamp = (value, limit) => Math.max(0, Math.min(value, limit));
      const x = last.x + clamp(left, view.innerWidth - rect.width) - rect.left;
      const y = last.y + clamp(top, view.innerHeight - rect.height) - rect.top;
      offsets.set(panel,{x,y});
      panel.style.translate = x + 'px ' + y + 'px';
    }
    function enhance(box) {
      const panel = panelFor(box);
      if (!panel || !box.matches(selector)) return reset(panel);
      const title = panel.querySelector('h1,h2,h3,h4,.dialog-head,.modal-head,.uic-layout-dialog__header');
      if (!title || title.closest('dialog,.modal') !== box) return;
      let handle = title.closest('.dialog-head,.modal-head,.uic-layout-dialog__header,.config-title,.ba-heading,.uic-window-heading');
      if (!handle || !panel.contains(handle)) {
        handle = doc.createElement('div');
        handle.className = 'uic-window-heading';
        title.before(handle);
        handle.append(title);
      }
      if (handle.hasAttribute('data-window-handle')) return;
      handle.setAttribute('data-window-handle','');
      const existing = Array.from(handle.querySelectorAll('button')).find(button =>
        /^[×✕✖xX]$/.test(button.textContent.trim()) || /^关闭/.test(button.getAttribute('aria-label') || ''));
      if (existing) {
        if (!existing.hasAttribute('aria-label')) existing.setAttribute('aria-label','关闭弹窗');
      } else if (box.matches('dialog:not(.uic-layout-expiry)')) {
        const close = doc.createElement('button');
        close.type = 'button';
        close.className = 'button secondary uic-layout-dialog__close';
        close.setAttribute('aria-label','关闭弹窗');
        close.textContent = '×';
        close.onclick = () => {
          // Use the same discard prompts, save locks and cleanup as Cancel.
          const cancel = Array.from(box.querySelectorAll('button')).find(button =>
            button.closest('dialog') === box && !button.closest('[hidden]') &&
            (button.matches('[data-editor-cancel],[data-cancel],[data-close],button[value="cancel"]') ||
              /^(取消|关闭|返回修改)$/.test(button.textContent.trim())));
          if (cancel) {
            if (!cancel.closest('[inert]')) cancel.click();
          } else if (box.requestClose) box.requestClose('cancel');
          else if (box.dispatchEvent(new view.Event('cancel',{cancelable:true})) && box.open) box.close('cancel');
        };
        handle.append(close);
      }
      let drag;
      handle.addEventListener('pointerdown', event => {
        if (event.button !== 0 || !event.isPrimary || event.target.closest('button,a,input,textarea,select,label,[contenteditable]')) return;
        const rect = panel.getBoundingClientRect();
        drag = {id:event.pointerId,x:event.clientX-rect.left,y:event.clientY-rect.top};
        handle.setPointerCapture(event.pointerId);
        event.preventDefault();
      });
      handle.addEventListener('pointermove', event => {
        if (drag && event.pointerId === drag.id) position(panel,event.clientX-drag.x,event.clientY-drag.y);
      });
      handle.addEventListener('lostpointercapture', () => { drag = null; });
    }
    function scan(node) {
      if (node.nodeType !== 1) return;
      if (node.matches(selector)) enhance(node);
      node.querySelectorAll(selector).forEach(enhance);
    }
    scan(doc.documentElement);
    new view.MutationObserver(records => {
      for (const record of records) {
        if (record.type === 'attributes') {
          if (record.target.matches('dialog,.modal')) enhance(record.target);
        } else {
          for (const node of record.addedNodes) scan(node);
          if (record.target.matches(selector)) enhance(record.target);
        }
      }
    }).observe(doc.documentElement,{subtree:true,childList:true,attributeFilter:['open','hidden']});
    view.addEventListener('resize', () => doc.querySelectorAll(selector).forEach(box => {
      const panel = panelFor(box);
      if (offsets.has(panel)) {
        const rect = panel.getBoundingClientRect();
        position(panel,rect.left,rect.top);
      }
    }));
  }
  if (typeof document !== 'undefined' && document.defaultView?.MutationObserver) installWindowControls(document);
  return {open};
});
