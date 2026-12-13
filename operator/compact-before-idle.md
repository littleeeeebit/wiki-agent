---
scope: operator
severity: contract
repeat: rule
triggers: ["\\A(?!\\s*<)[\\s\\S]*?(/compact|compact.{0,10}(해|할|하기|전|문턱|window)|퇴근|토큰.{0,8}(아끼|절약|절감|많이|줄)|자리.{0,6}(비우|비울)|(한|두|세|네|몇|\\d+)\\s*시간.{0,10}(뒤|후|있다|이따).{0,10}(돌아|올게|오겠|복귀)|점심.{0,10}(먹고|다녀).{0,6}(올게|오겠|와서)|내일.{0,10}(이어|계속|마저))"]
slots: []
sources: []
sources_withheld: true
links: [hooks-fail-open, measure-after-the-last-change]
---

# Compact before stepping away, and know where the session compacts

Rule. When the person says they are leaving a session for more than an hour,
tell them to run `/compact` first. The prompt cache lives for one hour, and a
session that comes back cold writes its whole context again — up to 967K
tokens measured — where a compacted one writes about 55K. This PC compacts on
its own at 400K tokens: Claude's `autoCompactWindow` and Codex's
`model_auto_compact_token_limit`, both set by
`python tool/setup_agents.py --compact-window <tokens>`. wiki-agent does not
create automatic idle model turns; old `keep_alive` adapter entries have no
effect.

What goes wrong. A session left over lunch and picked up again cold costs as
much as the whole conversation so far, and a session that never compacts reads
its full context on every turn.

Why 400K. Replay across two projects chose 400K over 200K–600K for ~70% of
200K's token savings at a third of its added compactions.

Why the trigger skips `<`. Harness rows such as `<task-notification>` and
commands such as `diskpart` `compact` open with `<` or name disk compaction,
not a user stepping away.
