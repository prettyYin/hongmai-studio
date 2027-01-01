import { test } from "node:test";
import assert from "node:assert/strict";
import { createMediaRefresh, mediaUrl } from "../src/lib/mediaRefresh.ts";
import { CLIP_PAGE_SIZES, DEFAULT_PAGE_SIZE, PAGE_SIZES } from "../src/lib/pagination.ts";

test("external media uses HTTPS without changing local QA paths or signed query parameters", () => {
  const base = "http://127.0.0.3:16439";
  assert.equal(mediaUrl("/fixtures/preview.mp4", base), base + "/fixtures/preview.mp4");
  assert.equal(mediaUrl("http://cdn.example/clip?token=a%2Fb%3D", base), "https://cdn.example/clip?token=a%2Fb%3D");
  assert.equal(mediaUrl("//cdn.example/clip", base), "https://cdn.example/clip");
  assert.equal(mediaUrl("blob:" + base + "/sample", base), "blob:" + base + "/sample");
  for (const invalid of ["", "  ", null, "data:text/html,1", "https://u:p@example.com/", "javascript:void(0)"]) {
    assert.equal(mediaUrl(invalid, base), undefined);
  }
});

test("thumbnail, inspector and player share in-flight requests and bounded automatic recovery", async () => {
  const calls = [];
  const refresh = createMediaRefresh(async ids => { calls.push(ids); });
  const cover = refresh("A");
  assert.equal(refresh("A", true), cover);
  await Promise.all([cover, refresh("B"), refresh("A")]);
  assert.deepEqual(calls, [["A", "B"]]);
  assert.equal(await refresh("A"), "skipped");
  assert.equal(await refresh("A", true), "done");
  assert.equal(calls.length, 2);
});

test("retry remains available after timeouts and permission errors", async () => {
  let attempts = 0;
  const refresh = createMediaRefresh(async () => {
    if (++attempts === 1) throw new Error("offline");
    if (attempts === 2) throw { status: 403 };
  });
  assert.equal(await refresh("p"), "failed");
  assert.equal(await refresh("p"), "skipped");
  assert.equal(await refresh("p", true), "denied");
  assert.equal(await refresh("p"), "denied");
  assert.equal(await refresh("p", true), "done");
});

test("media recovery respects the existing 100-ID request limit", async () => {
  const lengths = [];
  const refresh = createMediaRefresh(async ids => { lengths.push(ids.length); });
  await Promise.all(Array.from({ length: 201 }, (_, i) => refresh(String(i))));
  assert.deepEqual(lengths, [100, 100, 1]);
});

test("clip sizes do not change the ledger or upstream video picker defaults", () => {
  assert.equal(DEFAULT_PAGE_SIZE, 10);
  assert.deepEqual(PAGE_SIZES, [10,20,30,50,100]);
  assert.deepEqual(CLIP_PAGE_SIZES, [12,24,48,96]);
});
