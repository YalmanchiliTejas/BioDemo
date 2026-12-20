"""Offline replay and one campaign per protected evaluator key."""

import json
from hashlib import sha256
from hmac import digest as mac

from ..twin.curriculum_provenance import bind_holdout, verify_signatures
from .bench import GATES, Episode, digest, outcome, require, safe_validate
from .splits import VERSION, Identity


def replay(record):
    identity = record["identity"]
    task = Identity(identity["split"], identity["index"])
    require(
        identity == task.manifest() and task.split != "train",
        "Expected an evaluation identity and current version.",
    )
    env = Episode(
        task.index,
        split=task.split,
        max_steps=record["max_steps"],
        max_fits=record["max_fits"],
    )
    for action in record["trace"]:
        env.step(action)
    require(
        env.done and env.frozen == record["artifact"],
        "Frozen artifact differs from signed action replay.",
    )
    for k in ("steps", "rows", "fits", "limit", "structures"):
        require(
            env.metrics[k] == record["metrics"][k],
            "Resource counters disagree with replay.",
        )
    return env


def grade(batch, runner_key, key_file):
    secret = key_file.read_bytes()
    require(
        runner_key and len(runner_key) >= 32 and len(secret) >= 32,
        "Use two separate random keys of at least 32 bytes.",
    )
    verify_signatures([batch], runner_key, secret)
    records = batch["records"]
    require(batch["version"] == VERSION and records, "Invalid or empty batch.")
    require(len({r["identity"]["split"] for r in records}) == 1, "Mixed splits.")
    require(
        len({r["identity"]["index"] for r in records}) == len(records),
        "Duplicate episode.",
    )
    envs = [replay(r) for r in records]
    bind_holdout(key_file, batch)
    trials = []
    for env in envs:
        cohorts = {}
        if env.frozen:
            for role in ("acceptance", "final"):
                namespace = digest([env.identity.manifest(), role]).encode()
                draw = mac(secret, namespace, "sha256").hex()
                cohorts[role] = safe_validate(
                    env.seed, draw, json.loads(env.frozen), env.data
                )
        gates = outcome(cohorts.values())
        trials.append(
            {
                "identity": env.identity.manifest(),
                "cohorts": cohorts,
                **gates,
                "accepted": all(gates.values()),
            }
        )
    return {
        "version": VERSION,
        "submission": digest(batch),
        "commitment": sha256(secret).hexdigest(),
        "accepted": sum(t["accepted"] for t in trials),
        "gates": {key: sum(t[key] for t in trials) for key in GATES},
        "total": len(trials),
        "trials": trials,
    }
