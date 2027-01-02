"""Source extensions and test names shared by server checks and tool hooks."""

import re
from pathlib import PurePosixPath

CODE = frozenset(".py .pyi .ts .tsx .js .jsx .mjs .cjs .vue .svelte .swift .kt .kts .java .scala .go .rs .rb .php "
                 ".cs .c .h .cc .cpp .hpp .m .mm .dart .lua .sh .ps1".split())
_TEST_WORDS = frozenset({"test", "tests", "spec", "specs"})
DISABLE = re.compile(
    r"^\s*(?:@(?:Disabled|Ignore|pytest\.mark\.skip|unittest\.skip)\b|"
    r"(?:pytest\.skip|unittest\.skip|it\.skip|test\.skip|describe\.skip|t\.Skip)\s*\()"
)
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def word_tokens(text: str) -> list[str]:
    parts = re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?=[A-Z][a-z]|$)", text)
    return [p.casefold() for p in parts if p]


def is_test_path(name: str) -> bool:
    file = PurePosixPath(name)
    if any(tok in _TEST_WORDS for seg in file.parts[:-1] for tok in word_tokens(seg)):
        return True
    stem_tokens = word_tokens(file.stem)
    return bool(stem_tokens) and (stem_tokens[0] in _TEST_WORDS or stem_tokens[-1] in _TEST_WORDS)
