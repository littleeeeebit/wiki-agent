"""Approved oneshot contract cases, when they run and the evidence each must produce."""

import re

from . import oneshot_slice   # pure: the slice view of the design, no records
from .oneshot_measurement_evidence import deferred, deferred_of, owned_tests
from .oneshot_names import named   # re-exported: callers of the contract still ask `oneshot_contract.named`


from .oneshot_refusal import ProtocolRefusal, ProtocolWhy  # noqa: F401 — re-exported for callers


class Remeasure(str):
    """The accepted candidate has changed since the owner approved its measurement."""


def reported(spec: dict, final: str) -> str:
    """Empty when the answer's `done-report` meets every item of the spec's `done`, or why not."""
    from . import specs
    reports = [b for b in specs.blocks(final)[1] if b["name"] == "done-report"]
    done = oneshot_slice.report_items(spec, oneshot_slice.current(spec))
    if done == []:
        return ProtocolWhy("현재 조각의 게이트 또는 담당 요구사항을 확인할 수 없어 완료 보고를 판정하지 않는다")
    report = reports[0] if reports else None
    if report is None or "error" in report or not specs.valid(report.get("value")):
        return ProtocolWhy("완료 보고(`done-report`)가 없거나 형식이 틀렸다 — 항목마다 item 과 pass 를 적는다")
    items = report["value"]
    if done is not None:
        if len(reports) > 1:
            return ProtocolWhy("현재 조각의 완료 보고는 한 번만 제출한다")
        spec = {**spec, "done": done}
        # Only an exact, assigned ID is shorthand. A conflicting long description still fails.
        ids = {d.partition(":")[0]: d for d in done[1:]}
        if any(i["item"].strip() in ids and not (isinstance(i.get("evidence"), str) and i["evidence"].strip())
               for i in items):
            return ProtocolWhy("완료 조건 ID마다 확인한 근거를 evidence에 적으세요.")
        items = [{**i, "item": ids.get(i["item"].strip(), i["item"])} for i in items]
        if sorted(i["item"].strip() for i in items) != sorted(d.strip() for d in done):
            return ProtocolWhy("현재 조각의 게이트와 담당 완료 조건 ID만 한 번씩 보고하세요. 필요한 항목:\n"
                               + "\n".join([done[0], *ids]))
    shortfall = specs.shortfall(items, spec)
    return ProtocolWhy(shortfall) if shortfall else ""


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
        "\nSet execution on every planned test. Use review for fast deterministic checks of real production "
        "logic, run both during review repairs and in the full gate. Plan these alongside full integration "
        "coverage wherever possible. Use full for live services, GPU jobs, rendering, packaging and other "
        "expensive checks. Split mixed tests. Never replace a real happy path with a fake. "
        "Only when a full test requires evidence produced by a real measurement episode, declare after_measure "
        "on that test with the exact episode ID, JUnit classname and file (keys: episode, classname, file). "
        "Keep its test_name exact. All other planned cases run in the workspace.")


def planned(spec: dict) -> list[dict]:
    """The planned tests of the active slice (its own part of the design), or every test of an unsliced run."""

    design = oneshot_slice.part(spec)[0] if oneshot_slice.current(spec) else spec["oneshot"]["design"]
    return [{k: t[k] for k in ("id", "test_name", "given", "when", "then", "depends_on", "execution",
                               "after_measure", "invariants", "realization_flexible") if k in t}
            for t in design.get("tests") or []]


def unclassified(spec: dict) -> list[dict]:
    """Only the active part of an old plan. A sliced run can straddle both formats."""
    o = spec["oneshot"]
    if (o.get("version", 1) >= 4 or not o.get("design") or o.get("fix") not in (None, "", "review")
            or any(o.get(k) for k in ("review_cases", "review_head", "fix_merge", "resume_slice", "fake_fix",
                                      "defects_pending", "owner_note", "tell_pending", "retell_to", "review_upgrade"))):
        return []
    if o.get("stage") == "tests":
        if o.get("tests_head") or o.get("rescue") or not o.get("design_head"):
            return []
    elif o.get("stage") != "build" or not all(o.get(k) for k in ("runner", "tests_head", "contract", "cases", "gate")):
        return []
    missing = [t for t in planned(spec) if "execution" not in t]
    return missing if any("after_measure" not in t for t in missing) else []


def classified(design: dict, missing: list[dict], choices: dict) -> dict:
    """The model supplies timing only. Existing assertions and episode bindings stay server-owned."""
    if not isinstance(choices, dict) or set(choices) != {t["id"] for t in missing}:
        raise ValueError("실행 방식이 없는 계획 검사의 ID를 빠짐없이 한 번씩 지정하세요")
    for t in missing:
        value = choices[t["id"]]
        if value not in ("review", "full") or ("after_measure" in t and value != "full"):
            raise ValueError(f'{t["id"]}의 실행 방식은 review 또는 full이며 실측 후 검사는 full이어야 합니다')
    return {**design, "tests": [{**t, "execution": choices[t["id"]]} if t["id"] in choices else t
                                for t in design["tests"]]}


def checked_binding(binding, where: str) -> dict:
    if not isinstance(binding, dict) or set(binding) != {"episode", "classname", "file"} or not all(
            isinstance(v, str) and v.strip() == v and v for v in binding.values()
    ) or not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", binding["episode"]):
        raise ValueError(f"{where}: after_measure에 episode, classname, file을 정확히 적는다")
    return binding.copy()


def binding_label(test: dict) -> str:
    b = test.get("after_measure")
    if test.get("execution") == "review":
        return " · 리뷰 및 전체 검사"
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
    if test and test.get("execution") == "review":
        raise ValueError("리뷰 검사를 실측 뒤로 옮기려면 먼저 실행 계약을 full로 변경하세요")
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


def due_of(o: dict, names: list[str]) -> dict[tuple[str, str, str], str]:
    """The deferred checks of `names`' planned tests alone: a slice's deferred checks are its own, another
    slice's deferred case is never in this slice's report."""

    return {k: v for k, v in deferred(o).items() if any(named(n, k[1]) for n in names)}


AD_SCENARIOS = ["packaged_food", "game", "prepared_food", "franchise", "cosmetics"]


def ad_inspections(o: dict) -> bool:
    return set(AD_SCENARIOS) <= {t["after_measure"]["episode"] for t in
                                 owned_tests(o, (o.get("design") or {}).get("tests", []))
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
            "runs the episode's pinned cases with ONESHOT_EVIDENCE_DIR, ONESHOT_EVIDENCE_HEAD, ONESHOT_EPISODE "
            "and ONESHOT_CONTRACT_PINS (a JSON list of [classname, name, file] triples). For a custom selector "
            "you may declare after_measure_runner in oneshot-runner with bare {cases} (one JSON argument) and "
            "{report} (one fresh JUnit XML path). The full command remains the fallback. "
            "In evidence mode execute the designated assertions against this episode's "
            "fresh evidence for this build, write their actual JUnit results, and fail on missing evidence.\n" + extra)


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


def review_cases(spec: dict, pins: list) -> list:
    names = [t["test_name"] for t in planned(spec) if t.get("execution") == "review"]
    return [p for p in pins if any(named(n, p[1]) for n in names)]


def review_regression(spec: dict) -> list:
    return oneshot_slice._union_cases(oneshot_slice.merged_parts(spec), "review_cases")


def selector_problem(spec: dict, found: list | None, *, pinned=None) -> str:
    """Check the offline selection. With pinned metadata alone the full gate still owes the actual results."""
    tests = planned(spec)
    assigned = oneshot_slice.current(spec).get("tests") or []
    problems = sorted(set(assigned) - {t["id"] for t in tests})
    initial = found if pinned is None else None
    if pinned is None:
        pinned = cases(spec, found)
    selected = review_cases(spec, pinned)
    if initial is None:
        saved = spec["oneshot"].get("review_cases") or []
        if mismatch := set(map(tuple, selected)) ^ set(map(tuple, saved)):
            problems.append("설계와 고정된 review_cases가 다릅니다 — " + ", ".join("::".join(filter(None, c)) for c in sorted(mismatch)))
    for t in tests:
        if t.get("execution") != "review":
            continue
        name = t["test_name"]
        if not any(named(name, c[1]) for c in selected) or (
                found is not None and not any(named(name, c[1]) and c[3] != "skipped" for c in found)):
            problems.append(f"{t['id']} ({name})")
    if found is None:
        prior = review_regression(spec)
        if not (selected or prior):
            problems.append("리뷰용으로 고정한 검사가 없다")
        merged = oneshot_slice._union_cases(oneshot_slice.merged_parts(spec))
        if set(map(tuple, prior)) - set(map(tuple, merged)):
            problems.append("전체 검사에 고정되지 않은 리뷰 검사입니다.")
    elif why := review_problem(spec, pinned, selected, found, initial=initial):
        problems.append(why)
    return "오프라인 리뷰 검사 구성 오류 — " + " / ".join(problems) if problems else ""


def review_problem(spec: dict, pins: list, selected: list, found: list, *, initial=None, targeted=False) -> str:
    """The quick report must run exactly the selected pins, including earlier slices, once each."""
    prior = review_regression(spec)
    required = {tuple(p) for p in selected + prior}
    if not required:
        return "리뷰용으로 고정한 검사가 없다"
    full = {tuple(p) for p in pins + oneshot_slice._union_cases(oneshot_slice.merged_parts(spec))} - required
    if extra := [c[1] for c in found if c[:3] in full and c[3] != "skipped"]:
        return "리뷰 명령이 전체 전용 검사를 실행했다 — " + ", ".join(extra)
    if initial is None:
        return green(sorted(required), found)
    if targeted:
        # Changed files cannot prove earlier slices. The offline run must pass their pins outright.
        if why := green(prior, found):
            return why
        required = {tuple(p) for p in selected}
    # Before implementation, compare red with red. A repin may already be green.
    def outcome(c):
        return "red" if c[3] in ("failure", "error") else c[3]

    for key in sorted(required):
        expected = [outcome(c) for c in initial if c[:3] == key]
        actual = [outcome(c) for c in found if c[:3] == key]
        if len(expected) != 1 or expected == ["skipped"] or actual != expected:
            return f"전체 검사와 리뷰 검사의 사례 또는 결과가 다르다 — {key}: {expected} / {actual}"
    return ""


def green(pins: list[list[str]], found: list[tuple[str, str, str, str]], deferred_cases=(), *, allow_skip=()) -> str:
    """Each exact pin occurs once. Measurement cases must skip, excluded calls may skip, others must pass."""

    by: dict[tuple[str, ...], list[str]] = {}
    for *key, kind in found:
        by.setdefault(tuple(key), []).append(kind)
    bad = []
    for pin in pins:
        key = tuple(pin)
        outcomes = by.get(key, [])
        if outcomes == ["skipped" if key in deferred_cases else "passed"] or (key in allow_skip and outcomes == ["skipped"]):
            continue
        label = "돌지 않음" if not outcomes else "두 번 이상 보고됨" if len(outcomes) > 1 else outcomes[0]
        bad.append(f"{'::'.join(filter(None, pin))}({label})")
    return "통과하지 못한 계획 테스트: " + ", ".join(bad) if bad else ""
