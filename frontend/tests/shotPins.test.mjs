import test from "node:test";
import assert from "node:assert/strict";
import { previewFrames, previewPins } from "../src/lib/shotPins.ts";

const positions = [0, 10, 20, 30].map(start_frame => ({ start_frame, end_frame: start_frame + 10 }));
const lock = key => ({ key, remove: false });
const unlock = key => ({ key, remove: true });

test("连续固定和解锁按点击顺序预览，保留已保存的子镜", () => {
  const saved = [{ key: "10-20/3-5" }];
  const edits = [lock("10-30"), lock("0-10"), unlock("10-30")];
  const keys = previewPins(saved, edits);
  assert.deepEqual([...keys], ["10-20/3-5", "0-10"]);
  assert.deepEqual(previewFrames(positions, keys), [0, 10]);
  assert.deepEqual(saved, [{ key: "10-20/3-5" }]);
});

test("组合固定覆盖组内各镜，全部解绑后只显示后续新固定", () => {
  const saved = [{ key: "10-30" }];
  assert.deepEqual(previewFrames(positions, previewPins(saved, [])), [10, 20]);
  assert.deepEqual(previewFrames(positions, previewPins(saved, [unlock()])), []);
  assert.deepEqual(previewFrames(positions, previewPins(saved, [unlock(), lock("30-40")])), [30]);
});

test("重算拆分镜头之前，子镜固定只高亮相交的时间段", () => {
  const keys = previewPins([], [lock("12-14"), lock("14-20")]);
  assert.deepEqual(previewFrames(positions, keys), [10]);
});
