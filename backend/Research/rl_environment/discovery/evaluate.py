"""Reproducible public validation controls. No access to the private campaign key."""

import json
from argparse import ArgumentParser
from statistics import median

from .bench import _plant, digest, outcome, safe_validate
from .episodes import rollout
from .reference import reference
from .splits import PUBLIC_DRAWS


def fixed(obs, send):
    """Use a fixed current-dependent correction when the runner permits learning."""

    def hide(**action):
        transition = send(**action)
        if action["tool"] == "triage" and transition["stage"] == "learn":
            transition["result"]["residuals"] = {
                "i": {"rms": 1.0, "association": {"i": 1.0, "w": 0.0}}
            }
        return transition

    return reference(obs, hide)


def check(index, policy):
    env, steps = rollout(index, split="validation", policy=policy)
    # Runner-only diagnostic after the policy has stopped. Never used for rewards.
    scores = []
    if env.frozen:
        model = json.loads(env.frozen)
        for role in ("acceptance", "final"):
            draw = digest(["public-validation", PUBLIC_DRAWS, index, role])
            scores.append(safe_validate(env.seed, draw, model, env.data))
    gates = outcome(scores)
    return {
        "index": index,
        "steps": len(steps),
        "rows": env.metrics["rows"],
        "fits": env.metrics["fits"],
        "elapsed_s": env.metrics["elapsed_s"],
        "cpu_s": env.metrics["cpu_s"],
        "reward": sum(s["transition"]["reward"] for s in steps),
        "submitted": bool(env.frozen),
        "artifact": digest(env.frozen) if env.frozen else None,
        "true_terms": len(_plant(env.seed)[2]),
        "exact": gates["mechanism_recovered"],
        "prediction_passed": gates["prediction_passed"],
        "contribution_passed": gates["contribution_passed"],
        "structures": env.metrics["structures"],
        "passed": all(gates.values()),
    }


def compare(start, count):
    for policy in (reference, fixed):
        rows = [check(i, policy) for i in range(start, start + count)]
        yield {
            "policy": policy.__name__,
            "split": "validation",
            "start": start,
            "count": count,
            "submitted": sum(r["submitted"] for r in rows),
            "passed": sum(r["passed"] for r in rows),
            "failures": [r["index"] for r in rows if not r["passed"]],
            "medians": {
                field: median(r[field] for r in rows)
                for field in ("steps", "rows", "fits", "elapsed_s", "cpu_s", "reward")
            },
        }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--count", type=int, default=32)
    args = parser.parse_args()
    for result in compare(args.start, args.count):
        print(json.dumps(result), flush=True)
