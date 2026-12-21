# Gemini Decision 2 for Oneshot ear and eye

2026-12-21 · 16 paired local outputs · paid Gemini API

**The optional two-model path passed the aggregate 80% criterion.** It recovered 21 of 25 Hydrogen majors (84%), cost $0.2347233 instead of $0.2947410 (20.4% saved) and took 153.2 instead of 191.2 seconds (19.9% less). Excluding text, it recovered 18/22 (81.8%). Audio alone recovered 4/7. Keep the existing automatic selection and use Hydrogen for dubbing where missed speech matters. All five ads still needed confirmation and cost more with screening.

## What the APIs accepted

| Model and v1beta method | Audio | Video | Image | Text | Output |
| --- | --- | --- | --- | --- | --- |
| gemini-4-hydrogen, generateContent | WAV 200 | MP4 200 | PNG 200 | 200 | Schema, quotes, scores, time ranges |
| gemini-decision-2, generateContent | MP3 404 | MP4 404 | PNG 404 | 404 | No result |
| gemini-decision-2, decisions | WAV 200 | MP4 200 | PNG 200 | 200 | Probability per closed question |

The first probe returned “models/gemini-decision-2 is not found for API version v1beta, or is not supported for generateContent.” The [Decisions API](https://aistudio.google.com/docs/decisions-api) accepted the media directly at `POST /v1beta/decisions`. We also tested a text-only route with independent Hydrogen transcriptions and captions. A separate account returned HTTP 402 for depleted prepaid credit. The project configuration funded the completed comparisons.

## Matched material

The replay read the retained `spec-*/measure` files and the corresponding `oneshot-initial.json` requirements and saved rubrics. It wrote temporary cuts outside the originals. Counts refer to samples, including two different windows of one recording.

| Project | Output and start offset | Samples |
| --- | --- | ---: |
| vtuber-ko-dub | m12 live, m17 video, m45 dub from 0 s, m47 dub from 60 and 180 s | 5 |
| ad-video-maker | m5 game-1, m6 franchise-1, m9 cosmetics-1, m10 prepared_food-2, m12 ad from 0 s | 5 |
| moss-image-tagger | m5 and m11 screen, m9 and m26 samples, retained PNGs | 4 |
| library-book-agent | m20 and m21 retained recommendation text | 2 |

The script limits recordings to 30 seconds, extracts mono 24 kHz WAV for listening and removes audio from video. Listening used output only. Paired original speech, long sequences, references and in-product inspections were outside this test. Historical judgments provided context. A fresh Hydrogen run on the same inputs with the production prompts, schemas and major filters supplied the reference. For example, the archived book runs each had two majors, while the replay found one and two.

## Results

The closed comparison gave both models the same task, requirements, evidence, question wording and one yes/no field per kind. Hydrogen used a boolean JSON schema. Decisions used its native `noul` probabilities with a 0.5 threshold. Byte-identical wire schemas and a direct free-form Decisions verdict are unavailable. Across 76 matched questions, relative to Hydrogen's closed answers, direct Decisions had TP/FP/TN/FN of 28/9/32/7, recall 80.0%, FPR 22.0% and agreement 78.9%. Captions yielded 29/13/28/6, 82.9%, 31.7% and 75.0%.

The table below uses production Hydrogen as reference throughout. FPR is FP/(FP+TN). Agreement is (TP+TN)/all. Each cell is a sample and kind, split by five-second start interval for timed rows and both confirmation runs. Static evidence has one interval. This creates 76 whole-sample cells or 256 timed cells, including 232 timed negatives. Many negatives inflate agreement. A screen covers all majors in a flagged cell, an upper bound on finding recall. For fresh verdicts, matching is one-to-one by cell, counting repeated findings up to the smaller count. Wording can differ within a cell. These are relative differences against a model, without independent human labels.

| Route | Majors covered or matched | TP/FP/TN/FN | FPR | Agreement | s/sample | Total s | USD | Saved |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Hydrogen production | 25/25 reference | — | — | — | 11.950 | 191.200 | 0.2947410 | — |
| Hydrogen closed | 22/25 (88%) | 20/15/39/2 | 27.8% | 77.6% | 10.644 | 170.305 | 0.2344230 | 20.5% |
| Decision 2 direct | 21/25 (84%) | 19/18/36/3 | 33.3% | 72.4% | 0.964 | 15.420 | 0.0045038 | 98.5% |
| Caption → Decision 2 | 23/25 (92%) | 21/21/33/1 | 38.9% | 71.1% | 7.650 | 122.407 | 0.1841254 | 37.5% |
| Timed Decision 2 | 20/25 (80%) | 19/33/199/5 | 14.2% | 85.2% | 0.897 | 14.353 | 0.0065718 | 97.8% |
| Caption → timed Decision 2 | 23/25 (92%) | 22/47/185/2 | 20.3% | 80.9% | 7.682 | 122.919 | 0.1861934 | 36.8% |
| Timed → fresh Hydrogen without hints | 18/25 (72%) | 17/3/229/7 | 1.3% | 96.1% | 9.997 | 159.955 | 0.2164473 | 26.6% |
| Timed → fresh Hydrogen with hints | 21/25 (84%) | 20/3/229/4 | 1.3% | 97.3% | 9.577 | 153.232 | 0.2347233 | 20.4% |

The timed screen forwarded 11/16 samples containing 23/25 reference majors. Reusing those original verdicts would overstate recall. Both confirmation runs called Hydrogen again for the whole flagged sample. The selected version passes the suspected kinds and intervals as suggestions and requires independent evidence. Variation between model calls and tuning on this small set limit generalization. One fewer match would meet the threshold exactly.

| Final path | Confirmed | Matches | Hydrogen s | Combined s | Hydrogen USD | Combined USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Dubbing | 3/5 | 4/7 | 66.033 | 41.391 | 0.0824310 | 0.0515294 |
| Video | 5/5 | 13/14 | 65.294 | 75.813 | 0.0881535 | 0.0977271 |
| Screen/image | 1/4 | 1/1 | 30.532 | 12.108 | 0.0403065 | 0.0107351 |
| Text | 2/2 | 3/3 | 29.341 | 23.919 | 0.0838500 | 0.0747317 |

Each time is the sum of sequential request wall times, excluding media preparation. Captions include the 14 Hydrogen calls ($0.180318) and reuse the direct judgments for the two text samples. The timed rows similarly reuse the six static results. The last row includes $0.0065718 in screening and $0.2281515 in confirmation. The completed comparison calls across all routes cost $1.1735351 counting reused calls once, excluding probes. Costs use returned API token usage and standard rates, without invoice reconciliation. [Hydrogen pricing](https://aistudio.google.com/docs/pricing#gemini-4-hydrogen) is $1.50 per million uncached inputs, $0.075 cached and $7.50 for output including thought tokens. The reference used 57,694 inputs, zero cached and 27,760 outputs. [Decision 2 pricing](https://aistudio.google.com/docs/pricing#gemini-decision-2) is $0.10 per million input tokens, with no output charge. The timed screen used 65,718 inputs.

## Differences on the retained files

- Missed window — m47 dub at 68–69 s “엣 나니” and 85–89 s “어쓰고 그렇지 않아 아다기”. Hydrogen marked both as incomplete translation. The 60 s cut received 0.219 and 0.357 for completeness in the corresponding bins. No question reached 0.5.
- Missed after confirmation — m47 dub at 201–203.6 s “어 떨어진다 떨어져 버렸” cut off. The 180 s window went to Hydrogen for another issue. The timed screen gave the audio defect 0.254 and the fresh verdict omitted it. On m5 game at 0–6 s, the baseline said “The front plate text is garbled and morphs across frames.” The timed screen gave product fidelity 0.381 and confirmation missed it.
- Additional observation — m9 cosmetics at 8–9 s, the selected path added “Translucent oversized lip products overlap the 5-product layout as a ghosted transition.” Hydrogen originally flagged illegible labels there. The new artifact counts as a relative false positive pending human review.
- Possible overcall — m6 franchise at 0–6 s, confirmation added “Static wide shot of the building with identical framing throughout.” The baseline flagged a lighting discontinuity at 2–3 s, with no major visual-variety finding. On m12 live at 6–10 s the new verdict added “그나이 안신시테 나이스 라이” between the baseline's two speech findings.
- Caption error — m17 video was supplied as audio only. A caption described a “plain white background”. The caption route also flagged completeness at 0–5 s (0.710) without a matching reference major. Descriptions can introduce unsupported details.
- Text tradeoff — m20 had mid-word cuts in recommendation reasons. On m21, availability “UNKNOWN” and a contradictory nonfiction label were flagged. Skipping text AI saves the call but leaves semantic checks to deterministic assertions or the owner.

## Product behavior

Select `gemini:gemini-decision-2` under the loop evaluator to use the guided path. Only confirmed windows contribute scores. The retained record includes the screening share and number confirmed. The direct spend ledger includes both stages once. Visual minimum-score gates and in-product ad inspections require Hydrogen's full verdict. Existing automatic selection stays unchanged.

The project selector defaults to automatic for existing plans. Metrics require no model, and text AI is skipped even if an older plan requested a minimum score. Planned image, UI, video and audio checks remain enabled. On restores planned text checks. Off skips output judgments and their score thresholds. Evidence, deterministic checks, owner approval and in-product inspections remain required. Change policy before a measurement or while it is stopped. A policy change invalidates pending results and requires remeasurement.

## Reproduce

Start in the repository root with PowerShell 7.4+, the repository Python environment, ffmpeg and ffprobe. Set the key through the existing project configuration. The example uses the original local data layout. The script accepts a different data directory via `--root`.

The first three Python commands make paid calls. The final command reads the files offline. Each replay writes to a fresh folder under `eval/ear-eye/results/`, which Git ignores. Keep the JSONL files private because they contain verbatim outputs.

```powershell
$env:PYTHONPATH = 'tool'
$env:PYTHONUTF8 = '1'
$project = "$HOME/PycharmProjects/wiki-agent"
$script = 'tool/eval/compare_ear_eye_decision2.py'
$source = @('--specs', "$project/raw/specs", '--env', "$project/.env")
$dir = New-Item -ItemType Directory -Force -Path "eval/ear-eye/results/$([guid]::NewGuid())"
python $script @source > "$dir/base.jsonl"
python $script @source --localize "$dir/base.jsonl" > "$dir/timed.jsonl"
python $script @source --verify > "$dir/confirmed.jsonl"
python $script --summary "$dir/timed.jsonl" --verified "$dir/confirmed.jsonl"
```

The script replays the selected path. The earlier unguided trial used the same confirmation calls with the suggestion text omitted. For the two book samples, the original baseline sent the raw output as a second text part while confirmation quoted it inside the prompt. The replay now quotes it in a single part for both verdicts. The table preserves the original measurements. Excluding these samples leaves 18/22 matches. Timing, usage and model outputs may vary on rerun.
