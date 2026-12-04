"""Listening lifecycle shared by the server and the Node adapter. Each yielded operation has one owner."""

import json
from pathlib import Path
import re
import sys


def adapter_env():
    return {"ONESHOT_LISTEN_PYTHON": sys.executable,
            "ONESHOT_LISTEN_CONSUMER_MODULE": str(Path(__file__).with_suffix(".mjs").resolve())}


def seconds(n):
    return type(n) in (int, float) and 0 <= n <= sys.float_info.max


def consume(request):
    try:
        plan, ctx = request["plan"], request["context"]
        common = plan["listen"]
        if common.get("version") != 2 or 2 not in request["supported_versions"]:
            return {"state": "failed", "reason": "unsupported listening version"}
        selected = next(e for e in plan["episodes"] if e["id"] == ctx["episode_id"])
        effective = {**common, **selected.get("listen", {})}
        source, output = effective["source"], effective["output"]
        if source["input"] != ctx["input_id"] or not any(i["id"] == source["input"] and i["kind"] == "text"
                                                         for i in plan["inputs"]):
            raise ValueError("episode source does not match the frozen input")
        if not re.fullmatch(r"listen/[\w.-]+\.(?:mp3|wav|flac|ogg|m4a)", output, re.IGNORECASE):
            raise ValueError("invalid episode output path")
        fixed = source["start_s"]
        if not seconds(fixed) and fixed != {"artifact": "listen-source.json", "field": "start_s"}:
            raise ValueError("invalid source coordinate")
        window = request.get("window", {"start_s": 0})
        if not seconds(window["start_s"]) or "duration_s" in window and not seconds(window["duration_s"]):
            raise ValueError("invalid comparison window")
        original = yield "acquireOriginal", ctx
        if original.get("state", "ready") != "ready":
            return original
        try:
            produced = yield "runProduct", ctx
            if produced.get("state") != "ready":
                return produced
            aligned = yield "alignSource", {"source": original, "product": produced, "context": ctx}
            if aligned.get("state") != "ready":
                return {**aligned, "state": "unverified" if aligned.get("state") == "pending" else aligned["state"]}
            for field in ("run_id", "episode_id", "input_id", "input_value", "candidate"):
                if any(r.get(field) != ctx[field] for r in (produced, aligned)):
                    raise ValueError(f"listening {field} differs from this invocation")
            at = aligned["start_s"]
            if not seconds(at) or seconds(fixed) and fixed != at or produced["output"]["path"] != output \
                    or aligned["output_sha256"] != produced["output"]["sha256"]:
                raise ValueError("original and output bindings disagree")
            comparison = {**window, "output": str(Path(ctx["out"]) / output), "source": original,
                          "start_s": at + window["start_s"]}
            return (yield "makeComparisonWindow", comparison)
        finally:
            yield "releaseOriginal", original
    except (ValueError, KeyError, StopIteration, TypeError, OSError) as exc:
        return {"state": "failed", "reason": str(exc)}


def drive(request, service):
    steps = consume(request)
    try:
        action, args = next(steps)
        while True:
            try:
                answer = service(action, args)
            except Exception as exc:
                action, args = steps.throw(ValueError(str(exc)))
            else:
                action, args = steps.send(answer)
    except StopIteration as done:
        return done.value


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")

    def service(action, args):
        print(json.dumps({"action": action, "args": args}, allow_nan=False), flush=True)
        response = json.loads(input())
        if "error" in response:
            raise ValueError(response["error"])
        return response["answer"]

    print(json.dumps({"result": drive(json.loads(input()), service)}, allow_nan=False), flush=True)
