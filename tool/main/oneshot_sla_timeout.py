"""Keep response-time targets measurable through design and independent review."""

import re
import subprocess
from pathlib import PurePosixPath

from common.process import background_options
from common.source_paths import CODE, HUNK, is_test_path

_NUMBER = r"(?:\d(?:_?\d)*(?:\.\d+)?|\.\d+)"
_DURATION = re.compile(rf"(?<![a-z0-9_.-])({_NUMBER})\s*(ms|msec|밀리초|s|secs?|seconds?|초)(?![a-z0-9_])", re.I)
_CLAUSE = re.compile(r"[,;!?\n。]|\.(?=\s|$)|\b(?:but|and|however|그리고|하지만)\b", re.I)
_TIMEOUT = re.compile(r"타임아웃|시간\s*초과|\btimeout(?:s|_ms|ms)?\b|abort after|cut[ -]?off(?: after)?", re.I)
_OUTSIDE = re.compile(r"요청(?:을)?\s*중단|(?:request|hard) deadline|\bdeadline\s*=", re.I)
_PIN = re.compile(r"(?:요청|클라이언트)\s*타임아웃|타임아웃으로\s*중단|(?:client|request|socket) timeout|"
                  r"\b(?:timeout(?:_?ms)?|deadline)\s*[:=(]", re.I)
_NEGATED = re.compile(
    r"(?:타임아웃|시간\s*초과|요청\s*중단|timeout)[을를은는이]?\s*(?:없|두지|걸지|설정하지|적용하지|하지|제거|금지)"
    r"|\b(?:without|no|never|avoid|remove|disable|do not|don't)\b.{0,45}?(?:timeout|deadline|cut[ -]?off|abort)"
    r"|\btimeout\s+(?:is )?(?:disabled|forbidden|removed)", re.I)
_REACTIVE = re.compile(r"(?:타임아웃|시간\s*초과)\s*(?:오류|에러|발생)|\b(?:on|handle) (?:upstream )?timeouts?\b", re.I)
_STALE = re.compile(r"시효|발화만\s*폐기|무음\s*폐기|staleness|freshness|discard stale", re.I)
_FAULT = re.compile(r"(?<![a-z])fault|upstream|http[ _-]*500|429|mock|local[ _-]+server|오류\s*주입|모의\s*서버", re.I)


def extract_durations_ms(text: str) -> set[float]:
    values = (round(float(n) * (1 if unit.lower() in ("ms", "msec", "밀리초") else 1000), 1)
              for n, unit in _DURATION.findall(text))
    return {ms for ms in values if ms > 0}


def _requirement(req):
    return "\n".join(str(req.get(key) or "") for key in ("text", "given", "when", "then"))


def owner_requested_timeout(reqs: list[dict], *, only_ids: set[str] | None = None) -> bool:
    for req in reqs:
        if only_ids and req.get("id") not in only_ids:
            continue
        for clause in _CLAUSE.split(_requirement(req)):
            if _TIMEOUT.search(clause) and not _NEGATED.search(clause) and not _REACTIVE.search(clause):
                return True
    return False


# Bare Python client values are seconds. Browser and mobile APIs default to milliseconds.
_SECONDS = re.compile(rf"\b(?:timeout\s*=|Timeout\s*\(|ClientTimeout\s*\(\s*total\s*=)\s*({_NUMBER})(?![\w.])")
_MILLIS = re.compile(rf"\b(?:timeout_ms\s*=|timeoutMs\s*[:=]|AbortSignal\.timeout\s*\()\s*({_NUMBER})(?![\w.])")
_MOBILE = re.compile(rf"\b(?:connect|read|call|with)Timeout\s*\(\s*({_NUMBER})L?\b(\s*,\s*TimeUnit\.SECONDS\b)?")
_RUST = re.compile(rf"\bDuration::from_(millis|secs(?:_f64)?)\s*\(\s*({_NUMBER})\s*\)")


def _literal_cutoffs(line):
    for n in _SECONDS.findall(line):
        yield float(n) * 1000
    for n in _MILLIS.findall(line):
        yield float(n)
    for n, seconds in _MOBILE.findall(line):
        yield float(n) * (1000 if seconds else 1)
    if "timeout" in line.lower():
        for unit, n in _RUST.findall(line):
            yield float(n) * (1 if unit == "millis" else 1000)


def _cutoff(text, limit, *, test=False):
    for clause in _CLAUSE.split(text):
        if _NEGATED.search(clause):
            continue
        values = set(_literal_cutoffs(clause))
        pin = _PIN.search(clause)
        if not pin and (_STALE.search(clause) or _REACTIVE.search(clause)):
            continue
        if pin or not test and (_TIMEOUT.search(clause) or _OUTSIDE.search(clause)):
            values.update(extract_durations_ms(clause))
            values.update(float(n) * 1000 for n in re.findall(rf"\bdeadline\s*=\s*({_NUMBER})", clause))
        if bad := [ms for ms in values if 0 < ms <= limit]:
            return min(bad)


def design_problems(design: dict, reqs: list[dict]) -> list[str]:
    targets = {r["id"]: extract_durations_ms(_requirement(r)) for r in reqs}
    problems = []
    for kind, fields in (("outside", ("does", "failure")), ("tests", ("when", "then"))):
        test = kind == "tests"
        for item in design.get(kind) or []:
            deps = set(item.get("depends_on") or [])
            if owner_requested_timeout(reqs, only_ids=deps):
                continue
            if test and any(_FAULT.search(item.get(k, "")) for k in ("test_name", "given", "when")):
                continue
            linked = targets.keys() & deps or targets.keys()
            target = max((ms for rid in linked for ms in targets[rid]), default=0)
            limit = target * 1.1 if target or test else 15_000
            for key in fields:
                if ms := _cutoff(item.get(key, ""), limit, test=test):
                    problems.append(f"{item['id']}.{key}의 요청 타임아웃 {ms:g} ms")
    return problems


def check_design(design: dict, reqs: list[dict]) -> None:
    if problems := design_problems(design, reqs):
        raise ValueError(", ".join(problems) + "는 사용자가 요구하지 않은 제한입니다. "
                         "응답 시간 목표(SLA)로 요청을 끊지 마세요. 새 입력이 오면 이전 요청을 취소하고, "
                         "응답이 도착하면 시효가 지난 출력만 폐기하세요. 완료까지 걸린 전체 시간(elapsed_ms)을 "
                         "기록하고 원래 SLA 기준으로 판정하세요.")


_SKIP = (".wiki/", "docs/", ".github/", "scripts/measure")
_NON_CODE = re.compile(r"""(?P<block>/\*|"{3}|'{3})|#.*|//.*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""")


def _source(line, end):
    """Strip comments and quoted examples, carrying block comments and docstrings across lines."""
    code, start = [], 0
    while True:
        if end:
            close = line.find(end, start)
            if close < 0:
                return " ".join(code), end
            start, end = close + len(end), ""
        if not (match := _NON_CODE.search(line, start)):
            return " ".join([*code, line[start:]]), ""
        code.append(line[start:match.start()])
        start = match.end()
        if block := match["block"]:
            end = "*/" if block == "/*" else block


def _production_additions(diff):
    path, number, end = "", None, ""
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            name = raw[4:].split("\t")[0].removeprefix("b/")
            skip = name.startswith(_SKIP) or PurePosixPath(name).suffix.lower() not in CODE or is_test_path(name)
            path, number = "" if skip else name, None
        elif hunk := HUNK.match(raw):
            number, end = int(hunk[2]), ""
        elif path and number is not None and raw.startswith(("+", " ")):
            code, end = _source(raw[1:], end)
            if raw.startswith("+") and not code.lstrip().startswith("*"):
                yield path, number, code
            number += 1


def detect_code_sla_timeouts(diff_text: str, reqs: list[dict]) -> list[dict]:
    if owner_requested_timeout(reqs):
        return []
    targets = sorted({ms for r in reqs for ms in extract_durations_ms(_requirement(r))})
    if not targets:
        return []
    findings = []
    for path, number, code in _production_additions(diff_text):
        for ms in _literal_cutoffs(code):
            if 0 < ms <= targets[-1] * 1.1:
                target = min((t for t in targets if ms <= t * 1.1), key=lambda t: abs(t - ms))
                findings.append({"path": path, "line": number, "timeout_ms": ms, "sla_ms": target})
                if len(findings) == 10:
                    return findings
    return findings


def review_advisory(spec: dict, head: str, base: str, design: dict, reqs: list[dict]) -> str:
    tree = spec.get("worktree")
    if not tree or not base or not head or base == head or not any(extract_durations_ms(_requirement(r)) for r in reqs):
        return ""
    try:
        diff = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.quotepath=off", "diff", "--no-color", "--no-ext-diff",
             "--no-textconv", "--unified=0", "--end-of-options", base, head, "--"],
            cwd=tree, capture_output=True, encoding="utf-8", errors="replace", timeout=30, **background_options())
    except (OSError, subprocess.SubprocessError):
        return ""
    if diff.returncode or not (hits := detect_code_sla_timeouts(diff.stdout, reqs)):
        return ""
    locations = "\n".join(f"- {h['path']}:{h['line']} — {h['timeout_ms']:g} ms cutoff, {h['sla_ms']:g} ms SLA"
                          for h in hits)
    return ("\nLatency SLA and request timeout candidates (verify each call):\n" + locations
            + "\nRaise P1 if a client cutoff hides real elapsed_ms at or below the required latency. "
              "Exclude explicit owner-requested timeouts and independent transport guards.\n")
