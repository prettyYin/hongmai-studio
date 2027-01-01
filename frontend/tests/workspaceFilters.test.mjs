import { test } from "node:test";
import assert from "node:assert/strict";
import { productSelection, matchesRoom, packagingState } from "../src/lib/workspaceFilters.ts";

const brands = [
  { id: 1, spus: [{ id: 100, name: "同名商品" }] },
  { id: 2, spus: [{ id: 101, name: "同名商品" }] },
];

test("Selecting a product resolves its brand by ID even for duplicate names", () => {
  assert.deepEqual(productSelection(brands, null, 101), { brand: 2, product: 101 });
  assert.deepEqual(productSelection(brands, 2, null), { brand: 2, product: null });
});

test("Out-of-scope or removed products never broaden the selected brand", () => {
  assert.deepEqual(productSelection(brands, 1, 101), { brand: 1, product: null });
  assert.deepEqual(productSelection([], 2, 101), { brand: 2, product: null });
});

test("Room search combines the name or ID with status and probe health", () => {
  const room = { anchor_name: "星曜", kuaishou_id: "Live-2", current_status: "live", probe_health: "ok" };
  assert.ok(matchesRoom(room, " live-2 ", "live"));
  assert.ok(!matchesRoom(room, "星曜", "offline"));
  assert.ok(!matchesRoom(room, "", "error"));
  assert.ok(matchesRoom({ ...room, probe_health: "paused_auth" }, "星", "error"));
  assert.ok(!matchesRoom(room, "无匹配", ""));
});

test("The preview distinguishes queued, completed, failed and historic orders", () => {
  assert.equal(packagingState({}), "未包装");
  assert.equal(packagingState({ is_packaged: true }), "已包装");
  assert.equal(packagingState({ order_total_count: 1 }), "下单异常");
  assert.equal(packagingState({ order_total_count: 1, order_success_count: 1 }), "已包装");
  assert.equal(packagingState({ order_total_count: 2, order_success_count: 1, order_processing_count: 1 }), "包装中");
});
