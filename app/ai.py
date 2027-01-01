"""AI tags: a short description and search tags for each model, written by Claude from the model's picture.

- One request per unique picture (converted copies of a model share pictures, so they're tagged once).
- Results are kept per AI model and prompt version, so models can be compared and prompts improved without
  losing what was already paid for.
- Danny's own tag edits (added / removed tags) are stored separately and always win over the AI's.
- Tags go into their own search index; a model found only through its tags says so on its card.
- Nothing here touches the model files.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Callable

from .db import Database

log = logging.getLogger("printlibrary.ai")

API_URL = os.environ.get("PL_AI_URL", "https://api.anthropic.com/v1/messages")
API_VERSION = "2023-06-01"
PROMPT_VER = 3      # a new number: every picture is due again (Tag everything); the old tags stay until then
CATEGORIES = ["figure", "functional", "decor", "toy", "gaming", "cosplay", "jewelry", "other"]
MODEL_EXTS = ("3mf", "stl", "obj")

# price per million tokens (input, output), checked 2026-12-10
MODELS = [
    {"id": "claude-haiku-5-5", "name": "Haiku 5.5", "in": 0.10, "out": 0.50},
    {"id": "claude-sonnet-5-5", "name": "Sonnet 5.5", "in": 2.00, "out": 10.00},
    {"id": "claude-opus-5-5", "name": "Opus 5.5", "in": 4.00, "out": 20.00},
]
MODEL_BY_ID = {m["id"]: m for m in MODELS}
# models that accept a forced tool_choice; Sonnet 5.5 / Opus 5.5 reject it with a 400 and think by default,
# so they get tool_choice auto + a strict tool + room for thinking
FORCED_TOOL_OK = {"claude-haiku-5-5"}

SYSTEM = """You catalog 3D-printable models for a maker's private file library so he can find them by searching.
You get one picture of the model (a slicer plate render, a drawn preview of the mesh, or a photo of the print) and
its file name and folder path. The picture is the main evidence; names are hints and may be download IDs or
unrelated. Ignore the build plate, grid, and slicer UI in renders.

Record:
- title: a short, clean name for the model as a person would say it ("Border Collie Head (Tipped Ears)").
  Use the file name's wording when it's meaningful; otherwise name what you see.
- description: one or two plain sentences saying what the model is and what stands out about it ("A castle-shaped dice
  tower with a ramp and tray. The walls have a stone-brick texture and the tray catches the dice at the front.").
  If you can't tell what it is, say so briefly.
- tags: 5 to 15 lowercase search terms, most important first:
  * what it is, in the words people search ("dice tower", "planter", "articulated dragon", "keychain")
  * common synonyms and the broader kind ("dice roller"; "dog" plus the breed; "animal")
  * use or theme when clear ("tabletop gaming", "halloween", "desk organizer", "wall art", "cosplay")
  * notable traits visible in the picture ("multicolor", "pre-painted", "print in place", "flexi", "low poly")
  * a character or franchise only if clearly recognizable, plus its common abbreviation if it has one
    ("how to train your dragon" + "httyd", "magic the gathering" + "mtg", "dungeons and dragons" + "dnd")
  * the holiday it suits best, 1 or 2 of them, by their common names ("halloween", "christmas", "easter",
    "valentine's day", "st patrick's day", "thanksgiving", "4th of july", "mother's day", "father's day"): a ghost is
    "halloween", a bunny is "easter", a heart is "valentine's day". Leave it out when no holiday really fits; being a
    nice gift is not a reason.
  Never tag printer brands, slicers, file formats, "3d print", "model", "stl", or the creator's name.
- category: the best single fit from the list.
- is_part / part_of: true if the picture shows only a piece of something larger (a head, a leg, a base, one
  accessory), and part_of names the whole thing ("border collie figure"). False and empty for a complete model.
- creator: the designer or shop that made the model, only if the folder path or file name names one (for example
  a folder like "Patreon/Some Designer/2026-07", or "by Name" in the file name). Folders for months, sizes, printers
  or formats are not creators. Empty if not shown; never guess.
- unclear: true if the picture is empty, too small, or doesn't show what the model is.
- mature: true for gore, nudity, sexual or crude adult content. Horror characters or toy weapons alone are not.

Always answer by calling the record_model tool exactly once, with every field filled in."""

TOOL = {
    "name": "record_model",
    "description": "Record the catalog entry for this 3D model.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "description": {"type": "string", "description": "One or two sentences: what the model is."},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "5-15 lowercase search terms."},
            "category": {"type": "string", "enum": CATEGORIES},
            "is_part": {"type": "boolean"},
            "part_of": {"type": "string"},
            "creator": {"type": "string"},
            "unclear": {"type": "boolean"},
            "mature": {"type": "boolean"},
        },
        "required": ["title", "description", "tags", "category", "is_part", "part_of", "creator", "unclear",
                     "mature"],
        "additionalProperties": False,
    },
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_captions (
    image       TEXT NOT NULL,              -- thumbnail file name the AI looked at
    model       TEXT NOT NULL,              -- AI model id
    prompt_ver  INTEGER NOT NULL,
    description TEXT,
    tags        TEXT,                       -- JSON list
    extra       TEXT,                       -- JSON: title, category, is_part, part_of, creator, unclear, mature
    error       TEXT,
    in_tokens   INTEGER,
    out_tokens  INTEGER,
    created     REAL NOT NULL,
    PRIMARY KEY (image, model, prompt_ver)
);
CREATE TABLE IF NOT EXISTS tag_edits (       -- tags added or removed by hand; these win over the AI
    file_id INTEGER NOT NULL,
    tag     TEXT NOT NULL,
    action  TEXT NOT NULL CHECK (action IN ('add', 'remove')),
    created REAL NOT NULL,
    PRIMARY KEY (file_id, tag)
);
-- rowid = files.id; the file's current tags, for search
CREATE VIRTUAL TABLE IF NOT EXISTS tags_fts USING fts5(text, tokenize='trigram');
"""


class AIError(Exception):
    def __init__(self, msg: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(msg)
        self.status, self.retry_after = status, retry_after


def init_schema(db: Database) -> None:
    with db._lock:
        db.conn.executescript(SCHEMA)
        cols = {r[1] for r in db.conn.execute("PRAGMA table_info(ai_captions)")}
        if "extra" not in cols:
            db.conn.execute("ALTER TABLE ai_captions ADD COLUMN extra TEXT")


_MARKUP = re.compile(r"\s*(</[a-z_]+>|<parameter\b|<invoke\b).*", re.S | re.I)


# the holidays the prompt names, and the ways the AI writes them
HOLIDAYS = {"Halloween": r"halloween", "Christmas": r"christmas|xmas", "Easter": r"easter", "Valentine's Day": r"valentine.*",
            "St Patrick's Day": r"(st\.?|saint) patrick.*", "Thanksgiving": r"thanksgiving.*", "4th of July": r"(4th|fourth) of july|independence day",
            "Mother's Day": r"mother.?s.? day", "Father's Day": r"father.?s.? day"}
_HOLIDAY = {k: re.compile(rf"(?:{v})", re.I) for k, v in HOLIDAYS.items()}


def is_holiday(tag: str, name: str = "") -> bool:
    """Is this tag that holiday (or any, without a name)?"""
    return any(p.fullmatch(tag) for k, p in _HOLIDAY.items() if not name or k == name)


def plain(text) -> str:
    """Now and then a reply runs on into its own markup (by Vunk</creator> <parameter name=...): only what's before it."""
    return _MARKUP.sub("", str(text or "")).strip()


def clean_tag(t: str) -> str:
    return " ".join(str(t).lower().replace("_", " ").split())[:60]


def subject_image(r) -> str | None:
    """The picture the AI looks at for a file: a project photo if there is one, else the first plate / preview."""
    items = []
    try:
        items = json.loads(r["thumbs"] or "[]")
    except ValueError:
        pass
    items = [i for i in items if isinstance(i, dict) and i.get("thumb")]
    for kind in ("photo", "plate", "render"):
        for i in items:
            if i.get("kind", "plate") == kind:
                return i["thumb"]
    return r["thumb"]


# ---------------------------------------------------------------------------------------------------------
# the API call (plain HTTPS; no SDK needed)
# ---------------------------------------------------------------------------------------------------------
def call_claude(api_key: str, model: str, image_webp: bytes, context: str, timeout: float = 60) -> dict:
    forced = model in FORCED_TOOL_OK
    body = {
        "model": model,
        "max_tokens": 800 if forced else 4000,
        "system": SYSTEM,
        "tools": [TOOL if forced else {**TOOL, "strict": True}],
        "tool_choice": {"type": "tool", "name": TOOL["name"]} if forced else {"type": "auto"},
        "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/webp",
                                         "data": base64.b64encode(image_webp).decode()}},
            {"type": "text", "text": context},
        ]}],
    }
    data = _post(api_key, body, timeout)
    out = next((b.get("input") for b in data.get("content", []) if b.get("type") == "tool_use"), None)
    if not isinstance(out, dict):
        why = data.get("stop_reason")
        raise AIError("the reply had no tags" + (f" (stopped: {why})" if why and why != "tool_use" else ""))
    usage = data.get("usage") or {}
    tags, seen = [], set()
    for t in out.get("tags") or []:
        t = clean_tag(t)
        if t and t not in seen:
            seen.add(t)
            tags.append(t)
    cat = str(out.get("category") or "").lower()
    extra = {
        "title": plain(out.get("title"))[:120],
        "category": cat if cat in CATEGORIES else "other",
        "is_part": bool(out.get("is_part")),
        "part_of": plain(out.get("part_of"))[:120] if out.get("is_part") else "",
        "creator": plain(out.get("creator"))[:80],
        "unclear": bool(out.get("unclear")),
        "mature": bool(out.get("mature")),
    }
    return {"description": plain(out.get("description"))[:500], "tags": tags[:20], "extra": extra,
            "in_tokens": int(usage.get("input_tokens") or 0), "out_tokens": int(usage.get("output_tokens") or 0)}


def check_key(api_key: str, model: str) -> None:
    """A tiny request to prove the key and model work (costs a few tokens)."""
    _post(api_key, {"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "Hi"}]}, 30)


def _post(api_key: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(API_URL, data=json.dumps(body).encode(), method="POST", headers={
        "x-api-key": api_key, "anthropic-version": API_VERSION, "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", {}).get("message") or e.reason
        except Exception:
            msg = str(e.reason)
        ra = e.headers.get("retry-after") if e.headers else None
        raise AIError(f"{e.code}: {msg}", e.code, float(ra) if ra and ra.replace(".", "").isdigit() else None)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise AIError(f"can't reach the AI service: {getattr(e, 'reason', e)}")


# ---------------------------------------------------------------------------------------------------------
# reading tags back
# ---------------------------------------------------------------------------------------------------------
def active_model(db: Database) -> str:
    m = db.get_settings().get("ai_model")
    return m if m in MODEL_BY_ID else MODELS[0]["id"]


def captions_for(db: Database, images: set[str], model: str) -> dict[str, dict]:
    """image -> caption. Prefers the chosen AI model; falls back to any other model's result."""
    out: dict[str, dict] = {}
    il = [i for i in images if i]
    for i in range(0, len(il), 900):
        chunk = il[i:i + 900]
        rows = db.query(f"SELECT * FROM ai_captions WHERE error IS NULL AND image IN ({','.join('?' * len(chunk))}) "
                        f"ORDER BY created", tuple(chunk))
        for r in rows:
            cur = out.get(r["image"])
            better = (cur is None or (r["model"] == model and cur["model"] != model)
                      or (r["model"] == cur["model"] and r["prompt_ver"] >= cur["prompt_ver"]))
            if better:
                out[r["image"]] = {"description": plain(r["description"]), "tags": json.loads(r["tags"] or "[]"),
                                   "extra": {k: plain(v) if isinstance(v, str) else v for k, v in json.loads(r["extra"] or "{}").items()},
                                   "model": r["model"], "prompt_ver": r["prompt_ver"], "at": r["created"]}
    return out


def edits_for(db: Database, file_ids: list[int]) -> dict[int, dict[str, str]]:
    out: dict[int, dict[str, str]] = {}
    for i in range(0, len(file_ids), 900):
        chunk = file_ids[i:i + 900]
        for r in db.query(f"SELECT file_id, tag, action FROM tag_edits WHERE file_id IN ({','.join('?' * len(chunk))})",
                          tuple(chunk)):
            out.setdefault(r["file_id"], {})[r["tag"]] = r["action"]
    return out


def apply_edits(ai_tags: list[str], edits: dict[str, str]) -> list[str]:
    tags = [t for t in ai_tags if edits.get(t) != "remove"]
    tags += [t for t, a in edits.items() if a == "add" and t not in tags]
    return tags


def tags_for_rows(db: Database, rows) -> dict[int, dict]:
    """file id -> {description, tags, ai_tags, mine, model} for files that have any tags."""
    rows = list(rows)
    model = active_model(db)
    imgs = {r["id"]: subject_image(r) for r in rows}
    caps = captions_for(db, set(imgs.values()) - {None}, model)
    edits = edits_for(db, [r["id"] for r in rows])
    out = {}
    for r in rows:
        cap = caps.get(imgs[r["id"]])
        ed = edits.get(r["id"], {})
        if not cap and not ed:
            continue
        ai_tags = cap["tags"] if cap else []
        out[r["id"]] = {"description": cap["description"] if cap else None, "tags": apply_edits(ai_tags, ed),
                        **(cap["extra"] if cap else {}),
                        "mine": [t for t, a in ed.items() if a == "add"],
                        "model": cap["model"] if cap else None, "at": cap["at"] if cap else None,
                        "model_name": MODEL_BY_ID.get(cap["model"], {}).get("name", cap["model"]) if cap else None}
    return out


def group_tags(per_file: dict[int, dict], file_ids: list[int], first_id: int | None = None) -> dict | None:
    """One model's tags: description from its first tagged file, tags merged (most common first)."""
    have = [per_file[i] for i in file_ids if i in per_file]
    if not have:
        return None
    lead = per_file.get(first_id) if first_id in per_file else have[0]
    if not lead.get("description"):
        lead = next((h for h in have if h.get("description")), lead)
    count: dict[str, int] = {}
    order: dict[str, int] = {}
    for h in have:
        for n, t in enumerate(h["tags"]):
            count[t] = count.get(t, 0) + 1
            order.setdefault(t, n)
    tags = sorted(count, key=lambda t: (-count[t], order[t]))
    cats: dict[str, int] = {}
    for h in have:
        if h.get("category"):
            cats[h["category"]] = cats.get(h["category"], 0) + 1
    return {"description": lead.get("description"), "tags": tags,
            "mine": sorted({t for h in have for t in h["mine"]}), "holidays": [t for t in tags if is_holiday(t)],
            "title": lead.get("title") or "",
            "category": max(cats, key=lambda c: (cats[c], c == lead.get("category"))) if cats else None,
            "creator": next((h["creator"] for h in [lead, *have] if h.get("creator")), ""),
            # a model is a part only if every tagged file says so (a full 3MF next to its parts = the whole)
            "is_part": all(h.get("is_part") for h in have if "is_part" in h) and any("is_part" in h for h in have),
            "part_of": lead.get("part_of") or next((h["part_of"] for h in have if h.get("part_of")), ""),
            "unclear": all(h.get("unclear") for h in have if "unclear" in h) and any("unclear" in h for h in have),
            "mature": any(h.get("mature") for h in have),
            "at": max((h["at"] for h in have if h.get("at")), default=None),      # when its newest tags were written
            "model": lead.get("model"), "model_name": lead.get("model_name")}


def reindex(db: Database, file_ids: list[int] | None = None) -> int:
    """Bring the tag search index in step with captions + edits (all files, or just these)."""
    if file_ids is None:
        rows = db.query("SELECT id, thumb, thumbs FROM files")
    else:
        rows = []
        for i in range(0, len(file_ids), 900):
            chunk = file_ids[i:i + 900]
            rows += db.query(f"SELECT id, thumb, thumbs FROM files WHERE id IN ({','.join('?' * len(chunk))})",
                             tuple(chunk))
    tags = tags_for_rows(db, rows)
    with db.transaction():
        if file_ids is None:
            db.execute("DELETE FROM tags_fts")
        else:
            db.conn.executemany("DELETE FROM tags_fts WHERE rowid=?", [(r["id"],) for r in rows])
        db.conn.executemany("INSERT INTO tags_fts(rowid, text) VALUES(?, ?)",
                            [(fid, " | ".join([*t["tags"], *(x.lower() for x in (t.get("title"), t.get("creator")) if x)]))
                             for fid, t in tags.items() if t["tags"] or t.get("title")])
    return len(tags)


def edit_tags(db: Database, file_ids: list[int], add: list[str], remove: list[str]) -> None:
    now = time.time()
    add = [t for t in (clean_tag(x) for x in add) if t]
    remove = [t for t in (clean_tag(x) for x in remove) if t]
    with db.transaction():
        for fid in file_ids:
            for t in add:
                db.execute("INSERT INTO tag_edits(file_id, tag, action, created) VALUES(?, ?, 'add', ?) "
                           "ON CONFLICT(file_id, tag) DO UPDATE SET action='add', created=excluded.created",
                           (fid, t, now))
            for t in remove:
                # removing a tag you added just forgets it; removing an AI tag remembers to hide it
                db.execute("INSERT INTO tag_edits(file_id, tag, action, created) VALUES(?, ?, 'remove', ?) "
                           "ON CONFLICT(file_id, tag) DO UPDATE SET action='remove', created=excluded.created",
                           (fid, t, now))
    reindex(db, file_ids)


# ---------------------------------------------------------------------------------------------------------
# the tagging run (background thread, a few requests at a time)
# ---------------------------------------------------------------------------------------------------------
def cost(model: str, tin: int, tout: int) -> float:
    m = MODEL_BY_ID.get(model)
    return (tin * m["in"] + tout * m["out"]) / 1e6 if m else 0.0


class Tagger:
    def __init__(self, db: Database, thumbs_dir: Path, key_from_env: str | None = None,
                 call: Callable[..., dict] = call_claude):
        self.db, self.thumbs_dir, self.env_key, self.call = db, thumbs_dir, key_from_env, call
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.progress: dict = {"running": False}

    def api_key(self) -> str | None:
        return self.env_key or self.db.get_settings().get("ai_api_key") or None

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def stop(self) -> None:
        self._stop.set()

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def pending(self, model: str, new_only: bool = False) -> list[tuple[str, dict]]:
        """(image, context) for pictures without tags from this AI model + prompt, newest files first. `new_only`:
        leave out the ones that have tags from an older prompt (redoing those costs money: only when asked)."""
        done = {r["image"] for r in self.db.query(
            "SELECT image FROM ai_captions WHERE model=? AND prompt_ver>=? AND error IS NULL",
            (model, 0 if new_only else PROMPT_VER))}
        out, seen = [], set()
        for r in self.db.query("SELECT id, name, folder, root, designer, thumb, thumbs FROM files "
                               "WHERE status='ok' AND (ext IN ('3mf','stl','obj') OR (ext='zip' AND members > 0)) "
                               "ORDER BY first_seen DESC, id DESC"):
            img = subject_image(r)
            if not img or img in done or img in seen:
                continue
            seen.add(img)
            out.append((img, {"name": r["name"], "folder": r["folder"], "root": r["root"]}))
        return out

    def start(self, *, model: str | None = None, limit: int | None = None,
              images: list[str] | None = None, label: str = "tagging", new_only: bool = False) -> str | None:
        """Start a run. Returns None if started, else why not."""
        key = self.api_key()
        if not key:
            return "Add an API key in Settings first."
        model = model or active_model(self.db)
        if model not in MODEL_BY_ID:
            return f"Unknown AI model {model!r}."
        with self._lock:
            if self.is_running():
                return "Tagging is already running."
            work = self.pending(model, new_only)
            if images is not None:
                want = set(images)
                ctx = {img: c for img, c in work}
                work = [(img, ctx[img]) for img in images if img in ctx and img in want]
            if limit:
                work = work[:limit]
            self._stop.clear()
            self.progress = {"running": True, "label": label, "model": model,
                             "model_name": MODEL_BY_ID[model]["name"], "total": len(work), "done": 0,
                             "errors": 0, "cost": 0.0, "started": time.time(), "message": None}
            self._thread = threading.Thread(target=self._run_safe, args=(key, model, work), name="ai-tagger",
                                            daemon=True)
            self._thread.start()
        return None

    def _run_safe(self, key: str, model: str, work: list) -> None:
        status = "done"
        try:
            self._run(key, model, work)
            if self._stop.is_set():
                status = "stopped"
        except AIError as e:
            status = "failed"
            self.progress["message"] = str(e)
        except Exception as e:  # keep the app alive
            log.exception("tagging failed")
            status = "failed"
            self.progress["message"] = str(e)
        try:
            reindex(self.db)
        except Exception:
            log.exception("tag reindex failed")
        self.progress = {**self.progress, "running": False, "status": status, "finished": time.time()}

    def _run(self, key: str, model: str, work: list) -> None:
        workers = max(1, min(8, int(self.db.get_settings().get("ai_concurrency") or 3)))
        it = iter(work)
        fatal: list[AIError] = []
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ai") as pool:
            pending = set()

            def submit_next() -> bool:
                if self._stop.is_set() or fatal:
                    return False
                nxt = next(it, None)
                if nxt is None:
                    return False
                pending.add(pool.submit(self._one, key, model, *nxt))
                return True

            for _ in range(workers):
                if not submit_next():
                    break
            reindex_due = time.time() + 20
            while pending:
                done, pending = wait(pending, timeout=1, return_when=FIRST_COMPLETED)
                for fut in done:
                    err = fut.result()
                    if err and err.status in (401, 403):
                        fatal.append(err)  # bad key: stop instead of failing every picture
                    submit_next()
                if time.time() > reindex_due:  # new tags become searchable while the run goes on
                    reindex(self.db)
                    reindex_due = time.time() + 20
        if fatal:
            raise fatal[0]

    def _one(self, key: str, model: str, image: str, ctx: dict) -> AIError | None:
        path = self.thumbs_dir / image
        context = (f"File name: {ctx['name']}\n"
                   f"Folder: {'/'.join(p for p in [ctx['root'].rstrip('/'), ctx['folder']] if p)}")
        err: AIError | None = None
        res = None
        for attempt in range(5):
            if self._stop.is_set():
                return None
            try:
                res = self.call(key, model, path.read_bytes(), context)
                err = None
                break
            except FileNotFoundError:
                err = AIError("picture file is missing")
                break
            except AIError as e:
                err = e
                if e.status in (429, 500, 502, 503, 504, 529) or e.status is None:
                    self._stop.wait(e.retry_after or min(60, 2 ** attempt * 2 + random.random()))
                    continue
                break
        now = time.time()
        if res is not None:
            self.db.execute("INSERT OR REPLACE INTO ai_captions(image, model, prompt_ver, description, tags, extra, "
                            "error, in_tokens, out_tokens, created) VALUES(?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)",
                            (image, model, PROMPT_VER, res["description"], json.dumps(res["tags"]),
                             json.dumps(res.get("extra") or {}), res["in_tokens"], res["out_tokens"], now))
            self.progress["cost"] = self.progress.get("cost", 0) + cost(model, res["in_tokens"], res["out_tokens"])
        elif err is not None and err.status not in (401, 403):
            self.db.execute("INSERT OR REPLACE INTO ai_captions(image, model, prompt_ver, error, created) "
                            "VALUES(?, ?, ?, ?, ?)", (image, model, PROMPT_VER, str(err)[:300], now))
            self.progress["errors"] = self.progress.get("errors", 0) + 1
            self.progress["message"] = str(err)
        if err is None or err.status not in (401, 403):
            self.progress["done"] = self.progress.get("done", 0) + 1
        return err

    # -- numbers for Settings ---------------------------------------------------------------------------
    def summary(self) -> dict:
        model = active_model(self.db)
        pending, new = len(self.pending(model)), len(self.pending(model, new_only=True))
        tagged = self.db.one("SELECT count(*) AS n FROM ai_captions WHERE model=? AND prompt_ver=? AND error IS NULL",
                             (model, PROMPT_VER))["n"]
        failed = self.db.one("SELECT count(*) AS n FROM ai_captions WHERE model=? AND prompt_ver=? "
                             "AND error IS NOT NULL", (model, PROMPT_VER))["n"]
        spent = {r["model"]: cost(r["model"], r["i"] or 0, r["o"] or 0) for r in self.db.query(
            "SELECT model, sum(in_tokens) AS i, sum(out_tokens) AS o FROM ai_captions GROUP BY model")}
        avg = self.db.one("SELECT avg(in_tokens) AS i, avg(out_tokens) AS o FROM ai_captions WHERE error IS NULL")
        ai, ao = (avg["i"] or 1100), (avg["o"] or 120)   # guess until there's real usage
        return {"model": model, "tagged": tagged, "pending": pending, "redo": pending - new, "failed": failed,
                "spent": spent, "estimate": {m["id"]: round(pending * cost(m["id"], ai, ao), 2) for m in MODELS},
                "key_set": bool(self.api_key()), "key_from_env": bool(self.env_key)}

    def compare(self, model_a: str, model_b: str, limit: int = 40) -> list[dict]:
        """Pictures tagged by both AI models (same prompt version), with each one's result."""
        rows = self.db.query(
            "SELECT a.image, a.description AS da, a.tags AS ta, a.extra AS ea, a.in_tokens AS ia, a.out_tokens AS oa, "
            "b.description AS db, b.tags AS tb, b.extra AS eb, b.in_tokens AS ib, b.out_tokens AS ob, b.created "
            "FROM ai_captions a JOIN ai_captions b ON b.image = a.image AND b.prompt_ver = a.prompt_ver "
            "WHERE a.model=? AND b.model=? AND a.prompt_ver=? AND a.error IS NULL AND b.error IS NULL "
            "ORDER BY b.created DESC LIMIT ?", (model_a, model_b, PROMPT_VER, limit))
        out = []
        for r in rows:
            f = self.db.one("SELECT name FROM files WHERE thumb=? OR thumbs LIKE ? LIMIT 1", (r["image"], f'%{r["image"]}%'))
            out.append({"image": r["image"], "file": f["name"] if f else None,
                        "a": {"description": r["da"], "tags": json.loads(r["ta"] or "[]"), **json.loads(r["ea"] or "{}"),
                              "cost": cost(model_a, r["ia"] or 0, r["oa"] or 0)},
                        "b": {"description": r["db"], "tags": json.loads(r["tb"] or "[]"), **json.loads(r["eb"] or "{}"),
                              "cost": cost(model_b, r["ib"] or 0, r["ob"] or 0)}})
        return out


def matched_tags(tags: list[str], qwords: list[str]) -> list[str]:
    phrase = " ".join(qwords)
    hits = [t for t in tags if phrase in t]
    if not hits:
        hits = [t for t in tags if any(w in t for w in qwords if len(w) >= 3)]
    return hits[:3]

