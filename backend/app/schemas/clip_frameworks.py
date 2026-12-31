"""红脉工坊 v1.1 跨品牌双轨框架校对 Schema（6 大运营框架 + 三维标准替换指纹 + 防穿帮资格）。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

FWCode = Literal[
    "FW_NARRATION",
    "FW_RECOMMEND",
    "FW_ONE_TAKE",
    "FW_INTERVIEW",
    "FW_PROMO",
    "FW_DRAMA",
    # Backwards-compat read legacy v1.0 payloads
    "FW_HOOK",
    "FW_GENERIC",
    "FW_UGC",
    "FW_KOL",
    "FW_CELEB",
    "FW_OUTRO",
]
SGCode = Literal["SG_HOOK", "SG_PAIN", "SG_PRODUCT", "SG_DEMO", "SG_COMPARE", "SG_PROOF", "SG_TRUST", "SG_CTA"]
PersonaRole = Literal["CELEBRITY", "KOL", "UGC", "EXPERT", "GENERIC"]
ReplacePolicy = Literal["FREE", "GROUP_ONLY", "LOCKED"]
AudioMode = Literal["BGM_ONLY", "VOICEOVER", "LIVE_SPEECH"]
Reusability = Literal["STANDALONE", "CONTEXT_BOUND"]
Trimmable = Literal["CORE", "OPTIONAL"]
CutType = Literal["HARD_CUT", "JUMP_CUT", "LONG_TAKE", "MISSED_RECOVERED"]


class FrameworkBase(BaseModel):
    model_config = ConfigDict(extra="ignore")

    cut_version: StrictInt = Field(gt=0)
    version: StrictInt = Field(ge=0)


class V1GroupIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    sg_function: SGCode
    subject_zone: str = "ZONE_FACE"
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
    asset_pack: str | None = None
    cluster_reason: str = ""
    shot_indices: list[int] = Field(min_length=1)
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    needs_review: bool = False
    reasons: list[str] = Field(default_factory=list)
    doubts: list[str] = Field(default_factory=list)


class V1FrameworkIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    fw_class: FWCode
    fw_subform: str
    title: str = Field(min_length=1, max_length=100)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    persona: str = "通用主体"
    persona_role: PersonaRole = "GENERIC"
    audio_mode: AudioMode = "VOICEOVER"
    visual_pack: str = "默认字幕包装"
    is_aigc: bool = False
    has_festival_timing: bool = False
    festival_tag: str = ""
    context_dependent: bool = False
    has_price_mechanism: bool = False
    reusability: Reusability = "STANDALONE"
    boundary_reason: str = ""
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    needs_review: bool = False
    reasons: list[str] = Field(default_factory=list)
    doubts: list[str] = Field(default_factory=list)
    groups: list[V1GroupIn] = Field(min_length=1)


class V1ShotIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    index: int = Field(ge=1)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    shot_type: CutType = "HARD_CUT"
    sg_function: SGCode = "SG_PRODUCT"
    subject_zone: str = "ZONE_FACE"
    canonical_intent: str = ""
    slot_key: str = ""
    replace_policy: ReplacePolicy = "FREE"
    action_tags: list[str] = Field(default_factory=list)
    semantic_markers: list[dict] = Field(default_factory=list)
    visual_summary: str = ""
    vo_text: str = ""
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    scene_score: float = 0.0


class V1SaveRequest(FrameworkBase):
    frameworks: list[V1FrameworkIn] = Field(min_length=1)
    shots: list[V1ShotIn] = Field(min_length=1)
    analysis: StrictInt | None = Field(default=None, gt=0)
    confirm: bool = False


class V1SuggestRequest(FrameworkBase):
    pass


class V1RestoreRequest(FrameworkBase):
    restore: StrictInt = Field(gt=0)
