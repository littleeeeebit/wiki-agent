# Screen composition and consistency

One global choice lost the previous screen's layout whenever a person chose
another candidate. A short diff also omitted parts of long mockups. Stage 3 now
keeps a layout candidate per screen, one shared system candidate, and optional
per-screen notes. A uniform choice opens refinement directly. A single screen
can combine a different system and layout or request a specific change.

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
   Local revisions reuse untouched views. Composition and sync retry only
   critical screens once, then publish the final report on the candidate and
   round. Warnings remain visible and adoption stays available.

## No fallback and acceptance

Require complete, finished mockup sources. Reject legacy commits and redundant
requests. Never redirect composition to mix or focus. A failed alignment or
repair stops the run with reason `compose` before publishing a round. Successful
composition focuses a new candidate. Sync appends a round. Adoption exports
`design-system.json` with the approved contract and remaining discrepancies.

Run `tool/test_ui_compose.py` for lossless copying, full input, fixed windows,
critical repair, failure, sync and adoption. Run `web/tests/ui_repair_browser.py`
after the web build to verify independent picks and single-screen submission.
