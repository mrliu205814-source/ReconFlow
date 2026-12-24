(function (root, factory) {
  'use strict';
  const exports = factory();
  if (typeof module === 'object' && module.exports) module.exports = exports;
  if (root) root.UICInstitutionMedia = exports;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const MAX_MEDIA_BYTES = 5 * 1024 * 1024;
  const MAX_ACTIVE_MEDIA_PER_KIND = 20;
  const ALLOWED_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp']);
  const TITLES = Object.freeze({logo: 'Logo 图片', icon: 'Icon 图片'});
  const defaultEscape = value => String(value == null ? '' : value).replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[char]));

  function supportedFile(file, kind) {
    if (!file) return false;
    const type = String(file.type || '').toLowerCase();
    if (ALLOWED_TYPES.has(type)) return true;
    if (kind === 'logo' && type === 'image/svg+xml') return true;
    if (kind === 'icon' && ['image/x-icon', 'image/vnd.microsoft.icon'].includes(type)) return true;
    // Explorer can expose copied image files with no MIME type or a generic one.
    if (type && type !== 'application/octet-stream') return false;
    return (kind === 'icon' ? /\.(png|jpe?g|webp|ico)$/i : /\.(png|jpe?g|webp|svg)$/i).test(file.name || '');
  }

  function clipboardImageFiles(items, kind='logo') {
    return Array.from(items || []).filter(item => item && item.kind === 'file')
      .map(item => item.getAsFile && item.getAsFile()).filter(file => supportedFile(file, kind));
  }

  async function prepareUploadFile(file, kind) {
    if (typeof file.slice !== 'function') return file;
    const prefix = await file.slice(0, 4096).text();
    const isSvg = file.type === 'image/svg+xml' || /\.svg$/i.test(file.name || '')
      || /^\s*<(svg\b|\?xml\b|!DOCTYPE\b|!--)/i.test(prefix);
    if (!isSvg) return file;
    if (kind !== 'logo') throw new Error('该文件实际为 SVG；Icon 请上传 PNG、JPEG、WebP 或原始 ICO 图片');
    // SVG is decoded only as an image: no active DOM, scripts, or external resources.
    const url = URL.createObjectURL(new Blob([file], {type:'image/svg+xml'}));
    const image = new Image();
    try {
      await new Promise((resolve, reject) => {
        const done = error => {clearTimeout(timer); image.onload = image.onerror = null; error ? reject(error) : resolve();};
        const timer = setTimeout(() => {image.src = ''; done(new Error('SVG 图片转换超时，请检查图片后重试'));}, 15000);
        image.onload = () => done();
        image.onerror = () => done(new Error('SVG 图片无法解析，请确认文件内容完整'));
        image.src = url;
      });
      if (!image.naturalWidth || !image.naturalHeight) throw new Error('SVG 图片尺寸无效');
      const scale = Math.min(1, 4096 / Math.max(image.naturalWidth, image.naturalHeight));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
      const context = canvas.getContext('2d');
      if (!context) throw new Error('当前浏览器无法转换 SVG 图片');
      context.drawImage(image, 0, 0, canvas.width, canvas.height);
      const png = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
      if (!png) throw new Error('SVG 图片转换失败，请检查图片后重试');
      if (png.size > MAX_MEDIA_BYTES) throw new Error('SVG 转换后的 PNG 超过 5 MiB，请缩小图片后重试');
      return new File([png], `${(file.name || 'logo').replace(/\.[^.]*$/, '')}.png`, {type:'image/png'});
    } finally {
      image.onload = image.onerror = null;
      URL.revokeObjectURL(url);
    }
  }

  function validateFiles(files, currentCount, kind='logo') {
    let remaining = Math.max(0, MAX_ACTIVE_MEDIA_PER_KIND - Number(currentCount || 0));
    const accepted = [];
    const rejected = [];
    Array.from(files || []).forEach(file => {
      let message = '';
      if (!supportedFile(file, kind)) message = kind==='icon'?'仅支持 PNG、JPEG、WebP 或原始 ICO 图片':'仅支持 PNG、JPEG、WebP 或 SVG 图片（SVG 自动转为 PNG）';
      else if (Number(file.size || 0) > MAX_MEDIA_BYTES) message = '单张图片不能超过 5 MiB';
      else if (remaining <= 0) message = '每类最多保存 20 张图片';
      if (message) rejected.push({file, message});
      else {
        accepted.push(file);
        remaining -= 1;
      }
    });
    return {accepted, rejected};
  }

  function renderSection(options) {
    const kind = options && options.kind;
    if (!TITLES[kind]) throw new Error('Unsupported media kind');
    const items = Array.isArray(options.items) ? options.items : [];
    const editable = Boolean(options.editable);
    const escapeHtml = options.escapeHtml || defaultEscape;
    const cards = items.map(item => {
      const mediaId = escapeHtml(item.media_id || '');
      const name = escapeHtml(item.original_name || TITLES[kind]);
      return `<figure class="institution-media-card" data-media-id="${mediaId}">
        <img src="/uic/media/${encodeURIComponent(item.media_id || '')}" alt="${name}" loading="lazy">
        <figcaption title="${name}">${name}</figcaption>
        ${editable ? `<button class="institution-media-delete" type="button" data-media-delete="${mediaId}" aria-label="删除 ${name}">×</button>` : ''}
      </figure>`;
    }).join('');
    return `<section class="institution-media-section" data-institution-media-kind="${kind}">
      <div class="institution-media-head"><div><h3>${TITLES[kind]}${kind==='icon'?(globalThis.UICSharedConfiguration?.sourceBadge('icon / FOFA icon')||''):''}</h3><p>支持选择、拖拽或粘贴真实图片；PNG/JPEG/WebP${kind==='icon'?'/原始 ICO':'/SVG（SVG 自动转为 PNG）'}，单张不超过 5 MiB，最多 20 张。</p></div>
      ${editable ? `<label class="button secondary institution-media-upload">＋ 上传图片<input type="file" data-media-input accept="image/png,image/jpeg,image/webp${kind==='icon' ? ',image/x-icon,image/vnd.microsoft.icon,.ico' : ',image/svg+xml,.svg'}" multiple hidden></label>` : ''}</div>
      ${editable ? '<div class="institution-media-dropzone" data-media-dropzone tabindex="0">拖拽图片到这里，或点击后按 Ctrl+V 粘贴图片</div>' : ''}
      <div class="institution-media-status" data-media-status aria-live="polite"></div>
      <div class="institution-media-grid">${cards || `<div class="institution-media-empty">尚未上传${TITLES[kind]}</div>`}</div>
    </section>`;
  }

  function bindSection(options) {
    const section = options.section;
    const kind = options.kind;
    const institutionId = options.institutionId;
    const api = options.api;
    const toast = options.toast || function () {};
    const onChanged = options.onChanged || function () {};
    const FormDataCtor = options.FormDataCtor || (typeof FormData !== 'undefined' ? FormData : null);
    const confirmDelete = options.confirmDelete || (typeof confirm === 'function' ? confirm : () => true);
    if (!section || !TITLES[kind] || typeof api !== 'function') throw new Error('Invalid media binding');

    const input = section.querySelector('[data-media-input]');
    const dropzone = section.querySelector('[data-media-dropzone]');
    const status = section.querySelector('[data-media-status]');
    const statusContainer = section.parentElement;
    let currentCount = Number(options.currentCount || 0);
    let uploading = false;

    const setStatus = (message, isError) => {
      if (statusContainer && statusContainer.isConnected === false) return;
      const currentStatus = statusContainer?.querySelector(`[data-institution-media-kind="${kind}"] [data-media-status]`) || status;
      if (!currentStatus) return;
      currentStatus.textContent = message || '';
      currentStatus.className = `institution-media-status${isError ? ' error' : ''}`;
    };

    async function uploadFiles(files) {
      if (uploading) return;
      const checked = validateFiles(files, currentCount, kind);
      const failures = checked.rejected.map(item => `${item.file && item.file.name || '图片'}：${item.message}`);
      if (!checked.accepted.length) {
        if (failures.length) {setStatus(failures.join('；'), true); toast(failures.join('；'), true);}
        return;
      }
      if (!FormDataCtor) {
        toast('当前浏览器不支持图片上传', true);
        return;
      }
      uploading = true;
      let succeeded = 0;
      for (const file of checked.accepted) {
        setStatus(`正在上传 ${file.name || '图片'}…`, false);
        try {
          const upload = await prepareUploadFile(file, kind);
          const form = new FormDataCtor();
          form.append('file', upload, upload.name || 'clipboard-image');
          await api(`/api/uic/institutions/${encodeURIComponent(institutionId)}/media/${kind}`, {method:'POST', body:form});
          succeeded += 1;
          currentCount += 1;
          setStatus(`已上传 ${succeeded}/${checked.accepted.length} 张图片`, false);
        } catch (error) {
          const message = !error.code && Number(error.status) >= 500
            ? `服务暂时无法保存图片，请稍后重试；若持续失败，请联系管理员（HTTP ${Number(error.status)}）`
            : error.message || '上传失败，请稍后重试';
          failures.push(`${file.name || '图片'}：${message}`);
        }
      }
      uploading = false;
      if (succeeded) await onChanged();
      if (failures.length) {
        const reason = failures.join('；');
        setStatus(`${succeeded ? `成功上传 ${succeeded} 张；` : ''}${reason}`, true);
        toast(`${succeeded ? `成功上传 ${succeeded} 张；` : ''}${reason}`, true);
      } else if (succeeded) {
        setStatus(`成功上传 ${succeeded} 张${TITLES[kind]}`, false);
        toast(`成功上传 ${succeeded} 张${TITLES[kind]}`);
      }
    }

    if (input) input.addEventListener('change', async event => {
      await uploadFiles(event.target.files || []);
      event.target.value = '';
    });
    if (dropzone) {
      ['dragenter', 'dragover'].forEach(name => dropzone.addEventListener(name, event => {
        event.preventDefault();
        dropzone.classList && dropzone.classList.add('dragging');
      }));
      ['dragleave', 'drop'].forEach(name => dropzone.addEventListener(name, event => {
        event.preventDefault();
        dropzone.classList && dropzone.classList.remove('dragging');
      }));
      dropzone.addEventListener('drop', event => uploadFiles(event.dataTransfer && event.dataTransfer.files || []));
      dropzone.addEventListener('click', () => input && input.click());
    }
    section.addEventListener('paste', event => {
      const items = event.clipboardData && event.clipboardData.items || [];
      const files = clipboardImageFiles(items, kind);
      if (!files.length) {
        const message = '请复制支持的图片文件或截图后粘贴；文件路径文字不能作为图片上传';
        setStatus(message, true);
        toast(message, true);
        return;
      }
      event.preventDefault();
      uploadFiles(files);
    });
    Array.from(section.querySelectorAll('[data-media-delete]') || []).forEach(button => {
      button.addEventListener('click', async () => {
        if (!confirmDelete(`确定删除这张${TITLES[kind]}吗？`)) return;
        button.disabled = true;
        try {
          await api(`/api/uic/institution-media/${encodeURIComponent(button.dataset.mediaDelete)}`, {method:'DELETE'});
          toast(`${TITLES[kind]}已删除`);
          await onChanged();
        } catch (error) {
          button.disabled = false;
          toast(error.message || '删除失败', true);
        }
      });
    });
    return {uploadFiles};
  }

  return {
    MAX_MEDIA_BYTES,
    MAX_ACTIVE_MEDIA_PER_KIND,
    clipboardImageFiles,
    validateFiles,
    prepareUploadFile,
    renderSection,
    bindSection,
  };
});
