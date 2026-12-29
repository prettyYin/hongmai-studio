import sqlite3
from contextlib import closing

import pytest

from scripts.clip_cut_eval import compare, evaluate


def test_pairing_prioritizes_count_then_exact_matches():
    result = compare([36, 85], [36, 84])
    assert result["matched"] == 2 and result["exact"] == 1
    assert result["offsets"] == [{"from": 85, "to": 84}]
    assert compare([20, 21], [21, 22])["matched"] == 2
    assert compare([20, 21], [21])["extra"] == [20]
    assert compare([21], [20, 21])["missed"] == [20]
    assert compare([], [1])["precision"] is None
    assert compare([1], [])["recall"] is None
    assert compare([1, 4423, 4424, 4425], [1])["extra"] == [4423, 4424, 4425]
    with pytest.raises(ValueError):
        compare([1, 1], [1])


def test_scoring_rejects_newer_draft_and_does_not_collect_other_sources():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE clip_sources(id, version, deleted_at);
            CREATE TABLE clip_revisions(id, source_id, version, kind, cuts);
            INSERT INTO clip_sources VALUES(1, 2, NULL), (2, 3, NULL);
            INSERT INTO clip_revisions VALUES
                (1, 1, 1, 'original', '[10,20]'), (2, 1, 2, 'confirmed', '[10,30]'),
                (3, 2, 1, 'original', '[5]'), (4, 2, 2, 'confirmed', '[6]'), (5, 2, 3, 'draft', '[7]');
            PRAGMA query_only = ON;
        """)
        with pytest.raises(ValueError, match="尚未确认"):
            evaluate(db, [1, 2])
        row, = evaluate(db, [1])
        assert row["extra"] == [20] and row["missed"] == [30]
        assert row["precision"] == row["recall"] == 0.5
