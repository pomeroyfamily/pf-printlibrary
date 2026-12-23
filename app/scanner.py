"""Walk the scan folders, catalog every model file, and keep the catalog in step with the disk.

- Unchanged files (same size + modified time) are skipped, so rescans are quick.
- Nothing on disk is ever changed: the scanner only reads.
- A file that disappears is marked 'missing', never deleted from the catalog, so its history is kept.
- If a whole scan folder can't be reached (share offline), nothing under it is marked missing.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import multiprocessing
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from pathlib import Path

from . import dupes, names, zips
from .db import Database
from .onejob import OneJob, ReaderCrashed
from .render import read_obj, read_stl, render
from .threemf import make_thumb, read_3mf

log = logging.getLogger("printlibrary.scanner")

CHUNK = 1024 * 1024
# bump when the scanner reads more from files: unchanged files are read again once (not re-hashed)
META_VERSION = 3
SKIP_DIRS = {"#recycle", "@eadir", ".recycle", "$recycle.bin", ".zfs", ".snapshot", "system volume information"}


def file_hash(path: str) -> str:
    h = hashlib.blake2b(digest_size=20)
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Found:
    path: str
    root: str
    size: int
    mtime: float
    known_hash: str | None = None   # same size+mtime as last time: reuse the hash, just re-read the metadata


@dataclass
class Processed:
    found: Found
    hash: str | None = None
    meta: dict | None = None
    thumb: str | None = None
    thumbs: list | None = None
    geom: dict | None = None          # STL/OBJ shape fingerprint (duplicate review)
    error: str | None = None
    note: str | None = None           # cataloged, but reading what's inside crashed: kept with the file


# ---------------------------------------------------------------------------------------------------------
# Reading a file (hash, 3MF metadata, pictures, STL drawing) runs in separate worker processes: drawing an STL is
# CPU-heavy Python, and in the web server's own process it would slow every page while a scan runs.
# ---------------------------------------------------------------------------------------------------------
def _worker_init() -> None:
    try:
        os.nice(10)  # scanning yields to everything else on the NAS
    except (AttributeError, OSError):
        pass


def store_thumb(thumbs_dir: Path, png: bytes) -> str | None:
    key = hashlib.blake2b(png, digest_size=16).hexdigest() + "-512.webp"
    dest = thumbs_dir / key
    if not dest.exists():
        try:
            tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
            tmp.write_bytes(make_thumb(png))
            tmp.replace(dest)
        except Exception as e:
            log.warning("thumbnail failed: %s", e)
            return None
    return key


def process_file(f: Found, thumbs_dir: Path) -> Processed:
    res = Processed(f)
    try:
        res.hash = f.known_hash or file_hash(f.path)
        ext = f.path.rsplit(".", 1)[-1].lower()
        if ext == "3mf":
            info = read_3mf(f.path)
            res.meta = {
                "printer_model": info.printer_model, "application": info.application,
                "designer": info.designer, "designer_id": info.designer_id, "title": info.title,
                "plates": info.plates, "colors": info.colors, "source_files": info.source_files,
                "process": info.process,
            }
            if info.thumbnail:
                res.thumb = store_thumb(thumbs_dir, info.thumbnail)
            res.thumbs = [{"kind": "plate", "n": n, "thumb": t}
                          for n, png in info.plate_images if (t := store_thumb(thumbs_dir, png))]
            if not res.thumbs and res.thumb:
                res.thumbs = [{"kind": "plate", "n": 1, "thumb": res.thumb}]
            have = {t["thumb"] for t in res.thumbs}
            k = 0
            for png in info.project_images:
                t = store_thumb(thumbs_dir, png)
                if t and t not in have:  # Bambu's cover is often plate 1 again
                    have.add(t)
                    k += 1
                    res.thumbs.append({"kind": "photo", "n": k, "thumb": t})
            if not res.thumb and res.thumbs:
                res.thumb = res.thumbs[0]["thumb"]
        elif ext in ("stl", "obj"):
            # no picture inside: draw one. A model that can't be drawn is still cataloged.
            t = None
            try:
                tris = read_obj(f.path) if ext == "obj" else read_stl(f.path)
                if len(tris) == 0:
                    raise ValueError("empty mesh")
                res.geom = dupes.fingerprint(tris)
                t = store_thumb(thumbs_dir, render(tris))
            except Exception as e:
                log.warning("could not draw %s: %s", f.path, e)
            if t:
                res.thumb = t
                res.thumbs = [{"kind": "render", "n": 1, "thumb": t}]
    except Exception as e:  # a broken file must not stop the scan
        res.error = f"{type(e).__name__}: {e}"
    return res


def hash_only(f: Found) -> Processed:
    return Processed(f, hash=f.known_hash or file_hash(f.path))


class Scanner:
    def __init__(self, db: Database, thumbs_dir: Path, workers: int = 2):
        self.db = db
        self.thumbs_dir = thumbs_dir
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        self.workers = workers
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.progress: dict = {"running": False}
        self.on_done = None   # called after every scan (AI tags hook in here)

    # -- control ------------------------------------------------------------------------------------------
    def start(self) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(target=self._run_safe, name="scanner", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        self._stop.set()

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    # -- the scan -----------------------------------------------------------------------------------------
    def _run_safe(self) -> None:
        scan_id = self.db.execute("INSERT INTO scans(started, status) VALUES(?, 'running')", (time.time(),)).lastrowid
        self.progress = {"running": True, "scan_id": scan_id, "seen": 0, "added": 0, "changed": 0,
                         "missing": 0, "errors": 0, "current": None, "offline_roots": []}
        status, message = "done", None
        try:
            self._run()
            if self._stop.is_set():
                status = "stopped"
        except Exception as e:  # keep the app alive; record why
            log.exception("scan failed")
            status, message = "failed", str(e)
        p = self.progress
        if p.get("offline_roots"):
            message = (message + "; " if message else "") + "not reachable: " + ", ".join(p["offline_roots"])
        self.db.execute("UPDATE scans SET finished=?, status=?, seen=?, added=?, changed=?, missing=?, errors=?, "
                        "message=? WHERE id=?",
                        (time.time(), status, p["seen"], p["added"], p["changed"], p["missing"], p["errors"],
                         message, scan_id))
        self.progress = {**p, "running": False, "status": status, "current": None}
        if self.on_done:
            try:
                self.on_done(status)
            except Exception:
                log.exception("after-scan hook failed")

    def _run(self) -> None:
        settings = self.db.get_settings()
        exts = {e.lower().lstrip(".") for e in settings["extensions"]}
        roots = [r.rstrip("/") or "/" for r in settings["scan_roots"]]
        started = time.time()

        for root in roots:
            if self._stop.is_set():
                return
            if not os.path.isdir(root):
                log.warning("scan folder not reachable: %s", root)
                self.progress["offline_roots"].append(root)
                continue
            self._scan_root(root, exts, started)
            if self._stop.is_set():
                return
            # everything under this root not seen in this pass is gone
            cur = self.db.execute("UPDATE files SET status='missing' WHERE root=? AND last_seen < ? AND status != 'missing'",
                                  (root, started))
            self.progress["missing"] += cur.rowcount

    def _walk(self, root: str, exts: set[str]):
        stack = [root]
        while stack and not self._stop.is_set():
            d = stack.pop()
            try:
                with os.scandir(d) as it:
                    for e in it:
                        try:
                            if e.is_dir(follow_symlinks=False):
                                if e.name.lower() not in SKIP_DIRS and not e.name.startswith("."):
                                    stack.append(e.path)
                            elif e.is_file(follow_symlinks=False):
                                ext = e.name.rsplit(".", 1)[-1].lower() if "." in e.name else ""
                                if ext in exts:
                                    st = e.stat()
                                    yield Found(e.path, root, st.st_size, st.st_mtime)
                        except OSError as err:
                            log.warning("skipping %s: %s", e.path, err)
            except OSError as err:
                log.warning("cannot read folder %s: %s", d, err)

    def _scan_root(self, root: str, exts: set[str], started: float) -> None:
        known = {r["path"]: (r["size"], r["mtime"], r["status"], r["meta_ver"], r["hash"])
                 for r in self.db.query("SELECT path, size, mtime, status, meta_ver, hash FROM files WHERE root=?",
                                        (root,))}
        touch: list[str] = []
        todo: list[Found] = []

        for f in self._walk(root, exts):
            self.progress["seen"] += 1
            k = known.get(f.path)
            same = bool(k) and k[0] == f.size and abs(k[1] - f.mtime) < 0.001
            if same and k[2] == "ok" and (k[3] or 0) >= META_VERSION:
                touch.append(f.path)
                if len(touch) >= 500:
                    self._touch(touch, started)
                    touch = []
            else:
                if same and k[2] == "ok" and k[4]:
                    f.known_hash = k[4]
                todo.append(f)
        self._touch(touch, started)

        if not todo:
            return
        # spawn (not fork): the web server has threads running, and forking a threaded process is unsafe
        ctx = multiprocessing.get_context("spawn")
        pool = ProcessPoolExecutor(max_workers=self.workers, mp_context=ctx, initializer=_worker_init)
        try:
            pending: dict = {}
            it = iter(todo)
            while True:
                suspects: list[Found] = []
                while not self._stop.is_set() and len(pending) < self.workers * 2:
                    f = next(it, None)
                    if f is None:
                        break
                    try:
                        pending[pool.submit(process_file, f, self.thumbs_dir)] = f
                    except BrokenProcessPool:  # a worker died since the last wait: this file wasn't started (0.7.0)
                        suspects.append(f)
                        break
                if not pending and not suspects:
                    break
                done = wait(pending, return_when=FIRST_COMPLETED).done if pending else set()
                for fut in done:
                    f = pending.pop(fut)
                    self.progress["current"] = f.path
                    try:
                        res = fut.result()
                    except BrokenProcessPool:  # a worker died: any of the files being read could be why
                        suspects.append(f)
                        continue
                    except Exception as e:
                        res = Processed(f, error=f"{type(e).__name__}: {e}")
                    if not self._stop.is_set():
                        self._save(res, is_new=f.path not in known)
                if suspects:
                    # the pool is unusable now: read what it was busy with one by one, then carry on with a new one
                    suspects += pending.values()
                    pending.clear()
                    pool.shutdown(wait=False, cancel_futures=True)
                    self._read_alone(suspects, known)
                    pool = ProcessPoolExecutor(max_workers=self.workers, mp_context=ctx, initializer=_worker_init)
                if self._stop.is_set():
                    for fut in pending:
                        fut.cancel()
                    break
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    def _read_alone(self, files: list[Found], known: dict) -> None:
        """One file at a time, so a crash names its file. That file is still cataloged (name, folder, exact copies),
        without what's inside it, and isn't read again until it changes."""
        with OneJob(_worker_init) as one:
            for f in files:
                if self._stop.is_set():
                    return
                self.progress["current"] = f.path
                try:
                    res = one.run(process_file, f, self.thumbs_dir)
                except ReaderCrashed as e:
                    log.warning("%s: %s", f.path, e)
                    try:
                        res = one.run(hash_only, f)
                        res.note = f"Cataloged by name only: {e}"
                    except Exception as e2:
                        res = Processed(f, error=f"{type(e2).__name__}: {e2}")
                except Exception as e:
                    res = Processed(f, error=f"{type(e).__name__}: {e}")
                if not self._stop.is_set():
                    self._save(res, is_new=f.path not in known)

    def _touch(self, paths: list[str], when: float) -> None:
        if not paths:
            return
        with self.db.transaction():
            self.db.conn.executemany("UPDATE files SET last_seen=? WHERE path=?", [(when, p) for p in paths])

    def _save(self, r: Processed, is_new: bool) -> None:
        f = r.found
        if r.error == "stopped":
            return
        if r.geom and r.hash:
            dupes.save(self.db, r.hash, r.geom)
        name = os.path.basename(f.path)
        rel = os.path.relpath(os.path.dirname(f.path), f.root)
        folder = "" if rel == "." else rel.replace(os.sep, "/")
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        m = r.meta or {}
        family = names.family_from_model(m.get("printer_model"))
        source = "file" if family else None
        if not family and ext == "3mf":
            family = names.family_from_name(name)
            source = "name" if family else None
        now = time.time()
        row = dict(
            path=f.path, root=f.root, folder=folder, name=name, ext=ext, size=f.size, mtime=f.mtime,
            hash=r.hash, stem=names.normalize_stem(name),
            printer_model=m.get("printer_model"), printer_family=family, printer_source=source,
            application=m.get("application"), designer_id=m.get("designer_id"), designer=m.get("designer"),
            title=m.get("title"), plates=m.get("plates"),
            colors=json.dumps(m.get("colors") or []), source_files=json.dumps(m.get("source_files") or []),
            process=m.get("process"), thumb=r.thumb, thumbs=json.dumps(r.thumbs or []), meta_ver=META_VERSION,
            status="error" if r.error else "ok", error=r.error or r.note, now=now,
        )
        with self.db.transaction():
            self.db.execute("""
                INSERT INTO files(path, root, folder, name, ext, size, mtime, hash, stem, printer_model,
                    printer_family, printer_source, application, designer_id, designer, title, plates, colors,
                    source_files, process, thumb, thumbs, meta_ver, status, error, first_seen, last_seen)
                VALUES(:path, :root, :folder, :name, :ext, :size, :mtime, :hash, :stem, :printer_model,
                    :printer_family, :printer_source, :application, :designer_id, :designer, :title, :plates,
                    :colors, :source_files, :process, :thumb, :thumbs, :meta_ver, :status, :error, :now, :now)
                ON CONFLICT(path) DO UPDATE SET root=excluded.root, folder=excluded.folder, name=excluded.name,
                    ext=excluded.ext, size=excluded.size, mtime=excluded.mtime, hash=excluded.hash,
                    stem=excluded.stem, printer_model=excluded.printer_model,
                    printer_family=excluded.printer_family, printer_source=excluded.printer_source,
                    application=excluded.application, designer_id=excluded.designer_id,
                    designer=excluded.designer, title=excluded.title, plates=excluded.plates,
                    colors=excluded.colors, source_files=excluded.source_files, process=excluded.process,
                    thumb=excluded.thumb, thumbs=excluded.thumbs, meta_ver=excluded.meta_ver,
                    status=excluded.status, error=excluded.error,
                    last_seen=excluded.last_seen
            """, row)
            fid = self.db.one("SELECT id FROM files WHERE path=?", (f.path,))["id"]
            text = names.search_text(name, folder, f.root.rsplit("/", 1)[-1], m.get("title"), m.get("designer"),
                                     m.get("printer_model"))
            self.db.execute("DELETE FROM files_fts WHERE rowid=?", (fid,))
            self.db.execute("INSERT INTO files_fts(rowid, text) VALUES(?, ?)", (fid, text))
            if ext == "zip" and r.hash:       # a ZIP read before keeps its picture and member names
                zi = self.db.one("SELECT * FROM zip_index WHERE zip_hash=?", (r.hash,))
                if zi:
                    zips.apply(self.db, r.hash, zi)
        if r.error:
            self.progress["errors"] += 1
        elif is_new:
            self.progress["added"] += 1
        else:
            self.progress["changed"] += 1


class AutoScan:
    """Runs a scan every N minutes (from Settings)."""

    def __init__(self, db: Database, scanner: Scanner):
        self.db, self.scanner = db, scanner
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="autoscan", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        self._stop.wait(5)
        while not self._stop.is_set():
            s = self.db.get_settings()
            interval = float(s.get("scan_interval_min") or 0)
            last = self.db.one("SELECT started FROM scans ORDER BY id DESC LIMIT 1")
            due = interval > 0 and s.get("scan_roots") and (not last or time.time() - last["started"] >= interval * 60)
            if due and not self.scanner.is_running():
                self.scanner.start()
            self._stop.wait(30)
