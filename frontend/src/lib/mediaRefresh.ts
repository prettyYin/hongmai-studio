export type RefreshResult = "done" | "denied" | "failed" | "skipped";
export type RefreshMedia = (photoId: string, manual?: boolean) => Promise<RefreshResult>;

// Same-origin media can use HTTP on local deployments. External assets must use HTTPS.
export function mediaUrl(value: string | null | undefined, origin: string): string | undefined {
  if (!value?.trim()) return;
  try {
    const url = new URL(value, origin);
    if (url.username || url.password) return;
    if (url.protocol === "http:" && url.origin !== origin) url.protocol = "https:";
    if (url.protocol === "https:" || url.protocol === "blob:" || url.origin === origin) return url.href;
  } catch { /* An invalid upstream address uses the normal fallback. */ }
}

// One automatic refresh per material per visit. Explicit retry always remains available.
// List hydration, inspector, hover and player all share the same request.
export function createMediaRefresh(load: (ids: string[]) => Promise<void>): RefreshMedia {
  const attempted = new Map<string, RefreshResult>();
  const pending = new Map<string, Promise<RefreshResult>>();
  const queue = new Map<string, (status: RefreshResult) => void>();
  async function flush() {
    const batch = Array.from(queue).slice(0, 100);
    for (const [id] of batch) queue.delete(id);
    if (queue.size) queueMicrotask(flush);
    let result: RefreshResult = "done";
    try {
      await load(batch.map(([id]) => id));
    } catch (err) {
      const status = (err as { status?: number } | null)?.status;
      result = status === 401 || status === 403 ? "denied" : "failed";
    }
    for (const [id, resolve] of batch) {
      attempted.set(id, result);
      pending.delete(id);
      resolve(result);
    }
  }
  return (id, manual = false) => {
    const existing = pending.get(id);
    if (existing) return existing;
    if (!id) return Promise.resolve("skipped");
    if (!manual && attempted.has(id)) {
      return Promise.resolve(attempted.get(id) === "denied" ? "denied" : "skipped");
    }
    const promise = new Promise<RefreshResult>(resolve => {
      if (!queue.size) queueMicrotask(flush);
      queue.set(id, resolve);
    });
    pending.set(id, promise);
    return promise;
  };
}
