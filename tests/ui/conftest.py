"""Screen tests: PrintLibrary in a real browser (Chromium via Playwright), on its own and inside PrintFloor.

  PL_UI_TESTS=1 PL_UI_PF=/path/to/pf-printfloor python -m pytest tests/ui -q
A temporary folder of made-up 3MF and STL files is scanned; nothing real is touched.
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest

from ..conftest import make_3mf, make_stl

if not os.environ.get("PL_UI_TESTS"):
    pytest.skip("screen tests: set PL_UI_TESTS=1", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]
PF = Path(os.environ.get("PL_UI_PF") or ROOT.parent / "pf-printfloor")
AXE = os.environ.get("PL_UI_AXE") or str(ROOT / "node_modules" / "axe-core" / "axe.min.js")
CHECKS = (Path(__file__).parent / "checks.js").read_text()
WIDTHS = [(1440, 900), (1024, 768), (768, 1024), (390, 844)]
SHORT = (1900, 620)
VIEWS = ["models", "folders", "list", "dupes"]


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait(url, what):
    for _ in range(150):
        try:
            return urllib.request.urlopen(url, timeout=1).read()
        except Exception:
            time.sleep(0.2)
    pytest.fail(f"{what} didn't start")


def _api(base, method, path, body=None):
    req = urllib.request.Request(base + path, method=method, headers={"content-type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    return json.loads(urllib.request.urlopen(req, timeout=30).read() or "null")


def _models(root: Path, many=False):
    names = ["Owl lightbox", "Flexi dragon", "Planetary gears", "Charizard flexi",
             "Grants Pass Saturday Market booth sign with a very long name for testing"]
    n = 400 if many else 14
    for i in range(n):
        folder = root / ("Patreon" if i % 3 else "MyMiniFactory") / f"Creator {i % 4}" / f"{names[i % len(names)]} {i // len(names)}"
        if i % 4 == 3:
            make_stl(folder / f"{names[i % len(names)]} part {i}.stl", scale=1 + i % 3)
        else:
            make_3mf(folder / f"{names[i % len(names)]} {i}.3mf", "Bambu Lab X1 Carbon" if i % 2 else "Bambu Lab A1",
                     plates=1 + i % 3, source_file=f"{names[i % len(names)]}.stl")
    # a ZIP with long names and pictures, as Patreon posts come
    models_zip = root / "Patreon" / "Creator 1" / "Detective Dog Dragon 2 Versions (Free if you join Tribes)" / "Detective_Dog_Dragon.zip"
    make_stl(root / "part.stl")
    models_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(models_zip, "w") as z:
        for v in ("Double_Version1", "Double_Version2", "Single_Version1"):
            z.write(root / "part.stl", f"Detective Dog Dragon Two Versions/Detective_Dog_{v}_STL.stl")
        z.writestr("Detective Dog Pictures/Filament_Links_and_Disclaimers_for_the_whole_set.txt", "hello")
    (root / "part.stl").unlink()
    # duplicates, so the Duplicates view has something
    for i in range(3):
        make_3mf(root / "Downloads" / f"Owl lightbox {i}.3mf", "Bambu Lab X1 Carbon", designer_id="1", process="dup")
        make_3mf(root / "Patreon" / "Copies" / f"Owl lightbox {i}.3mf", "Bambu Lab X1 Carbon", designer_id="1", process="dup")


def _start(tmp_path_factory, many=False):
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    models = tmp_path_factory.mktemp("models")
    _models(models, many)
    pl_port, pf_port = _port(), _port()
    pl_url, pf_url = f"http://127.0.0.1:{pl_port}", f"http://127.0.0.1:{pf_port}"
    pl = subprocess.Popen([sys.executable, "-m", "app"], cwd=ROOT, **quiet, env={
        **os.environ, "PL_PORT": str(pl_port), "PL_DATA": str(data := tmp_path_factory.mktemp("pl")),
        "PL_PATHS": f"Y:\\={models}"})
    _wait(pl_url + "/api/status", "PrintLibrary")
    _api(pl_url, "PUT", "/api/settings", {"scan_roots": [str(models)]})
    _api(pl_url, "POST", "/api/scan")
    for _ in range(600):
        st = _api(pl_url, "GET", "/api/status")
        if not st["progress"].get("running"):
            break
        time.sleep(0.2)
    procs = [pl]
    if (PF / "app").is_dir():
        procs.append(subprocess.Popen([sys.executable, "-m", "app"], cwd=PF, **quiet, env={
            **os.environ, "PF_DEMO": "1", "PRINTER_DASH_PORT": str(pf_port),
            "PRINTER_DASH_DATA": str(tmp_path_factory.mktemp("pf")),
            "PF_APPS": f"floor;library|PrintLibrary|{pl_url};tools|Tools|http://127.0.0.1:9"}))
        _wait(pf_url + "/api/printers", "PrintFloor")
    else:
        pf_url = None
    return procs, {"pl": pl_url, "pf": pf_url, "data": data}


@pytest.fixture(scope="session")
def apps(tmp_path_factory):
    procs, urls = _start(tmp_path_factory)
    yield urls
    for p in procs:
        p.terminate()
        p.wait(10)


@pytest.fixture(scope="session")
def big_apps(tmp_path_factory):
    procs, urls = _start(tmp_path_factory, many=True)
    yield urls
    for p in procs:
        p.terminate()
        p.wait(10)


@pytest.fixture(scope="session")
def browser():
    with sync_api.sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


class Screen:
    def __init__(self, browser, apps, w, h, dark=True, view="models", shell=False, axe=False):
        phone = w < 560
        self.ctx = browser.new_context(viewport={"width": w, "height": h}, color_scheme="dark" if dark else "light",
                                       is_mobile=phone, has_touch=phone, bypass_csp=axe)
        self.ctx.add_init_script(f"localStorage.setItem('pl.view','{view}');localStorage.setItem('sideLock','1');")
        self.page = self.ctx.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("console", lambda m: m.type == "error" and "Failed to load resource" not in m.text
                     and self.errors.append(m.text))
        self.apps, self.phone, self.shell = apps, phone, shell

    def open(self):
        if self.shell:
            self.page.goto(self.apps["pf"] + "/#library")
            for _ in range(100):
                fr = [f for f in self.page.frames if "/library/" in f.url]
                if fr:
                    break
                self.page.wait_for_timeout(100)
            self.frame = fr[0]
        else:
            self.page.goto(self.apps["pl"] + "/")
            self.frame = self.page.main_frame
        self.frame.wait_for_selector("#results > *, #tree li, #dupes > *", state="attached", timeout=15000)
        self.page.wait_for_timeout(600)
        return self

    def check(self, root=None, frame=None):
        return (frame or self.frame).evaluate(CHECKS, root)

    def press(self, selector, frame=None):
        f = frame or self.frame
        f.eval_on_selector(selector, "e => e.scrollIntoView({block: 'center', inline: 'nearest'})")
        if self.phone:
            f.tap(selector)
        else:
            f.hover(selector)
            f.click(selector)
        self.page.wait_for_timeout(400)

    def close(self):
        self.ctx.close()


@pytest.fixture
def screen(browser, apps):
    made = []

    def make(*a, at=None, **k):
        s = Screen(browser, at or apps, *a, **k)
        made.append(s)
        return s
    yield make
    for s in made:
        s.close()
