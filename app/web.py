"""Web API + page for PrintLibrary."""
from __future__ import annotations

import hashlib
import mimetypes
import os
import urllib.parse
import zipfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse, FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, ai, companions, dupes, mesh3d, names, zips
from .config import Config, load_config
from .db import DEFAULT_SETTINGS, Database
from .guard import Guard
from .helper import install_script
from .ai import Tagger
from .scanner import AutoScan, Scanner


class RevalidatedStatic(StaticFiles):
    """Static files with Cache-Control: no-cache, so an update never pairs a new page with old cached CSS/JS.
    An unchanged file costs a 304 (ETag), so it's cheap on the LAN."""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp
from .scanner import store_thumb as scanner_store_thumb
from .search import Vocabulary, browse, file_dict, search
from . import tree

STATIC = Path(__file__).parent / "static"


class SettingsIn(BaseModel):
    scan_roots: list[str] | None = None
    scan_interval_min: float | None = None
    slicer_for_family: dict[str, str] | None = None
    extensions: list[str] | None = None
    show_other_files: bool | None = None
    ai_model: str | None = None
    ai_api_key: str | None = None      # "" leaves the saved key alone; use ai_clear_key to remove it
    ai_clear_key: bool | None = None
    ai_auto: bool | None = None
    ai_concurrency: int | None = None
    hide_mature: bool | None = None
    search_aliases: list[list[str]] | None = None


class AiRunIn(BaseModel):
    limit: int | None = None


class CompareIn(BaseModel):
    model: str
    n: int = 20


class TagsIn(BaseModel):
    file_ids: list[int]
    add: list[str] = []
    remove: list[str] = []


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or load_config()
    db = Database(cfg.db_path)
    db.refresh_stems(names.VERSION, names.normalize_stem)
    scanner = Scanner(db, cfg.thumbs_dir, workers=cfg.scan_workers)
    auto = AutoScan(db, scanner)
    vocab = Vocabulary(db)
    ai.init_schema(db)
    dupes.init_schema(db)
    fingerprints = dupes.Fingerprinter(db)
    zips.init_schema(db)
    zipper = zips.ZipIndexer(db, cfg.thumbs_dir, cfg.data_dir / "tmp")
    tagger = Tagger(db, cfg.thumbs_dir, key_from_env=os.environ.get("ANTHROPIC_API_KEY") or None)

    def after_scan(status: str) -> None:
        ai.reindex(db)   # new copies of already-tagged pictures become searchable by tag
        fingerprints.start()   # STL/OBJ the scan didn't fingerprint (scanned before fingerprints existed)
        zipper.start()         # ZIPs not read yet: names inside, a picture, zipped copies
        if status == "done" and db.get_settings().get("ai_auto") and tagger.api_key() and not tagger.is_running():
            tagger.start(label="new files")

    scanner.on_done = after_scan

    @asynccontextmanager
    async def lifespan(_app):
        auto.start()
        fingerprints.start()
        zipper.start()
        yield
        auto.stop()
        tagger.stop()
        fingerprints.stop()
        zipper.stop()
        scanner.stop()
        scanner.wait(5)
        db.close()

    app = FastAPI(title="PrintLibrary", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.db, app.state.scanner, app.state.cfg, app.state.tagger = db, scanner, cfg, tagger
    app.state.zipper, app.state.fingerprints = zipper, fingerprints

    # ---- helpers ----------------------------------------------------------------------------------------
    def server_roots() -> list[str]:
        return [m.server.rstrip("/") or "/" for m in cfg.path_maps]

    def under_mapped(path: str) -> bool:
        p = os.path.normpath(path)
        return any(p == r or p.startswith(r.rstrip("/") + "/") for r in server_roots())

    def decorate_file(f: dict) -> dict:
        settings = db.get_settings()
        f["pc_path"] = cfg.to_pc(f["path"])
        f["slicer"] = settings["slicer_for_family"].get(f.get("printer_family") or "", None) if f["ext"] == "3mf" else None
        return f

    def decorate(groups: list[dict]) -> list[dict]:
        for g in groups:
            g["pc_folder"] = cfg.to_pc(g["root"] + ("/" + g["folder"] if g["folder"] else ""))
            for f in g["files"]:
                decorate_file(f)
        return groups

    # ---- page -------------------------------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def index():
        # stamp the version on our own files so browsers fetch new ones after an update
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        for name in ("app.css", "theme.css", "look-b.css", "pf-ui.css", "pf-ui.js", "app.js", "theme.js", "icon.svg"):
            html = html.replace(f"static/{name}\"", f"static/{name}?v={__version__}\"")
        html = html.replace("</h1>", f'</h1><!-- v{__version__} -->', 1)
        html = html.replace("<html ", f'<html data-v="{__version__}" ', 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    app.mount("/static", RevalidatedStatic(directory=STATIC), name="static")

    # ---- search / browse --------------------------------------------------------------------------------
    @app.get("/api/search")
    def api_search(q: str = "", family: str | None = None, ext: str | None = None, kind: str | None = None,
                   under: str = "", missing: bool = False, offset: int = Query(0, ge=0), limit: int = Query(60, ge=1, le=200)):
        res = search(db, vocab, q, include_missing=missing, family=family or None, ext=ext or None,
                     kind=kind or None, under=under or None, offset=offset, limit=limit)
        res["groups"] = decorate(res["groups"])
        return res

    @app.get("/api/settings-pages")
    def api_settings_pages():
        """What PrintFloor's Settings page shows of this app, by topic; the page shows one of them with ?set=<id>."""
        files = {"topic": "files", "name": "Files and Library", "about": "Folders, search shortcuts, AI tags", "order": 70}
        device = {"topic": "device", "name": "This device", "about": "Drive letter, slicer helper", "order": 90}
        return {"pages": [
            {**files, "id": "folders", "title": "Folders to scan", "words": "nas rescan zip pdf"},
            {**files, "id": "scan", "title": "Scanning", "words": "scan now stop"},
            {**files, "id": "search", "title": "Search shortcuts", "words": "short names"},
            {**files, "id": "ai", "title": "AI tags", "words": "claude api key mature model"},
            {**device, "id": "device", "title": "This device", "words": "helper drive letter open folder"},
            {**device, "id": "slicers", "title": "Slicers", "words": "orca bambu studio"}]}

    @app.get("/api/find")
    def api_find(q: str = ""):
        """PrintFloor's search over every app: the best few models. Opening one shows it with its search (#/model/12?q=…)."""
        if len(q.strip()) < 2:
            return {"items": []}
        groups = decorate(search(db, vocab, q[:100], limit=5)["groups"])
        return {"items": [{"kind": "Model", "title": g["title"], "sub": g.get("pc_folder") or g["folder"],
                           "to": f"#/model/{g['files'][0]['id']}?{urlencode({'q': q[:100]})}"} for g in groups]}

    @app.get("/api/browse")
    def api_browse(sort: str = "newest", family: str | None = None, ext: str | None = None, kind: str | None = None,
                   offset: int = Query(0, ge=0), limit: int = Query(60, ge=1, le=200)):
        res = browse(db, sort=sort, family=family or None, ext=ext or None, kind=kind or None,
                     offset=offset, limit=limit)
        res["groups"] = decorate(res["groups"])
        return res

    @app.get("/api/tree")
    def api_tree(path: str = ""):
        try:
            res = tree.folder(db, path)
        except KeyError:
            raise HTTPException(404, "Not a cataloged folder")
        res["pc_path"] = cfg.to_pc(path) if path else None
        for c in res["crumbs"]:
            c["pc_path"] = cfg.to_pc(c["path"])
        for f in res["folders"]:
            f["pc_path"] = cfg.to_pc(f["path"])
        for f in res["files"]:
            decorate_file(f)
        return res

    @app.get("/api/files/{fid}")
    def api_file(fid: int):
        r = db.one("SELECT * FROM files WHERE id=?", (fid,))
        if not r:
            raise HTTPException(404, "No such file")
        f = decorate_file(file_dict(r))
        # same content elsewhere (exact copies)
        others = db.query("SELECT * FROM files WHERE hash=? AND id != ? ORDER BY status, path", (r["hash"], fid)) \
            if r["hash"] else []
        f["copies_at"] = [decorate_file(file_dict(o)) for o in others]
        f["application"] = r["application"]
        f["designer"], f["designer_id"], f["title"] = r["designer"], r["designer_id"], r["title"]
        f["ai"] = ai.tags_for_rows(db, [r]).get(fid)
        return f

    @app.get("/api/files/{fid}/download")
    def api_download(fid: int):
        r = db.one("SELECT path, name FROM files WHERE id=?", (fid,))
        if not r or not os.path.isfile(r["path"]):
            raise HTTPException(404, "File not found on disk")
        return FileResponse(r["path"], filename=r["name"], media_type="application/octet-stream")

    @app.get("/api/files/{fid}/mesh")
    def api_mesh(fid: int, plate: int | None = Query(None, ge=1, le=999)):
        """Compact mesh for the 3D viewer (built once per file, cached; all plates of a 3MF at once)."""
        r = db.one("SELECT path, ext, hash FROM files WHERE id=?", (fid,))
        if not r or not os.path.isfile(r["path"]):
            raise HTTPException(404, "File not found on disk")
        if r["ext"] not in mesh3d.VIEWABLE or not r["hash"]:
            raise HTTPException(400, "No 3D view for this kind of file")
        try:
            p = mesh3d.cached(cfg.data_dir / "mesh", r["hash"], r["path"], r["ext"], plate)
        except (ValueError, OSError, KeyError) as e:
            raise HTTPException(422, f"Couldn't read the model: {e}")
        return FileResponse(p, media_type="application/octet-stream",
                            headers={"Content-Encoding": "gzip", "Cache-Control": "private, max-age=86400"})

    @app.get("/api/files/{fid}/companions")
    def api_companions(fid: int):
        """Pictures, PDFs, readmes and videos in the file's folder (read from disk, not the catalog)."""
        r = db.one("SELECT path, root, folder, stem FROM files WHERE id=?", (fid,))
        if not r:
            raise HTTPException(404, "No such file")
        folder = os.path.dirname(r["path"])
        stems = [x["stem"] or "" for x in db.query(
            "SELECT DISTINCT stem FROM files WHERE root=? AND folder=? AND status='ok' AND ext IN ('3mf','stl','obj')",
            (r["root"], r["folder"]))]
        # one model (all names share a word, like its parts) or a mixed folder of different models
        common = set.intersection(*(companions.words(x) for x in stems)) if stems else set()
        crowded = len(stems) > 1 and not common
        title = f"{r['stem'] or ''} {os.path.basename(folder)}"
        items = companions.list_for(folder, title, crowded=crowded)
        for it in items:
            it.pop("mtime", None)
        return {"folder": folder, "pc_folder": cfg.to_pc(folder), "items": items}

    def _companion_path(path: str) -> str:
        roots = db.get_settings().get("scan_roots") or []
        if not path or not companions.kind_of(os.path.basename(path)) or not companions.inside(path, roots) \
                or not os.path.isfile(path):
            raise HTTPException(404, "Not found")
        return path

    @app.get("/api/companion")
    def api_companion(path: str, view: str = "file"):
        p = _companion_path(path)
        kind = companions.kind_of(os.path.basename(p))
        if view == "thumb":
            if kind != "image":
                raise HTTPException(400, "Not a picture")
            try:
                t = companions.image_thumb(p, cfg.thumbs_dir)
            except Exception as e:
                raise HTTPException(422, f"Couldn't read the picture: {e}")
            return FileResponse(t, media_type="image/webp", headers={"Cache-Control": "private, max-age=86400"})
        if view == "text":
            if kind != "text":
                raise HTTPException(400, "Not a text file")
            return {"name": os.path.basename(p), "text": companions.read_text(p)}
        if kind == "text":   # never let the browser render a user file as a page
            return FileResponse(p, media_type="text/plain; charset=utf-8")
        mt = mimetypes.guess_type(p)[0] or "application/octet-stream"
        return FileResponse(p, media_type=mt, content_disposition_type="inline", filename=os.path.basename(p))

    # ---- inside ZIPs -----------------------------------------------------------------------------------
    def _zip_row(fid: int):
        r = db.one("SELECT path, hash, ext FROM files WHERE id=?", (fid,))
        if not r or r["ext"] != "zip" or not os.path.isfile(r["path"]):
            raise HTTPException(404, "ZIP not found")
        return r

    def _member(z, name: str):
        try:
            info = z.getinfo(name)
        except KeyError:
            raise HTTPException(404, "Not in this ZIP")
        if not zips.visible(info):
            raise HTTPException(404, "Not in this ZIP")
        return info

    @app.get("/api/files/{fid}/zip")
    def api_zip(fid: int):
        r = _zip_row(fid)
        try:
            members = zips.list_members(r["path"])
        except (zipfile.BadZipFile, OSError) as e:
            raise HTTPException(422, f"Couldn't read the ZIP: {e}")
        return {"members": members, "pc_path": cfg.to_pc(r["path"]),
                "indexed": bool(db.one("SELECT 1 AS x FROM zip_index WHERE zip_hash=?", (r["hash"],)))}

    @app.get("/api/files/{fid}/zip/file")
    def api_zip_file(fid: int, name: str, view: str = "file"):
        r = _zip_row(fid)
        z = zipfile.ZipFile(r["path"])
        try:
            info = _member(z, name)
        except HTTPException:
            z.close()
            raise
        try:
            base = name.rsplit("/", 1)[-1]
            k = zips.kind(name)
            if view == "thumb":
                if k != "image" or info.file_size > 40 * 1024 * 1024:
                    raise HTTPException(400, "Not a picture")
                key = scanner_store_thumb(cfg.thumbs_dir, z.read(name))
                if not key:
                    raise HTTPException(422, "Couldn't read the picture")
                return FileResponse(cfg.thumbs_dir / key, media_type="image/webp",
                                    headers={"Cache-Control": "private, max-age=86400"})
            if view == "text":
                if k != "text":
                    raise HTTPException(400, "Not a text file")
                with z.open(name) as f:
                    raw = f.read(companions.TEXT_LIMIT + 1)
                return {"name": base, "text": raw[:companions.TEXT_LIMIT].decode("utf-8", "replace")}
        finally:
            if view in ("thumb", "text"):
                z.close()
        # stream the member out of the ZIP (nothing is unpacked to disk)
        mt = "text/plain; charset=utf-8" if k == "text" else (mimetypes.guess_type(base)[0] or "application/octet-stream")
        inline = k in ("image", "pdf", "text") and view != "download"
        quoted = urllib.parse.quote(base)

        def stream():
            try:
                with z.open(name) as f:
                    while chunk := f.read(1024 * 1024):
                        yield chunk
            finally:
                z.close()
        return StreamingResponse(stream(), media_type=mt, headers={
            "Content-Length": str(info.file_size),
            "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quoted}"})

    @app.get("/api/files/{fid}/zip/mesh")
    def api_zip_mesh(fid: int, name: str, plate: int | None = Query(None, ge=1, le=999)):
        r = _zip_row(fid)
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in mesh3d.VIEWABLE:
            raise HTTPException(400, "No 3D view for this kind of file")
        key = hashlib.blake2b(f"{r['hash']}|{name}".encode(), digest_size=20).hexdigest()

        def unpack():
            with zipfile.ZipFile(r["path"]) as z:
                _member(z, name)
                return zips.extract_temp(z, name, cfg.data_dir / "tmp")
        try:
            p = mesh3d.cached(cfg.data_dir / "mesh", key, unpack, ext, plate)
        except (ValueError, OSError, KeyError, zipfile.BadZipFile) as e:
            raise HTTPException(422, f"Couldn't read the model: {e}")
        return FileResponse(p, media_type="application/octet-stream",
                            headers={"Content-Encoding": "gzip", "Cache-Control": "private, max-age=86400"})

    @app.get("/api/duplicates")
    def api_duplicates():
        """Duplicate review: groups with a reason and a suggested file to keep. Nothing is deleted or moved."""
        res = dupes.find(db)
        ids = list(res.pop("files"))
        rows = []
        for i in range(0, len(ids), 900):
            chunk = ids[i:i + 900]
            rows += db.query(f"SELECT * FROM files WHERE id IN ({','.join('?' * len(chunk))})", tuple(chunk))
        files = {}
        for r in rows:
            f = decorate_file(file_dict(r))
            f["pc_folder"] = cfg.to_pc(os.path.dirname(r["path"]))
            f["first_seen"] = r["first_seen"]
            files[r["id"]] = f
        for fg in res["folders"]:
            for x in fg["folders"]:
                x["pc_folder"] = cfg.to_pc(x["root"] + ("/" + x["folder"] if x["folder"] else ""))
        res["files"] = files
        res["fingerprints"] = fingerprints.progress
        res["zips"] = zipper.progress
        res["totals"] = {"groups": len(res["groups"]) + len(res["folders"]),
                         "freeable": sum(g["freeable"] for g in res["groups"]) + sum(g["freeable"] for g in res["folders"])}
        return res

    @app.get("/api/thumbs/{name}")
    def api_thumb(name: str):
        if "/" in name or "\\" in name or not name.endswith(".webp"):
            raise HTTPException(404)
        p = cfg.thumbs_dir / name
        if not p.is_file():
            raise HTTPException(404)
        return FileResponse(p, media_type="image/webp", headers={"Cache-Control": "public, max-age=31536000, immutable"})

    # ---- scanning ---------------------------------------------------------------------------------------
    @app.get("/api/status")
    def api_status():
        counts = {r["status"]: r["n"] for r in db.query("SELECT status, count(*) AS n FROM files GROUP BY status")}
        by_ext = {r["ext"]: r["n"] for r in db.query(
            "SELECT ext, count(*) AS n FROM files WHERE status='ok' GROUP BY ext ORDER BY n DESC")}
        scans = [dict(r) for r in db.query("SELECT * FROM scans ORDER BY id DESC LIMIT 5")]
        return {"version": __version__, "counts": counts, "by_ext": by_ext, "progress": scanner.progress,
                "scans": scans, "ai": tagger.progress, "now": time.time()}

    @app.post("/api/scan")
    def api_scan():
        if not db.get_settings()["scan_roots"]:
            raise HTTPException(400, "Pick at least one folder to scan in Settings first.")
        started = scanner.start()
        return {"started": started, "running": scanner.is_running()}

    @app.post("/api/scan/stop")
    def api_scan_stop():
        scanner.stop()
        return {"stopping": True}

    # ---- settings ---------------------------------------------------------------------------------------
    @app.get("/api/settings")
    def api_settings():
        s = db.get_settings()
        key = s.pop("ai_api_key", "") or ""
        s["ai_key_hint"] = ("…" + key[-4:]) if len(key) > 8 else ("set" if key else "")
        s["ai_key_from_env"] = bool(tagger.env_key)
        defaults = {k: v for k, v in DEFAULT_SETTINGS.items() if k != "ai_api_key"}
        return {**s, "ai_models": ai.MODELS, "ai_categories": ai.CATEGORIES, "path_maps": [{"pc": m.pc, "server": m.server} for m in cfg.path_maps],
                "defaults": defaults,
                "scan_roots_pc": [cfg.to_pc(r) for r in s["scan_roots"]]}

    @app.put("/api/settings")
    def api_settings_put(body: SettingsIn):
        upd = {k: v for k, v in body.model_dump().items() if v is not None}
        if "scan_roots" in upd:
            roots = []
            for r in upd["scan_roots"]:
                r = r.strip()
                if not r:
                    continue
                server = r if r.startswith("/") else cfg.to_server(r)
                if not server:
                    raise HTTPException(400, f"{r!r} isn't inside a folder this server can see. "
                                             f"Folders it can see: {', '.join(m.pc for m in cfg.path_maps) or 'none (set PL_PATHS)'}")
                server = os.path.normpath(server)
                if not under_mapped(server):
                    raise HTTPException(400, f"{r!r} isn't inside a mapped folder (PL_PATHS).")
                if not os.path.isdir(server):
                    raise HTTPException(400, f"{r!r} doesn't exist or can't be read by the server.")
                if server not in roots:
                    roots.append(server)
            upd["scan_roots"] = roots
        if "scan_interval_min" in upd:
            upd["scan_interval_min"] = max(0.0, float(upd["scan_interval_min"]))
        if "extensions" in upd:
            upd["extensions"] = sorted({e.lower().lstrip(".").strip() for e in upd["extensions"] if e.strip()})
        if "search_aliases" in upd:
            upd["search_aliases"] = [[a.strip(), b.strip()] for a, b in
                                     (p for p in upd["search_aliases"] if len(p) == 2) if a.strip() and b.strip()]
        if upd.get("ai_model") and upd["ai_model"] not in ai.MODEL_BY_ID:
            raise HTTPException(400, f"Unknown AI model {upd['ai_model']!r}")
        if "ai_concurrency" in upd:
            upd["ai_concurrency"] = max(1, min(8, int(upd["ai_concurrency"])))
        key = (upd.pop("ai_api_key", None) or "").strip()
        if upd.pop("ai_clear_key", None):
            upd["ai_api_key"] = ""
        elif key:
            upd["ai_api_key"] = key
        model_changed = "ai_model" in upd and upd["ai_model"] != db.get_settings().get("ai_model")
        db.set_settings(upd)
        if model_changed:
            ai.reindex(db)   # search uses the chosen AI model's tags where it has them
        return api_settings()

    # ---- AI tags ----------------------------------------------------------------------------------------
    @app.get("/api/ai")
    def api_ai():
        return {**tagger.summary(), "progress": tagger.progress, "models": ai.MODELS}

    @app.post("/api/ai/run")
    def api_ai_run(body: AiRunIn):
        why = tagger.start(limit=body.limit if body.limit and body.limit > 0 else None)
        if why:
            raise HTTPException(400, why)
        return {"started": True, "progress": tagger.progress}

    @app.post("/api/ai/stop")
    def api_ai_stop():
        tagger.stop()
        return {"stopping": True}

    @app.post("/api/ai/test")
    def api_ai_test():
        key = tagger.api_key()
        if not key:
            raise HTTPException(400, "No API key saved yet.")
        model = ai.active_model(db)
        try:
            ai.check_key(key, model)
        except ai.AIError as e:
            raise HTTPException(400, f"The key didn't work: {e}")
        return {"ok": True, "model": model}

    @app.post("/api/ai/compare")
    def api_ai_compare(body: CompareIn):
        a = ai.active_model(db)
        if body.model == a or body.model not in ai.MODEL_BY_ID:
            raise HTTPException(400, "Pick a different AI model to compare with.")
        imgs = [r["image"] for r in db.query(
            "SELECT image FROM ai_captions WHERE model=? AND prompt_ver=? AND error IS NULL ORDER BY created DESC",
            (a, ai.PROMPT_VER))]
        if not imgs:
            raise HTTPException(400, "Tag some models with the current AI model first.")
        why = tagger.start(model=body.model, images=imgs[:max(1, min(100, body.n))], label="compare")
        if why:
            raise HTTPException(400, why)
        return {"started": True, "progress": tagger.progress}

    @app.get("/api/ai/compare")
    def api_ai_compare_get(model: str):
        a = ai.active_model(db)
        return {"a": ai.MODEL_BY_ID[a], "b": ai.MODEL_BY_ID.get(model), "rows": tagger.compare(a, model)}

    @app.put("/api/tags")
    def api_tags(body: TagsIn):
        if not body.file_ids:
            raise HTTPException(400, "No files")
        ai.edit_tags(db, body.file_ids, body.add, body.remove)
        rows = []
        for i in range(0, len(body.file_ids), 900):
            chunk = body.file_ids[i:i + 900]
            rows += db.query(f"SELECT * FROM files WHERE id IN ({','.join('?' * len(chunk))})", tuple(chunk))
        per = ai.tags_for_rows(db, rows)
        return {"ai": ai.group_tags(per, body.file_ids, body.file_ids[0])}

    @app.get("/api/folders")
    def api_folders(path: str = ""):
        """Folder picker for Settings: only inside the mapped folders."""
        if not path:
            return {"path": "", "pc_path": "", "parent": None,
                    "folders": [{"path": m.server, "pc_path": m.pc} for m in cfg.path_maps]}
        p = os.path.normpath(path)
        if not under_mapped(p) or not os.path.isdir(p):
            raise HTTPException(404, "Not a mapped folder")
        try:
            subs = sorted((e.name for e in os.scandir(p) if e.is_dir() and not e.name.startswith(".")), key=str.lower)
        except OSError as e:
            raise HTTPException(500, str(e))
        parent = os.path.dirname(p) if p not in server_roots() else ""
        return {"path": p, "pc_path": cfg.to_pc(p), "parent": parent,
                "folders": [{"path": os.path.join(p, s), "pc_path": cfg.to_pc(os.path.join(p, s))} for s in subs]}

    # ---- Windows helper ---------------------------------------------------------------------------------
    @app.get("/helper/install.ps1", response_class=PlainTextResponse)
    def helper_install():
        script = install_script([m.pc for m in cfg.path_maps])
        return PlainTextResponse(script, media_type="text/plain; charset=utf-8",
                                 headers={"Content-Disposition": 'attachment; filename="Install-PrintLibraryHelper.ps1"'})

    return Guard(app, cfg.allowed_hosts)
