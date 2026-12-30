"""Own inspection processes and the lifetime of their loopback feedback credentials."""

import hmac
import secrets
import tempfile
import threading
import time
from contextvars import copy_context
from pathlib import Path

import gate_resources
import gpu_profile
from common import masked
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import Field

from . import oneshot_convergence_pause as pause
from . import oneshot_dev_lock, oneshot_tell
from . import release, mobile, oneshot, oneshot_chapters as chapters, oneshot_measure as measure, oneshot_spec, runtime
from .oneshot_dev_session import close, registry, windows, sessions, session, shutdown  # noqa: F401
from .oneshot_omm_triage import latest

router = APIRouter(prefix="/api/oneshot/spec/{repo}")


def _dev_ui_request(spec, plan, env, data_dir):
    o = spec.get("oneshot") or {}
    head = o.get("built_head") or ""
    tree = Path(spec["worktree"])
    resources = (plan.get("serve") or plan.get("app") or {}).get("resources") or {}
    fp = gpu_profile.product(plan, head, tree=str(tree), env=env, tools=gpu_profile.tools(o))
    keys = gate_resources.plan_keys(plan, data_dir=data_dir, desktop=True)
    return fp, resources, gpu_profile.request(resources, spec["repo"], "dev_ui", fp, keys=keys)


def _run_inspection(spec, plan, env, hide, window, root):
    repo, halt = spec["repo"], window["halt"]
    data_dir = measure.product.folder(spec) / "data" if "app" in plan else None
    fp, resources, req = _dev_ui_request(spec, plan, env, data_dir)
    floor = gpu_profile.requires_floor(req, repo, "dev_ui")
    with session(spec, plan, env, hide, root, False, window["base"]) as entry, \
            pause.launched(repo, "dev_ui", halt, floor=floor, request=req) as holder, \
            gpu_profile.watch(repo, "dev_ui", fp, holder=holder, resources=resources) as prof, \
            measure.product.started(spec, plan, Path(spec["worktree"]), env, halt, root / "serve.log", hide, "dev",
                                    holder=holder, root=root, desktop=measure.episode_desktop, data_dir=data_dir):
        alive = getattr(halt, "alive", None) or getattr(halt, "members", None)
        window["ready"].set()
        while not halt.is_set() and sessions.get(repo) is entry and time.monotonic() < entry["expires"]:
            if alive and not alive():
                break
            time.sleep(.2)
        prof.bounded = not halt.is_set()


def inspect_product(spec, plan, env, hide, window):
    repo = spec["repo"]
    try:
        with tempfile.TemporaryDirectory(prefix="oneshot-dev-") as temp:
            env[measure.product.MODE] = "dev"
            _run_inspection(spec, plan, env, hide, window, Path(temp))
    except Exception as exc:
        window["error"] = masked(str(exc), hide) or "점검 창을 실행하지 못했습니다."
    finally:
        with registry:
            if windows.get(repo) is window:
                windows.pop(repo)
        window["ready"].set()


class Open(chapters.Input):
    head: str | None = None


@router.get("/dev-ui")
@measure.in_lane
def status(repo: str):
    entry = sessions.get(repo)
    if entry:
        return entry["public"]
    return dict(open=False, url=None, head=None, latest_measure_dir=None, attached_to_measurement=False)


@router.post("/dev-ui/close")
@measure.in_lane
def dismiss(repo: str):
    close(repo)
    return status(repo)


def start(spec, plan):
    repo = spec["repo"]
    env, hide = measure.env_of(spec, plan)
    window = dict(halt=measure.Halted(), ready=threading.Event(), base=oneshot_spec.existing_folder(spec))
    thread = threading.Thread(target=copy_context().run, args=(inspect_product, spec, plan, env, hide, window), daemon=True)
    window["thread"] = thread
    with registry:
        windows[repo] = window
        try:
            thread.start()
        except BaseException:
            windows.pop(repo)
            raise
    return window


def checked_start(spec, head):
    tree = Path(spec["worktree"])
    try:
        plan = measure.planned(tree, spec, head)
        if "app" not in plan and "serve" not in plan:
            raise ValueError("이 빌드에는 개발자 점검 화면이 없습니다.")
        if measure.specs.dirty(tree) or release.git(tree, "rev-parse", "HEAD").strip() != head:
            raise ValueError("빌드한 커밋과 작업 폴더가 다릅니다.")
        return start(spec, plan)
    except (OSError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/dev-ui/open")
@measure.in_lane
def launch(repo: str, body: Open | None = None):
    expected = body and body.head
    for waited in (False, True):
        with oneshot._lock:
            spec = oneshot_spec.spec_of(repo)
            o = spec["oneshot"]
            head = o.get("built_head")
            if not head or expected and expected != head:
                raise HTTPException(409, "현재 빌드를 다시 확인해 주세요.")
            working = o.get("working")
            if runtime.stopping.is_set() or (not waited and working and working != "measure"):
                raise HTTPException(409, "빌드가 끝난 뒤 점검 창을 열어 주세요.")
            if repo in sessions or repo in windows:
                return {**status(repo), "head": head, "already_running": True}
            if not working:
                window = checked_start(spec, head)
                break
            if waited:
                raise HTTPException(409, "실측이 아직 끝나지 않았거나 다른 작업이 시작되었습니다. 잠시 뒤 다시 시도해 주세요.")
            expected = head
            halt = measure.HALTS.get(repo)
            worker = oneshot._workers.get(oneshot_spec.store(repo).key)
            if halt:
                halt.owner_stop = True
                halt.flag()
        # The worker takes the same lock to save the interrupted measurement.
        if halt:
            halt.settled()
        if worker and worker.is_alive():
            worker.join(60)
            if worker.is_alive():
                raise HTTPException(409, "실측 종료를 기다리는 시간이 초과되었습니다. 잠시 뒤 다시 시도해 주세요.")
    window["ready"].wait()
    if window.get("error"):
        raise HTTPException(409, window["error"])
    return status(repo)


def authorize(repo, request):
    if not loopback(request):
        raise HTTPException(403, "이 PC에서만 보낼 수 있습니다.")
    entry = sessions.get(repo)
    if not entry or time.monotonic() >= entry["expires"] or not hmac.compare_digest(
            request.headers.get("authorization", "").encode(), ("Bearer " + entry["token"]).encode()):
        raise HTTPException(401, "점검 창을 다시 열어 주세요.")
    return entry


class Feedback(chapters.Input):
    chapter_id: str | None = None
    episode_id: str | None = None
    slice: chapters.Slice = chapters.Slice()
    artifact_ref: str | None = None
    symptom: str = Field(min_length=1, max_length=2000)
    title: str | None = Field(None, min_length=1, max_length=80)


def record_case(spec, case, n, pin):
    repo = spec["repo"]
    with chapters.engine.workbench_lock:
        board = chapters.load_workbench(repo)
        case.update(id="fc_" + secrets.token_hex(6), status="active", created_at=time.time(), source_run_n=n,
                    title=case.get("title") or case["symptom"][:60])
        board["focus_cases"].append(case)
        if pin and case["chapter_id"]:
            board["pinned_causes"][chapters.pin_key(spec, n)] = dict(
                chapter_id=case["chapter_id"], note=case["symptom"], head=spec["oneshot"]["built_head"])
        chapters.save_workbench(repo, board)


async def validated_feedback(repo: str, request: Request):
    authorize(repo, request)
    try:
        return Feedback.model_validate_json(await request.body())
    except ValueError:
        raise HTTPException(422, "단계, 증상과 구간 형식을 확인해 주세요.") from None


@router.post("/chapters/feedback")
@measure.in_lane
def feedback(repo: str, request: Request, background: BackgroundTasks, body: Feedback = Depends(validated_feedback)):
    with oneshot._lock:
        entry = authorize(repo, request)
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        if o.get("built_head") != entry["public"]["head"]:
            raise HTTPException(409, "점검한 빌드가 바뀌었습니다.")
        if body.artifact_ref is not None and not chapters.engine.relative(body.artifact_ref):
            raise HTTPException(422, "산출물 경로를 확인해 주세요.")
        payload = body.model_dump_json()
        if masked(payload, entry["hide"]) != payload:
            raise HTTPException(422, "비밀 값을 제외하고 입력해 주세요.")
        n, _, completed = chapters.validate_target(repo, None, body.chapter_id, body.episode_id)
        case = body.model_dump()
        n = n or latest(o).get("n")
        action = "interrupting_measure" if o.get("working") == "measure" else "queued"
        if o.get("stage") == "measure" and not oneshot_tell.parked(spec):
            action = "repair_started"

        def save():
            record_case(spec, case, n, o.get("working") != "measure" and completed == o["built_head"])
            # Send the response before closing the product that relayed this request.
            background.add_task(close, repo, entry)

        receipt = oneshot_tell.reported_structured(repo, case, save, background)
        return dict(ok=True, focus_case_id=case["id"], chapter_id=body.chapter_id, action=receipt.get("action", action))


def loopback(request):
    return mobile.local(request) and request.client and request.client.host in ("127.0.0.1", "::1")


def local_owner(repo, request):
    if not loopback(request):
        raise HTTPException(403, "이 PC에서만 PIN을 바꿀 수 있습니다.")
    oneshot_spec.spec_of(repo)


@router.post("/dev-lock")
async def configure(repo: str, request: Request):
    local_owner(repo, request)
    try:
        data = await request.json()
        oneshot_dev_lock.set_pin(repo, data.get("pin") if isinstance(data, dict) and set(data) == {"pin"} else None)
    except (OSError, ValueError):
        raise HTTPException(400, "PIN 저장에 실패했습니다. 4~128자와 Windows 자격 증명 관리자를 확인하세요.") from None
    return {"configured": True}


@router.delete("/dev-lock")
def forget(repo: str, request: Request):
    local_owner(repo, request)
    try:
        oneshot_dev_lock.clear_pin(repo)
    except (OSError, ValueError):
        raise HTTPException(400, "PIN을 지우지 못했습니다. Windows 자격 증명 관리자를 확인하세요.") from None
    return {"configured": False}
