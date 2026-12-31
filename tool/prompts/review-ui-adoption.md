## UI adoption criteria

Open every approved and live PNG with repo_read_image or native image Read.
Inspect every post-click image and sibling route. Compare hierarchy, spacing,
typography, palette, landmarks, controls and responsive behavior at 1920x1080
and 375x812. Fixed windows retain their declared size. Allow real data and
copy to vary. Trace actions to handlers, routes, state, guards and APIs in
source. Resolve each mechanical finding against the images and diff. Missing
or unreadable evidence precludes approval.

| Grade | Criterion |
| --- | --- |
| P0 | A required mode crashes, loses data, bypasses permission or consent checks, or cannot open. |
| P1 | Material visual drift at either viewport, clipping, missing or dead interactions, incomplete tab/menu/drawer/modal click-through, static substitutes for live wiring, lost kept selectors or actions, or a shared shell/theme regression in a sibling mode. Zero skinning is allowed. Any override sheet or display: none hiding replaced markup instead of removing it is P1. |
| P2 | Minor polish with intact hierarchy, behavior and accessibility. |

Raise P1 when a new, unrequested short `fetch` request timeout or
`AbortSignal.timeout` cutoff breaks real slow endpoints or hides loading
states. Check the latency SLA against full `elapsed_ms`.

Distinguish working responsive disclosures and shared components still used
by other modes from obsolete UI hidden behind a replacement.

When `.omm/` is present, treat the `.omm` header as a map verified against the
code and screenshots; open only subtree nodes relevant to the changed views.
