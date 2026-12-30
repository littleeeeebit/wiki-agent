"""Verify a fixture edit against its approved scope before a server-owned pin commit."""

import ast
import json
from pathlib import Path
import re
import time

import agent
from common import errorlog, masked
from common.build_cache import linked
from common.source_paths import DISABLE
from oneshot_guard_hook import EMPTY

from . import oneshot_proposal_arbiter as proposal, oneshot_runtime

TIMEOUT = 45
REALIZATION_MANIFEST_NAMES = {
    "setup-manifest.json", "pyproject.toml", "uv.lock", "requirements.txt", "requirements-dev.txt",
    "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "Cargo.toml", "Cargo.lock",
    "build.gradle", "build.gradle.kts", "libs.versions.toml",
}
MOCK = re.compile(r"\b(?:unittest\.mock|MagicMock|AsyncMock|monkeypatch\.setattr|patch\.object|mock\.patch)\b")
FAULT = re.compile(r"(?:^|_)(?:fault|error|failure|fails|timeout|unavailable|rejects|exception)(?:_|$)")
OPTIONS = re.compile(r"(?ix)(?:\b(?:addopts|testpaths|norecursedirs|python_files|python_functions|python_classes|"
                     r"testMatch|testPathIgnorePatterns|filter|excludeTestsMatching|includeTestsMatching)\b|"
                     r"(?<!\w)-(?:k|m|x)\b|--(?:skip|ignore|deselect|maxfail|collect-only|exclude|filter)\b|"
                     r"\|\|\s*(?:true|exit\s+0)|\b(?:exclude|onlyIf|enabled\s*=\s*false)\b)")


def manifests(moved):
    return [n for n in moved if Path(n).name in REALIZATION_MANIFEST_NAMES and ".wiki" not in Path(n.casefold()).parts]


def validate_inputs(path, spec, names, verify, provision):
    if not names:
        return
    for name in names:
        file = path / name
        if not file.resolve().is_relative_to(path.resolve()) or linked(file) or not file.is_file():
            raise ValueError(f"설치 파일 경로나 형식을 확인하세요 — {name}")
        if file.name == "setup-manifest.json":
            for row in oneshot_runtime.selected(file.parent, spec["oneshot"])[0]:
                if "model" in row:
                    oneshot_runtime.model_parts(row["model"])
    verify(path, spec)
    if any(Path(name).name in provision.INPUTS for name in names):
        provision.hydrate(path)
        provision.requested(path, spec["oneshot"])


def _diff(path, base, names, sh):
    git = ["git", "--literal-pathspecs", "-c", "core.quotepath=off"]
    diff = sh([*git, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color", "-U3",
               base, "--", *names], path)
    diff.check_returncode()
    lines = [diff.stdout]
    new = sh([*git, "ls-files", "--others", "-z", "--", *names], path)
    new.check_returncode()
    for name in new.stdout.split("\0"):
        if name and name in names:
            data = (path / name).read_text(encoding="utf-8").splitlines()
            lines.extend([f"diff --git a/{name} b/{name}", "--- /dev/null", f"+++ b/{name}",
                          f"@@ -0,0 +1,{len(data)} @@", *("+" + line for line in data)])
    text = "\n".join(lines)
    if "\ufffd" in text or "Binary files " in text:
        raise ValueError("테스트 변경 내용을 읽을 수 없습니다.")
    return text


def _python(file):
    if file.suffix != ".py":
        return {}, set()
    tree = ast.parse(file.read_text(encoding="utf-8-sig"))
    owners, empty = {}, set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = min([node.lineno, *[n.lineno for n in node.decorator_list]])
            owners.update(dict.fromkeys(range(start, node.end_lineno + 1), node.name))
        if isinstance(node, ast.ExceptHandler) and len(node.body) == 1:
            body = node.body[0]
            if isinstance(body, ast.Pass) or isinstance(body, ast.Expr) and isinstance(body.value, ast.Constant):
                empty.update(range(node.lineno, node.end_lineno + 1))
    return owners, empty


def _allowed_skip(text, owner, design):
    row = next((t for t in design.get("tests", []) if t.get("test_name") == owner), {})
    if owner and row.get("timing") == "after_measure":
        return True
    needs = {n["id"] for n in design.get("outside") or [] if n.get("kind") == "secret"}
    return bool(needs.intersection(re.findall(r"\bN\d+\b", text))
                and re.search(r"(?i)\bCI\b", text) and re.search(r"(?i)missing|absent|not .+env|없", text))


def _runner_change(text, name):
    if Path(name).name not in REALIZATION_MANIFEST_NAMES | {"pytest.ini", "tox.ini", "setup.cfg"}:
        return False
    return bool(OPTIONS.search(text) or re.search(r'"(?:pretest|test|posttest)"\s*:\s*"(?:true|echo\b|exit\b)', text))


def _guard_line(text, name, line, owner, empty, design, bypass):
    if (DISABLE.match(text) or re.search(r"\b(?:pytest\.mark\.skipif|pytest\.mark\.xfail|pytest\.skip)\b", text)
            ) and not _allowed_skip(text, owner, design):
        return "disabled test"
    if bypass.search(text) or "PYTEST_CURRENT_TEST" in text:
        return "validation bypass"
    if line in empty or EMPTY.search(text):
        return "empty exception handler"
    if MOCK.search(text) and not (owner.startswith("test_") and FAULT.search(owner)):
        return "mocked service"
    if _runner_change(text, name):
        return "test discovery or runner change"
    return ""


def precheck(path, diff, design, critic, hide):
    inspected = {}
    for name, number, text in critic._added(diff):
        file = path / name
        if name not in inspected:
            inspected[name] = _python(file)
        owners, empty = inspected[name]
        why = _guard_line(text, name, number, owners.get(number, ""), empty, design, critic.BYPASS)
        if why or any(s and s.casefold() in text.casefold() for s in hide):
            return [f"{name}:{number} {why or 'secret'}"]
    return []


def _ask(payload, model, effort, stop, schema, usage):
    result = ""
    for event in agent.oneshot("oneshot-repin-critic.md", payload, model, effort, stop, output_schema=schema):
        meta = event.meta or {}
        if event.kind == "error" or meta.get("error"):
            raise RuntimeError("repin critic provider")
        if event.kind == "done":
            usage.update({k: meta[k] for k in ("tokens", "cost_usd", "cost_partial") if k in meta})
            result = event.text
    return result


def _review(o, run, diff, critic, hide):
    context = o["auto_repin_context"]
    payload = {k: context[k] for k in ("expected_invariants", "approved_proposal", "requirements", "assumptions", "outside")}
    payload["source_exclusions"] = context.get("source_exclusions", [])
    payload = json.loads(errorlog.redact(masked(json.dumps(payload, ensure_ascii=False), hide)))
    payload["diff"] = critic._clip(errorlog.redact(masked(diff, hide)))
    if not diff.strip() or len(diff.encode("utf-8")) > critic.DIFF_BYTES:
        raise ValueError("incomplete diff")
    model, effort = critic._critic_target(o)
    if not model:
        raise ValueError("missing model")
    usage = {"prompt_chars": len(json.dumps(payload, ensure_ascii=False)), "tool_counts": {}}
    raw = proposal.bounded(lambda stop: _ask(payload, model, effort, stop, critic.SCHEMA, usage),
                           run, time.monotonic() + TIMEOUT, model, usage)
    if any(s and s.casefold() in raw.casefold() for s in hide):
        raise ValueError("secret")
    answer = critic._parse(raw)
    if "critic_unavailable" in answer["risk_notes"]:
        raise ValueError("unavailable")
    return answer


def check_repin(path, run, spec, base, names, allowed, sh, critic):
    """Report (refusal, needs_owner). An unavailable reviewer never certifies an automatic edit."""
    o = spec["oneshot"]
    ctx = o.get("auto_repin_context") or {}
    auto = ctx.get("auto_approved") is True
    try:
        if set(names) - set(allowed) or not names:
            return "허용되지 않은 파일 변경입니다.", auto
        hide = critic.hidden(run)
        diff = _diff(path, base, names, sh)
        reasons = precheck(path, diff, o.get("design") or {}, critic, hide)
        if not reasons and auto:
            reasons = _review(o, run, diff, critic, hide)["reasons"]
    except Exception:
        return "테스트 변경을 검증하지 못했습니다. 고정 파일을 유지합니다.", auto
    if reasons:
        return "테스트 변경 거절 — " + "\n".join(reasons)[:1800], auto and ctx.get("repin_rejects", 0) >= 2
    return "", False
