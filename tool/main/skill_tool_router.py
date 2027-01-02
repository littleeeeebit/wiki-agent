"""Cache-safe closed-catalog skill and optional tool/check/action routing.

Indexes all tracked `skills/*/SKILL.md` files and a closed server-owned catalog
of optional tools, registered checks, and actions. Narrows candidates with the
existing local search index (`tool/search/` — lexical BM25 over `search.tokenize`
terms plus optional running-daemon hybrid hits), then scores the narrowed set in
one bounded Jev / `gemini-decision-2` Noul call.

Delivery is strictly prompt-cache-safe: Turn-0/1 selections bind before session
start, and mid-session routing is appended to turn context. The top-level
`tools=` schema array and system prompt prefix are never mutated mid-session.

Deterministic boundaries stay outside this catalog: UI buttons (Review Loop,
Merge, Oneshot transitions), the #272 effect-algebra guard, `permissions.deny`,
the #307 PowerShell resolver, and owner/role model selection are never routed
by Jev.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Callable

import decision
import search
from common.budget import ACTION, Budget
from session_state import run as git

from . import tracing

ROOT = search.HUB

SKILL_POINT = "skill.route"
TOOL_POINT = "tool.route"
ARTIFACT = Path("eval") / "jev" / "routing-policy.json"
SKILL_PROMPT = (
    "Is the skill '{name}' (candidate {id} in the state) directly relevant to carrying out the "
    "current task or prompt? Answer yes when its procedure should be applied; no when it is unrelated."
)
TOOL_PROMPT = (
    "Is the optional tool/check/action '{name}' (candidate {id} in the state) useful to run or "
    "surface for the current task or prompt? Answer yes when it directly helps this task; no when it "
    "is unnecessary."
)
SKILL_VERSION = hashlib.sha256(SKILL_PROMPT.encode()).hexdigest()[:16]
TOOL_VERSION = hashlib.sha256(TOOL_PROMPT.encode()).hexdigest()[:16]
VERSION = hashlib.sha256(json.dumps({"skill": SKILL_PROMPT, "tool": TOOL_PROMPT},
                                    sort_keys=True).encode()).hexdigest()[:16]

MAX_SKILLS = 8
MAX_TOOLS = 8
MAX_PROMPT_CHARS = 2_000
SEARCH_SECONDS = 2.0
SEARCH_K = 12
READY = ("decided", "uncertain")
NORMALIZE_SECONDS = 6.0
HANGUL = re.compile(r"[ᄀ-ᇿ㄰-㆏가-힯]+")
NOT_LATIN = re.compile(r"[^\W\d_A-Za-z]+")
RECORD_SCHEMA = "action-record/1"
RRF_K = 60
CONTEXT_HEADER = "Routed closed-catalog guidance ("


def has_context(text: str) -> bool:
    """True when `text` already embeds a routed skill/tool guidance block."""

    return CONTEXT_HEADER in (text or "")

# Explicitly excluded deterministic paths — never enter the Jev routing catalog.
EXCLUDED_DETERMINISTIC = frozenset((
    "review_loop_button",
    "merge_button",
    "oneshot_transition",
    "effect_algebra_guard",
    "powershell_resolver",
    "model_tier_routing",
    "permissions_deny",
    "pre_tool_use_guard",
))

# Closed server-owned catalog of optional tools/actions. Operations are strictly
# from `decisions.OPERATIONS`; model outputs can only score IDs, never invent commands.
OPTIONAL_TOOLS: tuple[dict, ...] = (
    {
        "id": "tool:evidence_search",
        "kind": "tool",
        "name": "evidence_search",
        "operation": "retrieve_evidence",
        "description": "Search repository documents, recorded decisions, and memory via local hybrid search.",
    },
    {
        "id": "tool:repo_graph",
        "kind": "tool",
        "name": "repo_graph",
        "operation": "read_registered_source",
        "description": "Inspect repository document links and knowledge-graph health for dependency impact.",
    },
    {
        "id": "tool:diff_audit",
        "kind": "tool",
        "name": "diff_audit",
        "operation": "summarize_result",
        "description": "Inspect git diff and numstat against the base branch for scope and unintended changes.",
    },
    {
        "id": "tool:research_lookup",
        "kind": "tool",
        "name": "research_lookup",
        "operation": "retrieve_evidence",
        "description": "Look up prior research notes and ingested external references relevant to the task.",
    },
)


def _front_matter(text: str) -> tuple[str, str, str]:
    """Extract `(name, description, summary)` from a SKILL.md without external YAML deps."""

    name, desc, body = "", "", text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            header = text[3:end].splitlines()
            body = text[end + 4:].lstrip("\n")
            name, desc = _parse_header(header)
    heading = next((line[2:].strip() for line in body.splitlines() if line.startswith("# ")), "")
    summary = " ".join(line.strip() for line in body.splitlines()[:6] if line.strip() and not line.startswith("#"))
    return name, desc, (f"{heading} {summary}").strip()[:300]


def _parse_header(lines: list[str]) -> tuple[str, str]:
    name, desc_lines, collecting = "", [], False
    for line in lines:
        stripped = line.strip()
        if line.startswith("name:"):
            collecting = False
            name = line.partition(":")[2].strip().strip('"').strip("'")
            continue
        if line.startswith("description:"):
            raw = line.partition(":")[2].strip()
            if raw in (">", ">-", "|", "|-"):
                collecting = True
                desc_lines = []
            else:
                collecting = False
                desc_lines = [raw.strip('"').strip("'")]
            continue
        if collecting and (line.startswith((" ", "\t")) or not stripped):
            if stripped:
                desc_lines.append(stripped)
        else:
            collecting = False
    return name, " ".join(desc_lines).strip()


def skill_catalog(hub: Path | None = None) -> list[dict]:
    """All tracked `skills/*/SKILL.md` entries as a closed catalog."""

    root = Path(hub or ROOT)
    skills_dir = root / "skills"
    if not skills_dir.is_dir():
        return []
    tracked: set[str] | None = None
    if (root / ".git").exists():
        listed = git(root, "-c", "core.quotepath=off", "ls-files", "skills/*/SKILL.md")
        tracked = {line.strip().replace("\\", "/") for line in listed.splitlines() if line.strip()}
    entries: list[dict] = []
    for path in sorted(skills_dir.glob("*/SKILL.md")):
        rel = path.relative_to(root).as_posix()
        if tracked is not None and rel not in tracked:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        slug = path.parent.name
        name, desc, summary = _front_matter(text)
        name = name or slug
        entries.append({
            "id": f"skill:{slug}",
            "kind": "skill",
            "name": name,
            "path": rel,
            "description": desc or summary or name,
            "text": f"{slug} {name} {desc} {summary}".strip(),
        })
    return entries


def tool_catalog(checks: dict[str, dict] | None = None, *, gate: str = "") -> list[dict]:
    """Closed server-owned catalog of optional tools and adapter-registered checks."""

    out = [
        {**item, "text": f"{item['name']} {item['kind']} {item['description']}"}
        for item in OPTIONAL_TOOLS
    ]
    for name, info in sorted((checks or {}).items()):
        cmd = str(info.get("cmd") or "").strip()
        if not cmd or cmd == gate:
            continue
        about = str(info.get("about") or cmd).strip()
        out.append({
            "id": f"check:{name}",
            "kind": "check",
            "name": name,
            "operation": "run_registered_check",
            "cmd": cmd,
            "description": about,
            "text": f"{name} check {about}",
        })
    return out


def _bm25(query_terms: list[str], docs: list[list[str]], k1: float = 1.5, b: float = 0.75) -> list[float]:
    if not query_terms or not docs:
        return [0.0] * len(docs)
    n = len(docs)
    avgdl = sum(len(d) for d in docs) / max(n, 1)
    df: Counter[str] = Counter()
    for d in docs:
        df.update(set(d))
    q_unique = set(query_terms)
    scores = []
    for d in docs:
        dl = len(d)
        counts = Counter(d)
        total = 0.0
        for term in q_unique:
            tf = counts.get(term, 0)
            if not tf:
                continue
            idf = math.log(1.0 + (n - df[term] + 0.5) / (df[term] + 0.5))
            denom = tf + k1 * (1.0 - b + b * dl / max(avgdl, 1.0))
            total += idf * (tf * (k1 + 1.0)) / denom
        scores.append(total)
    return scores


def _hybrid_hits(query: str, repo: Path | None, search_fn: Callable | None) -> list[str]:
    if search_fn is not None:
        raw = search_fn(query, repo)
    elif repo is not None:
        raw = search.ask(query, repo, SEARCH_SECONDS, k=SEARCH_K, start=False) or []
    else:
        return []
    paths = []
    for hit in raw or []:
        if isinstance(hit, dict) and isinstance(hit.get("path"), str):
            paths.append(hit["path"].replace("\\", "/").lower())
        elif isinstance(hit, str):
            paths.append(hit.replace("\\", "/").lower())
    return paths


def _hybrid_rank(hit_paths: list[str], catalog: list[dict]) -> dict[int, int]:
    ranks: dict[int, int] = {}
    for rank, path in enumerate(hit_paths, start=1):
        for idx, item in enumerate(catalog):
            if idx in ranks:
                continue
            item_path = str(item.get("path") or "").replace("\\", "/").lower()
            name = str(item.get("name") or "").lower()
            if (item_path and (item_path in path or path in item_path)) or (name and name in path):
                ranks[idx] = rank
    return ranks


def narrow(query: str, catalog: list[dict], *, k: int = MAX_SKILLS, repo: Path | None = None,
           search_fn: Callable | None = None, query_en: str | None = None) -> list[dict]:
    """Narrow a closed catalog using `tool/search` BM25 tokenization plus optional daemon hits."""

    if not query.strip() or not catalog or k <= 0:
        return []
    search_query = f"{query} {query_en}".strip() if query_en and query_en != query else query
    docs = [search.tokenize.terms(item.get("text") or item.get("description") or "") for item in catalog]
    bm25_scores = _bm25(search.tokenize.terms(search_query), docs)
    positive = sorted(((i, s) for i, s in enumerate(bm25_scores) if s > 0), key=lambda pair: -pair[1])
    bm25_rank = {idx: rank for rank, (idx, _score) in enumerate(positive, start=1)}
    hybrid_rank = _hybrid_rank(_hybrid_hits(query_en or query, repo, search_fn), catalog)
    fused = []
    for idx, item in enumerate(catalog):
        score = (1.0 / (RRF_K + bm25_rank[idx]) if idx in bm25_rank else 0.0) + (
            1.0 / (RRF_K + hybrid_rank[idx]) if idx in hybrid_rank else 0.0
        )
        if score > 0:
            fused.append((score, idx, item))
    fused.sort(key=lambda entry: (-entry[0], entry[1]))
    return [item for _score, _idx, item in fused[:k]]


def policy(cfg: decision.Config) -> decision.Policy:
    return decision.policy(cfg.model, ROOT / ARTIFACT, prompt_version=VERSION)


def _default_normalize(state: dict, seconds: float, *, cancel=None, mask: bool = True) -> tuple[dict | None, str]:
    """Fallback mask-only normalizer when no translator function is supplied."""

    texts: list[str] = []

    def walk(value, made=None):
        if isinstance(value, str) and value.strip():
            if made is None:
                texts.append(value)
                return value
            return next(made)
        if isinstance(value, dict):
            return {k: walk(v, made) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v, made) for v in value]
        return value

    walk(state)
    # Fail closed if >50% contain non-Latin characters when no translator is bound.
    bad = [bool(HANGUL.search(t)) for t in texts]
    if bad and 2 * sum(bad) > len(bad):
        return None, ""
    version = f"masked:{sum(bad)}" if any(bad) else "original"
    return walk(state, iter(NOT_LATIN.sub("…", t) if flag else t for t, flag in zip(texts, bad))), version


def _compact_query(query: str, limit: int = MAX_PROMPT_CHARS) -> str:
    """Bound long turn prompts (e.g. embedded design/spec JSON) before Jev routing or translation."""

    text = (query or "").strip()
    if len(text) <= limit:
        return text
    head = int(limit * 0.7)
    tail = max(0, limit - head - 3)
    return f"{text[:head]}\n…\n{text[-tail:]}" if tail else text[:limit]


def _state_for(point: str, query: str, candidates: list[dict], *, phase: str) -> dict:
    role = "skills" if point == SKILL_POINT else "optional tools, checks, or actions"
    return {
        "task": f"Select which narrowed {role} are directly relevant for this {phase} turn.",
        "prompt": _compact_query(query),
        "candidates": [
            {"id": f"c{i}", "name": c["name"], "kind": c["kind"], "description": c["description"][:280]}
            for i, c in enumerate(candidates, 1)
        ],
    }


def _empty_record(point: str, candidates: list[dict], cfg: decision.Config, occasion: str, phase: str) -> dict:
    return {
        "schema_version": RECORD_SCHEMA,
        "id": uuid.uuid4().hex,
        "ts": time.time(),
        "point": point,
        "occasion": occasion,
        "phase": phase,
        "mode": cfg.mode,
        "prompt_version": SKILL_VERSION if point == SKILL_POINT else TOOL_VERSION,
        "cache_safe": True,
        "mutates_tools_schema": False,
        "offered": [{"id": c["id"], "name": c["name"], "kind": c["kind"]} for c in candidates],
        "selected": [],
        "rejected": [],
        "threshold": None,
        "status": "fallback",
        "reason": "",
        "jev": None,
    }


def score_candidates(point: str, query: str, candidates: list[dict], cfg: decision.Config, *,
                     occasion: str = "", phase: str = "turn-0", cancel=None,
                     state_revision: str | None = None, normalize: Callable | None = None,
                     transport: Callable | None = None) -> dict:
    """Score narrowed closed-catalog candidates in one bounded Jev / gemini-decision-2 Noul call."""

    rec = _empty_record(point, candidates, cfg, occasion, phase)
    if not candidates:
        return {**rec, "status": "empty", "reason": "no_candidates"}
    if cfg.mode == "off":
        return {**rec, "reason": "mode_off"}
    if not cfg.key:
        return {**rec, "reason": "no_key"}
    pol = policy(cfg)
    rule = pol.rules["relevance"]
    rec.update(threshold=rule["yes"], policy=pol.record())
    budget = Budget(**ACTION, cancel=cancel)
    norm_fn = normalize or _default_normalize
    eval_fn = transport(cfg) if transport is not None else lambda s, q, t, b, st: decision.evaluate(cfg, s, q, t, b, st)
    prompt_tpl = SKILL_PROMPT if point == SKILL_POINT else TOOL_PROMPT
    prompt_ver = SKILL_VERSION if point == SKILL_POINT else TOOL_VERSION
    try:
        state_raw = _state_for(point, query, candidates, phase=phase)
        state_en, norm_ver = norm_fn(state_raw, min(NORMALIZE_SECONDS, max(0.0, budget.left())),
                                     cancel=cancel, mask=True)
        if state_en is None:
            return {**rec, "reason": "normalization_failed"}
        ids = [c["id"] for c in state_en["candidates"]]
        questions = {
            cid: {
                "decision": "relevance",
                "candidate": cid,
                "question": decision.noul(prompt_tpl.format(
                    name=HANGUL.sub("…", item["name"]),
                    id=cid,
                )),
            }
            for cid, item in zip(ids, candidates)
        }
        req = decision.request("relevance", state_en, questions, allowed=ids, model=cfg.model,
                               prompt_version=prompt_ver, policy_version=pol.version,
                               normalization_version=norm_ver, budget=budget)
        res = decision.checked(req, decision.decide(
            req, eval_fn, budget, [], pol, second=decision.second_opinion(cfg),
        ))
    except Exception as exc:  # noqa: BLE001 — routing fails open without touching the turn
        return {**rec, "reason": f"error:{type(exc).__name__}"}
    rec["jev"] = {
        "request_id": req["request_id"],
        "status": res["status"],
        "reason": res["reason_code"],
        "model": res["model"],
        "usage": res["usage"],
        "elapsed_ms": res["elapsed_ms"],
        "second": res.get("second"),
        "call": tracing.jev_call(req, res, state_revision=state_revision),
        "second_call": tracing.second_call(req, res, state_revision=state_revision),
    }
    if res["status"] not in READY:
        return {**rec, "reason": f"{res['status']}:{res['reason_code']}"}
    selected, rejected = [], []
    for cid, item in zip(ids, candidates):
        p = res["answers"].get(cid)
        row = {"id": item["id"], "name": item["name"], "kind": item["kind"], "p": p}
        if item.get("path"):
            row["path"] = item["path"]
        if item.get("operation"):
            row["operation"] = item["operation"]
        if res["verdicts"].get(cid) == "yes":
            selected.append(row)
        else:
            rejected.append(row)
    return {**rec, "status": "routed", "selected": selected, "rejected": rejected}


def _normalize_query(query: str, *, cancel=None, normalize: Callable | None = None,
                     budget_seconds: float = NORMALIZE_SECONDS) -> str:
    """Return an English rendering of `query` before BM25 narrowing when a normalizer is provided."""

    compact = _compact_query(query)
    if not compact or not HANGUL.search(compact) or normalize is None:
        return compact
    try:
        state_en, _ver = normalize({"prompt": compact}, budget_seconds, cancel=cancel, mask=True)
    except Exception:  # noqa: BLE001 — normalization failure leaves raw query for lexical/hybrid lookup
        return compact
    translated = (state_en or {}).get("prompt") if isinstance(state_en, dict) else None
    return translated.strip() if isinstance(translated, str) and translated.strip() else compact


def route_skills(query: str, repo: Path | None, *, cfg: decision.Config | None = None,
                 hub: Path | None = None, occasion: str = "", phase: str = "turn-0",
                 cancel=None, state_revision: str | None = None, search_fn: Callable | None = None,
                 normalize: Callable | None = None, transport: Callable | None = None,
                 query_en: str | None = None) -> dict:
    """Narrow tracked skills via local search and score them in one bounded Jev Noul call."""

    cfg = cfg or decision.config(repo)
    if cfg.mode == "off":
        return {**_empty_record(SKILL_POINT, [], cfg, occasion, phase), "reason": "mode_off"}
    en = _normalize_query(query, cancel=cancel, normalize=normalize) if query_en is None else query_en
    catalog = skill_catalog(hub)
    narrowed = narrow(query, catalog, k=MAX_SKILLS, repo=repo, search_fn=search_fn, query_en=en)
    return score_candidates(SKILL_POINT, en or query, narrowed, cfg, occasion=occasion, phase=phase,
                            cancel=cancel, state_revision=state_revision, normalize=normalize,
                            transport=transport)


def route_tools(query: str, repo: Path | None, *, cfg: decision.Config | None = None,
                checks: dict[str, dict] | None = None, gate: str = "",
                occasion: str = "", phase: str = "turn-0", cancel=None,
                state_revision: str | None = None, search_fn: Callable | None = None,
                normalize: Callable | None = None, transport: Callable | None = None,
                query_en: str | None = None) -> dict:
    """Narrow closed optional tools/checks/actions via local search and score them in one Noul call."""

    cfg = cfg or decision.config(repo)
    if cfg.mode == "off":
        return {**_empty_record(TOOL_POINT, [], cfg, occasion, phase), "reason": "mode_off"}
    en = _normalize_query(query, cancel=cancel, normalize=normalize) if query_en is None else query_en
    catalog = tool_catalog(checks, gate=gate)
    narrowed = narrow(query, catalog, k=MAX_TOOLS, repo=repo, search_fn=search_fn, query_en=en)
    return score_candidates(TOOL_POINT, en or query, narrowed, cfg, occasion=occasion, phase=phase,
                            cancel=cancel, state_revision=state_revision, normalize=normalize,
                            transport=transport)


def render_context(skills_rec: dict | None, tools_rec: dict | None, *, phase: str = "turn-0") -> str:
    """Render cache-safe appended turn context for accepted routed skills and optional tools."""

    skills = [s for s in (skills_rec or {}).get("selected") or [] if s.get("id")]
    tools = [t for t in (tools_rec or {}).get("selected") or [] if t.get("id")]
    if not skills and not tools:
        return ""
    label = "Turn-0 binding" if phase == "turn-0" else "mid-session appended context"
    lines = [f"{CONTEXT_HEADER}{label}; top-level tools schema unchanged):"]
    for item in skills:
        where = f" (`{item['path']}`)" if item.get("path") else ""
        lines.append(f"- Skill `{item['name']}`{where} (p={item['p']:.2f})")
    for item in tools:
        op = f" [{item['operation']}]" if item.get("operation") else ""
        lines.append(f"- Optional {item['kind']} `{item['name']}`{op} (p={item['p']:.2f})")
    return "\n\n" + "\n".join(lines)


def bind_turn_context(query: str, repo: Path | None, *, log: tuple[str, str] | None = None,
                      cfg: decision.Config | None = None, checks: dict[str, dict] | None = None,
                      gate: str = "", cancel=None, occasion: str = "", phase: str = "turn-0",
                      state_revision: str | None = None, keep: Callable | None = None,
                      note: Callable | None = None, run=None,
                      normalize: Callable | None = None, transport: Callable | None = None,
                      search_fn: Callable | None = None) -> tuple[str, dict]:
    """Compute, record, and render cache-safe skill/tool routing for a turn.

    In `off` mode, does nothing. In `shadow` mode, records in a background thread
    without modifying the turn text. In `active` mode, returns appended context.
    """

    cfg = cfg or decision.config(repo)
    if cfg.mode == "off" or not query.strip() or has_context(query):
        return "", {"skills": None, "tools": None, "cache_safe": True, "mutates_tools_schema": False}

    def run_both() -> tuple[dict, dict]:
        # Normalize Korean prompts once before BM25 narrowing for both catalogs.
        en = _normalize_query(query, cancel=cancel, normalize=normalize)
        s_rec = route_skills(query, repo, cfg=cfg, occasion=occasion, phase=phase, cancel=cancel,
                             state_revision=state_revision, search_fn=search_fn,
                             normalize=normalize, transport=transport, query_en=en)
        t_rec = route_tools(query, repo, cfg=cfg, checks=checks, gate=gate, occasion=occasion,
                            phase=phase, cancel=cancel, state_revision=state_revision,
                            search_fn=search_fn, normalize=normalize, transport=transport, query_en=en)
        if log is not None and keep is not None:
            keep(log, {**s_rec, "applied": cfg.mode == "active"})
            keep(log, {**t_rec, "applied": cfg.mode == "active"})
        return s_rec, t_rec

    if cfg.mode == "shadow":
        def aside() -> None:
            try:
                run_both()
            except Exception:  # noqa: BLE001 — shadow routing never touches the turn
                pass

        threading.Thread(target=aside, daemon=True).start()
        return "", {"skills": None, "tools": None, "cache_safe": True, "mutates_tools_schema": False}

    skills_rec, tools_rec = run_both()
    if run is not None and note is not None:
        s_count = len(skills_rec["selected"])
        t_count = len(tools_rec["selected"])
        if s_count or t_count:
            note(run, f"Jev · 스킬 {s_count}개·도구 {t_count}개를 턴 문맥에 붙였다")
    return (
        render_context(skills_rec, tools_rec, phase=phase),
        {"skills": skills_rec, "tools": tools_rec, "cache_safe": True, "mutates_tools_schema": False},
    )
