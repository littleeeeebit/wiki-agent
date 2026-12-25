"""Deterministic PR form selection (`pr_text.form_baseline`, `pr_text.guide`)."""

import subprocess
from pathlib import Path

import pytest

from main import pr_text

FORMS = {"feature-with-behaviour-change", "fix", "refactor-no-behaviour", "plan-document", "files-only"}


def test_pr_write_guide_has_shared_rules_and_one_section_per_form():
    assert set(pr_text.SECTIONS) == FORMS
    assert all("## Form:" not in s for s in [pr_text.SHARED, *pr_text.SECTIONS.values()])
    for form, example in (("refactor-no-behaviour", "선제 발화"), ("fix", "로그인하면"),
                          ("feature-with-behaviour-change", "음성 합성")):
        assert example in pr_text.SECTIONS[form]
    assert "## Rules the server checks" in pr_text.guide("fix") and "## Rules" not in pr_text.SECTIONS["fix"]


def git(path: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


@pytest.fixture
def branch(tmp_path):
    path = tmp_path / "w"
    path.mkdir()
    git(path, "init", "-q")
    git(path, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "start")
    start = git(path, "rev-parse", "HEAD")
    (path / "code.py").write_text("back = True\n", encoding="utf-8")
    git(path, "add", "code.py")
    git(path, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "-m", "change")
    return path, {"id": "s", "repo": "r", "goal": "Return to the page after login", "start_head": start,
                  "writing": {"head": git(path, "rev-parse", "HEAD")}}


def test_the_workers_request_uses_the_baseline_form_directly(branch):
    path, spec = branch
    text = pr_text.writing(spec, path, path)
    assert text == pr_text.guide("feature-with-behaviour-change").replace("<start>", spec["start_head"][:12])


def test_code_reads_the_form_off_the_diff():
    def facts(*rows, **spec):
        return pr_text.form_facts({"goal": "g", **spec}, "".join(f"{a}\t{d}\t{p}\n" for a, d, p in rows))

    assert pr_text.form_baseline(facts(("3", "1", "a.py"), review={"criteria": ["refactor"]})) == "refactor-no-behaviour"
    assert pr_text.form_baseline(facts(("3", "1", "a.py"), refactor={"mode": "preserve"})) == "refactor-no-behaviour"
    assert pr_text.form_baseline(facts(("9", "0", "docs/plan.md"), (".wiki/graph.json", "1", "1")[::-1])) \
        == "plan-document"
    assert pr_text.form_baseline(facts(("9", "0", "docs/p/a.md"), ("4", "0", "docs/p/data.py"),
                                       artifact_root="docs/p")) == "plan-document"
    assert pr_text.form_baseline(facts(("9", "0", "eval/x.json"), ("-", "-", "img.png"))) == "files-only"
    assert pr_text.form_baseline(facts(("9", "0", "tool/prompts/a.md"))) == "feature-with-behaviour-change"
    assert pr_text.form_baseline(facts(("9", "2", "a.py"), refactor={"mode": "simplify"})) \
        == "feature-with-behaviour-change"
