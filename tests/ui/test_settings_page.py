"""One part of the settings on its own (?set=folders), as PrintFloor's Settings page shows it: it saves by itself."""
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
