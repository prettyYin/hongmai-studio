import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { clipApi } from "@/lib/clipLab";
import {
  computeFileSha256,
  createSemaphore,
  isRetryableUploadError,
  runChunkPool,
  uploadResult,
} from "@/lib/clipProgress";
import { ApiError } from "@/lib/api";
import { useToast } from "@/components/Toast";

const MAX_CONCURRENT_FILES = 2;
const GLOBAL_CHUNK_CONCURRENCY = 4;
const RETRY_DELAYS_MS = [500, 1500, 3000, 5000, 8000];
const PROGRESS_THROTTLE_MS = 150;
const SPEED_WINDOW_MS = 3000;

interface Item {
  file: File;
  state: "pending" | "running" | "error" | "done" | "duplicate" | "cancelled";
  uploaded: number;
  error?: string;
  uploadId?: number;
  existingName?: string | null;
  existingCreator?: string | null;
  existingCreatedAt?: string | null;
}

export interface Batch {
  destination: "benchmark" | "material";
  platformCode?: string;
  id: string;
  product: string;
  spuId: number;
  brandId: number;
  speedBytesPerSec?: number;
  items: Item[];
}

interface Queue {
  batch: Batch | null;
  batches: Batch[];
  failures: Batch[];
  busy: boolean;
  submit: (files: File[], brandId: number, spuId: number, product: string, destination: Batch["destination"], platformCode?: string) => string;
  cancel: (batchId: string, index: number) => void;
  retry: (batch: Batch, index: number) => void;
  dismiss: (id: string) => void;
}

interface SpeedTracker {
  lastRender: number;
  samples: { t: number; bytes: number }[];
}

const Context = createContext<Queue | null>(null);
export function useClipUploads() {
  const queue = useContext(Context);
  if (!queue) throw new Error("找不到上传队列");
  return queue;
}

function waitAbortable(ms: number, signal: AbortSignal): Promise<void> {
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

function cloneBatch(value: Batch): Batch {
  return { ...value, items: value.items.map(item => ({ ...item })) };
}

function batchUploadedBytes(value: Batch): number {
  let sum = 0;
  for (const item of value.items) {
    if (item.state !== "cancelled") sum += item.uploaded;
  }
  return sum;
}

// Keep the multi-batch upload queue mounted across navigation.
export function ClipUploadQueue({ children }: { children: ReactNode }) {
  const [batches, setBatches] = useState<Batch[]>([]);
  const [failures, setFailures] = useState<Batch[]>([]);
  const busy = batches.length > 0;

  const batchesRef = useRef<Batch[]>([]);
  const runningFilesRef = useRef(0);
  const controllersRef = useRef<Map<string, AbortController>>(new Map());
  const chunkSemRef = useRef(createSemaphore(GLOBAL_CHUNK_CONCURRENCY));
  const speedRef = useRef<Map<string, SpeedTracker>>(new Map());
  const mountedRef = useRef(true);
  const { showToast } = useToast();

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      for (const ctrl of controllersRef.current.values()) {
        ctrl.abort();
      }
      controllersRef.current.clear();
      batchesRef.current = [];
    };
  }, []);

  useEffect(() => {
    if (!busy) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [busy]);

  function renderAll() {
    if (!mountedRef.current) return;
    setBatches(batchesRef.current.map(cloneBatch));
  }

  function updateBatchSpeed(target: Batch, force = false) {
    const now = Date.now();
    let tracker = speedRef.current.get(target.id);
    if (!tracker) {
      tracker = { lastRender: 0, samples: [{ t: now, bytes: batchUploadedBytes(target) }] };
      speedRef.current.set(target.id, tracker);
    }
    if (!force && now - tracker.lastRender < PROGRESS_THROTTLE_MS) return false;
    tracker.lastRender = now;
    const currentBytes = batchUploadedBytes(target);
    tracker.samples.push({ t: now, bytes: currentBytes });
    const cutoff = now - SPEED_WINDOW_MS;
    while (tracker.samples.length > 2 && tracker.samples[0].t < cutoff) {
      tracker.samples.shift();
    }
    const first = tracker.samples[0];
    const elapsedMs = now - first.t;
    if (elapsedMs >= 400 && currentBytes >= first.bytes) {
      target.speedBytesPerSec = ((currentBytes - first.bytes) * 1000) / elapsedMs;
    }
    return true;
  }

  function finalizeBatchIfDone(target: Batch) {
    const idx = batchesRef.current.findIndex(b => b.id === target.id);
    if (idx < 0) return;
    if (target.items.some(item => item.state === "pending" || item.state === "running")) return;

    batchesRef.current.splice(idx, 1);
    speedRef.current.delete(target.id);
    target.speedBytesPerSec = undefined;

    const snapshot = cloneBatch(target);
    const result = uploadResult(snapshot.destination, snapshot.items);
    if (result.failed) {
      setFailures(previous => [snapshot, ...previous]);
      const page = snapshot.destination === "material" ? "/clip-lab/library" : "/clip-lab/sources";
      if (window.location.pathname === page) return;
    }
    showToast(result.message, result.type, result.durationMs);
  }

  function pickNextTask(): { target: Batch; index: number } | null {
    // Fairly interleave across active batches by preferring the batch with fewer running files.
    let best: { target: Batch; index: number; runningCount: number } | null = null;
    for (const b of batchesRef.current) {
      const nextIdx = b.items.findIndex(item => item.state === "pending");
      if (nextIdx < 0) continue;
      const runningCount = b.items.filter(item => item.state === "running").length;
      if (!best || runningCount < best.runningCount) {
        best = { target: b, index: nextIdx, runningCount };
      }
    }
    return best ? { target: best.target, index: best.index } : null;
  }

  function pump() {
    while (mountedRef.current && runningFilesRef.current < MAX_CONCURRENT_FILES) {
      const next = pickNextTask();
      if (!next) break;
      const { target, index } = next;
      const item = target.items[index];
      item.state = "running";
      runningFilesRef.current += 1;
      void runItem(target, index);
    }
    renderAll();
  }

  async function runItem(target: Batch, index: number) {
    const item = target.items[index];
    const key = `${target.id}:${index}`;
    const controller = new AbortController();
    controllersRef.current.set(key, controller);
    const isAlive = () => mountedRef.current && batchesRef.current.some(b => b.id === target.id) && !controller.signal.aborted;

    try {
      const contentSha256 = item.uploadId ? undefined : await computeFileSha256(item.file);
      if (!isAlive()) return;

      const upload = item.uploadId
        ? await clipApi.progress(item.uploadId)
        : await clipApi.beginUpload(
            target.brandId,
            target.spuId,
            target.id,
            item.file,
            target.destination,
            target.platformCode,
            contentSha256,
          );
      if (!isAlive()) return;
      item.uploadId = upload.upload_id;

      if (upload.instant_duplicate) {
        item.state = "duplicate";
        item.uploaded = item.file.size;
        item.existingName = upload.existing_name ?? null;
        item.existingCreator = upload.existing_creator_name ?? null;
        item.existingCreatedAt = upload.existing_created_at ?? null;
        updateBatchSpeed(target, true);
        return;
      }

      if (upload.instant_cloned) {
        item.state = "done";
        item.uploaded = item.file.size;
        updateBatchSpeed(target, true);
        return;
      }

      const received = new Set(upload.received);
      const count = Math.ceil(item.file.size / upload.chunk_size);
      const partSize = (n: number) => Math.min(upload.chunk_size, item.file.size - n * upload.chunk_size);
      let completedBytes = [...received].reduce((total, n) => total + partSize(n), 0);
      item.uploaded = completedBytes;
      updateBatchSpeed(target, true);
      renderAll();

      const inFlight = new Map<number, number>();
      const syncItemBytes = (force = false) => {
        if (!isAlive()) return;
        let inFlightTotal = 0;
        for (const loaded of inFlight.values()) inFlightTotal += loaded;
        item.uploaded = Math.min(item.file.size, completedBytes + inFlightTotal);
        if (updateBatchSpeed(target, force)) {
          renderAll();
        }
      };

      const missing: number[] = [];
      for (let n = 0; n < count; n++) {
        if (!received.has(n)) missing.push(n);
      }

      await runChunkPool(
        missing,
        GLOBAL_CHUNK_CONCURRENCY,
        async (n) => {
          const start = n * upload.chunk_size;
          const blob = item.file.slice(start, start + upload.chunk_size);
          for (let attempt = 0; ; attempt++) {
            if (!isAlive()) return;
            await chunkSemRef.current.acquire(controller.signal);
            inFlight.set(n, 0);
            let retryDelay: number | null = null;
            try {
              await clipApi.uploadPart(
                upload.upload_id,
                n,
                blob,
                (loaded) => {
                  inFlight.set(n, loaded);
                  syncItemBytes();
                },
                controller.signal,
              );
              inFlight.delete(n);
              completedBytes += partSize(n);
              syncItemBytes(true);
              return;
            } catch (err) {
              inFlight.delete(n);
              syncItemBytes();
              if (!isAlive()) return;
              if (attempt < RETRY_DELAYS_MS.length && isRetryableUploadError(err)) {
                const isRateLimited = err instanceof ApiError && err.status === 429;
                retryDelay = RETRY_DELAYS_MS[attempt] + (isRateLimited ? Math.floor(Math.random() * 400) : 0);
              } else {
                throw err;
              }
            } finally {
              chunkSemRef.current.release();
            }
            if (retryDelay !== null) {
              await waitAbortable(retryDelay, controller.signal);
            }
          }
        },
        () => !isAlive(),
      );

      if (!isAlive()) return;
      const result = await clipApi.complete(upload.upload_id);
      if (!isAlive()) return;
      item.uploaded = item.file.size;
      item.state = result.duplicate ? "duplicate" : "done";
      if (result.duplicate) {
        item.existingName = result.existing_name ?? null;
        item.existingCreator = result.existing_creator_name ?? null;
        item.existingCreatedAt = result.existing_created_at ?? null;
      }
      updateBatchSpeed(target, true);
    } catch (error) {
      if (!isAlive()) return;
      if (error instanceof ApiError && [404, 410].includes(error.status)) item.uploadId = undefined;
      item.error = error instanceof Error ? error.message : "上传失败";
      item.state = "error";
    } finally {
      if (controllersRef.current.get(key) === controller) {
        controllersRef.current.delete(key);
      }
      runningFilesRef.current = Math.max(0, runningFilesRef.current - 1);
      if (mountedRef.current) {
        finalizeBatchIfDone(target);
        pump();
      }
    }
  }

  function submit(
    files: File[],
    brandId: number,
    spuId: number,
    product: string,
    destination: Batch["destination"],
    platformCode?: string,
  ) {
    const value: Batch = {
      // HTTP on a LAN address lacks randomUUID, but still supports getRandomValues.
      id: crypto.randomUUID?.() ?? crypto.getRandomValues(new Uint32Array(4)).join("-"),
      brandId,
      spuId,
      product,
      destination,
      platformCode,
      items: files.map(file => ({ file, uploaded: 0, state: "pending" })),
    };
    batchesRef.current.push(value);
    pump();
    return value.id;
  }

  function cancel(batchId: string, index: number) {
    const target = batchesRef.current.find(b => b.id === batchId);
    if (!target || target.items[index]?.state !== "pending") return;
    target.items[index].state = "cancelled";
    finalizeBatchIfDone(target);
    renderAll();
  }

  function retry(value: Batch, index: number) {
    const existing = batchesRef.current.find(b => b.id === value.id);
    if (existing) {
      if (existing.items[index]?.state !== "error") return;
      Object.assign(existing.items[index], { state: "pending", error: undefined });
      pump();
      return;
    }
    if (value.items[index]?.state !== "error") return;
    dismiss(value.id);
    const items = value.items.map(item => ({ ...item }));
    items[index] = { ...items[index], state: "pending", error: undefined };
    batchesRef.current.push({ ...value, items, speedBytesPerSec: undefined });
    pump();
  }

  function dismiss(id: string) {
    setFailures(previous => previous.filter(item => item.id !== id));
  }

  return (
    <Context.Provider
      value={{
        batch: batches[0] ?? null,
        batches,
        failures,
        busy,
        submit,
        cancel,
        retry,
        dismiss,
      }}
    >
      {children}
    </Context.Provider>
  );
}
