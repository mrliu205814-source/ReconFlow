(function(root,factory){const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;else root.UICOpsReviewEditor=api;})(typeof window!=='undefined'?window:globalThis,function(){
  'use strict';
  const clone=value=>JSON.parse(JSON.stringify(value));
  const labels={customer_scope:'客户范围',monitoring_enabled:'监控状态',module_name:'服务模块',keyword_type:'关键词类型',related_monitor_object_types:'关联监控对象',service_start_date:'服务期开始',service_end_date:'服务期结束',public_accounts_and_mini_programs:'公众号与小程序',social_media_accounts:'社交媒体账号',code_repositories:'代码仓库',phone_numbers:'电话号码',phone_number:'电话号码',certificate_md5:'证书 MD5',version:'版本',account_id:'账号 ID',app_id:'应用 ID',subject:'主体',platform:'平台',homepage_url:'主页网址',category:'类别',provider:'提供方',institution_name:'机构名称',ops_tenant_id:'OPS ID',update:'更新',deactivate:'停用',ops:'OPS 服务信息',modules:'服务模块',customer_assets:'客户自有资产',keywords:'关键词',websites:'网站',apps:'应用',social_accounts:'社交账号',domain:'域名',ip:'IP',url:'网址',remark:'备注',name:'名称',app_name:'应用名称',package_name:'包名',authorization_status:'授权状态',quota_total:'总配额',quota_used:'已用配额',service_status:'服务状态',monitoring_status:'监控状态',keyword:'关键词',value:'内容',enabled:'启用',start_at:'开始时间',end_at:'结束时间'};
  labels.institution_id='所属机构 ID';
  function fields(payload){
    const rows=[];
    function visit(value,path){
      if(Array.isArray(value)){value.forEach((v,i)=>visit(v,[...path,i]));return;}
      if(value!==null&&typeof value==='object'){Object.keys(value).forEach(key=>visit(value[key],[...path,key]));return;}
      const readonly=path.length===1&&['institution_name','ops_tenant_id','institution_id'].includes(path[0]);
      rows.push({path,value,readonly,label:path.map(k=>typeof k==='number'?`第 ${k+1} 项`:(labels[k]||k)).join(' / '),type:path.includes('customer_assets')?'text':typeof value==='boolean'?'boolean':typeof value==='number'?'number':'text'});
    }
    visit(payload,[]);return rows;
  }
  function applyChanges(payload,changes){
    const result=clone(payload),editable=new Map(fields(payload).filter(f=>!f.readonly).map(f=>[JSON.stringify(f.path),f]));
    for(const change of changes){
      const field=editable.get(JSON.stringify(change.path));if(!field)continue;
      let parent=result;for(const part of field.path.slice(0,-1))parent=parent[part];
      parent[field.path.at(-1)]=change.value;
    }
    return result;
  }
  function createController({review,request,isCurrent=()=>true}){
    let latest=clone(review),busy=false,cancelled=false;
    async function write(body){
      if(busy||cancelled||!isCurrent()||latest.review_status!=='pending')return;
      busy=true;try{const response=await request(`/api/uic/ops-sync/reviews/${encodeURIComponent(latest.review_id)}/draft`,{method:'PATCH',body:{...body,expected_revision:latest.edit_revision||0}});if(cancelled||!isCurrent())return;latest=clone(response.review||response);return clone(latest);}finally{busy=false;}
    }
    return {save:changes=>write({payload:applyChanges(latest.payload,changes)}),restore:()=>write({restore_original:true}),cancel:()=>{if(!busy)cancelled=true;},isBusy:()=>busy,review:()=>clone(latest)};
  }
  return {fields,applyChanges,createController};
});
