(() => {
  'use strict';
  const clone=value=>JSON.parse(JSON.stringify(value));
  const ids=values=>[...new Set((values || []).map(value=>String(value)).filter(Boolean))];
  const rowInstitution=row=>String(row.institution_id || row.org_name || '');
  const fields=kind=>kind==='search'?{rows:'searchRows',children:'keywords',catalog:'in_scope_keywords',scopeIds:'in_scope_keyword_ids',exclusions:'excluded_keyword_ids',id:'keyword_id',parents:'engines',parent:'engine'}:{rows:'surveyRows',children:'queries',catalog:'in_scope_queries',scopeIds:'in_scope_survey_query_ids',exclusions:'excluded_survey_query_ids',id:'survey_query_id',parents:'platforms',parent:'platform'};
  const key=(state,institutionId,kind)=>JSON.stringify([state.moduleCode,String(institutionId),kind]);
  const createState=({moduleCode='',searchRows=[],surveyRows=[],selectedInstitutionIds=[],removedKinds={},rowRecovery={},seenInstitutionIds=[],sourceSchedules=[],ui={}}={})=>({
    version:1,moduleCode,searchRows,surveyRows,selectedInstitutionIds:ids(selectedInstitutionIds),removedKinds:clone(removedKinds),rowRecovery:clone(rowRecovery),seenInstitutionIds:ids(seenInstitutionIds),sourceSchedules:clone(sourceSchedules),
    ui:{expandedKinds:{search:false,survey:false,...ui.expandedKinds},expandedInstitutionIds:{search:null,survey:null,...ui.expandedInstitutionIds},institutionFilters:{search:'',survey:'',...ui.institutionFilters},rowEditors:{...ui.rowEditors},scopeEditors:{...ui.scopeEditors}},
  });
  const serialize=state=>clone({version:1,moduleCode:state.moduleCode,searchRows:state.searchRows,surveyRows:state.surveyRows,selectedInstitutionIds:state.selectedInstitutionIds,removedKinds:state.removedKinds,rowRecovery:state.rowRecovery,seenInstitutionIds:state.seenInstitutionIds,sourceSchedules:state.sourceSchedules,ui:state.ui});
  const serializeMetadata=state=>{const result=serialize(state);delete result.searchRows;delete result.surveyRows;delete result.selectedInstitutionIds;return result;};
  const setSourceSchedule=(state,institutionId,kind,source,schedule,firstRange)=>{
    const institution_id=String(institutionId),source_kind=String(kind),sourceId=String(source);
    if(!institution_id||!sourceId||!['search','survey'].includes(source_kind))throw new Error('无效的来源配置');
    const item={institution_id,source_kind,source:sourceId,schedule:clone(schedule)};
    if(source_kind==='survey'&&firstRange!==undefined)item.first_range=clone(firstRange);
    const index=state.sourceSchedules.findIndex(row=>row.institution_id===institution_id&&row.source_kind===source_kind&&row.source===sourceId);
    if(index<0)state.sourceSchedules.push(item);else state.sourceSchedules[index]=item;
  };
  const syncSourceSchedule=(state,institutionId,kind,source,targets)=>{
    const original=state.sourceSchedules.find(row=>row.institution_id===String(institutionId)&&row.source_kind===kind&&row.source===String(source));
    if(!original)throw new Error('来源配置不存在');
    for(const target of ids(targets)){
      if(target===String(source))continue;
      const existing=state.sourceSchedules.find(row=>row.institution_id===String(institutionId)&&row.source_kind===kind&&row.source===target);
      if(existing){setSourceSchedule(state,institutionId,kind,target,original.schedule,original.first_range);const updated=state.sourceSchedules.find(row=>row.institution_id===String(institutionId)&&row.source_kind===kind&&row.source===target);if(kind==='survey'&&original.first_ranges)updated.first_ranges=clone(original.first_ranges);if(Object.prototype.hasOwnProperty.call(original,'repeat_max_runs'))updated.repeat_max_runs=original.repeat_max_runs;}
    }
  };
  const activeRows=(state,kind)=>state[fields(kind).rows].filter(row=>state.selectedInstitutionIds.includes(rowInstitution(row)));
  const setSelected=(state,selected)=>{state.selectedInstitutionIds=ids(selected);};
  const materializeTemplates=(state,organizations,resolve)=>{
    const updates={};
    for(const kind of ['search','survey']){
      const f=fields(kind),rows=state[f.rows],templates=rows.filter(row=>!rowInstitution(row)||rowInstitution(row)==='__all_selected__');
      if(!templates.length)continue;
      const replacements=new Map();
      for(const row of templates){
        const resolved=resolve({organizations,searchRows:kind==='search'?[row]:[],surveyRows:kind==='survey'?[row]:[]});
        if(resolved.errors.length)throw new Error(resolved.errors.join('；'));
        replacements.set(row,resolved[f.rows]);
      }
      const next=rows.flatMap(row=>replacements.get(row) || [row]);
      const rowIds=next.map(row=>row.id);if(new Set(rowIds).size!==rowIds.length)throw new Error('条件编号重复，无法展开机构配置');
      updates[f.rows]=next;
    }
    Object.assign(state,updates);
  };
  const removeKind=(state,institutionId,kind)=>{
    const f=fields(kind),rows=state[f.rows],removed=rows.map((row,index)=>({row,index})).filter(item=>rowInstitution(item.row)===String(institutionId));
    if(removed.length)state.removedKinds[key(state,institutionId,kind)]=clone(removed);
    state[f.rows]=rows.filter(row=>rowInstitution(row)!==String(institutionId));
  };
  const hasBackup=(state,institutionId,kind)=>Boolean(state.removedKinds[key(state,institutionId,kind)]?.length);
  const restoreKind=(state,institutionId,kind)=>{
    const f=fields(kind),backup=state.removedKinds[key(state,institutionId,kind)];if(!backup?.length)return false;
    if(backup.some(item=>state[f.rows].some(row=>row.id===item.row.id)))throw new Error('恢复条件编号冲突，请先检查现有条件');
    for(const item of backup)state[f.rows].splice(Math.min(item.index,state[f.rows].length),0,clone(item.row));
    delete state.removedKinds[key(state,institutionId,kind)];return true;
  };
  const deleteRow=(state,kind,rowId)=>{
    const f=fields(kind),row=state[f.rows].find(item=>item.id===rowId);if(!row)return;
    const institutionId=rowInstitution(row);
    if(state[f.rows].filter(item=>rowInstitution(item)===institutionId).length===1)removeKind(state,institutionId,kind);
    else state[f.rows]=state[f.rows].filter(item=>item.id!==rowId);
  };
  const setChildren=(state,kind,row,children)=>{
    const f=fields(kind),recovery=state.rowRecovery[row.id] || (state.rowRecovery[row.id]={});
    if(!recovery.parents?.length&&(row[f.parents] || []).length)recovery.parents=[...row[f.parents]];
    row[f.children]=children.map(item=>({...item}));row.picker_initialized=true;
    row.scope_mode=row.scope_mode || 'fixed';
    const selected=new Set(children.map(item=>Number(item[f.id]))),scope=(row[f.catalog] || []);
    row[f.exclusions]=[...new Set([...(row[f.exclusions] || []),...scope.map(item=>Number(item[f.id]))])].filter(id=>!selected.has(id));
    if(!children.length)row[f.parents]=[];
    else if(kind==='search')row[f.parents]=[...(row.engines?.length?row.engines:recovery.parents || [])];
    else {const allowed=new Set(recovery.parents || row.platforms || []),emptySelected=(row.platforms || []).filter(platform=>!scope.some(item=>item.platform===platform));row.platforms=[...new Set([...children.map(item=>item.platform).filter(platform=>allowed.has(platform)),...emptySelected])];}
    row[f.parent]=(row[f.parents] || []).length===1?row[f.parents][0]:'';
  };
  const setParents=(state,kind,row,parents)=>{
    const f=fields(kind),recovery=state.rowRecovery[row.id] || (state.rowRecovery[row.id]={});
    if((row[f.parents] || []).length)recovery.parents=[...row[f.parents]];
    const previous=[...(row[f.parents] || [])];row[f.parents]=ids(parents);row[f.parent]=parents.length===1?parents[0]:'';
    if(!parents.length){row[f.children]=[];row.picker_initialized=true;return;}
    recovery.parents=[...row[f.parents]];
    const catalog=row[f.catalog] || [],selected=row[f.children] || [];
    if(kind==='search'){if(!selected.length)row[f.children]=catalog.map(item=>({...item}));}
    else row[f.children]=catalog.filter(item=>parents.includes(item.platform)&&(selected.some(old=>Number(old[f.id])===Number(item[f.id])&&old.platform===item.platform)||!previous.includes(item.platform)));
    const selectedIds=new Set(row[f.children].map(item=>Number(item[f.id])));
    row[f.exclusions]=(row[f.exclusions] || []).filter(id=>!selectedIds.has(Number(id)));row.picker_initialized=true;
  };
  const openInstitution=(state,kind,institutionId)=>{state.ui.expandedKinds[kind]=true;state.ui.expandedInstitutionIds[kind]=String(institutionId);state[fields(kind).rows].filter(row=>rowInstitution(row)===String(institutionId)).forEach(row=>{state.ui.rowEditors[row.id]=true;state.ui.scopeEditors[row.id]=true;});};
  const meaningful=(row,kind)=>{const f=fields(kind);return Boolean(row[f.parents]?.length&&((row[f.children] || []).length||!row.picker_initialized));};
  const summarize=({rows=[],institutions=[],kind='search',optionLabels={}}={})=>{
    const f=fields(kind),valid=rows.filter(row=>meaningful(row,kind)),covered=new Set(valid.map(rowInstitution)),count=institutions.filter(org=>covered.has(String(org.institution_id))).length;
    if(!valid.length)return {coverage:'',options:'',scope:`尚未添加${kind==='search'?'搜索':'测绘'}配置`,time:''};
    const signatures=valid.map(row=>[...(row[f.parents] || [])].sort().join('\0'));
    const options=signatures.every(value=>value===signatures[0])?(valid[0][f.parents] || []).map(value=>optionLabels[value] || value).join('、'):`${kind==='search'?'引擎':'平台'}配置不同`;
    const all=valid.every(row=>(!row.picker_initialized&&row.scope_mode==='dynamic'&&!row[f.exclusions]?.length)||(row[f.catalog]?.length&&(row[f.children] || []).length===row[f.catalog].length&&row[f.catalog].every(item=>(row[f.children] || []).some(selected=>Number(selected[f.id])===Number(item[f.id])&&(kind==='search'||selected.platform===item.platform)))));
    const catalog=new Set(),selected=new Set(),noun=kind==='search'?'关键字':'语句';
    const itemKey=(row,item)=>JSON.stringify([rowInstitution(row),kind==='survey'?item.platform || '':'',Number(item[f.id])]);
    rows.forEach(row=>(row[f.catalog] || []).filter(item=>Number.isInteger(Number(item[f.id]))).forEach(item=>catalog.add(itemKey(row,item))));
    valid.forEach(row=>(row[f.children] || []).forEach(item=>{const id=itemKey(row,item);if(catalog.has(id))selected.add(id);}));
    const known=rows.every(row=>row.picker_initialized);
    const counts=`已选 ${selected.size} / ${catalog.size} 条${noun}`;
    const scope=all&&(!known||selected.size===catalog.size)?`全部${noun}`:known&&catalog.size?(selected.size===catalog.size?`范围分别设置（${counts}）`:counts):'范围分别设置';
    const times=valid.map(row=>JSON.stringify([row.start_time || '',row.end_time || '',row.time_mode || '']));
    return {coverage:count===institutions.length?`全部机构（${count}）`:`已配置机构（${count}/${institutions.length}）`,options,scope,time:kind==='survey'?(times.every(value=>value===times[0])?`${valid[0].start_time || ''} 至 ${valid[0].end_time || ''}`:'查询时间分别设置'):''};
  };
  const api={createState,serialize,serializeMetadata,setSourceSchedule,syncSourceSchedule,fields,rowInstitution,key,activeRows,setSelected,materializeTemplates,removeKind,restoreKind,hasBackup,deleteRow,setChildren,setParents,openInstitution,meaningful,summarize};
  if(typeof module!=='undefined'&&module.exports)module.exports=api;
  globalThis.UICTaskLayoutState=api;
})();
