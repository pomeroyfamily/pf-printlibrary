"""Search with no clutter.

Results come back as models (files grouped by folder + cleaned-up name), in tiers:
  1. the whole phrase appears ("dice tower" in "Dice_Tower_v2.3mf")
  2. every word appears, any order ("tower ... dice")
Nothing else is shown. If that finds nothing, each word is checked against the words in the catalog for a
close spelling ("racoon" -> "raccoon") and the search runs again, saying so.

Substring matching comes from SQLite FTS5 'trigram': any 3+ letters inside a word match ("coon").
"""
from __future__ import annotations

import difflib
import json
import threading
from dataclasses import dataclass

from . import names
from .db import Database

MAX_GROUPS = 200


@dataclass
class _Hit:
    id: int
    text: str


class Vocabulary:
    """Every word in the catalog, for 'did you mean'. Rebuilt lazily after scans."""

    def __init__(self, db: Database):
        self.db = db
        self._words: list[str] = []
        self._stamp = None
        self._lock = threading.Lock()

    def words(self) -> list[str]:
        stamp = self.db.one("SELECT count(*) AS n, max(last_seen) AS t FROM files")
        key = (stamp["n"], stamp["t"])
        with self._lock:
            if key != self._stamp:
                vocab: set[str] = set()
                for r in self.db.query("SELECT text FROM files_fts"):
                    vocab.update(w for w in r["text"].split() if len(w) >= 3 and not w.isdigit())
                self._words = sorted(vocab)
                self._stamp = key
            return self._words


def _fts_query(word: str) -> str:
    return '"' + word.replace('"', '""') + '"'


def _candidates(db: Database, qwords: list[str], include_missing: bool) -> list[_Hit]:
    """Files whose searchable text contains every word (as a substring)."""
    long = [w for w in qwords if len(w) >= 3]
    short = [w for w in qwords if len(w) < 3]
    status = "" if include_missing else "AND f.status != 'missing'"
    if long:
        match = " AND ".join(_fts_query(w) for w in long)
        rows = db.query(f"SELECT t.rowid AS id, t.text AS text FROM files_fts t JOIN files f ON f.id = t.rowid "
                        f"WHERE files_fts MATCH ? {status}", (match,))
    else:
        rows = db.query(f"SELECT t.rowid AS id, t.text AS text FROM files_fts t JOIN files f ON f.id = t.rowid "
                        f"WHERE 1=1 {status}")
    hits = [_Hit(r["id"], r["text"]) for r in rows]
    if short:  # 1-2 letter words: trigram can't index them; check whole words
        hits = [h for h in hits if all(w in h.text.split() for w in short)]
    return hits


def search(db: Database, vocab: Vocabulary, q: str, *, include_missing: bool = False,
           family: str | None = None, ext: str | None = None) -> dict:
    qwords = names.words(q)
    if not qwords:
        return {"query": q, "groups": [], "total_files": 0, "corrected": None}

    hits = _candidates(db, qwords, include_missing)
    corrected = None
    if not hits:
        fixed = []
        vocab_words = vocab.words()
        for w in qwords:
            if len(w) < 4:
                fixed.append(w)
                continue
            close = difflib.get_close_matches(w, vocab_words, n=1, cutoff=0.8)
            fixed.append(close[0] if close else w)
        if fixed != qwords:
            hits = _candidates(db, fixed, include_missing)
            if hits:
                corrected = " ".join(fixed)
                qwords = fixed

    phrase = " ".join(qwords)
    tier = {h.id: (1 if phrase in h.text else 2) for h in hits}
    if not tier:
        return {"query": q, "groups": [], "total_files": 0, "corrected": corrected}

    ids = list(tier)
    rows = []
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        rows += db.query(f"SELECT * FROM files WHERE id IN ({','.join('?' * len(chunk))})", tuple(chunk))
    if family:
        rows = [r for r in rows if (r["printer_family"] or "").lower() == family.lower()]
    if ext:
        rows = [r for r in rows if r["ext"] == ext.lower()]

    groups = group_rows(db, rows, tier, qwords)
    groups.sort(key=lambda g: (g["tier"], -g["name_hit"], 0 if g["thumb"] else 1, -g["newest"]))
    total = sum(len(g["files"]) for g in groups)
    return {"query": q, "groups": groups[:MAX_GROUPS], "total_groups": len(groups), "total_files": total,
            "corrected": corrected}


def group_rows(db: Database, rows, tier: dict[int, int] | None = None,
               qwords: list[str] | None = None) -> list[dict]:
    """Files with the same cleaned-up name in the same folder are one model."""
    by_key: dict[tuple, list] = {}
    for r in rows:
        by_key.setdefault((r["root"], r["folder"], r["stem"]), []).append(r)

    # duplicate counts across the whole catalog (same content anywhere)
    hashes = {r["hash"] for r in rows if r["hash"]}
    dup: dict[str, int] = {}
    hl = list(hashes)
    for i in range(0, len(hl), 900):
        chunk = hl[i:i + 900]
        for d in db.query(f"SELECT hash, count(*) AS n FROM files WHERE status='ok' AND hash IN "
                          f"({','.join('?' * len(chunk))}) GROUP BY hash", tuple(chunk)):
            dup[d["hash"]] = d["n"]

    out = []
    for (root, folder, stem), rs in by_key.items():
        rs.sort(key=lambda r: (0 if r["ext"] == "3mf" else 1, r["printer_family"] or "~", r["name"].lower()))
        thumb = next((r["thumb"] for r in rs if r["thumb"]), None)
        # every plate picture across the model's files; converted copies share pictures, so show each once
        images, seen = [], set()
        for r in rs:
            for plate, name in json.loads(r["thumbs"] or "[]") or ([[1, r["thumb"]]] if r["thumb"] else []):
                if name and name not in seen:
                    seen.add(name)
                    images.append({"thumb": name, "plate": plate, "file": r["name"],
                                   "family": r["printer_family"]})
        t = min((tier or {}).get(r["id"], 2) for r in rs)
        # a match in the file name beats a match only in the folder name
        name_hit = int(bool(qwords) and any(all(w in names.search_text(r["name"]) for w in qwords) for r in rs))
        out.append({
            "key": f"{root}|{folder}|{stem}",
            "title": names.pretty(stem) or rs[0]["name"],
            "root": root,
            "folder": folder,
            "thumb": thumb,
            "images": images,
            "tier": t,
            "name_hit": name_hit,
            "newest": max(r["mtime"] for r in rs),
            "families": sorted({r["printer_family"] for r in rs if r["printer_family"]}),
            "designer": next((r["designer"] for r in rs if r["designer"]), None),
            "designer_id": next((r["designer_id"] for r in rs if r["designer_id"]), None),
            "files": [file_dict(r, dup.get(r["hash"], 1)) for r in rs],
        })
    return out


def file_dict(r, copies: int = 1) -> dict:
    return {
        "id": r["id"],
        "name": r["name"],
        "ext": r["ext"],
        "path": r["path"],
        "folder": r["folder"],
        "size": r["size"],
        "mtime": r["mtime"],
        "status": r["status"],
        "error": r["error"],
        "printer_model": r["printer_model"],
        "printer_family": r["printer_family"],
        "printer_source": r["printer_source"],
        "plates": r["plates"],
        "colors": json.loads(r["colors"] or "[]"),
        "source_files": json.loads(r["source_files"] or "[]"),
        "process": r["process"],
        "thumb": r["thumb"],
        "thumbs": [{"plate": p, "thumb": t} for p, t in json.loads(r["thumbs"] or "[]")],
        "copies": copies,
    }
