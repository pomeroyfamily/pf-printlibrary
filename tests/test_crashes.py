"""A file that takes its reader down must not take the rest of the library with it (0.6.1)."""
import time
import zipfile

import pytest

from app import ai, dupes, scanner, zips
from app.db import Database
from app.onejob import OneJob, ReaderCrashed

from . import crash_jobs
from .conftest import make_stl


@pytest.fixture
def lib(tmp_path):
    m = tmp_path / "m"
    for i in range(8):
        make_stl(m / f"part{i}.stl", i + 1)
    db = Database(tmp_path / "x.db")
    for mod in (ai, dupes, zips):
        mod.init_schema(db)
    db.set_settings({"scan_roots": [str(m)]})
    yield m, db, tmp_path
    db.close()


def _scan(db, tmp_path):
    s = scanner.Scanner(db, tmp_path / "t", 2)
    s.start()
    s.wait()
    return s


def _status(db):
    return {r["name"]: r["status"] for r in db.query("SELECT name, status FROM files")}


def test_scan_gets_past_files_that_crash_it(lib, monkeypatch):
    m, db, tmp = lib
    make_stl(m / "bomb.stl", 50)
    make_stl(m / "other_bomb.stl", 51)
    monkeypatch.setattr(scanner, "process_file", crash_jobs.process_file)
    s = _scan(db, tmp)
    assert s.progress["status"] == "done"
    assert set(_status(db).values()) == {"ok"} and len(_status(db)) == 10
    bad = db.one("SELECT hash, error FROM files WHERE name='bomb.stl'")
    assert bad["hash"] and "crashed" in bad["error"]              # still findable, and it says why it has no picture
    assert not db.one("SELECT 1 FROM files WHERE error IS NOT NULL AND name LIKE 'part%'")
    s = _scan(db, tmp)                                            # not read again while it's unchanged
    assert s.progress["status"] == "done" and s.progress["changed"] == 0


def test_scan_gets_past_a_crash_noticed_while_handing_over_a_file(lib, monkeypatch):
    """The worker can die between two waits; then it's submit() that says so, not a result (0.7.0)."""
    m, db, tmp = lib
    real, calls = scanner.ProcessPoolExecutor, []

    class Pool(real):
        def submit(self, *a, **k):
            calls.append(1)
            if len(calls) in (3, 5):
                raise scanner.BrokenProcessPool("a worker died")
            return super().submit(*a, **k)
    monkeypatch.setattr(scanner, "ProcessPoolExecutor", Pool)
    s = _scan(db, tmp)
    assert s.progress["status"] == "done"
    assert len(_status(db)) == 8 and set(_status(db).values()) == {"ok"}


def test_files_marked_unreadable_by_the_old_bug_recover(lib):
    m, db, tmp = lib
    _scan(db, tmp)
    db.execute("UPDATE files SET status='error', error='BrokenProcessPool: x'")
    _scan(db, tmp)
    assert set(_status(db).values()) == {"ok"}


def test_one_bad_zip_doesnt_fail_the_rest(lib, monkeypatch):
    m, db, tmp = lib
    for i, n in enumerate(["a.zip", "bomb.zip", "c.zip", "d.zip"]):
        with zipfile.ZipFile(m / n, "w") as z:
            z.write(m / f"part{i}.stl", f"in{i}.stl")
    _scan(db, tmp)
    for h in [r["hash"] for r in db.query("SELECT hash FROM files WHERE name IN ('c.zip', 'd.zip')")]:
        db.execute("INSERT INTO zip_index(zip_hash, members, models, error) VALUES(?, 0, 0, 'BrokenProcessPool: x')", (h,))
    monkeypatch.setattr(zips, "read_zip", crash_jobs.read_zip)
    z = zips.ZipIndexer(db, tmp / "t", tmp / "tmp")
    assert len(z.todo()) == 4                                     # the two the old bug failed are read again
    z.start()
    z.wait()
    got = {r["name"]: (r["members"], r["error"]) for r in db.query(
        "SELECT f.name, z.members, z.error FROM zip_index z JOIN files f ON f.hash = z.zip_hash")}
    assert [got[n] for n in ("a.zip", "c.zip", "d.zip")] == [(1, None)] * 3
    assert "crashed" in got["bomb.zip"][1] and z.todo() == []


def test_one_bad_mesh_doesnt_fail_the_other_fingerprints(lib, monkeypatch):
    m, db, tmp = lib
    make_stl(m / "a_bomb.stl", 50)
    _scan(db, tmp)
    db.execute("DELETE FROM geom")
    monkeypatch.setattr(dupes, "_fp_job", crash_jobs.fp_job)
    f = dupes.Fingerprinter(db)
    f.start()
    f.wait()
    assert db.one("SELECT count(*) AS n FROM geom WHERE tris IS NOT NULL")["n"] == 8
    assert "crashed" in db.one("SELECT error FROM geom WHERE tris IS NULL")["error"] and f.todo() == []


def test_a_stuck_job_is_stopped_and_the_next_one_runs(tmp_path):
    p = make_stl(tmp_path / "stuck.stl")
    q = make_stl(tmp_path / "fine.stl")
    t = time.monotonic()
    with OneJob() as one:
        with pytest.raises(ReaderCrashed):
            one.run(crash_jobs.fp_job, str(p), timeout=3)
        assert one.run(crash_jobs.fp_job, str(q), timeout=30)["tris"] == 4
    assert time.monotonic() - t < 40
