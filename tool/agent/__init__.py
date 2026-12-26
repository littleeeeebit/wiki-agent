"""agent — run a CLI agent in a checkout and stream its events.

`__all__` is the whole contract; `lint.pipeline_surface` goes red when a module
at the `tool/` root uses anything else. `ChatSession.say` streams `Event`s —
`delta`, `tool`, `approval`, `done`, `error` — each stamped with the session's
own `session_id` and `parent_id`; `ChatSession.answer` answers an approval.
"""

from .chat_local import (ROOT, SETTINGS, CodexServer, claude_usage, cli_command, codex_usage, pin_servers,
                         server_epoch, servers_retired, settings)
from .chat_events import OUTPUT_LIMIT, output_of
from .astra_guard import AstraGuard, guard
from .chat_session import ChatSession, Event, end_all, explain, oneshot, reopen
from . import antigravity, antigravity_cli, deepseek, model_profiles, read_tools
from .antigravity_worker import build_guard as build_antigravity_guard
from .antigravity_windows import recover as recover_antigravity_acls

__all__ = (
    # a session and its events
    "ChatSession", "Event", "explain", "oneshot", "AstraGuard", "guard",
    # a command's streamed output, as the record folds it
    "OUTPUT_LIMIT", "output_of",
    "read_tools",
    "model_profiles",
    "antigravity",
    "antigravity_cli",
    "build_antigravity_guard",
    "recover_antigravity_acls",
    # DeepSeek Flash on the Claude CLI: the model offered, its efforts, its endpoint
    "deepseek",
    # every provider, at server shutdown and start
    "end_all", "reopen",
    # a background thread kept to the server lifespan that started it
    "server_epoch", "pin_servers", "servers_retired",
    # finding the CLIs, and the chat's local settings
    "CodexServer", "cli_command", "codex_usage", "claude_usage", "settings", "ROOT", "SETTINGS",
)
