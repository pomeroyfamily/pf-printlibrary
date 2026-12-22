"""The new look (design B) is PrintLibrary's only look (0.6.0), like the other PF apps."""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


def test_new_look_always_on_and_loaded_last():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert '<html lang="en" data-look="b">' in html
    assert html.index("static/theme.css") < html.index("static/look-b.css")


def test_look_b_css_is_scoped():
    body = re.sub(r"/\*.*?\*/", "", (STATIC / "look-b.css").read_text(encoding="utf-8"), flags=re.S)
    for sel in (r.strip() for r in re.findall(r"([^{}@]+)\{", body)):
        if sel == "font-face" or sel.startswith(("media ", "from", "to")):
            continue
        assert '[data-look="b"]' in sel, f"unscoped rule in look-b.css: {sel}"


def test_fonts_ship_with_their_license():
    for f in ("inter-latin-wght-normal.woff2", "inter-tight-latin-wght-normal.woff2", "Inter-OFL.txt", "InterTight-OFL.txt"):
        assert (STATIC / "fonts" / f).exists(), f
