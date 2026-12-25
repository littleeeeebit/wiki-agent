"""Whether a request comes from this PC.

One leaf module the server, the companion and the oneshot routes share, so none of them has to import another.
"""

from __future__ import annotations

from urllib.parse import urlsplit

LOCAL = {"127.0.0.1", "localhost"}


def local(request) -> bool:
    """A request whose Host names this PC and that no proxy forwarded.

    Cloudflared overwrites Host with HOST. Forwarded requests never acquire the unauthenticated desktop's
    privileges, even with a forged local Host."""

    try:
        return urlsplit("//" + request.headers.get("host", "")).hostname in LOCAL and not any(
            name in request.headers for name in ("cf-connecting-ip", "x-forwarded-for", "x-forwarded-host"))
    except ValueError:
        return False
