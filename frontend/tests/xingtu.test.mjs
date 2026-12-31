import {test} from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import {readFileSync} from "node:fs";
import {parseReviews, reviewKey, reviewMessage, commercialReview, compatibleDuration, storageKey} from "../src/lib/xingtu.ts";

const row = {
  taskId:"9972384722301102259",itemId:"9876543210987654321",status:"rejected",
  uploadedAt:"2026-01-01 08:00:00",active:true,reason:"测试拒审原文",
  checked:10000,due:610000,fullReads:2,durationSec:46,
};
const origin="http://127.0.0.1:15173";
const page="/clip-lab/precheck";

test("完整文本 ID、同秒歧义和版本隔离",()=>{
  const [first]=parseReviews([row]);
  assert.equal(first.taskId,row.taskId);
  assert.equal(first.itemId,row.itemId);
  assert.equal(first.due-first.checked,600000);
  assert.notEqual(storageKey(1),storageKey(2));
  assert.notEqual(reviewKey(first),reviewKey({...first,itemId:"9876543210987654322"}));
  assert.notEqual(reviewKey(first),reviewKey({...first,uploadedAt:"2026-01-01 08:01:00"}));
  assert.equal(parseReviews([{...row,itemId:Number(row.itemId)}]),null);
  assert.equal(parseReviews([row,row]),null);
  assert.equal(parseReviews([{...row,status:"unknown"}]),null);
  const archived={...row,uploadedAt:"2026-01-01 08:05:00",active:false,archived:true};
  assert.deepEqual(parseReviews([archived,row]).map(x=>x.archived),[false,true]);
});

test("商业审核与内容审核分开，源片时长必须匹配",()=>{
  const local={commercial:"手工补录",commercialAt:200};
  assert.equal(commercialReview(row,local).text,"手工补录");
  const live={...row,commercial:"预审通过",commercialAt:100};
  assert.equal(commercialReview(live,local).source,"自动读取");
  assert.equal(live.status,"rejected");
  assert.equal(commercialReview({...live,commercialPrevious:true},local).source,"本机补录");
  assert.equal(commercialReview({...live,commercialPrevious:true},{}).source,"历史意见，本轮未核实");
  assert.equal(compatibleDuration(row,local,46.3),true);
  assert.equal(compatibleDuration(row,local,47),false);
  assert.equal(compatibleDuration({...row,durationSec:0},{durationSec:45},42),false);
});

test("消息仅限红擎本机预审页，拒绝外部窗口、伪造来源与状态",()=>{
  const host={location:{origin,pathname:page}};
  const event={source:host,origin,data:{type:"hongmai.xingtu.data.v1",records:[row]}};
  assert.equal(reviewMessage(event,host)[0].reason,row.reason);
  for(const change of [{source:{}},{origin:"http://localhost:15173"},{data:{type:"watch"}}]){
    assert.equal(reviewMessage({...event,...change},host),null);
  }
  host.location.pathname="/clip-lab/outputs";
  assert.equal(reviewMessage(event,host),null);
});

test("从其他板块进入预审时才订阅，离开即停止，页面不能派发提审操作",async()=>{
  const location={origin,pathname:"/"};
  const window={};
  const sent=[],delivered=[];
  let listen,changed,probe;
  Object.assign(window,{top:window,addEventListener(_,fn){listen=fn},postMessage(msg,target){delivered.push([msg,target])}});
  const chrome={storage:{onChanged:{addListener(fn){changed=fn}}},runtime:{id:"example",onMessage:{addListener(fn){probe=fn}},async sendMessage(m){
    sent.push(m.op);return {ok:true,records:[row],time:1};
  }}};
  vm.runInNewContext(readFileSync(new URL("../../tools/xingtu/hongmai.js",import.meta.url),"utf8"),{window,location,chrome});
  const post=(type,source=window)=>listen({source,origin,data:{type}});
  const read="hongmai.xingtu.read.v1";
  post(read);
  const allowed=()=>{let ok;probe({kind:"hongmai-location"},{id:"example"},v=>ok=v.precheck);return ok};
  assert.equal(allowed(),false);
  location.pathname=page;
  post("watch");post(read,{});
  assert.deepEqual(sent,[]);
  post(read);
  assert.equal(allowed(),true);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(delivered[0][1],origin);
  changed({xt2:1},"local");
  location.pathname="/clip-lab/outputs";
  assert.equal(allowed(),false);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(delivered.length,1);
  changed({xt2:1},"local");
  location.pathname=page;
  post("hongmai.xingtu.close.v1");
  changed({xt2:1},"local");
  assert.deepEqual(sent,["snapshot","snapshot"]);
});
