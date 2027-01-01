"""Comprehensive tests for custom pre-processed video replacements."""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_db
from app.config import settings
from app.core.security import create_access_token
from app.models import (
    Base,
    Brand,
    BrandSpu,
    ClipAsset,
    ClipFrameworkRevision,
    ClipJob,
    ClipRevision,
    ClipSource,
    Role,
    User,
    utcnow_naive,
)
from app.models.clip_studio import ClipCustomReplacement, ClipLocks, ClipOutput
from app.schemas.clip_remix import Position, RemixPlan, Replacement
from app.seed import seed_database
from app.services import (
    clip_captions,
    clip_combinations,
    clip_custom_replace,
    clip_dialogue,
    clip_engine,
    clip_library_media as media,
    clip_media_cleanup,
    clip_outputs,
    clip_remix,
    clip_remix_media,
)
from app.services.clip_combinations import Pick, Space
from app.services.clip_lab_storage import media_path
from scripts import purge_deleted_clip_media


def _make_video(
    path: Path,
    duration_ms: int,
    *,
    fps: int = 25,
    width: int = 72,
    height: int = 128,
    color_rgb: tuple[int, int, int] = (40, 180, 90),
    audio_hz: float | None = 440.0,
) -> Path:
    ffmpeg = clip_engine._tool("ffmpeg")
    n_frames = max(2, round(duration_ms * fps / 1000))
    frames = np.zeros((n_frames, height, width, 3), dtype=np.uint8)
    frames[:, :, :, 0] = color_rgb[0]
    frames[:, :, :, 1] = color_rgb[1]
    frames[:, :, :, 2] = color_rgb[2]
    # Add a small moving stripe so frame progression is unmistakable
    for i in range(n_frames):
        x = (i * 3) % width
        frames[i, :, x:min(width, x + 4), :] = 250

    audio_args: list[str] = []
    wav_path = path.with_suffix(".wav")
    try:
        if audio_hz is not None:
            n_samples = round(n_frames / fps * 48000)
            t = np.arange(n_samples, dtype=np.float64) / 48000.0
            pcm = (np.sin(2.0 * np.pi * audio_hz * t) * 12000).astype("<i2")
            with wave.open(str(wav_path), "wb") as wf:
                wf.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                wf.writeframes(pcm.tobytes())
            audio_args = ["-i", str(wav_path), "-c:a", "aac", "-b:a", "128k"]
        subprocess.run(
            [
                ffmpeg, "-v", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", f"{width}x{height}",
                "-framerate", str(fps), "-i", "pipe:0",
                *audio_args,
                "-c:v", "libx264", "-preset", "ultrafast", "-g", "12", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", "-f", "mp4", str(path),
            ],
            input=frames.tobytes(),
            capture_output=True,
            check=True,
            timeout=60,
        )
    finally:
        wav_path.unlink(missing_ok=True)
    return path


def _mean_audio_hz(path: Path) -> float:
    ffmpeg = clip_engine._tool("ffmpeg")
    raw = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1"],
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout
    pcm = np.frombuffer(raw, dtype="<i2").astype(np.float64)
    if pcm.size < 4800:
        return 0.0
    # Zero-crossing frequency estimate on the dominant segment
    zero_crossings = np.sum(np.diff(np.signbit(pcm)))
    return float(zero_crossings * 48000 / (2 * len(pcm)))


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "CLIP_MEDIA_ROOT", str(tmp_path))
    monkeypatch.setattr(settings, "CLIP_LAB_DEV", True)
    monkeypatch.setattr(settings, "CLIP_SCRIPTS", True)

    db_file = tmp_path / "custom_replace.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False}, future=True)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    seed_database(db)

    from app import database as app_database
    from app.main import app

    monkeypatch.setattr(app_database, "SessionLocal", Session)

    def _override_db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db

    brand = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
    assert brand is not None
    spu = BrandSpu(brand_id=brand.id, name="睫毛膏", sort_order=1, is_active=True)
    db.add(spu)
    db.flush()

    ops_role = db.scalar(select(Role).where(Role.code == "operation_specialist"))
    assert ops_role is not None
    user = User(
        username="custom_tester",
        display_name="自定义测试员",
        password_hash="x",
        is_active=True,
        is_deleted=False,
    )
    user.roles.append(ops_role)
    user.brands.append(brand)
    db.add(user)
    db.commit()

    # Build a 9.60s source (3 shots x 3.20s = 80 frames each at 25fps -> 240 frames total)
    # Shot 1 (0-80) and Shot 2 (80-160) form a "kol" framework (0-160, 6.40s).
    # Shot 3 (160-240, 3.20s) is standalone narration shot.
    src_storage_key = f"Originals/{brand.id}/{spu.id}/main.video"
    src_abs = tmp_path / src_storage_key
    src_abs.parent.mkdir(parents=True, exist_ok=True)
    _make_video(src_abs, 9600, fps=25, width=72, height=128, color_rgb=(180, 50, 50), audio_hz=440.0)
    idx = clip_engine._index(src_abs)

    src = ClipSource(
        destination="benchmark",
        platform_code="kuaishou",
        brand_id=brand.id,
        spu_id=spu.id,
        original_name="原片_三镜.mp4",
        content_sha256=hashlib.sha256(b"main-video").hexdigest(),
        storage_key=src_storage_key,
        size_bytes=src_abs.stat().st_size,
        stream_info={
            "width": idx["width"],
            "height": idx["height"],
            "fps": idx["fps"],
            "duration_ms": idx["duration_ms"],
            "frame_count": idx["frame_count"],
            "has_audio": idx["has_audio"],
            "engine": idx["engine"],
        },
        created_by=user.id,
        version=1,
    )
    db.add(src)
    db.flush()
    work_key = f"FrameIndexes/{src.id}/wk1"
    work_abs = tmp_path / work_key
    work_abs.mkdir(parents=True, exist_ok=True)
    (work_abs / "index.json").write_text(json.dumps(idx), encoding="utf-8")
    # Save speech cues for all 3 shots
    cues = [
        {"start_sec": 0.2, "end_sec": 2.9, "text": "第一句口播测试", "speaker": "A"},
        {"start_sec": 3.4, "end_sec": 6.0, "text": "第二句口播测试", "speaker": "A"},
        {"start_sec": 6.6, "end_sec": 9.2, "text": "第三句口播测试", "speaker": "A"},
    ]
    (work_abs / "speech_cues.json").write_text(json.dumps(cues, ensure_ascii=False), encoding="utf-8")
    src.work_key = work_key

    rev = ClipRevision(
        source_id=src.id,
        version=1,
        kind="confirmed",
        cuts=[80, 160],
        created_by=user.id,
    )
    db.add(rev)
    db.flush()
    db.add(
        ClipJob(
            source_id=src.id,
            revision_id=rev.id,
            kind="analyze",
            status="ready",
            progress=100,
            created_by=user.id,
        )
    )
    # Seed a v1.2 ClipFrameworkRevision with a framework spanning 0-160 (shots 1~2)
    db.add(
        ClipFrameworkRevision(
            source_id=src.id,
            user_id=user.id,
            version=1,
            revision_id=rev.id,
            kind="confirmed",
            payload={
                "schema_version": "1.2",
                "fps": 25.0,
                "shots": [
                    {"index": 1, "start_frame": 0, "end_frame": 80, "vo_text": "第一句口播测试", "sg_function": "SG_HOOK"},
                    {"index": 2, "start_frame": 80, "end_frame": 160, "vo_text": "第二句口播测试", "sg_function": "SG_DEMO"},
                    {"index": 3, "start_frame": 160, "end_frame": 240, "vo_text": "第三句口播测试", "sg_function": "SG_CLOSE"},
                ],
                "frameworks": [
                    {
                        "fw_class": "FW_RECOMMEND",
                        "title": "达人推荐开头",
                        "start_frame": 0,
                        "end_frame": 160,
                        "start_sec": 0.0,
                        "end_sec": 6.4,
                        "has_burned_subtitle": True,
                        "groups": [
                            {"label": "达人推荐", "shot_indices": [1, 2], "sg_function": "SG_HOOK"},
                        ],
                    },
                    {
                        "fw_class": "FW_NARRATION",
                        "title": "产品收尾",
                        "start_frame": 160,
                        "end_frame": 240,
                        "start_sec": 6.4,
                        "end_sec": 9.6,
                        "has_burned_subtitle": True,
                        "groups": [
                            {"label": "产品特写", "shot_indices": [3], "sg_function": "SG_CLOSE"},
                        ],
                    },
                ],
            },
        )
    )
    db.commit()

    tok, _ = create_access_token(user.id, user.username, [r.code for r in user.roles])
    headers = {"Authorization": f"Bearer {tok}"}

    # Generate reusable donor clips in tmp_path
    clips_dir = tmp_path / "_donors"
    clips_dir.mkdir(parents=True, exist_ok=True)
    donors = {
        "speed_ok": _make_video(clips_dir / "speed_3460.mp4", 3460, color_rgb=(30, 200, 100), audio_hz=880.0),
        "long": _make_video(clips_dir / "long_5000.mp4", 5000, color_rgb=(50, 90, 220), audio_hz=880.0),
        "short": _make_video(clips_dir / "short_2100.mp4", 2100, color_rgb=(220, 180, 40), audio_hz=880.0),
        "silent": _make_video(clips_dir / "silent_3400.mp4", 3400, color_rgb=(120, 120, 120), audio_hz=None),
        "fw_audio": _make_video(clips_dir / "fw_5000.mp4", 5000, color_rgb=(40, 180, 200), audio_hz=1200.0),
    }

    client = TestClient(app)
    try:
        yield {
            "client": client,
            "db": db,
            "db_url": db_url,
            "tmp": tmp_path,
            "source": src,
            "user": user,
            "headers": headers,
            "donors": donors,
        }
    finally:
        app.dependency_overrides.pop(get_db, None)
        db.close()
        engine.dispose()


def _upload(client, headers, source_id: int, file_path: Path, slot_key: str, level: str):
    with file_path.open("rb") as f:
        return client.post(
            f"/api/v1/clip-lab/studio/sources/{source_id}/custom-replace/upload",
            headers=headers,
            data={"slot_key": slot_key, "level": level},
            files={"file": (file_path.name, f, "video/mp4")},
        )


def test_single_shot_original_audio_speed_trim_short_and_render(env):
    c, h, src, donors, db, tmp = (
        env["client"], env["headers"], env["source"], env["donors"], env["db"], env["tmp"]
    )
    # 1. 3.46s for 3.20s slot (1.08x) -> speed mode + save + real render keeping original audio
    up = _upload(c, h, src.id, donors["speed_ok"], "160-240", "shot")
    assert up.status_code == 200, up.text
    probe = up.json()
    assert probe["suggested_mode"] == "speed"
    assert 1.05 <= probe["ratio"] <= 1.12
    assert probe["has_audio"] is True

    saved = c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/160-240",
        headers=h,
        json={"audio_mode": "original", "has_subtitles": False, "trim_start_ms": 0, "trim_end_ms": None},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["audio_mode"] == "original"
    assert body["has_cover"] is True

    # Media endpoint supports Range requests
    r_media = c.get(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/160-240/media?kind=video",
        headers={**h, "Range": "bytes=0-127"},
    )
    assert r_media.status_code == 206
    r_cover = c.get(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/160-240/media?kind=cover",
        headers=h,
    )
    assert r_cover.status_code == 200 and r_cover.headers["content-type"].startswith("image/jpeg")

    # Plan includes the custom replacement and pins it
    plan_resp = c.post(f"/api/v1/clip-lab/studio/{src.id}/plan", headers=h, json={"editor": True})
    assert plan_resp.status_code == 200, plan_resp.text
    pdata = plan_resp.json()
    assert len(pdata["custom_replacements"]) == 1
    assert pdata["custom_replacements"][0]["slot_key"] == "160-240"

    # Real render verification: original audio preserved & duration matches 9.60s
    plan = RemixPlan.model_validate(pdata["plan"])
    inputs = clip_remix.Inputs(db, src)
    frozen = inputs.freeze(plan)
    out_dir = tmp / "_render_speed"
    out_dir.mkdir(parents=True, exist_ok=True)
    full, proxy = out_dir / "movie.mp4", out_dir / "preview.mp4"
    count = clip_remix_media.render(
        src, plan, frozen["clips"], full, proxy, lambda _p: None, main=inputs.main, inputs=inputs, result={}
    )
    assert count >= 240
    assert abs(clip_engine._index(full)["duration_ms"] - 9600) <= 60
    assert full.is_file() and proxy.is_file()
    hz = _mean_audio_hz(full)
    assert 380 <= hz <= 500  # Original 440Hz audio preserved

    # 2. 5.00s video for 3.20s slot -> trim mode; saving without trim returns 400; with trim 800..4000 succeeds
    up_long = _upload(c, h, src.id, donors["long"], "160-240", "shot")
    assert up_long.status_code == 200
    assert up_long.json()["suggested_mode"] == "trim"
    bad_save = c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/160-240",
        headers=h,
        json={"audio_mode": "original", "has_subtitles": False, "trim_start_ms": 0, "trim_end_ms": None},
    )
    assert bad_save.status_code == 400
    ok_trim = c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/160-240",
        headers=h,
        json={"audio_mode": "original", "has_subtitles": True, "trim_start_ms": 800, "trim_end_ms": 4000},
    )
    assert ok_trim.status_code == 200, ok_trim.text
    assert ok_trim.json()["has_subtitles"] is True
    # clip_captions.spoken() excludes shot 3 (160-240) when has_subtitles=True
    plan2 = RemixPlan.model_validate(
        c.post(f"/api/v1/clip-lab/studio/{src.id}/plan", headers=h, json={"editor": False}).json()["plan"]
    )
    cues = clip_captions.spoken(inputs.main.lines, plan2.positions)
    assert all(not (a >= 6400) for a, _b, _t, _o in cues)

    # 3. 2.10s video for 3.20s slot (< 0.8x) -> too_short, PUT returns 400
    up_short = _upload(c, h, src.id, donors["short"], "80-160", "shot")
    assert up_short.status_code == 200
    assert up_short.json()["suggested_mode"] == "too_short"
    bad_short = c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/80-160",
        headers=h,
        json={"audio_mode": "original", "has_subtitles": False, "trim_start_ms": 0, "trim_end_ms": None},
    )
    assert bad_short.status_code == 400


def test_single_shot_donor_audio_shift_and_dialogue_lock(env):
    c, h, src, donors, db, tmp = (
        env["client"], env["headers"], env["source"], env["donors"], env["db"], env["tmp"]
    )
    # Silent video + donor mode -> 400
    up_silent = _upload(c, h, src.id, donors["silent"], "160-240", "shot")
    assert up_silent.status_code == 200
    assert up_silent.json()["has_audio"] is False
    bad_donor = c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/160-240",
        headers=h,
        json={"audio_mode": "donor"},
    )
    assert bad_donor.status_code == 400

    # Audio 5.00s video + donor mode -> succeeds, shifts timeline (+1.80s), blocks covered main speech cues
    up_ok = _upload(c, h, src.id, donors["fw_audio"], "160-240", "shot")
    assert up_ok.status_code == 200
    ok_save = c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/160-240",
        headers=h,
        json={"audio_mode": "donor"},
    )
    assert ok_save.status_code == 200, ok_save.text
    pdata = c.post(f"/api/v1/clip-lab/studio/{src.id}/plan", headers=h, json={"editor": True}).json()
    # Cue 2 (6.6s~9.2s) is covered by custom donor audio and must be marked blocked
    assert pdata["speech"]["cues"]["main:2"]["blocked"] == "已改用替换素材原声，原片口播稿不生效"

    # Real render outputs 6.40s (original shots 1+2) + 5.00s (donor shot 3) = 11.40s (285 frames at 25fps)
    plan = RemixPlan.model_validate(pdata["plan"])
    inputs = clip_remix.Inputs(db, src)
    frozen = inputs.freeze(plan)
    out_dir = tmp / "_render_donor_shot"
    out_dir.mkdir(parents=True, exist_ok=True)
    full, proxy = out_dir / "movie.mp4", out_dir / "preview.mp4"
    count = clip_remix_media.render(
        src, plan, frozen["clips"], full, proxy, lambda _p: None, main=inputs.main, inputs=inputs, result={}
    )
    assert count == 285
    out_idx = clip_engine._index(full)
    assert abs(out_idx["duration_ms"] - 11400) <= 60


def test_framework_enforcement_parent_child_and_lock_mutual_exclusion(env):
    c, h, src, donors, db, tmp = (
        env["client"], env["headers"], env["source"], env["donors"], env["db"], env["tmp"]
    )
    # First add a custom replacement on child shot 1 (0-80)
    assert _upload(c, h, src.id, donors["speed_ok"], "0-80", "shot").status_code == 200
    assert c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/0-80",
        headers=h,
        json={"audio_mode": "original"},
    ).status_code == 200
    child_row = db.scalar(
        select(ClipCustomReplacement).where(
            ClipCustomReplacement.source_id == src.id, ClipCustomReplacement.slot_key == "0-80"
        )
    )
    child_file = media_path(child_row.storage_key)
    assert child_file.is_file()

    # Locking a custom-replaced slot returns 409
    locks_state = c.get(f"/api/v1/clip-lab/studio/{src.id}/locks", headers=h).json()
    pin_conflict = c.post(
        f"/api/v1/clip-lab/studio/{src.id}/locks",
        headers=h,
        json={"version": locks_state["version"], "key": "0-80"},
    )
    assert pin_conflict.status_code == 409

    # Silent video on framework returns suggested_mode="no_audio" and PUT returns 400
    up_silent = _upload(c, h, src.id, donors["silent"], "0-160", "framework")
    assert up_silent.status_code == 200
    assert up_silent.json()["suggested_mode"] == "no_audio"
    assert c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/0-160",
        headers=h,
        json={"audio_mode": "donor"},
    ).status_code == 400

    # Audio video on framework: original mode rejected with 400
    up_fw = _upload(c, h, src.id, donors["fw_audio"], "0-160", "framework")
    assert up_fw.status_code == 200
    assert up_fw.json()["suggested_mode"] == "donor"
    assert c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/0-160",
        headers=h,
        json={"audio_mode": "original"},
    ).status_code == 400

    # Saving framework without override_children returns 409
    assert c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/0-160",
        headers=h,
        json={"audio_mode": "donor", "override_children": False},
    ).status_code == 409
    assert child_file.is_file()

    # With override_children=True -> succeeds and physically deletes child's file
    ok_fw = c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/0-160",
        headers=h,
        json={"audio_mode": "donor", "override_children": True},
    )
    assert ok_fw.status_code == 200, ok_fw.text
    assert not child_file.exists()

    # Attempting to replace child while parent framework is replaced returns 409
    assert _upload(c, h, src.id, donors["speed_ok"], "80-160", "shot").status_code == 200
    child_blocked = c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/80-160",
        headers=h,
        json={"audio_mode": "original"},
    )
    assert child_blocked.status_code == 409

    # Real render of framework replacement: 5.00s donor + 3.20s shot 3 = 8.20s (205 frames)
    pdata = c.post(f"/api/v1/clip-lab/studio/{src.id}/plan", headers=h, json={"editor": False}).json()
    plan = RemixPlan.model_validate(pdata["plan"])
    inputs = clip_remix.Inputs(db, src)
    frozen = inputs.freeze(plan)
    out_dir = tmp / "_render_fw"
    out_dir.mkdir(parents=True, exist_ok=True)
    full, proxy = out_dir / "movie.mp4", out_dir / "preview.mp4"
    count = clip_remix_media.render(
        src, plan, frozen["clips"], full, proxy, lambda _p: None, main=inputs.main, inputs=inputs, result={}
    )
    assert count == 205
    assert abs(clip_engine._index(full)["duration_ms"] - 8200) <= 60


def test_batch_40_percent_overlap_exemption_for_large_custom_framework():
    # Framework occupies 60% of the movie (6000ms) and is exempt (user-specified).
    # Remaining 2 shots (2000ms each) have 3 distinct donor options each -> should yield >= 3 outputs.
    def _pick(start_f, end_f, ms, asset_id, src_id, *, exempt=False, pinned=False, repeat=0, whole=None):
        row = Position(
            first_shot=1,
            last_shot=1,
            start_frame=start_f,
            end_frame=end_f,
            start_ms=0.0,
            end_ms=float(ms),
            name="slot",
            speech="",
            requires=[],
            reason="",
            replacement=Replacement(
                whole=whole,
                asset_id=asset_id,
                source_id=src_id,
                version=1,
                original_name="m.mp4",
                name="m.mp4",
                original=False,
                segment=None,
                first_shot=1,
                last_shot=1,
                start_frame=0,
                end_frame=50,
                duration_ms=float(ms),
                speed=1.0,
                speech="",
                custom_id=999 if exempt else None,
            ),
        )
        return Pick(
            row=row,
            visual=f"v-{start_f}-{asset_id}",
            origins=frozenset(),
            repeat=repeat,
            pinned=pinned,
            whole=False,
            exempt=exempt,
        )

    fw_group = [_pick(0, 150, 6000, -999, 0, exempt=True, pinned=True, whole="kol")]
    slot_a = [_pick(150, 200, 2000, 10 + i, 100 + i) for i in range(3)]
    slot_b = [_pick(200, 250, 2000, 20 + i, 200 + i) for i in range(3)]

    space = Space([fw_group, slot_a, slot_b], history=[], max_inter_overlap=0.40)
    assert "0" in space.exempt_positions
    first = [fw_group[0], slot_a[0], slot_b[0]]
    batch = list(space.batch(first, [0], 3))
    assert len(batch) == 3
    for combo in batch:
        assert combo[0].row.replacement.custom_id == 999
    # Verify remaining slots have <= 40% pairwise overlap
    for i in range(len(batch)):
        for j in range(i + 1, len(batch)):
            d1 = clip_combinations.durations(batch[i], fixed_ats=space.fixed_ats, exempt_positions=space.exempt_positions)
            d2 = clip_combinations.durations(batch[j], fixed_ats=space.fixed_ats, exempt_positions=space.exempt_positions)
            assert clip_combinations.overlap(d1, d2) <= 0.40 + 1e-6


def test_physical_cleanup_respects_output_references_and_source_deletion(env):
    c, h, src, donors, db, tmp, user = (
        env["client"], env["headers"], env["source"], env["donors"], env["db"], env["tmp"], env["user"]
    )
    # 1. Direct delete removes files immediately when unreferenced
    assert _upload(c, h, src.id, donors["speed_ok"], "160-240", "shot").status_code == 200
    assert c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/160-240",
        headers=h,
        json={"audio_mode": "original"},
    ).status_code == 200
    row1 = db.scalar(
        select(ClipCustomReplacement).where(
            ClipCustomReplacement.source_id == src.id, ClipCustomReplacement.slot_key == "160-240"
        )
    )
    mp4_1 = media_path(row1.storage_key)
    jpg_1 = media_path(row1.cover_key)
    assert mp4_1.is_file() and jpg_1.is_file()
    r_del1 = c.delete(f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/160-240", headers=h)
    assert r_del1.status_code == 200 and r_del1.json()["bytes_freed"] > 0
    assert not mp4_1.exists() and not jpg_1.exists()

    # 2. Referenced by a non-deleted ClipOutput -> kept on custom delete & source delete, purged on output delete
    assert _upload(c, h, src.id, donors["speed_ok"], "160-240", "shot").status_code == 200
    assert c.put(
        f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/160-240",
        headers=h,
        json={"audio_mode": "original"},
    ).status_code == 200
    db.expire_all()
    row2 = db.scalar(
        select(ClipCustomReplacement).where(
            ClipCustomReplacement.source_id == src.id, ClipCustomReplacement.slot_key == "160-240"
        )
    )
    mp4_2 = media_path(row2.storage_key)
    jpg_2 = media_path(row2.cover_key)
    out_job = ClipJob(source_id=src.id, kind="remix", status="ready", progress=100, created_by=user.id)
    db.add(out_job)
    db.flush()
    folder = f"Remixes/{out_job.id}/testfolder"
    (tmp / folder).mkdir(parents=True, exist_ok=True)
    (tmp / folder / "movie.mp4").write_bytes(b"m")
    (tmp / folder / "preview.mp4").write_bytes(b"p")
    (tmp / folder / "cover.jpg").write_bytes(b"c")
    out_job.result = {"folder": folder, "studio": True}
    db.add(
        ClipOutput(
            job_id=out_job.id,
            user_id=user.id,
            source_id=src.id,
            batch="b1",
            trial=False,
            submitted=utcnow_naive(),
            estimate=100,
            details={
                "brand": "三资堂",
                "product": "睫毛膏",
                "pictures": {},
                "speech": "",
                "custom_replacements": [
                    {"storage_key": row2.storage_key, "cover_key": row2.cover_key},
                ],
            },
        )
    )
    db.commit()

    # Delete custom replacement -> files must SURVIVE because ClipOutput still references them
    assert c.delete(f"/api/v1/clip-lab/studio/sources/{src.id}/custom-replace/160-240", headers=h).status_code == 200
    assert mp4_2.is_file() and jpg_2.is_file()

    # Dry-run of orphan purge script must also preserve referenced files
    dry = purge_deleted_clip_media.run_cleanup(env["db_url"], tmp, apply=False)
    assert dry["unreferenced_disk_dirs"]["entries"] == 0

    # Delete the ClipOutput -> custom files are now unreferenced and immediately purged!
    r_out_del = c.post(
        "/api/v1/clip-lab/studio/outputs/delete",
        headers=h,
        json={"ids": [out_job.id]},
    )
    assert r_out_del.status_code == 200
    assert not mp4_2.exists() and not jpg_2.exists()
