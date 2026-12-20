"""Decision 2 screens media. Only a full Hydrogen verdict can supply quotes, scores and repair evidence."""

import http.client
import json
import math
import urllib.error
import urllib.request

from decision import GEMINI as MODEL, noul

PRICE = (.10, 0)  # USD per million tokens. Decisions has no output tokens.


def questions(kinds, rubric, duration):
    checks = {k: noul(f"Does the output show a major defect in {k} ({rubric.get(k, k)})? "
                      "Yes only for user-noticeable failures supported by concrete evidence against "
                      "the requirements. Ignore minor issues and out-of-scope or unverifiable issues.")
              for k in kinds}
    if not duration:
        return checks
    return {f"{kind}_{i}": {**q, "instructions": q["instructions"] +
            f" Only count defects starting in [{5*i}, {min(duration, 5*i+5):.3f}) seconds."}
            for i in range(math.ceil(duration / 5)) for kind, q in checks.items()}


def classify(key, context, parts, tests):
    blocks = [{"type": "text", "text": context}]
    for part in parts:
        if "text" in part:
            blocks.append({"type": "text", **part})
        else:
            block = part["inline_data"]
            blocks.append({"type": block["mime_type"].split("/")[0], **block})
    body = {"model": MODEL, "input": blocks, "questions": tests}
    req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/decisions",
                                 data=json.dumps(body).encode(), headers={"x-goog-api-key": key,
                                                                        "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as response:
        data = json.load(response)
    answers = data["answers"]
    if set(answers) != set(tests) or any(a["type"] != "noul" for a in answers.values()):
        raise ValueError("Incomplete decision")
    scores = {k: answers[k]["noul"] for k in tests}
    tokens = data["usage"]["total_input_tokens"]
    if type(tokens) is not int or tokens <= 0 or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in scores.values()):
        raise ValueError("Invalid decision probability or usage")
    return scores, tokens


def screen(key, context, parts, kinds, w, confirm, failure, halt=None):
    duration = w["duration"]
    tests = questions(kinds, context["criteria"], duration)
    try:
        scores, tokens = classify(key, json.dumps({**context, "seconds": duration}, ensure_ascii=False), parts, tests)
    except urllib.error.HTTPError as exc:
        raise failure(f"Gemini Decision 2 평가 요청이 거절되었습니다 (HTTP {exc.code})") from None
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise failure("Gemini Decision 2 평가 결과를 확인하지 못했습니다.") from None
    cost = tokens * PRICE[0] / 1e6
    flagged = [k for k, p in scores.items() if p >= .5]
    if flagged:
        hint = ("\nCheck the full output. Independently verify these possible issues, ignoring unsupported "
                "suggestions. A numeric suffix after an underscore is the zero-based five-second interval "
                "where the issue may start. These hints are not evidence: " + ", ".join(flagged))
        if halt is not None and halt.is_set():
            return None
        result = confirm(hint)
    else:
        result = {"start": w["start"], "scores": {}, "findings": [], "usd": 0}
    return {**result, "screen_usd": cost, "confirmed": bool(flagged), "usd": cost + result["usd"]}
