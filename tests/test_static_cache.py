"""Static files must be revalidated, so an update never mixes a new page with old cached CSS/JS."""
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
