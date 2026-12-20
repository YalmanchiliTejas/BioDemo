"""Fit and score synthetic shelf-temperature models with held-out forecasts."""

from __future__ import annotations

from math import sin, sqrt, tanh
from random import Random
from statistics import fmean, pstdev

from sievance_calibration.data import COHORT_SCHEMA, Batch, Cohort, ReplayInput, require_disjoint
from sievance_calibration.engine import VARIANTS, FrozenModel, fit, replay


SAMPLE_SECONDS = 30
SAMPLE_COUNT = 24
HORIZONS = (1, 3, 5)
COMPUTE_PENALTY_PER_POINT = 0.02 / 512
EQUIPMENT_ID = "SYNTHETIC-SHELF-1"


def synthetic_batch(seed: int, *, batch_id: str, reduced_transfer_at: int | None = None) -> Batch:
    """Generate a deterministic empty-chamber trace on a regular sampling grid."""
    if reduced_transfer_at is not None and not 1 <= reduced_transfer_at < SAMPLE_COUNT:
        raise ValueError("A transfer fault must start at a sample after the initial reading.")

    rng = Random(seed)
    fluid_phase, ambient_phase = rng.uniform(0, 6), rng.uniform(0, 6)
    fluid_level, ambient_level = rng.uniform(298, 307), rng.uniform(286, 294)
    fluid = tuple(fluid_level + 6.0 * sin(index * 0.15 + fluid_phase) for index in range(SAMPLE_COUNT))
    ambient = tuple(ambient_level + 2.0 * sin(index * 0.09 + ambient_phase) for index in range(SAMPLE_COUNT))
    shelf = [rng.uniform(283, 291)]
    state = shelf[0]
    substeps = 8
    step_minutes = SAMPLE_SECONDS / (60 * substeps)

    for index in range(1, SAMPLE_COUNT):
        transfer = 0.35 if reduced_transfer_at is not None and index >= reduced_transfer_at else 1.0
        fluid_start, fluid_end = fluid[index - 1], fluid[index]
        ambient_start, ambient_end = ambient[index - 1], ambient[index]

        def rate(value: float, fraction: float) -> float:
            fluid_delta = fluid_start + (fluid_end - fluid_start) * fraction - value
            room_delta = ambient_start + (ambient_end - ambient_start) * fraction - value
            return transfer * (0.16 * fluid_delta + 1.4 * tanh(fluid_delta / 5) ** 2) + 0.035 * room_delta

        for substep in range(substeps):
            start = substep / substeps
            middle = (substep + 0.5) / substeps
            end = (substep + 1) / substeps
            k1 = rate(state, start)
            k2 = rate(state + step_minutes * k1 / 2, middle)
            k3 = rate(state + step_minutes * k2 / 2, middle)
            k4 = rate(state + step_minutes * k3, end)
            state += step_minutes * (k1 + 2 * k2 + 2 * k3 + k4) / 6
        shelf.append(state + rng.gauss(0, 0.015))

    return Batch(
        batch_id=batch_id,
        equipment_id=EQUIPMENT_ID,
        run_kind="empty_chamber",
        elapsed_seconds=tuple(index * SAMPLE_SECONDS for index in range(SAMPLE_COUNT)),
        fluid_temperature_k=fluid,
        ambient_temperature_k=ambient,
        initial_shelf_temperature_k=shelf[0],
        shelf_temperature_k=tuple(shelf),
    )


def _cohort(role: str, seeds: list[int]) -> Cohort:
    return Cohort(
        schema_version=COHORT_SCHEMA,
        synthetic=True,
        batches=tuple(synthetic_batch(seed, batch_id=f"CAL-{role}-{index:02}")
                      for index, seed in enumerate(seeds)),
    )


def _score(artifact: FrozenModel, cohort: Cohort, normalizer_k: float) -> dict:
    forecast_grid = tuple(index * SAMPLE_SECONDS for index in range(max(HORIZONS) + 1))
    errors = {horizon: [] for horizon in HORIZONS}
    for batch in cohort.batches:
        for origin in range(len(batch.elapsed_seconds) - min(HORIZONS)):
            forecast = replay(artifact, ReplayInput(
                batch_id=batch.batch_id,
                equipment_id=batch.equipment_id,
                run_kind=batch.run_kind,
                elapsed_seconds=forecast_grid,
                fluid_temperature_k=(batch.fluid_temperature_k[origin],) * len(forecast_grid),
                ambient_temperature_k=(batch.ambient_temperature_k[origin],) * len(forecast_grid),
                initial_shelf_temperature_k=batch.shelf_temperature_k[origin],
            )).predicted_shelf_temperature_k
            for horizon in HORIZONS:
                if origin + horizon < len(batch.elapsed_seconds):
                    errors[horizon].append(forecast[horizon] - batch.shelf_temperature_k[origin + horizon])

    metrics = []
    for horizon, values in errors.items():
        rmse_k = sqrt(fmean(error ** 2 for error in values))
        metrics.append({
            "horizon_steps": horizon,
            "horizon_seconds": SAMPLE_SECONDS * horizon,
            "scored_forecasts": len(values),
            "rmse_k": rmse_k,
            "nrmse": rmse_k / normalizer_k,
        })
    nrmse = fmean(metric["nrmse"] for metric in metrics)
    parameters = artifact.model.parameters
    basis_points = {
        "physics": 0,
        "ml": len(parameters.ml.points),
        "hybrid": len(parameters.residual.points),
    }[artifact.model.selected]
    compute_penalty = COMPUTE_PENALTY_PER_POINT * basis_points
    model_reward = 1 / (1 + nrmse)
    return {
        "model_id": artifact.model_id,
        "horizons": metrics,
        "nrmse": nrmse,
        "model_reward": model_reward,
        "gp_basis_points": basis_points,
        "compute_penalty": compute_penalty,
        "selection_reward": model_reward - compute_penalty,
    }


def calibrate(seed: int) -> tuple[FrozenModel, dict]:
    """Compare candidate rewards and evaluate the preselected hybrid on fresh runs."""
    seeds = Random(f"calibration:{seed}").sample(range(2**32), 10)
    training = _cohort("training", seeds[:4])
    selection = _cohort("selection", seeds[4:7])
    held_out = _cohort("held-out", seeds[7:])
    cohorts = {"training": training, "selection": selection, "held_out": held_out}
    require_disjoint(*((role, cohort.evidence) for role, cohort in cohorts.items()))

    normalizer_k = pstdev(value for batch in training.batches for value in batch.shelf_temperature_k)
    fit_seed = Random(f"fit:{seed}").randrange(2**32)
    fitted = fit(training, selection, gp_points=48, seed=fit_seed, jackknife=False)
    candidates = {
        variant: FrozenModel.freeze(fitted.artifact.model.model_copy(update={"selected": variant}))
        for variant in VARIANTS
    }
    selection_scores = {variant: _score(candidate, selection, normalizer_k)
                        for variant, candidate in candidates.items()}
    selection_ranking = sorted(VARIANTS, key=lambda variant: selection_scores[variant]["selection_reward"],
                               reverse=True)
    final_model = candidates["hybrid"]
    return final_model, {
        "synthetic": True,
        "generator_seed": seed,
        "fit_seed": fit_seed,
        "model_id": final_model.model_id,
        "selected": final_model.model.selected,
        "deployment_rule": "fixed_hybrid_for_temporal_reward_comparisons",
        "selection_ranking": selection_ranking,
        "cohorts": {role: [batch.model_dump(mode="json") for batch in cohort.evidence]
                    for role, cohort in cohorts.items()},
        "forecast_inputs": "last_observed_fluid_and_ambient_temperatures",
        "forecast_target_policy": "all_eligible_targets_at_each_horizon",
        "normalizer": "training_shelf_temperature_population_standard_deviation",
        "normalizer_k": normalizer_k,
        "compute_penalty_per_gp_basis_point": COMPUTE_PENALTY_PER_POINT,
        "selection": selection_scores,
        "held_out": _score(final_model, held_out, normalizer_k),
        "fit_identifiability": fitted.report["identifiability"],
        "gp_warnings": fitted.report["gp_warnings"],
    }
