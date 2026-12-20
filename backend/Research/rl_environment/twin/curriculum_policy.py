"""Frozen, configurable Level 5 policies and independent decision scores."""

from dataclasses import replace
from statistics import mean

from pydantic import Field, FiniteFloat
from sievance_calibration.data import Contract

from . import curriculum_model as model
from .curriculum_decisions import (Detection, EventForecast, evaluate_detection, evaluate_event_prediction,
                                   evaluate_investigation, forecast_times)
from .curriculum_investigation import DIAGNOSTICS, InvestigationEpisode, InvestigationRule, replay
from .curriculum_fidelity import TRANSFER_HISTORY, history_at
from .curriculum_types import Case, Schema


# Residualize auxiliary observations against the commands measured at the same time.
_STRESS_CHANNELS = {
    'hydraulic': ('outlet_pressure_ripple_kpa', 0.18, 1.4, {'outlet_duty': .12}),
    'thermal': ('cabinet_temperature_c', 8., 18., {'ambient_c': 1., 'heat_duty': 1.8}),
    'electrical': ('supply_ripple_v', .10, .85, {'inlet_duty': .07, 'outlet_duty': .07}),
}


class DecisionPolicy(Contract):
    alert_threshold: FiniteFloat = Field(default=.30, gt=0, le=3)
    trend_weight: FiniteFloat = Field(default=2., ge=0, le=10)
    probability_scale: FiniteFloat = Field(default=1., ge=0, le=5)
    diagnostic_wait_s: FiniteFloat = Field(default=15., ge=5, le=120)
    conclude_on_diagnostic: bool = True
    hydraulic_alert_threshold: FiniteFloat | None = Field(default=None, gt=0, le=3)
    thermal_alert_threshold: FiniteFloat | None = Field(default=None, gt=0, le=3)
    electrical_alert_threshold: FiniteFloat | None = Field(default=None, gt=0, le=3)

    investigation_rules: tuple[InvestigationRule, ...] | None = Field(default=None, max_length=30)


def _stress(subsystem: str, readings: dict[str, float | None], commands: dict[str, float]) -> float | None:
    instrument, offset, scale, effects = _STRESS_CHANNELS[subsystem]
    measured = readings.get(instrument)
    if measured is None or not effects.keys() <= commands.keys():
        return None
    return (measured - offset - sum(commands[name] * weight for name, weight in effects.items())) / scale


def _forecast(policy: DecisionPolicy, value: float | None, previous: float | None, *, precursor: bool) -> float | None:
    if value is None or previous is None:
        return None
    change = value - previous
    if precursor:
        # A rising excursion can precede onset. Flat or falling stress is not an onset signal.
        if change <= .06:
            return 0.0
        value -= .35
    return min(1.0, max(0.0, policy.probability_scale * value + policy.trend_weight * change))


def _investigate(case: Case, subsystems: tuple[str, ...], signals, detections, policy: DecisionPolicy) -> tuple:
    indices = {time: index for index, time in enumerate(case.raw.time_s)}
    ready = dict.fromkeys(subsystems, 0.0)
    previous = dict.fromkeys(subsystems, 'clear')
    reports, traces = [], []
    for detection in detections:
        subsystem, time = detection.subsystem, detection.time_s
        was_alert = previous[subsystem] == 'alert'
        if detection.result != 'abstain':
            previous[subsystem] = detection.result
        if detection.result != 'alert' or was_alert or time < ready[subsystem]:
            continue
        index = indices[time]
        if DIAGNOSTICS[subsystem][0] not in signals[index]:
            continue
        episode = InvestigationEpisode(case, subsystem=subsystem, start_index=index,
                                       observations=signals, feedback=False)
        replay(episode, policy.investigation_rules, wait_s=policy.diagnostic_wait_s,
               conclude=policy.conclude_on_diagnostic)
        reports.extend(episode.reports)
        traces.append({'subsystem': subsystem, 'opened_s': time, 'actions': episode.trace})
        ready[subsystem] = episode.trace[-1]['result_time_s']
    return tuple(reports), traces


def _reference(case: Case, artifact, schema: Schema, policy: DecisionPolicy, *, prediction_horizon_s: float) -> dict:
    subsystems = tuple(sorted({variable.subsystem for variable in schema.targets}))
    columns = tuple(channel.name for channel in case.raw.channels)
    target_columns = tuple(columns.index(variable.name) for variable in schema.targets)
    opportunities = set(forecast_times(case, prediction_horizon_s))
    detections, predictions, signals = [], [], []
    previous = dict.fromkeys(subsystems)
    commands: dict[str, float] = {}
    precursor = {name: _STRESS_CHANNELS[name][0] in columns for name in subsystems}
    for index, time in enumerate(case.raw.time_s):
        actual = case.raw.values[index]
        expected = None
        if index > 0:
            history = history_at(case.raw, index, TRANSFER_HISTORY)
            expected = model.predict(artifact, history, case.device, ((time, model.last_inputs(history)),))[0].mean
        readings = dict(zip(columns, actual, strict=True))
        commands.update({name: readings[name] for name in schema.inputs if readings.get(name) is not None})
        signals.append({} if expected is None else {
            variable.name: (actual[column] - expected[i]) / variable.scale
            for i, (variable, column) in enumerate(zip(schema.targets, target_columns, strict=True))
            if actual[column] is not None})
        for subsystem in subsystems:
            residual = max((abs(signals[-1][variable.name]) for variable in schema.targets
                            if variable.subsystem == subsystem and variable.name in signals[-1]), default=None)
            threshold = getattr(policy, f'{subsystem}_alert_threshold') or policy.alert_threshold
            detection = 'abstain' if residual is None else 'alert' if residual >= threshold else 'clear'
            detections.append(Detection(time, subsystem, detection))
            value = _stress(subsystem, readings, commands) if precursor[subsystem] else residual
            if time in opportunities:
                probability = _forecast(policy, value, previous[subsystem], precursor=precursor[subsystem])
                predictions.append(EventForecast(time, subsystem, probability))
            if value is not None or not precursor[subsystem]:
                previous[subsystem] = value
    investigations, traces = _investigate(case, subsystems, tuple(signals), detections, policy)

    def score(view, domains):
        selected = set(domains)
        return {'detection': evaluate_detection(view, tuple(row for row in detections if row.subsystem in selected), domains),
                'future_prediction': evaluate_event_prediction(view, tuple(row for row in predictions if row.subsystem in selected),
                                                              domains, horizon_s=prediction_horizon_s),
                'investigation': {**evaluate_investigation(view, tuple(row for row in investigations if row.subsystem in selected)),
                                  'episodes': [row for row in traces if row['subsystem'] in selected]}}

    return {'case_id': case.case_id, **score(case, subsystems),
            'subsystems': {name: score(replace(case, events=tuple(event for event in case.events
                                                                 if event.subsystem == name)), (name,))
                           for name in subsystems}}


def _summarize(rows: list[dict]) -> dict:
    summaries = {}
    metrics = {'detection': ('event_recall', 'event_precision', 'coverage'),
               'future_prediction': ('brier_on_answered', 'brier_with_abstention_baseline', 'brier_zero_probability',
                                     'event_recall', 'coverage'),
               'investigation': ('investigation_coverage', 'mean_reciprocal_rank')}
    for evaluator, names in metrics.items():
        views = [row[evaluator] for row in rows]
        summaries[evaluator] = {name: (mean(values) if (values := [view[name] for view in views if view[name] is not None]) else None)
                                for name in names}
    reports = [item for row in rows for item in row['investigation']['reports']]
    for name in ('evidence_recall', 'request_quality'):
        values = [item[name] for item in reports if item[name] is not None
                  and (name != 'evidence_recall' or item['scored'])]
        summaries['investigation'][name] = mean(values) if values else None
    summaries['investigation']['unsupported_conclusions'] = sum(item['unsupported_conclusion'] for item in reports)
    summaries['investigation']['invalid_source_count'] = sum(len(item['invalid_source_ids']) for item in reports)
    detection = summaries['detection']
    views = [row['detection'] for row in rows]
    matched = sum(len(view['matched_events']) for view in views)
    false_alerts = sum(len(view['unmatched_alerts']) for view in views)
    detection['event_precision'] = matched / (matched + false_alerts) if matched + false_alerts else None
    return summaries


def evaluate_reference(artifact, schema: Schema, cases: tuple[Case, ...], *,
                       policy: DecisionPolicy = DecisionPolicy(), prediction_horizon_s: float = 60.0) -> dict:
    # The policy consumes measured prefixes and released tool outputs. Only scoring sees event labels.
    rows = [_reference(case, artifact, schema, policy, prediction_horizon_s=prediction_horizon_s)
            for case in cases if case.kind != 'counterfactual']
    subsystems = {name: _summarize([row['subsystems'][name] for row in rows])
                  for name in sorted({variable.subsystem for variable in schema.targets})}
    limits = {'detection': {'event_recall': .50, 'event_precision': .25, 'coverage': .75},
              'future_prediction': {'event_recall': .50, 'coverage': .75},
              'investigation': {'investigation_coverage': .50, 'mean_reciprocal_rank': .50, 'evidence_recall': .50}}
    failures = []
    for domain, score in subsystems.items():
        for section, metrics in limits.items():
            for metric, minimum in metrics.items():
                value = score[section][metric]
                if value is None or value < minimum:
                    failures.append(f'{domain} {section} {metric} falls below {minimum:g}.')
        for metric in ('unsupported_conclusions', 'invalid_source_count'):
            if score['investigation'][metric]:
                failures.append(f'{domain} investigation {metric} must be zero.')
        prediction = score['future_prediction']
        brier = prediction['brier_with_abstention_baseline']
        zero_forecast = prediction['brier_zero_probability']
        if brier is None or zero_forecast is None or brier > zero_forecast:
            failures.append(f'{domain} event forecasts score below a constant zero-probability forecast.')
    return {'horizon_s': prediction_horizon_s, 'summary': _summarize(rows), 'subsystems': subsystems, 'cases': rows,
            'quality_passed': not failures, 'quality_failures': failures, 'minimums': limits}
