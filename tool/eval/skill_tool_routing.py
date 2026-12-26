"""`python tool/eval/skill_tool_routing.py [--actions-dir DIR] [--fixtures FILE] [--out FILE]`

Offline replay and threshold-fitting script for `work.files`, `skill.route`, and
`tool.route`. Makes zero network calls and writes outputs strictly under
`eval/jev/results/` (gitignored).

Reads recorded `action-record/1` and `host-usage/1` rows from `raw/actions/` (or
a labelled fixture file) and reports:

- per-point score distributions, replay counts, and cost/cache telemetry summaries
- grid-fitted `(no, yes)` thresholds (`no < yes`) when labels are available,
  with precision, recall, F1, accuracy, Wilson 95% lower bound, and error rates
  (false-drop for `work.files`, false-inject for `skill.route` and `tool.route`)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.report import wilson  # noqa: E402
from main import decisions, skill_tool_router, tracing  # noqa: E402
from main.query import ROOT  # noqa: E402

SCHEMA = "jev-skill-tool-routing-eval/1"
POINTS = ("work.files", skill_tool_router.SKILL_POINT, skill_tool_router.TOOL_POINT)
RESULTS_DIR = ROOT / "eval" / "jev" / "results"
GRID = [round(0.05 * i, 2) for i in range(1, 20)]


def safe_output(path: Path | None, *, results_dir: Path = RESULTS_DIR) -> Path:
    """Ensure every output file lands strictly under `eval/jev/results/` (gitignored)."""

    base = results_dir.resolve()
    target = (path or base / f"{dt.datetime.now(dt.UTC):%Y%m%dT%H%M%SZ}.json").resolve()
    if not target.is_relative_to(base):
        raise ValueError(f"refusing to write outside {base}: {target}")
    return target


def load_jsonl(paths: list[Path]) -> list[dict]:
    rows: list[dict] = []
    for file in paths:
        try:
            for line in file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if isinstance(obj, dict):
                    rows.append(obj)
        except (OSError, ValueError):
            continue
    return rows


def collect_samples(rows: list[dict]) -> dict[str, list[dict]]:
    """Extract `{point: [{id, p, label}]}` from labelled fixtures or `action-record/1` rows."""

    samples: dict[str, list[dict]] = {p: [] for p in POINTS}
    for row in rows:
        point = row.get("point")
        if point not in samples:
            continue
        if "p" in row and isinstance(row["p"], (int, float)):
            label = row.get("label")
            samples[point].append({
                "id": str(row.get("id") or row.get("path") or ""),
                "p": float(row["p"]),
                "label": int(bool(label)) if label is not None else None,
            })
            continue
        _append_action_samples(samples[point], row)
    return samples


def _append_action_samples(target: list[dict], row: dict) -> None:
    labels = row.get("labels") if isinstance(row.get("labels"), dict) else {}
    buckets = ("kept", "dropped") if row.get("point") == "work.files" else ("selected", "rejected")
    for key in buckets:
        for item in row.get(key) or ():
            if not isinstance(item, dict) or not isinstance(item.get("p"), (int, float)):
                continue
            cid = str(item.get("id") or item.get("path") or "")
            raw_label = item.get("label") if "label" in item else labels.get(cid)
            target.append({
                "id": cid,
                "p": float(item["p"]),
                "label": int(bool(raw_label)) if raw_label is not None else None,
            })


def _score_thresholds(point: str, labelled: list[dict], no: float, yes: float) -> dict:
    keep_on_doubt = point == "work.files"
    tp = fp = tn = fn = 0
    for s in labelled:
        pred = int(s["p"] > no) if keep_on_doubt else int(s["p"] >= yes)
        gold = s["label"]
        if pred == 1 and gold == 1:
            tp += 1
        elif pred == 1 and gold == 0:
            fp += 1
        elif pred == 0 and gold == 0:
            tn += 1
        else:
            fn += 1
    total = tp + fp + tn + fn
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    acc = (tp + tn) / total if total else 0.0
    return {
        "no": no,
        "yes": yes,
        "n": total,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "accuracy": round(acc, 4),
        "wilson_95": wilson([(1.0, 1.0)] * (tp + tn) + [(0.0, 1.0)] * (fp + fn), 0.95) if total else None,
        "false_drop_rate": round(fn / (tp + fn), 4) if (tp + fn) else 0.0,
        "false_inject_rate": round(fp / (fp + tn), 4) if (fp + tn) else 0.0,
    }


def fit_thresholds(point: str, items: list[dict]) -> dict:
    """Grid-fit `(no, yes)` (`no < yes`) over labelled samples for `point`."""

    labelled = [s for s in items if s.get("label") in (0, 1)]
    if not labelled:
        return {"fitted": False, "reason": "no_labels", "n": len(items), "labelled": 0}
    best: dict | None = None
    best_key: tuple[float, float, float] | None = None
    for no in GRID:
        for yes in GRID:
            if no >= yes:
                continue
            metrics = _score_thresholds(point, labelled, no, yes)
            # `work.files` prioritizes recall (low false-drop); routing prioritizes F1 then accuracy.
            key = (metrics["f1"], metrics["recall"], -metrics["fp"]) if point == "work.files" \
                else (metrics["f1"], metrics["accuracy"], -metrics["fp"])
            if best_key is None or key > best_key:
                best_key = key
                best = metrics
    return {"fitted": True, "labelled": len(labelled), "n": len(items), "best": best}


def evaluate(rows: list[dict]) -> dict:
    samples = collect_samples(rows)
    points = {}
    for point in POINTS:
        items = samples[point]
        probs = [s["p"] for s in items]
        points[point] = {
            "count": len(items),
            "mean_p": round(sum(probs) / len(probs), 4) if probs else None,
            "fit": fit_thresholds(point, items),
        }
    return {
        "schema_version": SCHEMA,
        "ran_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "offline": True,
        "telemetry": tracing.summarize_task(rows),
        "points": points,
    }


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--actions-dir", type=Path, default=decisions.LOGS)
    parser.add_argument("--fixtures", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    args = parser.parse_args(argv)
    out = safe_output(args.out, results_dir=args.results_dir)
    paths: list[Path] = []
    if args.fixtures is not None:
        paths.append(args.fixtures)
    if args.actions_dir is not None and args.actions_dir.is_dir():
        paths.extend(sorted(args.actions_dir.rglob("*.jsonl")))
    rows = load_jsonl(paths)
    report = evaluate(rows)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out), "rows": len(rows), "points": report["points"]},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
