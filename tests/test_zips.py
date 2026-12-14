"""Inside ZIP files: listing, pictures, search, 3D for members, zipped copies."""
from __future__ import annotations

import io
import zipfile

from PIL import Image

from tests.conftest import make_stl, scan
from tests.test_mesh3d import decode, make_scene_3mf


def state_of(client):
    return client.app.state if hasattr(client.app, "state") else client.app.app.state


def build_zip(path, library, tmp_path):
    scene = tmp_path / "scene.3mf"
    make_scene_3mf(scene)
    loose = library / "3DPrint" / "Dump" / "Dice_Tower_Castle.stl"     # the same STL also sits unpacked
    pic = io.BytesIO()
    Image.new("RGB", (640, 480), (30, 120, 200)).save(pic, "JPEG")
    with zipfile.ZipFile(path, "w") as z:
        z.write(scene, "Wyvern/Wyvern_Bambu.3mf")
        z.write(loose, "Wyvern/stl/Dice_Tower_Castle.stl")
        z.writestr("Wyvern/render.jpg", pic.getvalue())
        z.writestr("Wyvern/readme.txt", "Wyvern by Some Designer. Supports needed under the wings.")
        z.writestr("__MACOSX/Wyvern/._render.jpg", b"junk")
        z.writestr("Wyvern/", b"")


def run_zips(client):
    st = state_of(client)
    import time
    for _ in range(200):          # the indexer starts after the scan
        if st.zipper.progress.get("running") or st.zipper.todo() == []:
            break
        time.sleep(0.05)
    st.zipper.start()
    st.zipper.wait(120)


def test_zip_listing_pictures_search_and_members(client, library, tmp_path):
    zp = library / "3DPrint" / "Patreon" / "Wyvern_pack.zip"
    build_zip(zp, library, tmp_path)
    scan(client, [str(library)])
    run_zips(client)

    # found by a name inside the ZIP, shown as a model with a picture (the 3MF's plate)
    g = client.get("/api/search", params={"q": "wyvern bambu"}).json()["groups"]
    z = next(f for x in g for f in x["files"] if f["ext"] == "zip")
    assert z["members"] == 2 and z["thumb"]
    assert any(f["ext"] == "zip" for x in client.get("/api/browse").json()["groups"] for f in x["files"])

    r = client.get(f"/api/files/{z['id']}/zip").json()
    names = [m["name"] for m in r["members"]]
    assert names[:2] == ["Wyvern/Wyvern_Bambu.3mf", "Wyvern/stl/Dice_Tower_Castle.stl"]   # models first
    assert "__MACOSX/Wyvern/._render.jpg" not in names and "Wyvern/" not in names and r["indexed"]

    get = lambda **p: client.get(f"/api/files/{z['id']}/zip/file", params=p)   # noqa: E731
    assert get(name="Wyvern/stl/Dice_Tower_Castle.stl").content == \
        (library / "3DPrint" / "Dump" / "Dice_Tower_Castle.stl").read_bytes()
    d = get(name="Wyvern/stl/Dice_Tower_Castle.stl", view="download")
    assert d.headers["content-disposition"].startswith("attachment")
    t = get(name="Wyvern/render.jpg", view="thumb")
    assert t.status_code == 200 and t.headers["content-type"] == "image/webp"
    assert "wings" in get(name="Wyvern/readme.txt", view="text").json()["text"]
    assert get(name="../../etc/passwd").status_code == 404
    assert get(name="__MACOSX/Wyvern/._render.jpg").status_code == 404

    m = client.get(f"/api/files/{z['id']}/zip/mesh", params={"name": "Wyvern/Wyvern_Bambu.3mf", "plate": 2})
    assert m.status_code == 200 and decode(m.content)["plate"] == 2
    assert decode(client.get(f"/api/files/{z['id']}/zip/mesh", params={"name": "Wyvern/stl/Dice_Tower_Castle.stl"}).content)["tris"] == 4
    assert not list((state_of(client).cfg.data_dir / "tmp").glob("*"))     # temp copies cleaned up

    # zipped copy in duplicate review
    res = client.get("/api/duplicates").json()
    zg = [g for g in res["groups"] if g["reason"] == "zipped"]
    assert zg and zg[0]["label"] == "Zipped copy" and zg[0]["zip"] == z["id"]
    keep = res["files"][str(zg[0]["keep"])]
    assert keep["name"] == "Dice_Tower_Castle.stl" and keep["ext"] == "stl"

    # a rescan keeps the ZIP's picture and words
    scan(client, [str(library)])
    assert client.get("/api/search", params={"q": "wyvern bambu"}).json()["groups"]


def test_unpacked_zip(client, library, tmp_path):
    d = library / "3DPrint" / "Gears"
    make_stl(d / "Gear_A.stl", 11)
    make_stl(d / "Gear_B.stl", 12)
    zp = library / "3DPrint" / "Downloads" / "Gears.zip"
    zp.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zp, "w") as z:
        z.write(d / "Gear_A.stl", "Gear_A.stl")
        z.write(d / "Gear_B.stl", "Gear_B.stl")
    scan(client, [str(library)])
    run_zips(client)
    res = client.get("/api/duplicates").json()
    g = next(g for g in res["groups"] if g["reason"] == "zipped")
    assert g["label"] == "Unpacked ZIP" and g["freeable"] == zp.stat().st_size
    assert res["files"][str(g["files"][-1])]["ext"] == "zip"
