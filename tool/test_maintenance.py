"""Merge preparation in the hub: its wiki indexes stay out of version control."""

import os
import subprocess

from main import maintenance, query


def test_the_hub_merge_preparation_publishes_no_wiki_index(tmp_path):
    worktree = tmp_path / "pr"
    (worktree / "docs").mkdir(parents=True)
    (worktree / "docs/feature.md").write_text("# Feature\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(worktree)], check=True)
    subprocess.run(["git", "-C", str(worktree), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(worktree), "-c", "user.email=e@e", "-c", "user.name=e", "commit", "-qm", "c"],
                   check=True)
    assert maintenance.indexes(worktree, query.ROOT) == []
    assert not (worktree / ".wiki").exists(), "nothing written for `add -f` to pick up"
    assert maintenance.indexes(worktree) == [".wiki/corpus.json", ".wiki/graph.json"], "a target still publishes"


def test_refresh_clears_stale_listing_after_checkout_even_when_bytes_match(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "docs").mkdir()
    for n in range(4):
        (tmp_path / f"docs/{n}.md").write_text("# Feature\n", encoding="utf-8")
    maintenance.git(tmp_path, "add", "docs")
    maintenance.git(tmp_path, "-c", "user.email=e@e", "-c", "user.name=e", "commit", "-qm", "docs")
    maintenance.indexes(tmp_path)
    index = tmp_path / ".wiki/corpus.json"
    original = index.read_bytes()
    os.utime(index, (1_700_000_000, 1_700_000_000))
    assert "낡은 목록" in dict(maintenance.findings(tmp_path, tmp_path))

    maintenance.indexes(tmp_path)
    assert index.read_bytes() == original
    assert "낡은 목록" not in dict(maintenance.findings(tmp_path, tmp_path))
