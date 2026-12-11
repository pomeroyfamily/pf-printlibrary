"""Web API + page for Print Library."""
from __future__ import annotations

import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, names
from .config import Config, load_config
from .db import DEFAULT_SETTINGS, Database
from .guard import Guard
from .helper import install_script
from .scanner import AutoScan, Scanner
from .search import Vocabulary, browse, file_dict, search
from . import tree

STATIC = Path(__file__).parent / "static"


class SettingsIn(BaseModel):
    scan_roots: list[str] | None = None
    scan_interval_min: float | None = None
    slicer_for_family: dict[str, str] | None = None
    extensions: list[str] | None = None
    show_other_files: bool | None = None


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or load_config()
    db = Database(cfg.db_path)
    db.refresh_stems(names.VERSION, names.normalize_stem)
    scanner = Scanner(db, cfg.thumbs_dir, workers=cfg.scan_workers)
    auto = AutoScan(db, scanner)
    vocab = Vocabulary(db)

    @asynccontextmanager
    async def lifespan(_app):
        auto.start()
        yield
        auto.stop()
        scanner.stop()
        scanner.wait(5)
        db.close()

    app = FastAPI(title="Print Library", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.db, app.state.scanner, app.state.cfg = db, scanner, cfg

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
        for name in ("app.css", "app.js", "theme.js", "icon.svg"):
            html = html.replace(f"/static/{name}", f"/static/{name}?v={__version__}")
        html = html.replace("</h1>", f'</h1><!-- v{__version__} -->', 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # ---- search / browse --------------------------------------------------------------------------------
    @app.get("/api/search")
    def api_search(q: str = "", family: str | None = None, ext: str | None = None, missing: bool = False,
                   offset: int = Query(0, ge=0), limit: int = Query(60, ge=1, le=200)):
        res = search(db, vocab, q, include_missing=missing, family=family or None, ext=ext or None,
                     offset=offset, limit=limit)
        res["groups"] = decorate(res["groups"])
        return res

    @app.get("/api/browse")
    def api_browse(sort: str = "newest", family: str | None = None, ext: str | None = None,
                   offset: int = Query(0, ge=0), limit: int = Query(60, ge=1, le=200)):
        res = browse(db, sort=sort, family=family or None, ext=ext or None, offset=offset, limit=limit)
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
        return f

    @app.get("/api/files/{fid}/download")
    def api_download(fid: int):
        r = db.one("SELECT path, name FROM files WHERE id=?", (fid,))
        if not r or not os.path.isfile(r["path"]):
            raise HTTPException(404, "File not found on disk")
        return FileResponse(r["path"], filename=r["name"], media_type="application/octet-stream")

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
                "scans": scans, "now": time.time()}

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
        return {**s, "path_maps": [{"pc": m.pc, "server": m.server} for m in cfg.path_maps],
                "defaults": DEFAULT_SETTINGS,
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
        return db.set_settings(upd)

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
