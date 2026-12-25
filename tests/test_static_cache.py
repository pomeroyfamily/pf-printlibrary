"""Static files must be revalidated, so an update never mixes a new page with old cached CSS/JS."""
import re

import pytest
from fastapi.testclient import TestClient


@pytest.mark.parametrize("name", ["theme.css", "app.css", "app.js", "theme.js"])
def test_static_files_are_revalidated(client, name):
    r = client.get(f"/static/{name}")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    again = client.get(f"/static/{name}", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304


def test_no_outside_fonts(client):
    page = client.get("/").text
    assert "fonts.googleapis" not in page and "fonts.gstatic" not in page
    assert "static/theme.css" in page


def test_page_files_are_kept_and_small(client):
    page = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert page.headers["content-encoding"] == "gzip" and page.headers["cache-control"] == "no-cache"
    urls = re.findall(r'(?:src|href)="(/?static/[^"]+\.(?:js|css)\?v=\w+)"', page.text)
    assert len(urls) >= 5
    for u in ("/" + u.lstrip("/") for u in urls):
        assert "immutable" in client.get(u).headers["cache-control"], u
        # another version's address isn't kept: after going back a version it would hold the wrong file
        assert client.get(re.sub(r"v=\w+", "v=0000000000", u)).headers["cache-control"] == "no-cache"
