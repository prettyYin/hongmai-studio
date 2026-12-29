"""A review batch is released together, against the confirmed revisions only."""
from sqlalchemy import select

from app import clip_worker
from app.config import settings
from app.models import ClipJob, ClipLibraryImport, ClipRevision, ClipSource
from app.services import clip_library_jobs as jobs, clip_review_batch as review
from test_clip_lab import BASE, fake_engine, product, upload


def test_hold_survives_rescan_drafts_retries_and_individual_confirmation(
        client, super_admin_headers, operator_headers, fake_engine, product, db_session, monkeypatch):
    h = super_admin_headers
    monkeypatch.setattr(settings, "CLIP_SCRIPTS", False)
    monkeypatch.setattr(settings, "CLIP_RECOMMENDATIONS", False)
    material = {**product, "destination": "material"}
    first, second, other = [
        upload(client, h, material, content, batch)["source_id"]
        for content, batch in [(b"first", "A"), (b"second", "A"), (b"other", "B")]]
    assert upload(client, h, material, b"first", "B")["duplicate"]
    for _ in range(3):
        assert clip_worker.process_one()

    def detail(sid):
        return client.get(f"{BASE}/sources/{sid}", headers=h).json()

    def save(sid, confirm):
        r = client.patch(f"{BASE}/sources/{sid}/cuts", headers=h, json={
            "version": detail(sid)["version"], "cuts": [9, 22], "confirm": confirm})
        assert r.is_success, r.text
        return r.json()

    def imports():
        return {r["source_id"]: r for r in client.get(f"{BASE}/assets/imports", headers=h).json()}

    def release(versions, headers=h):
        return client.post(f"{BASE}/sources/{first}/review-batch/release", headers=headers,
                           json={"versions": versions})

    stale = jobs._claim()
    review.hold(db_session, [first, second])
    db_session.commit()
    assert not db_session.execute(jobs._owned(*stale).values(status="ready")).rowcount
    db_session.rollback()
    jobs.discover()
    records = imports()
    assert all(records[i]["status"] == review.HELD for i in (first, second))
    assert records[other]["status"] == "queued" and not detail(other)["review_batch"]
    assert client.post(BASE+"/assets/imports/retry", headers=h,
                       json={"ids": [records[first]["id"]]}).json()["queued"] == 0
    assert len(save(first, False)["review_batch"]) == 2
    save(first, True)
    assert release({first: 3, second: 1}).status_code == 409
    assert all(m["confirmed"] for m in save(second, True)["review_batch"])
    assert release({first: 3}).status_code == 409
    save(second, False)
    assert release({first: 3, second: 2}).status_code == 409
    save(second, True)
    versions = {first: 3, second: 4}
    assert not release(versions, operator_headers).is_success
    jobs.discover()
    assert jobs._claim()[0] == records[other]["id"]
    assert jobs._claim() is None
    assert release(versions).json() == {"queued": 2}
    assert release(versions).status_code == 409
    assert not detail(first)["review_batch"]
    assert {jobs._claim()[0], jobs._claim()[0]} == {imports()[i]["id"] for i in versions}
    assert jobs._claim() is None


def test_held_whole_assets_cannot_be_used_as_donors(
        client, super_admin_headers, fake_engine, product, db_session, monkeypatch):
    h = super_admin_headers
    monkeypatch.setattr(settings, "CLIP_SCRIPTS", False)
    monkeypatch.setattr(settings, "CLIP_RECOMMENDATIONS", False)
    sid = upload(client, h, {**product, "destination": "material"})["source_id"]
    assert clip_worker.process_one()
    rev = db_session.scalar(select(ClipRevision).filter_by(source_id=sid))
    source = db_session.get(ClipSource, sid)
    db_session.add(ClipJob(kind="recommend", source_id=sid, revision_id=rev.id, status="ready",
                           created_by=source.created_by, result={"groups": [{"start_frame": 0, "end_frame": 22}]}))
    db_session.commit()
    url = f"{BASE}/sources/{sid}/originals"
    assert len(client.get(url, headers=h).json()) == 1
    review.hold(db_session, [sid])
    db_session.commit()
    assert client.get(url, headers=h).json() == []
    assert client.get(url+"/1/0/22", headers=h).status_code == 409
    assert client.get(f"{BASE}/sources/{sid}/recommendations", headers=h).is_success
