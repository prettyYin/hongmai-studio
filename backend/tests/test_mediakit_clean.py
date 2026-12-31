"""Tests for Volcengine AI MediaKit client, compliance box, layered clean/silent pipeline, and dual-mode bindings."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.models import Base, Brand, BrandSpu, ClipAsset, ClipLibraryMedia, ClipRevision, ClipSource, User
from app.services import clip_engine, clip_library_media
from app.services.v1_engine import catalog_v1, clean_v1
from app.services.v1_engine.ai_config import MediaKitConfig
from app.services.v1_engine.mediakit_client import DEFAULT_COMPLIANCE_SAFE_BOX, MediaKitClient
from app.services.v1_engine.taxonomy import V1AnalysisResult


def _mixed_analysis() -> V1AnalysisResult:
    return V1AnalysisResult(
        brand_name="三资堂",
        spu_name="睫毛打底",
        fps=30.0,
        frame_count=300,
        duration_sec=10.0,
        frameworks=[
            {
                "id": "F1",
                "fw_class": "FW_VOICEOVER",
                "fw_subform": "SPLIT_TALK",
                "title": "N段式口播",
                "start_frame": 0,
                "end_frame": 180,
                "start_sec": 0.0,
                "end_sec": 6.0,
                "persona": "通用主体",
                "persona_role": "GENERIC",
                "audio_mode": "VOICEOVER",
                "confidence": 0.93,
                "groups": [
                    {
                        "id": "G1.1",
                        "sg_function": "SG_DEMO",
                        "subject_zone": "ZONE_LASH",
                        "canonical_intent": "刷头特写拉长",
                        "replace_policy": "FREE",
                        "title": "刷头特写",
                        "start_frame": 0,
                        "end_frame": 90,
                        "start_sec": 0.0,
                        "end_sec": 3.0,
                        "shot_indices": [1],
                        "confidence": 0.91,
                    },
                    {
                        "id": "G1.2",
                        "sg_function": "SG_COMPARE",
                        "subject_zone": "ZONE_EYE",
                        "canonical_intent": "左右眼对比",
                        "replace_policy": "GROUP_ONLY",
                        "title": "对比",
                        "start_frame": 90,
                        "end_frame": 180,
                        "start_sec": 3.0,
                        "end_sec": 6.0,
                        "shot_indices": [2],
                        "confidence": 0.9,
                    },
                ],
            },
            {
                "id": "F2",
                "fw_class": "FW_RECOMMEND",
                "fw_subform": "ENDORSE",
                "title": "达人推荐整段",
                "start_frame": 180,
                "end_frame": 300,
                "start_sec": 6.0,
                "end_sec": 10.0,
                "persona": "达人小美",
                "persona_role": "KOL",
                "audio_mode": "LIVE_SPEECH",
                "confidence": 0.95,
                "groups": [
                    {
                        "id": "G2.1",
                        "sg_function": "SG_TALKING",
                        "subject_zone": "ZONE_TALKING",
                        "canonical_intent": "口播总结推荐",
                        "replace_policy": "LOCKED",
                        "title": "口播推荐",
                        "start_frame": 180,
                        "end_frame": 300,
                        "start_sec": 6.0,
                        "end_sec": 10.0,
                        "shot_indices": [3],
                        "confidence": 0.94,
                    }
                ],
            },
        ],
        shots=[
            {
                "index": 1, "start_frame": 0, "end_frame": 90, "start_sec": 0.0, "end_sec": 3.0,
                "sg_function": "SG_DEMO", "subject_zone": "ZONE_LASH",
                "canonical_intent": "刷头特写拉长", "replace_policy": "FREE", "visual_summary": "刷头拉长",
            },
            {
                "index": 2, "start_frame": 90, "end_frame": 180, "start_sec": 3.0, "end_sec": 6.0,
                "sg_function": "SG_COMPARE", "subject_zone": "ZONE_EYE",
                "canonical_intent": "左右眼对比", "replace_policy": "GROUP_ONLY", "visual_summary": "双眼对比",
            },
            {
                "index": 3, "start_frame": 180, "end_frame": 300, "start_sec": 6.0, "end_sec": 10.0,
                "sg_function": "SG_TALKING", "subject_zone": "ZONE_TALKING",
                "canonical_intent": "口播总结推荐", "replace_policy": "LOCKED", "visual_summary": "达人口播",
            },
        ],
    )


def test_collect_replaceable_ranges_merges_and_skips_locked():
    spans = clean_v1.collect_replaceable_ranges(_mixed_analysis())
    assert spans == [(0, 180)]


def test_compliance_safe_box_protects_bottom_10_percent():
    assert DEFAULT_COMPLIANCE_SAFE_BOX == [
        {"top_left_x": 0.0, "top_left_y": 0.0, "bottom_right_x": 1.0, "bottom_right_y": 0.90}
    ]


def test_mediakit_client_flow_mocked(tmp_path: Path):
    src = tmp_path / "in.mp4"
    dst = tmp_path / "out.mp4"
    src.write_bytes(b"fake-mp4")

    mock_session = MagicMock()

    def _fake_resp(status_code=200, json_body=None, content=b"ok"):
        r = MagicMock()
        r.status_code = status_code
        r.content = content
        r.text = ""
        r.json.return_value = json_body or {}
        r.iter_bytes.return_value = [b"clean-mp4-bytes"]
        r.__enter__.return_value = r
        r.__exit__.return_value = False
        return r

    submitted_payload = {}

    def _req(method, url, **kwargs):
        if "request-media-upload-url" in url:
            return _fake_resp(200, {
                "result": {
                    "file_id": "mediakit://file-123",
                    "upload_url": "https://upload.example/put",
                    "method": "PUT",
                    "upload_headers": [{"key": "X-Test", "value": "1"}],
                }
            })
        if "upload.example" in url:
            return _fake_resp(200, {})
        if "erase-video-subtitle-pro" in url:
            submitted_payload.update(kwargs.get("json") or {})
            return _fake_resp(200, {"task_id": "task-abc"})
        if "/api/v1/tasks/task-abc" in url:
            return _fake_resp(200, {"status": "completed", "result": {"video_url": "https://cdn.example/clean.mp4"}})
        raise AssertionError(f"Unexpected call: {method} {url}")

    mock_session.request.side_effect = _req
    mock_session.stream.return_value = _fake_resp(200, content=b"clean-mp4-bytes")

    client = MediaKitClient(MediaKitConfig(endpoint="https://mediakit.cn-beijing.volces.com", api_key="test-secret-key"), session=mock_session)
    res = client.erase_local_video(src, dst, poll_interval=0.01)
    assert res["task_id"] == "task-abc"
    assert res["engine"] == "mediakit-erase-pro-v5"
    assert dst.read_bytes() == b"clean-mp4-bytes"
    assert submitted_payload["video_url"] == "mediakit://file-123"
    assert submitted_payload["mode"] == "Subtitle"
    assert submitted_payload["model_version"] == "v5"
    assert submitted_payload["erase_ratio_location"] == DEFAULT_COMPLIANCE_SAFE_BOX


def test_normalize_clean_silent_segment_real_ffmpeg(tmp_path: Path):
    # Generate a 1-second 30fps test video with an audio track (simulating cloud erased video with audio)
    src = tmp_path / "src.mp4"
    erased = tmp_path / "erased.mp4"
    out = tmp_path / "clean_silent.mp4"
    clip_engine._run([
        clip_engine._tool("ffmpeg"), "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=blue:s=360x640:r=30:d=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-bf", "0",
        "-c:a", "aac", "-shortest", str(src),
    ])
    # Simulate +1 frame drift on erased output
    clip_engine._run([
        clip_engine._tool("ffmpeg"), "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=green:s=360x640:r=30:d=1.033",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1.033",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-bf", "0",
        "-c:a", "aac", "-shortest", str(erased),
    ])
    src_index = clip_engine._index(src)
    info = clean_v1.normalize_clean_silent_segment(erased, src_index, 0, src_index["frame_count"], out)
    assert info["has_audio"] is False
    assert info["frame_count"] == src_index["frame_count"]
    expected = clip_library_media.clock(src_index)[:src_index["frame_count"] + 1]
    clip_library_media.verify(out, expected, sound=False)


def test_catalog_binds_clean_media_only_to_replaceable_assets():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        user = User(username="u1", display_name="测试", password_hash="x", is_active=True)
        brand = Brand(code="SZT", name="三资堂", is_active=True)
        db.add_all([user, brand])
        db.flush()
        spu = BrandSpu(brand_id=brand.id, name="睫毛打底", is_active=True)
        db.add(spu)
        db.flush()
        source = ClipSource(
            brand_id=brand.id, spu_id=spu.id, created_by=user.id,
            original_name="mat.mp4", content_sha256="e" * 64,
            destination="material", size_bytes=1024, storage_key="Originals/mat.mp4",
            stream_info={"frame_count": 300, "fps": 30.0, "duration_ms": 10000, "has_audio": True},
            version=1,
        )
        db.add(source)
        db.flush()
        rev = ClipRevision(source_id=source.id, version=1, kind="original", cuts=[90, 180], created_by=user.id)
        db.add(rev)
        db.flush()

        clean_segments = [{
            "start_frame": 0, "end_frame": 180,
            "storage_key": "CleanV1/1/v1/seg_0_180_clean_silent.mp4",
            "stamp": "123-456",
            "engine": "mediakit-erase-pro-v5",
        }]
        catalog_v1.sync_source_assets(db, source, rev, _mixed_analysis(), clean_segments=clean_segments)
        db.commit()

        medias = {m.id: m for m in db.scalars(select(ClipLibraryMedia)).all()}
        assets = db.scalars(select(ClipAsset).where(ClipAsset.active.is_(True))).all()
        for a in assets:
            m = medias[a.slices[0][0]]
            if a.kind == "framework":
                assert a.profile["clean_edition"] is False
                assert m.storage_key == source.storage_key
            elif a.profile["replace_policy"] in ("FREE", "GROUP_ONLY"):
                assert a.profile["clean_edition"] is True
                assert a.profile["subtitle_erased"] is True
                assert a.profile["audio_muted"] is True
                assert m.storage_key == "CleanV1/1/v1/seg_0_180_clean_silent.mp4"
            else:
                assert a.profile["clean_edition"] is False
                assert m.storage_key == source.storage_key


def test_upload_local_video_retries_five_times_on_errno_10053_with_fresh_client(tmp_path: Path, monkeypatch):
    from app.services.v1_engine import mediakit_client as mk_mod

    src = tmp_path / "big.mp4"
    src.write_bytes(b"x" * 1024)

    created_clients: list[dict] = []
    attempts = {"count": 0}

    class _FakeUploadClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.headers_seen = None
            created_clients.append({"kwargs": kwargs, "client": self})

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method, url, content=None, headers=None, **kwargs):
            attempts["count"] += 1
            self.headers_seen = dict(headers or {})
            if content is not None and not isinstance(content, (bytes, bytearray)):
                b"".join(content)
            if attempts["count"] <= 3:
                raise OSError(10053, "你的主机中的软件中止了一个已建立的连接。")
            r = MagicMock()
            r.status_code = 200
            r.text = ""
            return r

    monkeypatch.setattr(mk_mod.httpx, "Client", _FakeUploadClient)
    monkeypatch.setattr(mk_mod.time, "sleep", lambda _s: None)

    client = MediaKitClient(MediaKitConfig(endpoint="https://mediakit.cn-beijing.volces.com", api_key="test-key"))
    created_clients.clear()
    monkeypatch.setattr(
        client,
        "request_upload_target",
        lambda tool_name="erase-video-subtitle-pro": {
            "file_id": f"mediakit://f-{attempts['count'] + 1}",
            "upload_url": "https://upload.example/put",
            "method": "PUT",
            "headers": {},
        },
    )
    client._custom_session = False

    fid = client.upload_local_video(src)
    assert fid == "mediakit://f-4"
    assert attempts["count"] == 4
    assert len(created_clients) == 4
    for entry in created_clients:
        assert entry["kwargs"].get("http2") is False
        hdrs = entry["client"].headers_seen
        assert hdrs.get("Content-Length") == "1024"
        assert hdrs.get("Connection") == "close"


def test_clean_material_replaceable_ranges_parallel_and_crf21(tmp_path: Path, monkeypatch):
    src = tmp_path / "mat.mp4"
    src.write_bytes(b"mp4")
    monkeypatch.setattr(clean_v1, "media_path", lambda rel: tmp_path / rel)
    encode_crfs: list[int | None] = []

    def _fake_encode(_src, _idx, a, b, target, *, preview=False, crf=None):
        encode_crfs.append(crf)
        target.write_bytes(f"{a}-{b}".encode())

    monkeypatch.setattr(clean_v1.clip_engine, "_encode", _fake_encode)
    monkeypatch.setattr(clean_v1, "normalize_clean_silent_segment", lambda _e, _i, _a, _b, out: out.write_bytes(b"ok"))
    monkeypatch.setattr(clean_v1.clip_library_media, "stamp", lambda _p: "1-1")

    def _fake_erase(_raw, erased, **_kw):
        erased.write_bytes(b"erased")
        return {"engine": "mediakit-erase-pro-v5", "task_id": "t"}

    fake_mk = MagicMock()
    fake_mk.erase_local_video.side_effect = _fake_erase

    two_spans = V1AnalysisResult(
        brand_name="b", spu_name="p", fps=30.0, frame_count=300, duration_sec=10.0,
        frameworks=[
            {
                "id": "F1", "fw_class": "FW_VOICEOVER", "fw_subform": "SPLIT_TALK", "title": "F1",
                "start_frame": 0, "end_frame": 300, "start_sec": 0.0, "end_sec": 10.0,
                "persona": "通用主体", "persona_role": "GENERIC", "audio_mode": "VOICEOVER", "confidence": 0.9,
                "groups": [
                    {"id": "G1", "sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE", "canonical_intent": "a", "replace_policy": "FREE", "title": "g1", "start_frame": 0, "end_frame": 60, "start_sec": 0.0, "end_sec": 2.0, "shot_indices": [1], "confidence": 0.9},
                    {"id": "G2", "sg_function": "SG_TALKING", "subject_zone": "ZONE_TALKING", "canonical_intent": "b", "replace_policy": "LOCKED", "title": "g2", "start_frame": 60, "end_frame": 180, "start_sec": 2.0, "end_sec": 6.0, "shot_indices": [2], "confidence": 0.9},
                    {"id": "G3", "sg_function": "SG_PROOF", "subject_zone": "ZONE_EYE", "canonical_intent": "c", "replace_policy": "FREE", "title": "g3", "start_frame": 180, "end_frame": 300, "start_sec": 6.0, "end_sec": 10.0, "shot_indices": [3], "confidence": 0.9},
                ],
            }
        ],
        shots=[
            {"index": 1, "start_frame": 0, "end_frame": 60, "start_sec": 0.0, "end_sec": 2.0, "sg_function": "SG_DEMO", "subject_zone": "ZONE_EYE", "canonical_intent": "a", "replace_policy": "FREE", "visual_summary": "a"},
            {"index": 2, "start_frame": 60, "end_frame": 180, "start_sec": 2.0, "end_sec": 6.0, "sg_function": "SG_TALKING", "subject_zone": "ZONE_TALKING", "canonical_intent": "b", "replace_policy": "LOCKED", "visual_summary": "b"},
            {"index": 3, "start_frame": 180, "end_frame": 300, "start_sec": 6.0, "end_sec": 10.0, "sg_function": "SG_PROOF", "subject_zone": "ZONE_EYE", "canonical_intent": "c", "replace_policy": "FREE", "visual_summary": "c"},
        ],
    )
    pcts: list[int] = []
    out = clean_v1.clean_material_replaceable_ranges(
        src, {"frame_count": 300, "fps": 30.0}, 9, 1, two_spans, progress=pcts.append, client=fake_mk,
    )
    assert [(r["start_frame"], r["end_frame"]) for r in out] == [(0, 60), (180, 300)]
    assert encode_crfs == [21, 21]
    assert pcts == sorted(pcts)
    assert pcts[-1] == 96


def test_resolve_sampling_video_prefers_aligned_preview(tmp_path: Path):
    from app.services.v1_engine import contact_sheets

    src = tmp_path / "src.mp4"
    work = tmp_path / "work"
    work.mkdir()
    preview = work / "preview.mp4"
    clip_engine._run([
        clip_engine._tool("ffmpeg"), "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black:s=160x280:r=15:d=1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(preview),
    ])
    src.write_bytes(b"placeholder")
    assert contact_sheets.resolve_sampling_video(src, work, 15) == preview
    assert contact_sheets.resolve_sampling_video(src, work, 60) == src
    assert contact_sheets.resolve_sampling_video(src, None, 15) == src
