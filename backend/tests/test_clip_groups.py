"""Synthetic cues only. Raw speaker embeddings and business videos stay local."""
import shutil
import subprocess

import numpy as np
import pytest

from app.services.clip_groups import _confirmed_lines, group_shots, reused
from app.services.clip_voice import RATE, _music_similarity, _scenes


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
def test_many_shots_keep_speaker_analysis_and_original_frame_positions(tmp_path):
    preview = tmp_path / "sample.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=96x160:r=30",
                    "-frames:v", "303", "-c:v", "libx264", "-threads", "2", str(preview)], check=True)
    scenes = _scenes(preview, list(range(0, 304, 3)))
    assert scenes.shape == (101, 16, 16)
    # Single-shot requests have no long filter and give independent references.
    for i in (0, 50, 100):
        expected = _scenes(preview, [3*i, 3*i+3])
        np.testing.assert_array_equal(scenes[i], expected[0])


@pytest.mark.parametrize("shots,expected", [
    (62, [(11, 28), (29, 61)]),
    (77, [(15, 30)]),
    (63, [(16, 29)]),
])
def test_continuous_voice_across_inserts_and_adjacent_endorsements(shots, expected):
    bounds = [i * 60 for i in range(shots + 1)]
    times = [i * 2 for i in range(shots + 1)]
    scenes = np.random.default_rng(123).normal(size=(shots, 16, 16))
    primary = {t: 0.79 for t in times[1:-1]}
    secondary = {}
    transcript = [(0, 1, "口红可以不买，遮瑕液你要买")]
    for first, last in expected:
        start, end = times[first - 1], times[last]
        for boundary in (start, end):
            primary[boundary], secondary[boundary] = 0.41, 0.39
        transcript.append((start, start + 1, "大家好，我跟大家分享遮瑕液" if first != 16 else "早上用这个遮瑕液"))
        scenes[last - 1] = scenes[first - 1]
    last_time = times[expected[-1][1]]
    transcript.append((last_time, last_time + 1, "我用的遮瑕液"))  # music transcription artefact
    results = group_shots(bounds, times, [(0, last_time)], primary, secondary, transcript, scenes)
    assert [(bounds.index(g["start_frame"]) + 1, bounds.index(g["end_frame"])) for g in results] == expected
    for g in results:
        assert g["inner_score"] == 0.79 and "回到相似场景" in g["cues"]
        assert "person" not in g and "category" not in g


def test_no_product_or_insufficient_voice_or_unconfirmed_transition():
    bounds = [0, 300, 600, 900]
    times = [0, 10, 20, 30]
    scenes = np.zeros((3, 16, 16))
    primary = {10: 0.33, 20: 0.48}
    secondary = {10: 0.32, 20: 0.82}

    def run(speech, text):
        return group_shots(bounds, times, speech, primary, secondary, [(10, 12, text)], scenes)

    assert not run([], "大家好，我用的遮瑕液")
    assert not run([(0, 30)], "大家好，我跟大家分享一首歌")
    assert not run([(0, 30)], "有黑眼圈")
    assert not run([(11, 12)], "大家好，我用的遮瑕液")
    group, = run([(0, 30)], "我用的遮瑕液")
    assert group["start_frame"] == 300 and group["end_frame"] == 900
    assert group["end_score"] is None


def test_pitch_without_personal_language_uses_spatial_evidence_for_return():
    times = [0, 3, 6, 9, 12, 15]
    scenes = np.random.default_rng(123).normal(size=(5, 16, 16))
    scenes[-1] = scenes[1]
    def detect(verified):
        return group_shots([t*30 for t in times], times, [(3, 15)], {3: .2}, {3: .2},
                           [(3, 5, "遮瑕用这个")], scenes,
                           verify_return=lambda pairs: verified and pairs == [(1, 3), (1, 4)])
    assert not detect(False)
    scenes[-1] = -scenes[1]
    group, = detect(True)
    assert (group["start_frame"], group["end_frame"]) == (90, 450)
    scenes[2:] = scenes[1]
    assert not detect(True)  # A static sales pitch never left the opening scene.


def test_preserve_short_sting_but_avoid_clipping_sentence():
    times = [0, 10, 12.6, 22, 24.2, 36]
    scenes = np.zeros((5, 16, 16))
    changes = {10: 0.3, 12.6: 0.2, 22: 0.48, 24.2: 0.36}
    groups = group_shots(
        [0, 300, 378, 660, 726, 1080], times, [(0, 24)], changes, changes,
        [(1, 3, "我用的遮瑕液"), (10, 12.5, "过场"), (13, 15, "我用的遮瑕液"),
         (21, 22.8, "真的可以试一试")], scenes,
    )
    assert [(g["start_frame"], g["end_frame"]) for g in groups] == [(0, 300), (378, 726)]


def test_reuse_needs_visual_similarity_and_rhythm():
    a = dict(signature="a5" * 32, lengths=[10, 20, 30, 40], duration_ms=10000)
    assert reused(a, {**a, "signature": "a4" + "a5" * 31})
    assert not reused(a, {**a, "signature": "5a" * 32})
    assert not reused(a, {**a, "lengths": [10, 21, 29, 40]})
    assert not reused(a, {**a, "duration_ms": 12200})


def test_music_requires_common_tonal_content_on_both_sides():
    t = np.arange(RATE * 4) / RATE
    music = np.sin(2 * np.pi * 220 * t) + np.sin(2 * np.pi * 330 * t)
    changed = np.where(t < 2, music, np.sin(2 * np.pi * 710 * t))
    assert _music_similarity(music, 2) > .95
    assert _music_similarity(changed, 2) < .35
    assert _music_similarity(np.where(t < 2, music, 0), 2) == 0
    assert _music_similarity(music, .3) == 0


def test_tutorial_recommendation_starts_on_offer_and_survives_silent_demo():
    times = [0, 4, 8, 12, 16, 20, 24, 28, 32]
    bounds = [t * 30 for t in times]
    scenes = np.random.default_rng(41).normal(size=(8, 16, 16))
    primary = {t: .78 for t in times[1:-1]} | {24: .24}
    speech = [(0, 20), (24, 32)]
    words = [(0, 4, "遮瑕膏太厚重"), (4, 8, "容易卡粉"), (8, 12, "今天教你怎么化妆")]

    def find(intro="黑眼圈深的姐妹来试试看这一支遮瑕液", ending="姐妹一定不要错过它",
             voice=speech, score=primary):
        script = words + [(12.1, 16, intro), (16, 20, "刷头柔软，轻轻抹开"),
                          (24, 28, "看看这个对比"), (28, 32, ending)]
        return group_shots(bounds, times, voice, score, {24: .31}, script, scenes, jump_frames={720})

    result, = find()
    assert (result["start_frame"], result["end_frame"]) == (360, 960)
    assert result["lengths"] == [120]*5 and result["opening"].startswith("黑眼圈")
    assert not find(intro="接下来讲一讲如何挑选遮瑕液")
    assert not find(ending="今天就说到这里")
    assert not find(voice=[(0,32)])  # A genuine change of speaker splits the evidence.
    assert not find(score={t:.4 for t in times})


def test_adjacent_creator_tutorial_and_experience_keep_speaker_boundaries():
    # The first speaker demonstrates the method before inviting a purchase.
    # The second gives a personal before/after account of the same product.
    times = list(range(0, 49, 4))
    bounds = [t*30 for t in times]
    scenes = np.random.default_rng(31).normal(size=(12, 16, 16))
    primary = {t: .8 for t in times} | {12: .23, 32: .31}
    secondary = {12: .34, 32: .25}
    def find(offer, end):
        transcript = [(0, 11, "遮瑕液的几种用法"), (12, 16, "黑眼圈不处理，用粉底也不行"),
                      (16, 20, "学会这一步，轻轻涂开"), (24, 27, offer),
                      (28, 32, end), (32, 37, "我终于知道黑眼圈为什么要先校色了"),
                      (38, 43, "以前我都是直接拿遮瑕液涂上去"), (44, 48, "你看这边的对比")]
        return [(g["start_frame"], g["end_frame"]) for g in group_shots(
            bounds, times, [(0,48)], primary, secondary, transcript, scenes)]
    assert find("来试试这个遮瑕液", "姐妹一定不要错过它") == [(360,960),(960,1440)]
    assert find("这时候再用粉底", "姐妹一定不要错过它") == [(360,960),(960,1440)]
    assert find("接着对比两种用法", "这就是两者的区别") == [(960,1440)]


@pytest.mark.parametrize("question", ["我是不是", "我是否"])
def test_question_is_not_a_creator_introduction(question):
    scenes = np.zeros((3, 16, 16))
    assert not group_shots([0, 90, 180, 270], [0, 3, 6, 9], [(0, 9)], {}, {},
                           [(0, 9, f"朋友问{question}又用眼霜了")], scenes)


def test_indirect_creator_endorsement_requires_a_product_context_and_personal_verdict():
    times = [0, 10, 13, 16, 20]
    scores = {10: .2, 13: .8, 16: .8}
    scenes = np.zeros((4, 16, 16))
    def find(intro, text):
        return group_shots([v*30 for v in times], times, [(0, 20)], scores, scores,
                           [(0, 9, intro), (10, 19, text)], scenes)

    text = "我一直用他们家的东西，真的很好用"
    group, = find("这款面膜质地很好", text)
    assert (group["start_frame"], group["end_frame"]) == (300, 600)
    assert not find("今天一起去公园", text)
    assert not find("这款面膜质地很好", "他们家的东西有优惠")
    assert not find("这款面膜质地很好", "我一直用他们家的东西")


def test_short_creator_sequence_keeps_experience_with_intro_and_groups_reaction():
    times = [0, 10, 12, 14, 16, 20, 23, 26, 29, 31, 33, 34, 35, 37]
    scores = {t: .8 for t in times} | {10: .22, 16: .31, 29: .25, 34: .51}
    words = [(0, 9, "眼霜的用法"), (10, 13, "给大家看一下这个"),
             (13, 16, "身边人都在用"), (16, 20, "我一直用他们家的产品才选择合作"),
             (20, 23, "真的非常好用"), (23, 29, "用完眼周透亮有光泽"),
             (29, 34, "这个眼霜抹上脸很清爽"), (34, 37, "哇，很满意")]
    scenes = np.random.default_rng(4).normal(size=(len(times)-1, 16, 16))
    scenes[-2:] = scenes[-3]
    gs = group_shots([t*30 for t in times], times, [(0, 37)], scores, scores,
                     words, scenes)
    assert [(x["start_frame"], x["end_frame"]) for x in gs] == [
        (300, 600), (600, 870), (870, 1110)]
    for g in gs:
        assert sum(g["lengths"]) == g["end_frame"] - g["start_frame"]
    assert not group_shots([t*30 for t in times], times, [], scores, scores, words, scenes)


def test_bed_change_resolves_competing_voice_peaks_and_unspoken_montage():
    times = [0, 5, 10, 12.5, 16, 20, 24, 26, 28, 30, 32, 36]
    scenes = np.random.default_rng(55).normal(size=(len(times)-1, 16, 16))
    scenes[2] = -scenes[1]
    scores = {10: .26, 12.5: .14, 24: .45, 26: .4, 32: .38}
    script = [(0, 8, "我用的粉底"), (9, 13, "来试试，下面是今天的教程"),
              (13, 23, "我平时用的眼霜"), (32, 35, "下一段")]
    music = {10: .1, 12.5: .55, 24: .5, 26: .5, 28: .6, 30: .7, 32: .1}
    def intervals(music, lines=script):
        return [(g["start_frame"], g["end_frame"]) for g in group_shots(
            [int(t*30) for t in times], times, [(0, 24)], scores, scores,
            lines, scenes, music)]

    assert intervals(music) == [(0, 300), (300, 960)]
    assert intervals({}) == [(0, 375), (375, 720)]
    assert intervals(music, script + [(24, 25, "另一位开场")])[-1] == (300, 720)
    assert intervals({**music, 28: .1})[-1] == (300, 720)


def test_silence_after_a_spoken_closing_does_not_consume_next_presenter():
    times = [0, 5, 12, 12.4, 13, 14, 16]
    scenes = np.random.default_rng(7).normal(size=(len(times)-1, 16, 16))
    scenes[2:] = -scenes[1]
    scores = {12: .1, 12.4: .08, 13: .05}
    groups = group_shots([int(t*30) for t in times], times, [(0, 12)], scores, scores,
                         [(0, 12, "我用的遮瑕液")], scenes)
    assert groups[0]["end_frame"] == 360


def test_repeated_intro_and_unspoken_outro_need_visual_and_music_evidence():
    times = [0, 11, 14, 18, 22, 26, 30, 32, 34, 36, 47]
    bounds = [t * 30 for t in times]
    changes = {11: .39, 14: .12, 30: .31, 36: .41}
    scenes = np.random.default_rng(24).normal(size=(10, 16, 16))
    scenes[1] = scenes[5]
    scenes[6:9] = scenes[4:1:-1]
    script = [(1, 3, "我用的遮瑕液"), (11, 13, "左右对比"), (14, 16, "大家好，分享遮瑕液"),
              (27, 29, "试试吧")]
    music = {14: .52, 30: .48, 32: .43, 34: .61}

    def run(scores, verify=lambda pairs: True, lines=script):
        return group_shots(bounds, times, [(0, 30)], changes, changes, lines, scenes, scores,
                           verify_views=verify)

    first, second = run(music)
    assert first["end_frame"] == second["start_frame"] == bounds[1]
    assert second["end_frame"] == bounds[9]
    assert second["opening"] == "左右对比" and second["closing"] == "试试吧"
    assert second["duration_ms"] == 25000 and second["speech_ratio"] == .76
    assert second["start_score"] == .39 and second["end_score"] == .41
    assert second["lengths"] == [90, 120, 120, 120, 120, 60, 60, 60]
    assert len(second["signature"]) == 8 * 16
    assert run({})[1]["start_frame"] == bounds[2]
    assert run({**music, 32: .1})[1]["end_frame"] == bounds[6]
    assert run(music, lines=script + [(31, 32, "下一段口播")])[1]["end_frame"] == bounds[6]
    unverified = run(music, verify=lambda pairs: False)[1]
    assert (unverified["start_frame"], unverified["end_frame"]) == (bounds[2], bounds[6])
    scenes[7] = np.zeros((16, 16))
    assert run(music)[1]["end_frame"] == bounds[6]


def test_corrected_text_never_shifts_to_an_adjacent_shot(tmp_path):
    (tmp_path / "confirmed-lines.json").write_text('{"90-120":"校对台词"}', encoding="utf-8")
    original = dict(start_frame=90, end_frame=240, opening="转写原文", closing="末句")
    group = original.copy()
    _confirmed_lines(tmp_path, [0, 90, 120, 240], [group])
    assert group["opening"] == "校对台词" and group["opening_asr"] == original["opening"]
    group = original.copy()
    _confirmed_lines(tmp_path, [0, 90, 121, 240], [group])
    assert group == original
