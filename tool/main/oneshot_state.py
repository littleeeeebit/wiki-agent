"""What the PC program is doing, read by the server rather than trusted to a prompt (owner, 2026-12-02).

A program that failed and sat still kept a measurement waiting for half an hour, and the rules the build was told
were not followed. So the program must keep `{data}/oneshot-state.json`, and the server enforces it:

    {"ready": true | false,
     "tasks": [{"id": "setup/runner-speaker3d", "state": "running" | "done" | "failed", "attempt": 1,
                "pid": 1234 | null, "progress": 0, "error": "<original text, when failed>"}]}

`ready` is true once first-run setup is over and the program can do its work. Each task the program runs (a
setup step, a runner's install, a pipeline stage) is listed while it runs and after; `progress` is a counter of
work done (bytes, items) that grows while it works; `failed` means the program gave up, with the original error.

- A launch whose program answers its health address with no valid state file fails (`problem`).
- The build check waits, with no bound on time, until `ready` (`ready`): a repair is checked by the server
  running first-run setup to its end on the data folder already set up, not by the build's word.
- While the program runs, `Watch` cuts at once on a failed task, on a running task whose process is gone, or on a
  state file that stays unreadable; and on a running task whose counter did not move while its own processes did
  nothing for `QUIET_SECONDS`, however busy the rest of the program is. In the server's own measurement it also
  cuts when the program and the script together did nothing that long (`tree`).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from common.file_lock import shared_reader

STATE = "oneshot-state.json"
STATES = ("running", "done", "failed")
QUIET_SECONDS = 5 * 60   # nothing at all happening this long is a stop, however long the work may take
SAMPLE_SECONDS = 30
BUSY_CPU, BUSY_IO = 0.05, 1024 * 1024   # a share of one core, and bytes read or written, in one sample
REDONE_BYTES, REDONE_ENTRIES = 100 * 1024 * 1024, 1000   # a set-up folder's start: logs and state, never an install


def snapshot_text(path: Path, limit: int | None = None) -> str:
    """Release the live snapshot before decoding or parsing it."""
    with open(path, "rb", opener=shared_reader) as stream:
        raw = stream.read(limit + 1 if limit is not None else -1)
    if limit is not None and len(raw) > limit:
        raise ValueError("State snapshot exceeds size limit")
    return raw.decode("utf-8")


def read(data: Path) -> tuple[dict | None, str]:
    """The state file as the schema says, or why not, in the owner's words."""

    try:
        value = json.loads(snapshot_text(data / STATE))
    except FileNotFoundError:
        return None, f"PC 프로그램이 `{{data}}/{STATE}` 를 쓰지 않았다 — 하고 있는 작업과 준비 상태를 그 파일에 적는다"
    except (OSError, ValueError) as exc:
        return None, f"`{{data}}/{STATE}` 를 읽지 못했다 ({type(exc).__name__}) — 통째로 새 파일에 쓰고 바꿔 넣는다"
    if not isinstance(value, dict) or not isinstance(value.get("ready"), bool) \
            or not isinstance(tasks := value.get("tasks"), list):
        return None, f"`{STATE}` 는 ready(true/false)와 tasks(목록)를 담은 객체다"
    for t in tasks:
        if not (isinstance(t, dict) and isinstance(t.get("id"), str) and t["id"].strip()
                and t.get("state") in STATES and type(t.get("attempt")) is int and t["attempt"] >= 1
                and (t.get("pid") is None or type(t.get("pid")) is int) and type(t.get("progress")) is int
                and t["progress"] >= 0 and (t["state"] != "failed" or isinstance(t.get("error"), str)
                                            and t["error"].strip())):
            return None, (f"`{STATE}` 의 작업은 id, state(running/done/failed), attempt(1 이상), pid(정수나 null), "
                          f"progress(0 이상 정수), 실패면 error(오류 원문)를 담는다: {json.dumps(t, ensure_ascii=False)[:200]}")
    return value, ""


def problem(data: Path) -> str:
    return read(data)[1]


def _counters(pids: set[int]) -> dict[int, tuple[float, int]]:
    import psutil   # `requirements-chat.txt`, read already by the launch (`oneshot_measure_app`)
    out = {}
    for pid in pids:
        try:
            p = psutil.Process(pid)
            with p.oneshot():
                cpu, io = sum(p.cpu_times()[:2]), p.io_counters()
            out[pid] = (cpu, io.read_bytes + io.write_bytes)
        except (psutil.Error, OSError):
            continue   # gone, or not ours to read: what is left still tells
    return out


def _tree(pid: int) -> set[int]:
    import psutil
    try:
        return {pid, *(c.pid for c in psutil.Process(pid).children(recursive=True))}
    except psutil.Error:
        return set()


def _busy(was: dict, now: dict, span: float) -> tuple[bool, str]:
    cpu = sum(c - was[p][0] for p, (c, _) in now.items() if p in was)
    io = sum(b - was[p][1] for p, (_, b) in now.items() if p in was)
    return bool(now.keys() - was.keys()) or cpu > BUSY_CPU * span or io > BUSY_IO, \
        f"CPU {cpu:.1f}초 · 입출력 {io // 1024}KB / {span:.0f}초"


class Watch:
    """`runtime.gate`'s `stalled`, or the build check's loop: asked about once a second (with the script's pid, or
    `None`), it samples every `SAMPLE_SECONDS` and returns why to cut, or empty. `members` lists the program's
    processes (`owned_job`); `tree` adds the whole-program-and-script stop, for the server's own measurement."""

    def __init__(self, members, data: Path, tree: bool) -> None:
        self.members, self.data, self.whole = members, data, tree
        self.at, self.bad, self.last = 0.0, 0, None
        self.tasks: dict[str, tuple] = {}   # id -> (progress, attempt, counters, quiet since)
        self.since = None
        self.state: dict | None = None
        self.gone: set[tuple[str, int]] = set()   # running tasks whose process was missing at the last sample

    def __call__(self, script: int | None = None) -> str:
        now = time.monotonic()
        if now - self.at < SAMPLE_SECONDS:
            return ""
        span, self.at = now - self.at, now
        state, why = read(self.data)
        if why:   # one torn read is forgiven; two in a row are not
            self.bad += 1
            return why if self.bad >= 2 else ""
        self.bad, self.state = 0, state
        import psutil
        seen, gone = {}, set()
        for t in state["tasks"]:
            if t["state"] == "failed":
                return f"PC 프로그램이 작업 `{t['id']}` 이 {t['attempt']}번째 시도에서 실패했다고 적었다: {t['error'].strip()}"
            if t["state"] != "running":
                continue
            if t["pid"] is not None and not psutil.pid_exists(t["pid"]):
                # One sample is a race (vtuber-ko-dub 12-02 15:38: uv had just exited, the step not yet moved on, and
                # cutting it there cost a 50-minute install); still named a sample later, the process is gone.
                if (t["id"], t["pid"]) in self.gone:
                    return f"PC 프로그램이 작업 `{t['id']}` 을 하고 있다고 적었지만 그 프로세스 {t['pid']} 가 없다"
                gone.add((t["id"], t["pid"]))
                continue
            counters = _counters(_tree(t["pid"])) if t["pid"] is not None else {}
            was = self.tasks.get(t["id"])
            moved = was is None or (t["progress"], t["attempt"]) != was[:2]
            busy, said = _busy(was[2], counters, span) if was and t["pid"] is not None else (False, "프로세스 없음")
            quiet = now if moved or busy else was[3]
            seen[t["id"]] = (t["progress"], t["attempt"], counters, quiet)
            if now - quiet >= QUIET_SECONDS:
                return (f"PC 프로그램의 작업 `{t['id']}` 이 {QUIET_SECONDS // 60}분 동안 진행값({t['progress']})도 "
                        f"그 프로세스의 일({said})도 없다 — 다른 작업이 돌아도 이 작업은 멈췄다")
        self.tasks, self.gone = seen, gone
        return self.tree(script, now, span) if self.whole else ""

    def tree(self, script: int | None, now: float, span: float) -> str:
        pids = {m["pid"] for m in self.members() if m.get("pid")} | (_tree(script) if script else set())
        was, self.last = self.last, _counters(pids)
        if was is None:
            self.since = now
            return ""
        busy, said = _busy(was, self.last, span)
        if busy:
            self.since = now
            return ""
        if now - self.since < QUIET_SECONDS:
            return ""
        return (f"PC 프로그램과 측정 스크립트가 {QUIET_SECONDS // 60}분 동안 아무 일도 하지 않았다 (마지막 {said}, 새 "
                "프로세스 없음) — 프로그램이 실패를 알리지 않고 멈췄거나 스크립트가 오지 않을 일을 기다린다")


def settled(halt, again: bool = False) -> None:
    """The build check's: `ready` for the PC program the launch left on `halt` (`oneshot_measure_app.running`);
    nothing for a backend, which keeps no state file. `again`, a second launch on the folder the first one set up:
    setup that wrote anything like an install since that launch started is refused (`redone`)."""

    if getattr(halt, "members", None):
        ready(halt, halt.members, halt.finished, halt.data)
        if again and (why := redone(halt.data, halt.started)):
            raise ValueError(why)


def redone(data: Path, since: float) -> str:
    """Why a start on a folder already set up did setup's work again, or empty (owner, 2026-12-02: every setup
    removed and installed six Python environments again, fifty minutes each time). Files and folders under `data`
    made or changed since `since` are counted, a folder by when it was made: a hard-linked install keeps its
    files' times, not its folders'."""

    count, size, where, stack = 0, 0, {}, [data]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for e in entries:
            try:
                st, folder = e.stat(follow_symlinks=False), e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if folder:
                stack.append(Path(e.path))
            if max(0 if folder else st.st_mtime, getattr(st, "st_birthtime", st.st_ctime)) < since:
                continue
            count, size = count + 1, size + (0 if folder else st.st_size)
            top = "/".join(Path(e.path).relative_to(data).parts[:3])
            where[top] = where.get(top, 0) + 1
    if size < REDONE_BYTES and count < REDONE_ENTRIES:
        return ""
    most = ", ".join(f"`{k}` {n}개" for k, n in sorted(where.items(), key=lambda kv: -kv[1])[:5])
    return (f"첫 실행 준비가 끝난 데이터 폴더로 다시 띄웠더니 준비를 또 했다: 파일·폴더 {count}개, {size // 2**20} MB를 "
            f"새로 쓰거나 바꿨다 ({most}) — 바뀐 것이 없으면 설치·다운로드 없이 바로 ready 가 돼야 한다")


def ready(halt, members, finished, data: Path) -> None:
    """Until the program says `ready`, watched as a measurement is (`Watch`, the program alone for the whole-tree
    stop: a program not ready and doing nothing waits for nothing), with no bound on time; `ValueError` says why
    it stopped."""

    watch = Watch(members, data, tree=True)
    while True:
        if halt.is_set():
            raise ValueError("사람이 멈췄다")
        if finished():
            raise ValueError("첫 실행 준비가 끝나기 전에 PC 프로그램이 끝났다")
        if why := watch():
            raise ValueError(f"첫 실행 준비가 끝나지 않았다 — {why}")
        if watch.state and watch.state["ready"]:
            return
        time.sleep(1)
