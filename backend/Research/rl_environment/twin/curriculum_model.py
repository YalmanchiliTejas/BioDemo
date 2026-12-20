"""Construction of reduced-order water circuit twins from public historian runs."""

from dataclasses import asdict
from math import ceil, exp, isfinite
from time import perf_counter, process_time
from typing import Literal

import numpy as np
from pydantic import FiniteFloat, model_validator
from scipy.optimize import nnls
from sievance_calibration.data import Contract, Digest, digest

from .curriculum_fidelity import planned_schedule
from .curriculum_types import Device, Prediction, Task
from .data import RawRun


TARGETS = ('tank_l', 'inlet_lpm', 'outlet_lpm', 'temperature_c', 'power_w')
INPUTS = ('inlet_duty', 'outlet_duty', 'heat_duty', 'ambient_c')
RATINGS = ('capacity_l', 'inlet_lpm', 'outlet_lpm', 'heater_w', 'pump_w')
RELATIONSHIPS = ('inlet_lpm', 'outlet_lpm', 'temperature_c', 'power_w')
HORIZONS = (30, 90, 150)
POWER_RESPONSE_S = 5.0
UNITS = ('L', 'L/min', 'L/min', 'degC', 'W')
Family = Literal['persistence', 'physics', 'ml', 'hybrid']
Component = Literal['physics', 'residual']


class Payload(Contract):
    schema_version: Literal['sievance.water_circuit_twin.v1', 'sievance.water_circuit_twin.v2'] = 'sievance.water_circuit_twin.v2'
    family: Family
    schema_inputs: tuple[str, ...] = INPUTS
    targets: tuple[str, ...] = TARGETS
    units: tuple[str, ...] = UNITS
    training_runs: tuple[tuple[str, Digest], ...]
    validation_runs: tuple[tuple[str, Digest], ...]
    physics: tuple[tuple[FiniteFloat, ...], ...]
    equipment_physics: tuple[tuple[str, tuple[tuple[FiniteFloat, ...], ...]], ...]
    correction: tuple[tuple[FiniteFloat, ...], ...]
    residuals: tuple[str, ...]
    initial: tuple[FiniteFloat, ...]
    scales: tuple[FiniteFloat, ...]
    radii: tuple[tuple[FiniteFloat, ...], ...]
    ridge: FiniteFloat
    masked: Component | None = None

    @model_validator(mode='after')
    def validate_shape(self):
        if self.schema_inputs != INPUTS or self.targets != TARGETS or self.units != UNITS:
            raise ValueError('Water circuit artifact has an incompatible variable schema.')
        for matrix in (self.physics, *(row for _, row in self.equipment_physics)):
            if tuple(map(len, matrix)) != (1, 1, 3, 3) or any(value < 0 for row in matrix for value in row):
                raise ValueError('Invalid physics parameters.')
        if len(self.correction) != 5 or any(len(row) != 12 for row in self.correction):
            raise ValueError('Invalid correction matrix.')
        if len(self.initial) != 5 or len(self.scales) != 5 or min(self.scales) <= 0:
            raise ValueError('Invalid target scale or initial state.')
        if len(self.radii) != len(HORIZONS) or any(len(row) != 5 or min(row) < 0 for row in self.radii):
            raise ValueError('Invalid prediction interval radii.')
        if not set(self.residuals) <= set(RELATIONSHIPS) or len(set(self.residuals)) != len(self.residuals):
            raise ValueError('Invalid residual relationships.')
        ids = [identifier for identifier, _ in (*self.training_runs, *self.validation_runs)]
        if len(ids) != len(set(ids)) or not self.training_runs or not self.validation_runs:
            raise ValueError('Training and validation lineage must be nonempty and disjoint.')
        return self


class TwinArtifact(Contract):
    artifact_id: Digest
    payload: Payload

    @model_validator(mode='after')
    def verify_fingerprint(self):
        if self.artifact_id != digest(self.payload.model_dump(mode='json')):
            raise ValueError('Twin fingerprint does not match its contents.')
        return self

    @classmethod
    def freeze(cls, payload):
        return cls(artifact_id=digest(payload.model_dump(mode='json')), payload=payload)

    @property
    def schema_inputs(self):
        return self.payload.schema_inputs

    @property
    def training_run_ids(self):
        return tuple(run_id for run_id, _ in self.payload.training_runs)

    @property
    def validation_run_ids(self):
        return tuple(run_id for run_id, _ in self.payload.validation_runs)


def _ratings(device: Device) -> np.ndarray:
    ratings = dict(device.ratings)
    values = np.asarray([ratings.get(key, np.nan) for key in RATINGS], dtype=float)
    if not np.isfinite(values).all() or min(values) <= 0:
        raise ValueError('Device has missing or invalid water circuit ratings.')
    return values


def _observations(run: RawRun) -> np.ndarray:
    names = tuple(channel.name for channel in run.channels)
    try:
        order = [names.index(name) for name in (*TARGETS, *INPUTS)]
    except ValueError as exc:
        raise ValueError('Map historian columns to the declared circuit variables before fitting.') from exc
    accepted = (*UNITS, 'fraction', 'fraction', 'fraction', 'degC')
    if tuple(run.channels[index].unit for index in order) != accepted:
        raise ValueError('Historian units do not match the water circuit schema.')
    return np.asarray(run.values, dtype=float)[:, order]


def _filled(values: np.ndarray, initial: np.ndarray) -> np.ndarray:
    filled = values.copy()
    previous = initial
    for row in filled:
        missing = ~np.isfinite(row)
        row[missing] = previous[missing]
        previous = row
    return filled


def last_inputs(history: RawRun) -> tuple[float, ...]:
    return tuple(_filled(_observations(history)[:, 5:], np.array([0., 0., 0., 20.]))[-1])


def _physical_terms(state, controls, ratings):
    tank, inlet, outlet, temperature = state[:4]
    inlet_duty, outlet_duty, heat_duty, ambient = controls
    capacity, inlet_rate, outlet_rate, heater, pump = ratings
    fraction = min(1.5, max(0., tank / capacity))
    water = max(2.0, tank)
    mix = ambient - temperature
    flow_power = pump * (inlet_duty ** 2 + outlet_duty ** 2) / 2
    return (
        (inlet_rate * inlet_duty - inlet,),
        (outlet_rate * outlet_duty * (0.65 + 0.65 * fraction) - outlet,),
        (heater * heat_duty / (4184 * water), max(0., inlet) * mix / (60 * water), mix / 1000),
        (heater * heat_duty, flow_power, 1.),
    )


def _learned_terms(state, controls, ratings):
    level, inlet, outlet, temperature = state[:4]
    capacity, inlet_rate, outlet_rate, _, _ = ratings
    inlet_duty, outlet_duty, heat, ambient = controls
    fill, inlet_flow, outlet_flow = level / capacity, inlet / inlet_rate, outlet / outlet_rate
    delta = (temperature - ambient) / 10
    return np.array([1., fill, inlet_flow, outlet_flow, delta, inlet_duty, outlet_duty, heat,
                     inlet_duty * fill, outlet_duty * fill, heat * delta, inlet_flow ** 2 + outlet_flow ** 2])


def _output_scales(ratings):
    capacity, inlet, outlet, heater, _ = ratings
    return np.asarray([capacity, inlet, outlet, 1., heater])


def _slopes(state, controls, ratings, payload, coefficients, correction):
    family = payload.family
    base = np.zeros(5)
    if family in ('physics', 'hybrid') and payload.masked != 'physics':
        base[0] = (state[1] - state[2]) / 60
        terms = _physical_terms(state, controls, ratings)
        base[1:] = [float(np.dot(row, term)) for row, term in zip(coefficients, terms, strict=True)]
    if family in ('ml', 'hybrid') and payload.masked != 'residual':
        base += (correction @ _learned_terms(state, controls, ratings)) * _output_scales(ratings)
    if family == 'persistence' or (family == 'hybrid' and payload.masked == 'physics' and 'power_w' not in payload.residuals):
        base[4] = state[4]
    return base


def _forecast(payload, state, time_s, ratings, equipment, future):
    coefficients = dict(payload.equipment_physics).get(equipment, payload.physics)
    correction = np.asarray(payload.correction)
    origin = time_s
    predictions = []
    for end, controls in future:
        if not isfinite(end) or end <= time_s or len(controls) != len(INPUTS) or not all(map(isfinite, controls)):
            raise ValueError('Forecast timestamps and planned controls must be finite and ordered.')
        if payload.family != 'persistence':
            total = end - time_s
            steps = max(1, ceil(total / 3))
            interval = total / steps
            for _ in range(steps):
                first = _slopes(state, controls, ratings, payload, coefficients, correction)
                middle = state.copy()
                middle[:4] += first[:4] * (interval / 2)
                next_slopes = _slopes(middle, controls, ratings, payload, coefficients, correction)
                state[:4] += next_slopes[:4] * interval
                if payload.schema_version.endswith('.v1'):
                    state[4] = next_slopes[4]
                else:
                    state[4] += (next_slopes[4] - state[4]) * (1 - exp(-interval / POWER_RESPONSE_S))
                if not np.isfinite(state).all() or np.max(np.abs(state)) > 1e8:
                    raise ValueError('Twin produced an unstable water circuit trajectory.')
        age = end - origin
        bucket = min(len(HORIZONS) - 1, sum(age > horizon for horizon in HORIZONS))
        radius = np.asarray(payload.radii[bucket])
        predictions.append(Prediction(end, tuple(state), tuple(state - radius), tuple(state + radius)))
        time_s = end
    return tuple(predictions)


def predict(artifact: TwinArtifact, history: RawRun, device: Device, future) -> tuple[Prediction, ...]:
    """Forecast using an observed prefix and explicit controls for each future interval."""
    if history.equipment_id != device.equipment_id:
        raise ValueError('Observation and rating equipment identifiers differ.')
    payload = artifact.payload
    state = _filled(_observations(history)[:, :5], np.asarray(payload.initial))[-1]
    return _forecast(payload, state, history.time_s[-1], _ratings(device), device.equipment_id, future)


def _fit_coefficients(x, y, prior, ridge):
    valid = np.isfinite(y) & np.isfinite(x).all(axis=1)
    x, y = x[valid], y[valid]
    if len(y) < 4:
        return tuple(prior)
    scale = np.maximum(np.sqrt(np.mean(x ** 2, axis=0)), 1e-6)
    reg = np.sqrt(ridge * len(y))
    normalized = x / scale
    coefficients, _ = nnls(np.vstack((normalized, np.eye(x.shape[1]) * reg)),
                           np.concatenate((y, np.asarray(prior) * scale * reg)))
    return tuple(coefficients / scale)


def _fit_regression(x, y, ridge):
    valid = np.isfinite(y) & np.isfinite(x).all(axis=1)
    if np.count_nonzero(valid) < x.shape[1]:
        return np.zeros(x.shape[1])
    x, y = x[valid], y[valid]
    reg = np.sqrt(ridge * len(y))
    return np.linalg.lstsq(np.vstack((x, np.eye(x.shape[1]) * reg)),
                           np.concatenate((y, np.zeros(x.shape[1]))), rcond=None)[0]


def _features(runs, devices, initial, plans):
    physical = [[] for _ in RELATIONSHIPS]
    learned, labels, equipment, output_scales = [], [], [], []
    for run in runs:
        observed = _observations(run)
        observations = _filled(observed, np.r_[initial, [0., 0., 0., 20.]])
        rating = _ratings(devices[run.equipment_id])
        for index, (start, end) in enumerate(zip(run.time_s, run.time_s[1:])):
            elapsed = end - start
            if elapsed > 60:
                continue
            state = (observations[index, :5] + observations[index + 1, :5]) / 2
            inputs = plans.get(run.run_id, observations[:, 5:])[index]
            source = (observed[index + 1, :5] - observed[index, :5]) / elapsed
            decay = exp(-elapsed / POWER_RESPONSE_S)
            source[4] = (observed[index + 1, 4] - decay * observed[index, 4]) / (1 - decay)
            # Bound training derivative outliers without altering validation/evaluation target coverage.
            slope_limit = np.array([1.5, 3., 3., 1., np.inf])
            source[np.abs(source) > slope_limit] = np.nan
            for rows, term in zip(physical, _physical_terms(state, inputs, rating), strict=True):
                rows.append(term)
            learned.append(_learned_terms(state, inputs, rating))
            labels.append(source)
            equipment.append(run.equipment_id)
            output_scales.append(_output_scales(rating))
    if len(labels) < 4:
        raise ValueError('Insufficient nearby historian observations to fit relationships.')
    return tuple(map(np.asarray, physical)), np.asarray(learned), np.asarray(labels), np.asarray(equipment), np.asarray(output_scales)


def _validation_errors(payload, task):
    errors = [[] for _ in HORIZONS]
    devices = {device.equipment_id: device for device in task.devices}
    plans = dict(task.plans) if payload.schema_version.endswith('.v2') else {}
    for run in task.validation:
        observed = _observations(run)
        filled = _filled(observed, np.r_[payload.initial, [0., 0., 0., 20.]])
        times = np.asarray(run.time_s)
        known = [np.flatnonzero(np.isfinite(observed[:, column])) for column in range(len(TARGETS))]
        ratings = _ratings(devices[run.equipment_id])
        previous = float('-inf')
        for index in range(2, len(times) - 1):
            if times[index] - previous < 45:
                continue
            requested = tuple(times[index] + horizon for horizon in HORIZONS if times[index] + horizon <= times[-1])
            if not requested:
                continue
            previous = times[index]
            future = (planned_schedule(run.time_s, plans[run.run_id], times[index], requested)
                      if run.run_id in plans else tuple((float(time), tuple(filled[index, 5:])) for time in requested))
            rows = _forecast(payload, filled[index, :5].copy(), times[index], ratings, run.equipment_id, future)
            predictions = tuple(row for row in rows if row.time_s in requested)
            for horizon, prediction in enumerate(predictions):
                target = np.full(len(TARGETS), np.nan)
                for column, indices in enumerate(known):
                    right = int(np.searchsorted(times[indices], prediction.time_s))
                    if right < len(indices) and times[indices[right]] == prediction.time_s:
                        target[column] = observed[indices[right], column]
                    elif 0 < right < len(indices):
                        left, following = indices[right - 1:right + 1]
                        if times[following] - times[left] <= 30:
                            target[column] = np.interp(prediction.time_s, times[[left, following]], observed[[left, following], column])
                errors[horizon].append(np.asarray(prediction.mean) - target)
    if any(not rows or not np.isfinite(rows).any(axis=0).all() for rows in errors):
        raise ValueError('Public validation needs observations or bounded interpolation for each target and horizon.')
    return tuple(np.asarray(rows) for rows in errors)


def _fingerprints(runs):
    return tuple((run.run_id, digest(asdict(run))) for run in runs)


def fit(task: Task, family: Family, *, residuals: tuple[str, ...] | None = None,
        run_ids: tuple[str, ...] | None = None, ridge: float = 0.025) -> TwinArtifact:
    """Estimate coupled physical rates and selected corrections on public histories."""
    if family not in ('persistence', 'physics', 'ml', 'hybrid') or not isfinite(ridge) or ridge <= 0:
        raise ValueError('Select a recognized family and a positive regularization strength.')
    if family != 'hybrid' and residuals is not None:
        raise ValueError('Configurable residual relationships apply to the hybrid family.')
    if (tuple(variable.name for variable in task.schema.targets) != TARGETS
            or tuple(variable.unit for variable in task.schema.targets) != UNITS or task.schema.inputs != INPUTS):
        raise ValueError('The water circuit model requires its declared observable units.')
    choices = (() if family != 'hybrid' else (RELATIONSHIPS if residuals is None else tuple(residuals)))
    available = {run.run_id: run for run in task.training}
    selected = tuple(available) if run_ids is None else tuple(run_ids)
    if not selected or len(set(selected)) != len(selected) or not set(selected) <= set(available):
        raise ValueError('Select unique training runs from the public task.')
    runs = tuple(available[name] for name in selected)
    if set(selected).intersection(run.run_id for run in task.validation):
        raise ValueError('Validation lineage overlaps fitting lineage.')
    devices = {device.equipment_id: device for device in task.devices}
    defaults = np.nanmedian(np.concatenate([_observations(run)[:, :5] for run in runs]), axis=0)
    if not np.isfinite(defaults).all():
        raise ValueError('Every output needs at least one usable training observation.')
    physics = ((0.1,), (0.1,), (1.0, 1.0, 0.2), (1.0, 1.0, 12.0))
    local = []
    correction = np.zeros((5, 12))
    if family != 'persistence':
        physical, learned, labels, equipment, output_scales = _features(runs, devices, defaults, dict(task.plans))
        if family in ('physics', 'hybrid'):
            physics = tuple(_fit_coefficients(x, labels[:, i + 1], prior, ridge)
                            for i, (x, prior) in enumerate(zip(physical, physics, strict=True)))
            for device_id in sorted(set(equipment)):
                group = equipment == device_id
                fitted = tuple(_fit_coefficients(x[group], labels[group, i + 1], prior, ridge * 4)
                               for i, (x, prior) in enumerate(zip(physical, physics, strict=True)))
                local.append((device_id, fitted))
        if family == 'ml':
            correction = np.asarray([_fit_regression(learned, labels[:, i] / output_scales[:, i], ridge) for i in range(5)])
        if family == 'hybrid':
            departures = np.column_stack([
                labels[:, i + 1] - x @ np.asarray(physics[i]) for i, x in enumerate(physical)
            ])
            for index, relation in enumerate(RELATIONSHIPS):
                if relation in choices:
                    correction[index + 1] = _fit_regression(learned, departures[:, index] / output_scales[:, index + 1], ridge)
    payload = Payload(family=family, training_runs=_fingerprints(runs), validation_runs=_fingerprints(task.validation),
                      physics=physics, equipment_physics=tuple(local), correction=correction.tolist(), residuals=choices,
                      initial=defaults.tolist(), scales=tuple(v.scale for v in task.schema.targets),
                      radii=((0.,) * 5,) * len(HORIZONS), ridge=ridge)
    observed_errors = _validation_errors(payload, task)
    radii = np.asarray([np.nanquantile(np.abs(errors), .9, axis=0) for errors in observed_errors])
    if not np.isfinite(radii).all():
        raise ValueError('Every output needs public observations for interval calibration.')
    return TwinArtifact.freeze(payload.model_copy(update={'radii': tuple(map(tuple, radii.tolist()))}))


def validation_errors(artifact: TwinArtifact, task: Task) -> tuple[tuple[np.ndarray, ...], dict[str, float]]:
    errors = _validation_errors(artifact.payload, task)
    aggregate = np.mean([np.sqrt(np.nanmean(rows ** 2, axis=0)) for rows in errors], axis=0)
    return errors, dict(zip(TARGETS, (aggregate / np.asarray(artifact.payload.scales)).tolist(), strict=True))


def mask(artifact: TwinArtifact, component: Component) -> TwinArtifact:
    """Remove one contribution at inference while preserving learned values."""
    if artifact.payload.family != 'hybrid' or component not in ('physics', 'residual'):
        raise ValueError('Component masking requires a hybrid artifact and a named component.')
    return TwinArtifact.freeze(artifact.payload.model_copy(update={'masked': component}))


def retrain(task: Task, artifact: TwinArtifact, component: Component) -> TwinArtifact:
    """Refit the remaining model family using the same allowable histories and regularizer."""
    if artifact.payload.family != 'hybrid' or component not in ('physics', 'residual'):
        raise ValueError('Component refitting requires a hybrid artifact and a named component.')
    family = 'ml' if component == 'physics' else 'physics'
    return fit(task, family, run_ids=artifact.training_run_ids, ridge=artifact.payload.ridge)


class ConstructionSession:
    """Construction tools expose public runs, candidate scores, and operation records."""

    def __init__(self, task: Task):
        self.task = task
        self._started, self._cpu_started = perf_counter(), process_time()
        self._candidates = {}
        self._consumed_runs = set()
        self._events = []
        self._submitted = []

    def inspect(self) -> dict:
        self._events.append({'tool': 'inspect'})
        return {
            'schema': self.task.schema,
            'devices': self.task.devices,
            'training_run_ids': tuple(run.run_id for run in self.task.training),
            'validation_run_ids': tuple(run.run_id for run in self.task.validation),
            'available_residuals': RELATIONSHIPS,
        }

    def read(self, run_id: str) -> RawRun:
        for run in (*self.task.training, *self.task.validation):
            if run.run_id == run_id:
                self._consumed_runs.add(run_id)
                self._events.append({'tool': 'read', 'run_id': run_id})
                return run
        raise ValueError('Historian run is outside the public task.')

    def profile(self, run_id: str) -> dict:
        run = self.read(run_id)
        self._events[-1]['tool'] = 'profile'
        observations = _observations(run)
        return {
            'rows': len(run.time_s),
            'elapsed_seconds': run.time_s[-1],
            'available_rows': dict(zip((*TARGETS, *INPUTS), np.count_nonzero(np.isfinite(observations), axis=0).tolist(), strict=True)),
            'max_sample_gap_s': max(np.diff(run.time_s), default=0.),
        }

    def plan(self, run_id: str) -> dict:
        run = self.read(run_id)
        self._events[-1]['tool'] = 'plan'
        plan = dict(self.task.plans).get(run_id)
        if plan is None:
            raise ValueError('No declared command plan is available for this run.')
        return {'time_s': run.time_s, 'inputs': self.task.schema.inputs, 'values': plan}

    def fit(self, family: Family, *, residuals=None, run_ids=None, ridge=.025) -> TwinArtifact:
        selected = tuple(run.run_id for run in self.task.training) if run_ids is None else tuple(run_ids)
        entry = {'tool': 'fit', 'family': family, 'residuals': residuals, 'run_ids': selected}
        self._events.append(entry)
        self._consumed_runs.update(run.run_id for run in self.task.training if run.run_id in selected)
        self._consumed_runs.update(run.run_id for run in self.task.validation)
        try:
            artifact = fit(self.task, family, residuals=residuals, run_ids=selected, ridge=ridge)
        except ValueError as exc:
            entry['error'] = str(exc)
            raise
        entry['artifact_id'] = artifact.artifact_id
        self._candidates[artifact.artifact_id] = artifact
        return artifact

    def validate(self, artifact: TwinArtifact) -> dict[str, float]:
        if self._candidates.get(artifact.artifact_id) != artifact:
            raise ValueError('Only a fitted public candidate can be validated.')
        errors, scores = validation_errors(artifact, self.task)
        self._events.append({'tool': 'validate', 'artifact_id': artifact.artifact_id,
                             'expected_origins': tuple(len(rows) for rows in errors),
                             'scored_targets_by_horizon': tuple(np.isfinite(rows).sum(axis=0).tolist() for rows in errors)})
        return scores

    def submit(self, artifact: TwinArtifact) -> TwinArtifact:
        if self._candidates.get(artifact.artifact_id) != artifact:
            raise ValueError('Only an unchanged fitted public candidate can be submitted.')
        self._events.append({'tool': 'submit', 'artifact_id': artifact.artifact_id})
        self._submitted.append(artifact.artifact_id)
        return artifact

    def trace(self) -> dict:
        used = tuple(run for run in (*self.task.training, *self.task.validation) if run.run_id in self._consumed_runs)
        return {
            'elapsed_seconds': perf_counter() - self._started,
            'process_cpu_seconds': process_time() - self._cpu_started,
            'human_interventions': 0,
            'tool_calls': len(self._events),
            'calibration_attempts': sum(event['tool'] == 'fit' for event in self._events),
            'fitting_runs_accessed': len(self._consumed_runs & {run.run_id for run in self.task.training}),
            'validation_runs_accessed': len(self._consumed_runs & {run.run_id for run in self.task.validation}),
            'historian_rows_accessed': sum(len(run.time_s) for run in used),
            'historian_readings_available': sum(value is not None for run in used for row in run.values for value in row),
            'events': self._events.copy(),
            'submissions': self._submitted.copy(),
        }


def baseline(task: Task, family: Family, *, session: ConstructionSession | None = None) -> tuple[TwinArtifact, dict]:
    """Conventional automation chooses corrections by variable-specific public error."""
    session = ConstructionSession(task) if session is None else session
    if session.task != task:
        raise ValueError('Baseline session does not match the public task.')
    if family == 'hybrid':
        physical = session.fit('physics')
        hybrid = session.fit('hybrid')
        before, after = session.validate(physical), session.validate(hybrid)
        selected = tuple(relation for relation in RELATIONSHIPS if after[relation] < .98 * before[relation])
        result = hybrid if selected == RELATIONSHIPS else session.fit('hybrid', residuals=selected)
    else:
        result = session.fit(family)
    proxy = session.validate(result)
    session.submit(result)
    return result, {**session.trace(), 'public_nrmse': proxy, 'selected_residuals': result.payload.residuals}
