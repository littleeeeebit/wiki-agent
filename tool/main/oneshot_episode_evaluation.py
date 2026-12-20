"""Evaluate a single scenario from the server's retained evidence before starting another."""

import secrets
import stat
import threading
import time

from fastapi import HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, StrictBool

from common import masked

from . import oneshot, oneshot_ear as ear, oneshot_spec, oneshot_watch as watch
from .oneshot_kept import LISTEN, RUNNING, WATCH_IMAGE, WATCH_VIDEO, needs_ai, plain
from .oneshot_measure_stop import HALTS


def media(plan, e):
    rule = e.get("evaluation", {})
    if not rule:
        return {}
    target = rule.get("target")
    what = e["what"]
    criteria = rule.get("criteria", [])
    result = {}
    if target in ("video", "video_audio"):
        result["watch"] = {**plan["watch"], "what": plan["watch"]["what"] + "\n" + what}
        if criteria:
            result["watch"].update(custom=True, criteria=criteria)
    elif target in ("image", "ui", "text"):
        result["watch"] = {"target": target, "what": what, "criteria": criteria,
                           "output": "watch/output.txt" if target == "text" else "watch/output.png"}
    if rule.get("min_score"):
        result["watch"]["min_score"] = rule["min_score"]
    if target in ("audio", "video_audio") or "listen" in e:
        sound = e.get("listen") or plan["listen"]
        result["listen"] = {**sound, "what": "\n".join([sound["what"], what, *criteria])}
        result["inputs"] = plan.get("inputs", [])
        result["preview_audio"] = rule["gate"] == "ai_owner"
    return result


class Approval(BaseModel):
    key: str
    approve: StrictBool
    note: str = ""


def pending(repo, key):
    run = RUNNING.get(repo) or {}
    halt = HALTS.get(repo)
    if not halt or halt is not run.get("halt") or halt.is_set() or (run.get("approval") or {}).get("key") != key \
            or run["decision"].is_set():
        raise HTTPException(409, "지금 판정할 시나리오가 아닙니다. 화면을 새로 고쳐 주세요.")
    return run


def decide(repo: str, body: Approval):
    note = body.note.strip()
    if len(note) > 2000 or not body.approve and not note:
        raise HTTPException(400, "거절 이유를 입력해 주세요. 메모는 2,000자까지 쓸 수 있습니다.")
    with oneshot._lock:
        run = pending(repo, body.key)
        run["answer"] = {"approve": body.approve, "note": note, "ts": time.time()}
        run.pop("approval")
        run["decision"].set()
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


def evidence(repo: str, key: str, kind: str):
    with oneshot._lock:
        path = pending(repo, key)["files"].get(kind)
        if not path or not plain(path) or not all(plain(p, stat.S_IFDIR) for p in (path.parent, path.parent.parent)):
            raise HTTPException(404, "시나리오 결과가 없습니다")
    mime = {**WATCH_IMAGE, **WATCH_VIDEO, **LISTEN, ".txt": "text/plain"}[path.suffix.lower()]
    return FileResponse(path, media_type=mime, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


def approval(repo, e, episode, kept, assets, metrics, halt, hide):
    files = {key: kept / assets[key]["output"] for key in ("watch", "listen") if key in assets}
    if ref := assets.get("watch", {}).get("reference"):
        files["reference"] = kept / ref
    prompt = {"key": secrets.token_hex(16), "target": e["evaluation"]["target"], "files": list(files),
              "criteria": e["evaluation"]["criteria"] or assets.get("watch", {}).get("criteria") or [e["what"]],
              "metrics": metrics, "scores": episode.get("eye", {}).get("scores", {})}
    run, event = RUNNING[repo], threading.Event()
    with oneshot._lock:
        run.update(approval=prompt, decision=event, files=files)
    try:
        while not halt.is_set():
            if event.wait(0.25):
                answer = run["answer"]
                episode["owner"] = {**answer, "note": masked(answer["note"], hide)}
                return "" if answer["approve"] else "시나리오 거절 — " + episode["owner"]["note"]
        return ""
    finally:
        with oneshot._lock:
            for name in ("approval", "decision", "answer", "files"):
                run.pop(name, None)


def evaluate(repo, e, episode, record, kept, assets, metrics, env, halt, hide):
    rule = e["evaluation"]
    if needs_ai(e, episode) and assets:
        spec, store = oneshot_spec.spec_of(repo), oneshot_spec.store(repo)

        def listen():
            heard = ear.hear(kept / "listen", spec, assets, env, store.folder / "listen-cache", halt, hide, store=store)
            if halt.is_set():
                return ""
            if not heard:
                raise ear.Deaf("음성 평가 결과를 받지 못했습니다")
            episode["ear"] = watch.hidden(heard, hide)

        # Astra needs the separate soundtrack windows before evaluating a silent video.
        if "listen" in assets and "watch" in assets and "ear" not in episode \
                and oneshot.role_config("watch", store)["model"] == oneshot.ASTRA:
            listen()
            if halt.is_set():
                return ""
        if "watch" in assets:
            eye = watch.see(kept / "watch", spec, assets, store, halt, hide)
            if halt.is_set():
                return ""
            if not eye:
                raise watch.Blind("시나리오 평가 결과를 받지 못했습니다")
            episode["eye"] = eye
            record["eye"] = {**eye, "episode": e["id"]}
            if eye["majors"]:
                return watch.reason(eye)
            if minimum := rule.get("min_score"):
                low = [f"{eye.get('rubric', {}).get(k, k)} {v}점" for k, v in eye["scores"].items() if v < minimum]
                if low:
                    return f"평가 기준 {minimum}점 미달 — " + ", ".join(low)
        if "listen" in assets and "ear" not in episode:
            listen()
            if halt.is_set():
                return ""
        if (episode.get("ear") or {}).get("majors"):
            return ear.reason(episode["ear"])
    if rule["gate"] in ("owner", "ai_owner") and not halt.is_set():
        return approval(repo, e, episode, kept, assets, metrics, halt, hide)
    return ""
