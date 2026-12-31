export type FWCode =
  | "FW_NARRATION"
  | "FW_RECOMMEND"
  | "FW_ONE_TAKE"
  | "FW_INTERVIEW"
  | "FW_PROMO"
  | "FW_DRAMA";

export type SGCode =
  | "SG_HOOK"
  | "SG_PAIN"
  | "SG_PRODUCT"
  | "SG_DEMO"
  | "SG_COMPARE"
  | "SG_PROOF"
  | "SG_TRUST"
  | "SG_CTA";

export type PersonaRole = "CELEBRITY" | "KOL" | "KOC" | "UGC" | "EXPERT" | "GENERIC";
export type ReplacePolicy = "FREE" | "GROUP_ONLY" | "LOCKED";
export type AudioMode = "BGM_ONLY" | "VOICEOVER" | "LIVE_SPEECH";
export type Reusability = "STANDALONE" | "CONTEXT_BOUND";
export type Trimmable = "CORE" | "OPTIONAL";
export type CutType = "HARD_CUT" | "JUMP_CUT" | "LONG_TAKE" | "MISSED_RECOVERED";

export interface FWClassMeta {
  code: FWCode;
  name_zh: string;
  color: string;
  bg: string;
  role: string;
  sub_forms: { code: string; name_zh: string; example?: string }[];
}

export interface SGFunctionMeta {
  code: SGCode;
  name_zh: string;
  color: string;
  bg: string;
  desc: string;
}

export const FW_CLASSES: FWClassMeta[] = [
  {
    code: "FW_NARRATION", name_zh: "N段式口播", color: "#2563eb", bg: "#eff6ff",
    role: "后期旁白/配音串联多画面卖点（支持段内局部换画面）",
    sub_forms: [
      { code: "FAST_PITCH", name_zh: "高频快切" },
      { code: "LISTICLE", name_zh: "多维卖点" },
      { code: "PERSONIFIED", name_zh: "拟人自述" },
    ],
  },
  {
    code: "FW_RECOMMEND", name_zh: "KOL/KOC推荐", color: "#7c3aed", bg: "#f5f3ff",
    role: "有明确主体身份的真实推荐口播（明星/达人/素人/专家）",
    sub_forms: [
      { code: "DEEP_REVIEW", name_zh: "深度测评" },
      { code: "TUTORIAL", name_zh: "保姆教学" },
      { code: "REPURCHASE", name_zh: "复购口碑" },
      { code: "ENDORSE", name_zh: "口播背书" },
    ],
  },
  {
    code: "FW_ONE_TAKE", name_zh: "一镜到底", color: "#0d9488", bg: "#f0fdfa",
    role: "无硬切连续实拍，片头/片中/片尾自由拼装",
    sub_forms: [
      { code: "CONTRAST_TAKE", name_zh: "猎奇反差一镜" },
      { code: "DEMO_TAKE", name_zh: "实操演示一镜" },
      { code: "AMBIENCE_FLIP", name_zh: "氛围反转一镜" },
      { code: "HOOK_TAKE", name_zh: "悬念前贴一镜" },
    ],
  },
  {
    code: "FW_INTERVIEW", name_zh: "街头采访", color: "#0891b2", bg: "#ecfeff",
    role: "现场问答或多路人口碑实测（默认整段保护）",
    sub_forms: [
      { code: "STREET_QA", name_zh: "街采口碑" },
      { code: "MULTI_VOICES", name_zh: "多路人实测" },
    ],
  },
  {
    code: "FW_PROMO", name_zh: "福利促销", color: "#ea580c", bg: "#fff7ed",
    role: "独立福利机制、礼盒套组、堆头或直播间引流",
    sub_forms: [
      { code: "STACK_DEAL", name_zh: "大促堆头" },
      { code: "GIFT_BOX", name_zh: "礼盒套组" },
      { code: "LIVE_HOOK", name_zh: "直播间引流" },
    ],
  },
  {
    code: "FW_DRAMA", name_zh: "微剧情", color: "#e11d48", bg: "#fff1f2",
    role: "人物互动、冲突反转或情景短剧（保护对白情节）",
    sub_forms: [
      { code: "PAIN_SKIT", name_zh: "痛点情景" },
      { code: "SUSPENSE_TWIST", name_zh: "悬念反转" },
      { code: "DIALOGUE_SKIT", name_zh: "人物对话" },
    ],
  },
];

export const SG_FUNCTIONS: SGFunctionMeta[] = [
  { code: "SG_HOOK", name_zh: "爆款吸睛", color: "#be123c", bg: "#ffe4e6", desc: "颜值氛围、猎奇反差等外采吸睛与开场抓停画面" },
  { code: "SG_PAIN", name_zh: "痛点引入", color: "#c2410c", bg: "#ffedd5", desc: "竞品翻车反例与肤质/妆容痛点" },
  { code: "SG_PRODUCT", name_zh: "产品特写", color: "#7e22ce", bg: "#f3e8ff", desc: "开箱外观、质地刷头微距与成分" },
  { code: "SG_DEMO", name_zh: "使用实操", color: "#1d4ed8", bg: "#dbeafe", desc: "彩妆上妆或护肤护理全流程动作" },
  { code: "SG_COMPARE", name_zh: "效果对比", color: "#0e7490", bg: "#cffafe", desc: "半脸/单眼/分屏/揭膜前后对比" },
  { code: "SG_PROOF", name_zh: "极端实测", color: "#047857", bg: "#d1fae5", desc: "防水揉搓、仪器数据与持妆实测" },
  { code: "SG_TRUST", name_zh: "信任背书", color: "#b45309", bg: "#fef3c7", desc: "明星/达人/素人证言与复购口碑" },
  { code: "SG_CTA", name_zh: "转化促单", color: "#334155", bg: "#e2e8f0", desc: "福利机制、堆头礼盒与下单引导" },
];

export const PERSONA_ROLE_LABELS: Record<PersonaRole, string> = {
  CELEBRITY: "明星",
  KOL: "达人",
  KOC: "KOC/种草达人",
  UGC: "素人",
  EXPERT: "专家/主理人",
  GENERIC: "通用主体",
};

export const SUBJECT_ZONES: { code: string; name_zh: string }[] = [
  { code: "ZONE_PRODUCT", name_zh: "产品本体·刷头" },
  { code: "ZONE_TEXTURE", name_zh: "膏体·质地·膜粉" },
  { code: "ZONE_EYE_LASH", name_zh: "眼部·睫毛" },
  { code: "ZONE_BROW", name_zh: "眉部" },
  { code: "ZONE_UNDER_EYE", name_zh: "眼下·泪沟·黑眼圈" },
  { code: "ZONE_TZONE_NOSE", name_zh: "T区·鼻翼·毛孔" },
  { code: "ZONE_LIP", name_zh: "唇部" },
  { code: "ZONE_FACE", name_zh: "全脸·半脸" },
  { code: "ZONE_HAND_ARM", name_zh: "手背·手臂实测" },
  { code: "ZONE_PACK_DEAL", name_zh: "礼盒·堆头·场景" },
];

export const REPLACE_POLICY_META: Record<ReplacePolicy, { label: string; short: string; badge: string; dot: string }> = {
  FREE: { label: "自由替换", short: "自由换", badge: "badge-emerald", dot: "bg-emerald-500" },
  GROUP_ONLY: { label: "仅整组互换", short: "仅整组", badge: "badge-amber", dot: "bg-amber-500" },
  LOCKED: { label: "口型/情节锁定", short: "锁定", badge: "badge-rose", dot: "bg-rose-500" },
};

export const FW_LABEL_MAP: Record<string, string> = Object.fromEntries(FW_CLASSES.map(c => [c.code, c.name_zh]));
export const SG_LABEL_MAP: Record<string, string> = Object.fromEntries(SG_FUNCTIONS.map(f => [f.code, f.name_zh]));
export const ZONE_LABEL_MAP: Record<string, string> = Object.fromEntries(SUBJECT_ZONES.map(z => [z.code, z.name_zh]));
export const AUDIO_MODE_LABELS: Record<AudioMode, string> = {
  BGM_ONLY: "纯BGM",
  VOICEOVER: "配音旁白",
  LIVE_SPEECH: "真人同期声",
};
export const REUSABILITY_LABELS: Record<Reusability, string> = {
  STANDALONE: "独立复用",
  CONTEXT_BOUND: "依赖前文语境",
};
export const TRIMMABLE_LABELS: Record<Trimmable, string> = {
  CORE: "核心保留",
  OPTIONAL: "可裁剪",
};
export const CUT_TYPE_LABELS: Record<CutType, string> = {
  HARD_CUT: "硬切换景",
  JUMP_CUT: "同景跳切",
  LONG_TAKE: "一镜长镜头",
  MISSED_RECOVERED: "补漏硬切",
};

export interface SemanticMarker {
  time_sec: number;
  frame: number;
  from_func: SGCode;
  to_func: SGCode;
  desc: string;
}

export interface V1Shot {
  index: number;
  start_frame: number;
  end_frame: number;
  start_sec: number;
  end_sec: number;
  shot_type: CutType;
  sg_function: SGCode;
  subject_zone?: string;
  canonical_intent?: string;
  slot_key?: string;
  replace_policy?: ReplacePolicy;
  action_tags: string[];
  semantic_markers: SemanticMarker[];
  visual_summary: string;
  vo_text: string;
  confidence: number;
  scene_score: number;
}

export interface V1ShotGroup {
  id: string;
  sg_function: SGCode;
  subject_zone: string;
  canonical_intent: string;
  slot_key: string;
  replace_policy: ReplacePolicy;
  title: string;
  start_frame: number;
  end_frame: number;
  start_sec: number;
  end_sec: number;
  action_tags: string[];
  trimmable: Trimmable;
  asset_pack: string | null;
  cluster_reason: string;
  shot_indices: number[];
  confidence: number;
  needs_review: boolean;
  reasons: string[];
  doubts: string[];
}

export interface V1Framework {
  id: string;
  fw_class: FWCode;
  fw_subform: string;
  title: string;
  start_frame: number;
  end_frame: number;
  start_sec: number;
  end_sec: number;
  persona: string;
  persona_role: PersonaRole;
  audio_mode: AudioMode;
  visual_pack: string;
  is_aigc: boolean;
  has_festival_timing: boolean;
  festival_tag: string;
  context_dependent: boolean;
  has_price_mechanism?: boolean;
  reusability: Reusability;
  boundary_reason: string;
  confidence: number;
  needs_review: boolean;
  reasons: string[];
  doubts: string[];
  groups: V1ShotGroup[];
}

export interface V1Summary {
  framework_count: number;
  group_count: number;
  shot_count: number;
  raw_candidate_count: number;
  fp_filtered_count: number;
  avg_confidence: number;
  auto_passed: boolean;
  needs_review: boolean;
  review_count: number;
  engine_version: string;
  confirmed_by_human?: boolean;
}

export interface V1AnalysisPayload {
  version?: number;
  kind?: "analysis" | "draft" | "confirmed";
  schema_version: string;
  engine_version: string;
  fps: number;
  frame_count: number;
  duration_sec: number;
  raw_candidate_count: number;
  fp_filtered_log: { frame: number; time_sec: number; score: number; rule_id: string; reason: string }[];
  frameworks: V1Framework[];
  shots: V1Shot[];
  auto_passed: boolean;
  needs_review: boolean;
  summary: V1Summary;
}

export interface V1ReviewResponse {
  cut_version: number;
  version: number;
  kind: "analysis" | "draft" | "confirmed" | null;
  engine_version: string;
  confidence_threshold: number;
  current: V1AnalysisPayload | null;
  history: {
    version: number;
    cut_version: number;
    kind: string;
    analysis: number | null;
    restored_from: number | null;
    created_at: string;
  }[];
  suggest_job: { id: number; status: string; progress: number } | null;
}

export function subformsFor(fwClass: FWCode) {
  return FW_CLASSES.find(c => c.code === fwClass)?.sub_forms ?? [];
}

export function fwMeta(code: string) {
  return FW_CLASSES.find(c => c.code === code) ?? FW_CLASSES[0];
}

export function sgMeta(code: string) {
  return SG_FUNCTIONS.find(f => f.code === code) ?? SG_FUNCTIONS[2];
}
