"""Independent fidelity evaluation on fixed-time horizons and prescribed interventions."""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from math import ceil, isfinite
from typing import Literal, NamedTuple

import numpy as np

from .curriculum_types import Case, Device, Prediction, Schema, Variable
from .data import RawRun


Future = tuple[tuple[float, tuple[float, ...]], ...]
Predictor = Callable[[RawRun, Device, Future], tuple[Prediction, ...]]
TRANSFER_HISTORY = 8


def history_at(raw: RawRun, end: int, limit: int | None) -> RawRun:
    history = raw.prefix(end)
    if limit is None or len(history.time_s) <= limit:
        return history
    # Preserve RawRun's zero epoch without exposing an extra measurement.
    return RawRun(history.run_id, history.equipment_id, history.started_at_s,
                  (0.0, *history.time_s[-limit:]), history.channels,
                  ((None,) * len(history.channels), *history.values[-limit:]))


@dataclass(frozen=True, slots=True)
class FidelityConfig:
    horizons_s: tuple[float, ...] = (30.0, 90.0, 150.0)
    minimum_history: int = 3
    origin_stride_s: float = 45.0
    nominal_coverage: float = 0.90
    max_violation_rate: float = 0.02
    replay_error_multiplier: float = 2.0
    counterfactual_error_multiplier: float = 2.0
    counterfactual_min_signal_nrmse: float = 0.10
    max_counterfactual_relative_error: float = 0.80
    require_counterfactual: bool = False
    default_inputs: tuple[tuple[str, float], ...] = ()
    forecast_inputs: Literal['observed', 'planned'] = 'observed'
    maximum_history: int | None = None
    max_constraint_step_s: float = 10.0

    def __post_init__(self) -> None:
        horizons = tuple(self.horizons_s)
        object.__setattr__(self, 'horizons_s', horizons)
        if (not horizons or tuple(sorted(set(horizons))) != horizons
                or not all(isfinite(value) and value > 0 for value in horizons)):
            raise ValueError('Forecast horizons must be positive, unique, and increasing in seconds.')
        if (self.minimum_history < 1 or not isfinite(self.origin_stride_s) or self.origin_stride_s <= 0
                or not 0 < self.nominal_coverage < 1 or not 0 <= self.max_violation_rate <= 1):
            raise ValueError('Invalid evaluation history, origin stride, coverage, or violation rate.')
        if not all(isfinite(value) and value > 0 for value in
                   (self.replay_error_multiplier, self.counterfactual_error_multiplier,
                    self.counterfactual_min_signal_nrmse, self.max_counterfactual_relative_error)):
            raise ValueError('Replay and counterfactual error multipliers must be positive and finite.')
        if (len(dict(self.default_inputs)) != len(self.default_inputs)
                or any(not isfinite(value) for _, value in self.default_inputs)):
            raise ValueError('Default inputs must be unique and finite.')
        if not isfinite(self.max_constraint_step_s) or self.max_constraint_step_s <= 0:
            raise ValueError('Constraint sampling interval must be positive and finite.')
        if (self.forecast_inputs not in ('observed', 'planned')
                or (self.maximum_history is not None and self.maximum_history < self.minimum_history)):
            raise ValueError('Invalid forecast input protocol or history limit.')


@dataclass(frozen=True, slots=True)
class ConstraintStep:
    device: Device
    start: dict[str, float]
    end: dict[str, float]
    inputs: dict[str, float]
    elapsed_s: float
    origin_sensor_std: dict[str, float] | None = None


@dataclass(frozen=True, slots=True)
class Constraint:
    name: str
    subsystem: str
    unit: str
    tolerance: float
    residual: Callable[[ConstraintStep], float]

    def __post_init__(self) -> None:
        if not self.name or not self.subsystem or not self.unit or not isfinite(self.tolerance) or self.tolerance < 0:
            raise ValueError('Constraints require a name, subsystem, unit, and finite nonnegative tolerance.')


def _inventory_change_error(step: ConstraintStep) -> float:
    delta_l = step.end['tank_l'] - step.start['tank_l']
    flow_lpm = sum(row['inlet_lpm'] - row['outlet_lpm'] for row in (step.start, step.end)) / 2
    return delta_l - flow_lpm * step.elapsed_s / 60


def _inventory_balance(step: ConstraintStep) -> float:
    return abs(_inventory_change_error(step))


def _working_volume(step: ConstraintStep) -> float:
    return max(0.0, step.end['tank_l'] - dict(step.device.ratings)['capacity_l'])


def _heat_budget(step: ConstraintStep) -> float:
    # Allow stored jacket heat during a command change. The vessel has no other heating source.
    ambient = step.inputs['ambient_c']
    start, end = step.start, step.end
    volume = (start['tank_l'] + end['tank_l']) / 2
    mixing = max(0.0, (start['inlet_lpm'] + end['inlet_lpm']) / 2) * (ambient - start['temperature_c'])
    # The first predicted state inherits thermometer noise. Later steps get no allowance.
    rise = end['temperature_c'] - start['temperature_c'] - 3 * (step.origin_sensor_std or {}).get('temperature_c', 0.)
    required_w = 4180 * (volume * rise / step.elapsed_s - mixing / 60)
    available_w = max(0.0, start['power_w'], end['power_w'])
    return max(0.0, required_w - available_w)


def water_constraints(schema: Schema) -> tuple[Constraint, ...]:
    fields = {variable.name for variable in schema.targets}
    if not {'tank_l', 'inlet_lpm', 'outlet_lpm'} <= fields:
        return ()
    subsystem = next(variable.subsystem for variable in schema.targets if variable.name == 'tank_l')
    checks = (
        Constraint('inventory_balance', subsystem, 'L', 0.40, _inventory_balance),
        Constraint('working_volume', subsystem, 'L', 0.10, _working_volume),
    )
    if {'temperature_c', 'power_w'} <= fields and 'ambient_c' in schema.inputs:
        thermal = next(variable.subsystem for variable in schema.targets if variable.name == 'temperature_c')
        checks += (Constraint('thermal_power_consistency', thermal, 'W', 850.0, _heat_budget),)
    return checks


class _Point(NamedTuple):
    prediction: Prediction
    truth: tuple[float, ...]
    group: str


def _case_arrays(case: Case, schema: Schema) -> tuple[np.ndarray, np.ndarray]:
    times = np.asarray(case.truth_times_s, dtype=float)
    truth = np.asarray(case.truth, dtype=float)
    schedule = np.asarray(case.schedule, dtype=float)
    valid = (times.ndim == 1 and len(times) >= 2 and np.isfinite(times).all()
             and np.all(times[1:] > times[:-1]) and times[0] <= case.raw.time_s[0]
             and times[-1] >= case.raw.time_s[-1] and case.raw.equipment_id == case.device.equipment_id
             and truth.shape == (len(times), len(schema.targets)) and np.isfinite(truth).all()
             and schedule.shape == (len(case.raw.time_s), len(schema.inputs)) and np.isfinite(schedule).all())
    if not valid:
        raise ValueError('Truth, observation and declared input timelines must be complete and aligned.')
    return times, truth


def _match_counterfactual(case: Case, other: Case) -> None:
    intervention = case.intervention_s
    if (intervention is None or intervention not in case.raw.time_s or case.device != other.device
            or case.case_id == other.case_id or other.intervention_s is not None or other.events or case.events
            or case.raw.time_s != other.raw.time_s or case.raw.channels != other.raw.channels
            or case.raw.started_at_s != other.raw.started_at_s
            or case.truth_times_s != other.truth_times_s):
        raise ValueError('A counterfactual must identify its matched base and a shared intervention timestamp.')
    through_intervention = bisect_right(case.raw.time_s, intervention)
    truth_prefix = bisect_right(case.truth_times_s, intervention)
    if (case.raw.values[:through_intervention] != other.raw.values[:through_intervention]
            or not np.allclose(case.truth[:truth_prefix], other.truth[:truth_prefix], rtol=0, atol=1e-9)
            or case.schedule[:through_intervention - 1] != other.schedule[:through_intervention - 1]
            or case.schedule[through_intervention - 1:-1] == other.schedule[through_intervention - 1:-1]
            or through_intervention >= len(case.raw.time_s)):
        raise ValueError('Counterfactual branches must share observed and true prehistory and vary only the declared future input.')


def _observed_inputs(history: RawRun, schema: Schema, config: FidelityConfig) -> tuple[float, ...]:
    positions = {channel.name: index for index, channel in enumerate(history.channels)}
    defaults = dict(config.default_inputs)
    result = []
    for name in schema.inputs:
        column = positions[name]
        value = next((row[column] for row in reversed(history.values) if row[column] is not None), defaults.get(name))
        if value is None:
            raise ValueError(f'Input {name} has no causal reading or declared default.')
        result.append(value)
    return tuple(result)


def _schedule(case: Case, origin: float, times: tuple[float, ...]) -> Future:
    return tuple((end, case.schedule[bisect_right(case.raw.time_s, start) - 1])
                 for start, end in zip((origin, *times[:-1]), times, strict=True))


def planned_schedule(observed_times: tuple[float, ...], inputs: tuple[tuple[float, ...], ...],
                     origin: float, targets: tuple[float, ...]) -> Future:
    """Keep planned command changes between exact scoring times."""
    changes = (time for index, time in enumerate(observed_times[1:], 1)
               if origin < time < targets[-1] and inputs[index] != inputs[index - 1])
    grid = tuple(sorted(set(targets).union(changes)))
    return tuple((end, inputs[bisect_right(observed_times, start) - 1])
                 for start, end in zip((origin, *grid[:-1]), grid, strict=True))


def _run_prediction(predictor: Predictor, history: RawRun, device: Device, future: Future,
                    schema: Schema) -> tuple[Prediction, ...]:
    rows = tuple(predictor(history, device, future))
    if len(rows) != len(future):
        raise ValueError('Prediction coverage differs from the required target set.')
    for row, (expected, _) in zip(rows, future, strict=True):
        if row.time_s != expected:
            raise ValueError('Prediction timestamp differs from its fixed-time target.')
        values = np.asarray((row.mean, row.lower, row.upper), dtype=float)
        if values.shape != (3, len(schema.targets)) or not np.isfinite(values).all() or np.max(np.abs(values)) > 1e12:
            raise ValueError('Each target needs a valid mean and interval bounds.')
        if (values[1] > values[0]).any() or (values[0] > values[2]).any():
            raise ValueError('Prediction means must lie within their ordered interval bounds.')
    return rows


def _points(rows: tuple[Prediction, ...], arrays: tuple[np.ndarray, np.ndarray], group: str) -> tuple[_Point, ...]:
    times, truth = arrays
    grid = tuple(row.time_s for row in rows)
    actual = np.column_stack([np.interp(grid, times, series) for series in truth.T])
    return tuple(_Point(row, tuple(target), group) for row, target in zip(rows, actual, strict=True))


def _metrics(points: list[_Point], schema: Schema, config: FidelityConfig, *, effect: bool = False) -> dict:
    if not points:
        return {}
    truth = np.asarray([point.truth for point in points])
    prediction, lower, upper = (np.asarray([getattr(point.prediction, key) for point in points])
                                for key in ('mean', 'lower', 'upper'))
    error = prediction - truth
    covered = (lower <= truth) & (truth <= upper)
    width = upper - lower
    interval_score = width + 2 / (1 - config.nominal_coverage) * (
        np.maximum(lower - truth, 0) + np.maximum(truth - upper, 0))
    results = {}
    for index, variable in enumerate(schema.targets):
        rmse = float(np.sqrt(np.mean(error[:, index] ** 2)))
        metrics = {
            'unit': variable.unit,
            'normalization_scale': variable.scale,
            'points': len(points),
            'rmse': rmse,
            'mae': float(np.mean(np.abs(error[:, index]))),
            'nrmse': rmse / variable.scale,
            'interval_coverage': float(np.mean(covered[:, index])),
            'mean_interval_width': float(np.mean(width[:, index])),
            'normalised_interval_score': float(np.mean(interval_score[:, index])) / variable.scale,
        }
        if not effect:
            metrics['bound_violation_rate'] = float(np.mean((prediction[:, index] < variable.bounds[0]) |
                                                           (prediction[:, index] > variable.bounds[1])))
        else:
            signal_rms = float(np.sqrt(np.mean(truth[:, index] ** 2)))
            metrics['intervention_signal_rms'] = signal_rms
            metrics['relative_effect_rmse'] = rmse / signal_rms if signal_rms > 0 else None
        results[variable.name] = metrics
    return results


class _ConstraintTrajectory(NamedTuple):
    case_id: str
    origin_s: float
    transitions: dict[str, list[float]]
    inventory_windows: list[float]


def _audit_trajectory(predictor: Predictor, history: RawRun, case: Case, schedule: Future,
                      rows: tuple[Prediction, ...], schema: Schema, constraints: tuple[Constraint, ...],
                      config: FidelityConfig, *, checkpoints: tuple[float, ...] = ()) -> _ConstraintTrajectory:
    origin = history.time_s[-1]
    grid = []
    for start, (end, inputs) in zip((origin, *(time for time, _ in schedule[:-1])), schedule, strict=True):
        # Water historian intervals are 5–11 s. Bound quadrature gaps on sparse forecasts.
        count = max(1, ceil((end - start) / config.max_constraint_step_s))
        grid.extend((start + index * (end - start) / count, inputs) for index in range(1, count))
        grid.append((end, inputs))
    audited = _run_prediction(predictor, history, case.device, tuple(grid), schema)
    anchors = {row.time_s: row for row in rows}
    window_ends = set(checkpoints or anchors)
    # Anchor the audit to the same predictions used for fidelity scoring.
    audited = tuple(anchors.get(row.time_s, row) for row in audited)
    targets = tuple(variable.name for variable in schema.targets)
    transitions: dict[str, list[float]] = defaultdict(list)
    inventory_windows = []
    window_error = 0.0
    window_steps = 0
    checks_inventory = any(item.residual is _inventory_balance for item in constraints)
    # The evaluator owns the physical initial condition, even for faulty or missing sensors.
    # Never pass this anchor to the predictor.
    previous_time = origin
    previous = {name: float(np.interp(origin, case.truth_times_s, series))
                for name, series in zip(targets, zip(*case.truth, strict=True), strict=True)}
    for later, (_, inputs) in zip(audited, grid, strict=True):
        step = ConstraintStep(case.device, previous,
                              dict(zip(targets, later.mean, strict=True)), dict(zip(schema.inputs, inputs, strict=True)),
                              later.time_s - previous_time,
                              {v.name: v.sensor_std for v in schema.targets} if previous_time == origin else None)
        previous_time, previous = later.time_s, step.end
        for constraint in constraints:
            residual = constraint.residual(step)
            if not isfinite(residual):
                raise ValueError(f'Constraint {constraint.name} produced a nonfinite residual.')
            transitions[constraint.name].append(abs(residual))
        if checks_inventory:
            window_error += _inventory_change_error(step)
            window_steps += 1
            if later.time_s in window_ends:
                if window_steps > 1:
                    inventory_windows.append(abs(window_error))
                window_error = 0.0
                window_steps = 0
    return _ConstraintTrajectory(case.case_id, origin, transitions, inventory_windows)


def _constraint_metrics(values: list[float], tolerance: float) -> dict:
    return {'points': len(values), 'mean_residual': float(np.mean(values)) if values else None,
            'violation_rate': float(np.mean(np.asarray(values) > tolerance)) if values else None}


def _summarize_constraints(measurements: dict[str, list[_ConstraintTrajectory]],
                           constraints: tuple[Constraint, ...], config: FidelityConfig) -> dict:
    physical = {}
    for item in constraints:
        by_path = {}
        pooled = []
        for path, trajectories in measurements.items():
            transitions = []
            windows = []
            failed = []
            for trajectory in trajectories:
                values = trajectory.transitions[item.name]
                intervals = trajectory.inventory_windows if item.residual is _inventory_balance else []
                transitions.extend(values)
                windows.extend(intervals)
                transition_rate = _constraint_metrics(values, item.tolerance)['violation_rate']
                window_rate = _constraint_metrics(intervals, item.tolerance)['violation_rate']
                if any(rate is not None and rate > config.max_violation_rate for rate in (transition_rate, window_rate)):
                    failed.append({'case_id': trajectory.case_id, 'origin_s': trajectory.origin_s,
                                   'transition_violation_rate': transition_rate,
                                   'integrated_window_violation_rate': window_rate})
            pooled.extend(transitions)
            by_path[path] = {**_constraint_metrics(transitions, item.tolerance), 'trajectories': len(trajectories),
                             'failing_trajectories': failed}
            if item.residual is _inventory_balance:
                by_path[path]['integrated_windows'] = _constraint_metrics(windows, item.tolerance)
        physical[item.name] = {'subsystem': item.subsystem, 'unit': item.unit, 'tolerance': item.tolerance,
                               **_constraint_metrics(pooled, item.tolerance), 'by_path': by_path}
    return physical


def _next_origins(case: Case, config: FidelityConfig) -> Iterator[tuple[int, float]]:
    previous = float('-inf')
    for index in range(config.minimum_history - 1, len(case.raw.time_s)):
        origin = case.raw.time_s[index]
        if origin - previous >= config.origin_stride_s and origin + config.horizons_s[0] <= case.truth_times_s[-1]:
            previous = origin
            yield index, origin


def evaluate(schema: Schema, cases: tuple[Case, ...], predictor: Predictor, *, config: FidelityConfig = FidelityConfig(),
             constraints: tuple[Constraint, ...] | None = None) -> dict:
    """Grade every requested variable, using evaluator-owned timelines and causal predictor inputs."""
    constraints = water_constraints(schema) if constraints is None else constraints
    if len({item.name for item in constraints}) != len(constraints):
        raise ValueError('Constraint names must be unique.')
    target_subsystems = {variable.subsystem for variable in schema.targets}
    if any(item.subsystem not in target_subsystems for item in constraints):
        raise ValueError('Constraint subsystems must belong to the target schema.')
    indexed = {case.case_id: case for case in cases}
    errors = []
    if len(indexed) != len(cases):
        errors.append('Duplicate evaluation case identifiers.')
    forecast: dict[float, list[_Point]] = {horizon: [] for horizon in config.horizons_s}
    replay: list[_Point] = []
    effects: list[_Point] = []
    counterfactual: list[_Point] = []
    fault_points: dict[tuple[str, str], dict[float, list[_Point]]] = {}
    fault_counts: dict[tuple[str, str], int] = defaultdict(int)
    measurements: dict[str, list[_ConstraintTrajectory]] = defaultdict(list)
    counterfactual_pairs = 0
    for case in cases:
        try:
            arrays = _case_arrays(case, schema)
            if case.intervention_s is not None or case.kind == 'counterfactual':
                other = indexed[case.counterpart_id]
                other_arrays = _case_arrays(other, schema)
                _match_counterfactual(case, other)
                origin = case.intervention_s
                index = bisect_right(case.raw.time_s, origin)
                history = history_at(case.raw, index, config.maximum_history)
                times = case.raw.time_s[index:]
                cf_schedule = _schedule(case, origin, times)
                cf_rows = _run_prediction(predictor, history, case.device, cf_schedule, schema)
                base_schedule = _schedule(other, origin, times)
                base_rows = _run_prediction(predictor, history, other.device, base_schedule, schema)
                if constraints:
                    for mode, branch, schedule, rows in (
                        ('counterfactual', case, cf_schedule, cf_rows),
                        ('counterfactual_base', other, base_schedule, base_rows),
                    ):
                        measurements[mode].append(_audit_trajectory(
                            predictor, history, branch, schedule, rows, schema, constraints, config))
                changed = _points(cf_rows, arrays, case.kind)
                unchanged = _points(base_rows, other_arrays, other.kind)
                for cf, base in zip(changed, unchanged, strict=True):
                    predicted_effect = tuple(a - b for a, b in zip(cf.prediction.mean, base.prediction.mean, strict=True))
                    true_effect = tuple(a - b for a, b in zip(cf.truth, base.truth, strict=True))
                    effect_lower = tuple(a - b for a, b in zip(cf.prediction.lower, base.prediction.upper, strict=True))
                    effect_upper = tuple(a - b for a, b in zip(cf.prediction.upper, base.prediction.lower, strict=True))
                    effects.append(_Point(Prediction(cf.prediction.time_s, predicted_effect, effect_lower, effect_upper),
                                          true_effect, case.kind))
                counterfactual.extend(changed)
                counterfactual_pairs += 1
                continue
            if case.kind == 'anomaly' and not case.events:
                raise ValueError('An anomaly case must declare an active event window.')
            for event in case.events:
                if (not event.category or event.subsystem not in target_subsystems
                        or not case.truth_times_s[0] <= event.onset_s < event.end_s <= case.truth_times_s[-1]):
                    raise ValueError('Each fault must identify a subsystem and an active window within the truth timeline.')
            case_forecast: dict[float, list[_Point]] = {horizon: [] for horizon in config.horizons_s}
            for origin_index, origin in _next_origins(case, config):
                history = history_at(case.raw, origin_index + 1, config.maximum_history)
                horizons = tuple(horizon for horizon in config.horizons_s
                                 if origin + horizon <= case.truth_times_s[-1])
                targets = tuple(origin + horizon for horizon in horizons)
                if config.forecast_inputs == 'planned':
                    future = planned_schedule(case.raw.time_s, case.schedule, origin, targets)
                else:
                    inputs = _observed_inputs(history, schema, config)
                    future = tuple((time, inputs) for time in targets)
                predictions = _run_prediction(predictor, history, case.device, future, schema)
                if constraints:
                    mode = 'fault_forecast' if case.events else 'fixed_forecast'
                    measurements[mode].append(_audit_trajectory(
                        predictor, history, case, future, predictions, schema, constraints, config,
                        checkpoints=targets))
                rows = tuple(row for row in predictions if row.time_s in targets)
                for horizon, point in zip(horizons, _points(rows, arrays, case.kind), strict=True):
                    case_forecast[horizon].append(point)
            if not all(case_forecast.values()):
                raise ValueError('The case does not cover every required fixed horizon.')
            if case.events:
                for event in case.events:
                    key = event.category, event.subsystem
                    fault_counts[key] += 1
                    by_horizon = fault_points.setdefault(key, {horizon: [] for horizon in config.horizons_s})
                    for horizon, points in case_forecast.items():
                        active = [point for point in points if event.onset_s <= point.prediction.time_s <= event.end_s]
                        if not active:
                            raise ValueError(f'Fault {event.event_id} has no active-window targets at {horizon:g}s.')
                        by_horizon[horizon].extend(active)
                continue
            for horizon, points in case_forecast.items():
                forecast[horizon].extend(points)
            history = case.raw.prefix(config.minimum_history)
            schedule = _schedule(case, history.time_s[-1], case.raw.time_s[config.minimum_history:])
            if not schedule:
                raise ValueError('No declared replay targets after the initial observations.')
            rows = _run_prediction(predictor, history, case.device, schedule, schema)
            replay.extend(_points(rows, arrays, case.kind))
            if constraints:
                measurements['scheduled_replay'].append(_audit_trajectory(
                    predictor, history, case, schedule, rows, schema, constraints, config))
        except (AttributeError, ArithmeticError, IndexError, KeyError, RuntimeError, TypeError, ValueError) as exc:
            errors.append(f'{case.case_id}: {exc}')
    if not all(forecast.values()) or not replay:
        errors.append('Missing one or more required fixed horizons or scheduled replay targets.')
    if config.require_counterfactual and not counterfactual_pairs:
        errors.append('At least one independent counterfactual pair is required.')
    if errors:
        return {'integrity_passed': False, 'quality_passed': False, 'integrity_errors': errors, 'quality_failures': [],
                'subsystems': {}, 'nrmse': None, 'worst_critical_nrmse': None, 'fixed_horizons_s': config.horizons_s,
                'forecast': {}, 'fault_forecast': {}, 'scheduled_replay': {}, 'counterfactual': {}, 'constraints': {}}

    horizon_metrics = {horizon: _metrics(points, schema, config) for horizon, points in forecast.items()}
    subsets = sorted({point.group for points in forecast.values() for point in points})
    by_kind = {name: {horizon: _metrics([point for point in points if point.group == name], schema, config)
                      for horizon, points in forecast.items()} for name in subsets}
    replay_metrics = _metrics(replay, schema, config)
    counterfactual_metrics = _metrics(counterfactual, schema, config)
    effect_metrics = _metrics(effects, schema, config, effect=True)
    physical = _summarize_constraints(measurements, constraints, config)
    fault_metrics = {key: {horizon: _metrics(points, schema, config) for horizon, points in by_horizon.items()}
                     for key, by_horizon in fault_points.items()}
    fault_failures = {key: defaultdict(list) for key in fault_metrics}
    groups = defaultdict(dict)
    failures = defaultdict(list)
    for variable in schema.targets:
        work = variable.subsystem
        metrics = tuple(bundle[variable.name] for bundle in horizon_metrics.values())
        scores = tuple(metric['nrmse'] for metric in metrics)
        groups[work][variable.name] = {'unit': variable.unit, 'critical': variable.critical,
                                      'nrmse': float(np.mean(scores)), 'worst_horizon_nrmse': max(scores)}
        if not variable.critical:
            continue
        for horizon, metric in zip(config.horizons_s, metrics, strict=True):
            _quality(failures[work], f'{variable.name} at {horizon:g}s', metric, variable, config)
            for kind in ('unseen', 'corrupted'):
                if kind in by_kind:
                    _quality(failures[work], f'{variable.name} on {kind} equipment at {horizon:g}s',
                             by_kind[kind][horizon][variable.name], variable, config)
        for (category, subsystem), by_horizon in fault_metrics.items():
            for horizon, bundle in by_horizon.items():
                _quality(fault_failures[(category, subsystem)][work],
                         f'{variable.name} during {category} ({subsystem}) at {horizon:g}s',
                         bundle[variable.name], variable, config)
        _quality(failures[work], f'{variable.name} scheduled replay', replay_metrics[variable.name], variable, config,
                 error_multiplier=config.replay_error_multiplier, check_interval=False)
        if counterfactual_pairs:
            _quality(failures[work], f'{variable.name} counterfactual', counterfactual_metrics[variable.name], variable,
                     config, error_multiplier=config.counterfactual_error_multiplier, check_interval=False)
            if effect_metrics[variable.name]['nrmse'] > variable.max_nrmse * config.counterfactual_error_multiplier:
                failures[work].append(f'{variable.name} counterfactual effect NRMSE exceeds its limit.')
            effect = effect_metrics[variable.name]
            if (effect['intervention_signal_rms'] >= config.counterfactual_min_signal_nrmse * variable.scale
                    and effect['relative_effect_rmse'] > config.max_counterfactual_relative_error):
                failures[work].append(f'{variable.name} counterfactual error is too large relative to the intervention effect.')
    for name, result in physical.items():
        for path, metrics in result['by_path'].items():
            if metrics['failing_trajectories']:
                failures[result['subsystem']].append(f'{name} violation rate exceeds its limit on {path}.')
    faults = defaultdict(dict)
    for (category, subsystem), by_horizon in fault_metrics.items():
        by_subsystem = fault_failures[(category, subsystem)]
        for name, reasons in by_subsystem.items():
            failures[name].extend(reasons)
        faults[category][subsystem] = {
            'events': fault_counts[(category, subsystem)],
            'by_horizon_s': {f'{horizon:g}': metrics for horizon, metrics in by_horizon.items()},
            'subsystems': {name: {'quality_passed': not by_subsystem[name], 'quality_failures': by_subsystem[name]}
                           for name in groups},
        }
    subsystems = {}
    for name, variables in groups.items():
        critical = [metric['worst_horizon_nrmse'] for metric in variables.values() if metric['critical']]
        nrmse = float(np.mean([metric['nrmse'] for metric in variables.values()]))
        subsystems[name] = {'variables': variables, 'nrmse': nrmse, 'quality_passed': not failures[name],
                            'score': 1 / (1 + max(critical, default=nrmse)), 'quality_failures': failures[name]}
    critical_errors = [metric['worst_horizon_nrmse'] for variables in groups.values()
                       for metric in variables.values() if metric['critical']]
    all_failures = [reason for reasons in failures.values() for reason in reasons]
    return {'integrity_passed': True, 'quality_passed': not all_failures, 'integrity_errors': [],
            'quality_failures': all_failures, 'subsystems': subsystems,
            'nrmse': float(np.mean([metric['nrmse'] for variables in groups.values() for metric in variables.values()])),
            'worst_critical_nrmse': max(critical_errors), 'fixed_horizons_s': config.horizons_s,
            'forecast': {'input_protocol': config.forecast_inputs,
                         'by_horizon_s': {f'{horizon:g}': metrics for horizon, metrics in horizon_metrics.items()},
                         'by_case_kind': {name: _metrics([point for items in forecast.values() for point in items
                                                           if point.group == name], schema, config) for name in subsets},
                         'by_case_kind_and_horizon_s': {
                             name: {f'{horizon:g}': metrics for horizon, metrics in items.items()}
                             for name, items in by_kind.items()}},
            'fault_forecast': {'input_protocol': config.forecast_inputs, 'by_fault_and_subsystem': dict(faults)},
            'scheduled_replay': replay_metrics,
            'counterfactual': {'pairs': counterfactual_pairs, 'branch': counterfactual_metrics, 'effect': effect_metrics},
            'constraints': physical}


def _quality(failures: list[str], label: str, metric: dict, variable: Variable, config: FidelityConfig, *,
             error_multiplier: float = 1.0, check_interval: bool = True) -> None:
    if metric['nrmse'] > variable.max_nrmse * error_multiplier:
        failures.append(f'{label} NRMSE exceeds its limit.')
    if metric['bound_violation_rate'] > config.max_violation_rate:
        failures.append(f'{label} physical bound violation rate exceeds its limit.')
    if check_interval and metric['interval_coverage'] < variable.min_coverage:
        failures.append(f'{label} interval coverage falls below its limit.')
    if check_interval and metric['mean_interval_width'] > variable.max_width:
        failures.append(f'{label} mean interval width exceeds its limit.')
