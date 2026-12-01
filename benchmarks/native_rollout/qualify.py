"""Summarize paired trials for one host/workload. Qualification never changes host defaults."""

import argparse
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from statistics import median


def summarize(rows, reference, candidate, expected_trials):
    if expected_trials < 2:
        raise ValueError("two or more counterbalanced repetitions required")
    grouped = defaultdict(dict)
    for row in rows:
        if row["arm"] not in {reference, candidate}:
            continue
        key = (row["arm"], row["trial"])
        if row["phase"] not in {"build", "maintenance"} or row["phase"] in grouped[key]:
            raise ValueError("duplicate or unknown benchmark phase")
        for field in ("input", "output", "cached", "seconds"):
            if (
                type(row[field]) not in (int, float)
                or not math.isfinite(row[field])
                or row[field] < 0
            ):
                raise ValueError("invalid measured usage or duration")
        if row["cached"] > row["input"] or any(
            type(row[k]) is not bool for k in ("passed", "mutation_caught")
        ):
            raise ValueError("invalid trial outcome")
        grouped[key][row["phase"]] = row
    ratios, reasons, trials = [], set(), []
    build_trees = {p["build"]["base_tree"] for p in grouped.values() if "build" in p}
    if len(build_trees) > 1:
        reasons.add("different starting trees across repetitions")
    protocols = {r.get("protocol_sha256") for phases in grouped.values() for r in phases.values()}
    if len(protocols) > 1:
        reasons.add("different writer protocols across repetitions")
    cohorts = {
        json.dumps(r.get("cohort"), sort_keys=True) for p in grouped.values() for r in p.values()
    }
    if len(cohorts) != 1 or "null" in cohorts:
        reasons.add("missing or inconsistent benchmark cohort")
    else:
        cohort = json.loads(next(iter(cohorts)))
        cfg = cohort.get("settings", {})
        if (
            cohort.get("host") != "codex"
            or not cohort.get("workload")
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", cohort.get("image", ""))
            or len(cohort.get("contracts", [])) != 2
            or not all(re.fullmatch(r"[0-9a-f]{64}", c) for c in cohort["contracts"])
            or cfg.get("effort") != "medium"
            or any(cfg.get("model") != r["model"] for p in grouped.values() for r in p.values())
        ):
            reasons.add("unverified cohort identity")
    for trial in range(1, expected_trials + 1):
        pair = [grouped[(arm, trial)] for arm in (reference, candidate)]
        if any(set(phases) != {"build", "maintenance"} for phases in pair):
            reasons.add("missing paired build or maintenance")
            continue
        if pair[0]["build"]["base_tree"] != pair[1]["build"]["base_tree"]:
            reasons.add("different starting trees")
        if len({r["model"] for phases in pair for r in phases.values()}) != 1:
            reasons.add("model mismatch")
        if any(phases["maintenance"]["base_tree"] != phases["build"]["tree"] for phases in pair):
            reasons.add("maintenance did not begin at frozen build")
        measurements = []
        for phases in pair:
            ok = all(r["passed"] and r["mutation_caught"] for r in phases.values())
            totals = {
                field: sum(r[field] for r in phases.values())
                for field in ("seconds", "input", "output", "cached")
            }
            usage_complete = all(r.get("usage_complete") is True for r in phases.values())
            totals["usage_complete"] = usage_complete
            if not usage_complete:
                reasons.add("missing complete usage")
            acceptance = [r.get("accepted_seconds") for r in phases.values()]
            totals["accepted_seconds"] = (
                sum(acceptance)
                if all(type(n) in (float, int) and math.isfinite(n) and n > 0 for n in acceptance)
                else None
            )
            if totals["accepted_seconds"] is None:
                reasons.add("missing acceptance duration")
            totals["tokens"] = totals["input"] + totals["output"]
            totals["uncached_plus_output"] = totals["tokens"] - totals["cached"]
            if any(r["seconds"] <= 0 or r["input"] + r["output"] <= 0 for r in phases.values()):
                reasons.add("phase lacks positive duration or usage")
            measurements.append(dict(ok=ok, **totals))
        base, option = measurements
        if not base["ok"] or not option["ok"]:
            reasons.add("behavior, delivered tests, mutation or required review failed")
        if any(m["seconds"] <= 0 or m["tokens"] <= 0 for m in measurements):
            reasons.add("missing usable reference measurement")
        elif all(m["accepted_seconds"] and m["usage_complete"] for m in measurements):
            ratios.append(
                (
                    option["accepted_seconds"] / base["accepted_seconds"],
                    option["tokens"] / base["tokens"],
                )
            )
        trials.append({"trial": trial, reference: base, candidate: option})
    if any(n < 1 or n > expected_trials for _, n in grouped):
        raise ValueError("unexpected trial number")
    wall = median(x for x, _ in ratios) if len(ratios) == expected_trials else None
    tokens = median(y for _, y in ratios) if len(ratios) == expected_trials else None
    if wall is not None and wall > 1.05:
        reasons.add("paired median wall time exceeds 105% of reference")
    if tokens is not None and tokens >= 1:
        reasons.add("paired median tokens do not improve")
    return {
        "reference": reference,
        "candidate": candidate,
        "trials": trials,
        "wall_ratio": wall,
        "token_ratio": tokens,
        "functional_and_cost_screen": "HOLD" if reasons else "PASS",
        "reasons": sorted(reasons),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", type=Path)
    parser.add_argument("--trials", required=True, type=int)
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.rows.read_text().splitlines()]
    pairs = [
        ("direct-off", "native-off"),
        ("direct-off", "native-on"),
        ("direct-off", "direct-on"),
        ("native-off", "native-on"),
        ("direct-on", "native-on"),
        ("direct-off", "native-review"),
    ]
    print(json.dumps([summarize(rows, a, b, args.trials) for a, b in pairs], indent=2))
