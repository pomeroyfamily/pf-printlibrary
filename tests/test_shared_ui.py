"""pf-ui.css and pf-ui.js (colors, buttons, fields, popups, messages) (and pf-live.js, speed.py) are files shared by all the apps: this copy must be
PrintFloor's. Changed it here? Change it in pf-printfloor and copy it. Runs where a PrintFloor checkout is next to this repo."""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PF = next((p for p in (Path(os.environ.get("PL_UI_PF") or "/nowhere"), ROOT.parent / "pf-printfloor") if (p / "app/static/pf-ui.css").is_file()), None)


@pytest.mark.skipif(PF is None, reason="no PrintFloor checkout")
@pytest.mark.parametrize("name", ["static/pf-ui.css", "static/pf-ui.js", "speed.py"])
def test_same_as_printfloors(name):
    assert (ROOT / "app" / name).read_text() == (PF / "app" / name).read_text()
