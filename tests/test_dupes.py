"""Duplicate review."""
from __future__ import annotations

import shutil
import struct

import numpy as np

from app import dupes
from tests.conftest import scan


def box_tris(sx=10.0, sy=20.0, sz=5.0):
    v = np.array([(x, y, z) for x in (0, sx) for y in (0, sy) for z in (0, sz)], dtype=np.float64)
    f = [(0, 2, 1), (1, 2, 3), (4, 5, 6), (5, 7, 6), (0, 1, 4), (1, 5, 4),
         (2, 6, 3), (3, 6, 7), (0, 4, 2), (2, 4, 6), (1, 3, 5), (3, 7, 5)]
    return v[np.array(f)]


def write_binary(path, tris, header=b"binary"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(header.ljust(80, b" "))
        fh.write(struct.pack("<I", len(tris)))
        for t in tris:
            fh.write(struct.pack("<3f", 0, 0, 0))
            for p in t:
                fh.write(struct.pack("<3f", *p))
            fh.write(b"\0\0")


def write_ascii(path, tris):
    lines = ["solid x"]
    for t in tris:
        lines += ["facet normal 0 0 0", "outer loop", *[f"vertex {p[0]} {p[1]} {p[2]}" for p in t], "endloop", "endfacet"]
    path.write_text("\n".join(lines + ["endsolid x"]))


def rotate_z90(tris):
    r = np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]], dtype=np.float64)
    return tris @ r.T + np.array([100, 0, 0])


def test_fingerprint_invariants():
    a = dupes.fingerprint(box_tris())
    b = dupes.fingerprint(rotate_z90(box_tris()))
    c = dupes.fingerprint(box_tris(20, 40, 10))
    assert a["tris"] == 12 and abs(a["volume"] - 1000) < 1e-6 and abs(a["area"] - 700) < 1e-6
    assert abs(a["volume"] - b["volume"]) < 1e-6 and abs(a["area"] - b["area"]) < 1e-6   # turned + moved
    assert abs(a["ratio"] - c["ratio"]) < 1e-6 and c["volume"] == 8 * a["volume"]         # scaled x2


def test_duplicate_groups(client, library):
    d = library / "3DPrint" / "Boxes"
    write_binary(d / "Box.stl", box_tris())
    write_ascii(d / "Box_ascii_export.stl", box_tris())                 # same mesh, different bytes
    write_binary(d / "Box_turned.stl", rotate_z90(box_tris()), b"x")    # same mesh, turned
    write_binary(d / "Box_200pct.stl", box_tris(20, 40, 10))            # scaled copy
    a = library / "3DPrint" / "Set A"
    write_binary(a / "Gear.stl", box_tris(3, 3, 3))
    write_binary(a / "Wheel.stl", box_tris(4, 4, 2))
    shutil.copytree(a, library / "3DPrint" / "Downloads" / "Set A copy")   # same folder contents
    scan(client, [str(library)])
    state = client.app.state if hasattr(client.app, "state") else client.app.app.state
    res = client.get("/api/duplicates").json()
    files = res["files"]
    name = lambda i: files[str(i)]["name"]
    by_reason = {}
    for g in res["groups"]:
        by_reason.setdefault(g["reason"], []).append(g)

    # same bytes: the dragon download copy; keep suggestion avoids "(1)"
    dragon = next(g for g in by_reason["bytes"] if any("dragon" in name(i) for i in g["files"]))
    assert name(dragon["keep"]) == "dragon.3mf" and dragon["freeable"] > 0
    # the Downloads copy of Set A is one folder group, not a "same file" group per file
    assert not any(any(name(i) == "Gear.stl" for i in g["files"]) for g in by_reason["bytes"])
    # same mesh: binary, ASCII and turned box
    mesh = next(g for g in by_reason["mesh"] if any(name(i) == "Box.stl" for i in g["files"]))
    assert {name(i) for i in mesh["files"]} == {"Box.stl", "Box_ascii_export.stl", "Box_turned.stl"}
    # scaled copy
    sc = next(g for g in by_reason["scaled"] if any(name(i) == "Box_200pct.stl" for i in g["files"]))
    big = next(i for i in sc["files"] if name(i) == "Box_200pct.stl")
    assert sc["scales"][str(big)] == 100 and sorted(sc["scales"].values()) == [50, 100]   # one per size
    assert sc["freeable"] == 0
    # same folder
    fg = next(g for g in res["folders"] if any(x["folder"].endswith("Set A") for x in g["folders"]))
    assert fg["label"] == "Same folder" and fg["folders"][0]["folder"] == "3DPrint/Set A" and fg["folders"][0]["files"] == 2
    # a partial copy: one file of Set B copied next to it
    b = library / "3DPrint" / "Set B"
    write_binary(b / "Nut.stl", box_tris(1, 1, 1)); write_binary(b / "Bolt.stl", box_tris(1, 1, 6))
    write_binary(b / "Washer.stl", box_tris(2, 2, 0.5))
    part = library / "3DPrint" / "Dump" / "B bits"
    part.mkdir(parents=True)
    shutil.copy(b / "Nut.stl", part); shutil.copy(b / "Bolt.stl", part)
    scan(client, [str(library)])
    res = client.get("/api/duplicates").json()
    fc = next(g for g in res["folders"] if g["label"] == "Folder copy")
    assert fc["folders"][0]["folder"] == "3DPrint/Set B" and fc["folders"][1]["folder"] == "3DPrint/Dump/B bits"
    files = res["files"]

    # moved: delete one copy -> missing entry whose copy still exists
    (library / "3DPrint" / "Downloads" / "Set A copy" / "Wheel.stl").unlink()
    scan(client, [str(library)])
    res = client.get("/api/duplicates").json()
    mv = [m for m in res["moved"] if res["files"][str(m["missing"])]["name"] == "Wheel.stl"]
    assert mv and res["files"][str(mv[0]["now"])]["status"] == "ok"
    assert res["totals"]["groups"] >= 4


def test_backfill_fingerprints_old_files(client, library):
    d = library / "3DPrint" / "Boxes"
    write_binary(d / "Box.stl", box_tris())
    write_ascii(d / "Box_ascii_export.stl", box_tris())
    scan(client, [str(library)])
    state = client.app.state if hasattr(client.app, "state") else client.app.app.state
    state.db.execute("DELETE FROM geom")             # as if scanned by an older version
    fp = dupes.Fingerprinter(state.db)
    fp.start(); fp.wait(60)
    assert fp.progress["done"] == fp.progress["total"] > 0
    assert any(g["reason"] == "mesh" for g in client.get("/api/duplicates").json()["groups"])
