"""Offline model fitting and inference with immutable, portable artifacts."""
from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import version
from math import isfinite
from typing import Literal

import numpy as np
from pydantic import Field, FiniteFloat, model_validator
from scipy.optimize import least_squares

from .data import Batch, BatchEvidence, Cohort, Contract, Digest, ReplayInput, RunKind, digest, require_disjoint
from .gp import GaussianRate, fit_gaussian
from .hybrid import Delta, Design, fit_delta
from .physics import DEFAULT_PHYSICS, PhysicsModel, Vector, integrate, physics_model

Variant = Literal["physics", "ml", "hybrid"]
VARIANTS: tuple[Variant, ...] = ("physics", "ml", "hybrid")


class ModelParameters(Contract):
    physics_id: str
    physics_parameters: tuple[FiniteFloat, ...]
    ml: GaussianRate
    residual: GaussianRate
    feature_min: tuple[FiniteFloat, ...]
    feature_max: tuple[FiniteFloat, ...]

    @model_validator(mode="after")
    def validated_model(self) -> "ModelParameters":
        model = physics_model(self.physics_id)
        if len(self.physics_parameters) != len(model.parameters) or any(
            not parameter.lower <= value <= parameter.upper
            for parameter, value in zip(model.parameters, self.physics_parameters)
        ):
            raise ValueError("Physics parameters do not match the registered model bounds.")
        size = len(model.features(0.0, 0.0, 0.0))
        if not all(len(vector) == size for vector in (self.feature_min, self.feature_max, self.ml.center, self.residual.center)):
            raise ValueError("Feature dimensions do not match the physics model.")
        if any(low > high for low, high in zip(self.feature_min, self.feature_max)):
            raise ValueError("Invalid training feature envelope.")
        return self


DRIVES = ("fluid_drive", "ambient_drive")
COUPLINGS = ("fluid_coupling", "ambient_coupling")


def _check_design(design):
    if design.architecture == "physics":
        return
    if design.feature not in DRIVES:
        raise ValueError(f"Choose a shelf feature from {DRIVES}.")
    if design.architecture == "serial":
        if design.target not in COUPLINGS or design.unit != "1/min":
            raise ValueError(f"Serial shelf correction needs a target in {COUPLINGS} and unit 1/min.")
    elif design.unit != "K/min":
        raise ValueError("Parallel shelf correction requires K/min.")


class DesignedParameters(Contract):
    physics_id: str
    physics_parameters: tuple[FiniteFloat, FiniteFloat]
    feature_min: tuple[FiniteFloat, FiniteFloat]
    feature_max: tuple[FiniteFloat, FiniteFloat]
    design: Design
    delta: Delta | None

    @model_validator(mode="after")
    def check(self):
        _check_design(self.design)
        if (self.design.architecture == "physics") != (self.delta is None):
            raise ValueError("The fitted correction must match the design.")
        if any(not p.lower <= x <= p.upper for p, x in
               zip(physics_model(self.physics_id).parameters, self.physics_parameters, strict=True)):
            raise ValueError("Invalid physical coefficients.")
        if any(lo > hi for lo, hi in zip(self.feature_min, self.feature_max)):
            raise ValueError("Invalid training feature envelope.")
        return self


class ModelPayload(Contract):
    schema_version: Literal["sievance.frozen_equipment_model.v1"] = "sievance.frozen_equipment_model.v1"
    equipment_id: str
    run_kind: RunKind
    synthetic: bool
    selected: Variant
    training: tuple[BatchEvidence, ...] = Field(min_length=1)
    selection: tuple[BatchEvidence, ...] = Field(min_length=1)
    parameters: ModelParameters | DesignedParameters
    engine_version: str
    scipy_version: str
    sklearn_version: str
    numpy_version: str

    @model_validator(mode="after")
    def check_selection(self):
        if isinstance(self.parameters, DesignedParameters):
            expected = "hybrid" if self.parameters.delta else "physics"
            if self.selected != expected:
                raise ValueError("Selected variant must implement the frozen design.")
        return self


class FrozenModel(Contract):
    model_id: Digest
    model: ModelPayload

    @model_validator(mode="after")
    def integrity(self) -> "FrozenModel":
        if self.model_id != digest(self.model.model_dump(mode="json")):
            raise ValueError("Frozen model fingerprint does not match its contents.")
        return self

    @classmethod
    def freeze(cls, model: ModelPayload) -> "FrozenModel":
        return cls(model_id=digest(model.model_dump(mode="json")), model=model)


class ReplayResult(Contract):
    model_id: Digest
    batch_id: str
    variant: Variant
    synthetic_model: bool
    elapsed_seconds: tuple[float, ...]
    predicted_shelf_temperature_k: tuple[float, ...]
    observations_outside_training_envelope: int


@dataclass(frozen=True)
class FitResult:
    artifact: FrozenModel
    report: dict


def _designed_rate(parameters, model, theta, variant):
    design = parameters.design
    if variant == "physics":
        return lambda y, u, a: model.rate(y, u, a, theta), lambda y, u, a: 0.0
    if variant != "hybrid" or parameters.delta is None:
        raise ValueError("This variant was not fitted for the design.")
    feature = DRIVES.index(design.feature)

    def correction(y, u, a):
        return parameters.delta.predict(model.features(y, u, a)[feature], design)

    def rate(y, u, a):
        if not 0 < y <= 2000:
            raise ValueError("Hybrid trajectory left the supported temperature range.")
        change = correction(y, u, a)
        if design.architecture == "parallel":
            return model.rate(y, u, a, theta) + change
        index = COUPLINGS.index(design.target)
        adjusted = theta.copy()
        adjusted[index] += change
        parameter = model.parameters[index]
        if not parameter.lower <= adjusted[index] <= parameter.upper:
            raise ValueError("Serial correction violates a physical coupling bound.")
        return model.rate(y, u, a, adjusted)

    return rate, correction


def _replay_values(parameters, batch: ReplayInput, variant: Variant, diagnostics=None) -> tuple[Vector, int]:
    model = physics_model(parameters.physics_id)
    theta = np.asarray(parameters.physics_parameters)
    if isinstance(parameters, DesignedParameters):
        rate, correction = _designed_rate(parameters, model, theta, variant)
    else:
        gaussian = {"ml": parameters.ml, "hybrid": parameters.residual}.get(variant)
        predict_rate = gaussian.predictor() if gaussian else None

        def rate(shelf: float, fluid: float, ambient: float) -> float:
            physical = model.rate(shelf, fluid, ambient, theta) if variant != "ml" else 0.0
            change = predict_rate(model.features(shelf, fluid, ambient)) if predict_rate else 0.0
            return physical + change

    values = integrate(batch, rate)
    if isinstance(parameters, DesignedParameters) and diagnostics is not None:
        samples = list(zip(values, batch.fluid_temperature_k, batch.ambient_temperature_k, strict=True))
        diagnostics["max_abs_delta"] = max(abs(correction(*s)) for s in samples)
        # A local perturbation diagnostic along the simulated path, not a stability proof.
        step = 1e-4
        diagnostics["max_local_slope_per_min"] = max(
            (rate(y + step, u, a) - rate(y - step, u, a)) / (2 * step) for y, u, a in samples)
        diagnostics["equilibrium_rate_k_per_min"] = rate(300., 300., 300.)
    sampled = np.array([model.features(*sample) for sample in zip(values, batch.fluid_temperature_k,
                                                                  batch.ambient_temperature_k, strict=True)])
    below = sampled < np.asarray(parameters.feature_min)
    above = sampled > np.asarray(parameters.feature_max)
    return values, int(np.count_nonzero(np.any(below | above, axis=1)))


def replay(artifact: FrozenModel, batch: ReplayInput) -> ReplayResult:
    """Replay a batch with the artifact's selected variant and its recorded initial state."""
    if (batch.equipment_id, batch.run_kind) != (artifact.model.equipment_id, artifact.model.run_kind):
        raise ValueError("Replay equipment ID and run kind must match the frozen model.")
    values, outside = _replay_values(artifact.model.parameters, batch, artifact.model.selected)
    return ReplayResult(model_id=artifact.model_id, batch_id=batch.batch_id, variant=artifact.model.selected,
                        synthetic_model=artifact.model.synthetic,
                        elapsed_seconds=batch.elapsed_seconds, predicted_shelf_temperature_k=values.tolist(),
                        observations_outside_training_envelope=outside)


def _calibrate(model: PhysicsModel, batches: tuple[Batch, ...], initial: Vector | None = None):
    traces = [(batch.replay_input(), np.asarray(batch.shelf_temperature_k)[1:]) for batch in batches]

    def residuals(theta: Vector) -> Vector:
        def rate(shelf: float, fluid: float, ambient: float) -> float:
            return model.rate(shelf, fluid, ambient, theta)

        return np.concatenate([(integrate(batch, rate)[1:] - measured) / np.sqrt(len(measured))
                               for batch, measured in traces])

    lower = [parameter.lower for parameter in model.parameters]
    upper = [parameter.upper for parameter in model.parameters]
    guess = initial if initial is not None else [parameter.initial for parameter in model.parameters]
    result = least_squares(residuals, guess, bounds=(lower, upper), x_scale="jac", diff_step=1e-4, max_nfev=80)
    if not result.success:
        raise ValueError("Bounded physics calibration did not converge.")
    return result


def _sensitivity(model: PhysicsModel, solution):
    theta = solution.x
    scaled = solution.jac * np.maximum(np.abs(theta), 0.01)
    singular = np.linalg.svd(scaled, compute_uv=False)
    rank = int(np.count_nonzero(singular > max(float(singular[0]) * 1e-5, 1e-5)))
    at_bound = [bool(flag) or any(np.isclose(value, bound, rtol=1e-5, atol=1e-6) for bound in (p.lower, p.upper))
                for p, value, flag in zip(model.parameters, theta, solution.active_mask)]
    return scaled, singular, rank, at_bound


def _diagnose(model: PhysicsModel, batches: tuple[Batch, ...], solution, *, jackknife: bool) -> dict:
    theta = solution.x
    scaled, singular, rank, at_bound = _sensitivity(model, solution)
    full_rank = rank == len(theta)
    issues = []
    if not full_rank:
        issues.append("The observed temperature differences do not independently excite all parameters. Collect independent variation in fluid and ambient temperatures.")
    if any(at_bound):
        issues.append("At least one estimate is at its bound. Treat its fitted value as weak evidence.")
    if len(batches) < 3:
        issues.append("Leave-one-batch-out uncertainty requires at least three training batches.")
    if len(batches) == 1:
        issues.append("A single training batch cannot show repeatability across runs.")
    intervals = [np.diff(batch.elapsed_seconds) for batch in batches]
    if any(np.max(steps) > 3 * np.median(steps) for steps in intervals):
        issues.append("Some training intervals are more than three times the median sample interval for their batch.")
    refits = []
    if jackknife and len(batches) >= 3 and full_rank and not any(at_bound):
        for index in range(len(batches)):
            try:
                refit = _calibrate(model, batches[:index] + batches[index + 1:], theta)
            except ValueError:
                issues.append(f"The leave-one-batch-out fit failed after omitting {batches[index].batch_id}.")
                continue
            _, _, reduced_rank, reduced_bounds = _sensitivity(model, refit)
            if reduced_rank < len(theta) or any(reduced_bounds):
                issues.append(f"The leave-one-batch-out fit was weakly identified after omitting {batches[index].batch_id}.")
                continue
            refits.append(refit.x)
        if len(refits) != len(batches):
            refits = []
    spread = np.asarray(refits)
    parameter_reports = []
    for index, (parameter, fitted) in enumerate(zip(model.parameters, theta, strict=True)):
        report = {
            "name": parameter.name, "estimate_per_min": float(fitted), "bounds_per_min": [parameter.lower, parameter.upper],
            "at_bound": at_bound[index], "local_scaled_sensitivity_k": float(np.linalg.norm(scaled[:, index])) / np.sqrt(len(batches)),
            "leave_one_batch_out_range_per_min": None, "jackknife_standard_error_per_min": None,
        }
        if len(spread):
            estimates = spread[:, index]
            report["leave_one_batch_out_range_per_min"] = [float(estimates.min()), float(estimates.max())]
            report["jackknife_standard_error_per_min"] = float(
                np.sqrt((len(estimates) - 1) / len(estimates) * np.sum((estimates - estimates.mean()) ** 2)),
            )
        parameter_reports.append(report)
    return {
        "parameter_count": len(theta), "effective_rank": rank, "singular_values": singular.tolist(),
        "condition_number": float(singular[0] / singular[-1]) if full_rank else None,
        "parameters": parameter_reports, "information_gaps": issues,
    }


def _rate_samples(model: PhysicsModel, batches: tuple[Batch, ...], theta: Vector, limit: int):
    features, measured, physics = [], [], []
    available = sorted({index: len(batch.elapsed_seconds) - 1 for index, batch in enumerate(batches)}.items(),
                       key=lambda item: item[1])
    remaining = limit
    for position, (batch_index, size) in enumerate(available):
        batch = batches[batch_index]
        keep = min(size, remaining // (len(available) - position))
        remaining -= keep
        t, y, u, a = (np.asarray(values) for values in (batch.elapsed_seconds, batch.shelf_temperature_k,
                                                        batch.fluid_temperature_k, batch.ambient_temperature_k))
        selected = np.linspace(0, size - 1, keep, dtype=int)
        steps = np.diff(t) / 60
        observed = np.diff(y) / steps
        for index in selected:
            shelf, fluid, ambient = ((signal[index] + signal[index + 1]) / 2 for signal in (y, u, a))
            features.append(model.features(shelf, fluid, ambient))
            measured.append(observed[index])
            physics.append(model.rate(shelf, fluid, ambient, theta))
    if not np.isfinite(measured).all():
        raise ValueError("Measured temperature rates are not finite. Check timestamp spacing.")
    return np.array(features), np.array(measured), np.array(physics)


def _score(parameters, cohort: Cohort) -> dict:
    comparison = {}
    variants = VARIANTS
    if isinstance(parameters, DesignedParameters):
        variants = ("physics", "hybrid") if parameters.delta else ("physics",)
    for variant in variants:
        reports = []
        for batch in cohort.batches:
            diagnostics = {}
            predicted, outside = _replay_values(parameters, batch.replay_input(), variant, diagnostics)
            error = predicted[1:] - np.asarray(batch.shelf_temperature_k[1:])
            reports.append({
                **diagnostics,
                "batch_id": batch.batch_id, "scored_timestamps": len(error),
                "rmse_k": float(np.sqrt(np.mean(error ** 2))), "mae_k": float(np.mean(np.abs(error))),
                "signed_bias_k": float(error.mean()), "terminal_error_k": float(error[-1]),
                "max_absolute_error_k": float(np.max(np.abs(error))),
                "observations_outside_training_envelope": outside,
            })
        comparison[variant] = {"mean_batch_rmse_k": float(np.mean([report["rmse_k"] for report in reports])), "batches": reports}
    return comparison


def fit(training: Cohort, selection: Cohort, *, physics_id: str = DEFAULT_PHYSICS, practical_gain_k: float = 0.1,
        gp_points: int = 128, seed: int = 31, jackknife: bool = True, design: Design | None = None) -> FitResult:
    """Fit on training batches. Score the requested design or run the legacy comparison."""
    if training.configuration != selection.configuration or training.synthetic != selection.synthetic:
        raise ValueError("Training and selection must share the equipment, run kind, and synthetic status.")
    if not isfinite(practical_gain_k) or practical_gain_k < 0:
        raise ValueError("The practical gain threshold must be finite and non-negative.")
    if design is None and not max(8, len(training.batches)) <= gp_points <= 512:
        raise ValueError("Choose 8–512 GP points and allow at least one point per training batch.")
    if not 0 <= seed < 2**32:
        raise ValueError("Use a 32-bit non-negative random seed.")
    training_evidence, selection_evidence = training.evidence, selection.evidence
    require_disjoint(("training", training_evidence), ("selection", selection_evidence))
    model = physics_model(physics_id)
    if design:
        _check_design(design)
    solution = _calibrate(model, training.batches)
    identifiability = _diagnose(model, training.batches, solution, jackknife=jackknife)
    if len(selection.batches) == 1:
        identifiability["information_gaps"].append("Model selection used one batch, so improvement across runs remains unmeasured.")
    sizes = [len(batch.elapsed_seconds) - 1 for batch in training.batches]
    features, observed, prior = _rate_samples(model, training.batches, solution.x,
                                              sum(sizes) if design else gp_points)
    bounds = np.vstack([model.features(*row) for batch in training.batches for row in
                       zip(batch.shelf_temperature_k, batch.fluid_temperature_k, batch.ambient_temperature_k, strict=True)])
    base = dict(physics_id=model.id, physics_parameters=solution.x.tolist(),
                feature_min=bounds.min(axis=0).tolist(), feature_max=bounds.max(axis=0).tolist())
    if design is None:
        ml, ml_warnings = fit_gaussian(features, observed, seed=seed)
        residual, residual_warnings = fit_gaussian(features, observed - prior, seed=seed)
        parameters = ModelParameters(**base, ml=ml, residual=residual)
    else:
        delta = None
        if design.architecture != "physics":
            # The two shelf laws are linear in each physical coupling.
            multiplier = features[:, COUPLINGS.index(design.target)] if design.target else 1.
            weights = np.repeat(1 / np.sqrt(sizes), sizes)
            delta = fit_delta(design, features[:, DRIVES.index(design.feature)],
                              lambda changes: weights * (prior + multiplier * changes - observed))
        parameters = DesignedParameters(**base, design=design, delta=delta)
    comparison = _score(parameters, selection)
    scores = {variant: comparison[variant]["mean_batch_rmse_k"] for variant in comparison}
    if design is None:
        best = min(scores.values())
        selected = next(variant for variant in VARIANTS if scores[variant] <= best + practical_gain_k)
    else:
        selected = "physics" if design.architecture == "physics" else "hybrid"
    equipment_id, run_kind = training.configuration
    artifact = FrozenModel.freeze(ModelPayload(
        equipment_id=equipment_id, run_kind=run_kind, synthetic=training.synthetic, selected=selected,
        training=training_evidence, selection=selection_evidence, parameters=parameters,
        engine_version=version("sievance-calibration"), scipy_version=version("scipy"),
        sklearn_version=version("scikit-learn"), numpy_version=version("numpy"),
    ))
    report = {
        "model_id": artifact.model_id, "selected": selected, "synthetic": training.synthetic,
        "training_batches": len(training.batches), "selection_batches": len(selection.batches),
        "training_timestamps": sum(len(batch.elapsed_seconds) for batch in training.batches),
        "comparison": comparison, "identifiability": identifiability,
    }
    if "hybrid" in scores:
        report["hybrid_gain_over_physics_k"] = scores["physics"] - scores["hybrid"]
    if design is None:
        report.update(gp_training_intervals=len(observed), gp_seed=seed, practical_gain_k=practical_gain_k,
                      gp_warnings={"ml": ml_warnings, "hybrid": residual_warnings})
    else:
        report.update(design=design.model_dump(mode="json"), training_intervals=len(observed),
                      training_comparison=_score(parameters, training))
    return FitResult(artifact, report)


def validate(artifact: FrozenModel, unseen: Cohort) -> dict:
    """Score fully held-out batches without changing any part of the artifact."""
    model = artifact.model
    if unseen.configuration != (model.equipment_id, model.run_kind) or unseen.synthetic != model.synthetic:
        raise ValueError("Validation must match the model's equipment, run kind, and synthetic status.")
    require_disjoint(("training", model.training), ("selection", model.selection), ("validation", unseen.evidence))
    return {"model_id": artifact.model_id, "selected": model.selected, "synthetic": unseen.synthetic,
            "validation_batches": len(unseen.batches), "validation_evidence": [item.model_dump(mode="json") for item in unseen.evidence],
            "comparison": _score(model.parameters, unseen)}
