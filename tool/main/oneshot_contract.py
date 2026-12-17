"""Approved oneshot contract cases, when they run and the evidence each must produce."""

import re

from . import oneshot_slice   # pure: the slice view of the design, no records


class Remeasure(str):
    """The accepted candidate has changed since the owner approved its measurement."""


def reported(spec: dict, final: str) -> str:
    """Empty when the answer's `done-report` meets every item of the spec's `done`, or why not."""
    from . import specs
    report = next((b for b in specs.blocks(final)[1] if b["name"] == "done-report"), None)
    if report is None or "error" in report or not specs.valid(report.get("value")):
        return "완료 보고(`done-report`)가 없거나 형식이 틀렸다 — 항목마다 item 과 pass 를 적는다"
    return specs.shortfall(report["value"], spec) or ""


def candidate_changed(path, measured: str, candidate: str) -> bool:
    from . import specs
    # Only server-written design and adapter metadata may differ without another product measurement.
    done = specs.sh(["git", "diff", "--quiet", measured, candidate, "--", ".",
                     ":(exclude)docs/design/**", ":(exclude).wiki/adapter.toml"], path)
    if done.returncode not in (0, 1):
        raise ValueError("실측한 구현과 현재 후보를 비교하지 못했다")
    return done.returncode == 1


def design_prompt(kinds: list[str]) -> str:
    """S3's instructions: one kind's, or the core several kinds share."""

    from . import oneshot
    return (oneshot.prompt("design-kinds") if len(kinds) > 1 else oneshot.prompt("design", kinds[0])) + (
        "\nOnly when a test requires evidence produced by a real measurement episode, declare after_measure "
        "on that test with the exact episode ID, JUnit classname and file (keys: episode, classname, file). "
        "Keep its test_name exact. All other planned cases run in the workspace.")


def planned(spec: dict) -> list[dict]:
    """The planned tests of the active slice (its own part of the design), or every test of an unsliced run."""

    design = oneshot_slice.part(spec)[0] if oneshot_slice.current(spec) else spec["oneshot"]["design"]
    return [{k: t[k] for k in ("id", "test_name", "given", "when", "then", "depends_on", "after_measure") if k in t}
            for t in design.get("tests") or []]


def checked_binding(binding, where: str) -> dict:
    if not isinstance(binding, dict) or set(binding) != {"episode", "classname", "file"} or not all(
            isinstance(v, str) and v.strip() == v and v for v in binding.values()
    ) or not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", binding["episode"]):
        raise ValueError(f"{where}: after_measure에 episode, classname, file을 정확히 적는다")
    return binding.copy()


def binding_label(test: dict) -> str:
    b = test.get("after_measure")
    return f" · 실측 후 검사: {b['episode']} / {b['classname']} / {b['file']}" if b else ""


def proposed_binding(spec: dict, timing: dict) -> tuple[str, dict]:
    """Resolve a timing-only edit against the saved contract and the committed episode declaration."""
    import json
    from pathlib import Path
    from .oneshot_files import git

    if not isinstance(timing, dict) or set(timing) != {"test", "episode"}:
        raise ValueError("실측 시점 변경에 test와 episode를 적어 주세요")
    o = spec["oneshot"]
    test = next((t for t in o["design"]["tests"] if t["id"] == timing["test"]), None)
    pins = [p for p in o.get("cases") or [] if test and p[1] == test["test_name"]]
    if len(pins) != 1:
        raise ValueError(f"{timing['test']}와 일치하는 고정 검사 {len(pins)}개 — 검사 이름과 파일을 확인하세요")
    plan = git(Path(spec["worktree"]), "show", "HEAD:.wiki/measure.json")
    if plan.returncode or not any(isinstance(e, dict) and e.get("id") == timing["episode"]
                                  for e in json.loads(plan.stdout).get("episodes", [])):
        raise ValueError("현재 커밋의 실측 계획에 해당 에피소드가 없습니다")
    classname, _, file = pins[0]
    return test["id"], checked_binding({"episode": timing["episode"], "classname": classname, "file": file}, test["id"])


def owing(found: dict) -> list[dict]:
    """The approving review's deferred device checks, numbered for the frontend build."""

    return [{"id": f"O{n}", **f["device"], **{k: f[k] for k in ("location", "severity", "reason", "evidence")},
             "head": found["head"]} for n, f in enumerate((f for f in found["findings"] if "device" in f), 1)]


def evidence_return(o: dict, found: dict) -> dict | None:
    """Resume completed validation, carrying new device obligations into a frontend rebuild."""

    from . import oneshot_critique, oneshot_desktop, oneshot_pc, oneshot_review
    back = o.get("evidence_return") or {}
    if back.get("stage") not in ("pr", "build-front") or oneshot_review.later_of(o, found) != (o.get("later") or []):
        return None
    checks = list(o.get("owed") or [])
    def obligation(check):
        return {k: check[k] for k in ("kind", "requirement", "check", "source", "act", "expect", "observe") if k in check}
    added = False
    for check in owing(found):
        if not any(obligation(check) == obligation(old) for old in checks):
            checks.append({**check, "id": f"O{len(checks) + 1}"})
            added = True
    current = {**o, "owed": checks}
    android = any(c["kind"] == "android" for c in checks)
    desktop = any(c["kind"] == "desktop" for c in checks)
    proven = not (android and not oneshot_pc.phoned(current) or desktop and (
        oneshot_critique.stale(current) or oneshot_desktop.owner_owed(current) and not oneshot_pc.passed(current)))
    stage = back["stage"] if back.get("head") == found["head"] and not added and proven else "build-front"
    return {"stage": stage, "owed": checks, "evidence_return": None, "working": stage, "fix": None, "attempts": 0}


def deferred(o: dict) -> dict[tuple[str, str, str], str]:
    return {(b["classname"], t["test_name"], b["file"]): b["episode"]
            for t in (o.get("design") or {}).get("tests", []) if (b := t.get("after_measure"))}


def due_of(o: dict, names: list[str]) -> dict[tuple[str, str, str], str]:
    """The deferred checks of `names`' planned tests alone: a slice's deferred checks are its own, another
    slice's deferred case is never in this slice's report."""

    return {k: v for k, v in deferred(o).items() if any(named(n, k[1]) for n in names)}


def _owned_tests(o: dict, tests: list[dict]) -> list[dict]:
    """`tests` of the active slice (its own part of the design), or every test of an unsliced run."""

    own = oneshot_slice.owns(o)
    return tests if own is None else [t for t in tests if t.get("id") in own]


def deferred_of(o: dict) -> dict[tuple[str, str, str], str]:
    """The deferred contract checks of the active slice's planned tests, or the run's own for an unsliced one."""

    return {(b["classname"], t["test_name"], b["file"]): b["episode"]
            for t in _owned_tests(o, (o.get("design") or {}).get("tests", [])) if (b := t.get("after_measure"))}


def missing_evidence(o: dict, record: dict) -> str:
    due = deferred_of(o)
    if not due:
        return ""
    proven = {(tuple(pin), episode["id"]) for episode in record.get("episodes") or []
              if episode.get("ok") and episode.get("contracts_passed") for pin in episode.get("contracts") or []}
    if record.get("head") != o.get("built_head") or record.get("tests_head") != o.get("tests_head") or due.items() - proven:
        return "이 빌드의 실측 후 계약 검사 통과 기록이 필요하다"
    return ""


AD_SCENARIOS = ["packaged_food", "game", "prepared_food", "franchise", "cosmetics"]


def ad_inspections(o: dict) -> bool:
    return set(AD_SCENARIOS) <= {t["after_measure"]["episode"] for t in
                                 _owned_tests(o, (o.get("design") or {}).get("tests", []))
                                 if t.get("after_measure") and "M10" in t.get("depends_on", [])}


def evidence_contract(o: dict) -> str:
    if not (bindings := deferred_of(o)):
        return ""
    extra = ""
    if ad_inspections(o):
        from .query import ROOT
        extra = "\n" + (ROOT / "tool/prompts/oneshot-ad-inspection.md").read_text(encoding="utf-8")
    return ("\nApproved measurement-only cases (classname, test name, file -> episode):\n"
            + "\n".join(f"{key} -> {episode}" for key, episode in bindings.items())
            + "\nIn the ordinary runner report each exact case as skipped; the workspace gate may succeed "
            "with these deferrals but must execute every other case. After a successful episode the server "
            "invokes the same pinned runner and {report} with ONESHOT_EVIDENCE_DIR, ONESHOT_EVIDENCE_HEAD "
            "and ONESHOT_EPISODE set. In that mode execute the designated assertions against this episode's "
            "fresh evidence for this build, write their actual JUnit results, and fail on missing evidence.\n" + extra)


def named(name: str, case: str) -> bool:
    """A testcase's name is the planned `name`, in any case, or a parameter case of it (`name[…]`, `name (…)`)."""

    case, name = case.lower(), name.lower()
    return case == name or (case.startswith(name + "[") and case.endswith("]")
                            or case.startswith(name + " (") and case.endswith(")"))


def red(spec: dict, found: list[tuple[str, str, str, str]], again: bool = False) -> str:
    """Why the planned tests do not all fail now, before any application exists, or empty. `again`: the design
    changed mid-build and the application exists, so a workspace test may pass. Only approved cases wait for an episode."""

    names = [t["test_name"] for t in planned(spec)]
    if missing := [n for n in names if not any(named(n, c[1]) for c in found)]:
        return "JUnit 보고서에 없는 계획 테스트: " + ", ".join(missing) + " — 테스트 이름이 `test_name` 그대로여야 한다"
    due = due_of(spec["oneshot"], names)
    for key in due:
        if [c[3] for c in found if c[:3] == key] != ["skipped"]:
            return f"실측 후 검사 {key}는 고정된 이름과 파일로 한 번 보류돼야 한다"
    for want, label in (() if again else (("passed", "아직 구현이 없는데 통과하는 테스트는 아무것도 확인하지 않는다:"),)) \
            + (("skipped", "건너뛴"),):
        if bad := sorted({c[1] for c in found if c[:3] not in due and c[3] == want and any(named(n, c[1]) for n in names)}):
            return f"{label} 계획 테스트: " + ", ".join(bad)
    keys = [c[:3] for c in found if any(named(n, c[1]) for n in names)]
    if twice := sorted({"::".join(filter(None, k)) for k in keys if keys.count(k) > 1}):
        return "보고서가 구별하지 못하는 계획 테스트 사례(같은 classname·name·file): " + ", ".join(twice)
    return ""


def cases(spec: dict, found: list[tuple[str, str, str, str]]) -> list[list[str]]:
    """Each planned test's cases, `[classname, name, file]`, as the report names them: what the build must pass."""

    names = [t["test_name"] for t in planned(spec)]
    return sorted({c[:3] for c in found if any(named(n, c[1]) for n in names)})


def green(pins: list[list[str]], found: list[tuple[str, str, str, str]], deferred_cases=()) -> str:
    """Why a case pinned at the tests commit did not run and pass exactly once, or empty. A same-named test
    in another class, or in another file the report names, never stands in for it."""

    by: dict[tuple[str, ...], list[str]] = {}
    for *key, kind in found:
        by.setdefault(tuple(key), []).append(kind)
    bad = [f"{'::'.join(filter(None, pin))}({'돌지 않음' if not k else '두 번 이상 보고됨' if len(k) > 1 else k[0]})"
           for pin in pins if (k := by.get(tuple(pin), [])) != ["skipped" if tuple(pin) in deferred_cases else "passed"]]
    return "통과하지 못한 계획 테스트: " + ", ".join(bad) if bad else ""
