"""Read what we need from a 3MF without parsing the (often 200+ MB) mesh XML.

Checked against real Bambu Studio / Elegoo (Orca) / Snapmaker Orca files on 2026-12-10:
- Metadata/project_settings.config is JSON with printer_model, print_settings_id, filament_colour.
- 3D/3dmodel.model starts with <metadata name="Application|Designer|DesignerUserId|Title"> before the mesh.
- Metadata/plate_N.png is a 512x512 picture of each plate.
- Metadata/model_settings.config may record source_file (the file an edited 3MF was built from).
The 'Application' value is not reliable (converted files keep the original slicer's name), so the printer
comes from printer_model.
"""
from __future__ import annotations

import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field

HEAD_BYTES = 64 * 1024  # metadata sits at the top of 3dmodel.model; never read the mesh
META_RE = re.compile(rb'<metadata name="([^"]+)">([^<]*)</metadata>')
SOURCE_FILE_RE = re.compile(rb'key="source_file" value="([^"]*)"')
PLATE_RE = re.compile(r"^Metadata/plate_(\d+)\.png$")
# same picture sources as Print Queue: the package thumbnail (MakerWorld: the project photo), Bambu's cover, and
# the photos in Auxiliaries/Model Pictures
REL_THUMB = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"
REL_COVER = "http://schemas.bambulab.com/package/2021/cover-thumbnail-middle"
IMG_EXT = (".png", ".jpg", ".jpeg", ".webp")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_PROJECT_IMAGES = 12


@dataclass
class ThreeMFInfo:
    printer_model: str | None = None
    application: str | None = None
    designer: str | None = None
    designer_id: str | None = None
    title: str | None = None
    process: str | None = None
    colors: list[str] = field(default_factory=list)
    plates: int = 0
    source_files: list[str] = field(default_factory=list)
    thumbnail: bytes | None = None                         # first plate (or the file's only picture)
    plate_images: list[tuple[int, bytes]] = field(default_factory=list)  # (plate number, png) for every plate
    project_images: list[bytes] = field(default_factory=list)           # project photos / cover pictures


def _unescape(b: bytes) -> str:
    s = b.decode("utf-8", "replace")
    return (s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
             .replace("&apos;", "'").replace("&amp;", "&")).strip()


def read_3mf(path_or_file) -> ThreeMFInfo:
    info = ThreeMFInfo()
    with zipfile.ZipFile(path_or_file) as z:
        names = z.namelist()
        lower = {n.lower(): n for n in names}

        # printer / process / colours
        ps = lower.get("metadata/project_settings.config")
        if ps:
            try:
                j = json.loads(z.read(ps).decode("utf-8", "replace"))
                info.printer_model = _first(j.get("printer_model")) or None
                info.process = _first(j.get("print_settings_id")) or None
                cols = j.get("filament_colour") or []
                if isinstance(cols, list):
                    info.colors = [c[:7].upper() for c in cols if isinstance(c, str) and c.startswith("#")]
            except (ValueError, KeyError):
                pass

        # model metadata (top of the main model file only)
        main = lower.get("3d/3dmodel.model")
        if main:
            with z.open(main) as fh:
                head = fh.read(HEAD_BYTES)
            meta = {k.decode(): _unescape(v) for k, v in META_RE.findall(head)}
            info.application = meta.get("Application") or None
            info.designer = meta.get("Designer") or None
            info.designer_id = meta.get("DesignerUserId") or None
            info.title = meta.get("Title") or None

        # where an edited 3MF came from
        ms = lower.get("metadata/model_settings.config")
        if ms:
            seen: list[str] = []
            for m in SOURCE_FILE_RE.findall(z.read(ms)):
                s = _unescape(m)
                if s and s not in seen:
                    seen.append(s)
            info.source_files = seen

        # plates + thumbnail (plate 1 picture, else any thumbnail the file has)
        plates = sorted(int(m.group(1)) for n in names if (m := PLATE_RE.match(n)))
        info.plates = len(plates)
        thumb_name = None
        if plates:
            thumb_name = f"Metadata/plate_{plates[0]}.png"
        else:
            for cand in ("metadata/thumbnail.png", "thumbnails/thumbnail.png"):
                if cand in lower:
                    thumb_name = lower[cand]
                    break
        if thumb_name:
            info.thumbnail = z.read(thumb_name)
        for n in plates:
            info.plate_images.append((n, info.thumbnail if n == plates[0] else z.read(f"Metadata/plate_{n}.png")))
        info.project_images = _project_images(z, set(names))
    return info


def _project_images(z: zipfile.ZipFile, names: set[str]) -> list[bytes]:
    wanted: list[str] = []
    if "_rels/.rels" in names:
        try:
            rels = {r.get("Type"): (r.get("Target") or "").lstrip("/") for r in ET.fromstring(z.read("_rels/.rels"))}
        except (ET.ParseError, KeyError):
            rels = {}
        for t in (REL_THUMB, REL_COVER):
            if rels.get(t):
                wanted.append(rels[t])
    wanted += sorted(n for n in names if n.startswith("Auxiliaries/Model Pictures/"))
    out: list[bytes] = []
    seen: set[str] = set()
    for n in wanted:
        if (n in seen or n not in names or not n.lower().endswith(IMG_EXT) or n.startswith("Metadata/plate_")
                or z.getinfo(n).file_size > MAX_IMAGE_BYTES):
            continue
        seen.add(n)
        out.append(z.read(n))
        if len(out) >= MAX_PROJECT_IMAGES:
            break
    return out


def _first(v):
    if isinstance(v, list):
        return v[0] if v else None
    return v


THUMB_SIZE = 512


def make_thumb(png: bytes, size: int = THUMB_SIZE) -> bytes:
    """Plate picture -> WebP (slicers save 512 px; kept at full size for the big card pictures)."""
    from PIL import Image

    im = Image.open(io.BytesIO(png))
    im.thumbnail((size, size))   # photos (JPEG/WebP) too
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA")
    out = io.BytesIO()
    im.save(out, format="WEBP", quality=82)
    return out.getvalue()
