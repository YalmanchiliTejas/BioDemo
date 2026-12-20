from statistics import median

import pytest

from backend.Research.rl_environment.twin.curriculum_decisions import (
    Detection,
    EventForecast,
    InformationRequest,
    Investigation,
    available_evidence,
    evaluate_detection,
    evaluate_event_prediction,
    evaluate_investigation,
    forecast_times,
)
from backend.Research.rl_environment.twin.curriculum_plant import make_cases


@pytest.fixture(scope='module')
def meter_case():
    return next(case for case in make_cases(5, 1, role='acceptance')
                if case.events and case.events[0].category == 'outlet_meter_bias')


def test_fault_bias_and_predictive_telemetry_have_distinct_timelines(meter_case):
    event, = meter_case.events
    raw = meter_case.raw
    names = [channel.name for channel in raw.channels]
    flow = names.index('outlet_lpm')
    pressure = names.index('outlet_pressure_ripple_kpa')
    readings = [(time - event.onset_s, measurement[flow] - meter_case.truth[int(time)][2])
                for time, measurement in zip(raw.time_s, raw.values, strict=True)
                if measurement[flow] is not None]
    duration = event.end_s - event.onset_s
    assert abs(median(error for t, error in readings if -24 < t <= 0)) < 0.08
    assert 0.2 < median(error for t, error in readings if 0 < t < 27) < 2.0
    assert median(error for t, error in readings if 27 <= t <= duration - 18) == pytest.approx(2.2, abs=0.08)
    assert 0.1 < median(error for t, error in readings if duration - 18 < t < duration) < 2.0
    assert abs(median(error for t, error in readings if duration <= t < duration + 18)) < 0.08

    subsystem = (event.subsystem,)
    measured = dict(zip(raw.time_s, raw.values, strict=True))
    forecasts = tuple(EventForecast(t, event.subsystem, 0.7 if (measured[t][pressure] or 0.0) > 1.0 else 0.01)
                      for t in forecast_times(meter_case, 60.0))
    prediction = evaluate_event_prediction(meter_case, forecasts, subsystem)
    pre = min(t for t in raw.time_s if event.onset_s - 24 < t < event.onset_s)
    assert prediction['first_forecast_lead_s'][event.event_id] > 0

    early = tuple(Detection(t, event.subsystem, 'alert' if t >= pre else 'clear') for t in raw.time_s)
    score = evaluate_detection(meter_case, early, subsystem)
    assert score['unmatched_alerts'] == [{'time_s': pre, 'subsystem': event.subsystem}]
    assert score['missed_event_ids'] == [event.event_id]
    active = tuple(Detection(t, event.subsystem, 'alert' if event.onset_s <= t <= event.end_s else 'clear')
                   for t in raw.time_s)
    assert evaluate_detection(meter_case, active, subsystem)['event_recall'] == 1.0


def test_primary_positions_and_sampling_do_not_reveal_fault_assignment():
    first = [case for case in make_cases(5, 1, role='acceptance') if case.kind != 'counterfactual']
    second = [case for case in make_cases(5, 2, role='acceptance') if case.kind != 'counterfactual']
    assert {case.case_id for case in first if case.events} != {case.case_id for case in second if case.events}
    assert all(214.0 in case.raw.time_s for case in first + second)
    for primary in (first, second):
        assert len({event.category for case in primary for event in case.events}) == 6
        routine = {(item.description, item.available_s) for item in available_evidence(primary[0], 100.0)}
        for case in primary:
            assert {(item.description, item.available_s) for item in available_evidence(case, 100.0)} == routine
            columns = {channel.name: index for index, channel in enumerate(case.raw.channels)}
            for channel in ('outlet_pressure_ripple_kpa', 'cabinet_temperature_c', 'supply_ripple_v'):
                values = [row[columns[channel]] for row in case.raw.values if row[columns[channel]] is not None]
                assert max(values) > median(values)


def test_investigation_carries_requests_forward_and_checks_both_evidence_delays(meter_case):
    event, = meter_case.events
    passive, diagnostic = (next(item for item in meter_case.evidence if item.source_id == source)
                           for source in event.relevant_evidence_ids)
    name, = event.useful_requests
    early = InformationRequest(event.onset_s, name)
    late = InformationRequest(diagnostic.available_s, name)
    assert diagnostic not in available_evidence(meter_case, diagnostic.available_s - 1, (early,))
    assert diagnostic not in available_evidence(meter_case, diagnostic.available_s + 4, (late,))
    assert diagnostic not in available_evidence(meter_case, diagnostic.available_s + 5)
    assert diagnostic in available_evidence(meter_case, diagnostic.available_s + 5, (late,))

    preliminary = Investigation(late.time_s, event.subsystem, (), (), (late,), None)
    premature = Investigation(late.time_s + 4, event.subsystem, (event.category,), (diagnostic.source_id,),
                              (), event.category)
    repeated = InformationRequest(late.time_s + 5, name)
    final = Investigation(event.end_s + 1, event.subsystem, ('other', event.category),
                          (passive.source_id, diagnostic.source_id), (late, repeated), event.category)
    score = evaluate_investigation(meter_case, (preliminary, premature, final))
    assert score['investigation_coverage'] == 1.0
    assert score['mean_reciprocal_rank'] == 0.5
    assert score['unsupported_conclusions'] == 1
    assert [report['scored'] for report in score['reports']] == [False, False, True]
    assert [report['requests'] for report in score['reports']] == [1, 0, 1]
    assert [report['useful_requests'] for report in score['reports']] == [1, 0, 0]
    assert score['reports'][1]['invalid_source_ids'] == [diagnostic.source_id]
    assert score['reports'][2]['evidence_recall'] == 1.0
    assert not score['reports'][2]['unsupported_conclusion']
