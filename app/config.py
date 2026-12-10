"""Settings that come from the environment (the compose file). Everything else lives in the database."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class PathMap:
    """One 'how your computers see it' = 'where this server sees it' pair, e.g. Y:\\ = /models."""

    pc: str          # e.g. "Y:\\" or "Y:\\3DPrint"
    server: str      # e.g. "/models"

    def to_pc(self, server_path: str) -> str | None:
        root = self.server.rstrip("/")
        if server_path != root and not server_path.startswith(root + "/"):
            return None
        rest = server_path[len(root):].lstrip("/")
        pc = self.pc
        if _is_windows(pc):
            pc = pc.rstrip("\\/")
            return pc + ("\\" + rest.replace("/", "\\") if rest else "\\")
        pc = pc.rstrip("/")
        return pc + ("/" + rest if rest else "/")

    def to_server(self, pc_path: str) -> str | None:
        pc = self.pc
        if _is_windows(pc):
            norm = pc_path.replace("/", "\\")
            base = pc.rstrip("\\/")
            if norm.lower() != base.lower() and not norm.lower().startswith(base.lower() + "\\"):
                return None
            rest = norm[len(base):].lstrip("\\").replace("\\", "/")
        else:
            base = pc.rstrip("/")
            if pc_path != base and not pc_path.startswith(base + "/"):
                return None
            rest = pc_path[len(base):].lstrip("/")
        root = self.server.rstrip("/")
        return root + ("/" + rest if rest else "")


def _is_windows(p: str) -> bool:
    return len(p) >= 2 and p[1] == ":" or p.startswith("\\\\")


def parse_path_maps(raw: str | None) -> list[PathMap]:
    """PL_PATHS='Y:\\=/models' or several separated by ';' ('Y:\\=/models;Z:\\=/media')."""
    maps: list[PathMap] = []
    for part in (raw or "").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        # split on the LAST '=' so a PC path can't confuse it; server paths never contain '='
        pc, server = part.rsplit("=", 1)
        pc, server = pc.strip(), server.strip()
        if pc and server.startswith("/"):
            maps.append(PathMap(pc=pc, server=server))
    return maps


@dataclass(frozen=True)
class Config:
    data_dir: Path
    host: str
    port: int
    path_maps: list[PathMap] = field(default_factory=list)
    allowed_hosts: tuple[str, ...] = ()
    scan_workers: int = 2

    @property
    def db_path(self) -> Path:
        return self.data_dir / "printlibrary.db"

    @property
    def thumbs_dir(self) -> Path:
        return self.data_dir / "thumbs"

    def to_pc(self, server_path: str) -> str | None:
        for m in self.path_maps:
            p = m.to_pc(server_path)
            if p is not None:
                return p
        return None

    def to_server(self, pc_path: str) -> str | None:
        for m in self.path_maps:
            p = m.to_server(pc_path)
            if p is not None:
                return p
        return None


def load_config() -> Config:
    return Config(
        data_dir=Path(os.environ.get("PL_DATA", "data")),
        host=os.environ.get("PL_HOST", "0.0.0.0"),
        port=int(os.environ.get("PL_PORT", "8770")),
        path_maps=parse_path_maps(os.environ.get("PL_PATHS", "")),
        allowed_hosts=tuple(h.strip().lower() for h in os.environ.get("PL_ALLOWED_HOSTS", "").split(",") if h.strip()),
        scan_workers=max(1, int(os.environ.get("PL_SCAN_WORKERS", "2"))),
    )
