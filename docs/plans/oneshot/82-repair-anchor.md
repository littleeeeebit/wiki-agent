# Step 82 — Give the worker the same repair base the server uses

A worker was asked to list committed files since “the repair anchor” in a prompt containing multiple possible heads. No anchor was identified. It included changes from the preceding repair and spent a new turn correcting only its report.

Whenever a real repair requests a diagnosis, give the worker the authoritative base for owns_touched explicitly, adjacent to the instruction. Use the same base selection as validation, including intervening contract commits. A continued turn counts earlier commits since that base. A previous failed attempt, the RRSI reference and the original test pin cannot override the base. Cover initial, retry and in-turn steering paths through shared code. Keep fallback paths with no available build usable. Never guess a hash, certify a worker report automatically, drop a changed path or loosen validation. Do not create another Git traversal beyond the existing base resolution, duplicate ancestor logic, expose owner data or grow the request with unrelated history.

Use one small offline case showing two plausible bases and the selected one in the instruction. No additional worker turns, live work, oververification or reward hacking.
