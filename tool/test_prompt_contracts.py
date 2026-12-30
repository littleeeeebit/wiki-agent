"""Contract tests pinning DESIGN.md CSS tokens, review-shadow schema, and tool/prompts/ parser & placeholder contracts."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from agent import model_profiles
from main import channels, oneshot, oneshot_front_build, oneshot_pr, review_contract

ROOT = Path(__file__).resolve().parents[1]
PROMPTS = ROOT / "tool" / "prompts"


def _css_vars(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+?)\s*(?:;|/\*)", block))


def _check_design_tokens(design_text: str, css_text: str) -> None:
    end = design_text.find("\n---", 3)
    assert design_text.startswith("---") and end > 0
    meta = yaml.safe_load(design_text[3:end])

    def block(selector: str) -> dict[str, str]:
        match = re.search(r"^" + re.escape(selector) + r"\s*\{([^{}]*)\}", css_text, re.M)
        assert match, f"missing CSS block {selector}"
        return _css_vars(match[1])

    defaults = block(":root, .dark")
    light = defaults | block("html.light")
    aliases = block(":root") | block("@theme inline")

    def resolve(name: str, palette: dict[str, str]) -> str:
        def expand(value, path=()):
            def replace(match):
                key = match[1]
                assert key not in path, f"cyclic CSS reference {key}"
                return expand(palette[key], (*path, key))

            return re.sub(r"var\((--[\w-]+)\)", replace, value)

        return expand(aliases[name])

    mapping = {
        "ground": "--background",
        "ink": "--foreground",
        "panel": "--card",
        "chip": "--secondary",
        "rule": "--accent",
        "edge": "--border",
        "ink-soft": "--muted-foreground",
        "ink-faint": "--faint",
        "ok": "--primary",
        "wait": "--wait",
        "warn": "--destructive",
        "add": "--added",
        "del": "--destructive",
        "st-draft": "--st-draft",
        "st-work": "--st-work",
        "st-review": "--st-review",
        "st-ready": "--st-ready",
        "st-queued": "--st-queued",
        "st-stop": "--st-stop",
        "progress": "--progress",
        "map-doc": "--map-doc",
        "map-page": "--map-page",
        "map-module": "--map-module",
        "map-decision": "--map-decision",
    }
    colors = meta["colors"]
    for mode, expected, palette in (("light", colors, light), ("dark", colors["dark"], defaults)):
        for token, css_name in mapping.items():
            assert expected[token] == resolve(css_name, palette), f"{mode} {token} ({css_name}) diverged"
        assert expected["map-ladder"] == [resolve(f"--map-l{i}", palette) for i in range(1, 6)]
        # The base control uses the small radius. Panels use the medium radius.
        assert meta["rounded"]["sm"] == resolve("--radius", palette)
        assert meta["rounded"]["radius"] == palette["--ui-radius-md"]
        assert meta["rounded"]["lg"] == palette["--ui-radius-lg"]
        for font_key in ("sans", "heading", "mono"):
            stack = resolve(f"--font-{font_key}", palette)
            assert meta["typography"][font_key] == stack.replace("'", '"'), f"{mode} {font_key} diverged"


def test_design_md_tokens_match_web_css():
    _check_design_tokens(
        (ROOT / "DESIGN.md").read_text(encoding="utf-8"),
        (ROOT / "web/src/index.css").read_text(encoding="utf-8"),
    )


@pytest.mark.parametrize("selector, name, mismatch", [
    (":root", "--wait", "light wait"),
    (":root, .dark", "--ui-wait", "dark wait"),
    ("html.light", "--ui-bg", "light ground"),
    (":root, .dark", "--ui-font-heading", "light heading"),
    (":root, .dark", "--ui-font-mono", "light mono"),
])
def test_design_token_check_catches_drift(selector, name, mismatch):
    design = (ROOT / "DESIGN.md").read_text(encoding="utf-8")
    css = (ROOT / "web/src/index.css").read_text(encoding="utf-8")
    pattern = rf"^({re.escape(selector)}\s*\{{[^}}]*?{name}\s*:)[^;]+;"
    mutated = re.sub(pattern, r"\1 invalid;", css, count=1, flags=re.M)
    assert mutated != css
    with pytest.raises(AssertionError, match=mismatch):
        _check_design_tokens(design, mutated)


def test_prompt_audit_reconciles_the_pr_and_upstream_with_the_inventory():
    """The historical comparison must account for each Markdown template once."""
    audit = (ROOT / "docs/research/agent-text-audit.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| `tool/prompts/([^`]+)` \| ([\d,]+) \| ([\d,]+) \|", audit, re.M)
    sizes = {name: (int(before.replace(",", "")), int(after.replace(",", "")))
             for name, before, after in rows}
    assert len(sizes) == len(rows) == 77
    before_total, after_total = map(sum, zip(*sizes.values()))
    delta = after_total - before_total
    assert f"| `tool/prompts/` | {len(rows)} | {before_total:,} | {after_total:,} | {delta:+,} |" in audit
    before, after = sizes.pop("review-shadow.json")
    assert before == after
    deltas = {name: after - before for name, (before, after) in sizes.items()}
    assert sizes["oneshot-ad-inspection.md"][0] == 0
    from_main = ("ui-builder.md", "oneshot-measure-contract.md", "oneshot-ad-inspection.md")
    upstream = [deltas.pop(name) for name in from_main]
    pr = [delta for delta in deltas.values() if delta]
    assert f"| This PR | {len(pr)} | {sum(pr):,} |" in audit
    assert f"| Upstream | {len(upstream)} | {sum(upstream):+,} |" in audit
    assert f"| Unchanged | {len(deltas) - len(pr)} | 0 |" in audit
    assert f"| Baseline to merged branch | {len(sizes)} | {sum(pr) + sum(upstream):+,} |" in audit


def test_architecture_audit_accounts_for_the_maintenance_refresh():
    """Check the historical inventory against the changes from 40d53543 to ca4e1a3c."""
    audit = (ROOT / "docs/research/agent-text-audit.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| `([^`]+)` \| ([\d,]+) \| ([\d,]+) \| \S", audit.split("## Root ")[1], re.M)
    sizes = {path: (int(before.replace(",", "")), int(after.replace(",", "")))
             for path, before, after in rows}
    assert len(sizes) == len(rows) == 361
    omm = {path: pair for path, pair in sizes.items() if path.startswith(".omm/")}
    assert len(omm) == 227
    assert {path: pair for path, pair in omm.items() if pair[0] != pair[1]} == {
        ".omm/analysis.json": (3992, 4036),
        ".omm/overall-architecture/hosts/process/description.md": (325, 586),
        ".omm/overall-architecture/repository/health/constraint.md": (0, 255),
        ".omm/overall-architecture/repository/health/description.md": (0, 974),
        ".omm/overall-architecture/repository/health/meta.yaml": (0, 180),
        ".omm/overall-architecture/repository/meta.yaml": (173, 181),
    }
    for label, entries in (("`.omm/`", omm), ("Total", sizes)):
        before, after = map(sum, zip(*entries.values()))
        assert f"| {label} | {len(entries)} | {before:,} | {after:,} | {after - before:+,} |" in audit


def test_review_shadow_json_matches_expected_facets():
    data = json.loads((PROMPTS / "review-shadow.json").read_text(encoding="utf-8"))
    assert {"question", "flow", "defer", "facets", "flows"} <= set(data)
    expected_facets = {f"criteria:{key}" for key in review_contract.CRITERIA}
    expected_facets.update(f"evidence:{key}" for key in review_contract.EVIDENCE)
    assert set(data["facets"]) == expected_facets
    for facet, options in data["facets"].items():
        assert isinstance(options, list) and len(options) == 2 and all(isinstance(o, str) and o for o in options), facet
    assert isinstance(data["flows"], list) and len(data["flows"]) == 2
    assert "{name}" in data["question"] and "{axis}" in data["question"]
    assert "{name}" in data["flow"]
    assert all("{flow}" in item for item in data["flows"])
    data["question"].format(name="offline", axis="evidence")
    data["flow"].format(name="sample")
    for item in data["flows"]:
        item.format(flow="sample")


PROMPT_FENCES = {
    "codex-choices.md": ["choices"],
    "escalation.md": ["guidance", "spec-update"],
    "next-task.md": ["candidates", "choices", "spec"],
    "oneshot-build-front-android.md": ["oneshot-device"],
    "oneshot-build-front-desktop.md": ["oneshot-desktop"],
    "oneshot-build-front-kinds.md": ["oneshot-device"],
    "oneshot-critic.md": ["oneshot-critique"],
    "oneshot-intent.md": ["oneshot-intent"],
    "oneshot-measure-contract.md": ["oneshot-answers"],
    "oneshot-owner-judge.md": ["oneshot-owner-judge"],
    "oneshot-profile.md": ["oneshot-profile"],
    "oneshot-rebut.md": ["oneshot-verdict"],
    "oneshot-research.md": ["oneshot-word"],
    "oneshot-review-android.md": ["oneshot-review"],
    "oneshot-review-desktop.md": ["oneshot-review"],
    "oneshot-review-kinds.md": ["oneshot-review"],
    "oneshot-review.md": ["oneshot-review"],
    "oneshot-spec-android.md": ["choices", "oneshot-spec"],
    "oneshot-spec-desktop.md": ["choices", "oneshot-spec"],
    "oneshot-spec-kinds.md": ["choices", "oneshot-spec"],
    "oneshot-spec.md": ["choices", "oneshot-spec"],
    "oneshot-split-android.md": ["oneshot-features"],
    "oneshot-split-desktop.md": ["oneshot-features"],
    "oneshot-split-kinds.md": ["oneshot-features"],
    "oneshot-split.md": ["oneshot-features"],
    "oneshot-tests-android.md": ["oneshot-runner"],
    "oneshot-tests-desktop.md": ["oneshot-runner"],
    "oneshot-tests-kinds.md": ["oneshot-runner"],
    "oneshot-tests.md": ["oneshot-runner"],
    "pr-write.md": ["pr-summary"],
    "review-round.md": ["finding-meta", "p2-keep"],
    "ui-builder.md": ["ui-candidate", "ui-mockup:<ScreenName>"],
    "work-spec.md": ["done-report", "escalation", "test-cleanup"],
}


def _prompt(name):
    if name == "next-task.md":
        return channels.get("next").preamble
    if name == "oneshot-readme-release.md":
        return oneshot_pr.RELEASE_PROMPT
    if name == "oneshot-readme-release-desktop.md":
        return oneshot_pr.DESKTOP_RELEASE_PROMPT
    if name.startswith("oneshot-"):
        return oneshot.prompt(Path(name).stem.removeprefix("oneshot-"))
    return (PROMPTS / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name,expected", PROMPT_FENCES.items(), ids=PROMPT_FENCES.keys())
def test_prompt_output_block_fences_remain_intact(name: str, expected: list[str]):
    _check_fences(_prompt(name), name, expected)


def test_refactor_extends_the_same_planning_protocol_once():
    planning = channels.get("next").preamble
    refactor = channels.get("refactor").preamble
    assert refactor.startswith(planning + "\n\n")
    for label in PROMPT_FENCES["next-task.md"]:
        assert refactor.count(f"```{label}\n") == 1


def _check_fences(text, name, expected):
    markers = list(re.finditer(r"^ {0,3}```(.*)$", text, re.M))
    assert len(markers) % 2 == 0, name
    paired = set()
    for start, end in zip(markers[::2], markers[1::2]):
        label = start.group(1)
        assert not end.group(1), (name, label, end.group(1))
        assert text[start.end():end.start()].strip(), (name, label)
        paired.add(label)
    assert set(expected) <= paired, (name, set(expected) - paired)


@pytest.mark.parametrize("missing", [("escalation",), ("test-cleanup",), ("done-report",),
                                     ("escalation", "test-cleanup")])
def test_each_example_needs_its_own_closing_fence(missing):
    name = "work-spec.md"
    lines = (PROMPTS / name).read_text(encoding="utf-8").splitlines()
    for marker in missing:
        start = next(i for i, line in enumerate(lines) if line.strip() == "```" + marker)
        del lines[next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "```")]
    with pytest.raises(AssertionError):
        _check_fences("\n".join(lines), name, PROMPT_FENCES[name])


def test_model_overlays_are_static_and_leave_output_protocols_to_the_workflow():
    files = {path.stem: path for path in (PROMPTS / "models").glob("*.md")}
    cues = {"codex-gpt6": "Batch independent reads", "codex-gpt56": "one focused probe",
            "gemini4-deep": "Read only the declared files", "gemini4-hydrogen": "two failed checks",
            "claude": "task.what", "deepseek-flash": "exact closing-block schema",
            "codex-gpt62-sol": "Batch independent reads", "codex-gpt61-terra": "Batch independent reads",
            "codex-gpt6-luna": "Batch independent reads", "gemini4-helium-high": "function and its callers"}
    assert set(files) == {profile.id for profile in model_profiles.PROFILES} == set(cues)
    for name, path in files.items():
        body = path.read_text(encoding="utf-8")
        assert cues[name] in body and not body.startswith("\ufeff"), name
        assert not PLACEHOLDER.search(body) and "```" not in body and "<!--" not in body, name
        words = " ".join(body.lower().split())
        if name.startswith("codex-"):
            assert all(cue in words for cue in ("simplest valid interpretation", "local", "no unrequested abstractions",
                                                 "existing evidence first", "once", "relevant edit", "concrete failure"))
        if name in {"gemini4-deep", "gemini4-helium-high"}:
            assert all(cue in words for cue in ("list every requested deliverable", "error paths", "edge cases",
                                                 "numbered checklist", "match every deliverable to observed evidence"))
        if name == "gemini4-deep":
            assert "one targeted pytest" in words and "smallest local edit" in words
        if name == "codex-gpt61-terra":
            assert "satisfies every requirement" in words and "declared file list" in words


def test_critical_protocol_markers_and_placeholders_intact():
    assert "```answer-draft " in (PROMPTS / "answer-draft.md").read_text(encoding="utf-8")
    assert "ui-patch:<ScreenName>" in (PROMPTS / "ui-builder.md").read_text(encoding="utf-8")
    review_round = (PROMPTS / "review-round.md").read_text(encoding="utf-8")
    for token in ("Round <n> · PR #<number>", "새 발견 없음", "머지 허용", "머지 불가"):
        assert token in review_round

    work_spec = (PROMPTS / "work-spec.md").read_text(encoding="utf-8")
    for token in ("spec-update", "prerequisite_review"):
        assert token in work_spec

    pr_write = (PROMPTS / "pr-write.md").read_text(encoding="utf-8")
    for key in ("title", "context", "changes", "behavior", "why", "verify"):
        assert f"`{key}`" in pr_write

    for name, expected_keys in PLACEHOLDERS.items():
        text = _prompt(name)
        found = set(PLACEHOLDER.findall(text))
        assert found == expected_keys, f"{name}: expected {expected_keys}, got {found}"
        if name.startswith("oneshot-tests"):
            runner = json.loads(text.split("```oneshot-runner\n", 1)[1].split("```", 1)[0])
            extra = {"lint", "apk"} if name == "oneshot-tests-android.md" else set()
            assert set(runner) == {"command", "contract", "config", "root"} | extra
            assert "{report}" in runner["command"]


PLACEHOLDER = re.compile(r"(?<!\{)\{([a-z_][a-z0-9_]*)\}(?!\})")
PLACEHOLDERS = {
    "oneshot-build.md": {"tests_head", "gate", "contract", "needs"},
    "oneshot-build-android.md": {"tests_head", "gate", "contract", "needs", "toolchain"},
    "oneshot-build-desktop.md": {"tests_head", "gate", "contract", "needs", "tools"},
    "oneshot-build-kinds.md": {"tests_head", "gate", "contract", "needs", "tools"},
    "oneshot-build-front.md": {"contract", "design", "gate", "profile", "tests_head", "viewports"},
    "oneshot-build-front-android.md": {
        "contract", "design", "device", "fixture", "gate", "owed", "permissions", "profile",
        "scenarios", "suffix", "tests_head", "toolchain"},
    "oneshot-build-front-desktop.md": {
        "contract", "data", "design", "desktop_owed", "gate", "profile", "tests_head", "tools", "window"},
    "oneshot-build-front-kinds.md": {
        "checked_blocks", "contract", "design", "desktop_block", "desktop_conventions", "desktop_freeze",
        "desktop_look", "device", "end_blocks", "fixture", "gate", "kinds", "owed", "permissions",
        "profile", "scenarios", "suffix", "tests_head", "toolchain", "tools", "viewports", "window"},
    "oneshot-readme.md": {"android", "gate", "os", "workflow"},
    "oneshot-readme-release.md": {"package"},
    "oneshot-readme-release-desktop.md": {"head", "installer", "source", "version", "where"},
    "oneshot-measure-contract.md": {"data", "in", "out"},
    "oneshot-tests.md": {"tests", "profile", "report", "needs"},
    "oneshot-tests-android.md": {"tests", "profile", "report", "needs", "toolchain"},
    "oneshot-tests-desktop.md": {"tests", "profile", "report", "needs", "tools"},
    "oneshot-tests-kinds.md": {"tests", "profile", "report", "needs", "tools"},
    "oneshot-resources.md": {"machine", "roots", "agent", "data", "runtime"},
    "oneshot-review-rounds.md": {"kinds"},
}


@pytest.mark.parametrize("stage", ["spec", "design", "tests", "build", "review", "split", "frontend", "build-front"])
@pytest.mark.parametrize("kind", ["webapp", "android", "desktop", "kinds"])
def test_oneshot_stage_renders_for_each_target(stage, kind):
    name = f"oneshot-{stage}{'' if kind == 'webapp' else '-' + kind}.md"
    text = oneshot.prompt(stage, kind)
    assert text.strip() and text == _prompt(name)
    assert ("ONESHOT_DEV_LOCK_HASH" in text) == (stage in {"split", "frontend", "build-front"} and kind != "android")
    keys = PLACEHOLDERS.get(name, set())
    if stage == "build-front":
        text = oneshot_front_build.SHARED.sub(r"\2", text)
        if kind == "kinds":
            text = oneshot_front_build.for_kinds(text, ["webapp", "android", "desktop"])
            assert not re.search(r"\{(?:kinds|checked_blocks|end_blocks|desktop_(?:conventions|block|freeze|look))\}", text)
            keys = keys | {"data", "desktop_owed"}
    # Include the literal runner and launch tokens ({report}, {data}) supplied at execution.
    for key in keys:
        text = text.replace("{" + key + "}", "sample")
    assert not PLACEHOLDER.findall(text)
    assert "<!--" not in text
