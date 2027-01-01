import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { clipApi } from "@/lib/clipLab";
import { isRetryableUploadError, runChunkPool, uploadResult } from "@/lib/clipProgress";
import { ApiError } from "@/lib/api";
import { useToast } from "@/components/Toast";

const UPLOAD_CONCURRENCY = 3;
const RETRY_DELAYS_MS = [500, 1500, 3000];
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
  failures: Batch[];
  busy: boolean;
  submit: (files: File[], brandId: number, spuId: number, product: string, destination: Batch["destination"], platformCode?: string) => string;
  cancel: (index: number) => void;
  retry: (batch: Batch, index: number) => void;
  dismiss: (id: string) => void;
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

// Keep the queue mounted across navigation to the frame review page.
export function ClipUploadQueue({ children }: { children: ReactNode }) {
  const [batch, setBatch] = useState<Batch | null>(null);
  const [failures, setFailures] = useState<Batch[]>([]);
  const busy = !!batch;
  const active = useRef<Batch | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const { showToast } = useToast();

  useEffect(() => () => {
    active.current = null;
    abortRef.current?.abort();
    abortRef.current = null;
  }, []);

  useEffect(() => {
    if (!busy) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [busy]);

  function render(value: Batch) {
    setBatch({ ...value, items: value.items.map(item => ({ ...item })) });
  }

  async function process(value: Batch) {
    if (active.current) return;
    active.current = value;
    try {
      while (active.current === value) {
        const item = value.items.find(x => x.state === "pending");
        if (!item) break;
        item.state = "running";
        value.speedBytesPerSec = undefined;
        render(value);
        const controller = new AbortController();
        abortRef.current = controller;
        try {
          const upload = item.uploadId
            ? await clipApi.progress(item.uploadId)
            : await clipApi.beginUpload(value.brandId, value.spuId, value.id, item.file, value.destination, value.platformCode);
          item.uploadId = upload.upload_id;
          const received = new Set(upload.received);
          const count = Math.ceil(item.file.size / upload.chunk_size);
          const partSize = (n: number) => Math.min(upload.chunk_size, item.file.size - n * upload.chunk_size);
          let completedBytes = [...received].reduce((total, n) => total + partSize(n), 0);
          item.uploaded = completedBytes;
          render(value);

          const inFlight = new Map<number, number>();
          const samples: { t: number; bytes: number }[] = [{ t: Date.now(), bytes: completedBytes }];
          let lastRender = 0;

          const syncProgress = (force = false) => {
            if (active.current !== value) return;
            const now = Date.now();
            if (!force && now - lastRender < PROGRESS_THROTTLE_MS) return;
            lastRender = now;
            let inFlightTotal = 0;
            for (const loaded of inFlight.values()) inFlightTotal += loaded;
            const currentBytes = Math.min(item.file.size, completedBytes + inFlightTotal);
            item.uploaded = currentBytes;

            samples.push({ t: now, bytes: currentBytes });
            const cutoff = now - SPEED_WINDOW_MS;
            while (samples.length > 2 && samples[0].t < cutoff) samples.shift();
            const first = samples[0];
            const elapsedMs = now - first.t;
            if (elapsedMs >= 400 && currentBytes >= first.bytes) {
              value.speedBytesPerSec = ((currentBytes - first.bytes) * 1000) / elapsedMs;
            }
            render(value);
          };

          const missing: number[] = [];
          for (let n = 0; n < count; n++) {
            if (!received.has(n)) missing.push(n);
          }

          await runChunkPool(
            missing,
            UPLOAD_CONCURRENCY,
            async (n) => {
              const start = n * upload.chunk_size;
              const blob = item.file.slice(start, start + upload.chunk_size);
              for (let attempt = 0; ; attempt++) {
                if (active.current !== value) return;
                inFlight.set(n, 0);
                try {
                  await clipApi.uploadPart(
                    upload.upload_id,
                    n,
                    blob,
                    (loaded) => {
                      inFlight.set(n, loaded);
                      syncProgress();
                    },
                    controller.signal,
                  );
                  inFlight.delete(n);
                  completedBytes += partSize(n);
                  syncProgress(true);
                  return;
                } catch (err) {
                  inFlight.delete(n);
                  syncProgress();
                  if (active.current !== value) return;
                  if (attempt < RETRY_DELAYS_MS.length && isRetryableUploadError(err)) {
                    await waitAbortable(RETRY_DELAYS_MS[attempt], controller.signal);
                    continue;
                  }
                  throw err;
                }
              }
            },
            () => active.current !== value,
          );

          if (active.current !== value) return;
          value.speedBytesPerSec = undefined;
          render(value);
          const result = await clipApi.complete(upload.upload_id);
          item.state = result.duplicate ? "duplicate" : "done";
          if (result.duplicate) {
            item.existingName = result.existing_name ?? null;
            item.existingCreator = result.existing_creator_name ?? null;
            item.existingCreatedAt = result.existing_created_at ?? null;
          }
        } catch (error) {
          if (active.current !== value) return;
          if (error instanceof ApiError && [404, 410].includes(error.status)) item.uploadId = undefined;
          item.error = error instanceof Error ? error.message : "上传失败";
          item.state = "error";
        } finally {
          if (abortRef.current === controller) abortRef.current = null;
        }
        if (active.current === value) {
          value.speedBytesPerSec = undefined;
          render(value);
        }
      }
      if (active.current === value) {
        const result = uploadResult(value.destination, value.items);
        if (result.failed) {
          setFailures(previous => [value, ...previous]);
          // The open library already shows the failure summary and retry controls.
          const page = value.destination === "material" ? "/clip-lab/library" : "/clip-lab/sources";
          if (window.location.pathname === page) return;
        }
        showToast(result.message, result.type, result.durationMs);
      }
    } finally {
      active.current = null;
      abortRef.current = null;
      setBatch(null);
    }
  }
  function submit(files: File[], brandId: number, spuId: number, product: string, destination: Batch["destination"], platformCode?: string) {
    if (active.current) throw new Error("上批文件仍在上传");
    const value: Batch = {
      // HTTP on a LAN address lacks randomUUID, but still supports getRandomValues.
      id: crypto.randomUUID?.() ?? crypto.getRandomValues(new Uint32Array(4)).join("-"),
      brandId, spuId, product, destination, platformCode,
      items: files.map(file => ({ file, uploaded: 0, state: "pending" })),
    };
    void process(value);
    return value.id;
  }
  function cancel(index: number) {
    const value = active.current;
    if (value?.items[index]?.state !== "pending") return;
    value.items[index].state = "cancelled";
    render(value);
  }
  function retry(value: Batch, index: number) {
    if (active.current) {
      if (active.current.id !== value.id || active.current.items[index]?.state !== "error") return;
      Object.assign(active.current.items[index], { state: "pending", error: undefined });
      render(active.current);
      return;
    }
    if (value.items[index]?.state !== "error") return;
    dismiss(value.id);
    const items = value.items.slice();
    items[index] = { ...items[index], state: "pending", error: undefined };
    void process({ ...value, items });
  }
  function dismiss(id: string) {
    setFailures(previous => previous.filter(item => item.id !== id));
  }
  return <Context.Provider value={{ batch, failures, busy, submit, cancel, retry, dismiss }}>{children}</Context.Provider>;
}
