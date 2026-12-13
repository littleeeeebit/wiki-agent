"""Teacher sampling uses only searchable documents and preserves the target distributions."""

import json
import subprocess
import sys

import generate


def test_the_teacher_samples_documents_the_capture_can_search(tmp_path):
    if str(generate.ROOT / "tool") not in sys.path:
        sys.path.append(str(generate.ROOT / "tool"))
    from search import HUB, sources

    # CI has no neighbouring projects. Exercise both Git discovery and the
    # explicit wiki folders even on a fresh checkout.
    repo = tmp_path / "source"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text(".wiki/\n", encoding="utf-8")
    paths = {"docs/guide.md", ".wiki/decisions/one.md"}
    docs = []
    for name in sorted(paths):
        page = repo / name
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(f"# {name}", encoding="utf-8")
        docs.append({"path": name, "title": name, "heads": [], "lead": ""})
    (repo / ".wiki/corpus.json").write_text(json.dumps({"docs": docs}), encoding="utf-8")
    drawn = generate.sample(0, generate.repos(tmp_path))
    assert drawn["repo"] == repo.name
    assert {p["path"]: p["excerpt"] for p in drawn["pages"]} == {name: f"# {name}" for name in paths}
    searched = {p.resolve() for p in sources.listing(HUB, repo)}
    assert {(repo / name).resolve() for name in paths} <= searched


def test_the_teacher_draws_a_repository_by_size_and_a_type_and_intent_for_each_question(tmp_path, monkeypatch):
    for name, n, git in (("small", 1, "dir"), ("large", 100, "dir"), ("copy", 100, "file"), ("bare", 0, "dir")):
        repo = tmp_path / name
        (repo / ".wiki").mkdir(parents=True)
        (repo / ".git").mkdir() if git == "dir" else (repo / ".git").write_text("gitdir: x", encoding="utf-8")
        for i in range(n):
            (repo / f"d{i}.md").write_text(f"# d{i}", encoding="utf-8")
        if n:
            (repo / ".wiki" / "corpus.json").write_text(json.dumps({"docs": [
                {"path": f"d{i}.md", "title": f"d{i}", "heads": [], "lead": ""} for i in range(n)]}), encoding="utf-8")
    (tmp_path / "outside.md").write_text("# not this repository's", encoding="utf-8")
    listed = json.loads((tmp_path / "small" / ".wiki" / "corpus.json").read_text(encoding="utf-8"))
    listed["docs"] += [{"path": p, "title": "x", "heads": [], "lead": ""}
                       for p in ("../outside.md", str(tmp_path / "outside.md"), "missing.md")]
    (tmp_path / "small" / ".wiki" / "corpus.json").write_text(json.dumps(listed), encoding="utf-8")
    assert [d["path"] for d in generate.corpus(tmp_path / "small")] == ["d0.md"]   # never read outside it
    found = generate.repos(tmp_path)
    assert sorted(found) == ["large", "small"]                  # a worktree copy and a repo with no corpus are out
    drawn = generate.sample(0, found)
    assert drawn == generate.sample(0, found) and len(drawn["slots"]) == generate.PER_TURN
    assert {s["type"] for s in drawn["slots"]} <= set(generate.TYPES)
    assert len({s["intent"] for s in drawn["slots"]}) >= 4      # a turn spans the intents
    # Keep the real validated document lists fixed across the 600 random draws.
    corpora = {repo: generate.corpus(repo) for repo in found.values()}
    assert [len(corpora[found[name]]) for name in ("small", "large")] == [1, 100]
    monkeypatch.setattr(generate, "corpus", corpora.__getitem__)
    ordinary = [generate.sample(seed, found) for seed in range(300)]
    training = [generate.sample(seed, found, True) for seed in range(300)]
    for turns, low, high in ((training, 0.27, 0.4), (ordinary, 0.15, 0.25)):
        slots = [s for turn in turns for s in turn["slots"]]
        assert low < sum(s["type"] == "false_premise" for s in slots) / len(slots) < high
        assert sum(s["intent"] == "chat" for s in slots) > 0
    large = sum(turn["repo"] == "large" for turn in ordinary) / len(ordinary)
    assert 0.8 < large < 0.97                                   # sqrt(100) : sqrt(1), not 100 : 1
    slots = [s for turn in ordinary for s in turn["slots"]]
    for context, share in generate.CONTEXTS.items():            # the development pool's shape
        assert abs(sum(s["context"] == context for s in slots) / len(slots) - share) < 0.05
    assert abs(sum(s["length"] == "long" for s in slots) / len(slots) - generate.LONG_QUERY) < 0.05
