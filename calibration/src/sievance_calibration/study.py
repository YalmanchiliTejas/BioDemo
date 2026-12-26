"""Evaluate historical data requirements by sampling complete training batches."""
from math import isfinite

import numpy as np

from .data import Cohort, require_disjoint
from .engine import fit, validate


def learning_curve(training: Cohort, selection: Cohort, evaluation: Cohort, *, sizes: list[int],
                   repeats: int, seed: int, target_rmse_k: float | None = None,
                   practical_gain_k: float = 0.1, gp_points: int = 128) -> dict:
    if not sizes or not all(1 <= size <= len(training.batches) for size in sizes):
        raise ValueError("Training sizes must be within the number of available whole batches.")
    if not 1 <= repeats <= 20 or not 0 <= seed < 2**32:
        raise ValueError("Use 1–20 repeats and a 32-bit non-negative random seed.")
    if target_rmse_k is not None and (not isfinite(target_rmse_k) or target_rmse_k <= 0):
        raise ValueError("The study error threshold must be finite and positive.")
    require_disjoint(("training pool", training.evidence), ("selection", selection.evidence), ("evaluation", evaluation.evidence))
    if not (training.configuration == selection.configuration == evaluation.configuration
            and training.synthetic == selection.synthetic == evaluation.synthetic):
        raise ValueError("Study cohorts must share the equipment, run kind, and synthetic status.")
    training_sizes = sorted(set(sizes))
    generator = np.random.default_rng(seed)
    trials = {size: [] for size in training_sizes}
    for repeat in range(repeats):
        order = generator.permutation(len(training.batches))
        for size in training_sizes:
            subset = tuple(training.batches[int(index)] for index in order[:size])
            cohort = Cohort(schema_version=training.schema_version, synthetic=training.synthetic, batches=subset)
            result = fit(cohort, selection, practical_gain_k=practical_gain_k, gp_points=gp_points, seed=seed, jackknife=False)
            validation = validate(result.artifact, evaluation)
            score = validation["comparison"][validation["selected"]]
            trials[size].append({
                "repeat": repeat + 1, "training_batch_ids": [batch.batch_id for batch in subset],
                "training_timestamps": result.report["training_timestamps"], "selected": validation["selected"],
                "mean_batch_rmse_k": score["mean_batch_rmse_k"],
                "worst_batch_rmse_k": max(item["rmse_k"] for item in score["batches"]),
                "model_id": validation["model_id"],
            })
    points = []
    for size, results in trials.items():
        errors = [trial["mean_batch_rmse_k"] for trial in results]
        passes = sum(trial["worst_batch_rmse_k"] <= target_rmse_k for trial in results) if target_rmse_k is not None else None
        points.append({"training_batches": size, "mean_rmse_k": float(np.mean(errors)),
                       "trial_rmse_range_k": [min(errors), max(errors)], "trials_meeting_target": passes, "trials": results})
    return {
        "synthetic": training.synthetic, "seed": seed, "repeats": repeats, "target_rmse_k": target_rmse_k,
        "selection_batch_ids": [batch.batch_id for batch in selection.batches],
        "evaluation_batch_ids": [batch.batch_id for batch in evaluation.batches],
        "minimum_tested_training_batches_meeting_target_in_every_trial":
            next((point["training_batches"] for point in points if point["trials_meeting_target"] == repeats), None),
        "learning_curve": points,
    }
