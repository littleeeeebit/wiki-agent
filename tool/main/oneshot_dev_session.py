"""Inspection credentials and owned windows shared by launches and teardown."""

import secrets
import time
from contextlib import contextmanager
from urllib.parse import quote

from .oneshot_chapter_engine import run_folder
from .oneshot_omm_triage import latest
from .oneshot_serve_check import dev_url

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
    latest_dir = str(run_folder(base / "measure", latest(spec["oneshot"])) or "")
    env.pop("ONESHOT_DEV_LOCK_HASH", None)
    env.update(ONESHOT_DEV_UI="1", ONESHOT_STAGE_OUT=str(raw / "stages"),
               ONESHOT_STAGE_CACHE_DIR=str(base / "stage-cache"), ONESHOT_LATEST_MEASURE_DIR=latest_dir,
               ONESHOT_FEEDBACK_URL=f"http://127.0.0.1:{port}/api/oneshot/spec/{quote(repo, safe='')}/chapters/feedback",
               ONESHOT_FEEDBACK_TOKEN=token)
    public = dict(open=True, url=dev_url(plan), head=spec["oneshot"]["built_head"],
                  latest_measure_dir=latest_dir, attached_to_measurement=attached)
    entry = dict(public=public, hide=hide, token=token, expires=time.monotonic() + 4 * 3600)
    sessions[repo] = entry
    try:
        yield
    finally:
        if sessions.get(repo) is entry:
            sessions.pop(repo)
        env.pop(TOKEN, None)


def close(repo):
    if window := windows.get(repo):
        window["halt"].flag()
        window["thread"].join()
        windows.pop(repo, None)


def shutdown():
    for repo in list(windows):
        close(repo)
