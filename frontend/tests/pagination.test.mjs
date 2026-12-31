import assert from "node:assert/strict";
import test from "node:test";
import { DEFAULT_PAGE_SIZE, PAGE_SIZES, pageCount, videoLibraryPage } from "../src/lib/pagination.ts";

test("page sizes and page counts are consistent at boundaries", () => {
  assert.equal(DEFAULT_PAGE_SIZE, 10);
  assert.deepEqual(PAGE_SIZES, [10, 20, 30, 50, 100]);
  for (const size of PAGE_SIZES) {
    assert.equal(pageCount(0, size), 1);
    assert.equal(pageCount(size, size), 1);
    assert.equal(pageCount(size + 1, size), 2);
  }
});

function library(total) {
  const requests = [];
  const videos = Array.from({ length: total }, (_, i) => i + 1);
  const load = async (page, size) => {
    requests.push([page, size]);
    return { items: videos.slice((page - 1) * size, page * size), total };
  };
  return { requests, load, videos };
}

test("video library forwards every supported size under the upstream limit", async () => {
  for (const size of [10, 20, 30, 50]) {
    const { requests, load } = library(170);
    const page = await videoLibraryPage(2, size, load);
    assert.deepEqual(requests, [[2, size]]);
    assert.equal(page.items[0], size + 1);
  }
});

test("100 videos per page uses consecutive API pages and skips an unnecessary final request", async () => {
  for (const total of [0, 50, 107, 150, 199, 200, 201]) {
    const { requests, load, videos } = library(total);
    const displayed = [];
    for (let page = 1; page <= pageCount(total, 100); page++) {
      const result = await videoLibraryPage(page, 100, load);
      assert.equal(result.total, total);
      displayed.push(...result.items);
    }
    assert.deepEqual(displayed, videos);
    assert.deepEqual(requests, Array.from({ length: pageCount(total, 50) }, (_, i) => [i + 1, 50]));
  }
});

test("a failed second request never reports half a page as complete", async () => {
  const { load } = library(100);
  await assert.rejects(videoLibraryPage(1, 100, async (page, size) => {
    if (page === 2) throw new Error("second request failed");
    return load(page, size);
  }), /second request failed/);
});
