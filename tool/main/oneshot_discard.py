"""Permanent removal of a stopped oneshot. Keep the run record until every owned resource is gone."""

import hashlib
import os
import re
from contextlib import ExitStack
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from common import worktree_home
from workspace import TASK
from . import (channels, connect, credential_store, loop, oneshot, oneshot_dev_session, oneshot_front_build,
               oneshot_kept, oneshot_logs, oneshot_needs, oneshot_runtime, oneshot_slice, oneshot_storage, specs, ui_improve, work)
from .request_origin import local

router = APIRouter()


class Discard(BaseModel):
    confirm: str = ""
    github: str = ""


@router.post("/api/oneshot/{rid}/discard")
def endpoint(rid: str, body: Discard, request: Request) -> dict:
    """Delete a stopped run's own records, folders and resources, from this PC only."""

    if not local(request):
        raise HTTPException(403, "원샷은 이 PC에서만 삭제할 수 있습니다.")
    try:
        return discard(rid, body)
    except OSError as exc:
        raise HTTPException(409, f"삭제를 마치지 못했습니다. 다시 시도하세요. {exc}") from exc


def require(ok, message):
    if not ok:
        raise HTTPException(409, message)


def remove(path):
    require(path.parent.resolve() == path.parent.absolute(), f"연결된 경로입니다. {path}")
    require(not oneshot_kept.removed(path), f"{path} 삭제 실패. 사용 중인 프로그램을 닫고 다시 시도하세요.")


def identity(path):
    stat = path.stat()
    return [stat.st_dev, stat.st_ino]


def expected_root(run: dict, name: str, root: Path) -> None:
    """The run's project folder is the one it made: its name, in the workspace or the owner's picked folder."""

    expected = Path(run["picked"]) if run.get("picked") else channels.WORKSPACE / name
    require(TASK.fullmatch(name) and root.name == name and root.is_absolute() and root == expected
            and root.resolve() == root and name != channels.WIKI.name and not channels.WIKI.is_relative_to(root),
            "원샷이 만든 프로젝트 경로와 다릅니다.")


def intact(root: Path, run: dict) -> None:
    """A folder that still holds what the run wrote: its recorded identities, its base, its planned files."""

    for path, key in [(root, "folder_id"), (root / ".git", "git_id")]:
        if path.exists() and run.get(key):
            require(identity(path) == run[key] and path.resolve() == path, "다른 폴더로 교체되었습니다.")
    if run.get("deleting"):
        return
    if run.get("base"):
        require((root / ".git").is_dir() and (root / ".git").resolve() == root / ".git"
                and not oneshot.git(root, "merge-base", "--is-ancestor", run["base"], "main").returncode,
                "이 원샷의 기본 커밋을 확인할 수 없습니다.")
        return
    planned = oneshot.planned(run)
    require(all(p.name == ".wiki" or (p.name == ".git" and run.get("git_id")) or (p.name in planned and p.is_file()
                and p.read_bytes() == planned[p.name].encode()) for p in root.iterdir())
            and all(p.name == "adapter.toml" and p.read_bytes() == planned[".wiki/adapter.toml"].encode()
                    for p in (root / ".wiki").glob("*")), "원샷 외의 파일이 있습니다.")


def project_root(run):
    """The folder this run made, wherever the record names it: the run's own project, never the selected one."""

    ident = run["identity"]
    name, root = ident["name"], Path(ident["path"])
    expected_root(run, name, root)
    if root.exists():
        intact(root, run)
    return root


def idle(name: str, o: dict, lanes: list) -> None:
    """No worker, companion or improvement of this project runs: the owner closes them before a delete."""

    require(not any(p.get("working") for p in [o, o.get("screen") or {}, *lanes])
            and name not in oneshot_dev_session.sessions and name not in connect._probing
            and not any(repo == name for repo, _ in list(ui_improve._workers)),
            "작업이나 점검 창을 종료한 뒤 삭제하세요.")


def known_trees(home: Path, spec, lanes: list) -> set:
    """The worktree folders of this run: its own and each lane's recorded worktree."""

    known = {home / oneshot.BRANCH}
    for lane in [spec or {}, *lanes]:
        if lane.get("worktree"):
            known.add(Path(lane["worktree"]))
    return known


def attached(root: Path, run: dict, known: set) -> None:
    """Git lists no worktree of this repository other than the project's own."""

    if not (root.exists() and run.get("base") and not run.get("deleting")):
        return
    listing = oneshot.git(root, "worktree", "list", "--porcelain", "-z")
    require(not listing.returncode and all(Path(row[9:]) in {root, *known} for row in listing.stdout.split("\0")
                                           if row.startswith("worktree ")), "다른 작업트리가 연결되어 있습니다.")


def linked_trees(root: Path, run: dict, trees: list, known: set) -> None:
    """Each worktree directory is the run's own, or one the record already knows it is deleting."""

    for tree in trees:
        require(tree.resolve() == tree and tree.is_dir(), f"작업트리 경로가 바뀌었습니다. {tree}")
        if not run.get("deleting"):
            require(tree in known, f"다른 작업트리가 있습니다. {tree}")
            common = oneshot.git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")
            require(not common.returncode and Path(common.stdout.strip()) == root / ".git",
                    f"작업트리의 원본을 확인할 수 없습니다. {tree}")
        else:
            require(run["deleting"]["trees"].get(tree.name) == identity(tree), "작업트리가 교체되었습니다.")


def check_spec(run, root):
    name = root.name
    require((specs.SPECS / name).resolve() == (specs.SPECS / name).absolute(), "명세 경로가 바뀌었습니다.")
    spec = specs.load(name, oneshot.BRANCH)
    require(not spec or (spec.get("oneshot") or {}).get("run") == run["id"], "다른 실행이 사용하는 이름입니다.")
    require(not run.get("committed") or spec or run.get("deleting"), "이 실행의 명세를 찾을 수 없습니다.")
    require(not any(p.stem != oneshot.BRANCH for p in (specs.SPECS / name).glob("*.json")),
            "다른 작업이 있는 프로젝트입니다. 해당 작업을 먼저 확인하세요.")
    o = (spec or {}).get("oneshot") or {}
    lanes = list(oneshot_slice.lanes(o))
    idle(name, o, lanes)
    home = worktree_home(root)
    require(home.resolve() == home, "작업트리 경로가 바뀌었습니다.")
    trees = list(home.iterdir()) if home.exists() else []
    known = known_trees(home, spec, lanes)
    attached(root, run, known)
    linked_trees(root, run, trees, known)
    return spec, lanes, trees


def delete_remote(run, target):
    ident = run["identity"]
    require(re.fullmatch(r"[A-Za-z0-9-]+", ident["owner"]) and oneshot.gh_user() == ident["owner"],
            "GitHub 계정을 확인하세요.")
    now = oneshot.remote_id(ident["owner"], ident["name"])
    if now == "":
        return
    require(now and now == run["github"]["node_id"], "기록된 GitHub 저장소와 일치하는지 확인할 수 없습니다.")
    done = oneshot.gh(["api", "--method", "DELETE", f"repos/{target}"], timeout=30)
    require(not done.returncode, f"GitHub 저장소 삭제 실패. 로컬 파일은 그대로입니다. GitHub에서 {target} 저장소를 직접 삭제하거나 "
            "터미널에서 gh auth refresh -h github.com -s delete_repo 로 권한을 추가한 뒤 다시 시도하세요.")


def overlap(rid: str, name: str, lanes: list) -> None:
    """No other run's project holds a slice folder of this project."""

    other = {str((r.get("identity") or {}).get("name", "")).casefold()
             for r in oneshot.runs() if r.get("id") != rid}
    require(not any(f"{name}-{s['id']}".casefold() in other for s in lanes),
            "다른 실행과 조각 폴더가 겹칩니다.")


def worker_keys(rid: str, root, name: str) -> list:
    """The worker keys of this run: its own, its spec's and its research's, and each slice's."""

    keys = [rid]
    if root:
        keys.extend([f"spec:{name}", f"research:{name}"])
        keys.extend(k for k in oneshot._workers if k.startswith((f"spec:{name}:", f"research:{name}:")))
    return keys


def remote_of(run: dict, root, name: str) -> str:
    """The GitHub repository this run made, when a delete must remove it too."""

    if not (root and run.get("github", {}).get("node_id") and not run.get("adopt") and not run.get("deleting")):
        return ""
    return f"{run['identity']['owner']}/{name}"


def begin(stack, run: dict, root: Path, trees: list, lanes: list, spec, name: str, remote: str) -> None:
    """Hold the project's folders and mark the run deleting; its record is written once before any removal."""

    with work._lock:
        require(not work.repo_busy(name), "작업 중인 프로젝트입니다.")
        for path in [root, *trees]:
            stack.callback(work.hold(work._busy, work._lock, str(path), "작업 중인 프로젝트입니다."))
    if run.get("deleting"):
        return
    run["deleting"] = {"spec": bool(spec), "trees": {p.name: identity(p) for p in trees},
                       "lanes": [s["id"] for s in lanes]}
    if root.exists():
        run["folder_id"] = identity(root)
    if remote:
        delete_remote(run, remote)
    oneshot.write_record(run)


def folders(run: dict, root: Path, trees: list, spec, name: str) -> None:
    """Remove the project's folders and its spec file, each only while its recorded identity still holds."""

    if spec:
        remove(specs.file_of(name, oneshot.BRANCH))
    ui_improve.invalidate_sessions(name)
    loop.close_cells_for(loop.REVIEW / name)
    for path in [*trees, root]:
        if path.exists():
            saved = run.get("folder_id") if path == root else run["deleting"]["trees"].get(path.name)
            require(saved == identity(path) and path.resolve() == path, f"폴더가 바뀌었습니다. {path}")
        work.drop_sessions(path, include_query=True)
        remove(path)
    home = worktree_home(root)
    if home.exists():
        home.rmdir()
    if "commit" in run["steps"]:
        remove(connect.RECORDS / f"{name}.json")


def spec_state(run: dict, name: str, home: Path) -> None:
    """The spec's own leftovers: the stored secrets, masks, logs, caches and stage folders of this run."""

    if os.name == "nt":
        prefix = oneshot_needs.name(name, "")
        for key in credential_store.names(prefix, strict=True):
            credential_store.secret_delete(prefix + key)
    oneshot_front_build.MASKS.pop(name, None)
    for path in (oneshot_runtime.shared_runtime_dir(name), oneshot_storage.CARGO / name, oneshot_logs.root(name), ui_improve.RUNS / name, ui_improve.CARGO / name,
                 loop.REVIEW / name, work.LOGS / name, work.LOGS / home.name,
                 oneshot.RAW / "chat-attachments" / name / "work"):
        remove(path)
    for sid in ["", *run["deleting"]["lanes"]]:
        require(re.fullmatch(r"[A-Za-z0-9_-]*", sid), "잘못된 조각 ID입니다.")
        clean_stage(f"spec-{name}" + (f"-{sid}" if sid else ""))
    parent = specs.SPECS / name
    if parent.exists() and not any(parent.iterdir()):
        parent.rmdir()


def finish(rid: str, keys: list) -> None:
    """The run's own stage folders and record are removed last, after every owned resource is gone."""

    clean_stage(rid)
    for key in keys:
        oneshot._workers.pop(key, None)
    oneshot.file_of(rid).with_suffix(".tmp").unlink(missing_ok=True)
    oneshot.file_of(rid).unlink()
    work.feed.put({"kind": "sync"})


def discard(rid, body):
    with oneshot._lock, ExitStack() as stack:
        run = oneshot.load(rid)
        require(run["id"] == rid and not run.get("working"), "실행이 끝난 뒤 삭제하세요.")
        root = project_root(run) if "folder" in run["steps"] or run.get("folder_id") else None
        name = root.name if root else ""
        spec, lanes, trees = check_spec(run, root) if root else (None, [], [])
        if root and spec:
            overlap(rid, name, lanes)
        keys = worker_keys(rid, root, name)
        require(not any(oneshot._workers[k].is_alive() for k in keys if k in oneshot._workers),
                "원샷 작업이 종료된 뒤 삭제하세요.")
        remote = remote_of(run, root, name)
        ticket = hashlib.sha256(oneshot.file_of(rid).read_bytes() + repr(spec).encode()).hexdigest()
        if not body.confirm:
            return dict(confirm=ticket, path=str(root or ""), github=remote)
        require(body.confirm == ticket and body.github == remote, "삭제 대상이 바뀌었습니다. 다시 확인하세요.")
        if spec:
            stack.enter_context(loop.deleting(name, spec, interrupt=False))
        if root:
            begin(stack, run, root, trees, lanes, spec, name, remote)
            folders(run, root, trees, spec, name)
            if run["deleting"]["spec"]:
                spec_state(run, name, worktree_home(root))
        finish(rid, keys)
        return {"ok": True}


def clean_stage(key):
    for base in {oneshot.RUNS, oneshot.WORK or oneshot.RUNS}:
        remove(base / key)
    oneshot._stay.discard(key)
