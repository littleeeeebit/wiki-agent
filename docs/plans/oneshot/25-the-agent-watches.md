# Step 25 — The agent watches

The overall design is in the [overview](0-overview.md). The measurement is
[step 13](13-measure-the-product.md), run in episodes by
[step 18](18-real-measurement-episodes.md), and the ear is
[step 23](23-the-agent-listens.md). This step adds an eye to the server's own
measurement: an independent evaluator model that watches the product's video
output beside its reference image and intent context, and whose evidence-backed
major findings fail automatic measurement and lead the build repair.

## Goal

A product that generates or transforms video is judged first by actually
watching its output video the way the owner watches it — checking narrative arc,
visual variety, real motion quality, reference/product fidelity, and overall
impact — with mechanical script metrics (resolution, FPS, duration, pixel delta,
schema validity) serving as supporting evidence. Any major visual or editorial
defect the eye sees goes straight back to the build repair loop with timestamped
visual evidence, without waiting for the owner.

## Why this step exists

On `ad-video-maker` (2026-12-08), the first real measurement passed every
mechanical check (720×1280, 24 fps, silent MP4, non-zero pixel delta, valid
JSON schema), yet watching `advertisement.mp4` immediately revealed a 2-cut
static slideshow with no narrative arc, the exact same centered product frame
held across both cuts with only a background color switch, a deformed can tab,
and garbled label text. Because the video was silent (`listen.silent`), the ear
did not run, and nothing in wiki-agent watched the video before handing it to
the owner.

## Video and sound

As of 2026-12-12, the [loop evaluator selection](23-the-agent-listens.md#evaluator-selection-2026-12-12)
also applies to video. Astra checks the retained video's soundtrack alongside
ordered frames in one read-only turn per 30-second window (`frames_audio`).
When the video has no soundtrack, the corresponding output window from
`listen` can supply it. Both outputs must start at the same point in playback.
The sheets sample four frames per second. Findings must respect that timing
resolution. Silent windows use the existing `frame_sequence` path.
The original-versus-output listening check still runs independently.

### Model video-input capability check (2026-12-08)

| Provider / Path | Native MP4/WebM video input | Frame-sequence image input | Role in `oneshot_watch` |
| --- | --- | --- | --- |
| **Gemini API (`generativelanguage.googleapis.com`)** | **Yes** (`video/mp4`, `video/webm` via `inline_data` / Files API) | Yes | **Default & primary backend (`native_video`)**: sees real temporal motion, pacing, cut rhythm, flicker vs camera movement directly. |
| **Codex (OpenAI Responses API / Codex CLI, e.g. `codex:gpt-6.1-sol`)** | **No** (`input_image` and document `input_file` only) | **Yes** (`ChatSession.say(images=...)`) | **Supported fallback backend (`frame_sequence`)**: evaluates timestamped extracted frames + reference image + motion telemetry in a read-only turn. |
| **Claude (Anthropic Messages API / Claude Code CLI, e.g. `opus`, `sonnet`)** | **No** (`image` and PDF/text `document` only) | **Yes** (`ChatSession.say(images=...)`) | **Supported fallback backend (`frame_sequence`)**: evaluates timestamped extracted frames + reference image + motion telemetry in a read-only turn. |
| **Antigravity (`agy:` via `tool/agent/antigravity_acp.py`)** | **No** (ACP adapter currently attaches `IMAGE_TYPES` only) | **Yes** (`ChatSession.say(images=...)`) | **Supported fallback backend (`frame_sequence`)**: evaluates timestamped extracted frames + reference image + motion telemetry in a read-only turn. |

### Why a dedicated "루프 평가" (`evaluator`) model role is required

1. Builders frequently run on `codex:gpt-6.1-sol` (or Claude), which cannot
   ingest native MP4 video directly.
2. Even when using frame-sequence vision, evaluating a builder's output with the
   exact same model family introduces self-grading bias.
3. Separating 루프 평가 (`evaluator`) into its own role slot in
   `oneshot.Models` lets the owner keep `build` on `codex:gpt-6.1-sol` while
   running measurement video evaluation on Gemini native video
   (`gemini:gemini-4-hydrogen`, default), or explicitly switching `evaluator` to
   another Gemini API model, Claude, Codex, or Antigravity whenever desired.

## Requirements

- **W1 — Dedicated loop evaluator model role (`evaluator`)**
  - Add `evaluator: Role = Role()` to `tool/main/oneshot.py` (`Models`), register
    `GROUPS["watch"] = "evaluator"`, `ROLES["watch"]`, and add `"evaluator": "watch"`
    to `tool/main/oneshot_switch.py` (`ROLE_OF`).
  - Empty `evaluator.model` defaults to native Gemini video
    (`gemini:gemini-4-hydrogen`, using the app's `GEMINI_API_KEY`, safety filters
    off, `thinkingLevel: "medium"`, `temperature: 0`, matching `oneshot_ear.py`).
  - `oneshot_switch.checked()` accepts:
    - `""` (default `gemini:gemini-4-hydrogen`),
    - `gemini:<model-id>` (strict regex `[a-z0-9][a-z0-9._-]{0,63}`, effort empty
      or `low`/`medium`/`high` mapped to `thinkingLevel` with `medium` default),
    - any valid Claude, Codex (`codex:...`), or Antigravity (`agy:...`) model
      already accepted by `oneshot_switch.checked()`.
  - `oneshot_switch.switch()` allows changing `evaluator` while a run is stopped
    without forcing a builder handoff (switching only `evaluator` does not
    invalidate code or trigger a build-turn handoff, similar to `research`).
  - `oneshot_switch.provider_ready()` checks `GEMINI_API_KEY` availability for
    `gemini:...` models (and delegates to existing CLI login checks for
    `claude`/`codex`/`agy`).
- **W2 — Dual evaluation backend in `tool/main/oneshot_watch.py`**
  - **Backend A (`native_video`)** when `evaluator` is `""` or `gemini:...`:
    - Uses `ffmpeg`/`ffprobe` (in a contained process job, cancellable via `halt`)
      to normalize the video into <= 30-second MP4 windows (max 720p long edge,
      H.264/yuv420p, no audio re-check needed, target <= 15 MB per window so
      `inline_data` succeeds reliably).
    - Sends each window's `video/mp4` bytes alongside any optional reference
      image (`watch.reference`, `inline_data`), optional structured intent/storyboard
      context (`watch.context`), `watch.what`, `watch.criteria`, and the spec's
      `requirements` to Gemini `generateContent`.
    - Tracks USD cost using the model's pricing table when known (defaulting to
      `0.0` / unknown-safe calculation when a custom `gemini:` id has no entry).
  - **Backend B (`frame_sequence`)** when `evaluator` is a Claude, Codex, or
    Antigravity model:
    - Uses `ffmpeg`/`ffprobe` to extract timestamped JPEG/PNG frames across each
      window (default 1 fps up to `MAX_FRAMES = 20` per window, always including
      first/last frames, burning or labeling exact second timestamps, plus
      optional reference image(s) keeping total attached images <= 24).
    - Computes lightweight per-frame motion telemetry (resolution, duration, fps,
      frame-to-frame luminance MAD / static-span summary) to help frame-only
      models distinguish genuine motion from frozen slideshows.
    - Runs an isolated read-only turn through `oneshot.turned` (using role
      `"watch"`, `images=tuple(files)`, expecting a fenced `oneshot-watch` JSON
      block) and parses the exact same verdict schema as Backend A.
    - Never exposes raw secrets: all text saved to `watch/eye.json` and `record`
      is masked with `hide`.
- **W3 — `.wiki/measure.json` `watch` plan contract & enforcement**
  - Add optional top-level `watch` to `oneshot_measure_plan.checked()`:
    - Active form:
      ```json
      "watch": {
        "what": "<Korean: what video output is being judged>",
        "output": "watch/ad.mp4",
        "reference": "watch/source.jpg",
        "context": "watch/storyboard.json",
        "criteria": ["<Korean/English extra check>", "..."]
      }
      ```
      - `what`: required non-empty string (<= 500 chars).
      - `output`: required relative path directly under `watch/`
        (`watch/[\w.-]+`) with suffix in `{".mp4", ".webm"}`.
      - `reference`: optional relative path directly under `watch/` with suffix
        in `{".png", ".jpg", ".jpeg", ".webp"}`.
      - `context`: optional relative path directly under `watch/` with suffix in
        `{".json", ".txt", ".md"}`.
      - `criteria`: optional list of <= 12 non-empty strings (<= 300 chars each).
    - Inactive form: `{"no_video": "<Korean: why this product produces no video>"}`.
    - Reject active `watch` when `clips` is `false`.
    - Preserve full backwards compatibility for existing plans without `watch`
      (e.g. audio-only plans with `.wav` clips and existing unit tests).
  - Runtime enforcement in `oneshot_measure.measure`:
    - If `watch` is active, `{out}/watch/<output>` must exist as a plain file
      (no symlinks/hardlinks, 0 < size <= 512 MB); otherwise fail measurement with
      `눈이 볼 영상 출력이 없다`.
    - If `watch` is absent or `no_video`, yet `{out}/clips/` contains any video
      clip (`.mp4` or `.webm`) on a non-partial run, fail measurement with a
      clear Korean error telling the build agent to declare `watch` in
      `.wiki/measure.json` so generated videos are never silently skipped.
- **W4 — Evidence-backed rubric and failure gating**
  - Scores (1–5 integers) returned per window:
    - `narrative_arc`: story progression / beginning-middle-end (기승전결) or
      clear dramatic/functional flow suited to the target duration.
    - `visual_variety`: shot scale, framing, composition, and pacing variety
      across cuts (flags static centered slideshows).
    - `motion_quality`: genuine temporal camera/subject motion and visual
      coherence (flags frozen stills, flicker, severe artifacts).
    - `product_fidelity`: preservation of the reference subject's identity,
      shape, proportions, and legible labels/details (when reference exists;
      otherwise visual consistency across cuts).
    - `ad_impact`: overall fitness against the product requirements and intent.
  - Finding schema:
    ```json
    {
      "start": 0.0,
      "end": 3.0,
      "kind": "narrative_arc | visual_variety | motion_quality | product_fidelity | ad_impact | artifact | scope",
      "stage": "storyboard | keyframe | motion | composition | rendering | other",
      "severity": "major | minor",
      "seen": "<concrete visual observation at this timestamp>",
      "expected": "<what the requirements, reference, or storyboard call for>",
      "watched": "<Korean: concrete problem statement for the builder>"
    }
    ```
  - **Evidence rule**: `major(f)` is true only when `f["severity"] == "major"`,
    `f["kind"] != "scope"`, and both `f["seen"]` and `f["expected"]` are
    non-empty strings. Findings missing either side are kept as notes/minor and
    never fail a measurement.
  - **Infrastructure failure isolation (`Blind`)**: Missing `GEMINI_API_KEY`,
    missing `ffmpeg`/`ffprobe`, HTTP/CLI refusal, timeout, or malformed verdict
    raises `Blind` and stops the measurement for the owner (`unjudged`) without
    counting against `measure_fails`.
- **W5 — Measurement, repair, review, and prompt integration**
  - `oneshot_kept.py`: add `WATCH_VIDEO`, `WATCH_IMAGE`, `WATCH_CONTEXT`,
    `watch_of(raw, watch, hide)`, and extend `kept_from(..., watch=...)` to
    safely copy `watch` assets and `watch/watched.json` into `{out}/watch/`,
    never following links and masking all metadata.
  - `oneshot_measure.py`:
    - Call `watch_.see(...)` after the script completes (beside `ear_.hear`),
      storing summary in `record["eye"]` (`model`, `backend`, `windows`,
      `scores`, `major` up to 40, `majors`, `minor`, `usd`) and full detail in
      `{out}/watch/eye.json`.
    - In `auto` mode, `watch_.failing(record)` fails the measurement with
      `눈이 큰 문제 N개를 봤다 — <first two findings in Korean>`.
    - In `oneshot_measure.fixing()`, include `watch_.text(...)` beside
      `ear_.text(...)` ahead of mechanical metrics so the repair turn leads with
      what the eye saw (including `stage`, timestamp, `seen`, `expected`,
      `watched`).
  - `oneshot_measure_episodes.py`: include `watch_.failing(record)` in
    `failure(record)`.
  - `oneshot_review.py`: include `record["eye"]` in `measured_text()` alongside
    `record["ear"]`.
  - `oneshot_tell_prompt.py`: extend the "wiki-agent's own measurement
    infrastructure" rule to name both the ear and the eye (`watch`), so design
    rewrites never bake wiki-agent's watcher into the product's design.
  - `tool/prompts/oneshot-measure-contract.md`: document section `9. watch` in
    the measurement contract for build turns.
- **W6 — UI support (`web/`)**
  - `web/src/lib/oneshot.ts`:
    - Add `evaluator` to `Models`, `ROLE` (`evaluator: '루프 평가'`), and
      `DEFAULT_NAME` (`evaluator: 'gemini-4-hydrogen (기본 · 네이티브 영상)'`).
    - Extend `MeasureView['plan']` with optional `watch?: { what: string } | { no_video: string }`.
    - Extend `MeasureRun` with optional `eye?: { model: string; backend: 'native_video' | 'frame_sequence'; windows: number; scores?: Record<string, number>; major: { start: number; end: number; kind: string; stage?: string; seen: string; expected: string; watched: string }[]; majors: number; minor: number; usd?: number }`.
  - `web/src/components/OneshotModels.tsx` & `web/src/components/Oneshot.tsx`:
    - Show the `루프 평가` picker in `ModelPicker` (intake & `[모델 바꾸기]`)
      and `ModelsList`, offering the default native Gemini video option,
      explicit Gemini native option(s), and existing Claude/Codex/AGY models
      (noting that non-Gemini models evaluate via extracted frame sequences).
    - Add `watch: '영상 평가'` to `DID`.
  - `web/src/components/OneshotMeasure.tsx`:
    - Show `watch` status in the measurement plan description (analogous to
      `listen`).
    - Render `run.eye` summary (evaluator model, `네이티브 영상` vs `프레임 시퀀스`
      badge, scores, major/minor counts, and expandable major findings list) in
      `Result`.

## Architecture & File Map

| File | Responsibility |
| --- | --- |
| `tool/main/oneshot_watch.py` (new) | Eye module: `Blind`, `watches`, `watched`, `prepare_video`, `prepare_frames`, `see`, `major`, `failing`, `reason`, `text`, Gemini native video caller, and `ChatSession`/read-only frame-sequence caller. |
| `tool/main/oneshot_kept.py` | `WATCH_VIDEO`, `WATCH_IMAGE`, `WATCH_CONTEXT`, `watch_of`, `kept_from(..., watch=...)`. |
| `tool/main/oneshot_measure_plan.py` | `watched_plan` validation in `checked()`. |
| `tool/main/oneshot_measure.py` | Wire `watch_` into `measure()`, missing-watch guard for video clips, `unwatched` failure, and `fixing()`. |
| `tool/main/oneshot_measure_episodes.py` | Include `watch_.failing(record)` in `failure()`. |
| `tool/main/oneshot_review.py` | Include `eye` in `measured_text()`. |
| `tool/main/oneshot_tell_prompt.py` | Mention `eye` beside `ear` as wiki-agent-owned infrastructure. |
| `tool/main/oneshot.py` | Add `evaluator` to `Models`, `GROUPS["watch"] = "evaluator"`, register default role. |
| `tool/main/oneshot_switch.py` | Add `"evaluator": "watch"` to `ROLE_OF`, validate `gemini:...` model IDs, `provider_ready`, and no-handoff switch behavior. |
| `tool/prompts/oneshot-measure-contract.md` | Add part `9. watch` contract instructions. |
| `web/src/lib/oneshot.ts` | Types & labels for `evaluator`, `plan.watch`, `MeasureRun.eye`. |
| `web/src/components/OneshotModels.tsx` | `루프 평가` model picker & display. |
| `web/src/components/Oneshot.tsx` | Initialize `evaluator: NO_ROLE` in `Intake`. |
| `web/src/components/OneshotMeasure.tsx` | Render `watch` plan note and `eye` verdict summary. |
| `tool/test_oneshot_watch.py` (new) | Comprehensive unit tests covering plan validation, `watch_of`/`kept_from` security & masking, Gemini native video backend, Claude/Codex/AGY frame-sequence backend, evidence gate, `Blind` isolation, missing-watch guard on `.mp4` clips, `fixing()`/`measured_text()` formatting, and `evaluator` model switching. |

## Done when

1. A measurement with an active `watch` plan runs `oneshot_watch.see` using the
   run's `evaluator` model:
   - default / `gemini:...` runs native MP4 video evaluation against Gemini API;
   - Claude / Codex / Antigravity `evaluator` extracts timestamped frames and
     runs a read-only image evaluation turn producing the same verdict schema.
2. Evidence-backed major findings (`seen` + `expected`, `kind != "scope"`) fail
   `auto` measurement with `눈이 큰 문제 N개를 봤다 — ...` and appear at the top
   of `oneshot_measure.fixing()` repair instructions.
3. Findings missing `seen` or `expected`, or marked `scope`, never fail a
   measurement.
4. A run whose measuring script emits `.mp4`/`.webm` clips without declaring
   `watch` fails `auto` measurement with a clear Korean prompt to declare
   `watch`, while existing audio-only/non-video plans and tests continue passing
   unchanged.
5. `Blind` failures (missing key, missing ffmpeg, refused/malformed model reply)
   stop the run cleanly for the owner without incrementing `measure_fails`.
6. `evaluator` ("루프 평가") is selectable at intake and switchable while
   stopped via `[모델 바꾸기]`, independent of `build` (e.g. `build = codex:gpt-6.1-sol`,
   `evaluator = gemini-4-hydrogen` or `opus`).
7. All new and affected backend pytest suites and frontend typecheck/build
   checks pass cleanly.
