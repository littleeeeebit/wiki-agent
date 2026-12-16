# Workspace acceptance, revision 3

The owner needs to find the next decision across repositories, act on it and return to active work with drafts and sessions intact.

## Ownership before wiring

- Capture the window project for Map and the empty Agent slot. Send its X-Project ticket on preview and approval. A draft uses that slot for the first turn. A started task owns its work model independently.
- Key task controls and reading preferences by owning repository, task ID and birth. A cross-project task retains its owner. Stop also requires the eligible live turn identity. Review setup adds the canonical PR number and head. Refresh replaces the same card. Only an explicit action may request Review Loop. Compare the displayed setup identity under the task and settings locks before queuing. Persist the validated reviewer only for the requested round. A conflict requires a fresh setup and another click. Research keeps its existing recovery precedence.
- Invalidate the request generation on replacement, navigation, refresh or unmount. Check owner and generation before applying success, failure or cleanup. Disable duplicate submissions in flight. Show errors and require confirmed saved values before review.
- Keep preview, selection and reasons in memory. Approval rechecks the entire selection and stores only the approved pairs and approval identity in the ordinary draft source. Serialize lookup and creation under the specification file lock. Starting remains separate. Never write documents from Map.
- Save editable reviewer and research choices only for the task repository. Fixed assignments win. Keep drafts, reading position and pane state in the mounted workspace. Preserve native phone orientation and existing update installation authority.
- Only a pending model save blocks sibling tasks. A failed save belongs to the initiating card until retry or explicit refresh. Refresh and review conflicts also reload the selected task from its own repository, even when the sidebar summary has not changed. Discard superseded reads and require another explicit start with the refreshed identity.

## Original annotations

Inspected the 21 Desktop PNGs in numerical order. Checks below record implementation evidence. Owner approval remains separate.

1. [x] Remove the desktop fold control. Keep narrow navigation.
2. [x] Group tasks by repository and state, selected repository first. Keep New task, progress, history and Review Loop accessible.
3. [x] Put destinations in ordered Features groups and remove redundant ordinary focus tabs.
4. [x] Make the project dropdown bounded, readable and keyboard accessible.
5. [x] Move window and settings actions to the brand row and theme beside the project.
6. [x] Move update offers above the active composer. Check dismissal, manual reopening and short viewports.
7. [x] Separate messages and decisions from expandable technical output in both panes.
8. [x] Show the effective model beside Send.
9. [x] Anchor model and effort controls above that trigger.
10. [x] Share the composer with Agent, omit scope and test Auto-scroll while streaming.
11. [x] Put model, actual tokens and Stop at the end of the Agent tabs.
12. [x] Remove permanent Review model settings while retaining progress and recovery.
13. [x] Derive one setup card in Agent from the associated PR and require explicit review.
14. [x] Hide pane choices on Map and return to the prior layout.
15. [x] Prevent graph label collisions and preview approved orphan links before creating a draft.
16. [x] Give Suite the entire list area until detail opens.
17. [x] Align conversation and composer widths and exercise all three pane layouts.
18. [x] Lead Oneshot with the active stage and next action. Disclose logs and measurements on demand.
19. [x] Share the sidebar mode switch and attention indication.
20. [x] Keep pending intervention and failure visible above compact expandable applied history.
21. [x] Switch Tasks and Features in place without losing selection or sessions.

## Rendered comparison

The original rail mixed destinations, tasks and a tall usage panel. The revised rail separates destinations, shows repository and status counts, and folds quota details. During inspection the window controls wrapped under the brand. Tightening the brand row kept the actions together. Dedicated Maintenance keeps both intake actions and the five-stage task header, with reference material in its drawer.

Long output previously competed with the draft and the model controls. The shared composer keeps editable host paths in the draft. The model opens above its trigger, technical output expands in place and the update offer tracks the composer. A short landscape viewport needed extra room for reading, so the compact controls share a row. Suite reclaims the detail column on close. Map prioritizes visible labels and shows approved directions before creating an unstarted specification.

Oneshot previously repeated entire instructions. It now shows three recent summaries with full records on demand. A re-review plan without changed items was mislabeled as an input request. A missing worktree also looked like a failed log read. Both states have distinct presentation now.

## Owner inspection follow-up

The owner asked for a wider reading area, modestly larger text and fewer
competing controls. The follow-up used the four December 16 desktop captures.

| Capture | Before | Check |
| --- | --- | --- |
| 163001 | Next Task appeared in the rail and a second picker | Only the rail selects desktop focus. At 1910px, both single-pane composers grow from 920px to 1440px and replies from 13.5px to 16px. |
| 163331 | Settings headings touched the previous row | General groups share one spacing rule. Labels and controls align at 1040 × 760. |
| 164320 | Workspace tabs appeared over project connections | From Task, open each secondary destination and check that only its content appears. Wiki and Retrospective keep separate drafts. |
| 164434 | Two illustrated launch panels pushed repositories down | Add a project from the heading. Start a new run from Oneshot, where each app kind has a labeled icon. |
| 173645 | Refactoring placed a detached question button above an illustrated heading. The demo kept loading history. | Select a mode with the arrow keys. Read the models and start action together. Ask in the composer and return to the same draft after switching focus. A failed history read offers a retry. |
| 173839 | Screen improvement had a separate question button and different model controls. | Compare the heading, selectors and composer with Refactoring. At 1440 × 520 both start at the heading and leave the draft input visible. |

The earlier preview supplied empty objects for architecture and screen diagnosis.
The revised preview supplies a navigable ledger diagram and a new diagnosis.
Invalid replies show a read error and retry. The diagnosis starts with the
project, steps and model controls. The question stays editable below the
diagnosis. Sending it does not start a survey.

Chromium previously reported GulimChe in Korean progress and branch text.
The original network filter did not reliably block web fonts. The repeated
check verified an empty document font set before sampling the fallback.
Across 23 populated views, CSS.getPlatformFontsForNode reported IBM Plex
Sans KR for Korean text online and Noto Sans KR on this Windows host with
web fonts blocked. Neither pass found Gulim, Dotum, Batang or Gungsuh.
Status text and specification actions that measured 12.5–13px now use the
shared 14px secondary size. A screenshot alone cannot identify a typeface.

Replaying a Map approval exposed a stale card when two specifications
occupied the same position in Next Task. The card now follows the block's
specification ID. Opening the returned draft shows Start. Switching back
to the task with a PR restores its own card. Leaving a source preview for
Wiki also closes it and discards late results.

## Reading in Together

The owner follows either stream while reading earlier output in the other.
The existing window-local reading map holds scroll positions only while
following is off. Conversation uses its repository and focus draft key.
Agent keeps its task key. A switch restores the corresponding position.
Successful context resets resume following for that key. Observers belong
to the mounted viewport and stop on owner changes. No server request or
durable preference is involved.

| Capture | Before | Check |
| --- | --- | --- |
| 182231 | At desktop size the left composer measured 170px and Agent measured 154px. Only Agent had a checkbox. | At 1915×891 both measured 170px and started at y=709. Conversation held 120px across streaming, a focus switch and completion. Agent stayed at 90px in the interactive sample until following resumed. |
| 182543 | Plain mode radios gave no visual clue to the differences between modes. | Three illustrated choices respond to arrow keys. Both columns ran from y=177 to y=475 at 1915×891. At 360px with a 20px root size each description wrapped beneath its title. |

## Reproduction and limits

- Build with `npm --prefix web run build`. Run `python web/tests/workspace_browser.py` for streaming, stale review, two approved links, history and populated Maintenance. Add `--preview` for two loopback URLs. The built frontend uses a temporary Map repository and synthetic work and PR data. Review returns a conflict. Other consequential operations are disabled.
- The task, desktop, mobile, window project and Oneshot browser scripts cover both themes, pane retention, two windows, provider controls and stage interactions. The rail checks exercise widths from 360 to 2560 CSS pixels. Portrait and graph layout run separately.
- On Windows, after building the frontend and the checkout's debug host, run `pwsh -NoProfile -File web/tests/workspace_desktop.ps1`. The earlier capture timed out on close and is excluded from shutdown evidence. Tracing the Python process showed idle workspace streams waiting for their 15-second heartbeat beyond the host's 10-second grace period. Shutdown now wakes those readers. The test waits for account detection in Settings, dismisses the update offer without installing, and opens a second workspace. It checks the running revision and served script hash, a live server after the first window closes, zero exits for both processes after the last window closes and refusal of a new connection. The repair handoff records the build and results.
- The disposable Android emulator exercised native portrait and landscape selection. Browser fixtures cover the paired layout and reduced viewport. No live phone tunnel or real review was used.
- The isolated specifications and loop tests exercise approval replay, changed documents, repository ownership, setup invalidation, simultaneous starts and queue recovery. The application owns the publication gate and final verification.
