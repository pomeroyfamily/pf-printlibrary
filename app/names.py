"""Turn messy file names into something you can group and search on."""
from __future__ import annotations

import re

# bump when normalize_stem() changes: stored names are recomputed at startup
VERSION = 3

# words that say which printer / format / download copy a file is, not what the model is
NOISE = {
    "bambu", "bbl", "bambulab", "h2c", "h2d", "h2s", "x1c", "x1", "p1s", "p1p", "p2s", "a1", "a1mini",
    "cc", "centauri", "carbon", "elegoo", "ecc",
    "u1", "snapmaker",
    "flashforge", "ff", "ad5m", "ad5x",
    "anycubic", "kobra", "k3", "kobra3",
    "3mf", "stl", "obj", "step", "stp",
    "copy",
}
COPY_SUFFIX = re.compile(r"\s*\(\d+\)\s*$")   # "dragon (1)"
HEXID = re.compile(r"^(?=[0-9a-f]*\d)[0-9a-f]{8,}$")  # download ids like "71bea05c" in "71bea05c-Head.stl"
SPLIT = re.compile(r"[^0-9a-z]+")

# Files made for many printers say which one in a part of its own, "Prusa Core One INDX 8T - Fox.3mf" or
# "Fox - Snapmaker U1.3mf". The brand, then only words and numbers a printer's name can have: "Bambu Lab Poop Chute" is a model.
BRANDS = {
    "bambu": "Bambu", "bambulab": "Bambu", "elegoo": "Elegoo", "snapmaker": "Snapmaker", "flashforge": "Flashforge",
    "anycubic": "Anycubic", "prusa": "Prusa", "creality": "Creality", "qidi": "Qidi", "wondermaker": "WonderMaker",
    "sovol": "Sovol", "infimech": "InfiMech", "artillery": "Artillery", "ankermake": "AnkerMake",
}
PRINTER_WORDS = {
    "lab", "carbon", "mini", "max", "pro", "plus", "ultra", "se", "combo", "s", "x", "e", "neo", "lite", "nozzle", "hf",
    "centauri", "neptune", "mars", "saturn", "kobra", "vyper", "adventurer", "creator", "ender", "hi", "cfs", "cr",
    "core", "one", "indx", "mmu", "xl", "mk", "original", "zr", "tx", "ex", "mx", "sidewinder", "genius",
}
PRINTER_NUMBER = re.compile(r"^(?:[a-z]{0,3}\d{1,3}[a-z]{0,3}|(?:mmu|plus|max)\d|mm)$")   # a1, h2d, ad5x, q2c, 8t, plus4
PARTS = re.compile(r"\s+-\s+|_-_")


def printer_part(part: str) -> str | None:
    """The brand, when this part of a file name is only a printer's name."""
    ws = words(part)
    if ws[:2] == ["original", "prusa"]:
        ws = ws[1:]
    if not ws or ws[0] not in BRANDS:
        return None
    return BRANDS[ws[0]] if all(w in PRINTER_WORDS or PRINTER_NUMBER.match(w) for w in ws[1:]) else None


def without_printer(base: str) -> str:
    parts = PARTS.split(base)
    kept = [p for p in parts if not printer_part(p)]
    return " ".join(kept) if words(" ".join(kept)) else base


# a name token that hints at the printer when the file itself doesn't say
FAMILY_HINTS = {
    "bambu": "Bambu", "bbl": "Bambu", "h2c": "Bambu", "h2d": "Bambu", "x1c": "Bambu", "p1s": "Bambu",
    "a1": "Bambu", "p2s": "Bambu",
    "cc": "Elegoo", "centauri": "Elegoo", "elegoo": "Elegoo", "ecc": "Elegoo",
    "u1": "Snapmaker", "snapmaker": "Snapmaker",
    "flashforge": "Flashforge", "ad5m": "Flashforge", "ad5x": "Flashforge",
    "anycubic": "Anycubic", "kobra": "Anycubic", "k3": "Anycubic",
}

MODEL_FAMILIES = [
    ("bambu", "Bambu"), ("elegoo", "Elegoo"), ("snapmaker", "Snapmaker"), ("flashforge", "Flashforge"),
    ("anycubic", "Anycubic"), ("prusa", "Prusa"), ("creality", "Creality"), ("qidi", "Qidi"),
    ("wondermaker", "WonderMaker"),
]


def words(text: str) -> list[str]:
    return [w for w in SPLIT.split(text.lower()) if w]


def search_text(*parts: str | None) -> str:
    """Lower-case, separators to single spaces, so 'Border_Collie-Head' matches 'border collie head'."""
    return " ".join(" ".join(words(p)) for p in parts if p)


def base_name(filename: str) -> str:
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    return COPY_SUFFIX.sub("", stem)


def normalize_stem(filename: str) -> str:
    """'Border_Collie_3MF_Pre_Painted_Bambu.3mf' -> 'border collie pre painted'."""
    ws = [w for w in words(without_printer(base_name(filename))) if w not in NOISE and not HEXID.match(w)]
    if not ws:  # name was nothing but noise; keep it rather than lumping everything together
        ws = words(base_name(filename))
    return " ".join(ws)


def family_from_model(printer_model: str | None) -> str | None:
    if not printer_model:
        return None
    m = printer_model.lower()
    for key, fam in MODEL_FAMILIES:
        if key in m:
            return fam
    return printer_model.split()[0]


def family_from_name(filename: str) -> str | None:
    for part in PARTS.split(base_name(filename)):
        if brand := printer_part(part):
            return brand
    for w in words(base_name(filename)):
        if w in FAMILY_HINTS:
            return FAMILY_HINTS[w]
    return None


def pretty(stem: str) -> str:
    return " ".join(w.capitalize() if not w.isdigit() else w for w in stem.split())
