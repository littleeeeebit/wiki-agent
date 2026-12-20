"""Search the filtered AppContainer tree when Git cannot open the Windows null device."""

from collections import deque
import re
import sys
from pathlib import Path

CLASSES = {
    "alnum": "A-Za-z0-9", "alpha": "A-Za-z", "blank": r" \t", "cntrl": r"\x00-\x1f\x7f",
    "digit": "0-9", "graph": "!-~", "lower": "a-z", "print": " -~", "punct": r"!-/:-@\[-\x60{-~",
    "space": r"\s", "upper": "A-Z", "xdigit": "0-9A-Fa-f",
}


def matcher(flags, pattern):
    mode = next((f for f in reversed(flags) if f in ("-F", "-E")), "")
    if mode == "-F":
        pattern = re.escape(pattern)
    else:
        if not mode:
            # Basic expressions escape grouping, alternation and repetition operators.
            pattern = re.sub(r"\\.|\[[^]]*\]|[+?(){}|]", basic, pattern)
        pattern = re.sub(r"\[:([a-z]+):\]", character_class, pattern)
    if "-w" in flags:
        pattern = rf"(?<!\w)(?:{pattern})(?!\w)"
    return re.compile(pattern, re.I if "-i" in flags else 0).search


def character_class(match):
    if match[1] not in CLASSES:
        raise ValueError("invalid character class")
    return CLASSES[match[1]]


def basic(match):
    token = match[0]
    if len(token) == 1:
        return "\\" + token
    return token[1:] if token.startswith("\\") and token[1] in "+?(){}|" else token


def lines(path, flags, search, before, after, previous):
    name = path.as_posix()
    found = False
    with path.open("rb") as stream:
        binary = b"\0" in stream.read(8000)
        if binary and "-I" in flags:
            return False
        stream.seek(0)
        pending = deque(maxlen=before)
        until = 0
        for n, raw in enumerate(stream, 1):
            text = raw.removesuffix(b"\n").decode("utf-8", "surrogateescape")
            hit = search(text)
            if hit and binary:
                print(f"Binary file {name} matches")
                return True
            if hit:
                separate = n - len(pending) > until + 1 if found else previous
                if separate and (before or after):
                    print("--")
                until = n + after
                found = True
                for line in pending:
                    print(line)
                pending.clear()
            sep = ":" if hit else "-"
            line = name + sep + (f"{n}{sep}" if "-n" in flags else "") + text
            if n <= until:
                print(line)
            else:
                pending.append(line)
    return found


def main(flags, pattern):
    sys.stdout.reconfigure(encoding="utf-8", errors="surrogateescape", newline="\n")
    try:
        search = matcher(flags, pattern)
        before = after = 0
        for i, flag in enumerate(flags):
            if flag in ("-B", "-C"):
                before = int(flags[i + 1])
            if flag in ("-A", "-C"):
                after = int(flags[i + 1])
        found = False
        for path in sorted(Path().rglob("*"), key=Path.as_posix):
            if path.is_file():
                found |= lines(path, flags, search, before, after, found)
        return 0 if found else 1
    except (OSError, ValueError, OverflowError, re.error) as exc:
        print(f"fatal: {exc}", file=sys.stderr)
        return 128


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:-2], sys.argv[-1]))
