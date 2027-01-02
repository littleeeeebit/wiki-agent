"""oneshot step 12: the measurement plan the build agent commits, `.wiki/measure.json` (`PLAN`), checked as the
server runs it (`checked`) and read at the built HEAD (`planned`). `oneshot_measure` runs it.
"""

from __future__ import annotations

import math
import operator
import re
import stat
import sys
from pathlib import Path

import machine

from common import masked

from . import (oneshot_build, oneshot_chapter_engine, oneshot_listening, oneshot_measure_app as product,
               oneshot_needs, oneshot_profile, oneshot_slice)
from .oneshot_measurement_evidence import plan_revision
from . import oneshot_exclusions as exclusions
from .oneshot_contract import AD_SCENARIOS, ad_inspections
from .oneshot_kept import DEV_ENV, LISTEN, cleaned, committed, input_report, label_of, launched, plain, strict

PLAN = ".wiki/measure.json"
IID = re.compile(r"M[1-9]\d*")
MID = re.compile(r"[a-z][a-z0-9_]{0,40}")
MAX_TEXT = 2_000   # an input's typed value and the owner's note
OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "==": operator.eq}
MAX_MINUTES, MAX_SERVE_SECONDS = 240, 600   # `MAX_MINUTES`: one episode's hang guard, never a pass bound
HEALTH = re.compile(r"http://(?:127\.0\.0\.1|localhost)(?::(?P<port>[0-9]{1,5}))?(/\S*)?")
DEV_UI_MODES = {"app": ["route", "embedded"], "serve": ["route"]}


def step_problem(s, where: str) -> str:
    """Why one guide step does not say which window, what to press and what the owner then sees, or empty."""

    if not isinstance(s, dict) or not all(isinstance(s.get(k), str) and s[k].strip() for k in ("window", "do", "see")):
        return f"{where}: 단계마다 `window`(어느 창), `do`(무엇을 누르거나 넣는지), `see`(그러면 보이는 것)를 적는다"
    if "url" in s and not (isinstance(s["url"], str) and s["url"].startswith("https://")):
        return f"{where}: `url` 은 https:// 주소다"
    if "copy" in s and not (isinstance(s["copy"], str) and s["copy"].strip()):
        return f"{where}: `copy` 는 그 화면에서 복사할 값의 이름이다"
    return ""


RESOURCE_KEYS = {"compute", "ram_gb", "ram_peak_gb", "vram_peak_gb", "cpu_slots"}
COMPUTE = ("none", "exclusive", "unknown")   # `unknown` is what an omission means: exclusive admission
CAPACITY: dict | None = None   # this PC's physical limits, read once per process; tests replace it


def capacity() -> dict:
    """What this PC physically has for resource validation: RAM, the largest GPU's memory and the CPU cores. A part
    it cannot read is left out, never guessed, so the check it guards is skipped rather than invented."""

    global CAPACITY
    if CAPACITY is None:
        found = {}
        try:
            size = machine.size()
            if isinstance(ram := size.get("ram_gb"), (int, float)) and ram > 0:
                found["ram_gb"] = float(ram)
            vrams = [g["vram_gb"] for g in size.get("gpus") or []
                     if isinstance(g, dict) and isinstance(g.get("vram_gb"), (int, float)) and g["vram_gb"] > 0]
            if vrams:
                found["vram_gb"] = float(max(vrams))
            cores = (size.get("cpu") or {}).get("cores")
            if type(cores) is int and cores > 0:
                found["cpu_slots"] = cores
        except Exception:  # noqa: BLE001 -- an unreadable machine leaves the check out, never a guess
            found = {}
        CAPACITY = found
    return CAPACITY


def impossible(values: dict, where: str) -> None:
    """Refuse a declaration this PC can never grant: its own RAM, GPU memory or CPU cores."""

    limits = capacity()
    for name in ("ram_gb", "ram_peak_gb"):
        if name in values and "ram_gb" in limits and values[name] >= limits["ram_gb"]:
            raise ValueError(f"`{where}.{name}` 은 이 PC 의 RAM {limits['ram_gb']:g} GB 보다 작아야 한다")
    if "vram_peak_gb" in values and "vram_gb" in limits and values["vram_peak_gb"] >= limits["vram_gb"]:
        raise ValueError(f"`{where}.vram_peak_gb` 은 이 PC 의 GPU 메모리 {limits['vram_gb']:g} GB 보다 작아야 한다")
    if "cpu_slots" in values and "cpu_slots" in limits and values["cpu_slots"] > limits["cpu_slots"]:
        raise ValueError(f"`{where}.cpu_slots` 는 이 PC 의 CPU 코어 {limits['cpu_slots']} 개보다 클 수 없다")


def resources(source, where: str = "resources") -> dict:
    """One scope's declared resources, checked: `compute` (none, exclusive, unknown), `ram_gb` (the minimum free
    RAM floor PR #583 kept), `ram_peak_gb`, `vram_peak_gb` and `cpu_slots`. `{}` when the scope declares none.
    `ValueError` in the owner's words."""

    if not isinstance(source, dict) or "resources" not in source:
        return {}
    limits = source["resources"]
    if not isinstance(limits, dict) or not limits or set(limits) - RESOURCE_KEYS:
        raise ValueError(f"`{where}` 는 compute, ram_gb, ram_peak_gb, vram_peak_gb, cpu_slots 만 담은 객체다")
    found = {}
    if "compute" in limits:
        if limits["compute"] not in COMPUTE:
            raise ValueError(f"`{where}.compute` 는 none, exclusive, unknown 중 하나다")
        found["compute"] = limits["compute"]
    for name in ("ram_gb", "ram_peak_gb", "vram_peak_gb"):
        if name in limits:
            value = limits[name]
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"`{where}.{name}` 에는 양의 유한수를 적어 주세요.")
            found[name] = value
    if "cpu_slots" in limits:
        if type(limits["cpu_slots"]) is not int or limits["cpu_slots"] < 1:
            raise ValueError(f"`{where}.cpu_slots` 는 1 이상의 정수다")
        found["cpu_slots"] = limits["cpu_slots"]
    impossible(found, where)
    return found


def merged(*layers: dict) -> dict:
    """Field-by-field resource override: a nearer scope replaces only the fields it names, and `compute` left
    unsaid is the conservative `unknown`."""

    found = {}
    for layer in layers:
        found.update(layer)
    if found:
        found.setdefault("compute", "unknown")
    return found


def smoke_scopes(smoke: dict, raw, defaults: dict) -> None:
    """Each smoke scope's effective resources, field by field: defaults, `smoke`, `smoke.input` and every stage."""

    if not isinstance(raw, dict):
        return
    own = merged(defaults, resources(raw, "smoke.resources"))
    if own:
        smoke["resources"] = own
    given = raw.get("input")
    scope = merged(own, resources(given if isinstance(given, dict) else {}, "smoke.input.resources"))
    if scope:
        smoke["input"]["resources"] = scope
    for n, (stage, declared) in enumerate(zip(smoke["stages"], raw.get("stages") or [])):
        scope = merged(own, resources(declared if isinstance(declared, dict) else {}, f"smoke.stages[{n}].resources"))
        if scope:
            stage["resources"] = scope


def slice_scope(spec: dict, o: dict) -> tuple[set[str], dict, dict, dict]:
    """A rescued slice may retain the checkpoint's full plan, but owes only its own checks."""

    slice_ = oneshot_slice.current(spec)
    allowed_design = slice_design = o.get("design") or {}
    reqs = spec.get("requirements") or []
    if slice_:
        slice_design, part_reqs = oneshot_slice.part(spec)
        if not o.get("rescue"):
            allowed_design, reqs = slice_design, part_reqs
    return {str(r["id"]) for r in reqs}, allowed_design, slice_design, slice_


def outside_ids(design: dict) -> set[str]:
    return {str(x["id"]) for x in design.get("outside") or []}


def no_measure(slice_: dict) -> bool:
    """A slice whose `verify.measure` is an explicit empty list: gate and smoke alone, an empty `metrics` its own."""

    return bool(slice_) and isinstance(slice_.get("verify"), dict) and slice_["verify"].get("measure") == []


def unnamed(metrics: list, slice_: dict) -> bool:
    """Why the `metrics` list is refused: none without an empty `verify.measure`, or repeating ids."""

    return (not metrics and not no_measure(slice_)) or len({m["id"] for m in metrics}) != len(metrics)


def due_cases(o: dict, design: dict, slice_: dict) -> dict:
    """The deferred contract checks of the slice's own planned tests, else the run's own."""

    return oneshot_build.deferred({"design": design}) if slice_ else oneshot_build.deferred(o)


def inspected(o: dict, design: dict, slice_: dict) -> bool:
    return ad_inspections({"design": design} if slice_ else o)


def verify_problems(slice_: dict, metrics: list, smoke: dict) -> str:
    """The slice's own check the built plan must answer: its `verify.smoke` stage ids in `smoke.stages` and its
    `verify.measure` requirements reached by the metrics. Empty when it holds or the run is unsliced."""

    if not slice_:
        return ""
    verify = slice_.get("verify") if isinstance(slice_.get("verify"), dict) else {}
    stages = {st["id"] for st in smoke["stages"]}
    if missing := [str(x) for x in verify.get("smoke") or [] if str(x) not in stages]:
        return f"조각 `{slice_['id']}` 의 `verify.smoke` 단계가 스모크 계획에 없다: {', '.join(missing)}"
    reached = {str(r) for m in metrics for r in m["requirements"]}
    if missing := [str(x) for x in verify.get("measure") or [] if str(x) not in reached]:
        return f"조각 `{slice_['id']}` 의 `verify.measure` 를 재는 측정값이 없다: {', '.join(missing)}"
    return ""


def cost_tier(metric: dict) -> str:
    default = "owner" if metric.get("person") else "paid_external" if metric.get("calls") else "free_deterministic"
    tier = metric.get("cost_tier", default)
    if tier not in ("free_deterministic", "free_local", "paid_external", "owner"):
        raise ValueError(f"{metric['id']}: `cost_tier`는 free_deterministic, free_local, paid_external, owner 중 하나입니다")
    return tier


def check_command(command, name):
    if not isinstance(command, str) or command.count("{out}") != 1 or not oneshot_build.chained(command.replace("{out}", "x")):
        raise ValueError(f"`{name}` 는 결과 폴더 자리 `{{out}}` 를 한 번 담은 실측 명령이고, {oneshot_build.CHAIN}")
    if "{out}" not in oneshot_build.links(command)[-1]:
        raise ValueError(f"`{name}` 의 결과 폴더 자리 `{{out}}` 는 사슬의 마지막 명령에 둔다 — 그 명령이 실측이고, "
                         "앞의 명령은 준비만 한다")


def check_stages(chapters, episodes, path, tools):
    for row in chapters.get("chapters", []):
        if stage := row.get("stage_command"):
            check_command(stage, "stage_command")
            if tools is not None and (bad := oneshot_build.undeclared(path, stage.replace("{out}", "x"), tools)):
                raise ValueError("단계 명령에서 확인되지 않은 프로그램을 호출합니다 — " + ", ".join(bad))
            episode = next(e for e in episodes if e["id"] == row["episode"])
            if not set(row["metrics"]) <= set(episode["metrics"]):
                raise ValueError("단계 명령의 지표는 같은 에피소드에 있어야 합니다.")


def multi_stage(value):
    return len(value.get("smoke", {}).get("stages", [])) >= 2 or any(
        len(e.get("metrics", [])) >= 2 for e in value.get("episodes", []))


def requires_dev_workbench(value, spec):
    if spec["oneshot"].get("stage") == "done" or no_measure(oneshot_slice.current(spec)):
        return False
    return ("chapters" in value or multi_stage(value) or any(source.get(k)
            for source in [value, *value.get("episodes", [])] for k in ("clips", "listen", "watch")))


def workbench(value, spec, chapters, part):
    required = requires_dev_workbench(value, spec)
    if not required and "dev_ui" not in value:
        return {}
    ui = value.get("dev_ui")
    rows = chapters.get("chapters", [])
    if required and len(rows) < (2 if multi_stage(value) else 1):
        raise ValueError("다단계 실측에는 chapters와 dev_ui가 필요합니다. 각 단계를 별도로 선언하세요.")
    modes = DEV_UI_MODES[part]
    if not isinstance(ui, dict) or ui.get("mode") not in modes:
        raise ValueError(f"{part} 계획의 dev_ui.mode는 {' 또는 '.join(modes)}입니다.")
    if ui["mode"] == "route":
        check_route(ui)
    skeleton = ui.get("skeleton")
    keys = {"stages", "artifacts", "feedback"}
    if not isinstance(skeleton, dict) or set(skeleton) != keys or not all(
            isinstance(i, str) and i.strip() for i in skeleton.values()) or len(set(skeleton.values())) != 3:
        raise ValueError("dev_ui.skeleton에 stages, artifacts, feedback의 서로 다른 식별자가 필요합니다.")
    if ui.get("lock") != {"feature_id": "dev-debug", "release_hash_env": "ONESHOT_DEV_LOCK_HASH"}:
        raise ValueError("dev_ui.lock에 dev-debug와 ONESHOT_DEV_LOCK_HASH를 지정하세요.")
    if required:
        check_checkpoints(value, rows)
    return {"dev_ui": ui}


def check_checkpoints(value, rows):
    for row in rows:
        if not row["owns"] or not row.get("artifacts") or not row.get("episode"):
            raise ValueError(f"{row['id']}에 episode, owns, artifacts를 지정하세요.")
        if row.get("cache_key_inputs") and not row.get("stage_command"):
            raise ValueError(f"{row['id']} 단독 실행에 stage_command가 필요합니다.")
    for e in value.get("episodes", []):
        if not any(r["episode"] == e["id"] for r in rows):
            raise ValueError(f"{e['id']} 에피소드에 chapters를 지정하세요.")


PRE_ID = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}")
RUNTIME_ENV = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR", "HOME",
               "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
               "JAVA_HOME", "GRADLE_USER_HOME", "LANG", "LC_ALL"}


def pre_artifacts(items):
    if not isinstance(items, list) or not items:
        raise ValueError("pre_measure.artifacts에 보관할 파일을 지정하세요.")
    result, ids, paths = [], set(), set()
    for item in items:
        if not isinstance(item, dict) or set(item) - {"id", "path", "kind", "required"}:
            raise ValueError("pre_measure.artifacts에 id, path, kind, required를 지정하세요.")
        name, path = item.get("id"), item.get("path")
        if not isinstance(name, str) or not PRE_ID.fullmatch(name) or name in ids:
            raise ValueError("pre_measure.artifacts의 id는 서로 다른 짧은 식별자입니다.")
        if not isinstance(path, str) or path.casefold() in paths or not safe_artifact(path):
            raise ValueError("pre_measure.artifacts의 path는 서로 다른 안전한 상대 경로입니다.")
        if item.get("kind") not in ("json", "jsonl", "md", "txt", "csv") or type(item.get("required", True)) is not bool:
            raise ValueError("pre_measure.artifacts의 kind와 required를 확인하세요.")
        ids.add(name)
        paths.add(path.casefold())
        result.append({"required": True, **item})
    return result


def safe_artifact(path):
    return not re.search(r'[\\:*?"<>|\x00-\x1f]', path) and all(
        part and not part.endswith((".", " ")) and not re.fullmatch(
            r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]", part.split(".")[0].strip(), re.I)
        for part in path.split("/"))


def references(entry, field, allowed):
    names = entry.get(field, [])
    if not isinstance(names, list) or not all(isinstance(n, str) and n in allowed for n in names) or len(set(names)) != len(names):
        raise ValueError(f"pre_measure.{field}에는 선언한 이름을 중복 없이 적으세요.")
    return names


def pre_secrets(design, inputs):
    secrets = {n["env"] for x in design.get("outside") or [] for n in x.get("needs") or [] if n["kind"] == "secret"}
    secrets.update(x["env"] for x in inputs if x["kind"] == "secret")
    return {k for k in secrets - RUNTIME_ENV if oneshot_needs.ENV.fullmatch(k)
            and not launched(k) and not oneshot_needs.LAUNCH.fullmatch(k) and not oneshot_needs.STARTED.fullmatch(k)}


def _check_estimate_text(entry: dict, where: str) -> dict:
    out: dict = {}
    if (models := entry.get("models")) is not None:
        if not isinstance(models, list) or not all(isinstance(m, str) and m.strip() for m in models):
            raise ValueError(f"{where}: `models` 는 모델 이름 문자열 목록이어야 합니다.")
        out["models"] = [m.strip() for m in models]
    for key in ("why", "positive", "negative"):
        if (text := entry.get(key)) is not None:
            if not isinstance(text, str):
                raise ValueError(f"{where}: `{key}` 는 문자열이어야 합니다.")
            if cleaned := text.strip():
                out[key] = cleaned
    return out


def _estimate_fields(entry: dict, where: str) -> dict:
    """Optional human-friendly cost estimate metadata on `pre_measure` or `episodes` entries."""
    out: dict = {}
    if (val := entry.get("estimated_usd")) is not None:
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0:
            raise ValueError(f"{where}: `estimated_usd` 는 0 이상의 유한한 숫자여야 합니다.")
        out["estimated_usd"] = round(float(val), 4)
    if (calls := entry.get("estimated_calls")) is not None:
        if isinstance(calls, bool) or not isinstance(calls, int) or calls < 0:
            raise ValueError(f"{where}: `estimated_calls` 는 0 이상의 정수여야 합니다.")
        out["estimated_calls"] = calls
    return {**out, **_check_estimate_text(entry, where)}


def pre_measure(value, design, inputs, calls, reqs, path, tools, defaults=None):
    entries = value.get("pre_measure", [])
    if not isinstance(entries, list):
        raise ValueError("pre_measure는 사전 측정 평가 목록입니다.")
    if not entries:
        return {}
    allowed = pre_secrets(design, inputs)
    result = {}
    for n, entry in enumerate(entries):
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not PRE_ID.fullmatch(entry["id"]):
            raise ValueError("pre_measure.id에 짧은 식별자를 적으세요.")
        key = entry["id"]
        if key in result or not isinstance(entry.get("what"), str) or not entry["what"].strip():
            raise ValueError("pre_measure에 서로 다른 id와 평가 내용(what)을 적으세요.")
        command = entry.get("command")
        check_command(command, "pre_measure.command")
        if tools is not None and (bad := oneshot_build.undeclared(path, command.replace("{out}", "x"), tools)):
            raise ValueError("pre_measure에서 확인되지 않은 프로그램을 호출합니다 — " + ", ".join(bad))
        minutes = entry.get("minutes")
        if type(minutes) is not int or not 1 <= minutes <= MAX_MINUTES or "env" not in entry:
            raise ValueError("pre_measure에 minutes(1–240)와 env 목록을 적으세요.")
        scope = merged(defaults or {}, resources(entry, f"pre_measure[{n}].resources"))
        result[key] = dict(id=key, what=entry["what"].strip(), command=command.strip(), minutes=minutes,
                           env=references(entry, "env", allowed), calls=references(entry, "calls", calls),
                           requirements=references(entry, "requirements", reqs), artifacts=pre_artifacts(entry.get("artifacts")),
                           **({"resources": scope} if scope else {}),
                           **_estimate_fields(entry, f"pre_measure[{n}]"))
    return {"pre_measure": list(result.values())}


def runtime_input(env: str, what: str, tools: set[str]) -> bool:
    if what.strip().casefold() in tools or env.endswith(("_EXE", "_BINARY", "_VENV")) or env in {"VENV", "VIRTUAL_ENV"}:
        return True
    name, _, suffix = env.rpartition("_")
    if not name or suffix not in {"PATH", "DIR", "ROOT", "BIN"}:
        return False
    return name.split("_")[-1] in {"MODEL", "MODELS", "WEIGHTS", "VENV"} or any(
        re.search(rf"(?<![a-z0-9]){re.escape(name.lower())}(?![a-z0-9])", label) for label in tools)


def input_guide(x: dict, where: str) -> list:
    """One input's `guide`: the steps that start from nothing, the last naming what to copy to the box."""

    guide = x.get("guide", [] if "resolve" in x else None)
    if not isinstance(guide, list) or len(guide) < 3 and "resolve" not in x:
        raise ValueError(f"{where} {x['id']}: `guide` 는 그 값을 얻는 단계를 처음부터 셋 이상 적은 목록이다")
    for m, s in enumerate(guide, 1):
        if why := step_problem(s, f"{where} {x['id']} {m}단계"):
            raise ValueError(why)
    if guide and "copy" not in guide[-1]:
        raise ValueError(f"{where} {x['id']}: 마지막 단계의 `copy` 에 그 화면에서 복사해 넣을 값을 적는다")
    return guide


def input_resolve(value: dict, x: dict, where: str, row: dict) -> None:
    """An input that names how its value is read back from the run's own records (dub13), checked."""

    if x["resolve"] != {"kind": "dub13-history"} or (x["id"], x["env"], x["kind"]) != (
            "M8", "VKD_DUB13_URL", "text") or not isinstance(value.get("listen"), dict) or value["listen"].get("version") != 2:
        raise ValueError(f"{where}: 지원하지 않는 원본 입력 확인 방식입니다")
    row["resolve"] = x["resolve"]


def input_entry(value: dict, x, where: str, envs: set, secret: set, runtime: set) -> dict:
    """One input row, checked: a value only the owner can give, never a runtime the agent prepares."""

    if not isinstance(x, dict) or not isinstance(x.get("id"), str) or not IID.fullmatch(x["id"]):
        raise ValueError(f"{where}: `id` 는 M1, M2 … 다")
    if x.get("kind") not in ("secret", "text"):
        raise ValueError(f"{where} {x['id']}: `kind` 는 secret(비밀 값) 이나 text(주소 같은 보통 글) 다")
    if not isinstance(x.get("env"), str) or not oneshot_needs.ENV.fullmatch(x["env"]) or x["env"] in envs:
        raise ValueError(f"{where} {x['id']}: `env` 는 서로 다른 대문자 환경 변수 이름이다")
    if launched(x["env"]):
        raise ValueError(f"{where} {x['id']}: `{x['env']}` 는 실측 스크립트를 띄우는 쪽이 정하는 이름이다 — 다른 이름을 쓴다")
    if x["kind"] == "text" and x["env"].upper() in secret:
        raise ValueError(f"{where} {x['id']}: `{x['env']}` 는 설계의 비밀 값이다 — kind 를 secret 으로 적는다")
    if not isinstance(x.get("what"), str) or not x["what"].strip():
        raise ValueError(f"{where} {x['id']}: `what` 이 비었다")
    if x["kind"] == "text" and runtime_input(x["env"], x["what"], runtime):
        raise ValueError(f"{where} {x['id']}: 실행 도구와 모델은 에이전트가 자동으로 준비하고 실측한다 — inputs 에서 뺀다")
    guide = input_guide(x, where)
    envs.add(x["env"])
    row = {k: x[k] for k in ("id", "kind", "env")} | {"what": " ".join(x["what"].split()), "guide": guide}
    if "resolve" in x:
        input_resolve(value, x, where, row)
    return row


def inputs_of(value: dict, spec: dict, o: dict) -> list[dict]:
    """`inputs` as the server reads them, each checked once against the design's secrets and runtime tools."""

    inputs, envs = [], set()
    secret = {n["env"].upper() for _, n in oneshot_needs.secret_needs(spec)}   # the design's secrets stay secret
    runtime = {n["what"].casefold() for n, _ in oneshot_needs.owed(o.get("design") or {}).values()
               if n["kind"] == "tool"}
    for n, x in enumerate(value.get("inputs") or []):
        inputs.append(input_entry(value, x, f"inputs[{n}]", envs, secret, runtime))
    if len({x["id"] for x in inputs}) != len(inputs):
        raise ValueError("`inputs` 의 id 가 겹친다")
    return inputs


def during_of(value: dict) -> tuple[list, list]:
    """The owner's `during` steps and the metric ids each one is needed for."""

    during = value.get("during") or []
    if not isinstance(during, list) or any(why := step_problem(s, f"during {m}단계") for m, s in enumerate(during, 1)):
        raise ValueError(why if isinstance(during, list) else "`during` 은 실측하는 동안 주인이 할 단계의 목록이다")
    serving = [s.get("metrics") for s in during]
    if not all(isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids) for ids in serving):
        raise ValueError("during 의 단계마다 `metrics` 에 그 단계가 있어야 잴 수 있는 측정값 id 를 적는다")
    return during, serving


def metric_bound(m: dict, where: str) -> dict:
    """One metric's `pass`: an op and a number, or `==` and a truth value."""

    bound = m.get("pass")
    if not isinstance(bound, dict) or not isinstance(bound.get("op"), str) or bound["op"] not in OPS \
            or isinstance(bound.get("value"), str) \
            or not isinstance(bound.get("value"), (int, float)) \
            or isinstance(bound["value"], bool) and bound["op"] != "==":
        raise ValueError(f"{where} {m['id']}: `pass` 는 op({', '.join(OPS)})와 숫자 value, 또는 == 와 true/false 다")
    return bound


def inherited_calls(spec: dict, path: Path, slice_: dict) -> dict[str, set]:
    """Only the committed baseline can bind an out-of-slice design call to a particular metric."""
    if not slice_ or not oneshot_slice.merged(spec):
        return {}
    try:
        base = plan_revision(spec, slice_.get("slice_base"))
        if not base or not (raw := committed(path, base, PLAN)):
            return {}
        known = outside_ids(spec["oneshot"].get("design") or {})
        return {m["id"]: known.intersection(m["calls"]) for m in strict(raw.decode("utf-8"))["metrics"]
                if isinstance(m.get("calls"), list)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {}


def metrics_of(value: dict, allowed_reqs: set, allowed_calls: set, spec: dict, path: Path) -> tuple[list[dict], set]:
    """`metrics` as the server judges them, and the outside calls their judgments cover."""

    slice_, inherited = oneshot_slice.current(spec), None
    metrics, covered = [], set()
    for n, m in enumerate(value.get("metrics") or []):
        where = f"metrics[{n}]"
        if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not MID.fullmatch(m["id"]):
            raise ValueError(f"{where}: `id` 전체가 `{MID.pattern}` 형식이어야 합니다 (예: live_delay_s).")
        if not isinstance(m.get("what"), str) or not m["what"].strip():
            raise ValueError(f"{where} {m['id']}: `what` 이 비었다")
        rq, cl = m.get("requirements"), m.get("calls", [])
        if not isinstance(rq, list) or not rq or not set(map(str, rq)) <= allowed_reqs:
            raise ValueError(f"{where} {m['id']}: `requirements` 는 이 값이 재는 요구 번호의 목록이다")
        calls = set(map(str, cl)) if isinstance(cl, list) else set()
        if calls - allowed_calls and inherited is None:
            inherited = inherited_calls(spec, path, slice_)
        if not isinstance(cl, list) or calls - allowed_calls - (inherited or {}).get(m["id"], set()):
            raise ValueError(f"{where} {m['id']}: `calls` 는 설계의 바깥 호출 번호(X1 …)의 목록이다")
        bound = metric_bound(m, where)
        if not isinstance(m.get("person", False), bool):
            raise ValueError(f"{where} {m['id']}: `person` 은 사람이 during 단계를 해야 잴 수 있으면 true 다")
        covered |= calls
        metrics.append({"id": m["id"], "what": " ".join(m["what"].split()), "unit": str(m.get("unit") or ""),
                        "requirements": list(map(str, rq)), "calls": list(map(str, cl)), "pass": bound,
                        "person": m.get("person", False), "cost_tier": cost_tier(m)})
    if unnamed(metrics, slice_):
        raise ValueError("`metrics` 는 id 가 겹치지 않는 하나 이상의 측정값이다")
    return metrics, covered


def loopback_health(url) -> bool:
    match = isinstance(url, str) and HEALTH.fullmatch(url)
    return bool(match and 1 <= int(match["port"] or 80) <= 65535)


def checked(value, spec: dict, path: Path) -> dict:
    """`.wiki/measure.json`, as the server runs it; `ValueError` says what is wrong, in the owner's words."""

    o = spec["oneshot"]
    if not isinstance(value, dict):
        raise ValueError(f"`{PLAN}` 는 serve(또는 app), measure, episodes, smoke, inputs, metrics 를 담은 객체다")
    exclusions.check(o, value, PLAN)
    defaults = merged(resources(value, "resources"))
    desktop = "desktop" in oneshot_profile.kinds_of(o)
    part = "app" if desktop else "serve"
    if ("serve" if desktop else "app") in value:
        raise ValueError("PC 앱을 만드는 실행의 실측은 `app` 으로 그 프로그램을 띄운다 — `serve` 는 적지 않는다" if desktop
                         else "PC 앱을 만들지 않는 실행의 실측은 `serve` 로 백엔드를 띄운다 — `app` 은 적지 않는다")
    serve, measure = value.get(part), value.get("measure")
    if desktop:
        run = product.app_of(serve)
    elif not isinstance(serve, dict) or not isinstance(serve.get("command"), str) \
            or not oneshot_build.chained(serve["command"]):
        raise ValueError(f"`serve.command` 는 백엔드를 화면 없이 띄우고 계속 도는 명령이고, {oneshot_build.CHAIN}")
    if not loopback_health(serve.get("health")):
        raise ValueError(f"`{part}.health` 는 실행한 {'프로그램이' if desktop else '백엔드가'} 200 으로 답하는 "
                         "http://127.0.0.1:포트/경로 주소다")
    seconds = serve.get("seconds", 120)
    if not isinstance(seconds, int) or isinstance(seconds, bool) or not 5 <= seconds <= MAX_SERVE_SECONDS:
        raise ValueError(f"`{part}.seconds` 는 {'프로그램' if desktop else '백엔드'}가 뜨기를 기다릴 초, 5–{MAX_SERVE_SECONDS} 다")
    launch_resources = merged(defaults, resources(serve, f"{part}.resources"))
    command = measure.get("command") if isinstance(measure, dict) else None
    check_command(command, "measure.command")
    action = "build" if desktop else "command"
    launch_command = serve.get(action, "").strip()
    started = " && ".join(filter(None, (launch_command, command.replace("{out}", "x"))))
    if (tools := oneshot_build.tools(o)) is not None and (bad := oneshot_build.undeclared(path, started, tools)):
        raise ValueError(f"확정한 도구도 작업트리 안의 파일도 아닌 프로그램을 부른다: {', '.join(bad)}")
    for field in ("inputs", "during", "metrics"):
        if not isinstance(value.get(field) or [], list):
            raise ValueError(f"`{field}` 는 목록이다")
    inputs = inputs_of(value, spec, o)
    during, serving = during_of(value)
    allowed_reqs, allowed_design, slice_design, slice_ = slice_scope(spec, o)
    allowed_calls = outside_ids(allowed_design)
    allowed_basis = allowed_reqs | {str(a["id"]) for a in allowed_design.get("assumptions") or []}
    required_calls = outside_ids(slice_design)
    metrics, covered = metrics_of(value, allowed_reqs, allowed_calls, spec, path)
    person = {m["id"] for m in metrics if m["person"]}
    if stray := sorted({i for ids in serving for i in ids} - person):
        raise ValueError(f"during 단계가 적은 측정값 {', '.join(stray)} 은 person: true 인 측정값이 아니다")
    if unserved := sorted(person - {i for ids in serving for i in ids}):
        raise ValueError(f"person: true 인 측정값 {', '.join(unserved)} 을 재게 하는 during 단계가 없다")
    excluded_calls = excluded_calls_of(value.get("excluded_calls"), allowed_calls, covered, allowed_basis)
    excluded = {e["call"] for e in excluded_calls}
    if missing := sorted(required_calls - covered - excluded):
        raise ValueError(f"실측이 닿지 않는 바깥 호출이 있다: {', '.join(missing)} — 측정값의 `calls` 에 넣어 진짜로 부르거나, "
                         "승인 설계 근거가 있으면 `excluded_calls` 에 적는다")
    declared_episodes = value.get("episodes") or []
    if metrics or not no_measure(slice_):
        episodes = episodes_of(value.get("episodes"), [m["id"] for m in metrics])
        # Keep resources, listen overrides and retry references paired with their declarations.
        if any(e["tier"] == "replay" for e in episodes):
            episodes.sort(key=lambda e: e["tier"] != "replay")
            declared_episodes = sorted(declared_episodes, key=lambda e: e.get("tier") != "replay")
    elif declared_episodes:
        raise ValueError("측정값이 없는 조각의 `episodes` 는 비운다 — `metrics` 가 비면 재는 에피소드도 없다")
    else:
        episodes = []
    if missing := set(due_cases(o, slice_design, slice_).values()) - {e["id"] for e in episodes}:
        raise ValueError("실측 후 계약 검사에 필요한 에피소드가 없다: " + ", ".join(sorted(missing)))
    if reserved := sorted({n["env"] for _, n in oneshot_needs.secret_needs(spec)
                           if n["env"].upper() in (*DEV_ENV, "ONESHOT_DEV_LOCK_HASH", product.MODE, product.EPISODE, "ONESHOT_EVIDENCE_DIR",
                                                   "ONESHOT_EVIDENCE_HEAD", "ONESHOT_CONTRACT_PINS", "ONESHOT_INSPECTION", "ONESHOT_FOCUS_CASES",
                                                   "ONESHOT_CHAPTER_ID", "ONESHOT_STAGE_IN", "ONESHOT_STAGE_OUT",
                                                   "ONESHOT_STAGE_CACHE_DIR", "ONESHOT_SHARED_RUNTIME")}):
        raise ValueError(f"디자인의 비밀 값 이름 `{reserved[0]}` 는 실측이 스크립트와 프로그램에 넘기는 이름이다 — 디자인에서 "
                         "그 비밀 값의 이름을 바꾼다")
    if desktop and (clash := sorted(({x["env"].upper() for x in inputs} | {n["env"].upper() for _, n in
                                     oneshot_needs.secret_needs(spec)}) & {k.upper() for k in run["env"]})):
        raise ValueError(f"`app.run.env` 의 `{clash[0]}` 는 입력값이나 비밀값의 이름이다 — 실행 설정(`{{data}}` 자리)을 "
                         "덮지 않게 다른 이름을 쓴다")
    launch = {part: {"health": serve["health"], "seconds": seconds}}
    if desktop:
        launch[part]["run"] = run
    if launch_command:
        launch[part][action] = launch_command
    if launch_resources:
        launch[part]["resources"] = launch_resources
    from .oneshot_smoke import declared   # it imports this module's neighbours
    smoke = declared(value.get("smoke"), metrics)
    if why := verify_problems(slice_, metrics, smoke):
        raise ValueError(why)
    chapters = oneshot_chapter_engine.optional(value, episodes, metrics, smoke)
    check_stages(chapters, episodes, path, tools)
    smoke_scopes(smoke, value.get("smoke"), defaults)
    for n, (episode, source) in enumerate(zip(episodes, declared_episodes)):
        scope = merged(defaults, resources(source, f"episodes[{n}].resources"))
        if scope:
            episode["resources"] = scope
    common = value.get("listen")
    episodic = isinstance(common, dict) and "version" in common
    if episodic:
        if type(common["version"]) is not int or common["version"] != 2 or set(common) - {"version", "what", "source", "output"}:
            raise ValueError("지원하지 않는 listen 버전 또는 필드입니다")
        for episode, declared_episode in zip(episodes, declared_episodes):
            override = declared_episode.get("listen", {})
            if not isinstance(override, dict) or set(override) - {"source", "output"}:
                raise ValueError(f"{episode['id']}: listen에는 source와 output을 지정합니다")
            effective = {**common, **override}
            del effective["version"]
            episode["listen"] = listened(effective, True, inputs, episodic=True)
        listen = None
    else:
        if any("listen" in e for e in declared_episodes):
            raise ValueError("에피소드별 listen에는 최상위 listen.version = 2가 필요합니다")
        listen = listened(common, bool(value.get("clips")), inputs)
    watch = watched_plan(value.get("watch"), bool(value.get("clips")), {e["id"] for e in episodes})
    evaluations(episodes, declared_episodes, watch, listen, o.get("ai_eval", "auto"))
    if inspected(o, slice_design, slice_):
        if [e["id"] for e in episodes if e["id"] in AD_SCENARIOS] != AD_SCENARIOS:
            raise ValueError("M10 검수 순서를 확인하세요 — " + ", ".join(AD_SCENARIOS))
        for e in episodes:
            if e["id"] in AD_SCENARIOS and not e.get("evaluation", {}).get("inspection"):
                raise ValueError(f"{e['id']}: 실측 후 검사 전에 M10에 검수 결과를 반환하려면 evaluation.inspection=ad가 필요합니다")
    return {**launch, **({"resources": defaults} if defaults else {}), **chapters, **workbench(value, spec, chapters, part), "measure": {"command": measure["command"].strip()}, "episodes": episodes, "smoke": smoke,
            "inputs": inputs, "during": during, "metrics": metrics, "clips": bool(value.get("clips")),
            **pre_measure(value, allowed_design, inputs, allowed_calls, allowed_reqs, path, tools, defaults),
            **({"excluded_calls": excluded_calls} if excluded_calls else {}),
            **({"listen": listen} if listen else {}),
            **({"watch": watch} if watch else {})}


def effective_gate(rule, policy):
    # Keep the evidence contract and any owner decision even when the AI check is disabled.
    gate = rule["gate"]
    if gate in ("ai", "ai_owner") and (policy == "off" or policy == "auto" and rule["target"] == "text"):
        rule.update(gate="owner" if gate == "ai_owner" else "metrics", ai_skipped=True)
        rule.pop("min_score", None)
    return rule


def evaluations(episodes, declared, watch, listen, policy="auto"):
    """Resolve the video shorthand and explicit scenario rules once, before running any producer."""
    videos = set((watch or {}).get("episodes", []))
    earlier = set()
    for e, source in zip(episodes, declared):
        eid = e["id"]
        if "evaluation" not in source and eid not in videos:
            earlier.add(eid)
            continue
        rule = source.get("evaluation", {})
        if not isinstance(rule, dict) or set(rule) - {"target", "gate", "criteria", "min_score", "retry", "inspection"}:
            raise ValueError(f"{eid}: evaluation 설정이 올바르지 않습니다")
        target = rule.get("target", "video" if eid in videos else "metrics")
        if target not in ("metrics", "video", "audio", "video_audio", "image", "ui", "text"):
            raise ValueError(f"{eid}: evaluation.target을 확인하세요")
        video = target in ("video", "video_audio")
        audio = target in ("audio", "video_audio")
        if video and not (watch or {}).get("output") or eid in videos and not video:
            raise ValueError(f"{eid}: 영상 평가 대상과 watch 선언이 맞지 않습니다")
        if audio and not (e.get("listen") or listen or {}).get("output"):
            raise ValueError(f"{eid}: 음성 평가에는 listen 출력이 필요합니다")
        if "listen" in e and not audio:
            raise ValueError(f"{eid}: listen.version 2를 사용하면 audio 또는 video_audio를 지정하세요")
        gate = rule.get("gate", "metrics" if target == "metrics" else "ai")
        if gate not in (("metrics", "owner") if target == "metrics" else ("ai", "owner", "ai_owner")):
            raise ValueError(f"{eid}: 평가 대상과 통과 조건(gate)이 맞지 않습니다")
        if "inspection" in rule and (rule["inspection"] != "ad" or target != "video" or gate == "owner"
                                     or not watch.get("reference")):
            raise ValueError(f"{eid}: 광고 회차 검수에는 inspection=ad, video, AI 평가와 watch.reference가 필요합니다")
        criteria = rule.get("criteria", [])
        if not isinstance(criteria, list) or len(criteria) > 12 or any(
                not isinstance(c, str) or not c.strip() or len(c) > 300 for c in criteria):
            raise ValueError(f"{eid}: criteria에는 300자 이하의 기준을 최대 12개까지 적습니다")
        if target == "metrics" and gate == "metrics" and criteria:
            raise ValueError(f"{eid}: 수치 검사만 할 때는 metrics의 pass에 기준을 지정합니다")
        if "min_score" in rule and (type(rule["min_score"]) is not int or not 1 <= rule["min_score"] <= 5
                                    or gate == "owner" or target in ("metrics", "audio")):
            raise ValueError(f"{eid}: min_score는 영상·이미지·화면·글 AI 평가의 1–5점입니다")
        retry = rule.get("retry", "current")
        if retry not in ("current", "all") and (not isinstance(retry, list) or not retry
                or not all(isinstance(i, str) and i in earlier for i in retry) or len(set(retry)) != len(retry)):
            raise ValueError(f"{eid}: retry는 current, all 또는 앞선 에피소드 id의 중복 없는 목록입니다")
        e["evaluation"] = effective_gate({**rule, "target": target, "gate": gate,
                                          "criteria": [c.strip() for c in criteria]}, policy)
        if video:
            videos.add(eid)
        earlier.add(eid)
    if videos:
        watch["episodes"] = [e["id"] for e in episodes if e["id"] in videos]
    elif (watch or {}).get("output") and any("evaluation" in e for e in episodes):
        raise ValueError("에피소드별 평가에서는 watch 출력을 평가할 video 또는 video_audio를 지정하세요")
    if (listen or {}).get("output"):
        sounds = [e["id"] for e in episodes if e.get("evaluation", {}).get("target") in ("audio", "video_audio")]
        if sounds:
            listen["episodes"] = sounds
        elif any("evaluation" in e for e in episodes):
            raise ValueError("에피소드별 평가에서는 listen 출력을 평가할 audio 또는 video_audio를 지정하세요")


def watched_plan(value, clips: bool, episode_ids: set[str] | None = None) -> dict | None:
    """Optional eye contract; older audio-only plans need no declaration."""
    from .oneshot_kept import WATCH_CONTEXT, WATCH_IMAGE, WATCH_VIDEO

    def words(v, cap=500):
        return isinstance(v, str) and bool(v.strip()) and len(v) <= cap

    if value is None:
        return None
    if isinstance(value, dict) and set(value) == {"no_video"} and words(value["no_video"]):
        return {"no_video": value["no_video"].strip()}
    if not isinstance(value, dict) or set(value) - {"what", "output", "reference", "context", "criteria", "episodes"} \
            or not words(value.get("what")) or not clips:
        raise ValueError("`watch` 는 clips가 있는 영상의 what, output 또는 no_video 사유를 적는다")
    if "episodes" in value:
        ids = value["episodes"]
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i in (episode_ids or ()) for i in ids) \
                or len(set(ids)) != len(ids):
            raise ValueError("`watch.episodes`에는 영상을 평가할 에피소드 id를 중복 없이 지정합니다")
    for key, suffixes in (("output", WATCH_VIDEO), ("reference", WATCH_IMAGE), ("context", WATCH_CONTEXT)):
        if key not in value and key != "output":
            continue
        name = value.get(key)
        if not isinstance(name, str) or not re.fullmatch(r"watch/[\w.-]+", name) \
                or Path(name).suffix.lower() not in suffixes:
            raise ValueError(f"`watch.{key}` 는 watch/ 바로 아래의 지원 파일 경로다")
    criteria = value.get("criteria", [])
    if not isinstance(criteria, list) or len(criteria) > 12 or not all(words(c, 300) for c in criteria):
        raise ValueError("`watch.criteria` 는 300자 이하의 기준 12개 이하 목록이다")
    return {**value, "what": value["what"].strip(), "criteria": [c.strip() for c in criteria]}


def excluded_calls_of(value, calls: set[str], covered: set[str], basis_ids: set[str]) -> list[dict]:
    """Optional design-backed outside-call exclusions (`excluded_calls`), never bypassing unbacked or undeclared calls."""

    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("`excluded_calls` 는 승인 설계 근거로 실측에서 제외하는 바깥 호출의 목록이다")
    out, seen = [], set()
    for n, item in enumerate(value):
        where = f"excluded_calls[{n}]"
        if not isinstance(item, dict) or set(item) - {"call", "basis", "why", "checked_by"}:
            raise ValueError(f"{where}: `call`, `basis`, `why`, `checked_by` 를 담은 객체다")
        call = item.get("call")
        if not isinstance(call, str) or call not in calls:
            raise ValueError(f"{where}: `call` 은 설계의 바깥 호출 번호(X1 …)다")
        if call in seen:
            raise ValueError(f"{where} {call}: 같은 바깥 호출을 중복해서 제외할 수 없다")
        if call in covered:
            raise ValueError(f"{where} {call}: 이미 `metrics[*].calls` 에 포함된 호출은 `excluded_calls` 에 적지 않는다")
        basis = item.get("basis")
        if not isinstance(basis, list) or not basis or not all(isinstance(b, str) and b in basis_ids for b in basis):
            raise ValueError(f"{where} {call}: `basis` 는 승인 설계의 요구·가정 번호(R·A) 목록이다")
        why, checked_by = item.get("why"), item.get("checked_by")
        if not isinstance(why, str) or not why.strip() or len(why) > 500:
            raise ValueError(f"{where} {call}: `why` 에 비실측 사유를 적는다")
        if not isinstance(checked_by, str) or not checked_by.strip() or len(checked_by) > 500:
            raise ValueError(f"{where} {call}: `checked_by` 에 대체 확인 경로(예: 계약 테스트 T4)를 적는다")
        seen.add(call)
        out.append({"call": call, "basis": list(basis), "why": " ".join(why.split()),
                    "checked_by": " ".join(checked_by.split())})
    return out


def listened(value, clips: bool, inputs: list[dict], episodic: bool = False) -> dict | None:
    """`listen` as the ear takes it (plan 23): required of a plan with clips, so a product that makes sound is
    always heard; `{"silent": <why>}` for one whose output makes none. `ValueError` in the owner's words."""

    shape = ('{"what": "원본 영상 옆에 둔 한국어 더빙", "output": "listen/dub.mp3", "source": {"input": "M1", '
             '"start": 0}} — 소리가 없는 결과물이면 {"silent": "<소리가 없는 이유>"}')
    if value is None:
        if clips:
            raise ValueError(f"들리거나 보이는 결과물(clips)이 있는 계획은 `listen` 을 적는다 — {shape}")
        return None
    def words(v) -> bool:
        return isinstance(v, str) and bool(v.strip()) and len(v) <= 500

    if isinstance(value, dict) and set(value) == {"silent"} and words(value["silent"]):
        return {"silent": value["silent"].strip()}
    output, source = (value.get("output"), value.get("source")) if isinstance(value, dict) else (None, None)
    if not isinstance(value, dict) or not words(value.get("what")) or not isinstance(output, str) \
            or not re.fullmatch(r"listen/[\w.-]+", output) or Path(output).suffix.lower() not in LISTEN \
            or set(value) - {"what", "output", "source"}:
        raise ValueError(f"`listen` 은 귀가 들을 것(what), 출력 전체의 소리 파일(output, `listen/` 바로 아래, "
                         f"{', '.join(LISTEN)})을 담는다 — {shape}")
    if source is not None or episodic:
        texts = {x["id"] for x in inputs if x["kind"] != "secret"}
        key = "start_s" if episodic else "start"
        start = source.get(key, None if episodic else 0) if isinstance(source, dict) else None
        captured = episodic and start == {"artifact": "listen-source.json", "field": "start_s"}
        if not isinstance(source, dict) or source.get("input") not in texts or set(source) - {"input", key} \
                or not captured and not valid_seconds(start):
            raise ValueError("`listen.source` 는 원본 주소를 담은 입력의 id(input, 비밀값이 아닌 입력)와, 출력의 0초가 "
                             f"원본의 몇 초인지(start, 0 이상)다 — {shape}")
        source = {"input": source["input"], "start": start if captured else float(start)}
    return {"what": value["what"].strip(), "output": output, **({"source": source} if source else {})}


def valid_seconds(value) -> bool:
    return type(value) in (int, float) and 0 <= value <= sys.float_info.max


def episodes_of(value, metric_ids: list[str]) -> list[dict]:
    """`episodes` as the server runs them (plan 18): in order, each with its metrics and its hang guard in minutes,
    every metric in exactly one. `ValueError` in the owner's words."""

    if not isinstance(value, list) or not value:
        raise ValueError("`episodes` 는 실측을 순서대로 나눈 에피소드의 목록이다 — 에피소드마다 id, what, metrics, minutes")
    episodes, seen = [], {}
    for n, e in enumerate(value):
        where = f"episodes[{n}]"
        if not isinstance(e, dict) or not isinstance(e.get("id"), str) or not MID.fullmatch(e["id"]):
            raise ValueError(f"{where}: `id` 전체가 `{MID.pattern}` 형식이어야 합니다 (예: video_start).")
        if not isinstance(e.get("what"), str) or not e["what"].strip():
            raise ValueError(f"{where} {e['id']}: `what` 이 비었다 — 이 에피소드가 무엇을 하고 재는지 한국어로 적는다")
        ids = e.get("metrics")
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            raise ValueError(f"{where} {e['id']}: `metrics` 는 이 에피소드에서 재는 측정값 id 의 목록이다")
        minutes = e.get("minutes")
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= MAX_MINUTES:
            raise ValueError(f"{where} {e['id']}: `minutes` 는 실측 명령이 아무것도 출력하지 않고 이만큼 지나면 멈췄다고 "
                             f"보는 분, 1–{MAX_MINUTES} 다. 일하는 시간의 상한이 아니다 — 영상 전체가 몇 시간 걸려도 "
                             "끝까지 기다린다. 오래 조용한 단계는 진행을 출력하게 한다")
        for i in ids:
            if i in seen:
                raise ValueError(f"측정값 {i} 이 에피소드 {seen[i]} 와 {e['id']} 에 함께 있다 — 한 에피소드에만 둔다")
            seen[i] = e["id"]
        limit = e.get("max_step_seconds")
        if "max_step_seconds" in e and (not valid_seconds(limit) or limit <= 0):
            raise ValueError(f"{where}: max_step_seconds는 0보다 큰 유한한 초 단위 숫자여야 합니다.")
        tier = e.get("tier", "live")
        if tier not in ("replay", "canary", "live"):
            raise ValueError(f"{where}: tier는 replay, canary, live 중 하나입니다.")
        episodes.append({"id": e["id"], "what": " ".join(e["what"].split()), "metrics": list(ids), "minutes": minutes,
                         "tier": tier,
                         **({"max_step_seconds": limit} if limit is not None else {}),
                         **_estimate_fields(e, where)})
    if len({e["id"] for e in episodes}) != len(episodes):
        raise ValueError("`episodes` 의 id 가 겹친다")
    if stray := sorted(set(seen) - set(metric_ids)):
        raise ValueError(f"에피소드가 적은 {', '.join(stray)} 은 `metrics` 에 없는 측정값이다")
    if left := [i for i in metric_ids if i not in seen]:
        raise ValueError(f"측정값 {', '.join(left)} 을 재는 에피소드가 없다 — 모든 측정값은 한 에피소드에 속한다")
    return episodes


def gate_adapter_env(path: Path) -> dict:
    """Only a committed v2 listening plan opts its contract tests into the Node adapter."""
    raw = committed(path, "HEAD", PLAN)
    if raw is None:
        return {}
    try:
        plan = strict(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return {}  # planned() reports invalid plans at build acceptance.
    listen = plan.get("listen") if isinstance(plan, dict) else None
    return oneshot_listening.adapter_env() if isinstance(listen, dict) and listen.get("version") == 2 else {}


def planned(path: Path, spec: dict, rev: str | None = None) -> dict:
    """The worktree's plan, checked; at commit `rev` when given: the built HEAD's, whatever the tree holds now."""

    # Later slices can replace the plan on main. A targeted fix runs the original slice's checks on new code.
    rev = plan_revision(spec, rev)
    try:
        if rev and (shown := committed(path, rev, PLAN)) is None:   # its bytes, decoded strictly: never repaired
            raise FileNotFoundError
        value = strict(shown.decode("utf-8") if rev else (path / PLAN).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"`{PLAN}` 가 없다 — 실측 계획(serve, measure, episodes, smoke, inputs, metrics)을 커밋한다") from None
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"`{PLAN}` 를 읽지 못했다 — {exc}") from None
    try:
        return checked(value, spec, path)
    except (TypeError, KeyError, AttributeError) as exc:   # a shape `checked` did not foresee is still a bad plan
        raise ValueError(f"`{PLAN}` 의 형식이 틀렸다 — {type(exc).__name__}: {exc}") from None


def historical(spec, record, planned):
    path = Path(spec["worktree"])
    o, head = spec["oneshot"], record["head"]
    try:
        if head != o.get("built_head"):
            design = {**(o.get("design") or {}), "tests": []}
            spec = {**spec, "oneshot": {**o, "design": design}}
        plan = planned(path, spec, head)
    except (ValueError, OSError):
        try:
            raw = strict((committed(path, head, PLAN) or b"").decode("utf8"))
            metrics = [dict(id=m["id"], person=m.get("person") is True) for m in raw["metrics"] if MID.fullmatch(m["id"])]
            episodes = episodes_of(raw["episodes"], [m["id"] for m in metrics])
            inputs = [dict(env=x["env"], kind="secret") for x in raw.get("inputs", [])
                      if x.get("kind") == "secret" and oneshot_needs.ENV.fullmatch(x["env"])]
            plan = dict(inputs=inputs, metrics=metrics, episodes=episodes, display_only=True,
                        **oneshot_chapter_engine.optional(raw, episodes, metrics, raw.get("smoke")))
        except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError):
            try:
                plan = planned(path, spec, o["built_head"]) if head != o.get("built_head") else None
            except (ValueError, OSError, KeyError):
                plan = None
            if not plan:
                plan = dict(inputs=[], metrics=record.get("metrics") or [], display_only=True,
                            episodes=[dict(id=e["id"], metrics=[]) for e in record.get("episodes") or []]
                            or [dict(id=record.get("episode") or "main", metrics=[])])
    return plan


def _observations(value: dict, episodes: list, hide: dict) -> dict:
    """Validate the current episode before folding. A declared limit requires timing evidence."""
    timings = value.get("timings", {})
    violations = value.get("violations", [])
    if not isinstance(timings, dict) or any(
            not key.strip() or not valid_seconds(v) or label_of(v, hide) is not None for key, v in timings.items()):
        return {"error": "timings에 시나리오별 0 이상의 유한한 응답 시간(초)을 적으세요."}
    if not isinstance(violations, list):
        return {"error": "violations에는 위반 목록이 필요합니다."}
    issues = []
    for issue in violations:
        if isinstance(issue, str) and issue.strip():
            issues.append(masked(issue, hide)[:MAX_TEXT])
        elif (isinstance(issue, dict) and issue.get("kind") in ("pollution", "recall_collapse", "latency", "contract", "upstream")
              and all(isinstance(issue.get(k), str) and issue[k].strip() for k in ("scenario", "detail"))):
            issues.append({k: masked(issue[k], hide)[:MAX_TEXT] for k in ("scenario", "kind", "detail")})
        else:
            return {"error": "violations 항목에 시나리오, 위반 종류, 상세 설명을 적으세요."}
    if len(episodes) == 1 and (limit := episodes[0].get("max_step_seconds")) is not None:
        if not timings:
            issues.append({"scenario": episodes[0]["id"], "kind": "contract",
                           "detail": "max_step_seconds 검증에 필요한 timings가 없습니다."})
        for key, seconds in timings.items():
            if seconds > limit:
                issues.append({"scenario": masked(key, hide), "kind": "latency",
                               "detail": masked(f"{seconds}s > max_step_seconds {limit}s", hide)})
    return {**({"timings": cleaned(timings, hide)} if timings else {}),
            **({"violations": issues, "error": "실측 시나리오 위반이 있습니다."} if issues else {})}


def report_of(out: Path, plan: dict, hide: dict[str, str], env: dict | None = None) -> dict:
    """`report.json` the script wrote, read against the plan: each metric's value and whether it passed, the input
    the script says was wrong, and its notes, none of them showing a secret."""

    try:
        if not plain(out, stat.S_IFDIR) or not plain(out / "report.json"):   # never read through a link
            raise FileNotFoundError("없거나, 링크이거나, 일반 파일이 아니다")
        value = strict((out / "report.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, RecursionError) as exc:
        return {"error": f"실측 명령이 `{{out}}/report.json` 을 쓰지 않았거나 JSON 이 아니다 — {masked(str(exc), hide)}"}
    except OSError as exc:   # the disk, not the build: the owner's stop, never a counted failure
        return {"io": f"실측 보고서를 읽지 못했다 ({type(exc).__name__}) — 디스크를 확인하고 [실측 시작]을 누른다"}
    if not isinstance(value, dict):
        return {"error": "`report.json` 은 metrics 를 담은 객체다"}
    # A genuine input stop need not produce a timing. It cannot erase a reported violation.
    stopped = "input_error" in value or value.get("error")
    episodes = [] if stopped and not value.get("timings") else plan.get("episodes") or []
    observations = _observations(value, episodes, hide)
    if "input_error" in value:   # in any shape: one that is not an input's is a failed report
        if observations.get("error"):
            return observations
        return {**observations, **input_report(value["input_error"], plan, hide, MAX_TEXT, env)}
    if value.get("error"):
        error = masked(str(value["error"]), hide)[:MAX_TEXT]
        # Only a standalone script error can be the sole cause of an aborted episode.
        if (plan.get("episodes") and isinstance(value["error"], str) and not observations.get("error")
                and value.get("metrics", {}) == {} and len(value["error"]) <= MAX_TEXT):
            return {**observations, "error": error, "script_error": True, "notes": masked(str(value.get("notes") or ""), hide)[:MAX_TEXT]}
        return {**observations, "error": error}
    got = value.get("metrics")
    if not isinstance(got, dict):
        return {**observations, "error": "`report.json` 에 metrics 객체가 필요합니다"}
    rows = []
    for m in plan["metrics"]:
        v = got.get(m["id"])
        # A truth value only against a truth value and a number only against a number: Python's `False == 0`
        # would pass a metric the script could not observe and wrote as `false`.
        number = isinstance(v, (int, float)) and isinstance(v, bool) == isinstance(m["pass"]["value"], bool) \
            and (not isinstance(v, bool) or m["pass"]["op"] == "==") \
            and label_of(v, hide) is None   # a value that is a secret is never shown as a measurement
        ok = bool(number and OPS[m["pass"]["op"]](v, m["pass"]["value"]))
        rows.append({**m, "value": v if number else None, "ok": ok})
    return {"metrics": rows, "notes": masked(str(value.get("notes") or ""), hide)[:MAX_TEXT], **observations}


def check_route(ui):
    path = ui.get("route")
    if not isinstance(path, str) or not re.fullmatch(r"/[\w/-]+", path) or "//" in path:
        raise ValueError("dev_ui.route에 /dev 같은 로컬 경로를 적어 주세요.")
