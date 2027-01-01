"""红脉工坊 v1.1 跨品牌运营直观框架规范 & 标准替换指纹唯一单一事实源。

核心设计：
- L3 框架（6 大运营大白话主形式，默认片头/片中/片尾全位置自由拼装）：
  FW_NARRATION (N段式口播) / FW_RECOMMEND (KOL/KOC推荐) / FW_ONE_TAKE (一镜到底) /
  FW_INTERVIEW (街头采访) / FW_PROMO (福利促销) / FW_DRAMA (微剧情)
- 主体身份（persona_role）：明星 / 达人 / 素人 / 专家/主理人 / 通用
- 3 个自动提示标：含节日/大促时效、含AIGC、依赖前文语境
- L2 / L1 标准替换指纹：`slot_key = "{sg_function}|{subject_zone}|{canonical_intent}"`
- 三级防穿帮替换资格：`FREE` (单镜/组自由换) / `GROUP_ONLY` (仅整组互换) / `LOCKED` (口型/情节锁定)
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SPEC_PATH = Path(__file__).resolve().parent / "taxonomy_and_rules.json"
ENGINE_VERSION = "v1.2-hd-asr"
CONFIDENCE_AUTO_PASS_THRESHOLD = 0.80
VIRAL_HOOK_INTENTS: tuple[str, ...] = ("颜值氛围", "猎奇反差")

FWCode = Literal[
    "FW_NARRATION",
    "FW_RECOMMEND",
    "FW_ONE_TAKE",
    "FW_INTERVIEW",
    "FW_PROMO",
    "FW_DRAMA",
]
SGCode = Literal[
    "SG_HOOK",
    "SG_PAIN",
    "SG_PRODUCT",
    "SG_DEMO",
    "SG_COMPARE",
    "SG_PROOF",
    "SG_TRUST",
    "SG_CTA",
]
PersonaRole = Literal["CELEBRITY", "KOL", "KOC", "UGC", "EXPERT", "GENERIC"]
SubjectZone = Literal[
    "ZONE_PRODUCT",
    "ZONE_TEXTURE",
    "ZONE_EYE_LASH",
    "ZONE_BROW",
    "ZONE_UNDER_EYE",
    "ZONE_TZONE_NOSE",
    "ZONE_LIP",
    "ZONE_FACE",
    "ZONE_HAND_ARM",
    "ZONE_PACK_DEAL",
]
ReplacePolicy = Literal["FREE", "GROUP_ONLY", "LOCKED"]
CutType = Literal["HARD_CUT", "JUMP_CUT", "LONG_TAKE", "MISSED_RECOVERED"]
AudioMode = Literal["BGM_ONLY", "VOICEOVER", "LIVE_SPEECH"]
Reusability = Literal["STANDALONE", "CONTEXT_BOUND"]
Trimmable = Literal["CORE", "OPTIONAL"]
FPRuleId = Literal[
    "FP_BURST_CLUSTER",
    "FP_VFX_FLASH_FADE",
    "FP_OVERLAY_PROP_PIP",
    "FP_CAMERA_PAN",
]

FW_CLASSES_V11: list[dict[str, Any]] = [
    {
        "code": "FW_NARRATION",
        "name_zh": "N段式口播",
        "color": "#2563eb",
        "bg": "#eff6ff",
        "typical_duration": "20–60s",
        "role": "后期旁白/配音串联多画面卖点（支持段内局部换画面）",
        "sub_forms": [
            {"code": "FAST_PITCH", "name_zh": "高频快切", "example": "密集串联开箱/微距/实操/效果"},
            {"code": "LISTICLE", "name_zh": "多维卖点", "example": "第一/第二/第三结构化卖点拆解"},
            {"code": "PERSONIFIED", "name_zh": "拟人自述", "example": "产品第一人称口吻种草"},
        ],
    },
    {
        "code": "FW_RECOMMEND",
        "name_zh": "KOL/KOC推荐",
        "color": "#7c3aed",
        "bg": "#f5f3ff",
        "typical_duration": "15–120s",
        "role": "有明确主体身份的真实推荐口播（明星/达人/素人/专家在身份字段细分）",
        "sub_forms": [
            {"code": "DEEP_REVIEW", "name_zh": "深度测评", "example": "达人长段干货拆解与实测"},
            {"code": "TUTORIAL", "name_zh": "保姆教学", "example": "分步骤上妆/护肤演示教学"},
            {"code": "REPURCHASE", "name_zh": "复购口碑", "example": "空管空瓶/多次回购证言"},
            {"code": "ENDORSE", "name_zh": "口播背书", "example": "明星/达人/专家出镜推荐"},
        ],
    },
    {
        "code": "FW_ONE_TAKE",
        "name_zh": "一镜到底",
        "color": "#0d9488",
        "bg": "#f0fdfa",
        "typical_duration": "6–45s",
        "role": "无硬切连续实拍，可放片头/片中/片尾自由拼装（内部默认锁定防拆散）",
        "sub_forms": [
            {"code": "CONTRAST_TAKE", "name_zh": "猎奇反差一镜", "example": "大叔/帅哥单眼刷睫毛等强反差长镜"},
            {"code": "DEMO_TAKE", "name_zh": "实操演示一镜", "example": "素人/空姐实时点拍或调膜上脸"},
            {"code": "AMBIENCE_FLIP", "name_zh": "氛围反转一镜", "example": "纯BGM高颜值单眼/半脸反转"},
            {"code": "HOOK_TAKE", "name_zh": "悬念前贴一镜", "example": "车内短悬念/AIGC 一镜强抓停"},
        ],
    },
    {
        "code": "FW_INTERVIEW",
        "name_zh": "街头采访",
        "color": "#0891b2",
        "bg": "#ecfeff",
        "typical_duration": "15–45s",
        "role": "现场问答或多路人轮流反馈口碑（默认整段保护）",
        "sub_forms": [
            {"code": "STREET_QA", "name_zh": "街采口碑", "example": "街头多路人采访评价"},
            {"code": "MULTI_VOICES", "name_zh": "多路人实测", "example": "多人群素颜/持妆真实反馈"},
        ],
    },
    {
        "code": "FW_PROMO",
        "name_zh": "福利促销",
        "color": "#ea580c",
        "bg": "#fff7ed",
        "typical_duration": "10–35s",
        "role": "独立福利机制、礼盒套组、赠品堆头或直播间倒钩",
        "sub_forms": [
            {"code": "STACK_DEAL", "name_zh": "大促堆头", "example": "23件超级堆头+机制算账迫单"},
            {"code": "GIFT_BOX", "name_zh": "礼盒套组", "example": "礼盒开盖多支/多盒套组展示"},
            {"code": "LIVE_HOOK", "name_zh": "直播间引流", "example": "限时福利引导进直播间"},
        ],
    },
    {
        "code": "FW_DRAMA",
        "name_zh": "微剧情",
        "color": "#e11d48",
        "bg": "#fff1f2",
        "typical_duration": "10–50s",
        "role": "人物互动、冲突反转或情景短剧（默认整段保护对白情节）",
        "sub_forms": [
            {"code": "PAIN_SKIT", "name_zh": "痛点情景", "example": "早八通勤/约会翻车痛点剧情"},
            {"code": "SUSPENSE_TWIST", "name_zh": "悬念反转", "example": "先抑后扬或意外反转剧情"},
            {"code": "DIALOGUE_SKIT", "name_zh": "人物对话", "example": "闺蜜/情侣/职场互动对话"},
        ],
    },
]

PERSONA_ROLE_LABELS: dict[str, str] = {
    "CELEBRITY": "明星",
    "KOL": "达人",
    "KOC": "KOC/种草达人",
    "UGC": "素人",
    "EXPERT": "专家/主理人",
    "GENERIC": "通用主体",
}

SUBJECT_ZONE_LABELS: dict[str, str] = {
    "ZONE_PRODUCT": "产品本体·刷头",
    "ZONE_TEXTURE": "膏体·质地·膜粉",
    "ZONE_EYE_LASH": "眼部·睫毛",
    "ZONE_BROW": "眉部",
    "ZONE_UNDER_EYE": "眼下·泪沟·黑眼圈",
    "ZONE_TZONE_NOSE": "T区·鼻翼·毛孔",
    "ZONE_LIP": "唇部",
    "ZONE_FACE": "全脸·半脸",
    "ZONE_HAND_ARM": "手背·手臂实测",
    "ZONE_PACK_DEAL": "礼盒·堆头·场景",
}

REPLACE_POLICY_LABELS: dict[str, str] = {
    "FREE": "自由替换",
    "GROUP_ONLY": "仅整组互换",
    "LOCKED": "口型/情节锁定",
}

FESTIVAL_EXAMPLES: list[str] = ["双十一", "双十二", "年终大促", "年终宠粉", "双旦", "跨年", "圣诞", "618", "女神节"]

# Legacy v1.0 -> v1.1 lossless framework mapping
LEGACY_FW_MAP: dict[str, tuple[str, str]] = {
    "FW_GENERIC": ("FW_NARRATION", "FAST_PITCH"),
    "FW_KOL": ("FW_RECOMMEND", "DEEP_REVIEW"),
    "FW_CELEB": ("FW_RECOMMEND", "ENDORSE"),
    "FW_UGC": ("FW_RECOMMEND", "REPURCHASE"),
    "FW_HOOK": ("FW_ONE_TAKE", "HOOK_TAKE"),
    "FW_OUTRO": ("FW_ONE_TAKE", "AMBIENCE_FLIP"),
    "FW_PROMO": ("FW_PROMO", "STACK_DEAL"),
}


@lru_cache(maxsize=1)
def load_spec() -> dict[str, Any]:
    return json.loads(SPEC_PATH.read_text(encoding="utf-8"))


def get_fw_map() -> dict[str, dict[str, Any]]:
    return {c["code"]: c for c in FW_CLASSES_V11}


def get_sg_map() -> dict[str, dict[str, Any]]:
    return {f["code"]: f for f in load_spec()["l2_shot_groups"]["functions"]}


def get_subform_map() -> dict[str, dict[str, str]]:
    return {cls["code"]: {sf["code"]: sf["name_zh"] for sf in cls["sub_forms"]} for cls in FW_CLASSES_V11}


FW_LABELS: dict[str, str] = {c["code"]: c["name_zh"] for c in FW_CLASSES_V11}
SG_LABELS: dict[str, str] = {k: v["name_zh"] for k, v in get_sg_map().items()}
SUBFORM_LABELS: dict[str, str] = {
    sf["code"]: sf["name_zh"] for cls in FW_CLASSES_V11 for sf in cls["sub_forms"]
}
CUT_TYPE_LABELS: dict[str, str] = {
    c["code"]: c["name_zh"] for c in load_spec()["l1_cut_rules"]["cut_types"]
}
FP_RULE_LABELS: dict[str, str] = {
    r["rule_id"]: r["name_zh"] for r in load_spec()["l1_cut_rules"]["false_positive_rules"]
}

AUDIO_MODE_LABELS: dict[str, str] = {
    "BGM_ONLY": "纯BGM",
    "VOICEOVER": "配音旁白",
    "LIVE_SPEECH": "真人同期声",
}
REUSABILITY_LABELS: dict[str, str] = {
    "STANDALONE": "独立复用",
    "CONTEXT_BOUND": "依赖前文语境",
}
TRIMMABLE_LABELS: dict[str, str] = {
    "CORE": "核心保留",
    "OPTIONAL": "可裁剪",
}

FORBIDDEN_CATEGORIES = {"未分类", "未识别", "unknown", "other", "其他", "待定", ""}


def normalize_fw_code(raw_code: str | None, raw_subform: str | None = None) -> tuple[str, str]:
    """Map v1.0 legacy codes or Chinese names seamlessly to v1.1 6-class codes."""
    code = str(raw_code or "").strip()
    if code in FW_LABELS:
        return code, normalize_subform(code, raw_subform)
    if code in LEGACY_FW_MAP:
        mapped_fw, mapped_sf = LEGACY_FW_MAP[code]
        if raw_subform and raw_subform in get_subform_map().get(mapped_fw, {}):
            return mapped_fw, raw_subform
        return mapped_fw, mapped_sf
    # Match by Chinese name
    for c in FW_CLASSES_V11:
        if c["name_zh"] == code:
            return c["code"], normalize_subform(c["code"], raw_subform)
    return "FW_NARRATION", "FAST_PITCH"


def normalize_persona_role(raw_role: str | None, legacy_fw: str | None = None, persona: str = "") -> str:
    val = str(raw_role or "").strip().upper()
    if val in PERSONA_ROLE_LABELS:
        return val
    # Chinese lookup
    for code, zh in PERSONA_ROLE_LABELS.items():
        if zh == str(raw_role or "").strip():
            return code
    if legacy_fw == "FW_CELEB":
        return "CELEBRITY"
    if legacy_fw == "FW_KOL":
        return "KOL"
    if legacy_fw == "FW_UGC":
        return "UGC"
    p = (persona or "").strip()
    if any(k in p for k in ("明星", "艺人", "徐艺洋", "包文婧", "陈紫函", "吴昕", "孙怡", "毛林林")):
        return "CELEBRITY"
    if any(k in p for k in ("专家", "医生", "配方师", "化妆师", "主理人", "研发")):
        return "EXPERT"
    if any(k in p for k in ("素人", "路人", "空姐", "学生", "消费者", "宝妈")):
        return "UGC"
    if any(k in p for k in ("KOC", "koc", "种草")):
        return "KOC"
    if any(k in p for k in ("达人", "博主", "KOL", "痞幼")):
        return "KOL"
    return "GENERIC"


def normalize_subject_zone(raw_zone: str | None, hint_text: str = "") -> str:
    val = str(raw_zone or "").strip().upper()
    if val in SUBJECT_ZONE_LABELS:
        return val
    for code, zh in SUBJECT_ZONE_LABELS.items():
        if zh == str(raw_zone or "").strip() or str(raw_zone or "").strip() in zh:
            return code
    text = f"{raw_zone or ''} {hint_text or ''}"
    rules = [
        ("ZONE_UNDER_EYE", ("眼下", "泪沟", "黑眼圈", "眼袋", "卧蚕", "眼纹", "眼膜")),
        ("ZONE_EYE_LASH", ("睫毛", "眼线", "美瞳", "眨眼", "太阳花", "眼妆", "内眼线", "下至")),
        ("ZONE_BROW", ("眉", "染眉")),
        ("ZONE_TZONE_NOSE", ("鼻", "T区", "毛孔", "黑头", "白头", "小气泡", "出油", "草莓鼻")),
        ("ZONE_LIP", ("唇", "口红", "唇釉")),
        ("ZONE_HAND_ARM", ("手背", "手臂", "手部", "揉搓", "搓揉", "试色")),
        ("ZONE_TEXTURE", ("膏体", "质地", "拉丝", "膜粉", "搅拌", "调膜", "纤维", "成分", "粉质")),
        ("ZONE_PACK_DEAL", ("堆头", "礼盒", "套组", "赠品", "购物车", "包装盒", "开箱", "机制", "陈列")),
        ("ZONE_PRODUCT", ("刷头", "笔尖", "管身", "外观", "双头", "产品特写", "瓶身")),
    ]
    for code, kws in rules:
        if any(k in text for k in kws):
            return code
    return "ZONE_FACE"


def normalize_replace_policy(raw_policy: str | None, fw_class: str = "FW_NARRATION", sg_function: str = "SG_PRODUCT") -> str:
    if fw_class in ("FW_ONE_TAKE", "FW_DRAMA", "FW_INTERVIEW"):
        return "LOCKED"
    val = str(raw_policy or "").strip().upper()
    if fw_class == "FW_NARRATION":
        return "GROUP_ONLY" if val == "GROUP_ONLY" else "FREE"
    if val in REPLACE_POLICY_LABELS:
        return val
    if sg_function == "SG_COMPARE":
        return "GROUP_ONLY"
    if sg_function in ("SG_TRUST",):
        return "LOCKED"
    return "FREE"


def normalize_canonical_intent(raw_intent: str | None, fallback_title: str = "", sg_function: str = "SG_PRODUCT") -> str:
    candidate = str(raw_intent or "").strip()
    candidate = re.sub(r"[|｜\s]+", "", candidate)
    if candidate and candidate.lower() not in FORBIDDEN_CATEGORIES:
        return candidate[:20]
    fb = re.sub(r"[|｜\s]+", "", str(fallback_title or "").strip())
    if fb and fb.lower() not in FORBIDDEN_CATEGORIES:
        return fb[:20]
    return SG_LABELS.get(sg_function, "产品呈现")


def build_slot_key(sg_function: str, subject_zone: str, canonical_intent: str) -> str:
    return f"{sg_function}|{subject_zone}|{canonical_intent}"


def public_taxonomy() -> dict[str, Any]:
    spec = load_spec()
    return {
        "version": "1.1.0",
        "engine_version": ENGINE_VERSION,
        "confidence_threshold": CONFIDENCE_AUTO_PASS_THRESHOLD,
        "frameworks": FW_CLASSES_V11,
        "persona_roles": [{"code": k, "name_zh": v} for k, v in PERSONA_ROLE_LABELS.items()],
        "subject_zones": [{"code": k, "name_zh": v} for k, v in SUBJECT_ZONE_LABELS.items()],
        "replace_policies": [{"code": k, "name_zh": v} for k, v in REPLACE_POLICY_LABELS.items()],
        "festival_examples": FESTIVAL_EXAMPLES,
        "shot_groups": spec["l2_shot_groups"]["functions"],
        "cut_types": spec["l1_cut_rules"]["cut_types"],
        "fp_rules": spec["l1_cut_rules"]["false_positive_rules"],
        "audio_modes": AUDIO_MODE_LABELS,
        "reusability": REUSABILITY_LABELS,
        "trimmable": TRIMMABLE_LABELS,
    }


def default_subform(fw_code: str) -> str:
    cls = get_fw_map().get(fw_code)
    if not cls or not cls.get("sub_forms"):
        return "FAST_PITCH"
    return cls["sub_forms"][0]["code"]


def normalize_subform(fw_code: str, subform: str | None) -> str:
    valid = get_subform_map().get(fw_code, {})
    if subform and subform in valid:
        return subform
    if subform:
        for code, zh in valid.items():
            if zh == subform.strip():
                return code
    return default_subform(fw_code)


def clean_action_tags(tags: list[str] | None, fallback_title: str = "", visual_summary: str = "") -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags or []:
        val = str(raw).strip()
        if not val or val.lower() in FORBIDDEN_CATEGORIES:
            continue
        if len(val) > 24:
            val = val[:24]
        if val not in seen:
            seen.add(val)
            out.append(val)
    if not out:
        for candidate in (fallback_title, visual_summary):
            val = str(candidate).strip().replace(" ", "")
            if val and val.lower() not in FORBIDDEN_CATEGORIES:
                out.append(val[:16])
                break
    return out or ["画面呈现"]


class SemanticMarker(BaseModel):
    model_config = ConfigDict(extra="ignore")

    time_sec: float = Field(ge=0)
    frame: int = Field(ge=0)
    from_func: SGCode
    to_func: SGCode
    desc: str = Field(min_length=1, max_length=200)


class FilteredCut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    frame: int = Field(ge=0)
    time_sec: float = Field(ge=0)
    score: float = Field(default=0.0, ge=0)
    rule_id: FPRuleId
    reason: str = Field(default="", max_length=240)


class V1Shot(BaseModel):
    model_config = ConfigDict(extra="ignore")

    index: int = Field(ge=1)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    shot_type: CutType = "HARD_CUT"
    sg_function: SGCode = "SG_PRODUCT"
    subject_zone: SubjectZone = "ZONE_FACE"
    canonical_intent: str = ""
    slot_key: str = ""
    replace_policy: ReplacePolicy = "FREE"
    action_tags: list[str] = Field(default_factory=list)
    semantic_markers: list[SemanticMarker] = Field(default_factory=list)
    visual_summary: str = Field(default="", max_length=300)
    vo_text: str = Field(default="", max_length=500)
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    scene_score: float = Field(default=0.0, ge=0.0)
    visual_group_id: str = Field(default="", max_length=64)
    copies: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce_legacy(cls, data: Any) -> Any:
        if isinstance(data, dict):
            d = dict(data)
            sg = str(d.get("sg_function") or "SG_PRODUCT")
            if sg not in SG_LABELS:
                sg = "SG_PRODUCT"
            d["sg_function"] = sg
            hint = f"{d.get('visual_summary', '')} {' '.join(d.get('action_tags') or [])}"
            d["subject_zone"] = normalize_subject_zone(d.get("subject_zone"), hint)
            d["canonical_intent"] = normalize_canonical_intent(d.get("canonical_intent"), d.get("visual_summary", ""), sg)
            d["slot_key"] = build_slot_key(sg, d["subject_zone"], d["canonical_intent"])
            rp = str(d.get("replace_policy") or "FREE").upper()
            if rp not in REPLACE_POLICY_LABELS:
                rp = "FREE"
            d["replace_policy"] = rp
            return d
        return data

    @model_validator(mode="after")
    def _ensure_valid_bounds(self) -> "V1Shot":
        if self.end_frame <= self.start_frame:
            raise ValueError(f"Shot S{self.index:02d} end_frame must be > start_frame")
        self.action_tags = clean_action_tags(self.action_tags, self.canonical_intent, self.visual_summary)
        self.slot_key = build_slot_key(self.sg_function, self.subject_zone, self.canonical_intent)
        return self


class V1ShotGroup(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=32)
    sg_function: SGCode
    subject_zone: SubjectZone = "ZONE_FACE"
    canonical_intent: str = ""
    slot_key: str = ""
    replace_policy: ReplacePolicy = "FREE"
    title: str = Field(min_length=1, max_length=80)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    action_tags: list[str] = Field(default_factory=list)
    trimmable: Trimmable = "CORE"
    asset_pack: str | None = Field(default=None, max_length=64)
    cluster_reason: str = Field(default="", max_length=300)
    shot_indices: list[int] = Field(min_length=1)
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    needs_review: bool = False
    reasons: list[str] = Field(default_factory=list)
    doubts: list[str] = Field(default_factory=list)

    visual_group_id: str = Field(default="", max_length=64)
    copies: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce_fields(cls, data: Any) -> Any:
        if isinstance(data, dict):
            d = dict(data)
            sg = str(d.get("sg_function") or "SG_PRODUCT")
            if sg not in SG_LABELS:
                sg = "SG_PRODUCT"
            d["sg_function"] = sg
            hint = f"{d.get('title', '')} {' '.join(d.get('action_tags') or [])}"
            d["subject_zone"] = normalize_subject_zone(d.get("subject_zone"), hint)
            d["canonical_intent"] = normalize_canonical_intent(d.get("canonical_intent"), d.get("title", ""), sg)
            d["slot_key"] = build_slot_key(sg, d["subject_zone"], d["canonical_intent"])
            rp = str(d.get("replace_policy") or "FREE").upper()
            if rp not in REPLACE_POLICY_LABELS:
                rp = "GROUP_ONLY" if sg == "SG_COMPARE" else "FREE"
            d["replace_policy"] = rp
            return d
        return data

    @model_validator(mode="after")
    def _normalize(self) -> "V1ShotGroup":
        if self.end_frame <= self.start_frame:
            raise ValueError(f"Group {self.id} end_frame must be > start_frame")
        self.action_tags = clean_action_tags(self.action_tags, self.canonical_intent, self.title)
        self.slot_key = build_slot_key(self.sg_function, self.subject_zone, self.canonical_intent)
        if self.confidence < CONFIDENCE_AUTO_PASS_THRESHOLD or self.doubts:
            self.needs_review = True
        return self


class V1Framework(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=32)
    fw_class: FWCode
    fw_subform: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=100)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    persona: str = Field(default="通用主体", max_length=64)
    persona_role: PersonaRole = "GENERIC"
    audio_mode: AudioMode = "VOICEOVER"
    visual_pack: str = Field(default="默认字幕包装", max_length=120)
    has_burned_subtitle: bool = True
    subtitle_style: dict[str, Any] = Field(default_factory=dict)
    is_aigc: bool = False
    has_festival_timing: bool = False
    festival_tag: str = Field(default="", max_length=40)
    context_dependent: bool = False
    # Kept optional for backwards-compatibility reading v1.0 payloads
    has_price_mechanism: bool = False
    reusability: Reusability = "STANDALONE"
    boundary_reason: str = Field(default="", max_length=300)
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    needs_review: bool = False
    reasons: list[str] = Field(default_factory=list)
    doubts: list[str] = Field(default_factory=list)
    groups: list[V1ShotGroup] = Field(min_length=1)
    visual_group_id: str = Field(default="", max_length=64)
    copies: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce_legacy(cls, data: Any) -> Any:
        if isinstance(data, dict):
            d = dict(data)
            legacy_fw = str(d.get("fw_class") or d.get("fw_code") or "FW_NARRATION")
            fw_code, subform = normalize_fw_code(legacy_fw, str(d.get("fw_subform") or d.get("sub_form") or ""))
            d["fw_class"] = fw_code
            d["fw_subform"] = subform
            d["persona_role"] = normalize_persona_role(d.get("persona_role"), legacy_fw, str(d.get("persona") or ""))
            if "has_festival_timing" not in d and d.get("has_price_mechanism"):
                d["has_festival_timing"] = True
            ft = str(d.get("festival_tag") or "").strip()
            if ft:
                d["has_festival_timing"] = True
            d["festival_tag"] = ft[:40]
            if "context_dependent" not in d:
                d["context_dependent"] = (d.get("reusability") == "CONTEXT_BOUND")
            return d
        return data

    @model_validator(mode="after")
    def _normalize(self) -> "V1Framework":
        if self.end_frame <= self.start_frame:
            raise ValueError(f"Framework {self.id} end_frame must be > start_frame")
        self.fw_subform = normalize_subform(self.fw_class, self.fw_subform)
        if not self.persona.strip():
            self.persona = "通用主体"
        if self.festival_tag:
            self.has_festival_timing = True
        self.reusability = "CONTEXT_BOUND" if self.context_dependent else "STANDALONE"
        self.has_price_mechanism = self.has_festival_timing
        if self.confidence < CONFIDENCE_AUTO_PASS_THRESHOLD or self.doubts or any(g.needs_review for g in self.groups):
            self.needs_review = True
        return self


class V1AnalysisResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_version: str = "1.1.0"
    engine_version: str = ENGINE_VERSION
    brand_name: str = ""
    spu_name: str = ""
    fps: float = Field(gt=0)
    frame_count: int = Field(gt=0)
    duration_sec: float = Field(gt=0)
    raw_candidate_count: int = Field(default=0, ge=0)
    fp_filtered_log: list[FilteredCut] = Field(default_factory=list)
    frameworks: list[V1Framework] = Field(min_length=1)
    shots: list[V1Shot] = Field(min_length=1)
    auto_passed: bool = False
    needs_review: bool = False
    summary: dict[str, Any] = Field(default_factory=dict)
    hygiene: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _validate_timeline(self) -> "V1AnalysisResult":
        if self.shots[0].start_frame != 0:
            raise ValueError(f"First shot must start at frame 0, got {self.shots[0].start_frame}")
        if self.shots[-1].end_frame != self.frame_count:
            raise ValueError(f"Last shot must end at frame {self.frame_count}, got {self.shots[-1].end_frame}")
        for prev, curr in zip(self.shots, self.shots[1:]):
            if prev.end_frame != curr.start_frame:
                raise ValueError(f"Gap/overlap between shots S{prev.index:02d} and S{curr.index:02d}")

        if self.frameworks[0].start_frame != 0:
            raise ValueError(f"First framework must start at 0, got {self.frameworks[0].start_frame}")
        if self.frameworks[-1].end_frame != self.frame_count:
            raise ValueError(f"Last framework must end at {self.frame_count}, got {self.frameworks[-1].end_frame}")
        for prev_fw, curr_fw in zip(self.frameworks, self.frameworks[1:]):
            if prev_fw.end_frame != curr_fw.start_frame:
                raise ValueError(f"Gap/overlap between frameworks {prev_fw.id} and {curr_fw.id}")

        all_groups: list[V1ShotGroup] = []
        covered_shots: list[int] = []
        for fw in self.frameworks:
            if fw.groups[0].start_frame != fw.start_frame or fw.groups[-1].end_frame != fw.end_frame:
                raise ValueError(f"Groups in {fw.id} do not align with framework bounds")
            for prev_g, curr_g in zip(fw.groups, fw.groups[1:]):
                if prev_g.end_frame != curr_g.start_frame:
                    raise ValueError(f"Gap/overlap between groups {prev_g.id} and {curr_g.start_frame}")
            for g in fw.groups:
                all_groups.append(g)
                covered_shots.extend(g.shot_indices)

        expected_shots = [s.index for s in self.shots]
        if sorted(covered_shots) != expected_shots:
            raise ValueError(f"Group shot_indices must cover all shots exactly once: got {covered_shots}, expected {expected_shots}")

        any_review = any(fw.needs_review for fw in self.frameworks)
        self.needs_review = any_review
        self.auto_passed = not any_review
        avg_conf = round(sum(fw.confidence for fw in self.frameworks) / len(self.frameworks), 3)
        self.summary = {
            "framework_count": len(self.frameworks),
            "group_count": len(all_groups),
            "shot_count": len(self.shots),
            "raw_candidate_count": self.raw_candidate_count,
            "fp_filtered_count": len(self.fp_filtered_log),
            "avg_confidence": avg_conf,
            "auto_passed": self.auto_passed,
            "needs_review": self.needs_review,
            "review_count": sum(1 for fw in self.frameworks if fw.needs_review),
            "engine_version": self.engine_version,
        }
        return self
