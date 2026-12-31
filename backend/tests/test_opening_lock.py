"""Unit tests for the default opening-lock policy."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.clip_library import Entry
from app.services.clip_studio import OPENING_WHOLE_LOCK_KINDS, with_opening


def _fake_main(ranges, cuts):
    return SimpleNamespace(ranges=ranges, revision=SimpleNamespace(cuts=cuts))


def _range(kind: str, start_frame: int, end_frame: int, first_shot: int = 1, last_shot: int = 4, title: str = ""):
    return SimpleNamespace(
        kind=kind,
        start_frame=start_frame,
        end_frame=end_frame,
        first_shot=first_shot,
        last_shot=last_shot,
        title=title,
    )


def test_narration_opening_locks_only_first_shot():
    main = _fake_main([_range("narration", 0, 300, 1, 5, "N段口播开头")], [45, 110, 180, 240])
    entries = [
        Entry("shot", 1, 1, 0, 45, {"name": "痛点开场"}, True, [], []),
        Entry("shot", 2, 2, 45, 110, {"name": "产品演示"}, True, [], []),
    ]
    pins = with_opening(main, [], entries)
    assert len(pins) == 1
    assert pins[0]["key"] == "0-45"
    assert pins[0]["frames"] == [0, 45]
    assert pins[0]["name"] == "痛点开场"


def test_narration_opening_locks_only_first_shot_group():
    main = _fake_main([_range("narration", 0, 300, 1, 5, "N段口播开头")], [45, 110, 180, 240])
    entries = [
        Entry("demo", 1, 2, 0, 110, {"name": "眼下涂抹展示"}, True, [], []),
        Entry("shot", 3, 3, 110, 180, {"name": "对比展示"}, True, [], []),
    ]
    pins = with_opening(main, [], entries)
    assert len(pins) == 1
    assert pins[0]["key"] == "0-110"
    assert pins[0]["frames"] == [0, 45, 110]
    assert pins[0]["name"] == "眼下涂抹展示"


@pytest.mark.parametrize("kind", sorted(OPENING_WHOLE_LOCK_KINDS))
def test_whole_opening_kinds_lock_entire_first_framework(kind: str):
    main = _fake_main([_range(kind, 0, 240, 1, 4, f"开场-{kind}")], [60, 120, 180])
    entries = [
        Entry("shot", 1, 1, 0, 60, {"name": "第1镜"}, True, [], []),
        Entry("shot", 2, 2, 60, 120, {"name": "第2镜"}, True, [], []),
    ]
    pins = with_opening(main, [], entries)
    assert len(pins) == 1
    assert pins[0]["key"] == "0-240"
    assert pins[0]["frames"] == [0, 60, 120, 180, 240]
    assert pins[0]["name"] == f"开场-{kind}"


def test_existing_pin_overlapping_opening_skips_auto_pin():
    main = _fake_main([_range("kol", 0, 240, 1, 4, "达人推荐")], [60, 120, 180])
    existing = [{"key": "60-120", "name": "手动固定", "frames": [60, 120], "rows": [], "job": None, "trial": False}]
    pins = with_opening(main, existing, [Entry("shot", 1, 1, 0, 60, {"name": "第1镜"}, True, [], [])])
    assert pins == existing
