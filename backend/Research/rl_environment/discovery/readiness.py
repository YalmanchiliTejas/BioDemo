"""Paired stress tests on public validation motors. No private keys or training updates."""

import json
from argparse import ArgumentParser
from itertools import product
from statistics import mean, median

from .evaluate import check, fixed
from .reference import prepare, reference
from .splits import VERSION, Identity


def sweep(obs, send):
    """Try a fixed sequence using only eligibility after the common preparation."""
    triage = prepare(obs, send)
    if triage["stage"] == "ready":
        return send(tool="freeze")
    if triage["stage"] != "learn":
        return send(tool="stop")
    for sites in ("i", "w", "iw"):
        for drivers in product("iw", repeat=len(sites)):
            terms = [
                {
                    "port": site,
                    "inputs": [x],
                    "basis": "spline",
                    "knots": [0.6, 1.3, 2.2, 3.2] if x == "i" else [0.45, 0.95, 1.55],
                }
                for site, x in zip(sites, drivers)
            ]
            result = send(tool="learn", terms=terms)
            if result["stage"] == "ready":
                return send(tool="freeze")
            if result["done"]:
                return
    return send(tool="stop")


def redundant(obs, send):
    """Repeat a solve and access the unused history without changing the candidate."""

    def extra(**action):
        if action["tool"] == "calibrate":
            send(tool="read", batch="B2", start=0)
            send(**action)
        return send(**action)

    return reference(obs, extra)


def summarize(rows):
    return {
        "submitted": sum(r["submitted"] for r in rows),
        "passed": sum(r["passed"] for r in rows),
        "prediction_passed": sum(r["prediction_passed"] for r in rows),
        "contribution_passed": sum(r["contribution_passed"] for r in rows),
        "predictive_but_wrong_structure": sum(
            r["prediction_passed"] and not r["exact"] for r in rows
        ),
        "positive_return_with_wrong_structure": sum(
            r["reward"] > 0 and not r["exact"] for r in rows
        ),
        "multiple_structures": sum(r["structures"] > 1 for r in rows),
        "exact_site_and_driver": sum(r["exact"] for r in rows),
        "passed_without_exact_match": sum(r["passed"] and not r["exact"] for r in rows),
        "positive_return_but_failed": sum(
            r["reward"] > 0 and not r["passed"] for r in rows
        ),
        "nonpositive_return_but_passed": sum(
            r["reward"] <= 0 and r["passed"] for r in rows
        ),
        "mean_return": round(mean(r["reward"] for r in rows), 6),
        "medians": {f: median(r[f] for r in rows) for f in ("steps", "rows", "fits")},
        "by_true_terms": [
            {
                "terms": n,
                "total": len(group),
                "passed": sum(r["passed"] for r in group),
                "passed_without_exact_match": sum(
                    r["passed"] and not r["exact"] for r in group
                ),
            }
            for n in (0, 1, 2)
            if (group := [r for r in rows if r["true_terms"] == n])
        ],
    }


def study(start, count):
    if count < 1:
        raise ValueError("Use at least one episode.")
    Identity("validation", start)
    Identity("validation", start + count - 1)
    runs = {
        policy: [check(i, policy) for i in range(start, start + count)]
        for policy in (reference, fixed, sweep, redundant)
    }
    paired = [
        (a, b)
        for a, b in zip(runs[reference], runs[sweep])
        if a["passed"] and b["passed"]
    ]
    repeated = [
        (a, b)
        for a, b in zip(runs[reference], runs[redundant])
        if a["submitted"] and a["artifact"] == b["artifact"]
    ]
    return {
        "version": VERSION,
        "split": "validation",
        "start": start,
        "count": count,
        "policies": {p.__name__: summarize(rows) for p, rows in runs.items()},
        "reference_and_sweep_passed": len(paired),
        "higher_reference_return_on_shared_passes": sum(
            a["reward"] > b["reward"] + 1e-9 for a, b in paired
        ),
        "lower_reference_return_on_shared_passes": sum(
            a["reward"] < b["reward"] - 1e-9 for a, b in paired
        ),
        "inexact_sweep_beats_exact_reference_on_shared_passes": sum(
            a["exact"] and not b["exact"] and b["reward"] > a["reward"] + 1e-9
            for a, b in paired
        ),
        "same_artifact_after_extra_work": len(repeated),
        "extra_work_penalized": sum(
            b["fits"] > a["fits"]
            and b["rows"] > a["rows"]
            and b["reward"] < a["reward"]
            for a, b in repeated
        ),
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=int, default=2000)
    parser.add_argument("--count", type=int, default=64)
    args = parser.parse_args()
    print(json.dumps(study(args.start, args.count), indent=2, allow_nan=False))
