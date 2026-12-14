"""Pictures, PDFs, readmes and videos that sit beside a model."""
from __future__ import annotations

import io

from PIL import Image

from tests.conftest import scan


def png(color=(200, 50, 50)):
    b = io.BytesIO()
    Image.new("RGB", (900, 600), color).save(b, "PNG")
    return b.getvalue()


def file_id(client, q, ext):
    for g in client.get("/api/search", params={"q": q}).json()["groups"]:
        for f in g["files"]:
            if f["ext"] == ext:
                return f["id"]
    raise AssertionError(f"no {ext} for {q}")


def test_companions_in_a_model_folder(client, library):
    folder = library / "3DPrint" / "Patreon" / "Some Designer" / "2026-07"
    (folder / "Border Collie photo.jpg").write_bytes(png())
    (folder / "Instructions.pdf").write_bytes(b"%PDF-1.4 test")
    (folder / "README.md").write_text("# Border collie\nPrint at 0.12 mm.")
    (folder / "assembly.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
    (folder / "page.html").write_text("<script>alert(1)</script>")      # never offered
    scan(client, [str(library)])
    fid = file_id(client, "border collie bambu", "3mf")
    r = client.get(f"/api/files/{fid}/companions").json()
    names = [it["name"] for it in r["items"]]
    assert set(names) == {"Border Collie photo.jpg", "Instructions.pdf", "README.md", "assembly.mp4"}
    assert names[0] == "Border Collie photo.jpg"          # related picture first
    kinds = {it["name"]: it["kind"] for it in r["items"]}
    assert kinds["README.md"] == "text" and kinds["assembly.mp4"] == "video" and kinds["Instructions.pdf"] == "pdf"

    pic = next(it for it in r["items"] if it["kind"] == "image")
    t = client.get("/api/companion", params={"path": pic["path"], "view": "thumb"})
    assert t.status_code == 200 and t.headers["content-type"] == "image/webp"
    assert max(Image.open(io.BytesIO(t.content)).size) == 512
    full = client.get("/api/companion", params={"path": pic["path"]})
    assert full.status_code == 200 and full.headers["content-type"] == "image/jpeg"
    readme = next(it for it in r["items"] if it["kind"] == "text")
    assert "0.12 mm" in client.get("/api/companion", params={"path": readme["path"], "view": "text"}).json()["text"]
    pdf = next(it for it in r["items"] if it["kind"] == "pdf")
    rp = client.get("/api/companion", params={"path": pdf["path"]})
    assert rp.headers["content-type"] == "application/pdf" and rp.headers["content-disposition"].startswith("inline")
    assert "content-security-policy" not in rp.headers or "script" not in rp.headers.get("content-type", "")

    # only listed kinds, only inside the scan folders
    assert client.get("/api/companion", params={"path": str(folder / "page.html")}).status_code == 404
    outside = library.parent / "secret.png"
    outside.write_bytes(png())
    assert client.get("/api/companion", params={"path": str(outside)}).status_code == 404
    assert client.get("/api/companion", params={"path": str(folder / ".." / ".." / ".." / ".." / ".." / "secret.png")}).status_code == 404


def test_crowded_folder_only_shows_related_files(client, library):
    dump = library / "3DPrint" / "Dump"
    (dump / "raccoon_painted.png").write_bytes(png((90, 90, 90)))
    (dump / "dice tower assembly.pdf").write_bytes(b"%PDF-1.4")
    (dump / "random.jpg").write_bytes(png((10, 200, 10)))
    scan(client, [str(library)])
    rac = client.get(f"/api/files/{file_id(client, 'raccoon', 'stl')}/companions").json()["items"]
    assert [it["name"] for it in rac] == ["raccoon_painted.png"]
    dice = client.get(f"/api/files/{file_id(client, 'dice tower', 'stl')}/companions").json()["items"]
    assert [it["name"] for it in dice] == ["dice tower assembly.pdf"]
