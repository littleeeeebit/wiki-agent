"""Build a proposed release from clean checkouts without signing or publishing."""

import time
from pathlib import Path

from common import errorlog

from . import release, release_desktop


def next_build(cfg, first):
    release.version([], [], None, first, cfg)   # a seed a declared kind cannot carry, refused as the card would
    # A version a press could publish next: a build that keeps the source's version instead fails on it.
    for bump in release.BUMPS:   # a patch past what Android carries moves on to the minor, as a person would
        try:
            later = release.version([{"tagName": f"v{first}"}], [], bump, first, cfg)
        except ValueError:
            if bump == release.BUMPS[-1]:
                raise
        else:
            return cfg, later, release.tools(cfg)


def verify(path, head, halt, declare, *, desktop=None, drop=frozenset(), prepare=None, freeze=None):
    attempt, kind, made = f"verify-{time.time_ns()}", "android", []
    try:
        with release.stoppable(halt):
            try:
                cfg, later, kit = declare()
            except ValueError as exc:
                return f"`[release]` 표 — {exc}"

            def pristine(src: Path, at: str) -> None:   # the bytes checked are of the commit as it is
                if release.git(src, "rev-parse", "HEAD").strip() != at or release.git(
                        src, "status", "--porcelain", "--untracked-files=no").strip():
                    raise release.BuildFailed("빌드가 체크아웃의 커밋된 파일을 바꿨다 — 정식 빌드는 소스를 고치지 않는다")

            for kind in [k for k in ("android", "desktop") if k in cfg]:
                at = (desktop or head) if kind == "desktop" else head
                made.append(f"{attempt}-{kind}")
                src = release.checkout(path, at, made[-1])
                table = prepare(src, cfg[kind]) if prepare else cfg[kind]
                if kind == "android":
                    apk = release.build(src, table, later, kit, halt, drop=drop)
                    pristine(src, at)
                    seen = release.badging(release.run([kit["aapt2"], "dump", "badging", apk], release.environment(kit)))
                    wrong = release.built_wrong(seen, later, cfg[kind])
                else:
                    installer = release.build(src, table, later, kit, halt, read=release_desktop.readable, drop=drop)
                    pristine(src, at)
                    try:   # the installer and the app EXE the build made: one it does not hold is the build's
                        seen = release_desktop.facts(installer, release.output(src, cfg[kind], later, "exe"))
                    except ValueError as exc:
                        raise release.BuildFailed(f"빌드가 만든 설치 파일이나 앱 EXE 를 읽지 못했다 — {exc}") from exc
                    wrong = release_desktop.built_wrong(seen, later, cfg[kind])
                if wrong:
                    return f"`[release.{kind}]` 의 정식 빌드가 배포 검사에 걸린다 — {'; '.join(wrong)}"
                if kind == "desktop" and freeze:
                    freeze(installer, seen, later, at)
                try:   # this kind's checkout goes before the next one is made, forgotten only once gone
                    release.discard(path, made[-1])
                    made.pop()
                except OSError:   # a file Windows holds for a moment: tried again below
                    pass
    except (ValueError, release.Stopped) as exc:   # `BuildFailed` among them
        return f"`[release.{kind}]` 의 정식 빌드 — {exc}"
    finally:
        with release.stoppable(None):   # the cleanup runs even after the stop
            for name in made:
                try:
                    if release.place(path, name).exists():
                        release.discard(path, name)
                except OSError as exc:   # recorded, never the check's answer: a leftover folder holds no result
                    errorlog.record("release-checkout", exc, path=str(release.place(path, name)))
    return ""
