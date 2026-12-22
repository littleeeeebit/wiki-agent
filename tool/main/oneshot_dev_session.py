"""Inspection credentials and owned windows shared by launches and teardown."""

import secrets
import threading
import time
from contextlib import contextmanager
from urllib.parse import quote

from .oneshot_chapter_engine import current_folders, run_folder
from .oneshot_omm_triage import latest
from .oneshot_serve_check import dev_url

registry = threading.Lock()
port = 8787
windows = {}
sessions = {}
TOKEN = "ONESHOT_FEEDBACK_TOKEN"


def masks(repo):
    entry = sessions.get(repo)
    return entry["hide"] if entry else {}


@contextmanager
def session(spec, plan, env, hide, raw, attached, base):
    if "app" not in plan and "serve" not in plan and not plan.get("dev_ui"):
        yield
        return
    repo = spec["repo"]
    token = secrets.token_urlsafe(32)
    hide[token] = TOKEN
    o = spec["oneshot"]
    root = base / "measure"
    folders = current_folders(root, o, "measures", "cut_measures", "stage_tests")
    latest_dir = str(next((path for _, path in folders), None) or run_folder(root, latest(o)) or "")
    env.pop("ONESHOT_DEV_LOCK_HASH", None)
    env.update(ONESHOT_DEV_UI="1", ONESHOT_STAGE_OUT=str(raw / "stages"),
               ONESHOT_STAGE_CACHE_DIR=str(base / "stage-cache"), ONESHOT_LATEST_MEASURE_DIR=latest_dir,
               ONESHOT_FEEDBACK_URL=f"http://127.0.0.1:{port}/api/oneshot/spec/{quote(repo, safe='')}/chapters/feedback",
               ONESHOT_FEEDBACK_TOKEN=token)
    public = dict(open=True, url=dev_url(plan), head=spec["oneshot"]["built_head"],
                  latest_measure_dir=latest_dir, attached_to_measurement=False)
    entry = dict(public=public, hide=hide, token=token, expires=time.monotonic() + 4 * 3600)
    with registry:
        sessions[repo] = entry
    try:
        yield entry
    finally:
        with registry:
            if sessions.get(repo) is entry:
                sessions.pop(repo)
        env.pop(TOKEN, None)


def close(repo, entry=None):
    with registry:
        if entry is not None and sessions.get(repo) is not entry:
            return
        window = windows.pop(repo, None)
        if not window:
            return
        window["halt"].flag()
    window["thread"].join()


def shutdown():
    with registry:
        repos = list(windows)
    for repo in repos:
        close(repo)
