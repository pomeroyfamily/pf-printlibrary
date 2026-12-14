"""3D viewer meshes: 3MF scenes (plates, placement, filaments, paint-on colours), STL, the endpoint."""
from __future__ import annotations

import gzip
import json
import struct
import zipfile

import numpy as np

from app import mesh3d
from tests.conftest import make_stl, scan


def cube(size=10.0):
    v = [(x, y, z) for x in (0, size) for y in (0, size) for z in (0, size)]
    f = [(0, 2, 1), (1, 2, 3), (4, 5, 6), (5, 7, 6), (0, 1, 4), (1, 5, 4),
         (2, 6, 3), (3, 6, 7), (0, 4, 2), (2, 4, 6), (1, 3, 5), (3, 7, 5)]
    return v, f


def mesh_xml(oid, size, paint=None):
    v, f = cube(size)
    vs = "".join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in v)
    ts = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"' + (f' paint_color="{paint}"' if paint and i < 2 else "") + "/>"
                 for i, (a, b, c) in enumerate(f))
    return f'<object id="{oid}" type="model"><mesh><vertices>{vs}</vertices><triangles>{ts}</triangles></mesh></object>'


def make_scene_3mf(path):
    """Bambu-style: mesh objects 1 and 3 wrapped by component objects 2 and 4; object 2 on plate 1, 4 on plate 2."""
    model = ('<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" '
             'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources>'
             + mesh_xml(1, 10, paint="8")
             + '<object id="2" type="model"><components><component objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 0"/></components></object>'
             + mesh_xml(3, 20)
             + '<object id="4" type="model"><components><component objectid="3" transform="2 0 0 0 2 0 0 0 2 0 0 0"/></components></object>'
             + '</resources><build><item objectid="2" transform="1 0 0 0 1 0 0 0 1 100 100 0"/>'
             + '<item objectid="4" transform="1 0 0 0 1 0 0 0 1 400 100 0"/></build></model>')
    settings = ('<config><object id="2"><metadata key="name" value="Small Cube"/><metadata key="extruder" value="1"/>'
                '<part id="1" subtype="normal_part"><metadata key="name" value="Small Cube"/></part></object>'
                '<object id="4"><metadata key="name" value="Big Cube"/><metadata key="extruder" value="3"/></object>'
                '<plate><metadata key="plater_id" value="1"/><model_instance><metadata key="object_id" value="2"/></model_instance></plate>'
                '<plate><metadata key="plater_id" value="2"/><metadata key="plater_name" value="Big one"/>'
                '<model_instance><metadata key="object_id" value="4"/></model_instance></plate></config>')
    slice_info = ('<config><plate><metadata key="index" value="1"/><metadata key="prediction" value="3720"/>'
                  '<metadata key="weight" value="12.5"/></plate></config>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("3D/3dmodel.model", model)
        z.writestr("Metadata/model_settings.config", settings)
        z.writestr("Metadata/slice_info.config", slice_info)
        z.writestr("Metadata/project_settings.config", json.dumps({"filament_colour": ["#FF0000", "#00FF00", "#0000FF"]}))


def decode(data: bytes):
    assert data[:4] == b"PLM2"
    n = struct.unpack("<I", data[4:8])[0]
    h = json.loads(data[8:8 + n])
    off = 8 + n + h["verts"] * 6
    idx = np.frombuffer(data[off:], dtype="<u4")
    assert idx.size == h["tris"] * 3 and idx.max() < h["verts"]
    return h


def test_paint_state():
    assert mesh3d.paint_state(b"") == 0
    assert mesh3d.paint_state(b"4") == 1 and mesh3d.paint_state(b"8") == 2
    assert mesh3d.paint_state(b"0C") == 3 and mesh3d.paint_state(b"1C") == 4
    assert mesh3d.paint_state(b"843") == 1      # read from the end: split node (3), pieces painted 1 and 2
    assert mesh3d.paint_state(b"88403") == 2    # pieces: unpainted, 1, 2, 2 -> the most common painted one
    assert mesh3d.paint_state(b"0003") == 0


def test_3mf_plates_colours_and_sizes(tmp_path):
    p = tmp_path / "scene.3mf"
    make_scene_3mf(p)
    out = mesh3d.build_payloads(str(p), "3mf")
    assert set(out) == {1, 2}
    h1, h2 = decode(out[1]), decode(out[2])
    assert h1["plates"] == [{"n": 1, "name": ""}, {"n": 2, "name": "Big one"}]
    assert h1["size"] == [10.0, 10.0, 10.0] and h1["volume_cm3"] == 1.0
    assert h1["verts"] == 8                      # a cube's corners are shared
    assert h1["objects"] == ["Small Cube"] and h1["sliced"] == {"weight_g": 12.5, "time_s": 3720}
    # object filament 1 (red) + 2 painted triangles in filament 2 (green)
    assert {(g["color"], g["count"]) for g in h1["groups"]} == {("#FF0000", 10), ("#00FF00", 2)}
    assert h1["painted"]
    # plate 2: 20 mm cube scaled x2 by its component = 40 mm, filament 3
    assert h2["size"] == [40.0, 40.0, 40.0] and h2["volume_cm3"] == 64.0
    assert h2["groups"] == [{"start": 0, "count": 12, "color": "#0000FF", "filament": 3}]
    assert h2["sliced"] is None
    assert round(h2["solid_pla_g"]) == round(64 * mesh3d.PLA_DENSITY)


def test_simplify_keeps_shape():
    rng = np.random.default_rng(1)
    centers = rng.random((50_000, 1, 3)) * 100       # small triangles, like a real dense mesh
    tris = (centers + rng.random((50_000, 3, 3)) * 0.6).astype(np.float32)
    out, ext = mesh3d.simplify(tris, np.zeros(len(tris), dtype=np.int64), target=10_000)
    assert len(out) <= 10_500 and len(out) == len(ext)
    assert out.min() >= -1 and out.max() <= 101
    big = (np.random.default_rng(2).random((30_000, 3, 3)) * 100).astype(np.float32)   # huge random triangles
    out2, _ = mesh3d._cluster(big, np.zeros(len(big), dtype=np.int64), 5_000)
    assert len(out2) <= 5_250 and out2.max() <= 100.01


def test_mesh_endpoint(client, library, tmp_path):
    make_scene_3mf(library / "3DPrint" / "Dump" / "Cubes.3mf")
    make_stl(library / "3DPrint" / "Dump" / "Tetra.stl", 10)
    scan(client, [str(library)])
    rows = client.get("/api/search", params={"q": "cubes"}).json()["groups"][0]["files"]
    fid = next(f["id"] for f in rows if f["ext"] == "3mf")
    r = client.get(f"/api/files/{fid}/mesh")
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    h = decode(r.content)               # the test client un-gzips like a browser
    assert h["plate"] == 1
    assert decode(client.get(f"/api/files/{fid}/mesh", params={"plate": 2}).content)["plate"] == 2
    assert client.get(f"/api/files/{fid}/mesh", params={"plate": 7}).status_code == 422
    sid = client.get("/api/search", params={"q": "tetra"}).json()["groups"][0]["files"][0]["id"]
    hs = decode(client.get(f"/api/files/{sid}/mesh").content)
    assert hs["tris"] == 4 and hs["plates"] == []
    pdf = library / "3DPrint" / "Dump" / "readme.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    client.put("/api/settings", json={"show_other_files": True})
    scan(client, [str(library)])
    pid = next(f["id"] for g in client.get("/api/search", params={"q": "readme"}).json()["groups"] for f in g["files"])
    assert client.get(f"/api/files/{pid}/mesh").status_code == 400
