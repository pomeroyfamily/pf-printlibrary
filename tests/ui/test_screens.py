"""Every view, popup and menu fits the window and works: on its own and inside PrintFloor, phone to desktop, dark
and light; keyboard and accessibility; and a big library."""
import os

import pytest

from .conftest import AXE, SHORT, VIEWS, WIDTHS

WHERE = ["alone", "shell"]


@pytest.mark.parametrize("dark", [True, False], ids=["dark", "light"])
@pytest.mark.parametrize("w,h", WIDTHS, ids=[f"{w}" for w, _ in WIDTHS])
@pytest.mark.parametrize("where", WHERE)
@pytest.mark.parametrize("view", VIEWS)
def test_every_view_fits(screen, apps, view, where, w, h, dark):
    if where == "shell" and not apps["pf"]:
        pytest.skip("no PrintFloor checkout")
    s = screen(w, h, dark, view, shell=where == "shell").open()
    problems = s.check()
    if s.shell:
        problems += [f"(PrintFloor around it) {p}" for p in s.check(frame=s.page.main_frame)]
        if s.page.evaluate("document.documentElement.scrollHeight > innerHeight + 1"):
            problems.append("PrintFloor's page scrolls around the app")
    assert problems == [] and s.errors == [], "\n".join(problems + s.errors)


def _fits(s, el):
    box = el.bounding_box()
    vw, vh = s.page.viewport_size["width"], s.page.viewport_size["height"]
    assert box["x"] >= -1 and box["x"] + box["width"] <= vw + 1, f"wider than the window: {box}"
    assert box["y"] >= -1 and box["y"] + box["height"] <= vh + 1, f"not all on screen: {box}"
    return s.check(el)


@pytest.mark.parametrize("w,h", [WIDTHS[0], SHORT, WIDTHS[3]], ids=["desktop", "short", "phone"])
@pytest.mark.parametrize("where", WHERE)
def test_popups(screen, apps, where, w, h):
    if where == "shell" and not apps["pf"]:
        pytest.skip("no PrintFloor checkout")
    s = screen(w, h, True, "models", shell=where == "shell").open()
    problems = []
    # a model (click its card)
    s.press("#results > *:first-child")
    d = s.frame.query_selector("dialog[open]")
    assert d, "clicking a model opened nothing"
    problems += [f"model: {p}" for p in _fits(s, d)]
    s.frame.evaluate("() => document.querySelector('dialog[open]').close()")
    # Settings (on its own; inside PrintFloor it's in PrintFloor's Settings menu)
    if s.frame.is_visible("#settingsBtn"):
        s.press("#settingsBtn")
        d = s.frame.query_selector("dialog[open]")
        assert d, "Settings opened nothing"
        problems += [f"settings: {p}" for p in _fits(s, d)]
        s.frame.evaluate("() => document.querySelector('dialog[open]').close()")
    assert problems == [] and s.errors == [], "\n".join(problems + s.errors)


@pytest.mark.parametrize("w,h", [(1152, 851), WIDTHS[1], WIDTHS[2], WIDTHS[3]], ids=lambda v: str(v))
def test_zip_popup_never_scrolls_sideways_and_copies_the_folder(screen, w, h):
    s = screen(w, h, True, "models").open()
    s.frame.fill("#q", "Detective_Dog_Dragon")
    s.page.wait_for_timeout(1200)
    s.press("#results > *:first-child")
    s.frame.wait_for_selector(".zip-inside .zip-model")
    d = s.frame.query_selector("dialog[open]")
    problems = _fits(s, d)
    # every row's buttons are on screen, and names are shown whole
    body = s.frame.query_selector("#modelBody").bounding_box()
    for b in s.frame.query_selector_all(".zip-inside .btn"):
        r = b.bounding_box()
        assert r["x"] + r["width"] <= body["x"] + body["width"] + 1, "a button is cut off"
    assert s.frame.evaluate("() => [...document.querySelectorAll('.zip-inside .comp-name')].every(e => e.scrollWidth <= e.clientWidth + 1)")
    # one press copies the folder, over plain http too (no clipboard API there)
    s.frame.evaluate("""() => { Object.defineProperty(navigator, 'clipboard', {value: undefined, configurable: true});
      window.copied = null; document.addEventListener('copy', () => { const a = document.activeElement; window.copied = a.value; }); }""")
    s.frame.click("#modelBody .copy-folder")
    s.page.wait_for_timeout(200)
    assert s.frame.evaluate("() => window.copied") == s.frame.inner_text("#modelBody .where")
    assert s.frame.evaluate("() => window.copied").endswith("Detective Dog Dragon 2 Versions (Free if you join Tribes)")
    assert problems == [] and s.errors == [], "\n".join(problems + s.errors)


def test_copy_buttons_give_the_folder_never_the_file(screen):
    s = screen(1440, 900, True, "list").open()
    f = s.frame
    f.evaluate("""() => { Object.defineProperty(navigator, 'clipboard', {value: undefined, configurable: true});
      document.addEventListener('copy', () => { window.copied = document.activeElement.value; }); }""")
    for _ in range(6):                                             # open every folder
        if not f.evaluate("() => { const l = [...document.querySelectorAll('#tree .caret[aria-expanded=false]')]; l.forEach((c) => c.click()); return l.length; }"):
            break
        s.page.wait_for_timeout(400)
    row = f.locator("#tree .file-row").first
    name = row.locator(".tname b").inner_text()
    row.locator(".copy-folder").click()
    s.page.wait_for_timeout(150)
    folder = f.evaluate("window.copied")
    assert folder and not folder.endswith(name) and "." not in folder.replace("\\", "/").split("/")[-1][-5:]
    row.locator(".tname b").click()
    f.wait_for_selector("#fileBody .copy-folder")
    f.evaluate("window.copied = null")
    f.locator("#fileBody .copy-folder").first.click()
    s.page.wait_for_timeout(150)
    assert f.evaluate("window.copied") == folder
    assert "Copy path" not in f.inner_text("body") and s.errors == []


@pytest.mark.parametrize("w,h", [(1440, 900), (1024, 768), (390, 844)])
def test_search_results_can_be_sorted(screen, w, h):
    s = screen(w, h, True, "folders", shell=True).open()
    f = s.frame
    assert not f.query_selector("#qsort").is_visible()
    f.fill("#q", ".3mf")
    s.page.wait_for_timeout(1200)
    if f.is_visible("#phMore"):
        s.press("#phMore")
    assert f.is_visible("#qsort") and not f.is_visible("#sort") and not f.is_visible("#order")
    f.select_option("#qsort", "new")
    if f.query_selector(".pf-more[open]"):
        s.press(".pf-more .sheet-head button")
    s.page.wait_for_timeout(900)
    when = f.evaluate("() => [...document.querySelectorAll('#results .count')].map((e) => Date.parse(e.textContent.split(' · ').pop()))")
    assert len(when) > 1 and all(when) and when == sorted(when, reverse=True)
    if os.environ.get("SHOTS"):
        s.page.screenshot(path=f"{os.environ['SHOTS']}/pl-sort-{w}.png")
    assert s.check() == [] and s.errors == []
    f.evaluate("localStorage.removeItem('pl.qsort')")


def test_phone_has_one_line_of_tools(screen):
    s = screen(390, 844, True, "models").open()
    f = s.frame
    assert f.is_visible("#q") and f.is_visible("#phMore") and not any(f.is_visible(x) for x in ("#family", "#sort", "#viewSeg", "#moreDot"))
    s.press("#phMore")
    d = f.query_selector("dialog.pf-more")
    assert all(f.is_visible(x) for x in ("#family", "#ext", "#sort", "#viewSeg")) and _fits(s, d) == []
    f.select_option("#ext", "stl")
    s.press(".pf-more .sheet-head button")
    s.page.wait_for_timeout(400)
    assert f.is_visible("#moreDot") and "1 filter on" in f.get_attribute("#phMore", "aria-label")
    s.press("#phMore")
    s.press('#viewSeg [data-view="folders"]')
    assert not f.is_visible(".pf-more") and f.is_visible("#tree, #crumbs, #results") and s.errors == []
    s.page.set_viewport_size({"width": 1440, "height": 900})
    s.page.wait_for_timeout(300)
    assert f.is_visible(".top #viewSeg") and not f.is_visible("#phMore")


@pytest.mark.parametrize("w,h", [WIDTHS[0], WIDTHS[3]], ids=["desktop", "phone"])
def test_folders_sort_by_name_and_age(screen, w, h):
    """Danny, 2026-12-24: "I want sorting here. Name/age"."""
    s = screen(w, h, True, "folders").open()
    f = s.frame
    s.press("#results .folder-card:first-child")
    s.page.wait_for_timeout(500)
    phone, names = f.is_visible("#phMore"), lambda: f.locator("#results .card-link").all_inner_texts()   # noqa: E731
    ages = "() => PL_TEST = [...document.querySelectorAll('#results .folder-card .count')].map((e) => Date.parse(e.textContent.split(' · ').pop()))"
    a_z = names()
    folders = f.locator("#results .folder-card").count()
    assert a_z[:folders] == sorted(a_z[:folders], key=str.lower)

    def by(v):
        if phone:
            s.press("#phMore")
        f.select_option("#order", v)
        if phone:
            s.press(".pf-more .sheet-head button")
        s.page.wait_for_timeout(500)
    by("name-")
    assert names()[:folders] == a_z[:folders][::-1]
    by("new")
    new = f.evaluate(ages)
    assert new == sorted(new, reverse=True)
    by("old")
    old = f.evaluate(ages)
    assert old == sorted(old) and s.check() == []
    s.page.reload()                                       # remembered
    s.page.wait_for_timeout(800)
    assert s.frame.input_value("#order") == "old" and s.errors == []


@pytest.mark.parametrize("w,h", [WIDTHS[0], WIDTHS[3]], ids=["desktop", "phone"])
def test_search_inside_a_folder(screen, w, h):
    """Danny, 2026-12-24: "search in the view that searches that folder and all subfolders"."""
    s = screen(w, h, True, "folders").open()
    f = s.frame
    for _ in range(2):
        s.press("#results .folder-card:first-child")
        s.page.wait_for_timeout(500)
    here = f.locator("#crumbs button").last.inner_text()
    assert here in f.get_attribute("#q", "placeholder")
    f.fill("#q", "e")
    f.fill("#q", "owl")
    s.page.wait_for_timeout(900)
    count = lambda: int(f.locator("#summary b").first.inner_text()) if f.locator("#summary b").count() else 0   # noqa: E731
    inside = count()
    assert f.is_visible("#crumbs") and f.is_visible("#searchAll") and s.check() == []
    s.page.reload()                                        # the address keeps the folder and the search
    s.page.wait_for_timeout(1200)
    f = s.frame
    assert f.input_value("#q") == "owl" and f.locator("#crumbs button").last.inner_text() == here and count() == inside
    s.press("#searchAll")
    s.page.wait_for_timeout(600)
    assert count() > inside and not f.is_visible("#crumbs") and not f.is_visible("#searchAll")
    f.fill("#q", "")
    s.page.wait_for_timeout(900)
    assert f.locator("#crumbs button").last.inner_text() == here and f.locator("#results .folder-card, #results .file-card").count()   # back in the folder
    f.fill("#q", "owl")
    s.page.wait_for_timeout(900)
    s.press("#crumbs button:first-child")                  # a crumb leaves the search
    s.page.wait_for_timeout(600)
    assert f.input_value("#q") == "" and "designer" in f.get_attribute("#q", "placeholder") and s.errors == []


@pytest.mark.parametrize("w,h", [WIDTHS[0], WIDTHS[3]], ids=["desktop", "phone"])
def test_everything_inside_a_folder(screen, w, h):
    """Danny, 2026-12-29: "I wanted to see all of the 3mf files (or any other files) in the folder and subfolders"."""
    s = screen(w, h, True, "folders").open()
    f = s.frame
    s.press("#results .folder-card:first-child")
    s.page.wait_for_timeout(600)
    here = f.locator("#crumbs button").last.inner_text()
    n = int("".join(c for c in f.inner_text("#showInside") if c.isdigit()))
    s.press("#showInside")
    s.page.wait_for_timeout(700)
    counts = lambda: [int(x.replace(",", "")) for x in f.locator("#summary b").all_inner_texts()]      # noqa: E731
    assert counts()[1] == n and f.locator("#results .folder-card").count() == 0 and f.locator("#crumbs button").last.inner_text() == here and s.check() == []
    if os.environ.get("SHOTS"):
        s.page.screenshot(path=f"{os.environ['SHOTS']}/pl-inside-{w}.png")
    f.eval_on_selector("#ext", "(e) => { e.value = '3mf'; e.dispatchEvent(new Event('change')); }")
    s.page.wait_for_timeout(700)
    only = counts()[1]
    assert 0 < only < n
    s.page.reload()                                        # the address keeps it
    s.page.wait_for_timeout(1200)
    f = s.frame
    assert counts()[1] == n and f.is_visible("#showFolders")
    f.fill("#q", "owl")
    s.page.wait_for_timeout(900)
    assert f.is_visible("#searchAll") and not f.is_visible("#showFolders")
    f.fill("#q", "")
    s.page.wait_for_timeout(900)
    assert counts()[1] == n                                # back to everything inside
    s.press("#showFolders")
    s.page.wait_for_timeout(700)
    assert f.locator("#results .folder-card").count() and f.is_visible("#showInside") and s.errors == []


TABBABLE = """[...document.querySelectorAll('a[href], button, input, select, textarea, [tabindex]')]
  .filter(e => !e.disabled && e.tabIndex >= 0 && !e.closest('[hidden], dialog:not([open]), [inert]')
     && getComputedStyle(e).visibility !== 'hidden' && e.getClientRects().length && e.offsetParent !== null
     && e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().height > 0)"""
NAME = "(e) => (e.getAttribute('aria-label') || e.textContent || e.id || e.tagName).trim().replace(/\\\\s+/g, ' ').slice(0, 40)"
KEY = "(e) => { const n = (" + NAME + ")(e); return n + '#' + TAB.filter(x => (" + NAME + ")(x) === n).indexOf(e); }"
FOCUS_INFO = """() => {
  const TAB = """ + TABBABLE + """; const key = """ + KEY + """;
  const e = document.activeElement;
  if (!e || e === document.body) return null;
  const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
  const ring = (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0) || (cs.boxShadow && cs.boxShadow !== 'none');
  return {key: key(e), name: key(e).split('#')[0], region: e.closest('.top, header') ? 0 : 1, ring,
          visible: r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth};
}"""
REACHABLE = "() => { const TAB = " + TABBABLE + "; const key = " + KEY + "; return TAB.map(key); }"
FIRST = "() => { const TAB = " + TABBABLE + "; const key = " + KEY + "; return TAB.slice(0, 2).map(key); }"
POS = ("() => { const TAB = " + TABBABLE + "; const key = " + KEY + "; return Object.fromEntries(TAB.map(e => "
       "{ const r = e.getBoundingClientRect(); return [key(e), [r.top, r.left, r.height]]; })); }")


@pytest.mark.parametrize("w,h", [WIDTHS[0], WIDTHS[3]], ids=["desktop", "phone"])
def test_tab_order(screen, w, h):
    problems = []
    for view in VIEWS:
        s = screen(w, h, True, view).open()
        seen, order = set(), []
        for _ in range(1500):
            s.page.keyboard.press("Tab")
            f = s.frame.evaluate(FOCUS_INFO)
            if f is None:
                continue
            if f["key"] in seen or (order and order[-1]["region"] > 0 and f["region"] == 0 and f["key"] in s.frame.evaluate(FIRST)):
                break
            seen.add(f["key"])
            order.append(f)
        pos = s.frame.evaluate(POS)
        prev = None
        for f in order:
            if not f["visible"]:
                problems.append(f"{view}: focused but off screen / hidden: {f['name']}")
            if not f["ring"]:
                problems.append(f"{view}: no visible focus ring: {f['name']}")
            if prev and f["region"] == 0 and prev["region"] == 0 and f["key"] in pos and prev["key"] in pos:
                (y, x, hh), (py, px, ph) = pos[f["key"]], pos[prev["key"]]
                same_row = abs((y + hh / 2) - (py + ph / 2)) < max(hh, ph) / 2
                if (same_row and x < px - 2) or (not same_row and y < py - 2):
                    problems.append(f"{view}: top bar out of reading order: {prev['name']} → {f['name']}")
            if prev and prev["region"] > 0 and f["region"] == 0:
                problems.append(f"{view}: went back up to the top bar: {prev['name']} → {f['name']}")
            prev = f
        for _ in range(len(order) + 20):
            s.page.keyboard.press("Shift+Tab")
            f = s.frame.evaluate(FOCUS_INFO)
            if f:
                seen.add(f["key"])
        problems += [f"{view}: can't be reached with Tab: {k}" for k in s.frame.evaluate(REACHABLE) if k not in seen][:5]
        s.close()
    assert problems == [], "\n".join(dict.fromkeys(problems))


def test_model_popup_keyboard(screen):
    s = screen(1440, 900).open()
    s.frame.focus("#results > *:first-child .card-link")             # the card's title is its keyboard button
    s.page.keyboard.press("Enter")
    s.page.wait_for_timeout(500)
    assert s.frame.query_selector("dialog[open]"), "a model can't be opened from the keyboard"
    assert s.frame.evaluate("() => !!document.activeElement.closest('dialog[open]')"), "focus didn't move into the popup"
    s.page.keyboard.press("Escape")
    s.page.wait_for_timeout(300)
    assert not s.frame.query_selector("dialog[open]"), "Esc didn't close it"
    assert s.frame.evaluate("() => document.activeElement && document.activeElement !== document.body"), \
        "focus was lost after closing"


@pytest.mark.skipif(not os.path.exists(AXE) and not os.environ.get("CI"), reason="axe-core not installed (npm i axe-core)")
@pytest.mark.parametrize("dark", [True, False], ids=["dark", "light"])
def test_accessibility_check(screen, dark):
    problems = []
    for view in VIEWS:
        s = screen(1440, 900, dark, view, axe=True).open()
        s.page.add_script_tag(path=AXE)
        res = s.page.evaluate("""async () => (await axe.run(document, {resultTypes: ['violations']})).violations
            .filter(v => ['serious', 'critical'].includes(v.impact))
            .map(v => v.id + ': ' + v.help + ' — ' + v.nodes.slice(0, 3).map(n => n.target.join(' ')).join(' | '))""")
        problems += [f"{view}: {r}" for r in res]
        s.close()
    assert problems == [], "\n".join(problems)


LONG_TASKS = """() => new Promise(done => {
  const slow = [];
  new PerformanceObserver(l => l.getEntries().forEach(e => slow.push(Math.round(e.duration)))).observe({type: 'longtask', buffered: true});
  setTimeout(() => done(slow), 2500);
})"""


@pytest.mark.parametrize("w,h", [WIDTHS[0], WIDTHS[1], WIDTHS[3]], ids=["desktop", "laptop", "phone"])
def test_big_library_fits_and_stays_quick(screen, big_apps, w, h):
    problems = []
    for view in VIEWS:
        s = screen(w, h, True, view, at=big_apps).open()
        problems += [f"{view}: {p}" for p in s.check()]
        if s.frame.is_visible("#moreBtn"):
            # scrolling near it loads the next models by itself, and it goes away once there are no more
            shown = "document.querySelectorAll('#results > *').length"
            before = s.frame.evaluate(shown)
            for _ in range(60):
                s.frame.evaluate("document.getElementById('more').scrollIntoView({block: 'center'})")
                s.page.wait_for_timeout(250)
                if s.frame.evaluate(shown) > before or not s.frame.is_visible("#moreBtn"):
                    break
            else:
                problems.append(f"{view}: scrolling to the end loaded nothing more")
            problems += [f"{view} (more): {p}" for p in s.check()]
        slow = s.frame.evaluate(LONG_TASKS)
        if max(slow, default=0) > 500:
            problems.append(f"{view}: froze for {max(slow)} ms")
        problems += s.errors
        s.close()
    assert problems == [], "\n".join(problems)


@pytest.mark.parametrize("w,h", [WIDTHS[0], WIDTHS[3]], ids=["desktop", "phone"])
@pytest.mark.parametrize("where", WHERE)
def test_open_a_models_folder(screen, apps, where, w, h):
    """Danny, 2026-12-28: "click on 'Open Folder' and it opens that folder in our own folder browser"."""
    if where == "shell" and not apps["pf"]:
        pytest.skip("no PrintFloor checkout")
    s = screen(w, h, True, "models", shell=where == "shell").open()
    f = s.frame
    f.wait_for_selector("#results .card")
    name = f.locator("#results .card h3").first.inner_text()
    f.fill("#q", name)
    s.page.wait_for_timeout(900)                          # it searches a moment after the typing stops
    assert "q=" in f.evaluate("location.search")
    s.press("#results > *:first-child")
    path = f.locator("#modelBody .where").first.inner_text()
    files = f.locator("#modelBody .files > li").count()
    if where == "alone":
        s.page.screenshot(path=f"/tmp/open-folder-{w}.png")
    s.press("#modelBody .open-folder")
    f.wait_for_selector("#crumbs button >> nth=1")
    here = path.replace("\\", "/").rstrip("/").split("/")[-1]
    assert f.locator("#crumbs button").last.inner_text() == here
    assert f.locator("dialog[open]").count() == 0 and f.input_value("#q") == ""
    assert f.locator("#results .file-card, #results .folder-card").count() >= min(files, 1)
    assert f.get_attribute('#viewSeg [data-view="folders"]', "aria-pressed") == "true" and s.check() == []
    if where == "alone":
        s.page.screenshot(path=f"/tmp/opened-folder-{w}.png")
    f.evaluate("history.back()")
    s.page.wait_for_timeout(900)
    assert f.input_value("#q") == name and f.locator("#results .card h3").count()
    assert f.is_hidden("#crumbs") and s.errors == []


def test_a_queue_app_with_rolls_brings_its_picker(screen, apps):
    """What it draws is its own; here only: it's asked for this file, a choice is sent, and without such an app nothing shows."""
    s = screen(1280, 900, shell=True).open()
    s.frame.evaluate("() => runSearch()")
    s.frame.wait_for_selector(".card, .model", timeout=10000)
    sent = []
    fake = """window.pfRolls = (el, o) => ({ clear() {}, load(p) { el.hidden = false; el.innerHTML = '<button type="button" class="btn sm">Pick</button>';
              el.dataset.path = p; el.firstChild.onclick = () => o.saved([{ hex: "#ff0000", key: "a" }]); } });"""
    s.page.route("**/queue/static/rollpick.js", lambda r: r.fulfill(body=fake, content_type="text/javascript"))
    s.page.route("**/queue/static/rollpick.css", lambda r: r.fulfill(body="", content_type="text/css"))
    s.page.route("**/queue/api/pq/rolls", lambda r: (sent.append((r.request.method, r.request.post_data_json)), r.fulfill(json={}))[-1])
    show = "async (n) => { const r = await (await fetch('api/search?q=Owl')).json(); showModel(r.groups.find((g) => g.files.some((f) => f.ext === '3mf'))); }"
    s.frame.evaluate(show)
    assert not s.frame.is_visible("#modelDlg .rp")
    s.frame.evaluate("document.querySelector('#modelDlg').close()")
    s.page.evaluate("() => { const was = pfShell.apps; pfShell.apps = () => [...was(), { key: 'queue', name: 'Queue' }]; }")
    s.frame.evaluate(show)
    s.frame.click("#modelDlg .rp button")
    s.frame.locator("text=Saved for this model").wait_for()
    assert sent == [("PUT", {"pasted": s.frame.get_attribute("#modelDlg .rp", "data-path"), "rolls": [{"hex": "#ff0000", "key": "a"}]})] and sent[0][1]["pasted"].startswith("Y:")
    assert s.errors == []


@pytest.mark.parametrize("w,h", [(1280, 900), (390, 844)])
def test_pictures_in_the_list_can_be_seen(screen, w, h):
    """40 px, and dark models on a dark page (2026-12-30: "I want to be able to see the thumbnails better")."""
    s = screen(w, h, dark=True, view="list").open()
    for _ in range(6):                                             # open every folder
        if not s.frame.evaluate("() => { const l = [...document.querySelectorAll('#tree .caret[aria-expanded=false]')]; l.forEach((c) => c.click()); return l.length; }"):
            break
        s.page.wait_for_timeout(400)
    pic = s.frame.locator("#tree button.tpic").first
    pic.scroll_into_view_if_needed()
    box = pic.bounding_box()
    assert box["width"] == box["height"] >= 72 and s.check() == []
    if os.environ.get("SHOTS"):
        s.page.screenshot(path=f"{os.environ['SHOTS']}/pl-list-{w}.png")
    pic.click()
    s.frame.locator("dialog[open] img").first.wait_for()
    assert s.errors == []


def test_filter_by_designer_and_holiday(screen):
    s = screen(1440, 900, True, "models", shell=True).open()
    f = s.frame
    f.wait_for_selector("#designer option:nth-child(2)", state="attached")
    who = f.locator("#designer option").all_inner_texts()
    assert who[0] == "All designers" and who[1].startswith("Unknown (")
    f.evaluate("document.querySelector('#summary').textContent = ''")
    f.select_option("#designer", "?")
    s.page.wait_for_timeout(700)
    assert f.inner_text("#summary").split()[0] == who[1].split("(")[1].rstrip(")")
    assert "Any holiday" in f.inner_text("#kind") or "Any holiday" in f.locator("#kind option").all_inner_texts()
    f.select_option("#designer", "")
    f.select_option("#kind", "holiday:Easter")
    s.page.wait_for_timeout(700)
    assert "No models match" in f.inner_text("#emptyTitle") and s.errors == []


def test_3d_never_shows_the_last_model(screen):
    """Another model's 3D view stayed on screen while the next one was being prepared (2026-12-31)."""
    s = screen(1440, 900, True, "models").open()
    f = s.frame
    f.evaluate("localStorage.setItem('pl.view3d', '1')")
    cards = f.locator('.card[data-kind="3mf"] .card-link')
    draws = """() => { const c = document.querySelector('.v3d-canvas canvas'); if (!c) return -1;
      const o = document.createElement('canvas'); o.width = 60; o.height = 60; const x = o.getContext('2d');
      return new Promise((done) => requestAnimationFrame(() => { x.drawImage(c, 0, 0, 60, 60); const d = x.getImageData(0, 0, 60, 60).data; let n = 0;
        for (let i = 3; i < d.length; i += 4) if (d[i] > 60) n++; done(n); })); }"""
    cards.nth(0).click()
    f.wait_for_selector(".v3d-status", state="hidden", timeout=30000)
    s.page.wait_for_timeout(600)
    assert f.evaluate(draws) > 20
    f.click("#modelDlg [data-close]")
    s.page.route("**/mesh*", lambda r: None)                            # the next one never arrives
    cards.nth(1).click()
    f.wait_for_selector(".v3d-status:not([hidden])")
    assert f.evaluate(draws) == 0
    s.page.unroute_all(behavior="ignoreErrors")
    f.evaluate("localStorage.removeItem('pl.view3d')")


def test_a_link_to_a_model_works_when_the_library_is_open_already(screen, apps):
    """PrintFloor's search opens a model in it: #/model/12?q=owl."""
    from .conftest import _api
    s = screen(1440, 900, True, "models", shell=True).open()
    to = _api(apps["pl"], "GET", "/api/find?q=dragon")["items"][0]["to"]
    s.page.evaluate("(to) => pfShell.open('library', to)", to)
    s.frame.wait_for_selector("#modelDlg[open]", timeout=5000)
    assert "ragon" in s.frame.inner_text("#modelTitle") and s.errors == []


@pytest.mark.parametrize("w,h", [(1280, 900), (390, 844)])
def test_a_file_goes_to_convert(screen, w, h):
    """Danny, 2027-01-01: "a Convert button next to Queue". Only for a 3MF, and only with PrintConvert in the menu."""
    s = screen(w, h, shell=True).open()
    f = s.frame
    show = "async (x) => { const r = await (await fetch('api/search?q=' + x)).json(); showModel(r.groups.find((g) => g.files.some((f) => f.ext === (x === 'part' ? 'stl' : '3mf')))); }"
    f.evaluate(show, "Owl")
    f.wait_for_selector("#modelDlg li.file")
    assert not f.locator('#modelDlg button:text-is("Convert")').count()
    f.evaluate("document.querySelector('#modelDlg').close()")
    s.page.evaluate("""() => { const was = pfShell.apps; pfShell.apps = () => [...was(), { key: 'queue', name: 'Queue' }, { key: 'pc', name: 'PrintConvert' }];
                       pfShell.open = (...a) => { window.opened = a; return true; }; }""")
    s.page.route("**/queue/static/rollpick.*", lambda r: r.fulfill(body="", content_type="text/css" if r.request.url.endswith("css") else "text/javascript"))
    f.evaluate(show, "part")
    f.wait_for_selector("#modelDlg li.file")
    assert not f.locator('#modelDlg button:text-is("Convert")').count()
    f.evaluate("document.querySelector('#modelDlg').close()")
    f.evaluate(show, "Owl")
    b = f.locator('#modelDlg li.file button:text-is("Convert")').first
    b.scroll_into_view_if_needed()
    assert f.locator("#modelDlg li.file").first.locator("button").all_inner_texts()[-2:] == ["+ Queue", "Convert"] and s.check() == []
    s.page.screenshot(path=f"/tmp/convert-{w}.png")
    b.click()
    key, route = s.page.evaluate("window.opened")
    assert key == "pc" and route.startswith("#/from?url=%2Flibrary%2Fapi%2Ffiles%2F") and ".3mf" in route
    assert not f.locator("dialog[open]").count() and s.errors == []
