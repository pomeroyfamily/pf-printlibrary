"""Request guard, same approach as PF PrintFloor. Print Library has no login (keep it on the home network /
Tailscale), but other web pages you visit must not be able to drive it:

* Host check: IP addresses, localhost, single-label names and *.local / *.lan / *.ts.net style names, plus
  PL_ALLOWED_HOSTS. Stops DNS-rebinding.
* Cross-site writes (POST/PUT/DELETE from another site) are refused.
* Security headers on every response, and a content security policy for the page.
"""
from __future__ import annotations

import ipaddress
from typing import Iterable
from urllib.parse import urlsplit

LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".intranet", ".private",
                  ".localhost", ".ts.net")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

PAGE_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' https://fonts.googleapis.com",
    "font-src https://fonts.gstatic.com",
    "img-src 'self' data:",
    "connect-src 'self'",
    "frame-ancestors 'self'",              # shown inside PrintFloor (same address), never by other sites,
    "base-uri 'none'",
    "form-action 'self'",
    "object-src 'none'",
]).encode()


def split_host(host: str) -> str:
    host = (host or "").strip().lower()
    if host.startswith("["):
        return host[1:host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def host_allowed(host: str, extra: Iterable[str] = ()) -> bool:
    h = split_host(host)
    if not h:
        return False
    for pat in extra:
        if pat == "*" or pat == h or (pat.startswith("*.") and h.endswith(pat[1:])):
            return True
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        pass
    return h == "localhost" or "." not in h or h.endswith(LOCAL_SUFFIXES)


class Guard:
    def __init__(self, app, extra_hosts: Iterable[str] = ()):
        self.app = app
        self.extra = [h.lower() for h in extra_hosts]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host = headers.get("host", "")
        if not host_allowed(host, self.extra):
            return await self._refuse(send, 421, (
                f"Print Library doesn't answer to the name {split_host(host)!r}. If that's your own address, "
                f"add it to PL_ALLOWED_HOSTS in the compose file."))
        if scope["method"] not in SAFE_METHODS and self._cross_site(headers):
            return await self._refuse(send, 403, "Refused: a request from another website.")

        async def send_with_headers(msg):
            if msg["type"] == "http.response.start":
                h = list(msg.get("headers", []))
                names = {k.lower() for k, _ in h}
                h += [(k, v) for k, v in (
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"SAMEORIGIN"),
                    (b"referrer-policy", b"same-origin"),
                ) if k not in names]
                ctype = next((v for k, v in h if k.lower() == b"content-type"), b"")
                if ctype.startswith(b"text/html") and b"content-security-policy" not in names:
                    h.append((b"content-security-policy", PAGE_CSP))
                msg = {**msg, "headers": h}
            await send(msg)
        await self.app(scope, receive, send_with_headers)

    @staticmethod
    def _cross_site(headers: dict) -> bool:
        sfs = headers.get("sec-fetch-site")
        if sfs:
            return sfs not in ("same-origin", "none")
        origin = headers.get("origin")
        if not origin or origin == "null":
            return origin == "null"
        return urlsplit(origin).netloc.lower() != headers.get("host", "").lower()

    @staticmethod
    async def _refuse(send, status: int, text: str):
        body = text.encode()
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode()),
            (b"x-content-type-options", b"nosniff")]})
        await send({"type": "http.response.body", "body": body})
