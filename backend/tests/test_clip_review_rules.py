from types import SimpleNamespace

import pytest

from app.services import clip_actions, clip_library, clip_remix, clip_script, clip_sections
from app.schemas.clip_lab import ClipOriginal


def test_narration_assigned_once_and_keeps_original_edits():
    rev = SimpleNamespace(cuts=[10, 20, 30])
    movie = clip_remix.Movie(None, rev, [], [
        dict(start_ms=500, end_ms=1500, text="跨镜"),
        dict(start_ms=1950, end_ms=3360, text="旧文案", edit="新文案"),
        dict(start_ms=2500, end_ms=3600, text="画面文字", origin="screen"),
    ], "")
    movie.times = list(range(0, 4001, 100))
    assert [movie.speech(i, i+10) for i in range(0, 40, 10)] == ["跨镜", "", "新文案", ""]
    assert movie.speech(0, 40, display=True) == "跨镜，新文案"


def test_untranscribed_voiced_tail_is_retried_only_with_audio(tmp_path, monkeypatch):
    raw = dict(lines=[(0, 2, "开场")], speech=[(0, 2), (2.2, 9.8)])
    monkeypatch.setattr(clip_script, "_ffmpeg", lambda *args: None)
    monkeypatch.setattr(clip_script.clip_voice, "_transcript",
                        lambda *args, **kw: [(0, 3, "活动开始"), (3, 8, "欢迎来到直播间")])
    assert clip_script._recover_tail(tmp_path, raw, 10)["lines"][1:] == [
        (2, 5, "活动开始"), (5, 10, "欢迎来到直播间")]
    assert clip_script._recover_tail(tmp_path, dict(raw, speech=[]), 10)["lines"] == raw["lines"]


def test_same_take_at_another_fps_needs_matching_images():
    example = clip_sections.Section(source_id=1, version=1, first_shot=1, last_shot=1, kind="one_take")
    row = example.compile("a", [0, 900], lambda n: "1"*128, fps=60)
    assert clip_sections.match([row], "b", [0, 450], {1: "1"*128}, fps=30)
    assert not clip_sections.match([row], "c", [0, 450], {1: "e"*128}, fps=30)


def test_exact_nested_group_preserves_siblings_and_whole_original(monkeypatch):
    bounds = [0, 10, 20, 30, 40]
    example = clip_sections.Section(source_id=1, version=1, first_shot=1, last_shot=4,
                                    kind="action", names=["对比", "涂抹", "对比", "痛点"],
                                    category="效果对比", subgroups=[(2, 3)])
    row = example.compile("source", bounds, lambda n: str(n)*128)
    found = clip_sections.match([row], "source", bounds, {})
    units = clip_sections.apply([], found, bounds, {0, 40})
    monkeypatch.setattr(clip_actions, "material_units", lambda *args: units)
    monkeypatch.setattr(clip_library, "_supplement_shots", lambda *args: ({}, {}))
    monkeypatch.setattr(clip_library, "apply_catalog", lambda *args: None)
    parent = ClipOriginal(kind="kol", start_frame=0, end_frame=40, first_shot=1, last_shot=4)
    source = SimpleNamespace(stream_info={"frame_count": 40})
    media = SimpleNamespace(start=0, end=40)
    entries = clip_library.entries(source, SimpleNamespace(cuts=bounds[1:-1]), [parent],
                                   {}, [], {0: media}, [])
    assert entries[-1].slices == [(media, 0, 40)]
    assert [(c.first, c.last) for c in entries[-1].children[0].children] == [(1, 1), (2, 3), (4, 4)]
    with pytest.raises(ValueError):
        example.model_copy(update={"subgroups": [(1, 3), (3, 4)]}).compile("a", bounds, str)


def test_opening_cover_folds_only_for_remix_and_review(monkeypatch):
    source = SimpleNamespace(stream_info={"frame_count": 60})
    rev = SimpleNamespace(cuts=[1, 30])
    monkeypatch.setattr(clip_actions, "material_units", lambda *args: [])
    monkeypatch.setattr(clip_library, "_supplement_shots", lambda *args: ({}, {}))
    monkeypatch.setattr(clip_library, "apply_catalog", lambda *args: None)
    opening, = clip_actions.material_groups(source, rev, set())
    assert opening["end_frame"] == 30
    assert not clip_actions.material_groups(source, rev, {1})
    movie = SimpleNamespace(source=source, revision=rev, ranges=[], times=list(range(61)))
    head, tail = clip_remix.timeline(movie)
    assert (head.start, head.end, tail.start) == (0, 30, 30)
    assert [(e.first, e.last) for e in head.children] == [(1, 1), (2, 2)]
    entries = clip_library.entries(source, rev, [], {}, [SimpleNamespace(start=0, end=60)], {}, [])
    assert [(e.first, e.last) for e in entries] == [(2, 2), (3, 3)]


@pytest.mark.parametrize("kind", ["kol", "interview", "promo"])
def test_internal_one_frame_flash_survives_whole_publication(kind, monkeypatch):
    monkeypatch.setattr(clip_actions, "material_units", lambda *args: [])
    monkeypatch.setattr(clip_library, "_supplement_shots", lambda *args: ({}, {}))
    monkeypatch.setattr(clip_library, "apply_catalog", lambda *args: None)
    span = ClipOriginal(kind=kind, start_frame=0, end_frame=60, first_shot=1, last_shot=3)
    source = SimpleNamespace(stream_info={"frame_count": 60})
    original = SimpleNamespace(start=0, end=60)
    entries = clip_library.entries(source, SimpleNamespace(cuts=[20, 21]), [span], {}, [], {0: original}, [])
    assert entries[-1].slices == [(original, 0, 60)]
    assert entries[-1].children[1].kind == "fragment"
