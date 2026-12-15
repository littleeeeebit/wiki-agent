"""Prove each of `lint`'s checks actually goes red."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import markdown_emphasis  # noqa: E402
from lint import check, fragile_tools, korean_prose  # noqa: E402

PAGE = """---
scope: {scope}
severity: {severity}
triggers: {triggers}
slots: {slots}
sources: {sources}
links: {links}
{extra_fm}---

# {name}

규칙. 한 줄.
{extra}
"""


def build(root: Path, pages: dict[str, dict]) -> None:
    """Write a table of pages as a throwaway wiki, grounds files and all."""

    (root / "raw").mkdir(parents=True, exist_ok=True)
    (root / "raw" / "c.jsonl").write_text("{}\n", encoding="utf-8")
    for full, spec in pages.items():
        scope, stem = full.split("/", 1)
        (root / scope).mkdir(parents=True, exist_ok=True)
        (root / scope / f"{stem}.md").write_text(
            PAGE.format(
                scope=spec.get("scope", scope),
                extra_fm=spec.get("extra_fm", ""),
                name=stem,
                severity=spec.get("severity", "contract"),
                triggers=spec.get("triggers", '["ㄱ"]'),
                slots=spec.get("slots", "[]"),
                sources=spec.get("sources", "[raw/c.jsonl]"),
                links=spec.get("links", "[]"),
                extra=spec.get("extra", ""),
            ),
            encoding="utf-8",
        )


CLEAN = {
    "operator/a": {"triggers": '["가"]', "links": "[b]"},
    "craft/b": {"triggers": '["나"]', "links": "[a]"},
}


def _tool(root: Path, name: str, source: str) -> None:
    """Plant one tool in the throwaway wiki. The encoding check looks in `tool/`."""
    path = root / "tool" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


FIXED = 'import sys\nsys.stdout.reconfigure(encoding="utf-8")\n'


def test_json_dump_to_file_does_not_require_stdout_configuration(tmp_path):
    _tool(tmp_path, "file.py", "json.dump(data, file)")
    _tool(tmp_path, "console.py", "json.dump(data, sys.stdout)")
    _tool(tmp_path, "keyword.py", "json.dump(data, fp=sys.stdout)")
    assert fragile_tools(tmp_path) == ["console.py", "keyword.py"]


def _clean_tool(root: Path, name: str, source: str) -> None:
    """Plant a tool with its encoding already pinned.

    One defect turning two checks red leaves no way to tell which check
    caught it.
    """

    _tool(root, name, FIXED + source)


SURFACE = '__all__ = ("translate", "KO_EN")\n'


def _surface(root: Path, source: str) -> None:
    """A pipeline that has gathered its entry point, and a main that uses it."""

    _clean_tool(root, "translate/__init__.py", SURFACE)
    _clean_tool(root, "main.py", source)


def kinds_and_messages(root: Path) -> list[tuple[str, str]]:
    _loaded, _declared, findings = check(wiki=root, adapters=root / "none")
    return findings


def kinds(root: Path) -> set[str]:
    return {kind for kind, _msg in kinds_and_messages(root)}


def planted(root: Path, mutate) -> set[str]:
    """Plant a defect in the clean wiki and return the kinds lint finds."""

    pages = {name: dict(spec) for name, spec in CLEAN.items()}
    mutate(pages, root)
    build(root, pages)
    return kinds(root)


@pytest.mark.parametrize("fields", [{}, {"slots": "[sample_2]", "extra": "{sample_2}"}], ids=["empty", "declared"])
def test_the_clean_wiki_is_green(tmp_path, fields):
    """Every red below means something only because this one is green."""

    build(tmp_path, {**CLEAN, "operator/a": {**CLEAN["operator/a"], **fields}})
    assert kinds(tmp_path) == set()


PLANTED = [
    ("끊어진 링크", lambda p, r: p["operator/a"].update(links="[nowhere]"), "끊어진 링크"),
    ("고아 페이지", lambda p, r: p["operator/a"].update(links="[]"), "고아 페이지"),
    ("근거가 사라짐", lambda p, r: p["operator/a"].update(sources="[raw/gone.jsonl]"), "낡은 서술"),
    ("landmine 인데 근거 없음",
     lambda p, r: p["operator/a"].update(severity="landmine", sources="[]"), "근거 없는 landmine"),
    ("contract 인데 트리거 없음", lambda p, r: p["operator/a"].update(triggers="[]"), "낡은 서술"),
    ("트리거 공유하는데 링크 없음",
     lambda p, r: (p["operator/a"].update(triggers='["같은말"]', links="[]"),
                   p["craft/b"].update(triggers='["같은말"]', links="[]")),
     "빠진 연결"),
    ("도구가 인코딩을 안 고정한다", lambda p, r: _tool(r, "talky.py", 'print("한글")\n'), "인코딩 미고정"),
    # What the first version missed. The finding message contained that name
    # as the way to fix it, so `lint.py` itself was judged "already fixed".
    # This line is entirely about whether the check counts the call or the name.
    ("이름만 문자열에 있고 호출은 없다",
     lambda p, r: _tool(r, "sneaky.py", 'print("고치려면 sys.stdout.reconfigure(encoding=\'utf-8\') 를 써라")\n'),
     "인코딩 미고정"),
    # The judgement moved from a Korean adnominal ending to a span cut in half.
    # A `the` at the end of a line is ordinary English typesetting, and that
    # version flagged 437 of 1,515 pairs — 29% is not a check, it is noise
    # that gets switched off. The samples had to move with it.
    ("주석의 코드 스팬이 줄바꿈에 잘린다",
     lambda p, r: _clean_tool(r, "wrapped.py", "# Fitting the width cut the span: `subprocess.run(cmd,\n"
                                               "# check=True)` is one span and now it is two.\n"),
     "끊긴 줄바꿈"),
    # Page prose is read by a different path — front matter skipped, tables
    # and code fences filtered out. If that path quietly reads nothing the
    # check stays green, and that green looks like evidence the check ran.
    ("페이지 산문에서 숫자와 단위가 갈린다",
     lambda p, r: p["operator/a"].update(
         extra="\nMeasuring the corpus gave a median across the 21\npages already here."),
     "끊긴 줄바꿈"),
    # A comment written in Korean. This check exists because the completion
    # claim was asserted from a regex over `#` lines that counted no docstring.
    ("주석이 한국어로 적혀 있다",
     lambda p, r: _clean_tool(r, "korean.py", "# 이 주석은 한국어 산문이다.\n"), "주석이 한국어다"),
    # The same, in a docstring. A regex on `#` sees nothing here, which is
    # exactly how 104 lines stayed under a green gate.
    ("docstring 이 한국어로 적혀 있다",
     lambda p, r: _clean_tool(r, "korean_doc.py", 'def f():\n    """이 설명은 한국어다."""\n'), "주석이 한국어다"),
    # The tool checks walk the pipeline folders too. Reading only `tool/*.py`
    # let a moved file drop out of them without a word.
    ("하위 폴더의 한국어 주석",
     lambda p, r: _clean_tool(r, "wiki/korean.py", "# 이 주석은 한국어 산문이다.\n"), "주석이 한국어다"),
    ("파이프라인이 다른 파이프라인을 부른다",
     lambda p, r: _clean_tool(r, "wiki/a.py", "import translate\n"), "파이프라인 경계"),
    # Most imports here are deferred into functions. A check that read only
    # the top of the file would pass them.
    ("함수 안에서 부른다",
     lambda p, r: _clean_tool(r, "wiki/a.py", "def f():\n    from agent import chat_session\n"), "파이프라인 경계"),
    # The root is where the mains live. Through it a pipeline reaches any
    # other pipeline.
    ("파이프라인이 루트 모듈을 부른다",
     lambda p, r: (_clean_tool(r, "apply.py", ""), _clean_tool(r, "wiki/a.py", "import apply\n")),
     "파이프라인 경계"),
    # With the repository root on the path, as under pytest, `tool.` spells
    # the same module. Review round 1 got through with it.
    ("tool. 접두어로 다른 파이프라인",
     lambda p, r: _clean_tool(r, "wiki/a.py", "from tool import translate\n"), "파이프라인 경계"),
    ("tool. 접두어로 루트 모듈",
     lambda p, r: (_clean_tool(r, "apply.py", ""), _clean_tool(r, "wiki/a.py", "import tool.apply\n")),
     "파이프라인 경계"),
    ("from tool.<파이프라인> import",
     lambda p, r: _clean_tool(r, "wiki/a.py", "from tool.translate import x\n"), "파이프라인 경계"),
    # Two dots from one folder down climb out to the root.
    ("상대 import 로 루트까지 올라간다",
     lambda p, r: _clean_tool(r, "wiki/a.py", "from .. import translate\n"), "파이프라인 경계"),
    # `tool/main/` is a main too, and a pipeline reaching into it reaches
    # every pipeline it weaves.
    ("파이프라인이 main 을 부른다",
     lambda p, r: (_clean_tool(r, "main/app.py", ""), _clean_tool(r, "wiki/a.py", "from main import app\n")),
     "파이프라인 경계"),
    ("common 이 파이프라인을 부른다",
     lambda p, r: _clean_tool(r, "common/c.py", "import wiki\n"), "파이프라인 경계"),
    ("메인이 __all__ 밖을 부른다", lambda p, r: _surface(r, "import translate\ntranslate._ask()\n"), "공개 진입점"),
    ("별칭으로 __all__ 밖",
     lambda p, r: _surface(r, "def f():\n    import translate as T\n    return T.protect\n"), "공개 진입점"),
    # The program's main is a package. Reading only `tool/*.py` let it use
    # anything.
    ("tool/main/ 이 __all__ 밖을 부른다",
     lambda p, r: (_clean_tool(r, "translate/__init__.py", SURFACE),
                   _clean_tool(r, "main/app.py", "import translate\ntranslate._ask()\n")),
     "공개 진입점"),
    ("from 으로 __all__ 밖", lambda p, r: _surface(r, "from translate import protect\n"), "공개 진입점"),
    ("하위 모듈을 부른다", lambda p, r: _surface(r, "from translate.x import y\n"), "공개 진입점"),
    ("tool. 접두어로 __all__ 밖",
     lambda p, r: _surface(r, "from tool import translate as T\nT._key\n"), "공개 진입점"),
    # Deferred from PR #4: `import tool.translate` binds `tool`.
    ("import tool.x 로 __all__ 밖",
     lambda p, r: _surface(r, "import tool.translate\ntool.translate._ask()\n"), "공개 진입점"),
    ("import tool 로 __all__ 밖",
     lambda p, r: _surface(r, "import tool as t\nt.translate._ask()\n"), "공개 진입점"),
]


@pytest.mark.parametrize("mutate, expect", [case[1:] for case in PLANTED],
                         ids=[case[0] for case in PLANTED])
def test_a_planted_defect_turns_its_check_red(tmp_path, mutate, expect):
    assert expect in planted(tmp_path, mutate)


def test_a_tracked_run_output_under_eval_is_caught_and_a_fixture_is_not(tmp_path):
    from lint import tracked_run_outputs

    for name in ("eval/jev/gates.json", "eval/jev/file-filter/2026-11-01.json",
                 "eval/jev/branches/results/20261101T045300Z.json", "eval/guard/corpus.json"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("{}", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", "eval"], check=True)
    assert tracked_run_outputs(tmp_path) == ["eval/jev/branches/results/20261101T045300Z.json",
                                             "eval/jev/file-filter/2026-11-01.json"]


def test_imports_a_pipeline_may_make_stay_green(tmp_path):
    """Itself, relatively or by name, `common`, and the standard library."""

    build(tmp_path, CLEAN)
    _clean_tool(tmp_path, "apply.py", "")
    _clean_tool(tmp_path, "wiki/a.py", "import re\nfrom . import b\nfrom .b import c\nimport wiki.match\n"
                "from common import c\nfrom tool import wiki\nimport tool.common\n")
    _clean_tool(tmp_path, "wiki/sub/d.py", "from .. import match\nfrom ..match import x\nfrom .. import translate\n")
    _clean_tool(tmp_path, "common/c.py", "import json\nfrom . import d\n")
    assert [msg for kind, msg in kinds_and_messages(tmp_path) if kind == "파이프라인 경계"] == []


def test_exported_names_and_tests_stay_green(tmp_path):
    """Tests may look inside, and a pipeline without `__all__` is not read yet."""

    build(tmp_path, CLEAN)
    _surface(tmp_path, "import translate\nfrom translate import KO_EN\ntranslate.translate([], KO_EN, 0)\n"
                       "import tool.translate\ntool.translate.translate([], KO_EN, 0)\n")
    _clean_tool(tmp_path, "test_x.py", "import translate\ntranslate._ask()\n")
    _clean_tool(tmp_path, "wiki/__init__.py", "")
    _clean_tool(tmp_path, "other.py", "from wiki import match\nimport wiki\nwiki.anything\n")
    assert [msg for kind, msg in kinds_and_messages(tmp_path) if kind == "공개 진입점"] == []


def test_korean_cited_in_backticks_is_not_korean_prose(tmp_path):
    """Citing Korean is not writing Korean, and the backtick is what says so.

    A check that stops correct work is the one that gets switched off, so the
    false-positive side is asserted as hard as the true-positive side. The
    doubled span is here and not in `lint.py`'s own comment, because written
    there this check reads it and goes red on itself. It is how CommonMark
    writes a citation that contains a backtick, and a one-backtick regex
    erased its two opening marks as an empty span and left the Korean
    standing in the open.
    """

    tick = chr(96)
    _clean_tool(tmp_path, "cited.py", f"# The marker {tick}왜.{tick} is parsed.\n")
    _clean_tool(tmp_path, "run.py", f"# The marker {tick*2}왜.{tick*2} is parsed.\n")
    _clean_tool(tmp_path, "cited_doc.py",
                f'def f():\n    """English first.\n\n    It cites {tick}왜.{tick} and stops.\n    """\n')
    assert korean_prose(tmp_path) == []


# A quotation mark is punctuation, not a marker, so pairing two of them is a
# guess. Three rounds added members to a set of quote characters and the
# fourth found the guess going wrong the expensive way: an unclosed `"` pairs
# with a later one and the Korean between the two disappears from the gate.
# Every one of these has to be caught.
#
# The HTML lines are here because a version that gathered the text of
# everything the parser did *not* call a code span had to decide what every
# other token kind contributes, and decided `html_block` wrong: a `<div>`
# around a Korean line hid it from the gate outright. Reading a parse out
# token kind by token kind is the hand-written lexer returning through the
# parser's own door. The line is kept whole now and only the spans are taken
# away, so a token kind nobody thought about cannot hide anything.
TICK = chr(96)
UNMARKED = {
    "double quotes": '# The marker "왜." is parsed.',
    "single quotes": "# The marker '왜.' is parsed.",
    "an apostrophe": "# It doesn't parse 왜. and won't either.",
    "an HTML block": "# <div>한국어 산문이다.</div>",
    "an HTML tag inline": "# <span>한국어 산문이다.</span>",
    "an image's alt text": "# ![한국어 산문이다.](x)",
    "a fence marker": f"# {TICK * 3}한국어 산문이다.",
    "a table row": "# | 한국어 산문이다. |",
    "indented under the marker": 'def f():\n    """English first.\n\n        한국어 산문이다.\n    """\n',
    "indented behind a `#`": "#     한국어 산문이다.",
    "one of two, the other cited": f"# {TICK}왜{TICK} 왜.",
    "an unclosed quote": (
        'def f():\n'
        '    """The output starts with " but never closes it.\n'
        '    한국어 산문이다.\n'
        '    Later it names "done" as a separate token.\n'
        '    """\n'
    ),
    "a span cut by a line wrap": (
        f"# Fitting the width cut the span: {TICK}왜.\n"
        f"# 그리고 다음 줄{TICK} was one span.\n"
    ),
}


@pytest.mark.parametrize("source", UNMARKED.values(), ids=UNMARKED.keys())
def test_unmarked_korean_is_caught(tmp_path, source):
    _clean_tool(tmp_path, "unmarked.py", source)
    assert korean_prose(tmp_path)


# The line number names the line the Korean is on — not the `def` above the
# docstring, and not a line that exists only after the literal is evaluated. A
# docstring is read as source for exactly this reason: `\n` written as an
# escape is one line on the page and two in the value, and two implicitly
# joined literals are two lines on the page and one in the value. Both pointed
# the reader somewhere they had to go looking.
WHERE = {
    "a plain docstring": ('def f():\n    """English first.\n    한국어 산문이다.\n    """\n', 5),
    "an escape, not a line": ('def f():\n    """English' + chr(92) + 'n한국어"""\n', 4),
    "two literals joined": ('def f():\n    ("English "\n     "한국어")\n', 5),
    "a parenthesis on the line above": ('def f():\n    (\n        """한국어 산문이다."""\n    )\n', 5),
}


@pytest.mark.parametrize("source, line", WHERE.values(), ids=WHERE.keys())
def test_a_finding_names_the_line_the_korean_is_on(tmp_path, source, line):
    _clean_tool(tmp_path, "where.py", source)
    assert [at for at, _text in korean_prose(tmp_path)] == [f"tool/where.py:{line}"]


def test_a_missing_parser_is_reported_and_the_rest_still_runs(tmp_path, monkeypatch):
    """A gate that cannot run a check says so in its report and finishes the
    rest. Raising took the header, the findings already gathered and the
    reason with it and left a traceback — red, but silent about what was
    examined."""

    build(tmp_path, CLEAN)
    monkeypatch.setattr(markdown_emphasis, "parser", lambda: None)
    reported = [msg for kind, msg in kinds_and_messages(tmp_path) if kind == "주석이 한국어다"]
    assert len(reported) == 1 and "markdown-it-py" in reported[0], reported


DOC_PLANTED = [
    ("inline slot",
     lambda p, r: p["operator/a"].update(extra="Run `{gate_cmd}`."), "미선언 슬롯"),
    ("hook outside tool",
     lambda p, r: (_clean_tool(r, "present.py", ""),
                   p["operator/a"].update(extra_fm="enforce:\n  pretooluse: ../craft/b.md\n")),
     "훅 스크립트 누락"),
    ("index omits skill",
     lambda p, r: ((r / "skills/sample").mkdir(parents=True),
                   (r / "skills/sample/SKILL.md").touch(),
                   (r / "index.md").write_text("[a](operator/a.md) [b](craft/b.md)", encoding="utf-8")),
     "색인 누락"),
    ("link with code label",
     lambda p, r: p["operator/a"].update(extra="[`docs`](missing.md)"), "끊어진 문서 링크"),
    ("invalid node path",
     lambda p, r: ((r / ".omm/1invalid").mkdir(parents=True),
                   (r / ".omm/1invalid/meta.yaml").touch()), "OMM 경로 형식"),
    ("unknown architecture file",
     lambda p, r: ((r / ".omm").mkdir(), (r / ".omm/typo.md").touch()), "OMM 파일 이름"),
    ("허브 페이지 scope 가 폴더와 다르다",
     lambda p, r: p["operator/a"].update(scope="craft"), "페이지 형식 오류"),
    ("허브 페이지 severity 가 잘못되었다",
     lambda p, r: p["operator/a"].update(severity="bogus"), "페이지 형식 오류"),
    ("선언된 pretooluse 스크립트가 없다",
     lambda p, r: (_clean_tool(r, "present.py", ""),
                   p["operator/a"].update(extra_fm="enforce:\n  pretooluse: missing_hook.py\n")),
     "훅 스크립트 누락"),
    ("본문의 슬롯이 slots 에 없다",
     lambda p, r: p["operator/a"].update(extra="\nRun {undeclared_cmd} here.\n"),
     "미선언 슬롯"),
    ("index.md 에 허브 페이지가 빠졌다",
     lambda p, r: (r / "index.md").write_text("# Index\n\n[a](operator/a.md)\n", encoding="utf-8"),
     "색인 누락"),
    ("상대 Markdown 링크가 깨졌다",
     lambda p, r: p["operator/a"].update(extra="\nSee [missing](docs/no-such-file.md).\n"),
     "끊어진 문서 링크"),
    (".cmd 파일에 비ASCII 문자가 있다",
     lambda p, r: (_clean_tool(r, "x.py", ""),
                   (r / "tool" / "app.cmd").write_bytes(b"@echo off\r\nrem \xed\x95\x9c\r\n:halt\r\n")),
     "CMD 비ASCII"),
    ("tool/app.cmd 에 :halt 가 없다",
     lambda p, r: (_clean_tool(r, "x.py", ""),
                   (r / "tool" / "app.cmd").write_bytes(b"@echo off\r\nexit /b 0\r\n")),
     "CMD 종료 대기 누락"),
    ("laya/__init__.py 가 있다",
     lambda p, r: ((r / "laya").mkdir(exist_ok=True),
                   (r / "laya" / "__init__.py").write_text("", encoding="utf-8")),
     "Laya 패키지 금지"),
    ("laya 가 tool 을 직접 import 한다",
     lambda p, r: ((r / "laya").mkdir(exist_ok=True),
                   (r / "laya" / "bad.py").write_text("from tool.wiki import WIKI\n", encoding="utf-8")),
     "Laya 경계 위반"),
    (".omm diagram.mmd 에 Mermaid 예약어 노드 ID 가 있다",
     lambda p, r: ((r / ".omm" / "core").mkdir(parents=True, exist_ok=True),
                   (r / ".omm" / "core" / "diagram.mmd").write_text("graph TD\n    end[End]\n", encoding="utf-8")),
     "OMM Mermaid 키워드"),
]


@pytest.mark.parametrize("mutate, expect", [case[1:] for case in DOC_PLANTED],
                         ids=[case[0] for case in DOC_PLANTED])
def test_doc_lint_planted_defects_turn_red(tmp_path, mutate, expect):
    assert expect in planted(tmp_path, mutate)


def test_index_and_doc_links_follow_markdown(tmp_path):
    build(tmp_path, CLEAN)
    (tmp_path / "index.md").write_text(
        "[a](./operator/a.md#intro) [`b`](craft/b.md 'Title')\n"
        "~~~\n[missing](missing.md)\n~~~\n"
        "[external](https://example.org) [here](#heading)\n", encoding="utf-8")
    assert kinds_and_messages(tmp_path) == []


@pytest.mark.parametrize("declaration", [
    "[{sample}]", "[[sample]]", "[sample, 1]", "['']", "['{sample}']", "sample", "{sample: value}", "null",
])
def test_malformed_slots_report_the_page_without_hiding_other_findings(tmp_path, declaration):
    build(tmp_path, {
        "operator/a": {**CLEAN["operator/a"], "slots": declaration},
        "craft/b": {**CLEAN["craft/b"], "extra": "See [missing](missing.md)."},
    })
    findings = kinds_and_messages(tmp_path)
    assert any(kind == "페이지 형식 오류" and "operator/a" in msg and "slots" in msg for kind, msg in findings)
    assert any(kind == "끊어진 문서 링크" and "craft/b.md" in msg for kind, msg in findings)


@pytest.mark.parametrize("path", [".omm/core/diagram.mmd", "tool/sample.cmd", "laya/sample.py"])
def test_unreadable_source_keeps_independent_findings(tmp_path, monkeypatch, path):
    build(tmp_path, {**CLEAN, "operator/a": {**CLEAN["operator/a"], "extra": "[doc](missing.md)"}})
    bad = tmp_path / path
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"\xff")
    if bad.suffix == ".cmd":
        read_bytes = Path.read_bytes

        def denied(file):
            if file == bad:
                raise PermissionError
            return read_bytes(file)

        monkeypatch.setattr(Path, "read_bytes", denied)
    later = tmp_path / ".omm/other/diagram.mmd"
    later.parent.mkdir(parents=True)
    later.write_text("graph TD\nend[Result]", encoding="utf-8")
    findings = kinds_and_messages(tmp_path)
    assert any(path in msg and "Error" in msg for _, msg in findings)
    assert any(kind == "끊어진 문서 링크" for kind, _ in findings)
    assert any(kind == "OMM Mermaid 키워드" and "other/diagram.mmd" in msg for kind, msg in findings)


@pytest.mark.parametrize("failure", ["decode", "parse"])
def test_bad_document_does_not_hide_other_findings(tmp_path, monkeypatch, failure):
    build(tmp_path, CLEAN)
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "sample.md").write_bytes(b"\xff" if failure == "decode" else b"sample")
    (docs / "second.md").write_text("[missing](missing.md)", encoding="utf-8")
    if failure == "parse":
        parser = markdown_emphasis.parser()
        parse = parser.parse

        def parse_one(text, *args, **kwargs):
            if text == "sample":
                raise ValueError("sample")
            return parse(text, *args, **kwargs)

        monkeypatch.setattr(parser, "parse", parse_one)
    findings = kinds_and_messages(tmp_path)
    if failure == "decode":
        assert any("docs/sample.md" in msg and kind == "PowerShell 목록" for kind, msg in findings)
    assert any("docs/sample.md" in msg and kind == "문서 링크 검사 실패" for kind, msg in findings)
    assert any("docs/second.md" in msg and kind == "끊어진 문서 링크" for kind, msg in findings)


def test_only_body_links_count_for_hub_pages_skills_and_docs(tmp_path):
    build(tmp_path, {**CLEAN, "operator/a": {"triggers": "['[sample](old.md)']", "links": "[b]"}})
    for name in ("docs/sample.md", "skills/sample/SKILL.md", "sample.md"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\ntitle: '[sample](old.md)'\n---\n[real](gone.md)", encoding="utf-8")
    findings = kinds_and_messages(tmp_path)
    assert len(findings) == 3 and all("gone.md" in msg for _, msg in findings), findings


def test_unreadable_index_does_not_invent_missing_entries(tmp_path):
    build(tmp_path, CLEAN)
    (tmp_path / "index.md").write_bytes(b"\xff")
    findings = kinds_and_messages(tmp_path)
    assert any("index.md" in msg and kind == "문서 링크 검사 실패" for kind, msg in findings)
    assert not any(kind == "색인 누락" for kind, _ in findings)


def test_tracked_launchers_and_laya_modules_at_any_depth(tmp_path):
    build(tmp_path, CLEAN)
    paths = {"sample.cmd": "rem café", "tool/launch/app.cmd": "rem café",
             "laya/helpers/sample.py": "from tool.wiki import WIKI", "laya/helpers/nested/other.py": "import tool"}
    for name, content in {**paths, "laya/helpers/local.py": "from .tool import local"}.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", "."], check=True)
    (tmp_path / ".gitignore").write_text("generated.cmd\n", encoding="utf-8")
    (tmp_path / "generated.cmd").write_text("rem café", encoding="utf-8")
    findings = kinds_and_messages(tmp_path)
    assert len(findings) == len(paths), findings
    for name in paths:
        expected = "CMD 비ASCII" if name.endswith(".cmd") else "Laya 경계 위반"
        assert any(kind == expected and name in msg for kind, msg in findings)


@pytest.mark.parametrize("line,expected", [
    ("source --> end[Result]", ["end"]),
    ("first[A] --> second[B] -->|next| graph(C)", ["graph"]),
    ("first[A]; flowchart{B} --> subgraph[C]", ["flowchart", "subgraph"]),
    ("source-->end[Result]", ["end"]),
    ('source["end[Result]"] -->|graph(test)| evidence-graph[End]', []),
    ("subgraph group[Group]\nfirst[graph] --> last(end)\nend", []),
    ("%% end[Example]", []),
    ("start[Step; end(result)] -->|note; graph(test)| finish[Finish]", []),
    ('start["a --> end(result)"] --> graph[Next]', ["graph"]),
    ('start["Input [1]"] --> end["Result"]', ["end"]),
    ("first -->|label| end", ["end"]),
    ("start -.-> flowchart --> next", ["flowchart"]),
    ("source -. note .-> end[Result]", ["end"]),
    ("graph -. first .-> next -. second ..-> subgraph:::group", ["graph", "subgraph"]),
    ("source -. label .- flowchart[Step]", ["flowchart"]),
    ("source -. end .-> result[Result]", []),
    ("source -.-> end[Result] -. status & graph .-> target", ["end"]),
    ('source -. "graph[Label]" .-> result:::end', []),
    ("source ~~~ end[Result]", ["end"]),
    ("source --> graph:::highlight", ["graph"]),
    ("flowchart:::primary ~~~~ subgraph:::secondary", ["flowchart", "subgraph"]),
    ("source ~~~ graph@{ shape: rect }", ["graph"]),
    ("source --> end>Result]", ["end"]),
    ("source --o end[Result]", ["end"]),
    ("first --x graph[Result]", ["graph"]),
    ('source["input ~~~ graph:::style"] ~~~ result:::end', []),
    ("start -->|graph:::style| evidence-graph:::highlight", []),
    ("source --> graph -- reads data --> target", ["graph"]),
    ("source --> graph == reads data ==> target", ["graph"]),
    ("source -- status & graph --> target", []),
    ("source == status & graph ==> target", []),
    ('source -- "a --> end" --> target', []),
    ("source>step --> graph] --> target", []),
    ("source <--> end", ["end"]),
    ("source <==> flowchart", ["flowchart"]),
    ("source <-.-> subgraph", ["subgraph"]),
    ("graph <-- text --> target", ["graph"]),
    ("graph <== text ==> target", ["graph"]),
    ("graph <-. text .-> target", ["graph"]),
    ("source o--o end", ["end"]),
    ("source x--x graph", ["graph"]),
    ("graph -- note --- end", ["graph", "end"]),
    ("graph == note === end", ["graph", "end"]),
    ("graph -- note --o end", ["graph", "end"]),
    ("graph -- note --x end", ["graph", "end"]),
    ("graph e1@--> end", ["graph", "end"]),
    ("source graph@== message ==> target", []),
    ('a("`line1\nend[not a node]`") --> b', []),
    ('a["x"]-- "y" -->end', ["end"]),
    ('a@{ label: "end; graph", shape: rect }:::graph & end ==> b & flowchart', ["end", "flowchart"]),
    ('a -- "step; graph" --> b:::end & c == text ==> graph; classDef end fill:red', ["graph"]),
    ('a -->|"a | end; graph"| b %% graph --> end', []),
    ("subgraph Outer\nsubgraph Inner\nend; end; end", ["end"]),
    ("end", ["end"]),
    ("  graph", ["graph"]),
    ("flowchart; subgraph", ["flowchart", "subgraph"]),
    ("source -- unfinished\nend[Next]", ["end"]),
    ("source == unfinished; graph[Next]", ["graph"]),
    ("source -. unfinished\nflowchart[Next]", ["flowchart"]),
    ('source["unfinished\nend[Next]', ["end"]),
    ("source -->|unfinished\nend[Next]", ["end"]),
    ('subgraph group["Phase; graph --> end"]\nend\nend', ["end"]),
    ('click item "https://example.test" "Help; graph --> end"; end', ["end"]),
    ('accDescr {\nend[Example]\n}\nstyle item fill:red; flowchart', ["flowchart"]),
    ("class item graph; linkStyle default stroke:red; direction LR; classDef end fill:red", []),
    ('source -- "`first\nend[example]`" --> subgraph', ["subgraph"]),
    ('source@{label: "a } --> end", metadata: {label: "graph"}}:::end --> Graph', ["Graph"]),
    ('source([Step]):::first:::second & graph -- text --> end & result', ["graph", "end"]),
    ('source[unfinished\nend[Next]', ["end"]),
])
def test_mermaid_keywords_only_in_node_positions(tmp_path, line, expected):
    """Reserved IDs at either endpoint are errors, including when the edge carries a label."""
    from doc_lint import omm_structure

    folder = tmp_path / ".omm"
    folder.mkdir()
    (folder / "diagram.mmd").write_text("graph TD\n" + line, encoding="utf-8")
    findings = omm_structure(tmp_path)
    assert len(findings) == len(expected)
    for (_, message), keyword in zip(findings, expected):
        assert f"`{keyword}`" in message


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("target", ["target", "end[Result]"])
def test_mermaid_front_matter_keeps_only_real_vertex_findings(tmp_path, newline, target):
    from doc_lint import omm_structure

    folder = tmp_path / ".omm"
    folder.mkdir()
    diagram = f"---\ntitle: Example\n---\ngraph TD\n  source --> {target}\n"
    (folder / "diagram.mmd").write_bytes(diagram.replace("\n", newline).encode("utf-8"))
    findings = omm_structure(tmp_path)
    if target == "target":
        assert findings == []
    else:
        assert len(findings) == 1
        kind, message = findings[0]
        assert kind == "OMM Mermaid 키워드" and "diagram.mmd:5`" in message and "`end`" in message


@pytest.mark.parametrize("prefix", [
    "---\n\n---\n",
    "---\nconfig:\n  flowchart:\n    curve: linear\n---\n",
    "---\ntitle: |\n  ---\n  end[Example]\n  subgraph Group\n---\n",
    "  ---  \n  title: Example\n  ---\t\n\n",
])
def test_mermaid_metadata_only_shifts_vertex_locations(prefix):
    from doc_lint import _mermaid_keywords

    diagram = ("%% comment\nflowchart LR\nsource --> graph -- reads data --> target\n"
               "source --> graph == reads data ==> target\nflowchart\n")
    original = list(_mermaid_keywords(diagram))
    assert original == [(3, "graph"), (4, "graph"), (5, "flowchart")]
    assert list(_mermaid_keywords(prefix + diagram)) == [
        (line + prefix.count("\n"), name) for line, name in original
    ]


def test_mermaid_unclosed_front_matter_keeps_later_vertices():
    from doc_lint import _mermaid_keywords

    assert (4, "end") in list(_mermaid_keywords("---\ntitle: Example\ngraph TD\nsource --> end"))


@pytest.mark.parametrize("prefix,body", [
    ("", "---\ntitle: Unclosed\ngraph TD\n"),
    ("", "  ---\ntitle: Example\n ---\ngraph TD\n"),
    ("", "---\ntitle: Example ---\ngraph TD\n"),
    ("", "graph TD\n---\nend\n---\n"),
    ("", "---\n---\ngraph TD\n"),
    ("", "---\ntitle: Example\n---"),
    ("---\n\n---\n", "graph TD\n"),
    ("---\n\n---\n---\n", "graph TD\n"),
    ("---\ntitle: First\n---\n", "title: Second\n---\ngraph TD\n"),
    ("  ---\n  title: Example\n  --- \n\n", "  graph TD\n"),
])
def test_mermaid_body_starts_after_only_a_complete_leading_block(prefix, body):
    from doc_lint import _mermaid_body_start

    assert _mermaid_body_start(prefix + body) == len(prefix)


def test_mermaid_only_the_initial_header_is_exempt_and_locations_survive_multiline_labels(tmp_path):
    from doc_lint import omm_structure

    folder = tmp_path / ".omm"
    folder.mkdir()
    (folder / "diagram.mmd").write_text(
        '%% comment\nflowchart\nnode["`first\nend[example]`"] --> graph\nflowchart\n', encoding="utf-8")
    findings = omm_structure(tmp_path)
    assert len(findings) == 2
    for (_, message), location in zip(findings, ("diagram.mmd:4", "diagram.mmd:5")):
        assert location in message


@pytest.mark.parametrize("label,valid", [
    (b":halt", True), (b"  :HALT\t", True), (b":halt-old", False),
    (b":halt.other", False), (b":halt_extra", False), (b"::halt", False),
])
def test_launcher_requires_the_complete_failure_label(tmp_path, label, valid):
    """A jump to the failure handler must still have its exact destination."""
    from doc_lint import cmd_ascii_only

    lines = (HERE / "app.cmd").read_bytes().splitlines()
    assert lines.count(b":halt") == 1 and any(b"goto :halt" in line for line in lines)
    lines[lines.index(b":halt")] = label
    (tmp_path / "tool").mkdir()
    (tmp_path / "tool/app.cmd").write_bytes(b"\r\n".join(lines))
    kinds = [kind for kind, _ in cmd_ascii_only(tmp_path)]
    assert kinds == ([] if valid else ["CMD 종료 대기 누락"])


def split_wiki(tmp_path, value):
    declaration = "" if value is None else f"conflicts_with: {value}\n"
    build(tmp_path, {
        "operator/a": {"triggers": "[shared]", "links": "[c]", "extra_fm": declaration},
        "craft/b": {"triggers": "[shared]", "links": "[c]"},
        "craft/c": {"triggers": "[other]", "links": "[a, b]"},
    })
    (tmp_path / "adapters").mkdir()
    for name in ("alpha", "beta"):
        (tmp_path / f"adapters/{name}.toml").write_text(f'[slots]\nvalue="{name}"', encoding="utf-8")


@pytest.mark.parametrize("value", [
    "{craft/b: {kind: wrong}}", "craft/b", "null", "42", "[[craft/b]]",
    "[{page: [craft/b], kind: intended, why: reason}]",
    "[{page: {name: craft/b}, kind: intended, why: reason}]",
    "[{page: craft/missing, kind: intended, why: reason}]",
    "[{page: craft/b, kind: wrong, why: reason}]",
    "[{page: craft/b, kind: intended}]",
    "[{page: craft/b, kind: unresolved, why: ' '}]",
    "[{page: craft/b, kind: intended, why: [reason]}]",
    "[{page: craft/b, kind: intended, why: 1}]",
])
def test_invalid_splits_never_hide_a_missing_link(tmp_path, value):
    """Only a valid entry can reach the declared-pair report or silence a warning."""
    split_wiki(tmp_path, value)
    _, declared, findings = check(wiki=tmp_path)
    assert not declared
    assert any(kind == "모순 선언 오류" and "operator/a" in msg for kind, msg in findings)
    assert {kind for kind, _ in findings} >= {"빠진 연결", "모순(슬롯)"}


def test_valid_split_survives_a_malformed_sibling(tmp_path):
    split_wiki(tmp_path, "[{page: craft/c, kind: wrong}, craft/b]")
    _, declared, findings = check(wiki=tmp_path)
    assert declared == {frozenset({"operator/a", "craft/b"})}
    assert {kind for kind, _ in findings} == {"모순 선언 오류", "모순(슬롯)"}


@pytest.mark.parametrize("value,valid", [
    (None, False), ("[craft/b]", True),
    ("[{page: craft/b, kind: intended, why: distinct tasks}]", True),
    ("[{page: craft/b, kind: unresolved, why: distinct tasks}]", True),
    ("[{page: b, kind: intended, why: distinct tasks}]", False),
    ("[{page: b, kind: unresolved, why: distinct tasks}]", False),
    ("[b]", False), ("[{page: operator/a, kind: intended, why: distinct tasks}]", False),
])
def test_page_splits_only_suppress_the_missing_link(tmp_path, value, valid):
    split_wiki(tmp_path, value)
    result = subprocess.run([sys.executable, str(HERE / "lint.py"), "--wiki", str(tmp_path), "--check"],
                            capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == (0 if valid else 1), (result.stdout, result.stderr)
    assert "모순(슬롯)" in result.stdout and "고아 페이지" not in result.stdout
    assert ("빠진 연결" in result.stdout) == (not valid)
    assert ("모순 선언 오류" in result.stdout) == (value is not None and not valid)
    assert ("선언된 갈림" in result.stdout) == valid
