"""The build's two startup checks stay off the user's desktop, including the first-run setup."""

import shutil
import tempfile
import time
from pathlib import Path

import gpu_queue
from common import masked

from . import oneshot_measure_app as product, oneshot_state, specs


def private_desktop(root: Path, name: str):
    import desktop_session

    return desktop_session.look(root, name, disposable=True, own=True)


def serving(path, run, spec, plan, env, hide, halt) -> str:
    """At the build's gate: the backend starts and answers its health address, or why not."""

    try:
        log = Path(tempfile.mkdtemp(prefix="oneshot-serve-")) / "serve.log"
        try:   # a server launch: its GPU place and lease first, the floor too, before its deadline starts
            for again in (False, True):   # a PC program's first-run setup run to its end, then a start setting up nothing
                with gpu_queue.launched("serve_check", halt, say=lambda line: specs.note(run, line),
                                        **plan.get("resources", {})) as holder, \
                        product.started(spec, plan, path, {**env, product.MODE: "auto"}, halt, log, hide, "auto",
                                        holder=holder, desktop=private_desktop):
                    oneshot_state.settled(halt, again)
                if not getattr(halt, "members", None):
                    break   # a backend keeps no setup to do again
        finally:
            error = None
            for _ in range(40):   # a file the ended backend held a moment ago: Windows lets it go shortly
                try:
                    shutil.rmtree(log.parent)
                    break
                except FileNotFoundError:
                    break
                except OSError as exc:
                    error = exc
                    time.sleep(0.25)
            if log.parent.exists():   # never left quietly: the owner's, not the build's (`RuntimeError`)
                raise RuntimeError(f"빌드 검사의 임시 로그 폴더 `{log.parent}` 를 지우지 못했다"
                                   f"{f' ({type(error).__name__}: {error})' if error else ''} — 손으로 지운 뒤 [재개]를 누른다")
    except ValueError as exc:
        return masked(str(exc), hide)
    if specs.dirty(path):   # the HEAD the build passed is the one measured, so the tree stays as committed
        return "백엔드를 띄우자 작업트리가 바뀌었다 — 백엔드가 쓰는 파일(데이터베이스, 로그)은 .gitignore 에 둔다"
    specs.note(run, "PC 프로그램이 떠서 상태 주소에 답했다" if "app" in plan else "백엔드가 화면 없이 떠서 상태 주소에 답했다")
    return ""
