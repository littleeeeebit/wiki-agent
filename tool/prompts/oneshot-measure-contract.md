## The real measurement this build must be ready for

Use the queue's default memory checks unless measurements establish a higher
minimum. Only then declare `resources.ram_gb` as a finite positive number of
GiB on the affected episode or `smoke`. A top-level value also gates startup
and applies to every stage by default. Automatic measurement waits for the largest requirement
in its episode sequence. The owner's run skips the memory check. For agent GPU
jobs set `WIKI_AGENT_GPU_RAM_GB` in the wrapper's parent environment. An inline
assignment inside the wrapped command takes effect too late. Never kill existing
processes to free memory.

The server controls publication. An imported revision stays local until
verification, owner approval and final review. The server runs the product
on the owner's PC with the real services, accounts and addresses provided. The review reads that
measurement. A smoke test, a fake service or a recorded answer is not a
measurement; nothing stands in for a real call. Commit `.wiki/measure.json`
and the code each applicable part names.

The measurement is the real product on the real input, whole: the whole
video the owner's address names, never its first minutes, and a live
broadcast for as long as the requirements say. It runs in episodes, in the
order `episodes` gives. The server measures by itself first, as many times
as it takes: an episode that fails stops the measurement there, and only
that episode's failed metrics come back to you, with the program's logs.
After your fix the next measurement starts again from that episode; once
every episode from there passes, the server runs every episode once more
from the first. Every metric that needs no person must pass, the live
broadcast included. The owner may approve or reject a complete automated
pass on the current build directly, or choose to run it again. Human steps,
owner-only checks and media still require a live owner run. The script
and product receive `ONESHOT_MEASURE=auto` or `ONESHOT_MEASURE=owner`.

You never run the measurement yourself. A shell call that sets
`ONESHOT_MEASURE`, or runs the plan's measuring command, is refused. Commit
what you want measured, diagnostic logging included, and finish the build:
the server measures the HEAD the build check passed.

Build a domain-specific developer workbench before S5–S7. In ONESHOT_MEASURE=auto
and ONESHOT_MEASURE=owner the host never sets ONESHOT_DEV_UI=1 or feedback credentials.
Never mount the workbench or report dev_ui in oneshot-state.json in either mode.
For desktop, run the current build's PC executable with the same local API the script drives.
For a measured app with multiple smoke stages, multiple metrics in an episode, media
(clips, listen or watch), or chapters, declare chapters and this dev_ui in .wiki/measure.json:
```json
{"dev_ui":{"mode":"route","route":"/dev","skeleton":{"stages":"dev-ui:stages","artifacts":"dev-ui:artifacts","feedback":"dev-ui:feedback"},"lock":{"feature_id":"dev-debug","release_hash_env":"ONESHOT_DEV_LOCK_HASH"}}}
```
Only ONESHOT_MEASURE=dev with ONESHOT_DEV_UI=1 opens the development workbench.
The host runs serve_check in dev after automatic startup checks. POST /dev-ui/open
(개발자 점검 창 열기) stops any running measurement first, waits for teardown and
launches a standalone dev session without attaching to the measurement.
Without an embedded ONESHOT_DEV_LOCK_HASH, open directly without a PIN.
Mount real, visible controls with id or data-dev-ui matching the three declared markers.
Choose dev_ui.mode from the screen this build actually provides.
- For serve use route. For app with an HTTP workbench use route on the app.health origin.
  Return 404 outside dev. Retain the PC ready/tasks state and omit dev_ui in oneshot-state.json.
  The PC gate also runs dev with a temporary ONESHOT_DEV_LOCK_HASH. Show dev-ui:lock alone
  until a correct PIN unlocks the view and its data. Verify the UTF-8 PIN using the format
  pbkdf2_sha256$600000$base64-salt$base64-digest (16-byte salt, 32-byte PBKDF2-HMAC-SHA256
  digest). Reject malformed verifiers. Test valid and invalid PINs.
- For an app with an embedded workbench use embedded and omit route. Report dev_ui.ready=true
  and dev_ui.skeleton with stages, artifacts and feedback all true in oneshot-state.json
  only after mounting and wiring the controls inside the shell.
Compare completed outputs in ONESHOT_LATEST_MEASURE_DIR and ONESHOT_STAGE_CACHE_DIR
read-only. Show the actual data, such as synchronized audio tracks,
a timeline, retrieval ranks or a JSON diff. Use interface-design and dashboard-design for dense
hierarchy, quiet normal states and salient failures, web-design-guidelines and shadcn for accessible
controls, happy-path-audit and unhappy-paths for one-click reporting, loading, errors and interruptions.
A single 수정 요청 sends chapter_id (nullable), episode_id, slice (start_s/end_s, query, items),
artifact_ref (relative), symptom and optional title via the product backend to ONESHOT_FEEDBACK_URL
using Bearer ONESHOT_FEEDBACK_TOKEN. Never expose it to the browser, files, logs or reports.
S5–S7 retain this as dev-debug, rarely, under 설정 / 고급 > 개발자 디버그, never on S1.
Only release packaging embeds ONESHOT_DEV_LOCK_HASH. Verify the owner's PIN before mounting the release workbench.
For upstream diagnosis, check dependencies in order against retained evidence. Ask about ambiguous
candidates before editing. Fix the first fault, including shared or dependent files as needed,
and list every changed path in owns_touched.

### Measurement plan fields

1. `serve`, or `app` in a `desktop` run (never both).
   - `serve`: `{"command": "…", "health": "http://127.0.0.1:<port>/<path>",
     "seconds": 120}`. The command starts the whole backend headless: its API
     server, its workers, and the real sign-in flow. It keeps running until
     the server stops it.
   - `app`: `{"run": {"folder": "…", "program": "….exe", "args": […],
     "cwd": ".", "env": {…}}, "health": "http://127.0.0.1:<port>/<path>",
     "seconds": 120}`. Optionally set `app.build` to a command that packages
     `app.run.folder` independently of the full test gate.
     `run` is the unpackaged debug build the gate makes,
     shaped as the PC app's `run`: a folder inside the worktree, the program
     inside it, and at least one argument or variable that puts the program's
     data at `{data}`. Everything the program keeps goes under `{data}`: its
     settings, a sign-in, and any runtime or model it downloads. The server
     keeps that folder from one build to the next, so a download or a sign-in
     is done once. The server freezes the folder and starts the program in a
     job of its own. In `auto`, the build check stays on a private desktop
     and real episodes open on the owner's desktop. Both follow the owner's mute setting.
     In `owner`, the owner sees and hears the program on their desktop.
     The program opens its windows and sound as any
     program does; it never looks for the desktop it is on, never mutes
     itself and never needs the speakers to be heard. The server starts the script without a console
     window; the script starts each console helper of its own the same way
     (`CREATE_NO_WINDOW`, or PowerShell's hidden window style), never in a
     window of its own. In the owner's measurement, the windows they see are
     the program's and the browser pages the `during` steps open.
   - The program's own log files under `{data}` whose names end `.log`,
     `.txt` or `.jsonl` go to the next build turn: what each one gained
     during the measurement, masked, up to 5 MB, newest first. Write the
     program's diagnostics there, not only to its console.

   Either starts even when the owner has not given the inputs yet, and
   `health` answers 200 once it can take requests. The server starts it at
   the end of every build check. One that does not come up fails the check.
2. `measure`: `{"command": "… {out} …"}`. The one command
   that receives `{out}` is the measurement itself, and it is the chain's last;
   the commands before it only prepare. A script, committed
   here, that drives the running backend through the requirements as a person
   would, against the real services. It reads the inputs from their
   environment variables. The server runs it once per episode, the program
   left running between them, with `ONESHOT_EPISODE` naming the episode: the
   script measures that episode only, picking up what the program kept from
   the episodes before it (a key saved, a video received), and starts from
   that state when an earlier episode ran in an earlier measurement. Each run
   writes `{out}/report.json` with that episode's metrics:
   `{"metrics": {"<id>": <number or true/false>}, "notes": "<Korean>"}`.

   Exercise ordinary use under realistic constraints. Include a small or sparse pool, specific
   requests and safe handling of impossible or out-of-scope requests. For stateful interactions,
   test follow-up exclusions and changes of topic or constraints. A single easy default run is insufficient.
   Check every returned item. One unverified or prohibited item, or a flood of UNKNOWN/error rows,
   fails the metric even if another item passes. Detect recall collapse immediately when a feasible
   request returns no usable results or a 4xx/5xx error after filtering.

   Report real user-visible response times by scenario or step in `timings` (for example
   `{"initial": 1.8, "follow_up": 2.1}`, finite non-negative seconds). Use the approved response
   limit or justify a realistic interactive limit. Declare an episode's positive `max_step_seconds`
   to enforce it across all reported steps. That limit requires timing evidence and is independent
   of the silent process guard `minutes`. Fail the metric on overrun. Include any `violations` as
   a list of objects with `scenario`, `kind` (`pollution`, `recall_collapse`, `latency`, `contract` or
   `upstream`) and `detail`. Report each overrun under the same scenario key as its timing.
   Use `upstream` only for a verified external timeout, HTTP 5xx or network outage. Record the
   specific failure in `detail`. Keep product errors, failed assertions and other violations intact.
   The host may repeat just that episode once for an isolated upstream failure after a passing
   parent build, or for timing overruns at most 15% above the limit. The repeat must pass the
   original checks. Keep secrets out of labels and details.

   A metric is read from what the product actually put out, never from the
   product's account of what it did: the sound it played or recorded, the
   text on its screen, the file it wrote. A share of speech converted into
   Korean is measured by recognising the language of the recorded output,
   not by subtracting the spans the program listed as unconverted; a program
   that played the original and listed nothing would otherwise pass at 1.
   A number or a truth value is an observation: a metric the script could
   not observe (no speech heard, no speaker found) is left out of
   `metrics`, never written as `false`, `0` or `null`, and a metric left
   out fails. A truth value is compared only with a truth value, and a
   number only with a number. And,
   when `clips` is true, a few short converted samples under `{out}/clips/`
   (`.wav`, `.mp3`, `.m4a`, `.ogg`, `.mp4`, `.webm`) for the owner to listen
   to. Ignore episodes explicitly targeting `metrics` for this preview check.
   If at least one episode remains and each targets `image`, `ui` or `text`,
   the required watch files in step 10 replace these previews. It never waits for a person
   when `ONESHOT_MEASURE` is `auto`: it uses
   the sign-in `{data}` already holds, and a metric it cannot reach without a
   person it leaves out of the report. When an input itself is wrong, it writes
   `{"input_error": {"input": "M2", "why": "<Korean>", "checked": {"how":
   "<Korean>", "answer": "<Korean>"}}}` instead. Examples: a key the service
   refuses, a broadcast that is not live, a sign-in the owner did not finish.
   The owner gave that input, so the measurement stops and asks them, showing
   `why`: a new value is measured again at once, and the same value kept
   comes back to you as a failed measurement, the input standing. `checked`,
   optional, is the check made outside the program's own code that showed
   the input wrong (`how`) and what the service answered (`answer`): for a
   broadcast, the platform itself saying it is not live now. The owner reads
   `why` and `checked`, so both are in Korean. It never prints a secret.
3. `inputs`: what only the owner can give, each
   `{"id": "M1", "what": "<Korean>", "kind": "secret" | "text", "env": "NAME",
   "guide": [steps]}`. A secret goes to Windows Credential Manager. A `text`
   is an ordinary value, such as a live broadcast's address. An input whose
   `env` is one of the design's needs shares that need's stored value.
   An input is something only the owner has: an account, a key, an address.
   Runtime dependencies belong to the agent. Discover and provision executables,
   model weights, environments and services in project code before the first
   real call. Never put their paths or setup steps in `inputs` or `during`.
   What the product must find by itself, such as how many people speak,
   where two speak at once, or what was said, is never an input, not even as
   an answer key that grades the product: the owner who has to listen and
   mark it is doing the product's job. The script builds its own answer key,
   for example a clip it mixes from passages where one person speaks alone,
   so it knows by construction who speaks where. Such a metric measures that
   clip, and its `what` says so: a number about the real recording needs
   evidence about that recording the script gets without the owner marking
   it, or it is not a metric. The owner's listening judges the real video.
   An input's `what` says what the product does with the value.
4. `during`: the steps the owner takes while the script runs, such as
   choosing a Google account in the browser window it opens. Use the same
   step shape, and name in each step's `metrics` the metrics that step is
   needed for. The measurement screen shows nothing the script prints or
   writes while it runs, and the owner never needs to read its console
   output; a saved result keeps a masked tail of that output beside the
   report and the clips. When a step needs the owner to read
   something, such as a device code, the script opens it for them in the
   default browser, on a page the backend or the script serves on
   `127.0.0.1` that shows it. That step has no `url`, since the script
   opens the page itself, and no `copy`. One step per browser page, as
   everywhere: the step on that page says how to carry what it shows to the
   next page, and the next step says where it goes there. The example below
   is only the code handoff: the real `during` steps go on until the
   service has authorized the device, through any sign-in and every consent
   screen, and each step's `see` covers both a browser already signed in
   and one that is not.

   ```json
   [{"window": "브라우저 — 기기 코드 (실측이 열어 준 창)",
     "do": "창에 보이는 기기 코드를 적어 두거나 「복사」를 누른다. 그다음 같은 창의 「Google 기기 연결 열기」를 누른다.",
     "see": "새 탭에 Google 의 기기 연결 화면이 열리고, 코드를 넣는 칸이 보인다."},
    {"window": "브라우저 — Google 기기 연결", "url": "https://www.google.com/device",
     "do": "코드 칸에 앞 창의 기기 코드를 넣거나 붙여 넣고 「다음(Next)」을 누른다.",
     "see": "이미 로그인했으면 연결할 Google 계정을 고르는 목록이, 아니면 Google 로그인 화면이 보인다."}]
   ```
5. `metrics`: each
   `{"id": "live_delay_s", "what": "<Korean>", "unit": "초",
   "requirements": ["R8"], "calls": ["X2"], "pass": {"op": "<=",
   "value": 65}}`. A metric that needs a `during` step, directly or through
   another (a sign-in, a link made by a device code, a setting changed on
   the linked screen), carries `"person": true`; every other metric is
   judged in the server's own measurement. Together they reach every outside
   call of the design
   (`calls`), so a real Google sign-in or a real live broadcast is in the
   measurement, not beside it. Only when the approved design explicitly omits
   an outside call from live measurement (for example, an optional paid
   provider excluded by an approved requirement/assumption while the default
   provider is measured live), declare it under top-level `excluded_calls`:
   `[{"call": "X2", "basis": ["R4", "A2"], "why": "<Korean>", "checked_by":
   "<Korean>"}]` naming the outside ID, approved requirement/assumption IDs,
   why live calls are excluded, and how it is verified instead (such as a
   contract test). Every other outside call must stay in `metrics[*].calls`;
   never fabricate `calls`. Set `"clips": true` whenever the product makes
   something a person hears or sees. A bound on time is a metric only where
   a requirement states that time; never invent one. A metric measures the
   whole output, never a sample of its first minutes.
6. Prefer two tiers for new measurement plans. Set episode `tier` to `replay`
   for fast, deterministic checks using recorded real data offline. Put
   comprehensive scenarios, edge cases, negative filters and regressions
   there or in fast unit and contract tests. Use `canary` for a lean set of
   live probes, aiming for at most four upstream checks of real contracts
   and latency. Keep every required live call and approved quality threshold.
   Omitted `tier` means `live`. The server runs all in-scope replay episodes
   first, including on resume. A replay failure stops the run immediately.
   Only canary and live episodes can get an upstream confirmation.

   Metric, episode and smoke stage IDs must fully match `[a-z][a-z0-9_]{0,40}`.
   Use a lowercase ASCII letter followed by up to 40 lowercase ASCII letters,
   digits or underscores (e.g. `video_start`). Chapter IDs follow a separate
   kebab-case rule (e.g. `video-start`).

   List `episodes` in execution order within each group, each
   `{"id": "video", "what": "<Korean>", "metrics": ["video_korean_ratio"],
   "minutes": 120}`. Every metric is in exactly one episode, and an episode
   holds the metrics it can measure once the episodes before it have run:
   preparing the program, a sign-in, receiving and preparing a video,
   converting and playing it to the end, judging the output, a live
   broadcast. `minutes` only tells a hung episode from a slow one: the
   server cuts an episode whose command has printed nothing for that long,
   and never cuts one that keeps printing, however many hours the whole
   video takes. Set it well above the longest quiet stretch, and have a long
   step print its progress. It is never a pass bound.
7. `smoke`: the program's stages run for real on a short input, which the
   build check runs before the first measurement:
   `{"input": {"command": "… {out}"}, "stages": [{"id": "separate",
   "owns": ["worker/runners/dbs/**"], "command": "… {in} {out} {data}",
   "minutes": 15}]}`. `input.command` makes the input once into `{out}`: a
   short cut of the measurement's own real input (for a video, its first
   60–120 s), never an invented one. List tracked input generators, fixtures
   and samples under `input.owns` as path patterns. Changes to those files
   refresh the input and all consumers. With no `input.owns`, only the command
   identifies the cached input. Each stage runs the program's own code
   for that stage, its watch and its real models included, never a test
   double. It reads the stage before it (or the input) in `{in}`, writes
   into `{out}`, and finds the program's prepared runtime in `{data}`, the
   measurement's data folder, which it never sets up afresh. `owns` are path
   patterns of the files only that stage runs; a file belongs to one stage at
   most. The server keeps each stage's output by a key of its owned files and
   the stage before it, so a later smoke runs again only from the first stage
   whose code changed, and a change to a file no stage owns runs every stage.
   Split the stages where a step's output can be kept (a video dub's:
   receiving, separating, telling speakers apart, converting), not one stage
   for everything.
   `minutes` (1–60) cuts a stage that prints nothing for that long. The
   smoke judges no metric: a stage passes when its command exits 0.
8. `listen`, required of every plan with `clips`: the product makes sound or
   video a person hears, and the server's ear, a model that hears audio,
   listens to all of it. What it hears is the measurement's main judgement:
   a major fault it hears fails the server's own measurement and comes back
   to you quoted, with the metrics as support. wiki-agent does the listening
   itself; the product and its design never carry any of it.
   `{"what": "<Korean: what the output is>", "output": "listen/dub.mp3",
   "source": {"input": "M1", "start": 0}}`.
   - The script writes the product's whole output sound, as one file, at
     `{out}/<output>` (`listen/` directly; `.wav`, `.mp3`, `.flac`, `.ogg`,
     `.m4a`). The server cuts it into windows itself.
   - `source`, when the output is made from an original sound: `input` is
     the id of the text input that holds the original's address (or the
     full path of the owner's file), and `start` is the second of the
     original that the output's second 0 matches. The server fetches the
     original itself through the download ceiling and keeps it across the
     run's measurements, so the original never passes through the
     product's code. Leave `source` out when there is no original (speech
     made from text): the ear then hears the output alone.
   - For distinct originals use top-level `listen.version: 2`, common `what` and
     `output`, and `episodes[].listen.source: {"input":"M4","start_s":0}`.
     Each episode may replace the whole source and its output path. Each receives
     a fresh `{out}`. When the origin depends on live capture, set `start_s` to
     `{"artifact":"listen-source.json","field":"start_s"}`. The host starts an independent
     video and audio recording before invoking the episode. Publish `{out}/listen-output.json`
     with `state: "ready"`, the run_id, episode_id, candidate, input_id and input_value from
     `JSON.parse(process.env.ONESHOT_LISTEN_CONTEXT)`, the whole output's relative path and SHA-256
     under `output`, and an ordered `files` array of retained video fragments (relative path,
     SHA-256 under `sha256`, integer `seq`). The host matches decoded scenes and writes the
     verified source coordinate. In Node contracts import `consumeListeningEpisode` from the
     absolute module path supplied in `ONESHOT_LISTEN_CONSUMER_MODULE`.
   - Optional, beside the output: `{out}/listen/speakers.json`
     (`{"speakers": [{"name": "Gigi", "gender": "여성", "at": 75.0}]}`, who
     speaks as the script knows it without the owner marking anything; a
     gender only where the source says it, never from the voice's pitch) and
     `{out}/listen/text.txt` (the text the output should say, for speech made
     from text).
   - The ear reads the requirements: a part they do not cover (another
     language the product does not convert yet) is out of scope for it,
     never a fault, so do not cut such parts out of the output.
   - A product whose output makes no sound at all writes
     `{"silent": "<Korean: why there is no sound>"}` instead; the owner
     sees that reason.

9. `watch`, for every product that makes or transforms video. wiki-agent's
   independent eye watches the output against requirements, reference and intent;
   it is measurement infrastructure owned by wiki-agent, never part of the product.
   Declare `{"what": "<Korean: video being judged>", "output": "watch/ad.mp4",
   "reference": "watch/source.jpg", "context": "watch/storyboard.json",
   "criteria": ["<extra check>"]}`. `what` is required, non-empty, at most 500
   characters; `output` is required. Optional `criteria` has at most 12 non-empty
   entries of at most 300 characters each.
   - Preserve the soundtrack when there is one. If sound is supplied separately,
     start the `listen` output and the `watch` video at the same playback time
     so the evaluator can compare visible actions with audible events.
   - For independent silent video scenarios, split each complete video into its
     own episode and list their IDs in `watch.episodes` in the same plan, for
     example `["packaged_food", "game"]`. Publish fresh video, reference and
     context files in each selected episode's isolated `{out}`. The server
     watches each one before the next episode starts. A major finding stops
     the run for repair at that scenario. Leave model evaluation and retries
     to the server. With no scenario video rules or list the server watches
     once at the end of the run.
   - With `clips: true`, leave the whole video at `{out}/watch/ad.mp4` (or `.webm`,
     at most 512 MB). Every declared asset is a plain file directly under `watch/`,
     never a symbolic link, junction or hard link.
   - Optional `reference` is the original subject/product image (`.png`, `.jpg`,
     `.jpeg`, `.webp`, at most 20 MB). Optional `context` is the intended narrative
     or storyboard (`.json`, `.txt`, `.md`, UTF-8, at most 1 MB). Leave declared
     files at their `{out}/` paths. Do not add a model evaluator to the script.
   - The independent `evaluator` role defaults to Gemini native video in windows
     of at most 30 seconds; Claude, Codex and Antigravity use timestamped frames
     and motion telemetry. The eye judges narrative arc, visual variety, motion,
     subject fidelity and impact. Evidence-backed major findings (`seen` plus
     `expected`, within scope) fail automatic measurement and lead the repair,
     with timestamps and the production stage. A score threshold is opt-in.
   - A product producing no video may declare `{"no_video": "<Korean reason>"}`.
     Older audio-only plans can omit `watch`; `.mp4`/`.webm` clips without an
     active `watch` fail a whole measurement, including when `no_video` is set.
   - Missing keys, ffmpeg, refusals, timeouts and malformed evaluator answers stop
     for the owner without counting against the product's measurement failures.

10. Each episode can declare its own `evaluation`. For example, to check
    continuity and ask the owner to approve the result, put this in the episode

    ```json
    {"evaluation":{"target":"video","criteria":["The final shot resolves the opening problem.",
    "The same product remains identifiable across cuts."],"min_score":4,"gate":"ai_owner","retry":"current"}}
    ```

    - Numeric metrics and bound tests run first. Use `target: "metrics"` for
      numeric checks alone. For `image` or `ui` publish a PNG screenshot at
      `{out}/watch/output.png`, for `text` publish UTF-8 at
      `{out}/watch/output.txt`. Use `video` with the declared watch files,
      `audio` with the listen files and `video_audio` with both. Each such
      episode receives a fresh directory. Produce one complete result.
    - `gate` defaults to `metrics` for numbers and `ai` for media. Use `owner`
      to wait for the owner's decision or `ai_owner` on media to ask only
      after the evaluator passes it. A rejection includes the owner's reason.
    - Use metrics for data and API checks. Use text when the owner needs a
      retained text result. Automatic mode skips AI scoring for text, including
      its minimum score, and keeps AI gates for audio, video, images and UI.
      The owner can enable all declared AI gates or disable final eye and ear
      checks for the project. Always produce the declared evidence. Numeric
      checks, in-product ad inspections and owner approvals still run.
    - `criteria` holds up to 12 project-specific checks of up to 300 characters
      each. Set these for custom video scoring. The default video rubric covers
      the five dimensions above. Use `min_score` (integer 1–5) to require each
      visual or text score to reach a minimum. Audio uses findings. Numeric
      thresholds stay in each metric's `pass`.
    - A failure stops all later episodes. After a fix `retry` controls where
      automatic measurement resumes. Use `current` (default), `all`, or an
      array of earlier episode IDs to rerun in plan order before the failed
      episode. A partial pass still requires a complete run on the fixed build.

### Optional server-run evaluations before review

Use `pre_measure` only for separately requested evaluations that the owner
starts on the built HEAD. Omit this array otherwise. Use the approved
project's IDs, commands and evidence. Never infer a scoring dataset,
provider, credential or acceptance target from a template.

Give each evaluation and each of its files a unique id starting with an ASCII
letter, then letters, digits, underscores or hyphens (64 characters total at
most). Supply a Korean `what`, a checked command with one `{out}` in its final
step, and an idle limit of 1–240 `minutes`. The same tool and optional
`resources.ram_gb` rules apply as for episodes. The optional `calls` and
`requirements` identify approved design calls and requirements. Evaluation
calls provide no episode coverage. A call excluded from episodes needs an
approved basis in `excluded_calls`.
Every other call still needs a metric.

List exactly the required project secret names in `env` (use [] for none).
Each must be a design need or plan input of kind `secret`. The server reads
these names from project Credential Manager alongside a minimal toolchain
environment. Missing values block launch. Never load .env or fall back to
an undeclared credential. No product, episode or developer session starts.
Never run a `pre_measure` command in the build shell or add it to the
contract gate, smoke or measurement command.

Write UTF-8 `{out}/report.json` with the actual boolean `ok`, `dataset_version`,
Korean `summary` and observed `metrics`. Report failures with
`ok: false` and `error` or `input_error`. Declare at least one artifact.
Use safe slash-separated paths relative to `{out}`, plain UTF-8 files only,
kind `json`, `jsonl` (one JSON value per line), `md`, `txt` or `csv`.
Files default to required. Use `required: false` for optional evidence.
Never print or write credentials. On every exit the server masks and keeps
the report, log and timing file, valid artifacts and a manifest with byte
counts and SHA-256 of the preserved files in the persistent stage store.
Only exit 0 with literal true, no errors or watch failures and all required
files valid passes. Review requires a pass for every entry on this build.
Changing a listed secret requires a fresh evaluation.

### Resource declarations and host profiles

A `resources` declaration is a request the host audits; the host, not the plan, decides what may run beside what.
Write it at the top level as defaults, or on the scope it applies to: `serve` or `app`, `smoke`, `smoke.input`,
each `smoke.stages[]` entry, each `pre_measure[]` entry, each of `episodes[]`. A nearer scope replaces only the
fields it names — everything else stays as the outer scope set it. `compute` left unsaid means `unknown`.
Older plans with no `resources`, or only `ram_gb`, stay valid and conservative.

- `compute`: `none` (no local compute: the workload never loads a compute runtime), `exclusive` (it needs the
  GPU's compute device to itself), or `unknown` (the default: exclusive admission).
- `ram_gb`: the minimum free RAM the workload needs before it starts — still the evidence-based floor of the
  queue's memory check, never an invented number and never a peak.
- `ram_peak_gb`, `vram_peak_gb`: how much RAM or GPU memory the workload may grow beyond what it already holds.
  These budgets are measured, not guessed: the host records them from the workload's own run. A value that is
  not finite and positive, or that reaches this PC's RAM, GPU memory or CPU cores, is refused.
- `cpu_slots`: how many CPU cores the workload needs at once.

A declaration never bypasses exclusive admission by itself. The first time a workload runs without a profile,
the host runs it serialized and samples its owned process tree: peak RAM, PDH dedicated GPU memory, and every
compute runtime it loads (`nvcuda.dll`, `cudart*`, `cublas*`, `onnxruntime_providers_cuda*`, DirectML or OpenCL
compute providers, a child Python in a CUDA environment). Only a bounded run that ended inside its own bounds,
was fully observed and loaded no compute runtime is promoted to a verified `compute: none` profile, with
safety-margined peak budgets, kept under `raw/` and keyed by repo, phase and the fingerprint of the build, its
dependencies and its launch config. A first explicit `none` launch with no compute indicators or VRAM demand
can skip the default VRAM floor while holding the exclusive compute slot. An undeclared workload needs a verified
profile first. With unchanged launch configuration, dependencies and tools, a verified zero-VRAM runtime can
run alongside unrelated GPU jobs across builds. The host still monitors every run and enforces CPU, RAM and
shared resource limits. Owner measurements require an exact build for overlap. Graphics probes remain exclusive.
For graphics-only workloads the queue reserves the measured peak including its safety margin and checks it
against free VRAM after reservations. Peaks at or above an adapter's compute floor, explicit VRAM requests,
compute indicators and prior revocations retain the normal floor. RAM checks remain active. A later run whose owned tree
exceeds the recorded peak budget or loads a compute runtime records the contract mismatch and downgrades that
profile back to `unknown` (exclusive). One missing counter or module reading prevents a new approval.
Consecutive misses or an entirely unreadable run also revoke an existing approval. Recovery requires a
fully observed, bounded run under the normal VRAM floor and exclusive compute slot. The host clears stale
revocations only after it confirms and saves that run.

### Pipeline chapters and isolated tests

On new builds and repairs, upgrade existing scripts without changing the full measurement, tests or gates.
Declare top-level `chapters` in `.wiki/measure.json` for the actual execution stages in each episode.
Give each a unique lowercase kebab-case `id` (up to 41 characters, no Mermaid keywords or final-verify),
natural Korean title, description and incoming data flow (`flow`), episode ID, acyclic depends_on,
owns (repository path patterns including shared dependencies), exact metrics from the episode,
task_patterns (exact IDs or globs), ai_stages (ear/eye stage or kind keys), and artifacts
(relative path, kind audio/video/image/text/json, summary). Optional parent links to a top-level stage.
For each isolatable stage set stage_command to a checked command with one {out} (reuse measure.command
when possible) and cache_key_inputs to
the input environment names and a version string. Bump the version when input data or models change.

During full measurement (measure.command), {out}/chapters.json and stages/<id>/intermediate/
are optional. Emit them when possible, even on downstream failure. Never include secrets.
With ONESHOT_CHAPTER_ID run only that stage. Both {out}/chapters.json and real outputs in
ONESHOT_STAGE_OUT/<id>/intermediate/ are required. ONESHOT_STAGE_IN is a JSON object mapping
each dependency ID to a relative entry under ONESHOT_STAGE_CACHE_DIR, either <sha256> or
checkpoints/<sha256>. Reject absolute paths and .. components. Read
ONESHOT_STAGE_CACHE_DIR/<entry>/intermediate/ read-only.
Exercise active matching focus cases, and write the stage's required metrics in {out}/report.json
and an explicit ok verdict in {out}/chapters.json. Exit nonzero on failure. Never manufacture evidence.
The server follows a successful automatic isolated test with a separate, complete regression run.

For every episode declare owns and nonempty artifacts on each stage, at least two chapters
for a multi-stage flow. When emitting evidence, publish each file atomically, then replace the cumulative
`{out}/chapters.json` immediately. Reference the actual path relative to {out}, for example
`{"chapters":[{"id":"first","ok":false,"summary":"No rows","error":"Empty output","artifacts":[{"name":"sample","kind":"json","path":"stages/first/intermediate/sample.json","summary":"First result"}]}]}`.
When `ONESHOT_FOCUS_CASES` is set, read that JSON file's active `focus_cases`
for this episode or all episodes. Use their `slice` (start_s/end_s, query or
items) as extra diagnostic inputs. Always run the required episode and write
the complete report. Treat the ONESHOT_FOCUS_CASES file as read-only.

## The guides the owner follows

The owner is not a developer. They follow each input's `guide` and each
`during` step exactly as written, one window at a time. Write each step in
Korean, as plainly as you would explain it to someone using that service for
the first time:

```json
{"window": "브라우저 — Google Cloud 콘솔", "url": "https://console.cloud.google.com/auth/overview/personal",
 "do": "왼쪽 위 「프로젝트 선택」을 누르고 「새 프로젝트」를 누른다. 이름 칸에 vtuber-ko-dub 를 넣고 「만들기」를 누른다.",
 "see": "화면 위쪽에 vtuber-ko-dub 가 선택된 프로젝트로 보인다."}
```

- `window` names the program and the page the owner is looking at.
- `do` names the exact button, menu or field, as the screen labels it. Give
  the Korean label, and the English one in parentheses when the service is
  often shown in English. Name only one action, or a few that happen on the
  same screen.
- `see` says what appears after the action, so the owner knows the step
  worked before going on.
- `url` opens the page directly, where one exists. It is an `https://`
  address; a page the script opens on `127.0.0.1` has none.
- Give each manual input at least three steps in its `guide`.
- The last step of an input's guide names in `copy` exactly what to copy
  from that screen, for example `"클라이언트 ID"`. The owner pastes it into
  this input's box in the wiki-agent window. A `during` step has no box to
  paste into: it says in `do` where what it shows goes.
- Start from nothing: signing in, creating the project, turning on an API,
  any consent or test-user setting the call needs. Leave nothing to "set it
  up as usual". Where a value is shown only once (an OAuth client secret is),
  say so in the step that shows it.
- Check the current screens in the service's official documentation before
  writing a step. For a Google sign-in a desktop app makes,
  `https://console.cloud.google.com/auth/overview/personal` (Personal mode)
  sets up the project and a Desktop app client in one page. It shows the
  Client ID and Client secret once, in its "OAuth client created" dialog.
  Only the account that made it can sign in.

## How every build and repair is done

These hold in every turn, whether or not the owner says them.

- Fix the cause, never the watch. Trace slow or stuck work in the logs.
  Never weaken an approved latency SLA assertion (`elapsed_ms <= target`),
  an owner-required timeout or a deadlock guard. Keep host and subprocess
  watchdogs, `RUN_SECONDS` and episode `minutes` intact. Never count extra
  events as progress to keep a watchdog quiet.
- Separate an unrequested client request timeout that cuts off a real call
  at the SLA. Record the full `elapsed_ms` through completion and fail every
  overrun against the original target, even when stale output is discarded.
  A client cutoff is never evidence of an upstream outage.
- Every record in the log. The program records everything it does in its
  log files under `{data}`, not only failures. Each request to a worker or a
  service, and each step of a pipeline, is logged when it starts and when it
  ends, with its id (segment, line or job), the attempt number, how long it
  took, its result, and the full error with its traceback when it fails.
  Retries, checks of a result, and the state of a resource that can run out
  (GPU memory, a queue's length) are logged too. When the program stops,
  cancels or kills a worker or a step, it first logs what that one was doing.
  A worker process writes its own log and its output reaches the program's
  log. A failure whose log does not show where and why it stopped is itself a
  defect: fix the logging in the same turn as the failure.
- The PC program keeps `{data}/oneshot-state.json`, written whole to a new
  file and moved into place, from before it answers `health` to its end:
  `{"ready": <bool>, "tasks": [{"id": "<step>", "state": "running" | "done"
  | "failed", "attempt": <n from 1>, "pid": <the process doing it, or
  null>, "progress": <a count of work done that grows while it works>,
  "error": "<the original error, when failed>"}]}`. `ready` is true once
  first-run setup is over. Every step it runs is listed: each setup check,
  download and install, each worker, each pipeline stage. `failed` means it
  gave up on that step. The server enforces this; it is not advice:
  - a launch with no valid file fails the build check and the measurement;
  - the build check waits, with no time limit, until `ready` is true, on the
    data folder already set up. A repair is proven by that run, never by
    your report;
  - the build check then starts the program once more on that folder. With
    nothing changed, that start must reach `ready` without setting anything
    up again: one that writes 100 MB or 1,000 files and folders under
    `{data}` fails the check. Keep what is installed; when a requirement
    changes, change only that in place (add or remove the package), and make
    an environment afresh only when its Python changed or it no longer runs;
  - while the program runs, a `failed` step, a running step whose process is
    gone, a file that stays unreadable, and a running step whose `progress`
    and own processes stand still for 5 minutes each end the measurement at
    once and come back to you with the reason, however busy the rest of the
    program is. In the server's own measurement, the program and the script
    both doing nothing for 5 minutes does the same.
- Rebuild only what changed. A repair changes the code it must and
  rebuilds with the toolchain's incremental build. Never clean the build
  output or its caches, never delete or download again a runtime, a model or
  anything else under `{data}`, and never start a full rebuild from scratch,
  unless what changed is that runtime or model itself.

## When this turn ends, also

5. `.wiki/measure.json` passes the server's check, which names what is
   missing.
6. `serve.command`, or the program `app` names, comes up and answers
   `health` with 200 on the committed HEAD.
7. For a measurement repair, leave smoke aside. After the gate and startup
   check the server reruns the real episodes. For other builds every `smoke`
   stage must pass. Run affected stages locally except those needing a server-only secret. A secret
   declared only in the measurement plan is server-only. Never run those
   stages by hand or infer the owner's billing or key status from a shell.
   Complete the required done-report and identify pending server checks
   separately. The server loads current inputs for its checks.

## When the review sent this build back

A finding you change: fix it where it points. A finding you do not change,
because the fix would break another requirement or the finding is wrong:
commit a new test that pins the behaviour you defend, and answer it in exactly
one fenced block:

```oneshot-answers
[{"area": "<the finding's area, word for word>", "location": "<the finding's location, word for word>", "evidence": "<Korean: why the code is right, naming the lines and any measured value>", "breaks": ["R12"], "test": "worker/tests/test_ingest.py::test_close_delimited_body_is_failed"}]
```

`breaks` names the requirements a change would break, and `test` names the
file and test you added in this turn (`path::name`, or `path::Class::name`
inside a class). It must be a test the refused HEAD did not define: editing
an existing test does not count, and the build's own test run must pass it. Either way the turn ends on a new
commit: a HEAD already refused is never reviewed again, and a turn that adds
no commit is sent back. The review reads your answers. When you and the review
still disagree in an area, the owner decides between you.
