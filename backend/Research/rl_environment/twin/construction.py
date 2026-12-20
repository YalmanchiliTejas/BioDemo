"""Twin construction tools and trusted replay of data-only model artifacts."""

from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from math import ceil, isfinite
from time import perf_counter
from typing import Literal

import numpy as np
from pydantic import Field, FiniteFloat, model_validator
from scipy.optimize import nnls
from sievance_calibration.data import Contract, Digest, digest

from .data import INPUTS, TARGETS, EquipmentSpec, PublicTask, RawRun


VARIABLES = (*TARGETS, *INPUTS)
HORIZON_BUCKETS = (30, 90, 180, 360)
DESCRIPTIONS = ("heating core", "shell", "heater", "ambient")
Family = Literal["persistence", "physics", "ml", "hybrid"]
Physics = Literal["uncoupled", "coupled"]
Residual = Literal["linear", "nonlinear"]
ChannelMap = tuple[tuple[str, str], ...]
Pair = tuple[FiniteFloat, FiniteFloat]
FutureInputs = tuple[tuple[float, float, float], ...]


class ModelPlan(Contract):
    family: Family
    physics: Physics = "coupled"
    residual: Residual = "linear"
    channel_map: ChannelMap
    run_ids: tuple[str, ...] | None = None
    validation_run_ids: tuple[str, ...] | None = None
    max_gap_seconds: FiniteFloat = Field(default=120, gt=0, le=900)
    ridge: FiniteFloat = Field(default=0.01, gt=0, le=1000)
    interval_level: FiniteFloat = Field(default=0.9, ge=0.5, le=0.99)
    training_rate_limit: FiniteFloat | None = Field(default=None, gt=0)
    assumptions: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_mapping(self) -> "ModelPlan":
        mapping = dict(self.channel_map)
        if len(self.channel_map) != len(VARIABLES) or set(mapping) != set(VARIABLES):
            raise ValueError("Map each required variable to a historian channel exactly once.")
        if len(set(mapping.values())) != len(VARIABLES):
            raise ValueError("A historian channel can map to only one variable.")
        return self


class TwinPayload(Contract):
    schema_version: Literal["sievance.constructed_thermal_twin.v1"] = "sievance.constructed_thermal_twin.v1"
    plan: ModelPlan
    training_runs: tuple[tuple[str, Digest], ...]
    validation_runs: tuple[tuple[str, Digest], ...]
    physics_rates: tuple[tuple[FiniteFloat, ...], ...]
    equipment_rates: tuple[tuple[str, tuple[tuple[FiniteFloat, ...], ...]], ...]
    residual_weights: tuple[tuple[FiniteFloat, ...], ...]
    interval_radii_c: tuple[Pair, ...]
    initial_temperature_c: Pair
    training_ranges: tuple[Pair, ...]
    used_transitions: int
    training_possible_transitions: int
    assumptions: tuple[str, ...]
    limitations: tuple[str, ...]

    @model_validator(mode="after")
    def validate_shape(self) -> "TwinPayload":
        family = self.plan.family
        physics = self.plan.physics
        expected_rows = 2 if family in ("physics", "hybrid") else 0
        n_rates = 3 if physics == "coupled" else 2
        if len(self.physics_rates) != expected_rows:
            raise ValueError("Physics parameters do not match the selected model family.")
        for rates in (self.physics_rates, *(rates for _, rates in self.equipment_rates)):
            if len(rates) != expected_rows or any(len(row) != n_rates or any(x < 0 for x in row) for row in rates):
                raise ValueError("Physics rate matrices must contain the required non-negative coefficients.")
        uses_ml = family in ("ml", "hybrid")
        n_weights = 8 if self.plan.residual == "nonlinear" else 5
        if len(self.residual_weights) != (n_weights if uses_ml else 0) or any(
            len(row) != 2 for row in self.residual_weights
        ):
            raise ValueError("Residual coefficients do not match the selected basis.")
        if self.interval_radii_c and (
            len(self.interval_radii_c) != len(HORIZON_BUCKETS)
            or any(min(radius) < 0 for radius in self.interval_radii_c)
        ):
            raise ValueError("Prediction intervals need a non-negative radius at each horizon.")
        return self


class TwinArtifact(Contract):
    artifact_id: Digest
    payload: TwinPayload

    @model_validator(mode="after")
    def verify_fingerprint(self) -> "TwinArtifact":
        if self.artifact_id != digest(self.payload.model_dump(mode="json")):
            raise ValueError("Twin fingerprint does not match the payload.")
        return self

    @classmethod
    def freeze(cls, payload: TwinPayload) -> "TwinArtifact":
        return cls(artifact_id=digest(payload.model_dump(mode="json")), payload=payload)

    @property
    def plan(self) -> ModelPlan:
        return self.payload.plan

    @property
    def training_run_ids(self) -> tuple[str, ...]:
        return tuple(run_id for run_id, _ in self.payload.training_runs)

    @property
    def validation_run_ids(self) -> tuple[str, ...]:
        return tuple(run_id for run_id, _ in self.payload.validation_runs)


@dataclass(frozen=True)
class Prediction:
    time_s: float
    mean: tuple[float, float]
    lower: tuple[float, float]
    upper: tuple[float, float]


def ablate(artifact: TwinArtifact, component: Literal["physics", "residual"]) -> TwinArtifact:
    """Mask one fitted hybrid component for a matched evaluation."""
    if artifact.plan.family != "hybrid" or component not in ("physics", "residual"):
        raise ValueError("An ablation needs a fitted hybrid and one component to mask.")
    if component == "physics":
        replacements = {
            "plan": artifact.plan.model_copy(update={"family": "ml"}),
            "physics_rates": (),
            "equipment_rates": (),
        }
    else:
        replacements = {
            "plan": artifact.plan.model_copy(update={"family": "physics"}),
            "residual_weights": (),
        }
    replacements["limitations"] = (*artifact.payload.limitations,
                                   f"Paired ablation with {component} masked. Interval calibration is held fixed.")
    return TwinArtifact.freeze(artifact.payload.model_copy(update=replacements))


def _as_canonical(run: RawRun, channel_map: ChannelMap) -> np.ndarray:
    positions = {channel.name: (index, channel.unit) for index, channel in enumerate(run.channels)}
    mapping = dict(channel_map)
    columns = []
    for variable in VARIABLES:
        name = mapping[variable]
        if name not in positions:
            raise ValueError(f"Mapped historian channel {name!r} is missing in {run.run_id!r}.")
        index, unit = positions[name]
        factor, offset = 1.0, 0.0
        if variable == "heater":
            if unit == "%":
                factor = 0.01
            elif unit not in ("fraction", "1"):
                raise ValueError(f"Unsupported heater unit {unit!r}.")
            limits = (0, 1)
        else:
            if unit == "K":
                offset = -273.15
            elif unit not in ("°C", "C", "degC"):
                raise ValueError(f"Unsupported temperature unit {unit!r}.")
            limits = (-40, 220)
        values = np.array([row[index] for row in run.values], dtype=float) * factor + offset
        columns.append(np.where((values >= limits[0]) & (values <= limits[1]), values, np.nan))
    return np.column_stack(columns)


def _last_reading(values: np.ndarray, now: float, times: tuple[float, ...],
                  max_age: float, defaults: tuple[float, ...]) -> np.ndarray:
    last = np.array(defaults, dtype=float)
    for index, column in enumerate(values.T):
        observed = np.flatnonzero(np.isfinite(column))
        if len(observed) and now - times[observed[-1]] <= max_age:
            last[index] = column[observed[-1]]
    return last


def forecast_inputs(history: RawRun, channel_map: ChannelMap, times_s: Iterable[float]) -> FutureInputs:
    """Form a causal baseline from the most recent observed input values."""
    values = _as_canonical(history, channel_map)
    heater, ambient = _last_reading(values[:, 2:], history.time_s[-1], history.time_s, 120, (0, 22))
    return tuple((float(time), float(heater), float(ambient)) for time in times_s)


def _physics_features(state: np.ndarray, controls: np.ndarray, power: float, coupled: bool) -> np.ndarray:
    heater, ambient = controls
    first, second = state
    shared_heat = heater * power
    if coupled:
        return np.array([[ambient - first, shared_heat, second - first],
                         [ambient - second, shared_heat, first - second]])
    return np.array([[ambient - first, shared_heat], [ambient - second, shared_heat]])


def _ml_features(state: np.ndarray, controls: np.ndarray, power: float, nonlinear: bool) -> np.ndarray:
    heater, ambient = controls
    first, second = (state - ambient) / 20
    power_input = heater * power
    base = (1, first, second, power_input, (ambient - 22) / 10)
    return np.array((*base, abs(first) * first, abs(second) * second, first * power_input) if nonlinear else base)


def predict(artifact: TwinArtifact, *, history: RawRun, spec: EquipmentSpec,
            future_inputs: FutureInputs) -> tuple[Prediction, ...]:
    """Advance a frozen twin using its observed prefix and declared interval inputs."""
    if not history.time_s or history.equipment_id != spec.equipment_id:
        raise ValueError("Prediction needs an observed prefix and its matching equipment specification.")
    payload = artifact.payload
    plan = payload.plan
    origin = previous = history.time_s[-1]
    data = _as_canonical(history, plan.channel_map)
    state = _last_reading(data[:, :2], origin, history.time_s, plan.max_gap_seconds, payload.initial_temperature_c)
    physics = dict(payload.equipment_rates).get(spec.equipment_id, payload.physics_rates)
    physics_weights = np.asarray(physics)
    residual = np.asarray(payload.residual_weights)
    power = spec.rated_power_w / spec.nominal_mass_kg / 1000
    coupled, nonlinear = plan.physics == "coupled", plan.residual == "nonlinear"

    def slope(x: np.ndarray, controls: np.ndarray) -> np.ndarray:
        result = np.zeros(2)
        if physics_weights.size:
            result += np.sum(_physics_features(x, controls, power, coupled) * physics_weights, axis=1)
        if residual.size:
            result += _ml_features(x, controls, power, nonlinear) @ residual
        return result

    predictions = []
    for time_s, heater, ambient in future_inputs:
        if not all(isfinite(x) for x in (time_s, heater, ambient)) or time_s <= previous or not 0 <= heater <= 1:
            raise ValueError("Forecast schedule must use increasing timestamps and physical heater fractions.")
        dt = time_s - previous
        if dt > 3600:
            raise ValueError("Forecast schedule gaps must stay within 3600 seconds.")
        if plan.family != "persistence":
            steps = ceil(dt / 6)
            step = dt / steps
            controls = np.array((heater, ambient))
            with np.errstate(over="ignore", invalid="ignore"):
                for _ in range(steps):
                    state += step * slope(state + step * slope(state, controls) / 2, controls)
                    if not np.isfinite(state).all() or np.max(np.abs(state)) > 1e6:
                        raise ValueError("Twin produced an unstable temperature trajectory.")
        horizon = time_s - origin
        bucket = min(sum(horizon > limit for limit in HORIZON_BUCKETS), len(HORIZON_BUCKETS) - 1)
        radii = payload.interval_radii_c[bucket] if payload.interval_radii_c else (0, 0)
        predictions.append(Prediction(float(time_s), tuple(map(float, state)),
                                      tuple(map(float, state - radii)), tuple(map(float, state + radii))))
        previous = time_s
    return tuple(predictions)


def _training_arrays(runs: tuple[RawRun, ...], specs: dict[str, EquipmentSpec], plan: ModelPlan) -> tuple:
    physics, ml, slopes, ids, states = [], [], [], [], []
    for run in runs:
        spec = specs[run.equipment_id]
        power = spec.rated_power_w / spec.nominal_mass_kg / 1000
        values = _as_canonical(run, plan.channel_map)
        values_for_fit = values.copy()
        last_observed_time = np.full(2, -np.inf)
        last_observed_inputs = np.full(2, np.nan)
        for i, time in enumerate(run.time_s):
            observed = np.isfinite(values[i, 2:])
            last_observed_time[observed] = time
            last_observed_inputs[observed] = values[i, 2:][observed]
            values_for_fit[i, 2:] = np.where(time - last_observed_time <= plan.max_gap_seconds,
                                              last_observed_inputs, np.nan)
        states.extend(values)
        for i, dt in enumerate(np.diff(run.time_s)):
            start, end = values_for_fit[i], values_for_fit[i + 1, :2]
            if not np.isfinite(start).all() or not np.isfinite(end).all() or dt > plan.max_gap_seconds:
                continue
            target = (end - start[:2]) / dt
            if plan.training_rate_limit is not None and np.max(np.abs(target)) > plan.training_rate_limit:
                continue
            physics.append(_physics_features(start[:2], start[2:], power, plan.physics == "coupled"))
            ml.append(_ml_features(start[:2], start[2:], power, plan.residual == "nonlinear"))
            slopes.append(target)
            ids.append(run.equipment_id)
    return tuple(np.asarray(value) for value in (physics, ml, slopes, ids, states))


def _fit_rates(design: np.ndarray, slopes: np.ndarray, ridge: float, prior: np.ndarray) -> np.ndarray:
    regularizer = np.sqrt(ridge) * np.eye(design.shape[2])
    return np.asarray([
        nnls(np.vstack((design[:, i, :], regularizer)),
             np.concatenate((slopes[:, i], regularizer @ prior[i])))[0]
        for i in range(2)
    ])


def _visible_errors(artifact: TwinArtifact, runs: tuple[RawRun, ...],
                    specs: dict[str, EquipmentSpec], *,
                    target_mapping: ChannelMap | None = None) -> list[list[np.ndarray]]:
    errors: list[list[np.ndarray]] = [[] for _ in HORIZON_BUCKETS]
    for run in runs:
        values = _as_canonical(run, target_mapping or artifact.plan.channel_map)
        times = np.asarray(run.time_s)
        for index in range(1, len(times) - 2, 5):
            # The publicly observed prefix supplies the state and all historical forecast drivers.
            target_indices = sorted(set(min(int(np.searchsorted(times, times[index] + horizon)), len(times) - 1)
                                        for horizon in HORIZON_BUCKETS))
            history = run.prefix(index + 1)
            schedule = forecast_inputs(history, artifact.plan.channel_map, times[target_indices])
            predictions = predict(artifact, history=history, spec=specs[run.equipment_id], future_inputs=schedule)
            for j, prediction in zip(target_indices, predictions, strict=True):
                horizon = prediction.time_s - times[index]
                bucket = min(sum(horizon > limit for limit in HORIZON_BUCKETS), len(HORIZON_BUCKETS) - 1)
                errors[bucket].append(np.asarray(prediction.mean) - values[j, :2])
    return errors


def _fingerprints(runs: tuple[RawRun, ...]) -> tuple[tuple[str, str], ...]:
    return tuple((run.run_id, digest({"time_s": run.time_s, "values": run.values,
                                    "equipment_id": run.equipment_id, "channels": [c.name for c in run.channels]}))
                 for run in runs)


def _fit(plan: ModelPlan, training: tuple[RawRun, ...], validation: tuple[RawRun, ...],
         specs: dict[str, EquipmentSpec]) -> TwinArtifact:
    physics, ml, slopes, ids, states = _training_arrays(training, specs, plan)
    if not len(states) or np.any(~np.isfinite(states).any(axis=0)):
        raise ValueError("Training observations need at least one valid observation in each mapped variable.")
    has_physics = plan.family in ("physics", "hybrid")
    has_ml = plan.family in ("ml", "hybrid")
    if (has_ml or has_physics) and len(slopes) < 8:
        raise ValueError("Fitting needs at least eight complete causal transitions.")
    rates, equipment_rates, residual = (), (), ()
    if has_physics:
        global_rates = _fit_rates(physics, slopes, plan.ridge, np.zeros((2, physics.shape[2])))
        rates = tuple(map(tuple, global_rates))
        if len(set(ids)) > 1:
            equipment_rates = tuple(
                (identifier, tuple(map(tuple, _fit_rates(physics[ids == identifier], slopes[ids == identifier],
                                                         plan.ridge + 2, global_rates))))
                for identifier in sorted(set(ids)) if np.count_nonzero(ids == identifier) >= 8
            )
        slopes = slopes - np.sum(physics * global_rates, axis=2)
    if has_ml:
        weights = np.linalg.solve(ml.T @ ml + plan.ridge * np.eye(ml.shape[1]), ml.T @ slopes)
        residual = tuple(map(tuple, weights))
    payload = TwinPayload(
        plan=plan, training_runs=_fingerprints(training), validation_runs=_fingerprints(validation),
        physics_rates=rates, equipment_rates=equipment_rates, residual_weights=residual, interval_radii_c=(),
        initial_temperature_c=tuple(np.nanmedian(states[:, :2], axis=0)),
        training_ranges=tuple(zip(np.nanmin(states, axis=0), np.nanmax(states, axis=0), strict=True)),
        used_transitions=len(slopes), training_possible_transitions=sum(len(run.time_s) - 1 for run in training),
        assumptions=("Temperature rates use seconds and degC. Commands are held on each forecast interval.",
                     "Equipment power per nominal mass scales the heater term.", *plan.assumptions),
        limitations=("This low-order model represents sensible equipment heat transfer.",
                     "Regimes beyond the recorded training channel ranges require independent evaluation.",
                     "Long observation gaps use training-temperature defaults for initial state.",
                     "Historical forecasts fall back to zero heating and 22 degC ambient after 120 seconds without inputs.",
                     *plan.limitations),
    )
    provisional = TwinArtifact.freeze(payload)
    buckets = _visible_errors(provisional, validation, specs)
    all_errors = np.abs(np.asarray([value for bucket in buckets for value in bucket]))
    if not all_errors.size or np.any(~np.isfinite(all_errors).any(axis=0)):
        raise ValueError("Public validation lacks readings for uncertainty calibration.")
    radii = []
    for bucket in buckets:
        errors = np.abs(np.asarray(bucket)) if bucket else all_errors
        row = []
        for i in range(2):
            valid = np.sort(errors[np.isfinite(errors[:, i]), i])
            if not len(valid):
                valid = np.sort(all_errors[np.isfinite(all_errors[:, i]), i])
            index = min(ceil((len(valid) + 1) * plan.interval_level), len(valid)) - 1
            row.append(float(valid[index]))
        radii.append(tuple(row))
    return TwinArtifact.freeze(payload.model_copy(update={"interval_radii_c": tuple(radii)}))


class ConstructionSession:
    """Bounded construction tools with access to training and public validation runs only."""

    def __init__(self, task: PublicTask, *, max_attempts: int = 12) -> None:
        if max_attempts < 1:
            raise ValueError("Use a positive calibration attempt budget.")
        self._training = {run.run_id: run for run in task.training}
        self._validation = {run.run_id: run for run in task.validation}
        self._specs = {spec.equipment_id: spec for spec in task.specs}
        self._started = perf_counter()
        self._max_attempts = max_attempts
        self._attempt_count = 0
        self._events: list[dict] = []
        self._submissions: list[tuple[float, TwinArtifact]] = []
        self._minted: dict[str, TwinArtifact] = {}
        self._validation_results: dict[str, dict] = {}
        self._closed = False

    @property
    def events(self) -> tuple[dict, ...]:
        return tuple(deepcopy(self._events))

    @property
    def validation_results(self) -> dict[str, dict]:
        return deepcopy(self._validation_results)

    @property
    def submissions(self) -> tuple[tuple[float, TwinArtifact], ...]:
        return tuple(self._submissions)

    @property
    def artifact(self) -> TwinArtifact | None:
        return self._submissions[-1][1] if self._submissions else None

    @property
    def attempt_count(self) -> int:
        return self._attempt_count

    def _used_runs(self, cohort: str) -> tuple[str, ...]:
        available = self._training if cohort == "training" else self._validation
        ids: set[str] = set()
        for event in self._events:
            ids.update(event.get(f"{cohort}_run_ids", ()))
            if event.get("cohort") == cohort and "error" not in event:
                ids.update(event["run_ids"])
        return tuple(sorted(ids.intersection(available)))

    @property
    def used_run_ids(self) -> tuple[str, ...]:
        return self._used_runs("training")

    @property
    def used_validation_run_ids(self) -> tuple[str, ...]:
        return self._used_runs("validation")

    def _record(self, tool: str, **detail) -> None:
        if self._closed:
            raise RuntimeError("Construction has ended.")
        self._events.append({"tool": tool, "elapsed_seconds": perf_counter() - self._started, **detail})

    def close(self) -> None:
        self._closed = True

    def inspect(self) -> dict:
        self._record("inspect")
        channels = {channel.name: channel for run in self._training.values() for channel in run.channels}
        return {
            "training_run_ids": tuple(self._training),
            "validation_run_ids": tuple(self._validation),
            "equipment_specs": tuple(self._specs.values()),
            "channels": tuple(channels.values()),
        }

    @staticmethod
    def _select(source: dict[str, RawRun], ids: Iterable[str] | None) -> tuple[RawRun, ...]:
        keys = tuple(ids) if ids is not None else tuple(source)
        if not keys or len(keys) != len(set(keys)) or not set(keys) <= source.keys():
            raise ValueError("Select unique run IDs from the specified public cohort.")
        return tuple(source[key] for key in keys)

    def read(self, run_ids: Iterable[str], *, validation: bool = False) -> tuple[RawRun, ...]:
        ids = tuple(run_ids)
        self._record("read", run_ids=ids, cohort="validation" if validation else "training")
        try:
            return self._select(self._validation if validation else self._training, ids)
        except ValueError as exc:
            self._events[-1]["error"] = str(exc)
            raise

    def profile(self, run_ids: Iterable[str], channel_map: ChannelMap) -> dict:
        ids = tuple(run_ids)
        self._record("profile", run_ids=ids, cohort="training")
        try:
            runs = self._select(self._training, ids)
            self._events[-1]["training_run_ids"] = tuple(run.run_id for run in runs)
            values = np.vstack([_as_canonical(run, channel_map) for run in runs])
            gaps = np.concatenate([np.diff(run.time_s) for run in runs])
        except (KeyError, ValueError) as exc:
            self._events[-1]["error"] = str(exc)
            raise ValueError("Profile requires available training runs and four compatible channels.") from exc
        readings = {}
        for name, column in zip(VARIABLES, values.T, strict=True):
            valid = column[np.isfinite(column)]
            readings[name] = {
                "usable_readings": len(valid),
                "missing_or_invalid_readings": len(column) - len(valid),
                "observed_range": (float(valid.min()), float(valid.max())) if len(valid) else None,
            }
        return {
            "readings": readings,
            "median_sample_interval_seconds": float(np.median(gaps)) if len(gaps) else None,
            "longest_sample_interval_seconds": float(gaps.max()) if len(gaps) else None,
        }

    def fit(self, plan: ModelPlan) -> TwinArtifact:
        self._record("fit", plan=plan.model_dump(mode="json"))
        if self._attempt_count >= self._max_attempts:
            self._events[-1]["error"] = "Calibration attempt budget exhausted."
            raise ValueError(self._events[-1]["error"])
        self._attempt_count += 1
        try:
            training = self._select(self._training, plan.run_ids)
            validation = self._select(self._validation, plan.validation_run_ids)
            self._events[-1]["training_run_ids"] = tuple(run.run_id for run in training)
            self._events[-1]["validation_run_ids"] = tuple(run.run_id for run in validation)
            artifact = _fit(plan, training, validation, self._specs)
        except (ArithmeticError, ValueError, np.linalg.LinAlgError) as exc:
            self._events[-1]["error"] = str(exc)
            raise
        self._events[-1]["artifact_id"] = artifact.artifact_id
        self._minted[artifact.artifact_id] = artifact
        return artifact

    def _require_minted(self, artifact: TwinArtifact) -> TwinArtifact:
        original = self._minted.get(artifact.artifact_id)
        if original is None or original != artifact:
            raise ValueError("Use an unchanged artifact fitted in this construction session.")
        return original

    def validate(self, artifact: TwinArtifact) -> dict:
        self._record("validate", artifact_id=artifact.artifact_id)
        try:
            original = self._require_minted(artifact)
            if original.artifact_id not in self._validation_results:
                runs = tuple(self._validation.values())
                self._events[-1]["validation_run_ids"] = tuple(self._validation)
                channels = {channel.name: channel for run in runs for channel in run.channels}
                reference_mapping = infer_mapping({"channels": tuple(channels.values())})
                batches = _visible_errors(original, runs, self._specs, target_mapping=reference_mapping)
                errors = np.asarray([row for bucket in batches for row in bucket])
                score = float(np.sqrt(np.nanmean(errors ** 2)))
                self._validation_results[original.artifact_id] = {
                    "rmse_c": score,
                    "observed_predictions": int(np.count_nonzero(np.isfinite(errors))),
                    "proxy_reward": 1 / (1 + score),
                }
        except ValueError as exc:
            self._events[-1]["error"] = str(exc)
            raise
        return dict(self._validation_results[original.artifact_id])

    def submit(self, artifact: TwinArtifact) -> None:
        self._record("submit", artifact_id=artifact.artifact_id)
        event = self._events[-1]
        try:
            original = self._require_minted(artifact)
            if original.artifact_id not in self._validation_results:
                self.validate(original)
        except ValueError as exc:
            event["error"] = str(exc)
            raise
        self._submissions.append((perf_counter() - self._started, original))


def infer_mapping(task_description: dict) -> ChannelMap:
    channels = task_description["channels"]
    mapping = []
    for variable, needle in zip(VARIABLES, DESCRIPTIONS, strict=True):
        matches = [channel.name for channel in channels if needle in channel.description.lower()]
        if len(matches) != 1:
            raise ValueError(f"Historian metadata needs a unique description for {variable!r}.")
        mapping.append((variable, matches[0]))
    return tuple(mapping)


def baseline(session: ConstructionSession, name: str) -> None:
    description = session.inspect()
    mapping = infer_mapping(description)
    family = {"persistence": "persistence", "physics_only": "physics",
              "ml_only": "ml", "automated_hybrid": "hybrid"}[name]
    configurations = ({"physics": "coupled"},)
    if family == "hybrid":
        configurations = tuple({"physics": physics, "residual": residual}
                               for physics in ("uncoupled", "coupled") for residual in ("linear", "nonlinear"))
    candidates = []
    for config in configurations:
        try:
            artifact = session.fit(ModelPlan(family=family, channel_map=mapping, **config))
            candidates.append((session.validate(artifact)["rmse_c"], artifact))
        except (ArithmeticError, ValueError, np.linalg.LinAlgError):
            if len(configurations) == 1:
                raise
    if not candidates:
        raise ValueError("Conventional hybrid calibration did not produce a stable candidate.")
    session.submit(min(candidates, key=lambda item: item[0])[1])
