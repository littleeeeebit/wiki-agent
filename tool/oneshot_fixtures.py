"""Shared helpers for the isolated budget application used in oneshot tests."""

from functools import cache
import subprocess

import pytest

from main import oneshot, specs


def git(tree, *args):
    return subprocess.run(["git", *args], cwd=tree, check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout.strip()


def write(tree, name, text):
    (tree / name).parent.mkdir(parents=True, exist_ok=True)
    (tree / name).write_text(text, encoding="utf-8")


def spec() -> dict:
    return specs.load("budget", oneshot.BRANCH)


def o() -> dict:
    return spec()["oneshot"]


def shot(n, name):
    return f"/look/{n}/{name}"


# Cache only successful probes. Each scenario still uses its own browser state.
@cache
def playwright_or_skip():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
    except Exception as exc:   # no package or no browser on this machine
        pytest.skip(f"Playwright 가 없다 — {exc}")
