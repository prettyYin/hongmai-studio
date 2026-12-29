import assert from "node:assert/strict";
import test from "node:test";
import { remixClock, remixTrack, shotTimeline, cueTime, cueShot } from "../src/lib/remixClock.ts";

test("改稿核对按当前预览子镜头编号定位", () => {
  const nodes = [{ first: 4, lines: ["main:5", "main:6"], children: [
    { first: 4, lines: ["main:5"], children: [] }, { first: 5, lines: ["main:6"], children: [] },
  ] }];
  assert.equal(cueShot(nodes, "main:6"), 5);
  assert.equal(cueShot(nodes, "other:1"), undefined);
});

test("镜头随原片时间定位，切点属于下一镜，片尾停在末镜", () => {
  const node = (key, start_ms, end_ms, children = []) => ({ key, start_ms, end_ms, children });
  const at = shotTimeline([node("a", 0, 500), node("b", 500, 2000, [
    node("c", 500, 1500, [node("d", 500, 800), node("e", 800, 1500)]),
    node("f", 1500, 2000),
  ])]);
  assert.deepEqual(at(0), ["a"]);
  assert.deepEqual(at(500), ["b", "c", "d"]);
  assert.equal(at(550), at(799.99));
  assert.deepEqual(at(800), ["b", "c", "e"]);
  assert.deepEqual(at(2000), ["b", "f"]);
  assert.deepEqual(at(2001), ["b", "f"]);
  assert.deepEqual(at(499), ["a"]);
  assert.deepEqual(shotTimeline([])(10), []);
});

test("按句定位，跨镜续句从当前镜头开始，换入声源使用原片坐标", () => {
  const shot = { start_ms: 1433.33, end_ms: 6233.33 };
  assert.equal(cueTime(shot, { place: "main", start_ms: 2500 }), 2500);
  assert.equal(cueTime(shot, { place: "main", start_ms: 900 }), shot.start_ms);
  assert.equal(cueTime(shot, { place: "43/58", start_ms: 90000, seek_ms: 4800 }), 4800);
  assert.equal(cueTime(shot, { place: "43/58", start_ms: 90000 }), shot.start_ms);
});

test("comparison seeks map through full recommendations, local edits and natural takes", () => {
  const clock = remixClock({ positions: [
    { start_ms: 0, end_ms: 1000 },
    { start_ms: 1000, end_ms: 5000, replacement: { whole: "kol", duration_ms: 2000 } },
    { start_ms: 5000, end_ms: 6000, replacement: { duration_ms: 1200 } },
    { start_ms: 6000, end_ms: 7000, replacement: { whole: "one_take", duration_ms: 3000 } },
    { start_ms: 7000, end_ms: 7600 },
  ] });
  assert.equal(clock.duration, 7600);
  for (const [original, output] of [[0, 0], [1000, 1000], [4000, 2500], [5000, 3000],
    [5500, 3500], [6000, 4000], [6250, 4750], [7600, 7600]]) {
    assert.equal(clock.output(original), output);
    assert.equal(clock.original(output), original);
  }
  assert.equal(remixClock().output(123), 123);
});

test("长短镜头交替时，镜头块两端与时间针始终使用同一个切点", () => {
  const frames = [0, 246, 272, 304, 3200, 3201, 4790, 5635];
  const rows = frames.slice(1).map((end, i) => ({
    start_ms: frames[i] * 1000 / 30, end_ms: end * 1000 / 30,
  }));
  for (const width of [232, 419, 550]) {
    const track = remixTrack(rows, remixClock(), rows.at(-1).end_ms, width);
    for (const [i, block] of track.blocks.entries()) {
      assert.equal(block.start, track.position(rows[i].start_ms));
      assert.equal(track.timeAt(block.start), rows[i].start_ms);
      assert.equal(block.end, track.blocks[i + 1]?.start ?? width);
      assert.ok(block.end - block.start >= 2);
      assert.ok(Math.abs(block.start - frames[i] / frames.at(-1) * width) < 2.5);
    }
    assert.equal(track.position(-1), 0);
    assert.equal(track.position(rows.at(-1).end_ms), width);
    assert.equal(track.timeAt(width), rows.at(-1).end_ms);
  }
  assert.equal(remixTrack([], remixClock(), 0, 0).position(0), 0);
});

test("对照时按成片时长定位，整段替换后的下一镜从对应的首帧开始", () => {
  const rows = [
    { start_ms: 0, end_ms: 2000, replacement: { whole: "kol", duration_ms: 500 } },
    { start_ms: 2000, end_ms: 3000, replacement: { duration_ms: 1500 } },
    { start_ms: 3000, end_ms: 5000, replacement: { whole: "one_take", duration_ms: 3500 } },
  ];
  const movie = remixClock({ positions: rows });
  const track = remixTrack(rows, movie, movie.duration, 100);
  assert.deepEqual(track.blocks.map(b => [b.start, b.end]), [[0, 10], [10, 30], [30, 100]]);
  assert.equal(track.position(movie.original(500)), 10);
  assert.equal(track.position(movie.original(1000)), 20);
  assert.equal(track.position(movie.original(1500)), 30);
  for (const x of [0, 3, 10, 20, 30, 65, 100]) {
    assert.ok(Math.abs(track.position(track.timeAt(x)) - x) < 1e-9);
  }
});
