# Step 23 — The agent listens

The overall design is in the [overview](0-overview.md). The measurement is
[step 13](13-measure-the-product.md), run in episodes by
[step 18](18-real-measurement-episodes.md). This step adds an ear to the
server's own measurement: a model that hears the product's output beside the
real original, and whose findings lead the repair.

Goal. A product that makes sound is judged first by listening to it, the way
the owner judges it, and the numbers the script measures (a language share,
a level in dB) back that judgement up. A fault the ear hears goes back to the
build with what was heard, quoted, and never waits for the owner.

## Why this step exists

The owner, 2026-12-03: the run is meant to improve itself by listening, yet
every fault the agents found was a number ("this part is so many dB, so it is
wrong"). Neither Claude nor Codex takes audio, so no agent in the loop could
hear anything. The owner listened to the clips; nothing else did.

A trial on `vtuber-ko-dub` measurement m43 (`b56833ca`), the same day, tested
whether a Gemini model can be that ear:

| What was tried | What it showed |
| --- | --- |
| The product's own `listen/` "orig" track as the original | Not the original: on the same timeline (zero lag), its loudness envelope correlates with the owner's download of the video at only 0.15–0.36. The run was repeated against the real original |
| Five models on 30 s windows of the real original beside the dub, 1:03–8:11 (the video is English before 1:03, which the product does not dub yet) | The owner marked all 207 findings: right, wrong, or a reason too vague to use |
| `gemini-4-hydrogen` | 83 right, 5 wrong, 1 vague (93%); it caught all 39 spots where any model was right; $0.30 for 428 s at the highest price found |
| `gemini-3.6-flash` | 93% right, but it caught 19 of the 39 spots |
| `gemini-3.7-flash`, `gemini-3.8-flash` | 82% and 79% right; 3.8 gave the most vague reasons (6) |
| `gemini-3.5-flash-lite` | 1 of 7 right |
| Agreement | Findings four models shared were right 98% of the time, one model's alone 71%; three models were wrong together at 4:28 |
| Vague reasons | All of them named neither the original line that was lost nor what the dub said ("the dialogue is partly missing", "unnatural") |
| Speakers | Hydrogen calls some low-voiced women men |
| The metrics | Every spot the metrics flagged after 1:03 was also flagged by the ear; the ear's most common finding, a whole line left undubbed or played in Japanese, is often one the language share passes |

## Decided with the owner (2026-12-03)

| Question | Decision |
| --- | --- |
| The ear | `gemini-4-hydrogen`, safety filters off, thinking level `medium`, temperature 0 |
| A major finding | Fails the server's own measurement and goes straight to the build's repair with the ear's notes; the owner hears only a build the ear passed |
| The original | The measuring script fetches it itself, outside the product's code, and keeps it across measurements |
| Spans the product does not cover yet | The ear reads the requirements and marks such a span out of scope; it is never a fault |
| Speakers | A rule that pitch never tells a speaker's gender and low-voiced women are common, and the speakers the script knows (name, gender, a sample time), when it knows them; the ear names speakers, never guesses their gender |

## Design

### What the script gives the ear

The plan (`.wiki/measure.json`) gains `listen`, declared only by a product
that makes sound:

```json
"listen": {"what": "<Korean: what the output is, beside what original>"}
```

The measuring script then writes `{out}/listen/pairs.json`:

```json
{"windows": [{"start": 63, "original": "listen/o-0063.mp3", "output": "listen/d-0063.mp3"}],
 "speakers": [{"name": "Gigi", "gender": "여성", "at": 75.0, "note": "<Korean, optional>"}]}
```

- Each window is the real original and the product's output over the same
  span, second N of one being second N of the other: 30 s each (60 s at
  most, 6 MB a file at most, so both fit one request), mono is enough. Together they cover the whole
  output, never a sample. `start` is where the window begins on the input's
  timeline, so the ear's times read as the owner's. The script cuts them,
  so the server needs no audio tool of its own.
- The original never comes through the product's code: the script fetches
  it itself (for a video, from its address) and keeps it in
  `ONESHOT_LISTEN_CACHE`, a folder the server keeps across the run's
  measurements, so it is fetched once. The download ceiling (step 17)
  applies to it as to any other call.
- `speakers` is optional: who speaks, as the script knows it without the
  owner marking anything (part 3 of the contract). The ear is told it.
- `checked` refuses a plan whose `listen` has no `what`, and the measurement
  fails with `귀가 들을 짝이 없다 — {out}/listen/pairs.json` when a plan with
  `listen` produced no readable pairs, as a missing clip does now.

### The ear

`tool/main/oneshot_ear.py`, called from `oneshot_measure.measure` once the
script ended with its report and the windows are kept in `{out}/listen/`,
before the record's status is decided, in every mode:

- Each window is one `generateContent` call carrying the original's window,
  then the output's, with the requirements, `listen.what`, the speakers and
  the rules below. Four windows run at once; a stop the owner presses
  (`HALTS`) ends the ear between windows.
- The key is the app's `GEMINI_API_KEY` setting (`translate.setting`). With
  none, the measurement stops for the owner with `Gemini 키가 없어 귀가
  듣지 못한다`, never counted against the build.
- A server error or a dropped connection is retried once. A window still
  without an answer, an answer that is not the verdict's shape, or a
  refused request stops the measurement for the owner with the reason, as a
  missing key does: the ear's failure is never the build's. No window is
  asked after one fails. A defect the owner reports while the ear listens
  goes to the repair as one reported at any other moment does.

The ear answers, per window, scores 1–5 for naturalness, speaker match,
emotion, timing, completeness and cleanness, and its findings:

```json
{"start": 12.0, "end": 15.5, "kind": "completeness", "severity": "major",
 "original": "<the words in the original>", "output": "<the words in the output, or 무음>",
 "heard": "<Korean: what is wrong>"}
```

Its rules:

- A finding quotes the original's words and the output's words (or says the
  output is silent). A finding without both quotes is kept as a note and
  never fails anything: a vague reason is not evidence.
- A language or a part the requirements do not cover is `scope`, never a
  fault.
- Pitch never tells gender; low-voiced women are common. Speakers are named
  from the list, or as 화자 A, 화자 B, never by a gender guessed from the
  voice.
- Report only what is heard.

### What the record keeps, and what it decides

`{out}/listen/ear.json` keeps every window's scores and findings, with
their times on the input's timeline. `record["ear"]` holds the model, the
number of windows, the major findings (the first 40), how many there were
and how many minor ones, and the cost.

In the server's own measurement, a major finding with both quotes makes the
status `failed`, the reason `귀가 큰 문제 N개를 들었다 — <the first two, in
Korean>`. The metrics keep
failing as they do now; the ear adds its reason beside theirs. In the
owner's measurement the ear's notes are shown and kept, and the owner's
verdict stands.

### What the turns read

- The repair (`oneshot_measure.fixing`) puts what the ear heard first, every
  major finding with its time, quotes and `heard`, then the minor ones, then
  the metrics as the measurement's numbers.
- The review (`oneshot_review.measured_text`) reads the ear's notes of the
  measurement the owner approved, beside the metrics and the owner's words.
- The build turn writes `listen` and `pairs.json` as part 8 of
  `tool/prompts/oneshot-measure-contract.md`.

Ceiling: the ear is one model on one video's evidence. Three models were
wrong together once, and the owner's verdict on the build the ear passes
remains the last word.

## Done when

- A measurement of a `listen` plan records the ear's windows, and a major
  finding fails the server's measurement with the ear's reason, the repair
  text quoting it first.
- A finding without both quotes never fails a measurement.
- A plan with `listen` and no pairs fails with its reason, in Korean.
- No Gemini key stops the run for the owner without counting against the
  build.
- `vtuber-ko-dub`'s measurement gives the ear the downloaded original from
  1:03 on and its speaker list, and the ear's notes reach the build.

## Steps

| Step | What | Status |
| --- | --- | --- |
| 23a | `listen` in the plan and the contract, `oneshot_ear`, the record, the repair and review text, tests; this plan rides in the same pull request | Not started |
| 23b | `vtuber-ko-dub` declares `listen`: its script fetches the original and writes the pairs and speakers, at its next build check after 23a is live | Not started |
