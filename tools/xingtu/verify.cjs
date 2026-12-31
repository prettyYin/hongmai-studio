"use strict";
// Read the installed program only. Do not touch the Chrome profile or live storage.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const root = path.resolve(process.argv[2]);
const load = file => fs.readFileSync(path.join(root,file),"utf8");
const manifest = JSON.parse(load("manifest.json"));
const origin = "http://127.0.0.1:15173";
assert.deepEqual(manifest.content_scripts.filter(e=>e.js.includes("hongmai.js")),[
  {matches:[origin+"/*"], js:["hongmai.js"], run_at:"document_idle"}
]);
assert.equal(load("hongmai.js"), fs.readFileSync(path.join(__dirname,"hongmai.js"),"utf8").replace(/\r\n/g,"\n"));
assert.match(load("popup.js"),/127\.0\.0\.1:15173\/clip-lab\/precheck/);
assert.doesNotMatch(load("popup.js"), /127\.0\.0\.1:326[03]/);

const row={taskId:"9012345678901234567",itemId:"9234567890123456789",uploadedAt:"2026-01-02 10:09:08"};
const detail="查看详情 上传时间 2026-01-02 10:09 视频ID（Item ID）"+row.itemId+
  " 内容审核 内容审核未通过，请修改后重新上传 建议修改视频创意 详细说明 商业审核 巨量千川预审 预审通过 巨量千川品牌广告审核 广告预审通过，仍需核对。 视频内容 示例 视频时长 00:46";
const {detailInfo}=require(path.join(root,"xt-page.js"));
const result=detailInfo(detail,row);
assert.match(result.reason,/修改视频创意/);
assert.doesNotMatch(result.reason,/预审通过/);
assert.equal(result.durationSec,46);
assert.equal(result.commercial,"巨量千川预审\n预审通过\n\n巨量千川品牌广告审核\n广告预审通过，仍需核对。");
assert.equal(detailInfo(detail,{...row,uploadedAt:"2026-01-02 10:10:00"}).commercial,undefined);
assert.equal(detailInfo(detail.replace("广告预审通过","尚在加载"),row).commercial,undefined);

let listen, onPrecheck=false;
const addListener=()=>{};
const chrome={
  storage:{local:{get:async()=>({xt2:{rows:{test:{...row,tab:3,url:"private"}}}})}},
  tabs:{sendMessage:async(id,request,target)=>{
    assert.equal(id,7);
    assert.equal(request.kind,"hongmai-location");
    assert.equal(target.documentId,"page");
    return {precheck:onPrecheck};
  }},
  alarms:{onAlarm:{addListener}},runtime:{id:"test",getURL:n=>"chrome-extension://test/"+n,
    onInstalled:{addListener},onStartup:{addListener},onMessage:{addListener:f=>{listen=f}}}
};
vm.runInNewContext(load("core.js")+"\n"+load("worker.js"),{chrome,URL,importScripts(){}},{timeout:1000});
const send=(extra={},op="snapshot")=>new Promise(resolve=>{
  const accepted=listen({op},{id:"test",url:origin+"/",origin,frameId:0,documentId:"page",tab:{id:7},...extra},resolve);
  if(accepted!==true)resolve(null);
});
(async()=>{
  assert.equal((await send()).ok,false);
  onPrecheck=true;
  for(const url of [origin+"/",origin+"/clip-lab/precheck?output=1"]){
    const data=await send({url});
    assert.equal(data.ok,true);
    assert.equal(data.records[0].itemId,row.itemId);
    assert.equal(data.records[0].tab,undefined);
    assert.equal(data.records[0].url,undefined);
  }
  for(const extra of [{frameId:1},{id:"other"},{origin:"null"},{url:"http://127.0.0.1:15174/clip-lab/precheck"},
    {url:"http://n@127.0.0.1:15173/"},{documentId:undefined},{tab:undefined}]){
    assert.equal(await send(extra),null);
  }
  for(const op of ["watch","check","focus","preview","finish","stop","chat"])assert.equal(await send({},op),null);
  console.log("PASS 预审直达、侧栏切换、只读限制及两类审核意见解析");
})().catch(err=>{console.error(err);process.exitCode=1});
