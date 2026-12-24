(() => {
  'use strict';
  if(typeof module!=='undefined'&&module.exports&&typeof require==='function'&&!globalThis.UICTaskCenter)globalThis.UICTaskCenter=require('./task_center.js');

  const renderScheduledTaskConfigurationDetail = (detail = {}, escapeHtml = value => String(value ?? '')) => {
    return globalThis.UICTaskCenter.scheduledConfiguration(detail,escapeHtml);
  };

  const api = {renderScheduledTaskConfigurationDetail};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window !== 'undefined') window.UICScheduledTaskDetail = api;
})();
