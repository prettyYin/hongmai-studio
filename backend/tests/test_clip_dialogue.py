"""Smart remix speech uses the same API, planning and worker as picture-only jobs."""
import io
import wave
from types import SimpleNamespace as NS

import numpy as np
import pytest
from sqlalchemy import select

from app import clip_worker
from app.models import AuditLog, ClipJob, ClipSpeechDraft
from app.services.clip_studio import Studio
from app.services.clip_combinations import Pick, Space
from app.models.clip_studio import ClipOutput
from app.services import clip_dialogue as speech, clip_dub as dub, clip_captions
from app.services.clip_lab_storage import media_path
from test_clip_remix import API, ffmpeg, pair, scene


def _script(db, source):
    return db.scalar(select(ClipJob).filter_by(source_id=source.id, kind="script"))


def _payload(response, **extra):
    p = response["plan"]
    return dict(editor=True, count=1, token=p["token"], version=response["version"],
                draft_version=response["speech"]["version"], reuse=response["reuse"],
                selection={str(r["start_frame"]): [r["replacement"]["asset_id"], r["replacement"]["segment"]]
                           for r in p["positions"] if r["replacement"]}, **extra)


def _change(book, key, text):
    return dict(version=book["version"], changes=[dict(key=key, token=book["cues"][key]["token"], text=text)])


def test_donor_cues_seek_on_original_clock_without_changing_voice_times():
    movie = NS(revision=NS(cuts=[]), times=[0, 20000])
    cue = dict(place="20/8", start_ms=12500, end_ms=13400, text="换入的第二句")
    book = NS(inputs=NS(main=movie, movies={2: movie}, assets={8: NS(source_id=2)}),
              refs={20: 8}, bounds={"20/8": (12000, 14000)}, cues={"20/8:1": cue},
              edits={}, errors={}, checks={}, base={}, version=0)
    node = dict(key="20-140", whole_asset=8, start_ms=1000, end_ms=5000, children=[])
    result = speech.Dialogue.decorate(book, [node])
    assert result["cues"]["20/8:1"]["seek_ms"] == 2000
    assert result["cues"]["20/8:1"]["start_ms"] == 12500


def test_draft_version_scope_and_freeze(pair, client, db_session, super_admin_headers, operator_headers, monkeypatch):
    s, _, _ = pair
    db, h = db_session, super_admin_headers
    url = f"{API}/studio/{s.id}"
    def plan(**extra):
        r = client.post(url+"/plan", headers=h, json=dict(editor=True, **extra))
        assert r.is_success, r.text
        return r.json()
    book = plan()["speech"]
    assert set(book["cues"]) == {"main:1"}
    assert book["cues"]["main:1"]["text"] == "测试口播"
    patch = _change(book, "main:1", " 重新讲解 ")
    assert client.patch(url+"/speech", headers=operator_headers, json=patch).status_code in (403, 404)
    assert client.patch(url+"/speech", headers=h, json=patch).json() == {"version": 1}
    assert client.patch(url+"/speech", headers=h, json=patch).status_code == 409
    entries = list(db.scalars(select(AuditLog.request_summary).filter_by(path=url+"/speech")))
    assert entries and all(row == {"personal_draft": True} for row in entries)
    assert plan()["tree"][0]["speech"] == "重新讲解"
    assert _script(db, s).result["lines"][1]["edit"] == "测试口播"
    quick = client.post(url+"/plan", headers=h, json={}).json()
    assert quick["speech"] is None and quick["tree"][0]["speech"] == "测试口播"
    draft = db.scalar(select(ClipSpeechDraft))
    assert draft.parent == 0 and len(draft.edits) == 1

    # Only the voice inference is replaced. The actual worker, ASS and delivery stay real.
    def prepare(movie, edit):
        path = media_path(f"Cache/remix-speech/{movie.source.id}/" + "a"*64 + ".wav")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(dub.encode(dub.decode(media_path(s.storage_key), 50, 850)))
        return path, 800
    monkeypatch.setattr(dub, "prepare", prepare)
    monkeypatch.setattr(dub, "mix_stamp", lambda m: ["fixture"])
    monkeypatch.setattr(dub, "mix", lambda m, e, p: dub.decode(media_path(s.storage_key),
                        e["start_ms"], e["end_ms"], channels=2))
    a = plan(reuse="original")
    assert a["repeat"] == a["total"] and a["capacity"] == [[a["total"], 1]]
    assert not a["plan"]["replaced"]
    listen = dict(key="main:1", version=1, token=book["cues"]["main:1"]["token"], mode="voice")
    r = client.post(url+"/speech/listen", headers=h, json=listen)
    assert r.is_success and r.content.startswith(b"RIFF")
    assert client.post(url+"/speech/listen", headers=h, json=dict(listen, version=0)).status_code == 409
    body = _payload(a)
    assert client.post(url+"/batches", headers=h, json=dict(body, count=2)).status_code == 409
    submitted = client.post(url+"/batches", headers=h, json=body)
    assert submitted.is_success, submitted.text
    key = submitted.json()["ids"][0]
    assert not plan(reuse="original")["capacity"]
    assert client.post(url+"/batches", headers=h, json=body).status_code == 409
    assert client.patch(url+"/speech", headers=h, json=_change(a["speech"], "main:1", "又一版")).is_success
    assert client.post(url+"/batches", headers=h, json=body).status_code == 409
    # A shared edit made after submission must not invalidate or change this movie.
    script = _script(db, s)
    old = script.result
    lines = old["lines"].copy()
    lines[1] = dict(lines[1], edit="共享变更")
    script.result = dict(old, lines=lines)
    db.commit()
    assert clip_worker.process_one()
    db.expire_all()
    job = db.get(ClipJob, key)
    assert job.status == "ready", job.error
    assert job.result["dialogue"]["main:1"]["text"] == "重新讲解"
    assert job.result["plan"]["positions"][0]["speech"] == "重新讲解"
    assert db.get(ClipOutput, key).details["replaced"] == 0
    assert client.get(f"{API}/remixes/{key}/preview", headers=h).is_success
    compared = client.post(url+f"/plan?result={key}", headers=h, json={}).json()
    assert compared["tree"][0]["speech"] == "重新讲解"
    assert "main:1" in plan(parent=key)["speech"]["errors"]
    script.result = old
    db.commit()
    inherited = plan(parent=key, reuse="parent")
    assert inherited["speech"]["cues"]["main:1"]["initial"] == "重新讲解"
    assert inherited["taken"] and not inherited["capacity"]
    p = dict(_change(inherited["speech"], "main:1", "换个说法"), parent=key)
    assert client.patch(url+"/speech", headers=h, json=p).is_success
    child = plan(parent=key, reuse="parent")
    assert child["capacity"] == [[child["total"], 1]]
    assert plan()["speech"]["cues"]["main:1"]["text"] == "又一版"
    r = client.post(url+"/batches", headers=h, json=_payload(child, parent=key))
    assert r.is_success, r.text
    child_id = r.json()["ids"][0]
    assert client.post(f"{API}/studio/outputs/{child_id}/cancel", headers=h).is_success
    assert plan(parent=key, reuse="parent")["capacity"]
    assert client.patch(url+"/speech", headers=h, json=dict(parent=key, version=1, reset="initial")).is_success
    assert plan(parent=key)["speech"]["cues"]["main:1"]["text"] == "重新讲解"
    assert client.patch(url+"/speech", headers=h, json=dict(parent=key, version=2, reset="original")).is_success
    restored = plan(parent=key)["speech"]
    assert restored["has_initial"] and not restored["edits"]
    assert client.patch(url+"/speech", headers=h, json=dict(version=2, reset="original")).is_success
    assert not plan(reuse="original")["capacity"]


def test_script_staleness_and_lip_guard(pair, client, db_session, super_admin_headers):
    source = pair[0]
    h = super_admin_headers
    url = f"{API}/studio/{source.id}"
    script = _script(db_session, source)
    def plan():
        return client.post(url+"/plan", headers=h, json=dict(editor=True)).json()["speech"]
    script.result = dict(revision=4, lines=[dict(start_ms=0, end_ms=10, is_speech=False, text="歌"),
        *script.result["lines"], dict(start_ms=2600, end_ms=3150, text="出镜")])
    db_session.commit()
    data = plan()
    assert set(data["cues"]) == {"main:2", "main:3"}
    assert data["cues"]["main:3"]["blocked"]
    for key, text, code in [("main:3", "新词", 409), ("main:2", "  ", 422), ("main:2", "改文", 200)]:
        assert client.patch(url+"/speech", headers=h, json=_change(data, key, text)).status_code == code
    script.result = dict(script.result, revision=5, lines=[*script.result["lines"][:-1],
                         dict(start_ms=2600, end_ms=3150, text="改了无关句")])
    db_session.commit()
    assert not plan()["errors"]
    lines = script.result["lines"].copy()
    lines[2] = dict(lines[2], edit="共享稿变更")
    script.result = dict(revision=6, lines=lines)
    db_session.commit()
    stale = plan()
    assert "main:2" in stale["errors"]
    assert stale["edits"]["main:2"]["text"] == "改文"
    assert stale["cues"]["main:2"]["original"] == "共享稿变更"
    assert client.patch(url+"/speech", headers=h, json=_change(stale, "main:2", "改文")).is_success
    assert not plan()["errors"]


def test_cue_identity_content_and_window(tmp_path):
    assert speech.reading("三十岁， 你好！") == speech.reading("三十岁\n你好")
    assert speech.reading("三十岁") != speech.reading("三十五岁")
    assert speech.reading("3.5") != speech.reading("35")
    assert speech.terms("不用手指，它不防水") == (set(), {"手指", "防水"})
    assert speech.terms("不要用手指，请用刷头点涂") == ({"刷头", "上料"}, {"手指"})
    line = dict(index=0, start_ms=1420, end_ms=2500)
    assert not speech.intersects(line, 0, 1433)
    assert speech.intersects(line, 1433, 1867) and speech.intersects(line, 1867, 6300)
    movie = NS(lines=[line, dict(start_ms=3000, end_ms=3600)], ranges=[], times=[0, 3600])
    audio = np.zeros(16000*4, dtype=np.float32)
    assert dub.window(movie, line, audio) == 2800
    audio[2600*16:3000*16] = .1
    assert dub.window(movie, line, audio) == 2600
    with pytest.raises(ValueError, match="缩短"):
        dub.fit(audio, 16000, 1000, 1000, .2, tmp_path)
    with wave.open(io.BytesIO(dub.encode(audio))) as wav:
        assert wav.getframerate() == 48000
    clip_captions.script(tmp_path, [[1000, 2000, "改稿", "原句"]], tmp_path/"x.ass", 720, 1280, shift=2000)
    assert "0:00:03.00,0:00:04.00" in (tmp_path/"x.ass").read_text("utf-8")


@pytest.mark.parametrize("place", ["main", "0/7"])
def test_whole_switch_requires_the_edited_voice_but_local_swaps_remain(place):
    def pick(asset=None, whole=False):
        choice = NS(asset_id=asset, whole=whole, segment=None) if asset else None
        row = NS(start_frame=0, end_frame=20, start_ms=0, end_ms=900, replacement=choice)
        return Pick(row, str(asset), frozenset(), 0 if asset else 900, whole=whole)
    group = [pick(7, True), pick(8), pick()]
    book = object.__new__(speech.Dialogue)
    book.edits = {"line": dict(place=place, start_ms=100, end_ms=750)}
    Studio.protect_speech(NS(dialogue=book, groups=[group]))
    space = Space([group], [], allow_original=True)
    assert bool(space.resolve({"0": [7, None]})) == (place == "0/7")
    assert bool(space.resolve({"0": [8, None]})) == (place == "main")
    assert bool(space.resolve({})) == (place == "main")
    assert space.capacity == ({0: 1, 900: 1} if place == "main" else {0: 1})


def test_picture_change_and_protected_pin():
    book = NS(errors={}, checks={})
    changed = ([("main:2", {})], {"鼻翼"}, {"手指"})
    assert speech.picture_check(book, changed, {"鼻翼", "粉扑"}, False)
    assert not speech.picture_check(book, changed, {"眼下", "手指"}, True)
    assert "固定画面" in book.errors["main:2"]
    assert speech.picture_check(book, changed, set(), False)
    assert "标注" in book.checks["main:2"]
