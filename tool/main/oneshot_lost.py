"""Plan 21c (`docs/plans/oneshot/21-switch-models-while-stopped.md`): a model turn that failed because its CLI's
provider is gone, logged out or its subscription ended, is told from any other failure by the CLI's own words.
Only a turn's failure text is read, never a model's answer, which may quote anything."""

from __future__ import annotations

import re

# What each CLI said to a turn with no login, read on 2026-12-03 with empty config folders (Claude Code 2.1.334,
# Codex 0.172): "Not logged in · Please run /login", and from both `app-server` and `exec`
# "unexpected status 401 Unauthorized: Missing bearer or basic authentication in header, url: …".
# Each is the whole failure from its start: a turn Claude refused carries its notice first and the model's answer
# after it (`ChatSession._drain`), so words an answer quotes never match.
SAID = {"claude": re.compile(r"[^\n]{0,80}Please run /login\.?"), "codex": re.compile(r"unexpected status 401 Unauthorized\b")}


def lost(text: str) -> str | None:
    """The provider a turn's failure `text` names as gone, or `None`."""

    return next((who for who, said in SAID.items() if said.match((text or "").strip())), None)


def reason(text: str, otherwise: str = "block") -> dict:
    """A stop's reason for a turn that failed with `text`: `provider` with the provider's name, else `otherwise`."""

    return {"reason": "provider", "provider": who} if (who := lost(text)) else {"reason": otherwise}
