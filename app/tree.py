"""Folder view of the catalog: the folders that hold cataloged files, and the files in each.

Built from the catalog (not the disk), so it shows only folders that hold model files, and works while a share
is offline.
"""
from __future__ import annotations

import os

from .db import Database
from .search import MODEL_SQL, file_dict


def _rel(root: str, path: str) -> str | None:
    root = root.rstrip("/") or "/"
    if path == root:
        return ""
    if path.startswith(root.rstrip("/") + "/"):
        return path[len(root.rstrip("/")) + 1:]
    return None


def folder(db: Database, path: str = "") -> dict:
    """path = server path of a folder ('' = the top: every scan folder)."""
    show_other = bool(db.get_settings().get("show_other_files"))
    ext_sql = "" if show_other else f"AND {MODEL_SQL}"
    counts = db.query(f"SELECT root, folder, count(*) AS n, max(mtime) AS newest FROM files WHERE status='ok' {ext_sql} "
                      "GROUP BY root, folder")
    roots = sorted({r["root"] for r in counts} | set(db.get_settings().get("scan_roots") or []))

    def tally(root: str, rel: str) -> tuple[int, dict[str, int]]:
        """files under root/rel (all depths) and file counts per direct child folder."""
        total, children = 0, {}
        pre = rel + "/" if rel else ""
        for r in counts:
            if r["root"] != root:
                continue
            f = r["folder"]
            if rel and f != rel and not f.startswith(pre):
                continue
            total += r["n"]
            rest = f[len(pre):] if rel else f
            if rest and (not rel or f != rel):
                children[rest.split("/", 1)[0]] = children.get(rest.split("/", 1)[0], 0) + r["n"]
        return total, children

    def newest(root: str, rel: str) -> float | None:
        """date of the newest file under root/rel (all depths)"""
        return max((r["newest"] for r in counts if r["root"] == root and
                    (not rel or r["folder"] == rel or r["folder"].startswith(rel + "/"))), default=None)

    if not path:
        folders = []
        for root in roots:
            n, kids = tally(root, "")
            folders.append({"name": os.path.basename(root.rstrip("/")) or root, "path": root,
                            "files": n, "folders": len(kids), "newest": newest(root, "")})
        return {"path": "", "crumbs": [], "folders": folders, "files": []}

    root = next((r for r in sorted(roots, key=len, reverse=True) if _rel(r, path) is not None), None)
    if root is None:
        raise KeyError(path)
    rel = _rel(root, path)
    total, kids = tally(root, rel)
    sub = []
    for name in sorted(kids, key=str.lower):
        child_rel = f"{rel}/{name}" if rel else name
        _, grand = tally(root, child_rel)
        sub.append({"name": name, "path": f"{root.rstrip('/')}/{child_rel}", "files": kids[name],
                    "folders": len(grand), "newest": newest(root, child_rel)})
    rows = db.query(f"SELECT * FROM files WHERE status='ok' AND root=? AND folder=? {ext_sql} ORDER BY name COLLATE NOCASE",
                    (root, rel))
    # breadcrumbs: the scan folder, then each folder below it
    crumbs = [{"name": os.path.basename(root.rstrip("/")) or root, "path": root}]
    acc = ""
    for part in [p for p in rel.split("/") if p]:
        acc = f"{acc}/{part}" if acc else part
        crumbs.append({"name": part, "path": f"{root.rstrip('/')}/{acc}"})
    return {"path": path, "root": root, "crumbs": crumbs, "folders": sub, "files": [file_dict(r) for r in rows],
            "total": total}
