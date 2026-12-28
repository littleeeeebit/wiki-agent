"""Only local Git objects and disposable destinations participate in restoration."""

from collections import Counter
import hashlib
import os
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

import build_desktop
import eval_inputs as inputs
from eval import model_overlay_inputs as builder
from eval import model_overlay_validation as validation


@pytest.fixture
def snapshot(tmp_path):
    def git(*args, data=None):
        return inputs.local_git(tmp_path, *args, data=data).decode().strip()

    git("init", "-q", "-b", "main")
    rows = []
    files = {"eval/guard/a.json": b'{ "a": 1 }\r\n', "eval/guard/b.json": b'{"b":2}'}
    for path, data in files.items():
        blob = git("hash-object", "-w", "--stdin", data=data)
        git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
        rows.append(f'"{path}" = {{ bytes = {len(data)}, sha256 = "{hashlib.sha256(data).hexdigest()}", '
                    f'blob = "{blob}", source = "COMMIT", group = "guard" }}')
    commit = git("-c", "user.name=Test", "-c", "user.email=test@example.org",
                 "commit-tree", git("write-tree"), "-m", "Local snapshot")
    git("update-ref", inputs.REF, commit)
    spec = f'snapshot = "{commit}"\nref = "{inputs.REF}"\n[inputs]\n' + "\n".join(rows)
    (tmp_path / "tool").mkdir()
    (tmp_path / "tool/eval-inputs.toml").write_text(spec.replace("COMMIT", commit), encoding="utf-8")
    return tmp_path, files


def test_historical_prompt_failure_names_the_published_blob(snapshot, monkeypatch):
    repo, _ = snapshot
    _, profile, _, sha = next(iter(validation.CANDIDATES.values()))
    blob = f"{validation.PUBLISHED}:tool/prompts/models/{profile}.md"
    with pytest.raises(ValueError, match=blob):
        validation.published(repo, profile, sha)
    monkeypatch.setattr(inputs, "local_git", lambda *_: b"wrong bytes")
    with pytest.raises(ValueError, match=f"{blob} computed .*expected {sha}"):
        validation.published(repo, profile, sha)


def test_batch_preflight_refuses_a_divergent_existing_input(snapshot):
    root, files = snapshot
    first, second = (root / name for name in files)
    second.parent.mkdir(parents=True)
    second.write_bytes(b"local changes")
    with pytest.raises(ValueError, match="divergent input eval/guard/b.json"):
        inputs.restore(root)
    assert not first.exists() and second.read_bytes() == b"local changes"


def test_missing_object_names_snapshot_and_path_before_any_write(snapshot):
    root, files = snapshot
    commit, entries = inputs.inventory(root)
    name = list(files)[-1]
    oid = entries[name]["blob"]
    blob = root / ".git/objects" / oid[:2] / oid[2:]
    blob.rename(root / "unavailable")
    with pytest.raises(ValueError) as exc:
        inputs.restore(root)
    assert all(detail in str(exc.value) for detail in (inputs.REF, commit, name))
    assert not (root / "eval").exists()


def test_interruption_preserves_published_bytes_and_resume_is_idempotent(snapshot, monkeypatch):
    root, files = snapshot
    link = os.link

    def interrupt(source, path):
        if path.name == "b.json":
            raise InterruptedError
        link(source, path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", interrupt)
        with pytest.raises(InterruptedError):
            inputs.restore(root)
    first, second = (root / name for name in files)
    assert first.read_bytes() == files["eval/guard/a.json"] and not second.exists()
    initial = first.stat().st_mtime_ns
    assert inputs.restore(root) == 2
    with monkeypatch.context() as patch:
        patch.setattr(os, "link", lambda *_: pytest.fail("Rewrote unchanged bytes"))
        assert inputs.restore(root) == 2
    assert first.stat().st_mtime_ns == initial
    assert {p.relative_to(root).as_posix(): p.read_bytes() for p in first.parent.iterdir()} == files


def test_runtime_inputs_and_all_pinned_files(tmp_path):
    commit, entries = inputs.inventory(inputs.ROOT)
    assert not inputs.local_git(inputs.ROOT, "ls-files", "--", "eval/*.json", "eval/model-overlays/results/")
    assert commit == "9bbe22dda897a1839ff76b1e1d561f3f3b9be4f3"
    assert Counter(name.split("/")[1] for name in entries) == {
        "jev": 53, "spec-views": 21, "model-overlays": 3, "agent-text": 1, "guard": 1}
    runtime = inputs.blobs(inputs.ROOT, "runtime")
    assert runtime.keys() == inputs.blobs(inputs.ROOT, "installer").keys() | {"eval/jev/subagent-policy.json"}
    assert len(runtime) == 7
    inputs.publish(tmp_path, inputs.blobs(inputs.ROOT, "all"))
    for name, row in entries.items():
        data = (tmp_path / name).read_bytes()
        assert data == (inputs.ROOT / name).read_bytes()
        assert len(data) == row["bytes"] and hashlib.sha256(data).hexdigest() == row["sha256"]


@pytest.mark.parametrize("packaged", [False, True])
def test_startup_prepares_only_source_policies_before_main(monkeypatch, packaged):
    calls = []
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr("common.paths.PACKAGED", packaged)
    monkeypatch.setattr(inputs, "restore", lambda group: calls.append(group))
    monkeypatch.setitem(sys.modules, "main.app", SimpleNamespace(main=lambda: calls.append("start")))
    with pytest.raises(SystemExit):
        runpy.run_path(str(inputs.ROOT / "tool/main/__main__.py"))
    assert calls == (["start"] if packaged else ["runtime", "start"])


def test_checkout_collects_before_any_manual_restore(tmp_path, monkeypatch):
    # Copy just tracked source and the local Git objects. Ignore the developer's eval tree and cache.
    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", "--local", "--no-checkout", "--quiet", str(inputs.ROOT), str(repo)],
                   check=True, env={**os.environ, "GIT_ALLOW_PROTOCOL": "file"}, timeout=90)
    head = inputs.local_git(inputs.ROOT, "rev-parse", "HEAD").decode().strip()
    inputs.local_git(repo, "checkout", head, "--", ".gitattributes", "tool", "conftest.py", "pytest.ini", "verification.toml")
    monkeypatch.setattr(build_desktop, "ROOT", repo)
    screen = tmp_path / "screen"
    screen.mkdir()
    staged = build_desktop.stage(tmp_path / "staged", "0.1.0", head, screen=screen)
    assert len(list((staged / "eval").rglob("*.json"))) == 6
    assert not (repo / "eval").exists()
    run = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-n", "0",
                          "tool/test_guard.py", "tool/test_model_overlay_ab.py"], cwd=repo,
                         env={**os.environ, "WIKI_ROOT": str(repo), "PYTHONPATH": ""},
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
    assert run.returncode == 0, run.stdout + run.stderr
    assert len(list((repo / "eval").rglob("*.json"))) == 79
    for _, profile, _, _ in validation.CANDIDATES.values():
        (repo / f"tool/prompts/models/{profile}.md").write_bytes(b"New production guidance\n")
    for domain, recipe in (("opt-01", builder), ("validation-01", validation)):
        recipe.build(repo)
        for filename, digest in (("manifest", recipe.MANIFEST), ("campaign", recipe.CAMPAIGN)):
            data = (repo / f"eval/model-overlays/{domain}/{filename}.json").read_bytes()
            assert hashlib.sha256(data).hexdigest() == digest
