import { api, apiRequest, triggerBrowserDownload } from "@/lib/api";
import type { DownloadItem } from "@/lib/resilientDownload";
import type { OriginalRange } from "./clipLab";
import type { Plan } from "./clipRemix";

export interface SpeechChange {
  key: string;
  token: string;
  text: string | null;
  reference: number | null;
}
export interface Cue extends SpeechChange {
  text: string;
  start_ms: number;
  end_ms: number;
  seek_ms?: number;
  name: string;
  index: number;
  place: string;
  original: string;
  initial: string;
  blocked: string;
  shot: number;
}
export interface SpeechBook {
  version: number;
  has_initial: boolean;
  cues: Record<string, Cue>;
  edits: Record<string, { text: string; shot: number }>;
  errors: Record<string, string>;
  checks: Record<string, string>;
}
export interface ShotNode {
  lines?: string[];
  separators?: string[];
  section?: OriginalRange["kind"];
  slot?: string;
  key: string;
  first: number;
  last?: number;
  start_ms: number;
  end_ms: number;
  name: string;
  speech: string;
  children: ShotNode[];
}
export interface Pins {
  version: number;
  pins: { key: string; name: string; job: number | null }[];
  development: boolean;
}
export type CustomReplaceLevel = "framework" | "group" | "shot";
export type CustomAudioMode = "original" | "donor";

export interface CustomReplacement {
  id: number;
  slot_key: string;
  level: CustomReplaceLevel;
  original_name: string;
  duration_ms: number;
  width: number;
  height: number;
  has_audio: boolean;
  size_bytes: number;
  audio_mode: CustomAudioMode;
  has_subtitles: boolean;
  trim_start_ms: number;
  trim_end_ms: number | null;
  use_ms: number;
  speed: number;
  has_cover: boolean;
  updated_at: string | null;
}

export interface CustomReplaceProbe {
  id: number;
  slot_key: string;
  level: CustomReplaceLevel;
  slot_ms: number;
  staged: boolean;
  original_name: string;
  duration_ms: number;
  width: number;
  height: number;
  has_audio: boolean;
  size_bytes: number;
  ratio: number;
  suggested_mode: "speed" | "trim" | "too_short" | "donor" | "no_audio";
  default_audio_mode: CustomAudioMode;
  default_trim_start_ms: number;
  default_trim_end_ms: number | null;
}

export interface Snapshot extends Pins {
  provisional?: boolean;
  groups_pending?: boolean;
  speech?: SpeechBook;
  custom_replacements?: CustomReplacement[];
  reuse?: "parent" | "original";
  conflict: boolean;
  plan: Plan;
  tree: ShotNode[];
  capacity: [number, number][];
  limits: Record<string, number>;
  repeat: number;
  total: number;
  scale: number;
  estimate: number;
  available: number;
  taken: boolean;
  excess: boolean;
  pinned: number[];
  choices: number[];
  siblings: string[];
}
export interface Output {
  id: number;
  brand_id: number;
  spu_id: number;
  source: number;
  parent: number | null;
  parent_available: boolean;
  batch: string;
  name: string;
  filename: string | null;
  author: string;
  brand: string;
  product: string;
  platform_code?: string;
  user_id: number;
  time: string;
  trial: boolean;
  repeat: number;
  /** Missing until output reporting is connected. Cost is in yuan. */
  cost_total?: number | null;
  seconds: number;
  replaced: number;
  progress: number;
  status: "ready" | "failed" | "processing" | "queued" | "cancelled";
  paused: boolean;
  error: string | null;
  mine: boolean;
  manageable: boolean;
}

const root = "/api/v1/clip-lab/studio/";
const outputs = root + "outputs";
export const percent = (n: number) => (n*100).toFixed(2).replace(/\.?0+$/, "") + "%";
export const seconds = (n: number) => n.toFixed(2) + " 秒";

// The planner also uses these reasons for grouping. Keep its keys and saved plans intact.
const remixHints = new Map([
  ["原片、文稿或候选素材已变化，请重新匹配", "这份方案用到的内容已更新，请回到原片重新生成。"],
  ["同源", "画面重复"],
  ["其他衔接与避重限制", "镜头衔接不自然或画面重复"],
  ["同源已达上限，请调整其他位置", "这段素材已用过多次，请换个镜头尝试。"],
  ["同源已达两次，保留原画面", "这段素材已经用过两次，这里保留原画面。"],
  ["同源或区间重叠", "这段素材和原画面有重复。"],
  ["候选带原字幕，无法确认文字、角标与原声一致", "可选素材自带字幕，可能和声音对不上。"],
]);
export const remixHint = (reason: string) => remixHints.get(reason) ?? reason;

export function selection(plan: Plan) {
  const choices: Record<string, (number | null)[]> = {};
  for (const row of plan.positions) {
    const item = row.replacement;
    if (!item) continue;
    choices[row.start_frame] = [item.asset_id, item.segment];
    for (const [at, edit] of Object.entries(item.edits || {})) {
      choices[row.start_frame + "/" + at] = [edit.asset_id, edit.segment];
    }
  }
  return choices;
}
export const studio = {
  writeSpeech: (id: number, body: object) => apiRequest<{ version: number }>(root + id + "/speech",
    { method: "PATCH", body, keepalive: JSON.stringify(body).length < 16000 }),
  listen: (id: number, body: object) => apiRequest<Blob>(root + id + "/speech/listen", { method: "POST", body, binary: true }),
  pins: (id: number) => api.get<Pins>(root + id + "/locks"),
  pin: (id: number, body: object) => api.post<Pins>(root + id + "/locks", body),
  plan: (id: number, body: object, result?: number, signal?: AbortSignal) =>
    apiRequest<Snapshot>(root + id + "/plan", { method: "POST", body, params: { result }, signal }),
  generate: (id: number, body: object) =>
    api.post<{ batch: string; ids: number[] }>(root + id + "/batches", body),
  outputs: (params: Record<string, string | number | boolean | undefined>) =>
    api.get<{ items: Output[]; admin: boolean }>(outputs, params),
  manage: (id: number, action: "cancel" | "retry") => api.post(outputs + "/" + id + "/" + action, {}),
  remove: (ids: number[]) => api.post<{ deleted: number }>(outputs + "/delete", { ids }),
  uploadCustomReplace: (sourceId: number, file: File, slotKey: string, level: CustomReplaceLevel) => {
    const form = new FormData();
    form.append("file", file);
    form.append("slot_key", slotKey);
    form.append("level", level);
    return apiRequest<CustomReplaceProbe>(root + "sources/" + sourceId + "/custom-replace/upload", {
      method: "POST",
      body: form,
      isFormData: true,
    });
  },
  saveCustomReplace: (
    sourceId: number,
    slotKey: string,
    body: {
      audio_mode: CustomAudioMode;
      has_subtitles: boolean;
      trim_start_ms: number;
      trim_end_ms: number | null;
      override_children?: boolean;
      apply_staged?: boolean;
    },
  ) =>
    api.put<CustomReplacement>(root + "sources/" + sourceId + "/custom-replace/" + encodeURIComponent(slotKey), body),
  deleteCustomReplace: (sourceId: number, slotKey: string, stagedOnly = false) =>
    apiRequest<{ deleted: boolean; bytes_freed: number }>(
      root + "sources/" + sourceId + "/custom-replace/" + encodeURIComponent(slotKey),
      { method: "DELETE", params: stagedOnly ? { staged_only: true } : undefined },
    ),
  customMediaUrl: (
    playbackBase: string,
    sourceId: number,
    slotKey: string,
    kind: "video" | "cover",
    staged = false,
    cacheKey?: string | null,
  ) => {
    const qs = new URLSearchParams({ slot_key: slotKey, media: kind });
    if (staged) qs.set("staged", "1");
    if (cacheKey) qs.set("v", cacheKey);
    return playbackBase + "/custom/" + sourceId + "?" + qs.toString();
  },
  cover: (id: number, signal: AbortSignal) =>
    apiRequest<Blob>(outputs + "/" + id + "/cover", { binary: true, signal }),
  downloadTickets: (ids: number[]) =>
    api.post<{ items: DownloadItem[]; count: number }>(outputs + "/download-tickets", { ids }),
  async downloadBatch(ids: number[]) {
    const res = await api.post<{
      items: DownloadItem[];
      count: number;
    }>(outputs + "/download-tickets", { ids });
    for (let i = 0; i < res.items.length; i++) {
      if (i > 0) {
        await new Promise<void>(resolve => window.setTimeout(resolve, 600));
      }
      const item = res.items[i];
      triggerBrowserDownload(item.url, item.filename);
    }
    return res;
  },
  async zip(ids: number[]) {
    const ticket = await api.post<{ url: string; filename: string; size_bytes: number; count: number }>(
      outputs + "/zip/ticket",
      { ids },
    );
    triggerBrowserDownload(ticket.url, ticket.filename);
    return ticket;
  },
};
