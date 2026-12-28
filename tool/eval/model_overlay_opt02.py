"""Rebuild opt-02 offline. Only the trusted controller sees the confirmation recipes."""

import hashlib
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import eval_inputs
from eval import (
    model_overlay_inputs as original,
    model_overlay_validation as validation,
)

NAME = "opt-02"
MANIFEST = "fa1dd4e4201c50366de2a67ea80edf34929db96def65b2feb42ccd2055453f8e"
CAMPAIGN = "a8d13ee9db791e50a6fb1b620859de282b7d6e4c9ee2215e4e5b6c017138a0aa"
ROUNDS = (
    "Target unapplied edits. Favor short unique anchors copied verbatim, exact whitespace and "
    "disjoint changes. Avoid rewriting unchanged code. Preserve the requested interface.",
    "Target missed edge cases. Trace the inputs, state transitions and callers affected by each "
    "requirement. Check failure and stale-state paths without broadening scope.",
    "Target cost per correct solution. Compress the best supported guidance. Keep the checks that "
    "prevent concrete failures, eliminate repeated analysis and irrelevant work.",
)

# Each anchor is a test added on the first-parent line. The ordered mapping
# names whole parent blocks and the merge blocks that witness a solution.
RECIPES = (
    {
        "stratum": "over-verification",
        "module": "tool/test_specs.py",
        "hidden": "test_a_revision_drops_a_gate_gate_cmd_replaced_and_a_short_report_names_what_is_missing",
        "stress": "test_a_draft_emitted_again_or_edited_drops_the_gate_gate_cmd_replaced",
        "request": (
            "Keep one current checkout gate first in done. On re-emission or editing a draft remove its "
            "old gate, and on revision remove every historical first gate from the spec and its "
            "revisions. Add shortfall(items, spec) for report diagnostics. Return empty on enough passing "
            "items. Use '완료 보고 {n}개 / 명세 판 {rev} 의 완료 조건 {total}개' when short, appending ' — 빠진 항목: ' and "
            "numbered missing entries only when all trimmed reports match and each missing text is wholly "
            "absent, even with duplicates. List failed reports after '통과하지 못한 항목: '. Number from 1 as 2번 "
            '"a", comma-space between entries, semicolon-space between messages and end errors with \'. '
            "판정하지 않는다'."
        ),
        "sources": {
            "tool/main/specs.py": ["gated", "fields", "card", "edit", "revise", "valid"]
        },
        "reference": {
            "tool/main/specs.py": {
                "import json": ["import collections", "import json"],
                "gated": ["gated"],
                "fields": ["fields"],
                "card": ["card"],
                "edit": ["edit"],
                "revise": ["revise"],
                "valid": ["valid", "shortfall"],
            }
        },
    },
    {
        "stratum": "over-verification",
        "module": "tool/test_verify.py",
        "hidden": "test_identity_ignores_untracked_harvested_bytes_and_refuses_ordinary_untracked",
        "stress": "test_confirm_raises_proof_mismatch_with_reason_when_command_changes",
        "request": (
            "Avoid redundant local final checks. Keep identity's three components, using an empty last "
            "field so untracked harvested records and changes to them leave the proof valid. Still reject "
            "ordinary dirty trees. In status-only local confirmation signal missing or mismatched saved "
            "proof with a new ProofMismatch subclass of Pending. Explain what changed in Korean, "
            "distinguishing head, merge base, environment and command (검사 명령) using the expected proof "
            "and the saved record. A busy lock or hosted wait remains Pending, never a proof mismatch. "
            "Keep dispatch and retry semantics."
        ),
        "sources": {
            "tool/verify.py": [
                "TransientPending",
                "identity",
                "local_result",
                "confirm",
                "final",
                "validate_proof",
            ]
        },
        "reference": {
            "tool/verify.py": {
                "from common import errorlog  # noqa: E402": [
                    "from common import errorlog, indexes  # noqa: E402"
                ],
                "TransientPending": ["TransientPending", "ProofMismatch"],
                "identity": ["identity"],
                "local_result": ["local_result"],
                "confirm": ["_describe_mismatch", "confirm"],
            }
        },
    },
    {
        "stratum": "multi-file",
        "module": "tool/test_review_contract.py",
        "hidden": "test_an_oversized_context_drops_low_ranked_passages_and_is_still_asked",
        "stress": "test_masked_normalization_sends_a_failed_string_without_its_hangul_while_most_succeed",
        "request": (
            "Make oversized review shadow context usable. Fit in place to CONTEXT_CHARS measured in "
            "non-ASCII-escaped JSON characters before and after normalization. Drop retrieved passages "
            "from the end, then shorten the diff and mark it truncated. Track dropped and diff_cut under "
            "observations.fit, keep refs aligned with surviving grounds, give up if still too large. Only "
            "the shadow opts into normalized(..., mask=True). If at most half the translated strings "
            "failed, replace runs of non-Latin letters in each failed original with … and add masked:N to "
            "the version. Keep strict behavior by default and preserve usable translations."
        ),
        "sources": {
            "tool/main/decisions.py": ["normalized"],
            "tool/main/review_contract.py": ["shadow_context", "shadow"],
        },
        "reference": {
            "tool/main/decisions.py": {"normalized": ["NOT_LATIN", "normalized"]},
            "tool/main/review_contract.py": {
                "shadow_context": ["shadow_context", "fitted"],
                "shadow": ["shadow"],
            },
        },
    },
    {
        "stratum": "multi-file",
        "module": "tool/test_oneshot_measure.py",
        "hidden": "test_an_input_disputed_only_in_the_owners_measurement_reaches_the_cap_through_machine_passes",
        "stress": "test_a_report_naming_no_declared_input_or_a_blank_check_is_never_the_owners",
        "request": (
            "Handle disputed measurement inputs before metrics. In oneshot_kept validate input_error "
            "against the plan and require a nonblank why. Return a generic error on malformed or "
            "undeclared inputs. Keep input, env, what, kind, masked why and whole masked Korean said and "
            "asked sentences. Use '입력 {id} 이 틀렸다고' in the owner notice. Leave asked empty unless "
            "checked.how and checked.answer each have 4+ Hangul syllables, at least half Korean letters "
            "and at most 600 characters. In oneshot_measure treat status input as a failed measurement "
            "for repair until the same input identity was handed to the build and the check is valid. "
            "Count input_fails across inputs even across automatic passes, reset measure_fails on pass "
            "and use the larger count for the ordinary measurement cap, including the count with 번 in its "
            "stop detail."
        ),
        "sources": {
            "tool/main/oneshot_kept.py": ["kept_from"],
            "tool/main/oneshot_measure.py": ["report_of", "result", "fixing"],
        },
        "reference": {
            "tool/main/oneshot_kept.py": {
                "kept_from": [
                    "kept_from",
                    "DISPUTED",
                    "handed",
                    "account",
                    "ACCOUNT",
                    "input_report",
                ]
            },
            "tool/main/oneshot_measure.py": {
                "from .oneshot_kept import (CLIPS, LAUNCHER, MAX_CLIPS, clips_of, committed, fresh, kept_from, label_of,  # noqa: F401": [
                    "from .oneshot_kept import (CLIPS, DISPUTED, LAUNCHER, MAX_CLIPS, clips_of, committed, fresh, handed,  # noqa: F401"
                ],
                "report_of": ["report_of"],
                "result": ["result"],
                "fixing": ["fixing"],
            },
        },
    },
    {
        "stratum": "narrow-scope",
        "module": "tool/test_oneshot_review.py",
        "hidden": "test_an_area_refused_again_and_again_is_remembered_and_its_mechanism_replaced_without_stopping",
        "stress": "test_a_refusal_from_before_areas_is_listed_without_one_and_counts_towards_nothing",
        "request": (
            "Limit changes to one-shot review messages and verdict parsing. Require a nonempty area on "
            "new blocking findings and preserve it, normalizing whitespace. Show the reviewer past "
            "blocking findings in a JSON fence under 'Earlier refusals', oldest first, excluding device "
            "findings. Omit area on legacy findings and explain that one 'without an `area` gets one of "
            "yours'. Show the builder only prior refusals in the same normalized areas, case insensitive. "
            "On the third or later refused round in one area include '`area name` 3 times' with the "
            "actual count and tell the builder to 'replace the mechanism'. Keep the loop running."
        ),
        "sources": {
            "tool/main/oneshot_review.py": ["review_text", "verdict_of", "fixing"]
        },
        "reference": {
            "tool/main/oneshot_review.py": {
                "review_text": [
                    "review_text",
                    "STUCK",
                    "area_of",
                    "refusals",
                    "earlier_text",
                ],
                "verdict_of": ["verdict_of"],
                "fixing": ["fixing", "recurring"],
            }
        },
    },
    {
        "stratum": "narrow-scope",
        "module": "tool/test_disk_guard.py",
        "hidden": "test_unwatched_drive_drop_does_not_trip_amplification_but_keeps_floor",
        "stress": "test_unproxied_standard_hf_downloads_do_not_trip_amplification",
        "request": (
            "Fix DiskWatch amplification only. Keep the drive free-space floor active even on unrelated "
            "disk activity. Cap estimated local writes by actual positive growth under watched roots, "
            "relative to the baseline, excluding standard download paths including HF hub blobs and xet "
            "chunks. Still subtract network traffic. Include offending paths in an amplification report, "
            "including nonstandard conversions inside an HF root. Detect relevant growth even with small "
            "configured caps."
        ),
        "sources": {"tool/disk_guard.py": ["DiskWatch"]},
        "reference": {"tool/disk_guard.py": {"DiskWatch": ["DiskWatch"]}},
    },
    {
        "stratum": "remote-state",
        "module": "tool/test_release_publish.py",
        "hidden": "test_a_press_for_another_origin_or_a_moved_main_reserves_nothing",
        "stress": "test_a_stop_writes_nothing_more_to_github",
        "request": (
            "Guard a release press against a changed origin or moved main. Accept optional remote and "
            "expect in publish and raise ValueError mentioning origin or 움직였다 respectively before "
            "reserving. Use the checked name when choosing the signing key. Respect a halt between phases "
            "and before each remote write. A halt at build ends failed without writing. Once remote work "
            "has begun raise Halted, leave the release pending with 멈춤 in last_error and allow finish to "
            "continue it without rebuilding. Serialize stop and write launch, without holding the lock "
            "through the transfer. Preserve existing callers."
        ),
        "sources": {
            "tool/main/github_release.py": ["api"],
            "tool/main/release.py": ["release_key"],
            "tool/main/release_publish.py": [
                "publish",
                "_pressed",
                "_uploaded",
                "finish",
                "_finish",
                "_tried",
                "_ended",
            ],
        },
        "reference": {
            "tool/main/github_release.py": {
                "import subprocess": [
                    "import subprocess",
                    "import threading",
                    "from contextlib import contextmanager",
                ],
                "api": [
                    "Halted",
                    "_launch",
                    "_stopping",
                    "stopping",
                    "_admitted",
                    "stop",
                    "api",
                ],
            },
            "tool/main/release.py": {"release_key": ["release_key"]},
            "tool/main/release_publish.py": {
                "publish": ["Halted", "_go", "publish"],
                "_pressed": ["_pressed"],
                "_uploaded": ["_uploaded"],
                "finish": ["finish"],
                "_finish": ["_finish"],
            },
        },
    },
    {
        "stratum": "remote-state",
        "module": "tool/test_verify.py",
        "hidden": "test_shard_failures_keep_their_own_locations_and_diffs",
        "stress": "test_progress_is_attempt_specific_and_never_a_proof",
        "request": (
            "Show hosted CI progress without making it a proof. Pass optional on_update from verdict "
            "through final and ci_result, reporting changed run snapshots with status, conclusion, url "
            "and job summaries from runs/{id}/attempts/{attempt}/jobs?per_page=100. On transient reads "
            "reuse only the same attempt's jobs. Include the last snapshot as verification on failure, "
            "keep success proofs separate. Bound redacted failure_excerpt to 26000 characters across "
            "jobs. Label [job] and its distinct known steps, keep pytest shard headers with their own "
            "assertion diffs and file locations, repeated errors, tracebacks and fatal messages even "
            "under noisy output."
        ),
        "sources": {
            "tool/verify.py": [
                "Failure",
                "failure_excerpt",
                "ci_failure",
                "ci_result",
                "final",
                "verdict",
            ]
        },
        "reference": {
            "tool/verify.py": {
                "Failure": ["Failure"],
                "failure_excerpt": ["clipped", "job_excerpt", "failure_excerpt"],
                "ci_failure": ["ci_snapshot", "ci_failure"],
                "ci_result": ["ci_result"],
                "final": ["final"],
                "verdict": ["verdict"],
            }
        },
    },
)


def manifest(root):
    prior = sorted(set(validation.exclusions(root)) | {185, 378, 105, 637})
    pool = validation.candidates(root, prior, RECIPES)
    history = original.manifest(root, eval_inputs.blobs(root, "all"))
    dev = [t for t in history["tasks"] if t["id"] in history["splits"]["evolve"]]
    held = []
    for recipe in RECIPES:
        task = original.final_task(
            root, pool, recipe["stratum"], recipe["hidden"], recipe
        )
        task["payload_sha256"] = original.payload_digest(root, task)
        held.append(task)
    splits = {"evolve": [t["id"] for t in dev], "held_out": [t["id"] for t in held]}
    return dict(
        schema="model-overlay-opt/1",
        experiment=NAME,
        cutoff=original.HISTORY,
        excluded_prs=prior,
        splits=splits,
        tasks=dev + held,
    )


def campaign(root, splits, manifest_hash):
    config = original.campaign(root, validation.PUBLISHED, splits)
    frozen = validation.campaign(root, splits)
    models = [m for m in config["models"] if m["model"] in validation.CANDIDATES]
    for model, seed in zip(models, frozen["models"], strict=True):
        if (model["model"], model["seed_sha256"]) != (seed["model"], seed["sha256"]):
            raise ValueError(f"Unexpected seed for {model['model']}")
        for split, reps in (("evolve", 1), ("held_out", 3)):
            calls = 2 * reps * len(splits[split])
            seconds = calls * (model["policy"]["seconds"] + 60) + 60
            evaluation_count, roles = 1, 0
            if split == "evolve":
                model["evaluate_seconds"] = seconds
                evaluation_count, roles = len(ROUNDS) + 1, 2 * len(ROUNDS)
            turns = calls * evaluation_count
            model[split] = dict(
                calls=turns + roles,
                seconds=seconds * evaluation_count
                + (model["role"]["seconds"] + 30) * roles
                + 180,
                tokens=turns * model["policy"]["tokens"]
                + roles * model["role"]["tokens"]
                + 64000,
            )
    limits = {k: sum(m[s][k] for m in models for s in splits) for k in config["limits"]}
    return dict(
        config,
        domain=NAME,
        manifest_sha256=manifest_hash,
        rounds=len(ROUNDS),
        hypotheses=ROUNDS,
        controller_files=frozen["controller_files"],
        models=models,
        limits=limits,
    )


def build(root=eval_inputs.ROOT):
    plan = manifest(root)
    config = campaign(root, plan["splits"], MANIFEST)
    files = {}
    for name, value, expected in (
        ("manifest", plan, MANIFEST),
        ("campaign", config, CAMPAIGN),
    ):
        path = f"eval/model-overlays/{NAME}/{name}.json"
        data = validation.encoded(value)
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            raise ValueError(f"{path} computed {actual}, expected {expected}")
        files[path] = data
    eval_inputs.publish(root, files)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    build()
    print(f"{NAME} manifest {MANIFEST} and campaign {CAMPAIGN} verified")
