"""Local HTTP servers owned by a single test."""

from contextlib import contextmanager
from threading import Thread


@contextmanager
def serving(server):
    """Join the listener and release its port even if setup or an assertion fails."""
    with server:
        # shutdown waits for serve_forever's next poll (half a second by default).
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()
