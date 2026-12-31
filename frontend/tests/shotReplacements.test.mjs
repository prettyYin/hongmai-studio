import assert from "node:assert/strict";
import test from "node:test";
import { shotReplacements } from "../src/lib/shotReplacements.ts";

const node = (start_ms, end_ms, children = []) => ({ key: start_ms + "-" + end_ms, start_ms, end_ms, children });
const pos = (start_ms, end_ms, replacement = null) => ({ start_frame: start_ms, start_ms, end_ms, replacement });
const donor = { asset_id: 5, whole: "kol" };

test("整段换入覆盖组内镜头，原片保留段不受相邻切点影响", () => {
  const tree = [node(0, 80, [node(0, 20), node(20, 80)]), node(80, 100)];
  const matches = shotReplacements(tree, [pos(0, 80, donor), pos(80, 100)]);
  for (const key of ["0-80", "0-20", "20-80"]) {
    assert.equal(matches.get(key).coverage, "full");
    assert.deepEqual(matches.get(key).sources, [donor]);
  }
  assert.equal(matches.get("80-100").coverage, undefined);
});

test("后半段替换也能标记折叠组和嵌套组，展开后只高亮实际替换的镜头", () => {
  const tree = [node(0, 90, [node(0, 30), node(30, 90, [node(30, 60), node(60, 90)])])];
  const rows = [pos(0, 60), pos(60, 90, donor)];
  const matches = shotReplacements(tree, rows);
  for (const key of ["0-90", "30-90"]) assert.equal(matches.get(key).coverage, "partial");
  assert.equal(matches.get("0-90").row, rows[0]);
  assert.equal(matches.get("0-30").coverage, undefined);
  assert.equal(matches.get("30-60").coverage, undefined);
  assert.equal(matches.get("60-90").coverage, "full");
});

test("多个素材覆盖整个区间时整组高亮，识别切点跨过保留画面时标为部分替换", () => {
  const tree = [node(0, 50), node(50, 80), node(80, 100)];
  const matches = shotReplacements(tree, [pos(0, 30, donor), pos(30, 65, { asset_id: 2 }), pos(65, 100)]);
  assert.equal(matches.get("0-50").coverage, "full");
  assert.deepEqual(matches.get("0-50").sources, [donor, { asset_id: 2 }]);
  assert.equal(matches.get("50-80").coverage, "partial");
  assert.equal(matches.get("80-100").coverage, undefined);
  const gap = shotReplacements([node(0, 100)], [pos(0, 30, donor), pos(50, 100, donor)]);
  assert.equal(gap.get("0-100").coverage, "partial");
});

test("换入素材中的局部编辑按素材子镜头定位，未换的子镜头保持默认样式", () => {
  const a = { ...node(0, 20), slot: "0/120" }, b = { ...node(20, 60), slot: "0/140" };
  const tree = [node(0, 60, [a, b])];
  const matches = shotReplacements(tree, [pos(0, 60, { asset_id: 9, edits: { 140: donor } })]);
  assert.equal(matches.get("0-60").coverage, "partial");
  assert.equal(matches.get(a.key).coverage, undefined);
  assert.deepEqual(matches.get(b.key).sources, [donor]);
  assert.equal(matches.get(b.key).coverage, "full");
});

test("局部换入向外传递到每一层折叠组，重新匹配后清除旧标记", () => {
  const a = { ...node(0, 20), key: "0-60/120-140", slot: "0/120" };
  const b = { ...node(20, 60), key: "0-60/140-180", slot: "0/140" };
  const tree = [node(0, 100, [node(0, 80, [node(0, 60, [a, b]), node(60, 80)]), node(80, 100)])];
  const last = { asset_id: 11 };
  const positions = edits => [pos(0, 60, { asset_id: 9, edits }), pos(60, 80, last), pos(80, 100, last)];
  const partial = shotReplacements(tree, positions({ 140: donor }));
  const full = shotReplacements(tree, positions({ 120: donor, 140: last }));
  const empty = shotReplacements(tree, [pos(0, 100)]);
  for (const key of ["0-60", "0-80", "0-100"]) {
    assert.equal(partial.get(key).coverage, "partial");
    assert.equal(full.get(key).coverage, "full");
    assert.equal(empty.get(key).coverage, undefined);
  }
  assert.equal(partial.get("60-80").coverage, "full");
  assert.deepEqual(partial.get("0-60").sources, [donor]);
  assert.deepEqual(partial.get("0-100").sources, [donor, last]);
  assert.deepEqual(empty.get("0-100").sources, []);
  assert.equal(partial.get(a.key).coverage, undefined);
  assert.equal(partial.get(b.key).coverage, "full");
});
