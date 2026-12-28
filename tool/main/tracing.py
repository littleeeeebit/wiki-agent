"""Each question's run as a Langfuse trace, through the Python SDK (v4, OpenTelemetry).

What an answer rests on lies in what Jev was sent, what the drafting session
wrote and its recorded provenance. Explicit claim checks also record why a
claim was withheld. A later run may not reproduce it, so `knowledge.Run`
opens one trace when it starts,
its id the run's own, and records each step under it as it happens:

    answer-question (chain)           the question in, the published answer out
      retrieve-evidence (retriever)   one per retrieval; a repair may add one
        normalize-to-english (tool)   the texts sent to the translator, the outcomes
        route-question, grade-evidence, choose-repair (generation)   each Jev request
      draft-answer (generation)       the brief the host was sent, the text it wrote
      record-provenance (evaluator)  ordinary synthesis and its attribution
      verify-claims (evaluator)      explicit claim checks only
        judge-claims (generation)    Jev's requests during explicit verification

Observations are made from their parent object, never from the active
OpenTelemetry context: a run's work crosses threads (`Flow.outside`, the
app's run thread) and generator yields (`grounded`).

It goes to the self-hosted Langfuse the hub's `.env` names:
`LANGFUSE_BASE_URL`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and
`LANGFUSE_TRACING_ENVIRONMENT` if set. Full text goes, private memories
included: the owner chose that, for a Langfuse on this machine. The Jev key
never does: everything passes the run's `redact` first (`Run.open`).

Fails open: without the SDK or the keys nothing is traced, and a failure in
tracing costs the trace, never the answer.

The four questions of `craft/client-lifecycle-in-one-scope`: one client per
process, made by the first run that finds the keys (`client`); shared by
every run of the process; flushed and shut down by the SDK's own exit hook,
and `flush` — bounded, after the answer is shown — for a command line before
it exits; owned by the process, so new keys take a restart.
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
import time
import uuid
from collections import Counter

import decision
from agent import model_profiles
from common import settings
from . import subagent_tiers

try:
    from langfuse import Langfuse, propagate_attributes
except ImportError:   # the hooks' install has no SDK: no trace there
    Langfuse = propagate_attributes = None

# What each Jev request is named in the trace, by its decision kind: stable, verb first.
DECISIONS = {"route": "route-question", "judge": "grade-evidence", "repair": "choose-repair",
             "verify": "judge-claims"}

FLUSH_SECONDS = 5.0
_client = None
_secret = None   # the secret key `_client` was made with
_made = False
_lock = threading.Lock()


def config() -> dict | None:
    """The client's settings from the hub's `.env`; `None` when a key is missing."""

    try:
        found = settings.entries(decision.env_file())
    except (OSError, ValueError):
        return None
    base, public, secret, environment = (settings.pick(found, name)[0] for name in (
        "LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_TRACING_ENVIRONMENT"))
    if not (base and public and secret):
        return None
    return {"base_url": base, "public_key": public, "secret_key": secret, "environment": environment or None}


def secrets() -> list[str]:
    """Langfuse's secret keys, for a run to keep out of what it records and
    traces: the one configured now, and the one the process's client was
    made with — a key edited in `.env` reaches the client only on restart."""

    where = config()
    return [k for k in {(where or {}).get("secret_key"), _secret} if k]


def client():
    """The process's Langfuse client, made on first use; `None` when tracing is off."""

    global _client, _made, _secret
    with _lock:
        if not _made:
            _made = True
            where = config() if Langfuse is not None else None
            if where is not None:
                _secret = where["secret_key"]
                try:
                    _client = Langfuse(**where)
                except Exception:  # noqa: BLE001 — no trace, never no answer
                    _client = None
        return _client


def flush(seconds: float = FLUSH_SECONDS) -> None:
    """Send what is buffered, waiting `seconds` at most: a command line calls
    this after it has shown its answer and before it exits. The SDK's flush
    waits on the exporter's own timeouts and retries, so it runs on a daemon
    thread the caller stops waiting for (review round 1 of #43)."""

    if _client is None:
        return

    def send() -> None:
        try:
            _client.flush()
        except Exception:  # noqa: BLE001
            pass

    worker = threading.Thread(target=send, daemon=True)
    worker.start()
    worker.join(seconds)


def usage(tokens: dict | None) -> dict | None:
    """Token counts as Langfuse reads them, from Jev's `input_tokens`/`output_tokens`
    or a host session's `in`/`out`/`cache_read`/`cache_write`."""

    # A provider's malformed usage is no count: telemetry never costs the answer.
    tokens = tokens if isinstance(tokens, dict) else {}
    pairs = {"input": tokens.get("input_tokens", tokens.get("in")),
             "output": tokens.get("output_tokens", tokens.get("out")),
             "cache_read_input_tokens": tokens.get("cache_read"),
             "cache_creation_input_tokens": tokens.get("cache_write")}
    # A count that is not finite is no count: `int()` of it raises, and telemetry never costs the answer.
    got = {k: int(v) for k, v in pairs.items() if isinstance(v, (int, float)) and math.isfinite(v)}
    return got or None


# ---- call records (reliability PR 4) ---------------------------------------------------
#
# One record per operation that may cost something: a Jev request, a translation, a
# host turn. A transport batch asking several questions is one call with several
# purposes, never several bills; a cache hit is a call record whose provider is
# `cache`, which costs nothing. A cost the provider does not report is `None` with
# `cost_known` false — unknown, never zero. Records hold digests, ids and counts,
# never a prompt or a passage: they go where the run's events go, and an export
# keeps them whole.

CALL = "call-record/1"
HOST_USAGE = "host-usage/1"
TASK_SUMMARY = "task-cost-summary/1"
PURPOSES = ("route", "source_select", "grade", "sufficiency", "support", "normalize", "decompose", "draft",
            "explain", "graph_extract", "research")
# The purpose of each Jev question kind (`decision.policy.KINDS`).
PURPOSE_OF = {"route": "route", "analysis": "route", "progress": "route", "ask": "route", "action": "route",
              "source": "source_select", "relevance": "source_select",
              "useful": "grade", "conflict": "grade", "redirect": "grade", "coverage": "sufficiency",
              "repair": "sufficiency", "relation": "support", "answers": "support", "faithful": "support"}
# USD per million (input, output) tokens. Decision models return typed answers, not prose.
# `jev-1.14.0`: published TypeSafe rate ($0.042/1M input, $0 output).
# `gemini-decision-2`: matches `oneshot_decision.PRICE` and docs/research/gemini-decision-2-ear-eye-comparison.md.
PRICES: dict[str, tuple[float, float]] = {
    "jev-1.14.0": (0.042, 0.0),
    "gemini-decision-2": (0.10, 0.0),
}


def cost_for(model: str | None, tokens: dict | None) -> float | None:
    """Computed USD cost for a priced decision model from its token usage; `None` if unpriced or missing input count."""

    rate = PRICES.get(model or "")
    norm = usage(tokens)
    if rate is None or norm is None or "input" not in norm:
        return None
    rate_in, rate_out = rate
    return round((norm["input"] * rate_in + norm.get("output", 0) * rate_out) / 1_000_000, 8)


def digest(value) -> str:
    """A short fingerprint of what a call was sent, for telling two calls apart without keeping either."""

    body = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def call(purposes, owner: str, provider: str | None, *, model: str | None = None, parent: str | None = None,
         sent=None, state_revision: str | None = None, elapsed_ms: int | None = None, tokens: dict | None = None,
         cost_usd=None, retry_of: str | None = None, outcome: str = "ok", **extra) -> dict:
    """One call record. `sent` is fingerprinted, never kept."""

    purposes = sorted(set([purposes] if isinstance(purposes, str) else purposes))
    if not purposes or set(purposes) - set(PURPOSES):
        raise ValueError(f"purposes are some of {PURPOSES}")
    known = provider == "cache" or (isinstance(cost_usd, (int, float)) and math.isfinite(cost_usd))
    return {"schema_version": CALL, "call_id": uuid.uuid4().hex, "parent_call_id": parent, "purpose": purposes,
            "owner": owner, "provider": provider, "model": model,
            "input_digest": None if sent is None else digest(sent), "state_revision": state_revision,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "duration_ms": elapsed_ms,
            "token_usage": usage(tokens), "cost_usd": 0.0 if provider == "cache" else cost_usd if known else None,
            "cost_known": known, "retry_of": retry_of, "outcome": outcome, **extra}


def decision_provider(model):
    return "gemini" if model == decision.GEMINI else "jev"


def jev_call(req: dict, res: dict, *, parent: str | None = None, state_revision: str | None = None,
             retry_of: str | None = None) -> dict | None:
    """The call record of one DecisionRequest and its checked result: one
    call, whatever number of questions it asked, with the tokens a failed
    one spent too. Jev reports tokens, not money. `None` for a request
    that never went out (no key, no slot, stopped first): no call."""

    cached = bool(res.get("cached"))
    if not cached and not res.get("sent"):
        return None
    provider = "cache" if cached else decision_provider(req.get("model"))
    elapsed = res.get("elapsed_ms")
    if elapsed is not None and res.get("second"):
        elapsed = max(0, elapsed - res["second"]["elapsed_ms"])
    model = res.get("model") or req.get("model")
    tok = None if cached else res.get("usage")
    return call({PURPOSE_OF[q["decision"]] for q in req["questions"].values()}, "jev", provider,
                model=model, parent=parent,
                sent={"state": req["state_en"], "questions": req["questions"]}, state_revision=state_revision,
                elapsed_ms=elapsed, tokens=tok, cost_usd=None if cached else cost_for(model, tok),
                retry_of=retry_of, outcome=res["status"], request_id=req["request_id"])


def second_call(req: dict, res: dict, *, parent: str | None = None, state_revision: str | None = None) -> dict | None:
    second = res.get("second")
    if not second:
        return None
    sub = {**req, "request_id": second["request_id"], "model": decision.GEMINI,
           "questions": {n: req["questions"][n] for n in second["asked"]}}
    record = jev_call(sub, second, parent=parent, state_revision=state_revision)
    if record:
        record["owner"] = "jev_fallback"
    return record


def fallback_call(req: dict, res: dict, *, parent: str | None = None,
                  state_revision: str | None = None) -> dict | None:
    """The call record of the host turn that settled what one
    DecisionRequest left uncertain (`decision.contract.asked`), with how many
    questions it was asked and settled; `None` when no fallback ran."""

    host = res.get("fallback")
    if not host:
        return None
    return call({PURPOSE_OF[req["questions"][n]["decision"]] for n in host["asked"]}, "jev_fallback", "host",
                model=host.get("model"), parent=parent,
                sent={"state": req["state_en"], "questions": {n: req["questions"][n] for n in host["asked"]}},
                state_revision=state_revision, elapsed_ms=host.get("elapsed_ms"), cost_usd=host.get("cost_usd"),
                outcome="failed" if host.get("error") else "ok", request_id=req["request_id"],
                asked=len(host["asked"]), settled=len(host["answers"]),
                **turn_fields(dict(host, tool_calls=0, redundant_verify_ratio=0.0, out_of_scope_churn=0)))


_TIERS = {name: leaf.tier for group in subagent_tiers.CATALOG.values() for name, leaf in group.items()}
_PROFILES = {p.id for p in model_profiles.PROFILES}


def turn_fields(meta: dict, provider: str = "") -> dict:
    """Only closed identifiers and measurements cross from a host event into telemetry."""
    model = meta.get("actual_model") or meta.get("model")
    profile = meta.get("model_profile_id")
    if profile is None and isinstance(model, str):
        if not provider:
            provider = "codex" if model.startswith("gpt-") else "agy" if model.startswith("gemini-") else ""
        profile = model_profiles.resolve(model_profiles.qualified(provider, model)).id
    leaf = meta.get("subagent_leaf")
    leaf = leaf if isinstance(leaf, str) and leaf in _TIERS else None
    ratio = meta.get("redundant_verify_ratio")
    churn = meta.get("out_of_scope_churn")
    calls = meta.get("tool_calls")
    return {"model_profile_id": profile if isinstance(profile, str) and profile in _PROFILES else "",
            "reasoning_tier": _TIERS.get(leaf, subagent_tiers.T2), "subagent_leaf": leaf,
            "redundant_verify_ratio": ratio if type(ratio) in (float, int) and 0 <= ratio <= 1 else None,
            "false_done_flag": meta.get("false_done_flag") if type(meta.get("false_done_flag")) is bool else None,
            "out_of_scope_churn": churn if type(churn) is int and churn >= 0 else None,
            "tool_calls": calls if type(calls) is int and calls >= 0 else None}


def host_call(meta: dict, *, provider: str, owner: str = "host", turn: str = "",
              state_revision: str | None = None, outcome: str = "ok") -> dict:
    """One finished host CLI turn as a `call-record/1`, preserving input, output, and cached token counts."""

    meta = meta if isinstance(meta, dict) else {}
    raw_cost = meta.get("cost_usd")
    elapsed = meta.get("ms")
    return call("draft", owner, provider, model=meta.get("model"), state_revision=state_revision,
                elapsed_ms=int(elapsed) if isinstance(elapsed, (int, float)) and math.isfinite(elapsed) else None,
                tokens=meta.get("tokens"), cost_usd=raw_cost, outcome=outcome,
                turn=turn, session_id=meta.get("session_id"), **turn_fields(meta, provider))


def totals(calls: list[dict]) -> dict:
    """What a run's calls add up to: the known cost, and how many calls' cost is unknown.
    A record from before these fields existed counts as unknown."""

    paid = [c for c in calls if c.get("provider") != "cache"]
    tokens = {
        "input": sum((c.get("token_usage") or {}).get("input", 0) for c in calls),
        "output": sum((c.get("token_usage") or {}).get("output", 0) for c in calls),
        "cache_read": sum((c.get("token_usage") or {}).get("cache_read_input_tokens", 0) for c in calls),
        "cache_write": sum((c.get("token_usage") or {}).get("cache_creation_input_tokens", 0) for c in calls),
    }
    return {"calls": len(calls), "provider_calls": len(paid), "cache_hits": len(calls) - len(paid),
            "cost_usd_known": round(sum(c["cost_usd"] for c in paid if c.get("cost_known")), 8),
            "cost_unknown": sum(not c.get("cost_known") for c in paid), "tokens": tokens,
            "by_purpose": dict(Counter(p for c in calls for p in c.get("purpose") or ["unknown"]))}


def _collect_decision_calls(row: dict) -> list[dict]:
    found = []
    if isinstance(row.get("normalization_call"), dict):
        found.append(row["normalization_call"])
    jev = row.get("jev")
    if isinstance(jev, dict):
        for key in ("call", "second_call", "fallback_call"):
            rec = jev.get(key)
            if isinstance(rec, dict):
                found.append(rec)
    for outcome in row.get("outcomes") or ():
        if isinstance(outcome, dict):
            found.extend(c for c in outcome.get("calls") or () if isinstance(c, dict))
    return found


def summarize_task(rows: list[dict]) -> dict:
    """Joined decision and host CLI cost/cache summary over one spec's `raw/actions/` rows."""

    decision_calls: list[dict] = []
    host_calls: list[dict] = []
    by_point: dict[str, list[dict]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("schema_version") == HOST_USAGE:
            rec = row.get("call")
            if isinstance(rec, dict):
                host_calls.append(rec)
            continue
        if row.get("schema_version") == "action-record/1":
            calls = _collect_decision_calls(row)
            decision_calls.extend(calls)
            point = str(row.get("point") or "unknown")
            by_point.setdefault(point, []).extend(calls)
        elif isinstance(row.get("outcome"), dict):
            decision_calls.extend(c for c in row["outcome"].get("calls") or () if isinstance(c, dict))
    # Multiple points can share one request. Attribute it to both, charge it once.
    decision_calls = list({c.get("call_id") or id(c): c for c in decision_calls}.values())
    joined = [*decision_calls, *host_calls]
    by_provider: dict[str, dict[str, int]] = {}
    for rec in joined:
        prov = str(rec.get("provider") or "unknown")
        bucket = by_provider.setdefault(prov, {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0})
        tu = rec.get("token_usage") or {}
        bucket["input"] += tu.get("input", 0)
        bucket["output"] += tu.get("output", 0)
        bucket["cache_read"] += tu.get("cache_read_input_tokens", 0)
        bucket["cache_write"] += tu.get("cache_creation_input_tokens", 0)
    jt = totals(joined)
    return {
        "schema_version": TASK_SUMMARY,
        "decision": totals(decision_calls),
        "host": totals(host_calls),
        "joined": jt,
        "cache": {
            "input_tokens": jt["tokens"]["input"],
            "output_tokens": jt["tokens"]["output"],
            "read_tokens": jt["tokens"]["cache_read"],
            "write_tokens": jt["tokens"]["cache_write"],
            "by_provider": by_provider,
        },
        "by_point": {p: totals(cs) for p, cs in sorted(by_point.items())},
    }


def root(run_id: str, question: str, tags: list[str], metadata: dict):
    """The run's root observation, its trace id the run's id; `None` when tracing is off."""

    lf = client()
    if lf is None:
        return None
    try:
        with propagate_attributes(trace_name="answer-question", tags=tags):
            return lf.start_observation(trace_context={"trace_id": run_id}, name="answer-question",
                                        as_type="chain", input=question, metadata=metadata)
    except Exception:  # noqa: BLE001
        return None


def child(parent, tags: list[str], name: str, kind: str, **fields):
    """An observation under `parent`, carrying the trace's name and tags as
    the root does: v4 keeps them per observation, and a child made from its
    parent object — on another thread, past a generator's yield — sits outside
    the root's `propagate_attributes`, so a filter on them would miss it."""

    with propagate_attributes(trace_name="answer-question", tags=tags):
        return parent.start_observation(name=name, as_type=kind, **fields)
