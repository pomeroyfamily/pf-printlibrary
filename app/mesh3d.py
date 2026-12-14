"""Meshes for the in-browser 3D viewer.

The browser gets one compact binary per file + plate ("PLM1"):

    b"PLM2" | uint32 header length | header JSON | uint16 corners (3 each, quantized to the bounding box)
            | uint32 triangle corner indices (3 per triangle)

Corners are shared (so the viewer can shade smoothly) and triangles are sorted by colour, so the viewer draws one
group per filament.
3MF projects keep their plates, object placement, per-object filament and Bambu/Orca paint-on colours (a painted
triangle that the slicer subdivided is drawn in the colour of its first painted piece: close enough at this
triangle density). Results are cached on disk next to the thumbnails; the model files are only read.
"""
from __future__ import annotations

import gzip
import os
import json
import re
import struct
import threading
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .render import read_obj, read_stl

VERSION = 3
MAGIC = b"PLM2"
PLA_DENSITY = 1.24               # g/cm³, for the "if solid" weight
BASE_COLOR = "#96A6B8"           # unpainted grey, same as the thumbnails
MAX_3MF_MODEL_BYTES = 1500 * 1024 * 1024
VIEWABLE = ("stl", "obj", "3mf")
MAX_VIEW_TRIS = int(__import__("os").environ.get("PL_VIEW_TRIS", "1200000"))   # denser plates are simplified for the browser
_build_lock = threading.Lock()   # one big parse at a time

_OBJ_START = re.compile(rb'<object\s[^>]*\bid="(\d+)"[^>]*>')
_COMPONENT = re.compile(rb'<component\s([^>]*)/?>')
_ITEM = re.compile(rb'<item\s([^>]*)/?>')
_ATTR = re.compile(rb'([\w:]+)="([^"]*)"')
_TRI = re.compile(rb'<triangle\s+v1="(\d+)"\s+v2="(\d+)"\s+v3="(\d+)"(?:[^>]*?\spaint_color="([0-9A-Fa-f]*)")?')


@dataclass
class Shape:
    tris: np.ndarray                 # (n, 3, 3) float32, already placed
    extruder: np.ndarray             # (n,) int, 1-based filament per triangle
    name: str = ""


@dataclass
class Scene:
    shapes: list[Shape] = field(default_factory=list)
    plates: list[dict] = field(default_factory=list)      # [{n, name, objects: [build object ids]}]
    colors: list[str] = field(default_factory=list)       # filament colours, 1-based by index+1
    sliced: dict[int, dict] = field(default_factory=dict)  # plate -> {weight_g, time_s}


# ------------------------------------------------------------------ 3MF
def _attrs(b: bytes) -> dict[str, str]:
    return {k.decode(): v.decode("utf-8", "replace") for k, v in _ATTR.findall(b)}


def _matrix(s: str | None) -> np.ndarray:
    """3MF transform 'm00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32' -> 4x3 (row-vector convention)."""
    if not s:
        return np.vstack([np.eye(3), np.zeros(3)])
    v = np.array([float(x) for x in s.split()], dtype=np.float64)
    if v.size != 12:
        return np.vstack([np.eye(3), np.zeros(3)])
    return v.reshape(4, 3)


def _compose(inner: np.ndarray, outer: np.ndarray) -> np.ndarray:
    """Apply inner first, then outer."""
    lin = inner[:3] @ outer[:3]
    t = inner[3] @ outer[:3] + outer[3]
    return np.vstack([lin, t])


def paint_state(code: bytes) -> int:
    """Colour of a Bambu/Prusa TriangleSelector string (read from the end), 0 = not painted.

    A subdivided triangle has several painted pieces; it gets the most common painted state among them
    (pieces left unpainted only win if nothing is painted)."""
    s = code.decode("ascii", "ignore")
    counts: dict[int, int] = {}
    i = len(s) - 1
    while i >= 0:
        n = int(s[i], 16)
        if n & 0b11:                 # split node: its children follow
            i -= 1
            continue
        if n == 0b1100:              # state >= 3: the next nibble holds state - 3
            st = 3 + (int(s[i - 1], 16) if i >= 1 else 0)
            i -= 2
        else:
            st = n >> 2
            i -= 1
        counts[st] = counts.get(st, 0) + 1
    painted = {k: v for k, v in counts.items() if k}
    if painted:
        return max(painted, key=lambda k: (painted[k], -k))
    return 0


def _mesh(seg: bytes) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """(vertices (v,3), triangles (t,3), paint state (t,)) from one <object> element's bytes."""
    a, b = seg.find(b"<vertices>"), seg.find(b"</vertices>")
    if a < 0 or b < 0:
        return None
    vs = seg[a + 10:b]
    n_v = vs.count(b"<vertex")
    flat = (vs.replace(b"<vertex", b" ").replace(b"/>", b" ").replace(b'"', b" ")
            .replace(b"x=", b" ").replace(b"y=", b" ").replace(b"z=", b" "))
    v = np.array(flat.split(), dtype=np.float64)
    if v.size != n_v * 3:            # unusual attribute order or extras: slow, careful path
        v = np.array([[float(d["x"]), float(d["y"]), float(d["z"])]
                      for d in (_attrs(m) for m in re.findall(rb"<vertex\s([^>]*)/?>", vs))], dtype=np.float64)
    v = v.reshape(-1, 3)
    found = _TRI.findall(seg, b)
    if not found:
        return None
    arr = np.array(found)
    tris = arr[:, :3].astype(np.int64)
    paint = arr[:, 3]
    uniq, inv = np.unique(paint, return_inverse=True)
    states = np.array([paint_state(u) if u else 0 for u in uniq], dtype=np.int64)[inv]
    return v, tris, states


def _zip_model(z: zipfile.ZipFile, name: str) -> bytes:
    info = z.getinfo(name)
    if info.file_size > MAX_3MF_MODEL_BYTES:
        raise ValueError("3MF model is too large to view")
    return z.read(name)


def read_3mf_scene(path: str) -> Scene:
    sc = Scene()
    with zipfile.ZipFile(path) as z:
        lower = {n.lower(): n for n in z.namelist()}
        main = lower.get("3d/3dmodel.model")
        if not main:
            raise ValueError("no 3D model inside this 3MF")

        ps = lower.get("metadata/project_settings.config")
        if ps:
            try:
                cols = json.loads(z.read(ps)).get("filament_colour") or []
                sc.colors = [c[:7] for c in cols if isinstance(c, str) and c.startswith("#")]
            except ValueError:
                pass

        # object id -> filament, part (component object) id -> filament; plates
        obj_ext: dict[str, int] = {}
        part_ext: dict[str, int] = {}
        names: dict[str, str] = {}
        ms = lower.get("metadata/model_settings.config")
        if ms:
            text = z.read(ms)
            for om in re.finditer(rb'<object id="(\d+)">(.*?)</object>', text, re.S):
                oid, body = om.group(1).decode(), om.group(2)
                head = body.split(b"<part", 1)[0]
                e = re.search(rb'key="extruder" value="(\d+)"', head)
                if e:
                    obj_ext[oid] = int(e.group(1))
                nm = re.search(rb'key="name" value="([^"]*)"', head)
                if nm:
                    names[oid] = nm.group(1).decode("utf-8", "replace")
                for pm in re.finditer(rb'<part id="(\d+)"[^>]*>(.*?)</part>', body, re.S):
                    pe = re.search(rb'key="extruder" value="(\d+)"', pm.group(2))
                    if pe:
                        part_ext[pm.group(1).decode()] = int(pe.group(1))
            for pm in re.finditer(rb"<plate>(.*?)</plate>", text, re.S):
                body = pm.group(1)
                n = re.search(rb'key="plater_id" value="(\d+)"', body)
                nm = re.search(rb'key="plater_name" value="([^"]*)"', body)
                objs = [x.decode() for x in re.findall(rb'key="object_id" value="(\d+)"', body)]
                if n:
                    sc.plates.append({"n": int(n.group(1)), "name": nm.group(1).decode("utf-8", "replace") if nm else "",
                                      "objects": objs})

        si = lower.get("metadata/slice_info.config")
        if si:
            text = z.read(si)
            for pm in re.finditer(rb"<plate>(.*?)</plate>", text, re.S):
                body = pm.group(1)
                n = re.search(rb'key="index" value="(\d+)"', body)
                w = re.search(rb'key="weight" value="([\d.]+)"', body)
                t = re.search(rb'key="prediction" value="(\d+)"', body)
                if n and (w or t):
                    sc.sliced[int(n.group(1))] = {"weight_g": float(w.group(1)) if w else None,
                                                  "time_s": int(t.group(1)) if t else None}

        # every <object> in every model part file: meshes and component lists
        meshes: dict[tuple[str, str], tuple] = {}
        comps: dict[tuple[str, str], list[tuple[str, str, np.ndarray]]] = {}
        loaded: set[str] = set()
        build: list[tuple[str, np.ndarray]] = []

        def load(part: str) -> None:
            if part in loaded:
                return
            loaded.add(part)
            real = lower.get(part.lstrip("/").lower())
            if not real:
                return
            data = _zip_model(z, real)
            starts = [(m.start(), m.end(), m.group(1).decode()) for m in _OBJ_START.finditer(data)]
            for k, (s, e, oid) in enumerate(starts):
                end = data.find(b"</object>", e)
                nxt = starts[k + 1][0] if k + 1 < len(starts) else len(data)
                seg = data[e:end if 0 <= end < nxt else nxt]
                if b"<mesh" in seg[:200] or b"<vertices>" in seg[:400]:
                    m = _mesh(seg)
                    if m:
                        meshes[(part, oid)] = m
                elif b"<components" in seg[:200]:
                    lst = []
                    for c in _COMPONENT.findall(seg):
                        a = _attrs(c)
                        lst.append((a.get("p:path") or part, a.get("objectid", ""), _matrix(a.get("transform"))))
                    comps[(part, oid)] = lst
            if part == "/" + main or part.lstrip("/").lower() == "3d/3dmodel.model":
                bs = data.rfind(b"<build")
                for it in _ITEM.findall(data, bs if bs >= 0 else 0):
                    a = _attrs(it)
                    build.append((a.get("objectid", ""), _matrix(a.get("transform"))))

        main_path = "/" + main
        load(main_path)
        for lst in list(comps.values()):
            for p, _, _ in lst:
                load(p)

        def flatten(key, mat, ext, depth=0):
            if depth > 8:
                return
            if key in meshes:
                v, t, st = meshes[key]
                pv = v @ mat[:3] + mat[3]
                tri = pv[t].astype(np.float32)
                e = np.where(st > 0, st, ext)
                sc_shapes.append((tri, e))
                return
            for p, cid, cm in comps.get(key, []):
                flatten((p, cid), _compose(cm, mat), part_ext.get(cid, ext), depth + 1)

        for oid, mat in build:
            sc_shapes: list = []
            flatten((main_path, oid), mat, obj_ext.get(oid, 1))
            if sc_shapes:
                sc.shapes.append(Shape(np.concatenate([s[0] for s in sc_shapes]),
                                       np.concatenate([s[1] for s in sc_shapes]), names.get(oid, "")))
                sc.shapes[-1].build_id = oid   # type: ignore[attr-defined]
    if not sc.plates:
        sc.plates = [{"n": 1, "name": "", "objects": [getattr(s, "build_id", "") for s in sc.shapes]}]
    return sc


# ------------------------------------------------------------------ payload
def _volume(tris: np.ndarray) -> float:
    t = tris.astype(np.float64)
    return float(abs(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum()) / 6.0)


def _index(tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Unindexed triangles -> shared corners + faces (corners equal to float32 precision are merged)."""
    flat = np.ascontiguousarray(tris.reshape(-1, 3), dtype=np.float32)
    keys = flat.view(np.dtype((np.void, 12))).ravel()
    _, first, inv = np.unique(keys, return_index=True, return_inverse=True)
    return flat[first], inv.reshape(-1, 3).astype(np.int64)


def simplify(tris: np.ndarray, extr: np.ndarray, target: int = MAX_VIEW_TRIS) -> tuple[np.ndarray, np.ndarray]:
    """Reduce to about `target` triangles for the browser, one filament colour at a time so colour edges stay.

    Uses quadric decimation (fast-simplification) when installed; otherwise a simple grid clustering."""
    if len(tris) <= target:
        return tris, extr
    try:
        import fast_simplification
    except ImportError:
        return _cluster(tris, extr, target)
    keep = target / len(tris)
    out_t, out_e = [], []
    for e in np.unique(extr).tolist():
        sub = tris[extr == e]
        if len(sub) < 2000:
            out_t.append(sub); out_e.append(np.full(len(sub), e, dtype=extr.dtype))
            continue
        pts, faces = _index(sub)
        try:
            p2, f2 = fast_simplification.simplify(pts, faces, target_reduction=1.0 - keep)
            res = np.asarray(p2, dtype=np.float32)[np.asarray(f2)]
        except Exception:
            res, _ = _cluster(sub, np.zeros(len(sub), dtype=np.int64), max(1, int(len(sub) * keep)))
        out_t.append(res.astype(np.float32)); out_e.append(np.full(len(res), e, dtype=extr.dtype))
    return np.concatenate(out_t), np.concatenate(out_e)


def _cluster(tris: np.ndarray, extr: np.ndarray, target: int) -> tuple[np.ndarray, np.ndarray]:
    """Fallback: snap corners to a grid and drop triangles that collapse, until about `target` remain."""
    flat = tris.reshape(-1, 3).astype(np.float64)
    lo = flat.min(axis=0)
    diag = float(np.linalg.norm(flat.max(axis=0) - lo)) or 1.0
    cell = diag / 4000.0
    keep = q = None
    for _ in range(8):
        q = np.floor((flat - lo) / cell).astype(np.int64).reshape(-1, 3, 3)
        a, b, c = q[:, 0], q[:, 1], q[:, 2]
        keep = ~((a == b).all(1) | (b == c).all(1) | (a == c).all(1))
        n = int(keep.sum())
        if n <= target * 1.05:
            break
        cell *= max(1.15, (n / target) ** 0.5)
    hi = flat.max(axis=0)
    pos = np.clip((q[keep] + 0.5) * cell + lo, lo, hi).astype(np.float32)
    ext = extr[keep]
    if len(pos) > target * 1.05:     # big, sparse triangles that won't collapse: keep an even sample
        pick = np.linspace(0, len(pos) - 1, target).astype(np.int64)
        pos, ext = pos[pick], ext[pick]
    return pos, ext


def _payload(tris: np.ndarray, extr: np.ndarray, colors: list[str], extra: dict) -> bytes:
    original = len(tris)
    vol = _volume(tris) / 1000.0      # before simplifying: exact
    tris, extr = simplify(tris, extr)
    order = np.argsort(extr, kind="stable")
    tris, extr = tris[order], extr[order]
    groups = []
    vals, starts, counts = np.unique(extr, return_index=True, return_counts=True)
    for e, s_, c in zip(vals.tolist(), starts.tolist(), counts.tolist()):
        col = colors[e - 1] if 1 <= e <= len(colors) else BASE_COLOR
        groups.append({"start": s_, "count": c, "color": col, "filament": e or None})
    flat = tris.reshape(-1, 3)
    lo, hi = flat.min(axis=0), flat.max(axis=0)
    span = np.where(hi - lo > 0, hi - lo, 1.0)
    q = np.round((flat - lo) / span * 65535).astype(np.uint64)
    key = (q[:, 0] << np.uint64(32)) | (q[:, 1] << np.uint64(16)) | q[:, 2]      # same corner -> same key
    uniq, inv = np.unique(key, return_inverse=True)
    corners = np.stack([(uniq >> np.uint64(32)) & np.uint64(0xFFFF), (uniq >> np.uint64(16)) & np.uint64(0xFFFF),
                        uniq & np.uint64(0xFFFF)], axis=1).astype("<u2")
    index = inv.astype("<u4")
    header = {
        "v": VERSION, "tris": int(len(tris)), "verts": int(len(corners)), "original_tris": int(original),
        "bbox": [lo.tolist(), hi.tolist()],
        "size": (hi - lo).astype(np.float64).round(1).tolist(), "volume_cm3": round(vol, 1),
        "solid_pla_g": round(vol * PLA_DENSITY, 1), "groups": groups, **extra,
    }
    hj = json.dumps(header).encode()
    return MAGIC + struct.pack("<I", len(hj)) + hj + corners.tobytes() + index.tobytes()


def build_payloads(path: str, ext: str) -> dict[int, bytes]:
    """Every plate's payload from one read of the file (key 0 = the only 'plate' of an STL/OBJ)."""
    ext = ext.lower()
    if ext != "3mf":
        tris = np.asarray(read_stl(path) if ext == "stl" else read_obj(path), dtype=np.float32)
        return {0: _payload(tris, np.zeros(len(tris), dtype=np.int64), [],
                            {"plates": [], "plate": None, "sliced": None, "objects": [], "painted": False})}
    sc = read_3mf_scene(path)
    plates = [{"n": p["n"], "name": p["name"]} for p in sc.plates]
    out = {}
    for pl in sc.plates:
        ids = set(pl["objects"])
        shapes = [s for s in sc.shapes if getattr(s, "build_id", "") in ids]
        if not shapes and len(sc.plates) == 1:
            shapes = sc.shapes
        if not shapes:
            continue
        tris = np.concatenate([s.tris for s in shapes])
        extr = np.concatenate([s.extruder for s in shapes])
        out[pl["n"]] = _payload(tris, extr, sc.colors, {
            "plates": plates, "plate": pl["n"], "sliced": sc.sliced.get(pl["n"]),
            "objects": [s.name for s in shapes if s.name], "painted": len(set(extr.tolist())) > 1})
    if not out:
        raise ValueError("nothing to show in this 3MF")
    return out


def build_payload(path: str, ext: str, plate: int | None = None) -> bytes:
    all_ = build_payloads(path, ext)
    return all_.get(plate or 0) or all_[min(all_)]


def prune(cache_dir: Path, limit_mb: int | None = None) -> None:
    """Keep the cache under a size limit (PL_MESH_CACHE_MB, default 4 GB): least recently used go first."""
    import os
    limit = (limit_mb or int(os.environ.get("PL_MESH_CACHE_MB", "4096"))) * 1024 * 1024
    files = [(p.stat(), p) for p in cache_dir.glob("*.plm.gz")]
    total = sum(st.st_size for st, _ in files)
    for st, p in sorted(files, key=lambda x: max(x[0].st_atime, x[0].st_mtime)):
        if total <= limit:
            break
        p.unlink(missing_ok=True)
        total -= st.st_size


def cached(cache_dir: Path, file_hash: str, path, ext: str, plate: int | None) -> Path:
    """Gzipped payload on disk, built on first request (all plates of a file at once)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    name = lambda n: cache_dir / f"{file_hash}-p{n}-v{VERSION}.plm.gz"   # noqa: E731
    want = name(plate or 0)
    if want.exists():
        return want
    first = cache_dir / f"{file_hash}-first-v{VERSION}.txt"   # which plate a request without one gets
    if not plate and first.exists():
        p = name(int(first.read_text() or 0))
        if p.exists():
            return p
    with _build_lock:
        if want.exists():
            return want
        if callable(path):        # a ZIP member: unpacked to a temp file only when it has to be read
            src = path()
            try:
                built = build_payloads(src, ext)
            finally:
                os.unlink(src)
        else:
            built = build_payloads(path, ext)
        for n, data in built.items():
            tmp = name(n).with_suffix(".tmp")
            with gzip.open(tmp, "wb", compresslevel=5) as f:
                f.write(data)
            tmp.replace(name(n))
        first.write_text(str(min(built)))
        prune(cache_dir)
    if want.exists():
        return want
    if not plate:
        return name(min(built))
    raise ValueError(f"there is no plate {plate} in this file")
