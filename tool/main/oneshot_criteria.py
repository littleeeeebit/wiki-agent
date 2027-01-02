"""Binary host observations for a single OneShot trial. No gate consumes these decisions."""

from improvement import digest


def leaf(passed):
    if passed is True:
        return {"value": 1}
    return {"value": 0, "reason": "failed" if passed is False else "unobserved"}


def group(ids, passed, failed, host, *, contract="", positions=False):
    """The ordered denominator plus exceptions represents every child without storing test names."""
    missing = [k for k in ids if k not in passed and k not in failed]
    failed = [k for k in ids if k in failed]
    node = leaf(False if failed or host is False else host if ids and not missing else None)
    node.update({"count": len(ids)} if positions else {"ids": list(ids)})
    if contract:
        node["contract"] = contract
    if failed:
        node["failed"] = failed
    if missing:
        node["unobserved"] = missing
    return node


def attach(item, **branches):
    required = {**(item.get("criteria") or {}).get("required", {}), **branches}
    passed = item["verdict"] == "accepted" and required and all(n["value"] for n in required.values())
    item["criteria"] = {**leaf(True if passed else False if item["verdict"] == "rejected" else None),
                        "required": required}


def observe(item, run):
    head = item.get("head")
    gate = item["verdict"] == "accepted" if item["verdict"] in ("accepted", "rejected") else None
    branches = {"gate": leaf(gate)}
    if checks := item.get("checks"):
        ids = range(checks["count"])
        red = set(checks["red"])
        passed = set(ids) - red - set(checks.get("unobserved", ()))
        branches["tests." + checks["suite"]] = group(ids, passed, red, True, contract=checks["cohort"], positions=True)
    startup = getattr(run, "startup", None)
    if head and startup and startup[0] == head:
        if startup[1]:
            branches["startup"] = {**leaf(startup[2]), "contract": startup[1]}
        elif startup[2] is False and item.get("evaluation") and gate is False:
            item["evaluation"]["evidence"] = "startup"
    smoke = getattr(run, "smoke_observation", None)
    if head and smoke and smoke[0] == head and smoke[1]:
        _, contract, ids, passed, failed = smoke[:5]
        branches["smoke"] = group(ids, set(passed), {failed} if failed else set(), not failed, contract=contract)
        for stage, rows in (smoke[5] if len(smoke) > 5 else {}).items():
            observed = {k: row for k, row in rows.items() if row is not None}
            green = {k for k, row in observed.items() if row["value"]}
            host = True if stage in passed else False if stage == failed else None
            node = group(rows, green, observed.keys() - green, host, contract=contract)
            node["bounds"] = observed
            branches["smoke." + stage] = node
    elif item.get("smoke_failure"):
        branches["smoke"] = leaf(False)
    attach(item, **branches)


def metric_contract(record):
    """Old records without a declared cohort compare only against identical observed obligations."""
    from .oneshot_measure_episodes import judged_metrics

    declared = record.get("criteria_contract")
    if not declared or "criteria_ids" not in record:
        rows = judged_metrics(record, record.get("mode"))
        declared = [sorted(((m["id"], m.get("unit"), m.get("pass")) for m in rows if m.get("id")), key=lambda r: r[0]),
                    record.get("timing_limits"), record.get("smoke_revision"), record.get("tests_head")]
    return digest([declared, record.get("criteria_ids"), record.get("mode")])[:20]


def violation_ids(record):
    """Changing private diagnostic text cannot disguise the same host violation."""
    return sorted({digest([v["kind"], v["scenario"]] if isinstance(v, dict) and v.get("kind") and v.get("scenario")
                          else v)[:20] for v in record.get("violations") or []})


def _preserves(candidate, best):
    # Trial trees may stop before measurement. Standalone measured scores always reached it.
    if best.get("criteria"):
        if "measure" not in best["criteria"]["required"]:
            return True
        if "measure" not in candidate["criteria"]["required"]:
            return False
    return set(candidate.get("violation_ids", ())) <= set(best.get("violation_ids", ()))


def promotes(candidate, best):
    if not candidate or not candidate.get("criteria_contract"):
        return False
    return not best or (candidate["criteria_contract"] == best.get("criteria_contract")
                        and candidate["head"] != best["head"]
                        and set(best["passed_metrics"]) < set(candidate["passed_metrics"])
                        and _preserves(candidate, best))


def metric_observations(record, metrics=None, *, host=None):
    """The same required rows and explicit verdicts feed the tree and repair guidance."""
    if metrics is None:
        from .oneshot_measure_episodes import judged_metrics
        metrics = judged_metrics(record, record.get("mode"))
    ids = record.get("criteria_ids", sorted({m["id"] for m in metrics if m.get("id")}))
    observed = [m for m in metrics if m.get("id") and ("value" not in m or m["value"] is not None)]
    passed = {m["id"] for m in observed if m.get("ok") is True}
    failed = {m["id"] for m in observed if m.get("ok") is False}
    return group(ids, passed, failed, host)


def measure(item, metrics, record):
    item["violation_ids"] = violation_ids(record)
    host = item["verdict"] == "accepted" if item["verdict"] != "pending" else None
    node = metric_observations(record, metrics, host=host)
    node["contract"] = metric_contract(record)
    attach(item, measure=node)
    return node


def _ranges(indices):
    spans = []
    for i in indices:
        if spans and i == spans[-1][1] + 1:
            spans[-1][1] = i
        else:
            spans.append([i, i])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in spans)


def compact(tree):
    """Large groups use the host's ordered cohort and zero-based exceptions."""
    groups = {}
    for key, source in tree["required"].items():
        node = groups[key] = dict(source)
        ids = node.get("ids", ())
        if len(ids) > 32:
            node.update(count=len(ids), cohort=digest(ids)[:16],
                        order="stage order" if key == "smoke" else "judged metric order")
            node.pop("ids")
        if "contract" in node:
            node["contract"] = node["contract"][:16]
        for reason in ("failed", "unobserved"):
            values = node.get(reason, ())
            if len(values) > 24:
                positions = {v: i for i, v in enumerate(ids)}
                node[reason] = {"positions": _ranges(positions.get(v, v) for v in values)}
    return {**tree, "required": groups}


def _evidence(item):
    contract, green = {}, set()
    for name, node in (item.get("criteria") or {}).get("required", {}).items():
        if name == "smoke" and not node.get("contract"):
            continue
        ids = range(node["count"]) if "count" in node else tuple(node.get("ids", ()))
        contract[name] = (node.get("contract"), ids)
        if node["value"]:
            green.add((name, None))
        for key in set(ids) - set(node.get("failed", ())) - set(node.get("unobserved", ())):
            green.add((name, key))
    return contract, green


def _cost(row):
    return (row.get("tokens") is None or bool(row.get("partial")), row.get("tokens") or float("inf"),
            row.get("seconds", float("inf")))


def _compatible(a, b):
    suites = {k for k in a.keys() | b.keys() if k.startswith("tests.")}
    return len(suites) <= 1 and all(a[k] == b[k] for k in (a.keys() & b.keys()) - suites)


def _align(base, row, passed):
    """Compare in the reference's ordinal space. New cases cannot buy a gain."""
    old, new = base.get("checks") or {}, row.get("checks") or {}
    if not old or not new or old["cohort"] == new["cohort"]:
        return passed, {}, ""
    name = "tests." + old["suite"]
    before, after = old.get("case_ids"), new.get("case_ids")
    positions = {key: i for i, key in enumerate(after or ())}
    mapped = {i: positions[key] for i, key in enumerate(before or ()) if key in positions}
    aligned = {(k, i) for k, i in passed if k != name or i is None}
    aligned.update((name, i) for i, j in mapped.items() if (name, j) in passed)
    if not before or not after:
        change = "changed, unmapped"
    elif len(mapped) < len(before):
        change = "missing cases"
    else:
        change = "expanded" if len(after) > len(before) else "mapped"
    return aligned, mapped, change


def _candidates(history, target):
    seen = set()
    observed, candidates = {}, []
    suites = {k: v for k, v in target.items() if k.startswith("tests.")}
    for row in history:
        if (row.get("verdict") not in ("accepted", "rejected") or not row.get("criteria")
                or not row.get("head") or row.get("smoke_replay") or row.get("pinned_tests")
                or row.get("head") in seen):
            continue
        seen.add(row["head"])
        contract, passed = _evidence(row)
        if not _compatible(contract, suites):
            continue
        # Keep the last observed comparison across turns that never reached that gate.
        # A changed comparison starts a baseline, even if earlier rows lacked that gate.
        if not _compatible(observed, contract):
            candidates.clear()
        observed.update((k, v) for k, v in contract.items() if k in ("startup", "smoke", "measure"))
        candidates.append((row, contract, passed))
    if _compatible(observed, target):
        yield from candidates


def reference(history, target):
    """Keep one actual candidate. A gain never compensates for an unrelated loss."""
    winner, protected, obligations = None, set(), {}
    for row, contract, passed in _candidates(history, target):
        if not _compatible(contract, obligations) or winner and not _preserves(row, winner):
            continue
        aligned, _, change = _align(winner or {}, row, passed)
        if change == "missing cases":
            continue
        if change == "changed, unmapped":
            # A full host success can start a fresh baseline, never prove an old case recovered.
            if not row["criteria"]["value"] or any(not k.startswith("tests.") for k, _ in protected - aligned):
                continue
        elif winner and not protected < aligned:
            expansion = change == "expanded" and ("tests." + row["checks"]["suite"], None) in passed
            cheaper = contract == obligations and _cost(row) < _cost(winner)
            if protected != aligned or not (expansion or cheaper):
                continue
        winner, protected, obligations = row, passed, contract
    return winner, protected


def progress(prior, item):
    contract, green = _evidence(item)
    if not item.get("head") or not green or any(old.get("head") == item["head"] for old in prior):
        return False
    if not prior:
        # Preserve the first actual gate pass through its measurement, never grant a fresh baseline on review refusal.
        return ("gate", None) in green and ("review" not in contract or item["verdict"] == "accepted")
    winner, protected = reference(prior, contract)
    if not winner or not _preserves(item, winner) or not _compatible(_evidence(winner)[0], contract):
        return False
    green, _, change = _align(winner, item, green)
    if change in ("missing cases", "changed, unmapped") or not protected < green:
        return False
    return any(name in winner["criteria"]["required"] for name, _ in green - protected)


def best(history):
    if not history:
        return None
    row, proven = reference(history, _evidence(history[-1])[0])
    return row if proven else None


def observed_loss(base, row):
    """Only an explicitly failed child can contradict a proven test or metric."""
    before, protected = _evidence(base)
    after, _ = _evidence(row)
    if not _compatible(before, after):
        return False
    failed = {(name, key) for name, node in (row.get("criteria") or {}).get("required", {}).items()
              for key in node.get("failed", ())}
    aligned, _, _ = _align(base, row, failed)
    return bool(protected & aligned)


def _remedy(group, ids):
    if len(ids) > 16:
        by_group = {}
        for name, key in group:
            if (name, key) in ids:
                by_group.setdefault(name, []).append(key)
        return {name: {"positions": _ranges(i for i in keys if i is not None), "parent": int(None in keys)}
                if name.startswith("tests.") else [name if i is None else i for i in keys]
                for name, keys in by_group.items()}
    return [f"{name}.{key}" if key is not None else name for name, key in group if (name, key) in ids]


def guidance(history, latest, examples):
    contract, current = _evidence(latest)
    winner, protected = reference(history, contract)
    if not winner or not protected:
        return {}
    obligations, _ = _evidence(winner)
    current, mapped, change = _align(winner, latest, current)
    ordered = [(name, key) for name, (_, ids) in obligations.items() for key in (*ids, None)]
    missing = set()
    for name, key in protected - current:
        node = latest["criteria"]["required"].get(name, {})
        actual = mapped.get(key) if change and name.startswith("tests.") and key is not None else key
        if (not node or (key is not None and actual is None) or
                (node.get("reason") == "unobserved" and key is None) or actual in node.get("unobserved", ())):
            missing.add((name, key))
    info = {"head": winner["head"][:12], "preserve": _remedy(ordered, protected),
            "lost": _remedy(ordered, protected - current - missing), "unobserved": _remedy(ordered, missing)}
    if change:
        info["roster"] = change + ". Reference positions use this head. Current failures use current positions."
    donors = []
    for row, shape, green in _candidates(examples, contract):
        if shape.keys() != obligations.keys() or not _compatible(shape, obligations):
            continue
        if shape != obligations:
            green, positions, roster = _align(winner, row, green)
            if roster not in ("mapped", "expanded"):
                continue
            skipped = set(row["checks"].get("unobserved", ()))
            if skipped - {positions[i] for i in winner["checks"].get("unobserved", ())}:
                continue
        if not green - protected or not protected - green:
            continue
        if any(green <= old for _, old in donors):
            continue
        donors = [(r, old) for r, old in donors if not old < green]
        donors.append((row, green))
    for key in ordered:
        if key in protected:
            continue
        for row, green in donors:
            if key in green:
                info["example"] = {"head": row["head"][:12], "target": _remedy([key], {key})[0],
                                   "gains": _remedy(ordered, green - protected),
                                   "conflicts": _remedy(ordered, protected - green)}
                return info
    return info
