// Milestones emitted by clip_script.analyze and clip_clean.process. The time
// between milestones varies by clip and must not drive an estimated timer.
export const scriptSteps = ["提取人声", "生成口播稿", "校对口播稿"];
export const cleanSteps = ["准备视频", "去字幕", "保存视频"];

export function scriptStep(progress: number) {
  return progress < 30 ? 0 : progress < 60 ? 1 : 2;
}

export function cleanStep(progress: number) {
  return progress >= 78 ? 2 : progress >= 5 ? 1 : 0;
}

type ImportState = { stage: string; status: string };

export function importActive(row: ImportState) {
  return row.status === "queued" || row.status === "processing" || (row.stage === "analysis" && row.status === "ready");
}

export function importProgress(rows: ImportState[]) {
  return {
    active: rows.filter(importActive).length,
    completed: rows.filter(row => row.stage === "catalog" && row.status === "ready").length,
    failed: rows.filter(row => row.status === "failed" || row.status === "partial" || row.status === "cancelled").length,
  };
}

interface OutputProgress {
  total: number;
  completed: number;
  failed: number;
  cancelled: number;
  paused: number;
  pending: number;
}

// Count all outputs before applying table filters or pagination.
export function outputProgress(items: { batch: string; status: string; paused?: boolean }[]) {
  const batches = new Map<string, OutputProgress>();
  for (const item of items) {
    const counts = batches.get(item.batch) ?? { total: 0, completed: 0, failed: 0, cancelled: 0, paused: 0, pending: 0 };
    counts.total++;
    if (item.status === "ready") counts.completed++;
    else if (item.status === "failed") counts.failed++;
    else if (item.status === "cancelled") counts.cancelled++;
    else if (item.paused) counts.paused++;
    else counts.pending++;
    batches.set(item.batch, counts);
  }
  return batches;
}

export function outputBanner(counts?: OutputProgress) {
  if (!counts || !(counts.pending || counts.failed || counts.paused)) return "";
  const { completed, total, failed, paused, pending, cancelled } = counts;
  const parts: string[] = [];
  if (pending || paused) parts.push(`本批已生成 ${completed} / ${total} 条`);
  else if (completed) parts.push(`已生成 ${completed} 条`);
  if (paused) parts.push(`存储空间不足，${paused} 条已暂停`);
  if (failed) parts.push(`${failed} 条生成失败`);
  if (cancelled) parts.push(`${cancelled} 条已取消`);
  return parts.join(" · ");
}

export function uploadPercent(items: { file: { size: number }; uploaded: number; state: string }[]) {
  let total = 0;
  let uploaded = 0;
  let complete = true;
  for (const item of items) {
    if (item.state === "cancelled") continue;
    total += item.file.size;
    uploaded += item.uploaded;
    if (item.state !== "done" && item.state !== "duplicate") complete = false;
  }
  if (!total) return 0;
  // Reserve 100% for the server's final confirmation.
  return complete ? 100 : Math.min(99, Math.floor(uploaded * 100 / total));
}

type UploadResultItem = {
  state: string;
  file?: { name: string };
  existingName?: string | null;
  existingCreator?: string | null;
};

function duplicateLine(item: UploadResultItem): string {
  const uploaded = item.file?.name || "";
  const existing = item.existingName || uploaded || "已有视频";
  const who = item.existingCreator ? `（${item.existingCreator}上传）` : "";
  if (uploaded && item.existingName && uploaded !== item.existingName) {
    return `《${uploaded}》→ 与已上传《${existing}》${who}内容一致`;
  }
  return `《${existing}》${who}已存在`;
}

export function uploadResult(destination: "benchmark" | "material", items: UploadResultItem[]) {
  const added = items.filter(item => item.state === "done").length;
  const dupItems = items.filter(item => item.state === "duplicate");
  const duplicates = dupItems.length;
  const failed = items.filter(item => item.state === "error").length;

  if (duplicates === 1 && !added && !failed) {
    const item = dupItems[0];
    const uploaded = item.file?.name || "";
    const existing = item.existingName || uploaded || "已有视频";
    const who = item.existingCreator ? `（${item.existingCreator}上传）` : "";
    const message = uploaded && item.existingName && uploaded !== item.existingName
      ? `《${uploaded}》与已上传《${existing}》${who}内容一致，已跳过`
      : `《${existing}》${who}已存在，无需重复导入`;
    return { message, type: "warning", failed, durationMs: 8000 } as const;
  }

  const parts: string[] = [];
  if (added) {
    if (destination === "material") parts.push(`已上传 ${added} 条视频`);
    else parts.push(`已导入 ${added} 条` + (duplicates || failed ? "" : "原片"));
  }
  if (duplicates) {
    parts.push(added || failed ? `跳过 ${duplicates} 条重复视频` : `跳过 ${duplicates} 条重复视频，无需重复导入`);
  }
  if (failed) parts.push(`${failed} 条上传失败`);
  if (destination === "material" && added && !failed) parts.push("正在处理");

  let message = parts.join("，") || "已取消上传";
  if (duplicates > 0) {
    const detailLines = dupItems.slice(0, 3).map(item => `• ${duplicateLine(item)}`);
    if (duplicates > 3) detailLines.push(`• …等共 ${duplicates} 条重复`);
    message = `${message}\n${detailLines.join("\n")}`;
  }
  const type = failed || duplicates ? "warning" : added ? "success" : "info";
  const durationMs = duplicates ? 8000 : undefined;
  return { message, type, failed, durationMs } as const;
}

export function formatUploadSpeed(bytesPerSec: number): string {
  if (!Number.isFinite(bytesPerSec) || bytesPerSec <= 0) return "";
  if (bytesPerSec < 1024) return `${Math.round(bytesPerSec)} B/s`;
  if (bytesPerSec < 1024 ** 2) return `${Math.round(bytesPerSec / 1024)} KB/s`;
  return `${(bytesPerSec / 1024 ** 2).toFixed(1)} MB/s`;
}

export function isRetryableUploadError(error: unknown): boolean {
  if (error instanceof DOMException && error.name === "AbortError") return false;
  if (error && typeof error === "object" && "status" in error && typeof (error as { status: unknown }).status === "number") {
    const status = (error as { status: number }).status;
    return status === 408 || status === 429 || status >= 500;
  }
  return true;
}

export async function runChunkPool(
  indices: number[],
  concurrency: number,
  worker: (index: number) => Promise<void>,
  isCancelled?: () => boolean,
): Promise<void> {
  if (!indices.length) return;
  const limit = Math.max(1, Math.min(concurrency, indices.length));
  let cursor = 0;
  let firstError: unknown;
  let failed = false;

  async function runOne() {
    while (true) {
      if (failed || isCancelled?.()) return;
      const pos = cursor++;
      if (pos >= indices.length) return;
      try {
        await worker(indices[pos]);
      } catch (err) {
        if (!failed) {
          failed = true;
          firstError = err;
        }
        return;
      }
    }
  }

  await Promise.all(Array.from({ length: limit }, () => runOne()));
  if (failed) throw firstError;
}

export interface AsyncSemaphore {
  acquire: (signal?: AbortSignal) => Promise<void>;
  release: () => void;
}

export function createSemaphore(limit: number): AsyncSemaphore {
  const max = Math.max(1, limit);
  let active = 0;
  const waiters: Array<() => void> = [];

  return {
    acquire(signal?: AbortSignal) {
      if (signal?.aborted) {
        return Promise.reject(new DOMException("Aborted", "AbortError"));
      }
      if (active < max) {
        active += 1;
        return Promise.resolve();
      }
      return new Promise<void>((resolve, reject) => {
        const onWake = () => {
          signal?.removeEventListener("abort", onAbort);
          resolve();
        };
        const onAbort = () => {
          const idx = waiters.indexOf(onWake);
          if (idx >= 0) waiters.splice(idx, 1);
          reject(new DOMException("Aborted", "AbortError"));
        };
        waiters.push(onWake);
        signal?.addEventListener("abort", onAbort, { once: true });
      });
    },
    release() {
      const next = waiters.shift();
      if (next) {
        next();
      } else {
        active = Math.max(0, active - 1);
      }
    },
  };
}

const MAX_PRECHECK_HASH_BYTES = 512 * 1024 * 1024;

/** Compute SHA-256 on HTTPS/secure contexts for instant duplicate skipping; degrades cleanly on HTTP. */
export async function computeFileSha256(file: File): Promise<string | undefined> {
  if (
    typeof window === "undefined" ||
    !window.isSecureContext ||
    !window.crypto?.subtle ||
    file.size <= 0 ||
    file.size > MAX_PRECHECK_HASH_BYTES
  ) {
    return undefined;
  }
  try {
    const buf = await file.arrayBuffer();
    const digest = await window.crypto.subtle.digest("SHA-256", buf);
    const bytes = new Uint8Array(digest);
    let hex = "";
    for (let i = 0; i < bytes.length; i++) {
      hex += bytes[i].toString(16).padStart(2, "0");
    }
    return hex;
  } catch {
    return undefined;
  }
}
