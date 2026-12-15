"""release_api — the repository screen's release card and its button (`docs/plans/release/0-overview.md`, step 5).

The card reads what a press would do: the last production version, how many commits `main` is ahead of it, and
the version each choice would publish, from the one selector the attempt uses (`release.version`). Before the
first production release it shows the seed and offers no choice.

The publish button is the one entry point that publishes (`press`): it publishes the version the card showed,
through `release_publish.publish`, off the request, and the card follows the attempt in the ledger. Builds,
repairs and the key share this Windows account; the person chose that on 2026-11-19, since every repository is
theirs. The test build button runs the unpublished rehearsal (`release_rehearsal.rehearse`): two builds of
origin's `main`, the commit the card shows, signed with a disposable test key and checked, with a source failure
handed to a repair task as a press's would be. One project runs one of the two at a time.
"""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path

from common import errorlog
from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse

from . import channels, release, release_package, release_publish, release_rehearsal, release_repair, runtime
from . import release_detect, release_setup
from . import github_release as gh

router = APIRouter()

REF = "origin/main"   # what the card pins and what the test build builds
SHUTDOWN_WAIT = 120   # seconds a closing server gives a stopped test build to remove its checkout and keys

_runs: dict[str, dict] = {}   # project name -> its rehearsal: the running one, or the last one's summary
_presses: dict[str, dict] = {}   # project name -> this server's last press: running, or how it ended
_sweep: list[dict] = []   # this lifespan's startup sweep (`recover`): its halt and its thread
_settled = [0]   # how many presses and sweeps have ended in this process: a card read across one is read again
_lock = threading.Lock()
_configures: set[threading.Event] = set()
_deadline: list[float] = []   # when shutdown stops waiting: set by its first `close_all`, kept by any later one
# Every snapshot of a run carries `boot`, a fresh random name for each server lifespan, and `rev`, the run's
# change within it. Only `rev`s of one boot are compared; the card treats another boot as a new server and starts
# over, so no order between servers, clocks or stored counters is ever needed.
_boot = [secrets.token_hex(6)]   # renamed whenever a lifespan takes ownership (`recover`)
_revs: dict[str, int] = {}   # project name -> the last `rev` its runs were given in this process


def _rev(name: str) -> int:
    """The next `rev` of `name`'s runs, stamped on every change of one, so the card keeps the newest state
    whatever order answers arrive in. Called under `_lock`."""

    _revs[name] = _revs.get(name, 0) + 1
    return _revs[name]


def _repo(name: str) -> Path:
    repo = channels.repo_for(name)
    if repo is None:
        raise HTTPException(404, f"`{name}` 은 이 서버가 아는 프로젝트가 아니다")
    return repo


def _choices(listed, taken, prior, first, kinds):
    shapes = [release_publish._shape(r) for r in listed]
    versions, refused = {}, {}
    for bump in release.BUMPS if prior else (None,):
        try:
            versions[bump or "first"] = release.version(shapes, taken, bump, first, kinds)
        except ValueError as exc:
            refused[bump or "first"] = str(exc)
    return versions, refused


def card(repo: Path) -> dict:
    """What the card shows for `repo`, read from origin's `main` and the repository's GitHub Releases. A choice
    whose version Android cannot carry is shown with why, beside the choices that remain."""

    name = release.remote(repo)
    sha = release.pin(repo, REF)
    detection = release_detect.detect(repo, sha)
    try:
        cfg = release.settings(repo, sha)
        first = release.seed(repo, sha, cfg["version_source"])
    except release.NoReleaseSettings:
        cfg = None
    except ValueError:
        if detection["status"] != "partial_drift":
            raise
        cfg = None
    slug = gh.slug(name)
    listed = gh.releases(slug)
    prior = release_publish.latest(listed)
    since = None
    if prior:
        try:
            since = gh.tag(slug, prior["tag_name"])
        except gh.Failed as exc:
            if not exc.transient:
                raise
            # The count and draft history may be unavailable. Version checks still require gh.tags.
        count = ahead(repo, since, sha) if since else None   # a listed release whose tag is gone: unknown
    else:
        count = ahead(repo, None, sha)
    attempts = release_publish.ledger(name)["attempts"]
    info = {"detection": detection, "setup_task": public_task(release_setup.active(repo.name)),
            "remote": name, "sha": sha, "last": prior and prior["tag_name"], "ahead": count,
            "attempt": public_attempt(attempts[-1]) if attempts else None, "key": key(name)}
    if detection["status"] in release_detect.NEEDS_SETUP:
        cell = release_repair.release_cell(repo)
        info["worker"] = {"model": cell.get("model", ""), "effort": cell.get("effort", ""), "fast": cell.get("fast", False)}
    if cfg is None:
        guide = "docs/releases/procedure.md"
        if release.git(repo, "ls-tree", "--name-only", sha, "--", guide).strip() == guide:
            info["guide"] = f"https://{name}/blob/{sha}/{guide}"
        return {**info, "unconfigured": True}

    taken = gh.tags(slug)
    kinds = release_package.PLATFORMS["both"] if "package" in cfg else cfg
    versions, refused = _choices(listed, taken, prior, first, kinds)
    info.update(versions=versions, refused=refused)
    if "package" in cfg:
        base = since or (prior and prior["tag_name"])
        try:
            drafts = release_package.drafts(repo, sha, base, versions.values(), cfg["package"])
        except ValueError:
            if detection["status"] == "partial_drift":
                return {**info, "unconfigured": True}
            raise
        info.update(package=True, notes_draft=next(iter(drafts.values()), ""), notes_by_version=drafts)
        if attempts:
            _candidate(info, attempts[-1], repo, prior, taken)
        return info
    return {**info, "kinds": [k for k in release.KINDS if k in cfg],
            "first_apk": "android" in cfg and release_publish.latest(listed, release_publish.APK) is None}


def public(text: str | None) -> str | None:
    """A diagnostic as the card may show it: tokens, credentials in a URL and signed query values removed."""

    if not text:
        return text
    text = re.sub(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@", r"\1", errorlog.redact(text))
    text = re.sub(r"(?i)\b(authorization\s*[:=]\s*)(?:(?:basic|bearer|token)\s+)?[^\s,;]+", r"\1[redacted]", text)
    text = re.sub(r"(?i)\b(basic|bearer|token)\s+[A-Za-z0-9+/=._-]{6,}", r"\1 [redacted]", text)
    return re.sub(r"(?i)((?:^|[^\w.-])[\w.-]*(?:token|jwt|sig|signature|secret|password|key|credential|auth)[\w.-]*=)[^&\s]+",
                  r"\1[redacted]", text)


def _candidate(info, last, repo, prior, taken):
    if (last.get("state") == "prepared" and last["sha"] == info["sha"] and last["repo"] == str(repo)
            and last["version"] in info["versions"].values() and not release_package.unavailable(last["version"], prior, taken)):
        info["candidate"] = {"id": last["id"], "version": last["version"],
                             "platform": last["platform"], "notes": last["notes"],
                             "folder": str(release.place(repo, last["id"])),
                             "files": [{k: m[k] for k in ("name", "size", "sha256")} for m in last["manifest"]]}


def public_task(task):
    return {**task, "fault": public(task.get("fault"))} if task else None


def public_attempt(record: dict) -> dict:
    """The ledger's attempt as the card shows it: its ID, tag and state, why it failed, and its repair, redacted.
    Never its paths, URLs, facts or manifest."""

    repair = record.get("repair") or {}
    state = "preparing" if record.get("platform") and record["state"] == "pending" and not record.get("approved") else record["state"]
    return {"id": record.get("id"), "tag": record.get("tag"), "state": state, "reason": public(record.get("reason")),
            "last_error": public(record.get("last_error")),
            "repair": repair and {k: public(repair.get(k)) for k in ("needed", "task", "error") if repair.get(k)}}


def booked(repo: Path) -> dict:
    """The canonical remote and its last attempt from the ledger alone, or nothing when the remote is unknown."""

    try:
        name = release.remote(repo)
        attempts = release_publish.ledger(name)["attempts"]
    except (ValueError, OSError, subprocess.SubprocessError):
        return {}
    return {"remote": name, "attempt": public_attempt(attempts[-1]) if attempts else None}


def key(name: str) -> dict | None:
    """Where the repository's production key is, once it is established, so the person backs it up: the keystore
    and its password in Credential Manager go together. Never the password itself."""

    folder = release.KEYS / name
    if not (folder / "certificate.sha256").is_file():
        return None
    return {"keystore": str(folder / "release.jks"), "credential": release.target(name)}


def ahead(repo: Path, since: str | None, sha: str) -> int | None:
    """Commits in `sha` that `since` lacks, or every commit before a first release. None when this clone does
    not have the tag's commit."""

    span = f"{since}..{sha}" if since else sha
    try:
        return int(release.git(repo, "rev-list", "--count", span).strip())
    except (ValueError, subprocess.SubprocessError):
        return None


def summary(result: dict) -> dict:
    """The rehearsal's outcome as the card shows it: each build's version and what was refused, the two
    refusals, the repair task a source failure went to, and any checkout left behind. The facts stay out."""

    rounds = [{"version": r["version"], **({"failed": public(r["failed"])} if "failed" in r else {}),
               "refused": [public(x) for x in r.get("refused") or []]} for r in result["rounds"]]
    refusals = {k: len(v) for k, v in result["refusals"].items()}
    repair = result.get("repair")
    repair = repair and {k: public(v) if isinstance(v, str) else v for k, v in repair.items()}
    return {"ok": result["ok"], "sha": result.get("sha"), "rounds": rounds, "refusals": refusals,
            "repair": repair, "left": [public(x) for x in result.get("left") or []]}


def _repairing(name: str, halt: threading.Event):
    """`release_repair.start` behind one decision made under `_lock`: either the person's stop came first and no
    repair starts, or the repair starts and from then on the run can no longer be stopped (`stop` refuses)."""

    def start(repo: Path, record: dict) -> str:
        with _lock:
            if halt.is_set():
                raise RuntimeError("멈춤 — 사람이 시험 빌드를 멈춰서 수정 작업을 시작하지 않았다")
            _runs[name].update(repairing=True, rev=_rev(name))
        return release_repair.start(repo, record)

    return start


def _rehearsing(name: str, repo: Path, halt: threading.Event, sha: str | None = None) -> None:
    try:
        result = release_rehearsal.rehearse(repo, REF, halt, repair=_repairing(name, halt), expect=sha)
        done = {"state": "done", **summary(result)}
    except Exception as exc:   # noqa: BLE001 — the card shows why; the server goes on
        errorlog.record("release-rehearse", exc, repo=str(repo))
        done = {"state": "failed", "error": public(f"{type(exc).__name__}: {exc}"),
                "left": [public(x) for x in getattr(exc, "left", [])]}
    with _lock:
        _runs[name] = {**_runs[name], **done, "ended": time.time(), "stopped": halt.is_set(), "rev": _rev(name)}
        for key in ("halt", "thread", "repairing", "stopping"):
            _runs[name].pop(key, None)


def shown(name: str) -> dict:
    """The run as the card sees it, or `idle` before this server ran one, always with its `rev` and `boot`."""

    with _lock:
        run = _runs.get(name) or {"state": "idle", "rev": _revs.get(name, 0)}
        return {**{k: v for k, v in run.items() if k not in ("halt", "thread")}, "boot": _boot[0]}


@router.get("/api/release/{name}")
def get_card(name: str) -> dict:
    """The card, with `read`: the `rev` of `name`'s runs when its reading began. A run that ended after it may
    have seen another `main`, so the card is read again; the run snapshot attached at the end says nothing about
    when the preview's own inputs were read."""

    repo = _repo(name)
    with _lock:
        read, settled = _revs.get(name, 0), _settled[0]
    press = pressed(name)
    if press["state"] == "running":
        # A reopened card needs only the active worker. The preview becomes obsolete when it settles.
        return {"deferred": True, "read": read, "settled": settled, "rehearsal": shown(name), "press": press}
    try:
        out = card(repo)
    except (ValueError, OSError, subprocess.SubprocessError, gh.Failed) as exc:
        # The ledger needs no preview: a pending attempt stays on the card, to be carried on.
        out = {"error": public(str(exc) or type(exc).__name__), **booked(repo)}
    return {**out, "read": read, "settled": settled, "rehearsal": shown(name), "press": pressed(name)}


@router.get("/api/release/{name}/rehearsal")
def get_rehearsal(name: str) -> dict:
    """The test build's state and the last press, for the card to follow, without reading GitHub again."""

    _repo(name)
    with _lock:
        settled = _settled[0]
    return {"rehearsal": shown(name), "press": pressed(name), "settled": settled,
            "setup_task": public_task(release_setup.active(name))}


@router.post("/api/release/{name}/configure")
def configure(name: str, sha: str | None = None, worker: dict | None = Body(default=None, embed=True)) -> dict:
    halt = threading.Event()
    with _lock:
        if runtime.stopping.is_set():
            raise HTTPException(503, "서버가 종료 중입니다.")
        _configures.add(halt)
    try:
        return {"setup_task": public_task(release_setup.start(_repo(name), sha, halt, worker))}
    except release.Stopped as exc:
        raise HTTPException(503, "서버가 종료 중입니다.") from exc
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(409, public(str(exc))) from exc
    finally:
        with _lock:
            _configures.discard(halt)


@router.post("/api/release/{name}/rehearse")
def rehearse(name: str, sha: str | None = None) -> dict:
    """One test build of `REF`. `sha` is the commit the card showed; a `REF` that has moved since is refused."""

    repo = _repo(name)
    with _lock:   # the same lock `close_all` snapshots under, so no start slips in after it
        if runtime.stopping.is_set():
            raise HTTPException(503, "서버가 꺼지는 중이라 시험 빌드를 시작하지 않는다")
        prior = _runs.get(name)
        if (prior or {}).get("state") == "running":
            raise HTTPException(409, f"{name} 의 시험 빌드가 이미 돌고 있다")
        if _sweeping():
            raise HTTPException(409, SWEEPING)
        if (_presses.get(name) or {}).get("state") == "running":
            raise HTTPException(409, f"{name} 을 게시하는 중이다 — 끝난 뒤 시험 빌드를 돌린다")
        halt = threading.Event()
        worker = threading.Thread(target=_rehearsing, args=(name, repo, halt, sha), daemon=True)
        _runs[name] = {"state": "running", "id": secrets.token_hex(6), "started": time.time(), "halt": halt,
                       "thread": worker, "rev": _rev(name)}
        try:
            worker.start()
        except RuntimeError as exc:   # the OS refused a thread: the project is not left looking busy
            _runs.pop(name)
            if prior:
                _runs[name] = prior
            raise HTTPException(503, f"시험 빌드를 시작하지 못했다 — {exc}") from exc
    return {"rehearsal": shown(name)}


@router.post("/api/release/{name}/stop", response_model=None)
def stop(name: str, run_id: str = "") -> dict | JSONResponse:
    """Stop the running test build named by `run_id`, the one the person saw: a stop that arrives after that build
    ended, or names none, never stops another. A refusal carries this server's build state, so a card that
    named a build this server does not have follows the one it has."""

    _repo(name)   # as the state route: a project this server no longer resolves shows nothing of its runs
    refused = ""
    with _lock:
        run = _runs.get(name)
        if not run or run.get("state") != "running":
            refused = f"{name} 에 돌고 있는 시험 빌드가 없다"
        elif not run_id:
            refused = "멈출 시험 빌드를 밝히지 않았다 — 카드를 다시 열고 멈춘다"
        elif run_id != run["id"]:
            refused = "멈추려던 시험 빌드는 이미 끝났다 — 지금 도는 것은 다른 시험 빌드다"
        elif run.get("repairing"):
            refused = "수정 작업을 이미 만들기 시작해서 시험 빌드를 멈출 수 없다 — 작업 목록에서 본다"
        else:
            run["halt"].set()
            run.update(stopping=True, rev=_rev(name))
    if refused:
        return JSONResponse({"detail": refused, "rehearsal": shown(name)}, status_code=409)
    return {"rehearsal": shown(name)}


def _pressing(name: str, repo: Path, version: str, work, halt: threading.Event) -> None:
    try:
        done = work(halt)
        ended = {"tag": done.get("tag"), "outcome": done.get("state")}
    except Exception as exc:   # noqa: BLE001 — refused before the reservation, stopped, or broken; the card shows why
        errorlog.record("release-publish", exc, repo=str(repo))
        ended = {"error": public(str(exc) or type(exc).__name__)}
    with _lock:
        _presses[name] = {"state": "ended", "version": version, "ended": time.time(), **ended, "rev": _rev(name)}
        _settled[0] += 1


def pressed(name: str) -> dict:
    """This server's last press of `name` as the card shows it, with its `rev` and `boot` as a run's. Before one,
    `none` at the project's current `rev`, so an empty answer is ordered like any other."""

    with _lock:
        press = _presses.get(name) or {"state": "none", "rev": _revs.get(name, 0)}
        return {**{k: v for k, v in press.items() if k not in ("halt", "thread")}, "boot": _boot[0]}


SWEEPING = "서버가 켜지며 멈춘 게시를 이어 가는 중이다 — 끝난 뒤 다시 누른다"


def _sweeping() -> bool:   # under `_lock`
    return any(s["thread"].is_alive() for s in _sweep)


def _begin(name: str, repo: Path, version: str, work, *, preparing: bool = False) -> dict:
    """`work(halt)` on its own thread as this project's press. One press or one test build runs at a time."""

    with _lock:   # the same lock `close_all` snapshots under, so no press slips in after it
        if runtime.stopping.is_set():
            raise HTTPException(503, "서버가 꺼지는 중이라 게시를 시작하지 않는다")
        if (_presses.get(name) or {}).get("state") == "running":
            raise HTTPException(409, f"{name} 을 이미 게시하는 중이다")
        if (_runs.get(name) or {}).get("state") == "running":
            raise HTTPException(409, f"{name} 의 시험 빌드가 도는 중이다 — 끝난 뒤 게시한다")
        if _sweeping():
            raise HTTPException(409, SWEEPING)
        halt = threading.Event()
        worker = threading.Thread(target=_pressing, args=(name, repo, version, work, halt), daemon=True)
        prior = _presses.get(name)
        _presses[name] = {"state": "running", "version": version, "preparing": preparing, "started": time.time(), "halt": halt,
                          "thread": worker, "rev": _rev(name)}
        try:
            worker.start()
        except RuntimeError as exc:   # the OS refused a thread: the project is not left looking busy
            _presses.pop(name)
            if prior:
                _presses[name] = prior
            raise HTTPException(503, f"게시를 시작하지 못했다 — {exc}") from exc
    return {"press": pressed(name)}


@router.post("/api/release/{name}/prepare")
def prepare(name: str, version: str, remote: str, sha: str, platform: str, bump: str = "",
            notes: str | None = Body(default=None, embed=True), worker: dict | None = Body(default=None, embed=True)) -> dict:
    repo = _repo(name)
    if bump and bump not in release.BUMPS:
        raise HTTPException(400, f"{bump} 는 고를 수 있는 버전 올림이 아니다")
    if platform not in release_package.PLATFORMS:
        raise HTTPException(400, "배포 대상을 선택하세요.")
    if task := release_setup.active(name):
        return {"setup_task": public_task(task), "handoff": "release-setup", "press": pressed(name)}
    try:
        if release.remote(repo) != remote:
            raise ValueError("저장소가 바뀌었습니다. 카드를 다시 열어 주세요.")
        if re.fullmatch(r"[0-9a-f]{40}", sha):
            try:
                status = release_detect.detect(repo, sha)["status"]
            except ValueError as exc:
                if not str(exc).startswith("git ls-tree") or not release.ran(
                        ["git", "cat-file", "-e", sha], 120, cwd=repo).returncode:
                    raise
                status = None  # Recheck after prepare fetches and pins the missing commit.
            if status in release_detect.NEEDS_SETUP:
                return {**configure(name, sha, worker), "handoff": "release-setup", "press": pressed(name)}
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(409, public(str(exc))) from exc

    def progress(stage: str):
        with _lock:
            _presses[name].update(stage=stage, platform=platform, rev=_rev(name))

    return _begin(name, repo, version, lambda halt: release_package.prepare(
        repo, remote, sha, version, platform, halt, bump=bump or None, notes=notes, progress=progress), preparing=True)


@router.post("/api/release/{name}/approve")
def approve(name: str, version: str, remote: str, sha: str, attempt: str) -> dict:
    repo = _repo(name)
    if not re.fullmatch("[0-9a-f]{24}", attempt) or not release.SEMVER.fullmatch(version):
        raise HTTPException(400, "확인한 배포 후보와 버전이 필요합니다.")
    return _begin(name, repo, version, lambda halt: release_package.approve(
        repo, remote, sha, version, attempt, halt))


@router.post("/api/release/{name}/publish")
def press(name: str, version: str, remote: str, sha: str, bump: str = "", windows_only: bool = False) -> dict:
    """The person's press: publish `version`, the one the card showed for `bump` (none before the first release),
    of `remote` at `sha`, the repository and commit the card read. The attempt runs off the request
    (`release_publish.publish`) and is followed in the ledger. Another origin, a moved `main`, a version that
    moved, or an attempt still pending is refused there before anything is reserved."""

    repo = _repo(name)
    if bump and bump not in release.BUMPS:
        raise HTTPException(400, f"{bump} 는 고를 수 있는 버전 올림이 아니다")
    if not version.strip() or not remote.strip() or not sha.strip():
        raise HTTPException(400, "카드가 보여 준 버전·저장소·커밋 없이는 게시하지 않는다")
    return _begin(name, repo, version, lambda halt: release_publish.publish(
        repo, version, bump or None, halt, repair=release_repair.start, remote=remote, expect=sha,
        **({"windows_only": True} if windows_only else {})))


@router.post("/api/release/{name}/resume")
def resume(name: str, remote: str, attempt: str) -> dict:
    """The pending attempt the card showed, `attempt` of `remote`, carried on (`release_publish.finish`), as a
    restarted server does: a press already authorized it, and nothing new is built. Another attempt, one that
    ended meanwhile, or another remote is refused. The ledger names the remote, so origin is not read again."""

    repo = _repo(name)
    if not remote.strip() or not attempt.strip():
        raise HTTPException(400, "카드가 보여 준 저장소와 시도 없이는 이어 가지 않는다")
    held = release_publish.pending(remote)
    if not held or held["id"] != attempt:
        raise HTTPException(409, "카드가 보여 준 게시는 이미 끝났다 — 카드를 다시 읽는다")
    if os.path.normcase(os.path.realpath(held.get("repo") or "")) != os.path.normcase(os.path.realpath(repo)):
        raise HTTPException(409, f"그 게시는 {name} 의 것이 아니다 — 그 프로젝트의 카드에서 이어 간다")
    return _begin(name, repo, held["version"], lambda halt: release_publish.finish(remote, attempt, halt))


def close_all() -> None:
    """At server shutdown: every running test build stopped, and waited for while it removes its checkout and
    its test keys, so a restart leaves neither behind. Its commands end within a second of the stop
    (`release.stoppable`). A build whose repair has begun is not stopped: the repair is let finish starting.
    One wait for every call, and a build still running when it ends is recorded. A press is stopped the same
    way: a build it has not finished ends its attempt failed, and one past its remote writes stays pending for
    the next server's `recover`."""

    with _lock:   # after `runtime.stopping`, so no start is admitted past this snapshot
        for halt in _configures:
            halt.set()
        running = [(name, run) for name, run in _runs.items() if run.get("state") == "running"]
        running += [(name, press) for name, press in _presses.items() if press.get("state") == "running"]
        for sweep in _sweep:   # one that has not started yet stops before its first remote
            gh.stop(sweep["halt"])
        running += [("recover", sweep) for sweep in _sweep if sweep["thread"].is_alive()]
        for _, run in running:
            if not run.get("repairing"):
                gh.stop(run["halt"])   # after this no GitHub write of theirs launches
        if not _deadline:
            _deadline.append(time.monotonic() + SHUTDOWN_WAIT)
    for name, run in running:
        run["thread"].join(max(0.0, _deadline[0] - time.monotonic()))
        if run["thread"].is_alive():
            errorlog.record("release-rehearse-shutdown", TimeoutError(
                f"{name} 의 시험 빌드나 게시가 서버 종료 대기 {SHUTDOWN_WAIT}초 안에 끝나지 않았다 — "
                f"{release.WORK} 아래에 빌드 폴더나 시험 키가 남았을 수 있다"), project=name)


def recover() -> None:
    """Every pending attempt carried on at server start (`release_publish.recover`), off the start path:
    each one may wait on GitHub. A press already authorized it; nothing new is published.

    Called once each time a server lifespan takes ownership, so that lifespan's shutdown gets its own whole
    wait (`close_all`), never one an earlier lifespan in this process spent."""

    def sweep(halt: threading.Event) -> None:
        try:
            for row in release_publish.recover(halt):
                if row.get("last_error"):
                    errorlog.record("release-recover", RuntimeError(row["last_error"]), remote=row["remote"])
        except Exception as exc:   # noqa: BLE001 — a failed sweep is recorded; the server goes on
            errorlog.record("release-recover", exc)
        finally:
            with _lock:   # what it settled changes the ledger every card reads
                _settled[0] += 1

    # Owned by this lifespan: its shutdown halts and waits for it, and while it runs no press, resume or test
    # build starts, since it may be carrying any project's attempt on.
    halt = threading.Event()
    worker = threading.Thread(target=sweep, args=(halt,), daemon=True)
    with _lock:
        _deadline.clear()
        _boot[0] = secrets.token_hex(6)
        _sweep[:] = [{"halt": halt, "thread": worker}]
    worker.start()
