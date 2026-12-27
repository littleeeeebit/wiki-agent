"""Paired, two-sided tests. One independent unit is one PR with all three repetitions."""

from collections import Counter, defaultdict
from fractions import Fraction
from itertools import combinations_with_replacement, product
from math import comb, exp, fsum, inf, isfinite, log
from random import Random
from statistics import fmean, median

ARMS = ("A", "B")
REPS = 3
PROCESSES = ("redundant_verify_ratio", "false_done_flag", "out_of_scope_churn")
RATIOS = ("tokens", "elapsed_ms", "tool_calls")


def sign_flip(deltas):
    """Enumerate the full null, including ties and both tails."""
    if not 1 <= len(deltas) <= 16 or not all(map(isfinite, deltas)):
        raise ValueError("Expected 1 to 16 finite task deltas")
    observed = abs(fsum(deltas))
    choices = [(x, -x) for x in deltas if x]
    extreme = sum(abs(fsum(draw)) >= observed * (1 - 1e-12) for draw in product(*choices))
    return extreme / (1 << len(choices))


def mcnemar(a_only, b_only):
    n = a_only + b_only
    tail = sum(comb(n, i) for i in range(min(a_only, b_only) + 1))
    return min(1.0, 2 * tail / (1 << n))


def signed_ratios(ratios):
    """Exact Wilcoxon on log ratios with midranks. Back-transform the Walsh median."""
    if not ratios or any(x <= 0 or not isfinite(x) for x in ratios):
        raise ValueError("Expected positive finite ratios")
    logs = list(map(log, ratios))
    shift = median((x + y) / 2 for x, y in combinations_with_replacement(logs, 2))
    nonzero = [x for x in logs if x]
    magnitudes = [round(abs(x), 12) for x in nonzero]
    ranks = [1 + sum(y < x for y in magnitudes) + (magnitudes.count(x) - 1) / 2 for x in magnitudes]
    signed = [r if x > 0 else -r for x, r in zip(nonzero, ranks)]
    return {"n": len(ratios), "nonzero": len(signed), "wilcoxon_p": sign_flip(signed) if signed else 1.0,
            "hl_ratio": exp(shift)}


def bh(p_values):
    """Benjamini-Hochberg adjusted p-values in the supplied family."""
    q, ceiling = {}, 1.0
    for i, key in enumerate(sorted(p_values, key=p_values.get, reverse=True)):
        ceiling = min(ceiling, p_values[key] * len(p_values) / (len(p_values) - i))
        q[key] = ceiling
    return q


def _metrics(rows):
    metrics = {k: [row[k] for row in rows] for k in (*RATIOS, *PROCESSES)}
    if any(not isinstance(v, (float, int)) or not isfinite(v) or v < 0 for values in metrics.values() for v in values):
        raise ValueError("Missing or invalid measurement")
    return {k: (sum if k in RATIOS else fmean)(values) for k, values in metrics.items()}


def _arm(rows):
    checks = [row["checks"] for row in rows]
    if not checks[0] or any(type(v) is not bool for c in checks for v in c):
        raise ValueError("Missing or invalid graded probes")
    passed = [all(c) and not r["critical"] for r, c in zip(rows, checks)]
    quality = Fraction(sum(map(sum, checks)), sum(map(len, checks)))
    return {"quality": quality, "pass@1": fmean(passed), "pass^3": int(all(passed)),
            "passes": sum(passed), "critical": sum(row["critical"] for row in rows),
            **_metrics(rows)}


def paired(rows):
    groups = defaultdict(dict)
    infra = Counter()
    for row in rows:
        key = row["rep"], row["arm"]
        group = groups[row["id"]]
        if key in group or row["rep"] not in range(REPS) or row["arm"] not in ARMS:
            raise ValueError("Duplicate or unknown paired cell")
        group[key] = row
        if row.get("infra"):
            infra[row["arm"]] += 1
    pairs, excluded = {}, []
    for name, group in sorted(groups.items()):
        if len(group) != REPS * 2:
            raise ValueError("Incomplete schedule for " + name)
        if any(row.get("infra") for row in group.values()):
            excluded.append(name)
            continue
        if len({len(row["checks"]) for row in group.values()}) != 1:
            raise ValueError("Different probes within a task")
        pairs[name] = {arm: _arm([group[i, arm] for i in range(REPS)]) for arm in ARMS}
    return pairs, {"cells": {arm: infra[arm] for arm in ARMS}, "excluded_tasks": excluded}


def _point(pairs, weights):
    """Token cost per verified pass charges all attempts. No observed success cannot prove savings."""
    # Unit weights keep both cancellation and division exact through the bootstrap percentile.
    contrasts = (p["B"]["quality"] - p["A"]["quality"] for p in pairs)
    if weights is None:
        delta = float(sum(contrasts) / len(pairs))
        weights = [1] * len(pairs)
    else:
        delta = fsum(w * float(d) for w, d in zip(weights, contrasts)) / fsum(weights)
    costs = []
    for arm in ARMS:
        tokens = fsum(w * p[arm]["tokens"] for p, w in zip(pairs, weights))
        passes = fsum(w * p[arm]["passes"] for p, w in zip(pairs, weights))
        costs.append(tokens / passes if passes else inf)
    ratio = costs[1] / costs[0] if 0 < costs[0] < inf else inf
    return delta, ratio


def _interval(sample):
    ordered = sorted(sample)
    ends = [ordered[round((len(sample) - 1) * q)] for q in (.025, .975)]
    return [x if isfinite(x) else None for x in ends]


def resample(pairs, draws=10000, seed=42):
    """Paired task bootstrap and Bayesian bootstrap with a shared Dirichlet(1,...,1) draw per contrast."""
    rng = Random(seed)
    n = len(pairs)
    delta, ratio = _point(pairs, None)
    quality, cost = [], []
    better = efficient = 0
    for _ in range(draws):
        sample = rng.choices(pairs, k=n)
        d, r = _point(sample, None)
        quality.append(d)
        cost.append(r)
        d, r = _point(pairs, [rng.expovariate(1) for _ in pairs])
        better += d > .03 + 1e-12
        efficient += d >= -.02 - 1e-12 and r <= .85 + 1e-12
    return {"delta_quality": delta, "quality_ci": _interval(quality),
            "efficiency_ratio": ratio if isfinite(ratio) else None, "efficiency_ci": _interval(cost),
            "rope_quality": better / draws, "rope_efficiency": efficient / draws}


def _secondary(pairs):
    a_only, b_only = (sum(p[x]["pass^3"] > p[y]["pass^3"] for p in pairs) for x, y in (ARMS, reversed(ARMS)))
    p_values = {"pass^3": mcnemar(a_only, b_only)}
    ratios = {}
    for key in RATIOS:
        valid = [p["B"][key] / p["A"][key] for p in pairs if min(p[a][key] for a in ARMS) > 0]
        ratios[key] = signed_ratios(valid) if valid else {"n": 0, "wilcoxon_p": None, "hl_ratio": None}
        if valid:
            p_values[key] = ratios[key]["wilcoxon_p"]
    for key in PROCESSES:
        p_values[key] = sign_flip([p["B"][key] - p["A"][key] for p in pairs])
    return {"discordant": [a_only, b_only], "mcnemar_p": p_values["pass^3"], "ratios": ratios,
            "secondary_p": p_values, "secondary_q": bh(p_values)}


def summarize(rows, **sampling):
    tasks, infra = paired(rows)
    pairs = list(tasks.values())
    counts = {"tasks": tasks, "n": len(tasks), "paired_replicates": REPS * len(tasks), "infra": infra}
    if not pairs:
        return counts
    totals = {a: {k: (sum if k in (*RATIOS, "critical", "passes") else fmean)(p[a][k] for p in pairs)
                  for k in pairs[0][a]} for a in ARMS}
    estimates = resample(pairs, **sampling)
    permutation = sign_flip([p["B"]["quality"] - p["A"]["quality"] for p in pairs])
    for pair in pairs:
        for arm in ARMS:
            pair[arm]["quality"] = float(pair[arm]["quality"])
    return {**counts, "arms": totals, **estimates, **_secondary(pairs), "permutation_p": permutation}
