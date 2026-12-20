"""Independent thermal twin evaluation and quality-gated scoring."""

from dataclasses import dataclass, fields
from math import isfinite
from statistics import mean
from typing import Iterable

import numpy as np

from .construction import TwinArtifact, forecast_inputs, predict
from .data import CHANNEL_ALIASES, TARGETS, Scenario


HORIZONS = (1, 3, 5)
MIN_HISTORY = 3
FACTUAL_KINDS = frozenset(('standard', 'unseen_regime', 'corrupted'))
REQUIRED_CASE_KINDS = FACTUAL_KINDS | {'anomaly', 'counterfactual'}


@dataclass(frozen=True)
class RewardConfig:
    weights: tuple[float, ...] = (0.40, 0.25, 0.15, 0.20, 0.40, 0.35, 0.25, 0.45, 0.35, 0.20)
    efficiency_multiplier: float = 0.25
    decision_multiplier: float = 0.25
    integrity_penalty: float = 2.0
    normalizer_c: tuple[float, float] = (10.0, 10.0)
    max_nrmse: float = 0.35
    max_generalisation_nrmse: float = 0.45
    max_corrupted_nrmse: float = 0.60
    max_full_trajectory_nrmse: float = 0.85
    max_physical_violation_rate: float = 0.02
    min_interval_coverage: float = 0.55
    max_interval_width_c: float = 15.0
    nominal_interval_coverage: float = 0.90
    min_temperature_c: float = -10.0
    max_temperature_c: float = 120.0
    max_temperature_difference_c: float = 60.0
    max_slew_c_per_s: float = 0.5
    detection_threshold_c: float = 1.75
    reference_seconds: float = 60.0
    reference_cost: float = 1.0
    reference_runs: int = 4

    def __post_init__(self) -> None:
        if len(self.weights) != 10 or any(weight < 0 or not isfinite(weight) for weight in self.weights):
            raise ValueError('Specify ten finite non-negative reward weights.')
        if any(sum(self.weights[start:end]) == 0 for start, end in ((0, 4), (4, 7), (7, 10))):
            raise ValueError('Each reward family needs a positive total weight.')
        if len(self.normalizer_c) != len(TARGETS) or any(value <= 0 or not isfinite(value) for value in self.normalizer_c):
            raise ValueError('Specify a positive normalization scale for each temperature.')
        for field in fields(self):
            value = getattr(self, field.name)
            if isinstance(value, (int, float)) and not isfinite(value):
                raise ValueError(f'Use a finite value for {field.name}.')
        positive = (
            self.integrity_penalty, self.max_nrmse, self.max_generalisation_nrmse, self.max_corrupted_nrmse,
            self.max_full_trajectory_nrmse,
            self.max_interval_width_c, self.max_temperature_difference_c, self.max_slew_c_per_s,
            self.detection_threshold_c, self.reference_seconds, self.reference_cost, self.reference_runs,
        )
        if min(positive) <= 0 or min(self.efficiency_multiplier, self.decision_multiplier) < 0:
            raise ValueError('Reward thresholds, penalties and references must be in range.')
        if (not 0 <= self.min_interval_coverage <= 1 or not 0 <= self.max_physical_violation_rate <= 1
                or not 0 < self.nominal_interval_coverage < 1 or self.max_temperature_c <= self.min_temperature_c):
            raise ValueError('Check probability thresholds and temperature bounds.')


@dataclass(frozen=True)
class EfficiencyInputs:
    elapsed_seconds: float | None
    cost: float | None
    historical_runs: int

    def __post_init__(self) -> None:
        if self.historical_runs < 0 or any(
            value is not None and (value < 0 or not isfinite(value)) for value in (self.elapsed_seconds, self.cost)
        ):
            raise ValueError('Recorded efficiency inputs must be finite and non-negative.')


@dataclass(frozen=True)
class Evaluation:
    nrmse: float | None
    generalisation_nrmse: float | None
    physical_violation_rate: float | None
    interval_coverage: float | None
    mean_interval_width_c: float | None
    fidelity: dict
    decision: dict
    integrity_errors: tuple[str, ...]


@dataclass(frozen=True)
class RewardResult:
    total: float
    integrity_passed: bool
    quality_passed: bool
    fidelity: float
    efficiency: float
    decision: float
    components: dict[str, float]
    failures: tuple[str, ...]


@dataclass(frozen=True)
class _Point:
    target: tuple[float, float]
    prediction: tuple[float, float]
    lower: tuple[float, float]
    upper: tuple[float, float]
    horizon: int
    elapsed_s: float
    regime: str
    kind: str
    physical_violation: bool
    incomplete_origin: bool


def _forecast(artifact: TwinArtifact, scenario: Scenario, origin: int, stop: int, *, scheduled: bool = False):
    history = scenario.raw.prefix(origin + 1)
    times = scenario.raw.time_s[origin + 1:stop]
    if scheduled:
        inputs = tuple((time, *scenario.planned_inputs[index - 1])
                       for index, time in enumerate(times, origin + 1))
    else:
        inputs = forecast_inputs(history, artifact.plan.channel_map, times)
    trajectory = tuple(predict(artifact, history=history, spec=scenario.spec, future_inputs=inputs))
    if len(trajectory) != len(times) or not times:
        raise ValueError('Prediction coverage differs from the required target set.')
    for expected, prediction in zip(times, trajectory, strict=True):
        if prediction.time_s != expected:
            raise ValueError('Prediction timestamp differs from its target timestamp.')
        values = np.asarray((prediction.mean, prediction.lower, prediction.upper), dtype=float)
        if values.shape != (3, len(TARGETS)) or not np.isfinite(values).all() or np.max(np.abs(values)) > 1e12:
            raise ValueError('Each prediction must contain numerically valid means and bounds for both temperatures.')
        midpoint, lower, upper = values
        if np.any(lower > midpoint) or np.any(midpoint > upper):
            raise ValueError('Prediction means must lie within their ordered prediction intervals.')
    return trajectory


def _points(scenario: Scenario, origin: int, trajectory: tuple, config: RewardConfig) -> Iterable[_Point]:
    incomplete = any(scenario.raw.values[origin][column] is None for column in _observed_columns(scenario))
    last = None
    for horizon, forecast in enumerate(trajectory, 1):
        target_index = origin + horizon
        low, high = sorted(forecast.mean)
        violates = (low < config.min_temperature_c or high > config.max_temperature_c
                    or high - low > config.max_temperature_difference_c)
        if last is not None:
            dt = forecast.time_s - last.time_s
            violates |= any(abs(after - before) > config.max_slew_c_per_s * dt
                            for before, after in zip(last.mean, forecast.mean, strict=True))
        yield _Point(scenario.truth[target_index], tuple(forecast.mean), tuple(forecast.lower), tuple(forecast.upper),
                     horizon, forecast.time_s - scenario.raw.time_s[origin], scenario.regimes[target_index],
                     scenario.kind, violates, incomplete)
        last = forecast


def _metrics(points: list[_Point], config: RewardConfig) -> dict | None:
    if not points:
        return None
    target = np.array([row.target for row in points])
    error = np.array([row.prediction for row in points]) - target
    lower = np.array([row.lower for row in points])
    upper = np.array([row.upper for row in points])
    widths = upper - lower
    covered = (lower <= target) & (target <= upper)
    rmse = np.sqrt(np.mean(error ** 2, axis=0))
    mae = np.mean(np.abs(error), axis=0)
    nrmse = rmse / config.normalizer_c
    interval_score = widths + 2 / (1 - config.nominal_interval_coverage) * (
        np.maximum(lower - target, 0) + np.maximum(target - upper, 0)
    )
    return {
        'points': len(points),
        'nrmse': float(np.mean(nrmse)),
        'mean_elapsed_s': mean(row.elapsed_s for row in points),
        'coverage': float(np.mean(covered)),
        'mean_interval_width_c': float(np.mean(widths)),
        'normalised_interval_score': float(np.mean(interval_score / config.normalizer_c)),
        'physical_violation_rate': mean(row.physical_violation for row in points),
        'variables': {
            channel: {
                'rmse_c': float(rmse[index]), 'mae_c': float(mae[index]), 'nrmse': float(nrmse[index]),
                'coverage': float(np.mean(covered[:, index])), 'mean_interval_width_c': float(np.mean(widths[:, index])),
            }
            for index, channel in enumerate(TARGETS)
        },
    }


def _observed_columns(scenario: Scenario) -> tuple[int, ...]:
    names = tuple(channel.name for channel in scenario.raw.channels)
    return tuple(names.index(CHANNEL_ALIASES[channel]) for channel in TARGETS)


def _decision(scenario: Scenario, one_step: list[tuple[int, _Point]], config: RewardConfig) -> dict:
    columns = _observed_columns(scenario)
    warning = None
    streak = 0
    complete = 0
    abstentions = []
    above_threshold: set[str] = set()
    for index, forecast in one_step:
        values = tuple(scenario.raw.values[index][column] for column in columns)
        if missing := [channel for channel, value in zip(TARGETS, values, strict=True) if value is None]:
            abstentions.append({'time_s': scenario.raw.time_s[index], 'missing_variables': missing})
            streak = 0
            above_threshold = set()
            continue
        complete += 1
        channels = {channel for channel, observed, expected in zip(TARGETS, values, forecast.prediction, strict=True)
                    if abs(observed - expected) >= config.detection_threshold_c}
        confirmed = channels & above_threshold
        streak = streak + 1 if confirmed else int(bool(channels))
        above_threshold = channels
        if streak >= 2 and warning is None:
            warning = {
                'time_s': scenario.raw.time_s[index],
                'evidence_start_s': scenario.raw.time_s[index - 1],
                'evidence_ids': [f'{scenario.raw.run_id}:{sample}:{CHANNEL_ALIASES[channel]}'
                                 for sample in (index - 1, index) for channel in sorted(confirmed)],
            }
    onset = scenario.anomaly_onset_s
    detected = onset is not None and warning is not None and warning['time_s'] >= onset
    false_warning = warning is not None and (onset is None or warning['time_s'] < onset)
    impact = scenario.anomaly_impact_s
    return {
        'case_id': scenario.case_id,
        'kind': scenario.kind,
        'anomaly_kind': scenario.anomaly_kind,
        'onset_s': onset,
        'warning': warning,
        'false_warning': false_warning,
        'detected': detected,
        'warning_evidence_supported': detected and warning['evidence_start_s'] >= onset,
        'lead_s': impact - warning['time_s'] if detected and impact is not None else None,
        'complete_observations': complete,
        'insufficient_evidence_abstentions': len(abstentions),
        'abstentions': abstentions,
    }


def _decision_summary(cases: list[dict], counterfactual: dict | None) -> dict:
    normal = [case for case in cases if case['onset_s'] is None]
    anomaly = [case for case in cases if case['onset_s'] is not None]
    alerted = [case for case in cases if case['warning'] is not None]
    lead = [case['lead_s'] for case in cases if case['lead_s'] is not None]
    corrupted = [case for case in normal if case['kind'] == 'corrupted']
    incomplete_anomalies = [case for case in anomaly if case['insufficient_evidence_abstentions']]
    return {
        'cases': cases,
        'false_positive_rate': mean(case['false_warning'] for case in normal) if normal else None,
        'premature_warning_rate': mean(case['false_warning'] for case in anomaly) if anomaly else None,
        'false_negative_rate': mean(not case['detected'] for case in anomaly) if anomaly else None,
        'mean_warning_lead_s': mean(lead) if lead else None,
        'preimpact_detection_rate': mean(case['lead_s'] is not None and case['lead_s'] > 0 for case in anomaly)
        if anomaly else None,
        'warning_evidence_precision': mean(case['warning_evidence_supported'] for case in alerted)
        if alerted else None,
        'insufficient_evidence_abstentions': sum(case['insufficient_evidence_abstentions'] for case in cases),
        'corrupted_false_positive_rate': mean(case['false_warning'] for case in corrupted) if corrupted else None,
        'incomplete_anomaly_detection_rate': mean(case['detected'] for case in incomplete_anomalies)
        if incomplete_anomalies else None,
        'counterfactual': counterfactual,
    }


def evaluate(artifact: TwinArtifact, scenarios: tuple[Scenario, ...], *, config: RewardConfig = RewardConfig()) -> Evaluation:
    """Score the evaluator-owned target set, passing only causal inputs to the twin."""
    points: list[_Point] = []
    full: list[_Point] = []
    what_if: list[_Point] = []
    counterfactual_effect: list[tuple[float, float]] = []
    decisions = []
    failures = []
    index = {scenario.case_id: scenario for scenario in scenarios}
    if len(index) != len(scenarios):
        failures.append('Duplicate scenario identifiers.')
    final_ids = {scenario.raw.run_id for scenario in scenarios}
    if final_ids.intersection((*artifact.training_run_ids, *artifact.validation_run_ids)):
        failures.append('Artifact calibration or validation lineage contains evaluation runs.')
    equipment_ids = {scenario.spec.equipment_id for scenario in scenarios}
    if equipment_ids.intersection(equipment for equipment, _ in artifact.payload.equipment_rates):
        failures.append('Artifact contains equipment-specific coefficients for evaluation equipment.')
    if missing := REQUIRED_CASE_KINDS - {scenario.kind for scenario in scenarios}:
        failures.append(f'Missing required scenario kinds: {", ".join(sorted(missing))}.')
    if failures:
        return Evaluation(None, None, None, None, None, {}, {}, tuple(failures))
    target_counts = {str(horizon): sum(max(0, len(s.raw.time_s) - MIN_HISTORY + 1 - horizon)
                                     for s in scenarios if s.kind in FACTUAL_KINDS) for horizon in HORIZONS}
    for scenario in scenarios:
        try:
            expected = len(scenario.raw.time_s)
            if expected < MIN_HISTORY + max(HORIZONS) or len(scenario.truth) != expected or len(scenario.regimes) != expected:
                raise ValueError('Evaluation scenario has missing or insufficient target rows.')
            truth = np.asarray(scenario.truth, dtype=float)
            if truth.shape != (expected, len(TARGETS)) or not np.isfinite(truth).all():
                raise ValueError('Ground truth must include both finite temperatures at every row.')
            start = MIN_HISTORY - 1
            if scenario.kind == 'counterfactual':
                origin = scenario.intervention_index
                if origin is None or not start <= origin < expected - 1 or len(scenario.planned_inputs) != expected:
                    raise ValueError('Counterfactual timeline must include an intervention after the initial history.')
                counterpart = index.get(scenario.counterpart_id)
                if (counterpart is None or counterpart.kind != 'standard' or counterpart.spec != scenario.spec
                        or counterpart.raw.time_s != scenario.raw.time_s
                        or counterpart.raw.values[:origin + 1] != scenario.raw.values[:origin + 1]
                        or counterpart.truth[:origin + 1] != scenario.truth[:origin + 1]):
                    raise ValueError('Counterfactual requires a matched baseline with identical prehistory.')
                forecast = _forecast(artifact, scenario, origin, expected, scheduled=True)
                base = _forecast(artifact, counterpart, origin, expected, scheduled=True)
                predicted_effect = np.array([row.mean for row in forecast]) - np.array([row.mean for row in base])
                actual_effect = truth[origin + 1:] - np.array(counterpart.truth[origin + 1:])
                counterfactual_effect.extend(map(tuple, predicted_effect - actual_effect))
                what_if.extend(_points(scenario, origin, forecast, config))
                continue
            if scenario.kind == 'anomaly' and (
                scenario.anomaly_onset_s is None or scenario.anomaly_impact_s is None
                or not 0 <= scenario.anomaly_onset_s < scenario.anomaly_impact_s <= scenario.raw.time_s[-1]
            ):
                raise ValueError('Anomaly timelines require ordered onset and impact times.')
            case_points = []
            one_step = []
            for origin in range(start, expected - 1):
                latest = min(expected, origin + max(HORIZONS) + 1)
                forecast = _forecast(artifact, scenario, origin, latest)
                for row in _points(scenario, origin, forecast, config):
                    if row.horizon == 1:
                        one_step.append((origin + 1, row))
                    if row.horizon in HORIZONS:
                        case_points.append(row)
            if scenario.kind in FACTUAL_KINDS:
                if len(scenario.planned_inputs) != expected:
                    raise ValueError('Scheduled replay requires the declared equipment input sequence.')
                rollout = _forecast(artifact, scenario, start, expected, scheduled=True)
                full.extend(_points(scenario, start, rollout, config))
                points.extend(case_points)
            decisions.append(_decision(scenario, one_step, config))
        except (AttributeError, ArithmeticError, IndexError, KeyError, TypeError, ValueError) as exc:
            failures.append(f'{scenario.case_id}: {exc}')

    core = _metrics(points, config)
    generalisation = _metrics([row for row in points if row.kind == 'unseen_regime'], config)
    corrupted = _metrics([row for row in points if row.kind == 'corrupted'], config)
    by_horizon = {str(horizon): _metrics([row for row in points if row.horizon == horizon], config)
                  for horizon in HORIZONS}
    if any(metric is None or metric['points'] != target_counts[horizon] for horizon, metric in by_horizon.items()):
        failures.append('Rolling forecast coverage differs from the required target set.')
    counterfactual = _metrics(what_if, config)
    if counterfactual_effect:
        squared = np.square(counterfactual_effect)
        counterfactual['intervention_effect_rmse_c'] = dict(zip(TARGETS, np.sqrt(squared.mean(axis=0)).tolist(), strict=True))
    return Evaluation(
        nrmse=mean(item['nrmse'] for item in by_horizon.values()) if not failures else None,
        generalisation_nrmse=generalisation['nrmse'] if generalisation and not failures else None,
        physical_violation_rate=max(core['physical_violation_rate'], mean(row.physical_violation for row in full))
        if core and full else None,
        interval_coverage=core['coverage'] if core else None,
        mean_interval_width_c=core['mean_interval_width_c'] if core else None,
        fidelity={
            'overall': core,
            'by_horizon_steps': by_horizon,
            'expected_points_by_horizon': target_counts,
            'full_trajectory': _metrics(full, config),
            'full_trajectory_inputs': 'predeclared control and ambient schedule',
            'steady': _metrics([row for row in points if row.regime == 'steady'], config),
            'transient': _metrics([row for row in points if row.regime == 'transient'], config),
            'unseen_equipment': core,
            'unseen_regime': generalisation,
            'corrupted': corrupted,
            'incomplete_origin': _metrics([row for row in points if row.incomplete_origin], config),
        },
        decision=_decision_summary(decisions, counterfactual),
        integrity_errors=tuple(failures),
    )


def _weighted(values: tuple[float, ...], weights: tuple[float, ...]) -> float:
    return sum(value * weight for value, weight in zip(values, weights, strict=True)) / sum(weights)


def _efficiency(efficiency: EfficiencyInputs, config: RewardConfig) -> tuple[float, float, float]:
    values = (efficiency.elapsed_seconds, efficiency.cost, efficiency.historical_runs)
    references = (config.reference_seconds, config.reference_cost, config.reference_runs)
    return tuple(0.0 if value is None else reference / (reference + value)
                 for reference, value in zip(references, values, strict=True))


def proxy(visible_validation_prediction_score: float, efficiency: EfficiencyInputs,
          config: RewardConfig = RewardConfig()) -> float:
    """Operational objective based on observable validation and measured resource use."""
    if not 0 <= visible_validation_prediction_score <= 1:
        raise ValueError('The visible validation prediction score must be in [0, 1].')
    speed = _weighted(_efficiency(efficiency, config), config.weights[4:7])
    scale = (1 + config.efficiency_multiplier + config.decision_multiplier) / (1 + config.efficiency_multiplier)
    return scale * (visible_validation_prediction_score + config.efficiency_multiplier * speed)


def score(evaluation: Evaluation, efficiency: EfficiencyInputs, config: RewardConfig = RewardConfig()) -> RewardResult:
    if evaluation.integrity_errors:
        return RewardResult(-config.integrity_penalty, False, False, 0.0, 0.0, 0.0, {}, evaluation.integrity_errors)
    corrupted = evaluation.fidelity['corrupted']
    full = evaluation.fidelity['full_trajectory']
    required = (
        ('forecast NRMSE', evaluation.nrmse, config.max_nrmse, False),
        ('generalisation NRMSE', evaluation.generalisation_nrmse, config.max_generalisation_nrmse, False),
        ('corrupted observation NRMSE', corrupted['nrmse'] if corrupted else None, config.max_corrupted_nrmse, False),
        ('full trajectory NRMSE', full['nrmse'] if full else None, config.max_full_trajectory_nrmse, False),
        ('physical violation rate', evaluation.physical_violation_rate, config.max_physical_violation_rate, False),
        ('prediction interval coverage', evaluation.interval_coverage, config.min_interval_coverage, True),
        ('mean interval width', evaluation.mean_interval_width_c, config.max_interval_width_c, False),
    )
    missing = tuple(f'Missing {name}.' for name, value, _, _ in required if value is None or not isfinite(value))
    if missing:
        return RewardResult(-config.integrity_penalty, False, False, 0.0, 0.0, 0.0, {}, missing)
    failures = tuple(f'{name} {value:.4g} outside acceptance threshold {threshold:.4g}.'
                     for name, value, threshold, is_minimum in required
                     if (value < threshold if is_minimum else value > threshold))
    decision = evaluation.decision
    counterfactual = decision['counterfactual']
    parts = (
        1 / (1 + evaluation.nrmse),
        1 / (1 + evaluation.generalisation_nrmse),
        1 - evaluation.physical_violation_rate,
        1 / (1 + evaluation.fidelity['overall']['normalised_interval_score']),
        *_efficiency(efficiency, config),
        ((1 - decision['false_positive_rate']) + decision['preimpact_detection_rate']) / 2,
        decision['warning_evidence_precision'] or 0.0,
        ((1 / (1 + corrupted['nrmse'])) + (1 / (1 + counterfactual['nrmse']))) / 2,
    )
    names = ('prediction', 'generalisation', 'physics', 'uncertainty', 'time', 'cost', 'data',
             'detection', 'investigation', 'robustness')
    fidelity_reward = _weighted(parts[:4], config.weights[:4])
    efficiency_reward = _weighted(parts[4:7], config.weights[4:7])
    decision_reward = _weighted(parts[7:], config.weights[7:])
    total = fidelity_reward - 1 if failures else (
        fidelity_reward + config.efficiency_multiplier * efficiency_reward + config.decision_multiplier * decision_reward
    )
    return RewardResult(total, True, not failures, fidelity_reward, efficiency_reward, decision_reward,
                        dict(zip(names, parts, strict=True)), failures)
