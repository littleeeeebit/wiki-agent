"""One final verification owner: hosted CI when available, otherwise bounded local work."""

import argparse
from base64 import b64encode
from contextlib import ExitStack, contextmanager
from email.utils import parsedate_to_datetime
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import random
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import tomllib
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies, proxy_bypass

if __package__ == "tool":  # Root conftest imports tool.verify before tool is on the path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import debt  # noqa: E402
import external_apps  # noqa: E402
import gate_resources  # noqa: E402
from common.file_lock import Pending, locked  # noqa: E402
from common import errorlog, indexes  # noqa: E402
from main import repo_tools  # noqa: E402
import wiki  # noqa: E402


POLICY = "verification.toml"
# Untracked files the app itself writes into a checkout, never the task's work: the start hook's records
# (`tool/sync.py`) and a cleared conversation's memory pair (`main/memory.py`). Left out, a memory written
# beside a refactor turn read as its uncommitted tests (ai-coding-wiki `preserve-repository-boundaries`).
HARVESTED = indexes.HARVESTED
# Only a ceiling: a stuck local run is cut when its output stops growing (`runtime.IDLE_SECONDS`).
FINAL_SECONDS = 2 * 60 * 60
CI_TRANSPORT_GRACE_SECONDS = 15 * 60
CI_DISPATCH_CONFIRM_SECONDS = 180


class TransientPending(Pending):
    """Hosted work can be checked again without a new user decision."""


class ProofMismatch(Pending):
    """A saved final verification proof no longer matches the current commit, base, or environment."""


class Failure(RuntimeError):
    """A completed check failed; preserve it and return it to the implementation owner."""

    def __init__(self, reason, tail="", verification=None):
        super().__init__(reason)
        self.tail = tail
        self.verification = verification


def policy(repo, *, project=None):
    path = Path(repo) / POLICY
    if not path.is_file():
        return None
    value = tomllib.loads(path.read_text(encoding="utf-8")).get("verification")
    if not isinstance(value, dict) or set(value) - {"mode", "workflow", "round", "local"}:
        raise ValueError("verification.toml의 verification 설정이 올바르지 않습니다")
    value = {"mode": "auto", "workflow": "", **value}
    if not all(isinstance(value.get(k), str) and value[k].strip() for k in ("round", "local")) \
            or not isinstance(value["mode"], str) or value["mode"] not in {"auto", "local"} \
            or not isinstance(value["workflow"], str) \
            or value["workflow"] and not re.fullmatch(r"[\w-]+\.ya?ml", value["workflow"]):
        raise ValueError("verification.toml의 verification 설정이 올바르지 않습니다")
    override = Path(project or repo) / ".wiki" / POLICY
    if override.is_file():
        local = tomllib.loads(override.read_text(encoding="utf-8")).get("verification")
        if not isinstance(local, dict) or set(local) != {"mode"} or not isinstance(local["mode"], str) \
                or local["mode"] not in {"auto", "local"}:
            raise ValueError(".wiki/verification.toml에는 verification.mode만 지정하세요")
        value = {**value, **local}
    return value


def hosted():
    return os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"


def local_full_run(config):
    if hosted() or os.environ.get("WIKI_FINAL_RUN") == "1" or config.option.collectonly \
            or config.option.keyword or config.option.markexpr or config.getoption("lf", False):
        return False
    root = Path(__file__).resolve().parent.parent
    return any(Path(arg.split("::", 1)[0]).resolve() in (root, root / "tool", root / "laya") for arg in config.args)


def command(repo, base, local, *, local_only=False):
    from common import shell

    args = [sys.executable, str(Path(__file__).resolve()), "final", "--base", base,
            "--project", str(repo), "--local-command", local]
    if local_only:
        args.append("--local-only")
    return shell.command_line(args)


def environment_digest(repo, path, cmd, locks, adapter=None):
    def sha(file):
        try:
            return hashlib.sha256(file.read_bytes()).hexdigest()
        except OSError:
            return ""

    found = {f.relative_to(path).as_posix(): sha(f) for pattern in (*locks, POLICY, ".github/workflows/*.yml")
             for f in sorted(path.glob(pattern))}
    found["local_verification_policy"] = sha(repo / ".wiki" / POLICY)
    shown = {"cmd": cmd, "python": (sys.version, sys.executable),
             "adapter": sha(adapter or repo / ".wiki/adapter.toml"), "files": found}
    return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()


def cached_round(spec, chosen, current, clean):
    last = (spec.get("validation") or {}).get("round") or {}
    head = current.stdout.strip()
    if last.get("ok") and (last.get("head"), last.get("base_oid"), last.get("commands")) == (
        head, chosen["base_oid"], chosen["commands"]
    ) and last.get("environment_digest") == chosen.get("environment_digest") \
            and not current.returncode and head and not clean.returncode and not clean.stdout.strip():
        return {**(spec.get("gate") or {}), "head": head, "ok": True, "cmd": " && ".join(chosen["commands"]),
                "reason": "", "selection": chosen["selection"], "tail": "같은 커밋의 검사 결과 재사용"}
    return None


def run(args, repo):
    remote = args[1] in ("fetch", "ls-remote")
    env = None
    if args[:3] == ["gh", "auth", "token"]:
        # Ask the credential store even when the inherited token expired.
        env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    for attempt in range(3):
        try:
            done = subprocess.run(args, cwd=repo, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=120 if remote else 60, env=env)
        except subprocess.TimeoutExpired:
            if not remote or attempt == 2:
                raise
        else:
            if not done.returncode:
                return done.stdout.strip()
            error = (done.stderr or done.stdout).strip() or f"{args[0]} exited {done.returncode}"
            if not remote or not transport(error):
                raise RuntimeError(error)
            if attempt == 2:
                raise Transient(error)
        time.sleep(2 ** attempt)


def identity(repo, base):
    head = run(["git", "rev-parse", "HEAD"], repo)
    # v2: `run` strips the leading space of a v1 row. The start hook's rebuilt indexes and harvested
    # records are not changes; untracked files one by one, so a folded folder hides nothing beside them.
    # Neither `lint.py` nor `repo_lint.py` reads untracked harvested records, so their bytes stay out of
    # the verification signature (and keep the 3-tuple return shape for callers and tests).
    rows = run(["git", "status", "--porcelain=v2", "--untracked-files=all", "-z"], repo).split("\0")
    records = sorted(r[2:] for r in rows if r.startswith("? ") and r[2:].startswith(HARVESTED))
    if any(r and r[2:] not in records and not indexes.hook_row(repo, r) for r in rows):
        raise RuntimeError("커밋하지 않은 변경이 있어 최종 검증 결과를 사용할 수 없습니다")
    run(["git", "fetch", "--quiet", "origin", f"+refs/heads/{base}:refs/remotes/origin/{base}"], repo)
    return head, run(["git", "merge-base", "HEAD", f"origin/{base}"], repo), ""


def triggers(path):
    """The events a workflow file names, or None when it cannot be read. GitHub refuses a dispatch to a workflow
    without `workflow_dispatch` (video-translate-overlay-2 #24: HTTP 422). BaseLoader keeps `on` a string key,
    where YAML 1.1 would read it as True."""
    import yaml

    try:
        events = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader).get("on")
    except (OSError, yaml.YAMLError, AttributeError):
        return None
    names = [events] if isinstance(events, str) else list(events or ())
    return set(names) if all(isinstance(name, str) for name in names) else None


def dispatchable(path):
    return "workflow_dispatch" in (triggers(path) or ())


def backend(repo, cfg, *, halt=None, deadline=None):
    """Discover once before work starts. Private or unconfigured repositories never dispatch CI."""
    if cfg is None or cfg["mode"] == "local" or not cfg.get("workflow"):
        return "local"
    try:
        info = discover(repo, "repo", "view", "--json", "visibility,nameWithOwner", halt=halt, deadline=deadline)
    except FileNotFoundError:
        return "local"
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        if not isinstance(exc, TRANSIENT) and re.search(
                r"not a git repository|none of the git remotes|no git remotes|could not resolve to a repository|HTTP 404\b",
                str(exc), re.I):
            return "local"
        error = TransientPending if isinstance(exc, TRANSIENT) else Pending
        raise error(f"CI 저장소 조회 실패 — {exc}") from exc
    if not isinstance(info, dict) or info.get("visibility") not in ("PUBLIC", "PRIVATE", "INTERNAL"):
        raise Pending("CI 저장소 응답의 형식이 올바르지 않습니다")
    if info["visibility"] != "PUBLIC":
        return "local"
    try:
        workflow = discover(repo, "api", f"repos/{info['nameWithOwner']}/actions/workflows/{cfg['workflow']}",
                            halt=halt, deadline=deadline)
        if not isinstance(workflow, dict) or not isinstance(workflow.get("state"), str):
            raise Pending("CI 설정 응답의 형식이 올바르지 않습니다")
        if workflow["state"] != "active":
            return "local"
        if type(workflow.get("id")) is not int or not isinstance(workflow.get("path"), str):
            raise Pending("CI 워크플로 ID가 없습니다")
        cfg.update(owner=info["nameWithOwner"], workflow_id=workflow["id"])
        return "ci" if dispatchable(Path(repo) / str(workflow.get("path") or "")) else "local"
    except TRANSIENT as exc:
        raise TransientPending(f"CI 설정 조회가 중단됐습니다. 로컬 전체 검사는 시작하지 않습니다 — {exc}") from exc
    except RuntimeError as exc:
        if re.search(r"\bHTTP 404\b", str(exc)):
            return "local"
        raise Pending(f"공개 저장소의 CI 설정을 확인하지 못했습니다. 로컬 전체 검사는 시작하지 않습니다 — {exc}") from exc
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        raise Pending("CI 설정 조회가 중단됐습니다. 로컬 전체 검사는 시작하지 않습니다") from exc


class Refused(RuntimeError):
    """A definitive client error, so a dispatch receipt can be retired."""


class Transient(RuntimeError):
    def __init__(self, message, delay=0):
        super().__init__(message)
        self.delay = delay


TRANSIENT = (Transient, TimeoutError, ConnectionError, socket.gaierror, subprocess.TimeoutExpired)


def discover(repo, *args, halt=None, deadline=None):
    return json.loads(read_ci(lambda: gh_read(repo, *args), False,
                              time.monotonic() + 180 if deadline is None else deadline, halt or threading.Event()))


def transport(error):
    return isinstance(error, TRANSIENT) or bool(re.search(
        r"proxyconnect|timed? ?out|deadline exceeded|connection|failed to connect|could not resolve (host|proxy)|"
        r"no such host|network (is unreachable|unavailable)|temporary failure|unexpected EOF|TLS handshake|"
        r"(?:HTTP(?:/\S+)? |returned error: )(?:429|5\d\d)\b", str(error), re.I))


def gh_read(repo, *args):
    try:
        return run(["gh", *args], repo)
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        if transport(exc):
            raise Transient(str(exc)) from exc
        raise


def retry_delay(headers):
    try:
        value = (headers.get("Retry-After") or "").strip()
        if not value:
            delay = float(headers.get("X-RateLimit-Reset", 0)) - time.time()
        elif re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value):
            delay = float(value)
        else:
            delay = parsedate_to_datetime(value).timestamp() - time.time()
        return max(0.0, delay) if math.isfinite(delay) else 0.0
    except (ValueError, TypeError, OverflowError, OSError):
        return 0.0


def repository(repo):
    try:
        remote = run(["git", "remote", "get-url", "origin"], repo)
    except RuntimeError:
        remote = ""
    found = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://(?:git@)?github\.com(?::22)?/)"
                         r"([\w.-]+/[\w.-]+?)(?:\.git)?/?", remote, re.I)
    if found:
        return found[1]
    return json.loads(gh_read(repo, "repo", "view", "--json", "nameWithOwner"))["nameWithOwner"]


def connection():
    host = "api.github.com"
    proxies = getproxies()
    proxy = None if proxy_bypass(host) else proxies.get("https") or proxies.get("all") or proxies.get("http")
    context = ssl.create_default_context()
    if not proxy:
        return http.client.HTTPSConnection(host, timeout=60, context=context)
    address = urlsplit(proxy if "://" in proxy else "http://" + proxy)
    if address.scheme != "http" or not address.hostname:
        raise Pending("GitHub CI 연결에는 HTTP CONNECT 프록시만 지원합니다")
    headers = {}
    if address.username is not None:
        auth = f"{unquote(address.username)}:{unquote(address.password or '')}"
        headers["Proxy-Authorization"] = "Basic " + b64encode(auth.encode()).decode("ascii")
    client = http.client.HTTPSConnection(address.hostname, address.port or 80, timeout=60, context=context)
    client.set_tunnel(host, 443, headers=headers)
    return client


class Actions:
    def __init__(self, repo, cfg):
        self.repo = repo
        self.cfg = cfg
        self.token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
        self.cached = {}
        self.bases = {}
        self.client = None

    def close(self):
        if self.client:
            self.client.close()
            self.client = None

    def exchange(self, url, headers, body):
        # A stale keep-alive socket can be replaced immediately for reads only.
        for attempt in range(2):
            reused = self.client is not None
            if not reused:
                self.client = connection()
            try:
                self.client.request("GET" if body is None else "POST", url, body=body, headers=headers)
                response = self.client.getresponse()
                return response, response.read()
            except (http.client.HTTPException, OSError) as exc:
                self.close()
                if reused and body is None and not attempt and isinstance(exc, http.client.BadStatusLine):
                    continue
                raise Transient(str(exc)) from exc

    def request(self, path, payload=None):
        if "owner" not in self.cfg:
            self.cfg["owner"] = repository(self.repo)
        url = f"/repos/{self.cfg['owner']}/actions/{path}"
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "wiki-agent"}
        body = None
        if payload is None and path in self.cached:
            headers["If-None-Match"] = self.cached[path][0]
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        for attempt in range(2):
            if not self.token:
                self.token = gh_read(self.repo, "auth", "token")
            headers["Authorization"] = f"Bearer {self.token}"
            response, data = self.exchange(url, headers, body)
            status = response.status
            if status != 401 or attempt:
                break
            try:
                refreshed = gh_read(self.repo, "auth", "token")
            except (OSError, RuntimeError, subprocess.SubprocessError):
                break
            if not refreshed or refreshed == self.token:
                break
            self.token = refreshed
        if status == 304 and payload is None and path in self.cached:
            return self.cached[path][1]
        if payload is not None and 400 <= status < 500:
            raise Refused(f"HTTP {status}")
        if status == 429 or status == 403 and ("Retry-After" in response.headers or
                response.headers.get("X-RateLimit-Remaining") == "0"):
            raise Transient(f"HTTP {status}", retry_delay(response.headers))
        if status in (500, 502, 503, 504):
            raise Transient(f"HTTP {status}")
        if 400 <= status < 500:
            raise Refused(f"HTTP {status}")
        if not 200 <= status < 300:
            raise RuntimeError(f"HTTP {status}")
        if payload is not None:
            return
        value = json.loads(data)
        if not isinstance(value, dict):
            raise Pending("CI 응답의 형식이 올바르지 않습니다")
        if "etag" in response.headers:
            self.cached[path] = response.headers["etag"], value
        else:
            self.cached.pop(path, None)
        return value

    def workflow(self):
        return f"workflows/{self.cfg.get('workflow_id', self.cfg['workflow'])}"


def latest(repo, api, head, base_oid):
    result = api.request(f"{api.workflow()}/runs?head_sha={head}&per_page=100&exclude_pull_requests=true")
    rows = result.get("workflow_runs")
    fields = {"id", "head_sha", "display_title", "status", "conclusion", "html_url", "run_attempt"}
    if not isinstance(rows, list) or any(not isinstance(r, dict) or not fields <= r.keys()
            or type(r["id"]) is not int or type(r["run_attempt"]) is not int
            or r["id"] <= 0 or r["run_attempt"] <= 0
            or not all(isinstance(r[k], str) for k in ("display_title", "head_sha", "status", "html_url"))
            for r in rows):
        raise Pending("CI 실행 목록 응답의 형식이 올바르지 않습니다")
    matches = []
    for row in rows:
        title = re.fullmatch(rf"Final {re.escape(head)} ([0-9a-f]{{40}})", row["display_title"])
        if row["head_sha"] != head or not title:
            continue
        declared = title[1]
        # First-install runs name the base tip. Resolve each distinct tip only once per session.
        if declared != base_oid and declared not in api.bases:
            try:
                api.bases[declared] = run(["git", "merge-base", head, declared], repo)
            except RuntimeError:
                api.bases[declared] = None
        if declared == base_oid or api.bases[declared] == base_oid:
            matches.append({"databaseId": row["id"], "headSha": head, "displayTitle": row["display_title"],
                            "status": row["status"], "conclusion": row["conclusion"], "url": row["html_url"],
                            "attempt": row["run_attempt"]})
    return max(matches, key=lambda r: r["databaseId"], default=None)


def saved(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def attested(api, cfg, row, head, base_oid):
    path = f"runs/{row['databaseId']}"
    view = api.request(path)
    jobs = []
    page = 1
    while True:
        batch = api.request(f"{path}/jobs?per_page=100&page={page}")
        items = batch.get("jobs")
        total = batch.get("total_count")
        if not isinstance(items, list) or type(total) is not int or total < 0:
            raise Pending("CI 검사 응답의 형식이 올바르지 않습니다")
        jobs.extend(items)
        if len(jobs) >= total or len(items) != 100:
            break
        page += 1
    if (view.get("id"), view.get("head_sha"), view.get("run_attempt"), view.get("status"), view.get("conclusion")) != (
        row["databaseId"], head, row["attempt"], "completed", "success"
    ) or type(view.get("run_attempt")) is not int or len(jobs) != total or not jobs or any(
            not isinstance(j, dict) or j.get("conclusion") != "success" or j.get("status") != "completed"
            or j.get("run_attempt", row["attempt"]) != row["attempt"] for j in jobs):
        raise Pending("CI의 실제 검사 완료 증거가 없습니다. 건너뛴 검사나 변경된 실행은 통과로 처리하지 않습니다")
    return {"head": head, "base_oid": base_oid, "backend": "ci", "run_id": row["databaseId"],
            "attempt": row["attempt"], "url": row["url"], "workflow": cfg["workflow"]}


@contextmanager
def ci_errors():
    try:
        yield
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        if isinstance(exc, (Failure, Pending)):
            raise
        error = TransientPending if isinstance(exc, TRANSIENT) else Pending
        raise error(f"CI 통신이 중단됐습니다. 로컬로 전환하지 않습니다 — {exc}") from exc


def requested(common, head, base_oid):
    """A CI request for this head and base is on any receipt: the dispatch names neither the local
    command nor the harvested records, so a receipt that differs only in those is the same request.
    One that cannot be read may hold a request too: it stops, named, never read as no request."""
    for path in common.glob(f"wiki-verification-{head}-{base_oid}-*.json"):
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("requested"):
                return True
        except (OSError, ValueError, AttributeError) as exc:
            raise Pending(f"같은 커밋·base의 최종 검증 영수증을 읽지 못해 CI 요청 여부를 알 수 없습니다. "
                          f"영수증을 확인하거나 지운 뒤 다시 시도하세요 — {path} — {exc}") from exc
    return False


def read_ci(read, dispatch, deadline, halt):
    started = time.monotonic()
    limit = min(deadline, started + CI_TRANSPORT_GRACE_SECONDS)
    attempt = 0
    while not halt.is_set() and time.monotonic() < deadline:
        try:
            return read()
        except TRANSIENT as exc:
            attempt += 1
            remaining = limit - time.monotonic()
            if remaining <= 0 or not dispatch and attempt >= 3:
                raise
            delay = min(60, (5 if dispatch else 1) * 2 ** min(attempt - 1, 4) + random.random())
            delay = max(delay, getattr(exc, "delay", 0))
            if delay >= remaining or not dispatch and delay > 10:
                raise
            print(f"CI 통신 지연 · {exc} · {delay:.0f}초 후 다시 확인", flush=True)
            if halt.wait(delay) or time.monotonic() >= limit:
                raise
    raise TransientPending("CI 대기가 중단됐습니다")


def submit(repo, api, head, base_oid, record, receipt, halt, deadline):
    with locked(receipt.parent / f"wiki-verification-{head}-{base_oid}.lock"):
        if record.get("requested") or requested(receipt.parent, head, base_oid):
            raise Pending("CI 요청이 이미 기록돼 있습니다. GitHub에서 기존 요청을 확인하세요")
        branch = run(["git", "symbolic-ref", "--short", "HEAD"], repo)
        remote = run(["git", "ls-remote", "origin", f"refs/heads/{branch}"], repo).split()
        if not remote or remote[0] != head:
            raise RuntimeError("현재 커밋을 task 브랜치에 게시한 뒤 CI를 요청하세요")
        if halt.is_set() or time.monotonic() >= deadline:
            raise Pending("CI 요청 전에 중단됐습니다")
        record["requested"] = time.time()
        saved(receipt, record)
        try:
            api.request(f"{api.workflow()}/dispatches", {"ref": branch, "inputs": {"head": head, "base_oid": base_oid}})
        except Refused:
            receipt.unlink(missing_ok=True)
            raise


def clipped(text, limit):
    text = errorlog.redact(text)
    if len(text) <= limit:
        return text
    if limit <= 5:
        return text[:limit]
    half = max(0, (limit - 5) // 2)
    return text[:half] + "\n...\n" + text[len(text) - half:]


def job_excerpt(lines, size):
    blocks, summary, errors = [], [], []
    for line in lines:
        if re.fullmatch(r"_+ .+ _+", line):
            blocks.append([line])
        elif line.startswith(("FAILED ", "FAIL ", "ERROR ", "Windows test cost exceeds budget.")) or (
                line.startswith("Windows suite cost:") and "'over_budget': True" in line):
            summary.append(line)
        elif re.search(r'^E\s+|^File ".+", line \d+|^.+\.py:\d+:|Error:|fatal:|##\[error\]|Actual value:|미등록 명령', line) \
                and not line.startswith("##[error]Process completed with exit code"):
            (blocks[-1] if blocks else errors).append(line)
    if not blocks:
        return clipped("\n".join(summary + errors or lines[-40:]), size)
    # Keep repeated assertions with their own header and traceback, even in a noisy shard.
    details = ["\n".join(block) for block in blocks]
    if summary or errors:
        details.append("\n".join(summary + errors))
    if sum(map(len, details)) + len(details) - 1 <= size:
        return clipped("\n".join(details), size)
    share = max(0, size // len(details) - 1)
    return "\n".join(clipped(detail, share) for detail in details)[:size]


def failure_excerpt(log):
    """Share the repair turn across jobs, even when gh labels the entire job UNKNOWN STEP."""
    jobs = {}
    for line in log.splitlines():
        job, _, body = line.partition("\t")
        step, _, body = body.partition("\t")
        body = re.sub(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ", "", body)
        body = re.sub(r"(?:\x1b|\^\[)\[[0-9;]*m", "", body).strip()
        if body and not body.startswith(("##[group]", "##[endgroup]", "Post job cleanup")):
            steps, lines = jobs.setdefault(job, ({}, []))
            if step != "UNKNOWN STEP":
                steps[step] = None
            lines.append(body)
    parts = []
    for job, (steps, lines) in jobs.items():
        label = f"[{clipped(job, 100)}] {clipped(', '.join(steps), 200)}\n"
        size = max(1, 26000 // len(jobs) - len(label) - 2)
        parts.append(label + job_excerpt(lines, size))
    return "\n\n".join(parts)[:26000]


def failed_jobs(api, row):
    run_id, attempt = row["databaseId"], row["attempt"]
    try:
        log = gh_read(api.repo, "run", "view", str(run_id), "--repo", api.cfg["owner"],
                      "--attempt", str(attempt), "--log-failed")
        if excerpt := failure_excerpt(log):
            return excerpt
    except (OSError, RuntimeError, subprocess.SubprocessError):
        pass
    try:
        jobs = api.request(f"runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
        names = [job["name"] + ": " + ", ".join(s["name"] for s in job["steps"] if s["conclusion"] == "failure")
                 for job in jobs if job["conclusion"] == "failure"]
        return errorlog.redact("\n".join(names)[:4000])
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return ""


def ci_snapshot(api, row, previous, on_update):
    if not on_update and row.get("conclusion") != "failure":
        return None
    run_id, attempt = row["databaseId"], row["attempt"]
    try:
        items = api.request(f"runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
        jobs = [{"name": job["name"], "status": job["status"], "conclusion": job.get("conclusion") or ""}
                for job in items]
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        jobs = previous["jobs"] if previous and (previous["run_id"], previous["attempt"]) == (run_id, attempt) else []
    snapshot = {"backend": "ci", "run_id": run_id, "attempt": attempt, "url": row["url"],
                "workflow": api.cfg["workflow"], "status": row["status"], "conclusion": row.get("conclusion") or "",
                "jobs": jobs}
    if on_update and snapshot != previous:
        on_update(snapshot)
    return snapshot


def ci_failure(api, row, dispatch, snapshot):
    reason = f"CI {row['conclusion']} — {row['url']} — 자동 재실행하지 않습니다"
    if row["conclusion"] == "failure":
        return Failure(reason, failed_jobs(api, row) if dispatch else "", snapshot)
    return Pending(reason)


def ci_result(repo, api, head, base_oid, record, receipt, dispatch, deadline, halt, on_update=None):
    def lookup():
        return latest(repo, api, head, base_oid)

    row = read_ci(lookup, dispatch, deadline, halt)
    uncertain = None
    if row is None:
        if not dispatch:
            raise Pending("현재 커밋·base의 CI 결과가 없습니다")
        try:
            submit(repo, api, head, base_oid, record, receipt, halt, deadline)
        except TRANSIENT as exc:
            if "requested" not in record:
                raise
            uncertain = exc
            print(f"CI 요청 응답 지연 · 재전송 없이 실행 확인 · {exc}", flush=True)
    confirm_by = min(deadline, time.monotonic() + CI_DISPATCH_CONFIRM_SECONDS)
    interval = 15
    snapshot = None
    while time.monotonic() < deadline and not halt.is_set():
        if row:
            uncertain = None
            print(f"CI · {row['status']} · {row.get('conclusion') or '진행 중'} · {row['url']}", flush=True)
            snapshot = ci_snapshot(api, row, snapshot, on_update)
            if row["status"] == "completed":
                if row["conclusion"] != "success":
                    raise ci_failure(api, row, dispatch, snapshot)
                return read_ci(lambda: attested(api, api.cfg, row, head, base_oid), dispatch, deadline, halt)
        if not dispatch:
            raise TransientPending("CI가 아직 완료되지 않았습니다")
        until = confirm_by if uncertain else deadline
        remaining = until - time.monotonic()
        if remaining <= 0 or halt.wait(min(interval if row else 5, remaining)) or time.monotonic() >= until:
            break
        interval = min(30, interval + 5) if row else 15
        row = read_ci(lookup, dispatch, until, halt)
    if uncertain:
        raise uncertain
    raise TransientPending("CI 대기가 중단됐습니다. 기존 실행은 유지하며 로컬 전체 검사는 시작하지 않습니다")


def local_result(repo, command, record, receipt, dispatch, deadline, halt, judge):
    """Runs under `final`'s lock, one per repository: another repository's final run goes on beside it."""
    if record.get("status") == "passed":
        return record["proof"]
    if record.get("status"):
        error = Failure if record["status"] == "failed" else (ProofMismatch if not dispatch else Pending)
        raise error(f"기존 로컬 최종 검사: {record['status']} — {record.get('reason', '')}. 자동 재실행하지 않습니다")
    if not dispatch:
        raise ProofMismatch("현재 커밋·조건의 로컬 최종 검사 결과가 없습니다")
    if not command:
        raise ValueError("로컬 최종 검사 명령을 먼저 등록하세요")
    record.update(status="running", started_at=time.time(), command=command)
    saved(receipt, record)
    base_env = {**os.environ, "WIKI_FINAL_RUN": "1", "PYTHONUTF8": "1"}
    print(f"로컬 최종 검사 · 한 번만 실행 · {command}", flush=True)
    if judge is local_judge:
        with gate_resources.scheduled_gate(Path(repo).name, "gate.final", Path(repo), [command], halt,
                                           head=record["head"], env=base_env, override_workers=True) as (_h, prof, tuned):
            verdict = judge(repo, command, tuned, halt, max(0, deadline - time.monotonic()))
            if prof is not None:
                prof.bounded = bool(verdict.get("ok")) and not halt.is_set()
    else:
        env = {**base_env, "PYTEST_XDIST_AUTO_NUM_WORKERS": "2"}
        verdict = judge(repo, command, env, halt, max(0, deadline - time.monotonic()))
    if verdict.get("ok") and verdict.get("head") != record["head"]:
        verdict = {**verdict, "ok": False, "code": None, "reason": "검토한 커밋과 실제 검사한 커밋이 다릅니다"}
    record.update(status="passed" if verdict["ok"] else "incomplete" if verdict.get("code", 1) is None else "failed",
                  reason=verdict.get("reason", ""),
                  tail=verdict.get("tail", ""), finished_at=time.time(),
                  elapsed_seconds=verdict.get("elapsed_seconds"))
    if not verdict["ok"]:
        external_apps.record_oom_incident(repo=Path(repo).name, kind="final",
                                          workload=f"{Path(repo).name} 최종 검사", tail=record.get("tail") or "")
        saved(receipt, record)
        error = Pending if record["status"] == "incomplete" else Failure
        raise error(f"로컬 최종 검사 실패 — {record['reason']}\n{record['tail']}")
    proof = {"head": record["head"], "base_oid": record["base_oid"], "backend": "local",
             "environment_digest": record["environment_digest"], "finished_at": record["finished_at"]}
    record["proof"] = proof
    saved(receipt, record)
    return proof


def carried(repo, common, head, base_oid, signature):
    """A local pass of an ancestor that differs from `head` only in the generated wiki indexes:
    merge preparation's commit. ai-generation #60 ran its 30-minute suite again for one line of
    `.wiki/corpus.json`, and the rerun failed twice on load. Same base and signature only."""
    from common import indexes

    for path in common.glob(f"wiki-verification-*-{base_oid}-{signature}.json"):
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            proof = old.get("proof") if isinstance(old, dict) else None
            # The proof stands for its own receipt, as `final` demands of one read at that head.
            if not isinstance(proof, dict) or old.get("status") != "passed" or old.get("head") in (None, head) \
                    or (old.get("base_oid"), old.get("environment_digest"), old.get("backend")) != (base_oid, signature, "local") \
                    or (proof.get("head"), proof.get("base_oid"), proof.get("environment_digest"), proof.get("backend")) \
                    != (old["head"], base_oid, signature, "local"):
                continue
            run(["git", "merge-base", "--is-ancestor", old["head"], head], repo)
            # A submodule a config tells diff to ignore still changes what the tests read.
            names = run(["git", "diff", "--ignore-submodules=none", "--no-renames", "--name-only", "-z", old["head"], head],
                        repo).split("\0")
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            continue
        if all(name in indexes.INDEXES for name in names if name):
            return {"head": head, "base_oid": base_oid, "environment_digest": signature, "backend": "local",
                    "status": "passed", "finished_at": old.get("finished_at"),
                    "proof": {**proof, "head": head, "carried_from": old["head"]}}
    return None


def local_judge(repo, command, env, halt, timeout):
    from main import specs

    return specs.judge(repo, [command], halt, env=env, timeout=timeout, extend_on_activity=True)


def initial_record(repo, receipt, head, base_oid, signature, cfg, local_only, halt, deadline, noted):
    record = json.loads(receipt.read_text(encoding="utf-8")) if receipt.is_file() else \
        carried(repo, receipt.parent, head, base_oid, signature)
    if record is None and not receipt.is_file():
        try:
            owner = "local" if local_only else backend(repo, cfg, halt=halt, deadline=deadline)
        except Pending:
            if noted:
                noted("ci")
            raise
        record = {"head": head, "base_oid": base_oid, "environment_digest": signature,
                  "backend": owner, **{k: cfg[k] for k in ("owner", "workflow_id") if cfg and k in cfg}}
    if not isinstance(record, dict) or (record.get("head"), record.get("base_oid"), record.get("environment_digest")) != (
        head, base_oid, signature
    ) or record.get("backend") not in ("ci", "local"):
        raise Pending("저장된 최종 검증 기록의 형식·대상이 맞지 않습니다. 재실행하지 않았습니다")
    return record


def select_backend(repo, cfg, record, locks, dispatch, local_only, deadline, halt, noted):
    head, base_oid = record["head"], record["base_oid"]
    api = None
    # A request recorded for a workflow whose file names no dispatch trigger was refused by GitHub, so none
    # waits there; receipts written before `backend` read the trigger stopped at "already requested" for good.
    # Only the file read says so, never a failed lookup; the mark stays, so the same head never sends again.
    if record["backend"] == "ci":
        if noted:
            noted("ci")
        cfg.update({k: record[k] for k in ("owner", "workflow_id") if k in record})
        api = Actions(repo, cfg)
        locks.callback(api.close)
    events = triggers(Path(repo) / ".github" / "workflows" / cfg["workflow"]) if record["backend"] == "ci" else None
    if dispatch and not local_only and record.get("requested") and events is not None and "workflow_dispatch" not in events:
        with ci_errors():
            if read_ci(lambda: latest(repo, api, head, base_oid), dispatch, deadline, halt) is None:
                record = {"head": head, "base_oid": base_oid, "environment_digest": record["environment_digest"], "backend": "local",
                          "requested": record["requested"]}
    return record, api


def retry_record(receipt, record, dispatch, again, retry_reason):
    # A run cut short — over its time, stopped, or left `running` by a dead
    # server (this lock is held for a live one) — proved nothing either way;
    # a failure may have been fixed outside the code. `again` names the statuses
    # the loop's continue may run once more — a local receipt's; CI reads its run.
    unfinished = dispatch and record["backend"] == "local" and record.get("status") in again
    retry_reason = retry_reason or ("끝나지 못했거나 코드 밖을 고친 로컬 최종 검사를 계속했다" if unfinished else "")
    if retry_reason and receipt.is_file():
        if not dispatch or record["backend"] != "local" or record.get("status") not in {"failed", "running", "incomplete"}:
            raise ValueError("재시도 사유는 실패·중단된 로컬 검사에만 지정하세요. CI는 기존 실행 화면에서 처리하세요")
        # Keep the original attempt; a recorded reason is required for an intentional retry.
        history = [*record.get("history", []), {k: v for k, v in record.items() if k != "history"}]
        record = {**{k: record[k] for k in ("head", "base_oid", "environment_digest", "backend")},
                  "history": history, "retry_reason": retry_reason,
                  **({"requested": record["requested"]} if record.get("requested") else {})}
    return record


def validate_proof(repo, base, records, receipt, record, proof, dispatch, head, base_oid, signature):
    if not isinstance(proof, dict) or (proof.get("head"), proof.get("base_oid"), proof.get("backend")) != (
        head, base_oid, record["backend"]
    ) or record["backend"] == "local" and proof.get("environment_digest") != signature:
        raise Pending("저장된 통과 증거가 현재 커밋·검사 조건과 다릅니다")
    try:
        if identity(repo, base) != (head, base_oid, records):
            raise Pending("검증 대기 중 커밋·base·결정 기록이 바뀌었습니다")
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        if record["backend"] == "ci" and not isinstance(exc, Pending) and transport(exc):
            raise TransientPending(str(exc)) from exc
        if dispatch and record["backend"] == "local":
            record.update(status="incomplete", reason="검증 뒤 커밋·base를 확인하지 못했습니다")
            record.pop("proof", None)
            saved(receipt, record)
        raise


def default_command(project, repo, base):
    gate = wiki.slots_for(project.name, project).get("gate_cmd", "").strip()
    if not gate:
        return ""
    script = repo_tools.source(project, Path(repo), "debt.py")
    return f"{gate} && {debt.command(base, script)}"


def final(repo, base, *, project=None, local_command="", dispatch=True, seconds=FINAL_SECONDS, halt=None,
          judge=local_judge, retry_reason="", noted=None, local_only=False, again=(), on_update=None):
    project = Path(project or repo)
    cfg = policy(repo, project=project)
    local_command = local_command or (cfg.get("local", "") if cfg is not None else default_command(project, repo, base))
    halt = halt or threading.Event()
    deadline = time.monotonic() + seconds
    try:
        head, base_oid, records = identity(repo, base)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        if local_only or not cfg or cfg["mode"] == "local" or not cfg["workflow"] or not transport(exc):
            raise
        if noted:
            noted("ci")
        raise TransientPending(str(exc)) from exc
    common = Path(run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], repo))
    inputs = environment_digest(project, Path(repo), local_command,
                                ("requirements*.txt", "pyproject.toml", "pytest.ini", "web/package-lock.json"))
    signature = hashlib.sha256(json.dumps({"policy": cfg, "command": local_command, "local_only": local_only,
                                          "inputs": inputs, "records": records, "python": [sys.version, sys.executable]}, sort_keys=True).encode()).hexdigest()
    receipt = common / f"wiki-verification-{head}-{base_oid}-{signature}.json"
    with locked(receipt.with_suffix(".lock")), ExitStack() as locks:
        record = initial_record(repo, receipt, head, base_oid, signature, cfg, local_only, halt, deadline, noted)
        record, api = select_backend(repo, cfg, record, locks, dispatch, local_only, deadline, halt, noted)
        if record["backend"] == "local":
            locks.enter_context(locked(common / "wiki-verification.lock"))
        record = retry_record(receipt, record, dispatch, again, retry_reason)
        if halt.is_set() or time.monotonic() >= deadline:
            raise Pending("최종 검사 시작 전에 중단됐습니다")
        if noted and record["backend"] == "local":
            noted("local")
        if dispatch:
            saved(receipt, record)
        if record["backend"] == "ci":
            with ci_errors():
                proof = ci_result(repo, api, head, base_oid, record, receipt, dispatch, deadline, halt, on_update)
        else:
            proof = local_result(repo, local_command, record, receipt, dispatch, deadline, halt, judge)
        validate_proof(repo, base, records, receipt, record, proof, dispatch, head, base_oid, signature)
        return proof


def verdict(project, repo, base, command, halt, noted=None, local_only=False, retry_reason="", again=(), on_update=None):
    started = time.monotonic()
    backend_name = None

    def observe(name):
        nonlocal backend_name
        backend_name = name
        if noted:
            noted(name)

    try:
        proof = final(repo, base, project=project, local_command=command, halt=halt, noted=observe,
                      local_only=local_only, retry_reason=retry_reason, again=again, on_update=on_update)
        result = {"ok": True, "head": proof["head"], "code": 0, "reason": "", "verification": proof,
                  "tail": "VERIFY_PROOF " + json.dumps(proof)}
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        result = {"ok": False, "head": "", "code": 1, "reason": str(exc), "tail": getattr(exc, "tail", "") or str(exc),
                  "pending": not isinstance(exc, Failure), "backend": backend_name, "ci_retryable": isinstance(exc, TransientPending)}
        if isinstance(exc, Failure) and exc.verification:
            result["verification"] = exc.verification
    return {**result, "elapsed_seconds": round(time.monotonic() - started, 3)}


def _describe_mismatch(repo, base, expected, local_command, project, local_only):
    """Explain in Korean why a saved final proof no longer matches the checkout."""
    if not isinstance(expected, dict):
        return "현재 커밋·조건의 로컬 최종 검사 결과가 없습니다"
    try:
        head, base_oid, _ = identity(repo, base)
        common = Path(run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], repo))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return "현재 커밋·조건의 로컬 최종 검사 결과가 없습니다"
    if expected.get("head") != head:
        return "최종 검사 이후 커밋이 바뀌었습니다"
    if expected.get("base_oid") != base_oid:
        return "최종 검사 이후 기준 브랜치(base)가 바뀌었습니다"
    old_sig = expected.get("environment_digest")
    if old_sig:
        old_path = common / f"wiki-verification-{head}-{base_oid}-{old_sig}.json"
        if old_path.is_file():
            try:
                old_cmd = json.loads(old_path.read_text(encoding="utf-8")).get("command") or ""
            except (OSError, ValueError):
                old_cmd = ""
            if old_cmd and local_command and old_cmd != local_command:
                return "최종 검사 이후 검사 명령이 바뀌었습니다"
            return "최종 검사 이후 설정 파일(verification.toml·의존성 잠금 파일) 또는 실행 환경(Python)이 바뀌었습니다"
    return "현재 커밋·조건의 로컬 최종 검사 결과가 없습니다"


def confirm(project, repo, base, command, expected, local_only=False):
    try:
        proof = final(repo, base, project=project, local_command=command, local_only=local_only, dispatch=False)
    except ProofMismatch as exc:
        if isinstance(expected, dict) and expected.get("backend") == "local":
            detail = str(exc)
            if detail == "현재 커밋·조건의 로컬 최종 검사 결과가 없습니다":
                detail = _describe_mismatch(repo, base, expected, command, project, local_only)
            raise ProofMismatch(detail) from exc
        raise
    if proof != expected:
        detail = (_describe_mismatch(repo, base, expected, command, project, local_only)
                  if isinstance(expected, dict) and expected.get("backend") == "local"
                  else "최종 검증 뒤 실행·조건이 바뀌었습니다")
        raise ProofMismatch(detail)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["final", "status"])
    parser.add_argument("--base", default="main")
    parser.add_argument("--project", type=Path)
    parser.add_argument("--local-command", default="")
    parser.add_argument("--retry-reason", default="")
    parser.add_argument("--local-only", action="store_true", help="Keep a frozen local preservation contract on its original owner")
    args = parser.parse_args()
    try:
        proof = final(Path.cwd(), args.base, project=args.project, local_command=args.local_command,
                      dispatch=args.action == "final", retry_reason=args.retry_reason.strip(), local_only=args.local_only)
        print("VERIFY_PROOF " + json.dumps(proof, ensure_ascii=False))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"최종 검증 확인 중단 — {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
