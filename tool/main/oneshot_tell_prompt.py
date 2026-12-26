"""Bounded design rewrite prompts and validation of requests for owner input."""

import hashlib
import json
import re
from pathlib import Path

import requirement_fidelity as fidelity

from . import oneshot_omm_triage as triage
from . import oneshot_convergence, oneshot_sheet as sheet, oneshot_slice, oneshot_spec, specs


REMOVED = "oneshot-removed"
COMPACT_PROMPT_BYTES = 80_000   # switch to indexed + referenced-item prompt well below CLI input truncation
COMPACT_ITEMS_BYTES = 36_000    # exact JSON budget for items explicitly referenced in the owner's words
COMPACT_INDEX_BYTES = 24_000    # compact 1-line inventory of every requirement, design item, and glossary term


def _clip_line(text: str, limit: int = 50) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[:limit] + "…"


def _compact_index(spec: dict) -> str:
    o, reqs = spec["oneshot"], spec.get("requirements") or []
    lines = [f"- {r['id']}: {_clip_line(r.get('text'))}" for r in reqs]
    for sec, items in (o.get("design") or {}).items():
        for item in items or []:
            label = item.get("test_name") or item.get("name") or item.get("path") or item.get("what") or ""
            bound = item.get("after_measure")
            suffix = f" [after_measure={bound.get('episode')}]" if isinstance(bound, dict) else ""
            if item.get("execution"):
                suffix += f" [execution={item['execution']}]"
            lines.append(f"- [{sec}] {item['id']}: {_clip_line(label)}{suffix}")
    if terms := [g["term"] for g in o.get("glossary") or [] if isinstance(g, dict) and g.get("term")]:
        lines.append("Glossary terms: " + ", ".join(terms))
    out, used = [], 0
    for line in lines:
        size = len(line.encode("utf-8")) + 1
        if used + size > COMPACT_INDEX_BYTES:
            out.append("... (more items in the committed design files)")
            break
        out.append(line)
        used += size
    return "\n".join(out)


def _referenced_items(spec: dict, said_json: str, kind) -> tuple[dict[str, list[dict]], list[str]]:
    o, reqs = spec["oneshot"], spec.get("requirements") or []
    by_id: dict[str, tuple[str, dict]] = {r["id"]: ("oneshot-spec", r) for r in reqs}
    for sec, (block, _, _) in sheet.table(kind).items():
        for item in o["design"].get(sec) or []:
            by_id[item["id"]] = (block, item)
    mentioned = [i for i in dict.fromkeys(re.findall(r"\b[A-Z]+\d+\b", said_json)) if i in by_id]
    # Items absent from docs/design/core.json (requirements, tests, assumptions) get inline JSON priority.
    in_core_json = {"oneshot-modules", "oneshot-outside", "oneshot-api"}
    ordered = sorted(mentioned, key=lambda i: (by_id[i][0] in in_core_json, mentioned.index(i)))
    included: dict[str, list[dict]] = {}
    omitted: list[str] = []
    used = 0
    for item_id in ordered:
        block, item = by_id[item_id]
        size = len(json.dumps(item, ensure_ascii=False).encode("utf-8")) + 8
        if used + size <= COMPACT_ITEMS_BYTES:
            included.setdefault(block, []).append(item)
            used += size
        else:
            omitted.append(item_id)
    return included, omitted


def rewrite_prompt(spec: dict, said: list, kind, *, review: bool, answered_review: bool) -> str:
    """Recover the original elapsed-time label only if the entire prompt still matches the saved request."""

    o = spec["oneshot"]
    kept = o.get("pending_answer") or {}
    if kept.get("role") == "design" and kept.get("at") and oneshot_convergence.boundary(o):
        # The refusal records completion, not start. Elapsed hours change every six minutes.
        longest = ((o.get("spend") or {}).get("longest") or {}).get("design", 0)
        for offset in range(0, int(longest) + 361, 360):
            context = oneshot_convergence.context(spec, now=kept["at"] - offset)
            candidate = _rewrite_prompt(spec, said, kind, review, answered_review, context)
            if hashlib.sha256(candidate.encode()).hexdigest() == kept.get("asked"):
                return candidate
    return _rewrite_prompt(spec, said, kind, review, answered_review, oneshot_convergence.context(spec))


def _rewrite_prompt(spec: dict, said: list, kind, review: bool, answered_review: bool, context: str) -> str:
    """Build the rewrite prompt. Small/medium designs keep the full inline format; large designs put the owner's
    words, rules, and convergence context first and point to the committed design files so CLI truncation never
    erases the instructions."""

    o = spec["oneshot"]
    context += triage.pipeline_context(spec, max_bytes=6000)
    said_json = json.dumps(said, ensure_ascii=False)
    instructions = (
        "\n\nWhile the product was being built, the owner said this, in their own words. An entry with `answering` "
        "answers the build agent's or design review's questions: each with its chapter, its options as the owner saw them, and the "
        f"answer chosen.\n\n{said_json}\n\nHow wiki-agent measures the product, its "
        "ear that listens to the product's sound and the eye (`watch`) that judges its video included, is wiki-agent's own and never part of the "
        "product: words about it change no requirement, module or test here; the build turn takes them "
        "into its measurement plan.\n\nChange the design where these words change it: a requirement, "
        "a component, a choice such as the model a part runs, and every item built on what changed. Here, "
        "unlike the instructions above about returning blocks whole, return only what changes: in each "
        "design block, only the items that change or are new, each whole with its id; leave out a block "
        "where nothing changes. Omitted test timing stays approved. Set after_measure to null to "
        "explicitly return a bound case to the workspace. List the ids of items to "
        f"delete in an `{REMOVED}` block (a JSON list of ids; leave it out when none; when nothing in the "
        "design changes, that block alone, empty). When a requirement changes or is added, an "
        "`oneshot-spec` block with `requirements` holding only those requirements, whole, and `glossary` "
        "whole only when it changes.\n" + context)
    if review:
        instructions += (
            "\nIf progress needs new input, authorization, or a direction choice, return an oneshot-input JSON "
            "block with a nonempty Korean string briefly explaining the background, constraints, and what the "
            "owner can supply. When there are discrete choices, also return a choices JSON block so the owner "
            "can click an answer: {\"question\": \"...\", \"header\": \"...\", \"options\": "
            "[{\"label\": \"...\", \"note\": \"...\"}]} or {\"questions\": [...]} with at most three questions. "
            "Put the recommendation first, with its consequence and cost. Use multi: true when several options "
            "can be selected. Labels within a question must be distinct after trimming; multi-select labels "
            "must not contain commas. The UI already provides a free-text answer; do not add Other or custom "
            "input options. When only free-form material such as a file path is needed, oneshot-input alone "
            "is allowed. Input requests must not be mixed with design blocks or oneshot-plan.")
    instructions += ("\nPreserve the approved outcomes. Never use an input request or plan to substitute an "
                     "unrequested restriction or fallback. State blockers and ask for a decision.")
    if answered_review:
        instructions += ("\nIf the owner's supplied input resolves the question under the current design, return "
                         "a single oneshot-plan JSON string stating which input to verify and the next authorized "
                         "implementation step. Preserve spent rights and require the normal verification.")
    # The active slice's part of the design and its requirements: another slice's items stay in the committed
    # design files, which the prompt names so the model can still read them.
    design, reqs = oneshot_slice.part(spec)
    s = oneshot_slice.current(spec)
    scoped = {**spec, "requirements": reqs, "oneshot": {**o, "design": design}}
    note = (f"\nThis run builds the slice `{s['id']}` — {' '.join(str(s.get('title') or '').split())}. Below is that "
            f"slice's part of the design and its requirements; the committed design files "
            f"({', '.join(oneshot_spec.design_files(o))}) stay readable for everything outside it.\n" if s else "")
    classic = (oneshot_spec.design_text(scoped) + note
               + f"\nThe current design:\n\n{json.dumps(design, ensure_ascii=False)}" + instructions)
    if len(classic.encode("utf-8")) <= COMPACT_PROMPT_BYTES:
        return classic
    files = list(oneshot_spec.design_files(o))
    if spec.get("worktree"):
        present = [f for f in files if (Path(spec["worktree"]) / f).is_file()]
        files = present or files
    included, omitted = _referenced_items(scoped, said_json, kind)
    parts = [
        f"The owner's sentence:\n\n{o['sentence']}\n\nThe confirmed restatement:\n\n"
        f"{json.dumps(o['intent'], ensure_ascii=False)}\n\nThe environment profile and the stack:\n\n"
        f"{oneshot_spec.environment(o)}" + note + instructions,
        "\nThe full current design is too large to inline here without input truncation. "
        f"Committed design files in the worktree hold the full specification and contracts: {', '.join(files)}. "
        "Use your repository read/grep tools to inspect any item not inlined below before changing it. "
        "Every item you omit from your answer remains unchanged.",
    ]
    if included:
        parts.append("\nExact current JSON of referenced items:\n\n" + json.dumps(included, ensure_ascii=False))
    if omitted:
        parts.append("\nReferenced items omitted from inline JSON due to size (read from the committed design files): "
                     + ", ".join(omitted))
    parts.append("\nCurrent requirement and design index:\n\n" + _compact_index(scoped))
    return "\n".join(parts)


def review_input(blocks: dict, *, answered_review: bool, limit: int, spec: dict | None = None) -> dict | None:
    """Validate an input request or an answered review's plan; None leaves the answer to the design checker."""

    if not {"oneshot-input", "choices", "oneshot-plan"} & blocks.keys():
        return None
    fidelity.check(spec, blocks)
    plan = "oneshot-plan" in blocks
    name = "oneshot-plan" if plan else "oneshot-input"
    if (plan and (len(blocks) != 1 or not answered_review)
            or not plan and blocks.keys() - {"oneshot-input", "choices"}):
        raise ValueError("입력 요청이나 실행 계획은 설계 블록 또는 서로와 함께 낼 수 없습니다.")
    if name in blocks and (not isinstance(blocks[name], str) or not 0 < len(blocks[name].strip()) <= limit):
        raise ValueError(f"{name}에는 현재 질문에 해당하는 설명 하나를 적어 주세요.")
    if plan:
        return {name: blocks[name].strip()}
    choices = blocks.get("choices")
    if "choices" in blocks:
        specs._shape("choices", choices)
        questions = choices.get("questions", [choices])
        if len(questions) > 3:
            raise ValueError("한 번에 묻는 `choices` 는 세 개까지다")
        for q in questions:
            labels = [o["label"].strip() for o in q["options"]]
            if len(set(labels)) != len(labels) or q.get("multi") and any("," in label for label in labels):
                raise ValueError("한 질문의 선택지는 `label` 이 서로 달라야 하고, 여럿을 고르는 질문의 `label` 에는 쉼표가 없어야 한다")
    detail = blocks[name].strip() if name in blocks else "\n".join(q["question"].strip() for q in questions)
    return {name: detail, **({"choices": choices} if "choices" in blocks else {})}
