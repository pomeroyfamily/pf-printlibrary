"""Pictures for STL / OBJ files, which carry none of their own.

A small software renderer (numpy + Pillow, no GPU, no OpenGL): the mesh is turned to a three-quarter view like a
slicer's default camera, shaded with one soft light, and drawn back to front. Big meshes are thinned before
drawing (a picture this size can't show more triangles than it has pixels).
"""
from __future__ import annotations

import io
import struct

import numpy as np
from PIL import Image, ImageDraw

SIZE = 512
SS = 2                      # draw at 2x and shrink: smooth edges
MAX_TRIS = 2_000_000         # more than this is thinned (largest triangles kept)
MAX_BYTES = 600 * 1024 * 1024
BASE = np.array([150, 166, 184], dtype=np.float64)   # neutral blue-grey, like a slicer's unpainted model


# ------------------------------------------------------------------ reading meshes
def read_stl(path: str) -> np.ndarray:
    """(n, 3, 3) float32 triangles from a binary or ASCII STL."""
    with open(path, "rb") as f:
        head = f.read(84)
        if len(head) < 84:
            raise ValueError("file too small to be an STL")
        n = struct.unpack("<I", head[80:84])[0]
        f.seek(0, 2)
        size = f.tell()
        if size > MAX_BYTES:
            raise ValueError("STL too large to draw")
        if 84 + n * 50 == size:  # binary
            f.seek(84)
            dt = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
            return np.fromfile(f, dtype=dt, count=n)["v"]
        f.seek(0)
        text = f.read()
    verts = [list(map(float, line.split()[1:4]))
             for line in text.decode("ascii", "replace").splitlines() if line.strip().startswith("vertex")]
    if len(verts) < 3:
        raise ValueError("no triangles found")
    return np.asarray(verts[: len(verts) // 3 * 3], dtype=np.float32).reshape(-1, 3, 3)


def read_obj(path: str) -> np.ndarray:
    v: list[list[float]] = []
    tris: list[tuple[int, int, int]] = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("v "):
                v.append([float(x) for x in line.split()[1:4]])
            elif line.startswith("f "):
                idx = [int(p.split("/")[0]) for p in line.split()[1:]]
                idx = [i - 1 if i > 0 else len(v) + i for i in idx]
                for k in range(1, len(idx) - 1):          # fan-split polygons
                    tris.append((idx[0], idx[k], idx[k + 1]))
    if not tris:
        raise ValueError("no faces found")
    V = np.asarray(v, dtype=np.float32)
    return V[np.asarray(tris)]


# ------------------------------------------------------------------ drawing
def _view_matrix(azimuth_deg: float = -35.0, elevation_deg: float = 28.0) -> np.ndarray:
    a, e = np.radians(azimuth_deg), np.radians(elevation_deg)
    rz = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
    rx = np.array([[1, 0, 0], [0, np.cos(e), -np.sin(e)], [0, np.sin(e), np.cos(e)]])
    # model Z is up; screen: x right, y up, z towards the viewer
    to_screen = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]])
    return to_screen @ rx @ rz


def render(tris: np.ndarray, size: int = SIZE) -> bytes:
    """Triangles -> PNG bytes (transparent background)."""
    t = tris.astype(np.float64)
    t -= t.reshape(-1, 3).mean(axis=0)
    t = t @ _view_matrix().T                                   # (n, 3, 3) in view space

    e1, e2 = t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]
    nrm = np.cross(e1, e2)
    length = np.linalg.norm(nrm, axis=1)
    ok = length > 0
    t, nrm, length = t[ok], nrm[ok], length[ok]
    nrm /= length[:, None]

    # STL winding is unreliable: shade both sides, don't cull
    light = np.array([-0.35, 0.55, 0.76])
    light /= np.linalg.norm(light)
    lam = np.abs(nrm @ light)
    shade = 0.38 + 0.62 * lam

    if len(t) > MAX_TRIS:                                      # keep the biggest triangles
        keep = np.argpartition(-length, MAX_TRIS)[:MAX_TRIS]
        t, shade = t[keep], shade[keep]

    xy = t[:, :, :2]
    lo, hi = xy.reshape(-1, 2).min(axis=0), xy.reshape(-1, 2).max(axis=0)
    span = float(max(hi - lo)) or 1.0
    px = size * SS
    scale = px * 0.86 / span
    offset = (px - (hi - lo) * scale) / 2
    sx = (xy[:, :, 0] - lo[0]) * scale + offset[0]
    sy = px - ((xy[:, :, 1] - lo[1]) * scale + offset[1])      # screen y grows downward

    order = np.argsort(t[:, :, 2].mean(axis=1))               # far first (painter's algorithm)
    cols = np.clip(BASE[None, :] * shade[:, None], 0, 255).astype(np.uint8)

    img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pts = np.stack([sx, sy], axis=2)
    for i in order:
        c = cols[i]
        p = pts[i]
        draw.polygon([(p[0, 0], p[0, 1]), (p[1, 0], p[1, 1]), (p[2, 0], p[2, 1])],
                     fill=(int(c[0]), int(c[1]), int(c[2]), 255))
    img = img.resize((size, size), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def render_file(path: str) -> bytes:
    p = path.lower()
    tris = read_obj(path) if p.endswith(".obj") else read_stl(path)
    if len(tris) == 0:
        raise ValueError("empty mesh")
    return render(tris)
