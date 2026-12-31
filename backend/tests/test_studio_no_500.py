"""Regression tests ensuring studio/whole modules load cleanly without dead Codex imports."""
from __future__ import annotations

from app.services import clip_library, clip_studio, clip_whole


def test_clip_whole_and_studio_import_without_dead_modules():
    assert hasattr(clip_whole, "integrate")
    assert hasattr(clip_whole, "same_recording")
    assert hasattr(clip_studio, "Studio")
    footage = clip_studio.clip_visual.Footage([])
    assert footage.unchanged(None, None, (0, 1)) is False
    assert footage.distinct([1, 2]) == [1, 2]
    assert footage.normalize("x") == "x"
    assert isinstance(footage.aliases, dict)


def test_clip_library_unknown_label_eliminated():
    assert clip_library.UNKNOWN != "未分类"
