"""A single thread owns the shared Playwright browser."""

import atexit
import contextlib
import queue
import threading
from concurrent.futures import Future

IDLE_TTL = 300.0
_lock = threading.Lock()
_queue = None
_thread = None
_stop = object()


def _serve(tasks):
    playwright = browser = None
    while True:
        try:
            job = tasks.get(timeout=IDLE_TTL)
        except queue.Empty:
            job = None
        if job is None or job is _stop:
            if browser:
                with contextlib.suppress(Exception):
                    browser.close()
            if playwright:
                with contextlib.suppress(Exception):
                    playwright.stop()
            if job is _stop:
                return
            with _lock:
                if tasks.empty():
                    global _queue, _thread
                    _queue = _thread = None
                    return
            playwright = browser = None
            continue
        fn, result = job
        try:
            for attempt in range(2):
                if browser is None or not browser.is_connected():
                    from playwright.sync_api import sync_playwright

                    if playwright:
                        with contextlib.suppress(Exception):
                            playwright.stop()
                    playwright = sync_playwright().start()
                    browser = playwright.chromium.launch(headless=True)
                try:
                    result.set_result(fn(browser))
                    break
                except Exception:
                    if attempt or browser.is_connected():
                        raise
                    browser = None
        except BaseException as exc:
            result.set_exception(exc)


def run(fn):
    global _queue, _thread
    result = Future()
    with _lock:
        if _thread is None:
            _queue = queue.Queue()
            _thread = threading.Thread(target=_serve, args=(_queue,), daemon=True, name="ui-browser")
            _thread.start()
        _queue.put((fn, result))
    return result.result()


def close(wait=True):
    global _queue, _thread
    with _lock:
        thread = _thread
        if thread:
            _queue.put(_stop)
            _queue = _thread = None
    if wait and thread and thread is not threading.current_thread():
        thread.join()
    return thread


atexit.register(close)
