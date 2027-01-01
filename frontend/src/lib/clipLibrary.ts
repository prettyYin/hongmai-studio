import { api, apiRequest } from "@/lib/api";
import { importProgress } from "./clipProgress";
import type { PaginatedResponse } from "@/types/api";

export interface V1AssetMeta {
  v1: boolean;
  level: "framework" | "group" | "shot";
  fw_class?: string;
  fw_class_label?: string;
  fw_subform?: string;
  fw_subform_label?: string;
  sg_function?: string;
  sg_function_label?: string;
  subject_zone?: string;
  subject_zone_label?: string;
  canonical_intent?: string;
  slot_key?: string;
  replace_policy?: "FREE" | "GROUP_ONLY" | "LOCKED";
  replace_policy_label?: string;
  shot_type?: string;
  shot_type_label?: string;
  action_tags?: string[];
  semantic_markers?: { time_sec: number; frame: number; from_func: string; to_func: string; desc: string }[];
  visual_summary?: string;
  vo_text?: string;
  persona?: string;
  persona_role?: string;
  persona_role_label?: string;
  audio_mode?: string;
  audio_mode_label?: string;
  visual_pack?: string;
  is_aigc?: boolean;
  has_festival_timing?: boolean;
  festival_tag?: string;
  context_dependent?: boolean;
  has_price_mechanism?: boolean;
  reusability?: string;
  reusability_label?: string;
  trimmable?: string;
  trimmable_label?: string;
  confidence?: number;
  needs_review?: boolean;
  reasons?: string[];
  doubts?: string[];
  clean_edition?: boolean;
  subtitle_erased?: boolean;
  audio_muted?: boolean;
  clean_engine?: string;
  has_original_audio_preview?: boolean;
}

export interface Asset {
  created_by: number;
  id: number;
  source_id: number;
  original_name: string;
  spu_name?: string | null;
  platform_code?: string;
  kind: "framework" | "group" | "shot" | "kol" | "one_take" | "interview" | "promo" | "demo" | "part" | "fragment";
  original: boolean;
  display_name: string;
  category: string;
  subtype: string | null;
  person: string | null;
  duration_ms: number;
  first_shot: number;
  last_shot: number;
  start_frame: number;
  end_frame: number;
  cost_total?: number | null;
  usage_count: number;
  has_children: boolean;
  portrait: boolean;
  groups: string[];
  segment: number | null;
  v1_meta?: V1AssetMeta | null;
  visual_group_id?: string | null;
  variant_count?: number;
  variant_durations_ms?: number[];
}

export interface AssetDetail {
  item: Asset;
  children: Asset[];
  segments: Asset[];
  actions: string[];
  matched_children: number[];
  parent: Asset | null;
  boundaries_ms: number[];
  visual_variants?: Asset[];
}

export interface Related {
  same_origin: Asset[];
  alternatives: Asset[][];
}

export interface IntentTerm {
  id: number;
  spu_id: number;
  sg_function: string;
  sg_function_label: string;
  subject_zone: string;
  subject_zone_label: string;
  intent_name: string;
  slot_key: string;
  aliases: string[];
  usage_count: number;
}

export interface PersonaItem {
  id: number;
  brand_id: number;
  name: string;
  persona_role: "CELEBRITY" | "KOL" | "KOC" | "UGC" | "EXPERT" | "GENERIC";
  persona_role_label: string;
  sample_count: number;
  max_samples: number;
  voice_count?: number;
  max_voice_samples?: number;
  voice_engine?: string;
  embedding_dim?: number;
  face_engine?: string;
  avatar_b64: string;
  status: "active" | "expired";
  usage_count: number;
  added_samples?: number;
}

export interface VoiceUploadResult {
  persona: PersonaItem;
  added_samples: number;
  results: { filename: string; ok: boolean; reason: string; duration_sec?: number; engine?: string }[];
}

export interface PortraitUploadResult {
  persona: PersonaItem;
  added_samples: number;
  results: { filename: string; ok: boolean; reason: string; score?: number; engine?: string }[];
}

export interface CrossVideoMatches {
  slot_key: string;
  replace_policy: string;
  blocked_reason: string | null;
  exact_matches: { item: Asset; score: number }[];
  semantic_matches: { item: Asset; score: number }[];
}

export interface LibraryImport {
  id: number;
  source_id: number;
  stage: "analysis" | "catalog";
  can_review: boolean;
  original_name: string;
  status: "queued" | "processing" | "pending" | "failed" | "partial" | "ready" | "awaiting_review" | "cancelled";
  count: number;
  progress: number;
  errors: string[];
  created_by?: number | null;
  creator_name?: string;
  created_at?: string | null;
  can_cancel?: boolean;
  can_delete?: boolean;
}

export interface LibraryImportPage extends PaginatedResponse<LibraryImport> {
  all_total?: number;
  completed: number;
  active: number;
  pending?: number;
  failed: number;
}

const base = "/api/v1/clip-lab/assets";
async function imports(params: Record<string, number | string | undefined>, signal: AbortSignal): Promise<LibraryImportPage> {
  const fetchPage = (page = params.page, page_size = params.page_size) =>
    apiRequest<LibraryImportPage | PaginatedResponse<LibraryImport>>(base + "/imports", {
      params: { ...params, page, page_size }, signal,
    });
  const result = await fetchPage();
  if ("completed" in result) return result;
  if (result.items.length === result.total) return { ...result, ...importProgress(result.items) };
  const rows = new Map<string, LibraryImport>();
  for (let page = 1; (page - 1) * 100 < result.total; page++) {
    const part = params.page_size === 100 && params.page === page ? result : await fetchPage(page, 100);
    for (const row of part.items) rows.set(row.stage + row.id, row);
  }
  return { ...result, ...importProgress([...rows.values()]) };
}

export const library = {
  list: (params: Record<string, string | number | boolean | undefined>, signal: AbortSignal) =>
    apiRequest<PaginatedResponse<Asset>>(base, { params, signal }),
  imports,
  retry: (ids: number[]) => api.post<{ queued: number }>(base + "/imports/retry", { ids }),
  cancelImport: (source_id: number) =>
    api.post<{ cancelled: boolean; source_id: number }>(base + "/imports/" + source_id + "/cancel", {}),
  deleteImport: (source_id: number) =>
    api.delete<{ deleted: boolean; source_id: number; assets_deleted?: number; bytes_freed?: number }>(
      base + "/imports/" + source_id,
    ),
  detail: (item: Asset, search: string, signal: AbortSignal) =>
    apiRequest<AssetDetail>(base + "/" + item.id, { params: { search, segment: item.segment ?? undefined }, signal }),
  related: (id: number, signal: AbortSignal) =>
    apiRequest<Related>(base + "/" + id + "/related", { signal }),
  matches: (id: number, signal: AbortSignal) =>
    apiRequest<CrossVideoMatches>(base + "/" + id + "/matches", { signal }),
  intents: (spu_id: number, signal?: AbortSignal) =>
    apiRequest<IntentTerm[]>(base + "/intents", { params: { spu_id }, signal }),
  mergeIntents: (spu_id: number, source_ids: number[], target_id: number) =>
    api.post<{ merged_count: number; updated_assets: number; target_slot_key: string }>(
      base + "/intents/merge",
      { spu_id, source_ids, target_id },
    ),
  renameIntent: (term_id: number, intent_name: string, aliases?: string[]) =>
    api.patch<{ id: number; intent_name: string; slot_key: string; aliases: string[]; updated_assets: number }>(
      base + "/intents/" + term_id,
      { intent_name, aliases },
    ),
  personas: (brand_id: number, signal?: AbortSignal) =>
    apiRequest<PersonaItem[]>(base + "/personas", { params: { brand_id }, signal }),
  createPersona: (payload: {
    brand_id: number;
    name: string;
    persona_role: string;
    status?: "active" | "expired";
    source_id?: number;
    start_frame?: number;
    end_frame?: number;
  }) => api.post<PersonaItem>(base + "/personas", payload),
  updatePersona: (
    persona_id: number,
    payload: {
      name?: string;
      persona_role?: string;
      status?: "active" | "expired";
      source_id?: number;
      start_frame?: number;
      end_frame?: number;
    },
  ) => api.patch<PersonaItem>(base + "/personas/" + persona_id, payload),
  deletePersona: (persona_id: number) =>
    api.delete<{ deleted: boolean; id: number }>(base + "/personas/" + persona_id),
  uploadPersonaPortraits: (persona_id: number, files: File[]) => {
    const form = new FormData();
    for (const f of files.slice(0, 5)) form.append("files", f);
    return apiRequest<PortraitUploadResult>(base + "/personas/" + persona_id + "/portraits", {
      method: "POST",
      body: form,
      isFormData: true,
    });
  },
  clearPersonaPortraits: (persona_id: number) =>
    api.delete<PersonaItem>(base + "/personas/" + persona_id + "/portraits"),
  uploadPersonaVoices: (persona_id: number, files: File[]) => {
    const form = new FormData();
    for (const f of files.slice(0, 3)) form.append("files", f);
    return apiRequest<VoiceUploadResult>(base + "/personas/" + persona_id + "/voices", {
      method: "POST",
      body: form,
      isFormData: true,
    });
  },
  clearPersonaVoices: (persona_id: number) =>
    api.delete<PersonaItem>(base + "/personas/" + persona_id + "/voices"),
  media: (item: Asset, part: "cover" | "preview" | "playback", signal: AbortSignal, edition: "default" | "original" = "default") =>
    apiRequest<Blob>(base + "/" + item.id + "/" + part, {
      params: { segment: item.segment ?? undefined, edition: edition === "original" ? "original" : undefined }, binary: true, signal,
    }),
  async download(item: Asset, edition: "default" | "original" = "default") {
    let disposition = "";
    const file = await apiRequest<Blob>(base + "/" + item.id + "/exports", {
      method: "POST", params: { segment: item.segment ?? undefined, edition: edition === "original" ? "original" : undefined }, binary: true,
      onHeaders: headers => { disposition = headers.get("Content-Disposition") ?? ""; },
    });
    const utf8 = disposition.match(/filename\*=utf-8''([^;]+)/i);
    const name = utf8 ? decodeURIComponent(utf8[1]) : disposition.match(/filename="([^"]+)"/i)?.[1];
    if (!name) throw new Error("无法读取原料文件名");
    const link = document.createElement("a");
    link.href = URL.createObjectURL(file);
    link.download = name;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  },
};
