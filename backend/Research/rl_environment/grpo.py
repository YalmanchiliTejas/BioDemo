"""Trainer-side returns. No fitting, file selection or policy-provided scores."""
from collections import Counter
from math import isfinite
from statistics import fmean, pstdev

from pydantic import Field, model_validator
from sievance_calibration.data import Contract, Identifier


class EquipmentSplit(Contract):
    """Assign canonical equipment IDs before generating any SFT examples or RL tasks."""
    train: tuple[Identifier, ...] = Field(min_length=1)
    validation: tuple[Identifier, ...] = ()
    test: tuple[Identifier, ...] = ()

    @model_validator(mode="after")
    def independent(self):
        ids = self.train + self.validation + self.test
        if len(set(ids)) != len(ids):
            raise ValueError("Keep every revision of each equipment ID in one partition.")
        return self


def gated_reward(quality, floor, *, margin, failures):
    """All hard failures tie at zero. The floor and margin are on the quality scale."""
    if not all(isfinite(x) and 0 <= x <= 1 for x in (quality, floor, margin)):
        raise ValueError("Quality, floor and margin must lie in [0,1].")
    if floor + margin >= 1:
        raise ValueError("No achievable improvement. Exclude this task before sampling.")
    if failures or quality <= floor + margin:
        return 0.
    return (quality - floor) / (1 - floor)


def normalize_group(rewards):
    """Normalize within a single task only. Never emit an update for a tied group."""
    if len(rewards) < 2 or any(not isfinite(r) or not 0 <= r <= 1 for r in rewards):
        raise ValueError("Require at least two finite rewards in [0,1].")
    mean, std = fmean(rewards), pstdev(rewards)
    reason = "all_failed" if max(rewards) == 0 else "no_signal" if std <= 1e-8 else None
    advantages = [] if reason else [(r - mean) / (std + 1e-8) for r in rewards]
    return dict(keep=reason is None, dropped=reason, mean=mean, std=std, advantages=advantages)


def summarize(groups):
    """Count the full attempted population, including groups omitted from optimization."""
    totals = {}
    for group in groups:
        key = (group["family"], group["equipment_id"], group["archetype"])
        counts = totals.setdefault(key, Counter())
        counts["attempted"] += 1
        counts[group["dropped"] or "kept"] += 1
        for item in group["rollouts"]:
            counts.update("failure/" + reason for reason in set(item["failures"]))
    return [dict(family=f, equipment_id=e, archetype=a, counts=dict(counts))
            for (f, e, a), counts in sorted(totals.items())]
