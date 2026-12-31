"""Original segment helpers bridged directly from v1.2 multimodal framework payloads."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.services.clip_lab_storage import media_path
from app.services.v1_engine import catalog_v1
from app.services.v1_engine.taxonomy import normalize_fw_code

FW_TO_SECTION: dict[str, str] = {
    "FW_NARRATION": "narration",
    "FW_RECOMMEND": "kol",
    "FW_ONE_TAKE": "one_take",
    "FW_INTERVIEW": "interview",
    "FW_PROMO": "promo",
    "FW_DRAMA": "drama",
}


class OriginalRangeItem(BaseModel):
    kind: str
    fw_class: str = "FW_NARRATION"
    fw_subform: str = ""
    first_shot: int
    last_shot: int
    start_frame: int
    end_frame: int
    title: str = ""
    persona: str = ""
    persona_role: str = "GENERIC"
    audio_mode: str = "VOICEOVER"
    reusability: str = "STANDALONE"
    has_festival_timing: bool = False
    festival_tag: str = ""


def indices(source, revision) -> dict[int, int]:
    return {frame: i for i, frame in enumerate([0, *revision.cuts, source.stream_info["frame_count"]])}


def latest_group_job(db, source_id: int, *, ready: bool = False):
    return None


def classify(db, source, revision, job=None):
    return [], [], []


def ranges(db, source, revision) -> list[OriginalRangeItem]:
    if source is None or revision is None:
        return []
    payload = catalog_v1.latest_v1_payload(db, source.id, revision.id)
    if not isinstance(payload, dict):
        return []
    raw_fws = payload.get("frameworks") or []
    bounds = [0, *revision.cuts, int((source.stream_info or {}).get("frame_count") or 0)]
    n_shots = max(0, len(bounds) - 1)
    if not raw_fws or n_shots == 0:
        return []

    out: list[OriginalRangeItem] = []
    for fw in raw_fws:
        if not isinstance(fw, dict):
            continue
        fw_class, fw_subform = normalize_fw_code(fw.get("fw_class"), fw.get("fw_subform"))
        section = FW_TO_SECTION.get(fw_class, "narration")
        shot_indices: list[int] = []
        for g in fw.get("groups") or []:
            if isinstance(g, dict):
                for ix in g.get("shot_indices") or []:
                    try:
                        shot_indices.append(int(ix))
                    except (TypeError, ValueError):
                        continue
        if shot_indices:
            first_shot = max(1, min(shot_indices))
            last_shot = min(n_shots, max(shot_indices))
            start_frame = bounds[first_shot - 1]
            end_frame = bounds[last_shot]
        else:
            start_frame = int(fw.get("start_frame") or 0)
            end_frame = int(fw.get("end_frame") or 0)
            first_shot = next((i for i in range(1, n_shots + 1) if bounds[i] > start_frame), 1)
            last_shot = next((i for i in range(n_shots, 0, -1) if bounds[i - 1] < end_frame), n_shots)
        if end_frame <= start_frame:
            continue
        out.append(OriginalRangeItem(
            kind=section,
            fw_class=fw_class,
            fw_subform=fw_subform,
            first_shot=first_shot,
            last_shot=last_shot,
            start_frame=start_frame,
            end_frame=end_frame,
            title=str(fw.get("title") or ""),
            persona=str(fw.get("persona") or ""),
            persona_role=str(fw.get("persona_role") or "GENERIC"),
            audio_mode=str(fw.get("audio_mode") or "VOICEOVER"),
            reusability=str(fw.get("reusability") or "STANDALONE"),
            has_festival_timing=bool(fw.get("has_festival_timing") or fw.get("has_price_mechanism")),
            festival_tag=str(fw.get("festival_tag") or ""),
        ))
    out.sort(key=lambda r: (r.start_frame, r.end_frame))
    return out


def asset_path(source, item) -> Path:
    return media_path(
        f"OriginalSegments/{source.brand_id}/{source.spu_id}/{source.id}/"
        f"{item.kind}_{item.start_frame}_{item.end_frame}.mp4"
    )


def available(source, item) -> bool:
    path = asset_path(source, item)
    return path.is_file() and path.stat().st_size > 0


def enqueue(db, source, revision) -> None:
    """No-op under v1.2 engine; whole frameworks are indexed directly in catalog_v1."""
    return None


def backfill(db) -> None:
    return None


def publish(source, revision, payload, progress) -> dict[str, Any]:
    return {"segments": []}
