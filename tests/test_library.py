import re
import os
import time

from app import names
from app.config import parse_path_maps
from app.threemf import read_3mf

from .conftest import make_3mf, scan


# ---------- path mapping ----------
def test_path_maps_windows_roundtrip():
    m = parse_path_maps("Y:\\=/models;Z:\\=/media")
    assert m[0].to_pc("/models/3DPrint/Patreon/a b.3mf") == "Y:\\3DPrint\\Patreon\\a b.3mf"
    assert m[0].to_pc("/models") == "Y:\\"
    assert m[0].to_pc("/modelsX/a") is None
    assert m[0].to_server("y:\\3DPrint\\x.stl") == "/models/3DPrint/x.stl"
    assert m[1].to_server("Y:\\x") is None


def test_path_map_subfolder():
    m = parse_path_maps("Y:\\3DPrint=/models")[0]
    assert m.to_pc("/models/Patreon/a.3mf") == "Y:\\3DPrint\\Patreon\\a.3mf"
    assert m.to_server("Y:\\3DPrint\\Patreon") == "/models/Patreon"
    assert m.to_server("Y:\\Other") is None


# ---------- names ----------
def test_normalize_stem_strips_printer_and_copies():
    assert names.normalize_stem("Border_Collie_3MF_Pre_Painted_Bambu.3mf") == "border collie pre painted"
    assert names.normalize_stem("Border_Collie_3MF_Pre_Painted_U1.3mf") == "border collie pre painted"
    assert names.normalize_stem("dragon (1).3mf") == "dragon"
    assert names.normalize_stem("dragon_u1.3mf") == "dragon"
    assert names.normalize_stem("Bambu.3mf") == "bambu"  # all noise: keep it
    assert names.normalize_stem("71bea05c-Border_Collie_Head_Pointy_Ears.stl") == "border collie head pointy ears"
    assert names.normalize_stem("Cafe_Sign.stl") == "cafe sign"  # short hex-looking words stay


def test_one_model_made_for_many_printers():
    """The names in a real folder of files for every printer (2026-12-27): all one model."""
    printers = ["Anycubic Kobra 3", "Anycubic Kobra 3 Max", "Anycubic Kobra S1", "Anycubic Kobra S1 Max", "Anycubic Kobra X",
                "Bambu Lab A1", "Bambu Lab A1 mini", "Bambu Lab H2C", "Bambu Lab H2D", "Bambu Lab H2D Pro", "Bambu Lab H2S", "Bambu Lab H3C",
                "Bambu Lab P1S", "Bambu Lab P2S", "Bambu Lab X1 Carbon", "Bambu Lab X2D", "Creality Hi", "Creality K1C CFS", "Creality K2 Plus",
                "Creality K2 Pro", "Creality K2 SE", "Elegoo Centauri Carbon", "Flashforge AD5X", "Flashforge Creator 5", "Flashforge Creator 5 Pro",
                "Prusa Core One INDX 4T", "Prusa Core One INDX 8T", "Prusa MMU3", "Prusa XL", "QIDI Max4", "QIDI Plus4", "QIDI Q2", "Qidi Q2C",
                "Qidi X-Max 4", "Snapmaker U1", "WonderMaker ZR Ultra S"]
    title = "The GraveClasp Revenants - Unicorn Graveyard"
    for p in printers:
        for name in (f"{p} - {title}.3mf", f"{title} - {p}.3mf"):
            assert names.normalize_stem(name) == "the graveclasp revenants unicorn graveyard", name
            assert names.family_from_name(name).lower() == p.split()[0].lower(), name


def test_a_model_named_after_a_printer_keeps_its_name():
    assert names.normalize_stem("Bambu Lab Poop Chute - v2.3mf") == "lab poop chute v2"
    assert names.normalize_stem("Prusa XL.3mf") == "prusa xl"                       # nothing else to go by
    assert names.normalize_stem("Prusa Keychain - Large.stl") == "prusa keychain large"
    assert names.normalize_stem("Dragon - Max.3mf") != names.normalize_stem("Dragon - Mini.3mf")


def test_new_naming_rules_reach_files_already_in_the_library(tmp_path):
    from app.db import Database
    db = Database(tmp_path / "x.db")
    for i, p in enumerate(("Prusa XL", "Bambu Lab A1 mini")):
        db.execute("INSERT INTO files(path, root, folder, name, ext, size, mtime, stem, status, first_seen, last_seen) "
                   "VALUES(?, '/m', 'fox', ?, '3mf', 1, 1, 'old', 'ok', 1, 1)", (f"/m/fox/{i}", f"{p} - Fox.3mf"))
    assert db.refresh_stems(names.VERSION, names.normalize_stem, names.family_from_name) == 2
    assert [(r["stem"], r["printer_family"]) for r in db.query("SELECT * FROM files ORDER BY id")] == [("fox", "Prusa"), ("fox", "Bambu")]
    assert db.refresh_stems(names.VERSION, names.normalize_stem, names.family_from_name) == 0


def test_families():
    assert names.family_from_model("Bambu Lab X1 Carbon") == "Bambu"
    assert names.family_from_model("Elegoo Centauri Carbon") == "Elegoo"
    assert names.family_from_model("Snapmaker U1") == "Snapmaker"
    assert names.family_from_name("thing_CC.3mf") == "Elegoo"
    assert names.family_from_name("thing.3mf") is None


# ---------- 3MF reading ----------
def test_read_3mf(tmp_path):
    p = make_3mf(tmp_path / "x.3mf", "Snapmaker U1", application="Snapmaker_Orca-2.4.0", plates=3,
                 colors=("#804000FF", "#000000"), source_file="Michael &amp; Myers.3mf")
    i = read_3mf(p)
    assert i.printer_model == "Snapmaker U1"
    assert i.application == "Snapmaker_Orca-2.4.0"
    assert i.designer_id == "84547831"
    assert i.plates == 3
    assert i.colors == ["#804000", "#000000"]
    assert i.source_files == ["Michael & Myers.3mf"]
    assert i.thumbnail and i.thumbnail[:4] == b"\x89PNG"


# ---------- scanning + search ----------
def test_scan_and_group(client, library):
    s = scan(client, ["Y:\\3DPrint"])
    assert s["progress"]["status"] == "done"
    assert s["counts"]["ok"] == 13  # .txt ignored
    r = client.get("/api/search", params={"q": "border collie"}).json()
    titles = [g["title"] for g in r["groups"]]
    assert "Border Collie Pre Painted" in titles
    g = next(g for g in r["groups"] if g["title"] == "Border Collie Pre Painted")
    assert sorted(f["printer_family"] for f in g["files"]) == ["Bambu", "Elegoo", "Snapmaker"]
    assert all(f["printer_source"] == "file" for f in g["files"])
    assert g["thumb"]
    assert g["pc_folder"] == "Y:\\3DPrint\\Patreon\\Some Designer\\2026-07"
    f = g["files"][0]
    assert f["pc_path"].startswith("Y:\\3DPrint\\Patreon\\")
    assert f["slicer"]  # mapped from the printer family


def test_substring_search_finds_middle_of_word(client, library):
    scan(client, ["Y:\\"])
    r = client.get("/api/search", params={"q": "coon"}).json()
    assert [f["name"] for g in r["groups"] for f in g["files"]] == ["something_something_raccoon.stl"]


def test_no_clutter_phrase_vs_word(client, library):
    scan(client, ["Y:\\"])
    dice = client.get("/api/search", params={"q": "dice tower"}).json()
    assert [g["title"] for g in dice["groups"]] == ["Dice Tower Castle"]
    tower = client.get("/api/search", params={"q": "tower"}).json()
    assert sorted(g["title"] for g in tower["groups"]) == ["Dice Tower Castle", "Display Tower Shelf"]


def test_typo_falls_back_to_close_spelling(client, library):
    scan(client, ["Y:\\"])
    r = client.get("/api/search", params={"q": "racoon"}).json()
    assert r["corrected"] == "raccoon"
    assert r["total_files"] == 1


def test_duplicates_and_name_family(client, library):
    scan(client, ["Y:\\"])
    r = client.get("/api/search", params={"q": "dragon"}).json()
    assert len(r["groups"]) == 1
    files = {f["name"]: f for f in r["groups"][0]["files"]}
    assert files["dragon.3mf"]["copies"] == 2 and files["dragon (1).3mf"]["copies"] == 2
    assert files["dragon_u1.3mf"]["printer_family"] == "Snapmaker"
    assert files["dragon_u1.3mf"]["printer_source"] == "name"
    detail = client.get(f"/api/files/{files['dragon.3mf']['id']}").json()
    assert [c["name"] for c in detail["copies_at"]] == ["dragon (1).3mf"]


def test_edited_file_details(client, library):
    scan(client, ["Y:\\"])
    r = client.get("/api/search", params={"q": "myers"}).json()
    f = next(f for g in r["groups"] for f in g["files"] if f["ext"] == "3mf")
    assert f["plates"] == 3
    assert f["source_files"] == ["Michael Myers Bambu 3MF Pre Painted.3mf"]
    assert f["colors"] == ["#804000", "#000000"]


def test_rescan_skips_unchanged_and_marks_missing(client, library):
    scan(client, ["Y:\\"])
    s = scan(client, ["Y:\\"])
    assert s["scans"][0]["added"] == 0 and s["scans"][0]["changed"] == 0
    os.remove(library / "3DPrint" / "Dump" / "Display_Tower_Shelf.stl")
    target = library / "3DPrint" / "Dump" / "Dice_Tower_Castle.stl"
    target.write_bytes(target.read_bytes() + b"\0")
    os.utime(target, (time.time() + 5, time.time() + 5))
    s = scan(client, ["Y:\\"])
    assert s["scans"][0]["missing"] == 1 and s["scans"][0]["changed"] == 1
    assert client.get("/api/search", params={"q": "display"}).json()["total_files"] == 0
    assert client.get("/api/search", params={"q": "display", "missing": True}).json()["total_files"] == 1


def test_offline_root_does_not_mark_missing(client, library, tmp_path):
    scan(client, ["Y:\\3DPrint\\Dump"])
    # simulate the share going away: settings still point at it
    dump = library / "3DPrint" / "Dump"
    dump.rename(library / "3DPrint" / "Dump_away")
    client.post("/api/scan")
    for _ in range(100):
        s = client.get("/api/status").json()
        if not s["progress"]["running"]:
            break
        time.sleep(0.05)
    assert s["scans"][0]["missing"] == 0
    assert "not reachable" in (s["scans"][0]["message"] or "")
    assert s["counts"].get("missing", 0) == 0


def test_settings_reject_unmapped_and_missing(client, library):
    r = client.put("/api/settings", json={"scan_roots": ["C:\\Windows"]})
    assert r.status_code == 400
    r = client.put("/api/settings", json={"scan_roots": ["Y:\\NoSuchFolder"]})
    assert r.status_code == 400
    r = client.put("/api/settings", json={"scan_roots": ["Y:\\3DPrint\\Patreon"]})
    assert r.status_code == 200
    assert r.json()["scan_roots"] == [str(library / "3DPrint" / "Patreon")]


def test_folder_picker_stays_inside_mapped(client, library):
    top = client.get("/api/folders").json()
    assert top["folders"][0]["pc_path"] == "Y:\\"
    r = client.get("/api/folders", params={"path": str(library / "3DPrint")}).json()
    assert {f["pc_path"] for f in r["folders"]} == {"Y:\\3DPrint\\Dump", "Y:\\3DPrint\\Patreon"}
    assert client.get("/api/folders", params={"path": "/etc"}).status_code == 404
    assert client.get("/api/folders", params={"path": str(library / ".." / "data")}).status_code == 404


def test_download_and_thumb(client, library):
    scan(client, ["Y:\\"])
    groups = client.get("/api/search", params={"q": "border collie"}).json()["groups"]
    g = next(g for g in groups if g["title"] == "Border Collie Pre Painted")
    d = client.get(f"/api/files/{g['files'][0]['id']}/download")
    assert d.status_code == 200 and d.content[:2] == b"PK"
    t = client.get(f"/api/thumbs/{g['thumb']}")
    assert t.status_code == 200 and t.content[:4] == b"RIFF"
    assert client.get("/api/thumbs/..%2Fprintlibrary.db").status_code == 404


def test_page_and_guard(client):
    r = client.get("/")
    assert r.status_code == 200 and "PrintLibrary" in r.text
    assert "content-security-policy" in r.headers
    from app import __version__
    assert re.search(r'src="static/app.js\?v=\w{10}"', r.text) and r.headers["cache-control"] == "no-cache"
    # shown inside PrintFloor at /library/: relative paths, same-origin framing only
    assert '"/static/' not in r.text and '"/api/' not in r.text
    assert r.headers["x-frame-options"] == "SAMEORIGIN" and "frame-ancestors 'self'" in r.headers["content-security-policy"]
    assert client.get("/", headers={"host": "evil.example.com"}).status_code == 421
    assert client.post("/api/scan", headers={"origin": "http://evil.example.com"}).status_code == 403


def test_helper_script_has_roots(client):
    r = client.get("/helper/install.ps1")
    assert r.status_code == 200
    assert "'[\"Y:\\\\\"]'" in r.text  # JSON list of allowed roots, inside a PowerShell single-quoted string
    assert "printlibrary" in r.text and "__ALLOWED_ROOTS_JSON__" not in r.text


def test_every_plate_picture_is_kept(client, library):
    scan(client, ["Y:\\"])
    r = client.get("/api/search", params={"q": "myers"}).json()
    f = next(f for g in r["groups"] for f in g["files"] if f["ext"] == "3mf")
    assert [(t["kind"], t["n"]) for t in f["thumbs"]] == [("plate", 1), ("plate", 2), ("plate", 3)]
    assert len({t["thumb"] for t in f["thumbs"]}) == 3
    for t in f["thumbs"]:
        assert client.get(f"/api/thumbs/{t['thumb']}").status_code == 200


def test_older_catalog_rows_are_read_again_without_rehash(client, library):
    scan(client, ["Y:\\"])
    db = client.app.app.state.db
    db.execute("UPDATE files SET meta_ver=NULL, thumbs=NULL")
    s = scan(client, ["Y:\\"])
    assert s["scans"][0]["changed"] == 13 and s["scans"][0]["added"] == 0
    r = client.get("/api/search", params={"q": "myers"}).json()
    f = next(f for g in r["groups"] for f in g["files"] if f["ext"] == "3mf")
    assert len(f["thumbs"]) == 3
    s = scan(client, ["Y:\\"])
    assert s["scans"][0]["changed"] == 0


def test_stl_gets_a_drawn_picture(client, library):
    scan(client, ["Y:\\"])
    r = client.get("/api/search", params={"q": "raccoon"}).json()
    f = r["groups"][0]["files"][0]
    assert f["thumbs"] and f["thumbs"][0]["kind"] == "render"
    img = client.get(f"/api/thumbs/{f['thumbs'][0]['thumb']}")
    assert img.status_code == 200 and img.content[:4] == b"RIFF"


def test_other_files_hidden_unless_turned_on(client, library):
    (library / "3DPrint" / "Dump" / "raccoon_instructions.pdf").write_bytes(b"%PDF-1.4 test")
    scan(client, ["Y:\\"])
    names = lambda: sorted(f["name"] for g in client.get("/api/search", params={"q": "raccoon"}).json()["groups"]
                           for f in g["files"])
    assert names() == ["something_something_raccoon.stl"]
    client.put("/api/settings", json={"show_other_files": True})
    assert names() == ["raccoon_instructions.pdf", "something_something_raccoon.stl"]


def test_render_reads_ascii_stl_and_obj(tmp_path):
    from app.render import render_file
    a = tmp_path / "a.stl"
    a.write_text("solid t\n facet normal 0 0 1\n  outer loop\n   vertex 0 0 0\n   vertex 1 0 0\n   vertex 0 1 0\n"
                 "  endloop\n endfacet\nendsolid t\n")
    o = tmp_path / "b.obj"
    o.write_text("v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 1\nf 1 2 3 4\n")
    for p in (a, o):
        assert render_file(str(p))[:4] == b"\x89PNG"


def test_folder_of_only_stls_is_one_model(client, library):
    parts = library / "3DPrint" / "Patreon" / "Some Designer" / "Dragon Bust"
    from .conftest import make_stl
    make_stl(parts / "Head.stl", 1)
    make_stl(parts / "Jaw.stl", 2)
    make_stl(parts / "Base_v2.stl", 3)
    scan(client, ["Y:\\"])
    r = client.get("/api/search", params={"q": "jaw"}).json()
    assert len(r["groups"]) == 1
    g = r["groups"][0]
    assert g["title"] == "Dragon Bust" and g["folder_group"]
    assert sorted(f["name"] for f in g["files"]) == ["Base_v2.stl", "Head.stl", "Jaw.stl"]
    # a folder with a 3MF in it keeps grouping by name
    r = client.get("/api/search", params={"q": "border collie body"}).json()
    assert [g["title"] for g in r["groups"]] == ["Border Collie Body"]


def test_browse_pages_through_everything(client, library):
    for i in range(70):  # 3MFs: a folder of only STLs would be one model
        make_3mf(library / "Bulk" / f"model_{i:03d}.3mf", "Bambu Lab H2C")
    scan(client, ["Y:\\"])
    first = client.get("/api/browse", params={"sort": "name", "limit": 60}).json()
    total = first["total_groups"]
    assert len(first["groups"]) == 60 and total > 60
    rest = client.get("/api/browse", params={"sort": "name", "offset": 60, "limit": 60}).json()
    keys = [g["key"] for g in first["groups"] + rest["groups"]]
    assert len(keys) == total and len(set(keys)) == total
    titles = [g["title"].lower() for g in first["groups"] + rest["groups"]]
    assert titles == sorted(titles)


def test_browse_one_folder_and_all_below_it(client, library):
    make_3mf(library / "3DPrint" / "Patreon2" / "other.3mf", "Bambu Lab H2C")      # a name that starts the same isn't in it
    scan(client, ["Y:\\"])
    top = client.get("/api/tree").json()["folders"][0]["path"].rstrip("/")
    path = f"{top}/3DPrint/Patreon"
    names = lambda **p: sorted(f["name"] for g in client.get("/api/browse", params={"under": path, **p}).json()["groups"] for f in g["files"])      # noqa: E731
    disk = sorted(p.name for p in (library / "3DPrint" / "Patreon").rglob("*.*") if p.is_file())
    all_of = client.get("/api/browse", params={"under": path}).json()
    assert all_of["total_files"] == client.get("/api/tree", params={"path": path}).json()["total"] == 5
    assert set(names()) <= set(disk) and "other.3mf" not in names()
    assert names(ext="3mf") == [n for n in names() if n.endswith(".3mf")] != []
    assert client.get("/api/browse").json()["total_files"] > 5                         # and without a folder: everything, still


def test_folder_tree_drills_down(client, library):
    scan(client, ["Y:\\3DPrint"])
    top = client.get("/api/tree").json()
    assert [f["name"] for f in top["folders"]] == ["3DPrint"] and top["folders"][0]["files"] == 13
    lvl1 = client.get("/api/tree", params={"path": top["folders"][0]["path"]}).json()
    assert [f["name"] for f in lvl1["folders"]] == ["Dump", "Patreon"]
    assert [c["name"] for c in lvl1["crumbs"]] == ["3DPrint"]
    patreon = next(f for f in lvl1["folders"] if f["name"] == "Patreon")
    assert patreon["newest"] == max(p.stat().st_mtime for p in (library / "3DPrint" / "Patreon").rglob("*.*") if p.is_file())
    assert patreon["files"] == 5 and patreon["folders"] == 1
    deep = client.get("/api/tree", params={"path": patreon["path"] + "/Some Designer/2026-07"}).json()
    assert [c["name"] for c in deep["crumbs"]] == ["3DPrint", "Patreon", "Some Designer", "2026-07"]
    assert len(deep["files"]) == 5 and deep["folders"] == []
    assert deep["files"][0]["pc_path"].startswith("Y:\\3DPrint\\Patreon\\Some Designer\\2026-07\\")
    assert client.get("/api/tree", params={"path": "/etc"}).status_code == 404


def test_search_shortcuts(client, library):
    from tests.conftest import make_stl
    make_stl(library / "3DPrint" / "Dump" / "HTTYD_Toothless.stl", 8)
    make_stl(library / "3DPrint" / "Dump" / "How_to_Train_Your_Dragon_Hiccup.stl", 9)
    make_stl(library / "3DPrint" / "Dump" / "DnD_Mimic_Chest.stl", 10)
    scan(client, [str(library)])
    titles = lambda q: {g["title"] for g in client.get("/api/search", params={"q": q}).json()["groups"]}
    both = titles("httyd")
    assert any("Toothless" in t for t in both) and any("Hiccup" in t for t in both)
    both = titles("how to train your dragon")
    assert any("Toothless" in t for t in both) and any("Hiccup" in t for t in both)
    assert any("Mimic" in t for t in titles("dungeons and dragons"))
    assert any("Mimic" in t for t in titles("d&d"))
    # your own shortcuts replace the list
    client.put("/api/settings", json={"search_aliases": [["TT", "Toothless"]]})
    assert not any("Hiccup" in t for t in titles("httyd"))


def test_search_in_a_folder_and_below(client, library):
    from tests.conftest import make_stl
    for d in ("Patreon/RakiBox/Snakes/Ball Python", "Patreon/RakiBox2", "Dump"):
        (library / "3DPrint" / d).mkdir(parents=True, exist_ok=True)
        make_stl(library / "3DPrint" / d / "Python Magnet.stl", 8)
    scan(client, [str(library)])
    files = lambda **p: sorted(f["path"] for g in client.get("/api/search", params=p).json()["groups"] for f in g["files"])   # noqa: E731
    assert len(files(q="python magnet")) == 3
    under = str(library / "3DPrint" / "Patreon" / "RakiBox")
    assert [p.startswith(under + "/Snakes/") for p in files(q="python magnet", under=under)] == [True]      # not RakiBox2
    assert len(files(q="pythn magnet", under=under)) == 1                                                       # misspelled, still in there
    assert files(q="python magnet", under="/nowhere") == []


def test_find_for_printfloors_search(client, library):
    scan(client, [str(library)])
    any_model = client.get("/api/browse").json()["groups"][0]
    word = any_model["title"].split()[0]
    got = client.get("/api/find", params={"q": word}).json()["items"]
    assert got and len(got) <= 5 and all(g["kind"] == "Model" and g["to"].startswith("#/model/") for g in got)
    assert client.get("/api/find", params={"q": "a"}).json() == {"items": []}


def test_browse_keeps_its_list_until_something_changes(client, library, monkeypatch):
    from app import search as S
    scan(client, [str(library)])
    made = []
    real = S._browse_all
    monkeypatch.setattr(S, "_browse_all", lambda *a: made.append(a) or real(*a))
    first = client.get("/api/browse").json()
    assert client.get("/api/browse").json() == first and len(made) == 1
    client.get("/api/browse", params={"offset": 1, "limit": 1})
    assert len(made) == 1                                       # another page of the same list
    client.get("/api/browse", params={"sort": "name"})
    assert len(made) == 2
    make_3mf(library / "Brand New Thing.3mf", "Bambu Lab A1")
    scan(client, [str(library)])
    now = client.get("/api/browse").json()
    assert "Brand New Thing" in [g["title"] for g in now["groups"]] and now["total_groups"] == first["total_groups"] + 1
    n = len(made)
    client.put("/api/settings", json={"show_other_files": True})    # a setting counts as a change too
    client.get("/api/browse")
    assert len(made) == n + 1


def test_search_results_by_date_and_name(client, library):
    """2026-12-31: "did a search on 3mf. I want to be able to sort, newest to older"."""
    import os
    files = sorted(library.rglob("*.3mf"))
    for n, f in enumerate(files):
        os.utime(f, (1_700_000_000 + n * 86400,) * 2)
    scan(client, ["Y:\\"])

    def got(sort, **more):
        return client.get("/api/search", params={"q": ".3mf", "ext": "3mf", "sort": sort, **more}).json()["groups"]
    new = [g["newest"] for g in got("new")]
    assert len(set(new)) > 2 and new == sorted(new, reverse=True) and [g["newest"] for g in got("old")] == new[::-1]
    names = [g["title"].lower() for g in got("name")]
    assert names == sorted(names) and [g["title"].lower() for g in got("name-")] == names[::-1]
    where = [g["folder"].lower() for g in got("folder")]
    assert len(set(where)) > 1 and where == sorted(where)
    assert len(got("creator")) == len(names)
    assert [g["newest"] for g in [*got("new", limit=1), *got("new", offset=1)]] == new      # over the pages too
