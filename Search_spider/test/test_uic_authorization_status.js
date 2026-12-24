'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const filters=require('../app/uic/static/institution_list_filters.js');
const ops=require('../app/uic/static/institution_ops.js');
const escape=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');

test('filter choices contain the canonical statuses and unconfigured',()=>{
  const html=filters.authorizationOptions(['签约','Paid','有效'],{authorizationStatus:'签约'},escape);
  assert.deepEqual([...html.matchAll(/<option\b[^>]*>(.*?)<\/option>/g)].map(match=>match[1]),['全部授权状态','推广','签约','POV','测试','未配置']);
  assert.match(html,/value="status:Paid" selected/);assert.doesNotMatch(html,/有效/);
});

test('OPS editor uses a finite select and selects Paid for the confirmed legacy value',()=>{
  const html=ops.renderOps({authorization_status:'签约',module_statuses:[],can_manage:true},{is_superadmin:true},[],escape,{});
  const field=html.match(/<select[^>]*name="authorization_status"[^>]*>(.*?)<\/select>/s);
  assert.ok(field,'authorization editor must be a select');
  assert.deepEqual([...field[1].matchAll(/<option\b[^>]*>(.*?)<\/option>/g)].map(match=>match[1]),['未配置','推广','签约','POV','测试']);
  assert.match(field[1],/value="Paid" selected/);
});

test('manual OPS payload normalizes case and rejects new arbitrary values',()=>{
  for(const [input,expected] of [['签约','Paid'],[' paid ','Paid'],['internal','Internal'],['pov','POV'],[' 测试 ','Test'],['test','Test'],['','']])assert.equal(ops.opsPayload({authorization_status:input},{}).values.authorization_status,expected);
  assert.throws(()=>ops.opsPayload({authorization_status:'有效'},{}),/授权状态/);
});

test('read-only OPS empty status is explicitly unconfigured',()=>{
  const html=ops.renderOps({module_statuses:[]},{is_superadmin:false},[],escape,{});
  assert.match(html,/<span>授权状态<\/span><strong>未配置<\/strong>/);
});

test('a rejected arbitrary manual status cannot send a save request',async()=>{
  let calls=0;const messages=[];
  await ops.saveOpsProfile({values:{authorization_status:'有效'},versions:{},institutionId:'one',api:async()=>{calls++;},toast:message=>messages.push(message),button:{disabled:false},status:{}});
  assert.equal(calls,0);assert.match(messages[0],/授权状态/);
});
