"""oneshot step 12: what a measurement keeps, and how it is read.

`docs/plans/oneshot/12-review-converges-on-measurement.md` is the design. A measurement's folder keeps the clips it
accepts, its report and the backend's log, masked and copied out of the folder the script wrote (`kept_from`); the plan
and the report are read strictly (`strict`), so a record built from them always serializes again.
"""

from __future__ import annotations

import decimal
import json
import math
import os
import shutil
import stat
import sys
import time
from pathlib import Path

import gate_resources
from common import errorlog, masked

from . import oneshot_exclusions as exclusions
from .oneshot_chapter_engine import newest
from .oneshot_storage import RUNNING
from .oneshot_eval_view import SMOKE_DONE, evaluation_view
from .oneshot_evidence_files import committed as committed
from .oneshot_evidence_files import MAX_CLIP, MAX_CLIPS, plain, staged, strict, written
from .oneshot_measurement_evidence import (measured, next_mode, owner_approval, pre_latest, pre_passes,
                                           ready_for_review, slice_pre_measures)

CLIPS = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg", ".opus": "audio/ogg",
         ".flac": "audio/flac", ".mp4": "video/mp4", ".webm": "video/webm"}


def same_number(text: str, v: int | float) -> bool:
    """Whether the secret `text` is the number `v`: exactly (an integer past a float's precision included), or,
    for a float `v` the reader already rounded, as that same float. An integer `v` is never rounded."""

    try:
        n = decimal.Decimal(text.strip())
        if not n.is_finite():
            return False
        if n == decimal.Decimal(v):
            return True
        return isinstance(v, float) and math.isfinite(f := float(n)) and f == v
    except (decimal.InvalidOperation, OverflowError, ValueError):
        return False


def label_of(v, hide: dict[str, str]) -> str | None:
    """The mask of a number that is, whole, a secret's value, in any spelling (`1234`, `1234.0`), or `None`."""

    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return next((label for value, label in hide.items() if same_number(value, v)), None)


def cleaned(value, hide: dict[str, str]):
    """`value` decoded from JSON with every string masked and every number that is a secret replaced by its mask.
    A key that shows a secret is masked too, marked where two would collide: the mark masked as well, since `·`
    can be a secret."""

    if isinstance(value, str):
        return masked(value, hide)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            key = masked(k, hide)
            while key in out:   # ends: no value runs into a label, so past a label's end the key only grows
                key = masked(key + "·", hide)
            out[key] = cleaned(v, hide)
        return out
    if isinstance(value, list):
        return [cleaned(v, hide) for v in value]
    return (label_of(value, hide) or value) if isinstance(value, (int, float)) else value


# What the launcher, not the owner, sets in the script's and the backend's environment: the server's own launch
# (`common.python_environment`, `specs.gate`, `runtime.gate`), PowerShell 7, which prefixes `PSModulePath`, and
# a POSIX shell's start (`sh -c` is dash or bash), which sets or resets these as it reads its environment.
DEV_ENV = {"ONESHOT_DEV_UI", "ONESHOT_FEEDBACK_TOKEN", "ONESHOT_FEEDBACK_URL", "ONESHOT_LATEST_MEASURE_DIR",
           "ONESHOT_STAGE_OUT", "ONESHOT_STAGE_CACHE_DIR"}
LAUNCHER = frozenset({*DEV_ENV, "ONESHOT_DEV_LOCK_HASH", "ONESHOT_RUNTIME_TOOLS", "ONESHOT_RUNTIME_PATHS",
    "PATH", "TMP", "TEMP", "TMPDIR", "PYTHONUNBUFFERED", "PSMODULEPATH",
    "PWD", "OLDPWD", "IFS", "OPTIND", "OPTARG", "PPID", "SHLVL", "PS1", "PS2", "PS3", "PS4", "LINENO", "RANDOM",
    "SECONDS", "SRANDOM", "EPOCHSECONDS", "EPOCHREALTIME", "HOSTNAME", "HOSTTYPE", "MACHTYPE", "OSTYPE", "UID",
    "EUID", "GROUPS", "SHELLOPTS", "BASHOPTS", "BASH", "HISTCMD", "HISTFILE", "HISTSIZE", "MAILCHECK", "DIRSTACK",
    "FUNCNAME", "PIPESTATUS", "COLUMNS", "LINES", "POSIXLY_CORRECT", "BASHPID",
    "ONESHOT_LISTEN_RUN", "ONESHOT_LISTEN_HEAD", "ONESHOT_LISTEN_CONTEXT", "ONESHOT_LISTEN_CONTEXT_FILE", "ONESHOT_AGENT_DIR",
    "ONESHOT_LISTEN_PYTHON", "ONESHOT_LISTEN_CONSUMER_MODULE", "ONESHOT_INSPECTION", "ONESHOT_FOCUS_CASES",
    "ONESHOT_CHAPTER_ID", "ONESHOT_STAGE_IN", "ONESHOT_STAGE_OUT", "ONESHOT_STAGE_CACHE_DIR",
    "ONESHOT_SHARED_RUNTIME", "ONESHOT_EVIDENCE_DIR", "ONESHOT_EVIDENCE_HEAD", "ONESHOT_CONTRACT_PINS",
    "ONESHOT_EPISODE", "ONESHOT_MEASURE"})


def launched(name: str) -> bool:
    """Whether the launcher would decide `name`'s value instead of the owner (`LAUNCHER`, or any `BASH_` name)."""

    return name.upper() in LAUNCHER or name.upper().startswith("BASH_")


def clips_of(out: Path, hide: dict[str, str]) -> list[str]:
    folder = out / "clips"
    if not plain(folder, stat.S_IFDIR):
        return []
    found = sorted(p.name for p in folder.iterdir() if plain(p) and p.suffix.lower() in CLIPS
                   and 0 < p.stat().st_size <= MAX_CLIP and masked(p.name, hide) == p.name)   # an empty one plays nothing
    return found[:MAX_CLIPS]


def removed(folder: Path) -> str:
    """`folder` and everything in it gone, or why not. A link or junction at `folder` itself is removed, never
    followed; inside, `shutil.rmtree` removes links without following them, and a read-only entry it failed to
    remove is made writable and removed once more. Success is read from the disk: nothing is left at `folder`."""

    def again(func, path, exc):   # `exc` is an exception (3.12 `onexc`) or an `exc_info` tuple (3.11 `onerror`)
        if func not in (os.unlink, os.remove, os.rmdir) or os.path.islink(path):
            raise exc[1] if isinstance(exc, tuple) else exc   # only a removal is retried, never through a link
        os.chmod(path, stat.S_IWRITE)
        func(path)

    def there() -> bool:   # only a missing entry is gone: one that cannot be looked at is still there
        try:
            os.lstat(folder)
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            return True
        return True

    try:
        if there() and not plain(folder, stat.S_IFDIR) and os.path.isdir(folder):
            try:   # a linked folder: the link goes, its target stays
                os.unlink(folder)
            except OSError:
                os.rmdir(folder)
        elif there():
            shutil.rmtree(folder, **{"onexc" if sys.version_info >= (3, 12) else "onerror": again}) \
                if os.path.isdir(folder) else os.unlink(folder)
    except OSError:
        pass   # what is left says it below
    if there():
        return f"실측 원본 폴더 `{folder.name}` 를 지우지 못했다 — 그 폴더를 지우고 [실측 시작]을 누른다"
    return ""


def fresh(out: Path, raw: Path, hide: dict[str, str]) -> str:
    """Every leftover raw folder beside `out` kept as `kept_from` keeps one, under a name of its own, then `raw` made
    empty for the script; or why not. A server that died mid-run left that folder: what its script printed stays
    readable. An `out` from a run cut before it was recorded is set aside the same way, never removed. A folder
    that cannot be listed says so: a leftover it hides is never taken for none."""

    try:
        olds = [Path(e.path) for e in os.scandir(out.parent) if e.name.endswith(".raw")]
    except FileNotFoundError:
        olds = []   # the first measurement of this run
    except OSError as exc:
        return f"실측 폴더를 읽지 못했다 ({type(exc).__name__}) — 그 폴더를 확인하고 [실측 시작]을 누른다"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for old in olds:   # an earlier run's leftover first
        if why := kept_from(old, old.with_name(f"{old.name[:-4]}-left-{stamp}"), hide):
            return why
    if os.path.lexists(out):
        try:
            os.replace(out, out.with_name(f"{out.name}-before-{stamp}"))
        except OSError as exc:
            return f"이전 실측 폴더를 옮기지 못했다 ({type(exc).__name__}) — 그 폴더를 확인하고 [실측 시작]을 누른다"
    raw.mkdir(parents=True)
    return ""


def spelled(hide: dict[str, str]) -> dict[str, str]:
    """`hide` with each value also in the spellings JSON escaping gives it, for text a backend may log as JSON, and
    with its line endings as a text-mode read turns them (`\\r\\n` and `\\r` to `\\n`), after a Windows text-mode
    write too (each `\\n` written as `\\r\\n`), each spelling too."""

    def read(v: str) -> str:
        return v.replace("\r\n", "\n").replace("\r", "\n")

    return {**hide, **{form: label for value, label in hide.items()
                       for v in {value, read(value), read(value.replace("\n", "\r\n"))}
                       for form in (v, json.dumps(v)[1:-1], json.dumps(v, ensure_ascii=False)[1:-1])}}


def tail(log: Path, hide: dict, size: int = 1500) -> str:
    """The end of a backend's log for an error, masked whole first: the cut never splits a secret."""

    try:
        return masked(log.read_text(encoding="utf-8", errors="replace"), hide)[-size:].strip() or "(출력 없음)"
    except OSError:
        return "(출력 없음)"


LISTEN = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}
WATCH_VIDEO = {".mp4": "video/mp4", ".webm": "video/webm"}
WATCH_IMAGE = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
WATCH_CONTEXT = {".json", ".txt", ".md"}
MAX_VIDEO, MAX_REFERENCE, MAX_CONTEXT = 512 * 1024 * 1024, 20 * 1024 * 1024, 1024 * 1024
# The whole output the ear hears (plan 23): an hour of 48 kHz stereo 16-bit WAV is 660 MB.
MAX_OUTPUT, MAX_SPEAKERS, MAX_READ, MAX_BESIDE = 2 * 1024 ** 3, 40, 40_000, 1024 * 1024
SPEAKERS, READ = "speakers.json", "text.txt"   # beside the output in `{out}/listen/`, each optional


def needs_ai(e, episode, policy="auto"):
    rule = e.get("evaluation", {})
    if rule.get("ai_skipped") or not rule and policy == "off":
        episode["ai_skipped"] = True
        return False
    return rule.get("gate", "ai") in ("ai", "ai_owner")


def listen_of(raw: Path, listen: dict, hide: dict[str, str]) -> dict:
    """What the measuring script left for the ear (plan 23): the product's whole output at `listen.output`, and
    beside it in `listen/` the speakers it knows (`speakers.json`) and the text the output reads aloud (`text.txt`),
    each optional. `{"error": <Korean>}` for anything the ear cannot take as given."""

    p = raw / listen["output"]
    # The folders as the clips' are: a linked `raw` or `listen/` would lead the ear, and its copy, outside the run.
    if not plain(raw, stat.S_IFDIR) or not plain(p.parent, stat.S_IFDIR) or not plain(p) \
            or masked(p.name, hide) != p.name or not 0 < p.stat().st_size <= MAX_OUTPUT:
        return {"error": f"귀가 들을 출력이 없다 — 실측 스크립트가 `{{out}}/{masked(listen['output'], hide)}` 에 출력 "
                         f"전체의 소리를 {MAX_OUTPUT // 1024 ** 3} GB 이하의 일반 파일로 쓰지 않았다"}
    for name in (SPEAKERS, READ):   # sized before either is read, so a stray log never fills the server's memory
        if plain(raw / "listen" / name) and (raw / "listen" / name).stat().st_size > MAX_BESIDE:
            return {"error": f"`listen/{name}` 가 {MAX_BESIDE // 1024} KB 를 넘는다"}
    speakers = []
    if plain(given := raw / "listen" / SPEAKERS):
        try:
            value = strict(given.read_text(encoding="utf-8"))
        except (ValueError, RecursionError) as exc:
            return {"error": f"`listen/{SPEAKERS}` 를 읽지 못했다 — {masked(str(exc), hide)}"}
        speakers = value.get("speakers") if isinstance(value, dict) else None
        if not isinstance(speakers, list) or len(speakers) > MAX_SPEAKERS or not all(
                isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"].strip() for s in speakers):
            return {"error": f"`listen/{SPEAKERS}` 의 speakers 는 이름(name)이 있는 화자 {MAX_SPEAKERS}명 이하의 목록이다"}
    said = [{k: masked(str(s[k]), hide)[:200] for k in ("name", "gender", "at", "note") if s.get(k) not in (None, "")}
            for s in speakers]
    read = raw / "listen" / READ
    text = masked(read.read_text(encoding="utf-8", errors="replace"), hide)[:MAX_READ] if plain(read) else ""
    return {"output": p.name, "speakers": said, "text": text}


def watch_of(raw: Path, watch: dict, hide: dict[str, str]) -> dict:
    """Only the declared, bounded plain assets, with context and metadata masked before they leave raw."""

    if not plain(raw, stat.S_IFDIR) or not plain(raw / "watch", stat.S_IFDIR):
        return {"error": "눈이 볼 영상 출력이 없다 — `watch.output`"}
    target = watch.get("target", "video")
    formats, limit = (WATCH_IMAGE, MAX_REFERENCE) if target in ("image", "ui") else (
        ({".txt"}, MAX_CONTEXT) if target == "text" else (WATCH_VIDEO, MAX_VIDEO))
    out = {"target": target} if target != "video" else {}
    for key, suffixes, cap in (("output", formats, limit), ("reference", WATCH_IMAGE, MAX_REFERENCE),
                               ("context", WATCH_CONTEXT, MAX_CONTEXT)):
        if key not in watch:
            continue
        name = watch[key]
        if not isinstance(name, str) or Path(name).parent.as_posix() != "watch" \
                or Path(name).suffix.lower() not in suffixes or masked(name, hide) != name:
            return {"error": f"`watch.{key}` 경로가 올바르지 않다"}
        p = raw / name
        if not plain(p) or not 0 < p.stat().st_size <= cap:
            return {"error": "눈이 볼 영상 출력이 없다 — `watch.output`" if key == "output"
                    else f"`watch.{key}` 파일이 없거나 크기 제한을 넘는다"}
        out[key] = p.name
        if key == "output" and target == "text":
            try:
                out["text"] = masked(p.read_text(encoding="utf-8"), hide)
            except UnicodeError:
                return {"error": "평가할 글을 UTF-8로 읽지 못했습니다"}
            if not out["text"].strip():
                return {"error": "평가할 글이 비어 있습니다"}
        if key == "context":
            try:
                text = p.read_text(encoding="utf-8")
                out["intent"] = cleaned(strict(text), hide) if p.suffix.lower() == ".json" else masked(text, hide)
            except (ValueError, RecursionError):
                return {"error": "`watch.context` 를 UTF-8 글 또는 JSON으로 읽지 못했다"}
    return out


def kept_from(raw: Path, out: Path, hide: dict[str, str], listen: dict | None = None,
              watch: dict | None = None) -> str:
    """What a measurement keeps, copied from the folder the script wrote (`raw`) into a new one (`out`): the
    report, decoded strictly, each field masked, written once (one that is not UTF-8 JSON is not kept); the
    backend's log, masked as text in each spelling JSON escaping gives too; the clips `clips_of` accepts; and the
    output the ear hears (`listen`, from `listen_of`), with what `listen_of` read beside it in `listen/heard.json`.
    Nothing else is copied, a linked `raw` is never read through, and `raw` is removed on every exit, a failed copy
    included. Returns why the run cannot keep its result (the copy failed, or `raw` is still there), or empty."""

    why = ""
    try:
        hide = spelled(hide)   # inside: even this failing still removes `raw`
        out.mkdir(parents=True)   # new: the run removed any earlier one, so nothing placed there is kept
        if plain(raw, stat.S_IFDIR):
            if plain(report := raw / "report.json"):
                try:
                    text = json.dumps(cleaned(strict(report.read_text(encoding="utf-8")), hide), ensure_ascii=False,
                                      indent=1)
                except (ValueError, RecursionError):   # not UTF-8 JSON; a failed read (`OSError`) stops the run
                    text = None
                if text is not None:
                    written(out / "report.json", text)
            if plain(log := raw / "serve.log"):
                written(out / "serve.log", masked(log.read_text(encoding="utf-8", errors="replace"), hide))
            for log in sorted(raw.glob(SCRIPT_LOG.format("*"))) + sorted(raw.glob(SCRIPT_LOG.format("*") + ".times")):
                if plain(log):   # what the measuring script printed, and when: every end keeps it (owner, 12-02)
                    written(out / log.name, masked(log.read_text(encoding="utf-8", errors="replace"), hide))
            if names := clips_of(raw, hide):
                (out / "clips").mkdir()
                for name in names:
                    staged(out / "clips" / name, lambda part, name=name: shutil.copyfile(
                        raw / "clips" / name, part, follow_symlinks=False))
            if listen and listen.get("output"):
                (out / "listen").mkdir()
                staged(out / "listen" / listen["output"], lambda part: shutil.copyfile(
                    raw / "listen" / listen["output"], part, follow_symlinks=False))
                written(out / "listen" / "heard.json", json.dumps(listen, ensure_ascii=False, indent=1))
            if watch and watch.get("output"):
                # Recheck at the copy boundary too, as for the clips; never keep an arbitrary script manifest.
                assets = {k: "watch/" + watch[k] for k in ("output", "reference", "context") if watch.get(k)}
                if "target" in watch:
                    assets["target"] = watch["target"]
                safe = watch_of(raw, assets, hide)
                if "error" in safe:
                    raise OSError(safe["error"])
                (out / "watch").mkdir()
                for key in ("output", "reference"):
                    if key == "output" and "text" in safe:
                        written(out / "watch" / safe[key], safe.pop("text"))
                    elif safe.get(key):
                        staged(out / "watch" / safe[key], lambda part, key=key: shutil.copyfile(
                            raw / "watch" / safe[key], part, follow_symlinks=False))
                if safe.get("context"):
                    intent = safe["intent"]
                    written(out / "watch" / safe["context"], json.dumps(intent, ensure_ascii=False)
                            if Path(safe["context"]).suffix.lower() == ".json" else intent)
                written(out / "watch" / "watched.json", json.dumps(cleaned(safe, hide), ensure_ascii=False, indent=1))
    except Exception as exc:   # a failed disk read or write, or anything unforeseen: `raw` is removed all the same
        why = f"실측 결과를 보관하지 못했다 ({type(exc).__name__}) — 디스크를 확인하고 [실측 시작]을 누른다"
    return removed(raw) or why


def korean(text: str) -> bool:
    """Said mostly in Korean and no longer than `ACCOUNT`: a name or an address inside it is fine."""

    hangul = sum("가" <= ch <= "힣" for ch in text)
    return hangul >= 4 and 2 * hangul >= sum(ch.isalpha() for ch in text) and len(text) <= ACCOUNT


def account(checked) -> str:
    """`checked` as the owner may read it: the check made (`how`) and the service's answer (`answer`), each said
    mostly in Korean, or ``""``. The server reads its shape and language, never whether it is true (13e)."""

    parts = [v.strip() if isinstance(v := (checked or {}).get(k) if isinstance(checked, dict) else None, str) else ""
             for k in ("how", "answer")]   # each bounded whole, never cut: the owner reads both
    return f"{parts[0]} — 서비스의 답: {parts[1]}" if all(map(korean, parts)) else ""


ACCOUNT = 600   # the longest `why`, `how` or `answer` the owner is shown; a longer one is not shown


def input_report(bad, plan: dict, hide: dict[str, str], limit: int, env: dict | None = None) -> dict:
    """A report's `input_error`, read against the plan: `error` when it names no input the plan declares or no
    reason, else the input's identity, the script's reason for the build, and the question the owner is asked on
    the measurement screen (plan 13), written by the server and masked whole: the reason and the build's check
    when said in Korean, and what each answer does. A `text` input also keeps the value this measurement gave
    the script (`given`, from `env`), masked: the build reads the owner's words as measured, never a later edit."""

    x = next((x for x in plan["inputs"] if isinstance(bad, dict) and x["id"] == bad.get("input")), None)
    if x is None or not (isinstance(why := bad.get("why"), str) and why.strip()):   # nothing the script wrote is repeated
        return {"error": masked("`report.json` 의 input_error 가 실측 계획의 입력과 이유(why)를 가리키지 않는다", hide)}
    checked = account(bad.get("checked"))   # bounded by `ACCOUNT`, so never cut here
    said = f"스크립트가 적은 이유: {why.strip()}" if korean(why.strip()) else "스크립트가 이유를 한국어로 적지 않았다"
    asked = (f"실측 스크립트가 주인이 넣은 입력 {x['id']}({x['what']})이 틀렸다고 했다 — {said}"
             + (f" — 빌드가 확인한 것: {checked}" if checked else "")
             + " — 새 값을 넣으면 바로 다시 잰다. 이 값이 맞으면 그대로 [실측 시작]을 누른다: 빌드가 프로그램을 고친다")
    given = (env or {}).get(x["env"]) if x["kind"] == "text" else None
    return {"input_error": {"input": x["id"], "env": x["env"], "what": x["what"], "kind": x["kind"],
                            "why": masked(why, hide)[:limit], "asked": masked(asked, hide),
                            **({"given": masked(given if isinstance(given, str) else "", hide)[:limit]}
                               if x["kind"] == "text" else {})}}


def keep_given(record: dict, out: Path) -> None:
    """The text `input_report` read moves from the record into the measurement's folder (`given.txt`), which only
    the repair turn reads: the record, which every status response carries, keeps `given` as whether it was kept."""

    bad = record.get("input_error")
    if isinstance(bad, dict) and isinstance(text := bad.get("given"), str):
        try:
            written(out / GIVEN, text)
            bad["given"] = True
        except OSError:   # the repair goes without the quote; the record still tells it from an earlier version's
            bad["given"] = False


GIVEN = "given.txt"
SCRIPT_LOG = "oneshot-script-{}.log"   # an episode's measuring-script output in `{out}`, as it ran (`runtime.gate`)


# -- The screen -------------------------------------------------------------------------------------------


def automated_pass(plan, run, *, spec=None):
    """Only an active, non-revision slice may narrow the evidence for a new owner verdict."""
    from . import oneshot_measure_scope, oneshot_slice

    active = oneshot_slice.current(spec or {})
    episodes = oneshot_measure_scope.slice_episodes(spec, plan) if active and not active.get("revision") else None
    return automated_episodes_pass(plan, run, episodes)


def automated_episodes_pass(plan, run, episodes):
    """Check all evidence for the ordered episodes, or the entire plan when no scope was supplied."""
    from . import oneshot_ear, oneshot_watch

    if not plan or plan.get("during") or oneshot_ear.hears(plan) or oneshot_watch.watches(plan):
        return False
    # With clips enabled, the plan must explicitly declare both silent and no_video.
    if plan.get("clips") and not (plan.get("listen") and plan.get("watch")):
        return False
    if any(run.get(k) for k in ("owner", "manual", "partial", "clips", "episode", "violations", "error", "input_error", "code")):
        return False
    metrics = plan.get("metrics") or []
    if episodes is None:
        episodes = sorted(plan.get("episodes") or [], key=lambda e: e.get("tier") != "replay")
    else:
        ids = {mid for e in episodes for mid in e["metrics"]}
        metrics = [m for m in metrics if m["id"] in ids]
        if {m["id"] for m in metrics} != ids:
            return False
    if not episodes or not metrics or any(m.get("person") or m.get("cost_tier") == "owner" for m in metrics):
        return False
    if any(e.get("listen") or e.get("watch") or (e.get("evaluation") or {}).get("gate") in ("owner", "ai_owner")
           for e in episodes):
        return False
    done, rows = run.get("episodes") or [], run.get("metrics") or []
    return ([e.get("id") for e in done] == [e["id"] for e in episodes]
            and all(e.get("ok") is True and not e.get("error") for e in done)
            and len(rows) == len(metrics)
            and {m.get("id") for m in rows if m.get("ok") is True and not m.get("person")} == {m["id"] for m in metrics})


def next_step(o: dict, plan=None, *, spec=None) -> str:
    if plan and plan.get("pre_measure") and not plan["episodes"]:
        return "review"
    if ready_for_review(o):
        return "review"
    mode = next_mode(o)
    if mode == "owner" and not (o.get("fix") or o.get("defects_pending")):
        last = o["measures"][-1]
        if last.get("n") != o.get("measure_restart_after") and automated_pass(plan, last, spec=spec):
            return "decide"
    return mode


def _live_fields(r: dict) -> dict:
    raw = r.get("live")
    if isinstance(raw, dict):
        return {k: raw.get(k) for k in ("attempt", "generation", "phase", "queue_seconds", "exec_seconds",
                                        "reason_code", "reason", "ahead", "holders", "at")}
    return {}


def running_measurement(spec, number, halt):
    o = spec["oneshot"]
    r = RUNNING.get(spec["repo"]) or {}
    if (o.get("working") != "measure" or halt is None or r.get("halt") is not halt
            or r.get("head") != o["built_head"] or r.get("n") != number):
        return None
    live = _live_fields(r)
    return {**{k: r[k] for k in ("n", "mode", "ts", "cut", "ended")},
            **({"approval": r["approval"]} if r.get("approval") else {}),
            **({"gpu": r["gpu"]} if r.get("gpu") is not None else {}),
            **({"live": live} if live else {}),
            **({"chapter_id": r["chapter_id"]} if r.get("chapter_id") else {}),
            **({"episode": r["episode"]} if r.get("episode") else {})}


def smoke_stage(root, stage, key, marker, *, allow_history=True):
    row = {"id": stage["id"], "owns": len(stage["owns"]), "minutes": stage["minutes"],
           "cached": False, "verified": bool(key), "log_tail": ""}
    if not key and not allow_history:
        return row
    folder = root / stage["id"]
    try:
        if not all(plain(p, stat.S_IFDIR) for p in (root.parent, root, folder)):
            return row
        candidates = [folder / key[:16]] if key else folder.iterdir()
        dirs = [d for d in candidates if plain(d, stat.S_IFDIR)]
        if dirs:
            out = max(dirs, key=lambda d: d.stat().st_mtime_ns)
            row["cached"] = plain(out / marker)
            log = out / "smoke.log"   # The gate masks launch secrets before publishing the marker.
            if row["cached"] and plain(log):
                with log.open("rb") as stream:
                    size = stream.seek(0, os.SEEK_END)
                    stream.seek(max(0, size - 8192))
                    tail = stream.read(8192).decode("utf-8", errors="replace")
                row["log_tail"] = errorlog.redact(tail)[-400:]
    except OSError:
        pass   # the builder can replace a cache directory during a poll
    return row


def screen_revision(spec, input_plan):
    try:
        return input_plan(spec)
    except (OSError, ValueError):
        o = spec["oneshot"]
        if o.get("stage") == "measure" and o.get("fix") and o.get("built_head"):
            return input_plan(spec, built_only=True)
        raise


def screen_plan(spec, input_plan, has):
    o = spec["oneshot"]
    extra = {}
    plan, error, head = None, "", o.get("built_head")
    if spec.get("worktree") and (o.get("built_head") or o.get("stage") in ("tests", "build")):
        try:
            head, plan = screen_revision(spec, input_plan)
        except (OSError, ValueError) as exc:
            error = str(exc)
    if plan:
        inputs = [{**x, "given": has(spec, x)} for x in plan["inputs"]]
        plan = {**plan, "inputs": inputs}
        if o.get("stage") != "measure" or head != o.get("built_head"):
            if secrets := [x for x in inputs if x["kind"] == "secret"]:
                extra["measure_secrets"] = {"head": head, "inputs": secrets}
    return head, plan, error, extra


def pre_view(spec, plan, head, has):
    latest = pre_latest(spec["oneshot"], head)
    active = spec["oneshot"].get("active_slice")
    key = f"{spec['repo']}:{active}" if active else spec["repo"]
    live = gate_resources.PRE_LIVE.get(key)
    out = []
    for entry in slice_pre_measures(spec, plan):
        run = latest.get(entry["id"])
        row = {"id": entry["id"], "run": run,
               "missing": [k for k in entry["env"] if not has(spec, {"env": k, "kind": "secret"})]}
        if live and run and run.get("status") == "running" and live.get("attempt") in (0, run.get("n")):
            row["live"] = {k: live.get(k) for k in ("attempt", "generation", "phase", "queue_seconds", "exec_seconds",
                                                    "reason_code", "reason", "ahead", "holders", "at")}
        out.append(row)
    return out


def stage_summary(test):
    if not test:
        return None
    return {k: test[k] for k in ("chapter_id", "head", "ts", "stage_passed", "error", "input_error") if k in test}


def shown(spec: dict) -> dict:
    """The measurement's plan and its inputs, given or not (never a secret's value), the runs, PR #1, and the
    measurement running now: its number, whose it is and when it started, or None while it is still being set up."""

    from . import oneshot_smoke
    from .oneshot_measure import HALTS, has, input_plan, oneshot_spec   # it imports this module

    o = spec["oneshot"]
    head, plan, error, extra = screen_plan(spec, input_plan, has)
    if o.get("stage") not in ("tests", "build", "measure", "review"):
        plan = None
    if not plan and not (o.get("built_head") and (o.get("measures") or o.get("stage") == "measure")):
        return extra
    runs = [{k: v for k, v in m.items() if k != "folder"} for m in o.get("measures") or []]
    if runs and not exclusions.current(o, runs[-1]) and runs[-1].get("status") == "owner":
        runs[-1].update(status="stale", error="프로젝트 제외 결정 전의 확인 요청입니다.")
    running = running_measurement(spec, len(runs) + 1, HALTS.get(spec["repo"]))
    stage_test = newest(o, "stage_tests")
    root, keys = oneshot_smoke.cached_stages(spec, oneshot_spec.existing_folder(spec) / "smoke", head)
    allow_history = "text_ts" not in (o.get("smoke_revision") or {})
    smoke = [smoke_stage(root, s, keys.get(s["id"]), SMOKE_DONE, allow_history=allow_history)
             for s in (plan or {}).get("smoke", {}).get("stages", [])]
    return {**extra, "measure": {"plan": plan, "error": error, "runs": runs,
                        "stage_test": stage_summary(stage_test),
                        "pre_measure": pre_view(spec, plan, head, has),
                        "pr": o.get("pr" if o.get("active_slice") else "pr1"), "head": head,
                        "next": next_step(o, plan, spec=spec), "running": running, "episode_from": exclusions.episode(o),
                        "smoke_status": smoke, **evaluation_view(o, plan or {}, running)}}


class Journal:
    """A turn's answer on disk as it streams, `answer-<role>-<time>.txt` in `folder`, named in `live` (the turn's
    `inflight`): a server that dies, is cut or restarts mid-turn leaves every character it got, and the restart's stop
    names it. It is never removed: a paid answer is never thrown away, whatever became of the turn. A turn with `hide`
    keeps no live copy, since its secrets are masked only once the whole text is in (`answer_kept`)."""

    SYNC = 5.0   # seconds between syncs: a dying server keeps everything flushed, a power cut what was synced

    def __init__(self, folder: Path, role: str, hide: dict[str, str] | None, live: dict) -> None:
        self.path = None if hide else stamped(folder, f"answer-{role}", "")
        self.file, self.synced = None, time.monotonic()
        if self.path:
            self.file, live["journal"] = self.path.open("x", encoding="utf-8", newline=""), str(self.path)

    def write(self, text: str) -> None:
        if self.file:
            self.file.write(text)
            self.file.flush()
            if time.monotonic() - self.synced > self.SYNC:
                os.fsync(self.file.fileno())
                self.synced = time.monotonic()

    def close(self) -> None:
        if self.file:
            self.file.close()


def stamped(folder: Path, stem: str, label: str) -> Path:
    """A path no earlier copy has, `<stem>-<time>[-<label>].txt`: a later answer never overwrites an earlier one."""

    folder.mkdir(parents=True, exist_ok=True)
    while True:
        path = folder / f"{stem}-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**9:09d}{label and '-' + label}.txt"
        if not path.exists():
            return path


def answer_kept(folder: Path, name: str, final: str, streamed: str,
                hide: dict[str, str] | None) -> tuple[str, dict[str, str]]:
    """A model answer saved whole and masked as `<name>-<time>-final.txt` and, when it differs, `-streamed.txt` (every
    character streamed): `refused-…` for a refused or failed one, `cut-…` for one a provider stopped at its output limit
    and continued. Each copy has its own name and is never removed or overwritten: an isolated turn keeps no
    transcript, so without it what the model wrote is gone (2026-11-30, a design rewrite of about 100,000 characters
    refused twice, and again after). Returns the words that name the copies, or nothing when none could be written,
    and the copies by label."""

    saved = {}
    try:
        for label, text in (("final", final), ("streamed", streamed if streamed != final else "")):
            if text:
                with (path := stamped(folder, name, label)).open("x", encoding="utf-8", newline="") as file:
                    file.write(masked(text, hide))
                saved[label] = str(path)
    except OSError:
        pass   # the stop still says why; only a copy is missing
    return (f" (답: {', '.join(f'`{p}`' for p in saved.values())})" if saved else ""), saved


def measured_text(o: dict, head: str) -> str:
    """The current build's measurement and the original owner decision."""

    evidence = pre_passes(o, head)
    m = measured(o, head)
    if not m:
        if evidence and o.get("verify", {}).get("measure") == []:
            return "\nPre-measurement evaluations:\n" + json.dumps(evidence, ensure_ascii=False) + "\n"
        return ""
    approval = owner_approval(o)
    shown = {"metrics": m.get("metrics"), "notes": m.get("notes", ""), "owner": approval["owner"].get("note", ""),
             **{k: m[k] for k in ("timings", "violations") if m.get(k)},
             **({"ear": m["ear"]} if m.get("ear") else {}), **({"eye": m["eye"]} if m.get("eye") else {})}
    if evidence:
        shown["pre_measure"] = evidence
    scenarios = []
    for e in m.get("episodes") or []:
        if e.keys() & {"eye", "ear", "owner"}:
            row = {k: e[k] for k in ("id", "ok", "owner") if k in e}
            for key in ("eye", "ear"):
                if key in e:
                    row[key] = {k: e[key][k] for k in ("majors", "minor", "scores", "rubric") if k in e[key]}
            scenarios.append(row)
    if scenarios:
        shown["episodes"] = scenarios
    if m is not approval:
        return (f"\nThis HEAD passed automatic measurement. The owner approved the earlier measurement "
                f"on `{approval['head']}`. The owner note belongs to that approval.\n\n"
                f"```json\n{json.dumps(shown, ensure_ascii=False)}\n```\n")
    return ("\nThe owner ran this HEAD against the real services and approved the measurement: each metric with "
            "its threshold and whether it passed, the measuring script's notes, what the owner wrote after "
            "listening to the clips" + (", and what the ear (a model hearing the output beside the real original) "
                                        "heard" if m.get("ear") else "")
            + (", and what the eye watched against the video requirements, reference and intent" if m.get("eye") else "")
            + f".\n\n```json\n{json.dumps(shown, ensure_ascii=False)}\n```\n")
