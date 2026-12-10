"""The Windows helper: lets the web page open a file in a slicer, or open its folder in Explorer.

A browser can't start programs, so the page links to printlibrary://open?... and Windows hands that link to a
small PowerShell script installed once per PC. The script only:
  * opens model files (.3mf .stl .obj .step .stp) that are inside the folders listed at install time,
  * with a slicer from its own list (never a program named in the link),
  * or opens Explorer with the file selected.
Any other link is ignored, so a web page can't use it to run something.
"""
from __future__ import annotations

import json
from pathlib import Path

TEMPLATE = (Path(__file__).parent / "helper_template.ps1").read_text(encoding="utf-8")


def install_script(allowed_roots: list[str]) -> str:
    roots = json.dumps([r for r in allowed_roots if r])
    # PowerShell single-quoted string: double any single quote
    return TEMPLATE.replace("__ALLOWED_ROOTS_JSON__", roots.replace("'", "''"))
