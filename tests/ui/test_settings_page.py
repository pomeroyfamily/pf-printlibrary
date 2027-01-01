"""One part of the settings on its own (?set=folders), as PrintFloor's Settings page shows it: it saves by itself."""
import os

import pytest

from .conftest import _api


@pytest.mark.parametrize("w", [780, 350])
def test_each_part_alone(browser, apps, w):
    for p in _api(apps["pl"], "GET", "/api/settings-pages")["pages"]:
        pg = browser.new_page(viewport={"width": w, "height": 900})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(f"{apps['pl']}/?set={p['id']}")
        pg.wait_for_selector(f'#settings [data-sec="{p["id"]}"]')
        seen = pg.evaluate("[...document.querySelectorAll('#settings [data-sec]')].filter(e => e.offsetParent).map(e => e.dataset.sec)")
        assert seen == [p["id"]] and not pg.is_visible("main") and not pg.is_visible("#saveSettings") and errors == []
        assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth"), p["id"]
        pg.close()


def test_a_change_is_saved(browser, apps):
    was = _api(apps["pl"], "GET", "/api/settings")["scan_interval_min"]
    pg = browser.new_page()
    pg.goto(f"{apps['pl']}/?set=folders")
    pg.wait_for_selector("#interval")
    pg.wait_for_timeout(500)
    pg.fill("#interval", "45")
    pg.keyboard.press("Tab")
    pg.wait_for_timeout(600)
    now = _api(apps["pl"], "GET", "/api/settings")
    assert now["scan_interval_min"] == 45 and now["scan_roots"]              # the rest is as it was
    pg.fill("#interval", str(was))
    pg.keyboard.press("Tab")
    pg.wait_for_timeout(400)
    pg.close()


@pytest.mark.parametrize("w,h", [(1440, 900), (390, 844)])
def test_see_what_it_tagged(screen, apps, w, h):
    """After Tag 50: which ones were they, and did they get a holiday?"""
    import json
    import sqlite3
    import time
    db = sqlite3.connect(apps["data"] / "printlibrary.db", timeout=20)
    was = db.execute("SELECT id, thumb, thumbs FROM files WHERE status='ok' AND ext='3mf' AND thumb IS NOT NULL ORDER BY id LIMIT 2").fetchall()
    pics = [f"seen{i}.webp" for i in range(2)]                     # the test files all look alike: give two a picture of their own
    for (fid, *_), pic in zip(was, pics):
        db.execute("UPDATE files SET thumb=?, thumbs=? WHERE id=?", (pic, json.dumps([{"kind": "plate", "n": 1, "thumb": pic}]), fid))
    for n, (pic, tags) in enumerate(zip(pics, (["ghost", "halloween", "decor"], ["dice tower", "castle"]))):
        db.execute("INSERT OR REPLACE INTO ai_captions(image, model, prompt_ver, description, tags, extra, created) VALUES(?, 'claude-haiku-5-5', 3, 'A toy.', ?, '{}', ?)",
                   (pic, json.dumps(tags), time.time() + n))
    db.commit()
    db.close()
    s = screen(w, h, True, "models", shell=True).open()
    _api(apps["pl"], "PUT", "/api/settings", {"hide_mature": False})                      # the kept list goes when this app writes something
    s.page.goto(apps["pf"] + "/#settings/files")
    s.page.wait_for_selector('iframe[src*="set=ai"]', state="attached", timeout=15000)
    s.page.evaluate('''() => document.querySelector('iframe[src*="set=ai"]').scrollIntoView()''')      # loaded when it's in view
    s.page.wait_for_timeout(2000)
    f = s.page.query_selector('iframe[src*="set=ai"]').content_frame()
    f.evaluate("() => { const b = document.getElementById('aiSee'); b.disabled = false; setTimeout(() => b.click(), 50); }")
    s.page.wait_for_timeout(1500)
    lib = s.page.query_selector("iframe[data-app=\"library\"]").content_frame()
    lib.wait_for_selector(".card .tagged")
    said = lib.locator(".card .tagged").all_inner_texts()
    assert any("Holiday: halloween" in t and "ghost, decor" in t for t in said) and any("Holiday: none" in t for t in said), said
    assert s.page.evaluate("document.body.dataset.app") == "library" and lib.input_value("#sort") == "tagged"
    if os.environ.get("SHOTS"):
        s.page.screenshot(path=f"{os.environ['SHOTS']}/tagged-{w}.png")
    assert [e for e in s.errors if "404" not in e] == []
    db = sqlite3.connect(apps["data"] / "printlibrary.db", timeout=20)
    db.executemany("UPDATE files SET thumb=?, thumbs=? WHERE id=?", [(t, ts, i) for i, t, ts in was])
    db.execute("DELETE FROM ai_captions WHERE image LIKE 'seen%'")
    db.commit()
    db.close()
