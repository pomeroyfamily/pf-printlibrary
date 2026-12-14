"""Duplicate review: groups of files that are the same thing, with the reason and a suggested one to keep.

Checks:
- same file      identical bytes (content hash), wherever and however it's named
- same mesh      STL/OBJ with the same triangles, volume and surface area (re-exported, renamed, moved or rotated)
- scaled copy    STL/OBJ with the same triangle count and shape but a different size
- same folder    two folders holding exactly the same files
- moved          a cataloged file that's gone, but whose exact copy is still in the library
- zipped copy    a file that's also inside a ZIP in the library (added with the ZIP reader)

Nothing here moves or deletes files: the review only points at them.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context

import numpy as np

from .db import Database

log = logging.getLogger("printlibrary.dupes")

SCHEMA = """
CREATE TABLE IF NOT EXISTS geom (           -- shape fingerprint per content hash (STL/OBJ)
    hash   TEXT PRIMARY KEY,
    tris   INTEGER,
    volume REAL,                            -- mm³
    area   REAL,                            -- mm²
    ratio  REAL,                            -- area³ / volume², same for any scale
    error  TEXT
);
"""
MESH_EXTS = ("stl", "obj")
DUMP_WORDS = re.compile(r"(^|[\\/ _-])(downloads?|dump|temp|tmp|new|unsorted|inbox|to ?sort|misc)([\\/ _-]|$)", re.I)
COPY_MARK = re.compile(r"(\(\d+\)|\bcopy\b|[ _-]\d{1,2})$", re.I)


def init_schema(db: Database) -> None:
    with db._lock:
        db.conn.executescript(SCHEMA)


def fingerprint(tris: np.ndarray) -> dict:
    t = tris.astype(np.float64)
    cr = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    area = float(np.linalg.norm(cr, axis=1).sum() / 2)
    vol = float(abs(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum()) / 6)
    return {"tris": int(len(t)), "volume": vol, "area": area, "ratio": (area ** 3 / vol ** 2) if vol > 1e-9 else 0.0}


def fingerprint_file(path: str) -> dict:
    from .render import read_obj, read_stl
    try:
        tris = read_obj(path) if path.lower().endswith(".obj") else read_stl(path)
        if len(tris) == 0:
            return {"error": "empty mesh"}
        return fingerprint(tris)
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


def save(db: Database, file_hash: str, fp: dict) -> None:
    db.execute("INSERT OR REPLACE INTO geom(hash, tris, volume, area, ratio, error) VALUES(?, ?, ?, ?, ?, ?)",
               (file_hash, fp.get("tris"), fp.get("volume"), fp.get("area"), fp.get("ratio"), fp.get("error")))


def _nice() -> None:
    try:
        os.nice(10)
    except OSError:
        pass


def _fp_job(path: str) -> dict:
    return fingerprint_file(path)


class Fingerprinter:
    """Background pass over STL/OBJ files scanned before fingerprints existed (and any the scan missed)."""

    def __init__(self, db: Database):
        self.db = db
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.progress: dict = {"running": False, "done": 0, "total": 0}

    def todo(self) -> list[tuple[str, str]]:
        return [(r["hash"], r["path"]) for r in self.db.query(
            "SELECT hash, min(path) AS path FROM files WHERE status='ok' AND ext IN ('stl','obj') AND hash IS NOT NULL "
            "AND hash NOT IN (SELECT hash FROM geom) GROUP BY hash")]

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="fingerprints", daemon=True)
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
        try:
            with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn"), initializer=_nice) as pool:
                for (h, p) in work:
                    if self._stop.is_set():
                        break
                    try:
                        fp = pool.submit(_fp_job, p).result(timeout=600)
                    except Exception as e:
                        fp = {"error": f"{type(e).__name__}: {e}"}
                    save(self.db, h, fp)
                    self.progress["done"] += 1
        except Exception:
            log.exception("fingerprint pass failed")
        self.progress = {**self.progress, "running": False}


# ------------------------------------------------------------------ grouping
def _keep_score(r) -> tuple:
    """Lower is better: not in a dumping folder, no '(1)'/'copy' in the name, seen first, shorter path."""
    stem = os.path.splitext(r["name"])[0]
    return (bool(DUMP_WORDS.search(r["folder"] or "")), bool(COPY_MARK.search(stem)), r["first_seen"] or 0,
            len(r["path"]))


def _group(reason: str, label: str, rows: list, extra: dict | None = None) -> dict:
    rows = sorted(rows, key=_keep_score)
    keep = rows[0]["id"]
    total = sum(r["size"] or 0 for r in rows)
    return {"reason": reason, "label": label, "keep": keep, "files": [r["id"] for r in rows],
            "freeable": total - (rows[0]["size"] or 0), **(extra or {})}


def find(db: Database) -> dict:
    files = db.query("SELECT id, path, root, folder, name, ext, size, hash, status, first_seen, thumb, thumbs "
                     "FROM files WHERE hash IS NOT NULL")
    by_id = {r["id"]: r for r in files}
    ok = [r for r in files if r["status"] == "ok"]
    groups: list[dict] = []

    # same bytes
    by_hash: dict[str, list] = {}
    for r in ok:
        by_hash.setdefault(r["hash"], []).append(r)
    same_hash_ids = set()
    for h, rs in by_hash.items():
        if len(rs) > 1:
            groups.append(_group("bytes", "Same file", rs))
            same_hash_ids.update(r["id"] for r in rs)

    # same mesh / scaled copy (one representative per content hash)
    geo = {r["hash"]: r for r in db.query("SELECT * FROM geom WHERE error IS NULL AND tris > 0")}
    reps = {}
    for r in ok:
        if r["ext"] in MESH_EXTS and r["hash"] in geo and r["hash"] not in reps:
            reps[r["hash"]] = r
    mesh_key: dict[tuple, list] = {}
    for h, r in reps.items():
        g = geo[h]
        mesh_key.setdefault((g["tris"], f"{g['volume']:.5g}", f"{g['area']:.5g}"), []).append(r)
    mesh_grouped = set()
    for k, rs in mesh_key.items():
        if len(rs) > 1:
            groups.append(_group("mesh", "Same mesh", rs, {"note": "Same triangles, volume and area: re-exported, renamed or turned"}))
            mesh_grouped.update(r["hash"] for r in rs)
    shape_key: dict[tuple, list] = {}
    for h, r in reps.items():
        g = geo[h]
        if g["ratio"] > 0:
            shape_key.setdefault((g["tris"], f"{g['ratio']:.4g}"), []).append(r)
    for k, rs in shape_key.items():
        by_vol: dict[str, list] = {}
        for r in rs:
            by_vol.setdefault(f"{geo[r['hash']]['volume']:.5g}", []).append(r)
        if len(by_vol) > 1:   # one file per size (same-size copies are in the groups above)
            one = [sorted(v, key=_keep_score)[0] for v in by_vol.values()]
            big = max(geo[r["hash"]]["volume"] for r in one)
            scales = {r["id"]: round((geo[r["hash"]]["volume"] / big) ** (1 / 3) * 100) for r in one}
            g = _group("scaled", "Scaled copy", one, {"note": "Same shape at different sizes", "scales": scales})
            g["freeable"] = 0          # different sizes aren't spare copies
            groups.append(g)

    # folders: identical contents, or every file of one folder also in another
    by_folder: dict[tuple, set] = {}
    for r in ok:
        by_folder.setdefault((r["root"], r["folder"]), set()).add(r["hash"])
    where: dict[str, set] = {}
    for key, hs in by_folder.items():
        for h in hs:
            where.setdefault(h, set()).add(key)
    folder_groups, seen_pairs = [], set()
    fsize = lambda hs: sum(by_hash[h][0]["size"] or 0 for h in hs)   # noqa: E731
    for key, hs in by_folder.items():
        if len(hs) < 2:
            continue
        holders = set.intersection(*(where[h] for h in hs)) - {key}
        for other in holders:
            pair = frozenset((key, other))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            same = by_folder[other] == hs
            a = {"root": key[0], "folder": key[1], "files": len(hs), "size": fsize(hs)}
            b = {"root": other[0], "folder": other[1], "files": len(by_folder[other]), "size": fsize(by_folder[other])}
            if same:
                rows = sorted([a, b], key=lambda x: (bool(DUMP_WORDS.search(x["folder"] or "")), len(x["folder"] or "")))
                label, note = "Same folder", f"Both folders hold the same {len(hs)} files"
            else:
                rows = [b, a]          # the fuller folder first (keep), the partial copy second
                label, note = "Folder copy", f"Every file in the second folder is also in the first ({len(hs)} files)"
            folder_groups.append({"reason": "folder", "label": label, "note": note, "folders": rows,
                                  "freeable": rows[1]["size"], "hashes": sorted(hs)})

    # single-file groups already explained by a folder group are left out
    covered = set()
    for fg in folder_groups:
        keys = {(x["root"], x["folder"]) for x in fg["folders"]}
        covered.update((h, k) for h in fg["hashes"] for k in keys)
    def explained(g):
        return all((by_id[i]["hash"], (by_id[i]["root"], by_id[i]["folder"])) in covered for i in g["files"])
    groups = [g for g in groups if not (g["reason"] == "bytes" and explained(g))]
    for fg in folder_groups:
        fg.pop("hashes", None)

    # zipped copies: a loose file that's also inside a ZIP; a ZIP whose models are all unpacked somewhere
    zip_rows: dict[str, list] = {}
    for r in ok:
        if r["ext"] == "zip":
            zip_rows.setdefault(r["hash"], []).append(r)
    members: dict[str, list] = {}
    for m in db.query("SELECT zip_hash, name, size, ext, hash FROM zip_members"):
        if m["zip_hash"] in zip_rows:
            members.setdefault(m["zip_hash"], []).append(m)
    zipped = []
    for zh, ms in members.items():
        models = [m for m in ms if m["ext"] in ("3mf", "stl", "obj")]
        found = [m for m in models if m["hash"] and m["hash"] in by_hash]
        if not found:
            continue
        zrow = sorted(zip_rows[zh], key=_keep_score)[0]
        loose = []
        for m in found:
            for r in by_hash[m["hash"]]:
                if r["id"] not in {x["id"] for x in loose}:
                    loose.append(r)
        inside = {m["hash"]: m["name"] for m in found}
        if len(found) == len(models):
            zipped.append({"reason": "zipped", "label": "Unpacked ZIP", "keep": sorted(loose, key=_keep_score)[0]["id"],
                           "files": [r["id"] for r in sorted(loose, key=_keep_score)] + [zrow["id"]], "zip": zrow["id"],
                           "inside": {r["id"]: inside[r["hash"]] for r in loose},
                           "note": f"All {len(models)} model file{'s' if len(models) > 1 else ''} in this ZIP are also unpacked",
                           "freeable": zrow["size"] or 0})
        else:
            zipped.append({"reason": "zipped", "label": "Zipped copy", "keep": sorted(loose, key=_keep_score)[0]["id"],
                           "files": [r["id"] for r in sorted(loose, key=_keep_score)] + [zrow["id"]], "zip": zrow["id"],
                           "inside": {r["id"]: inside[r["hash"]] for r in loose},
                           "note": f"{len(found)} of the {len(models)} models in this ZIP are also unpacked", "freeable": 0})
    groups += zipped

    # moved: missing entry, exact copy still present
    moved = []
    for r in files:
        if r["status"] == "missing" and r["hash"] in by_hash:
            moved.append({"reason": "moved", "label": "Moved", "missing": r["id"], "now": by_hash[r["hash"]][0]["id"],
                          "freeable": 0})

    groups.sort(key=lambda g: -g["freeable"])
    folder_groups.sort(key=lambda g: -g["freeable"])
    used = {i for g in groups for i in g["files"]} | {m["missing"] for m in moved} | {m["now"] for m in moved}
    return {"groups": groups, "folders": folder_groups, "moved": moved, "files": {i: by_id[i] for i in used}}
