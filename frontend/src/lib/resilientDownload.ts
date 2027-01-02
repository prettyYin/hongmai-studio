export interface DownloadItem {
  id: number;
  url: string;
  filename: string;
  size_bytes: number;
}

export type BatchDownloadStatus = "downloading" | "retrying" | "done" | "cancelled" | "error";

export interface BatchDownloadProgress {
  status: BatchDownloadStatus;
  totalFiles: number;
  completedFiles: number;
  currentIndex: number;
  currentFilename: string;
  fileLoaded: number;
  fileTotal: number;
  totalLoaded: number;
  totalBytes: number;
  speedBps: number;
  retryAttempt: number;
  maxRetries: number;
  errorMessage?: string;
}

interface WritableStreamLike {
  write: (data: Uint8Array) => Promise<void>;
  close: () => Promise<void>;
  abort: () => Promise<void>;
}

interface FileHandleLike {
  createWritable: () => Promise<WritableStreamLike>;
}

export interface DirectoryHandleLike {
  getFileHandle: (name: string, options?: { create?: boolean }) => Promise<FileHandleLike>;
}

type DirectoryPickerFn = (options?: {
  id?: string;
  mode?: "read" | "readwrite";
}) => Promise<DirectoryHandleLike>;

const CHUNK_SIZE = 2 * 1024 * 1024; // 2 MB per Range chunk
const CHUNK_TIMEOUT_MS = 60_000;
const RETRY_BACKOFF_MS = [2000, 3000, 5000, 6000, 8000, 10000, 10000, 10000];

export function supportsDirectoryDownload(): boolean {
  if (typeof window === "undefined" || !window.isSecureContext) return false;
  return typeof (window as unknown as { showDirectoryPicker?: unknown }).showDirectoryPicker === "function";
}

export async function pickDownloadDirectory(): Promise<
  { handle: DirectoryHandleLike } | { cancelled: true } | { unsupported: true }
> {
  if (!supportsDirectoryDownload()) return { unsupported: true };
  const picker = (window as unknown as { showDirectoryPicker: DirectoryPickerFn }).showDirectoryPicker;
  try {
    const handle = await picker({ id: "hongmai-clip-outputs", mode: "readwrite" });
    return { handle };
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      return { cancelled: true };
    }
    return { unsupported: true };
  }
}

export function sanitizeFilename(name: string): string {
  const cleaned = name.replace(/[<>:"/\\|?*\x00-\x1f]/g, "_").replace(/[. ]+$/g, "").trim();
  return cleaned || "output.mp4";
}

function parseContentRangeTotal(header: string | null): number | null {
  if (!header) return null;
  const match = header.match(/\/(\d+)$/);
  return match ? Number(match[1]) : null;
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === "AbortError";
}

class FatalDownloadError extends Error {}

function formatHttpError(status: number): string {
  if (status === 401 || status === 403) return "下载权限不足或已过期，请刷新后重试";
  if (status === 404) return "下载链接已失效或成片不存在，请重新发起下载";
  return `服务器响应异常 (${status})`;
}

async function fetchRangeChunk(
  url: string,
  offset: number,
  end: number,
  outerSignal: AbortSignal,
): Promise<{ data: Uint8Array; total: number | null; status: number }> {
  const chunkCtrl = new AbortController();
  let timedOut = false;
  const onOuterAbort = () => chunkCtrl.abort();
  if (outerSignal.aborted) throw new DOMException("Aborted", "AbortError");
  outerSignal.addEventListener("abort", onOuterAbort, { once: true });
  const timeoutId = window.setTimeout(() => {
    timedOut = true;
    chunkCtrl.abort();
  }, CHUNK_TIMEOUT_MS);

  try {
    const res = await fetch(url, {
      method: "GET",
      credentials: "same-origin",
      headers: { Range: `bytes=${offset}-${end}` },
      signal: chunkCtrl.signal,
    });
    if (res.status === 401 || res.status === 403 || res.status === 404) {
      throw new FatalDownloadError(formatHttpError(res.status));
    }
    if (res.status !== 206 && !(offset === 0 && res.status === 200)) {
      throw new Error(formatHttpError(res.status));
    }
    const contentRangeTotal = parseContentRangeTotal(res.headers.get("content-range"));
    const contentLength = res.headers.get("content-length");
    const total =
      contentRangeTotal ??
      (res.status === 200 && contentLength ? Number(contentLength) : null);
    const buf = new Uint8Array(await res.arrayBuffer());
    return { data: buf, total, status: res.status };
  } catch (err) {
    if (outerSignal.aborted) throw new DOMException("Aborted", "AbortError");
    if (timedOut) throw new Error("单分片下载超时");
    throw err;
  } finally {
    window.clearTimeout(timeoutId);
    outerSignal.removeEventListener("abort", onOuterAbort);
  }
}

export async function runResilientBatchDownload(
  dirHandle: DirectoryHandleLike,
  items: DownloadItem[],
  options: {
    onProgress: (progress: BatchDownloadProgress) => void;
    signal: AbortSignal;
  },
): Promise<{ completed: number; cancelled: boolean }> {
  const { onProgress, signal } = options;
  const maxRetries = RETRY_BACKOFF_MS.length;
  const totalBytes = items.reduce((sum, item) => sum + Math.max(0, item.size_bytes || 0), 0);
  let completedBytes = 0;
  let completedFiles = 0;
  let smoothedSpeed = 0;

  const emit = (patch: Partial<BatchDownloadProgress> & Pick<BatchDownloadProgress, "status" | "currentIndex" | "currentFilename" | "fileLoaded" | "fileTotal" | "retryAttempt">) => {
    onProgress({
      totalFiles: items.length,
      completedFiles,
      totalLoaded: completedBytes + patch.fileLoaded,
      totalBytes: Math.max(totalBytes, completedBytes + patch.fileTotal),
      speedBps: smoothedSpeed,
      maxRetries,
      ...patch,
    });
  };

  for (let i = 0; i < items.length; i++) {
    const item = items[i];
    const safeName = sanitizeFilename(item.filename);
    let fileTotal = Math.max(0, item.size_bytes || 0);
    let offset = 0;
    let writable: WritableStreamLike | null = null;

    try {
      const fileHandle = await dirHandle.getFileHandle(safeName, { create: true });
      writable = await fileHandle.createWritable();

      emit({
        status: "downloading",
        currentIndex: i,
        currentFilename: safeName,
        fileLoaded: 0,
        fileTotal,
        retryAttempt: 0,
      });

      while (true) {
        if (signal.aborted) throw new DOMException("Aborted", "AbortError");
        if (fileTotal > 0 && offset >= fileTotal) break;

        const end = fileTotal > 0 ? Math.min(offset + CHUNK_SIZE - 1, fileTotal - 1) : offset + CHUNK_SIZE - 1;
        let chunkResult: { data: Uint8Array; total: number | null; status: number } | null = null;
        let lastError: unknown;

        for (let attempt = 0; attempt <= maxRetries; attempt++) {
          if (signal.aborted) throw new DOMException("Aborted", "AbortError");
          if (attempt > 0) {
            emit({
              status: "retrying",
              currentIndex: i,
              currentFilename: safeName,
              fileLoaded: offset,
              fileTotal,
              retryAttempt: attempt,
            });
            await sleep(RETRY_BACKOFF_MS[attempt - 1], signal);
          }

          const t0 = performance.now();
          try {
            chunkResult = await fetchRangeChunk(item.url, offset, end, signal);
            const elapsedSec = Math.max(0.05, (performance.now() - t0) / 1000);
            const instSpeed = chunkResult.data.byteLength / elapsedSec;
            smoothedSpeed = smoothedSpeed > 0 ? smoothedSpeed * 0.65 + instSpeed * 0.35 : instSpeed;
            break;
          } catch (err) {
            if (isAbortError(err)) throw err;
            if (err instanceof FatalDownloadError) throw err;
            lastError = err;
          }
        }

        if (!chunkResult) {
          const msg = lastError instanceof Error ? lastError.message : "网络连接多次中断";
          throw new Error(`「${safeName}」下载失败：${msg}`);
        }

        if (chunkResult.total && chunkResult.total > 0) {
          fileTotal = chunkResult.total;
        }
        if (chunkResult.data.byteLength === 0) {
          if (fileTotal > 0 && offset < fileTotal) {
            throw new Error(`「${safeName}」下载提前结束`);
          }
          break;
        }

        await writable.write(chunkResult.data);
        offset += chunkResult.data.byteLength;

        emit({
          status: "downloading",
          currentIndex: i,
          currentFilename: safeName,
          fileLoaded: offset,
          fileTotal,
          retryAttempt: 0,
        });

        if (chunkResult.status === 200) {
          fileTotal = offset;
          break;
        }
      }

      await writable.close();
      writable = null;
      completedBytes += Math.max(offset, fileTotal);
      completedFiles += 1;
    } catch (err) {
      if (writable) {
        await writable.abort().catch(() => {});
      }
      if (isAbortError(err) || signal.aborted) {
        emit({
          status: "cancelled",
          currentIndex: i,
          currentFilename: safeName,
          fileLoaded: offset,
          fileTotal,
          retryAttempt: 0,
        });
        return { completed: completedFiles, cancelled: true };
      }
      const message = err instanceof Error ? err.message : "批量下载失败";
      emit({
        status: "error",
        currentIndex: i,
        currentFilename: safeName,
        fileLoaded: offset,
        fileTotal,
        retryAttempt: 0,
        errorMessage: message,
      });
      throw err;
    }
  }

  emit({
    status: "done",
    currentIndex: Math.max(0, items.length - 1),
    currentFilename: sanitizeFilename(items[items.length - 1]?.filename || ""),
    fileLoaded: 0,
    fileTotal: 0,
    retryAttempt: 0,
  });
  return { completed: completedFiles, cancelled: false };
}
