"""Resilience tests for MediaKit retries/handle-closing, clean_v1 temp cleanup, VLM float parsing & truncation retry."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from app.services.v1_engine import clean_v1, model_adapter, pipeline
from app.services.v1_engine.ai_config import AIConfig, MediaKitConfig
from app.services.v1_engine.mediakit_client import MediaKitClient, MediaKitError
from app.services.v1_engine.taxonomy import V1AnalysisResult


def _mk_config() -> MediaKitConfig:
    return MediaKitConfig(endpoint="https://mediakit.cn-beijing.volces.com", api_key="test-key")


def _fake_json_resp(status_code: int = 200, payload: dict | None = None) -> MagicMock:
    r = MagicMock()
    r.status_code = status_code
    r.content = b"{}"
    r.text = ""
    r.json.return_value = payload or {}
    return r


def test_mediakit_request_json_retries_transient_read_error(monkeypatch):
    monkeypatch.setattr("app.services.v1_engine.mediakit_client.time.sleep", lambda *_: None)
    mock_session = MagicMock()
    mock_session.request.side_effect = [
        httpx.ReadError("[Errno 10053] aborted"),
        _fake_json_resp(200, {"status": "running"}),
    ]
    client = MediaKitClient(_mk_config(), session=mock_session)
    code, body = client._request_json("GET", "/api/v1/tasks/t1")
    assert code == 200
    assert body == {"status": "running"}
    assert mock_session.request.call_count == 2


def test_mediakit_request_json_wraps_exhausted_network_error(monkeypatch):
    monkeypatch.setattr("app.services.v1_engine.mediakit_client.time.sleep", lambda *_: None)
    mock_session = MagicMock()
    mock_session.request.side_effect = httpx.ReadError("[Errno 10053] aborted")
    client = MediaKitClient(_mk_config(), session=mock_session)
    with pytest.raises(MediaKitError, match="网络异常"):
        client._request_json("GET", "/api/v1/tasks/t1", max_attempts=3)
    assert mock_session.request.call_count == 3


def test_mediakit_upload_closes_file_handle_synchronously_on_failure(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("app.services.v1_engine.mediakit_client.time.sleep", lambda *_: None)
    src = tmp_path / "raw_1074_1238.mp4"
    src.write_bytes(b"mp4-payload-bytes" * 100)

    def _fake_client_factory(*args, **kwargs):
        cm = MagicMock()
        inner = MagicMock()

        def _req(method, url, **req_kwargs):
            if "request-media-upload-url" in url:
                return _fake_json_resp(
                    200,
                    {
                        "result": {
                            "file_id": "mediakit://f1",
                            "upload_url": "https://upload.example/put",
                            "method": "PUT",
                            "upload_headers": {},
                        }
                    },
                )
            # Consume first chunk from streaming iterator before aborting
            content = req_kwargs.get("content")
            if content is not None:
                next(iter(content))
            raise httpx.ReadError("[Errno 10053] aborted mid-upload")

        inner.request.side_effect = _req
        cm.__enter__.return_value = inner
        cm.__exit__.return_value = False
        return cm

    client = MediaKitClient(_mk_config())
    with patch("app.services.v1_engine.mediakit_client.httpx.Client", side_effect=_fake_client_factory):
        with pytest.raises(MediaKitError, match="多次重试仍失败"):
            client.upload_local_video(src, max_attempts=2)

    # On Windows this raises PermissionError(WinError 32) if the handle leaked.
    src.unlink()
    assert not src.exists()


def test_clean_v1_preserves_mediakit_error_and_ignores_cleanup_oserror(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(clean_v1, "media_path", lambda rel: tmp_path / rel)
    src = tmp_path / "src.mp4"
    src.write_bytes(b"fake")

    v1 = V1AnalysisResult(
        brand_name="三资堂",
        spu_name="遮瑕液",
        fps=30.0,
        frame_count=120,
        duration_sec=4.0,
        frameworks=[
            {
                "id": "F1",
                "fw_class": "FW_VOICEOVER",
                "fw_subform": "SPLIT_TALK",
                "title": "N段式口播",
                "start_frame": 0,
                "end_frame": 120,
                "start_sec": 0.0,
                "end_sec": 4.0,
                "persona": "通用主体",
                "persona_role": "GENERIC",
                "audio_mode": "VOICEOVER",
                "confidence": 0.9,
                "groups": [
                    {
                        "id": "G1.1",
                        "sg_function": "SG_DEMO",
                        "subject_zone": "ZONE_EYE",
                        "canonical_intent": "点涂遮瑕",
                        "replace_policy": "FREE",
                        "title": "点涂",
                        "start_frame": 0,
                        "end_frame": 120,
                        "start_sec": 0.0,
                        "end_sec": 4.0,
                        "shot_indices": [1],
                        "confidence": 0.9,
                    }
                ],
            }
        ],
        shots=[
            {
                "index": 1,
                "start_frame": 0,
                "end_frame": 120,
                "start_sec": 0.0,
                "end_sec": 4.0,
                "sg_function": "SG_DEMO",
                "subject_zone": "ZONE_EYE",
                "canonical_intent": "点涂遮瑕",
                "replace_policy": "FREE",
                "visual_summary": "点涂",
            }
        ],
    )

    monkeypatch.setattr(clean_v1.clip_engine, "_encode", lambda s, idx, a, b, out, **kw: out.write_bytes(b"seg"))
    fake_mk = MagicMock()
    fake_mk.erase_local_video.side_effect = MediaKitError("上传视频至 AI MediaKit 多次重试仍失败：[Errno 10053]")

    import os
    import shutil

    def _rmtree_with_winerror32(path, ignore_errors=False, onerror=None, onexc=None):
        err = PermissionError("[WinError 32] 另一个程序正在使用此文件")
        target = str(Path(path) / "raw_0_120.mp4")
        if onexc is not None:
            onexc(os.unlink, target, err)
            return
        if ignore_errors:
            return
        raise err

    with patch("tempfile._shutil.rmtree", side_effect=_rmtree_with_winerror32):
        with pytest.raises(MediaKitError, match="10053"):
            clean_v1.clean_material_replaceable_ranges(src, {"fps": 30.0}, 7, 1, v1, client=fake_mk)

    # Also verify success is not turned into failure if os.unlink hits WinError 32 at 95%
    fake_mk2 = MagicMock()
    fake_mk2.erase_local_video.return_value = {"task_id": "t1", "engine": "mediakit-erase-pro-v5"}
    monkeypatch.setattr(
        clean_v1,
        "normalize_clean_silent_segment",
        lambda erased, idx, a, b, out: (out.parent.mkdir(parents=True, exist_ok=True), out.write_bytes(b"ok")),
    )
    monkeypatch.setattr(clean_v1.clip_library_media, "stamp", lambda p: "1-2")
    with patch("tempfile._shutil.rmtree", side_effect=_rmtree_with_winerror32):
        res = clean_v1.clean_material_replaceable_ranges(src, {"fps": 30.0}, 9, 1, v1, client=fake_mk2)
    assert len(res) == 1
    assert res[0]["task_id"] == "t1"
    assert shutil.rmtree is not None


def test_pipeline_safe_float_and_dirty_stage_b_confidence():
    assert pipeline._safe_float(": 0.9, ", 0.85, lo=0.0, hi=1.0) == pytest.approx(0.9)
    assert pipeline._safe_float("no-number", 0.85, lo=0.0, hi=1.0) == pytest.approx(0.85)
    assert pipeline._safe_float(float("nan"), 0.85, lo=0.0, hi=1.0) == pytest.approx(0.85)
    assert pipeline._safe_float(1.5, 0.85, lo=0.0, hi=1.0) == pytest.approx(1.0)
    assert pipeline._safe_float(True, 0.85, lo=0.0, hi=1.0) == pytest.approx(0.85)

    shots_input = [
        {
            "index": 1,
            "start_frame": 0,
            "end_frame": 90,
            "start_sec": 0.0,
            "end_sec": 3.0,
            "cut_type": "HARD_CUT",
            "scene_score": 50.0,
        }
    ]
    raw_stage_b = {
        "frameworks": [
            {
                "fw_class": "FW_NARRATION",
                "confidence": ": 0.92, ",
                "groups": [
                    {
                        "sg_function": "SG_DEMO",
                        "title": "眼下点涂",
                        "shot_indices": [1],
                        "confidence": ": 0.9, ",
                    }
                ],
            }
        ],
        "shot_details": [
            {"index": 1, "confidence": "approx 0.88", "visual_summary": "眼下点涂遮瑕"},
        ],
    }
    res = pipeline._normalize_stage_b_payload(
        raw_stage_b,
        shots_input=shots_input,
        fps=30.0,
        frame_count=90,
        brand_name="三资堂",
        spu_name="遮瑕液",
        raw_candidate_count=1,
        fp_filtered_log=[],
    )
    assert res.frameworks[0].confidence == pytest.approx(0.92)
    assert res.frameworks[0].groups[0].confidence == pytest.approx(0.9)
    assert res.shots[0].confidence == pytest.approx(0.88)


def test_model_adapter_bumps_max_tokens_on_length_truncation():
    cfg = AIConfig(
        provider="ark",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        api_key="fake-key",
        model="fake-model",
        timeout_seconds=30,
    )
    adapter = model_adapter.OpenAICompatibleAdapter(cfg)
    seen_max_tokens: list[int] = []

    def _fake_post(url, headers=None, json=None):
        seen_max_tokens.append(json["max_tokens"])
        r = MagicMock()
        r.status_code = 200
        if len(seen_max_tokens) == 1:
            r.json.return_value = {
                "choices": [{"finish_reason": "length", "message": {"content": '{"cuts": [1, 2'}}]
            }
        else:
            r.json.return_value = {
                "choices": [{"finish_reason": "stop", "message": {"content": '{"cuts": [1, 2]}'}}]
            }
        return r

    fake_client_cm = MagicMock()
    fake_client_cm.__enter__.return_value.post.side_effect = _fake_post
    fake_client_cm.__exit__.return_value = False

    with patch("app.services.v1_engine.model_adapter.httpx.Client", return_value=fake_client_cm):
        out = adapter.complete_json(system_prompt="sys", user_text="usr", max_tokens=2048)

    assert out == {"cuts": [1, 2]}
    assert seen_max_tokens == [2048, 8192]


def test_fast_exact_preview_encode_zero_frame_drift_60fps(tmp_path: Path):
    import cv2
    from app.services import clip_engine, clip_library_media

    src = tmp_path / "hardcut_60fps.mp4"
    # Frames [0, 60) pure blue, frames [60, 120) pure red at 60fps
    clip_engine._run([
        clip_engine._tool("ffmpeg"), "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=blue:s=160x284:r=60:d=1",
        "-f", "lavfi", "-i", "color=c=red:s=160x284:r=60:d=1",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
        "-map", "[v]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-bf", "0", "-g", "30",
        str(src),
    ])
    info = clip_engine._index(src)
    assert info["frame_count"] == 120

    # Test both 20/60=0.333333s and 22/60=0.366667s (rounding up to .367 triggered +1 frame leak)
    for start, end in ((20, 60), (22, 60)):
        out = tmp_path / f"preview_{start}_{end}.mp4"
        clip_library_media._fast_exact_preview_encode(src, info, start, end, out, sound=False)
        cap = cv2.VideoCapture(str(out))
        frames = []
        while True:
            ok, im = cap.read()
            if not ok:
                break
            frames.append(im)
        cap.release()
        assert len(frames) == end - start
        first_bgr = frames[0].mean(axis=(0, 1))
        last_bgr = frames[-1].mean(axis=(0, 1))
        assert first_bgr[0] > 180 and first_bgr[2] < 40
        assert last_bgr[0] > 180 and last_bgr[2] < 40


def test_voiceprint_threshold_and_margin_guardrail(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace
    import numpy as np
    from app.services.v1_engine import persona_registry

    assert persona_registry.VOICE_MATCH_THRESHOLD == pytest.approx(0.65)
    assert persona_registry.VOICE_MATCH_MARGIN == pytest.approx(0.08)

    fake_vid = tmp_path / "v.mp4"
    fake_vid.write_bytes(b"fake")
    monkeypatch.setattr(persona_registry, "voice_models_available", lambda: True)
    monkeypatch.setattr(
        persona_registry,
        "_decode_audio_16k_mono",
        lambda path, max_sec=600.0: np.ones(16000 * 10, dtype=np.float32),
    )

    # Orthogonal basis vectors in 4D for exact controlled cosine similarities
    cues = [
        {"speaker": "1", "start_sec": 0.0, "end_sec": 3.0},  # clear match: 0.72 vs 0.50 -> PASS
        {"speaker": "2", "start_sec": 3.0, "end_sec": 6.0},  # too low: 0.50 -> REJECT
        {"speaker": "3", "start_sec": 6.0, "end_sec": 9.0},  # close tie: 0.70 vs 0.66 (margin 0.04) -> REJECT
    ]
    calls = {"idx": 0}
    z1 = float(np.sqrt(max(0.0, 1.0 - 0.72 ** 2 - 0.50 ** 2)))
    z2 = float(np.sqrt(max(0.0, 1.0 - 0.50 ** 2)))
    z3 = float(np.sqrt(max(0.0, 1.0 - 0.70 ** 2 - 0.66 ** 2)))
    ordered_vecs = [
        [0.72, 0.50, z1, 0.0],  # 0.72 vs 0.50 (margin 0.22 >= 0.08) -> PASS
        [0.50, 0.0, z2, 0.0],   # 0.50 < 0.65 -> REJECT
        [0.70, 0.66, 0.0, z3],  # 0.70 vs 0.66 (margin 0.04 < 0.08) -> REJECT
    ]

    def _fake_extract(_pcm):
        v = ordered_vecs[calls["idx"]]
        calls["idx"] += 1
        return v

    monkeypatch.setattr(persona_registry, "extract_voice_embedding_from_pcm", _fake_extract)
    roster = [
        SimpleNamespace(name="何泓姗", persona_role="CELEBRITY", status="active", voice_embeddings=[[1.0, 0.0, 0.0, 0.0]]),
        SimpleNamespace(name="徐艺洋", persona_role="CELEBRITY", status="active", voice_embeddings=[[0.0, 1.0, 0.0, 0.0]]),
    ]
    hits = persona_registry.match_speakers_against_roster_voices(roster, fake_vid, cues)
    assert list(hits.keys()) == ["1"]
    assert hits["1"]["name"] == "何泓姗"
    assert hits["1"]["score"] == pytest.approx(0.72, abs=0.002)


