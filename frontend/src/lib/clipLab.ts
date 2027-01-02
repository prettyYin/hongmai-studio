import { api, API_BASE, ApiError, apiRequest } from "@/lib/api";
import type { V1Summary } from "@/lib/clipFramework";
import type { PaginatedResponse } from "@/types/api";

export interface ClipSource {
  id: number
  framework_enabled?: boolean
  cover_version: number
  brand_id: number
  spu_id: number
  brand_name: string
  brand_color?: string | null
  spu_name: string
  platform_code?: string
  original_name: string
  size_bytes: number
  created_at: string
  created_by: number
  creator_name: string
  creator_avatar_url?: string | null
  status: 'queued' | 'processing' | 'ready' | 'failed'
  progress: number // 0–100
  error: string | null
  duration_ms: number
  frame_count: number
  width: number
  height: number
  fps: number
  has_audio: boolean
  segment_count: number
  confirmed: boolean
  engine?: string
  v1_summary?: V1Summary | null
}
export interface AiEngineConfig {
  provider: "ark" | "gemini" | "openai_compat"
  base_url: string
  model: string
  api_key_configured: boolean
  api_key_masked: string
  timeout_seconds: number
  source: string
  mediakit_endpoint?: string
  mediakit_configured?: boolean
  mediakit_key_masked?: string
  mediakit_source?: string
}
export interface MediaKitTestResult {
  ok: boolean
  endpoint: string
  elapsed_ms: number
  http_status: number
}
export interface AiEngineTestResult {
  ok: boolean
  provider: string
  model: string
  elapsed_ms: number
  sample_response?: Record<string, unknown>
}
export interface ClipDetail extends ClipSource {
  review_batch?: { source_id: number; version: number; confirmed: boolean }[]
  can_review: boolean
  engine: string
  script_enabled: boolean
  clean_enabled: boolean
  frame_times_ms: number[]
  cuts: number[]
  original_cuts: number[]
  confirmed_cuts: number[] | null
  version: number
}
export interface ThumbnailIndex {
  frames: number[];
  columns: number;
  rows: number;
}
export type AudioTrack = "original" | "vocals" | "music";
export interface ScriptLine {
  start_ms: number;
  end_ms: number;
  text: string;
  origin: "audio" | "matched" | "confirmed" | "screen";
  is_speech?: boolean | null;
  edit: string | null;
}
export interface ClipScript {
  groups_pending?: boolean;
  job_id: number;
  status: ClipSource["status"];
  progress: number;
  error: string | null;
  revision: number;
  separated: boolean;
  ocr: boolean;
  lines: ScriptLine[];
}
export interface ClipExport {
  id:number
  status:'queued'|'processing'|'ready'|'failed'
  progress:number
  error:string|null
}
export interface CleanTrial {
  engine: "propainter";
  shot: number;
  start_frame: number;
  end_frame: number;
  fps: number;
  height: number;
  input_width: number;
  input_height: number;
  times: { inference: number; total: number };
  device: string | null;
  peak_mib: number | null;
}
export interface CleanTask extends ClipExport {
  shot: number | null;
  count: number;
}
export interface CleanJob {
  originals: OriginalRange[];
  version: number;
  jobs: CleanTask[];
  trial: CleanTrial | null;
}
export type GroupCategory = "person" | "celebrity" | "creator" | "exclude";
export interface ShotRange {
  start_frame: number;
  end_frame: number;
  first_shot: number;
  last_shot: number;
}
export interface OriginalRange extends ShotRange {
  kind: "narration" | "one_take" | "kol" | "interview" | "promo" | "drama";
}
export interface OriginalItem extends OriginalRange {
  source_id: number;
  version: number;
  original_name: string;
  has_audio: boolean;
  duration_ms: number;
  ready: boolean;
  replace_scope: "whole";
}
export interface Recommendation extends ShotRange {
  speech_ratio: number;
  start_score: number | null;
  end_score: number | null;
  start_check: number | null;
  end_check: number | null;
  inner_score: number | null;
  cues: string[];
  opening: string;
  closing: string;
  category: GroupCategory | null;
  person: string | null;
  matches: { source_id: number; original_name: string; first_shot: number; last_shot: number }[];
}
export interface Recommendations {
  version: number;
  status: ClipSource["status"] | "disabled" | "skipped" | "missing";
  progress: number;
  message: string | null;
  stale: boolean;
  editable: boolean;
  one_takes: ShotRange[];
  sections: (ShotRange & { kind: "kol" | "interview" | "promo" })[];
  groups: Recommendation[];
  actions: (ShotRange & { parts?: ShotRange[] })[];
}

const path = "/api/v1/clip-lab";
const source = (id: number) => `${path}/sources/${id}`;
const binary = (url: string, signal?: AbortSignal) => apiRequest<Blob>(url, { binary: true, signal });

export interface UploadProgress {
  upload_id: number;
  chunk_size: number;
  received: number[];
  instant_duplicate?: boolean;
  instant_cloned?: boolean;
  source_id?: number | null;
  existing_name?: string | null;
  existing_creator_name?: string | null;
  existing_created_at?: string | null;
}
export interface ImportResult {
  source_id: number;
  duplicate: boolean;
  existing_name?: string | null;
  existing_creator_name?: string | null;
  existing_created_at?: string | null;
  restored?: boolean;
}

export interface ClipFilters {
  creators: { id: number; name: string }[];
  batches: { id: string; created_at: string; count: number }[];
}

export const clipApi = {
  filters: (signal?: AbortSignal) => apiRequest<ClipFilters>(path + "/filters", { signal }),
  list: (params: Record<string, number | string | undefined>, signal?: AbortSignal) =>
    apiRequest<PaginatedResponse<ClipSource>>(`${path}/sources`, { params, signal }),
  detail: (id: number, signal?: AbortSignal) => apiRequest<ClipDetail>(source(id), { signal }),
  releaseBatch: (id: number, versions: Record<number, number>) =>
    api.post<{ queued: number }>(source(id) + "/review-batch/release", { versions }),
  script: (id: number, signal?: AbortSignal) =>
    apiRequest<ClipScript>(source(id) + "/script", { signal }),
  retryScript: (id: number) => api.post<ClipScript>(source(id) + "/script/retry"),
  editLine: (id: number, script: ClipScript, index: number, text: string | null) =>
    api.patch<ClipScript>(source(id) + "/script", { job_id: script.job_id, revision: script.revision, index, text }),
  scriptTrack: (id: number, track: Exclude<AudioTrack, "original">, signal: AbortSignal) =>
    binary(source(id) + "/script/tracks/" + track, signal),
  originals: (id: number, signal: AbortSignal) =>
    apiRequest<OriginalItem[]>(source(id) + "/originals", { signal }),
  original: (item: OriginalItem, signal: AbortSignal) =>
    binary(source(item.source_id) + "/originals/" + [item.version, item.start_frame, item.end_frame].join("/"), signal),
  replaceOriginal: (target: OriginalItem, candidate: OriginalItem) =>
    apiRequest<Blob>(source(target.source_id) + "/originals/replace", {
      method: "POST", binary: true, body: {
        version: target.version, start_frame: target.start_frame, end_frame: target.end_frame,
        candidate_id: candidate.source_id, candidate_version: candidate.version,
        candidate_start: candidate.start_frame, candidate_end: candidate.end_frame,
      },
    }),
  groups: (id: number, signal?: AbortSignal) =>
    apiRequest<Recommendations>(source(id) + "/recommendations", { signal }),
  regroup: (id: number, version: number) =>
    api.post<Recommendations>(source(id) + "/recommendations", { version }),
  oneTake: (id: number, version: number, start: number, end: number, enabled: boolean) =>
    api.patch<Recommendations>(source(id) + "/one-take", {
      version, start_frame: start, end_frame: end, enabled,
    }),
  labelGroup: (id: number, version: number, group: Recommendation, category: GroupCategory | null, person: string) =>
    api.patch<Recommendations>(source(id) + "/recommendations/label", {
      version, start_frame: group.start_frame, end_frame: group.end_frame, category, person,
    }),
  cleanStatus: (id: number, signal: AbortSignal) =>
    apiRequest<CleanJob>(source(id) + "/clean", { signal }),
  startClean: (id: number, version: number, shot: number | null) =>
    api.post<CleanTask>(source(id) + "/clean", { version, shot }),
  cleanPreview: (job: number, signal: AbortSignal) => binary(`${path}/clean/${job}/preview`, signal),
  cleanTrial: (id: number, version: number, signal: AbortSignal) =>
    binary(`${source(id)}/clean/trial/${version}/shot`, signal),
  cleanFrame: (job: number, n: number, signal?: AbortSignal) => binary(`${path}/clean/${job}/frames/${n}`, signal),
  cleanDownload: (job: number, full: boolean) => binary(`${path}/clean/${job}/download?full=${full}`),
  cover: (id: number, signal?: AbortSignal) => binary(`${source(id)}/cover?card=true`, signal),
  poster: (id: number, signal?: AbortSignal) => binary(`${source(id)}/cover?poster=true`, signal),
  thumbnailIndex: (id: number, signal?: AbortSignal) =>
    apiRequest<ThumbnailIndex | null>(source(id) + "/thumbnails", { signal }),
  thumbnailSheet: (id: number, page: number, signal?: AbortSignal) =>
    binary(`${source(id)}/thumbnails/${page}`, signal),
  frame: (id: number, n: number, signal?: AbortSignal) => binary(`${source(id)}/frames/${n}`, signal),
  saveCuts: (id: number, cuts: number[], version: number, confirm: boolean) =>
    api.patch<ClipDetail>(`${source(id)}/cuts`, { cuts, version, confirm }),
  startExport: (id: number, version: number) => api.post<ClipExport>(`${source(id)}/exports`, { version }),
  exportStatus: (id: number) => api.get<ClipExport>(`${path}/exports/${id}`),
  downloadExport: (id: number) => binary(`${path}/exports/${id}/download`),
  retry: (id: number) => api.post(`${source(id)}/retry`),
  reanalyze: (id: number) => api.post<ClipDetail>(`${source(id)}/reanalyze`),
  taxonomy: () => api.get<Record<string, unknown>>(`${path}/taxonomy`),
  getAiConfig: () => api.get<AiEngineConfig>(`${path}/ai-config`),
  saveAiConfig: (body: { provider: string; base_url: string; model: string; api_key?: string; timeout_seconds?: number }) =>
    api.put<AiEngineConfig>(`${path}/ai-config`, body),
  testAiConfig: (body?: { provider?: string; base_url?: string; model?: string; api_key?: string; timeout_seconds?: number }) =>
    api.post<AiEngineTestResult>(`${path}/ai-config/test`, body ?? {}),
  testMediaKit: () => api.post<MediaKitTestResult>(`${path}/ai-config/test-mediakit`, {}),
  beginUpload: (
    brand_id: number,
    spu_id: number,
    batch_id: string,
    file: File,
    destination: "benchmark" | "material",
    platform_code?: string,
    content_sha256?: string,
  ) =>
    api.post<UploadProgress>(`${path}/uploads`, {
      brand_id, spu_id, batch_id, destination,
      ...(platform_code ? { platform_code } : {}),
      ...(content_sha256 ? { content_sha256 } : {}),
      filename: file.name, size_bytes: file.size,
    }),
  progress: (id: number) => api.get<UploadProgress>(`${path}/uploads/${id}`),
  uploadPart(
    id: number,
    n: number,
    blob: Blob,
    onProgress?: (loaded: number) => void,
    signal?: AbortSignal,
  ): Promise<void> {
    return new Promise<void>((resolve, reject) => {
      if (signal?.aborted) {
        reject(new DOMException("Aborted", "AbortError"));
        return;
      }
      const xhr = new XMLHttpRequest();
      const url = `${API_BASE}${path}/uploads/${id}/parts/${n}`;
      xhr.open("PUT", url, true);
      xhr.withCredentials = true;
      xhr.timeout = 120_000;
      xhr.setRequestHeader("X-HongMai-Web", "1");

      const cleanup = () => {
        if (signal) signal.removeEventListener("abort", handleAbort);
      };
      const handleAbort = () => {
        xhr.abort();
      };
      if (signal) signal.addEventListener("abort", handleAbort, { once: true });

      xhr.upload.onprogress = (e) => {
        if (onProgress && e.loaded > 0) {
          onProgress(Math.min(e.loaded, blob.size));
        }
      };
      xhr.onload = () => {
        cleanup();
        if (xhr.status === 401) {
          window.dispatchEvent(new CustomEvent("auth:unauthorized"));
        }
        const contentType = xhr.getResponseHeader("content-type") || "";
        let data: unknown = null;
        if (contentType.includes("application/json")) {
          try {
            data = JSON.parse(xhr.responseText || "null");
          } catch {
            data = null;
          }
        } else if (xhr.responseText) {
          data = { detail: xhr.responseText };
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve();
          return;
        }
        const errObj = data as { detail?: unknown; message?: string } | null;
        let msg = `请求失败 (${xhr.status})`;
        if (errObj) {
          if (typeof errObj.detail === "string") {
            msg = errObj.detail;
          } else if (Array.isArray(errObj.detail)) {
            msg = errObj.detail
              .map((d: unknown) =>
                typeof d === "object" && d && "msg" in d ? String((d as { msg: string }).msg) : JSON.stringify(d)
              )
              .join("; ");
          } else if (typeof errObj.message === "string") {
            msg = errObj.message;
          }
        }
        reject(new ApiError(xhr.status, msg, data));
      };
      xhr.onerror = () => {
        cleanup();
        reject(new Error("网络连接中断，分片上传失败"));
      };
      xhr.ontimeout = () => {
        cleanup();
        reject(new Error("分片上传超时，请重试"));
      };
      xhr.onabort = () => {
        cleanup();
        reject(new DOMException("Aborted", "AbortError"));
      };

      const body = new FormData();
      body.append("file", blob, "part");
      xhr.send(body);
    });
  },
  complete: (id: number) => api.post<ImportResult>(`${path}/uploads/${id}/complete`),
};
