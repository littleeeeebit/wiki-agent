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

## Evaluator selection (2026-12-12)

With automatic loop evaluation, selecting `codex:gpt-6.3-astra` for the build or
specification routes both ordinary and per-episode listening to Astra. An explicit
loop evaluator takes precedence. Only Astra replaces Gemini for listening.
A fresh read-only Codex app-server turn receives the original (when available)
and output as ordered `localAudio` attachments. Astra receives 24 kHz mono PCM
WAV windows, up to 30 seconds each. The output sample count sets the time limit
for each verdict so encoder padding cannot move a cue into another window.
A failed turn stops measurement
without sending the recording to Gemini. See [video and sound](25-the-agent-watches.md#video-and-sound).

## Why this step exists

The owner, 2026-12-03: the run is meant to improve itself by listening, yet
every fault the agents found was a number ("this part is so many dB, so it is
wrong"). Neither configured CLI took audio then, so no agent in the loop could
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
| Which products | Every plan with `clips` declares `listen`, or says in Korean why its output makes no sound (`silent`); the build check refuses it otherwise, so the build turn fixes it and the design never carries it |
| Who does the work | wiki-agent: the product only leaves its whole output; fetching the original, cutting the windows and listening are the server's own, never built by a product or written into its design |
| The original | wiki-agent fetches it itself (`yt-dlp`, through the download ceiling), outside the product's code, and keeps it across the run's measurements |
| No original (speech made from text) | The ear hears the output alone, against the requirements and the text the output should say |
| Spans the product does not cover yet | The ear reads the requirements and marks such a span out of scope; it is never a fault |
| Speakers | A rule that pitch never tells a speaker's gender and low-voiced women are common, and the speakers the script knows (name, gender, a sample time), when it knows them; the ear names speakers, never guesses their gender |

## Design

### What the script gives the ear

The plan (`.wiki/measure.json`) gains `listen`, required of every plan with
`clips`:

```json
"listen": {"what": "<Korean: what the output is>", "output": "listen/dub.mp3",
           "source": {"input": "M1", "start": 63}}
```

or `{"silent": "<Korean: why the output makes no sound>"}`, which the
measurement card shows the owner.

- The script writes the product's whole output sound as one file at
  `{out}/<output>`, directly in `listen/` (`.wav`, `.mp3`, `.flac`, `.ogg`,
  `.m4a`, 2 GB at most). That is all the product does for the ear.
- `source` names the text input holding the original's address (or the full
  path of the owner's own file) and the second of the original that the
  output's second 0 matches. Without it, the output is speech made from
  text and is heard alone.
- Beside the output, optional: `listen/speakers.json`
  (`{"speakers": [{"name": "Gigi", "gender": "여성", "at": 75.0}]}`, who
  speaks as the script knows it without the owner marking anything) and
  `listen/text.txt` (the text the output should say).
- `checked` refuses a plan with `clips` and no `listen`, a `listen` with no
  `what`, an `output` outside `listen/` or not a sound file, and a `source`
  naming a secret or a negative start. The refusal goes to the build turn as
  any broken plan does.
- The measurement fails with `귀가 들을 출력이 없다` when the script left no
  output, as a missing clip does.

### What wiki-agent does before the ear

`oneshot_ear.prepared`, once the measurement kept the output in
`{out}/listen/`:

- It fetches the original with `yt-dlp` (best audio, no playlist, no live
  stream) from the input's address, through the download ceiling's proxy
  (step 17), into `listen-cache/` in the run's store, named by the
  address's hash, so it is fetched once per run. A full path to an existing
  file is read where it is.
- It cuts the output from 0 s, and the original from `source.start` over
  the output's own length (`ffprobe`), into 30 s mono mp3 windows with
  `ffmpeg` (`{out}/listen/windows/`), so the last pair ends together, and
  writes `pairs.json`.
- Each child runs in one job with everything it starts (yt-dlp hands a
  download to ffmpeg), so a stop, the deadline or the server ending ends
  them all. A download is kept only once it finished: yt-dlp writes into a
  folder of its own, whose one finished file then moves into the cache. A
  window's `start` is on the original's timeline, so the ear's times read
  as the owner's. The whole output is then removed.
- No Gemini key, no `ffmpeg`, a failed or overlong download (60 min) or cut
  (20 min) stops the measurement for the owner with the reason, never
  counted against the build. The key is checked before anything is fetched.

### The ear

`tool/main/oneshot_ear.py`, called from `oneshot_measure.measure` once the
script ended with its report and the output is kept in `{out}/listen/`,
before the record's status is decided, in every mode:

- Each window is one `generateContent` call carrying the original's window,
  then the output's, with the requirements, `listen.what`, the speakers and
  the rules below. A window with no original carries the output alone and
  the text it should say. Four windows run at once; a stop the owner presses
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
- The build turn writes `listen` and the whole output as part 8 of
  `tool/prompts/oneshot-measure-contract.md`.
- A design rewrite (`oneshot_tell.rewritten`) is told that how wiki-agent
  measures, the ear included, is never part of the product: the owner's
  words about it change no requirement, module or test, and the build turn
  takes them into its plan. On 2026-12-03 a `vtuber-ko-dub` rewrite put the
  ear into the product's design and was refused twice.

Ceiling: the ear is one model on one video's evidence. Three models were
wrong together once, and the owner's verdict on the build the ear passes
remains the last word.

## Done when

- A measurement of a `listen` plan records the ear's windows, cut by
  wiki-agent from the output and the original it fetched, and a major
  finding fails the server's measurement with the ear's reason, the repair
  text quoting it first.
- A finding without both quotes never fails a measurement.
- A plan with `clips` and no `listen` is refused at the build check; a plan
  whose script left no output fails with its reason, in Korean.
- Speech made from text is heard alone, with the text it should say.
- No Gemini key stops the run for the owner before anything is fetched,
  without counting against the build.
- `vtuber-ko-dub`'s measurement leaves its whole dub, the ear hears it
  beside the original wiki-agent fetched from 1:03 on, and the ear's notes
  reach the build.

## Steps

| Step | What | Status |
| --- | --- | --- |
| 23a | `listen` in the plan and the contract, `oneshot_ear`, the record, the repair and review text, tests; this plan rides in the same pull request | Done (#506, `b95cdae4`) |
| 23c | wiki-agent fetches the original and cuts the windows itself; `listen` required of every plan with `clips` (`silent` with a reason otherwise); speech made from text heard alone; a design rewrite leaves the ear out | In progress |
| 23b | `vtuber-ko-dub` declares `listen`: its script leaves the whole dub, `source` names its video input, at its next build check after 23c is live | Not started |
