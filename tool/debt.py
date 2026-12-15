"""Structural Python ratchet and advisory cross-language hotspot scan."""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from fnmatch import fnmatchcase
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import debt_ast  # noqa: E402
from common.process import background_options  # noqa: E402

RATCHET = ".wiki/ratchet.json"
SUPPORTED_VERSIONS = (1, 2)
MAX_VERSION = max(SUPPORTED_VERSIONS)
CAPS = {"new_file_max_lines": 800, "test_file_max_lines": 1500}
ARTIFACT_BYTES = 256 * 1024
ARTIFACTS = frozenset(".snap .json .txt .csv .html .xml .yaml .yml".split())
CODE = frozenset(".py .pyi .ts .tsx .js .jsx .mjs .cjs .vue .svelte .swift .kt .kts .java .scala .go .rs .rb .php "
                 ".cs .c .h .cc .cpp .hpp .m .mm .dart .lua .sh .ps1".split())
WINDOW = 6          # significant lines in a row that count as one duplicated block
CHURN_DAYS = 180
IMPORT = re.compile(r"(import|from|#include|using|use|require|package)\b")
COMMENT = ("#", "//", "/*", "*", "<!--", "--")
# Only a statement that is an import and leaves its list open: `import {`, `import type {`,
# `export {`, `from x import (`. A `using (...) {` or `import("x").then(m => {` body is code.
OPENS = re.compile(r"(?:(?:import|export)(?:\s+type)?(?:\s+\w+\s*,)?\s*(\{)|from\s+[\w.]+\s+import\s*\()")
# A block whose header opens a container is a whole class or test suite, not one body.
CONTAINER = re.compile(r"((export|public|private|internal|abstract|final|data|sealed|open)\s+)*"
                       r"(class|interface|struct|impl|enum|namespace|module|extension|object|protocol|trait)\b"
                       r"|describe\(")
TEST = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.[^/.]+$|\.(test|spec)\.[^/.]+$")
BRANCH = re.compile(r"[\w./-]{1,200}")


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", **background_options())
    if done.returncode:
        raise ValueError(done.stderr.strip() or f"git {args[0]} 실패")
    return done.stdout


# -- Metrics -----------------------------------------------------------------

def sources(root: Path, exclude: list[str], python_only=False) -> dict[str, str]:
    """Tracked and new source files, excluding ignored files and symlinks."""

    found = {}
    for rel in git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0"):
        if python_only and (not rel.endswith(".py") or TEST.search(rel)):
            continue
        file = root / rel
        if not rel or Path(rel).suffix.lower() not in CODE or any(fnmatchcase(rel, g) for g in exclude) \
                or file.is_symlink() or not file.is_file():
            continue
        try:
            found[rel] = file.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            if python_only:
                raise
    return found


def significant(line: str) -> str:
    """The line as compared for duplication, or empty: blank, punctuation,
    imports and comments repeat everywhere and prove nothing."""

    norm = " ".join(line.split())
    if len(re.findall(r"\w", norm)) < 2 or IMPORT.match(norm) or norm.startswith(COMMENT):
        return ""
    return norm


def imported(lines: list[str]) -> list[str]:
    """`lines` with the continuation lines of a multiline import blanked:
    `import {` … `}` or `from x import (` … `)` is still just an import."""

    out, closing = [], ""
    for line in lines:
        norm = " ".join(line.split())
        if closing:
            out.append("")
            closing = "" if closing in norm else closing
            continue
        out.append(line)
        opened = OPENS.fullmatch(re.sub(r"\s*(#|//).*$", "", norm))   # an opener with a trailing comment opens too
        if opened:
            closing = "}" if opened[1] else ")"
    return out


def duplicated(files: dict[str, list[str]]) -> dict[str, int]:
    """Per file, how many lines sit in a block of `WINDOW` significant lines
    that also appears somewhere else, in this file or another. Exact text
    after whitespace collapses; renamed copies are not found."""

    places = defaultdict(list)
    for rel, lines in files.items():
        sig = [(i, n) for i, n in ((i, significant(line)) for i, line in enumerate(imported(lines))) if n]
        for k in range(len(sig) - WINDOW + 1):
            chunk = sig[k:k + WINDOW]
            places[tuple(n for _, n in chunk)].append((rel, [i for i, _ in chunk]))
    marked = defaultdict(set)
    for found in places.values():
        if len(found) > 1:
            for rel, indexes in found:
                marked[rel].update(indexes)
    return {rel: len(marked[rel]) for rel in files}


def longest_block(lines: list[str]) -> int:
    """The longest indented body under a header ending in `:` or `{` — a
    function's length, approximately, in any indented language."""

    best = 0
    for i, line in enumerate(lines):
        head = line.strip()
        if not head.endswith((":", "{")) or CONTAINER.match(head):
            continue
        indent, end = len(line) - len(line.lstrip()), i
        for j in range(i + 1, len(lines)):
            if lines[j].strip():
                if len(lines[j]) - len(lines[j].lstrip()) <= indent:
                    break
                end = j
        best = max(best, end - i + 1)
    return best


def measure(root: Path, exclude: list[str] | None = None) -> dict[str, dict]:
    files = {k: v.splitlines() for k, v in sources(root, exclude or []).items()}
    dup = duplicated(files)
    return {rel: {"lines": len(lines), "dup": dup[rel], "block": longest_block(lines)} for rel, lines in files.items()}


def churn(root: Path) -> Counter:
    """Commits per file over the last `CHURN_DAYS`; empty when history is unreadable."""

    try:
        out = git(root, "log", f"--since={CHURN_DAYS}.days", "--format=", "--name-only")
    except ValueError:
        return Counter()
    return Counter(line for line in out.splitlines() if line)


def measured(root):
    exclude = load(root / RATCHET)["exclude"] if (root / RATCHET).exists() else []
    metrics = debt_ast.analyze(sources(root, exclude, python_only=True))
    by_file = defaultdict(list)
    for key, pair in metrics["complexity"].items():
        by_file[key.split("::")[0]].append(pair)
    counts = Counter()
    for key, n in metrics["deferred_imports"].items():
        counts[key.split("::")[0]] += n
    for rel, row in measure(root, exclude).items():
        pairs = by_file[rel]
        edges = metrics["cycles"].get(rel, [])
        excess = sum(max(0, p[k] - debt_ast.LIMITS["max_" + k]) for p in pairs for k in p)
        yield dict(row, path=rel, max_cc=max((p["cc"] for p in pairs), default=0),
                   max_nesting=max((p["nesting"] for p in pairs), default=0),
                   high_cc_count=sum(p["cc"] > debt_ast.LIMITS["max_cc"] for p in pairs),
                   in_cycle=bool(edges), deferred_imports=counts[rel], structural=excess + len(edges) + counts[rel])


def scan(root: Path) -> list[dict]:
    """Hotspots, worst first. Bound the contribution of physical size."""
    changed = churn(root)
    rows = list(measured(root))
    for row in rows:
        row["churn"] = changed[row["path"]]
        row["score"] = (100 * row["structural"] + min(99, row["lines"] // 20 + row["dup"])) * (1 + row["churn"])
    return sorted(rows, key=lambda r: (-r["score"], r["path"]))


def valid_pair(entry, keys):
    return isinstance(entry, dict) and all(type(entry.get(k)) is int and entry[k] >= 0 for k in keys)


def valid_complexity(entry):
    return (isinstance(entry, dict) and bool(entry) and entry.keys() <= {"cc", "nesting"}
            and all(type(value) is int and value > 0 for value in entry.values()))


def validate_structure(data):
    limits = data.get("limits")
    if not valid_pair(limits, debt_ast.LIMITS) or limits.keys() != debt_ast.LIMITS.keys() or not all(limits.values()):
        raise ValueError(f"{RATCHET}: limits 오류")
    for key in ("complexity", "cycles", "deferred_imports"):
        if not isinstance(data.get(key), dict):
            raise ValueError(f"{RATCHET}: {key} 오류")
    for key, pair in data["complexity"].items():
        if not valid_complexity(pair):
            raise ValueError(f"{key}: cc/nesting 오류")
    for key, targets in data["cycles"].items():
        if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets) or not targets:
            raise ValueError(f"{key}: cycles 오류")
    for key, count in data["deferred_imports"].items():
        if type(count) is not int or count < 1:
            raise ValueError(f"{key}: deferred_imports 오류")


class UnsupportedRatchetVersion(ValueError):
    """The checkout needs a newer ratchet reader."""


def load(file: Path, text: str | None = None) -> dict:
    """`.wiki/ratchet.json`, checked: a malformed one fails the gate rather than passing it."""

    data = json.loads(file.read_text(encoding="utf-8") if text is None else text)
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] < 1:
        raise ValueError(f"{RATCHET}: version 오류")
    if data["version"] > MAX_VERSION:
        raise UnsupportedRatchetVersion(
            f"{RATCHET}: 이 저장소는 version {data['version']} 을 사용하지만 현재 도구는 최대 version {MAX_VERSION} "
            "까지만 지원한다 — wiki-agent 를 업데이트하고 다시 시작하세요")
    if data["version"] == 2:
        validate_structure(data)
    elif not isinstance(data.get("files"), dict) or not valid_pair(data, CAPS):
        raise ValueError(f"{RATCHET}: version 1 오류")
    if not isinstance(data.get("reason", ""), str):
        raise ValueError(f"{RATCHET}: reason 오류")
    if not isinstance(data.get("exclude", []), list) or not all(isinstance(g, str) for g in data.get("exclude", [])):
        raise ValueError(f"{RATCHET}: exclude 는 glob 문자열 목록이다")
    validate_artifacts(data)
    return {"exclude": [], **data}


def validate_artifacts(data):
    if type(artifact_cap(data)["lines"]) is not int or artifact_cap(data)["lines"] <= 0:
        raise ValueError(f"{RATCHET}: 테스트 자료 줄 수 오류")
    artifacts = data.get("test_artifacts", {})
    if not isinstance(artifacts, dict) or type(data.get("artifact_max_bytes", ARTIFACT_BYTES)) is not int \
            or data.get("artifact_max_bytes", ARTIFACT_BYTES) <= 0:
        raise ValueError(f"{RATCHET}: 테스트 자료 기준이 유효하지 않다")
    for rel, entry in artifacts.items():
        if not isinstance(entry, dict) or not all(type(entry.get(k)) is int and entry[k] >= 0 for k in ("lines", "bytes")) \
                or not isinstance(entry.get("reason", ""), str):
            raise ValueError(f"{RATCHET}: {rel} 테스트 자료 기준이 유효하지 않다")


def base_of(root: Path, base: str | None) -> str:
    """The merge base the change is judged against: with `base`, else the
    remote default branch. Empty when none can be read."""

    for ref in ([f"origin/{base}", base] if base else ["origin/HEAD", "origin/main", "origin/master"]):
        try:
            return git(root, "merge-base", "HEAD", ref).strip()
        except ValueError:
            continue
    return ""


def regressions(old, new, baseline=False):
    problems = []
    for key, pair in new["complexity"].items():
        previous = old["complexity"].get(key, {})
        for k, value in pair.items():
            cap = previous.get(k, 0)
            if not baseline:
                cap = max(cap, old["limits"]["max_" + k])
            if value > cap:
                problems.append(f"{key}: {k} {value} > {cap}")
    for source, targets in new["cycles"].items():
        for target in sorted(set(targets) - set(old["cycles"].get(source, []))):
            problems.append(f"순환 의존: {source} -> {target}")
    for key, count in new["deferred_imports"].items():
        if count > old["deferred_imports"].get(key, 0):
            problems.append(f"지연 import: {key} ({count})")
    return problems


def artifact_changes(old, new, live_artifacts):
    problems = []
    if "test_artifacts" not in old:
        return []
    reason = new.get("reason", "").strip()
    before, after = artifact_cap(old), artifact_cap(new)
    if not reason or reason == old.get("reason", "").strip():
        if "test_artifacts" not in new or any(after[k] > before[k] for k in before):
            problems.append(f"{RATCHET}: 테스트 자료 보호를 완화했는데 새 reason 이 없다")
        for rel, entry in old["test_artifacts"].items():
            if rel in live_artifacts and rel not in new.get("test_artifacts", {}) and any(after[k] > entry[k] for k in after):
                problems.append(f"{rel}: 테스트 자료 보호를 삭제했는데 새 reason 이 없다")
    for rel, entry in new.get("test_artifacts", {}).items():
        previous = old["test_artifacts"].get(rel, before)
        if any(entry[k] > previous[k] for k in before) and (
                not entry.get("reason", "").strip() or entry.get("reason") == previous.get("reason")):
            problems.append(f"{rel}: 테스트 자료 기준을 올렸는데 새 reason 이 없다")
    return problems


def artifact_cap(data):
    return {"bytes": data.get("artifact_max_bytes", ARTIFACT_BYTES),
            "lines": data.get("test_file_max_lines", CAPS["test_file_max_lines"])}


def loosened(old, new, live):
    problems = artifact_changes(old, new, live)
    if set(new["exclude"]) - set(old["exclude"]):
        problems.append(f"{RATCHET}: exclude 확대 금지")
    if old["version"] == 2:
        if new["version"] != 2:
            return problems + [f"{RATCHET}: 버전 하향 금지"]
        problems.extend(regressions(old, new, baseline=True))
        for key, value in new["limits"].items():
            if value > old["limits"][key]:
                problems.append(f"{key}: 기준 완화 금지")
    return problems


def migration_base(root, oid, old):
    """Only during v1 migration, derive the missing structural baseline from Git blobs."""
    blobs = {}
    for row in git(root, "ls-tree", "-rz", oid).split("\0"):
        if not row.startswith("100"):
            continue
        header, rel = row.split("\t", 1)
        if rel.endswith(".py") and not TEST.search(rel) and not any(fnmatchcase(rel, g) for g in old["exclude"]):
            blobs[rel] = header.split()[-1]
    request = "".join(f"{blob}\n" for blob in blobs.values()).encode("ascii")
    done = subprocess.run(["git", "cat-file", "--batch"], cwd=root, input=request, capture_output=True,
                          **background_options())
    if done.returncode:
        raise ValueError(done.stderr.decode("utf-8", errors="replace"))
    stream = io.BytesIO(done.stdout)
    files = {}
    for rel, blob in blobs.items():
        header = stream.readline().split()
        if len(header) != 3 or header[:2] != [blob.encode(), b"blob"]:
            raise ValueError(f"{rel}: base 읽기 실패")
        files[rel] = stream.read(int(header[2])).decode("utf-8-sig")
        stream.read(1)
    metrics = debt_ast.violations(debt_ast.analyze(files), debt_ast.LIMITS)
    return {**old, "version": 2, "limits": debt_ast.LIMITS, **metrics}


def check(root: Path, base: str | None = None) -> tuple[list[str], str]:
    file = root / RATCHET
    oid = base_of(root, base)
    old = None
    if oid and git(root, "ls-tree", "--name-only", oid, "--", RATCHET).strip():
        old = load(file, git(root, "show", f"{oid}:{RATCHET}"))
    if not file.exists():
        return ([f"{RATCHET}: 삭제 금지"] if old else []), ""
    data = load(file)
    problems, notes = [], []
    if data["version"] == 2:
        metrics = debt_ast.analyze(sources(root, data["exclude"], python_only=True))
        problems.extend(regressions(data, metrics))
        for key, value in data["limits"].items():
            if value > debt_ast.LIMITS[key]:
                problems.append(f"{key}: 상한 초과")
    else:
        notes.append("v1: 코드 제한은 적용하지 않는다. migrate 로 v2 전환 가능")
    live = artifacts(root, data["exclude"]) if "test_artifacts" in data else {}
    for rel, measured in live.items():
        entry = data["test_artifacts"].get(rel, artifact_cap(data))
        for key, value in measured.items():
            if value > entry[key]:
                problems.append(f"{rel}: 테스트 자료 {key} {value} > {entry[key]}")
    if old:
        if old["version"] == 1 and data["version"] == 2:
            old = migration_base(root, oid, old)
        problems.extend(loosened(old, data, live))
    if not oid:
        notes.append("base 를 읽지 못해 기준 완화 검사는 건너뛰었다")
    return sorted(problems), " ".join(notes)


def write(file: Path, ratchet: dict) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(ratchet, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8",
                    newline="\n")


def init(root: Path, migrate=False) -> dict:
    """Adopt today's structural debt once. Keep existing artifact protections."""
    file = root / RATCHET
    old = load(file) if file.exists() else {}
    if migrate and old.get("version") != 1 or not migrate and old:
        raise ValueError(f"{RATCHET}: init 은 새 저장소, migrate 는 v1 전용이다")
    exclude = old.get("exclude", [])
    metrics = debt_ast.analyze(sources(root, exclude, python_only=True))
    data = {"version": 2, "limits": debt_ast.LIMITS, "exclude": exclude,
            **debt_ast.violations(metrics, debt_ast.LIMITS)}
    if "test_artifacts" in old:
        data.update(test_artifacts=old["test_artifacts"], artifact_max_bytes=artifact_cap(old)["bytes"],
                    test_file_max_lines=artifact_cap(old)["lines"], reason=old.get("reason", ""))
    write(file, data)
    track_artifacts(root)
    return load(file)


def artifacts(root: Path, exclude: list[str] | None = None) -> dict[str, dict]:
    """Fixture/snapshot budgets count bytes too, including formats outside CODE."""
    result = {}
    for rel in git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0"):
        path = root / rel
        if not rel or not TEST.search(rel.lower()) or path.suffix.lower() not in ARTIFACTS \
                or any(fnmatchcase(rel, g) for g in exclude or []) or path.is_symlink() or not path.is_file() \
                or root.resolve() not in path.resolve().parents:
            continue
        value = path.read_bytes()
        result[rel] = {"bytes": len(value), "lines": len(value.splitlines())}
    return result


def track_artifacts(root: Path) -> None:
    """Explicit first adoption only; existing budgets are never reset to growth."""
    file = root / RATCHET
    ratchet = load(file)
    if "test_artifacts" not in ratchet:
        entries = {rel: {**value, "reason": "baseline at test-artifact adoption"}
                   for rel, value in artifacts(root, ratchet["exclude"]).items()}
        write(file, {**ratchet, "test_artifacts": entries, "artifact_max_bytes": ARTIFACT_BYTES})


def tightened_structure(root, data):
    metrics = debt_ast.analyze(sources(root, data["exclude"], python_only=True))
    current = debt_ast.violations(metrics, data["limits"])
    complexity = {}
    for key, pair in current["complexity"].items():
        previous = data["complexity"].get(key, {})
        kept = {k: min(pair[k], previous[k]) for k in pair.keys() & previous.keys()
                if previous[k] > data["limits"]["max_" + k]}
        if kept:
            complexity[key] = kept
    cycles = {}
    for key, targets in data["cycles"].items():
        if kept := set(targets).intersection(current["cycles"].get(key, [])):
            cycles[key] = sorted(kept)
    deferred = Counter(data["deferred_imports"]) & Counter(current["deferred_imports"])
    return {**data, "complexity": complexity, "cycles": cycles, "deferred_imports": dict(deferred)}


def tighten(root: Path) -> list[str]:
    """A retry after interrupted preparation still owns a lowered file."""
    file = root / RATCHET
    if not file.exists():
        return []
    ratchet = load(file)
    if ratchet["version"] == 2:
        updated = tightened_structure(root, ratchet)
    else:
        updated = {**ratchet, "files": {k: v for k, v in ratchet["files"].items() if (root / k).is_file()}}
    if "test_artifacts" in ratchet:
        current = artifacts(root, ratchet["exclude"])
        updated["test_artifacts"] = {
            rel: {**entry, **{k: min(entry[k], current[rel][k]) for k in ("bytes", "lines")}}
            for rel, entry in ratchet["test_artifacts"].items() if rel in current}
        for rel, measured in current.items():
            if rel not in ratchet["test_artifacts"] and measured["bytes"] <= ratchet.get("artifact_max_bytes", ARTIFACT_BYTES) \
                    and measured["lines"] <= artifact_cap(ratchet)["lines"]:
                updated["test_artifacts"][rel] = {**measured, "reason": "baseline at test-artifact adoption"}
    if updated != ratchet:
        write(file, updated)
    return [RATCHET] if git(root, "status", "--porcelain", "--", RATCHET).strip() else []


def command(base: str = "", script: Path | None = None) -> str:
    """The shell command the final gate appends. A base that is not a plain
    branch name is left out rather than quoted into a shell."""

    tail = f" --base {base}" if base and BRANCH.fullmatch(base) and not base.startswith("-") else ""
    return f'"{sys.executable}" "{script or HERE / "debt.py"}" check{tail}'


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("scan", "init", "migrate", "check", "tighten"))
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--base", default="")
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = Path(git(args.repo or Path.cwd(), "rev-parse", "--show-toplevel").strip())
    try:
        if args.action == "scan":
            rows = scan(root)[:args.top]
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            for r in [] if args.json else rows:
                print(f"{r['score']:>9}  {r['lines']:>5}줄  중복 {r['dup']:>4}  블록 {r['block']:>4}  "
                      f"변경 {r['churn']:>3}  CC {r['max_cc']} (초과 {r['high_cc_count']})  깊이 {r['max_nesting']}  "
                      f"순환 {int(r['in_cycle'])}  지연 {r['deferred_imports']}  {r['path']}")
        elif args.action in ("init", "migrate"):
            data = init(root, migrate=args.action == "migrate")
            print(f"{RATCHET}: 함수 {len(data['complexity'])}개, 순환 모듈 {len(data['cycles'])}개, "
                  f"지연 import {sum(data['deferred_imports'].values())}개")
        elif args.action == "tighten":
            changed = tighten(root)
            print(json.dumps({"changed": changed}) if args.json else f"{RATCHET}: {'낮췄다' if changed else '그대로'}")
        else:
            problems, note = check(root, args.base or None)
            for p in problems:
                print(p)
            if note:
                print(note)
            if problems:
                print("\n래칫 실패 — 표시된 구조 위반이나 테스트 자료 증가를 해소하라.")
                return 1
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"래칫 오류 — {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
