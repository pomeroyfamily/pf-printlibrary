"""Search with no clutter.

Results come back as models (files grouped by folder + cleaned-up name), in tiers:
  1. the whole phrase appears ("dice tower" in "Dice_Tower_v2.3mf")
  2. every word appears, any order ("tower ... dice")
Nothing else is shown. If that finds nothing, each word is checked against the words in the catalog for a
close spelling ("racoon" -> "raccoon") and the search runs again, saying so.

Substring matching comes from SQLite FTS5 'trigram': any 3+ letters inside a word match ("coon").
"""
from __future__ import annotations

import copy
import difflib
import json
import re
import threading
from collections import Counter, OrderedDict
from dataclasses import dataclass

from . import ai, names
from .db import Database

MAX_GROUPS = 200
MODEL_EXTS = ("3mf", "stl", "obj")
MODEL_SQL = "(ext IN ('3mf','stl','obj') OR (ext='zip' AND members > 0))"


def is_model(r) -> bool:
    """3MF / STL / OBJ, or a ZIP with models inside."""
    return r["ext"] in MODEL_EXTS or (r["ext"] == "zip" and bool(r["members"]))
MESH_EXTS = ("stl", "obj")
FOLDER_GROUP = "\x00folder"   # group key for "the whole folder is one model"


def stl_only_folders(db: Database, folders: set[tuple]) -> set[tuple]:
    """(root, folder) pairs whose cataloged models are all STL/OBJ (at least two, no 3MF)."""
    if not folders:
        return set()
    counts: dict[tuple, dict] = {}
    for r in db.query("SELECT root, folder, ext, count(*) AS n FROM files WHERE status='ok' AND folder != '' "
                      "AND ext IN ('3mf','stl','obj') GROUP BY root, folder, ext"):
        k = (r["root"], r["folder"])
        if k in folders:
            counts.setdefault(k, {})[r["ext"]] = r["n"]
    return {k for k, c in counts.items() if not c.get("3mf") and c.get("stl", 0) + c.get("obj", 0) >= 2}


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
                for r in self.db.query("SELECT text FROM files_fts UNION ALL SELECT text FROM tags_fts"):
                    vocab.update(w for w in r["text"].replace("|", " ").split() if len(w) >= 3 and not w.isdigit())
                self._words = sorted(vocab)
                self._stamp = key
            return self._words


def _fts_query(word: str) -> str:
    return '"' + word.replace('"', '""') + '"'


def _candidates(db: Database, qwords: list[str], include_missing: bool, table: str = "files_fts") -> list[_Hit]:
    """Files whose searchable text (or AI/own tags, table='tags_fts') contains every word (as a substring)."""
    long = [w for w in qwords if len(w) >= 3]
    short = [w for w in qwords if len(w) < 3]
    status = "" if include_missing else "AND f.status != 'missing'"
    if long:
        match = " AND ".join(_fts_query(w) for w in long)
        rows = db.query(f"SELECT t.rowid AS id, t.text AS text FROM {table} t JOIN files f ON f.id = t.rowid "
                        f"WHERE {table} MATCH ? {status}", (match,))
    else:
        rows = db.query(f"SELECT t.rowid AS id, t.text AS text FROM {table} t JOIN files f ON f.id = t.rowid "
                        f"WHERE 1=1 {status}")
    hits = [_Hit(r["id"], r["text"]) for r in rows]
    if short:  # 1-2 letter words: trigram can't index them; check whole words
        hits = [h for h in hits if all(w in h.text.replace("|", " ").split() for w in short)]
    return hits


def _all_candidates(db: Database, qwords: list[str], include_missing: bool) -> tuple[list[_Hit], set[int]]:
    """Name/folder hits plus tag hits; returns (hits, ids found only through tags)."""
    text = _candidates(db, qwords, include_missing)
    ids = {h.id for h in text}
    tag_only = [h for h in _candidates(db, qwords, include_missing, "tags_fts") if h.id not in ids]
    return text + tag_only, {h.id for h in tag_only}


def alternatives(qwords: list[str], aliases) -> list[list[str]]:
    """Other ways to say the query: each shortcut swapped for its long form, and the long form for the shortcut."""
    out: list[list[str]] = []
    for pair in aliases or []:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        a, b = names.words(str(pair[0])), names.words(str(pair[1]))
        if not a or not b:
            continue
        for src, dst in ((a, b), (b, a)):
            n = len(src)
            for i in range(len(qwords) - n + 1):
                if qwords[i:i + n] == src:
                    alt = qwords[:i] + dst + qwords[i + n:]
                    if alt != qwords and alt not in out:
                        out.append(alt)
    return out


def filter_kind(db: Database, groups: list[dict], kind: str | None) -> list[dict]:
    """AI-based filters: a category, 'part', 'unclear', 'untagged'; mature models hidden if Settings says so."""
    if db.get_settings().get("hide_mature"):
        groups = [g for g in groups if not (g.get("ai") or {}).get("mature")]
    if not kind:
        return groups
    if kind == "untagged":
        return [g for g in groups if not g.get("ai") or not g["ai"].get("model")]
    if kind == "part":
        return [g for g in groups if (g.get("ai") or {}).get("is_part")]
    if kind == "unclear":
        return [g for g in groups if (g.get("ai") or {}).get("unclear")]
    if kind == "mature":
        return [g for g in groups if (g.get("ai") or {}).get("mature")]
    if kind.startswith("holiday:"):
        return [g for g in groups if any(ai.is_holiday(t, kind[8:]) for t in (g.get("ai") or {}).get("holidays", []))]
    return [g for g in groups if (g.get("ai") or {}).get("category") == kind]


def designer_of(g: dict) -> str:
    """Who made it, as the card says it: what the AI read in the folder's name, else what's in the file."""
    return ((g.get("ai") or {}).get("creator") or g["designer"] or "").strip()


def designer_key(name: str) -> str:
    """StephenWolf, Stephen Wolf and stephen_wolf are one designer."""
    return re.sub(r"[\W_]+", "", name.lower()) or name.lower()


def filter_designer(groups: list[dict], key: str | None) -> list[dict]:
    """One designer's models (designer_key), or "?" for the ones nobody knows the designer of."""
    if not key:
        return groups
    return [g for g in groups if (designer_key(designer_of(g)) if designer_of(g) else "?") == key]


def designers(db: Database) -> dict:
    """Everybody with models here and how many, A to Z, and how many have nobody's name on them."""
    found: dict[str, Counter] = {}
    unknown = 0
    for g in whole(db)["groups"]:
        name = designer_of(g)
        if name:
            found.setdefault(designer_key(name), Counter())[name] += 1
        else:
            unknown += 1
    return {"unknown": unknown, "designers": sorted(({"key": k, "name": c.most_common(1)[0][0], "n": c.total()} for k, c in found.items()), key=lambda d: d["name"].lower())}


_SAYS_NOTHING = {"untitled", "model", "print", "final", "new", "test", "copy", "part", "file"}


def title(g: dict) -> str:
    """A model's name as its card shows it (displayTitle in app.js): the AI's only when the files' name says little."""
    real = [w for w in g["title"].split() if re.search(r"[a-z]{3,}", w, re.I) and w.lower() not in _SAYS_NOTHING]
    ai_title = (g.get("ai") or {}).get("title")
    return (ai_title if ai_title and len(real) < 2 else g["title"]).lower()


def by_creator(groups: list[dict]) -> list[dict]:
    def who(g):
        return designer_of(g).lower()
    return sorted(groups, key=lambda g: (not who(g), who(g), title(g)))


def search(db: Database, vocab: Vocabulary, q: str, *, include_missing: bool = False,
           family: str | None = None, ext: str | None = None, kind: str | None = None, designer: str | None = None,
           under: str | None = None, sort: str = "match", offset: int = 0, limit: int = 60) -> dict:
    """`sort`: match (best first), new / old (the date of a model's newest file, as in Folders and List),
    name / name- (A-Z, Z-A), folder, creator."""
    qwords = names.words(q)
    if not qwords:
        return {"query": q, "groups": [], "total_files": 0, "corrected": None}

    aliases = db.get_settings().get("search_aliases")

    # `under`: only files in this folder (its path on the server) and every folder below it
    pre = under.rstrip("/") + "/" if under else ""
    inside = {r["id"] for r in db.query("SELECT id FROM files WHERE substr(path, 1, ?) = ?", (len(pre), pre))} if pre else None

    def find(words: list[str]) -> tuple[dict[int, int], set[int], list[list[str]]]:
        """tier per file id, ids found only through tags, and the shortcut forms that were searched."""
        hits, tag_only = _all_candidates(db, words, include_missing)
        phrase = " ".join(words)
        tier = {h.id: (1 if phrase in h.text else 2) for h in hits}
        alts = alternatives(words, aliases)
        for alt in list(alts):   # one more step: "d&d" -> "dungeons and dragons" -> "dnd"
            alts += [a for a in alternatives(alt, aliases) if a != words and a not in alts]
        for alt in alts:
            alt_hits, alt_tag_only = _all_candidates(db, alt, include_missing)
            alt_phrase = " ".join(alt)
            for h in alt_hits:
                t = 1 if alt_phrase in h.text else 2
                if h.id not in tier:
                    tier[h.id] = t
                    if h.id in alt_tag_only:
                        tag_only.add(h.id)
                else:
                    tier[h.id] = min(tier[h.id], t)
                    if h.id not in alt_tag_only:
                        tag_only.discard(h.id)
        if inside is not None:
            tier = {i: t for i, t in tier.items() if i in inside}
        return tier, tag_only, alts

    tier, tag_only, alts = find(qwords)
    corrected = None
    if not tier:
        fixed = []
        vocab_words = vocab.words()
        for w in qwords:
            if len(w) < 4:
                fixed.append(w)
                continue
            close = difflib.get_close_matches(w, vocab_words, n=1, cutoff=0.8)
            fixed.append(close[0] if close else w)
        if fixed != qwords:
            t2, to2, a2 = find(fixed)
            if t2:
                tier, tag_only, alts = t2, to2, a2
                corrected = " ".join(fixed)
                qwords = fixed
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
    if not db.get_settings().get("show_other_files"):
        rows = [r for r in rows if is_model(r)]

    text_ids = set(tier) - tag_only
    groups = group_rows(db, rows, tier, qwords)
    for g in groups:
        g["tag_only"] = not any(f["id"] in text_ids for f in g["files"])
        if g["tag_only"] and g.get("ai"):
            g["matched"] = ai.matched_tags(g["ai"]["tags"], qwords) or next(
                (m for alt in alts if (m := ai.matched_tags(g["ai"]["tags"], alt))), [])
    groups = filter_designer(filter_kind(db, groups, kind), designer)
    groups.sort(key=lambda g: (g["tier"], -g["name_hit"], g["tag_only"], 0 if g["thumb"] else 1, -g["newest"]))
    if sort in ("new", "old"):              # the same date: still the better match first
        groups.sort(key=lambda g: g["newest"] if sort == "old" else -g["newest"])
    elif sort in ("name", "name-", "folder", "creator"):
        if sort == "folder":
            groups.sort(key=lambda g: (g["root"], g["folder"].lower(), title(g)))
        elif sort == "creator":             # nobody known: at the end
            groups = by_creator(groups)
        else:
            groups.sort(key=lambda g: (title(g), g["folder"].lower()), reverse=sort == "name-")
    total = sum(len(g["files"]) for g in groups)
    return {"query": q, "groups": groups[offset:offset + limit], "offset": offset, "total_groups": len(groups),
            "total_files": total,
            "corrected": corrected}


def group_rows(db: Database, rows, tier: dict[int, int] | None = None,
               qwords: list[str] | None = None) -> list[dict]:
    """Files with the same cleaned-up name in the same folder are one model. A folder (not a scan folder itself)
    holding only STL/OBJ models and no 3MF is one model: all its parts together, named after the folder."""
    show_other = bool(db.get_settings().get("show_other_files"))
    stl_folders = stl_only_folders(db, {(r["root"], r["folder"]) for r in rows if r["folder"]})
    by_key: dict[tuple, list] = {}
    seen_ids: set[int] = set()
    for r in rows:
        if (r["root"], r["folder"]) in stl_folders:
            continue
        by_key.setdefault((r["root"], r["folder"], r["stem"]), []).append(r)
        seen_ids.add(r["id"])
    folder_tier: dict[tuple, int] = {}
    for r in rows:
        k = (r["root"], r["folder"])
        if k in stl_folders:
            folder_tier[k] = min(folder_tier.get(k, 2), (tier or {}).get(r["id"], 2))
    for (root, folder) in folder_tier:
        statuses = "('ok','missing')" if any(r["status"] == "missing" for r in rows) else "('ok')"
        members = db.query(f"SELECT * FROM files WHERE root=? AND folder=? AND status IN {statuses}", (root, folder))
        members = [m for m in members if show_other or is_model(m)]
        by_key[(root, folder, FOLDER_GROUP)] = members
        if tier is not None:
            for m in members:
                tier.setdefault(m["id"], folder_tier[(root, folder)])

    # duplicate counts across the whole catalog (same content anywhere)
    hashes = {r["hash"] for r in rows if r["hash"]}
    dup: dict[str, int] = {}
    hl = list(hashes)
    for i in range(0, len(hl), 900):
        chunk = hl[i:i + 900]
        for d in db.query(f"SELECT hash, count(*) AS n FROM files WHERE status='ok' AND hash IN "
                          f"({','.join('?' * len(chunk))}) GROUP BY hash", tuple(chunk)):
            dup[d["hash"]] = d["n"]

    tags = ai.tags_for_rows(db, [r for rs in by_key.values() for r in rs])
    out = []
    for (root, folder, stem), rs in by_key.items():
        if not rs:
            continue
        rs.sort(key=lambda r: (0 if r["ext"] == "3mf" else 1, r["printer_family"] or "~", r["name"].lower()))
        thumb = next((r["thumb"] for r in rs if r["thumb"]), None)
        # every plate picture across the model's files; converted copies share pictures, so show each once
        images, seen = [], set()
        for r in rs:
            for im in pictures(r):
                if im["thumb"] not in seen:
                    seen.add(im["thumb"])
                    images.append({**im, "file": r["name"], "family": r["printer_family"]})
        t = min((tier or {}).get(r["id"], 2) for r in rs)
        # a match in the file name beats a match only in the folder name
        name_hit = int(bool(qwords) and any(all(w in names.search_text(r["name"]) for w in qwords) for r in rs))
        out.append({
            "key": f"{root}|{folder}|{'*' if stem == FOLDER_GROUP else stem}",
            "title": (names.pretty(" ".join(names.words(folder.rsplit("/", 1)[-1]))) if stem == FOLDER_GROUP
                      else names.pretty(stem)) or rs[0]["name"],
            "folder_group": stem == FOLDER_GROUP,
            "root": root,
            "folder": folder,
            "thumb": thumb,
            "images": images,
            "tier": t,
            "name_hit": name_hit,
            "newest": max(r["mtime"] for r in rs),
            "added": max(r["first_seen"] for r in rs),
            "families": sorted({r["printer_family"] for r in rs if r["printer_family"]}),
            "designer": next((r["designer"] for r in rs if r["designer"]), None),
            "designer_id": next((r["designer_id"] for r in rs if r["designer_id"]), None),
            "files": [file_dict(r, dup.get(r["hash"], 1)) for r in rs],
            "ai": ai.group_tags(tags, [r["id"] for r in rs],
                                next((r["id"] for r in rs if r["thumb"]), rs[0]["id"])),
        })
    return out


def pictures(r) -> list[dict]:
    """[{kind: plate|photo, n, thumb}] for a file row (also reads the older [[plate, thumb]] form)."""
    out = []
    for it in json.loads(r["thumbs"] or "[]"):
        if isinstance(it, dict) and it.get("thumb"):
            out.append({"kind": it.get("kind", "plate"), "n": it.get("n", 1), "thumb": it["thumb"]})
        elif isinstance(it, list) and len(it) == 2 and it[1]:
            out.append({"kind": "plate", "n": it[0], "thumb": it[1]})
    if not out and r["thumb"]:
        out.append({"kind": "plate", "n": 1, "thumb": r["thumb"]})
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
        "thumbs": pictures(r),
        "copies": copies,
        "members": r["members"],
    }


_KEPT: "OrderedDict[tuple, tuple[int, dict]]" = OrderedDict()
_KEPT_MAX = 4                       # whole lists: a few filters / sorts are plenty
_KEPT_LOCK = threading.Lock()


def browse(db: Database, *, sort: str = "newest", family: str | None = None, ext: str | None = None,
           kind: str | None = None, designer: str | None = None, under: str | None = None, offset: int = 0, limit: int = 60) -> dict:
    """Every model in the catalog, or in one folder and all below it (`under`), a page at a time. Grouping the whole catalog is the slow part, so the grouped list
    is kept until anything in the database changes (this one connection does all the writing)."""
    kept = whole(db, sort, family, ext, kind, designer, under)
    # copies: the caller adds to what it gets
    return {**kept, "groups": copy.deepcopy(kept["groups"][offset:offset + limit]), "offset": offset}


def whole(db: Database, sort: str = "newest", family: str | None = None, ext: str | None = None, kind: str | None = None,
          designer: str | None = None, under: str | None = None) -> dict:
    """The whole list, kept. Only for reading."""
    key = (db.uid, sort, family, ext, kind, designer, under)
    stamp = db.changes()                    # taken before reading: a change meanwhile makes the kept list old
    with _KEPT_LOCK:
        hit = _KEPT.get(key)
        if hit and hit[0] == stamp:
            _KEPT.move_to_end(key)
    if not hit or hit[0] != stamp:
        hit = (stamp, _browse_all(db, sort, family, ext, kind, designer, under))
        with _KEPT_LOCK:
            _KEPT[key] = hit
            _KEPT.move_to_end(key)
            while len(_KEPT) > _KEPT_MAX:
                _KEPT.popitem(last=False)
    return hit[1]


def _browse_all(db: Database, sort: str, family: str | None, ext: str | None, kind: str | None, designer: str | None = None,
                under: str | None = None) -> dict:
    pre = under.rstrip("/") + "/" if under else ""
    only = "" if db.get_settings().get("show_other_files") else f"AND {MODEL_SQL}"
    rows = db.query(f"SELECT * FROM files WHERE status='ok' {only} AND substr(path, 1, ?) = ?", (len(pre), pre))
    if family:
        rows = [r for r in rows if (r["printer_family"] or "").lower() == family.lower()]
    if ext:
        rows = [r for r in rows if r["ext"] == ext.lower()]
    groups = filter_designer(filter_kind(db, group_rows(db, rows), kind), designer)
    if sort == "name":
        groups.sort(key=lambda g: (g["title"].lower(), g["folder"].lower()))
    elif sort == "folder":
        groups.sort(key=lambda g: (g["root"], g["folder"].lower(), g["title"].lower()))
    elif sort == "tagged":  # what the AI just did: only models it tagged, the latest first
        groups = sorted((g for g in groups if (g.get("ai") or {}).get("at")), key=lambda g: -g["ai"]["at"])
    else:  # newest added first
        groups.sort(key=lambda g: -g["added"])
    return {"groups": groups, "offset": 0, "total_groups": len(groups),
            "total_files": sum(len(g["files"]) for g in groups)}