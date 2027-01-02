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

const CHUNK_SIZE = 4 * 1024 * 1024; // 4 MB Range windows (streamed immediately as bytes arrive)
const CONNECT_TIMEOUT_MS = 15_000; // 15s waiting for HTTP headers
const IDLE_STALL_MS = 12_000; // 12s with zero incoming bytes -> cut dead socket & resume
const RETRY_BACKOFF_MS = [1500, 2500, 4000, 5000, 6000, 8000, 8000, 10000, 10000, 10000, 10000, 10000];
const PROGRESS_THROTTLE_MS = 150;
const SPEED_WINDOW_MS = 2_000;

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

async function streamRangeChunk(
  url: string,
  offset: number,
  end: number,
  outerSignal: AbortSignal,
  onChunk: (data: Uint8Array, total: number | null) => Promise<void>,
): Promise<{ bytesWritten: number; total: number | null; status: number }> {
  const chunkCtrl = new AbortController();
  let connectTimedOut = false;
  let stalled = false;
  let bytesWritten = 0;
  let total: number | null = null;
  let status = 0;
  let reader: ReadableStreamDefaultReader<Uint8Array> | null = null;

  const onOuterAbort = () => chunkCtrl.abort();
  if (outerSignal.aborted) throw new DOMException("Aborted", "AbortError");
  outerSignal.addEventListener("abort", onOuterAbort, { once: true });

  let timerId = window.setTimeout(() => {
    connectTimedOut = true;
    chunkCtrl.abort();
  }, CONNECT_TIMEOUT_MS);

  const resetIdleTimer = () => {
    window.clearTimeout(timerId);
    timerId = window.setTimeout(() => {
      stalled = true;
      chunkCtrl.abort();
    }, IDLE_STALL_MS);
  };

  try {
    const res = await fetch(url, {
      method: "GET",
      credentials: "same-origin",
      headers: { Range: `bytes=${offset}-${end}` },
      signal: chunkCtrl.signal,
    });
    window.clearTimeout(timerId);
    status = res.status;

    if (res.status === 401 || res.status === 403 || res.status === 404) {
      throw new FatalDownloadError(formatHttpError(res.status));
    }
    if (res.status !== 206 && !(offset === 0 && res.status === 200)) {
      throw new Error(formatHttpError(res.status));
    }

    const contentRangeTotal = parseContentRangeTotal(res.headers.get("content-range"));
    const contentLength = res.headers.get("content-length");
    total =
      contentRangeTotal ??
      (res.status === 200 && contentLength ? Number(contentLength) : null);

    if (res.body && typeof res.body.getReader === "function") {
      reader = res.body.getReader();
      while (true) {
        resetIdleTimer();
        const { done, value } = await reader.read();
        window.clearTimeout(timerId);
        if (done) break;
        if (value && value.byteLength > 0) {
          await onChunk(value, total);
          bytesWritten += value.byteLength;
        }
      }
      reader = null;
    } else {
      resetIdleTimer();
      const buf = new Uint8Array(await res.arrayBuffer());
      window.clearTimeout(timerId);
      if (buf.byteLength > 0) {
        await onChunk(buf, total);
        bytesWritten += buf.byteLength;
      }
    }

    return { bytesWritten, total, status };
  } catch (err) {
    if (reader) {
      await reader.cancel().catch(() => {});
      reader = null;
    }
    if (outerSignal.aborted) throw new DOMException("Aborted", "AbortError");
    if (err instanceof FatalDownloadError) throw err;
    if (connectTimedOut) {
      const wrapped = new Error("连接响应超时");
      (wrapped as { bytesWritten?: number }).bytesWritten = bytesWritten;
      throw wrapped;
    }
    if (stalled) {
      const wrapped = new Error("超过 12 秒未收到新数据");
      (wrapped as { bytesWritten?: number }).bytesWritten = bytesWritten;
      throw wrapped;
    }
    const wrapped = err instanceof Error ? err : new Error("网络传输中断");
    (wrapped as { bytesWritten?: number }).bytesWritten = bytesWritten;
    throw wrapped;
  } finally {
    window.clearTimeout(timerId);
    outerSignal.removeEventListener("abort", onOuterAbort);
  }
}

export async function runResilientBatchDownload(
  dirHandle: DirectoryHandleLike,
  items: DownloadItem[],
  options: {
    onProgress: (progress: BatchDownloadProgress) => void;
    signal: AbortSignal;
    startIndex?: number;
    initialCompletedBytes?: number;
  },
): Promise<{ completed: number; cancelled: boolean }> {
  const { onProgress, signal } = options;
  const startIndex = Math.max(0, Math.min(items.length, options.startIndex ?? 0));
  const maxRetries = RETRY_BACKOFF_MS.length;
  const totalBytes = items.reduce((sum, item) => sum + Math.max(0, item.size_bytes || 0), 0);
  let completedBytes = Math.max(0, options.initialCompletedBytes ?? 0);
  let completedFiles = startIndex;

  const speedSamples: { t: number; bytes: number }[] = [];
  let lastEmitTs = 0;

  const computeSpeedBps = (now: number): number => {
    const cutoff = now - SPEED_WINDOW_MS;
    while (speedSamples.length > 0 && speedSamples[0].t < cutoff) {
      speedSamples.shift();
    }
    if (speedSamples.length === 0) return 0;
    const sum = speedSamples.reduce((acc, s) => acc + s.bytes, 0);
    const spanSec = Math.max(0.25, (now - speedSamples[0].t) / 1000);
    return sum / spanSec;
  };

  const emit = (
    patch: Partial<BatchDownloadProgress> &
      Pick<
        BatchDownloadProgress,
        "status" | "currentIndex" | "currentFilename" | "fileLoaded" | "fileTotal" | "retryAttempt"
      >,
    force = false,
  ) => {
    const now = performance.now();
    if (!force && now - lastEmitTs < PROGRESS_THROTTLE_MS) return;
    lastEmitTs = now;
    onProgress({
      totalFiles: items.length,
      completedFiles,
      totalLoaded: completedBytes + patch.fileLoaded,
      totalBytes: Math.max(totalBytes, completedBytes + patch.fileTotal),
      speedBps: patch.status === "downloading" ? computeSpeedBps(now) : 0,
      maxRetries,
      ...patch,
    });
  };

  for (let i = startIndex; i < items.length; i++) {
    const item = items[i];
    const safeName = sanitizeFilename(item.filename);
    let fileTotal = Math.max(0, item.size_bytes || 0);
    let offset = 0;
    let consecutiveStalls = 0;
    let writable: WritableStreamLike | null = null;

    try {
      const fileHandle = await dirHandle.getFileHandle(safeName, { create: true });
      writable = await fileHandle.createWritable();

      emit(
        {
          status: "downloading",
          currentIndex: i,
          currentFilename: safeName,
          fileLoaded: 0,
          fileTotal,
          retryAttempt: 0,
        },
        true,
      );

      while (true) {
        if (signal.aborted) throw new DOMException("Aborted", "AbortError");
        if (fileTotal > 0 && offset >= fileTotal) break;

        const end = fileTotal > 0 ? Math.min(offset + CHUNK_SIZE - 1, fileTotal - 1) : offset + CHUNK_SIZE - 1;
        let finishedFull200 = false;
        let receivedZero = false;

        try {
          const result = await streamRangeChunk(
            item.url,
            offset,
            end,
            signal,
            async (data, total) => {
              if (!writable) throw new Error("文件写入流已关闭");
              await writable.write(data);
              offset += data.byteLength;
              if (total && total > 0) fileTotal = total;
              speedSamples.push({ t: performance.now(), bytes: data.byteLength });
              emit({
                status: "downloading",
                currentIndex: i,
                currentFilename: safeName,
                fileLoaded: offset,
                fileTotal,
                retryAttempt: 0,
              });
            },
          );

          if (result.total && result.total > 0) {
            fileTotal = result.total;
          }
          if (result.bytesWritten > 0) {
            consecutiveStalls = 0;
          } else {
            receivedZero = true;
          }
          if (result.status === 200) {
            fileTotal = offset;
            finishedFull200 = true;
          }
        } catch (err) {
          if (isAbortError(err) || signal.aborted) throw err;
          if (err instanceof FatalDownloadError) throw err;

          const writtenBeforeError =
            typeof (err as { bytesWritten?: unknown })?.bytesWritten === "number"
              ? ((err as { bytesWritten: number }).bytesWritten)
              : 0;

          // If any bytes were written before disconnect, progress moved forward:
          // reset backoff to the first short retry and resume from exact `offset`.
          if (writtenBeforeError > 0) {
            consecutiveStalls = 1;
          } else {
            consecutiveStalls += 1;
          }

          if (consecutiveStalls > maxRetries) {
            const msg = err instanceof Error ? err.message : "网络连接多次中断";
            throw new Error(`「${safeName}」下载失败：${msg}`);
          }

          speedSamples.length = 0;
          emit(
            {
              status: "retrying",
              currentIndex: i,
              currentFilename: safeName,
              fileLoaded: offset,
              fileTotal,
              retryAttempt: consecutiveStalls,
            },
            true,
          );
          await sleep(RETRY_BACKOFF_MS[consecutiveStalls - 1], signal);
          continue;
        }

        if (finishedFull200) break;
        if (receivedZero) {
          if (fileTotal > 0 && offset < fileTotal) {
            throw new Error(`「${safeName}」下载提前结束`);
          }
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
        emit(
          {
            status: "cancelled",
            currentIndex: i,
            currentFilename: safeName,
            fileLoaded: offset,
            fileTotal,
            retryAttempt: 0,
          },
          true,
        );
        return { completed: completedFiles, cancelled: true };
      }
      const message = err instanceof Error ? err.message : "批量下载失败";
      emit(
        {
          status: "error",
          currentIndex: i,
          currentFilename: safeName,
          fileLoaded: offset,
          fileTotal,
          retryAttempt: 0,
          errorMessage: message,
        },
        true,
      );
      throw err;
    }
  }

  emit(
    {
      status: "done",
      currentIndex: Math.max(0, items.length - 1),
      currentFilename: sanitizeFilename(items[items.length - 1]?.filename || ""),
      fileLoaded: 0,
      fileTotal: 0,
      retryAttempt: 0,
    },
    true,
  );
  return { completed: completedFiles, cancelled: false };
}
