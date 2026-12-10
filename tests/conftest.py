"""Synthetic test files shaped like real slicer output (no designers' models in the repo)."""
from __future__ import annotations

import io
import json
import struct
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Config, parse_path_maps
from app.web import create_app


def png(color=(200, 120, 40)) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(b, format="PNG")
    return b.getvalue()


def make_3mf(path: Path, printer_model: str | None, application="BambuStudio-02.05.00.66", plates=1,
             colors=("#5F442C", "#FFFFFF"), source_file: str | None = None, designer_id="84547831",
             process="0.20mm Standard"):
    path.parent.mkdir(parents=True, exist_ok=True)
    model = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        f' <metadata name="Application">{application}</metadata>\n'
        ' <metadata name="Designer"></metadata>\n'
        f' <metadata name="DesignerUserId">{designer_id}</metadata>\n'
        ' <metadata name="Title"></metadata>\n'
        ' <resources><object id="1" type="model"><mesh><vertices>'
        '<vertex x="0" y="0" z="0"/><vertex x="1" y="0" z="0"/><vertex x="0" y="1" z="0"/><vertex x="0" y="0" z="1"/>'
        '</vertices><triangles><triangle v1="0" v2="2" v3="1"/><triangle v1="0" v2="1" v3="3"/>'
        '<triangle v1="0" v2="3" v3="2"/><triangle v1="1" v2="2" v3="3"/></triangles></mesh></object></resources>\n'
        ' <build><item objectid="1"/></build>\n</model>\n'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("3D/3dmodel.model", model)
        if printer_model is not None:
            z.writestr("Metadata/project_settings.config", json.dumps({
                "printer_model": printer_model, "print_settings_id": process,
                "filament_colour": list(colors)}))
        for i in range(1, plates + 1):
            z.writestr(f"Metadata/plate_{i}.png", png((40 * i, 120, 40)))
            z.writestr(f"Metadata/plate_{i}_small.png", png())
        if source_file:
            z.writestr("Metadata/model_settings.config",
                       f'<config><object id="1"><part id="1"><metadata key="source_file" value="{source_file}"/>'
                       f'</part></object></config>')
    return path


def make_stl(path: Path, scale=1.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    tris = [((0, 0, 0), (0, 1, 0), (1, 0, 0)), ((0, 0, 0), (1, 0, 0), (0, 0, 1)),
            ((0, 0, 0), (0, 0, 1), (0, 1, 0)), ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
    with open(path, "wb") as f:
        f.write(b"\0" * 80 + struct.pack("<I", len(tris)))
        for t in tris:
            f.write(struct.pack("<3f", 0, 0, 0))
            for v in t:
                f.write(struct.pack("<3f", *(c * scale for c in v)))
            f.write(b"\0\0")
    return path


@pytest.fixture
def library(tmp_path):
    """A small messy library under tmp/models."""
    m = tmp_path / "models"
    p = m / "3DPrint" / "Patreon" / "Some Designer" / "2026-07"
    make_3mf(p / "Border_Collie_3MF_Pre_Painted_Bambu.3mf", "Bambu Lab H2C")
    make_3mf(p / "Border_Collie_3MF_Pre_Painted_CC.3mf", "Elegoo Centauri Carbon", application="BambuStudio-02.06.00.51")
    make_3mf(p / "Border_Collie_3MF_Pre_Painted_U1.3mf", "Snapmaker U1", application="BambuStudio-2.2.1")
    make_stl(p / "Border_Collie_Body.stl")
    make_stl(p / "Border_Collie_Head_Pointy_Ears.stl", 2)
    d = m / "3DPrint" / "Dump"
    make_3mf(d / "Michael_Myers_3MF_Pre_Painted_U1.3mf", "Snapmaker U1", application="Snapmaker_Orca-2.4.0",
             plates=3, colors=("#804000", "#000000"), source_file="Michael Myers Bambu 3MF Pre Painted.3mf")
    make_stl(d / "Michael_Myers.stl", 3)
    make_stl(d / "something_something_raccoon.stl", 4)
    make_stl(d / "Dice_Tower_Castle.stl", 5)
    make_stl(d / "Display_Tower_Shelf.stl", 6)
    make_3mf(d / "dragon.3mf", "Bambu Lab X1 Carbon")
    (d / "dragon (1).3mf").write_bytes((d / "dragon.3mf").read_bytes())  # exact duplicate download
    make_3mf(d / "dragon_u1.3mf", None)  # no printer inside: family from the name
    (d / "notes.txt").write_text("ignored type")
    return m


@pytest.fixture
def client(tmp_path, library):
    cfg = Config(data_dir=tmp_path / "data", host="127.0.0.1", port=0,
                 path_maps=parse_path_maps(f"Y:\\={library}"))
    app = create_app(cfg)
    with TestClient(app, base_url="http://localhost") as c:
        c.cfg = cfg
        yield c


def scan(client, roots):
    r = client.put("/api/settings", json={"scan_roots": roots})
    assert r.status_code == 200, r.text
    r = client.post("/api/scan")
    assert r.status_code == 200, r.text
    import time
    for _ in range(200):
        s = client.get("/api/status").json()
        if not s["progress"].get("running"):
            return s
        time.sleep(0.05)
    raise AssertionError("scan didn't finish")
