---
colors:
  ground: "#f5f4f1"
  ink: "#16181d"
  panel: "#ffffff"
  chip: "#ecebe6"
  rule: "#e6e3dd"
  edge: "#d9d6d0"
  ink-soft: "#4a5058"
  ink-faint: "#878d95"
  ok: "#3f6b8f"
  wait: "#8f5410"
  warn: "#a83a2c"
  add: "#2f6b4f"
  del: "#a83a2c"
  st-draft: "#6b7078"
  st-work: "#1f6cb0"
  st-review: "#7b52a4"
  st-ready: "#1d7d3e"
  st-queued: "#006669"
  st-stop: "#ba2b2e"
  progress: "#2b3a67"
  map-doc: "#878d95"
  map-page: "#3f6b8f"
  map-module: "#b9b3a4"
  map-decision: "#d9d6d0"
  map-ladder: ["#2b3a67", "#3f6b8f", "#6b8ea3", "#93a8ac", "#b9b3a4"]
  dark:
    ground: "#14161a"
    ink: "#eceae5"
    panel: "#1c1f25"
    chip: "#232830"
    rule: "#262b32"
    edge: "#2e333b"
    ink-soft: "#a8aeb6"
    ink-faint: "#6f757d"
    ok: "#7fa9c9"
    wait: "#e0a458"
    warn: "#d9705e"
    add: "#7fbf9a"
    del: "#d9705e"
    st-draft: "#8a9099"
    st-work: "#6db6ff"
    st-review: "#c49bf3"
    st-ready: "#6fc884"
    st-queued: "#65d2d2"
    st-stop: "#ff7c75"
    progress: "#a9b8e8"
    map-doc: "#6f757d"
    map-page: "#7fa9c9"
    map-module: "#8a8577"
    map-decision: "#3a4049"
    map-ladder: ["#a9b8e8", "#7fa9c9", "#6b8ea3", "#5d7275", "#6b665b"]
typography:
  sans: '"IBM Plex Sans KR","Pretendard","Noto Sans KR","Apple SD Gothic Neo","Malgun Gothic","Segoe UI Variable","Segoe UI",system-ui,sans-serif'
  heading: '"IBM Plex Sans KR","Pretendard","Noto Sans KR","Apple SD Gothic Neo","Malgun Gothic","Segoe UI Variable","Segoe UI",system-ui,sans-serif'
  mono: '"IBM Plex Mono","JetBrains Mono","Cascadia Mono",Consolas,Menlo,"Liberation Mono","DejaVu Sans Mono","Courier New","IBM Plex Sans KR","Pretendard","Noto Sans KR","Apple SD Gothic Neo","Malgun Gothic","Segoe UI Variable","Segoe UI",system-ui,sans-serif'
  scale:
    title: "heading 22px / 720"
    pane: "heading 14px / 600"
    label: "heading 11px / 600"
    body: "sans 15px / 400"
    control: "sans 15px / 550"
    code: "mono 12px / 400"
    status: "sans 13px / 400"
    meta: "mono 10.5px / 400"
    question-title: "sans 16px / 600"
    question-detail: "sans 14px / 400"
spacing:
  unit: "0.25rem"
  steps: [2, 4, 6, 8, 12, 16, 20, 24, 32]
  rail: "268px"
  header: "72px"
  tabs: "38px"
  control: "40px"
  single-pane-through: "1100px"
rounded:
  radius: "12px"
  sm: "7px"
  lg: "22px"
components:
  - Rail — project destinations, tasks, review summary, loop picker, mode and theme
  - Workspace — project picker and conversation, together and task tabs
  - Task — changes, agent, review history and desktop terminal
  - 답 — 진행 (검색 → 그래프 확장 → 답변 → 게시) · 멈춤 · 근거와 판단 보기 (펼침)
  - 지도 — 층 토글 · 찾기 · 되돌리기 · 지표 한 줄 · 옆 패널 · 이번 질문 경로 층과 경로 목록
  - 모달 — 설정 (일반 · 연결 · 질문 (Jev) · 리뷰) · 리뷰 루프 PR 고르기 · 연결 확인
  - 빈 상태 (면마다 하나)
  - 창 전환 — [유지보수 · 원샷]; 결정을 기다리는 원샷 실행이 있으면 `wait` 점
  - 원샷 창 — 실행 목록 (진행 중 · 끝남) · 단계 (시작 · 요구 · 백엔드 · 화면 · 마무리) · 지금 단계의 일
---

# DESIGN — Screen values for this repository

## Desktop preferences and preparation

Settings and Updates open as separate, reusable native windows on the existing
server. Settings uses a compact category rail and aligned controls. Preparation
shares its account, prerequisite, service-key and import panels with Settings;
Claude, Codex and GitHub have independent readiness and login controls. Project
paths belong to the later project connection screen, not preparation.

These windows belong to the local machine and its existing CLI accounts. They
never select a project or copy credentials. Project-bound requests retain the
window's captured project ticket. Each mounted screen and refresh owns a
generation; retired responses cannot change its state. Persisted settings are
written only by explicit saves or clearly labelled immediate controls. Other
windows re-read global settings after a save; their project selections survive.

Updates explicitly reports the installed and published versions, including an
up-to-date result, and displays release notes grouped by version. Existing
signature verification, failure recovery and coordinated shutdown remain the
installation boundary. Keep the current palette and type scale.

These are the same values as the tokens in `web/src/index.css`. If the two diverge, this file is the reference for comparison.

## Screen List

```
누가:   이 위키로 여러 저장소를 굴리는 한 사람
하려고: 다음 작업을 명세로 정하고, 맡기고, 리뷰를 돌려 머지한다
성공:   레일만 보고 사람이 할 일을 알고, 한 번 눌러 그 자리로 간다
```

The main workspace puts the current project and the conversation, together and
task tabs in one header. The task pane has its own agent, review and desktop
terminal tabs. Selecting Together gives the conversation and task panes a
1.1 to 1 width ratio. Switching panes retains drafts and running sessions.

The desktop rail stays open. New window, Check for updates and Settings sit
beside the brand. Theme sits beside the project picker. The shared Maintenance /
Oneshot switch heads navigation, followed by Tasks / Features. Tasks shows New
task, the selected repository first and expanded, independent repository and
status disclosures with counts, direct PR history and the Review Loop picker.
Rows show the PR, round and waiting state when known. Features lists Project
connections, Next task, Screen improvement, Refactoring and Plan. More starts
closed and contains Wiki, Map, App architecture, Suite and Retrospective.
Selection uses 15% accent and hover uses 8%.

Conversation and Task use the same flexible column for messages and input,
with 16px side insets and a 90rem maximum. Paragraphs wrap within 78em.
Body and draft text use 1rem at normal spacing. Together lets both columns
shrink independently. The desktop sidebar handles focus selection. Narrow
windows and the dedicated Maintenance drawer keep their own focus controls.

Wiki and Retrospective open alone even from Task. Project connections, Map,
App architecture and Suite also omit the workspace tabs. Selecting a task
restores the workspace. Project connections places one folder action beside
the heading. The repository list follows directly below the connection counts.
Screen improvement opens with the project, steps and diagnosis model.
Refactoring opens with the project, mode and survey, work and review models.
Each mode pairs its own illustration with a named radio and a short description.
The choices align with the model panel and stack above it in a narrow pane.
Both use the same heading and model controls. The conversation composer
stays below the form and keeps a separate draft for each focus. An empty
history opens at the top of the form. A failed history read offers a retry.
A successful refresh cannot clear an error from a separate action.
Settings separates groups by 20px and aligns General controls in a single column.
Map replaces the pane tabs with a return action that restores the prior split.
Prioritize selected and matching labels as space changes. Connect orphan
documents previews directed links for the current project. Approval rechecks
the selected document revisions and saves one unstarted specification for
that selection. Start stays separate. Suite reserves a detail column only
while a run is open, with inline detail on small screens.

Local windows at 1100px or narrower show one pane and bottom navigation.

Paired phones use focused portrait views and a compact PC-style landscape workspace.
In APK 0.1.3, the native overflow menu explicitly selects Portrait or Landscape.
One saved choice owns both the requested Activity orientation and the web layout.
Neither sensors, the system auto-rotate setting nor viewport shape choose the
mode; both menu choices remain enabled. The former web three-pane preference
is ignored. A shared 48px header names the project or task and keeps Settings
and the native menu reachable. Conversation offers Map there.
Portrait uses a bottom navigation row with safe-area padding. Landscape shows a 180px task rail,
conversation (`1.1fr`) and selected task (`1fr`) simultaneously below the shared
header. List (`목록`) folds the rail; Together, Conversation and Task
(`함께`, `대화`, `작업`) choose both content panes or one focused pane without
discarding drafts. Each pane retains its own compact focus/tabs row, options
disclosure and composer. Only remote clients enter this landscape layout; local PC windows
retain their existing columns, breakpoints and controls, even when wide and
short. Pane headers and the rail's duplicate app title disappear; panes stay
mounted. The browser companion has no native screen-rotation control.
The model name opens its controls above Send. Token usage stays beside the task
model label. Specification details, editing, start/reopen controls and planning
questions live in Next Task, with the Korean overlay over generated requirements.
CLI quota windows live at the bottom of the task rail. The diff starts
collapsed on phones. Stop and session permission revocation stay reachable
while applicable. The settings gear opens the desktop preferences window.

Conversation and Agent share a draft, model and effort picker design. Each
keeps its own text. Only Conversation has document scope. The paperclip in
corrections 7 and 10 adds an editable, removable path to the message. A phone
also refers to files accessible on the host PC. Send, steer and queue carry
only text and retain existing read permissions. Historical attachments keep
their previews. Update offers sit above the visible composer, including its
path controls, and follow viewport and keyboard changes. Escape or × dismisses
that offer until a manual check or a distinct offer.

In Together, both composers start at the height of the Conversation composer.
They share a 44px control row and grow independently as drafts and references
change. Each has an Auto-scroll control that starts on. Turning it off preserves
the reading position through streaming and pane switches. Conversation remembers
the repository and focus, Agent the task. Turning it on follows the latest output
immediately. A new conversation starts with following enabled.
Work model, tokens and Stop end the task tabs.
After PR association one Agent card shows reviewer and research assignments.
Fixed assignments stay locked. Editable choices save to the task repository.
Start review requires an explicit click and a fresh server identity. A stale
selection refreshes the card and requires another click. Only the requested
round keeps its validated reviewer. Review holds progress and recovery.

## Maintenance window

```
누가:   메인 앱을 쓰다가 wiki-agent 자체를 고치려는 주인
하려고: 본 문제나 새 기능을 명세로 만들고, 고친 것을 메인에서 겪어 본 뒤 머지한다
성공:   작업을 고르면 다섯 단계 중 어디인지와 다음에 누를 곳이 맨 위에 있다
```

The second window (`wiki-agent 유지보수`, docs/plans/maintenance) has its own
layout: two columns of task-first work, with the conversation demoted to a drawer.

| Area | Position | Why there |
| --- | --- | --- |
| Rail | Left `268px` | `[문제 고치기]` (primary) and `[기능 추가]` on top. Tasks grouped by stage: 멈춤, 머지 가능, 메인 확인 대기, 리뷰 중, 구현 중, 명세 대기. The main app's branch and commit (or the fix it is trying) at the bottom, then the update offer, which goes only as far as the `main` commit the main app last started on, then CLI limits |
| Task | `1fr` (`1.2fr` with the drawer open) | The stage stepper 명세─구현─리뷰─메인 확인─머지 and one `다음` line with that stage's button; from 리뷰 on it holds `[메인에서 확인]` and the verdict history. Then [Agent · Review] |
| 참고 drawer | Right `1fr`, closed by default | `[참고 ▸]` in the task header opens it: 명세 작성 and 위키 focuses, map, structure, suite. An entrance opens it on 명세 작성 with its text filled in |

`메인 확인` is optional (dashed) for a feature and required for a problem fix,
whose merge waits for `해결됨` on the head the review allowed. The window has no
mode switch, project picker, document scope, connection badge,
or 다음 작업/리팩터링/회고 focuses.

In the main window, the main-verify card floats at the top centre over every
screen, oneshot included, and asks about running work before the checkout moves.

## Oneshot window

```
누가:   한두 문장으로 새 저장소를 시작한 주인
하려고: 실행이 지금 어느 단계인지, 내가 정할 것이 있는지 보고 그 자리에서 정한다
성공:   실행 목록에서 기다리는 실행을 바로 찾고, 고르면 전체 단계와 지금 할 일이 한 화면에 있다
```

Maintenance (the three columns above) is for keeping and extending existing
repositories; a oneshot run, from its sentence to its pull request, has its
own window. The two windows sit in one app window and both stay mounted, so a
stream or a draft in one survives a look at the other. The switch
`[유지보수 · 원샷]` sits at the top of both sidebars and carries a
`wait` count of the runs that need the owner: a decision, or `[재개]` after a
stop. Show the current stage and next action first. Applied history shows
three newest excerpts with outcome and affected count. Expand for original
instructions and identifiers or reveal older records. Keep pending requests
and errors visible. The URL
fragment holds the window and the run (`#oneshot/spec:<repo>`,
`#oneshot/run:<id>`, `#oneshot/new`), so the browser's back works and going
back to the oneshot window reopens the run last shown. New run opens the
start form in Oneshot. Browser, phone and monitor icons accompany the three
app choices. A compact Start action follows the required selections.

The window is laid out for 1920 × 1080 first. Two columns: the run list
(`17rem`) and the run.

| Area | Where | What |
| --- | --- | --- |
| Run list | Left | Three groups: `결정이 필요한 것` (label in `wait`), `도는 중`, and `끝남` folded. Each row: name (code) with `n/18`, then the stage, or `멈춤 · <stage>` in `wait`. No dots or bars: the group says what the row needs |
| Header | Top of the run | Name (code, 17px), the sentence, the run's models at the right with the model each stage last ran on folded under them, and the spine: the run's stages (eighteen; an Android run adds the phone round before R3) as ticks under five phases — filled behind, solid now (`wait` when it needs the owner, `progress` when it runs), outlined ahead where the owner decides |
| Lead | Top-left of the stage | Stage name (20px) with a badge — `멈춤` and `결정 필요` in `wait`, `진행 중` in `progress` — and one line on what the stage does |

Each stage takes the layout its work needs rather than one shared column:

| Layout | Stages | Shape |
| --- | --- | --- |
| Split | Conversation, R1–R3, board, bootstrap, working stages and their stops | The work on the left, what it makes or rests on in a `34rem` side (`24rem` under 1500px), each scrolling on its own. The conversation fills the height with its answer box at the bottom beside the requirements and stack it gathered; a gate sheet reads wide beside its decisions; the board's columns sit beside the first screen they make; a working stage is followed beside its record (below) |
| Compare | Intent, environment card | Two blocks side by side: the owner's sentence in large type beside what the agent understood; the card beside what confirming it makes outside |
| Top | A run before S2 that stopped, summary | One column under the lead, `60rem` at most; the summary's stat tiles and gate table take `72rem` |

A stage that runs on its own is followed, never hidden behind a sentence. On the
left, `지금` says what runs (a work turn or a single model call), on which host and
for how long, with a `progress` dot; under it the run's worktree turns stream as
maintenance shows a task's, the server's instructions folded and the last six
turns open. The side, `기록`, holds the tries against the server's caps (attempts,
review refusals against the Review Loop's round cap, critique rounds), the
contract test count and the spend, then every review and critique, the latest
open, each finding with its severity and place. A stop puts its reason and
`[재개]` above the same screen, so why it stopped is read off what happened. A
finding is not waiting on the owner: the worst severity is `warn`, the rest step
down in ink, and `wait` stays off this screen.
| Centre | Start form | The form alone in the middle of the empty window |

A decision that sends (`제출`, `보드 제출`, `맞다`, `확정하고 만들기`, `재개`) is
the `wait` button at `36px`; in a split side it stays at the bottom while the
rest scrolls.

Under 1100px the run list becomes a drawer behind `실행 목록` (Escape and the
scrim close it), the models leave the header, and a split's side goes under
its work so the window scrolls as one. Measured on 2026-11-12 at 1920, 1440,
1000 and 400px on every stage: no horizontal overflow.

The window adds no type levels beyond the lead's 20px: label for phase, group
and side names, body for the sentence and stage line, code for run names and
ids, meta for counts.

## Color

Neutral background with two accent colors. Selected by the user on 2026-09-25.

- `ok` Blue is for selected items and clickable items — focus, citations, primary buttons, active sessions
- `wait` Amber is only for writing that is waiting for a person — approval cards, allow buttons, dots in the task tree waiting for approval. Since it is the thing to find first when returning after looking at another window, it is the only warm color on the screen. If used elsewhere, it loses its purpose

`warn` is used only for failure. A disconnected state is a state, not a failure, so it is `ink-faint`.

`add`·`del` are used only for the `+`·`-` lines of a patch. Since it is a direction, not a state, values like `ok`·`warn` are not used — deleted lines are not errors.

Dark is the default. Light is selected in the general Settings window and remembered per machine.

Landscape workspace controls fill only the selected mode with existing `primary`
and use `primary-foreground` for its label. The user chose Filled blue over
Blue outline on 2026-10-03. This changes emphasis, not the established palette. Browser-measured
label contrast is 7.26 in dark and 5.66 in light; the outlined candidate is
6.62 and 5.66. No desktop colour or token changes.

All accent colors exceed WCAG AA against the backgrounds and cards of both themes. The measured contrast is 6.6–8.3 for dark and 5.1–6.1 for light.

### Specification Status

The six `st-*` are used only for task dots on the rail and the status phrase in the right header (`phase` of `web/src/lib/tasks.ts`). On 2026-09-26, the user chose "vivid" — it is the side where the six are distinguishable even at 8px dots.

| Token | Status | Light Contrast | Dark Contrast |
| --- | --- | --- | --- |
| `st-draft` | Done | 4.53 | 5.13 |
| `st-work` | In Progress | 4.98 | 7.69 |
| `st-review` | PR · Waiting for Review · Review Rn · Fixing Rn | 5.33 | 7.33 |
| `st-ready` | Mergeable | 4.71 | 8.07 |
| `st-queued` | Waiting for Merge | 6.15 | 10.66 |
| `st-stop` | Stopped | 5.50 | 6.60 |

Contrast is the lower of the background or card. The OKLab distance between the seven including `wait` has the closest pair at 0.109 for light (Done–Waiting for Merge) and 0.102 for dark (Mergeable–Waiting for Merge). The candidate "subtle" was rejected at 0.075 because In Progress, Review, and Done were confusing at small sizes, and the candidate using the app's existing accent colors (`ok`·`add`·`warn`) as is was rejected because In Progress and Waiting for Merge were too close at 0.057 in light mode.

The dot for a task waiting for approval is `wait` instead of the status color. What a person needs to do takes precedence over status.

### A question's run

No new colours (Jev stage 9, 2026-09-27). Every state is also a mark and a word, so none rests on colour: the stepper is `✓` passed, `●` now, `○` to come; evidence support is `✓` supported (`ok`), `?` unverified, `≠` conflict, `!` untrusted, `·` not cited (all `ink-soft`). `warn` stays for failure only — a cancelled run is `⏹ 멈춤` in `ink-soft`, since stopping is a person's choice, not a fault. On the run's map layer a seed is the large dot, a bridge the dashed one, cited evidence the outlined one, said in a legend above the path list.

### Oneshot progress

`progress` is indigo, used only in the oneshot window: each run row's 2px bar
and the current stage's `●`. It sits apart from `ok` blue, so how far a run
has come never reads as something to press; `wait` amber still marks a run or
stage waiting for the owner, and a stopped run says `멈춤` in `wait`. The user
picked indigo over the shared blue and a neutral ink on 2026-11-11. Contrast
of the mark on its highlighted row is 9.24 in light and 7.55 in dark; the bar
on its track is 7.61 and 6.48.

### Map

The map follows the app tokens (`web/src/graph/map.css`). Repository documents are neutral (`map-doc`), and only injected knowledge pages are colored `map-page`. Module pages are dashed, and decision records are small and light. Hub rules go from dark to light in layer ladder `map-ladder` 1–5, and rules that do not apply to this repository are faint and dashed.

## Typography

The brand uses the heading family with tracking of −0.055em. The orbit mark
is 33px square. Navigation labels use 16px text and the default body line
height is 1.55. Numeric columns use tabular figures. Headings, form controls
and prose share the Korean sans family. In code and terminal output the
monospaced faces fall back to that family for Hangul. Check rendered glyphs
with external fonts blocked, since the computed CSS stack alone cannot
identify which face drew the text.

| Stage | Value | Use |
| --- | --- | --- |
| title | heading 22 / 720 | App name |
| pane | heading 14 / 600 | What the pane is currently — focus, task name, document title in map panel |
| label | heading 11 / 600 | Section name — To-Do · In Progress · Done on the rail, specification, General · Connection · Review in settings, table headers |
| body | sans 15 / 400 | Instructions and empty states. Conversation, task text and drafts use 1rem. |
| control | sans 15 / 550 | Clickable or selectable items, single-line descriptions, status sentences |
| code | mono 12 / 400 | Paths, task · repository names, tool lines, approval content, code within answers |
| status | sans 13 / 400 | Task state, progress, conversation cost, PR and round |
| meta | mono 10.5 / 400 | Compact figures, branches and map metrics |
| question-title | sans 16 / 600 | Questions and option titles |
| question-detail | sans 14 / 400 | Descriptions, chapter navigation and question actions |

sr-only labels (project, model, inference intensity) are measured at the browser default of 16px, but since they are not visible on screen, they are not counted in the stages.

## Spacing

Question cards use a reading scale separate from compact tool chrome:
16px questions and option titles, 14px descriptions, line height 1.5 or more,
16px card padding and 24px between chapters. Native radio and checkbox
controls retain keyboard navigation. Examples use Markdown and fenced text
sketches. The existing user-selected palette remains the reference.

The task pane shows actual Git changes with additions and deletions, refreshed
every second while running. Its disclosure starts collapsed and stays above the
tabs across transcript scrolling and tab changes. The expanded preview scrolls
within its own bounded area. A compact rail disclosure shows each CLI's reported quota
windows separately, including five-hour and seven-day limits, with an absolute
reset date and time. The task tabs show input and output tokens. Connection
setup duration and connection labels are omitted; unavailable quota values remain
explicitly unavailable. Compaction starts and finishes appear in the transcript;
an ongoing agent compaction also has a visible status above the reading area.

The expanded code-change disclosure lists all modified files, with a second
disclosure per file for its own diff. Paths use code type, controls use the
control stage, and additions/deletions retain `add`/`del`. The list remains
within 35dvh and an expanded patch within 25dvh. Task model options include
FAST OFF by default, with an explicit switch state and provider support hint.
The center pane's App structure tab shows the selected repository's local
`.omm` diagram, module selector and source inventory. Missing documents offer
an explicit Add .omm action; the repository name stays visible above it.
Diagram-loading errors offer a screen reload. Diagram surfaces remain neutral;
selection and enabled FAST use the existing blue interaction token. Diagram
text and source inventories use the code stage. Diagrams fit the available
width initially; natural-size mode scrolls within the container. No separate
dashboard is added.
The user chose the outlined blue FAST ON state on 2026-10-04. Browser-measured
label contrast is 6.27 in dark and 4.50 in light; the filled alternative is
7.26 and 5.66. The palette and semantic roles remain the same.

The default control target is 40px. Navigation rows are 46px tall. Question
actions are at least `44px`, and option cards grow with their descriptions.

The mobile companion reuses the established palette and type families. Reading
text and inputs are 16px on phones; touch controls have at least 44px hit areas.
The shell uses the dynamic viewport and safe-area insets. Pane navigation keeps
conversations mounted so switching views does not stop their streams. Settings
includes desktop-owned pairing controls and a locally rendered 232px QR code
with four modules of quiet margin. The QR stays black on white in both themes
for scanning, and encodes the same single-use pairing link. The phone sees
connection guidance for the single-view layout. The install card
uses the existing blue primary action selected by the user on 2026-10-03;
no new palette.

Desktop Mobile settings orders onboarding as 1. Install Android app, then
2. Connect to PC. Each has a separately labelled 232px black-on-white QR with
four modules of quiet margin. The installation QR opens a download page and
contains no pairing secret. The phone page uses 16px reading text, one 22px
heading and one 48px blue download action inside a 384px maximum-width panel.
The existing dark panel, ground, ink and muted ink values are reused.

The Android shell has one native bootstrap screen before the shared companion:
Scan connection QR (`연결 QR 스캔`) is primary, Clipboard link
(`클립보드 링크 연결`) is its fallback. After connection, a 44px native overflow
target replaces the former 56px toolbar. Its menu offers QR scanning, clipboard
connection, reload and both screen modes. A one-way public DOM layout hint
reserves that target in the shared header and applies the explicit screen mode;
it exposes no JavaScript-to-native bridge or pairing data. The app retains
the existing palette and release signing key.

On 2026-10-03 browser checks measured 595px of task reading space at 400×800
in portrait. The landscape follow-up replaced the rejected one-pane side-navigation
model with simultaneous task list, conversation and task panes. At 844×390,
their measured widths are 180px, 347.80px and 316.20px; all start below the
48px header and both composers end at the viewport bottom. At 740×320,
both content panes still exceed 260px. Secondary controls remain disclosed;
unused reading space stays empty rather than becoming another status dashboard.
The local PC geometry matched the before-change baseline at 1440×900,
1440×390, 1200×390 and 1100×800. These measurements do not cover actual screen
rotation, real keyboard behavior or native overflow taps on a physical phone.

The task-monitoring update on 2026-10-03 keeps the established palette and type
scale. At 1440×900 the rail footer ends at y=900, its padding is 12px, and the
fixed diff summary uses 12px by 20px padding with 12.5px control text. Measured
summary contrast is 13.73 in dark and 17.76 in light. Desktop geometry remains
the same at the four sizes above; the folded 52px rail opens quotas in a bounded
240px popover. On a 400×800 phone the requested fixed diff disclosure consumes
45px, leaving 550px for the task transcript. Both task and mobile browser checks
pass without horizontal overflow. No new palette choice is introduced.

## Overview site

`overview.html` and the eight pages under `overview/` are what a Korean
developer opens from a community link. The user rejected the earlier tabbed
page on 2026-10-26 — no build-up, Korean nobody speaks, every pipeline mixed
together, the install guide buried — and chose this shape:

- One story page told in date order (the real problems, then what was built
  for each), five pipeline pages (① rule hooks, ② specs and delegation,
  ③ review loop and merge, ④ asking the wiki and Jev, ⑤ retrospective and
  self-improvement), a usage page and an install page. Every page shares
  `overview/site.css`.
- Usage and install never share a page (the user's call, 2026-10-28). Usage
  (`guide.html`) is what to type where, the answer that comes back, then
  "이럴 땐 · 이렇게" rows; install (`install.html`) is every setup step. The
  install page is also the Korean copy of the people-facing parts of
  `docs/chat-setup.md`, `docs/hooks-setup.md` and `docs/mobile.md`, because
  the README linked readers into English documents they would not read; those
  three documents say so and change the page with them.
- A two-column PC layout: prose on the left, the capture, terminal output,
  table or note it talks about on the right (`--split: 1fr 1.25fr`, one
  shared gap). Every block starts on the same left edge as the top bar, and
  every pair splits on the same line, so the eye never hunts for where the
  text went. Step flows and capture strips run the full width below. A
  section with no picture sets its paragraphs side by side on the same
  split. Under 1280px flows turn vertical; under 960px everything is one
  column. The earlier single 38rem centred column was dropped on 2026-10-26:
  the user read it as a phone layout stretched across a PC screen.
- Polite plain Korean (해요체). Jargon is explained where it first appears.
- Real material only: app captures from a demo server seeded with this
  repository's own conversations (translation on, no other repository
  visible), real hook output, the real five rounds of one review loop, the
  real line counts when refactoring began. Nothing invented to fill space;
  a usage example that is not a verbatim record says 예시 under it.
- PC first — the user named 16:10, 16:9 and 21:9, nothing tuned for 4:3 or
  5:4 — and a phone still reads it.

Type: Pretendard for body and labels, Noto Serif KR 600/700 for headings and
chapter numbers, IBM Plex Mono for code and English event names, with
Pretendard as the Hangul fallback inside the mono stack so Korean in a
terminal block is not set full-width. Eight levels — chapter number, h1, h2,
h3, lead, body, caption, label. The root follows the width,
`clamp(16px, 11.5px + .34vw, 19px)`; body is 1.0625rem at 1.8 line height.

Colour reuses the app's paper ground and ink. The accent stays the app's calm
blue `#3f6b8f` (dark `#8fb6d6`); the user picked it over vermilion and deep
teal on 2026-10-26 because it stays quiet under the captures and does not
collide with the red of "고쳐야 해요" or the green of "머지 허용". Faint text
is `#62686f` on the site, 5.1:1 on the ground, because the app's `#878d95`
falls under 4.5:1 for 14px captions.

Measured on 2026-10-26 at 390×844, 1280×800, 1920×1080 and 3440×1440: no
horizontal overflow on any of the seven pages.
