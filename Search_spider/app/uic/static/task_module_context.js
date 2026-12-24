(() => {
  'use strict';

  const STORAGE_KEY = 'uic_task_center_active_module';
  const PROFILES = {
    phishing_website: 'shared_current',
    website_security: 'shared_current',
    counterfeit_app: 'counterfeit_app',
    fraud_official_account: 'social_phone',
    fraud_social_media: 'social_phone',
    fraud_phone: 'social_phone',
    asset_leak_source_code: 'legacy',
    asset_leak_cloud_drive: 'legacy',
    asset_leak_document_library: 'legacy',
    dark_web_threat: 'legacy',
    credential_leak: 'legacy',
  };

  const moduleCode = value => String(value?.module_code || value || '').trim();
  const resolveScheduleEditModule = context => {
    const explicitCodes = Array.isArray(context?.module_codes) ? [...new Set(context.module_codes.map(moduleCode).filter(Boolean))] : [];
    if (explicitCodes.length > 1) return {moduleCode:'', blockedReason:'multiple_modules'};
    return {moduleCode:explicitCodes[0] || moduleCode(context?.module_code), blockedReason:''};
  };
  const safeStorage = storage => ({
    getItem: key => typeof storage?.getItem === 'function' ? storage.getItem(key) : null,
    setItem: (key, value) => { if (typeof storage?.setItem === 'function') storage.setItem(key, value); },
  });

  function createTaskModuleContext({user = {}, modules = [], storage} = {}) {
    const store = safeStorage(storage);
    const visibleModules = (Array.isArray(modules) ? modules : [])
      .filter(item => moduleCode(item) && item.visible !== false && item.available !== false)
      .slice()
      .sort((left, right) => Number(left.sort_order ?? Number.MAX_SAFE_INTEGER) - Number(right.sort_order ?? Number.MAX_SAFE_INTEGER) || moduleCode(left).localeCompare(moduleCode(right)));
    const visibleCodes = new Set(visibleModules.map(moduleCode));
    const visibleModuleByCode = new Map(visibleModules.map(item => [moduleCode(item), item]));
    const assignedCodes = new Set((Array.isArray(user.modules) ? user.modules : []).filter(item => item?.enabled !== false).map(moduleCode));
    const permissions = new Set(Array.isArray(user.permissions) ? user.permissions : []);
    const isEnabled = user.enabled !== false;
    const isSuperadmin = isEnabled && Boolean(user.is_superadmin || permissions.has('*'));
    const storageIdentity = user.user_id ?? user.username ?? 'anonymous';
    const storageKey = `${STORAGE_KEY}:${String(storageIdentity)}`;

    const canManage = code => {
      const cleanCode = moduleCode(code);
      if (!isEnabled || !visibleCodes.has(cleanCode) || visibleModuleByCode.get(cleanCode)?.enabled === false) return false;
      return isSuperadmin || assignedCodes.has(cleanCode) || permissions.has(`service.${cleanCode}.write`);
    };
    const remembered = moduleCode(store.getItem(storageKey));
    const firstResponsible = (Array.isArray(user.modules) ? user.modules : []).map(moduleCode).find(code => visibleCodes.has(code) && canManage(code));
    let activeModuleCode = visibleCodes.has(remembered) ? remembered : (firstResponsible || moduleCode(visibleModules.find(item => canManage(moduleCode(item)))) || moduleCode(visibleModules[0]));

    const context = {
      options: visibleModules,
      canManage,
      select(code) {
        const cleanCode = moduleCode(code);
        if (!visibleCodes.has(cleanCode)) return false;
        activeModuleCode = cleanCode;
        store.setItem(storageKey, cleanCode);
        return true;
      },
      profile(code) {
        return PROFILES[moduleCode(code)] || 'legacy';
      },
    };
    Object.defineProperty(context, 'activeModuleCode', {enumerable: true, get: () => activeModuleCode});
    return context;
  }

  const api = {createTaskModuleContext, resolveScheduleEditModule};
  if (typeof window !== 'undefined') window.UICTaskModuleContext = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();
