"""Inside ZIP files, without unpacking them to disk.

- Every cataloged ZIP is read once in the background (its file list is cheap; a picture costs one member read):
  member names become searchable, the ZIP gets a picture (a 3MF's plate, a picture inside, or a drawn STL), and
  ZIPs holding 3D models show up as models.
- Members the same size as a cataloged file are hashed, so Duplicates can say "zipped copy".
- The model panel lists what's inside and can show a model member in 3D or hand a member to the browser.
Nothing is ever written into the model folders; a member needed as a file goes to the data folder's temp space.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from . import names
from .db import Database
from .onejob import OneJob

log = logging.getLogger("printlibrary.zips")

SCHEMA = """
CREATE TABLE IF NOT EXISTS zip_index (      -- one row per ZIP content hash once read
    zip_hash TEXT PRIMARY KEY,
    members  INTEGER,                      -- files inside
    models   INTEGER,                      -- 3D models inside (3MF / STL / OBJ)
    thumb    TEXT,
    thumbs   TEXT,
    text     TEXT,                         -- member names, for search
    error    TEXT,
    at       REAL
);
CREATE TABLE IF NOT EXISTS zip_members (
    zip_hash TEXT NOT NULL,
    name     TEXT NOT NULL,
    size     INTEGER,
    ext      TEXT,
    hash     TEXT,                         -- only for members the same size as a cataloged file
    PRIMARY KEY (zip_hash, name)
);
CREATE INDEX IF NOT EXISTS zip_members_hash ON zip_members(hash);
"""
MODEL_EXTS = ("3mf", "stl", "obj")
IMAGE_EXTS = ("jpg", "jpeg", "png", "webp", "gif", "bmp")
MAX_MEMBER_READ = 400 * 1024 * 1024      # bigger members aren't read for pictures or hashes
CHUNK = 1024 * 1024


def init_schema(db: Database) -> None:
    with db._lock:
        db.conn.executescript(SCHEMA)


def _ext(name: str) -> str:
    base = name.rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[-1].lower() if "." in base else ""


def visible(info: zipfile.ZipInfo) -> bool:
    n = info.filename
    base = n.rsplit("/", 1)[-1]
    return not info.is_dir() and not n.startswith("__MACOSX/") and not base.startswith("._") and base != ".DS_Store"


def kind(name: str) -> str:
    e = _ext(name)
    if e in MODEL_EXTS:
        return "model"
    if e in IMAGE_EXTS:
        return "image"
    if e == "pdf":
        return "pdf"
    if e in ("txt", "md", "nfo") or name.lower().rsplit("/", 1)[-1].startswith("readme"):
        return "text"
    if e in ("step", "stp", "f3d", "blend", "scad"):
        return "cad"
    return "other"


def list_members(path: str) -> list[dict]:
    with zipfile.ZipFile(path) as z:
        out = [{"name": i.filename, "size": i.file_size, "ext": _ext(i.filename), "kind": kind(i.filename)}
               for i in z.infolist() if visible(i)]
    order = {"model": 0, "image": 1, "pdf": 2, "text": 3, "cad": 4, "other": 5}
    out.sort(key=lambda m: (order[m["kind"]], m["name"].count("/"), m["name"].lower()))
    return out


def member_hash(z: zipfile.ZipFile, name: str) -> str:
    h = hashlib.blake2b(digest_size=20)          # same as the scanner's file hash
    with z.open(name) as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def extract_temp(z: zipfile.ZipFile, name: str, tmp_dir: Path) -> str:
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, p = tempfile.mkstemp(suffix="." + (_ext(name) or "bin"), dir=tmp_dir)
    with os.fdopen(fd, "wb") as out, z.open(name) as src:
        while chunk := src.read(CHUNK):
            out.write(chunk)
    return p


# ------------------------------------------------------------------ the background read (in a worker process)
def read_zip(path: str, thumbs_dir: str, tmp_dir: str, sizes: list[int]) -> dict:
    from .render import read_obj, read_stl, render
    from .scanner import store_thumb
    from .threemf import read_3mf
    res: dict = {"members": [], "thumbs": [], "error": None}
    want_sizes = set(sizes)
    td, tmp = Path(thumbs_dir), Path(tmp_dir)
    try:
        with zipfile.ZipFile(path) as z:
            infos = [i for i in z.infolist() if visible(i)]
            for i in infos:
                m = {"name": i.filename, "size": i.file_size, "ext": _ext(i.filename), "hash": None}
                if i.file_size in want_sizes and i.file_size <= MAX_MEMBER_READ:
                    try:
                        m["hash"] = member_hash(z, i.filename)
                    except Exception:
                        pass
                res["members"].append(m)
            shallow = sorted(infos, key=lambda i: (i.filename.count("/"), i.filename.lower()))
            pics: list[dict] = []
            for i in [i for i in shallow if _ext(i.filename) == "3mf" and i.file_size <= MAX_MEMBER_READ][:1]:
                try:
                    info = read_3mf(io.BytesIO(z.read(i.filename)))
                    for n, png in info.plate_images:
                        if (t := store_thumb(td, png)):
                            pics.append({"kind": "plate", "n": n, "thumb": t})
                    for k, png in enumerate(info.project_images, 1):
                        if (t := store_thumb(td, png)) and t not in {p["thumb"] for p in pics}:
                            pics.append({"kind": "photo", "n": k, "thumb": t})
                except Exception as e:
                    log.debug("3MF in zip unreadable: %s", e)
            for k, i in enumerate([i for i in shallow if _ext(i.filename) in IMAGE_EXTS
                                   and i.file_size <= 40 * 1024 * 1024][:6], 1):
                try:
                    if (t := store_thumb(td, z.read(i.filename))):
                        pics.append({"kind": "photo", "n": k, "thumb": t})
                except Exception:
                    pass
            if not pics:
                for i in [i for i in shallow if _ext(i.filename) in ("stl", "obj") and i.file_size <= 200 * 1024 * 1024][:1]:
                    p = extract_temp(z, i.filename, tmp)
                    try:
                        tris = read_obj(p) if p.endswith(".obj") else read_stl(p)
                        if (t := store_thumb(td, render(tris))):
                            pics.append({"kind": "render", "n": 1, "thumb": t})
                    except Exception as e:
                        log.debug("STL in zip unreadable: %s", e)
                    finally:
                        os.unlink(p)
            res["thumbs"] = pics
    except (zipfile.BadZipFile, OSError, ValueError) as e:
        res["error"] = f"{type(e).__name__}: {e}"
    return res


def _nice() -> None:
    try:
        os.nice(10)
    except OSError:
        pass


def apply(db: Database, zip_hash: str, idx_row) -> None:
    """Copy a ZIP's picture, model count and member names onto its catalog rows (every copy of that ZIP)."""
    rows = db.query("SELECT id, name, folder, root FROM files WHERE hash=? AND ext='zip'", (zip_hash,))
    for r in rows:
        db.execute("UPDATE files SET thumb=?, thumbs=?, members=? WHERE id=?",
                   (idx_row["thumb"], idx_row["thumbs"], idx_row["models"] or 0, r["id"]))
        text = names.search_text(r["name"], r["folder"], (r["root"] or "").rsplit("/", 1)[-1]) + " " + (idx_row["text"] or "")
        db.execute("DELETE FROM files_fts WHERE rowid=?", (r["id"],))
        db.execute("INSERT INTO files_fts(rowid, text) VALUES(?, ?)", (r["id"], text))


class ZipIndexer:
    def __init__(self, db: Database, thumbs_dir: Path, tmp_dir: Path):
        self.db, self.thumbs_dir, self.tmp_dir = db, thumbs_dir, tmp_dir
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.progress: dict = {"running": False, "done": 0, "total": 0}
        self.on_done = None

    def todo(self) -> list[tuple[str, str]]:
        return [(r["hash"], r["path"]) for r in self.db.query(
            "SELECT hash, min(path) AS path FROM files WHERE status='ok' AND ext='zip' AND hash IS NOT NULL "
            "AND hash NOT IN (SELECT zip_hash FROM zip_index WHERE COALESCE(error, '') NOT LIKE 'BrokenProcessPool%' "
            # before 0.6.1 one ZIP that crashed or stalled its reader failed all the ones after it: read those again
            "AND COALESCE(error, '') NOT LIKE 'TimeoutError%') GROUP BY hash")]

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="zips", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _run(self) -> None:
        work = self.todo()
        self.progress = {"running": bool(work), "done": 0, "total": len(work)}
        if not work:
            return
        sizes = [r["size"] for r in self.db.query("SELECT DISTINCT size FROM files WHERE status='ok' AND ext != 'zip'")]
        try:
            with OneJob(_nice) as one:
                for h, p in work:
                    if self._stop.is_set():
                        break
                    try:
                        res = one.run(read_zip, p, str(self.thumbs_dir), str(self.tmp_dir), sizes, timeout=1800)
                    except Exception as e:
                        res = {"members": [], "thumbs": [], "error": f"{type(e).__name__}: {e}"}
                    self._save(h, res)
                    self.progress["done"] += 1
        except Exception:
            log.exception("zip pass failed")
        self.progress = {**self.progress, "running": False}
        if self.on_done:
            try:
                self.on_done()
            except Exception:
                log.exception("after-zip hook failed")

    def _save(self, h: str, res: dict) -> None:
        members = res["members"]
        models = sum(1 for m in members if m["ext"] in MODEL_EXTS)
        thumbs = res["thumbs"]
        text = " ".join(names.search_text(m["name"].rsplit(".", 1)[0]) for m in members if m["ext"] in MODEL_EXTS + IMAGE_EXTS + ("pdf",))[:20000]
        with self.db.transaction():
            self.db.execute("DELETE FROM zip_members WHERE zip_hash=?", (h,))
            self.db.conn.executemany("INSERT OR REPLACE INTO zip_members(zip_hash, name, size, ext, hash) VALUES(?, ?, ?, ?, ?)",
                                     [(h, m["name"], m["size"], m["ext"], m["hash"]) for m in members])
            self.db.execute("INSERT OR REPLACE INTO zip_index(zip_hash, members, models, thumb, thumbs, text, error, at) "
                            "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                            (h, len(members), models, thumbs[0]["thumb"] if thumbs else None, json.dumps(thumbs), text,
                             res.get("error"), time.time()))
        apply(self.db, h, self.db.one("SELECT * FROM zip_index WHERE zip_hash=?", (h,)))
