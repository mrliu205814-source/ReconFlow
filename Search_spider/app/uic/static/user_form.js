(function (root, factory) {
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.UICUserForm = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  function validateModuleSelection({moduleCodes, editingSuperadmin, field, errorNode, firstCheckbox}) {
    const valid = Boolean(editingSuperadmin) || (Array.isArray(moduleCodes) && moduleCodes.length > 0);
    if (errorNode) errorNode.hidden = valid;
    if (!valid) {
      if (field && typeof field.scrollIntoView === 'function') {
        field.scrollIntoView({behavior: 'smooth', block: 'center'});
      }
      if (firstCheckbox && typeof firstCheckbox.focus === 'function') {
        firstCheckbox.focus({preventScroll: true});
      }
    }
    return valid;
  }

  function setSubmitState(button, submitting, submittingText) {
    if (!button) return;
    if (submitting) {
      if (!button.dataset) button.dataset = {};
      button.dataset.originalText = button.textContent;
      button.disabled = true;
      button.textContent = submittingText || '正在提交';
      return;
    }
    button.disabled = false;
    if (button.dataset && button.dataset.originalText) {
      button.textContent = button.dataset.originalText;
      delete button.dataset.originalText;
    }
  }

  function showInlineError({errorNode, field, message}) {
    if (!errorNode) return;
    errorNode.textContent = String(message || '提交失败，请稍后重试');
    errorNode.hidden = false;
    if (field && typeof field.scrollIntoView === 'function') {
      field.scrollIntoView({behavior: 'smooth', block: 'center'});
    }
  }

  function shouldPromoteUser({userId, currentIsSuperadmin, moduleCodes, availableModuleCodes}) {
    if (userId === null || userId === undefined || userId === '' || currentIsSuperadmin) return false;
    const available = new Set((availableModuleCodes || []).filter(Boolean));
    const selected = new Set((moduleCodes || []).filter(Boolean));
    return available.size > 0 && [...available].every(moduleCode => selected.has(moduleCode));
  }

  function buildUserUpdatePayload({username, password, moduleCodes, promoteToSuperadmin, includeModuleCodes = true}) {
    const payload = {username};
    if (password) payload.password = password;
    if (promoteToSuperadmin) {
      payload.is_superadmin = true;
    } else if (includeModuleCodes) {
      payload.module_codes = Array.isArray(moduleCodes) ? moduleCodes : [];
    }
    return payload;
  }

  return {validateModuleSelection, setSubmitState, showInlineError, shouldPromoteUser, buildUserUpdatePayload};
});
