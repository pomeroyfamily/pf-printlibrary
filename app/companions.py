"""Files that come with a model: pictures, PDFs (instructions), readmes and videos in the model's folder.

Read straight from disk when a model is opened (they aren't cataloged). Only files inside the scan folders, with
these extensions, can be listed or served.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

KINDS = {
    "image": {"jpg", "jpeg", "png", "webp", "gif", "bmp"},
    "pdf": {"pdf"},
    "text": {"txt", "md", "markdown", "nfo"},
    "video": {"mp4", "webm", "mov", "m4v"},
}
EXT_KIND = {e: k for k, exts in KINDS.items() for e in exts}
MAX_ITEMS = 60
TEXT_LIMIT = 64 * 1024
WORD = re.compile(r"[a-z]{3,}")
COMMON = {"the", "and", "for", "with", "stl", "3mf", "obj", "file", "files", "model", "models", "print", "printed",
          "bambu", "elegoo", "snapmaker", "prusa", "anycubic", "flashforge", "pre", "painted", "version", "final", "part"}


def kind_of(name: str) -> str | None:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if name.lower().startswith("readme") and ext in ("", "readme"):
        return "text"
    return EXT_KIND.get(ext)


def inside(path: str, roots: list[str]) -> bool:
    real = os.path.realpath(path)
    for r in roots:
        rr = os.path.realpath(r)
        if real == rr or real.startswith(rr.rstrip(os.sep) + os.sep):
            return True
    return False


def words(s: str) -> set[str]:
    return {w for w in WORD.findall(s.lower().replace("_", " ")) if w not in COMMON}


def list_for(folder: str, title: str, crowded: bool) -> list[dict]:
    """Companion files in `folder`. In a crowded folder (several models), only ones whose name shares a word
    with the model's title, plus readmes and PDFs that name no other model."""
    try:
        entries = [e for e in os.scandir(folder) if e.is_file(follow_symlinks=False)]
    except OSError:
        return []
    want = words(title)
    out = []
    for e in entries:
        k = kind_of(e.name)
        if not k:
            continue
        stem = e.name.rsplit(".", 1)[0]
        related = bool(want & words(stem))
        if crowded and not related:
            continue
        st = e.stat()
        out.append({"name": e.name, "kind": k, "size": st.st_size, "path": e.path, "related": related,
                    "mtime": st.st_mtime})
    order = {"image": 0, "pdf": 1, "text": 2, "video": 3}
    out.sort(key=lambda d: (not d["related"], order[d["kind"]], d["name"].lower()))
    return out[:MAX_ITEMS]


def thumb_key(path: str, size: int, mtime: float) -> str:
    return hashlib.blake2b(f"{path}|{size}|{mtime}".encode(), digest_size=16).hexdigest() + "-c512.webp"


def image_thumb(path: str, thumbs_dir: Path) -> Path:
    from PIL import Image, ImageOps
    st = os.stat(path)
    dest = thumbs_dir / thumb_key(path, st.st_size, st.st_mtime)
    if not dest.exists():
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((512, 512))
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGBA")
            tmp = dest.with_name(dest.name + f".{os.getpid()}.tmp")
            im.save(tmp, "WEBP", quality=82)
            tmp.replace(dest)
    return dest


def read_text(path: str) -> str:
    with open(path, "rb") as f:
        raw = f.read(TEXT_LIMIT + 1)
    text = raw[:TEXT_LIMIT].decode("utf-8", "replace")
    return text + ("\n…" if len(raw) > TEXT_LIMIT else "")
