import assert from "node:assert/strict";
import test from "node:test";
import { pending, invalid, reshape, functions, kinds, reviewGroups, toggleTransition, restoreNonContent } from "../src/lib/clipFramework.ts";

test("片头片尾和中间黑帧不计段，编辑保留边界并可恢复为内容", () => {
  const bounds = [0,1,30,60,62,90,91];
  const rows = [
    {...pending(1,60), kind:"narration", non_content_before:{start:0,end:1,kind:"black"}},
    {...pending(62,90), kind:"kol", non_content_before:{start:60,end:62,kind:"fade_through"},
      non_content_after:{start:90,end:91,kind:"black"}}
  ];
  assert.equal(invalid(rows,bounds,[],true),"");
  assert.equal(reshape(rows,0,"merge",0),rows);
  const split = reshape(rows,0,"split",30);
  assert.equal(invalid(split,bounds,[],true),"");
  const merged = reshape(split,0,"merge",0);
  assert.equal(invalid(merged,bounds,[],false),"");
  assert.deepEqual(merged[0].non_content_before,rows[0].non_content_before);
  const restored = restoreNonContent(rows,1,"non_content_after");
  assert.equal(restored[2].kind,"pending");
  assert.equal(invalid(restored,bounds,[],false),"");
  assert.match(invalid(restored,bounds,[],true),/待确认/);
  assert.equal(invalid(restoreNonContent(rows,1,"non_content_before"),bounds,[],false),"");
  assert.equal(rows[1].non_content_after.start,90);
  assert.match(invalid(rows,bounds,[{start:60,end:90,name:"保护组"}],true),/非内容/);
});

test("使用对齐后的建议树，旧建议不覆盖当前人工组", () => {
  const base = [{start:2,end:8,name:"短暂遮挡"}];
  const groups = [{start:0,end:9,name:"连续口播"},{start:0,end:7,name:"连续抖动特效"}];
  const proposal = {groups,group_basis:base};
  assert.deepEqual(reviewGroups(base,proposal),groups);
  const changed = [{start:2,end:8,name:"已确认"}];
  assert.deepEqual(reviewGroups(changed,proposal),changed);
  assert.deepEqual(reviewGroups(base,{groups:[{start:9,end:10,name:"产品",suggested:true}]}).length,2);
});

test("一镜到底只允许完整实拍组，段内转场不增加段数", () => {
  const grid = [0,10,13,30,50];
  const s = {...pending(0,50),kind:"one_take"};
  const group = {start:0,end:50,name:"连续实拍",continuous:true};
  assert.match(invalid([s],grid,[],true),/完整连续/);
  assert.match(invalid([s],grid,[{...group,end:30}],true),/完整连续/);
  assert.equal(invalid([s],grid,[group],true),"");
  const mark = {start:10,end:13};
  const rows = [{...s,kind:"narration",internal_transitions:[mark]}];
  const split = reshape(rows,0,"split",30);
  assert.deepEqual(split.map(r => r.internal_transitions),[[mark],[]]);
  assert.deepEqual(reshape(split,0,"merge",0)[0].internal_transitions,[mark]);
  assert.equal(invalid(rows,grid,[],true),"");
  assert.match(invalid([{...rows[0],internal_transitions:[mark,mark]}],grid,[],true),/段内转场/);
});

test("推荐为一个框架类型，营销功能单独标注", () => {
  assert.equal(Object.keys(kinds).filter(k=>k!=="pending").length, 6);
  assert.equal(kinds.drama,"微剧情");
  assert.equal(Object.keys(functions).length, 14);
  assert.equal(kinds.kol, "KOL/KOC推荐");
  assert.equal("role" in pending(1, 2), false);
});

test("转场不计入框架数，段内拆并保留转场，跨转场须先恢复", () => {
  const grid = [0,30,31,80,100];
  const rows = [{...pending(0,30),kind:"one_take"},pending(30,31),{...pending(31,100),kind:"drama"}];
  const marked = toggleTransition(rows,1);
  assert.equal(marked.length,2);
  assert.deepEqual(marked[1].transition_before,{start:30,end:31});
  assert.equal(invalid(marked,grid,[],true),"");
  assert.equal(reshape(marked,0,"merge",0),marked);
  assert.equal(reshape(marked,0,"move",80),marked);
  const split=reshape(marked,1,"split",80);
  assert.equal(invalid(split,grid,[],true),"");
  assert.deepEqual(reshape(split,1,"merge",0)[1].transition_before,{start:30,end:31});
  assert.match(invalid(toggleTransition(marked,1),grid,[],true),/待确认/);
  assert.match(invalid(marked,grid,[{start:30,end:80,name:"完整组"}],false),/转场/);
  assert.match(invalid([rows[0],rows[2]],grid,[],false),/边界/);
});

test("拆并与移动只重分配原帧，保留跨边界说话人与功能", () => {
  const base = [{ ...pending(0, 100), kind:"narration", primary:"result",
    functions:[{ start:5, end:75, tag:"pain" }], voices:[{ start:0,end:100,speaker:"甲",quote:false }] }];
  const split = reshape(base, 0, "split", 40);
  assert.equal(split.length, 2);
  assert.deepEqual(split.map(s => s.functions[0]), [{start:5,end:40,tag:"pain"},{start:40,end:75,tag:"pain"}]);
  const moved = reshape(split,0,"move",60);
  assert.deepEqual(moved[0].voices.map(v => v.end), [40,60]);
  assert.equal(moved[1].voices[0].start, 60);
  assert.equal(invalid(moved,[0,40,60,100], [],true),"");
  const merged = reshape(moved,0,"merge",0);
  assert.equal(merged[0].kind, "pending");
  assert.equal(merged[0].functions.length,3);
  assert.deepEqual(base[0].functions, [{start:5,end:75,tag:"pain"}]);
  assert.ok(invalid(merged,[0,100],[],true));
});

test("不能越过子组、遗漏或覆盖其他功能区间", () => {
  const s = pending(0,20);
  const bounds = [0,10,20,30];
  assert.match(invalid([s],bounds,[],false),/覆盖/);
  assert.match(invalid([s,pending(20,30)],bounds,[{start:10,end:30,name:"演示"}],false), /演示/);
  s.functions = [{start:0,end:11,tag:"trust"},{start:10,end:20,tag:"result"}];
  assert.match(invalid([s,pending(20,30)],bounds,[],false), /重叠/);
});
