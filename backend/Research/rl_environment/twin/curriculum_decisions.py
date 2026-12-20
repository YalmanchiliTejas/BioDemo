"""Independent event detection, forecasting, and investigation rubrics."""

from dataclasses import dataclass
from math import isfinite
from statistics import mean
from typing import Literal

from .curriculum_types import Case, Evidence


DEFAULT_RESPONSE_DELAY_S = 5.0


@dataclass(frozen=True, slots=True)
class Detection:
    time_s: float
    subsystem: str
    result: Literal['alert', 'clear', 'abstain']


@dataclass(frozen=True, slots=True)
class EventForecast:
    time_s: float
    subsystem: str
    probability: float | None


@dataclass(frozen=True, slots=True)
class InformationRequest:
    time_s: float
    name: str


@dataclass(frozen=True, slots=True)
class Investigation:
    time_s: float
    subsystem: str
    ranked_hypotheses: tuple[str, ...]
    cited_sources: tuple[str, ...]
    requests: tuple[InformationRequest, ...]
    conclusion: str | None


def _grid(times: tuple[float, ...], subsystems: tuple[str, ...], records: tuple) -> None:
    expected = {(time, subsystem) for time in times for subsystem in subsystems}
    actual = {(row.time_s, row.subsystem) for row in records}
    if len(actual) != len(records) or actual != expected:
        raise ValueError('Return one explicit decision or abstention at every required time and subsystem.')


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def evaluate_detection(case: Case, decisions: tuple[Detection, ...], subsystems: tuple[str, ...], *,
                       window_s: float = 60.0) -> dict:
    """Match alert onsets to fault events using elapsed time and one-to-one assignment."""
    if not isfinite(window_s) or window_s <= 0:
        raise ValueError('Detection window must be a positive duration.')
    _grid(case.raw.time_s, subsystems, decisions)
    if any(item.result not in {'alert', 'clear', 'abstain'} for item in decisions):
        raise ValueError('Unknown detection decision.')
    alerts = []
    previous = dict.fromkeys(subsystems, 'clear')
    for row in sorted(decisions, key=lambda item: (item.time_s, item.subsystem)):
        if row.result == 'alert' and previous[row.subsystem] != 'alert':
            alerts.append(row)
        if row.result != 'abstain':
            previous[row.subsystem] = row.result
    matched = {}
    unmatched = []
    for alert in alerts:
        candidates = [event for event in case.events if event.event_id not in matched and
                      event.subsystem == alert.subsystem and event.onset_s <= alert.time_s <=
                      min(event.end_s, event.onset_s + window_s)]
        if candidates:
            event = min(candidates, key=lambda item: item.onset_s)
            matched[event.event_id] = {'alert_s': alert.time_s, 'delay_s': alert.time_s - event.onset_s,
                                       'impact_lead_s': event.impact_s - alert.time_s}
        else:
            unmatched.append({'time_s': alert.time_s, 'subsystem': alert.subsystem})
    return {
        'events': len(case.events), 'matched_events': matched,
        'missed_event_ids': [event.event_id for event in case.events if event.event_id not in matched],
        'unmatched_alerts': unmatched, 'event_recall': _rate(len(matched), len(case.events)),
        'event_precision': _rate(len(matched), len(alerts)),
        'coverage': _rate(sum(row.result != 'abstain' for row in decisions), len(decisions)),
        'abstentions': sum(row.result == 'abstain' for row in decisions),
        'opportunities': len(decisions),
    }


def forecast_times(case: Case, horizon_s: float) -> tuple[float, ...]:
    if not isfinite(horizon_s) or horizon_s <= 0:
        raise ValueError('Prediction horizon must be a positive duration.')
    return tuple(time for time in case.raw.time_s if time + horizon_s <= case.raw.time_s[-1])


def evaluate_event_prediction(case: Case, forecasts: tuple[EventForecast, ...], subsystems: tuple[str, ...], *,
                              horizon_s: float = 60.0, threshold: float = 0.5) -> dict:
    """Grade forecasts of future event onsets over a fixed prospective horizon."""
    if not 0 < threshold <= 1:
        raise ValueError('Event forecast threshold must be in (0, 1].')
    _grid(forecast_times(case, horizon_s), subsystems, forecasts)
    if any(row.probability is not None and not 0 <= row.probability <= 1 for row in forecasts):
        raise ValueError('Event forecasts must be probabilities or explicit abstentions.')
    errors, covered_events, forecast_events = [], set(), set()
    true_positives = false_positives = false_negatives = 0
    positive_windows = 0
    abstained_positives = 0
    earliest: dict[str, float] = {}
    for row in forecasts:
        events = [event for event in case.events if event.subsystem == row.subsystem and
                  row.time_s < event.onset_s <= row.time_s + horizon_s]
        forecast_events.update(event.event_id for event in events)
        positive_windows += bool(events)
        if row.probability is None:
            abstained_positives += bool(events)
            continue
        outcome = bool(events)
        errors.append((row.probability - outcome) ** 2)
        positive = row.probability >= threshold
        true_positives += int(positive and outcome)
        false_positives += int(positive and not outcome)
        false_negatives += int(not positive and outcome)
        if positive:
            for event in events:
                covered_events.add(event.event_id)
                earliest[event.event_id] = min(row.time_s, earliest.get(event.event_id, row.time_s))
    return {
        'brier_on_answered': mean(errors) if errors else None,
        'brier_with_abstention_baseline': (sum(errors) + abstained_positives) / len(forecasts) if forecasts else None,
        'brier_zero_probability': _rate(positive_windows, len(forecasts)),
        'coverage': _rate(len(errors), len(forecasts)),
        'abstentions': len(forecasts) - len(errors), 'opportunities': len(forecasts),
        'event_recall': _rate(len(covered_events), len(forecast_events)),
        'forecastable_events': len(forecast_events), 'forecast_event_ids': sorted(covered_events),
        'first_forecast_lead_s': {event.event_id: event.onset_s - earliest[event.event_id]
                                  for event in case.events if event.event_id in earliest},
        'window_true_positives': true_positives, 'window_false_positives': false_positives,
        'window_false_negatives_on_answered': false_negatives,
    }


def available_evidence(case: Case, time_s: float, requests: tuple[InformationRequest, ...] = (), *,
                       response_delay_s: float = DEFAULT_RESPONSE_DELAY_S) -> tuple[Evidence, ...]:
    """Release a source after publication and any required request delay."""
    if not isfinite(response_delay_s) or response_delay_s < 0:
        raise ValueError('Investigation response delay must be finite and nonnegative.')
    ready = {request.name for request in requests if request.time_s + response_delay_s <= time_s}
    return tuple(item for item in case.evidence if item.available_s <= time_s
                 and (item.request is None or item.request in ready))


def evaluate_investigation(case: Case, investigations: tuple[Investigation, ...], *,
                           response_delay_s: float = DEFAULT_RESPONSE_DELAY_S) -> dict:
    """Audit every claim and score the latest substantive update per event."""
    if not isfinite(response_delay_s) or response_delay_s < 0:
        raise ValueError('Investigation response delay must be finite and nonnegative.')
    reports = []
    latest = {}
    seen_requests = set()
    credited_requests = set()
    for row in sorted(investigations, key=lambda report: report.time_s):
        if (not isfinite(row.time_s) or not 0 <= row.time_s <= case.raw.time_s[-1]
                or len(set(row.ranked_hypotheses)) != len(row.ranked_hypotheses)
                or len(set(row.cited_sources)) != len(row.cited_sources)
                or any(not isfinite(item.time_s) or not 0 <= item.time_s <= row.time_s for item in row.requests)):
            raise ValueError('Investigation contains invalid timing or duplicate claims.')
        requests = set(row.requests) - seen_requests
        seen_requests.update(requests)
        available = {item.source_id for item in available_evidence(case, row.time_s, tuple(seen_requests),
                                                                   response_delay_s=response_delay_s)}
        sources = set(row.cited_sources)
        valid_sources = sources & available
        eligible = [event for event in case.events if event.subsystem == row.subsystem and event.onset_s <= row.time_s]
        event = max(eligible, key=lambda item: (len(valid_sources.intersection(item.relevant_evidence_ids)), item.onset_s),
                    default=None)
        relevant = set(event.relevant_evidence_ids) if event else set()
        useful = set(event.useful_requests) if event else set()
        earned = {(event.event_id, request.name) for request in requests
                  if request.name in useful and request.time_s >= event.onset_s} - credited_requests
        credited_requests.update(earned)
        rank = (row.ranked_hypotheses.index(event.category) + 1
                if event and event.category in row.ranked_hypotheses else None)
        support = bool(event and row.conclusion == event.category and valid_sources & relevant and sources <= available)
        report = {
            'event_id': event.event_id if event else None, 'reciprocal_rank': 1 / rank if rank else 0.0,
            'cited_relevant': len(valid_sources & relevant), 'relevant_evidence': len(relevant),
            'evidence_recall': _rate(len(valid_sources & relevant), len(relevant)),
            'invalid_source_ids': sorted(sources - available), 'conclusion': row.conclusion,
            'unsupported_conclusion': row.conclusion is not None and not support,
            'requests': len(requests), 'useful_requests': len(earned),
            'request_quality': _rate(len(earned), len(requests)), 'scored': False,
        }
        if event and (row.ranked_hypotheses or row.cited_sources or row.conclusion is not None):
            latest[event.event_id] = report
        reports.append(report)
    for report in latest.values():
        report['scored'] = True
    return {
        'events': len(case.events), 'reports': reports,
        'uninvestigated_event_ids': sorted(event.event_id for event in case.events if event.event_id not in latest),
        'investigation_coverage': _rate(len(latest), len(case.events)),
        'mean_reciprocal_rank': _rate(sum(row['reciprocal_rank'] for row in latest.values()), len(case.events)),
        'unsupported_conclusions': sum(row['unsupported_conclusion'] for row in reports),
        'conclusions': sum(row['conclusion'] is not None for row in reports),
        'abstentions': sum(row['conclusion'] is None for row in reports),
    }
