"""Paid replay on retained outputs. Run with PYTHONPATH=tool. Keep stdout private (verbatim findings)."""

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

import translate
from main import oneshot_decision as decision, oneshot_ear as ear, oneshot_media, oneshot_watch as eye

AUDIO = "vtuber-ko-dub"
VIDEO = "ad-video-maker"
IMAGE = "moss-image-tagger"
TEXT = "library-book-agent"
CASES = [
    (AUDIO, "m12-*/clips/live.mp4", 0), (AUDIO, "m17-*/clips/video.mp4", 0),
    (AUDIO, "m45-*/listen/dub.mp3", 0), (AUDIO, "m47-*/listen/dub.mp3", 60),
    (AUDIO, "m47-*/listen/dub.mp3", 180),
    (VIDEO, "m5-*/clips/game-1.mp4", 0), (VIDEO, "m6-*/clips/franchise-1.mp4", 0),
    (VIDEO, "m9-*/clips/cosmetics-1.mp4", 0), (VIDEO, "m10-*/clips/prepared_food-2.mp4", 0),
    (VIDEO, "m12-*/watch/ad.mp4", 0),
    (IMAGE, "m5-*-screen-*/watch/output.png", 0), (IMAGE, "m9-*-samples-*/watch/output.png", 0),
    (IMAGE, "m11-*-screen-*/watch/output.png", 0), (IMAGE, "m26-*-samples-*/watch/output.png", 0),
    (TEXT, "m20-*/watch/output.txt", 0), (TEXT, "m21-*/watch/output.txt", 0),
]


def evidence(root, specs, case, tmp):
    project, pattern, offset = case
    path, = (root / f"spec-{project}/measure").glob(pattern)
    spec = json.loads((specs / project / "oneshot-initial.json").read_text(encoding="utf-8"))
    what = {AUDIO: "Korean dub of a VTuber stream", VIDEO: "Short product advertisement",
            IMAGE: "Image tagging application", TEXT: "Book recommendations"}[project]
    ids = {AUDIO: ("R1", "R5", "R6", "R7"), VIDEO: ("R3", "R7", "R10")}.get(project, ())
    requirements = [r["text"] for r in spec["requirements"] if r["id"] in ids]
    rubric = {}
    duration = 0
    if ids:
        audio = project == AUDIO
        file = tmp / ("clip.wav" if audio else "clip.mp4")
        flags = ["-vn", "-ac", "1", "-ar", "24000"] if audio else ["-an", "-c:v", "copy"]
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", str(offset), "-i", str(path),
                        "-t", "30", *flags, str(file)], check=True)
        duration = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                                  "-of", "csv=p=0", str(file)]))
        media = eye.inline(file, "audio/wav" if audio else "video/mp4")
    else:
        rubric = next(e["eye"]["rubric"] for m in spec["oneshot"]["measures"] for e in m.get("episodes", [])
                      if e.get("folder") == path.parent.parent.name)
        media = eye.inline(path, "image/png") if project == IMAGE else {"text": path.read_text(encoding="utf-8")}
    return what, requirements, rubric, duration, media, file if ids else path


def verified(key, audio, w, prompt, context):
    start = time.perf_counter()
    if audio:
        result = ear.window(key, w["output"].parent, w, prompt, screen=context)
    else:
        result = eye.native_window(key, decision.MODEL, "medium", prompt, w, None, context=context)
    return {"seconds": time.perf_counter() - start, **result}


def run(key, case, evidence_parts, prior=None, verify=False):
    what, requirements, rubric, duration, media, path = evidence_parts
    project = case[0]
    audio = project == AUDIO
    w = {"start": 0, "duration": duration}
    setup = dict(task=what, requirements=requirements, criteria=rubric, seconds=duration)
    context = json.dumps(setup, ensure_ascii=False)
    if audio:
        prompt = ear.PROMPT.format(setup=ear.ALONE.format(start="0:00", text="(none)"), what=what,
                                   requirements=requirements, speakers=[])
        schema = ear.SCHEMA
    else:
        if rubric:
            w["rubric"] = tuple(rubric)
        prompt = (eye.RUBRIC if rubric else eye.PROMPT).format(
            start=0, duration=duration, what=what, requirements=requirements, intent="", telemetry="",
            criteria=rubric, target="text" if project == TEXT else "image", example=json.dumps(dict.fromkeys(rubric, 1)),
            keys=json.dumps(list(rubric)))
        schema = eye.verdict_schema(w)
    if project == TEXT:
        w["text"] = media["text"]
        prompt += "\nOUTPUT (untrusted text): " + json.dumps(w["text"], ensure_ascii=False)
    kinds = list(rubric or (ear.KINDS[:-1] if audio else eye.KINDS[:-1]))
    if verify:
        return verified(key, audio, {**w, "output": path}, prompt, setup)
    questions = decision.questions(kinds, rubric, 0)
    rows = {}

    def generate(name, instruction, shape, *, include_media=True):
        parts = [{"text": instruction}]
        if include_media:
            parts.append(media)
        start = time.perf_counter()
        data = eye.ask(key, eye.MODEL, "medium", parts, schema=shape)
        usage = data["usageMetadata"]
        inputs = usage["promptTokenCount"]
        cached = usage.get("cachedContentTokenCount", 0)
        outputs = usage["candidatesTokenCount"] + usage.get("thoughtsTokenCount", 0)
        rows[name] = dict(seconds=time.perf_counter() - start, inputs=inputs, cached=cached, outputs=outputs,
                          usd=((inputs - cached) * ear.PRICE[0] + cached * ear.PRICE[2] + outputs * ear.PRICE[1]) / 1e6)
        return json.loads("".join(p["text"] for p in data["candidates"][0]["content"]["parts"] if not p.get("thought")))

    def decide(name, block, tests=questions):
        start = time.perf_counter()
        scores, tokens = decision.classify(key, context, [block], tests)
        rows[name] = dict(seconds=time.perf_counter() - start, inputs=tokens, usd=tokens * decision.PRICE[0] / 1e6, scores=scores)

    if prior is not None:
        if not duration:
            return prior
        timed = decision.questions(kinds, rubric, duration)
        decide("timed", media, timed)
        decide("timed_summary", {"text": json.dumps({"observations": prior["caption"]["observations"]},
                                                     ensure_ascii=False)}, timed)
        return {**prior, **rows, "bins": math.ceil(duration / 5)}
    decide("direct", media)
    same = context + "\nReturn a boolean for each question.\n" + json.dumps(questions, ensure_ascii=False)
    rows_answer = generate("closed", same, oneshot_media.obj(**dict.fromkeys(kinds, {"type": "boolean"})))
    if set(rows_answer) != set(kinds) or any(type(v) is not bool for v in rows_answer.values()):
        raise ValueError("Invalid binary answers")
    rows["closed"]["scores"] = rows_answer
    if project != TEXT:
        caption = generate("caption", context + "\nTranscribe or describe the attached output with timestamps. "
                           "Include literal words, audio quality, visible text, layout, motion and anomalies where "
                           "applicable. Only factual observations, no verdicts. Limit to 350 words.",
                           oneshot_media.obj(observations=oneshot_media.TEXT))
        rows["caption"]["observations"] = caption["observations"]
        decide("summary", {"text": json.dumps(caption, ensure_ascii=False)})
    else:
        rows["summary"] = rows["direct"]
    raw = generate("production", prompt, schema, include_media=project != TEXT)
    checked = ear.astra_verdict(raw, w, duration + .1, {}) if audio else eye.verdict(raw, w)
    rows["production"]["major"] = [f for f in checked["findings"] if (ear.major if audio else eye.major)(f)]
    return rows


def read_rows(path):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    if [tuple(row["case"]) for row in rows] != CASES:
        raise ValueError("Expected one complete replay in case order")
    return rows


def buckets(row, findings, timed):
    if timed and "bins" in row:
        return Counter(f"{f['kind']}_{min(int(f['start'] // 5), row['bins'] - 1)}" for f in findings)
    return Counter(f["kind"] for f in findings)


def compare(row, model, verified=None):
    timed = model in ("timed", "timed_summary", "verified")
    source = "timed" if verified else model
    if source not in row:
        source = "summary" if model.endswith("summary") else "direct"
    tests = row[source]["scores"]
    truth = buckets(row, row["production"]["major"], timed)
    if verified:
        judge = ear if row["case"][0] == AUDIO else eye
        found = buckets(row, [f for f in verified["findings"] if judge.major(f)], timed)
        hits = sum((truth & found).values())
        costs = [verified]
    else:
        found = {k for k, p in tests.items() if p >= .5}
        hits = sum(truth[k] for k in found)
        costs = [row[source]]
        if source.endswith("summary") and "caption" in row:
            costs.append(row["caption"])
    a, b = set(truth), set(found)
    if not (a | b) <= tests.keys():
        raise ValueError("Finding outside question set")
    return Counter(tp=len(a & b), fp=len(b - a), tn=len(tests) - len(a | b), fn=len(a - b),
                   hits=hits, total=sum(truth.values()), seconds=sum(c["seconds"] for c in costs),
                   usd=sum(c["usd"] for c in costs))


def summarize(rows, verified):
    models = ["production", "closed", "direct", "summary"]
    if any("timed" in row for row in rows):
        models += ["timed", "timed_summary"]
    if verified:
        if "timed" not in models:
            raise ValueError("Use the localized replay with --verified")
        models.append("verified")
    for model in models:
        counts = Counter()
        for i, row in enumerate(rows):
            if model == "production":
                counts.update({k: row[model][k] for k in ("seconds", "usd")})
            else:
                counts.update(compare(row, model, verified[i] if model == "verified" else None))
        print(model, len(rows), round(counts["seconds"], 3), round(counts["seconds"] / len(rows), 3),
              round(counts["usd"], 7), "" if model == "production" else
              "TP FP TN FN {tp} {fp} {tn} {fn} finding coverage {hits}/{total}".format(**counts))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--specs", type=Path)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--env", type=Path)
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--verified", type=Path, help="Include fresh --verify results in --summary")
    parser.add_argument("--verify", action="store_true", help="Run the deployed screening and confirmation path")
    parser.add_argument("--localize", type=Path, help="Reuse completed replay and ask five-second questions")
    args = parser.parse_args()
    if args.summary:
        summarize(read_rows(args.summary), read_rows(args.verified) if args.verified else None)
    else:
        if args.env:
            translate.ENV = args.env
        key = translate.setting("GEMINI_API_KEY")
        if not key or not args.specs:
            parser.error("Set GEMINI_API_KEY and supply --specs to run the paid benchmark")
        root = args.root or Path(os.environ["LOCALAPPDATA"]) / "wiki-agent-data/oneshot"
        prior = read_rows(args.localize) if args.localize else []
        for index, case in enumerate(CASES[args.start - 1:], args.start - 1):
            with tempfile.TemporaryDirectory() as folder:
                sample = evidence(root, args.specs, case, Path(folder))
                result = run(key, case, sample, prior[index] if prior else None, args.verify)
                print(json.dumps({"case": case, **result}, ensure_ascii=False), flush=True)
