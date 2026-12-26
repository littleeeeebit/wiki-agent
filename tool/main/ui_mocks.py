"""Loopback-only browser responses scoped to one owned application launch."""

import json
import mimetypes
import re
from contextlib import contextmanager
from contextvars import ContextVar
from fnmatch import fnmatchcase
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlsplit

FIXTURE = "/__ui_fixture__/"
LOCAL = {"127.0.0.1", "localhost", "::1"}
_current = ContextVar("ui_application", default=None)


def relative(name):
    return (isinstance(name, str) and bool(name.strip()) and not PureWindowsPath(name).anchor
            and not any(p.rstrip() == ".." for p in PureWindowsPath(name).parts)
            and ":" not in name and "\0" not in name)


def valid(item):
    if not isinstance(item, dict):
        return False
    key = "ws" if "ws" in item else "url"
    if not isinstance(item.get(key), str) or not item[key].strip():
        return False
    if key == "ws":
        return len(item) == 1
    status = item.get("status", 200)
    method = item.get("method", "GET")
    mime = item.get("content_type", "text/plain")
    return (not item.keys() - {"url", "method", "content_type", "status", "file", "body", "json"}
            and len(item.keys() & {"file", "body", "json"}) == 1
            and isinstance(method, str) and bool(re.fullmatch(r"[A-Za-z]+|\*", method))
            and type(status) is int and 100 <= status <= 599
            and isinstance(mime, str) and bool(mime.strip()) and not re.search(r"[\r\n\0]", mime)
            and isinstance(item.get("body", ""), str)
            and ("file" not in item or relative(item["file"]) and not re.search(r"\s", item["file"])))


def byte_count(lists):
    return len(json.dumps(lists, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())


def file_response(root: Path, name: str):
    if relative(name):
        try:
            file = (root / name).resolve(strict=True)
            if file.is_relative_to(root) and file.is_file():
                return {"body": file.read_bytes(), "content_type": mimetypes.guess_type(file.name)[0]
                        or "application/octet-stream"}
        except (ValueError, OSError, RuntimeError):
            pass
    return {"status": 403, "body": "Forbidden"}


@contextmanager
def session(tree, mocks, api_url=None):
    # All widths, including the second browser, share this launch. Concurrent runs stay isolated.
    token = _current.set((tree.resolve(), mocks, api_url))
    try:
        yield
    finally:
        _current.reset(token)


def matches(url, pattern):
    parts = urlsplit(url)
    path = parts.path + ("?" + parts.query if parts.query else "")
    return parts.hostname in LOCAL and fnmatchcase(path if pattern.startswith("/") else url, pattern)


def _local_request(req, fixture):
    # Classic script and image requests may omit both Origin and Referer.
    try:
        if any(urlsplit(req.headers[k]).hostname not in LOCAL for k in ("origin", "referer") if k in req.headers):
            return False
        if urlsplit(req.url).hostname not in LOCAL or fixture and req.is_navigation_request():
            return False
        frame = req.frame
        if req.is_navigation_request() and frame.parent_frame is None and frame.url in ("", "about:blank"):
            return True
        while frame and frame.url in ("", "about:blank"):
            frame = frame.parent_frame
        return frame is not None and urlsplit(frame.url).hostname in LOCAL
    except Exception:  # A frame can disappear before Playwright resolves its owner.
        return False


def trace_empty(trace, method, url, response):
    if len(trace) >= 16 or response.get("status", 200) >= 400 or "json" not in response.get("content_type", "").lower():
        return
    body = response.get("body")
    limit = 256 * 1024
    if not isinstance(body, (str, bytes)) or len(body) > limit:
        return
    try:
        if isinstance(body, bytes):
            body = body.decode("utf-8")
        elif len(body.encode("utf-8")) > limit:
            return
        value = json.loads(body)
    except (ValueError, RecursionError):
        return
    fields = [k[:80] for k, v in value.items() if v == []] if isinstance(value, dict) else []
    if fields or value == []:
        entry = {"endpoint": f"{method} {urlsplit(url).path[:200]}", "empty_fields": fields[:12] or ["$"]}
        if entry not in trace:
            trace.append(entry)


def uses_fixture(script: str | None) -> bool:
    return bool(script and ("$ui.fixture" in script or FIXTURE in script))


def install(page, origin, route_mocks=(), *, trace=None, fixture: bool = True):
    origin = origin.rstrip("/")
    current = _current.get()
    if current is None or urlsplit(origin).hostname not in LOCAL:
        return None
    root, global_mocks, api_url = current
    http = []
    for item in [*global_mocks, *route_mocks]:
        if "ws" in item:
            page.route_web_socket(lambda url, pattern=item["ws"]: matches(url, pattern), lambda ws: None)
        else:
            http.append(item)
    # Even a route that never matches disables Chromium's HTTP cache.
    if not http and not fixture:
        return api_url

    def respond(route):
        req = route.request
        fixture = req.url.startswith(origin + FIXTURE)
        if not _local_request(req, fixture):
            return route.fallback()
        if fixture:
            name = unquote(urlsplit(req.url).path[len(FIXTURE):])
            return route.fulfill(**file_response(root, name))
        headers = req.headers
        source = headers.get("origin", origin)
        method = headers.get("access-control-request-method", req.method).upper()
        for item in reversed(http):
            if item.get("method", "GET").upper() not in ("*", method) or not matches(req.url, item["url"]):
                continue
            cors = {"access-control-allow-origin": source, "access-control-allow-credentials": "true",
                    "access-control-allow-methods": method,
                    "access-control-allow-headers": headers.get("access-control-request-headers", "*")}
            if req.method == "OPTIONS":
                return route.fulfill(status=204, headers=cors)
            if "file" in item:
                response = file_response(root, item["file"])
            elif "json" in item:
                response = {"body": json.dumps(item["json"]), "content_type": "application/json"}
            else:
                response = {"body": item["body"], "content_type": "text/plain"}
            response.setdefault("status", item.get("status", 200))
            if "content_type" in item:
                response["content_type"] = item["content_type"]
            route.fulfill(headers=cors, **response)
            if trace is not None:
                trace_empty(trace, method, req.url, response)
            return
        return route.fallback()

    page.route(re.compile(r"^https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?/") if http
               else origin + FIXTURE + "**", respond)
    return api_url
