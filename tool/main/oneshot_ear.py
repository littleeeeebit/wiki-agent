"""oneshot step 23: the ear — a model that hears the product's output beside the real original.

`docs/plans/oneshot/23-the-agent-listens.md` is the design.
The measuring script leaves the product's whole output (`listened`), and the measurement keeps it in `{out}/listen/`.
`hear` then fetches the original itself, cuts both into windows and asks the evaluator window by window.
Its major findings fail the server's own measurement and lead the repair (`text`).
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from pathlib import Path

from common import masked, process

from . import oneshot, oneshot_media
from .oneshot_kept import LISTEN, listen_of, spelled, written

WINDOW = 30   # seconds of sound in one request: the trial's size (2026-12-03)
FETCH_SECONDS, CUT_SECONDS = 60 * 60, 20 * 60

# The owner's pick (2026-12-03): right on 83 of 89 findings and every spot any model got right, on vtuber-ko-dub m43.
MODEL = "gemini-4-hydrogen"
# US dollars per million tokens (input, output with thinking), the standard tier as third-party price pages gave
# it on 2026-12-03; Google's own page did not list the model yet.
PRICE = (1.50, 7.50)
URL = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
# The owner's rule for every Gemini call: no safety filter, thinking fixed at medium.
SAFETY_OFF = [{"category": c, "threshold": "OFF"} for c in (
    "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH", "HARM_CATEGORY_SEXUALLY_EXPLICIT",
    "HARM_CATEGORY_DANGEROUS_CONTENT", "HARM_CATEGORY_CIVIC_INTEGRITY")]
KINDS = ("naturalness", "speaker_match", "emotion", "timing", "completeness", "clean", "scope")
AT_ONCE, SECONDS = 4, 300
SHOWN = 40   # major findings the record keeps; every finding stays in `listen/ear.json`

PAIRED = """Two time-aligned audio files follow: ORIGINAL, the real source, and OUTPUT, what the product made of
the same span; second N of one is second N of the other. This window starts {start} into the input."""
ALONE = """One audio file follows: OUTPUT, what the product made; there is no original sound to compare. This
window starts {start} into the output. The text the output should say, from the measurement (may be empty; this
window covers only part of it):
{text}

Where the instructions below say ORIGINAL, read what the output should say: this text, or the requirements."""
PROMPT = """You are the ear of a product under test. {setup}

What the output is: {what}

The product's requirements (judge only against these):
{requirements}

The speakers the measurement knows (may be empty):
{speakers}

Listen to both and judge the OUTPUT as its user would hear it. Score 1-5 each: naturalness (sounds like a
person), speaker_match (each voice matches its speaker in the original), emotion (laughter, excitement, tone
carried over), timing (lines start and end with the original's), completeness (every line the requirements
cover is converted; nothing left in the original language, nothing missing), clean (no glitches, cut-off words,
doubled voices or noise).

List every problem you actually hear:
- `start`/`end`: seconds from the start of these files.
- `original`: the exact words spoken in the ORIGINAL there. `output`: the exact words in the OUTPUT there, or
  "무음" when it is silent. A finding without both is not evidence.
- `kind`: one of naturalness, speaker_match, emotion, timing, completeness, clean; or `scope` for speech or a
  part the requirements do not cover (another language, music), which is never a fault.
- `severity`: `major` when a user would notice it: a line lost, left in the original language, a wrong
  speaker's voice, a sound defect; else `minor`.
- `heard`: in Korean, concretely, who says what and what is wrong.
Pitch never tells a speaker's gender, and women with low voices are common: name a speaker from the list, or
as 화자 A, 화자 B; never by a gender guessed from the voice. Report only what you hear. An empty list is fine.

Answer JSON only:
{{"scores": {{"naturalness": n, "speaker_match": n, "emotion": n, "timing": n, "completeness": n, "clean": n}},
 "findings": [{{"start": s, "end": s, "kind": "...", "severity": "major|minor", "original": "...",
 "output": "...", "heard": "..."}}]}}"""


class Deaf(Exception):
    """The ear could not hear. Evaluator failures are never the build's fault."""


def clock(t: float) -> str:
    return f"{int(t) // 60}:{int(t) % 60:02d}"


def ask(key: str, parts: list) -> dict:
    """One `generateContent` call, retried once on a server error or a dropped connection. `Deaf` when the key
    or the request is refused, or no answer comes."""

    body = json.dumps({"contents": [{"role": "user", "parts": parts}], "safetySettings": SAFETY_OFF,
                       "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                            "thinkingConfig": {"thinkingLevel": "medium"}}}).encode()
    req = urllib.request.Request(URL, data=body, headers={"x-goog-api-key": key, "content-type": "application/json"})
    for attempt in (0, 1):
        try:
            with urllib.request.urlopen(req, timeout=SECONDS) as r:
                return json.load(r)
        except urllib.error.HTTPError as exc:
            if exc.code < 500 and exc.code != 429 or attempt:
                raise Deaf(f"Gemini 가 귀의 요청을 거절했다 (HTTP {exc.code})") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt:
                raise Deaf(f"Gemini 에 닿지 못했다 ({type(exc).__name__})") from None
        time.sleep(10)
    raise Deaf("Gemini 가 답하지 않았다")


def window(key: str, folder: Path, w: dict, prompt: str) -> dict:
    """One window heard: its scores, and each finding on the input's timeline, `evidence` when it quotes both."""

    parts = [{"text": prompt}]
    for label, side in (("ORIGINAL:", "original"), ("OUTPUT:", "output")):
        if not w.get(side):
            continue
        p = folder / w[side]
        parts += [{"text": label}, {"inline_data": {"mime_type": LISTEN[p.suffix.lower()],
                                                    "data": base64.b64encode(p.read_bytes()).decode()}}]
    r = ask(key, parts)
    u = r.get("usageMetadata") or {}
    usd = (u.get("promptTokenCount", 0) * PRICE[0]
           + (u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)) * PRICE[1]) / 1e6
    try:
        text = "".join(p.get("text", "") for p in r["candidates"][0]["content"]["parts"] if not p.get("thought"))
        answer = json.loads(text)
        # An answer the ear cannot read is no verdict: never taken for "nothing heard" (an empty list is one).
        if not isinstance(answer, dict) or not isinstance(answer.get("findings"), list) \
                or not all(isinstance(f, dict) for f in answer["findings"]):
            raise ValueError
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        raise Deaf(f"귀가 {clock(w['start'])} 창에 판정을 내지 않았다"
                   f"{' (' + str(r['promptFeedback'].get('blockReason')) + ')' if r.get('promptFeedback') else ''}") from None
    return {**verdict(answer, w), "usd": usd}


def verdict(answer: dict, w: dict, hide=None) -> dict:
    found = []
    for f in answer["findings"]:
        try:
            a = min(max(float(f.get("start") or 0), 0), 60)
            b = min(max(float(f.get("end") or a), a), 60)
        except (TypeError, ValueError):
            a = b = 0.0
        kind = f.get("kind") if f.get("kind") in KINDS else "naturalness"
        said = {k: masked(str(f.get(k) or "").strip(), hide)[:300] for k in ("original", "output", "heard")}
        found.append({"start": round(w["start"] + a, 1), "end": round(w["start"] + b, 1), "kind": kind,
                      "severity": "major" if f.get("severity") == "major" and kind != "scope" else "minor",
                      **said, "evidence": bool(said["original"] and said["output"])})
    scores = answer["scores"] if isinstance(answer.get("scores"), dict) else {}
    return {"start": w["start"], "scores": scores, "findings": found}


def astra_verdict(answer, w: dict, duration: float, hide: dict) -> dict:
    if not isinstance(answer, dict) or not isinstance(answer.get("scores"), dict) \
            or not all(type(answer["scores"].get(k)) is int and 1 <= answer["scores"][k] <= 5 for k in KINDS[:-1]) \
            or not isinstance(answer.get("findings"), list):
        raise ValueError("소리 판정에는 1–5점의 여섯 scores와 findings 목록이 필요하다")
    for f in answer["findings"]:
        if not isinstance(f, dict) or f.get("kind") not in KINDS or f.get("severity") not in ("major", "minor") \
                or any(type(f.get(k)) not in (float, int) for k in ("start", "end")) \
                or not 0 <= f["start"] <= f["end"] <= duration \
                or not all(isinstance(f.get(k), str) for k in ("original", "output", "heard")) or not f["heard"].strip():
            raise ValueError("소리 판정의 시간이나 근거가 올바르지 않다")
    return verdict({**answer, "scores": {k: answer["scores"][k] for k in KINDS[:-1]}}, w, hide)


def major(f: dict) -> bool:
    """A finding that fails the server's measurement: major, quoted on both sides, and within the requirements."""

    return f["severity"] == "major" and f["evidence"] and f["kind"] != "scope"


def heard(folder: Path, spec: dict, plan: dict, key: str | None, halt, *, astra_store=None, hide=None) -> dict | None:
    """Every window in `folder` (`{out}/listen`) heard, kept whole in `ear.json` beside them; the record's summary
    returned, or `None` when `halt` stopped it. `Deaf` when it could not hear, which stops the run for the owner."""

    if not key and not astra_store:
        raise Deaf("Gemini 키가 없어 귀가 듣지 못한다 — `.env` 에 GEMINI_API_KEY 를 넣고 [실측 시작]을 누른다")
    pairs = json.loads((folder / "pairs.json").read_text(encoding="utf-8"))
    given = json.loads((folder / "heard.json").read_text(encoding="utf-8"))   # what the script left (`listen_of`)
    context = {"what": plan["listen"]["what"], "text": given.get("text") or "",
               "requirements": json.dumps(spec.get("requirements") or [], ensure_ascii=False),
               "speakers": json.dumps(given.get("speakers") or [], ensure_ascii=False)}

    failed = threading.Event()   # this ear's own failure, told apart from the owner's stop (`halt`)

    def one(w: dict) -> dict | None:
        if halt.is_set() or failed.is_set():
            return None
        try:
            setup = (PAIRED if w.get("original") else ALONE).format(start=clock(w["start"]), text=context["text"] or "(none)")
            prompt = PROMPT.format(setup=setup, **context)
            if astra_store:
                audio = tuple(folder / w[k] for k in ("original", "output") if w.get(k))
                duration = seconds(folder / w["output"], halt)
                if duration is None:
                    return None
                if not math.isfinite(duration) or duration <= 0:
                    raise Deaf("출력 음성 구간의 길이가 올바르지 않다")
                duration = min(duration, w["duration"])
                prompt += f"\nUse offsets within this OUTPUT window only, from 0 to {duration:.3f} seconds."
                return oneshot_media.turn(astra_store, masked(prompt, hide), "oneshot-listen",
                                          lambda v: astra_verdict(v, w, duration, hide), halt, hide, audio=audio)
            return window(key, folder, w, prompt)
        except BaseException:
            failed.set()   # before this thread takes another window: none is asked after a failure
            raise

    # CLI turns update one shared spend record. Keep those turns in order.
    with ThreadPoolExecutor(1 if astra_store else AT_ONCE) as pool:
        futures = [pool.submit(one, w) for w in pairs["windows"]]
        done, _ = wait(futures, return_when=FIRST_EXCEPTION)
        if bad := next((f.exception() for f in done if f.exception()), None):
            pool.shutdown(cancel_futures=True)
            raise bad
        windows = [f.result() for f in futures]
    if halt.is_set() or None in windows:
        return None
    findings = [f for w in windows for f in w["findings"]]
    model = oneshot.ASTRA if astra_store else MODEL
    written(folder / "ear.json", json.dumps({"model": model, "windows": windows}, ensure_ascii=False, indent=1))
    big = [f for f in findings if major(f)]
    return {"model": model, "windows": len(windows), "major": big[:SHOWN], "majors": len(big),
            "minor": len(findings) - len(big), "usd": round(sum(w["usd"] for w in windows), 4)}


NO_OUTPUT = "귀가 들을 출력이 없다 — `listen.output`"


def hears(plan: dict) -> bool:
    """Whether the ear must hear this plan's measurement: one with `listen` that is not silent."""

    return bool(plan.get("listen")) and "silent" not in plan["listen"]


def listened(raw: Path, plan: dict, hide: dict[str, str]) -> dict | None:
    """The output a `listen` plan's script left (`listen_of`), `{"error": ...}` when there is none to hear, and
    `None` for a plan without `listen` or a silent one."""

    if not hears(plan):
        return None
    try:
        return listen_of(raw, plan["listen"], hide)
    except OSError as exc:
        return {"error": f"귀가 들을 출력을 읽지 못했다 ({type(exc).__name__})"}


def ran(command: list[str], halt, seconds: int, what: str) -> str | None:
    """`command` run to its end, it and every process it starts held in one job, so a stop, the deadline or the
    server dying ends them all (yt-dlp hands a download to ffmpeg). What it printed; `None` when `halt` stopped it,
    `Deaf` with `what` when it failed or overran. The reason carries the child's whole error output: `hear` masks it,
    then cuts it."""

    with tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                start_new_session=os.name != "nt", **{**process.background_options(), "creationflags":
                                process.background_options().get("creationflags", 0) | process.SUSPENDED})
        job = process.contained(proc)
        try:
            if not job:   # its children would outlive a stop, still downloading into the cache
                proc.kill()
                proc.wait()
                raise Deaf(f"{what} — 프로세스 트리를 묶지 못했다")
            process.resumed(proc)
            ends = time.monotonic() + seconds
            while proc.poll() is None:
                if halt.is_set() or time.monotonic() > ends:
                    process.killed(job)
                    proc.wait()
                    if halt.is_set():
                        return None
                    raise Deaf(f"{what} — {seconds // 60}분 안에 끝나지 않았다")
                time.sleep(0.5)
        finally:
            process.terminated(job)   # what it left running, a child of a child included
        if proc.returncode:
            err.seek(0)
            raise Deaf(f"{what} — {err.read().decode(errors='replace').strip()}")
        out.seek(0)
        return out.read().decode(errors="replace")


def fetched(url: str, cache: Path, halt) -> Path | None:
    """The original at `url` (or the file at that full path), fetched once by wiki-agent itself (`yt-dlp`, through
    the download ceiling's proxy the server's environment names) and kept in `cache` for the run's later
    measurements; `None` when `halt` stopped it."""

    if Path(url).is_absolute() and Path(url).is_file():   # the owner's own copy, read where it is
        return Path(url)
    if not url.startswith(("http://", "https://")):
        raise Deaf("원본 입력이 http(s) 주소도, 있는 파일의 전체 경로도 아니라 귀가 원본을 받지 못한다")
    key = hashlib.sha256(url.encode()).hexdigest()[:16]
    cache.mkdir(parents=True, exist_ok=True)

    def kept() -> list[Path]:   # only a download that finished is ever moved here
        return [p for p in cache.glob(f"{key}.*") if p.is_file()]

    if not kept():
        part = cache / f"part-{key}"   # yt-dlp's pieces (`.part`, `-FragN`) stay here until it ends well
        shutil.rmtree(part, ignore_errors=True)
        if None is ran([sys.executable, "-m", "yt_dlp", "-q", "--no-warnings", "--no-playlist", "--match-filter",
                    "!is_live", "-f", "bestaudio/best", "-o", str(part / "original.%(ext)s"), url],
                   halt, FETCH_SECONDS, "귀가 원본을 받지 못했다"):
            return None
        done = [p for p in part.glob("original.*") if p.suffix not in (".part", ".ytdl") and "-Frag" not in p.name]
        if len(done) != 1:
            raise Deaf("귀가 원본을 받지 못했다 — 생방송이거나 받을 소리가 없다")
        done[0].replace(cache / f"{key}{done[0].suffix}")
        shutil.rmtree(part, ignore_errors=True)
    return kept()[0]


def seconds(source: Path, halt) -> float | None:
    """How long `source` plays, as `ffprobe` reads it; `None` when `halt` stopped it."""

    if not (ffprobe := shutil.which("ffprobe")):
        raise Deaf("ffprobe 가 없어 귀가 출력의 길이를 재지 못한다 — ffmpeg 를 설치하고 PATH 에 둔다")
    what = "귀가 출력의 길이를 읽지 못했다 — 출력이 소리 파일인지 확인한다"
    # MP3 container duration includes encoder padding, sometimes crossing the next window boundary.
    mp3 = source.suffix.lower() == ".mp3"
    fields = "stream=sample_rate:frame=nb_samples" if mp3 else "format=duration"
    if (said := ran([ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", fields,
                    "-of", "csv=p=0", str(source)], halt, CUT_SECONDS if mp3 else 120, what)) is None:
        return None
    try:
        if mp3:
            *samples, rate = map(int, said.splitlines())
            return sum(samples) / rate
        return float(said.strip())
    except (ValueError, ZeroDivisionError):
        raise Deaf(what) from None


def cut(source: Path, prefix: Path, start: float, halt, length: float | None = None) -> bool:
    """`source` from `start` on, `length` seconds of it or all, cut into `WINDOW`-second mono windows
    `<prefix>-000.mp3`, … ."""

    if not (ffmpeg := shutil.which("ffmpeg")):
        raise Deaf("ffmpeg 가 없어 귀가 들을 구간을 자르지 못한다 — ffmpeg 를 설치하고 PATH 에 둔다")
    prefix.parent.mkdir(exist_ok=True)
    return ran([ffmpeg, "-nostdin", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(source),
                *(["-t", f"{length:.3f}"] if length is not None else []), "-vn", "-ac", "1",
                "-ar", "24000", "-b:a", "48k", "-f", "segment", "-segment_time", str(WINDOW), "-reset_timestamps", "1",
                f"{prefix}-%03d.mp3"], halt, CUT_SECONDS, "귀가 들을 구간을 자르지 못했다") is not None


def prepared(folder: Path, plan: dict, env: dict, cache: Path, halt, original: Path | None = None) -> bool:
    """`pairs.json` in `folder`: the output the script left cut into windows, each beside the same span of the
    original when the plan names one, the whole output removed once its windows stand for it; `False` when `halt`
    stopped it."""

    listen, cuts = plan["listen"], folder / "windows"
    output = folder / json.loads((folder / "heard.json").read_text(encoding="utf-8"))["output"]
    length = seconds(output, halt)
    if length is None:
        return False
    if not math.isfinite(length) or length <= 0:
        raise Deaf("출력 음성의 길이가 올바르지 않다")
    if not cut(output, cuts / "d", 0, halt):
        return False
    start = 0.0
    if source := listen.get("source"):
        name = next(x["env"] for x in plan["inputs"] if x["id"] == source["input"])
        # The original only over the output's own span: its last window then ends where the output's does.
        if (original := original or fetched(env.get(name) or "", cache, halt)) is None \
                or not cut(original, cuts / "o", source["start"], halt, length):
            return False
        start = source["start"]
    # MP3 encoder padding can create a final packet beyond playback. The video evaluator reads these files too.
    for part in cuts.glob("[do]-*.mp3"):
        if int(part.stem[2:]) * WINDOW >= length:
            part.unlink()
    outs = sorted(cuts.glob("d-*.mp3"), key=lambda p: int(p.stem[2:]))
    windows = [{"start": start + WINDOW * i, "duration": min(WINDOW, length - WINDOW * i), "output": f"windows/{d.name}",
                **({"original": f"windows/{o.name}"} if (o := cuts / f"o-{i:03d}.mp3").exists() else {})}
               for i, d in enumerate(outs)]
    if not windows:
        raise Deaf("귀가 들을 구간이 하나도 나오지 않았다 — 출력에 소리가 있는지 확인한다")
    if source and any("original" not in w for w in windows) and plan.get("episode_listening"):
        raise Deaf("독립 원본이 출력의 모든 듣기 구간을 덮지 못했습니다")
    output.unlink()
    written(folder / "pairs.json", json.dumps({"windows": windows}, ensure_ascii=False, indent=1))
    return True


def hear(folder: Path, spec: dict, plan: dict, env: dict, cache: Path, halt, hide: dict[str, str],
         original: Path | None = None, *, store=None) -> dict:
    """Prepare and evaluate the output. Stop on evaluator failure without switching providers."""

    import translate   # the app's keys; imported here, as the measurement is the only reader

    try:
        astra_store = store if store and oneshot.role_config("watch", store)["model"] == oneshot.ASTRA else None
        key = None if astra_store else translate.setting("GEMINI_API_KEY")
        if not astra_store and not key:
            raise Deaf("Gemini 키가 없어 귀가 듣지 못한다 — `.env` 에 GEMINI_API_KEY 를 넣고 [실측 시작]을 누른다")
        if not prepared(folder, plan, env, cache, halt, **({"original": original} if original else {})):
            return {}
        return heard(folder, spec, plan, key, halt, astra_store=astra_store, hide=spelled(hide)) or {}
    except (Deaf, oneshot_media.Unavailable) as exc:   # mask before cutting a long message
        said = masked(str(exc), hide)
        raise Deaf(said if len(said) <= 600 else f"{said[:200]} … {said[-400:]}") from None
    except (OSError, ValueError) as exc:
        raise Deaf(f"귀가 듣지 못했다 ({type(exc).__name__}: {masked(str(exc), hide)[:200]}) — "
                   "[실측 시작]으로 다시 잰다") from None


def failing(record: dict) -> str:
    """The ear's reason a server's own measurement failed, or empty: the owner's verdict stands over the ear."""

    return reason(record["ear"]) if record.get("mode") == "auto" and (record.get("ear") or {}).get("majors") else ""


def said(f: dict) -> str:
    return (f"- {clock(f['start'])}–{clock(f['end'])} [{f['kind']}] original «{f['original']}» / output "
            f"«{f['output']}» — {f['heard']}")


def reason(ear: dict) -> str:
    """The failure the owner and the counter see: how many, and the first two in the ear's words."""

    first = "; ".join(f"{clock(f['start'])} {f['heard']}" for f in ear["major"][:2])
    return f"귀가 큰 문제 {ear['majors']}개를 들었다 — {first}"


def text(measures: Path, record: dict) -> str:
    """What a repair reads of `record`'s ear, its folder under `measures`: every major finding quoted, then the minor
    ones, from `ear.json`; empty for a measurement the ear did not hear."""

    if heard := [e for e in record.get("episodes", []) if e.get("ear") and e.get("folder")]:
        return "".join(f"Episode {e['id']} ({e['input']}, {e['start_s']} s)\n" + text(measures, e) for e in heard)
    if not (ear := record.get("ear")):
        return ""
    folder = measures / record["folder"] / "listen"
    try:
        windows = json.loads((folder / "ear.json").read_text(encoding="utf-8"))["windows"]
    except (OSError, ValueError, KeyError):
        windows = []
    findings = [f for w in windows for f in w["findings"]] or ear["major"]
    big = [f for f in findings if major(f)]
    small = [f for f in findings if not major(f) and f["kind"] != "scope"]
    return (f"The ear ({ear['model']}) listened to the whole output beside the real original, window by window. "
            "What it heard is the main judgement of this measurement; the metrics further down back it up. Each "
            "finding quotes the original and the output at its time on the input's timeline.\n\n"
            f"Major ({len(big)}):\n" + "\n".join(said(f) for f in big[:80])
            + (f"\n\nMinor or without both quotes ({len(small)}, the first 40):\n" + "\n".join(said(f) for f in small[:40])
               if small else "") + "\n\n")
