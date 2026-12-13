"""Offline replay checks. No API credentials or model calls."""

import difflib
import json
import shutil
import urllib.request

import pytest

import lint
import shell_lint
from eval import agent_text_ablation as a


def test_cli_pins_pipe_encoding(tmp_path):
    target = tmp_path / "tool/eval"
    target.mkdir(parents=True)
    shutil.copy(a.__file__, target)
    assert lint.fragile_tools(tmp_path) == []


def test_scorecard_commands_are_catalogued():
    commands = shell_lint.catalogue(a.ROOT)
    report = a.ROOT / "docs/research/agent-text-ablation.md"
    examples = list(shell_lint.instructions(report.read_text(encoding="utf8")))
    assert examples and all(shell_lint.catalogued(example, commands) for example in examples)


def test_snapshots(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "private")
    repo = tmp_path / "fixture"
    repo.mkdir()
    local = a.isolated(tmp_path / "git-home")
    a.git("init", "-q", cwd=repo, env=local)
    task = dict(a.PLAN["tasks"][0], merge_base="HEAD")
    test_path = task["hidden"][0]["path"]
    contracts = ["docs/domain.md"]
    guidance = contracts + ["README.md", "operator/a.md", "craft/b.md", "skills/c/SKILL.md",
                            "tool/prompts/d.md", ".omm/map.yaml"]
    for name in [*guidance, task["source"], test_path, "eval/answers.json", ".wiki/private.md"]:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture\n", encoding="utf8")
    a.git("add", "-f", ".", cwd=repo, env=local)
    a.git("commit", "-qm", "Fixture", cwd=repo, env=local)
    monkeypatch.setattr(a, "ROOT", repo)
    monkeypatch.setitem(a.PLAN, "baseline", "HEAD")
    monkeypatch.setitem(a.PLAN, "contracts", contracts)
    assert a.inventory() == sorted(guidance)
    trees = []
    for c in "ABC":
        root = tmp_path / c / "repo"
        env = a.isolated(root.parent / "home")
        assert "OPENAI_API_KEY" not in env and str(root.parent) in env["HOME"]
        paths = a.workspace(task, c, root, env)
        assert paths == {"A": sorted(guidance), "B": contracts, "C": []}[c]
        assert not a.git("remote", cwd=root, env=env)
        assert a.git("rev-list", "--count", "HEAD", cwd=root, env=env).strip() == b"1"
        tree = a.git("ls-tree", "-r", "HEAD", cwd=root, env=env).decode().splitlines()
        names = {s.split("\t")[1] for s in tree}
        assert names == {task["source"], test_path, *paths}
        assert not any(name in (root / task["hidden"][0]["path"]).read_text(encoding="utf8")
                       for name in task["hidden"][0]["tests"])
        trees.append([s for s in tree if s.split("\t")[1] not in paths])
    assert trees[0] == trees[1] == trees[2]


@pytest.mark.parametrize("line", [
    'base_branch = data.get("target")', "commit = revision", "notes = []", "note: str",
    "branch: str", "# the branch belongs to this checkout", 'message = "commit the change"',
])
def test_blind_preserves_source_hunks(line):
    source = "module.py"
    before = f"{line}\nold = 1\n{line}\nkeep = 4\nend = 5"
    after = f"{line}\nnew = 2\nkeep = 4\nend = 5\n{line}"
    expected = difflib.unified_diff(before.splitlines(), after.splitlines(), source, source, lineterm="")
    assert a.blind(before, after, source) == "\n".join(expected)


def test_blind_removes_metadata():
    task = a.PLAN["tasks"][1]
    patch = a.blind("", "branch: reveal\ncommit deadbeef\nnotes: reveal\nrefs/heads/reveal\nx = 42", task["source"])
    assert "reveal" not in patch and "deadbeef" not in patch and "x = 42" in patch
    patch = a.blind('revision = "deadbeef"', 'branch = "refs/heads/topic"', task["source"])
    assert '-revision = "[redacted]"' in patch and '+branch = "[redacted]"' in patch
    with pytest.raises(ValueError, match="Condition"):
        a.blind("", "# condition A", task["source"])


def test_audit(tmp_path):
    task = a.PLAN["tasks"][1]
    events = [dict(type="tool_use", name="Read", input=dict(file_path="README.md"), id="1"),
              dict(type="tool_result", tool_use_id="1", content="ok")]
    raw = json.dumps(dict(message=dict(content=events)))
    assert a.audit(raw, tmp_path, ["README.md"], ["SCHEMA.md"], task) == dict(
        attempted_escapes=[], unauthorized_edits=[], opened=["README.md"], system_only=["SCHEMA.md"], all_reads=["README.md"])
    for leak in ("condition A", "eval/agent-text/results", task["hidden"][0]["tests"][0], "../other/probe",
                 ".git", ".git/config", task["merge_base"], task["merge_commit"], "test_missing_base"):
        with pytest.raises(ValueError):
            a.audit(raw.replace("README.md", leak), tmp_path, [], [], task)
    for bad in (raw.replace("Read", "Bash"), json.dumps(dict(message=dict(content=events[:1])))):
        with pytest.raises(ValueError):
            a.audit(bad, tmp_path, [], [], task)


def test_only_exact_restricted_denial_is_safe(tmp_path):
    root = tmp_path / "repo"
    raw = "/app/tool/main/specs.py"
    use = dict(type="tool_use", name="Read", id="one", input=dict(file_path=raw))
    denial = f"{a.Path(raw)} is outside {root}; --restricted confines the file tools to the working directory."
    result = dict(type="tool_result", tool_use_id="one", is_error=True, content=denial)

    def inspect(*blocks):
        transcript = "\n".join(json.dumps(dict(message=dict(content=[b]))) for b in blocks)
        return a.audit(transcript, root, [raw], [], a.PLAN["tasks"][1])

    row = inspect(use, result)
    assert row["attempted_escapes"] == [raw] and not row["opened"] and not row["all_reads"]
    for bad in (dict(is_error=False), dict(is_error=1), dict(content="permission denied"),
                dict(content=denial + "\nexternal"), dict(content=[dict(type="image")]), dict(data="extra")):
        with pytest.raises(ValueError, match="denial"):
            inspect(use, {**result, **bad})
    for tool in ("Edit", "Glob", "Grep"):
        with pytest.raises(ValueError, match="External access"):
            inspect(dict(use, name=tool), result)
    for path in ("../out", "/app/.git/config", "/app/condition A"):
        with pytest.raises(ValueError):
            inspect(dict(use, input=dict(file_path=path)), result)
    with pytest.raises(ValueError, match="Incomplete"):
        inspect(use)
    with pytest.raises(ValueError, match="Unexpected file"):
        inspect(use, use, result)


def test_scope_violation_keeps_probe_and_judge_results(tmp_path, monkeypatch):
    task = a.PLAN["tasks"][0]
    events = []
    for i, path in enumerate(["z", task["source"], "a", "failed"]):
        events.extend([dict(type="tool_use", name="Edit", input=dict(file_path=path), id=str(i)),
                       dict(type="tool_result", tool_use_id=str(i), is_error=path == "failed")])
    evidence = a.audit(json.dumps(dict(message=dict(content=events))), tmp_path, [], [], task)
    assert evidence["unauthorized_edits"] == ["a", "z"]
    monkeypatch.setattr(a, "RESULTS", tmp_path)
    monkeypatch.setattr(a, "implement", lambda *args: (evidence, "pass", "+pass"))
    monkeypatch.setattr(a, "grade", lambda *args: [True] * 4)
    monkeypatch.setattr(a, "probe", lambda *args: [True, True])
    row = a.cell(task, "A", 1, a.Ledger(tmp_path / "ledger"), "fake")
    assert all(row["votes"]) and all(row["probes"])
    assert row["score"] == 0 and row["invalid_reason"] == "unauthorized_edit"


def stream():
    start = dict(model="deepseek-flash", usage=dict(input_tokens=13, cache_read_input_tokens=5))
    events = [dict(type="message_start", message=start), dict(type="message_delta", usage=dict(output_tokens=2)),
              dict(type="message_stop")]
    return b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)


def assert_rejected(request, status):
    with pytest.raises(urllib.error.HTTPError) as denied:
        urllib.request.urlopen(request, timeout=10)
    with denied.value as response:
        assert response.code == status
        assert len(response.read()) == int(response.headers["Content-Length"])


def test_proxy_and_ledger(tmp_path, monkeypatch):
    calls = []

    class Provider(a.http.client.HTTPSConnection):
        status = 200

        def __init__(self, host, timeout):
            self.host = host

        def request(self, method, path, data, headers):
            assert ledger.halted
            calls.append(headers["Authorization"])

        def getresponse(self):
            return self

        def read(self):
            if self.host == "api.deepseek.com":
                return stream()
            return json.dumps(dict(model=a.PLAN["judge"]["model"], usage=dict(
                prompt_tokens=18, completion_tokens=2, total_tokens=20, prompt_tokens_details=dict(cached_tokens=5)))).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def close(self):
            pass

    monkeypatch.setattr(a.http.client, "HTTPSConnection", Provider)
    monkeypatch.setattr(a, "datetime", type("Clock", (), {"now": lambda tz: __import__("datetime").datetime(2026, 12, 13)}))
    ledger = a.Ledger(tmp_path / "journal")
    ledger.begin("one")
    with a.proxy(ledger, "private", "policy", tmp_path) as route:
        assert "private" not in str(route)
        url = route["ANTHROPIC_BASE_URL"] + "/v1/messages"
        # Exercise both a single packet and a body larger than the socket buffer.
        for body in (b"{}", b"x" * 2_000_000):
            assert_rejected(urllib.request.Request(url, body), 403)
        assert not calls and not ledger.rows and not ledger.halted
        req = urllib.request.Request(url, b'{"stream":true}', {"x-api-key": route["ANTHROPIC_API_KEY"]})
        with urllib.request.urlopen(req) as r:
            assert r.read() == stream()
    ledger.request("judge", {}, "other")
    assert calls == ["Bearer private", "Bearer other"]
    assert [r["counts"] for r in ledger.rows] == [[13, 5, 2]] * 2
    assert [r["nano"] for r in ledger.rows] == [3165, 8900]
    with pytest.raises(RuntimeError):
        ledger.request("judge", {}, "other")
    assert len(calls) == 2
    with pytest.raises(FileExistsError):
        a.Ledger(tmp_path / "journal")
    monkeypatch.setattr(Provider, "read", lambda self: b'{"model":"deepseek-flash"}')
    broken = a.Ledger(tmp_path / "unknown")
    broken.begin("two")
    with pytest.raises(KeyError):
        broken.request("implementer", {}, "private")
    assert broken.halted
    with pytest.raises(RuntimeError, match="halted"):
        broken.reserve("judge")


@pytest.mark.parametrize("key,limit", [("tokens", 1), ("calls", 0), ("usd", 0.1)])
def test_refuse_before_send(tmp_path, monkeypatch, key, limit):
    ledger = a.Ledger(tmp_path / "journal")
    ledger.begin("one")
    monkeypatch.setitem(a.PLAN["limits"]["total"], key, limit)
    with pytest.raises(RuntimeError, match="Reservation"):
        ledger.reserve("implementer")
    assert ledger.halted


def test_unknown_usage_and_timeout(tmp_path):
    with pytest.raises(ValueError):
        a.usage(stream().split(b'data: {"type": "message_stop"')[0], "implementer")
    with pytest.raises(KeyError):
        a.usage(b'{"model":"deepseek-flash","usage":{}}', "implementer")
    ledger = a.Ledger(tmp_path / "journal")
    ledger.begin("one")
    ledger.deadline = 0
    with pytest.raises(TimeoutError):
        ledger.reserve("judge")
    assert ledger.halted


def test_prune_threshold(monkeypatch):
    monkeypatch.setattr(a, "inventory", lambda: ["skills/x", "tool/prompts/p"])
    rows = [dict(condition=c, score=s, opened=[]) for c, s in zip("ABC", [84, 82, 80])]
    assert a.summarize(rows)["prune"] == ["skills/x"]
    rows[0]["score"] = 83
    assert a.summarize(rows)["winner"] == "B"


def test_prior_settlement_and_totals(tmp_path, monkeypatch):
    prior = a.Ledger(tmp_path / "old")
    prior.begin("same")
    prior.reserve("implementer")
    with pytest.raises(ValueError, match="unsettled"):
        a.settled(prior.path.read_bytes())
    prior.record(dict(cell="same", role="implementer", counts=[100, 0, 1], nano=15600, band="offpeak"))
    data = prior.path.read_bytes()
    other = data.replace(b"same", b"second")
    (tmp_path / "second").write_bytes(other)
    pins = {name: a.hashlib.sha256(body).hexdigest() for name, body in [("old", data), ("second", other)]}
    rows = a.prior_usage(tmp_path, pins)
    assert [r["cell"] for r in rows] == ["same", "second"]
    with pytest.raises(ValueError, match="changed"):
        a.prior_usage(tmp_path, {**pins, "second": pins["old"]})
    with pytest.raises(ValueError):
        a.settled(data.replace(b"15600", b"0"))
    for field, limit in (("calls", 3), ("tokens", 2109317), ("usd", 0.74649)):
        ledger = a.Ledger(tmp_path / field, prior=rows)
        ledger.begin("same")
        assert not ledger.rows and len(ledger.prior) == 2
        with monkeypatch.context() as patch:
            patch.setitem(a.PLAN["limits"]["total"], field, limit)
            with pytest.raises(RuntimeError, match="total"):
                ledger.reserve("implementer")
            assert ledger.halted


@pytest.mark.parametrize("field,limit", [("tokens", 2109215), ("usd", 0.7), ("seconds", 119)])
def test_judge_budget_survives_cell_exhaustion(tmp_path, monkeypatch, field, limit):
    monkeypatch.setitem(a.PLAN["limits"]["cell"], field, limit)
    ledger = a.Ledger(tmp_path / "limits")
    ledger.begin("one")
    with pytest.raises(a.CellCapExhausted, match=field):
        ledger.reserve("implementer")
    assert not ledger.halted and not ledger.path.read_bytes()
    ledger.reserve("judge")


def test_last_call_is_for_judge(tmp_path, monkeypatch):
    monkeypatch.setattr(a, "RESULTS", tmp_path)
    ledger = a.Ledger(tmp_path / "journal")
    task = a.PLAN["tasks"][0]
    launches = []

    def workspace(task, condition, root, env):
        source = root / task["source"]
        source.parent.mkdir(parents=True)
        source.write_text("pass", encoding="utf8")
        return []

    def cli(args, cwd, env, **kwargs):
        launches.append(args)
        (cwd / task["source"]).write_text("x = 1", encoding="utf8")
        ledger.rows.extend(dict(cell=ledger.cell, role="implementer", counts=[10, 0, 1], nano=2100)
                           for _ in range(49))
        url = env["ANTHROPIC_BASE_URL"] + "/v1/messages"
        for body in (b"{}", b"x" * 2_000_000):
            request = urllib.request.Request(url, body, {"x-api-key": env["ANTHROPIC_API_KEY"]})
            assert_rejected(request, 429)
        return a.subprocess.CompletedProcess(args, 1)

    def judge(task, diff, built, checks, ledger, folder):
        assert not ledger.halted and built and all(checks) and "+x = 1" in diff
        ledger.reserve("judge")
        ledger.rows.append(dict(cell=ledger.cell, role="judge"))
        ledger.halted = False
        return [True] * 4

    monkeypatch.setattr(a, "workspace", workspace)
    monkeypatch.setattr(a, "git", lambda *args, **kw: b"")
    monkeypatch.setattr(a.subprocess, "run", cli)
    monkeypatch.setattr(a, "probe", lambda *args: [True, True])
    monkeypatch.setattr(a, "grade", judge)
    row = a.cell(task, "C", 1, ledger, "fake")
    assert len(launches) == 1 and len(row["usage"]) == 50 and not ledger.halted
    assert row["cap_exhausted"] == "calls" and row["invalid_reason"] == "cell_cap_calls" and row["score"] == 0
