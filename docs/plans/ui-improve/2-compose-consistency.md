# Screen composition and consistency

One global choice lost the previous screen's layout whenever a person chose
another candidate. A short diff also omitted parts of long mockups. Stage 3 now
keeps a layout candidate per screen, one shared system candidate, and optional
per-screen notes. A uniform choice opens refinement directly. A single screen
can combine a different system and layout or request a specific change.

Each responsive screen has independent PC and phone layout choices. The
composition request keeps PC candidates in `screens` and records only different
phone candidates in `phones`. Without an override the screen uses the same
candidate at both widths. Fixed windows have one layout. A split choice sends
both full sources and their captures to the builder for one responsive page.
The PC source is the patch target. The shared system still controls styling.

## Three checks

1. The builder separates shared tokens and shell styles from page layout.
   Marked landmarks identify navigation, header, bottom navigation and main.
   Fixed host windows use only tokens and page styles.
2. Composition copies unannotated system layouts byte for byte. Other screens
   receive their complete HTML, the anchor contract, both sets of screenshots,
   the action constraints and their own note. The first selected ordinary
   system screen supplies the contract, otherwise the first ordinary screen
   of that candidate does. Stage 4 sync takes the current screen as anchor.
3. The existing captures record computed styles and navigation at 1920 and
   375 pixels. Fixed windows participate only in palette, font and token checks.
   Local revisions reuse untouched views. Composition and sync retry screens
   with critical issues or different navigation items once. Remaining warnings
   stay visible on the candidate and round, and adoption stays available.

For each width, the original capture can identify a separate navigation
mode. At least two screens must share a menu at the anchor's navigation
selector with no destinations in common with the anchor. These screens
still share the shell layout. Compare their destinations to the rendered
peer closest to their original menu. Missing or truncated capture data
keeps the usual comparison with the anchor.

On resume, a completed composition response from the same screen and round
can be reused when its original request still matches. Revalidate its HTML,
patches and metadata against the current source before using it. Identical
target and replacement strings do nothing. Each actual edit must still
match exactly once.

## No fallback and acceptance

Require complete, finished mockup sources. Reject legacy commits and redundant
requests. Never redirect composition to mix or focus. A failed alignment or
repair stops the run with reason `compose` before publishing a round. Successful
composition focuses a new candidate. Sync appends a round. Adoption exports
`design-system.json` with the approved contract and remaining discrepancies.

Run `tool/test_ui_compose.py` for lossless copying, full input, fixed windows,
critical repair, failure, sync and adoption. Run `web/tests/ui_repair_browser.py`
after the web build to verify independent picks and single-screen submission.

### Chromium replay on 2026-12-16

The 24-screen run `ai-generation/596ca89f` had three completed candidates.
Before the fix, selecting C on the phone changed the PC selection from A
to C and submitted only candidate 3 for Freefield workflows. The same clicks
now submit candidate 1 in `screens` and candidate 3 in `phones`. Exporting
candidate C in a temporary directory produced 73 files. Both backend settings
preserved the 292 decision entries. Only the enabled setting requested
backend implementation and verification against the running API.

The recorded task behind `wiki-agent/209adb25` excluded backend changes.
Its old completion card showed a candidate picture and no iframe. Replaying
the transition from working to merged with the real merge commit of PR #593
(`32d752fb7d`) started the app automatically. The last run took 185.5 seconds
to serve, including about 136 seconds copying dependencies on this busy PC.
An earlier run exceeded the 240-second observation window. The frame measured
1920×1080 and 375×812. The result panel had equal client and scroll widths
at 1920 and 400 pixels. A PC pin on Wiki workspace retained its screen,
selector, coordinates and note after switching to phone and then New task.
The feedback endpoint returned HTTP 200 with task creation intercepted.
The local Git integration test covers creating a follow-up after merge.

### Replaying the interrupted sync on 2026-12-16

In `ai-generation/596ca89f`, candidate 4 stopped on screen 17. The first
reply targeted CSS absent from the source. Its repair contained eight
edits and one identical target/replacement pair that also named absent
CSS. Replaying the logged repair applied the eight edits without a model
call. Chromium captured 47 views across 24 screens in 363 seconds using
the repaired screen and the other saved layouts. The original captures
showed 21 main menus and two developer menus at each width. Comparing
within modes reduced four warnings to one real difference on the desktop
pose benchmark, an extra menu opener. A controlled builder test verifies
that this warning alone triggers a repair and a second measurement.

## Adoption review

The `ui_adoption` round compares computed tokens, body and heading fonts,
and navigation with the approved fingerprints at 1920×1080 and 375×812.
The anchor in `adopted/design-system.json` supplies the shared contract
and required landmarks. Fixed host windows retain their declared dimensions
and omit navigation comparisons. The kept record protects queried selectors
and consent links. A kept action should be visible and a folded action must
remain reachable. Check siblings against their own intended behavior.

Inspect differences in the paired PNGs and follow each control into live
state. Dynamic copy may differ from the sample. The reviewer assesses
visual impact without a pixel threshold. Newly added `display: none` rules
need inspection for hidden replaced markup, including rules in override
sheets. A working disclosure or an existing responsive mode can legitimately
hide controls. Leaving the old target behind a new skin blocks approval.
