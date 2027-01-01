import test from "node:test";
import assert from "node:assert/strict";
import {
  cleanStep, formatUploadSpeed, importProgress, isRetryableUploadError, outputBanner, outputProgress,
  runChunkPool, scriptStep, uploadPercent, uploadResult,
} from "../src/lib/clipProgress.ts";

test("script and subtitle removal use worker milestones, including a resumed removal", () => {
  assert.deepEqual([0, 29, 30, 59, 60, 94].map(scriptStep), [0, 0, 1, 1, 2, 2]);
  assert.deepEqual([0, 4, 5, 77, 78].map(cleanStep), [0, 0, 1, 1, 2]);
});

test("upload progress uses bytes, ignores cancellations and waits for the server to finish", () => {
  const item = (size, uploaded, state) => ({ file: { size }, uploaded, state });
  const small = item(10, 10, "done");
  const cancelled = item(100, 0, "cancelled");
  assert.equal(uploadPercent([small, item(90, 0, "pending"), cancelled]), 10);
  assert.equal(uploadPercent([small, item(90, 50, "running")]), 60);
  assert.equal(uploadPercent([small, item(90, 90, "running")]), 99);
  assert.equal(uploadPercent([small, item(90, 90, "duplicate"), cancelled]), 100);
  assert.equal(uploadPercent([cancelled]), 0);
});

test("only ready outputs count as generated in their own batch", () => {
  const rows = ["ready", "queued", "processing", "failed", "cancelled"].map(status => ({ batch: "a", status }));
  const summary = outputProgress([...rows, { batch: "a", status: "queued", paused: true }, { batch: "b", status: "ready" }]);
  assert.deepEqual(summary.get("a"), { total: 6, completed: 1, failed: 1, cancelled: 1, paused: 1, pending: 2 });
  assert.equal(summary.get("b").completed, 1);
});

test("finished batches keep their counts for history but never leave a completion banner", () => {
  const banner = (...states) => outputBanner(outputProgress(states.map(status => ({ batch: "a", status }))).get("a"));
  assert.equal(banner(), "");
  assert.equal(banner("ready", "ready"), "");
  assert.equal(banner("ready", "cancelled"), "");
  assert.equal(banner("cancelled"), "");
  assert.equal(banner("ready", "queued", "processing"), "本批已生成 1 / 3 条");
  assert.equal(banner("ready", "failed"), "已生成 1 条 · 1 条生成失败");
  assert.equal(banner("failed"), "1 条生成失败");
  assert.match(banner("cancelled", "failed", "processing"), /1 条生成失败 · 1 条已取消/);
  const paused = outputProgress([{ batch: "p", status: "queued", paused: true }]).get("p");
  assert.match(outputBanner(paused), /存储空间不足，1 条已暂停/);
});

test("successful uploads distinguish originals from materials still being processed", () => {
  const added = { state: "done" };
  assert.equal(uploadResult("benchmark", [added]).message, "已导入 1 条原片");
  assert.equal(uploadResult("benchmark", Array(12).fill(added)).message, "已导入 12 条原片");
  const material = uploadResult("material", [added, added, { state: "cancelled" }]);
  assert.deepEqual(material, { type: "success", failed: 0, durationMs: undefined, message: "已上传 2 条视频，正在处理" });
});

test("duplicates and cancellations do not count as uploads or failures", () => {
  const duplicate = { state: "duplicate" };
  const added = { state: "done" };
  for (const destination of ["benchmark", "material"]) {
    assert.deepEqual(uploadResult(destination, [duplicate]), { type: "warning", failed: 0, durationMs: 8000, message: "《已有视频》已存在，无需重复导入" });
    assert.equal(uploadResult(destination, [{ state: "cancelled" }]).message, "已取消上传");
  }
  assert.equal(uploadResult("benchmark", [added, duplicate, duplicate]).message, "已导入 1 条，跳过 2 条重复视频\n• 《已有视频》已存在\n• 《已有视频》已存在");
  assert.equal(uploadResult("material", [added, duplicate]).message, "已上传 1 条视频，跳过 1 条重复视频，正在处理\n• 《已有视频》已存在");
});

test("upload failures stay actionable until successful retry", () => {
  const items = [{ state: "done" }, { state: "error" }, { state: "cancelled" }];
  assert.deepEqual(uploadResult("benchmark", items), { type: "warning", failed: 1, durationMs: undefined, message: "已导入 1 条，1 条上传失败" });
  assert.equal(uploadResult("material", items).message, "已上传 1 条视频，1 条上传失败");
  assert.equal(uploadResult("material", [items[1]]).message, "1 条上传失败");
  items[1].state = "done";
  assert.equal(uploadResult("benchmark", items).failed, 0);
});

test("older library responses count published videos separately from cutting, review and errors", () => {
  assert.deepEqual(importProgress([
    { stage: "analysis", status: "ready" },
    { stage: "analysis", status: "processing" },
    { stage: "catalog", status: "awaiting_review" },
    { stage: "catalog", status: "queued" },
    { stage: "catalog", status: "partial" },
    { stage: "analysis", status: "failed" },
    { stage: "catalog", status: "ready" },
  ]), { active: 3, completed: 1, failed: 2 });
});

test("formatUploadSpeed formats B/s, KB/s, MB/s and ignores non-positive values", () => {
  assert.equal(formatUploadSpeed(0), "");
  assert.equal(formatUploadSpeed(-100), "");
  assert.equal(formatUploadSpeed(Number.NaN), "");
  assert.equal(formatUploadSpeed(512), "512 B/s");
  assert.equal(formatUploadSpeed(368 * 1024), "368 KB/s");
  assert.equal(formatUploadSpeed(2.35 * 1024 * 1024), "2.4 MB/s");
});

test("isRetryableUploadError retries transient errors and skips aborts and permanent 4xx", () => {
  assert.equal(isRetryableUploadError(new DOMException("Aborted", "AbortError")), false);
  assert.equal(isRetryableUploadError(new Error("network drop")), true);
  assert.equal(isRetryableUploadError({ status: 400 }), false);
  assert.equal(isRetryableUploadError({ status: 401 }), false);
  assert.equal(isRetryableUploadError({ status: 404 }), false);
  assert.equal(isRetryableUploadError({ status: 409 }), false);
  assert.equal(isRetryableUploadError({ status: 408 }), true);
  assert.equal(isRetryableUploadError({ status: 429 }), true);
  assert.equal(isRetryableUploadError({ status: 500 }), true);
  assert.equal(isRetryableUploadError({ status: 502 }), true);
});

test("runChunkPool bounds concurrency and stops scheduling after failure", async () => {
  let active = 0;
  let maxActive = 0;
  const done = [];
  await runChunkPool([0, 1, 2, 3, 4, 5, 6], 3, async (i) => {
    active++;
    maxActive = Math.max(maxActive, active);
    await new Promise(r => setTimeout(r, 8));
    done.push(i);
    active--;
  });
  assert.ok(maxActive <= 3 && maxActive >= 2);
  assert.deepEqual(done.sort((a, b) => a - b), [0, 1, 2, 3, 4, 5, 6]);

  const started = [];
  await assert.rejects(() => runChunkPool([0, 1, 2, 3, 4, 5], 2, async (i) => {
    started.push(i);
    await new Promise(r => setTimeout(r, 5));
    if (i === 1) throw new Error("boom");
  }), /boom/);
  assert.ok(started.length < 6);
});
