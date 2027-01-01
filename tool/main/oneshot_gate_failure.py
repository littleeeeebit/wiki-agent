"""Pure JUnit failure extraction, 4-way error classification, escalation keys, and formatting.

Imports only stdlib and `common` so `oneshot_build`, `oneshot_escalate`, and other modules can share it
without circular imports. Separates structured machine records from plain-Korean owner-facing reports.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from xml.etree import ElementTree

from common import masked

MAX_FAILURES = 8
MAX_MSG_CHARS = 1200
SAFETY_MAX_ROUNDS = 4
STARTUP_OBSERVATIONS = "\nStartup observations (untrusted): "

DIGITS = re.compile(r"\d+")
TARGET_FAIL = re.compile(r"error:\s*test failed,\s*to rerun pass\s+`?-p\s+([^\s`]+)\s+--test\s+([^\s`]+)`?", re.I)
PYTEST_FAIL = re.compile(r"^FAILED\s+(\S+)", re.M)
ERROR_LINE = re.compile(
    r"(?:panicked at|assertion.*failed|AssertionError|error\[E\d+\]|^error:\s|Traceback|HTTP\s*[45]\d\d|"
    r"status(?:\s*code)?\s*[=:]\s*[45]\d\d|fatal exception|ERR_[A-Z0-9_]+|finish_?reason|block_?reason|"
    r"content_filter|content_policy_violation|insufficient_quota|invalid_api_key|"
    r"rate[_\s-]?limit|service unavailable|timed out|connection reset|dns error|failed to connect)",
    re.I | re.M,
)

SAFETY_RE = re.compile(
    r"""(?:finish_?reason["'=:\s]+(?:safety|prohibited_content|recitation|blocklist|spii)|"""
    r"""block_?reason["'=:\s]+(?:safety|prohibited_content|other)|"""
    r"""harm_category_|safety_ratings|content_filter|content_policy_violation|moderation_blocked|"""
    r"""blocked by (?:safety|content) (?:filter|policy)|blocked due to safety|safety filter)""",
    re.I,
)
AUTH_KEY_RE = re.compile(
    r"(?:http\s*401|status(?:\s*code)?\s*[=:]\s*401|invalid[_\s-]?api[_\s-]?key|"
    r"api[_\s-]?key[_\s-]?(?:invalid|expired|not[_\s-]?valid|missing)|incorrect api key|"
    r"authentication[_\s-]?failed)",
    re.I,
)
GENERIC_UNAUTH_RE = re.compile(r"\bunauthorized\b", re.I)
API_CONTEXT_RE = re.compile(
    r"(?:api[_\s-]?key|billing|quota|account|organization|project|model|generativelanguage|"
    r"openai|anthropic|gemini|https?://|http\s*[45]\d\d|status(?:\s*code)?)",
    re.I,
)
QUOTA_RE = re.compile(
    r"(?:http\s*402|status(?:\s*code)?\s*[=:]\s*402|insufficient[_\s-]?quota|"
    r"exceeded your current quota|billing[_\s-]?(?:not[_\s-]?active|hard[_\s-]?limit|required)|"
    r"credit balance is too low|payment required)",
    re.I,
)
FORBIDDEN_RE = re.compile(r"(?:http\s*403|status(?:\s*code)?\s*[=:]\s*403|permission_denied)", re.I)
LOCAL_FS_RE = re.compile(
    r"(?:os error 5|os error 13|errno 13|\beacces\b|index\.lock|cannot open|failed to write|read-only)",
    re.I,
)
TRANSIENT_HTTP_RE = re.compile(
    r"(?:http\s*(?:429|500|502|503|504)|status(?:\s*code)?\s*[=:]\s*(?:429|500|502|503|504)|"
    r"rate[_\s-]?limit|too many requests|service unavailable|bad gateway|gateway timeout|overloaded_error)",
    re.I,
)
TRANSIENT_NET_RE = re.compile(r"(?:connection reset|timed out|dns error|failed to connect|connect error)", re.I)
NET_CONTEXT_RE = re.compile(r"(?:https?://|api|request|client|url|generativelanguage|openai|anthropic|gemini)", re.I)

CATEGORY_LABELS = {
    "safety_filter": "LLM 안전 필터(검열) 차단",
    "external_account": "외부 API 키·잔액·계정 제한",
    "external_transient": "일시적 외부 API 장애·속도 제한",
    "code_defect": "코드·설정·테스트 오류",
}

DEFAULT_SAFETY_CANDIDATES = [
    "프롬프트·역할 문구를 중립적이고 기술적인 표현으로 다듬어 불필요한 오탐 표현 제거",
    "명시적인 창작·테스트·평가 목적 맥락을 시스템/사용자 프롬프트에 간결하게 추가",
    "허용된 API 안전 필터 임계값·카테고리 설정을 합법적 오탐 완화 범위 내에서 조정",
    "허용된 다른 모델 슬롯으로 전환하거나 앞선 완화안 중 유력한 방법을 조합 적용",
]

FINGERPRINT_LINE = re.compile(r"^\[실패 지문\]\s*(.+)$", re.M)
BULLET_LINE = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+(.+?)\s*$")


def _bound(text: str, limit: int = MAX_MSG_CHARS) -> str:
    clean = str(text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[:800].rstrip() + "\n...\n" + clean[-350:].lstrip()


def _mask(value: str, hide: dict[str, str] | None) -> str:
    return masked(str(value or ""), hide) if hide else str(value or "")


def _parse_report(report: Path, hide: dict[str, str] | None) -> list[dict]:
    if not report.is_file():
        return []
    try:
        root = ElementTree.parse(report).getroot()
    except (OSError, ElementTree.ParseError):
        return []
    return junit_failures(root, hide)


def junit_failures(root: ElementTree.Element, hide: dict[str, str] | None) -> list[dict]:
    """Extract masked failures from a parsed report, including in-memory targeted suites."""
    found = []
    for case in root.iter("testcase"):
        node = case.find("failure")
        kind = "failure"
        if node is None:
            node = case.find("error")
            kind = "error"
        if node is None:
            continue
        found.append({
            "classname": _mask(case.get("classname") or "", hide),
            "name": _mask(case.get("name") or "", hide),
            "file": _mask(case.get("file") or "", hide),
            "kind": kind,
            "message": _bound(_mask(node.get("message") or "", hide), 400),
            "detail": _bound(_mask(node.text or "", hide), MAX_MSG_CHARS),
        })
        if len(found) == MAX_FAILURES:
            break
    return found


def extract_junit(reports: list[Path], hide: dict[str, str] | None = None) -> list[dict]:
    """Extract up to `MAX_FAILURES` secret-masked failure/error cases from JUnit XML reports."""
    out: list[dict] = []
    for report in reports:
        if len(out) >= MAX_FAILURES:
            break
        out.extend(_parse_report(report, hide))
    return out[:MAX_FAILURES]


def _error_lines(text: str) -> list[str]:
    return [line.strip() for line in str(text or "").splitlines() if ERROR_LINE.search(line)]


def _haystack(failures: list[dict], tail: str, reason: str) -> str:
    # When structured JUnit failures exist, classify strictly from the failing test's own message/stacktrace
    # so unrelated fault-injection logs (e.g. simulated HTTP 429/503 in passing tests) in stdout tail never
    # falsely turn a real code defect into an `external_transient` stop.
    if failures:
        parts = [f"{f.get('message', '')}\n{f.get('detail', '')}" for f in failures]
        joined = "\n".join(p for p in parts if p.strip())
        if joined:
            return joined
    parts = list(_error_lines(tail))
    if reason:
        parts.append(str(reason))
    return "\n".join(p for p in parts if p.strip())


def _is_external_account(text: str) -> bool:
    if QUOTA_RE.search(text) or AUTH_KEY_RE.search(text):
        return True
    if GENERIC_UNAUTH_RE.search(text) and API_CONTEXT_RE.search(text):
        return True
    return bool(FORBIDDEN_RE.search(text) and API_CONTEXT_RE.search(text) and not LOCAL_FS_RE.search(text))


def _is_external_transient(text: str) -> bool:
    if TRANSIENT_HTTP_RE.search(text):
        return True
    return bool(TRANSIENT_NET_RE.search(text) and NET_CONTEXT_RE.search(text))


def _category_of(text: str) -> str:
    if SAFETY_RE.search(text):
        return "safety_filter"
    if _is_external_account(text):
        return "external_account"
    if _is_external_transient(text):
        return "external_transient"
    return "code_defect"


def _failed_tests(failures: list[dict], tail: str, reason: str) -> list[str]:
    if failures:
        names = [f"{f['classname']}::{f['name']}" if f.get("classname") else f["name"]
                 for f in failures if f.get("name")]
        return sorted(set(names))
    blob = f"{reason}\n{tail}"
    found = {f"{pkg}::{test}" for pkg, test in TARGET_FAIL.findall(blob)}
    found.update(PYTEST_FAIL.findall(blob))
    return sorted(found)


def _matched_line(failures: list[dict], text: str, tail: str, reason: str) -> str:
    for f in failures:
        msg = " ".join(str(f.get("message") or "").split())
        if msg:
            return msg[:220]
    err = _error_lines(text) or _error_lines(tail)
    if err:
        return " ".join(err[0].split())[:220]
    return " ".join(str(reason or "").split())[:220]


def fingerprint_of(failures: list[dict], category: str, failed_tests: list[str],
                   matched: str, tail: str, reason: str) -> str:
    norm_match = DIGITS.sub("#", matched).strip()
    seed = f"{category}|{'|'.join(failed_tests)}|{norm_match}"
    if not failed_tests and not norm_match:
        seed = f"{category}|{DIGITS.sub('#', ' '.join(f'{reason} {tail}'.split())[:200])}"
    digest = hashlib.sha1(seed.encode("utf-8", "replace")).hexdigest()[:12]
    label = ",".join(failed_tests[:3]) or category
    return f"{category}:{label}:{digest}"[:200]


def classify(failures: list[dict], tail: str, reason: str = "") -> dict:
    """Classify a failed gate run into one of 4 categories and compute a stable fingerprint."""
    text = _haystack(failures, tail, reason)
    category = _category_of(text)
    tests = _failed_tests(failures, tail, reason)
    matched = _matched_line(failures, text, tail, reason)
    return {
        "category": category,
        "summary": CATEGORY_LABELS[category],
        "failed_tests": tests,
        "matched": matched,
        "fingerprint": fingerprint_of(failures, category, tests, matched, tail, reason),
    }


def escalation_key(why: str) -> str:
    """Stable deduplication key for `oneshot_escalate`: prefer structured fingerprint or failing targets."""
    raw = str(why or "")
    if "200 으로 답하지 않았다" in raw and STARTUP_OBSERVATIONS in raw:
        raw = raw.rpartition(STARTUP_OBSERVATIONS)[0]
    if found := FINGERPRINT_LINE.search(raw):
        return found.group(1).strip()[:300]
    if any(tok in raw for tok in ("게이트 실패", "target failed", "targets failed", "FAILED ", "error[E")):
        tests = _failed_tests([], raw, "")
        err = _error_lines(raw)
        first = DIGITS.sub("#", err[0])[:160] if err else ""
        if tests or first:
            return f"gate|{'|'.join(tests)}|{first}"[:300]
    return DIGITS.sub("#", " ".join(raw.split()))[:300]


def format_for_worker(verdict: dict) -> str:
    """Prepend structured masked failure details before the bounded stdout tail for worker/research turns."""
    details = verdict.get("failure_details") or []
    analysis = verdict.get("failure_analysis") or {}
    tail = str(verdict.get("tail") or "").strip()
    if not details and not analysis:
        return tail
    lines = []
    if analysis:
        tests = ", ".join(analysis.get("failed_tests") or []) or "대상 미확인"
        lines.append(f"[실패 요약] {analysis.get('summary') or '실패'} — {tests}")
        if fp := analysis.get("fingerprint"):
            lines.append(f"[실패 지문] {fp}")
    for f in details[:MAX_FAILURES]:
        loc = "::".join(p for p in (f.get("file"), f.get("classname"), f.get("name")) if p)
        msg = f.get("message") or ""
        lines.append(f"- {loc} ({f.get('kind', 'failure')}): {msg}")
        if detail := f.get("detail"):
            if detail != msg:
                lines.append("  " + detail.replace("\n", "\n  "))
    if tail:
        lines.append("\n[출력 발췌]\n" + tail)
    return "\n".join(lines).strip()


def format_for_owner(analysis: dict, *, title: str, guidance: str) -> str:
    """Plain-Korean owner-facing summary keeping internal jargon out of the headline."""
    tests = ", ".join(analysis.get("failed_tests") or []) or "확인된 테스트 이름 없음"
    matched = analysis.get("matched") or "상세 오류 문구를 찾지 못했습니다."
    return (
        f"{title}\n\n"
        f"- 실패 분류: {analysis.get('summary') or '확인 필요'}\n"
        f"- 실패한 테스트: {tests}\n"
        f"- 확인된 원인(비밀값 가림): {matched}\n\n"
        f"다음 할 일: {guidance}"
    )


def format_unreproducible_stop(prev: dict) -> str:
    """Plain-Korean stop message when a worker ended without any commit after a gate failure."""
    tests = ", ".join(prev.get("failed_tests") or []) or "확인된 테스트 이름 없음"
    matched = prev.get("matched") or "상세 오류 문구 없음"
    return (
        "작업 AI가 코드를 한 줄도 고치지 않고 돌아와 같은 검사를 다시 돌리지 않고 멈췄습니다.\n\n"
        f"- 이전에 실패한 항목: {tests}\n"
        f"- 당시 오류 요약(비밀값 가림): {matched}\n"
        "- 사유: 작업 공간에서 직접 재현하지 못했거나(예: 서버 전용 API 키 필요), 원인을 확정하지 못해 수정이 없었습니다.\n\n"
        "다음 할 일: 위 오류 원인과 API 키·외부 서비스 상태를 확인한 뒤 `[재개]`를 눌러 주세요."
    )


def extract_candidates(text: str) -> list[str]:
    """Pull up to `SAFETY_MAX_ROUNDS` concise mitigation candidates from research output."""
    found = []
    for line in str(text or "").splitlines():
        m = BULLET_LINE.match(line)
        if not m:
            continue
        item = " ".join(m.group(1).replace("**", "").split())
        if 8 <= len(item) <= 180 and item not in found:
            found.append(item)
        if len(found) >= SAFETY_MAX_ROUNDS:
            break
    return found or list(DEFAULT_SAFETY_CANDIDATES)


def format_safety_prompt(mitigation: dict) -> str:
    """Build the next safety-filter mitigation turn prompt for the builder agent."""
    candidates = mitigation.get("candidates") or DEFAULT_SAFETY_CANDIDATES
    tried = mitigation.get("tried") or []
    round_no = len(tried) + 1
    picked = candidates[min(round_no - 1, len(candidates) - 1)]
    combine = " (Combine the most promising candidates if helpful.)" if round_no >= SAFETY_MAX_ROUNDS else ""
    lines = [
        f"The server gate hit an LLM safety-filter false positive (round {round_no} of {SAFETY_MAX_ROUNDS}).",
        "Try legitimate false-positive mitigation only — never disable required product assertions or bypass real safety policies.",
        "",
        "Candidates:",
        *[f"{i}. {c}" for i, c in enumerate(candidates, 1)],
    ]
    if tried:
        lines.extend(["", "Already tried:"])
        for row in tried:
            lines.append(f"- Round {row['round']} ({row['approach']}): {row['outcome']} — {row['observed']}")
    lines.extend([
        "",
        f"Apply candidate #{min(round_no, len(candidates))}: {picked}{combine}",
        "Commit the change cleanly and summarize the exact approach on the first line of your reply.",
    ])
    return "\n".join(lines)


def format_safety_report(mitigation: dict) -> str:
    """Plain-Korean owner report with a clean Markdown table after exhausting safety mitigation rounds."""
    tried = mitigation.get("tried") or []
    rows = [
        f"| {row.get('round', i)} | {str(row.get('approach') or '-').replace('|', '/')} | "
        f"{row.get('outcome') or '검열 차단'} | {str(row.get('observed') or '-').replace('|', '/')[:120]} |"
        for i, row in enumerate(tried, 1)
    ]
    table = "\n".join([
        "| 회차 | 시도한 방법 | 결과 | 관찰된 반응 |",
        "| --- | --- | --- | --- |",
        *rows,
    ])
    tests = ", ".join(mitigation.get("failed_tests") or []) or "해당 테스트"
    return (
        f"LLM 안전 필터(과도한 검열 차단)를 해결하려고 {len(tried)}번까지 사례 기반 완화 방법을 시도했지만 "
        f"`{tests}`에서 계속 차단되어 멈췄습니다.\n\n"
        f"{table}\n\n"
        "다음 선택지:\n"
        "- 문제가 되는 입력 문구·테스트 예시를 직접 확인해 더 중립적인 표현으로 바꾸고 `[재개]`\n"
        "- 다른 모델·제공자로 전환해 `[재개]`\n"
        "- 외부 모델의 실제 정책 제한인지 확인 후 설계나 평가 기준을 조정"
    )
