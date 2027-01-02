"""Run changed contract files before pinning, or exact pinned cases after measurement."""

import json
import os
import re
import shlex
import shutil
from pathlib import Path
from xml.etree import ElementTree

from common import shell

from . import oneshot_build as build, oneshot_calls, oneshot_contract, oneshot_slice
from .oneshot_evidence_files import plain

_GRADLE_SUFFIX = re.compile(r"\(\)(?:\[[A-Za-z0-9_.-]+\])?$")
_RUNNER_ERROR = re.compile(r"\b(?:ClassNotFoundException|NoClassDefFoundError|NoSuchMethodError|NoSuchFieldError|"
                           r"LinkageError|ExceptionInInitializerError|UnsupportedClassVersionError|InitializationError|"
                           r"ImportError|ModuleNotFoundError)\b")


def _gradle(path, command, files, pins, o):
    if not any((path / name).is_file() for name in ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")):
        return None
    tasks = {}
    for i, file in enumerate(files):
        match = re.fullmatch(r"((?:[\w.-]+/)*)src/(test|[A-Za-z]\w*Test)/.+\.(?:java|kt|groovy|scala)", file)
        if not match:
            return None
        if pins is None:
            stem = Path(file).stem
            if not re.fullmatch(r"[A-Za-z_]\w*", stem):
                return None
            tasks.setdefault(match.groups(), []).append("*." + stem)
            continue
        cls, method, _ = pins[i]
        method = _GRADLE_SUFFIX.sub("", method)
        if (not re.fullmatch(r"[A-Za-z_]\w*(?:[.$][A-Za-z_]\w*)*", cls)
                or not re.fullmatch(r"[A-Za-z_]\w*", method)):
            return None
        tasks.setdefault(match.groups(), []).append(cls + "." + method)
    program, rest = build.word_of(command)
    if re.fullmatch(r"gradle(?:w)?(?:\.bat|\.exe)?", Path(program).name, re.I):
        prefix = command[:len(command) - len(rest)]
    else:
        wrapper = next((w for w in (("gradlew.bat", "gradlew") if os.name == "nt" else ("gradlew",))
                        if plain(path / w)), None)
        if wrapper:
            prefix = "./" + wrapper
        elif shutil.which("gradle") and (build.tools(o) is None or build.target(path, "gradle", build.tools(o))):
            prefix = "gradle"
        else:
            return None
    parts, outputs = [prefix], {}
    for (project, task), filters in tasks.items():
        parts.append(":" + project.replace("/", ":") + task)
        for target in filters:
            parts.extend(("--tests", build.literal(target)))
        outputs[path / project / "build" / "test-results" / task] = path / project / "src" / task
    if pins is None and len(tasks) > 1:
        parts.append("--continue")  # Red tests in the first project must not suppress the others.
    return " ".join([*parts, "--rerun-tasks"]), outputs


def _gradle_files(path, outputs):
    for folder in outputs:
        if folder.resolve() != path.resolve() / folder.relative_to(path):
            raise ValueError("Gradle 검사 결과 폴더가 다른 위치를 가리킵니다.")
        for report in folder.glob("TEST-*.xml"):
            if not plain(report):
                raise ValueError("Gradle 검사 결과 파일이 올바르지 않습니다.")
            st = report.stat()
            yield report, (st.st_ino, st.st_mtime_ns, st.st_size)


def _gradle_source(case, source_set, root):
    # Gradle's native XML often omits file. Resolve only an unambiguous source for the reported class.
    cls = case.get("classname", "").partition("$")[0]
    if case.get("file") or not re.fullmatch(r"\w+(?:\.\w+)*", cls):
        return
    stem = cls.replace(".", "/")
    sources = [source_set / lang / f"{stem}.{suffix}" for lang, suffix in
               (("java", "java"), ("kotlin", "kt"), ("groovy", "groovy"), ("scala", "scala"))]
    matches = [p for p in sources if plain(p) and p.resolve().is_relative_to(root)]
    if len(matches) == 1:
        case.set("file", matches[0].resolve().relative_to(root).as_posix())


def _filtered(path, command, files, pins, names=()):
    """Preserve the declared executable, JUnit reporter, and any following report converter."""
    first, *tail = build.commands(command)
    try:
        args = shlex.split(first, posix=False)
    except ValueError:
        return None
    if not args:
        return None
    name = re.sub(r"\.(exe|cmd|bat)$", "", Path(args[0].strip("'\"")).name.lower())
    start = 1
    if re.fullmatch(r"python(?:\d+(?:\.\d+)?)?|py", name) and args[1:3] == ["-m", "pytest"]:
        name, start = "pytest", 3
    if name in ("npx", "pnpm", "yarn") and args[1:2] in (["vitest"], ["jest"]):
        name, start = args[1], 2
    if pins is not None:
        names = list(dict.fromkeys(pin[1] for pin in pins))
    if name == "pytest" and all(f.endswith(".py") for f in files):
        targets = [build.literal(f) for f in files] if pins is None else []
        for file, (cls, method, _) in zip(files, pins or ()):
            parts = cls.split(".")
            module = Path(file).stem
            classes = parts[parts.index(module) + 1:] if module in parts else []
            targets.append(build.literal("::".join([file, *classes, method])))
    elif name in ("vitest", "jest") and all(re.search(r"\.[cm]?[jt]sx?$", f) for f in files):
        targets = ["--runTestsByPath"] if name == "jest" else []
        targets.extend(build.literal(f) for f in dict.fromkeys(files))
        if pins is not None:
            targets.extend(["-t", build.literal("|".join(map(re.escape, names)))])
    elif name == "go" and args[1:2] == ["test"] and all(f.endswith("_test.go") for f in files):
        start = 2
        targets = ["-count=1", "-run", build.literal("^(" + "|".join(map(re.escape, names)) + ")$")]
        targets.extend(build.literal("." if d == "." else "./" + d)
                       for d in dict.fromkeys(Path(f).parent.as_posix() for f in files))
    elif name == "cargo" and args[1:2] == ["test"] and all(f.endswith(".rs") for f in files):
        if any(n.startswith("-") for n in names) or any(Path(f).stem.startswith("-") for f in files):
            return None
        at = args.index("--") if "--" in args else len(args)
        if "--test" not in args and all(Path(f).parent.name == "tests" for f in files):
            args[at:at] = [a for f in dict.fromkeys(files) for a in ("--test", build.literal(Path(f).stem))]
        if "--" not in args:
            args.append("--")
        args.extend(build.literal(n) for n in names)
        return " && ".join([" ".join(args), *tail])
    else:
        return None
    # Replace positional suite paths rather than appending a filter to a command that still collects everything.
    kept = args[:start]
    for i, arg in enumerate(args[start:], start):
        if args[i - 1] in ("-o", "-c", "-p", "--config", "--rootdir", "--junit-xml", "--junitxml",
                          "--reporter", "--reporters", "--outputFile", "--output-file", "--report", "-tags"):
            kept.append(arg)
        elif name == "go" and (arg == "./..." or arg.startswith("-count=")):
            continue
        elif arg in ("-k", "-t", "--testNamePattern", "-run", "--"):
            return None
        elif arg.startswith("-") or "{report}" in arg or name == "vitest" and arg == "run":
            kept.append(arg)
        elif arg in (">", "1>") or args[i - 1] in (">", "1>"):
            kept.append(arg)
        elif not (path / arg.strip("'\"")).exists():
            return None
    return " && ".join([" ".join([*kept, *targets]), *tail])


def _cases_argument(raw):
    # The gate substitutes {report} after selection. It must never replace data inside a case name.
    raw = raw.replace("{report}", r"\u007breport}")
    if os.name == "nt" and tuple(map(int, shell.command_shell("gate").version.split(".")[:2])) < (7, 3):
        # Legacy PowerShell passes embedded quotes through the Windows native argument parser.
        raw = re.sub(r'(\\*)"', r'\1\1\\"', raw)
    return build.literal(raw)


def _selection(path, spec, command, pins, raw):
    o = spec["oneshot"]
    for config in (o, spec):
        if config.get("after_measure_runner") or config.get("case_runner"):
            return build.case_runner(config).replace("{cases}", _cases_argument(raw)), {}
    if "{report}" in raw or not pins:
        return None, {}
    files = [build.source(path, f, o.get("runner_root") or "") for _, _, f in pins]
    if any(f.startswith("-") or not (path / f).resolve().is_relative_to(path.resolve())
           or not plain(path / f) for f in files):
        return None, {}
    return _gradle(path, command, files, pins, o) or (_filtered(path, command, files, pins), {})


_NO_MATCH = re.compile(r"no (?:matching )?tests? (?:files? )?(?:found|matched|were found|to run)|no go files in |"
                       r"(?:task|project) .+ not found|cannot locate tasks|could not find .+task|"
                       r"error: (?:file or directory not found|not found:|no test target named)", re.I)


def _run_selected(path, run, spec, selected, outputs, report, env, hide, runner_root):
    # Never let a missed selection supply a report to its fallback.
    target = report.with_suffix(".cases.xml")
    before = dict(_gradle_files(path, outputs))
    root = ElementTree.Element("testsuites")
    try:
        code, text, cut = build._run_junit_once(path, run, spec, selected, target, env, hide)
        if cut or run.halt is not None and run.halt.is_set():
            raise ValueError(f"계약 테스트 실행이 끊겼다 — {cut or '중지'}")
        reports = [p for p, stamp in _gradle_files(path, outputs) if before.get(p) != stamp] if outputs else [target]
        for file in reports:
            if not file.exists():
                continue
            suite, error = build._parse_junit_report(file, env)
            if error:
                return code, text, cut, None, error
            if outputs:
                base = (path / runner_root).resolve()
                for case in suite.iter("testcase"):
                    _gradle_source(case, outputs[file.parent], base)
            root.append(suite)
    finally:
        target.unlink(missing_ok=True)
    return code, text, cut, root, None


def _gradle_names(root, matches):
    """Preserve raw identities unless the expected naming convention requires a plain method."""
    for case in root.iter("testcase"):
        raw = case.get("name", "")
        name = _GRADLE_SUFFIX.sub("", raw)
        if name != raw and not matches(raw) and matches(name):
            case.set("name", name)


def pin_files(path, run, spec, runner, report, env, hide):
    """Use fresh, complete file results only. A discovery or runner failure needs both original commands."""
    files, command = runner["contract"], runner["command"]
    build.exclusions.check(spec["oneshot"], command, "계약 검사 명령")
    names = [t["test_name"] for t in oneshot_contract.planned(spec)]
    if any(f.startswith("-") or Path(f).anchor or "{report}" in f or not plain(path / f)
           or (path / f).resolve() != path.resolve() / f for f in files) or any("{report}" in n for n in names):
        return None
    selected, outputs = (_gradle(path, command, files, None, spec["oneshot"])
                         or (_filtered(path, command, files, None, names), {}))
    if not selected:
        return None
    result = _run_selected(path, run, spec, selected, outputs, report, env, hide, runner.get("root") or "")
    code, text, _, root, error = result
    if (error or code not in (0, 1, 101) or _NO_MATCH.search(text)
            or re.search(r"compilation (?:error|failed)|failed to compile|could not compile", text, re.I)
            or root.find(".//error") is not None
            or any(_RUNNER_ERROR.search(f.get("type", "")) for f in root.iter("failure"))):
        return None
    if outputs:
        merged = oneshot_slice._union_cases(oneshot_slice.merged_parts(spec))
        if merged and not any(_GRADLE_SUFFIX.search(pin[1]) for pin in merged):
            _gradle_names(root, lambda raw: any(oneshot_contract.named(name, raw) for name in names))
    rows = oneshot_calls.listed(root)
    if any(not any(oneshot_contract.named(name, row[1]) for row in rows) for name in names):
        return None
    if outputs and any(not row[2] for row in rows):
        return None
    return result


def targeted(path, run, spec, command, report, env, hide):
    """Return the ordinary JUnit execution tuple, or None to retry once with the original command."""
    raw = env["ONESHOT_CONTRACT_PINS"]
    pins = [tuple(p) for p in json.loads(raw)]
    build.exclusions.check(spec["oneshot"], command, "계약 검사 명령")
    selected, outputs = _selection(path, spec, command, pins, raw)
    if not selected:
        return None
    result = _run_selected(path, run, spec, selected, outputs, report, env, hide, spec["oneshot"].get("runner_root") or "")
    code, text, cut, root, error = result
    if error:
        return result
    if outputs:
        expected = {pin[1] for pin in pins}
        _gradle_names(root, lambda raw: raw in expected)
    rows = oneshot_calls.listed(root)
    present = set(pins).intersection(row[:3] for row in rows)
    # A skipped, duplicate or failed matching pin must reach green unchanged, even on partial discovery.
    if len(present) < len(pins) and not oneshot_contract.green(present, rows):
        failed = any(row[3] in ("failure", "error") for row in rows)
        no_tests = code == 5 and re.search(r"\bpytest(?:\.exe)?['\"]?\s", selected, re.I)
        if not failed and (code == 0 or not present and (_NO_MATCH.search(text) or no_tests)):
            return None
    return result
