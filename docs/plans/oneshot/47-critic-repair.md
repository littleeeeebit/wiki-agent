# Step 47 — Judge the outstanding repair against the reviewed candidate

A review repair changed map OCR. The preliminary diff critic blamed unrelated edits already present on the reviewed build because its only patch started at the slice base. That can also push the actual repair outside the diff limit.

Keep full-slice static safety checks. For the existing single model call during repair, use the cumulative patch since the last reviewed or measured build when that trusted build is on the candidate's ancestry inside this slice. Use the full original comparison when the anchor is missing, divergent, or unsuitable. Avoid a moving per-turn baseline. Keep initial build behavior, prior risk notes, caps, review scope and release gates intact. Do not treat an absent change as proof of success.

## No oververification or reward hacking

No new model calls, replays, verification gates, approval inference, history edits or product exceptions. Exercise one offline case where a repair follows an earlier unrelated edit. Stop on green.
