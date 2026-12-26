"""Leaf refusal types for server-side format, metadata, and git-hygiene checks.

Zero internal imports so `oneshot_omm_triage`, `oneshot_answers`, `oneshot_contract`, and `oneshot_build`
can share these types without circular dependencies.
"""


class ProtocolRefusal(ValueError):
    """A server-side format, metadata, or git-hygiene refusal that target-repo deep search cannot solve."""


class ProtocolWhy(str):
    """String carrier for a `ProtocolRefusal` through `judged_turn` (preserved by `type(why)(...)`)."""
