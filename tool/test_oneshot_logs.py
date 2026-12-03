"""The program's own logs for the next build note (plan 15b, `oneshot_logs`): cut at each file's starting size, a
truncated and a replaced file kept whole, a rotated-away file left out, a second link refused, masked, copied, named
in the note; their removal by the build turn that read it is in `test_oneshot_build`."""

import os
import subprocess
import time

from main import oneshot_logs


def test_the_logs_written_during_a_measurement_are_cut_kept_whole_or_left_out_as_their_identity_says(tmp_path):
    data, into = tmp_path / "data", tmp_path / "copies"
    (data / "logs").mkdir(parents=True)
    (data / "app.log").write_text("earlier run\n", encoding="utf-8")
    (data / "logs" / "shrunk.txt").write_text("a long earlier session\n", encoding="utf-8")
    (data / "replaced.jsonl").write_text('{"old": 1}\n', encoding="utf-8")
    (data / "rotating.log").write_text("before rotation\n", encoding="utf-8")
    (data / "settings.json").write_text("{}", encoding="utf-8")   # a state file at the top: kept like a log
    (data / "logs" / "package.json").write_text("{}", encoding="utf-8")   # deeper: a package's, not the program's
    (data / "oauth-token.json").write_text('{"t": 1}', encoding="utf-8")   # a name that may hold a secret
    start = oneshot_logs.at_start(data)
    assert set(start) == {"app.log", "logs/shrunk.txt", "replaced.jsonl", "rotating.log", "settings.json"}
    first = (data / "app.log").stat().st_size

    time.sleep(0.05)
    with open(data / "app.log", "a", encoding="utf-8") as f:   # appended: only the new lines
        f.write("this run, key=sk-secret-value\n")
    (data / "logs" / "shrunk.txt").write_text("new\n", encoding="utf-8")   # truncated in place: whole
    (data / "replaced.jsonl").unlink()   # replaced: a new identity, whole
    (data / "replaced.jsonl").write_text('{"new": 2}\n', encoding="utf-8")
    os.replace(data / "rotating.log", data / "rotating.1.log")   # rotated away: the old identity, left out
    (data / "rotating.log").write_text("after rotation\n", encoding="utf-8")
    (data / "new.txt").write_text("created during the run\n", encoding="utf-8")
    (data / "linked.log").write_text("two names\n", encoding="utf-8")
    os.link(data / "linked.log", tmp_path / "elsewhere.log")   # a second link: never copied
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "reached.log").write_text("not the program's\n", encoding="utf-8")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(data / "junction"), str(tmp_path / "outside")], check=True,
                   capture_output=True)   # a reparse point: never walked into
    (data / "sk-secret-value.log").write_text("its name is a secret\n", encoding="utf-8")

    lines = oneshot_logs.kept(data, start, {"sk-secret-value": "<KEY>"}, into)

    text = {p.relative_to(into).as_posix(): p.read_text(encoding="utf-8") for p in into.rglob("*") if p.is_file()}
    assert text == {"app.log": "this run, key=<KEY>\n", "logs/shrunk.txt": "new\n",
                    "replaced.jsonl": '{"new": 2}\n', "rotating.log": "after rotation\n",
                    "new.txt": "created during the run\n"}
    said = "\n".join(lines)
    assert f"`{into / 'app.log'}`: only what was written after its first {first} bytes" in said
    assert "`linked.log`: a link or a file with a second link, not copied" in said
    assert "rotating.1.log" not in said and "secret" not in said   # a secret name is never shown, even refused
    note = oneshot_logs.note(lines)
    assert str(into / "new.txt") in note and "removed when this turn ends" in note and oneshot_logs.note([]) == ""


def test_the_logs_kept_stop_at_their_limit_newest_first(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(oneshot_logs, "LIMIT", 10)
    (data / "old.log").write_text("o" * 8, encoding="utf-8")
    os.utime(data / "old.log", (1, 1))
    (data / "new.log").write_text("n" * 8, encoding="utf-8")
    lines = oneshot_logs.kept(data, {}, {}, tmp_path / "copies")
    assert (tmp_path / "copies" / "new.log").read_text(encoding="utf-8") == "n" * 8
    assert (tmp_path / "copies" / "old.log").read_text(encoding="utf-8") == "oo"   # what was left of the limit
    assert len(lines) == 2
