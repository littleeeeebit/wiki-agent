"""The debt metrics and the ratchet the final gate runs."""

import subprocess
from pathlib import Path

import pytest

import debt
from main import specs

BODY = "\n".join(f"    total = total + value_{i} * weight_{i}" for i in range(8))


def _lines(n: int, name: str) -> str:
    """`n` distinct lines: a repeated line would itself be a duplicated block."""

    return "".join(f"{name}{i} = {i}\n" for i in range(n))


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root, check=True,
                   capture_output=True)


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    _write(tmp_path, files)
    return tmp_path


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


def _commit_as_base(root: Path) -> None:
    _git(root, "add", "-A", "-f")
    _git(root, "commit", "-q", "-m", "base")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")


def test_duplicates_are_shared_blocks_not_imports_comments_or_punctuation(tmp_path):
    noise = "\n".join(["import os", "# same comment", "}", ")", "    pass"] * 4)
    root = _repo(tmp_path, {"a.py": f"def a():\n{BODY}\n", "b.ts": f"function b() {{\n{BODY}\n}}\n",
                            "c.py": noise + "\n", "d.py": noise + "\n", "notes.md": BODY})
    m = debt.measure(root)
    assert m["a.py"]["dup"] == m["b.ts"]["dup"] == 8
    assert m["c.py"]["dup"] == m["d.py"]["dup"] == 0
    assert "notes.md" not in m, "documents are not code"
    names = [f"    Type{i}," for i in range(6)]
    assert debt.duplicated({"a.ts": ["import {", *names, '} from "./one";'],
                            "b.py": ["from x import (", *names, ")"]}) == {"a.ts": 0, "b.py": 0}
    assert debt.duplicated({"a.ts": ["import { // types", *names, '} from "./one";'],
                            "b.py": ["from x import (  # noqa: F401", *names, ")"]}) == {"a.ts": 0, "b.py": 0}, \
        "a comment after the opener still opens the import"
    body = [f"    total += value{i};" for i in range(6)]
    code = {"a.cs": ["using (var c = Open()) {", *body, "}"], "b.ts": ['import("./x").then(m => {', *body, "});"]}
    assert debt.duplicated(code) == {"a.cs": 6, "b.ts": 6}, "a block opened by `using` or `import(` is code"


def test_longest_block_is_a_body_not_its_container():
    lines = ["class Big:", "    def small(self):", "        return 1", "", "    def large(self):",
             *["        x = 1"] * 5, "    y = 2"]
    assert debt.longest_block(lines) == 6
    assert debt.longest_block(["function f() {", "  a();", "  b();", "}"]) == 3


def branches(n):
    return "def f(x):\n    if x: pass\n" + "    elif x: pass\n" * (n - 1)


def nested(n):
    return "def g(x):\n" + "".join("    " * i + "if x:\n" for i in range(1, n + 1)) + "    " * (n + 1) + "pass\n"


def test_size_and_duplicates_only_affect_scan(tmp_path):
    root = _repo(tmp_path, {"a.py": "pass"})
    assert debt.check(root) == ([], "")
    debt.init(root)
    _commit_as_base(root)
    _write(root, {"a.py": _lines(901, "x"), "test_b.py": _lines(1600, "y") + branches(40),
                  "c.py": f"def c():\n{BODY}\n", "d.py": f"def d():\n{BODY}\n"})
    assert debt.check(root, "main") == ([], "")
    rows = {r["path"]: r for r in debt.scan(root)}
    assert rows["c.py"]["dup"] == rows["d.py"]["dup"] == 8
    assert rows["test_b.py"]["max_cc"] == 0


def test_functions_and_elif_are_independent(tmp_path):
    root = _repo(tmp_path, {"a.py": branches(19) + nested(5)})
    assert not debt.init(root)["complexity"]
    _commit_as_base(root)
    _write(root, {"a.py": branches(20) + nested(6)})
    assert debt.check(root)[0] == ["a.py::f: cc 21 > 20", "a.py::g: nesting 6 > 5"]
    source = "class C:\n    async def outer(self):\n        if self:\n            def inner():\n"
    metrics = debt.debt_ast.analyze({"a.py": source + "                if x and y or z: pass\n" * 7})
    assert metrics["complexity"] == {"a.py::C.outer": {"cc": 2, "nesting": 1},
                                     "a.py::C.outer.inner": {"cc": 22, "nesting": 1}}


def test_tighten_only_lowers_frozen_functions(tmp_path):
    root = _repo(tmp_path, {"a.py": branches(23) + nested(6), "gone.py": branches(22)})
    debt.init(root)
    _commit_as_base(root)
    assert not debt.check(root)[0]
    _write(root, {"a.py": branches(24) + nested(7)})
    assert debt.tighten(root) == []
    assert debt.check(root)[0] == ["a.py::f: cc 25 > 24", "a.py::g: nesting 7 > 6"]
    _write(root, {"a.py": branches(20) + nested(5)})
    (root / "gone.py").unlink()
    assert debt.tighten(root) == debt.tighten(root) == [debt.RATCHET]
    assert debt.load(root / debt.RATCHET)["complexity"] == {"a.py::f": {"cc": 21}}
    assert not debt.check(root)[0]


def function(cc, depth):
    return nested(depth) + "    if x: pass\n" * (cc - depth - 1)


@pytest.mark.parametrize("initial, frozen, allowed, failures", [
    ((25, 2), {"cc": 25}, (22, 5), [(22, 6, "nesting 6 > 5"), (26, 5, "cc 26 > 25")]),
    ((7, 6), {"nesting": 6}, (20, 6), [(21, 6, "cc 21 > 20"), (20, 7, "nesting 7 > 6")]),
])
def test_only_the_exceeded_axis_is_frozen(tmp_path, initial, frozen, allowed, failures):
    root = _repo(tmp_path, {"a.py": function(*initial)})
    assert debt.init(root)["complexity"] == {"a.py::g": frozen}
    _commit_as_base(root)
    _write(root, {"a.py": function(*allowed)})
    assert not debt.check(root, "main")[0]
    for cc, depth, error in failures:
        _write(root, {"a.py": function(cc, depth)})
        assert debt.check(root, "main")[0] == [f"a.py::g: {error}"]


def test_tighten_drops_each_resolved_axis_without_adding_another(tmp_path):
    root = _repo(tmp_path, {"a.py": function(25, 7), "b.py": function(25, 7)})
    debt.init(root)
    _commit_as_base(root)
    _write(root, {"a.py": function(22, 5), "b.py": function(20, 6)})
    debt.tighten(root)
    assert debt.load(root / debt.RATCHET)["complexity"] == {"a.py::g": {"cc": 22}, "b.py::g": {"nesting": 6}}
    _write(root, {"a.py": function(20, 6), "b.py": function(20, 5)})
    debt.tighten(root)
    assert debt.load(root / debt.RATCHET)["complexity"] == {}
    assert debt.check(root)[0] == ["a.py::g: nesting 6 > 5"]


def test_script_directory_does_not_shadow_installed_package():
    metrics = debt.debt_ast.analyze({
        "scripts/train.py": "def train():\n    from scripts.train import TrainConfig\n    import scripts.train",
        "scripts/a.py": "import b",
        "scripts/b.py": "from a import f",
        "scripts/sub/__init__.py": "",
        "scripts/sub/a.py": "from . import b",
        "scripts/sub/b.py": "import sub.a",
        "tool/main/__init__.py": "",
        "tool/main/a.py": "import tool.main.b",
        "tool/main/b.py": "from main import a",
        "tool/guard.py": "if __name__ == '__main__':\n    import guard",
    })
    assert metrics["deferred_imports"] == {}
    assert metrics["cycles"] == {"scripts/a.py": ["scripts/b.py"], "scripts/b.py": ["scripts/a.py"],
                                 "scripts/sub/a.py": ["scripts/sub/b.py"], "scripts/sub/b.py": ["scripts/sub/a.py"],
                                 "tool/main/a.py": ["tool/main/b.py"], "tool/main/b.py": ["tool/main/a.py"],
                                 "tool/guard.py": ["tool/guard.py"]}


@pytest.mark.parametrize("statement", ["from . import b", "from app import b", "import backend.app.b"])
def test_package_below_script_container(tmp_path, statement):
    root = _repo(tmp_path, {"backend/app/__init__.py": "", "backend/app/a.py": "pass",
                            "backend/app/b.py": "from . import a", "backend/other/__init__.py": ""})
    debt.init(root)
    _write(root, {"backend/app/a.py": f"def f():\n    {statement}\n    import other"})
    problems, _ = debt.check(root)
    assert sum("순환" in p for p in problems) == 2
    assert [p for p in problems if "지연" in p] == ["지연 import: backend/app/a.py::f -> backend/app/b.py (1)"]


def test_contiguous_package_root_and_ambiguous_aliases():
    metrics = debt.debt_ast.analyze({
        "packages/core/__init__.py": "",
        "packages/core/sub/__init__.py": "",
        "packages/core/sub/a.py": "def f():\n    from core import b\n    import sub.a",
        "packages/core/b.py": "from core.sub import a",
        "first/sub/__init__.py": "", "first/sub/a.py": "import sub.a",
        "second/sub/__init__.py": "", "second/sub/a.py": "import sub.a",
    })
    assert metrics["deferred_imports"] == {"packages/core/sub/a.py::f -> packages/core/b.py": 1}
    assert metrics["cycles"] == {"packages/core/sub/a.py": ["packages/core/b.py"],
                                 "packages/core/b.py": ["packages/core/sub/a.py"]}


def test_one_deferred_import_per_resolved_module_per_statement():
    metrics = debt.debt_ast.analyze({
        "pkg/__init__.py": "sym1 = sym2 = 1",
        "pkg/a.py": "def f():\n    from . import sym1, sym2\n    from .b import sym1, sym2",
        "pkg/b.py": "sym1 = sym2 = 1",
    })
    assert metrics["deferred_imports"] == {"pkg/a.py::f -> pkg/__init__.py": 1, "pkg/a.py::f -> pkg/b.py": 1}


@pytest.mark.parametrize("length", [2, 3])
def test_cycles_and_scc_growth(tmp_path, length):
    root = _repo(tmp_path, {"pkg/__init__.py": "", "pkg/a.py": "from . import b", "pkg/b.py": "pass"})
    debt.init(root)
    _commit_as_base(root)
    _write(root, {"pkg/b.py": "import pkg.a" if length == 2 else "from pkg.c import f",
                  "pkg/c.py": "def f():\n    from .a import x"})
    assert sum("순환" in p for p in debt.check(root)[0]) == length


def test_frozen_edges_and_local_imports(tmp_path):
    root = _repo(tmp_path, {"tool/main/a.py": "from . import b", "tool/main/b.py": "def f():\n    from . import a"})
    baseline = debt.init(root)
    _commit_as_base(root)
    assert not debt.check(root)[0]
    _write(root, {"tool/main/b.py": "def f():\n    from . import a\n    import main.a\n    from main import c",
                  "tool/main/c.py": "import main.a"})
    problems = debt.check(root)[0]
    assert sum("순환" in p for p in problems) == 2
    assert sum("지연" in p for p in problems) == 2
    assert debt.tighten(root) == []
    assert debt.load(root / debt.RATCHET) == baseline
    _write(root, {"tool/main/b.py": "import os"})
    debt.tighten(root)
    data = debt.load(root / debt.RATCHET)
    assert not data["cycles"] and not data["deferred_imports"]


def test_no_structural_reason_bypass(tmp_path):
    root = _repo(tmp_path, {"a.py": branches(21)})
    data = debt.init(root)
    _commit_as_base(root)
    data["reason"] = "new reason"
    data["limits"] = {"max_cc": 21, "max_nesting": 6}
    data["complexity"]["a.py::f"].update(cc=23, nesting=2)
    data["complexity"]["x"] = {"cc": 22}
    data["cycles"]["a.py"] = ["b.py"]
    data["deferred_imports"]["x"] = 1
    data["exclude"] = ["*.py"]
    debt.write(root / debt.RATCHET, data)
    errors = "\n".join(debt.check(root, "main")[0])
    for term in ("max_cc", "max_nesting", "cc 23", "nesting 2", "x:", "순환", "지연", "exclude"):
        assert term in errors
    (root / debt.RATCHET).unlink()
    assert debt.check(root, "main")[0]
    debt.write(root / debt.RATCHET, {"version": 1, **debt.CAPS, "files": {}})
    assert debt.check(root, "main")[0]


def test_v1_remains_artifact_only_until_migration(tmp_path):
    root = _repo(tmp_path, {"a.py": branches(24), "tests/a.snap": "abc"})
    debt.write(root / debt.RATCHET, {"version": 1, **debt.CAPS, "files": {"a.py": {"lines": 1, "dup": 0}},
                                     "test_artifacts": {"tests/a.snap": {"bytes": 3, "lines": 1}}})
    _commit_as_base(root)
    assert not debt.check(root)[0] and "migrate" in debt.check(root)[1]
    _write(root, {"tests/a.snap": "abcd"})
    assert debt.tighten(root) == []
    assert "bytes" in debt.check(root)[0][0]
    assert debt.init(root, migrate=True)["complexity"]["a.py::f"]["cc"] == 25
    assert "bytes" in debt.check(root)[0][0]
    with pytest.raises(ValueError):
        debt.init(root, migrate=True)


def test_migration_cannot_freeze_a_violation_added_in_the_same_change(tmp_path):
    root = _repo(tmp_path, {"a.py": branches(21)})
    debt.write(root / debt.RATCHET, {"version": 1, **debt.CAPS, "files": {}})
    _commit_as_base(root)
    _write(root, {"a.py": branches(22), "b.py": branches(23)})
    debt.init(root, migrate=True)
    errors, _ = debt.check(root, "main")
    assert len(errors) == 2
    assert "a.py::f: cc 23 > 22" in errors and "b.py::f" in errors[1]


def test_scan_prioritizes_structural_debt_and_handles_invalid_python(tmp_path):
    root = _repo(tmp_path, {"flat.py": _lines(2000, "x"), "a.py": branches(20)})
    debt.init(root)
    worst = debt.scan(root)[0]
    assert worst["path"] == "a.py" and worst["high_cc_count"] == 1
    _write(root, {"a.py": "def broken("})
    with pytest.raises(ValueError, match="a.py"):
        debt.check(root)


@pytest.mark.parametrize("text", ["[]", "{}", '{"version": true}', '{"version": 0}', '{"version": "99"}'])
def test_malformed_versions_are_not_upgrade_requests(tmp_path, text):
    with pytest.raises(ValueError, match="version 오류") as caught:
        debt.load(tmp_path / debt.RATCHET, text)
    assert not isinstance(caught.value, debt.UnsupportedRatchetVersion)


def test_final_gate_runs_the_ratchet_and_keeps_shell_out_of_the_base(tmp_path, monkeypatch):
    monkeypatch.setattr(specs, "gate_of", lambda repo, path=None: "git --version")
    cmd = specs.required(tmp_path, {"base": "main", "done": ["x"]})
    assert cmd.startswith("git --version && ") and cmd.endswith(" check --base main")
    assert debt.command("main & del x") == debt.command("")
    root = _repo(tmp_path, {"a.py": "a = 1\n"})
    assert subprocess.run(cmd, shell=True, cwd=root, capture_output=True).returncode == 0
    debt.init(root)
    _write(root, {"a.py": branches(20)})
    done = subprocess.run(debt.command(), shell=True, cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    assert done.returncode == 1 and "래칫 실패" in done.stdout


def test_snapshot_budgets_count_bytes_even_when_the_file_is_one_line(tmp_path):
    root = _repo(tmp_path, {"tests/result.snap": "expected line\n" * 8, "tests/data.json": '{"expected": 1}\n'})
    baseline = debt.init(root)
    assert set(baseline["test_artifacts"]) == {"tests/result.snap", "tests/data.json"}
    _commit_as_base(root)
    _write(root, {"tests/result.snap": "x" * 200})
    problems, _ = debt.check(root, "main")
    assert any("result.snap" in p and "bytes" in p for p in problems), "one-line formatting cannot hide growth"
    debt.track_artifacts(root)
    assert debt.load(root / debt.RATCHET)["test_artifacts"] == baseline["test_artifacts"]
    debt.tighten(root)
    entry = debt.load(root / debt.RATCHET)["test_artifacts"]["tests/result.snap"]
    assert entry["bytes"] == baseline["test_artifacts"]["tests/result.snap"]["bytes"] and entry["lines"] == 1
    _write(root, {"tests/new.snap": "z" * (debt.ARTIFACT_BYTES + 1)})
    assert any("new.snap" in p for p in debt.check(root)[0])
    _write(root, {"tests/small.snap": "new regression case\n"})
    debt.tighten(root)
    entries = debt.load(root / debt.RATCHET)["test_artifacts"]
    assert "tests/small.snap" in entries and "tests/new.snap" not in entries
    assert any("new.snap" in p for p in debt.check(root)[0]), "tightening cannot adopt an over-cap new artifact"


def test_artifact_adoption_is_explicit_and_budget_relaxation_needs_a_new_reason(tmp_path):
    root = _repo(tmp_path, {"tests/result.snap": "original\n"})
    baseline = debt.init(root)
    legacy = {k: v for k, v in baseline.items() if k not in ("test_artifacts", "artifact_max_bytes")}
    debt.write(root / debt.RATCHET, legacy)
    _commit_as_base(root)
    debt.tighten(root)
    assert "test_artifacts" not in debt.load(root / debt.RATCHET), "ordinary legacy merges do not silently adopt a policy"
    debt.track_artifacts(root)
    _commit_as_base(root)
    baseline = debt.load(root / debt.RATCHET)
    baseline["test_artifacts"]["tests/result.snap"]["bytes"] += 1
    debt.write(root / debt.RATCHET, baseline)
    assert any("reason" in p for p in debt.check(root, "main")[0])
    baseline["test_artifacts"]["tests/result.snap"]["reason"] = "Agreed new regression observation"
    debt.write(root / debt.RATCHET, baseline)
    assert debt.check(root, "main")[0] == []
    baseline.pop("test_artifacts")
    debt.write(root / debt.RATCHET, baseline)
    assert any("보호" in p for p in debt.check(root, "main")[0])
    baseline["test_artifacts"] = {}
    debt.write(root / debt.RATCHET, baseline)
    assert any("보호" in p for p in debt.check(root, "main")[0]), "dropping a live entry must not reset its byte limit"


def test_artifact_budgets_reject_malformed_entries_and_drop_deleted_files(tmp_path):
    root = _repo(tmp_path, {"tests/data.json": "{}\n"})
    baseline = debt.init(root)
    (root / "tests/data.json").unlink()
    debt.tighten(root)
    assert debt.load(root / debt.RATCHET)["test_artifacts"] == {}
    baseline["test_artifacts"]["tests/data.json"]["bytes"] = "unbounded"
    debt.write(root / debt.RATCHET, baseline)
    with pytest.raises(ValueError):
        debt.check(root)
