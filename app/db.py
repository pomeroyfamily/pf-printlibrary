"""SQLite storage. One file in the data folder; FTS5 with the trigram tokenizer gives substring search
("coon" finds "raccoon") without a separate search server."""
from __future__ import annotations

import itertools
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS files (
    id            INTEGER PRIMARY KEY,
    path          TEXT NOT NULL UNIQUE,      -- path as this server sees it, e.g. /models/3DPrint/x.3mf
    root          TEXT NOT NULL,             -- the scan folder it was found under
    folder        TEXT NOT NULL,             -- folder path relative to root ('' = root itself)
    name          TEXT NOT NULL,             -- file name with extension
    ext           TEXT NOT NULL,             -- lower-case, no dot: 3mf, stl, obj, ...
    size          INTEGER NOT NULL,
    mtime         REAL NOT NULL,
    hash          TEXT,                      -- blake2b of the content (same hash = exact copy)
    stem          TEXT NOT NULL,             -- normalized name used for grouping, e.g. 'border collie'
    printer_model TEXT,                      -- from inside the 3MF (project_settings.config)
    printer_family TEXT,                     -- Bambu / Elegoo / Snapmaker / ... (from model, else name hint)
    printer_source TEXT,                     -- 'file' or 'name'
    application   TEXT,                      -- slicer the 3MF claims (not trusted for opening)
    designer_id   TEXT,
    designer      TEXT,
    title         TEXT,
    plates        INTEGER,
    colors        TEXT,                      -- JSON list of filament colours
    source_files  TEXT,                      -- JSON list: files this 3MF says it was built from
    process       TEXT,                      -- print settings name
    thumb         TEXT,                      -- thumbnail file name in data/thumbs (first plate)
    thumbs        TEXT,                      -- JSON [[plate, thumbnail name], ...] for every plate
    meta_ver      INTEGER,                   -- scanner version that read this file (older = read again)
    status        TEXT NOT NULL DEFAULT 'ok',-- ok | missing | error
    error         TEXT,
    first_seen    REAL NOT NULL,
    last_seen     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS files_hash ON files(hash);
CREATE INDEX IF NOT EXISTS files_group ON files(root, folder, stem);
CREATE INDEX IF NOT EXISTS files_status ON files(status);

-- rowid = files.id. 'text' holds everything searchable, lower-cased, separators turned into spaces.
CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(text, tokenize='trigram');

CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS scans (
    id         INTEGER PRIMARY KEY,
    started    REAL NOT NULL,
    finished   REAL,
    status     TEXT NOT NULL,                -- running | done | failed | stopped
    seen       INTEGER DEFAULT 0,
    added      INTEGER DEFAULT 0,
    changed    INTEGER DEFAULT 0,
    missing    INTEGER DEFAULT 0,
    errors     INTEGER DEFAULT 0,
    message    TEXT
);
"""

DEFAULT_SETTINGS: dict[str, Any] = {
    # folders (as this server sees them) to scan; empty until set in Settings
    "scan_roots": [],
    # minutes between automatic rescans (0 = only when asked)
    "scan_interval_min": 60,
    # which slicer (by the name your PC's helper knows it as) opens which printer family
    "slicer_for_family": {
        "Bambu": "Bambu Studio",
        "Elegoo": "ElegooSlicer",
        "Snapmaker": "Snapmaker Orca",
        "Flashforge": "Orca-Flashforge",
        "Anycubic": "AnycubicSlicer",
    },
    # show files other than 3MF / STL / OBJ (zip, pdf, step...) in search results
    "show_other_files": False,
    # file types to catalog (zip and pdf: by name only, never opened)
    "extensions": ["3mf", "stl", "obj", "step", "stp", "zip", "pdf"],
    # AI tags
    "ai_model": "claude-haiku-5-5",
    "ai_api_key": "",            # never sent back to the browser
    "ai_auto": False,            # tag new files after each scan
    "ai_concurrency": 3,         # requests at a time
    "hide_mature": False,
    # search shortcuts: either side finds the other ("httyd" finds "how to train your dragon" and back)
    "search_aliases": [
        ["HTTYD", "How to Train Your Dragon"], ["MTG", "Magic the Gathering"], ["DND", "Dungeons and Dragons"],
        ["D&D", "Dungeons and Dragons"], ["LOTR", "Lord of the Rings"], ["TMNT", "Teenage Mutant Ninja Turtles"],
        ["WH40K", "Warhammer 40k"],
    ],        # leave out models the AI marked mature (gore, nudity, crude)
}


_UIDS = itertools.count(1)


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.uid = next(_UIDS)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        with self._lock:
            self.conn.executescript(SCHEMA)
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(files)")}
            for col, typ in (("thumbs", "TEXT"), ("meta_ver", "INTEGER"), ("members", "INTEGER")):
                if col not in cols:  # catalogs made by older versions
                    self.conn.execute(f"ALTER TABLE files ADD COLUMN {col} {typ}")
            self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))

    def changes(self) -> int:
        """Goes up with every row written (all writing goes through this one connection). Waits for an open transaction."""
        with self._lock:
            return self.conn.total_changes

    # -- tiny helpers -------------------------------------------------------------------------------------
    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, params)

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, params).fetchone()

    def transaction(self):
        return _Tx(self)

    def refresh_stems(self, version: int, normalize, family) -> int:
        """Recompute grouping names after the naming rules change (no rescan needed)."""
        row = self.one("SELECT value FROM meta WHERE key='stem_version'")
        if row and row["value"] == str(version):
            return 0
        rows = self.query("SELECT id, name FROM files")
        with self.transaction():
            self.conn.executemany("UPDATE files SET stem=? WHERE id=?", [(normalize(r["name"]), r["id"]) for r in rows])
            unknown = self.query("SELECT id, name FROM files WHERE ext='3mf' AND printer_family IS NULL")
            self.conn.executemany("UPDATE files SET printer_family=?, printer_source='name' WHERE id=?",
                                  [(fam, r["id"]) for r in unknown if (fam := family(r["name"]))])
            self.execute("INSERT INTO meta(key, value) VALUES('stem_version', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(version),))
        return len(rows)

    # -- settings -----------------------------------------------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        out = json.loads(json.dumps(DEFAULT_SETTINGS))
        for row in self.query("SELECT key, value FROM settings"):
            try:
                out[row["key"]] = json.loads(row["value"])
            except ValueError:
                pass
        return out

    def set_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        with self.transaction():
            for k, v in values.items():
                if k in DEFAULT_SETTINGS:
                    self.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, json.dumps(v)))
        return self.get_settings()

    def close(self) -> None:
        with self._lock:
            self.conn.close()


class _Tx:
    def __init__(self, db: Database):
        self.db = db

    def __enter__(self):
        self.db._lock.acquire()
        self.db.conn.execute("BEGIN")
        return self.db

    def __exit__(self, exc_type, exc, tb):
        try:
            self.db.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.db._lock.release()
        return False
